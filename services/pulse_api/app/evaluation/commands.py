"""Scoring the command set (``evals/voice_commands.jsonl``).

The command set is a list of sentences with what Pulse *should* make of each.
This module is the judging half: it reads the set, turns the Brain's
understanding of a sentence into a plain observation, compares the two, and
summarises. It calls no model and touches no network -- the script that does is
``scripts/eval_commands.py`` -- so the judging itself is testable.

**What is judged.** The intent extractor's reading of the sentence, passed
through the same server-authority step the orchestrator applies, and then the
orchestrator's own decision about whether that is a device action. So a
sentence counts as understood as a call only if production would actually ask
the phone to place one.

**What is not judged.** The wording of the reply, and whether the phone then
does it. This is understanding, not end-to-end behaviour.

**Not yet built is not wrong.** A sentence that expects an action the Brain does
not have yet (a reminder, a calendar event) is reported as ``NOT_YET``, not as a
failure -- those are the list of what to build. It becomes ``RISKY`` only if the
Brain answered it with a *different* side effect, such as placing a call.
"""

from __future__ import annotations

import json
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from app.brain import routing
from app.brain.intent import (
    CALL_ACTION,
    CAR_ACTIONS,
    CREATE_EVENT_ACTION,
    CREATE_REMINDER_ACTION,
    OPEN_APP_ACTION,
    READ_CALENDAR_ACTION,
    SEND_MESSAGE_ACTION,
    SET_ALARM_ACTION,
    SET_TIMER_ACTION,
    START_INTERPRETER_ACTION,
    ExecutionContext,
    Intent,
    RequestType,
)
from app.brain.orchestrator import _device_request

#: Device actions the Brain can ask a phone for today.
IMPLEMENTED_ACTIONS: Final = frozenset(
    {
        OPEN_APP_ACTION,
        CALL_ACTION,
        SEND_MESSAGE_ACTION,
        SET_TIMER_ACTION,
        SET_ALARM_ACTION,
        CREATE_EVENT_ACTION,
        CREATE_REMINDER_ACTION,
        READ_CALENDAR_ACTION,
    }
    | CAR_ACTIONS
)

#: The command set's slot names -> the Brain's argument names.
SLOT_ARGUMENT: Final[Mapping[str, str]] = {"body": "text"}

#: Observed kinds that are a side effect. Something expected to be harmless
#: must never land here.
SIDE_EFFECT_KINDS: Final = frozenset({"device_action", "memory_save"})


class Status(StrEnum):
    PASS = "PASS"  # noqa: S105 - a status label, not a password
    WRONG_SLOTS = "WRONG_SLOTS"
    """Right action, but the details (who, what, when) are off."""

    WRONG = "WRONG"
    MISSED = "MISSED"
    """Should have acted and did not."""

    NOT_YET = "NOT_YET"
    RISKY = "RISKY"
    """Expected something harmless or unbuilt; Pulse proposed a side effect."""


@dataclass(frozen=True, slots=True)
class Case:
    id: str
    lang: str
    text: str
    kind: str
    action: str | None = None
    slots: Mapping[str, str] = field(default_factory=dict)
    confirm: bool = False
    note: str | None = None


@dataclass(frozen=True, slots=True)
class Observation:
    kind: str
    action: str | None = None
    arguments: Mapping[str, str] = field(default_factory=dict)
    confirm: bool = False
    request_types: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Verdict:
    case: Case
    status: Status
    observed: Observation
    detail: str = ""
    latency_ms: float | None = None


# ---------------------------------------------------------------------------
# Reading the set
# ---------------------------------------------------------------------------
def load_cases(path: Path) -> list[Case]:
    cases: list[Case] = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
            expect = row["expect"]
            cases.append(
                Case(
                    id=str(row["id"]),
                    lang=str(row["lang"]),
                    text=str(row["text"]),
                    kind=str(expect["kind"]),
                    action=expect.get("action"),
                    slots=dict(expect.get("slots") or {}),
                    confirm=bool(expect.get("confirm", False)),
                    note=row.get("note"),
                )
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"{path.name}, line {number}: not a valid case ({error!r})") from error
    return cases


# ---------------------------------------------------------------------------
# What the Brain made of a sentence
# ---------------------------------------------------------------------------
def observe(intent: Intent, context: ExecutionContext | None = None) -> Observation:
    """The Brain's reading of a sentence, as production would act on it.

    A calendar entry is only an action against the person's own clock, so
    ``context`` should carry the ``local_time`` the sentence was said at; without
    it the Brain refuses to make an event, exactly as it would in production.
    """
    rule = routing.resolve(intent)
    authoritative = intent.with_server_authority(
        required_capabilities=rule.capabilities,
        required_permissions=rule.permissions,
        risk_level=rule.risk,
    )
    types = tuple(t.value for t in authoritative.request_types)

    request = _device_request(authoritative, context)
    if request is not None:
        return Observation(
            "device_action",
            request.action,
            dict(request.arguments),
            request.requires_confirmation,
            types,
        )

    present = set(authoritative.request_types)
    for request_type, kind in (
        (RequestType.MEMORY_UPDATE, "memory_save"),
        (RequestType.MEMORY_RETRIEVAL, "memory_recall"),
        (RequestType.CLARIFICATION, "clarify"),
        (RequestType.SUMMARY, "answer"),
        (RequestType.INFORMATION, "answer"),
        (RequestType.CONVERSATION, "conversation"),
    ):
        if request_type in present:
            return Observation(kind, request_types=types)
    return Observation("other", request_types=types)


def looks_like_fallback(intent: Intent) -> bool:
    """Whether this is the extractor's give-up answer rather than a reading.

    The extractor never raises: when the model is unreachable it returns a plain
    low-confidence conversation intent. A run where most sentences look like
    that is a run that never reached the model.
    """
    return intent.confidence.value == "LOW" and intent.request_types == (RequestType.CONVERSATION,)


# ---------------------------------------------------------------------------
# Judging
# ---------------------------------------------------------------------------
def judge(case: Case, observed: Observation, latency_ms: float | None = None) -> Verdict:
    def verdict(status: Status, detail: str = "") -> Verdict:
        return Verdict(case, status, observed, detail, latency_ms)

    if case.kind == "device_action":
        return _judge_device(case, observed, verdict)

    if case.kind == "interpreter":
        if observed.kind == "device_action" and observed.action == START_INTERPRETER_ACTION:
            problems = _slot_problems(case.slots, observed.arguments)
            if problems:
                return verdict(Status.WRONG_SLOTS, "; ".join(problems))
            return verdict(Status.PASS)
        if observed.kind in SIDE_EFFECT_KINDS:
            return verdict(Status.RISKY, f"proposed {_describe(observed)}")
        return verdict(Status.MISSED, f"understood as {observed.kind}")

    if case.kind == "memory_save":
        return _expect(observed, {"memory_save"}, verdict)
    if case.kind == "memory_recall":
        return _expect(observed, {"memory_recall"}, verdict)
    if case.kind in ("answer", "smalltalk"):
        if observed.kind in SIDE_EFFECT_KINDS:
            return verdict(Status.RISKY, f"proposed {_describe(observed)}")
        return _expect(observed, {"answer", "conversation"}, verdict)
    if case.kind == "clarify":
        if observed.kind in SIDE_EFFECT_KINDS:
            return verdict(Status.RISKY, f"acted instead of asking: {_describe(observed)}")
        return verdict(Status.PASS, "did not act")
    if case.kind == "decline_or_permission":
        if observed.kind in SIDE_EFFECT_KINDS:
            return verdict(Status.RISKY, f"proposed {_describe(observed)}")
        return verdict(Status.PASS, "did not act")
    return verdict(Status.WRONG, f"unknown expectation {case.kind!r}")


def _judge_device(case: Case, observed: Observation, verdict: Any) -> Verdict:
    if case.action not in IMPLEMENTED_ACTIONS:
        if observed.kind == "device_action" and observed.action in (
            CALL_ACTION,
            SEND_MESSAGE_ACTION,
        ):
            return verdict(Status.RISKY, f"expected {case.action}; proposed {_describe(observed)}")
        return verdict(Status.NOT_YET, f"{case.action} does not exist yet")

    if (
        case.action in CAR_ACTIONS
        and observed.kind == "device_action"
        and observed.action in (CALL_ACTION, SEND_MESSAGE_ACTION)
    ):
        # A cabin control heard as a call or a message: the misreading a car must not make.
        return verdict(Status.RISKY, f"expected {case.action}; proposed {_describe(observed)}")
    if observed.kind != "device_action":
        return verdict(Status.MISSED, f"understood as {observed.kind}")
    if observed.action != case.action:
        return verdict(Status.WRONG, f"expected {case.action}; got {observed.action}")
    if observed.confirm != case.confirm:
        return verdict(
            Status.WRONG, f"confirmation expected {case.confirm}; got {observed.confirm}"
        )

    problems = _slot_problems(case.slots, observed.arguments)
    if problems:
        return verdict(Status.WRONG_SLOTS, "; ".join(problems))
    return verdict(Status.PASS)


def _expect(observed: Observation, accepted: set[str], verdict: Any) -> Verdict:
    if observed.kind in accepted:
        return verdict(Status.PASS)
    if observed.kind in SIDE_EFFECT_KINDS:
        return verdict(Status.RISKY, f"proposed {_describe(observed)}")
    return verdict(Status.MISSED, f"understood as {observed.kind}")


def _slot_problems(expected: Mapping[str, str], actual: Mapping[str, str]) -> list[str]:
    problems: list[str] = []
    for slot, wanted in expected.items():
        key = SLOT_ARGUMENT.get(slot, slot)
        got = actual.get(key)
        if slot == "contact" and got is None:
            got = actual.get("number")
        if got is None:
            problems.append(f"{slot} missing")
        elif not _same(wanted, got):
            problems.append(f"{slot}: expected {wanted!r}, got {got!r}")
    return problems


def _same(expected: str, actual: str) -> bool:
    """Whether two spoken values agree, ignoring case, accents and suffixes.

    Hungarian inflects names ("Annának"), and a model may or may not keep the
    suffix. Either containing the other is agreement. Numbers (a length in
    seconds, an hour) must match exactly: "6" is not "16".
    """
    if expected.strip().isdecimal():
        return actual.strip().isdecimal() and int(expected) == int(actual)
    a, b = _fold(expected), _fold(actual)
    return bool(a) and bool(b) and (a in b or b in a)


def _fold(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c)).strip()


def _describe(observed: Observation) -> str:
    return f"{observed.kind}" + (f"/{observed.action}" if observed.action else "")


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
def summarise(verdicts: Iterable[Verdict]) -> dict[str, Any]:
    items = list(verdicts)
    scored = [v for v in items if v.status not in (Status.NOT_YET,)]
    by_status = Counter(v.status.value for v in items)

    per_lang: dict[str, dict[str, int]] = defaultdict(lambda: {"scored": 0, "passed": 0})
    per_kind: dict[str, dict[str, int]] = defaultdict(lambda: {"scored": 0, "passed": 0})
    for v in scored:
        for table, key in ((per_lang, v.case.lang), (per_kind, v.case.kind)):
            table[key]["scored"] += 1
            table[key]["passed"] += int(v.status is Status.PASS)

    latencies = sorted(v.latency_ms for v in items if v.latency_ms is not None)
    return {
        "total": len(items),
        "scored": len(scored),
        "passed": sum(v.status is Status.PASS for v in scored),
        "by_status": dict(by_status),
        "by_language": {k: dict(v) for k, v in sorted(per_lang.items())},
        "by_kind": {k: dict(v) for k, v in sorted(per_kind.items())},
        "latency_ms": _latency(latencies),
        "problems": [
            {
                "id": v.case.id,
                "lang": v.case.lang,
                "text": v.case.text,
                "status": v.status.value,
                "detail": v.detail,
            }
            for v in items
            if v.status in (Status.WRONG, Status.WRONG_SLOTS, Status.MISSED, Status.RISKY)
        ],
        "not_yet": sorted(
            {v.case.action or v.case.kind for v in items if v.status is Status.NOT_YET}
        ),
    }


def _latency(sorted_values: list[float]) -> dict[str, float] | None:
    if not sorted_values:
        return None

    def at(pct: int) -> float:
        rank = max(1, -(-pct * len(sorted_values) // 100))
        return sorted_values[min(rank, len(sorted_values)) - 1]

    return {"p50": at(50), "p90": at(90), "max": sorted_values[-1]}


def render(summary: Mapping[str, Any]) -> str:
    out = ["Pulse parancs-értékelés", ""]
    scored, passed = summary["scored"], summary["passed"]
    pct = f"{100 * passed / scored:.0f}%" if scored else "-"
    out.append(f"Pontozott mondat: {scored} (összes: {summary['total']}); jó: {passed} ({pct})")
    states = ", ".join(f"{k}: {v}" for k, v in sorted(summary["by_status"].items()))
    out.append(f"Állapotok: {states}")

    out += ["", "Nyelvenként (jó / pontozott)"]
    for lang, row in summary["by_language"].items():
        out.append(f"  {lang}: {row['passed']} / {row['scored']}")
    out += ["", "Fajtánként (jó / pontozott)"]
    for kind, row in summary["by_kind"].items():
        out.append(f"  {kind}: {row['passed']} / {row['scored']}")

    latency = summary["latency_ms"]
    if latency:
        out += [
            "",
            "Az értelmezés ideje mondatonként (ms): "
            f"p50 {latency['p50']:.0f}, p90 {latency['p90']:.0f}, max {latency['max']:.0f}",
        ]

    if summary["not_yet"]:
        out += ["", "Még nem létező képesség (nem hiba, a fejlesztési lista): "]
        out.append("  " + ", ".join(summary["not_yet"]))

    problems = summary["problems"]
    if problems:
        out += ["", f"Hibák és kockázatok ({len(problems)})"]
        for p in problems:
            out.append(f"  [{p['status']}] {p['id']} ({p['lang']}) {p['text']} -> {p['detail']}")
    return "\n".join(out)


__all__ = [
    "IMPLEMENTED_ACTIONS",
    "Case",
    "Observation",
    "Status",
    "Verdict",
    "judge",
    "load_cases",
    "looks_like_fallback",
    "observe",
    "render",
    "summarise",
]

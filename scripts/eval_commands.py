"""Run the voice command set through Pulse's intent extraction and score it.

Reads ``evals/voice_commands.jsonl``, asks the real model (through the same
gateway and extractor the API uses) what each sentence means, judges the answer
against what was expected, and prints a summary. The judging lives in
``app/evaluation/commands.py`` and is tested; this file only does the I/O.

Run from ``services\\pulse_api`` with the project venv, so the API's own ``.env``
is read -- the keys stay in that file and are never printed here:

    .venv\\Scripts\\python.exe ..\\..\\scripts\\eval_commands.py
    .venv\\Scripts\\python.exe ..\\..\\scripts\\eval_commands.py --lang hu --limit 20
    .venv\\Scripts\\python.exe ..\\..\\scripts\\eval_commands.py --out eredmeny.json

It makes one model call per sentence (about a hundred for the whole set), which
costs a small amount on the configured provider account.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "services" / "pulse_api"))

from app.brain.intent import ExecutionContext  # noqa: E402
from app.common.config import get_settings  # noqa: E402
from app.conversation.extraction import ModelIntentExtractor  # noqa: E402
from app.evaluation.commands import (  # noqa: E402
    Case,
    Status,
    Verdict,
    judge,
    load_cases,
    looks_like_fallback,
    observe,
    render,
    summarise,
)
from app.model_gateway.gateway import build_gateway  # noqa: E402

#: The moment every sentence is taken to be said at: Sunday 22 November 2026,
#: 17:43, one hour ahead of UTC. A date in an expected answer ("tomorrow" is
#: 2026-11-23) means this day, so the set does not drift as the calendar moves.
EVAL_NOW = datetime(2026, 11, 22, 17, 43, tzinfo=timezone(timedelta(hours=1)))

#: A run in which this share of sentences look like the extractor's give-up
#: answer almost certainly never reached the model.
FALLBACK_WARNING_SHARE = 0.3


class RunStopped(Exception):
    """The run cannot go on: every further call would fail the same way."""


async def run(
    cases: list[Case],
    concurrency: int,
    repeat: int = 1,
    tally: "UsageTally | None" = None,
    car_mode: bool = False,
) -> tuple[list[Verdict], int]:
    gateway = build_gateway(get_settings())
    extractor = ModelIntentExtractor(gateway)
    gate = asyncio.Semaphore(concurrency)
    fallbacks = 0

    async def one(case: Case) -> Verdict:
        nonlocal fallbacks
        context = ExecutionContext(
            request_id=uuid4(), user_id=uuid4(), local_time=EVAL_NOW, car_mode=car_mode
        )
        async with gate:
            if tally is not None and tally.stop_reason:
                raise RunStopped(tally.stop_reason)
            started = time.monotonic()
            intent = await extractor.extract(case.text, context)
            elapsed = (time.monotonic() - started) * 1000
        if looks_like_fallback(intent):
            fallbacks += 1
        return judge(case, observe(intent, context), elapsed)

    verdicts = await asyncio.gather(*(one(case) for _ in range(repeat) for case in cases))
    return list(verdicts), fallbacks


class UsageTally(logging.Handler):
    """Counts the tokens a run used and how often an answer had to be re-asked."""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.calls = 0
        self.input = 0
        self.output = 0
        self.cache_read = 0
        self.cache_write = 0
        self.malformed = 0
        self.recovered = 0
        #: Set when the provider refuses every call for a reason retrying cannot
        #: fix; the run stops there instead of scoring a wall of give-up answers.
        self.stop_reason: str | None = None

    #: What the provider's refusal says, and what to tell the person.
    STOP_MARKERS = (
        (
            "credit balance is too low",
            "Az Anthropic-egyenleg elfogyott. Töltsd fel (Console -> Plans & Billing), "
            "és futtasd újra.",
        ),
        (
            "invalid x-api-key",
            "Az Anthropic API-kulcs érvénytelen. Ellenőrizd a .env fájlt (a kulcsot ne másold ide).",
        ),
    )

    def emit(self, record: logging.LogRecord) -> None:
        text = record.getMessage().lower()
        for marker, advice in self.STOP_MARKERS:
            if marker in text and self.stop_reason is None:
                self.stop_reason = advice
        event = getattr(record, "event", record.getMessage())
        if event == "model.structured_usage":
            self.calls += 1
            self.input += int(getattr(record, "input_tokens", 0) or 0)
            self.output += int(getattr(record, "output_tokens", 0) or 0)
            self.cache_read += int(getattr(record, "cache_read_tokens", 0) or 0)
            self.cache_write += int(getattr(record, "cache_write_tokens", 0) or 0)
        elif event == "intent.extraction_malformed":
            self.malformed += 1
        elif event == "intent.extraction_recovered":
            self.recovered += 1


class _ConsoleFormatter(logging.Formatter):
    """The event name, plus the few safe fields that say why it happened."""

    SHOWN = ("reason", "status_code", "retryable", "count")

    def __init__(self) -> None:
        super().__init__("%(message)s")

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        extras = [f"{k}={getattr(record, k)}" for k in self.SHOWN if hasattr(record, k)]
        if extras and not any(f"{k}=" in text for k in self.SHOWN):
            text = f"{text} {' '.join(extras)}"
        return text


def install_tally() -> UsageTally:
    """Count usage events; warnings and worse still reach the console as before."""
    tally = UsageTally()
    service_logger = logging.getLogger("pulse-api")
    service_logger.setLevel(logging.INFO)
    console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    console.setFormatter(_ConsoleFormatter())
    service_logger.addHandler(console)
    service_logger.addHandler(tally)
    return tally


def render_usage(tally: UsageTally, price: tuple[float, float] | None) -> str:
    if not tally.calls:
        return ""
    n = tally.calls
    lines = [
        "",
        f"Modellhasználat ({n} sikeres hívás)",
        f"  bemenet, teljes áron:        {tally.input:>9} token "
        f"(hívásonként {tally.input / n:.0f})",
        f"  bemenet, gyorsítótárból:     {tally.cache_read:>9} token "
        f"(hívásonként {tally.cache_read / n:.0f})",
        f"  bemenet, gyorsítótárba írva: {tally.cache_write:>9} token "
        f"(hívásonként {tally.cache_write / n:.0f})",
        f"  kimenet:                     {tally.output:>9} token "
        f"(hívásonként {tally.output / n:.0f})",
    ]
    if tally.malformed:
        lines.append(
            f"  hibás szerkezetű válasz: {tally.malformed}; "
            f"újrapróbálkozás után rendben: {tally.recovered}"
        )
    if price is not None:
        per_in, per_out = price
        cost = (
            (tally.input + 1.25 * tally.cache_write + 0.1 * tally.cache_read) * per_in
            + tally.output * per_out
        ) / 1_000_000
        lines.append(
            f"  becsült költség: {cost:.2f} USD ({per_in:g} / {per_out:g} USD millió tokenenként; "
            "gyorsítótár-olvasás 0,1x, írás 1,25x)"
        )
    return "\n".join(lines)


def parse_price(text: str) -> tuple[float, float]:
    try:
        per_in, per_out = (float(part) for part in text.split(","))
    except ValueError as error:
        raise argparse.ArgumentTypeError("a formátum: BEMENET,KIMENET (pl. 2,10)") from error
    return per_in, per_out


def unstable(verdicts: list[Verdict]) -> list[str]:
    """Sentences that were right in some runs and wrong in others."""
    runs: dict[str, list[Verdict]] = defaultdict(list)
    for verdict in verdicts:
        runs[verdict.case.id].append(verdict)
    lines = []
    for items in runs.values():
        scored = [v for v in items if v.status is not Status.NOT_YET]
        good = sum(v.status is Status.PASS for v in scored)
        if scored and 0 < good < len(scored):
            case = items[0].case
            lines.append(f"  {case.id} ({case.lang}) {case.text} -> {good}/{len(scored)} jó")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description="Score Pulse's understanding of the command set.")
    parser.add_argument("--cases", type=Path, default=REPO / "evals" / "voice_commands.jsonl")
    parser.add_argument("--lang", help="only this language (hu, en, mixed, de, fr, ...)")
    parser.add_argument(
        "--car-mode",
        action="store_true",
        help="ask as the in-car voice assistant: the car's cabin controls are allowed",
    )
    parser.add_argument("--limit", type=int, help="only the first N sentences")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        help="ask every sentence this many times; the model's answers vary from run to run",
    )
    parser.add_argument(
        "--price",
        type=parse_price,
        metavar="BEMENET,KIMENET",
        help="USD per million input and output tokens (e.g. 2,10); prints an estimated cost",
    )
    parser.add_argument("--out", type=Path, help="also write the summary as JSON here")
    args = parser.parse_args()

    cases = load_cases(args.cases)
    if args.lang:
        cases = [c for c in cases if c.lang == args.lang]
    if args.limit:
        cases = cases[: args.limit]
    if not cases:
        print("Nincs futtatható mondat.", file=sys.stderr)
        return 1

    tally = install_tally()
    try:
        repeat = max(1, args.repeat)
        verdicts, fallbacks = asyncio.run(
            run(cases, max(1, args.concurrency), repeat, tally, car_mode=args.car_mode)
        )
    except RunStopped as stopped:
        print(f"\nA futtatás leállt, nincs értékelés. {stopped}", file=sys.stderr)
        usage = render_usage(tally, args.price)
        if usage:
            print(usage, file=sys.stderr)
        return 3
    except Exception as error:  # the message must never carry a secret
        print(f"A futtatás megszakadt: {type(error).__name__}", file=sys.stderr)
        return 1

    summary = summarise(verdicts)
    print(render(summary))
    total = len(cases) * repeat
    unreliable = fallbacks / total >= FALLBACK_WARNING_SHARE
    if repeat > 1 and not unreliable:
        print(f"\nAz összegzés {repeat} futás összege ({len(cases)} mondat x {repeat}).")
        flaky = unstable(verdicts)
        if flaky:
            print("\nIngadozó mondatok (van, hogy jó, van, hogy rossz):")
            print("\n".join(flaky))
        else:
            print("\nNincs ingadozó mondat: minden mondat minden futásban ugyanúgy alakult.")
    if unreliable:
        print(
            f"\nFIGYELEM: a mondatok {fallbacks}/{total} része az alapértelmezett, "
            "alacsony biztonságú értelmezést kapta. Valószínű, hogy a modell nem volt "
            "elérhető (kulcs, modellnév, egyenleg, hálózat), ezért az eredmény nem megbízható."
        )
    usage = render_usage(tally, args.price)
    if usage:
        print(usage)
    if args.out:
        args.out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nÖsszegzés mentve: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

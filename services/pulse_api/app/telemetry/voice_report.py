"""Reads the voice measurement events back out of the service logs.

    railway logs > naplo.txt
    python -m app.telemetry.voice_report naplo.txt
    python -m app.telemetry.voice_report naplo.txt --prices arak.json

The events are written by :mod:`app.voice.measure`. This is the other half: it
turns a log file into the numbers a decision needs -- how long a person waits,
how long they listen, what a spoken turn costs.

**Reads, never writes.** Pure standard library, so it runs anywhere the log file
is, without the service's dependencies or credentials.

**What the numbers are, and are not** (the report prints this too):

* Latency starts when the final transcript reaches the Brain. The wait for the
  speech provider to decide the person has stopped talking happens before that,
  on the phone's stream, and is *not* in these figures. It adds to what a person
  feels.
* Cost covers speech recognition and speech synthesis, from the units the
  providers bill in. The language model's cost is **not** included: the voice
  path does not log its token use.
* Prices come from a file the owner fills in -- never from this code, because
  they change and are the owner's contract, not a fact about the software.
  Without the file the report still gives every count and latency.

Price file (all keys optional; ``currency`` is only a label)::

    {"currency": "USD", "stt_per_hour": 0.40, "tts_per_1k_chars": 0.12}
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any, Final

LATENCY_EVENTS: Final[tuple[tuple[str, str], ...]] = (
    ("voice.first_text", "első szó a válaszból (szöveg)"),
    ("voice.reply_text", "teljes szöveges válasz kész"),
    ("voice.first_audio", "első hang (ezt hallja a felhasználó)"),
    ("voice.turn", "a kör vége"),
)
PERCENTILES: Final[tuple[int, ...]] = (50, 90, 95)

NOTE: Final = (
    "Megjegyzés: a késleltetés attól számít, hogy a kész átirat megérkezik az Agyhoz. "
    "A beszédfelismerő várakozása a mondat végére (a „befejezte-e a beszédet” döntés) "
    "ebben nincs benne, az még hozzáadódik a felhasználó által érzett időhöz. "
    "A költség csak a beszédfelismerést és a beszédszintézist tartalmazza; a nyelvi modell "
    "költsége a hangúton jelenleg nincs naplózva, ezért nincs benne."
)


def parse_line(line: str) -> dict[str, Any] | None:
    """The JSON object in a log line, if there is one.

    Platforms prefix lines with timestamps or labels, so the object is found by
    its first brace rather than assumed to start the line.
    """
    start = line.find("{")
    if start < 0:
        return None
    try:
        value = json.loads(line[start:])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def percentile(sorted_values: list[float], pct: int) -> float:
    """Nearest-rank percentile of an already sorted, non-empty list."""
    rank = max(1, math.ceil(pct / 100 * len(sorted_values)))
    return sorted_values[min(rank, len(sorted_values)) - 1]


def collect(lines: Iterable[str]) -> dict[str, Any]:
    """Group the voice events in ``lines`` into raw series."""
    latencies: dict[str, list[float]] = {event: [] for event, _ in LATENCY_EVENTS}
    outcomes: Counter[str] = Counter()
    listened_ms = 0.0
    spoken_chars = 0

    for line in lines:
        record = parse_line(line)
        if record is None:
            continue
        name = record.get("message")
        if not isinstance(name, str) or not name.startswith("voice."):
            continue

        duration = _number(record.get("duration_ms"))
        if name in latencies and duration is not None:
            latencies[name].append(duration)
        if name == "voice.turn":
            outcomes[str(record.get("outcome", "unknown"))] += 1
        elif name == "voice.units":
            listened_ms += duration or 0.0
            spoken_chars += int(_number(record.get("count")) or 0)

    return {
        "latencies": latencies,
        "outcomes": outcomes,
        "listened_ms": listened_ms,
        "spoken_chars": spoken_chars,
    }


def build_report(lines: Iterable[str], prices: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The summary as plain data, for the renderer and for tests."""
    raw = collect(lines)
    turns = sum(raw["outcomes"].values())

    latency: dict[str, Any] = {}
    for event, _ in LATENCY_EVENTS:
        values = sorted(raw["latencies"][event])
        if values:
            latency[event] = {
                "count": len(values),
                **{f"p{pct}": percentile(values, pct) for pct in PERCENTILES},
                "max": values[-1],
            }

    return {
        "turns": turns,
        "outcomes": dict(raw["outcomes"]),
        "latency": latency,
        "listened_seconds": round(raw["listened_ms"] / 1000, 1),
        "spoken_characters": raw["spoken_chars"],
        "cost": _cost(raw, turns, prices or {}),
    }


def _cost(raw: Mapping[str, Any], turns: int, prices: Mapping[str, Any]) -> dict[str, Any] | None:
    stt = _number(prices.get("stt_per_hour"))
    tts = _number(prices.get("tts_per_1k_chars"))
    if (stt is None and tts is None) or turns == 0:
        return None

    stt_cost = (raw["listened_ms"] / 3_600_000) * stt if stt is not None else None
    tts_cost = (raw["spoken_chars"] / 1000) * tts if tts is not None else None
    total = (stt_cost or 0.0) + (tts_cost or 0.0)
    return {
        "currency": str(prices.get("currency", "")),
        "stt": stt_cost,
        "tts": tts_cost,
        "total": total,
        "per_turn": total / turns,
        "per_1000_turns": total / turns * 1000,
    }


def render(report: Mapping[str, Any]) -> str:
    """The summary as text for a person."""
    out: list[str] = ["Pulse hangmérés — összegzés", ""]
    turns = report["turns"]
    if turns == 0:
        out.append("Nem találtam hangköröket a naplóban (voice.turn események).")
        out.append("Ellenőrizd, hogy a napló a mérést tartalmazó verzió futásából való-e.")
        out += ["", NOTE]
        return "\n".join(out)

    parts = ", ".join(f"{name}: {count}" for name, count in sorted(report["outcomes"].items()))
    out.append(f"Körök száma: {turns} ({parts})")
    out += ["", "Késleltetés (ms) — p50 / p90 / p95 / max"]
    for event, label in LATENCY_EVENTS:
        row = report["latency"].get(event)
        if row is None:
            out.append(f"  {label}: nincs adat")
            continue
        out.append(
            f"  {label}: {row['p50']:.0f} / {row['p90']:.0f} / {row['p95']:.0f} / "
            f"{row['max']:.0f}   (n={row['count']})"
        )

    out += [
        "",
        "Felhasznált egységek",
        f"  meghallgatott beszéd: {report['listened_seconds']} mp",
        f"  kimondott válasz: {report['spoken_characters']} karakter",
    ]

    cost = report["cost"]
    out.append("")
    if cost is None:
        out.append("Költség: nincs árfájl megadva (--prices arak.json), ezért nem számolok.")
    else:
        unit = f" {cost['currency']}".rstrip()
        out.append("Költség (beszédfelismerés + beszédszintézis)")
        if cost["stt"] is not None:
            out.append(f"  beszédfelismerés: {cost['stt']:.4f}{unit}")
        if cost["tts"] is not None:
            out.append(f"  beszédszintézis: {cost['tts']:.4f}{unit}")
        out.append(f"  kör átlagosan: {cost['per_turn']:.5f}{unit}")
        out.append(f"  ezer körre: {cost['per_1000_turns']:.2f}{unit}")
    out += ["", NOTE]
    return "\n".join(out)


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pulse hangmérés összegzése naplófájlból.")
    parser.add_argument("log", help="a naplófájl (pl. railway logs > naplo.txt)")
    parser.add_argument("--prices", help="opcionális árfájl (JSON)")
    parser.add_argument("--json", action="store_true", help="géppel olvasható kimenet")
    args = parser.parse_args(argv)

    prices: dict[str, Any] = {}
    if args.prices:
        with open(args.prices, encoding="utf-8") as handle:
            loaded = json.load(handle)
        if not isinstance(loaded, dict):
            print("Az árfájlnak JSON objektumnak kell lennie.", file=sys.stderr)
            return 2
        prices = loaded

    with open(args.log, encoding="utf-8", errors="replace") as handle:
        report = build_report(handle, prices)

    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render(report))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

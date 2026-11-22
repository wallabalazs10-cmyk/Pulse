"""The voice measurement report: log lines in, numbers out.

Pure standard library, so these run with nothing but the file under test.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.telemetry import voice_report
from app.telemetry.voice_report import build_report, parse_line, percentile, render


def line(message: str, **fields: object) -> str:
    return json.dumps({"level": "INFO", "logger": "pulse-api", "message": message, **fields})


def turn_lines(first_audio: float, total: float, outcome: str = "completed") -> list[str]:
    return [
        line("voice.first_text", duration_ms=first_audio / 2),
        line("voice.reply_text", duration_ms=first_audio * 0.8),
        line("voice.first_audio", duration_ms=first_audio),
        line("voice.turn", duration_ms=total, outcome=outcome),
        line("voice.units", duration_ms=2000.0, count=100),
    ]


def test_a_line_with_a_platform_prefix_still_parses() -> None:
    record = parse_line('2026-10-21T10:00:00Z [inf] {"message": "voice.turn", "duration_ms": 5}')

    assert record == {"message": "voice.turn", "duration_ms": 5}


def test_lines_that_are_not_json_objects_are_skipped() -> None:
    assert parse_line("plain text") is None
    assert parse_line("{broken") is None
    assert parse_line("[1, 2]") is None
    assert parse_line("prefix [1, 2]") is None


def test_percentiles_are_nearest_rank() -> None:
    values = [float(n) for n in range(1, 101)]

    assert percentile(values, 50) == 50.0
    assert percentile(values, 90) == 90.0
    assert percentile(values, 95) == 95.0
    assert percentile([7.0], 95) == 7.0


def test_the_report_summarises_latency_outcomes_and_units() -> None:
    lines = [
        *turn_lines(1000, 3000),
        *turn_lines(2000, 4000),
        *turn_lines(3000, 5000, outcome="interrupted"),
    ]

    report = build_report(lines)

    assert report["turns"] == 3
    assert report["outcomes"] == {"completed": 2, "interrupted": 1}
    assert report["latency"]["voice.first_audio"]["p50"] == 2000.0
    assert report["latency"]["voice.first_audio"]["max"] == 3000.0
    assert report["latency"]["voice.turn"]["count"] == 3
    assert report["listened_seconds"] == 6.0
    assert report["spoken_characters"] == 300


def test_other_log_lines_are_ignored() -> None:
    lines = [
        line("document.scan_read", count=3),
        line("something.else", duration_ms=1.0),
        "garbage",
        *turn_lines(1000, 3000),
    ]

    assert build_report(lines)["turns"] == 1


def test_a_nonsense_duration_is_not_counted() -> None:
    lines = [line("voice.first_audio", duration_ms="fast"), line("voice.turn", outcome="completed")]

    report = build_report(lines)

    assert "voice.first_audio" not in report["latency"]
    assert report["turns"] == 1


def test_cost_is_computed_only_from_the_prices_the_owner_supplies() -> None:
    lines = [
        line("voice.turn", duration_ms=1.0, outcome="completed"),
        line("voice.units", duration_ms=3_600_000.0, count=1000),
    ]
    prices = {"currency": "USD", "stt_per_hour": 0.5, "tts_per_1k_chars": 0.25}

    cost = build_report(lines, prices)["cost"]

    assert cost["stt"] == 0.5
    assert cost["tts"] == 0.25
    assert cost["total"] == 0.75
    assert cost["per_turn"] == 0.75
    assert cost["per_1000_turns"] == 750.0


def test_without_prices_there_is_no_cost_and_no_invented_one() -> None:
    report = build_report(turn_lines(1000, 3000))

    assert report["cost"] is None
    assert "nincs árfájl" in render(report)


def test_one_missing_price_still_reports_the_other() -> None:
    lines = turn_lines(1000, 3000)

    cost = build_report(lines, {"tts_per_1k_chars": 1.0})["cost"]

    assert cost["stt"] is None
    assert cost["tts"] == 0.1


def test_an_empty_log_says_so_instead_of_printing_zeros() -> None:
    text = render(build_report([]))

    assert "Nem találtam" in text


def test_the_text_states_what_the_numbers_leave_out() -> None:
    text = render(build_report(turn_lines(1000, 3000)))

    assert "nyelvi modell" in text
    assert "befejezte-e a beszédet" in text


def test_the_command_line_reads_a_file_and_a_price_file(tmp_path: Path, capsys: object) -> None:
    log = tmp_path / "naplo.txt"
    log.write_text("\n".join(turn_lines(1000, 3000)), encoding="utf-8")
    prices = tmp_path / "arak.json"
    prices.write_text(json.dumps({"stt_per_hour": 1.0}), encoding="utf-8")

    code = voice_report.main([str(log), "--prices", str(prices)])

    assert code == 0
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "Körök száma: 1" in out
    assert "beszédfelismerés" in out


def test_the_json_output_is_machine_readable(tmp_path: Path, capsys: object) -> None:
    log = tmp_path / "naplo.txt"
    log.write_text("\n".join(turn_lines(1000, 3000)), encoding="utf-8")

    voice_report.main([str(log), "--json"])

    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert json.loads(out)["turns"] == 1

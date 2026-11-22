"""Diagnostic probe: what does the speech recogniser really send back? Not part of the product.

Run from ``services\\pulse_api`` with the project venv and the API's own ``.env``
(the keys are read the same way the API reads them and are never printed):

    .venv\\Scripts\\python.exe ..\\..\\scripts\\probe_stt_messages.py [--voice-id HANG_AZONOSITO]

``--voice-id`` is only needed when ``VOICE_TTS_VOICE_ID`` is empty in the local
``.env`` (it is an identifier, not a credential; the deployed server has it).

It makes four short test sentences (three Hungarian, one English) with the speech
synthesiser, plays each one into the realtime recogniser, and prints every
message the recogniser sends back: its type, its field names, its language code
and the recognised text. Each sentence is tried three ways, all with language
detection on:

  1. no hint,
  2. hint "Hungarian first, English second" (the interpreter set up as Hungarian
     speaker with an English partner),
  3. hint "English first, Hungarian second" (the same device, the other speaker).

What it answers: whether a language code arrives at all, in what form (``hu`` or
``hun``), whether the "with timestamps" message replaces the plain final message
or comes in addition to it (which decides whether a sentence could be handled
twice), and whether the hint is accepted. Clean synthetic speech says nothing
about accuracy on a real voice -- this probe is for the message format only.

``--switching`` runs a different test: seven Hungarian and English sentences, in the
order they went wrong on a phone, played into ONE connection, in four ways of
connecting (scribe_v2 without and with the language hint, scribe_v3_live with its
multilingual mode, without a hint, and with the hint in both orders; ``--cases EF``
runs only some of them). Each sentence is printed with the language
that was expected next to the one the recogniser reported.

Costs a few cents at most: twelve short connections and four short syntheses.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "services" / "pulse_api"))

SAMPLE_RATE = 16_000
#: 100 ms of 16-bit mono audio.
CHUNK_BYTES = SAMPLE_RATE * 2 // 10
#: Silence after the sentence, so the recogniser's own pause detection ends it.
TRAILING_SILENCE_SECONDS = 2.0
#: How long to keep listening after the last audio has been sent.
LISTEN_SECONDS = 6.0

SENTENCES = (
    ("hu", "en", "Szia, merre találom a következő boltot?"),
    ("en", "hu", "Hi, where is the next shop?"),
    # Short Hungarian is where detection went wrong on a real voice (as Russian).
    ("hu", "en", "Köszönöm szépen."),
    ("hu", "en", "Merre van a bolt?"),
)


#: One conversation, as it went wrong on the phone: Hungarian and English taking
#: turns on a single connection. (language, sentence)
SWITCHING = (
    ("hu", "Szia, mit gondolsz?"),
    ("en", "Hi, what do you think?"),
    ("hu", "Szia, te mit gondolsz?"),
    ("en", "Hi, how are you?"),
    ("hu", "Köszönöm szépen."),
    ("hu", "Merre van a bolt?"),
    ("en", "Where is the next shop?"),
)
#: Silence between the sentences, long enough for the recogniser's own pause detection.
PAUSE_SECONDS = 2.5

#: The ways to connect for the switching test, as (label, extra query parameters).
SWITCHING_CASES: tuple[tuple[str, dict[str, Any]], ...] = (
    (
        "A. scribe_v2_realtime, nyelvfelismerés, javaslat nélkül",
        {"include_language_detection": "true"},
    ),
    (
        "B. scribe_v2_realtime, javaslat: magyar + angol (mai beállítás)",
        {
            "include_language_detection": "true",
            "language_code": "hu",
            "secondary_languages": ["en"],
        },
    ),
    (
        "C. scribe_v3_live, többnyelvű mód (multilang_mode)",
        {"model_id": "scribe_v3_live", "multilang_mode": "true"},
    ),
    (
        "D. scribe_v3_live, nyelvfelismerés, javaslat nélkül",
        {"model_id": "scribe_v3_live", "include_language_detection": "true"},
    ),
    (
        "E. scribe_v3_live, javaslat: magyar + angol",
        {
            "model_id": "scribe_v3_live",
            "include_language_detection": "true",
            "language_code": "hu",
            "secondary_languages": ["en"],
        },
    ),
    (
        "F. scribe_v3_live, javaslat: angol + magyar",
        {
            "model_id": "scribe_v3_live",
            "include_language_detection": "true",
            "language_code": "en",
            "secondary_languages": ["hu"],
        },
    ),
)


def connection_cases(language: str, other: str) -> tuple[tuple[str, dict[str, Any]], ...]:
    """The ways to connect, as (label, extra query parameters).

    The hints are what the interpreter knows when it opens the connection: the
    speaker's own language and the partner's. Both directions are tried on every
    sentence, because the person holding the phone speaks either language. Only
    the hint that names the sentence's own language is expected to help; the
    other one shows whether a wrong hint ruins a correct detection.
    """
    del language, other  # the hints below are fixed, whatever the sentence is
    return (
        ("1. nyelvfelismerés, javaslat nélkül", {"include_language_detection": "true"}),
        (
            "2. javaslat: magyar elsődleges, angol másodlagos",
            {
                "include_language_detection": "true",
                "language_code": "hu",
                "secondary_languages": ["en"],
            },
        ),
        (
            "3. javaslat: angol elsődleges, magyar másodlagos",
            {
                "include_language_detection": "true",
                "language_code": "en",
                "secondary_languages": ["hu"],
            },
        ),
    )


def describe(raw: str | bytes) -> str:
    """One recogniser message as a single readable line. Never raises."""
    try:
        message = json.loads(raw)
    except (TypeError, ValueError):
        return "  (nem JSON üzenet)"
    if not isinstance(message, dict):
        return "  (nem objektum)"

    kind = message.get("message_type", "?")
    fields = sorted(k for k in message if k != "message_type")
    parts = [f"  {kind}", f"mezők={fields}"]

    if "language_code" in message:
        parts.append(f"language_code={message['language_code']!r}")
    config = message.get("config")
    if isinstance(config, dict) and "language_code" in config:
        parts.append(f"config.language_code={config['language_code']!r}")
    if isinstance(message.get("text"), str):
        parts.append(f"szöveg={message['text']!r}")
    for key in ("error", "message"):
        if isinstance(message.get(key), str):
            parts.append(f"{key}={message[key][:200]!r}")
    return "  ".join(parts)


def message_types(raws: list[str | bytes]) -> list[str]:
    types: list[str] = []
    for raw in raws:
        try:
            message = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(message, dict):
            types.append(str(message.get("message_type", "?")))
    return types


def final_results(raws: list[str | bytes]) -> str:
    """Language code and text of every plain final message, on one line."""
    found: list[str] = []
    for raw in raws:
        try:
            message = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(message, dict) and message.get("message_type") == "committed_transcript":
            code = message.get("language_code")
            found.append(f"[{code}] {message.get('text')!r}")
    return "  VÉGLEGES: " + (" | ".join(found) if found else "(nem jött végleges szöveg)")


def final_sentences(raws: list[str | bytes]) -> list[tuple[str | None, str]]:
    """(language code, text) of every finished sentence, in order.

    The "with timestamps" message carries the language; the plain one does not.
    A model that sends only the plain one is read from that.
    """
    stamped: list[tuple[str | None, str]] = []
    plain: list[tuple[str | None, str]] = []
    for raw in raws:
        try:
            message = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(message, dict) or not isinstance(message.get("text"), str):
            continue
        kind = message.get("message_type")
        entry = (message.get("language_code"), message["text"])
        if kind == "committed_transcript_with_timestamps":
            stamped.append(entry)
        elif kind == "committed_transcript":
            plain.append(entry)
    return stamped or plain


def summarise(raws: list[str | bytes]) -> str:
    types = message_types(raws)
    plain = types.count("committed_transcript")
    stamped = types.count("committed_transcript_with_timestamps")
    return (
        f"  összesítés: committed_transcript={plain}, "
        f"committed_transcript_with_timestamps={stamped}, "
        f"partial_transcript={types.count('partial_transcript')}"
    )


async def synthesise(text: str, language: str, voice_id: str | None = None) -> bytes:
    from app.common.config import get_settings
    from app.voice.providers.elevenlabs_tts import ElevenLabsTTSProvider

    settings = get_settings()
    if voice_id:
        settings = settings.model_copy(update={"voice_tts_voice_id": voice_id.strip()})
    provider = ElevenLabsTTSProvider(settings)
    return b"".join([chunk async for chunk in provider.synthesize(text, language)])


async def listen(extra: dict[str, Any], pcm: bytes) -> list[str | bytes]:
    """Play ``pcm`` into the recogniser and return every raw message it sent."""
    import websockets
    from app.common.config import get_settings
    from app.voice.providers.elevenlabs_stt import MSG_INPUT_AUDIO, STT_ENDPOINT
    from websockets.exceptions import ConnectionClosed

    settings = get_settings()
    key = settings.voice_stt_api_key.get_secret_value() if settings.voice_stt_api_key else ""
    if not key:
        raise SystemExit("Nincs VOICE_STT_API_KEY a beállításokban.")

    query: dict[str, Any] = {
        "model_id": settings.voice_stt_model.strip() or "scribe_v2_realtime",
        "commit_strategy": "vad",
        "sample_rate": str(SAMPLE_RATE),
        "audio_format": f"pcm_{SAMPLE_RATE}",
        **extra,
    }
    url = STT_ENDPOINT + "?" + urlencode(query, doseq=True)

    received: list[str | bytes] = []
    socket = await asyncio.wait_for(
        websockets.connect(url, additional_headers={"xi-api-key": key}), timeout=15
    )
    try:

        async def read() -> None:
            try:
                while True:
                    received.append(await socket.recv())
            except ConnectionClosed:
                return

        reader = asyncio.ensure_future(read())
        audio = pcm + b"\x00" * int(SAMPLE_RATE * 2 * TRAILING_SILENCE_SECONDS)
        for start in range(0, len(audio), CHUNK_BYTES):
            frame = audio[start : start + CHUNK_BYTES]
            await socket.send(
                json.dumps(
                    {
                        "message_type": MSG_INPUT_AUDIO,
                        "audio_base_64": base64.b64encode(frame).decode("ascii"),
                    }
                )
            )
            await asyncio.sleep(0.05)
        await asyncio.sleep(LISTEN_SECONDS)
        reader.cancel()
    finally:
        await socket.close()
    return received


def explain_failure(error: Exception) -> str:
    """The reason a voice call failed, from the error's own fields. Never a secret."""
    unavailability = getattr(error, "unavailability", None)
    if unavailability is None:
        return type(error).__name__
    return f"{unavailability.reason.value}: {unavailability.detail}"


async def main_switching(voice_id: str | None, only: str = "") -> int:
    """The whole conversation on one connection, in each of the ways to connect."""
    silence = b"\x00" * int(SAMPLE_RATE * 2 * PAUSE_SECONDS)
    parts: list[bytes] = []
    for language, text in SWITCHING:
        try:
            parts.append(await synthesise(text, language, voice_id))
        except Exception as error:  # the message must never carry a secret
            print(f"A hangszintézis nem sikerült: {explain_failure(error)}")
            return 1
    pcm = silence.join(parts)
    print(f"Egy beszélgetés, {len(SWITCHING)} mondat, {len(pcm) / (SAMPLE_RATE * 2):.0f} mp hang.")

    for label, extra in SWITCHING_CASES:
        if only and label[0] not in only.upper():
            continue
        print(f"\n--- {label}")
        try:
            raws = await listen(extra, pcm)
        except SystemExit:
            raise
        except Exception as error:
            status = getattr(getattr(error, "response", None), "status_code", None)
            detail = f" (HTTP {status})" if status else ""
            print(f"  A kapcsolat nem sikerült: {type(error).__name__}{detail}")
            continue

        # Anything that is not a transcript: errors, refusals, unknown messages.
        for raw in raws:
            line = describe(raw)
            if not any(k in line for k in ("partial_transcript", "committed_transcript")):
                print(line)

        got = final_sentences(raws)
        wrong = 0
        for index, (expected_language, text) in enumerate(SWITCHING):
            if index < len(got):
                code, heard = got[index]
                ok = code == expected_language
                wrong += 0 if ok else 1
                mark = "ok" if ok else "NYELV ELTÉR"
                print(f"  {index + 1}. várt [{expected_language}] {text!r}")
                print(f"     kapott [{code}] {heard!r}   {mark}")
            else:
                wrong += 1
                print(f"  {index + 1}. várt [{expected_language}] {text!r}")
                print("     kapott: semmi   HIÁNYZIK")
        extra_count = max(0, len(got) - len(SWITCHING))
        print(
            f"  összesítés: {len(SWITCHING) - wrong}/{len(SWITCHING)} rendben, "
            f"{extra_count} többlet mondat"
        )
    print("\nKész. Másold be az egész kimenetet.")
    return 0


async def main(voice_id: str | None) -> int:
    for language, other, text in SENTENCES:
        print(f"\n=== Próbamondat ({language}): {text}")
        try:
            pcm = await synthesise(text, language, voice_id)
        except Exception as error:  # the message must never carry a secret
            print(f"  A hangszintézis nem sikerült: {explain_failure(error)}")
            if "NOT_CONFIGURED" in explain_failure(error):
                print(
                    "  Valószínűleg üres a VOICE_TTS_VOICE_ID a helyi .env-ben. Add meg a "
                    "--voice-id kapcsolóval (a hang azonosítója, nem titkos kulcs)."
                )
            return 1
        print(f"  hang: {len(pcm) / (SAMPLE_RATE * 2):.1f} mp")

        for label, extra in connection_cases(language, other):
            print(f"\n--- {label}")
            try:
                raws = await listen(extra, pcm)
            except SystemExit:
                raise
            except Exception as error:
                status = getattr(getattr(error, "response", None), "status_code", None)
                detail = f" (HTTP {status})" if status else ""
                print(f"  A kapcsolat nem sikerült: {type(error).__name__}{detail}")
                continue
            for raw in raws:
                print(describe(raw))
            print(summarise(raws))
            print(final_results(raws))
    print("\nKész. Másold be az egész kimenetet.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Mérő próba a beszédfelismerő üzeneteihez.")
    parser.add_argument("--voice-id", default=None, help="a hangszintézis hangjának azonosítója")
    parser.add_argument(
        "--switching",
        action="store_true",
        help="egy beszélgetés magyar és angol mondatokkal egy kapcsolaton, négy beállítással",
    )
    parser.add_argument(
        "--cases",
        default="",
        help="a váltós próbánál csak ezek a betűjelű beállítások, pl. EF",
    )
    arguments = parser.parse_args()
    if arguments.switching:
        raise SystemExit(asyncio.run(main_switching(arguments.voice_id, arguments.cases)))
    raise SystemExit(asyncio.run(main(arguments.voice_id)))

"""Diagnostic probes for Pulse's intent extraction. Not part of the product.

Two small tools, both run from ``services\\pulse_api`` with the project venv
and the API's own ``.env`` (the key is read the same way the API reads it and
is never printed):

    .venv\\Scripts\\python.exe ..\\..\\scripts\\probe_extraction.py raw [--car-mode] [--local-time] [--times N] "Hívd fel a főnökömet"
        Shows what the model itself returned for each sentence (its structured
        answer, first attempt only, no retry) and what Pulse made of it. For
        finding out *why* a sentence was misunderstood. One model call per
        sentence and repetition. ``--car-mode`` asks as car mode does (the car
        prompt and schema) and reads the answer the same way. ``--local-time``
        puts the person's date and time ahead of the sentence, as the live
        service does for every request.

    .venv\\Scripts\\python.exe ..\\..\\scripts\\probe_extraction.py baseline [eval options]
        Runs the normal command evaluation with the extraction as it was before
        the language and robustness fixes: the old prompt, no pronoun guard, no
        unwrapping of nested answers and a single attempt per sentence. The
        same sentences can then be scored before and after on the same day and
        model. Takes the same options as eval_commands.py (--cases, --lang,
        --repeat, --out ...).
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import eval_commands  # noqa: E402
from app.common.config import get_settings  # noqa: E402
from app.conversation import extraction  # noqa: E402
from app.model_gateway.contracts import Message, ModelRequest  # noqa: E402
from app.model_gateway.gateway import build_gateway  # noqa: E402

#: The two pieces of prompt text the language fixes added: (start, end) markers.
ADDED_PROMPT_TEXT = (
    (" Spoken Hungarian uses imperatives and case endings", "never a call."),
    (" People mix languages in one sentence", "opening its app."),
)


def baseline_prompt(current: str) -> str:
    """The extraction prompt without the text the language fixes added."""
    text = current
    for start_marker, end_marker in ADDED_PROMPT_TEXT:
        start = text.find(start_marker)
        end = text.find(end_marker, start)
        if start < 0 or end < 0:
            raise SystemExit("A prompt szerkezete megváltozott, az alapállapot nem állítható elő.")
        text = text[:start] + text[end + len(end_marker) :]
    return text


async def show_raw(
    sentences: list[str], times: int = 1, car_mode: bool = False, local_time: bool = False
) -> int:
    gateway = build_gateway(get_settings())
    for text in (s for s in sentences for _ in range(times)):
        request = ModelRequest(
            messages=(
                Message(
                    role="user",
                    content=extraction._with_local_time(text, datetime.now().astimezone())
                    if local_time
                    else text,
                ),
            ),
            system=extraction.EXTRACTION_PROMPT
            + (extraction.CAR_PROMPT_ADDENDUM if car_mode else ""),
            max_tokens=extraction.MAX_EXTRACTION_TOKENS,
            requires_structured_output=True,
        )
        print(f"Mondat: {text}")
        schema = extraction.INTENT_SCHEMA_CAR if car_mode else extraction.INTENT_SCHEMA
        try:
            document = await gateway.structured_output(request, schema)
        except Exception as error:  # the message must never carry a secret
            print(f"  A modell nem válaszolt: {type(error).__name__}\n")
            continue
        print("  A modell válasza (első kísérlet):")
        for line in json.dumps(document, ensure_ascii=False, indent=2).splitlines():
            print("    " + line)
        classification = extraction._classification_from(document)
        if classification is None:
            print("  Pulse ebből: használhatatlan válasz, ilyenkor újrakérdezné a modellt\n")
            continue
        wrapped = "  (kibontva a beágyazásból)" if classification is not document else ""
        intent = extraction._intent_from(
            classification, extraction.default_intent(text), car_mode=car_mode
        )
        kinds = [str(t) for t in intent.request_types]
        entities = [(e.kind, e.value) for e in intent.entities]
        print(f"  Pulse ebből: {kinds} {entities}{wrapped}\n")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "raw":
        rest = argv[1:]
        times = 1
        car_mode = False
        local_time = False
        while rest and rest[0] in ("--car-mode", "--local-time"):
            if rest[0] == "--car-mode":
                car_mode = True
            else:
                local_time = True
            rest = rest[1:]
        if rest and rest[0] == "--times" and len(rest) >= 3 and rest[1].isdigit():
            times, rest = max(1, int(rest[1])), rest[2:]
        return asyncio.run(show_raw(rest, times, car_mode, local_time))
    if argv and argv[0] == "baseline":
        extraction.EXTRACTION_PROMPT = baseline_prompt(extraction.EXTRACTION_PROMPT)
        extraction._names_only_a_pronoun = lambda raw: False
        extraction.MAX_EXTRACTION_ATTEMPTS = 1
        extraction._classification_from = lambda document: (
            document if isinstance(document, dict) else None
        )
        print(
            "ALAPÁLLAPOT: a javítás előtti prompt, névmás-védelem, kibontás és "
            "újrapróbálkozás nélkül.\n"
        )
        sys.argv = ["eval_commands.py", *argv[1:]]
        return eval_commands.main()
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

"""Car mode: the in-vehicle voice assistant's cabin controls.

No network and no model: a fake gateway returns whatever a test scripts. The rules
under test:

* the cabin controls exist only in car mode -- the ordinary schema and prompt do not
  carry them, and a document that carries one anyway is ignored outside car mode;
* every value is checked where the request is built, whatever the model wrote;
* a cabin control wins over a call the model also proposed, so a word that means both
  a car part and a person or a bank (Portuguese "banco") is never heard as a call;
* the car-mode schema still fits strict mode's limit of 24 optional parameters.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import uuid4

import pytest
from app.brain.intent import (
    CAR_ACTIONS,
    DEVICE_ACTION_KIND,
    DEVICE_DELTA_KIND,
    DEVICE_SEAT_KIND,
    DEVICE_STATE_KIND,
    DEVICE_TARGET_KIND,
    DEVICE_TEMPERATURE_KIND,
    DEVICE_WINDOW_KIND,
    ExecutionContext,
    RequestType,
)
from app.brain.orchestrator import DeviceRequest, _car_request
from app.conversation import extraction as extraction_module
from app.conversation.extraction import (
    CAR_PROMPT_ADDENDUM,
    EXTRACTION_PROMPT,
    INTENT_SCHEMA,
    INTENT_SCHEMA_CAR,
    ModelIntentExtractor,
    default_intent,
)
from app.model_gateway.contracts import ModelRequest


class FakeGateway:
    """Returns a scripted document and remembers what it was asked."""

    def __init__(self, document: Any) -> None:
        self.document = document
        self.request: ModelRequest | None = None
        self.schema: dict[str, Any] | None = None

    async def structured_output(
        self, request: ModelRequest, schema: dict[str, Any]
    ) -> dict[str, Any]:
        self.request = request
        self.schema = schema
        return cast(dict[str, Any], self.document)


def _context(*, car_mode: bool) -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=uuid4(), car_mode=car_mode)


def _vehicle_document(**fields: str) -> dict[str, Any]:
    vehicle = {
        "kind": "car_climate_set",
        "temperature": "",
        "delta": "",
        "seat": "",
        "window": "",
        "target": "",
        "state": "",
    }
    vehicle.update(fields)
    return {"request_types": ["ACTION"], "confidence": "HIGH", "vehicle": vehicle}


def _optional_parameters(schema: dict[str, Any]) -> list[str]:
    found: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object":
                required = node.get("required", [])
                found.extend(n for n in node.get("properties", {}) if n not in required)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    return found


# ---------------------------------------------------------------------------
# What exists
# ---------------------------------------------------------------------------
def test_the_car_actions_are_the_eight_the_command_set_names() -> None:
    assert CAR_ACTIONS == {
        "car_climate_set",
        "car_climate_adjust",
        "car_fan_adjust",
        "car_seat_heat",
        "car_defrost",
        "car_window",
        "car_volume_adjust",
        "car_ac_power",
    }


def test_no_safety_system_has_an_action() -> None:
    names = " ".join(sorted(CAR_ACTIONS))
    for forbidden in ("airbag", "esp", "brake", "engine", "steering", "traction"):
        assert forbidden not in names


# ---------------------------------------------------------------------------
# The schema and the prompt
# ---------------------------------------------------------------------------
def test_the_ordinary_schema_and_prompt_do_not_carry_the_cabin_controls() -> None:
    assert "vehicle" not in INTENT_SCHEMA["properties"]
    assert "car_climate_set" not in EXTRACTION_PROMPT
    assert "vehicle" in INTENT_SCHEMA_CAR["properties"]
    assert "car_climate_set" in CAR_PROMPT_ADDENDUM


def test_the_car_schema_fits_strict_modes_optional_parameter_limit() -> None:
    assert len(_optional_parameters(INTENT_SCHEMA)) <= 24
    assert len(_optional_parameters(INTENT_SCHEMA_CAR)) <= 24


def test_every_vehicle_field_is_required_and_the_object_is_closed() -> None:
    vehicle = INTENT_SCHEMA_CAR["properties"]["vehicle"]
    assert vehicle["additionalProperties"] is False
    assert set(vehicle["required"]) == set(vehicle["properties"])
    assert set(vehicle["properties"]["kind"]["enum"]) == CAR_ACTIONS


def test_the_ordinary_schema_is_not_changed_by_building_the_car_one() -> None:
    assert "required" not in INTENT_SCHEMA["properties"]["clock"]
    assert "required" not in INTENT_SCHEMA["properties"]["communication"]


# ---------------------------------------------------------------------------
# The extractor
# ---------------------------------------------------------------------------
async def test_car_mode_asks_with_the_car_prompt_and_schema() -> None:
    gateway = FakeGateway(_vehicle_document(temperature="22"))
    extractor = ModelIntentExtractor(gateway)  # type: ignore[arg-type]

    intent = await extractor.extract("Állítsd 22 fokra.", _context(car_mode=True))

    assert gateway.schema is INTENT_SCHEMA_CAR
    assert gateway.request is not None
    assert gateway.request.system == EXTRACTION_PROMPT + CAR_PROMPT_ADDENDUM
    assert RequestType.ACTION in intent.request_types
    values = {e.kind: e.value for e in intent.entities}
    assert values == {DEVICE_ACTION_KIND: "car_climate_set", DEVICE_TEMPERATURE_KIND: "22"}


async def test_the_ordinary_mode_keeps_the_ordinary_prompt_and_schema() -> None:
    gateway = FakeGateway(_vehicle_document(temperature="22"))
    extractor = ModelIntentExtractor(gateway)  # type: ignore[arg-type]

    intent = await extractor.extract("Állítsd 22 fokra.", _context(car_mode=False))

    assert gateway.schema is INTENT_SCHEMA
    assert gateway.request is not None
    assert gateway.request.system == EXTRACTION_PROMPT
    # The model sent a vehicle object it was never offered: it is ignored.
    assert not [e for e in intent.entities if e.value in CAR_ACTIONS]


def test_a_vehicle_object_outside_car_mode_is_ignored() -> None:
    fallback = default_intent("Állítsd 22 fokra.")
    document = _vehicle_document(temperature="22")

    intent = extraction_module._intent_from(document, fallback)

    assert not [e for e in intent.entities if e.value in CAR_ACTIONS]


def test_an_unknown_vehicle_kind_is_dropped() -> None:
    fallback = default_intent("Nyisd ki a csomagtartót.")
    document = _vehicle_document(kind="car_open_boot")

    intent = extraction_module._intent_from(document, fallback, car_mode=True)

    assert not intent.entities


def test_only_the_fields_the_kind_uses_are_forwarded() -> None:
    fallback = default_intent("Kapcsold be az ülésfűtést.")
    document = _vehicle_document(
        kind="car_seat_heat", seat="driver", state="on", temperature="99", target="rear"
    )

    intent = extraction_module._intent_from(document, fallback, car_mode=True)

    values = {e.kind: e.value for e in intent.entities}
    assert values == {
        DEVICE_ACTION_KIND: "car_seat_heat",
        DEVICE_SEAT_KIND: "driver",
        DEVICE_STATE_KIND: "on",
    }


def test_a_cabin_control_wins_over_a_call_the_model_also_proposed() -> None:
    """"Liga o aquecimento do meu banco": turn on the seat heating, not call the bank."""
    fallback = default_intent("Liga o aquecimento do meu banco.")
    document = _vehicle_document(kind="car_seat_heat", seat="driver", state="on")
    document["request_types"] = ["ACTION", "COMMUNICATION"]
    document["communication"] = {"kind": "call", "contact": "banco"}

    intent = extraction_module._intent_from(document, fallback, car_mode=True)

    assert RequestType.COMMUNICATION not in intent.request_types
    values = {e.kind: e.value for e in intent.entities}
    assert values[DEVICE_ACTION_KIND] == "car_seat_heat"


# ---------------------------------------------------------------------------
# The request the vehicle is handed
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("action", "values", "arguments"),
    [
        ("car_climate_set", {DEVICE_TEMPERATURE_KIND: "22"}, {"temperature": "22"}),
        ("car_climate_set", {DEVICE_TEMPERATURE_KIND: "19.5"}, {"temperature": "19.5"}),
        ("car_climate_adjust", {DEVICE_DELTA_KIND: "+1"}, {"delta": "+1"}),
        ("car_climate_adjust", {DEVICE_DELTA_KIND: "-2"}, {"delta": "-2"}),
        ("car_climate_adjust", {DEVICE_DELTA_KIND: "3"}, {"delta": "+3"}),
        ("car_fan_adjust", {DEVICE_DELTA_KIND: "+1"}, {"delta": "+1"}),
        ("car_volume_adjust", {DEVICE_DELTA_KIND: "-1"}, {"delta": "-1"}),
        (
            "car_seat_heat",
            {DEVICE_SEAT_KIND: "driver", DEVICE_STATE_KIND: "on"},
            {"seat": "driver", "state": "on"},
        ),
        ("car_defrost", {DEVICE_TARGET_KIND: "rear"}, {"target": "rear"}),
        (
            "car_window",
            {DEVICE_WINDOW_KIND: "all", DEVICE_STATE_KIND: "open"},
            {"window": "all", "state": "open"},
        ),
        ("car_ac_power", {DEVICE_STATE_KIND: "off"}, {"state": "off"}),
    ],
)
def test_a_complete_cabin_control_becomes_a_request_without_confirmation(
    action: str, values: dict[str, str], arguments: dict[str, str]
) -> None:
    request = _car_request(action, values)

    assert request is not None
    assert request.action == action
    assert request.arguments == arguments
    assert request.requires_confirmation is False


@pytest.mark.parametrize(
    ("action", "values"),
    [
        ("car_climate_set", {DEVICE_TEMPERATURE_KIND: "35"}),
        ("car_climate_set", {DEVICE_TEMPERATURE_KIND: "5"}),
        ("car_climate_set", {DEVICE_TEMPERATURE_KIND: "nan"}),
        ("car_climate_set", {DEVICE_TEMPERATURE_KIND: "warm"}),
        ("car_climate_set", {}),
        ("car_climate_adjust", {DEVICE_DELTA_KIND: "+9"}),
        ("car_climate_adjust", {DEVICE_DELTA_KIND: "--1"}),
        ("car_climate_adjust", {DEVICE_DELTA_KIND: "0"}),
        ("car_climate_adjust", {DEVICE_DELTA_KIND: ""}),
        ("car_seat_heat", {DEVICE_SEAT_KIND: "back", DEVICE_STATE_KIND: "on"}),
        ("car_seat_heat", {DEVICE_SEAT_KIND: "driver"}),
        ("car_defrost", {DEVICE_TARGET_KIND: "side"}),
        ("car_window", {DEVICE_WINDOW_KIND: "boot", DEVICE_STATE_KIND: "open"}),
        ("car_window", {DEVICE_WINDOW_KIND: "all", DEVICE_STATE_KIND: "on"}),
        ("car_ac_power", {DEVICE_STATE_KIND: "maybe"}),
        ("car_open_boot", {DEVICE_STATE_KIND: "on"}),
    ],
)
def test_an_incomplete_or_out_of_range_control_is_not_a_request(
    action: str, values: dict[str, str]
) -> None:
    assert _car_request(action, values) is None


def test_the_reply_to_a_cabin_control_is_short_and_in_the_persons_language() -> None:
    request = DeviceRequest("car_ac_power", {"state": "off"}, requires_confirmation=False)

    assert request.reply("en") == "Done."
    assert request.reply("hu") == "Rendben."
    assert request.reply(None) == "Done."

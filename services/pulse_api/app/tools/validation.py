"""Argument validation.

A deliberately small JSON-Schema subset, implemented rather than pulled in as a
dependency: the supported keywords are the ones tool definitions actually use,
and a full validator would add a dependency whose failure modes nobody here
understands.

**Unknown properties are rejected by default.** Arguments come from a language
model. An unvalidated extra field is the most direct route from generated text
into an executor, and `additionalProperties: true` has to be asked for
explicitly rather than being the default nobody noticed.

Pure and synchronous, so the rules can be measured directly.
"""

from __future__ import annotations

from typing import Any, Final

from app.tools.errors import ToolValidationError

#: Recognised ``type`` values, mapped to Python types.
_TYPES: Final[dict[str, tuple[type, ...]]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}

#: Guards against a model emitting a pathological payload.
MAX_STRING_LENGTH: Final = 10_000
MAX_ARRAY_ITEMS: Final = 100
MAX_PROPERTIES: Final = 50


def validate(arguments: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    """Validate ``arguments`` against ``schema``.

    Returns the arguments unchanged on success. Raises
    :class:`ToolValidationError` naming the offending field -- the message
    reaches a developer log and, in redacted form, the user, so "argument
    'when' must be a string" is more useful than "invalid arguments".

    Values are never coerced. Turning ``"5"`` into ``5`` would mean a tool
    receives something the model did not actually say, and the difference
    between a string and a number is occasionally the difference between two
    valid interpretations.
    """
    if not isinstance(arguments, dict):
        raise ToolValidationError("Arguments must be an object.")
    if len(arguments) > MAX_PROPERTIES:
        raise ToolValidationError("Too many arguments supplied.")

    properties = schema.get("properties")
    properties = properties if isinstance(properties, dict) else {}
    required = schema.get("required")
    required = required if isinstance(required, list) else []

    # Default deny: anything not declared is refused.
    if not schema.get("additionalProperties", False):
        unknown = sorted(set(arguments) - set(properties))
        if unknown:
            raise ToolValidationError(
                f"Unknown argument(s): {', '.join(unknown)}."
            )

    missing = [name for name in required if name not in arguments]
    if missing:
        raise ToolValidationError(
            f"Missing required argument(s): {', '.join(sorted(missing))}."
        )

    for name, value in arguments.items():
        rule = properties.get(name)
        if isinstance(rule, dict):
            _check(name, value, rule)

    return arguments


def _check(name: str, value: Any, rule: dict[str, Any]) -> None:
    expected = rule.get("type")
    if isinstance(expected, str):
        allowed = _TYPES.get(expected)
        if allowed is None:
            raise ToolValidationError(f"Unsupported type for {name!r}.")
        # bool is a subclass of int in Python, so an explicit check keeps
        # `true` from satisfying an integer field.
        if expected in ("integer", "number") and isinstance(value, bool):
            raise ToolValidationError(f"Argument {name!r} must be a {expected}.")
        if not isinstance(value, allowed):
            raise ToolValidationError(f"Argument {name!r} must be a {expected}.")

    choices = rule.get("enum")
    if isinstance(choices, list) and value not in choices:
        raise ToolValidationError(
            f"Argument {name!r} must be one of: {', '.join(map(str, choices))}."
        )

    if isinstance(value, str):
        limit = rule.get("maxLength", MAX_STRING_LENGTH)
        if not isinstance(limit, int) or limit > MAX_STRING_LENGTH:
            limit = MAX_STRING_LENGTH
        if len(value) > limit:
            raise ToolValidationError(f"Argument {name!r} is too long.")
        minimum_length = rule.get("minLength")
        if isinstance(minimum_length, int) and len(value) < minimum_length:
            raise ToolValidationError(f"Argument {name!r} is too short.")

    if isinstance(value, list):
        if len(value) > MAX_ARRAY_ITEMS:
            raise ToolValidationError(f"Argument {name!r} has too many items.")
        item_rule = rule.get("items")
        if isinstance(item_rule, dict):
            for index, item in enumerate(value):
                _check(f"{name}[{index}]", item, item_rule)

    if isinstance(value, int | float) and not isinstance(value, bool):
        minimum = rule.get("minimum")
        maximum = rule.get("maximum")
        if isinstance(minimum, int | float) and value < minimum:
            raise ToolValidationError(f"Argument {name!r} is below {minimum}.")
        if isinstance(maximum, int | float) and value > maximum:
            raise ToolValidationError(f"Argument {name!r} is above {maximum}.")

    if isinstance(value, dict):
        nested = rule.get("properties")
        if isinstance(nested, dict):
            validate(value, rule)


__all__ = ["MAX_ARRAY_ITEMS", "MAX_PROPERTIES", "MAX_STRING_LENGTH", "validate"]

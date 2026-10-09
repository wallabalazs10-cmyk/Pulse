"""Tool Gateway tests (TASK 18).

No database, no model. A fake permission center and scripted executors make the
pipeline's gates directly testable.

Acceptance criterion: **model output cannot directly execute an unregistered or
unauthorized tool.**
"""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from app.brain.errors import BrainError, ToolFailed
from app.brain.events import ErrorCode
from app.brain.intent import ExecutionContext, RiskLevel
from app.common.database import AuthenticatedSession
from app.permissions.capabilities import (
    Capability,
    PermissionState,
    evaluate,
)
from app.tools.contracts import (
    SideEffect,
    ToolDefinition,
    ToolInvocation,
    ToolOutcome,
    ToolResult,
)
from app.tools.errors import ToolValidationError
from app.tools.gateway import BrainToolPort, ToolGateway
from app.tools.registry import ToolRegistry, build_registry
from app.tools.validation import validate


def context() -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=uuid4())


class FakePermissions:
    def __init__(self, granted: set[Capability] | None = None) -> None:
        self.granted = granted or set()
        self.checked: list[Capability] = []

    async def check(self, capability: Capability, scope: Any = None) -> Any:
        self.checked.append(capability)
        state = PermissionState.ALWAYS if capability in self.granted else None
        return evaluate(capability, state)


class RecordingExecutor:
    def __init__(
        self,
        *,
        result: dict[str, Any] | None = None,
        fail: bool = False,
        verifies: bool = True,
        verify_raises: bool = False,
    ) -> None:
        self.result = result if result is not None else {"ok": True}
        self.fail = fail
        self.verifies = verifies
        self.verify_raises = verify_raises
        self.runs = 0

    async def run(self, arguments: dict[str, Any], ctx: ExecutionContext) -> dict[str, Any]:
        self.runs += 1
        if self.fail:
            raise RuntimeError("tool exploded")
        return self.result

    async def verify(self, result: dict[str, Any], ctx: ExecutionContext) -> bool:
        if self.verify_raises:
            raise RuntimeError("verifier exploded")
        return self.verifies


SCHEMA = {
    "properties": {
        "text": {"type": "string", "maxLength": 100},
        "count": {"type": "integer", "minimum": 1, "maximum": 10},
    },
    "required": ["text"],
}


def definition(
    tool_id: str = "safe_tool",
    *,
    risk: RiskLevel = RiskLevel.LOW,
    effect: SideEffect = SideEffect.NONE,
    permissions: frozenset[Capability] = frozenset(),
) -> ToolDefinition:
    return ToolDefinition(
        tool_id=tool_id,
        description="A tool.",
        risk=risk,
        side_effect=effect,
        scope="change nothing",
        required_permissions=permissions,
        parameters=SCHEMA,
    )


def gateway(
    tool: ToolDefinition | None = None,
    executor: RecordingExecutor | None = None,
    permissions: FakePermissions | None = None,
) -> tuple[ToolGateway, RecordingExecutor, FakePermissions]:
    registry = ToolRegistry()
    runner = executor or RecordingExecutor()
    if tool is not None:
        registry.register(tool, runner)
    perms = permissions or FakePermissions()
    return ToolGateway(registry, perms), runner, perms  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# THE ACCEPTANCE CRITERION
# ---------------------------------------------------------------------------
async def test_an_unregistered_tool_cannot_execute() -> None:
    """Model output naming a plausible tool must reach nothing."""
    tools, executor, _ = gateway()

    result = await tools.invoke(
        ToolInvocation(tool_id="send_email", arguments={"text": "hi"}), context()
    )

    assert result.outcome is ToolOutcome.NOT_FOUND
    assert result.succeeded is False
    assert executor.runs == 0


async def test_the_registry_ships_exactly_the_approved_tool() -> None:
    """Replaces a TASK-18-era test asserting the registry was empty.

    TASK 19 registered `memory.save` deliberately, and `build_registry()` now
    takes the caller's session because an executor holds it. The scope freeze is
    still the thing worth guarding -- exactly one tool ships, and it is that one
    -- so the assertion is inverted rather than deleted.
    """
    registry = build_registry(cast(AuthenticatedSession, object()))

    assert len(registry) == 1
    assert [d.tool_id for d in registry.definitions()] == ["memory.save"]


async def test_a_not_found_error_does_not_list_alternatives() -> None:
    """Telling a failed guess what does exist turns it into a directory."""
    tools, _, _ = gateway(definition("real_tool"))

    result = await tools.invoke(ToolInvocation(tool_id="guessed", arguments={}), context())

    assert "real_tool" not in result.message


async def test_an_unauthorized_tool_cannot_execute() -> None:
    """The other half of the criterion."""
    tools, executor, _ = gateway(definition(permissions=frozenset({Capability.NOTIFICATIONS})))

    result = await tools.invoke(
        ToolInvocation(tool_id="safe_tool", arguments={"text": "hi"}), context()
    )

    assert result.outcome is ToolOutcome.PERMISSION_DENIED
    assert executor.runs == 0


async def test_all_declared_permissions_are_required_not_just_one() -> None:
    """Partial authorization is not authorization."""
    tools, executor, _ = gateway(
        definition(permissions=frozenset({Capability.NOTIFICATIONS, Capability.CALENDAR})),
        permissions=FakePermissions(granted={Capability.NOTIFICATIONS}),
    )

    result = await tools.invoke(
        ToolInvocation(tool_id="safe_tool", arguments={"text": "hi"}), context()
    )

    assert result.outcome is ToolOutcome.PERMISSION_DENIED
    assert executor.runs == 0


async def test_a_granted_tool_executes() -> None:
    tools, executor, _ = gateway(
        definition(permissions=frozenset({Capability.NOTIFICATIONS})),
        permissions=FakePermissions(granted={Capability.NOTIFICATIONS}),
    )

    result = await tools.invoke(
        ToolInvocation(tool_id="safe_tool", arguments={"text": "hi"}), context()
    )

    assert result.succeeded is True
    assert executor.runs == 1


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
async def test_unknown_arguments_are_rejected() -> None:
    """The most direct route from generated text into an executor."""
    tools, executor, _ = gateway(definition())

    result = await tools.invoke(
        ToolInvocation(
            tool_id="safe_tool",
            arguments={"text": "hi", "__proto__": "x", "shell": "rm -rf /"},
        ),
        context(),
    )

    assert result.outcome is ToolOutcome.VALIDATION_FAILED
    assert executor.runs == 0


async def test_a_missing_required_argument_is_rejected() -> None:
    tools, executor, _ = gateway(definition())

    result = await tools.invoke(
        ToolInvocation(tool_id="safe_tool", arguments={"count": 3}), context()
    )

    assert result.outcome is ToolOutcome.VALIDATION_FAILED
    assert executor.runs == 0


def test_type_mismatches_are_rejected() -> None:
    with pytest.raises(ToolValidationError):
        validate({"text": 5}, SCHEMA)


def test_a_boolean_does_not_satisfy_an_integer_field() -> None:
    """bool subclasses int in Python; `true` must not pass as a count."""
    with pytest.raises(ToolValidationError):
        validate({"text": "x", "count": True}, SCHEMA)


def test_numeric_bounds_are_enforced() -> None:
    with pytest.raises(ToolValidationError):
        validate({"text": "x", "count": 99}, SCHEMA)
    with pytest.raises(ToolValidationError):
        validate({"text": "x", "count": 0}, SCHEMA)


def test_string_length_is_enforced() -> None:
    with pytest.raises(ToolValidationError):
        validate({"text": "x" * 200}, SCHEMA)


def test_values_are_never_coerced() -> None:
    """A tool must receive what the model said, not a helpful reinterpretation."""
    with pytest.raises(ToolValidationError):
        validate({"text": "x", "count": "3"}, SCHEMA)


def test_an_enum_restricts_values() -> None:
    schema = {"properties": {"mode": {"type": "string", "enum": ["a", "b"]}}}

    validate({"mode": "a"}, schema)
    with pytest.raises(ToolValidationError):
        validate({"mode": "c"}, schema)


def test_additional_properties_must_be_opted_into() -> None:
    permissive = {"properties": {"text": {"type": "string"}}, "additionalProperties": True}

    assert validate({"text": "x", "extra": 1}, permissive)


def test_a_valid_payload_passes_unchanged() -> None:
    payload = {"text": "hello", "count": 5}

    assert validate(payload, SCHEMA) == payload


def test_too_many_arguments_are_rejected() -> None:
    with pytest.raises(ToolValidationError):
        validate({f"k{i}": i for i in range(200)}, {"additionalProperties": True})


# ---------------------------------------------------------------------------
# Risk and confirmation
# ---------------------------------------------------------------------------
async def test_a_high_risk_tool_requires_confirmation() -> None:
    """Actions v0.1 §3: HIGH always confirms."""
    tools, executor, _ = gateway(definition(risk=RiskLevel.HIGH))

    result = await tools.invoke(
        ToolInvocation(tool_id="safe_tool", arguments={"text": "hi"}), context()
    )

    assert result.outcome is ToolOutcome.CONFIRMATION_REQUIRED
    assert executor.runs == 0


async def test_a_confirmed_high_risk_tool_executes() -> None:
    tools, executor, _ = gateway(definition(risk=RiskLevel.HIGH))

    result = await tools.invoke(
        ToolInvocation(tool_id="safe_tool", arguments={"text": "hi"}, confirmed=True),
        context(),
    )

    assert result.succeeded is True
    assert executor.runs == 1


@pytest.mark.parametrize("effect", [SideEffect.DELETES, SideEffect.SENDS])
async def test_irreversible_effects_confirm_even_at_low_risk(
    effect: SideEffect,
) -> None:
    """A tool author marking a deletion LOW has made a mistake; this catches it."""
    tools, executor, _ = gateway(definition(risk=RiskLevel.LOW, effect=effect))

    result = await tools.invoke(
        ToolInvocation(tool_id="safe_tool", arguments={"text": "hi"}), context()
    )

    assert result.outcome is ToolOutcome.CONFIRMATION_REQUIRED
    assert executor.runs == 0


async def test_a_low_risk_read_only_tool_needs_no_confirmation() -> None:
    tools, _, _ = gateway(definition(risk=RiskLevel.LOW, effect=SideEffect.NONE))

    result = await tools.invoke(
        ToolInvocation(tool_id="safe_tool", arguments={"text": "hi"}), context()
    )

    assert result.succeeded is True


# ---------------------------------------------------------------------------
# Ordering (each gate runs before the next can leak information)
# ---------------------------------------------------------------------------
async def test_validation_runs_before_the_permission_check() -> None:
    """A malformed call must not reveal which capabilities a user holds."""
    tools, _, permissions = gateway(definition(permissions=frozenset({Capability.NOTIFICATIONS})))

    result = await tools.invoke(
        ToolInvocation(tool_id="safe_tool", arguments={"bogus": 1}), context()
    )

    assert result.outcome is ToolOutcome.VALIDATION_FAILED
    assert permissions.checked == []


async def test_permission_runs_before_confirmation() -> None:
    """A denied capability must not surface a prompt implying availability."""
    tools, executor, _ = gateway(
        definition(risk=RiskLevel.HIGH, permissions=frozenset({Capability.NOTIFICATIONS}))
    )

    result = await tools.invoke(
        ToolInvocation(tool_id="safe_tool", arguments={"text": "hi"}), context()
    )

    assert result.outcome is ToolOutcome.PERMISSION_DENIED
    assert executor.runs == 0


async def test_resolution_runs_before_validation() -> None:
    """An unregistered tool has no schema to validate against."""
    tools, _, permissions = gateway()

    result = await tools.invoke(
        ToolInvocation(tool_id="nope", arguments={"anything": 1}), context()
    )

    assert result.outcome is ToolOutcome.NOT_FOUND
    assert permissions.checked == []


# ---------------------------------------------------------------------------
# Failure is never success (Actions v0.1 §5)
# ---------------------------------------------------------------------------
async def test_an_execution_failure_is_not_success() -> None:
    tools, _, _ = gateway(definition(), RecordingExecutor(fail=True))

    result = await tools.invoke(
        ToolInvocation(tool_id="safe_tool", arguments={"text": "hi"}), context()
    )

    assert result.outcome is ToolOutcome.EXECUTION_FAILED
    assert result.succeeded is False
    assert result.failed_step == "execution"


async def test_an_unverified_result_is_not_success() -> None:
    """It ran; whether it worked is unknown, and unknown is not success."""
    tools, executor, _ = gateway(definition(), RecordingExecutor(verifies=False))

    result = await tools.invoke(
        ToolInvocation(tool_id="safe_tool", arguments={"text": "hi"}), context()
    )

    assert executor.runs == 1
    assert result.outcome is ToolOutcome.VERIFICATION_FAILED
    assert result.succeeded is False


async def test_a_raising_verifier_means_unverified_not_verified() -> None:
    """If the check is broken, the honest answer is that Pulse does not know."""
    tools, _, _ = gateway(definition(), RecordingExecutor(verify_raises=True))

    result = await tools.invoke(
        ToolInvocation(tool_id="safe_tool", arguments={"text": "hi"}), context()
    )

    assert result.succeeded is False


async def test_every_failure_names_the_step() -> None:
    """Actions v0.1 §5 asks for the failed step by name."""
    cases = [
        (gateway()[0], "nope", {}, "resolution"),
        (gateway(definition())[0], "safe_tool", {"bogus": 1}, "validation"),
        (
            gateway(definition(permissions=frozenset({Capability.CALENDAR})))[0],
            "safe_tool",
            {"text": "x"},
            "permission",
        ),
        (
            gateway(definition(risk=RiskLevel.HIGH))[0],
            "safe_tool",
            {"text": "x"},
            "confirmation",
        ),
    ]

    for tools, tool_id, arguments, step in cases:
        invocation = ToolInvocation(tool_id=tool_id, arguments=cast(dict[str, Any], arguments))
        result = await tools.invoke(invocation, context())
        assert result.failed_step == step


def test_a_result_has_no_separate_success_flag() -> None:
    """One field, so a caller cannot read failure as success by mistake."""
    assert "success" not in ToolResult.__dataclass_fields__


# ---------------------------------------------------------------------------
# Operation IDs
# ---------------------------------------------------------------------------
async def test_every_invocation_gets_a_unique_operation_id() -> None:
    first = ToolInvocation(tool_id="x", arguments={})
    second = ToolInvocation(tool_id="x", arguments={})

    assert first.operation_id != second.operation_id
    assert isinstance(first.operation_id, UUID)


async def test_the_operation_id_survives_into_the_result() -> None:
    """A failure must be traceable to the attempt that caused it."""
    tools, _, _ = gateway(definition())
    invocation = ToolInvocation(tool_id="safe_tool", arguments={"bogus": 1})

    result = await tools.invoke(invocation, context())

    assert result.operation_id == invocation.operation_id


# ---------------------------------------------------------------------------
# Declarations
# ---------------------------------------------------------------------------
def test_a_tool_must_declare_its_scope() -> None:
    """Blueprint §17: a tool that cannot say what it touches cannot be confirmed."""
    with pytest.raises(ValueError):
        ToolDefinition(
            tool_id="x",
            description="d",
            risk=RiskLevel.LOW,
            side_effect=SideEffect.NONE,
            scope="   ",
        )


def test_a_tool_must_have_an_id_and_description() -> None:
    for tool_id, description in (("", "d"), ("x", "")):
        with pytest.raises(ValueError):
            ToolDefinition(
                tool_id=tool_id,
                description=description,
                risk=RiskLevel.LOW,
                side_effect=SideEffect.NONE,
                scope="s",
            )


def test_duplicate_registration_is_refused() -> None:
    """Silently replacing would let a later import change what an id does."""
    registry = ToolRegistry()
    registry.register(definition(), RecordingExecutor())

    with pytest.raises(ValueError):
        registry.register(definition(), RecordingExecutor())


# ---------------------------------------------------------------------------
# Brain port
# ---------------------------------------------------------------------------
async def test_the_brain_port_raises_rather_than_returning_a_refusal() -> None:
    """A dict return could be read as a result; a refusal must not be."""
    tools, _, _ = gateway()
    port = BrainToolPort(tools)

    with pytest.raises(ToolFailed):
        await port.execute("unregistered", {}, context())


async def test_the_brain_port_returns_data_on_success() -> None:
    tools, _, _ = gateway(definition(), RecordingExecutor(result={"id": "abc"}))
    port = BrainToolPort(tools)

    data = await port.execute("safe_tool", {"text": "hi"}, context())

    assert data == {"id": "abc"}


async def test_the_brain_port_raises_on_an_unverified_result() -> None:
    tools, _, _ = gateway(definition(), RecordingExecutor(verifies=False))
    port = BrainToolPort(tools)

    with pytest.raises(ToolFailed):
        await port.execute("safe_tool", {"text": "hi"}, context())


# ---------------------------------------------------------------------------
# Brain port: failures reach the Brain as TOOL_FAILED, with a safe message
# ---------------------------------------------------------------------------
async def test_a_failed_execution_becomes_a_brain_error_with_tool_failed() -> None:
    """The Brain reports ``BrainError`` by its ``code``. A tool refusal that is
    not one falls through to ``INTERNAL_ERROR`` and hides which step refused."""
    tools, _, _ = gateway(definition(), RecordingExecutor(fail=True))
    port = BrainToolPort(tools)

    with pytest.raises(ToolFailed) as failed:
        await port.execute("safe_tool", {"text": "hi"}, context())

    assert isinstance(failed.value, BrainError)
    assert failed.value.code is ErrorCode.TOOL_FAILED
    assert failed.value.tool_id == "safe_tool"
    assert failed.value.failed_step == "execution"


async def test_the_gateway_message_is_preserved_verbatim() -> None:
    tools, _, _ = gateway(definition(), RecordingExecutor(fail=True))
    port = BrainToolPort(tools)
    result = await tools.invoke(
        ToolInvocation(tool_id="safe_tool", arguments={"text": "hi"}), context()
    )

    with pytest.raises(ToolFailed) as failed:
        await port.execute("safe_tool", {"text": "hi"}, context())

    assert failed.value.user_message == result.message
    assert str(failed.value) == result.message


async def test_the_underlying_exception_does_not_leak_into_the_message() -> None:
    """``RecordingExecutor`` raises ``RuntimeError("tool exploded")``. Neither
    the type nor the text may reach the message the Brain shows the user."""
    tools, _, _ = gateway(definition(), RecordingExecutor(fail=True))
    port = BrainToolPort(tools)

    with pytest.raises(ToolFailed) as failed:
        await port.execute("safe_tool", {"text": "hi"}, context())

    assert "exploded" not in failed.value.user_message
    assert "RuntimeError" not in failed.value.user_message
    assert "Traceback" not in failed.value.user_message


async def test_a_verification_failure_is_distinguishable_from_execution() -> None:
    tools, executor, _ = gateway(definition(), RecordingExecutor(verifies=False))
    port = BrainToolPort(tools)

    with pytest.raises(ToolFailed) as failed:
        await port.execute("safe_tool", {"text": "hi"}, context())

    assert executor.runs == 1
    assert failed.value.code is ErrorCode.TOOL_FAILED
    assert failed.value.failed_step == "verification"
    assert failed.value.user_message == "The action ran but I couldn't confirm it worked."


async def test_a_refusal_before_execution_names_its_own_step() -> None:
    """Permission and validation refusals are not execution failures either."""
    tools, executor, _ = gateway(definition(permissions=frozenset({Capability.LONG_TERM_MEMORY})))
    port = BrainToolPort(tools)

    with pytest.raises(ToolFailed) as denied:
        await port.execute("safe_tool", {"text": "hi"}, context())

    assert executor.runs == 0
    assert denied.value.failed_step == "permission"

    tools, executor, _ = gateway(definition())
    with pytest.raises(ToolFailed) as invalid:
        await BrainToolPort(tools).execute("safe_tool", {"text": 5}, context())

    assert executor.runs == 0
    assert invalid.value.failed_step == "validation"


async def test_success_is_unchanged_by_the_error_mapping() -> None:
    tools, executor, _ = gateway(definition(), RecordingExecutor(result={"id": "abc"}))
    port = BrainToolPort(tools)

    data = await port.execute("safe_tool", {"text": "hi"}, context())

    assert data == {"id": "abc"}
    assert executor.runs == 1
    assert await port.verify("safe_tool", data, context()) is True

"""The Tool Gateway.

Actions v0.1 §4's pipeline, with the steps that belong to this layer:

    resolve → validate → permission → risk/confirmation → execute → verify

**Ordering is the security property.** Resolution comes first so an unregistered
name reaches nothing. Validation comes before the permission check so a
malformed call cannot probe which capabilities a user holds. Permission comes
before risk so a denied capability never reaches a confirmation prompt that
implies the operation was otherwise available. Execution comes last, only after
every gate has passed.

**Failure is never reported as success** (Actions v0.1 §5). Every path returns a
:class:`ToolResult` naming the step that failed, and ``succeeded`` requires both
``SUCCESS`` and verification -- an unverified result is an attempt, not an
outcome.
"""

from __future__ import annotations

import logging
from typing import Any

from app.brain.errors import ToolFailed
from app.brain.intent import ExecutionContext
from app.permissions.service import PermissionCenter
from app.telemetry.logging import log_event
from app.telemetry.metrics import TOOL_INVOCATIONS, metrics
from app.tools.contracts import (
    ToolDefinition,
    ToolInvocation,
    ToolOutcome,
    ToolResult,
)
from app.tools.errors import (
    ConfirmationRequiredError,
    ToolError,
    ToolExecutionError,
    ToolPermissionError,
    ToolVerificationError,
)
from app.tools.registry import ToolRegistry
from app.tools.validation import validate

logger = logging.getLogger("pulse-api")


class ToolGateway:
    """Runs registered tools, or explains why it would not."""

    __slots__ = ("_permissions", "_registry")

    def __init__(self, registry: ToolRegistry, permissions: PermissionCenter) -> None:
        self._registry = registry
        self._permissions = permissions

    # ------------------------------------------------------------------
    async def invoke(
        self, invocation: ToolInvocation, context: ExecutionContext
    ) -> ToolResult:
        """Run the pipeline. Never raises for an expected refusal.

        Refusals are outcomes, not exceptions: the caller has to tell the user
        something either way, and a result carrying the failed step is more
        useful than a traceback.
        """
        try:
            tool = self._registry.get(invocation.tool_id)
            definition = tool.definition

            validate(invocation.arguments, definition.parameters)
            await self._check_permissions(definition)
            self._check_confirmation(definition, invocation)

            data = await self._execute(tool.executor, invocation, context)
            verified = await self._verify(tool.executor, data, context)

            if not verified:
                # It ran. Whether it worked is unknown, and unknown is not
                # success -- especially for a tool with side effects, where the
                # user may need to check manually.
                raise ToolVerificationError(
                    "The action ran but I couldn't confirm it worked."
                )

            metrics.increment(
                TOOL_INVOCATIONS, tool_id=invocation.tool_id, outcome="SUCCESS"
            )
            log_event(
                logger,
                "tool.completed",
                tool_id=invocation.tool_id,
                operation_id=str(invocation.operation_id),
                trace_id=context.trace_id,
                outcome=ToolOutcome.SUCCESS.value,
            )
            return ToolResult(
                operation_id=invocation.operation_id,
                tool_id=invocation.tool_id,
                outcome=ToolOutcome.SUCCESS,
                data=data,
                message="Done.",
                verified=True,
            )

        except ToolError as error:
            # Structured, so an operator can ask "which step is failing for
            # which tool" without reading prose.
            metrics.increment(
                TOOL_INVOCATIONS,
                tool_id=invocation.tool_id,
                outcome=error.outcome.value,
            )
            log_event(
                logger,
                "tool.refused",
                level=logging.WARNING,
                tool_id=invocation.tool_id,
                operation_id=str(invocation.operation_id),
                trace_id=context.trace_id,
                outcome=error.outcome.value,
                failed_step=error.step,
            )
            return ToolResult(
                operation_id=invocation.operation_id,
                tool_id=invocation.tool_id,
                outcome=error.outcome,
                failed_step=error.step,
                message=error.user_message,
                verified=False,
            )

    # ------------------------------------------------------------------
    async def _check_permissions(self, definition: ToolDefinition) -> None:
        """Every declared capability must be granted.

        All of them, not any: a tool that declares two capabilities needs both,
        and partial authorization is not authorization.
        """
        for capability in sorted(definition.required_permissions):
            decision = await self._permissions.check(capability)
            if not decision.allowed:
                raise ToolPermissionError(
                    f"I need permission for {capability.value} to do that."
                )

    def _check_confirmation(
        self, definition: ToolDefinition, invocation: ToolInvocation
    ) -> None:
        """High-risk and irreversible tools require explicit approval.

        Actions v0.1 §3. Confirmation is carried on the invocation by the
        caller that obtained it from the user -- the gateway cannot ask, and a
        gateway that assumed consent would defeat the purpose of asking.
        """
        if definition.requires_confirmation and not invocation.confirmed:
            raise ConfirmationRequiredError(
                f"This would {definition.scope}. Shall I go ahead?"
            )

    async def _execute(
        self, executor: Any, invocation: ToolInvocation, context: ExecutionContext
    ) -> dict[str, Any]:
        try:
            result = await executor.run(invocation.arguments, context)
        except ToolError:
            raise
        except Exception as exc:
            # A tool bug must not surface as a traceback, and must not be
            # mistaken for the tool having done nothing.
            logger.warning(
                "Tool %s failed (operation %s)",
                invocation.tool_id,
                invocation.operation_id,
                exc_info=True,
            )
            raise ToolExecutionError(
                "That didn't work. Nothing was changed as far as I can tell."
            ) from exc

        if not isinstance(result, dict):
            raise ToolExecutionError("That didn't work.")
        return result

    async def _verify(
        self, executor: Any, data: dict[str, Any], context: ExecutionContext
    ) -> bool:
        """Confirm the result. A failing verifier means unverified, not failed.

        An exception here is treated as "could not confirm" rather than
        "worked": if the check itself is broken, the honest answer is that
        Pulse does not know.
        """
        try:
            return bool(await executor.verify(data, context))
        except Exception:
            logger.warning("Tool verification raised", exc_info=True)
            return False

    # ------------------------------------------------------------------
    def definitions(self) -> tuple[ToolDefinition, ...]:
        return self._registry.definitions()

    def describes(self, tool_id: str) -> bool:
        return self._registry.contains(tool_id)


class BrainToolPort:
    """Implements the Brain's ``ToolPort`` unchanged.

    The port's ``execute`` returns a plain dict, so a refusal could easily be
    flattened into something that looks like a result. It is not: a refusal
    raises :class:`~app.brain.errors.ToolFailed` -- a ``BrainError`` the
    orchestrator already knows how to report, carrying ``TOOL_FAILED`` and the
    gateway's user-safe message -- so the Brain's own state machine turns it
    into a failure rather than a completed action, and never into an
    ``INTERNAL_ERROR`` that hides which step refused.
    """

    __slots__ = ("_gateway",)

    def __init__(self, gateway: ToolGateway) -> None:
        self._gateway = gateway

    async def execute(
        self, tool_id: str, arguments: dict[str, Any], context: ExecutionContext
    ) -> dict[str, Any]:
        result = await self._gateway.invoke(
            ToolInvocation(tool_id=tool_id, arguments=arguments), context
        )
        if not result.succeeded:
            # ``result.message`` is the gateway's user-safe text; the exception
            # that caused the refusal, if any, stayed in the gateway's log.
            raise ToolFailed(
                result.message,
                tool_id=result.tool_id,
                failed_step=result.failed_step,
            )
        return result.data

    async def verify(
        self, tool_id: str, result: dict[str, Any], context: ExecutionContext
    ) -> bool:
        """Verification already happened inside :meth:`execute`.

        Returning ``True`` here would be a second, meaningless confirmation, so
        this reports what the gateway established: a result only reaches the
        Brain if it was verified.
        """
        del tool_id, context
        return bool(result)


__all__ = ["BrainToolPort", "ToolGateway"]

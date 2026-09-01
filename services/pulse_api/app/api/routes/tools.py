"""Tool routes.

    GET  /v1/tools              declarations, so a client can show what exists
    POST /v1/tools/{tool_id}    invoke, through the gateway

**Every path goes through the gateway.** No route reaches an executor directly,
so the registry check, argument validation, permission gate, risk rules and
verification apply to an HTTP caller exactly as they do to the Brain. A route
that bypassed them would make TASK 18's guarantees decorative.

``operation_id`` is generated server-side and is not accepted from the request:
a caller-supplied identifier could be reused to make two distinct attempts look
like one in the logs.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field

from app.api.dependencies import get_authenticated_session, get_current_user_id
from app.brain.intent import ExecutionContext, RiskLevel
from app.common.database import AuthenticatedSession
from app.permissions.service import PermissionCenter
from app.tools.contracts import SideEffect, ToolInvocation, ToolOutcome
from app.tools.gateway import ToolGateway
from app.tools.registry import build_registry

router = APIRouter(prefix="/v1/tools", tags=["tools"])

#: Outcomes that are refusals rather than server faults, and the status each
#: maps to. A refused tool is a normal answer, not a 500.
_STATUS: dict[ToolOutcome, int] = {
    ToolOutcome.SUCCESS: status.HTTP_200_OK,
    ToolOutcome.NOT_FOUND: status.HTTP_404_NOT_FOUND,
    ToolOutcome.VALIDATION_FAILED: status.HTTP_422_UNPROCESSABLE_ENTITY,
    ToolOutcome.PERMISSION_DENIED: status.HTTP_403_FORBIDDEN,
    ToolOutcome.CONFIRMATION_REQUIRED: status.HTTP_409_CONFLICT,
    ToolOutcome.EXECUTION_FAILED: status.HTTP_400_BAD_REQUEST,
    ToolOutcome.VERIFICATION_FAILED: status.HTTP_400_BAD_REQUEST,
}


class ToolDeclaration(BaseModel):
    """What a tool declares. Blueprint §17: all four fields are mandatory."""

    tool_id: str
    description: str
    risk: RiskLevel
    side_effect: SideEffect
    scope: str
    required_permissions: list[str]
    requires_confirmation: bool
    parameters: dict[str, Any]


class InvokeRequest(BaseModel):
    """A tool invocation.

    No ``operation_id`` and no ``user_id``: the first is generated server-side,
    the second comes from the verified token.
    """

    arguments: dict[str, Any] = Field(default_factory=dict)
    confirmed: bool = False


class InvokeResponse(BaseModel):
    operation_id: UUID
    tool_id: str
    outcome: ToolOutcome
    succeeded: bool
    message: str
    failed_step: str | None
    data: dict[str, Any]


def _gateway(session: AuthenticatedSession) -> ToolGateway:
    return ToolGateway(build_registry(session), PermissionCenter(session))


@router.get("", response_model=list[ToolDeclaration], summary="List tools")
async def list_tools(
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> list[ToolDeclaration]:
    return [
        ToolDeclaration(
            tool_id=definition.tool_id,
            description=definition.description,
            risk=definition.risk,
            side_effect=definition.side_effect,
            scope=definition.scope,
            required_permissions=sorted(
                capability.value for capability in definition.required_permissions
            ),
            requires_confirmation=definition.requires_confirmation,
            parameters=definition.parameters,
        )
        for definition in _gateway(session).definitions()
    ]


@router.post(
    "/{tool_id}", response_model=InvokeResponse, summary="Invoke a tool"
)
async def invoke_tool(
    tool_id: str,
    payload: InvokeRequest,
    response: Response,
    user_id: UUID = Depends(get_current_user_id),
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> InvokeResponse:
    """Run a tool through the gateway.

    A refusal is returned as a structured result with an appropriate status,
    not raised: the caller has to tell the user something either way, and the
    failed step is more useful than a bare error.
    """
    result = await _gateway(session).invoke(
        ToolInvocation(
            tool_id=tool_id,
            arguments=payload.arguments,
            confirmed=payload.confirmed,
        ),
        ExecutionContext(request_id=uuid4(), user_id=user_id),
    )

    response.status_code = _STATUS.get(result.outcome, status.HTTP_400_BAD_REQUEST)
    response.headers["X-Operation-Id"] = str(result.operation_id)

    return InvokeResponse(
        operation_id=result.operation_id,
        tool_id=result.tool_id,
        outcome=result.outcome,
        succeeded=result.succeeded,
        message=result.message,
        failed_step=result.failed_step,
        data=result.data,
    )


__all__ = ["router"]

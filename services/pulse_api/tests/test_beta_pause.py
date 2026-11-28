"""The beta stop switch (``BETA_PAUSED``).

One setting that stops the beta without shipping a new build:

* every HTTP request except ``/health`` is refused with 503 ``SERVICE_PAUSED``,
  before the rate limiter and before any handler runs;
* the voice socket is accepted only to be told why, then closed with 1013;
* ``/health`` keeps answering, so the platform probe does not restart a service
  that is paused on purpose;
* with the switch off (the default) nothing changes.
"""

from __future__ import annotations

import pytest
from app.api.middleware import BETA_PAUSED_CODE, BETA_PAUSED_MESSAGE
from app.common.config import Settings, get_settings
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect


def pause(monkeypatch: pytest.MonkeyPatch, value: str = "true") -> None:
    monkeypatch.setenv("BETA_PAUSED", value)
    get_settings.cache_clear()


def test_the_switch_is_off_by_default() -> None:
    assert Settings().beta_paused is False


def test_a_paused_beta_refuses_requests_with_503(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pause(monkeypatch)

    response = client.get("/v1/auth/session")

    assert response.status_code == 503
    assert response.json() == {"error": BETA_PAUSED_CODE, "message": BETA_PAUSED_MESSAGE}
    assert response.headers["Retry-After"] == "300"
    assert response.headers["X-Request-Id"]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/v1/memories"),
        ("POST", "/v1/conversations"),
        ("DELETE", "/v1/privacy/conversations"),
        ("GET", "/v1/privacy/export"),
        ("GET", "/no/such/route"),
    ],
)
def test_every_path_but_health_is_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, method: str, path: str
) -> None:
    pause(monkeypatch)

    response = client.request(method, path)

    assert response.status_code == 503
    assert response.json()["error"] == BETA_PAUSED_CODE


def test_a_request_with_a_token_is_refused_the_same_way(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pause(monkeypatch)

    response = client.get("/v1/memories", headers={"Authorization": "Bearer anything"})

    assert response.status_code == 503
    assert response.json()["error"] == BETA_PAUSED_CODE


def test_health_still_answers_while_paused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pause(monkeypatch)

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_the_paused_answer_does_not_touch_the_rate_limiter(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pause(monkeypatch)

    codes = {client.get("/v1/auth/session").status_code for _ in range(40)}

    assert codes == {503}


def test_with_the_switch_off_requests_reach_their_handlers(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pause(monkeypatch, "false")

    response = client.get("/v1/auth/session")

    # Not signed in: the auth layer answers, which proves the request was not
    # stopped on the way.
    assert response.status_code in (401, 503)
    if response.status_code == 503:
        assert response.json().get("error") != BETA_PAUSED_CODE


def test_voice_is_told_why_and_closed_with_try_again_later(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pause(monkeypatch)

    with client.websocket_connect("/v1/voice/session") as socket:
        frame = socket.receive_json()
        assert frame == {
            "type": "error",
            "code": BETA_PAUSED_CODE,
            "message": BETA_PAUSED_MESSAGE,
        }
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()

    assert closed.value.code == 1013

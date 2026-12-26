"""Password session and network-bind safety checks."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app import main
from backend.app.api import routes


def test_login_sets_signed_httponly_cookie_and_protects_api(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = SimpleNamespace(app_password="test-password", app_name="Clipper")
    monkeypatch.setattr(main, "settings", config)
    monkeypatch.setattr(routes, "settings", config)
    routes._login_attempts.clear()

    assert client.get("/api/jobs/history").status_code == 401
    failed = client.post("/api/auth/login", json={"password": "wrong"})
    assert failed.status_code == 401
    logged_in = client.post("/api/auth/login", json={"password": "test-password"})
    assert logged_in.status_code == 200
    assert "httponly" in logged_in.headers["set-cookie"].lower()
    assert client.get("/api/jobs/history").status_code == 200
    assert "test-password" not in logged_in.text


def test_login_attempts_are_rate_limited(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = SimpleNamespace(app_password="test-password", app_name="Clipper")
    monkeypatch.setattr(main, "settings", config)
    monkeypatch.setattr(routes, "settings", config)
    routes._login_attempts.clear()

    for _ in range(8):
        response = client.post("/api/auth/login", json={"password": "wrong"})
        assert response.status_code == 401
    limited = client.post("/api/auth/login", json={"password": "test-password"})
    assert limited.status_code == 429


@pytest.mark.asyncio
async def test_wildcard_host_without_password_refuses_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        main,
        "settings",
        SimpleNamespace(host="0.0.0.0", app_password=""),
    )
    with pytest.raises(RuntimeError, match="APP_PASSWORD is empty"):
        async with main.lifespan(main.app):
            pass

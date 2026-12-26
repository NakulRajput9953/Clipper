"""Tests for the /health endpoints."""

from fastapi.testclient import TestClient


def test_root_health_endpoint(client: TestClient) -> None:
    """Ensure the root /health endpoint returns 200 with ok status."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["app"] == "Clipper"
    assert "version" in data


def test_api_v1_health_endpoint(client: TestClient) -> None:
    """Ensure the /api/v1/health endpoint responds identically."""
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["app"] == "Clipper"

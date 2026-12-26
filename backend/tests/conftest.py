"""Pytest configuration and shared fixtures for backend testing."""

import pytest
from fastapi.testclient import TestClient

from backend.app.main import app


@pytest.fixture
def client() -> TestClient:
    """Provides a synchronous FastAPI test client."""
    return TestClient(app)

"""Real requests must exercise FastAPI's default native telemetry ABI."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.mark.parametrize("path", ["/healthz", "/openapi.json"])
def test_fastapi_default_telemetry_handles_real_requests(path):
    app = FastAPI()

    @app.get("/healthz")
    def health():
        return {"ok": True}

    with TestClient(app) as client:
        response = client.get(path)
    assert response.status_code == 200
    if path == "/healthz":
        assert response.json() == {"ok": True}
    else:
        assert "/healthz" in response.json()["paths"]
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest
from app import app
from fastapi.testclient import TestClient


@pytest.mark.integration
class TestAPIIntegration:
    @pytest.fixture(scope="class")
    def client(self):
        with TestClient(app) as client:
            yield client

    def test_health_endpoint(self, client):
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "healthy"

    def test_calc_add(self, client):
        response = client.post("/calc", json={"operation": "add", "a": 1.5, "b": 2.5})
        assert response.status_code == 200
        assert response.json()["result"] == 4.0

    def test_calc_chain(self, client):
        # Chain multiple operations
        r1 = client.post("/calc", json={"operation": "add", "a": 10, "b": 5})
        assert r1.json()["result"] == 15
        r2 = client.post("/calc", json={"operation": "multiply", "a": r1.json()["result"], "b": 2})
        assert r2.json()["result"] == 30
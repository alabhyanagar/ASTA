import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest
from app import app
from fastapi.testclient import TestClient

client = TestClient(app)


@pytest.mark.unit
class TestCalculator:
    def test_add(self):
        response = client.post("/calc", json={"operation": "add", "a": 2, "b": 3})
        assert response.status_code == 200
        assert response.json()["result"] == 5

    def test_subtract(self):
        response = client.post("/calc", json={"operation": "subtract", "a": 10, "b": 4})
        assert response.status_code == 200
        assert response.json()["result"] == 6

    def test_multiply(self):
        response = client.post("/calc", json={"operation": "multiply", "a": 3, "b": 7})
        assert response.status_code == 200
        assert response.json()["result"] == 21

    def test_divide(self):
        response = client.post("/calc", json={"operation": "divide", "a": 20, "b": 4})
        assert response.status_code == 200
        assert response.json()["result"] == 5

    def test_divide_by_zero(self):
        response = client.post("/calc", json={"operation": "divide", "a": 10, "b": 0})
        assert response.status_code == 400

    def test_invalid_operation(self):
        response = client.post("/calc", json={"operation": "modulo", "a": 10, "b": 3})
        assert response.status_code == 400
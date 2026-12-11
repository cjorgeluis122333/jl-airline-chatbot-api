import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import get_settings
from app.main import app

client = TestClient(app)


@pytest.mark.parametrize(
    ("configured", "sent", "status"),
    [
        ("", "", 404),
        ("", "x", 404),
        ("secret", "", 401),
        ("secret", "wrong", 401),
        ("secret", "secret", 200),
    ],
)
def test_admin_requires_token(monkeypatch, configured, sent, status):
    monkeypatch.setattr(get_settings(), "admin_token", SecretStr(configured))

    response = client.get("/admin/job", headers={"X-Admin-Token": sent})

    assert response.status_code == status

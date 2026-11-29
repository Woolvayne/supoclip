import hashlib
import hmac
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from src.api.routes import account, api_keys
from src.config import Config
from src.database import get_db
import src.database as database_module
from src.main import create_app
from src.services import mcp_oauth_service as oauth_module


def test_config_auto_confirm_email_respects_self_host_and_override(monkeypatch):
    monkeypatch.delenv("SELF_HOST", raising=False)
    monkeypatch.delenv("AUTO_CONFIRM_EMAIL", raising=False)
    assert Config().auto_confirm_email is False

    monkeypatch.setenv("SELF_HOST", "true")
    assert Config().auto_confirm_email is True

    monkeypatch.setenv("AUTO_CONFIRM_EMAIL", "false")
    assert Config().auto_confirm_email is False

    monkeypatch.setenv("SELF_HOST", "false")
    monkeypatch.setenv("AUTO_CONFIRM_EMAIL", "true")
    assert Config().auto_confirm_email is True


async def test_existing_unverified_account_auto_confirmed_for_api_keys(monkeypatch):
    user = SimpleNamespace(id="existing-user-1", email="existing@example.com", emailVerified=False)
    result = MagicMock()
    result.scalar_one_or_none.return_value = user
    db = SimpleNamespace(execute=AsyncMock(return_value=result), commit=AsyncMock())
    service = SimpleNamespace(
        create_api_key=AsyncMock(return_value={"id": "key-1", "key": "sk_auto_confirmed"}),
        list_api_keys=AsyncMock(return_value=[]),
        revoke_api_key=AsyncMock(return_value=True),
    )
    mail = SimpleNamespace(is_configured=False, send_created_email=AsyncMock())
    config = SimpleNamespace(
        backend_auth_secret="test-secret",
        allow_unsigned_backend_auth=False,
        auth_signature_ttl_seconds=300,
        auto_confirm_email=True,
    )
    monkeypatch.setattr(api_keys, "get_config", lambda: config)
    monkeypatch.setattr(api_keys, "ApiKeyService", lambda db: service)
    monkeypatch.setattr(api_keys, "ApiKeyEmailService", lambda cfg: mail)

    app = FastAPI()
    app.include_router(api_keys.router)
    app.dependency_overrides[get_db] = lambda: db

    ts = str(int(time.time()))
    headers = {
        "x-supoclip-user-id": user.id,
        "x-supoclip-ts": ts,
        "x-supoclip-signature": hmac.new(
            b"test-secret", f"{user.id}:{ts}".encode(), hashlib.sha256
        ).hexdigest(),
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        resp = await http.post("/api-keys/", headers=headers, json={"name": "Caddy Agent"})
        assert resp.status_code == 200
        assert resp.json()["api_key"]["key"] == "sk_auto_confirmed"
        assert user.emailVerified is True
        db.commit.assert_awaited()


async def test_existing_unverified_account_auto_confirmed_on_verification_endpoint(monkeypatch):
    user = SimpleNamespace(id="existing-user-2", email="existing2@example.com", emailVerified=False)
    result = MagicMock()
    result.scalar_one_or_none.return_value = user
    db = SimpleNamespace(execute=AsyncMock(return_value=result), commit=AsyncMock())
    config = SimpleNamespace(auto_confirm_email=True)

    monkeypatch.setattr(account, "get_config", lambda: config)
    monkeypatch.setattr(account, "get_authenticated_user_id", lambda req, cfg: user.id)

    app = FastAPI()
    app.include_router(account.router)
    app.dependency_overrides[get_db] = lambda: db

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        resp = await http.post(
            "/account/verification-email",
            json={"url": "https://89-144-42-185.sslip.io:1978/api/auth/verify-email?token=abc"},
        )
        assert resp.status_code == 200
        assert user.emailVerified is True
        db.commit.assert_awaited_once()


async def test_existing_unverified_account_auto_confirmed_in_mcp_oauth(monkeypatch):
    user = SimpleNamespace(id="existing-user-3", email="existing3@example.com", emailVerified=False)
    result = MagicMock()
    result.scalar_one_or_none.return_value = user
    db = SimpleNamespace(execute=AsyncMock(return_value=result), commit=AsyncMock())

    import src.config as config_module

    monkeypatch.setattr(
        config_module, "get_config", lambda: SimpleNamespace(auto_confirm_email=True)
    )
    svc = oauth_module.McpOAuthService(db, SimpleNamespace())
    loaded = await svc._user("existing-user-3")
    assert loaded.emailVerified is True
    db.commit.assert_awaited_once()


async def test_init_db_backfills_existing_accounts_when_auto_confirm_enabled(monkeypatch, tmp_path):
    executed_sql: list[str] = []

    class FakeConn:
        async def run_sync(self, fn):
            return None

        async def execute(self, clause, params=None):
            executed_sql.append(str(clause))
            res = MagicMock()
            res.scalar.return_value = 1
            return res

    class FakeBegin:
        async def __aenter__(self):
            return FakeConn()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    fake_engine = SimpleNamespace(begin=lambda: FakeBegin())
    monkeypatch.setattr(database_module, "get_engine", lambda: fake_engine)

    import src.config as config_module

    monkeypatch.setattr(
        config_module, "get_config", lambda: SimpleNamespace(auto_confirm_email=True)
    )
    await database_module.init_db()
    assert any(
        'UPDATE users' in sql and '"emailVerified" = TRUE' in sql for sql in executed_sql
    )


async def test_caddy_openapi_docs_and_cors_for_ai_agents():
    config = Config()
    config.cors_origins = ["https://89-144-42-185.sslip.io:1978", "https://89-144-42-185.sslip.io"]
    queue = SimpleNamespace(
        serving_requests=False,
        get_pool=AsyncMock(),
        close_pool=AsyncMock(),
    )
    app = create_app(config=config, queue_adapter=queue)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000") as http:
        caddy_headers = {
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "89-144-42-185.sslip.io:1978",
            "X-Forwarded-Prefix": "/api/v1",
        }
        root_resp = await http.get("/", headers=caddy_headers)
        assert root_resp.status_code == 200
        assert root_resp.json()["docs"] == "/api/v1/docs"
        assert root_resp.json()["openapi"] == "/api/v1/openapi.json"

        openapi_resp = await http.get("/openapi.json", headers=caddy_headers)
        assert openapi_resp.status_code == 200
        spec = openapi_resp.json()
        assert spec["servers"] == [{"url": "https://89-144-42-185.sslip.io:1978/api/v1"}]
        schemes = spec["components"]["securitySchemes"]
        assert "BearerAuth" in schemes
        assert "ApiKeyAuth" in schemes
        assert schemes["ApiKeyAuth"]["name"] == "x-api-key"

        docs_resp = await http.get("/docs", headers=caddy_headers)
        assert docs_resp.status_code == 200
        assert "'openapi.json'" in docs_resp.text or '"openapi.json"' in docs_resp.text

        cors_resp = await http.options(
            "/tasks/",
            headers={
                "Origin": "https://89-144-42-185.sslip.io:1978",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "Authorization, x-api-key",
            },
        )
        assert cors_resp.status_code == 200
        allowed_headers = cors_resp.headers.get("access-control-allow-headers", "").lower()
        assert "authorization" in allowed_headers
        assert "x-api-key" in allowed_headers

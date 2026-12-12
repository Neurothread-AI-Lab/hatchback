import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from app.config.settings import (
    DEFAULT_CORS_ORIGINS,
    get_cors_origins,
    get_jwt_algorithm,
    get_secret_key,
)
from app.models.tenant import Tenant
from app.services.auth import AuthService


def test_public_register_cannot_self_assign_admin_role(client, db_session):
    tenant = Tenant(name="Reg Tenant", subdomain="reg-tenant", is_active=True)
    db_session.add(tenant)
    db_session.commit()
    db_session.refresh(tenant)

    resp = client.post(
        "/auth/register",
        json={
            "username": "attacker",
            "email": "attacker@example.com",
            "password": "StrongPassword123!",
            "password_confirmation": "StrongPassword123!",
            "tenant_id": str(tenant.id),
            "role": "admin",
            "status": "banned",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["user"]["role"] == "client"
    assert body["user"]["status"] == "active"

    # Verify the issued JWT also carries the non-admin role
    payload = AuthService(db_session).decode_access_token(body["token"]["access_token"])
    assert payload is not None
    assert payload["role"] == "client"


def test_secret_key_missing_fails_fast(monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        get_secret_key()

    monkeypatch.setenv("SECRET_KEY", "   ")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        get_secret_key()


def test_secret_key_rejects_short_and_placeholder_values(monkeypatch):
    for short_key in ("x", "a" * 31, "   " + ("a" * 31) + "   "):
        monkeypatch.setenv("SECRET_KEY", short_key)
        with pytest.raises(RuntimeError, match="32"):
            get_secret_key()

    for placeholder in (
        "<generate-with-secrets-token-urlsafe>",
        "<GENERATE-WITH-SECRETS-TOKEN-URLSAFE>",
        "your_secret_key",
        "YOUR_SECRET_KEY",
        "changeme",
        "ChangeMe",
        "secret",
        "SECRET",
        "replace_with_a_real_secret_key_here",
    ):
        monkeypatch.setenv("SECRET_KEY", placeholder)
        with pytest.raises(RuntimeError, match="placeholder"):
            get_secret_key()

    valid_key = "a" * 32
    monkeypatch.setenv("SECRET_KEY", f"  {valid_key}  ")
    assert get_secret_key() == valid_key


def test_jwt_algorithm_validation(monkeypatch, tmp_path):
    monkeypatch.delenv("ALGORITHM", raising=False)
    assert get_jwt_algorithm() == "HS256"

    for alg in ("HS256", "HS384", "HS512"):
        monkeypatch.setenv("ALGORITHM", alg)
        assert get_jwt_algorithm() == alg

    for bad_alg in ("none", "RS256", "hs256", "", "  "):
        monkeypatch.setenv("ALGORITHM", bad_alg)
        with pytest.raises(RuntimeError, match="ALGORITHM"):
            get_jwt_algorithm()

    template_root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["SECRET_KEY"] = "valid-test-secret-key-at-least-32-chars"
    env["ALGORITHM"] = "none"
    env["PYTHONPATH"] = str(template_root)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", "import app.services.auth"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "ALGORITHM" in proc.stderr


def test_auth_module_import_fails_fast_without_secret_key(tmp_path):
    template_root = Path(__file__).resolve().parents[1]
    env = {k: v for k, v in os.environ.items() if k != "SECRET_KEY"}
    env["PYTHONPATH"] = str(template_root)
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    # Run from empty tmp_path so no local .env file can supply SECRET_KEY
    proc = subprocess.run(
        [sys.executable, "-c", "import app.services.auth"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "SECRET_KEY" in proc.stderr


def test_cors_settings_defaults_and_rejects_wildcard(monkeypatch):
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    origins = get_cors_origins()
    assert origins == DEFAULT_CORS_ORIGINS
    assert "*" not in origins

    # Explicit empty CORS_ORIGINS disables cross-origin access (does NOT fall back to localhost)
    for empty_val in ("", "   ", ","):
        monkeypatch.setenv("CORS_ORIGINS", empty_val)
        assert get_cors_origins() == []

    monkeypatch.setenv("CORS_ORIGINS", "https://app.example.com/, https://admin.example.com/ ")
    assert get_cors_origins() == ["https://app.example.com", "https://admin.example.com"]

    for bad_cors in (
        "*",
        "https://app.example.com,*",
        "https://*.example.com",
        "null",
        "NULL",
        "https://app.example.com, Null",
        "example.com",
        "ftp://example.com",
        "http://",
        "https://user@app.example.com",
    ):
        monkeypatch.setenv("CORS_ORIGINS", bad_cors)
        with pytest.raises(ValueError, match="CORS_ORIGINS"):
            get_cors_origins()


def test_cors_empty_env_blocks_localhost_origin(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "")
    custom_app = FastAPI()
    custom_app.add_middleware(
        CORSMiddleware,
        allow_origins=get_cors_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @custom_app.get("/ping")
    def ping():
        return {"ok": True}

    tc = TestClient(custom_app)
    resp = tc.get("/ping", headers={"Origin": "http://localhost:3000"})
    assert "access-control-allow-origin" not in resp.headers


def test_cors_headers_allow_configured_origin_and_block_unknown(client):
    # Default allowed origin
    allowed_origin = "http://localhost:3000"
    resp_allowed = client.get("/health", headers={"Origin": allowed_origin})
    assert resp_allowed.status_code == 200
    assert resp_allowed.headers.get("access-control-allow-origin") == allowed_origin
    assert resp_allowed.headers.get("access-control-allow-credentials") == "true"
    assert resp_allowed.headers.get("access-control-allow-origin") != "*"

    # Unknown origin must NOT be reflected
    unknown_origin = "https://evil.example.com"
    resp_unknown = client.get("/health", headers={"Origin": unknown_origin})
    assert resp_unknown.status_code == 200
    assert "access-control-allow-origin" not in resp_unknown.headers


def test_cors_custom_env_origin(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://custom.example.com")
    custom_app = FastAPI()
    custom_app.add_middleware(
        CORSMiddleware,
        allow_origins=get_cors_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @custom_app.get("/ping")
    def ping():
        return {"ok": True}

    tc = TestClient(custom_app)
    r_ok = tc.get("/ping", headers={"Origin": "https://custom.example.com"})
    assert r_ok.headers.get("access-control-allow-origin") == "https://custom.example.com"
    assert r_ok.headers.get("access-control-allow-credentials") == "true"

    r_bad = tc.get("/ping", headers={"Origin": "http://localhost:3000"})
    assert "access-control-allow-origin" not in r_bad.headers

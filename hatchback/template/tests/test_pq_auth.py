"""Comprehensive tests for post-quantum hybrid authentication in Hatchback."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import stat
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import bcrypt
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.tenant import Tenant
from app.security import tokens as tokens_module
from app.security.keys import (
    ALG_HS256,
    ALG_HYBRID_ED25519_MLDSA65,
    ALG_MLDSA65,
    KeyConfigurationError,
    PQKeyPair,
    PQPublicKey,
    b64url_decode,
    b64url_encode,
    generate_keypair,
    load_pq_keys_from_env,
)
from app.security.keys import main as keys_cli_main
from app.security.tokens import (
    DEFAULT_TOKEN_LEEWAY_SECONDS,
    ED25519_SIG_LEN,
    HYBRID_SIG_LEN,
    MLDSA65_SIG_LEN,
    TOKEN_TYPE_ACCESS,
    TOKEN_TYPE_RESET_PASSWORD,
    TokenConfigurationError,
    TokenExpiredError,
    TokenInvalidError,
    TokenManager,
    get_token_manager,
    reset_token_manager_cache,
)
from app.services.auth import DUMMY_BCRYPT_HASH, AuthService
from app.services.notification import NotificationService

STRONG_HS256_SECRET = "s3cr3t-k3y-w1th-pl3nty-0f-r4nd0m-3ntr0py-2026-xyz"


def _decode_part(segment: str) -> dict:
    raw = b64url_decode(segment)
    return json.loads(raw.decode("utf-8"))


def _flip_byte(data: bytes, index: int) -> bytes:
    buf = bytearray(data)
    buf[index] ^= 0x01
    return bytes(buf)


def _make_raw_token(header: dict, payload: dict, sig: bytes) -> str:
    h_b64 = b64url_encode(
        json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    p_b64 = b64url_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    s_b64 = b64url_encode(sig)
    return f"{h_b64}.{p_b64}.{s_b64}"


@pytest.fixture(autouse=True)
def _clean_token_cache():
    reset_token_manager_cache()
    yield
    reset_token_manager_cache()


# ---------------------------------------------------------------------------
# 1. Keypair generation, serialization, loading, and CLI
# ---------------------------------------------------------------------------


def test_keypair_generation_and_roundtrip_hybrid(tmp_path):
    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65)
    assert kp.alg == ALG_HYBRID_ED25519_MLDSA65
    assert kp.kid.startswith("pq-hyb-")
    assert kp.ed25519_private_key is not None
    assert kp.mldsa65_private_key is not None

    # Base64 round-trip
    kp_b64 = PQKeyPair.from_private_b64(kp.to_private_b64())
    pub_b64 = PQPublicKey.from_b64(kp.public_key.to_b64())
    assert kp_b64.kid == kp.kid
    assert kp_b64.public_key.mldsa65_raw_bytes() == pub_b64.mldsa65_raw_bytes()
    assert kp_b64.public_key.ed25519_raw_bytes() == pub_b64.ed25519_raw_bytes()

    # File persistence + restrictive 0600 permissions on private key
    priv_path = tmp_path / "keys" / "pq_private.json"
    pub_path = tmp_path / "keys" / "pq_public.json"
    kp.save(priv_path, pub_path)

    priv_mode = stat.S_IMODE(os.stat(priv_path).st_mode)
    assert priv_mode == 0o600

    loaded_kp = PQKeyPair.from_private_file(priv_path)
    loaded_pub = PQPublicKey.from_file(pub_path)
    assert loaded_kp.kid == kp.kid
    assert loaded_pub.kid == kp.kid
    assert loaded_kp.public_key.mldsa65_raw_bytes() == loaded_pub.mldsa65_raw_bytes()


def test_keypair_generation_pure_mldsa65():
    kp = generate_keypair(alg=ALG_MLDSA65, kid="custom-mldsa-1")
    assert kp.alg == ALG_MLDSA65
    assert kp.kid == "custom-mldsa-1"
    assert kp.ed25519_private_key is None
    assert len(kp.public_key.mldsa65_raw_bytes()) == 1952

    restored = PQKeyPair.from_private_json(kp.to_private_json())
    assert restored.alg == ALG_MLDSA65
    assert restored.kid == "custom-mldsa-1"
    assert restored.public_key.mldsa65_raw_bytes() == kp.public_key.mldsa65_raw_bytes()


def test_keys_cli_generate_files_and_env(tmp_path, capsys):
    out_dir = tmp_path / "cli_keys"
    rc = keys_cli_main(["generate", "--out-dir", str(out_dir), "--kid", "cli-test-1"])
    assert rc == 0
    assert (out_dir / "pq_private.json").is_file()
    assert (out_dir / "pq_public.json").is_file()
    assert stat.S_IMODE(os.stat(out_dir / "pq_private.json").st_mode) == 0o600

    # Refuses to overwrite without --force
    rc_dup = keys_cli_main(["generate", "--out-dir", str(out_dir)])
    assert rc_dup == 1

    # Env format outputs loadable base64 bundles
    capsys.readouterr()
    rc_env = keys_cli_main(["generate", "--format", "env"])
    assert rc_env == 0
    out = capsys.readouterr().out
    env_dict = dict(
        line.split("=", 1) for line in out.strip().splitlines() if "=" in line
    )
    assert env_dict["AUTH_TOKEN_ALGORITHM"] == ALG_HYBRID_ED25519_MLDSA65
    kp, pub = load_pq_keys_from_env(ALG_HYBRID_ED25519_MLDSA65, environ=env_dict)
    assert kp is not None
    assert kp.kid == env_dict["PQ_KEY_ID"]
    assert pub.kid == env_dict["PQ_KEY_ID"]


def test_load_pq_keys_ephemeral_warns_in_dev_and_fails_in_prod():
    for env_name in ("development", "dev", "local", "test", "testing"):
        with pytest.warns(UserWarning, match="EPHEMERAL"):
            kp, pub = load_pq_keys_from_env(
                ALG_HYBRID_ED25519_MLDSA65, environ={"APP_ENV": env_name}
            )
        assert kp is not None
        assert pub.kid == kp.kid

    # Explicit opt-in also permits ephemeral keys
    with pytest.warns(UserWarning, match="EPHEMERAL"):
        kp_opt, _ = load_pq_keys_from_env(
            ALG_HYBRID_ED25519_MLDSA65,
            environ={"APP_ENV": "staging", "ALLOW_EPHEMERAL_PQ_KEYS": "1"},
        )
    assert kp_opt is not None

    # Unset, staging, production, and unknown envs fail closed
    for fail_env in (
        {},
        {"APP_ENV": "staging"},
        {"APP_ENV": "production"},
        {"APP_ENV": "prod"},
    ):
        with pytest.raises(KeyConfigurationError, match="not configured"):
            load_pq_keys_from_env(ALG_HYBRID_ED25519_MLDSA65, environ=fail_env)


def test_load_pq_keys_rejects_mismatched_keypair_and_public_key():
    kp1 = generate_keypair()
    kp2 = generate_keypair()
    with pytest.raises(KeyConfigurationError, match="does not match"):
        load_pq_keys_from_env(
            ALG_HYBRID_ED25519_MLDSA65,
            environ={
                "PQ_SIGNING_KEY_B64": kp1.to_private_b64(),
                "PQ_PUBLIC_KEY_B64": kp2.public_key.to_b64(),
            },
        )


# ---------------------------------------------------------------------------
# 2. Sign / verify round trip & hybrid dual-signature guarantees
# ---------------------------------------------------------------------------


def test_hybrid_sign_verify_round_trip():
    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65)
    tm = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp)

    token = tm.create_token({"id": "user-1", "tenant_id": "tenant-1"})
    parts = token.split(".")
    assert len(parts) == 3

    header = _decode_part(parts[0])
    assert header == {"alg": ALG_HYBRID_ED25519_MLDSA65, "kid": kp.kid, "typ": "JWT"}

    sig_bytes = b64url_decode(parts[2])
    assert len(sig_bytes) == HYBRID_SIG_LEN

    payload = tm.verify_token(token, expected_type=TOKEN_TYPE_ACCESS)
    assert payload["id"] == "user-1"
    assert payload["tenant_id"] == "tenant-1"
    assert payload["type"] == TOKEN_TYPE_ACCESS
    assert payload["iss"] == "hatchback"
    assert payload["aud"] == "hatchback-api"
    assert isinstance(payload["iat"], int)
    assert isinstance(payload["nbf"], int)
    assert isinstance(payload["exp"], int)
    assert payload["exp"] > payload["iat"]


def test_pure_mldsa65_sign_verify_and_verify_only_mode():
    kp = generate_keypair(alg=ALG_MLDSA65)
    signer = TokenManager(algorithm=ALG_MLDSA65, keypair=kp)
    verifier = TokenManager(algorithm=ALG_MLDSA65, public_key=kp.public_key)

    token = signer.create_token({"sub": "u-42"})
    sig_bytes = b64url_decode(token.split(".")[2])
    assert len(sig_bytes) == MLDSA65_SIG_LEN

    payload = verifier.verify_token(token, expected_type=TOKEN_TYPE_ACCESS)
    assert payload["sub"] == "u-42"

    with pytest.raises(TokenConfigurationError, match="verify-only"):
        verifier.create_token({"sub": "u-42"})


def test_hybrid_requires_both_ed25519_and_mldsa65_signatures():
    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65)
    tm = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp)
    token = tm.create_token({"sub": "user-1"})
    h_b64, p_b64, s_b64 = token.split(".")
    sig = b64url_decode(s_b64)
    assert len(sig) == ED25519_SIG_LEN + MLDSA65_SIG_LEN

    # Corrupt ONLY the Ed25519 component (byte 0); ML-DSA-65 remains intact
    bad_ed_sig = _flip_byte(sig, 0)
    with pytest.raises(TokenInvalidError):
        tm.verify_token(f"{h_b64}.{p_b64}.{b64url_encode(bad_ed_sig)}")

    # Corrupt ONLY the ML-DSA-65 component (byte 64); Ed25519 remains intact
    bad_pq_sig = _flip_byte(sig, ED25519_SIG_LEN)
    with pytest.raises(TokenInvalidError):
        tm.verify_token(f"{h_b64}.{p_b64}.{b64url_encode(bad_pq_sig)}")

    # Truncated signature containing only Ed25519 or only ML-DSA-65
    with pytest.raises(TokenInvalidError):
        tm.verify_token(f"{h_b64}.{p_b64}.{b64url_encode(sig[:ED25519_SIG_LEN])}")
    with pytest.raises(TokenInvalidError):
        tm.verify_token(f"{h_b64}.{p_b64}.{b64url_encode(sig[ED25519_SIG_LEN:])}")


# ---------------------------------------------------------------------------
# 3. Tampering, wrong key, alg confusion, expiry, and token-type separation
# ---------------------------------------------------------------------------


def test_tampered_payload_header_and_signature_rejected():
    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65)
    tm = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp)
    token = tm.create_token({"id": "user-1", "role": "client"})
    h_b64, p_b64, s_b64 = token.split(".")

    # Tampered payload (privilege escalation attempt)
    payload = _decode_part(p_b64)
    payload["role"] = "admin"
    tampered_p = b64url_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    with pytest.raises(TokenInvalidError):
        tm.verify_token(f"{h_b64}.{tampered_p}.{s_b64}")

    # Tampered header (extra field)
    header = _decode_part(h_b64)
    header["x"] = "1"
    tampered_h = b64url_encode(
        json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    with pytest.raises(TokenInvalidError):
        tm.verify_token(f"{tampered_h}.{p_b64}.{s_b64}")

    # Tampered signature last byte
    bad_sig = _flip_byte(b64url_decode(s_b64), HYBRID_SIG_LEN - 1)
    with pytest.raises(TokenInvalidError):
        tm.verify_token(f"{h_b64}.{p_b64}.{b64url_encode(bad_sig)}")


def test_wrong_key_rejected_even_with_matching_kid():
    kp1 = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65, kid="shared-kid")
    kp2 = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65, kid="shared-kid")
    kp3 = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65, kid="other-kid")

    tm1 = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp1)
    tm2 = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp2)
    tm3 = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp3)

    token = tm1.create_token({"sub": "u-1"})
    with pytest.raises(TokenInvalidError):
        tm2.verify_token(token)
    with pytest.raises(TokenInvalidError):
        tm3.verify_token(token)


def test_alg_confusion_none_and_downgrade_attacks_rejected():
    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65)
    hybrid_tm = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp)

    now = int(datetime.now(timezone.utc).timestamp())
    claims = {
        "sub": "u-1",
        "type": TOKEN_TYPE_ACCESS,
        "iat": now,
        "nbf": now,
        "exp": now + 300,
        "iss": "hatchback",
        "aud": "hatchback-api",
    }

    # 1. alg: "none" / "NONE"
    for none_alg in ("none", "NONE", "None", ""):
        forged = _make_raw_token({"alg": none_alg, "typ": "JWT"}, claims, b"")
        with pytest.raises(TokenInvalidError):
            hybrid_tm.verify_token(forged)

    # 2. Classic asymmetric-to-HS256 confusion using public key bytes as HMAC key
    pub_bytes = kp.public_key.mldsa65_raw_bytes()
    h_json = json.dumps(
        {"alg": "HS256", "kid": kp.kid, "typ": "JWT"}, separators=(",", ":")
    ).encode()
    h_b64 = b64url_encode(h_json)
    p_b64 = b64url_encode(json.dumps(claims, separators=(",", ":")).encode())
    hmac_sig = hmac.new(
        pub_bytes, f"{h_b64}.{p_b64}".encode("ascii"), hashlib.sha256
    ).digest()
    hs_forged = f"{h_b64}.{p_b64}.{b64url_encode(hmac_sig)}"
    with pytest.raises(TokenInvalidError):
        hybrid_tm.verify_token(hs_forged)

    # 3. Downgrade from EdDSA+ML-DSA-65 to pure ML-DSA-65 (even with same ML-DSA key)
    pure_kp = PQKeyPair(
        alg=ALG_MLDSA65,
        kid=kp.kid,
        mldsa65_private_key=kp.mldsa65_private_key,
    )
    pure_tm = TokenManager(algorithm=ALG_MLDSA65, keypair=pure_kp)
    pure_token = pure_tm.create_token({"sub": "u-1"})
    with pytest.raises(TokenInvalidError):
        hybrid_tm.verify_token(pure_token)

    # And vice versa: hybrid token rejected by pure ML-DSA-65 verifier
    hybrid_token = hybrid_tm.create_token({"sub": "u-1"})
    with pytest.raises(TokenInvalidError):
        pure_tm.verify_token(hybrid_token)

    # 4. Malformed tokens (bad structure, padding '=', non-JSON)
    for bad in [
        "",
        "not-a-token",
        "a.b",
        "a.b.c.d",
        f"{h_b64}==.{p_b64}.{b64url_encode(hmac_sig)}",
        "!!!.!!!.!!!",
        base64.urlsafe_b64encode(b"not-json").rstrip(b"=").decode() + ".e30.e30",
    ]:
        with pytest.raises(TokenInvalidError):
            hybrid_tm.verify_token(bad)


def test_expired_nbf_and_claim_validation():
    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65)
    tm = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp)

    past = datetime.now(timezone.utc) - timedelta(minutes=10)
    expired_token = tm.create_token(
        {"sub": "u-1"}, expires_delta=timedelta(minutes=5), now=past
    )
    with pytest.raises(TokenExpiredError):
        tm.verify_token(expired_token)

    # Token issued in the future (iat)
    future = datetime.now(timezone.utc) + timedelta(minutes=10)
    future_token = tm.create_token(
        {"sub": "u-1"}, expires_delta=timedelta(minutes=30), now=future
    )
    with pytest.raises(TokenInvalidError, match="iat"):
        tm.verify_token(future_token)

    # Token with valid iat=now but future nbf (exercises nbf check directly)
    now_dt = datetime.now(timezone.utc)
    now_ts = int(now_dt.timestamp())
    nbf_claims = {
        "sub": "u-1",
        "type": TOKEN_TYPE_ACCESS,
        "iat": now_ts,
        "nbf": now_ts + 600,
        "exp": now_ts + 1200,
        "iss": "hatchback",
        "aud": "hatchback-api",
    }
    hdr = {"alg": ALG_HYBRID_ED25519_MLDSA65, "kid": kp.kid, "typ": "JWT"}
    h_nbf = b64url_encode(
        json.dumps(hdr, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    p_nbf = b64url_encode(
        json.dumps(nbf_claims, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    sig_nbf = tm._sign(f"{h_nbf}.{p_nbf}".encode("ascii"))
    with pytest.raises(TokenInvalidError, match="nbf"):
        tm.verify_token(f"{h_nbf}.{p_nbf}.{b64url_encode(sig_nbf)}", now=now_dt)

    # Token missing exp, boolean exp, missing iat, missing type
    base_iss_aud = {"iss": "hatchback", "aud": "hatchback-api"}
    for bad_claims in (
        {"sub": "u-1", "type": TOKEN_TYPE_ACCESS, "iat": now_ts, **base_iss_aud},
        {
            "sub": "u-1",
            "type": TOKEN_TYPE_ACCESS,
            "iat": now_ts,
            "exp": True,
            **base_iss_aud,
        },
        {
            "sub": "u-1",
            "type": TOKEN_TYPE_ACCESS,
            "exp": now_ts + 300,
            **base_iss_aud,
        },
        {"sub": "u-1", "iat": now_ts, "exp": now_ts + 300, **base_iss_aud},
    ):
        hdr = {"alg": ALG_HYBRID_ED25519_MLDSA65, "kid": kp.kid, "typ": "JWT"}
        h_b64 = b64url_encode(
            json.dumps(hdr, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        p_json = json.dumps(bad_claims, separators=(",", ":"), sort_keys=True)
        p_b64 = b64url_encode(p_json.encode("utf-8"))
        sig = tm._sign(f"{h_b64}.{p_b64}".encode("ascii"))
        with pytest.raises(TokenInvalidError):
            tm.verify_token(f"{h_b64}.{p_b64}.{b64url_encode(sig)}")

    # Issuer / audience mismatch
    other_tm = TokenManager(
        algorithm=ALG_HYBRID_ED25519_MLDSA65,
        keypair=kp,
        issuer="other-issuer",
        audience="hatchback-api",
    )
    token = tm.create_token({"sub": "u-1"})
    with pytest.raises(TokenInvalidError):
        other_tm.verify_token(token)


def test_load_pq_keys_from_file_paths_and_kid_override(tmp_path):
    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65)
    priv_path = tmp_path / "pq_private.json"
    pub_path = tmp_path / "pq_public.json"
    kp.save(priv_path, pub_path)

    tm = TokenManager.from_env(
        environ={
            "AUTH_TOKEN_ALGORITHM": ALG_HYBRID_ED25519_MLDSA65,
            "PQ_SIGNING_KEY_PATH": str(priv_path),
            "PQ_PUBLIC_KEY_PATH": str(pub_path),
            "PQ_KEY_ID": "prod-2026-rot1",
        }
    )
    token = tm.create_token({"id": "u-99"})
    assert _decode_part(token.split(".")[0])["kid"] == "prod-2026-rot1"
    assert tm.verify_token(token)["id"] == "u-99"


def test_wrong_token_type_rejected():
    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65)
    tm = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp)

    access_token = tm.create_token({"id": "u-1"}, token_type=TOKEN_TYPE_ACCESS)
    reset_token = tm.create_token({"sub": "u-1"}, token_type=TOKEN_TYPE_RESET_PASSWORD)

    with pytest.raises(TokenInvalidError):
        tm.verify_token(reset_token, expected_type=TOKEN_TYPE_ACCESS)
    with pytest.raises(TokenInvalidError):
        tm.verify_token(access_token, expected_type=TOKEN_TYPE_RESET_PASSWORD)


# ---------------------------------------------------------------------------
# 4. Legacy HS256 opt-in & fail-fast on missing/placeholder SECRET_KEY
# ---------------------------------------------------------------------------


def test_legacy_hs256_mode_works_when_explicitly_configured(monkeypatch):
    monkeypatch.setenv("AUTH_TOKEN_ALGORITHM", ALG_HS256)
    monkeypatch.setenv("SECRET_KEY", STRONG_HS256_SECRET)

    tm = TokenManager.from_env()
    assert tm.algorithm == ALG_HS256

    token = tm.create_token({"id": "u-1"})
    header = _decode_part(token.split(".")[0])
    assert header == {"alg": "HS256", "typ": "JWT"}

    payload = tm.verify_token(token, expected_type=TOKEN_TYPE_ACCESS)
    assert payload["id"] == "u-1"
    assert payload["type"] == TOKEN_TYPE_ACCESS

    # Rejects wrong secret & alg:none
    other_tm = TokenManager(
        algorithm=ALG_HS256,
        secret_key="different-strong-secret-key-with-plenty-of-length-999",
    )
    with pytest.raises(TokenInvalidError):
        other_tm.verify_token(token)


@pytest.mark.parametrize(
    "bad_secret",
    [
        None,
        "",
        "   ",
        "your_secret_key",
        "CHANGE_THIS_TO_A_STRONG_SECRET_KEY_IN_PRODUCTION",
    ],
)
def test_hs256_fails_fast_without_strong_secret(monkeypatch, bad_secret):
    monkeypatch.setenv("AUTH_TOKEN_ALGORITHM", ALG_HS256)
    if bad_secret is None:
        monkeypatch.delenv("SECRET_KEY", raising=False)
    else:
        monkeypatch.setenv("SECRET_KEY", bad_secret)

    with pytest.raises(TokenConfigurationError):
        TokenManager.from_env()


def test_legacy_algorithm_env_var_fallback_warns(monkeypatch):
    monkeypatch.delenv("AUTH_TOKEN_ALGORITHM", raising=False)
    monkeypatch.setenv("ALGORITHM", ALG_HS256)
    monkeypatch.setenv("SECRET_KEY", STRONG_HS256_SECRET)

    with pytest.warns(DeprecationWarning, match="ALGORITHM is deprecated"):
        tm = TokenManager.from_env()
    assert tm.algorithm == ALG_HS256


# ---------------------------------------------------------------------------
# 5. bcrypt timing-mitigation dummy hash validity
# ---------------------------------------------------------------------------


def test_dummy_bcrypt_hash_is_valid_cost12_hash():
    assert len(DUMMY_BCRYPT_HASH) == 60
    assert DUMMY_BCRYPT_HASH.startswith("$2b$12$")
    # Must execute real bcrypt verification without raising ValueError
    assert not bcrypt.checkpw(
        b"definitely-not-the-dummy-pw", DUMMY_BCRYPT_HASH.encode()
    )


# ---------------------------------------------------------------------------
# 6. End-to-end HTTP flows: register, login, protected route, password reset
# ---------------------------------------------------------------------------


def _create_active_tenant(db_session) -> str:
    tenant = Tenant(name="Acme PQ", subdomain="acme-pq", is_active=True)
    db_session.add(tenant)
    db_session.commit()
    db_session.refresh(tenant)
    return str(tenant.id)


def test_e2e_register_login_and_protected_endpoint_with_pq_token(
    client, db_session, monkeypatch
):
    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65)
    monkeypatch.setenv("AUTH_TOKEN_ALGORITHM", ALG_HYBRID_ED25519_MLDSA65)
    monkeypatch.setenv("PQ_SIGNING_KEY_B64", kp.to_private_b64())
    monkeypatch.setenv("PQ_PUBLIC_KEY_B64", kp.public_key.to_b64())

    tenant_id = _create_active_tenant(db_session)

    # 1. Register -> receives PQ hybrid bearer token
    reg_resp = client.post(
        "/auth/register",
        json={
            "username": "alice",
            "email": "alice@example.com",
            "password": "StrongPassword123!",
            "password_confirmation": "StrongPassword123!",
            "tenant_id": tenant_id,
            "name": "Alice",
            "surname": "Quantum",
        },
    )
    assert reg_resp.status_code == 200, reg_resp.text
    reg_body = reg_resp.json()
    assert reg_body["token"]["token_type"] == "bearer"
    reg_token = reg_body["token"]["access_token"]
    assert _decode_part(reg_token.split(".")[0])["alg"] == ALG_HYBRID_ED25519_MLDSA65

    # Access protected endpoint with register token
    me_resp = client.get("/users/me", headers={"Authorization": f"Bearer {reg_token}"})
    assert me_resp.status_code == 200
    assert me_resp.json()["username"] == "alice"

    # 2. Login -> receives fresh PQ hybrid bearer token
    login_resp = client.post(
        "/auth/login",
        json={
            "username": "alice",
            "password": "StrongPassword123!",
            "tenant_id": tenant_id,
        },
    )
    assert login_resp.status_code == 200, login_resp.text
    login_body = login_resp.json()
    assert login_body["token"]["token_type"] == "bearer"
    login_token = login_body["token"]["access_token"]
    assert _decode_part(login_token.split(".")[0])["alg"] == ALG_HYBRID_ED25519_MLDSA65

    # Protected endpoint succeeds with login token
    me_resp2 = client.get(
        "/users/me", headers={"Authorization": f"Bearer {login_token}"}
    )
    assert me_resp2.status_code == 200
    assert me_resp2.json()["email"] == "alice@example.com"

    # Tampered token rejected with 401
    h, p, s = login_token.split(".")
    bad_sig = b64url_encode(_flip_byte(b64url_decode(s), 0))
    tampered_resp = client.get(
        "/users/me", headers={"Authorization": f"Bearer {h}.{p}.{bad_sig}"}
    )
    assert tampered_resp.status_code == 401

    # Non-existent user fails with 401 (exercising valid dummy bcrypt hash)
    bad_user_resp = client.post(
        "/auth/login",
        json={
            "username": "nobody",
            "password": "WrongPassword123!",
            "tenant_id": tenant_id,
        },
    )
    assert bad_user_resp.status_code == 401


def test_e2e_password_reset_with_pq_reset_token_and_type_isolation(
    client, db_session, monkeypatch
):
    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65)
    for var in (
        "PQ_PUBLIC_KEY_PATH",
        "PQ_PUBLIC_KEY_B64",
        "PQ_KEY_ID",
        "PQ_VERIFY_KEYS_PATH",
        "PQ_VERIFY_KEYS_B64",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AUTH_TOKEN_ALGORITHM", ALG_HYBRID_ED25519_MLDSA65)
    monkeypatch.setenv("PQ_SIGNING_KEY_B64", kp.to_private_b64())

    tenant_id = _create_active_tenant(db_session)

    reg_resp = client.post(
        "/auth/register",
        json={
            "username": "bob",
            "email": "bob@example.com",
            "password": "OldPassword123!",
            "password_confirmation": "OldPassword123!",
            "tenant_id": tenant_id,
        },
    )
    assert reg_resp.status_code == 200
    access_token = reg_resp.json()["token"]["access_token"]

    # Capture reset token emitted by forgot-password
    captured_tokens = []

    def _capture_email(self, to_email: str, token: str):
        captured_tokens.append((to_email, token))

    with patch.object(
        NotificationService, "send_password_recovery_email", _capture_email
    ):
        fp_resp = client.post(
            "/auth/forgot-password",
            json={"email": "bob@example.com", "tenant_id": tenant_id},
        )
    assert fp_resp.status_code == 200
    assert len(captured_tokens) == 1
    _, reset_token = captured_tokens[0]

    # Reset token uses PQ hybrid alg and type=reset_password
    assert _decode_part(reset_token.split(".")[0])["alg"] == ALG_HYBRID_ED25519_MLDSA65
    assert _decode_part(reset_token.split(".")[1])["type"] == TOKEN_TYPE_RESET_PASSWORD

    # Reset token MUST NOT grant access to protected endpoints
    protected_with_reset = client.get(
        "/users/me", headers={"Authorization": f"Bearer {reset_token}"}
    )
    assert protected_with_reset.status_code == 401

    # Access token MUST NOT work on /auth/reset-password
    reset_with_access = client.post(
        "/auth/reset-password",
        json={
            "token": access_token,
            "new_password": "NewPassword456!",
            "confirm_password": "NewPassword456!",
        },
    )
    assert reset_with_access.status_code == 400

    # Valid PQ reset token resets the password
    reset_resp = client.post(
        "/auth/reset-password",
        json={
            "token": reset_token,
            "new_password": "NewPassword456!",
            "confirm_password": "NewPassword456!",
        },
    )
    assert reset_resp.status_code == 200

    # Old password fails; new password succeeds
    old_login = client.post(
        "/auth/login",
        json={
            "username": "bob",
            "password": "OldPassword123!",
            "tenant_id": tenant_id,
        },
    )
    assert old_login.status_code == 401

    new_login = client.post(
        "/auth/login",
        json={
            "username": "bob",
            "password": "NewPassword456!",
            "tenant_id": tenant_id,
        },
    )
    assert new_login.status_code == 200


def test_e2e_legacy_hs256_login_and_protected_endpoint(
    client, db_session, monkeypatch
):
    monkeypatch.setenv("AUTH_TOKEN_ALGORITHM", ALG_HS256)
    monkeypatch.setenv("SECRET_KEY", STRONG_HS256_SECRET)

    tenant_id = _create_active_tenant(db_session)

    reg_resp = client.post(
        "/auth/register",
        json={
            "username": "legacyuser",
            "email": "legacy@example.com",
            "password": "LegacyPassword123!",
            "password_confirmation": "LegacyPassword123!",
            "tenant_id": tenant_id,
        },
    )
    assert reg_resp.status_code == 200
    token = reg_resp.json()["token"]["access_token"]
    assert _decode_part(token.split(".")[0])["alg"] == ALG_HS256

    me_resp = client.get("/users/me", headers={"Authorization": f"Bearer {token}"})
    assert me_resp.status_code == 200
    assert me_resp.json()["username"] == "legacyuser"

    # AuthService direct decode_access_token matches
    auth_service = AuthService(db_session)
    payload = auth_service.decode_access_token(token)
    assert payload is not None
    assert payload["username"] == "legacyuser"


# ---------------------------------------------------------------------------
# 7. Security & operational hardening regressions (PR3-B1..B9, NB2..NB9)
# ---------------------------------------------------------------------------


def _sign_raw_parts(tm: TokenManager, header_bytes: bytes, payload_bytes: bytes) -> str:
    h_b64 = b64url_encode(header_bytes)
    p_b64 = b64url_encode(payload_bytes)
    sig = tm._sign(f"{h_b64}.{p_b64}".encode("ascii"))
    return f"{h_b64}.{p_b64}.{b64url_encode(sig)}"


def test_non_ascii_kid_and_type_rejected_as_token_invalid_and_http_401(
    client, db_session, monkeypatch
):
    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65)
    for var in (
        "PQ_PUBLIC_KEY_PATH",
        "PQ_PUBLIC_KEY_B64",
        "PQ_KEY_ID",
        "PQ_VERIFY_KEYS_PATH",
        "PQ_VERIFY_KEYS_B64",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AUTH_TOKEN_ALGORITHM", ALG_HYBRID_ED25519_MLDSA65)
    monkeypatch.setenv("PQ_SIGNING_KEY_B64", kp.to_private_b64())

    tm = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp)
    now_ts = int(datetime.now(timezone.utc).timestamp())
    valid_claims = {
        "sub": "u-1",
        "type": TOKEN_TYPE_ACCESS,
        "iat": now_ts,
        "nbf": now_ts,
        "exp": now_ts + 300,
        "iss": "hatchback",
        "aud": "hatchback-api",
    }

    non_ascii_kid_token = _make_raw_token(
        {"alg": ALG_HYBRID_ED25519_MLDSA65, "typ": "JWT", "kid": "é"},
        valid_claims,
        b"\x00" * HYBRID_SIG_LEN,
    )
    with pytest.raises(TokenInvalidError):
        tm.verify_token(non_ascii_kid_token)

    # HTTP protected endpoint returns 401 (never 500 TypeError)
    resp = client.get(
        "/users/me", headers={"Authorization": f"Bearer {non_ascii_kid_token}"}
    )
    assert resp.status_code == 401

    # Password reset endpoint returns 400 (never 500 TypeError)
    reset_resp = client.post(
        "/auth/reset-password",
        json={
            "token": non_ascii_kid_token,
            "new_password": "NewPassword456!",
            "confirm_password": "NewPassword456!",
        },
    )
    assert reset_resp.status_code == 400

    # Non-ASCII type in signed payload also yields TokenInvalidError (never TypeError)
    non_ascii_type_token = _sign_raw_parts(
        tm,
        json.dumps(
            {"alg": ALG_HYBRID_ED25519_MLDSA65, "typ": "JWT", "kid": kp.kid},
            separators=(",", ":"),
        ).encode("utf-8"),
        json.dumps(
            {**valid_claims, "type": "accès"}, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8"),
    )
    with pytest.raises(TokenInvalidError):
        tm.verify_token(non_ascii_type_token)

    # PQPublicKey / PQKeyPair enforce printable ASCII <= 128 chars for kid
    for bad_kid in ("", " ", " leading", "é-key", "x\nline", "a" * 129):
        with pytest.raises(KeyConfigurationError):
            generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65, kid=bad_kid)
        with pytest.raises(KeyConfigurationError):
            PQPublicKey(
                alg=ALG_HYBRID_ED25519_MLDSA65,
                kid=bad_kid,
                mldsa65_public_key=kp.public_key.mldsa65_public_key,
                ed25519_public_key=kp.public_key.ed25519_public_key,
            )


def test_non_finite_huge_bool_string_timestamps_rejected():
    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65)
    tm = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp)
    now_ts = int(datetime.now(timezone.utc).timestamp())
    header_bytes = json.dumps(
        {"alg": ALG_HYBRID_ED25519_MLDSA65, "typ": "JWT", "kid": kp.kid},
        separators=(",", ":"),
    ).encode("utf-8")

    # Signed tokens with NaN / Infinity / -Infinity / 10**400 / bool / string
    raw_payloads = [
        '{"aud":"hatchback-api","exp":NaN,"iat":NaN,"iss":"hatchback",'
        '"nbf":NaN,"sub":"u-1","type":"access"}',
        f'{{"aud":"hatchback-api","exp":Infinity,"iat":{now_ts},'
        '"iss":"hatchback","sub":"u-1","type":"access"}',
        f'{{"aud":"hatchback-api","exp":-Infinity,"iat":{now_ts},'
        '"iss":"hatchback","sub":"u-1","type":"access"}',
        f'{{"aud":"hatchback-api","exp":{10**400},"iat":{now_ts},'
        '"iss":"hatchback","sub":"u-1","type":"access"}',
        f'{{"aud":"hatchback-api","exp":{now_ts + 300},"iat":{10**400},'
        '"iss":"hatchback","sub":"u-1","type":"access"}',
        f'{{"aud":"hatchback-api","exp":{now_ts + 300},"iat":{now_ts},'
        f'"iss":"hatchback","nbf":{10**400},"sub":"u-1","type":"access"}}',
        f'{{"aud":"hatchback-api","exp":{now_ts + 300},"iat":true,'
        '"iss":"hatchback","sub":"u-1","type":"access"}',
        f'{{"aud":"hatchback-api","exp":"{now_ts + 300}","iat":{now_ts},'
        '"iss":"hatchback","sub":"u-1","type":"access"}',
    ]
    for raw_payload in raw_payloads:
        tok = _sign_raw_parts(tm, header_bytes, raw_payload.encode("utf-8"))
        with pytest.raises(TokenInvalidError):
            tm.verify_token(tok)

    # Outgoing create_token also refuses NaN / Infinity
    with pytest.raises(ValueError):
        tm.create_token({"bad": float("nan")})


def test_duplicate_json_keys_rejected_in_header_and_payload():
    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65)
    tm = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp)
    now_ts = int(datetime.now(timezone.utc).timestamp())

    good_header = json.dumps(
        {"alg": ALG_HYBRID_ED25519_MLDSA65, "typ": "JWT", "kid": kp.kid},
        separators=(",", ":"),
    ).encode("utf-8")
    dup_payload = (
        f'{{"role":"client","role":"admin","sub":"u-1","type":"access",'
        f'"iat":{now_ts},"exp":{now_ts + 300},"iss":"hatchback","aud":"hatchback-api"}}'
    ).encode("utf-8")
    with pytest.raises(TokenInvalidError, match="Duplicate"):
        tm.verify_token(_sign_raw_parts(tm, good_header, dup_payload))

    dup_header = (
        f'{{"alg":"{ALG_HYBRID_ED25519_MLDSA65}","alg":"{ALG_HYBRID_ED25519_MLDSA65}",'
        f'"typ":"JWT","kid":"{kp.kid}"}}'
    ).encode("utf-8")
    good_payload = json.dumps(
        {
            "sub": "u-1",
            "type": "access",
            "iat": now_ts,
            "exp": now_ts + 300,
            "iss": "hatchback",
            "aud": "hatchback-api",
        },
        separators=(",", ":"),
    ).encode("utf-8")
    with pytest.raises(TokenInvalidError, match="Duplicate"):
        tm.verify_token(_sign_raw_parts(tm, dup_header, good_payload))


def test_startup_fail_fast_and_config_error_not_swallowed(db_session, monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_TOKEN_ALGORITHM", ALG_HYBRID_ED25519_MLDSA65)
    for var in (
        "PQ_SIGNING_KEY_PATH",
        "PQ_PUBLIC_KEY_PATH",
        "PQ_SIGNING_KEY_B64",
        "PQ_PUBLIC_KEY_B64",
        "PQ_VERIFY_KEYS_PATH",
        "PQ_VERIFY_KEYS_B64",
        "PQ_KEY_ID",
        "ALLOW_EPHEMERAL_PQ_KEYS",
    ):
        monkeypatch.delenv(var, raising=False)
    reset_token_manager_cache()

    with pytest.raises(TokenConfigurationError):
        with TestClient(app):
            pass

    # AuthService must NOT swallow TokenConfigurationError as None / 401
    auth_service = AuthService(db_session)
    with pytest.raises(TokenConfigurationError):
        auth_service.decode_access_token("a.b.c")
    with pytest.raises(TokenConfigurationError):
        auth_service.decode_password_reset_token("a.b.c")


def test_key_rotation_keyring_and_file_mtime_reload(tmp_path, monkeypatch):
    kp_old = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65, kid="rot-old")
    kp_new = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65, kid="rot-new")
    kp_unknown = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65, kid="rot-unknown")

    old_tm = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp_old)
    new_tm = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp_new)
    unknown_tm = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp_unknown)

    old_tok = old_tm.create_token({"sub": "u-old"})
    new_tok = new_tm.create_token({"sub": "u-new"})
    unknown_tok = unknown_tm.create_token({"sub": "u-unknown"})

    priv_path = tmp_path / "pq_private.json"
    pub_path = tmp_path / "pq_public.json"
    kp_new.save(priv_path, pub_path)

    verify_path = tmp_path / "pq_verify_keys.json"
    verify_path.write_text(
        json.dumps([kp_old.public_key.to_dict()]), encoding="utf-8"
    )

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_TOKEN_ALGORITHM", ALG_HYBRID_ED25519_MLDSA65)
    monkeypatch.setenv("PQ_SIGNING_KEY_PATH", str(priv_path))
    monkeypatch.setenv("PQ_PUBLIC_KEY_PATH", str(pub_path))
    monkeypatch.setenv("PQ_VERIFY_KEYS_PATH", str(verify_path))
    reset_token_manager_cache()

    mgr = get_token_manager()
    assert mgr.verify_token(old_tok)["sub"] == "u-old"
    assert mgr.verify_token(new_tok)["sub"] == "u-new"
    with pytest.raises(TokenInvalidError, match="kid"):
        mgr.verify_token(unknown_tok)

    # Missing kid rejected with no fallback
    h_no_kid = b64url_encode(
        json.dumps({"alg": ALG_HYBRID_ED25519_MLDSA65, "typ": "JWT"}).encode("utf-8")
    )
    _, p_seg, s_seg = new_tok.split(".")
    with pytest.raises(TokenInvalidError, match="kid"):
        mgr.verify_token(f"{h_no_kid}.{p_seg}.{s_seg}")

    # Verify-only via PQ_VERIFY_KEYS_B64 alone
    b64_ring = base64.b64encode(
        json.dumps([kp_old.public_key.to_dict(), kp_new.public_key.to_dict()]).encode(
            "utf-8"
        )
    ).decode("ascii")
    vo_mgr = TokenManager.from_env(
        environ={
            "APP_ENV": "production",
            "AUTH_TOKEN_ALGORITHM": ALG_HYBRID_ED25519_MLDSA65,
            "PQ_VERIFY_KEYS_B64": b64_ring,
        }
    )
    assert vo_mgr.verify_token(old_tok)["sub"] == "u-old"
    assert vo_mgr.verify_token(new_tok)["sub"] == "u-new"
    with pytest.raises(TokenConfigurationError, match="verify-only"):
        vo_mgr.create_token({"sub": "x"})

    # In-place file update reloads automatically without reset_token_manager_cache()
    kp_rotated = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65, kid="rot-next")
    kp_rotated.save(priv_path, pub_path, overwrite=True)
    verify_path.write_text(
        json.dumps([kp_new.public_key.to_dict()]), encoding="utf-8"
    )
    # Force distinct mtime_ns in case filesystem granularity is coarse
    st = os.stat(verify_path)
    os.utime(verify_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    st_priv = os.stat(priv_path)
    os.utime(priv_path, ns=(st_priv.st_atime_ns, st_priv.st_mtime_ns + 1_000_000))

    reloaded = get_token_manager()
    assert reloaded is not mgr
    rot_tok = reloaded.create_token({"sub": "u-next"})
    assert reloaded.verify_token(rot_tok)["sub"] == "u-next"
    assert reloaded.verify_token(new_tok)["sub"] == "u-new"
    with pytest.raises(TokenInvalidError, match="kid"):
        reloaded.verify_token(old_tok)

    # NB9: Cache global holds hashed digest bytes, not plaintext SECRET_KEY
    assert isinstance(tokens_module._CACHED_ENV_DIGEST, bytes)
    assert len(tokens_module._CACHED_ENV_DIGEST) == 32


def test_legacy_hs256_compat_migration_and_short_secret_rejection(monkeypatch):
    # Pre-PR #3 HS256 token lacking iat/iss/aud/type
    now_ts = int(datetime.now(timezone.utc).timestamp())
    secret_bytes = STRONG_HS256_SECRET.encode("utf-8")
    h_b64 = b64url_encode(b'{"alg":"HS256","typ":"JWT"}')
    p_b64 = b64url_encode(
        json.dumps(
            {"id": "legacy-42", "exp": now_ts + 300}, separators=(",", ":")
        ).encode("utf-8")
    )
    sig = hmac.new(
        secret_bytes, f"{h_b64}.{p_b64}".encode("ascii"), hashlib.sha256
    ).digest()
    legacy_token = f"{h_b64}.{p_b64}.{b64url_encode(sig)}"

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_TOKEN_ALGORITHM", ALG_HS256)
    monkeypatch.setenv("SECRET_KEY", STRONG_HS256_SECRET)

    compat_tm = TokenManager.from_env()
    claims = compat_tm.verify_token(legacy_token, expected_type=TOKEN_TYPE_ACCESS)
    assert claims["id"] == "legacy-42"

    # Missing type is NEVER accepted as a password-reset token
    with pytest.raises(TokenInvalidError):
        compat_tm.verify_token(legacy_token, expected_type=TOKEN_TYPE_RESET_PASSWORD)

    # Expired legacy token is still rejected
    p_exp_b64 = b64url_encode(
        json.dumps(
            {"id": "legacy-42", "exp": now_ts - 120}, separators=(",", ":")
        ).encode("utf-8")
    )
    sig_exp = hmac.new(
        secret_bytes, f"{h_b64}.{p_exp_b64}".encode("ascii"), hashlib.sha256
    ).digest()
    with pytest.raises(TokenExpiredError):
        compat_tm.verify_token(
            f"{h_b64}.{p_exp_b64}.{b64url_encode(sig_exp)}",
            expected_type=TOKEN_TYPE_ACCESS,
        )

    # Opting out rejects legacy tokens lacking iat/iss/aud/type
    monkeypatch.setenv("AUTH_ACCEPT_LEGACY_HS256_TOKENS", "false")
    strict_tm = TokenManager.from_env()
    with pytest.raises(TokenInvalidError):
        strict_tm.verify_token(legacy_token, expected_type=TOKEN_TYPE_ACCESS)

    # NB2: Short (<32 chars) SECRET_KEY fails fast across all environments
    for env_name in ("production", "development"):
        with pytest.raises(TokenConfigurationError, match="32 characters"):
            TokenManager.from_env(
                environ={
                    "APP_ENV": env_name,
                    "AUTH_TOKEN_ALGORITHM": ALG_HS256,
                    "SECRET_KEY": "too-short-secret",
                }
            )


def test_clock_skew_leeway_default_and_boundaries():
    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65)
    tm = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp)
    assert tm.leeway_seconds == DEFAULT_TOKEN_LEEWAY_SECONDS == 30

    issued_at = datetime.now(timezone.utc)
    token = tm.create_token(
        {"sub": "u-skew"}, expires_delta=timedelta(minutes=5), now=issued_at
    )

    # iat/nbf 20s ahead of verifier clock -> accepted within 30s leeway
    assert (
        tm.verify_token(token, now=issued_at - timedelta(seconds=20))["sub"]
        == "u-skew"
    )
    # iat 40s ahead of verifier clock -> rejected outside 30s leeway
    with pytest.raises(TokenInvalidError):
        tm.verify_token(token, now=issued_at - timedelta(seconds=40))

    # exp 20s in the past -> accepted within 30s leeway
    exp_time = issued_at + timedelta(minutes=5)
    assert (
        tm.verify_token(token, now=exp_time + timedelta(seconds=20))["sub"]
        == "u-skew"
    )
    # exp 35s in the past -> expired outside 30s leeway
    with pytest.raises(TokenExpiredError):
        tm.verify_token(token, now=exp_time + timedelta(seconds=35))


def test_key_bundle_validation_atomic_save_and_create_access_token_type_lock(
    tmp_path, db_session
):
    # NB6: strict b64url_decode rejects invalid non-base64 characters
    with pytest.raises(KeyConfigurationError):
        b64url_decode("SGVs!@#bG8")

    kp = generate_keypair(alg=ALG_HYBRID_ED25519_MLDSA65, kid="k-1")
    pub_dict = kp.public_key.to_dict()
    pub_dict["version"] = True
    with pytest.raises(KeyConfigurationError, match="version"):
        PQPublicKey.from_dict(pub_dict)

    # NB6: mismatched kid between keypair and public_key
    pub_other_kid = PQPublicKey(
        alg=ALG_HYBRID_ED25519_MLDSA65,
        kid="k-other",
        mldsa65_public_key=kp.public_key.mldsa65_public_key,
        ed25519_public_key=kp.public_key.ed25519_public_key,
    )
    with pytest.raises(TokenConfigurationError, match="do not match"):
        TokenManager(
            algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp, public_key=pub_other_kid
        )

    # NB6: pure ML-DSA-65 rejects stray Ed25519 key
    pure_kp = generate_keypair(alg=ALG_MLDSA65)
    with pytest.raises(KeyConfigurationError, match="must not include"):
        PQKeyPair(
            alg=ALG_MLDSA65,
            kid=pure_kp.kid,
            mldsa65_private_key=pure_kp.mldsa65_private_key,
            ed25519_private_key=kp.ed25519_private_key,
        )

    # NB3: atomic save with overwrite preserves 0600 and leaves no .tmp files
    priv_path = tmp_path / "pq_private.json"
    pub_path = tmp_path / "pq_public.json"
    priv_path.write_text("stale", encoding="utf-8")
    os.chmod(priv_path, 0o644)
    kp.save(priv_path, pub_path, overwrite=True)
    assert stat.S_IMODE(os.stat(priv_path).st_mode) == 0o600
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]

    # NB7: AuthService.create_access_token always enforces type="access"
    tm = TokenManager(algorithm=ALG_HYBRID_ED25519_MLDSA65, keypair=kp)
    auth_service = AuthService(db_session, token_manager=tm)
    tok = auth_service.create_access_token(
        {"sub": "u-1", "type": TOKEN_TYPE_RESET_PASSWORD}
    )
    verified = tm.verify_token(tok, expected_type=TOKEN_TYPE_ACCESS)
    assert verified["type"] == TOKEN_TYPE_ACCESS

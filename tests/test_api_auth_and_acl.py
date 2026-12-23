"""Auth, HS256 JWT hardening, refresh rotation, and project-scoped ACL tests (M4b)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from asta.api.app import create_app
from asta.api.auth import TokenManager
from asta.api.config import ApiSettings, load_or_create_jwt_secret
from asta.models import Project, project_add_command
from asta.persistence import PersistenceManager
from asta.sqlite_utils import connect_sqlite
from asta.state_machine import RunStateMachine


def _make_client(tmp_path: Path, *, secret: str = "s" * 48, bootstrap: str = "boot-token-1234567890") -> tuple[TestClient, Path]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    settings = ApiSettings(
        workspace_path=ws,
        jwt_secret=secret,
        bootstrap_token=bootstrap,
        serve_static_dir=None,
    )
    app = create_app(ws, settings=settings)
    return TestClient(app), ws


def _seed_runtime_artifact(
    ws: Path,
    *,
    project_id: str,
    run_id: str,
    check_id: str,
    attempt_id: str,
    artifact_type: str,
    content: bytes,
    redaction_state: str = "checked_clean",
) -> dict:
    db_path = ws / ".asta" / "asta.db"
    RunStateMachine(db_path)  # Ensure runtime state_machine tables exist.
    pm = PersistenceManager(ws)
    now = "2026-12-23T00:00:00Z"
    with closing(connect_sqlite(db_path)) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO run_state_machine
            (run_id, project_id, plan_revision, content_hash, state, scope_types_json, risk_approval, created_at, updated_at)
            VALUES (?, ?, 1, 'hash123', 'completed', '["unit"]', 'high', ?, ?)
            """,
            (run_id, project_id, now, now),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO check_state_machine
            (check_id, run_id, check_key, capability_id, state)
            VALUES (?, ?, 'Check(test_level=ui)', 'playwright_ui', 'completed')
            """,
            (check_id, run_id),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO attempt_state_machine
            (attempt_id, check_id, attempt_number, state)
            VALUES (?, ?, 1, 'Failed')
            """,
            (attempt_id, check_id),
        )
        conn.commit()
    return pm.artifact_manager.store_artifact(attempt_id, artifact_type, content, redaction_state=redaction_state)


def test_secret_length_floor_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="at least 32 bytes"):
        load_or_create_jwt_secret(tmp_path, explicit_secret="too-short")
    with pytest.raises(ValueError, match="at least 32 bytes"):
        TokenManager("short-secret", tmp_path / "asta.db")


def test_bootstrap_login_refresh_rotation_and_revocation(tmp_path: Path) -> None:
    client, _ws = _make_client(tmp_path)

    bad = client.post("/api/v1/auth/token", json={"bootstrap_token": "wrong"})
    assert bad.status_code == 401
    assert bad.json()["error"]["code"] == "invalid_credentials"

    ok = client.post("/api/v1/auth/token", json={"bootstrap_token": "boot-token-1234567890"})
    assert ok.status_code == 200
    tokens = ok.json()
    assert tokens["expires_in"] == 86400

    # Refresh token must not work as an access token.
    wrong_typ = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {tokens['refresh_token']}"},
    )
    assert wrong_typ.status_code == 401
    assert wrong_typ.json()["error"]["code"] == "invalid_token_type"

    # alg=none forged token rejected.
    forged = jwt.encode(
        {"sub": "evil", "typ": "access", "jti": "x", "iat": int(time.time()), "exp": int(time.time()) + 60, "projects": ["*"], "scopes": ["read", "write"]},
        None,
        algorithm="none",
    )
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401

    # Expired access token rejected.
    expired = jwt.encode(
        {"sub": "op", "typ": "access", "jti": "e1", "iat": int(time.time()) - 120, "exp": int(time.time()) - 10, "projects": ["*"], "scopes": ["read"]},
        "s" * 48,
        algorithm="HS256",
    )
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {expired}"}).status_code == 401

    # Refresh rotates pair and revokes previous refresh token.
    rotated = client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert rotated.status_code == 200
    replay = client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "token_revoked"

    # Logout revokes both refresh token AND active access token via session ID.
    new_refresh = rotated.json()["refresh_token"]
    new_access = rotated.json()["access_token"]
    assert client.post("/api/v1/auth/logout", json={"refresh_token": new_refresh}).status_code == 200
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": new_refresh}).status_code == 401
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_access}"}).status_code == 401


def test_cross_project_acl_and_media_ticket_binding(tmp_path: Path) -> None:
    client, ws = _make_client(tmp_path)
    proj_a_dir = tmp_path / "proj_a"
    proj_b_dir = tmp_path / "proj_b"
    proj_a_dir.mkdir()
    proj_b_dir.mkdir()
    (proj_a_dir / "a.txt").write_text("a", encoding="utf-8")
    (proj_b_dir / "b.txt").write_text("b", encoding="utf-8")

    proj_a = project_add_command(str(proj_a_dir), scope_types=["unit"], confirm_ownership=True, workspace_path=ws)
    proj_b = project_add_command(str(proj_b_dir), scope_types=["unit"], confirm_ownership=True, workspace_path=ws)
    assert isinstance(proj_a, Project) and isinstance(proj_b, Project)

    art_a = _seed_runtime_artifact(
        ws,
        project_id=proj_a.id,
        run_id="run_aaaaaaaaaaaa",
        check_id="chk_a",
        attempt_id="att_a",
        artifact_type="video",
        content=b"0123456789abcdefVIDEO_PAYLOAD_A",
    )
    art_b = _seed_runtime_artifact(
        ws,
        project_id=proj_b.id,
        run_id="run_bbbbbbbbbbbb",
        check_id="chk_b",
        attempt_id="att_b",
        artifact_type="screenshot",
        content=b"\x89PNG\r\n\x1a\nPAYLOAD_B",
    )

    # Metadata lookup resolves via runtime state_machine tables and omits host file_path.
    pm = PersistenceManager(ws)
    meta_a = pm.artifact_manager.get_artifact_metadata(art_a["artifact_id"])
    assert meta_a is not None
    assert meta_a["project_id"] == proj_a.id
    assert meta_a["run_id"] == "run_aaaaaaaaaaaa"
    assert "file_path" not in meta_a

    # Missing tables on fresh DB return None safely.
    fresh_pm = PersistenceManager(tmp_path / "fresh_ws")
    assert fresh_pm.artifact_manager.get_artifact_metadata("art_missing") is None

    # Obtain admin token, mint project-A-only token.
    admin = client.post("/api/v1/auth/token", json={"bootstrap_token": "boot-token-1234567890"}).json()
    scoped_resp = client.post(
        "/api/v1/auth/project-token",
        headers={"Authorization": f"Bearer {admin['access_token']}"},
        json={"projects": [proj_a.id], "scopes": ["read"]},
    )
    assert scoped_resp.status_code == 200
    tok_a = scoped_resp.json()["access_token"]
    hdr_a = {"Authorization": f"Bearer {tok_a}"}

    # List projects/runs excludes project B.
    assert [p["id"] for p in client.get("/api/v1/projects", headers=hdr_a).json()["projects"]] == [proj_a.id]
    assert client.get(f"/api/v1/projects/{proj_b.id}", headers=hdr_a).status_code == 403
    assert client.get("/api/v1/runs/run_bbbbbbbbbbbb", headers=hdr_a).status_code == 403
    assert client.get(f"/api/v1/artifacts/{art_b['artifact_id']}", headers=hdr_a).status_code == 403
    assert client.post(f"/api/v1/artifacts/{art_b['artifact_id']}/ticket", headers=hdr_a).status_code == 403

    # Write operations denied for read-only token.
    assert client.post(
        "/api/v1/projects",
        headers=hdr_a,
        json={"path_or_url": str(proj_a_dir), "scope_types": ["unit"]},
    ).status_code == 403

    # Artifact A allowed + HTTP Range 206 + media ticket bound strictly to art_a.
    ticket_resp = client.post(f"/api/v1/artifacts/{art_a['artifact_id']}/ticket", headers=hdr_a)
    assert ticket_resp.status_code == 200
    ticket = ticket_resp.json()["ticket"]

    range_resp = client.get(
        f"/api/v1/artifacts/{art_a['artifact_id']}?ticket={ticket}",
        headers={"Range": "bytes=0-9"},
    )
    assert range_resp.status_code == 206
    assert range_resp.content == b"0123456789"
    assert range_resp.headers["content-range"] == f"bytes 0-9/{len(b'0123456789abcdefVIDEO_PAYLOAD_A')}"
    assert range_resp.headers["accept-ranges"] == "bytes"
    assert range_resp.headers["x-content-type-options"] == "nosniff"

    # Ticket for A must not unlock B or normal API endpoints.
    assert client.get(f"/api/v1/artifacts/{art_b['artifact_id']}?ticket={ticket}").status_code == 403
    assert client.get("/api/v1/projects", headers={"Authorization": f"Bearer {ticket}"}).status_code == 401

    # Invalid range returns 416.
    assert client.get(
        f"/api/v1/artifacts/{art_a['artifact_id']}?ticket={ticket}",
        headers={"Range": "bytes=999-1000"},
    ).status_code == 416

    # Artifact listing never exposes host file_path.
    listing = client.get("/api/v1/runs/run_aaaaaaaaaaaa/artifacts", headers=hdr_a)
    assert listing.status_code == 200
    assert listing.json()["count"] == 1
    assert "file_path" not in json.dumps(listing.json())

    # SHA-256 verification catches tampered artifact bytes.
    with closing(connect_sqlite(ws / ".asta" / "asta.db")) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT file_path FROM artifacts WHERE id = ?", (art_a["artifact_id"],)).fetchone()
        assert row is not None
        p = Path(row["file_path"])
        p.write_bytes(b"corrupted")
    tampered = client.get(f"/api/v1/artifacts/{art_a['artifact_id']}?ticket={ticket}")
    assert tampered.status_code == 500
    assert tampered.json()["error"]["code"] == "artifact_corrupt"
    assert hashlib.sha256(b"corrupted").hexdigest() != art_a["content_hash"]

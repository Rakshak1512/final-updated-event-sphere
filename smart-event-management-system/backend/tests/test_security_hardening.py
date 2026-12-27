"""
Automated security, RBAC, validation, rate-limit, and concurrency tests for EventSphere.
Uses an isolated in-memory transactional FakeFirestore backend (never touches production).
"""
import copy
import io
import json
import os
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient
from google.cloud.firestore import Transaction

# Force safe test mode before importing app modules
os.environ["APP_ENV"] = "test"
os.environ["DEBUG"] = "False"
os.environ["SECRET_KEY"] = "test-suite-secret-key-at-least-32-chars-long"
os.environ["SEED_TEST_USERS"] = "False"

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import Settings, settings
from app.core.rate_limit import _check_firestore_rate_limit, rate_limit_dep
from app.core.security import create_access_token, hash_otp, hash_password
from app.db import firestore_service as db_service
from app.main import app
from app.models.user import RoleEnum
from app.utils.file_utils import save_upload


# ---------------------------------------------------------------------------
# Transactional In-Memory FakeFirestore (Zero Production Side Effects)
# ---------------------------------------------------------------------------

class FakeDocSnapshot:
    def __init__(self, doc_id: str, data: dict | None, ref: "FakeDocRef"):
        self.id = str(doc_id)
        self._data = copy.deepcopy(data) if data is not None else None
        self.reference = ref

    @property
    def exists(self) -> bool:
        return self._data is not None

    def get(self, key: str):
        if self._data is None:
            return None
        return copy.deepcopy(self._data.get(key))

    def to_dict(self) -> dict | None:
        return copy.deepcopy(self._data) if self._data is not None else None


class FakeTransaction(Transaction):
    """Thread-safe FakeFirestore Transaction compatible with @transactional."""

    def __init__(self, db: "FakeFirestoreDB"):
        self._db = db
        self._id = None
        self._max_attempts = 5
        self._read_only = False
        self._write_pbs = []

    def _begin(self, retry_id=None):
        self._db._txn_lock.acquire()
        self._id = uuid.uuid4().bytes

    def _commit(self):
        self._id = None
        self._db._txn_lock.release()
        return []

    def _rollback(self):
        self._id = None
        if self._db._txn_lock._is_owned():
            self._db._txn_lock.release()

    def _clean_up(self):
        self._id = None
        while self._db._txn_lock._is_owned():
            self._db._txn_lock.release()

    def get(self, ref_or_query):
        return ref_or_query.get(transaction=self)

    def set(self, ref, data: dict, merge: bool = False):
        ref.set(data, merge=merge)

    def update(self, ref, data: dict):
        ref.update(data)

    def delete(self, ref):
        ref.delete()


class FakeDocRef:
    def __init__(self, db: "FakeFirestoreDB", col_name: str, doc_id: str):
        self._db = db
        self._col_name = col_name
        self.id = str(doc_id)

    def get(self, transaction=None) -> FakeDocSnapshot:
        with self._db._data_lock:
            col = self._db._collections.setdefault(self._col_name, {})
            return FakeDocSnapshot(self.id, col.get(self.id), self)

    def set(self, data: dict, merge: bool = False):
        with self._db._data_lock:
            col = self._db._collections.setdefault(self._col_name, {})
            if merge and self.id in col:
                merged = copy.deepcopy(col[self.id])
                merged.update(copy.deepcopy(data))
                col[self.id] = merged
            else:
                col[self.id] = copy.deepcopy(data)

    def update(self, data: dict):
        with self._db._data_lock:
            col = self._db._collections.setdefault(self._col_name, {})
            if self.id not in col:
                raise KeyError(f"Document {self._col_name}/{self.id} does not exist")
            col[self.id].update(copy.deepcopy(data))

    def delete(self):
        with self._db._data_lock:
            col = self._db._collections.setdefault(self._col_name, {})
            col.pop(self.id, None)


class FakeQuery:
    def __init__(self, db: "FakeFirestoreDB", col_name: str, filters=None, limit_val: int | None = None):
        self._db = db
        self._col_name = col_name
        self._filters = list(filters or [])
        self._limit = limit_val

    def where(self, field: str, op: str, value) -> "FakeQuery":
        return FakeQuery(self._db, self._col_name, self._filters + [(field, op, value)], self._limit)

    def limit(self, n: int) -> "FakeQuery":
        return FakeQuery(self._db, self._col_name, self._filters, n)

    def stream(self):
        with self._db._data_lock:
            items = list(self._db._collections.get(self._col_name, {}).items())
        out = []
        for doc_id, data in items:
            matched = True
            for field, op, val in self._filters:
                actual = data.get(field)
                if op == "==" and actual != val:
                    matched = False
                    break
                if op == "in" and actual not in val:
                    matched = False
                    break
                if op == "array_contains" and (not isinstance(actual, list) or val not in actual):
                    matched = False
                    break
            if matched:
                out.append(FakeDocSnapshot(doc_id, data, FakeDocRef(self._db, self._col_name, doc_id)))
                if self._limit is not None and len(out) >= self._limit:
                    break
        return iter(out)


class FakeCollection:
    def __init__(self, db: "FakeFirestoreDB", col_name: str):
        self._db = db
        self._col_name = col_name

    def document(self, doc_id: str | None = None) -> FakeDocRef:
        return FakeDocRef(self._db, self._col_name, str(doc_id or uuid.uuid4().hex))

    def where(self, field: str, op: str, value) -> FakeQuery:
        return FakeQuery(self._db, self._col_name, [(field, op, value)])

    def limit(self, n: int) -> FakeQuery:
        return FakeQuery(self._db, self._col_name, [], n)

    def stream(self):
        return FakeQuery(self._db, self._col_name).stream()


class FakeFirestoreDB:
    def __init__(self):
        self._collections: dict[str, dict[str, dict]] = {}
        self._data_lock = threading.RLock()
        self._txn_lock = threading.RLock()

    def collection(self, name: str) -> FakeCollection:
        return FakeCollection(self, name)

    def transaction(self) -> FakeTransaction:
        return FakeTransaction(self)


@pytest.fixture()
def fake_db():
    db = FakeFirestoreDB()
    db_service.cache.clear()
    with (
        patch("app.core.firebase.get_firestore_db", return_value=db),
        patch("app.core.firebase._firestore_client", db),
        patch("app.db.firestore_service.get_firestore_db", return_value=db),
    ):
        yield db
    db_service.cache.clear()


@pytest.fixture()
def client(fake_db):
    return TestClient(app)


def _seed_user(
    *,
    name: str,
    email: str,
    role: RoleEnum,
    department: str = "CS",
    approval_status: str = "APPROVED",
    is_active: bool = True,
    is_deleted: bool = False,
    reg_no: str | None = None,
):
    user = db_service.create_user(
        name=name,
        email=email,
        hashed_password=hash_password("StrongPass123!"),
        role=role,
        registration_number=reg_no,
        department=department,
        semester="6",
        is_email_verified=True,
        is_active=is_active,
        approval_status=approval_status,
    )
    if is_deleted:
        db_service.get_firestore_db().collection("users").document(str(user.id)).update({"is_deleted": True})
    token = create_access_token({"sub": str(user.id), "role": role.value})
    return user, token


# ---------------------------------------------------------------------------
# 1. Production Config Guard & Header Verification
# ---------------------------------------------------------------------------

def test_production_config_rejects_weak_defaults():
    with pytest.raises(ValueError):
        Settings(
            APP_ENV="production",
            SECRET_KEY="short",
            DEBUG=False,
            SEED_TEST_USERS=False,
            FRONTEND_URL="https://updated-event-sphere-ims6.vercel.app",
            CORS_ORIGINS="https://updated-event-sphere-ims6.vercel.app",
        )

    valid = Settings(
        APP_ENV="production",
        SECRET_KEY="x" * 40,
        DEBUG=True,
        SEED_TEST_USERS=True,
        FRONTEND_URL="https://updated-event-sphere-ims6.vercel.app",
        CORS_ORIGINS="https://updated-event-sphere-ims6.vercel.app,*",
    )
    assert valid.DEBUG is False
    assert valid.SEED_TEST_USERS is False
    assert "*" not in valid.cors_origin_list
    assert "http://localhost:5173" not in valid.cors_origin_list


def test_vercel_json_headers_and_csp_strictness():
    vercel_files = [
        REPO_ROOT / "vercel.json",
        REPO_ROOT / "smart-event-management-system" / "vercel.json",
        REPO_ROOT / "smart-event-management-system" / "frontend" / "vercel.json",
        REPO_ROOT / "smart-event-management-system" / "backend" / "vercel.json",
    ]
    required_headers = {
        "Content-Security-Policy",
        "X-Frame-Options",
        "X-Content-Type-Options",
        "Referrer-Policy",
        "Permissions-Policy",
    }
    for vf in vercel_files:
        data = json.loads(vf.read_text(encoding="utf-8"))
        assert "rewrites" in data and len(data["rewrites"]) >= 1
        assert "headers" in data and len(data["headers"]) >= 1
        all_route_block = next(h for h in data["headers"] if h.get("source") == "/(.*)")
        header_map = {item["key"]: item["value"] for item in all_route_block["headers"]}
        assert required_headers.issubset(header_map.keys()), f"Missing headers in {vf}"

        csp = header_map["Content-Security-Policy"]
        directives = {
            part.strip().split(" ", 1)[0]: part.strip()
            for part in csp.split(";")
            if part.strip()
        }
        script_src = directives["script-src"]
        assert "*" not in script_src
        assert "'unsafe-eval'" not in script_src
        assert "'unsafe-inline'" not in script_src
        assert "camera=(self)" in header_map["Permissions-Policy"]


def test_cors_and_api_security_headers(client):
    res_bad = client.options(
        "/api/health",
        headers={
            "Origin": "https://evil-attacker.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert res_bad.headers.get("access-control-allow-origin") is None

    res_ok = client.get("/api/health")
    assert res_ok.status_code == 200
    assert res_ok.headers.get("X-Frame-Options") == "SAMEORIGIN"
    assert res_ok.headers.get("X-Content-Type-Options") == "nosniff"
    assert res_ok.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    assert "Permissions-Policy" in res_ok.headers


# ---------------------------------------------------------------------------
# 2. Authentication, OTP Lockout & Session Revocation
# ---------------------------------------------------------------------------

def test_private_routes_require_auth(client):
    for method, path in [
        ("GET", "/api/users/me"),
        ("GET", "/api/registrations/my"),
        ("GET", "/api/registrations/1/qr"),
        ("GET", "/api/registrations/ticket/TKT-1234/qr"),
        ("GET", "/api/health/email"),
        ("GET", "/api/admin/faculty"),
    ]:
        res = client.request(method, path)
        assert res.status_code == 401, f"{method} {path} unexpectedly returned {res.status_code}"


def test_demo_login_bypass_removed_and_no_enumeration(client):
    r1 = client.post("/api/auth/login", json={"email": "student@test.com", "password": "Student123!", "role": "student"})
    r2 = client.post("/api/auth/login", json={"email": "nonexistent@college.edu", "password": "WrongPass123!", "role": "student"})
    assert r1.status_code == 401
    assert r2.status_code == 401
    assert r1.json()["detail"] == r2.json()["detail"]

    r3 = client.post("/api/auth/firebase/prepare-password-reset", json={"email": "unknown@college.edu"})
    assert r3.status_code == 200
    assert "firebase_user_exists" not in r3.json()


def test_admin_self_registration_blocked_and_deleted_user_blocked(client, fake_db):
    reg_res = client.post(
        "/api/auth/register",
        json={
            "name": "Evil Admin",
            "email": "evil_admin@college.edu",
            "password": "StrongPassword123!",
            "confirm_password": "StrongPassword123!",
            "role": "admin",
            "admin_id": "ADM-999",
        },
    )
    assert reg_res.status_code == 403

    with patch(
        "app.api.routes.auth_routes.verify_firebase_id_token",
        return_value={"email": "evil2@college.edu", "uid": "uid123", "email_verified": True},
    ):
        fb_admin = client.post(
            "/api/auth/firebase/register",
            json={
                "id_token": "fake-firebase-token-20chars",
                "name": "Evil FB Admin",
                "role": "admin",
                "admin_id": "ADM-998",
            },
        )
        assert fb_admin.status_code == 403

        fb_student = client.post(
            "/api/auth/firebase/register",
            json={
                "id_token": "fake-firebase-token-20chars",
                "name": "Normal Student",
                "role": "student",
                "registration_number": "UUCMS202601",
                "department": "CS",
                "semester": "6",
            },
        )
        assert fb_student.status_code == 201
        assert fb_student.json()["approval_status"] == "PENDING"

    _deleted_admin, deleted_token = _seed_user(
        name="Removed Admin",
        email="removed_admin@college.edu",
        role=RoleEnum.admin,
        approval_status="REMOVED",
        is_deleted=True,
    )
    me_res = client.get("/api/users/me", headers={"Authorization": f"Bearer {deleted_token}"})
    assert me_res.status_code in (401, 403)


def test_password_change_revokes_prior_tokens_and_reset_otp_lockout(client, fake_db):
    user, old_token = _seed_user(
        name="Session Student",
        email="session_stu@college.edu",
        role=RoleEnum.student,
        reg_no="UUCMS202699",
    )
    assert client.get("/api/users/me", headers={"Authorization": f"Bearer {old_token}"}).status_code == 200

    # Force old token's iat to 10 seconds ago so token_valid_after > iat deterministically
    past_iat = int(datetime.now(timezone.utc).timestamp()) - 10
    stale_token = create_access_token({"sub": str(user.id), "role": "student"})
    import jwt as pyjwt
    payload = pyjwt.decode(stale_token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    payload["iat"] = past_iat
    stale_token = pyjwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)

    chg = client.put(
        "/api/users/password",
        headers={"Authorization": f"Bearer {stale_token}"},
        json={
            "current_password": "StrongPass123!",
            "new_password": "NewStrongPass456!",
            "confirm_new_password": "NewStrongPass456!",
        },
    )
    assert chg.status_code == 200
    assert client.get("/api/users/me", headers={"Authorization": f"Bearer {stale_token}"}).status_code == 401

    # Seed password reset OTP and ensure >=5 failed attempts lock out the OTP record
    db_service.create_password_reset(user.id, "654321", datetime.now(timezone.utc) + timedelta(minutes=5))
    for _ in range(5):
        bad_verify = client.post(
            "/api/auth/verify-reset-otp",
            json={"email": user.email, "otp_code": "000000"},
        )
        assert bad_verify.status_code in (400, 429)

    locked_verify = client.post(
        "/api/auth/verify-reset-otp",
        json={"email": user.email, "otp_code": "654321"},
    )
    assert locked_verify.status_code in (400, 429)


# ---------------------------------------------------------------------------
# 3. Role Isolation, IDOR Prevention & Faculty Analytics Scoping
# ---------------------------------------------------------------------------

def test_idor_qr_isolation_and_faculty_event_ownership(client, fake_db):
    fac_a, fac_a_tok = _seed_user(name="Prof A", email="profa@college.edu", role=RoleEnum.faculty, department="CS")
    fac_b, fac_b_tok = _seed_user(name="Prof B", email="profb@college.edu", role=RoleEnum.faculty, department="EC")
    stu_1, stu_1_tok = _seed_user(name="Student 1", email="stu1@college.edu", role=RoleEnum.student, reg_no="REG101")
    stu_2, stu_2_tok = _seed_user(name="Student 2", email="stu2@college.edu", role=RoleEnum.student, reg_no="REG102")

    ev = db_service.create_event(
        title="CS Hackathon",
        description="Annual college coding hackathon event",
        category="Technical",
        venue="Auditorium",
        event_date=date.today() + timedelta(days=5),
        event_time="10:00",
        total_seats=50,
        available_seats=50,
        created_by=fac_a.id,
        organizer_name=fac_a.name,
        organizer_department="CS",
    )

    ok, _msg, reg = db_service.create_registration_atomic(ev.id, stu_1.id, ticket_code="TKT-STU1")
    assert ok and reg is not None

    # Student 2 cannot access Student 1's QR code, slip, or cancel their registration
    assert client.get(f"/api/registrations/{reg.id}/qr", headers={"Authorization": f"Bearer {stu_2_tok}"}).status_code == 403
    assert client.get(f"/api/registrations/ticket/{reg.ticket_code}/qr", headers={"Authorization": f"Bearer {stu_2_tok}"}).status_code == 403
    assert client.get(f"/api/registrations/{reg.id}/slip", headers={"Authorization": f"Bearer {stu_2_tok}"}).status_code == 403
    assert client.delete(f"/api/registrations/{reg.id}", headers={"Authorization": f"Bearer {stu_2_tok}"}).status_code in (403, 404)
    assert client.get(f"/api/registrations/{reg.id}/qr", headers={"Authorization": f"Bearer {stu_1_tok}"}).status_code == 200

    # All approved faculty can collaborate: view registration reports, manage registrations, and edit events
    assert client.get(f"/api/registrations/event/{ev.id}", headers={"Authorization": f"Bearer {fac_b_tok}"}).status_code == 200
    assert client.get(f"/api/events/{ev.id}/report", headers={"Authorization": f"Bearer {fac_b_tok}"}).status_code == 200
    assert client.put(
        f"/api/events/{ev.id}",
        headers={"Authorization": f"Bearer {fac_b_tok}"},
        data={"title": "Updated CS Hackathon"},
    ).status_code == 200

    # Students and Volunteers cannot edit events or view/manage event registrations
    vol, vol_tok = _seed_user(name="Vol 1", email="vol1@college.edu", role=RoleEnum.volunteer, department="IT")
    for blocked_tok in (stu_1_tok, vol_tok):
        assert client.put(
            f"/api/events/{ev.id}",
            headers={"Authorization": f"Bearer {blocked_tok}"},
            data={"title": "Unauthorized Edit"},
        ).status_code == 403
        assert client.get(f"/api/registrations/event/{ev.id}", headers={"Authorization": f"Bearer {blocked_tok}"}).status_code == 403

    # Student review privacy: students can submit/view/edit/delete ONLY their own review
    fb_res = client.post(
        "/api/feedback",
        headers={"Authorization": f"Bearer {stu_1_tok}"},
        json={"event_id": ev.id, "rating": 5, "comment": "Great event!"},
    )
    assert fb_res.status_code == 201
    fb_id = fb_res.json()["id"]
    assert client.get(f"/api/feedback/event/{ev.id}", headers={"Authorization": f"Bearer {stu_2_tok}"}).status_code == 403
    assert client.put(
        f"/api/feedback/{fb_id}",
        headers={"Authorization": f"Bearer {stu_2_tok}"},
        json={"rating": 1, "comment": "Tampered"},
    ).status_code == 403
    assert client.delete(f"/api/feedback/{fb_id}", headers={"Authorization": f"Bearer {stu_2_tok}"}).status_code == 403

    assert client.put(
        f"/api/feedback/{fb_id}",
        headers={"Authorization": f"Bearer {stu_1_tok}"},
        json={"rating": 4, "comment": "Updated my review"},
    ).status_code == 200
    my_fbs = client.get("/api/feedback/my", headers={"Authorization": f"Bearer {stu_1_tok}"})
    assert my_fbs.status_code == 200 and my_fbs.json()[0]["comment"] == "Updated my review"
    assert client.delete(f"/api/feedback/{fb_id}", headers={"Authorization": f"Bearer {stu_1_tok}"}).status_code == 200

    # Faculty B analytics must NOT fall back to Faculty A's events or fake 4.8 ratings
    analytics_b = client.get("/api/analytics/faculty", headers={"Authorization": f"Bearer {fac_b_tok}"})
    assert analytics_b.status_code == 200
    body_b = analytics_b.json()
    assert body_b["total_events_created"] == 0
    assert body_b["average_rating"] == 0.0
    assert body_b["feedback_insights"]["average_rating"] == 0.0


# ---------------------------------------------------------------------------
# 4. Input Validation, Upload Magic Bytes & Path Traversal
# ---------------------------------------------------------------------------

def test_input_validation_poster_redirect_and_uploads(client, fake_db):
    fac, _ = _seed_user(name="Prof C", email="profc@college.edu", role=RoleEnum.faculty, department="CS")

    # Unsafe http:// or javascript: poster URLs must not redirect
    bad_ev = db_service.create_event(
        title="Bad Poster Event",
        description="Event with disallowed poster scheme for test",
        category="Workshop",
        venue="Hall 1",
        event_date=date.today() + timedelta(days=3),
        event_time="11:00",
        total_seats=10,
        available_seats=10,
        poster_url="http://evil.example/redirect",
        created_by=fac.id,
        organizer_department="CS",
    )
    poster_res = client.get(f"/api/events/{bad_ev.id}/poster", follow_redirects=False)
    assert poster_res.status_code == 400

    # Pagination bound
    assert client.get("/api/events?page_size=500").status_code == 422

    # Direct access to certificates upload category without auth blocked (401/403)
    assert client.get("/api/uploads/certificates/secret.pdf").status_code in (401, 403)
    assert client.get("/api/uploads/posters/../secret.txt").status_code in (400, 403, 404)


@pytest.mark.asyncio
async def test_upload_magic_bytes_and_size_limit(tmp_path):
    with (
        patch("app.utils.file_utils.settings.UPLOAD_DIR", str(tmp_path)),
        patch("app.utils.file_utils.upload_to_firebase_storage", return_value=(False, None)),
    ):
        # Spoofed HTML payload inside .png
        fake_png = UploadFile(filename="xss.png", file=io.BytesIO(b"<html><script>alert(1)</script></html>"))
        with pytest.raises(HTTPException) as exc:
            await save_upload(fake_png, "event_posters")
        assert exc.value.status_code == 400

        # Oversized payload (> MAX_UPLOAD_SIZE_MB)
        max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
        oversized = UploadFile(
            filename="huge.png",
            file=io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"A" * (max_bytes + 64)),
        )
        with pytest.raises(HTTPException) as exc2:
            await save_upload(oversized, "event_posters")
        assert exc2.value.status_code == 400

        # Valid PNG magic bytes succeed
        valid_png = UploadFile(filename="ok.png", file=io.BytesIO(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"))
        saved = await save_upload(valid_png, "event_posters")
        assert saved.startswith("uploads/event_posters/") and saved.endswith(".png")


# ---------------------------------------------------------------------------
# 5. Firestore Transactional Concurrency & Distributed Rate Limiter
# ---------------------------------------------------------------------------

def test_concurrent_registration_no_overbooking_and_no_duplicates(fake_db):
    fac, _ = _seed_user(name="Prof Cap", email="profcap@college.edu", role=RoleEnum.faculty)
    ev = db_service.create_event(
        title="Limited Seat Workshop",
        description="Strict seat limit concurrency test workshop",
        category="Workshop",
        venue="Lab 2",
        event_date=date.today() + timedelta(days=2),
        event_time="09:30",
        total_seats=3,
        available_seats=3,
        created_by=fac.id,
        organizer_department="CS",
    )

    students = [
        _seed_user(
            name=f"Stu {i}",
            email=f"stu_conc_{i}@college.edu",
            role=RoleEnum.student,
            reg_no=f"CONC-{i}",
        )[0]
        for i in range(10)
    ]

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(
            pool.map(
                lambda s: db_service.create_registration_atomic(ev.id, s.id, ticket_code=f"TKT-{s.id}"),
                students,
            )
        )

    successes = [r for r in results if r[0] is True]
    assert len(successes) == 3

    refreshed_ev = db_service.get_event_by_id(ev.id)
    assert refreshed_ev is not None
    assert refreshed_ev.available_seats == 0

    # Concurrent duplicate registrations by the SAME student on another event must create only 1 registration
    ev2 = db_service.create_event(
        title="Dedup Workshop",
        description="Duplicate lock concurrency test workshop",
        category="Workshop",
        venue="Lab 3",
        event_date=date.today() + timedelta(days=4),
        event_time="14:00",
        total_seats=10,
        available_seats=10,
        created_by=fac.id,
        organizer_department="CS",
    )
    single_stu = students[0]
    with ThreadPoolExecutor(max_workers=6) as pool:
        dup_results = list(
            pool.map(
                lambda i: db_service.create_registration_atomic(ev2.id, single_stu.id, ticket_code=f"TKT-DUP-{i}"),
                range(6),
            )
        )

    assert sum(1 for ok, _, _ in dup_results if ok) == 1
    assert db_service.get_event_by_id(ev2.id).available_seats == 9

    # Cancel restores seat atomically
    reg_to_cancel = dup_results[[ok for ok, _, _ in dup_results].index(True)][2]
    cancelled_ok, _ = db_service.cancel_registration_by_student(reg_to_cancel.id, single_stu.id)
    assert cancelled_ok is True
    assert db_service.get_event_by_id(ev2.id).available_seats == 10


def test_distributed_firestore_rate_limiter_enforces_429(fake_db):
    assert _check_firestore_rate_limit("login_test", "203.0.113.10", 3, 60) is True
    assert _check_firestore_rate_limit("login_test", "203.0.113.10", 3, 60) is True
    assert _check_firestore_rate_limit("login_test", "203.0.113.10", 3, 60) is True
    assert _check_firestore_rate_limit("login_test", "203.0.113.10", 3, 60) is False

    # Different IP still gets its own quota
    assert _check_firestore_rate_limit("login_test", "203.0.113.11", 3, 60) is True

    # Dependency wrapper returns HTTP 429 with Retry-After when APP_ENV != "test"
    dep = rate_limit_dep("dep_test", max_requests=1, window_seconds=60)
    fake_req = SimpleNamespace(
        headers={"x-real-ip": "198.51.100.7"},
        client=SimpleNamespace(host="127.0.0.1"),
    )
    with patch.object(settings, "APP_ENV", "production"):
        dep(fake_req)
        with pytest.raises(HTTPException) as exc:
            dep(fake_req)
        assert exc.value.status_code == 429
        assert exc.value.headers.get("Retry-After") == "60"


def test_team_registration_atomic_capacity_and_template_escaping(fake_db):
    from app.services import email_service, pdf_report_service

    fac, _ = _seed_user(name="Prof Team", email="profteam@college.edu", role=RoleEnum.faculty)
    ev = db_service.create_event(
        title="Team Hackathon",
        description="Atomic team capacity test event",
        category="Technical",
        venue="Main Hall",
        event_date=date.today() + timedelta(days=5),
        event_time="10:00",
        total_seats=3,
        available_seats=3,
        created_by=fac.id,
        organizer_department="CS",
        registration_type="team",
        max_team_size=3,
    )

    s1, _ = _seed_user(name="L1", email="l1@college.edu", role=RoleEnum.student, reg_no="TM-001")
    s2, _ = _seed_user(name="M1", email="m1@college.edu", role=RoleEnum.student, reg_no="TM-002")
    s3, _ = _seed_user(name="L2", email="l2@college.edu", role=RoleEnum.student, reg_no="TM-003")
    s4, _ = _seed_user(name="M2", email="m2@college.edu", role=RoleEnum.student, reg_no="TM-004")

    with patch("app.utils.qr_utils.generate_qr_code", return_value="uploads/qr/mock.png"):
        # 2-person team takes 2 seats (1 remaining)
        ok1, _, team1 = db_service.create_team_registration(ev.id, "AlphaSquad", s1, [s2.registration_number])
        assert ok1 is True and team1 is not None
        assert db_service.get_event_by_id(ev.id).available_seats == 1

        # Second 2-person team exceeds remaining 1 seat -> fails atomically with 0 partial changes
        ok2, _, team2 = db_service.create_team_registration(ev.id, "BetaSquad", s3, [s4.registration_number])
        assert ok2 is False and team2 is None
        assert db_service.get_event_by_id(ev.id).available_seats == 1

    # PDF & email escaping prevent HTML/XML injection
    assert "<script>" not in pdf_report_service._esc("<script>alert(1)</script>")
    with patch("app.services.email_service.send_email") as mock_send:
        mock_send.return_value = True
        email_service.send_registration_confirmation_email(
            "stu@college.edu",
            "<img src=x onerror=alert(1)>",
            "<b>Hackathon</b>",
            "TKT-1",
        )
        sent_html = mock_send.call_args[0][2]
        assert "<img src=x" not in sent_html
        assert "&lt;img src=x" in sent_html
        assert "&lt;b&gt;Hackathon&lt;/b&gt;" in sent_html


def test_event_reviews_and_report_breakdown(client, fake_db):
    fac, fac_tok = _seed_user(name="Prof Rev", email="profrev@college.edu", role=RoleEnum.faculty, department="CS")
    _admin, admin_tok = _seed_user(name="Admin Rev", email="adminrev@college.edu", role=RoleEnum.admin, department="Admin")
    stu1, stu1_tok = _seed_user(name="Stu Rev 1", email="sturev1@college.edu", role=RoleEnum.student, department="Computer Science", reg_no="REV-001")
    stu2, _stu2_tok = _seed_user(name="Stu Rev 2", email="sturev2@college.edu", role=RoleEnum.student, department="Computer Science", reg_no="REV-002")

    ev = db_service.create_event(
        title="Review Test Event",
        description="Event testing participant feedback and turnout breakdown",
        category="Technical",
        venue="AV Lab",
        event_date=date.today() + timedelta(days=1),
        event_time="10:00",
        total_seats=50,
        available_seats=50,
        created_by=fac.id,
        organizer_name=fac.name,
        organizer_department="CS",
    )
    ok1, _, reg1 = db_service.create_registration_atomic(ev.id, stu1.id, ticket_code="TKT-REV-1")
    ok2, _, _reg2 = db_service.create_registration_atomic(ev.id, stu2.id, ticket_code="TKT-REV-2")
    assert ok1 and ok2

    # Mark 1 of 2 registrations attended
    db_service.get_firestore_db().collection("registrations").document(str(reg1.id)).update({
        "status": "attended",
        "checked_in_at": datetime.now(timezone.utc),
    })

    # Prime report cache before feedback is submitted
    r_before = client.get(f"/api/events/{ev.id}/report", headers={"Authorization": f"Bearer {admin_tok}"})
    assert r_before.status_code == 200
    assert r_before.json()["feedback"]["total_responses"] == 0
    assert r_before.json()["feedback"]["average_rating"] == 0.0

    # Student submits a review -> report cache must invalidate immediately
    sub = client.post(
        "/api/feedback",
        headers={"Authorization": f"Bearer {stu1_tok}"},
        json={"event_id": ev.id, "rating": 5, "comment": "Well organized hackathon!"},
    )
    assert sub.status_code == 201

    # Both faculty and admin can inspect event review report
    for tok in (fac_tok, admin_tok):
        rep = client.get(f"/api/events/{ev.id}/report", headers={"Authorization": f"Bearer {tok}"})
        assert rep.status_code == 200
        body = rep.json()
        assert body["summary"]["present_attendees"] == 1
        assert body["summary"]["absent_attendees"] == 1
        assert body["summary"]["attendance_rate"] == 50.0
        assert body["branch_breakdown"] == [
            {"department": "Computer Science", "registered": 2, "attended": 1, "certificates": 0}
        ]
        assert body["feedback"]["total_responses"] == 1
        assert body["feedback"]["average_rating"] == 5.0
        assert body["feedback"]["recent_feedback"][0]["comment"] == "Well organized hackathon!"

    # Faculty reviews endpoint returns enriched event review list
    fac_fb = client.get("/api/feedback/faculty", headers={"Authorization": f"Bearer {fac_tok}"})
    assert fac_fb.status_code == 200
    assert fac_fb.json()["total_responses"] == 1
    assert fac_fb.json()["recent_feedback"][0]["event_title"] == "Review Test Event"


def test_admin_reports_certificates_chatbot_and_ws_scoping(client, fake_db):
    fac, fac_tok = _seed_user(name="Prof Rep", email="profrep@college.edu", role=RoleEnum.faculty, department="CS")
    _admin, admin_tok = _seed_user(name="Admin Rep", email="adminrep@college.edu", role=RoleEnum.admin, department="Admin")
    stu, stu_tok = _seed_user(name="Stu Rep", email="sturep@college.edu", role=RoleEnum.student, department="CS", reg_no="REP-101")
    vol, vol_tok = _seed_user(name="Vol Rep", email="volrep@college.edu", role=RoleEnum.volunteer, department="IT")

    ev = db_service.create_event(
        title="Annual Tech Expo",
        description="Institutional innovation showcase",
        category="Technical",
        venue="Main Hall",
        event_date=date.today() + timedelta(days=2),
        event_time="10:00",
        total_seats=40,
        available_seats=40,
        created_by=fac.id,
        organizer_name=fac.name,
        organizer_department="CS",
    )
    ok, _, reg = db_service.create_registration_atomic(ev.id, stu.id, ticket_code="TKT-REP-1")
    assert ok

    # Seed feedback & certificate issued by faculty
    assert client.post(
        "/api/feedback",
        headers={"Authorization": f"Bearer {stu_tok}"},
        json={"event_id": ev.id, "rating": 4, "comment": "Great venue and sessions!"},
    ).status_code == 201

    db_service.create_certificate(
        registration_number="REP-101",
        event_id=ev.id,
        title="Expo Merit Certificate",
        file_path="uploads/certificates/sample_rep.pdf",
        uploaded_by=fac.id,
        student_id=stu.id,
        student_name=stu.name,
        event_title=ev.title,
    )

    # Admin can access all institutional certificates and all roster PDFs
    certs_res = client.get("/api/certificates/faculty/uploaded", headers={"Authorization": f"Bearer {admin_tok}"})
    assert certs_res.status_code == 200
    assert len(certs_res.json()) == 1

    for pdf_path in (
        "/api/admin/reports/faculty/all/pdf",
        "/api/faculty/reports/students/all/pdf",
        "/api/faculty/reports/volunteers/all/pdf",
    ):
        pdf_res = client.get(pdf_path, headers={"Authorization": f"Bearer {admin_tok}"})
        assert pdf_res.status_code == 200
        assert pdf_res.headers.get("content-type", "").startswith("application/pdf")
        assert pdf_res.content[:4] == b"%PDF"

    # Admin sees all reviews & organizer received real-time notification on feedback submit
    adm_fb = client.get("/api/feedback/faculty", headers={"Authorization": f"Bearer {admin_tok}"})
    assert adm_fb.status_code == 200
    assert adm_fb.json()["total_responses"] == 1
    assert any("New Event Review Submitted" in n.title for n in db_service.list_notifications(fac.id))

    # Chatbot answers role-specific questions using live database records
    for tok, msg, expected in [
        (stu_tok, "Show my reviews", "Annual Tech Expo"),
        (stu_tok, "Is my registration confirmed?", reg.ticket_code),
        (fac_tok, "What did students say in reviews?", "Annual Tech Expo"),
        (vol_tok, "Which events am I assigned to?", "Annual Tech Expo"),
        (admin_tok, "Show event reviews", "Annual Tech Expo"),
        (admin_tok, "Show reports", "Reports & Exports"),
        (admin_tok, "Show notifications", "Notification"),
    ]:
        bot_res = client.post(
            "/api/chatbot/ask",
            headers={"Authorization": f"Bearer {tok}"},
            json={"message": msg, "history": []},
        )
        assert bot_res.status_code == 200
        assert expected in bot_res.json()["reply"]

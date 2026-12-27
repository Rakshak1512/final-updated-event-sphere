from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import logging
from typing import List, Optional, Tuple

from google.cloud import firestore
from google.cloud.firestore import Transaction, transactional

from app.core.config import settings
from app.core.firebase import get_firestore_db, get_next_id
from app.core.security import hash_otp, verify_otp_hash
from app.models.assignment import FacultyAssignment, TaskPriority, TaskStatus
from app.models.audit_log import AuditLog
from app.models.auth_tokens import EmailVerification, PasswordReset
from app.models.certificate import Certificate
from app.models.event import Event
from app.models.event_edit_history import EventEditHistory
from app.models.feedback import Feedback
from app.models.notification import Notification, NotificationType
from app.models.registration import (
    NON_SEAT_OCCUPYING_STATUSES,
    Registration,
    RegistrationStatus,
    SEAT_OCCUPYING_STATUSES,
)
from app.models.result import EventResult
from app.models.team import Team, TeamMember, TeamStatus
from app.models.user import RoleEnum, User

import time
from threading import Lock

logger = logging.getLogger("app.firestore_service")


# ============================================================
# IN-MEMORY PERFORMANCE CACHE (Thread-safe TTL Layer)
# ============================================================

class TTLCache:
    """Thread-safe in-memory cache with Time-To-Live (TTL) expiration."""
    def __init__(self):
        self._store = {}
        self._lock = Lock()

    def get(self, key):
        with self._lock:
            entry = self._store.get(key)
            if not entry:
                return None
            val, expire_at = entry
            if time.time() > expire_at:
                del self._store[key]
                return None
            return val

    def set(self, key, value, ttl_seconds: float = 15.0):
        with self._lock:
            self._store[key] = (value, time.time() + ttl_seconds)

    def delete(self, key):
        with self._lock:
            self._store.pop(key, None)

    def clear_prefix(self, prefix: str):
        with self._lock:
            keys_to_del = [k for k in self._store if k.startswith(prefix)]
            for k in keys_to_del:
                self._store.pop(k, None)

    def clear(self):
        with self._lock:
            self._store.clear()


cache = TTLCache()


def invalidate_event_caches(event_id=None):
    """Safely flush event query caches upon write/update operations."""
    cache.clear_prefix("list_events:")
    cache.clear_prefix("all_events")
    cache.clear_prefix("categories")
    cache.clear_prefix("student_analytics:")
    cache.clear_prefix("faculty_analytics:")
    cache.clear_prefix("admin_summary")
    cache.clear_prefix("admin_analytics")
    cache.clear_prefix("event_report:")
    if event_id is not None:
        cache.delete(f"event:{event_id}:True")
        cache.delete(f"event:{event_id}:False")
        cache.delete(f"active_regs_count:{event_id}")
        cache.delete(f"event_capacity:{event_id}")
    else:
        cache.clear_prefix("event:")
        cache.clear_prefix("active_regs_count:")
        cache.clear_prefix("event_capacity:")


def invalidate_registration_caches(event_id=None, student_id=None):
    """Safely flush registration and participant counts upon booking or check-in."""
    invalidate_event_caches(event_id)
    if student_id is not None:
        cache.delete(f"my_regs:{student_id}")
        cache.delete(f"student_analytics:{student_id}")
    else:
        cache.clear_prefix("my_regs:")
        cache.clear_prefix("student_analytics:")


def invalidate_user_caches(user_id=None):
    """Safely flush user lookups upon user updates."""
    cache.clear_prefix("all_users")
    cache.clear_prefix("faculty_users")
    cache.clear_prefix("faculty_stats")
    cache.clear_prefix("admin_summary")
    if user_id is not None:
        cache.delete(f"user:{user_id}")
    else:
        cache.clear_prefix("user:")


# ============================================================
# USERS
# ============================================================

def create_user(
    name: str,
    email: str,
    hashed_password: str,
    role: RoleEnum = RoleEnum.student,
    registration_number: Optional[str] = None,
    admin_id: Optional[str] = None,
    phone: Optional[str] = None,
    department: Optional[str] = None,
    semester: Optional[str] = None,
    course: Optional[str] = None,
    designation: Optional[str] = None,
    profile_picture: Optional[str] = None,
    is_email_verified: bool = False,
    is_active: Optional[bool] = None,
    approval_status: Optional[str] = None,
) -> User:
    db = get_firestore_db()
    clean_email = str(email).strip().lower()

    # Deduplication and race condition prevention: Check if user already exists
    existing = get_user_by_email(clean_email)
    if existing and not getattr(existing, "is_deleted", False) and str(getattr(existing, "approval_status", "")).upper() not in ("REMOVED", "DELETED"):
        logger.info("[DB] User with email %s already exists (ID: %s); returning existing record to prevent duplicates", clean_email, existing.id)
        return existing

    user_id = get_next_id("users")

    role_str = (role.value if hasattr(role, "value") else str(role)).lower()
    if approval_status is None:
        if role_str == "admin":
            approval_status = "APPROVED"
            if is_active is None:
                is_active = True
        else:
            approval_status = "PENDING"
            if is_active is None:
                is_active = False
    else:
        if is_active is None:
            is_active = approval_status in ("APPROVED", "ACTIVE")

    user = User(
        id=user_id,
        name=name.strip(),
        email=clean_email,
        hashed_password=hashed_password,
        role=role,
        registration_number=registration_number,
        admin_id=admin_id,
        phone=phone,
        department=department,
        semester=semester,
        course=course,
        designation=designation,
        profile_picture=profile_picture,
        is_email_verified=is_email_verified,
        is_active=bool(is_active),
        approval_status=approval_status,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    db.collection("users").document(str(user_id)).set(user.to_dict())
    try:
        db.collection("user_emails").document(clean_email).set({
            "user_id": user_id,
            "created_at": datetime.now(timezone.utc),
        })
    except Exception as e:
        logger.warning("Could not set email index document for %s: %s", clean_email, e)

    invalidate_user_caches(user_id)
    return user


def get_active_admin_count() -> int:
    """Retrieve count of active, non-deleted administrator accounts."""
    db = get_firestore_db()
    docs = db.collection("users").where("role", "==", "admin").stream()
    count = 0
    for doc in docs:
        data = doc.to_dict() or {}
        is_act = data.get("is_active", False)
        is_del = data.get("is_deleted", False)
        st = str(data.get("approval_status", "")).upper().strip()
        if is_act and not is_del and st not in ("REMOVED", "DELETED"):
            count += 1
    return count


def is_admin_registration_available() -> bool:
    """Returns True if no active admin account exists."""
    return get_active_admin_count() == 0


def create_admin_user_atomic(
    name: str,
    email: str,
    hashed_password: str,
    admin_id: Optional[str] = None,
    registration_number: Optional[str] = None,
    phone: Optional[str] = None,
    department: Optional[str] = None,
    semester: Optional[str] = None,
    course: Optional[str] = None,
    designation: Optional[str] = None,
    profile_picture: Optional[str] = None,
    is_email_verified: bool = True,
) -> Tuple[bool, str, Optional[User]]:
    """
    Atomically ensures only one active Admin account can be created and finalized
    using a Firestore transaction on system/admin_meta.
    """
    db = get_firestore_db()
    lock_ref = db.collection("system").document("admin_meta")
    clean_email = str(email).strip().lower()

    if get_active_admin_count() > 0:
        return False, "An active Admin account already exists. Only one Admin account is permitted.", None

    user_id = get_next_id("users")
    now_utc = datetime.now(timezone.utc)
    new_user = User(
        id=user_id,
        name=name.strip(),
        email=clean_email,
        hashed_password=hashed_password,
        role=RoleEnum.admin,
        registration_number=registration_number or admin_id,
        admin_id=admin_id or registration_number,
        phone=phone,
        department=department,
        semester=semester,
        course=course,
        designation=designation or "Institutional Administrator",
        profile_picture=profile_picture,
        is_email_verified=is_email_verified,
        is_active=True,
        approval_status="APPROVED",
        created_at=now_utc,
        updated_at=now_utc,
    )
    user_ref = db.collection("users").document(str(user_id))
    email_ref = db.collection("user_emails").document(clean_email)

    @transactional
    def _create_admin_txn(txn: Transaction):
        lock_snap = txn.get(lock_ref)
        if lock_snap.exists:
            lock_data = lock_snap.to_dict() or {}
            if lock_data.get("is_occupied") and lock_data.get("active_admin_id"):
                admin_uid = str(lock_data.get("active_admin_id"))
                admin_doc = txn.get(db.collection("users").document(admin_uid))
                if admin_doc.exists:
                    a_data = admin_doc.to_dict() or {}
                    st = str(a_data.get("approval_status", "")).upper().strip()
                    if a_data.get("is_active") and not a_data.get("is_deleted") and st not in ("REMOVED", "DELETED"):
                        return False, "An active Admin account already exists. Only one Admin account is permitted.", None

        txn.set(user_ref, new_user.to_dict())
        txn.set(email_ref, {"user_id": user_id, "created_at": now_utc})
        txn.set(lock_ref, {
            "is_occupied": True,
            "active_admin_id": new_user.id,
            "active_admin_email": clean_email,
            "updated_at": now_utc,
        })
        return True, "Admin created successfully", new_user

    txn = db.transaction()
    if isinstance(txn, Transaction):
        ok, msg, created = _create_admin_txn(txn)
        if ok:
            invalidate_user_caches(user_id)
        return ok, msg, created
    return False, "Transaction required for admin creation", None


def get_pending_students() -> List[User]:
    """Retrieve all student accounts awaiting faculty approval."""
    db = get_firestore_db()
    docs = db.collection("users").where("role", "==", "student").stream()
    pending = []
    for doc in docs:
        u = User.from_dict(doc.to_dict())
        if u and not getattr(u, "is_deleted", False) and u.approval_status == "PENDING":
            pending.append(u)
    return sorted(pending, key=lambda x: x.created_at or datetime.min, reverse=True)


def get_all_students_approvals() -> dict:
    """Retrieve all students categorized with counts for the faculty approvals dashboard."""
    db = get_firestore_db()
    docs = db.collection("users").where("role", "==", "student").stream()
    students = []
    for doc in docs:
        u = User.from_dict(doc.to_dict())
        if u and not getattr(u, "is_deleted", False) and u.approval_status != "REMOVED":
            students.append(u)
    students = sorted(students, key=lambda x: x.created_at or datetime.min, reverse=True)
    pending_count = sum(1 for s in students if s.approval_status == "PENDING")
    approved_count = sum(1 for s in students if s.approval_status == "APPROVED")
    rejected_count = sum(1 for s in students if s.approval_status == "REJECTED")
    return {
        "students": students,
        "pending_count": pending_count,
        "approved_count": approved_count,
        "rejected_count": rejected_count,
        "total_count": len(students),
    }


def get_pending_faculty() -> List[User]:
    """Retrieve all faculty accounts awaiting admin approval."""
    db = get_firestore_db()
    docs = db.collection("users").where("role", "==", "faculty").stream()
    pending = []
    for doc in docs:
        u = User.from_dict(doc.to_dict())
        if u and not getattr(u, "is_deleted", False) and u.approval_status == "PENDING":
            pending.append(u)
    return sorted(pending, key=lambda x: x.created_at or datetime.min, reverse=True)


def get_all_faculty_approvals() -> dict:
    """Retrieve all faculty categorized with counts for the admin approvals dashboard."""
    db = get_firestore_db()
    docs = db.collection("users").where("role", "==", "faculty").stream()
    faculty_list = []
    for doc in docs:
        u = User.from_dict(doc.to_dict())
        if u and not getattr(u, "is_deleted", False) and u.approval_status != "REMOVED":
            faculty_list.append(u)
    faculty_list = sorted(faculty_list, key=lambda x: x.created_at or datetime.min, reverse=True)
    pending_count = sum(1 for f in faculty_list if f.approval_status == "PENDING")
    approved_count = sum(1 for f in faculty_list if f.approval_status == "APPROVED")
    rejected_count = sum(1 for f in faculty_list if f.approval_status == "REJECTED")
    return {
        "faculty": faculty_list,
        "pending_count": pending_count,
        "approved_count": approved_count,
        "rejected_count": rejected_count,
        "total_count": len(faculty_list),
    }


def get_pending_volunteers() -> List[User]:
    """Retrieve all volunteer accounts awaiting faculty approval."""
    db = get_firestore_db()
    docs = db.collection("users").where("role", "==", "volunteer").stream()
    pending = []
    for doc in docs:
        u = User.from_dict(doc.to_dict())
        if u and not getattr(u, "is_deleted", False) and u.approval_status == "PENDING":
            pending.append(u)
    return sorted(pending, key=lambda x: x.created_at or datetime.min, reverse=True)


def get_all_volunteer_approvals() -> dict:
    """Retrieve all volunteers categorized with counts for the faculty volunteer approvals dashboard."""
    db = get_firestore_db()
    docs = db.collection("users").where("role", "==", "volunteer").stream()
    volunteer_list = []
    for doc in docs:
        u = User.from_dict(doc.to_dict())
        if u and not getattr(u, "is_deleted", False) and u.approval_status != "REMOVED":
            volunteer_list.append(u)
    volunteer_list = sorted(volunteer_list, key=lambda x: x.created_at or datetime.min, reverse=True)
    pending_count = sum(1 for v in volunteer_list if v.approval_status == "PENDING")
    approved_count = sum(1 for v in volunteer_list if v.approval_status == "APPROVED")
    rejected_count = sum(1 for v in volunteer_list if v.approval_status == "REJECTED")
    return {
        "volunteers": volunteer_list,
        "pending_count": pending_count,
        "approved_count": approved_count,
        "rejected_count": rejected_count,
        "total_count": len(volunteer_list),
    }


def approve_user(user_id: int, approver_id: Optional[int] = None) -> Optional[User]:
    """Approve a user account, setting status to APPROVED."""
    res = update_user(user_id, {
        "approval_status": "APPROVED",
        "is_active": True,
        "approved_by": approver_id,
        "approved_at": datetime.now(timezone.utc),
    })
    invalidate_user_caches(user_id)
    return res


def reject_user(user_id: int, reason: Optional[str] = None, rejected_by: Optional[int] = None) -> Optional[User]:
    """Reject a user account, setting status to REJECTED."""
    res = update_user(user_id, {
        "approval_status": "REJECTED",
        "is_active": False,
        "rejection_reason": reason or "Account application was not approved by institutional coordinators.",
        "rejected_by": rejected_by,
        "rejected_at": datetime.now(timezone.utc),
    })
    invalidate_user_caches(user_id)
    return res


def remove_user_account(user_id: int) -> bool:
    """Safely remove a user account and mark as REMOVED without breaking relationships."""
    if user_id is None:
        return False
    db = get_firestore_db()
    doc_ref = db.collection("users").document(str(user_id))
    doc = doc_ref.get()
    if not doc.exists:
        try:
            uid_val = int(user_id) if str(user_id).isdigit() else user_id
            docs = list(db.collection("users").where("id", "==", uid_val).limit(1).stream())
            if docs:
                doc_ref = docs[0].reference
            else:
                return False
        except Exception:
            return False
    now_utc = datetime.now(timezone.utc)
    u_data = doc.to_dict() or {}
    u_role = str(u_data.get("role", "")).lower()

    doc_ref.update({
        "approval_status": "REMOVED",
        "is_active": False,
        "is_deleted": True,
        "deleted_at": now_utc,
        "updated_at": now_utc,
    })

    # If deleting Admin, release the exclusive Admin restriction
    if u_role == "admin":
        try:
            lock_ref = db.collection("system").document("admin_meta")
            lock_ref.set({
                "is_occupied": False,
                "active_admin_id": None,
                "active_admin_email": None,
                "released_at": now_utc,
            })
            logger.info("Exclusive admin restriction successfully released after deleting admin account %s", user_id)
        except Exception as e:
            logger.warning("Failed to release admin_meta lock: %s", e)

    invalidate_user_caches(user_id)
    return True


def deactivate_user(user_id: int) -> bool:
    """Deactivate user account safely."""
    return remove_user_account(user_id)


def delete_user(user_id: int) -> bool:
    """Safe deletion alias."""
    return remove_user_account(user_id)



def get_user_by_id(user_id: int) -> Optional[User]:
    if user_id is None:
        return None
    db = get_firestore_db()
    doc = db.collection("users").document(str(user_id)).get()
    if not doc.exists:
        # Fallback to query by id field
        try:
            uid_val = int(user_id) if str(user_id).isdigit() else user_id
            docs = list(db.collection("users").where("id", "==", uid_val).limit(1).stream())
            if not docs and isinstance(uid_val, int):
                docs = list(db.collection("users").where("id", "==", str(uid_val)).limit(1).stream())
            if docs:
                data = docs[0].to_dict() or {}
                if "id" not in data or data["id"] is None:
                    data["id"] = int(docs[0].id) if docs[0].id.isdigit() else docs[0].id
                return User.from_dict(data)
        except Exception:
            pass
        return None
    data = doc.to_dict() or {}
    if "id" not in data or data["id"] is None:
        try:
            data["id"] = int(user_id) if str(user_id).isdigit() else user_id
        except Exception:
            data["id"] = user_id
    return User.from_dict(data)


def get_user_by_email(email: str) -> Optional[User]:
    if not email:
        return None
    db = get_firestore_db()
    docs = db.collection("users").where("email", "==", email.strip().lower()).limit(1).stream()
    for doc in docs:
        data = doc.to_dict() or {}
        if "id" not in data or data["id"] is None:
            data["id"] = int(doc.id) if doc.id.isdigit() else doc.id
        return User.from_dict(data)
    return None


def get_user_by_email_and_role(email: str, role: str) -> Optional[User]:
    if not email:
        return None
    user = get_user_by_email(email)
    if not user:
        return None
    user_role_str = (user.role.value if hasattr(user.role, "value") else str(user.role)).lower().strip()
    target_role_str = (role.value if hasattr(role, "value") else str(role)).lower().strip()
    if user_role_str == target_role_str:
        return user
    return None


def update_user(user_id: int, updates: dict) -> Optional[User]:
    if user_id is None or not updates:
        return None
    db = get_firestore_db()
    doc_ref = db.collection("users").document(str(user_id))
    doc = doc_ref.get()
    if not doc.exists:
        return None
    to_update = dict(updates)
    to_update["updated_at"] = datetime.now(timezone.utc)
    doc_ref.update(to_update)
    return get_user_by_id(user_id)


def _normalize_phone_digits(p: str) -> str:
    if not p:
        return ""
    import re
    return re.sub(r"[\s\-\(\)]", "", str(p).strip())


def get_user_by_phone(phone: str) -> Optional[User]:
    if not phone:
        return None

    clean_phone = _normalize_phone_digits(phone)
    raw_phone = str(phone).strip()
    db = get_firestore_db()

    # Try clean first
    docs = db.collection("users").where("phone", "==", clean_phone).limit(1).stream()
    for doc in docs:
        data = doc.to_dict() or {}
        if "id" not in data or data["id"] is None:
            data["id"] = int(doc.id) if doc.id.isdigit() else doc.id
        return User.from_dict(data)

    # Fallback to raw if different
    if raw_phone != clean_phone:
        docs = db.collection("users").where("phone", "==", raw_phone).limit(1).stream()
        for doc in docs:
            data = doc.to_dict() or {}
            if "id" not in data or data["id"] is None:
                data["id"] = int(doc.id) if doc.id.isdigit() else doc.id
            return User.from_dict(data)

    return None


def get_user_by_reg_no(reg_no: str) -> Optional[User]:
    db = get_firestore_db()
    clean_reg = reg_no.strip()
    if not clean_reg:
        return None
    for candidate in dict.fromkeys([clean_reg.upper(), clean_reg, clean_reg.lower()]):
        docs = db.collection("users").where("registration_number", "==", candidate).limit(1).stream()
        for doc in docs:
            return User.from_dict(doc.to_dict())
    return None


def update_user_profile(
    user_id: int,
    name: Optional[str] = None,
    phone: Optional[str] = None,
    department: Optional[str] = None,
    semester: Optional[str] = None,
    profile_picture: Optional[str] = None,
    registration_number: Optional[str] = None,
) -> Optional[User]:
    db = get_firestore_db()
    doc_ref = db.collection("users").document(str(user_id))
    doc = doc_ref.get()
    if not doc.exists:
        return None

    updates = {"updated_at": datetime.now(timezone.utc)}
    if name is not None:
        updates["name"] = name
    if phone is not None:
        updates["phone"] = phone
    if department is not None:
        updates["department"] = department
    if semester is not None:
        updates["semester"] = semester
    if profile_picture is not None:
        updates["profile_picture"] = profile_picture
    if registration_number is not None:
        updates["registration_number"] = registration_number

    doc_ref.update(updates)
    return get_user_by_id(user_id)


def update_user_password(user_id: int, new_hashed_password: str) -> bool:
    db = get_firestore_db()
    doc_ref = db.collection("users").document(str(user_id))
    doc = doc_ref.get()
    if not doc.exists:
        return False
    doc_ref.update({
        "hashed_password": new_hashed_password,
        "updated_at": datetime.now(timezone.utc),
    })
    return True


def verify_user_email_in_db(user_id: int) -> bool:
    db = get_firestore_db()
    doc_ref = db.collection("users").document(str(user_id))
    doc = doc_ref.get()
    if not doc.exists:
        return False
    doc_ref.update({
        "is_email_verified": True,
        "updated_at": datetime.now(timezone.utc),
    })
    return True


# ============================================================
# AUDIT LOGS
# ============================================================

def create_audit_log(
    action: str,
    user_id: Optional[int] = None,
    user_email: Optional[str] = None,
    user_role: Optional[str] = None,
    target_resource: Optional[str] = None,
    target_id: Optional[int] = None,
    entity_type: Optional[str] = None,
    entity_id: Optional[int] = None,
    details: Optional[object] = None,
    ip_address: Optional[str] = None,
) -> AuditLog:
    db = get_firestore_db()
    log_id = get_next_id("audit_logs")
    resolved_entity_type = entity_type or target_resource
    resolved_entity_id = entity_id if entity_id is not None else target_id
    resolved_details = str(details) if details is not None else None
    log = AuditLog(
        id=log_id,
        user_id=user_id,
        action=action,
        entity_type=resolved_entity_type,
        entity_id=resolved_entity_id,
        ip_address=ip_address,
        details=resolved_details,
        created_at=datetime.now(timezone.utc),
    )
    db.collection("audit_logs").document(str(log_id)).set(log.to_dict())
    return log


def get_audit_logs(
    limit: int = 50,
    action: Optional[str] = None,
    user_id: Optional[int] = None,
) -> List[AuditLog]:
    db = get_firestore_db()
    safe_limit = min(max(1, int(limit)), 200)
    query = db.collection("audit_logs")
    if action:
        query = query.where("action", "==", action)
    if user_id:
        query = query.where("user_id", "==", user_id)
    scan_limit = min(500, max(100, safe_limit * 5))
    docs = query.limit(scan_limit).stream()
    logs: List[AuditLog] = []
    for doc in docs:
        logs.append(AuditLog.from_dict(doc.to_dict()))
    logs.sort(key=lambda l: _safe_dt_sort_key(l.created_at), reverse=True)
    return logs[:safe_limit]


# ============================================================
# EVENTS
# ============================================================

def create_event(
    title: str,
    description: str,
    category: str,
    venue: str,
    event_date: date,
    event_time: str,
    total_seats: int,
    available_seats: int,
    poster_url: Optional[str] = None,
    created_by: Optional[int] = None,
    organizer_name: Optional[str] = None,
    organizer_email: Optional[str] = None,
    organizer_department: Optional[str] = None,
    registration_type: str = "both",
    max_team_size: int = 4,
    rules: Optional[str] = None,
    requirements: Optional[str] = None,
) -> Event:
    db = get_firestore_db()
    event_id = get_next_id("events")

    # Fetch organizer details
    organizer = get_user_by_id(created_by) if created_by else None
    organizer_name = organizer.name if organizer else None
    organizer_email = organizer.email if organizer else None
    organizer_department = organizer.department if organizer else None

    event = Event(
        id=event_id,
        title=title,
        description=description,
        category=category,
        venue=venue,
        event_date=event_date,
        event_time=event_time,
        total_seats=total_seats,
        available_seats=available_seats,
        poster_url=poster_url,
        created_by=created_by,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        organizer_name=organizer_name,
        organizer_email=organizer_email,
        organizer_department=organizer_department,
        registration_type=registration_type,
        max_team_size=max_team_size,
        rules=rules,
        requirements=requirements,
    )
    db.collection("events").document(str(event_id)).set(event.to_dict())

    # Record initial creation in edit history
    if created_by:
        create_event_edit_history(
            event_id=event_id,
            faculty_id=created_by,
            faculty_name=organizer_name or "Faculty Member",
            action="create",
            changed_fields={"status": {"old": None, "new": "Event created"}},
        )

    invalidate_event_caches()
    return event


def count_active_registrations_for_event(event_id: int) -> int:
    if event_id is None:
        return 0
    cache_key = f"active_regs_count:{event_id}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    try:
        db = get_firestore_db()
        eid_int = int(event_id)
    except (ValueError, TypeError):
        eid_int = event_id
    except Exception as e:
        logger.error(f"Error accessing DB for active registrations count: {e}")
        return 0

    doc_map = {}
    try:
        for d in db.collection("registrations").where("event_id", "==", eid_int).stream():
            doc_map[d.id] = d
        if str(eid_int) != eid_int:
            for d in db.collection("registrations").where("event_id", "==", str(eid_int)).stream():
                doc_map[d.id] = d
    except Exception as e:
        logger.warning(f"Failed to query registrations for event {eid_int}: {e}")

    active_count = sum(
        1 for d in doc_map.values()
        if str((d.to_dict() or {}).get("status", "")).strip().lower() in SEAT_OCCUPYING_STATUSES
    )
    cache.set(cache_key, active_count, ttl_seconds=15.0)
    return active_count


def get_event_capacity(event_id: int) -> dict:
    if event_id is None:
        return {
            "event_id": 0,
            "totalCapacity": 0,
            "activeRegistrations": 0,
            "remainingSeats": 0,
            "total_capacity": 0,
            "active_registrations": 0,
            "remaining_seats": 0,
            "total_registrations": 0,
            "approved_count": 0,
            "pending_count": 0,
            "cancelled_count": 0,
            "attended_count": 0,
        }
    cache_key = f"event_capacity:{event_id}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    db = get_firestore_db()
    try:
        eid_int = int(event_id)
    except (ValueError, TypeError):
        eid_int = event_id

    doc = db.collection("events").document(str(eid_int)).get()
    if not doc.exists:
        empty_res = {
            "event_id": int(eid_int) if str(eid_int).isdigit() else 0,
            "totalCapacity": 0,
            "activeRegistrations": 0,
            "remainingSeats": 0,
            "total_capacity": 0,
            "active_registrations": 0,
            "remaining_seats": 0,
            "total_registrations": 0,
            "approved_count": 0,
            "pending_count": 0,
            "cancelled_count": 0,
            "attended_count": 0,
        }
        return empty_res

    event_data = doc.to_dict() or {}
    total_cap = int(event_data.get("total_seats", 0))

    # Comprehensive counts across all registration docs for this event
    doc_map = {}
    try:
        for d in db.collection("registrations").where("event_id", "==", eid_int).stream():
            doc_map[d.id] = d
        if str(eid_int) != eid_int:
            for d in db.collection("registrations").where("event_id", "==", str(eid_int)).stream():
                doc_map[d.id] = d
    except Exception as e:
        logger.warning(f"Error querying event {eid_int} capacity: {e}")

    total_regs = len(doc_map)
    approved_count = 0
    pending_count = 0
    cancelled_count = 0
    attended_count = 0
    active_count = 0

    for d in doc_map.values():
        r = d.to_dict() or {}
        st = str(r.get("status", "")).strip().lower()
        if st in SEAT_OCCUPYING_STATUSES:
            active_count += 1
        if st == "approved":
            approved_count += 1
        elif st in ("pending", "registered"):
            pending_count += 1
        elif st == "cancelled":
            cancelled_count += 1

        if st in ("attended", "completed") or r.get("checked_in_at"):
            attended_count += 1

    remaining = max(0, total_cap - active_count)

    res = {
        "event_id": int(eid_int) if str(eid_int).isdigit() else eid_int,
        "totalCapacity": total_cap,
        "activeRegistrations": active_count,
        "remainingSeats": remaining,
        "total_capacity": total_cap,
        "active_registrations": active_count,
        "remaining_seats": remaining,
        "total_registrations": total_regs,
        "approved_count": approved_count,
        "pending_count": pending_count,
        "cancelled_count": cancelled_count,
        "attended_count": attended_count,
    }
    cache.set(cache_key, res, ttl_seconds=15.0)
    return res


getEventCapacity = get_event_capacity


def get_event_by_id(event_id: int, include_live_capacity: bool = True) -> Optional[Event]:
    if event_id is None:
        return None
    cache_key = f"event:{event_id}:{include_live_capacity}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    db = get_firestore_db()
    try:
        eid_int = int(event_id)
    except (ValueError, TypeError):
        eid_int = event_id

    doc = db.collection("events").document(str(eid_int)).get()
    if not doc.exists:
        return None
    event_data = doc.to_dict() or {}
    if "id" not in event_data or event_data["id"] is None:
        event_data["id"] = int(eid_int) if str(eid_int).isdigit() else eid_int

    # Ensure organizer details are up to date if created_by is set
    if event_data.get("created_by") and not event_data.get("organizer_name"):
        organizer = get_user_by_id(event_data["created_by"])
        if organizer:
            event_data["organizer_name"] = organizer.name
            event_data["organizer_email"] = organizer.email
            event_data["organizer_department"] = organizer.department

    # Live authoritative available seats calculation
    total_cap = int(event_data.get("total_seats", 0))
    if include_live_capacity:
        active_count = count_active_registrations_for_event(eid_int)
        rem_seats = max(0, total_cap - active_count)
        event_data["available_seats"] = rem_seats
    else:
        if "available_seats" not in event_data:
            event_data["available_seats"] = total_cap

    event_obj = Event.from_dict(event_data, doc_id=doc.id)
    cache.set(cache_key, event_obj, ttl_seconds=20.0)
    return event_obj


def list_events(
    search: Optional[str] = None,
    category: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    sort_by: str = "event_date",
    sort_order: str = "asc",
    page: int = 1,
    page_size: int = 9,
) -> Tuple[int, List[Event]]:
    cache_key = f"list_events:{search}:{category}:{date_from}:{date_to}:{sort_by}:{sort_order}:{page}:{page_size}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    db = get_firestore_db()

    docs = []
    try:
        docs = list(db.collection("events").limit(500).stream())
    except Exception as e:
        logger.error(f"Error streaming events in list_events: {e}")
    all_events: List[Event] = []

    for doc in docs:
        event = Event.from_dict(doc.to_dict(), doc_id=doc.id)
        if not event:
            continue

        # Clamp authoritative available_seats maintained transactionally on the event doc
        event.available_seats = max(0, min(event.total_seats, int(event.available_seats or 0)))

        # Category filter
        if category and event.category.lower() != category.lower():
            continue

        # Date range filter
        if date_from and event.event_date < date_from:
            continue
        if date_to and event.event_date > date_to:
            continue

        # Search filter (case-insensitive substring match on title, description, venue)
        if search:
            s = search.lower()
            if (
                s not in (event.title or "").lower()
                and s not in (event.description or "").lower()
                and s not in (event.venue or "").lower()
            ):
                continue

        all_events.append(event)

    total = len(all_events)

    # Bulletproof sorting helper that never throws TypeError on mixed date/str/None types
    def sort_key(e: Event):
        val = getattr(e, sort_by, None)
        if val is None:
            return ""
        if isinstance(val, (datetime, date)):
            return val.isoformat()
        return str(val).lower()

    reverse = (sort_order == "desc")
    all_events.sort(key=sort_key, reverse=reverse)

    # Pagination
    start = (page - 1) * page_size
    end = start + page_size
    items = all_events[start:end]

    res = (total, items)
    cache.set(cache_key, res, ttl_seconds=15.0)
    return res


def get_all_events() -> List[Event]:
    cached = cache.get("all_events")
    if cached is not None:
        return cached

    db = get_firestore_db()
    docs = db.collection("events").limit(500).stream()
    events = []
    for d in docs:
        ev = Event.from_dict(d.to_dict(), doc_id=d.id)
        if ev:
            ev.available_seats = max(0, min(ev.total_seats, int(ev.available_seats or 0)))
            events.append(ev)
    cache.set("all_events", events, ttl_seconds=15.0)
    return events


def get_all_users() -> List[User]:
    cached = cache.get("all_users")
    if cached is not None:
        return cached

    db = get_firestore_db()
    docs = db.collection("users").limit(2000).stream()
    users = []
    for d in docs:
        u = User.from_dict(d.to_dict())
        if u:
            users.append(u)
    cache.set("all_users", users, ttl_seconds=15.0)
    return users


def list_categories() -> List[str]:
    cached = cache.get("event_categories")
    if cached is not None:
        return cached
    categories = {ev.category for ev in get_all_events() if ev.category}
    res = sorted(list(categories))
    cache.set("event_categories", res, ttl_seconds=30.0)
    return res


def update_event(event_id: int, updates: dict) -> Optional[Event]:
    db = get_firestore_db()
    doc_ref = db.collection("events").document(str(event_id))
    doc = doc_ref.get()
    if not doc.exists:
        return None
    updates["updated_at"] = datetime.now(timezone.utc)
    if "event_date" in updates and isinstance(updates["event_date"], date):
        updates["event_date"] = updates["event_date"].isoformat()
    doc_ref.update(updates)
    invalidate_event_caches(event_id)
    return get_event_by_id(event_id)


def create_event_edit_history(
    event_id: int,
    faculty_id: int,
    faculty_name: str,
    action: str,
    changed_fields: Optional[dict] = None,
) -> EventEditHistory:
    db = get_firestore_db()
    hist_id = get_next_id("event_edit_history")
    history = EventEditHistory(
        id=hist_id,
        event_id=event_id,
        faculty_id=faculty_id,
        faculty_name=faculty_name,
        action=action,
        changed_fields=changed_fields or {},
        created_at=datetime.now(timezone.utc),
    )
    db.collection("event_edit_history").document(str(hist_id)).set(history.to_dict())
    return history


def get_event_edit_history(event_id: int) -> List[EventEditHistory]:
    db = get_firestore_db()
    docs = (
        db.collection("event_edit_history")
        .where("event_id", "==", int(event_id))
        .stream()
    )
    history_items = [EventEditHistory.from_dict(d.to_dict()) for d in docs]
    history_items.sort(key=lambda h: h.created_at, reverse=True)
    return history_items


def delete_event(event_id: int) -> bool:
    db = get_firestore_db()
    doc_ref = db.collection("events").document(str(event_id))
    doc = doc_ref.get()
    if not doc.exists:
        return False
    doc_ref.delete()
    invalidate_event_caches(event_id)
    return True


def get_events_by_organizer(created_by: int) -> List[Event]:
    db = get_firestore_db()
    docs = db.collection("events").where("created_by", "==", int(created_by)).stream()
    events = [Event.from_dict(d.to_dict()) for d in docs]
    for ev in events:
        if ev:
            ev.available_seats = max(0, ev.total_seats - count_active_registrations_for_event(ev.id))
    return events


get_events_by_faculty = get_events_by_organizer


# ============================================================
# REGISTRATIONS & SEATING
# ============================================================

def _safe_dt_sort_key(dt_val):
    if not dt_val:
        return datetime.min.replace(tzinfo=timezone.utc)
    if isinstance(dt_val, datetime):
        if dt_val.tzinfo is None:
            return dt_val.replace(tzinfo=timezone.utc)
        return dt_val
    if isinstance(dt_val, str):
        try:
            parsed = datetime.fromisoformat(dt_val.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                return parsed.replace(tzinfo=timezone.utc)
            return parsed
        except Exception:
            return datetime.min.replace(tzinfo=timezone.utc)
    return datetime.min.replace(tzinfo=timezone.utc)


def create_registration_atomic(
    event_id: int,
    student_id: int,
    ticket_code: str,
) -> Tuple[bool, str, Optional[Registration]]:
    """
    Atomically register a student for an event using a Firestore transaction.
    Prevents seat overbooking and duplicate concurrent registrations.
    """
    db = get_firestore_db()
    try:
        eid_int = int(event_id)
    except (ValueError, TypeError):
        eid_int = event_id
    try:
        sid_int = int(student_id)
    except (ValueError, TypeError):
        sid_int = student_id

    # Legacy check for registrations created prior to deterministic lock docs
    existing_regs_map = {}
    for d in db.collection("registrations").where("event_id", "==", eid_int).where("student_id", "==", sid_int).stream():
        existing_regs_map[d.id] = d
    if str(eid_int) != eid_int or str(sid_int) != sid_int:
        for d in db.collection("registrations").where("event_id", "==", str(eid_int)).where("student_id", "==", str(sid_int)).stream():
            existing_regs_map[d.id] = d

    for doc in existing_regs_map.values():
        st = str((doc.to_dict() or {}).get("status", "")).strip().lower()
        if st in SEAT_OCCUPYING_STATUSES:
            return False, "You are already actively registered for this event", None

    reg_id = get_next_id("registrations")
    event_ref = db.collection("events").document(str(eid_int))
    lock_ref = db.collection("registration_locks").document(f"{eid_int}_{sid_int}")
    reg_ref = db.collection("registrations").document(str(reg_id))
    now_utc = datetime.now(timezone.utc)

    new_reg = Registration(
        id=reg_id,
        event_id=eid_int,
        student_id=sid_int,
        ticket_code=ticket_code,
        status=RegistrationStatus.registered,
        registered_at=now_utc,
    )

    @transactional
    def _register_txn(txn: Transaction) -> Tuple[bool, str, Optional[Registration]]:
        event_snap = event_ref.get(transaction=txn)
        if not event_snap.exists:
            return False, "Event not found", None

        lock_snap = lock_ref.get(transaction=txn)
        if lock_snap.exists and (lock_snap.to_dict() or {}).get("active"):
            return False, "You are already actively registered for this event", None

        event_data = event_snap.to_dict() or {}
        total_cap = int(event_data.get("total_seats", 0))
        raw_avail = event_data.get("available_seats")
        avail = min(total_cap, int(raw_avail)) if raw_avail is not None else total_cap
        if avail <= 0:
            return False, "Event has reached maximum capacity", None

        txn.set(lock_ref, {
            "active": True,
            "registration_id": reg_id,
            "event_id": eid_int,
            "student_id": sid_int,
            "updated_at": now_utc,
        })
        txn.set(reg_ref, new_reg.to_dict())
        txn.update(event_ref, {
            "available_seats": avail - 1,
            "updated_at": now_utc,
        })
        return True, "Registration successful", new_reg

    txn = db.transaction()
    if isinstance(txn, Transaction):
        ok, msg, created = _register_txn(txn)
        if ok:
            invalidate_registration_caches(event_id, student_id)
        return ok, msg, created
    return False, "Transaction required for event registration", None


def update_registration_qr(registration_id: int, qr_code_path: str) -> Optional[Registration]:
    db = get_firestore_db()
    doc_ref = db.collection("registrations").document(str(registration_id))
    doc_ref.update({"qr_code_path": qr_code_path})
    return get_registration_by_id(registration_id)


def get_registration_by_id(registration_id: int) -> Optional[Registration]:
    if registration_id is None:
        return None
    db = get_firestore_db()
    doc = db.collection("registrations").document(str(registration_id)).get()
    if not doc.exists:
        return None
    reg_data = doc.to_dict() or {}
    if "id" not in reg_data or reg_data["id"] is None:
        reg_data["id"] = int(registration_id)
    event = get_event_by_id(reg_data.get("event_id"))
    student = get_user_by_id(reg_data.get("student_id"))
    return Registration.from_dict(reg_data, event=event, student=student)


def get_my_registrations(student_id: int) -> List[Registration]:
    cache_key = f"my_regs:{student_id}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    db = get_firestore_db()
    try:
        sid_int = int(student_id)
    except (ValueError, TypeError):
        sid_int = student_id
    doc_map = {}
    for d in db.collection("registrations").where("student_id", "==", sid_int).stream():
        doc_map[d.id] = d
    if str(sid_int) != sid_int:
        for d in db.collection("registrations").where("student_id", "==", str(sid_int)).stream():
            doc_map[d.id] = d

    # Pre-extract unique events without triggering cascading full DB registration scans
    event_ids = set()
    raw_regs = []
    for doc in doc_map.values():
        reg_data = doc.to_dict() or {}
        if "id" not in reg_data or reg_data["id"] is None:
            try:
                reg_data["id"] = int(doc.id)
            except Exception:
                reg_data["id"] = doc.id
        ev_id = reg_data.get("event_id")
        if ev_id is not None:
            event_ids.add(ev_id)
        raw_regs.append(reg_data)

    event_map = {}
    for eid in event_ids:
        ev = get_event_by_id(eid, include_live_capacity=False)
        if ev:
            event_map[eid] = ev
            event_map[str(eid)] = ev
            try:
                event_map[int(eid)] = ev
            except (ValueError, TypeError):
                pass

    regs: List[Registration] = []
    for reg_data in raw_regs:
        event = event_map.get(reg_data.get("event_id"))
        regs.append(Registration.from_dict(reg_data, event=event))
    regs.sort(key=lambda r: _safe_dt_sort_key(r.registered_at), reverse=True)

    cache.set(cache_key, regs, ttl_seconds=15.0)
    return regs


def get_registration_by_ticket_code(ticket_code: str) -> Optional[Registration]:
    clean = (ticket_code or "").lstrip("#").strip()
    if not clean:
        return None
    db = get_firestore_db()
    for candidate in dict.fromkeys([clean, clean.upper(), clean.lower()]):
        docs = list(db.collection("registrations").where("ticket_code", "==", candidate).limit(1).stream())
        if docs:
            data = docs[0].to_dict() or {}
            if "id" not in data or data["id"] is None:
                data["id"] = int(docs[0].id) if str(docs[0].id).isdigit() else docs[0].id
            return Registration.from_dict(data)
    if clean.upper().startswith("REG-") and clean[4:].isdigit():
        return get_registration_by_id(int(clean[4:]))
    return None


def get_event_registrations(
    event_id: int,
    search: Optional[str] = None,
    branch: Optional[str] = None,
    status: Optional[str] = None,
    semester: Optional[str] = None,
) -> List[Registration]:
    db = get_firestore_db()
    try:
        eid_int = int(event_id)
    except (ValueError, TypeError):
        eid_int = event_id

    doc_map = {}
    for d in db.collection("registrations").where("event_id", "==", eid_int).stream():
        doc_map[d.id] = d
    if str(eid_int) != eid_int:
        for d in db.collection("registrations").where("event_id", "==", str(eid_int)).stream():
            doc_map[d.id] = d
    docs = list(doc_map.values())

    regs: List[Registration] = []
    event = get_event_by_id(eid_int)
    student_cache = {}
    for doc in docs:
        reg_data = doc.to_dict() or {}
        if "id" not in reg_data or reg_data["id"] is None:
            try:
                reg_data["id"] = int(doc.id)
            except Exception:
                reg_data["id"] = doc.id
        sid = reg_data.get("student_id")
        if sid not in student_cache:
            student_cache[sid] = get_user_by_id(sid)
        student = student_cache[sid]
        regs.append(Registration.from_dict(reg_data, event=event, student=student))

    # Apply branch filter
    if branch and branch.strip().lower() not in ("all", ""):
        target_branch = branch.strip().lower()
        regs = [
            r for r in regs
            if (r.student and (r.student.department or "").strip().lower() == target_branch)
            or (not r.student and target_branch in ("general", "unassigned"))
        ]

    # Apply status filter
    if status and status.strip().lower() not in ("all", ""):
        target_status = status.strip().lower()
        regs = [
            r for r in regs
            if str(r.status.value if hasattr(r.status, "value") else r.status).strip().lower() == target_status
        ]

    # Apply semester filter
    if semester and semester.strip().lower() not in ("all", ""):
        target_sem = semester.strip().lower()
        regs = [
            r for r in regs
            if r.student and str(r.student.semester or "").strip().lower() == target_sem
        ]

    # Apply multi-field search filter
    if search and search.strip():
        term = search.strip().lower()
        filtered = []
        for r in regs:
            s_name = (r.student.name if r.student and r.student.name else "").lower()
            s_reg = (r.student.registration_number if r.student and r.student.registration_number else "").lower()
            s_email = (r.student.email if r.student and r.student.email else "").lower()
            s_dept = (r.student.department if r.student and r.student.department else "").lower()
            s_sem = (str(r.student.semester) if r.student and r.student.semester else "").lower()
            ticket = (r.ticket_code or "").lower()
            st_val = str(r.status.value if hasattr(r.status, "value") else r.status).lower()
            ev_title = (r.event.title if r.event and r.event.title else "").lower()

            if (
                term in s_name
                or term in s_reg
                or term in s_email
                or term in s_dept
                or term in s_sem
                or term in ticket
                or term in st_val
                or term in ev_title
            ):
                filtered.append(r)
        regs = filtered

    regs.sort(key=lambda r: _safe_dt_sort_key(r.registered_at), reverse=True)
    return regs


def get_event_branch_stats(event_id: int) -> dict:
    """
    Dynamically computes real-time branch/department statistics directly
    from student registrations for an event (zero hardcoded values).
    """
    db = get_firestore_db()
    try:
        eid_int = int(event_id)
    except (ValueError, TypeError):
        eid_int = event_id

    doc_map = {}
    for d in db.collection("registrations").where("event_id", "==", eid_int).stream():
        doc_map[d.id] = d
    if str(eid_int) != eid_int:
        for d in db.collection("registrations").where("event_id", "==", str(eid_int)).stream():
            doc_map[d.id] = d

    branch_data = defaultdict(lambda: {"total": 0, "approved": 0, "pending": 0, "cancelled": 0, "attended": 0})
    total_registrations = 0
    approved_registrations = 0
    pending_registrations = 0
    cancelled_registrations = 0
    attended_registrations = 0

    student_cache = {}
    for doc in doc_map.values():
        reg_data = doc.to_dict() or {}
        st = str(reg_data.get("status", "registered")).strip().lower()
        sid = reg_data.get("student_id")
        if sid not in student_cache:
            student_cache[sid] = get_user_by_id(sid) if sid is not None else None
        student = student_cache[sid]
        branch_name = (student.department.strip() if student and student.department else "General").upper()

        total_registrations += 1
        branch_data[branch_name]["total"] += 1

        if st == "approved":
            approved_registrations += 1
            branch_data[branch_name]["approved"] += 1
        elif st in ("registered", "pending"):
            pending_registrations += 1
            branch_data[branch_name]["pending"] += 1
        elif st == "cancelled":
            cancelled_registrations += 1
            branch_data[branch_name]["cancelled"] += 1
        elif st in ("attended", "completed"):
            attended_registrations += 1
            branch_data[branch_name]["attended"] += 1

    branches_list = []
    for b_name, counts in sorted(branch_data.items(), key=lambda item: item[1]["total"], reverse=True):
        branches_list.append({
            "branch": b_name,
            "total": counts["total"],
            "approved": counts["approved"],
            "pending": counts["pending"],
            "cancelled": counts["cancelled"],
            "attended": counts["attended"],
        })

    return {
        "event_id": eid_int,
        "total_registrations": total_registrations,
        "total_branches": len(branches_list),
        "approved_registrations": approved_registrations,
        "pending_registrations": pending_registrations,
        "cancelled_registrations": cancelled_registrations,
        "attended_registrations": attended_registrations,
        "branches": branches_list,
    }


def get_event_seat_map(event_id: int) -> dict:
    """Deprecated: Seating allocation has been replaced with open branch registrations."""
    event = get_event_by_id(event_id)
    return {
        "event_id": event_id,
        "event_title": event.title if event else "Event",
        "total_seats": event.total_seats if event else 0,
        "seats": [],
    }


def reassign_registration_seat(registration_id: int, new_seat_number: str) -> Tuple[bool, str, Optional[Registration]]:
    """Deprecated: Seating allocation has been removed."""
    return False, "Seat allocation has been removed from this system", None


def cancel_registration_by_student(registration_id: int, student_id: int) -> Tuple[bool, str]:
    db = get_firestore_db()
    reg_ref = db.collection("registrations").document(str(registration_id))
    now_utc = datetime.now(timezone.utc)

    try:
        check_sid = int(student_id)
    except (ValueError, TypeError):
        check_sid = student_id

    reg_preview = reg_ref.get()
    if not reg_preview.exists:
        return False, "Registration not found"
    preview_data = reg_preview.to_dict() or {}
    eid = preview_data.get("event_id")
    event_ref = db.collection("events").document(str(eid)) if eid is not None else None
    lock_ref = db.collection("registration_locks").document(f"{eid}_{check_sid}") if eid is not None else None

    @transactional
    def _cancel_txn(txn: Transaction) -> Tuple[bool, str]:
        reg_snap = reg_ref.get(transaction=txn)
        if not reg_snap.exists:
            return False, "Registration not found"
        reg_data = reg_snap.to_dict() or {}
        try:
            reg_sid = int(reg_data.get("student_id"))
        except (ValueError, TypeError):
            reg_sid = reg_data.get("student_id")
        if reg_sid != check_sid:
            return False, "Registration not found"

        curr_status = str(reg_data.get("status", "")).strip().lower()
        if curr_status == "cancelled" or curr_status == RegistrationStatus.cancelled.value:
            return False, "Registration already cancelled"

        ev_snap = event_ref.get(transaction=txn) if event_ref is not None else None

        txn.update(reg_ref, {
            "status": RegistrationStatus.cancelled.value,
            "cancelled_at": now_utc,
            "updated_at": now_utc,
        })
        if lock_ref is not None:
            txn.set(lock_ref, {"active": False, "updated_at": now_utc}, merge=True)
        if ev_snap is not None and ev_snap.exists and curr_status in SEAT_OCCUPYING_STATUSES:
            ev_data = ev_snap.to_dict() or {}
            total_cap = int(ev_data.get("total_seats", 0))
            curr_avail = int(ev_data.get("available_seats", 0))
            txn.update(event_ref, {
                "available_seats": min(total_cap, curr_avail + 1),
                "updated_at": now_utc,
            })
        return True, "Registration cancelled successfully"

    txn = db.transaction()
    if isinstance(txn, Transaction):
        ok, msg = _cancel_txn(txn)
        if ok:
            invalidate_registration_caches(eid, student_id)
        return ok, msg
    return False, "Transaction required for cancellation"


def update_registration_status(
    registration_id: int,
    new_status: str,
    action_by_user_id: Optional[int] = None,
    action_by_user_name: Optional[str] = None,
) -> Tuple[Optional[Registration], bool, Optional[Event], Optional[User]]:
    db = get_firestore_db()
    reg_ref = db.collection("registrations").document(str(registration_id))
    reg_preview = reg_ref.get()
    if not reg_preview.exists:
        return None, False, None, None

    preview_data = reg_preview.to_dict() or {}
    eid = preview_data.get("event_id")
    sid = preview_data.get("student_id")
    event_ref = db.collection("events").document(str(eid)) if eid is not None else None
    lock_ref = db.collection("registration_locks").document(f"{eid}_{sid}") if (eid is not None and sid is not None) else None
    clean_new_status = str(new_status).strip().lower()
    now_utc = datetime.now(timezone.utc)

    @transactional
    def _status_txn(txn: Transaction):
        reg_snap = reg_ref.get(transaction=txn)
        if not reg_snap.exists:
            return None, False, False, False, False, ""
        reg_data = reg_snap.to_dict() or {}
        old_status = str(reg_data.get("status", "")).strip().lower()
        status_changed = (old_status != clean_new_status)
        is_cancelling = (clean_new_status == "cancelled" and old_status != "cancelled")
        is_approving = (clean_new_status == "approved" and old_status != "approved")
        is_rejecting = (clean_new_status == "rejected" and old_status != "rejected")

        ev_snap = event_ref.get(transaction=txn) if event_ref is not None else None

        updates = {"status": clean_new_status, "updated_at": now_utc}
        if clean_new_status == "approved":
            updates["approved_at"] = now_utc
            if action_by_user_id:
                updates["approved_by"] = action_by_user_id
            if action_by_user_name:
                updates["approved_by_name"] = action_by_user_name
        elif clean_new_status == "rejected":
            updates["rejected_at"] = now_utc
            if action_by_user_id:
                updates["rejected_by"] = action_by_user_id
            if action_by_user_name:
                updates["rejected_by_name"] = action_by_user_name
        elif clean_new_status == "cancelled":
            updates["cancelled_at"] = now_utc
            if action_by_user_id:
                updates["cancelled_by"] = action_by_user_id
            if action_by_user_name:
                updates["cancelled_by_name"] = action_by_user_name

        was_occupying = old_status in SEAT_OCCUPYING_STATUSES
        will_occupy = clean_new_status in SEAT_OCCUPYING_STATUSES
        if ev_snap is not None and ev_snap.exists and was_occupying != will_occupy:
            ev_data = ev_snap.to_dict() or {}
            total_cap = int(ev_data.get("total_seats", 0))
            curr_avail = int(ev_data.get("available_seats", total_cap))
            if was_occupying and not will_occupy:
                txn.update(event_ref, {"available_seats": min(total_cap, curr_avail + 1), "updated_at": now_utc})
            elif not was_occupying and will_occupy:
                if curr_avail <= 0:
                    raise ValueError("Event has reached maximum capacity")
                txn.update(event_ref, {"available_seats": curr_avail - 1, "updated_at": now_utc})

        txn.update(reg_ref, updates)
        if lock_ref is not None:
            txn.set(lock_ref, {"active": bool(will_occupy), "updated_at": now_utc}, merge=True)

        return True, status_changed, is_approving, is_rejecting, is_cancelling, old_status

    txn = db.transaction()
    if not isinstance(txn, Transaction):
        return None, False, None, None

    ok, status_changed, is_approving, is_rejecting, is_cancelling, old_status = _status_txn(txn)
    if not ok:
        return None, False, None, None

    invalidate_registration_caches(eid, sid)
    event = get_event_by_id(eid) if eid is not None else None
    student = get_user_by_id(sid)
    updated_reg = get_registration_by_id(registration_id)
    if updated_reg:
        updated_reg.status_changed = status_changed
        updated_reg.old_status = old_status
        updated_reg.is_approving = is_approving
        updated_reg.is_rejecting = is_rejecting
        updated_reg.is_cancelling = is_cancelling
    return updated_reg, is_cancelling, event, student



# ============================================================
# CERTIFICATES
# ============================================================

def create_certificate(
    registration_number: str,
    title: str,
    file_path: str,
    event_id: Optional[int] = None,
    uploaded_by: Optional[int] = None,
    pdf_base64: Optional[str] = None,
    student_id: Optional[int] = None,
    student_name: Optional[str] = None,
    department: Optional[str] = None,
    semester: Optional[str] = None,
    event_title: Optional[str] = None,
    award_standing: Optional[str] = None,
    achievement_wording: Optional[str] = None,
    score_or_remarks: Optional[str] = None,
    certificate_issuance_mode: Optional[str] = "upload",
    email_notification_status: Optional[str] = None,
) -> Certificate:
    db = get_firestore_db()
    cert_id = get_next_id("certificates")

    clean_reg = str(registration_number or "").strip()

    # Look up student if metadata missing
    student = None
    if clean_reg and (not student_name or not department or not student_id):
        student = get_user_by_reg_no(clean_reg)
        if student:
            student_id = student_id or student.id
            student_name = student_name or student.name
            department = department or student.department
            semester = semester or (str(student.semester) if student.semester else "")

    # Look up event if title missing
    event = None
    if event_id and not event_title:
        try:
            event = get_event_by_id(int(event_id))
            if event:
                event_title = event.title
        except Exception:
            pass

    cert = Certificate(
        id=cert_id,
        registration_number=clean_reg,
        title=title,
        file_path=file_path,
        event_id=event_id,
        uploaded_by=uploaded_by,
        uploaded_at=datetime.now(timezone.utc),
        pdf_base64=pdf_base64,
        student_id=student_id,
        student_name=student_name,
        department=department,
        semester=semester,
        event_title=event_title,
        award_standing=award_standing,
        achievement_wording=achievement_wording,
        score_or_remarks=score_or_remarks,
        certificate_issuance_mode=certificate_issuance_mode or "upload",
        email_notification_status=email_notification_status or "pending",
    )
    db.collection("certificates").document(str(cert_id)).set(cert.to_dict())

    # Synchronize student winner record in event_results if event and standing are provided
    if event_id and award_standing:
        try:
            eid_int = int(event_id)
            existing_results = db.collection("event_results").where("event_id", "==", eid_int).stream()
            matched_res_doc = None
            for d in existing_results:
                rdata = d.to_dict() or {}
                if (rdata.get("registration_number") or "").strip().lower() == clean_reg.lower():
                    matched_res_doc = d
                    break

            if matched_res_doc:
                matched_res_doc.reference.update({
                    "position": award_standing,
                    "score_or_remarks": score_or_remarks,
                    "certificate_id": cert_id,
                    "certificate_title": title,
                    "certificate_file_path": file_path,
                    "updated_at": datetime.now(timezone.utc),
                })
            else:
                create_event_result(
                    event_id=eid_int,
                    registration_number=clean_reg,
                    position=award_standing,
                    declared_by=uploaded_by or 0,
                    score_or_remarks=score_or_remarks,
                    certificate_id=cert_id,
                )
        except Exception as e:
            logger.error(f"Error syncing certificate to event_results: {e}")

    return cert


def get_certificate_by_id(certificate_id: int) -> Optional[Certificate]:
    if certificate_id is None:
        return None
    db = get_firestore_db()
    doc = db.collection("certificates").document(str(certificate_id)).get()
    if not doc.exists:
        return None
    data = doc.to_dict() or {}
    if "id" not in data or data["id"] is None:
        data["id"] = int(certificate_id)
    cert = Certificate.from_dict(data)
    _enrich_certificate(cert)
    return cert


def _enrich_certificate(cert: Certificate):
    """Fills in missing student name or event title for legacy certificates."""
    if not cert:
        return
    if not cert.student_name and cert.registration_number:
        try:
            st = get_user_by_reg_no(cert.registration_number)
            if st:
                cert.student_name = st.name
                cert.department = cert.department or st.department
                cert.student_id = cert.student_id or st.id
        except Exception:
            pass
    if not cert.event_title and cert.event_id:
        try:
            ev = get_event_by_id(cert.event_id)
            if ev:
                cert.event_title = ev.title
        except Exception:
            pass


def get_certificates_by_registration_number(registration_number: str) -> List[Certificate]:
    if not registration_number:
        return []
    db = get_firestore_db()
    docs = (
        db.collection("certificates")
        .where("registration_number", "==", str(registration_number).strip())
        .stream()
    )
    certs = [Certificate.from_dict(d.to_dict()) for d in docs]
    for c in certs:
        _enrich_certificate(c)
    certs.sort(key=lambda c: c.uploaded_at, reverse=True)
    return certs


def get_certificates_by_faculty(uploaded_by: int) -> List[Certificate]:
    db = get_firestore_db()
    docs = (
        db.collection("certificates")
        .where("uploaded_by", "==", int(uploaded_by))
        .stream()
    )
    certs = [Certificate.from_dict(d.to_dict()) for d in docs]
    for c in certs:
        _enrich_certificate(c)
    certs.sort(key=lambda c: c.uploaded_at, reverse=True)
    return certs


def get_all_certificates(limit: int = 500) -> List[Certificate]:
    """Return institutional certificates across all issuers for admin reporting using batched enrichment."""
    db = get_firestore_db()
    docs = db.collection("certificates").limit(limit).stream()
    certs = [c for d in docs if (c := Certificate.from_dict(d.to_dict())) is not None]
    if certs:
        users_by_reg = {
            (u.registration_number or "").strip(): u
            for u in get_all_users()
            if u.registration_number
        }
        events_by_id = {int(e.id): e for e in get_all_events()}
        for c in certs:
            if (not c.student_name or not c.department) and c.registration_number:
                st = users_by_reg.get(str(c.registration_number).strip())
                if st:
                    c.student_name = c.student_name or st.name
                    c.department = c.department or st.department
                    c.student_id = c.student_id or st.id
            if not c.event_title and c.event_id:
                ev = events_by_id.get(int(c.event_id))
                if ev:
                    c.event_title = ev.title
    certs.sort(key=lambda c: c.uploaded_at, reverse=True)
    return certs


def update_certificate(certificate_id: int, updates: dict) -> Optional[Certificate]:
    db = get_firestore_db()
    doc_ref = db.collection("certificates").document(str(certificate_id))
    doc = doc_ref.get()
    if not doc.exists:
        return None
    clean_updates = {k: v for k, v in updates.items() if v is not None}
    doc_ref.update(clean_updates)
    return get_certificate_by_id(certificate_id)


def delete_certificate(certificate_id: int) -> bool:
    db = get_firestore_db()
    doc_ref = db.collection("certificates").document(str(certificate_id))
    doc = doc_ref.get()
    if not doc.exists:
        return False
    doc_ref.delete()
    return True


# ============================================================
# NOTIFICATIONS
# ============================================================

def create_notification(
    user_id: int,
    title: str,
    message: str,
    type: NotificationType = NotificationType.general,
    force: bool = False,
) -> Optional[Notification]:
    if user_id is None:
        return None
    # Respect user's in-app notification preference
    if not force:
        try:
            recipient = get_user_by_id(user_id)
            if recipient:
                prefs = getattr(recipient, "notification_preferences", None) or {}
                if prefs.get("in_app") is False:
                    logger.debug("In-app notification skipped for user %s per user preferences", user_id)
                    return None
        except Exception:
            pass

    db = get_firestore_db()
    notif_id = get_next_id("notifications")
    notif = Notification(
        id=notif_id,
        user_id=user_id,
        title=title,
        message=message,
        type=type,
        is_read=False,
        created_at=datetime.now(timezone.utc),
    )
    db.collection("notifications").document(str(notif_id)).set(notif.to_dict())
    try:
        from app.services.websocket_manager import notify_user_sync

        notify_user_sync(
            user_id,
            {
                "type": "NOTIFICATION_CREATED",
                "notification_id": notif.id,
            },
        )
    except Exception:
        pass
    return notif


def list_notifications(
    user_id: int,
    search: Optional[str] = None,
    type: Optional[NotificationType] = None,
    unread_only: bool = False,
) -> List[Notification]:
    db = get_firestore_db()
    docs = (
        db.collection("notifications")
        .where("user_id", "==", int(user_id))
        .limit(100)
        .stream()
    )
    results: List[Notification] = []
    for doc in docs:
        notif = Notification.from_dict(doc.to_dict())
        if not notif:
            continue
        if unread_only and notif.is_read:
            continue
        if type:
            type_val = type.value if hasattr(type, "value") else str(type)
            notif_type_val = notif.type.value if hasattr(notif.type, "value") else str(notif.type)
            if notif_type_val != type_val:
                continue
        if search and search.lower() not in (notif.title or "").lower():
            continue
        results.append(notif)

    results.sort(key=lambda n: n.created_at, reverse=True)
    return results


def get_unread_notification_count(user_id: int) -> int:
    db = get_firestore_db()
    docs = (
        db.collection("notifications")
        .where("user_id", "==", int(user_id))
        .where("is_read", "==", False)
        .stream()
    )
    return sum(1 for _ in docs)


def mark_notification_read(notification_id: int, user_id: int) -> Optional[Notification]:
    db = get_firestore_db()
    doc_ref = db.collection("notifications").document(str(notification_id))
    doc = doc_ref.get()
    if not doc.exists:
        return None
    data = doc.to_dict()
    if int(data.get("user_id")) != int(user_id):
        return None
    doc_ref.update({"is_read": True})
    data["is_read"] = True
    return Notification.from_dict(data)


def mark_all_notifications_read(user_id: int):
    db = get_firestore_db()
    docs = (
        db.collection("notifications")
        .where("user_id", "==", int(user_id))
        .where("is_read", "==", False)
        .stream()
    )
    batch = db.batch()
    count = 0
    for doc in docs:
        batch.update(doc.reference, {"is_read": True})
        count += 1
        if count >= 400:
            batch.commit()
            batch = db.batch()
            count = 0
    if count > 0:
        batch.commit()


def save_pending_registration(data: dict) -> dict:
    db = get_firestore_db()
    email = str(data["email"]).strip().lower()
    clean_data = dict(data)
    clean_data["email"] = email
    clean_data.pop("otp_code", None)  # Plaintext OTP is NEVER stored in database
    doc_ref = db.collection("pending_registrations").document(email)
    doc_ref.set(clean_data)
    return clean_data


def get_pending_registration(email: str) -> Optional[dict]:
    if not email:
        return None
    db = get_firestore_db()
    email = str(email).strip().lower()
    doc = db.collection("pending_registrations").document(email).get()
    if doc.exists:
        return doc.to_dict()
    return None


def delete_pending_registration(email: str):
    if not email:
        return
    db = get_firestore_db()
    email = str(email).strip().lower()
    db.collection("pending_registrations").document(email).delete()


def create_email_verification(user_id: int, otp_code: str, expires_at: datetime) -> EmailVerification:
    """Create a new email verification record with bcrypt-hashed OTP, invalidating previous unused OTPs."""
    db = get_firestore_db()
    # 1. Invalidate any previous unused email verifications for this user
    try:
        prev_docs = (
            db.collection("email_verifications")
            .where("user_id", "==", int(user_id))
            .where("is_used", "==", False)
            .stream()
        )
        batch = db.batch()
        count = 0
        for doc in prev_docs:
            batch.update(doc.reference, {"is_used": True})
            count += 1
        if count > 0:
            batch.commit()
    except Exception as e:
        logger.warning("Could not invalidate previous email verifications for user %s: %s", user_id, e)

    ev_id = get_next_id("email_verifications")
    hashed_val = hash_otp(otp_code)
    max_att = getattr(settings, "OTP_MAX_ATTEMPTS", 5) or 5

    ev = EmailVerification(
        id=ev_id,
        user_id=int(user_id),
        otp_code="",  # Plaintext OTP is NEVER stored
        hashed_otp=hashed_val,
        attempts=0,
        max_attempts=max_att,
        expires_at=expires_at,
        is_used=False,
        created_at=datetime.now(timezone.utc),
    )
    db.collection("email_verifications").document(str(ev_id)).set(ev.to_dict())
    return ev


def get_latest_email_verification(user_id: int, otp_code: str = "") -> Optional[EmailVerification]:
    """Retrieve the latest unused email verification record for a user."""
    db = get_firestore_db()
    docs = (
        db.collection("email_verifications")
        .where("user_id", "==", int(user_id))
        .where("is_used", "==", False)
        .stream()
    )
    verifications = [EmailVerification.from_dict(d.to_dict()) for d in docs]
    if not verifications:
        return None
    verifications.sort(key=lambda v: v.created_at, reverse=True)
    return verifications[0]


def verify_email_verification_otp(user_id: int, plain_otp: str) -> Tuple[bool, str, Optional[EmailVerification]]:
    """Verify submitted OTP against stored bcrypt hash, tracking attempt limits and expiration."""
    db = get_firestore_db()
    verification = get_latest_email_verification(user_id)
    if not verification:
        return False, "This verification code has expired. Please request a new OTP.", None

    rec_id = verification.id
    # Check expiration
    exp = verification.expires_at
    if isinstance(exp, datetime):
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp < datetime.now(timezone.utc):
            mark_email_verification_used(rec_id)
            return False, "This verification code has expired. Please request a new OTP.", None

    # Track attempts
    attempts = verification.attempts + 1
    max_att = verification.max_attempts or 5
    db.collection("email_verifications").document(str(rec_id)).update({"attempts": attempts})

    if attempts > max_att:
        mark_email_verification_used(rec_id)
        return False, "Maximum verification attempts exceeded. Please request a new OTP.", None

    # Verify bcrypt hash
    stored_hash = verification.hashed_otp or ""
    if not verify_otp_hash(plain_otp, stored_hash):
        return False, "Invalid verification code. Please try again.", None

    # Mark used on success
    mark_email_verification_used(rec_id)
    return True, "Email verification successful.", verification


def mark_email_verification_used(verification_id: int):
    db = get_firestore_db()
    db.collection("email_verifications").document(str(verification_id)).update({"is_used": True})


def create_password_reset(user_id: int, otp_code: str, expires_at: datetime) -> PasswordReset:
    """Create a new password reset request, invalidating any existing active OTPs for this user."""
    db = get_firestore_db()
    # 1. Invalidate older OTPs when a new OTP is issued
    try:
        existing_resets = (
            db.collection("password_resets")
            .where("user_id", "==", int(user_id))
            .where("is_used", "==", False)
            .stream()
        )
        batch = db.batch()
        count = 0
        for doc in existing_resets:
            batch.update(doc.reference, {"is_used": True})
            count += 1
        if count > 0:
            batch.commit()
    except Exception as e:
        logger.warning("Could not invalidate previous password resets for user %s: %s", user_id, e)

    pr_id = get_next_id("password_resets")
    hashed_val = hash_otp(otp_code)
    max_att = getattr(settings, "OTP_MAX_ATTEMPTS", 5) or 5

    pr = PasswordReset(
        id=pr_id,
        user_id=int(user_id),
        otp_code="",  # Never store raw plaintext OTP in database
        hashed_otp=hashed_val,
        attempts=0,
        max_attempts=max_att,
        expires_at=expires_at,
        is_used=False,
        created_at=datetime.now(timezone.utc),
    )
    db.collection("password_resets").document(str(pr_id)).set(pr.to_dict())
    return pr


def get_latest_password_reset_for_user(user_id: int) -> Optional[PasswordReset]:
    """Retrieve the latest unused password reset document for a user."""
    db = get_firestore_db()
    docs = (
        db.collection("password_resets")
        .where("user_id", "==", int(user_id))
        .where("is_used", "==", False)
        .stream()
    )
    resets = [PasswordReset.from_dict(d.to_dict()) for d in docs]
    if not resets:
        return None
    resets.sort(key=lambda r: r.created_at, reverse=True)
    return resets[0]


def get_recent_password_reset_request(user_id: int) -> Optional[PasswordReset]:
    """Retrieve the most recent password reset request (used or unused) for cooldown enforcement."""
    db = get_firestore_db()
    docs = (
        db.collection("password_resets")
        .where("user_id", "==", int(user_id))
        .stream()
    )
    resets = [PasswordReset.from_dict(d.to_dict()) for d in docs]
    if not resets:
        return None
    resets.sort(key=lambda r: r.created_at, reverse=True)
    return resets[0]


def update_password_reset(reset_id: int, updates: dict):
    """Update fields such as attempt count on a password reset document."""
    db = get_firestore_db()
    db.collection("password_resets").document(str(reset_id)).update(updates)


def mark_password_reset_used(reset_id: int):
    """Mark a password reset OTP as used and invalidated."""
    db = get_firestore_db()
    db.collection("password_resets").document(str(reset_id)).update({"is_used": True})


def invalidate_all_password_resets(user_id: int):
    """Invalidate all password reset OTPs for a user after successful password reset."""
    db = get_firestore_db()
    try:
        active_resets = (
            db.collection("password_resets")
            .where("user_id", "==", int(user_id))
            .where("is_used", "==", False)
            .stream()
        )
        batch = db.batch()
        count = 0
        for doc in active_resets:
            batch.update(doc.reference, {"is_used": True})
            count += 1
        if count > 0:
            batch.commit()
    except Exception as e:
        logger.warning("Could not invalidate password resets for user %s: %s", user_id, e)


def get_latest_password_reset(user_id: int, otp_code: str = "") -> Optional[PasswordReset]:
    """Backward-compatible lookup for password reset verification."""
    latest = get_latest_password_reset_for_user(user_id)
    return latest


# ============================================================
# EMAIL LOGIN OTP VERIFICATION
# ============================================================

def create_login_otp(email: str, otp_code: str, expires_at: datetime) -> Tuple[bool, str, Optional[dict]]:
    """Create a new login OTP with bcrypt hash, invalidating any previous active OTPs for this email."""
    db = get_firestore_db()
    clean_email = str(email).strip().lower()

    # 1. Check resend cooldown
    recent_docs = (
        db.collection("login_otps")
        .where("email", "==", clean_email)
        .where("is_used", "==", False)
        .stream()
    )
    active_records = [d.to_dict() for d in recent_docs]
    if active_records:
        active_records.sort(key=lambda v: v.get("created_at") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        latest = active_records[0]
        created = latest.get("created_at")
        if isinstance(created, datetime):
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            elapsed = (datetime.now(timezone.utc) - created).total_seconds()
            cooldown = getattr(settings, "OTP_RESEND_COOLDOWN_SECONDS", 60) or 60
            if elapsed < cooldown:
                return False, f"Please wait before requesting another OTP.", None

    # 2. Invalidate previous unused login OTPs for this email
    try:
        prev_docs = (
            db.collection("login_otps")
            .where("email", "==", clean_email)
            .where("is_used", "==", False)
            .stream()
        )
        batch = db.batch()
        count = 0
        for doc in prev_docs:
            batch.update(doc.reference, {"is_used": True})
            count += 1
        if count > 0:
            batch.commit()
    except Exception as e:
        logger.warning("Could not invalidate previous login OTPs for %s: %s", clean_email, e)

    lo_id = get_next_id("login_otps")
    hashed_val = hash_otp(otp_code)
    max_att = getattr(settings, "OTP_MAX_ATTEMPTS", 5) or 5

    data = {
        "id": lo_id,
        "email": clean_email,
        "hashed_otp": hashed_val,  # Bcrypt hash only
        "expires_at": expires_at,
        "is_used": False,
        "attempts": 0,
        "max_attempts": max_att,
        "created_at": datetime.now(timezone.utc),
    }
    db.collection("login_otps").document(str(lo_id)).set(data)
    return True, "Login OTP created.", data


def verify_login_otp_code(email: str, otp_code: str) -> Tuple[bool, str, Optional[dict]]:
    """Verify submitted login OTP against stored bcrypt hash, enforcing attempts and expiration."""
    db = get_firestore_db()
    clean_email = str(email).strip().lower()

    docs = (
        db.collection("login_otps")
        .where("email", "==", clean_email)
        .where("is_used", "==", False)
        .stream()
    )
    items = [d.to_dict() for d in docs]
    if not items:
        return False, "This email verification code has expired. Please request a new OTP.", None

    items.sort(key=lambda v: v.get("created_at") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    record = items[0]
    rec_id = record["id"]

    # Check expiration
    exp = record.get("expires_at")
    if isinstance(exp, datetime):
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp < datetime.now(timezone.utc):
            db.collection("login_otps").document(str(rec_id)).update({"is_used": True})
            return False, "This email verification code has expired. Please request a new OTP.", None

    # Check and increment attempt limit
    attempts = record.get("attempts", 0) + 1
    max_att = record.get("max_attempts") or getattr(settings, "OTP_MAX_ATTEMPTS", 5) or 5
    db.collection("login_otps").document(str(rec_id)).update({"attempts": attempts})

    if attempts > max_att:
        db.collection("login_otps").document(str(rec_id)).update({"is_used": True})
        return False, "Too many verification attempts. Please request a new OTP.", None

    # Verify bcrypt hash (with fallback to plaintext comparison for legacy records)
    is_valid = False
    stored_hash = record.get("hashed_otp")
    if stored_hash:
        is_valid = verify_otp_hash(otp_code, stored_hash)
    elif record.get("otp_code"):
        is_valid = (str(record.get("otp_code")).strip() == str(otp_code).strip())

    if not is_valid:
        return False, "Invalid email verification code. Please try again.", None

    # Success: mark used
    db.collection("login_otps").document(str(rec_id)).update({"is_used": True})
    return True, "Email login verified.", record


def get_latest_login_otp(email: str, otp_code: str = "") -> Optional[dict]:
    """Retrieve the latest unused login OTP record for an email."""
    db = get_firestore_db()
    docs = (
        db.collection("login_otps")
        .where("email", "==", str(email).strip().lower())
        .where("is_used", "==", False)
        .stream()
    )
    items = [d.to_dict() for d in docs]
    if not items:
        return None
    items.sort(key=lambda v: v.get("created_at") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return items[0]


def mark_login_otp_used(otp_id: int):
    db = get_firestore_db()
    db.collection("login_otps").document(str(otp_id)).update({"is_used": True})


def sanitize_all_otp_records() -> dict:
    """
    Security migration utility: Safely cleanses any legacy plaintext OTP fields from
    Firestore collections (`email_verifications`, `login_otps`, `password_resets`, `pending_registrations`).
    Converts any unhashed records to bcrypt or safely invalidates them.
    """
    db = get_firestore_db()
    stats = {"email_verifications_cleaned": 0, "login_otps_cleaned": 0, "password_resets_cleaned": 0, "pending_cleaned": 0}

    # 1. Clean email_verifications
    try:
        docs = db.collection("email_verifications").stream()
        for doc in docs:
            data = doc.to_dict()
            if "otp_code" in data and data["otp_code"]:
                raw = str(data["otp_code"]).strip()
                updates = {"otp_code": ""}
                if not data.get("hashed_otp"):
                    updates["hashed_otp"] = hash_otp(raw)
                doc.reference.update(updates)
                stats["email_verifications_cleaned"] += 1
    except Exception as e:
        logger.warning("Sanitize email_verifications: %s", e)

    # 2. Clean login_otps
    try:
        docs = db.collection("login_otps").stream()
        for doc in docs:
            data = doc.to_dict()
            if "otp_code" in data and data["otp_code"]:
                raw = str(data["otp_code"]).strip()
                updates = {"otp_code": ""}
                if not data.get("hashed_otp"):
                    updates["hashed_otp"] = hash_otp(raw)
                doc.reference.update(updates)
                stats["login_otps_cleaned"] += 1
    except Exception as e:
        logger.warning("Sanitize login_otps: %s", e)

    # 3. Clean password_resets
    try:
        docs = db.collection("password_resets").stream()
        for doc in docs:
            data = doc.to_dict()
            if "otp_code" in data and data["otp_code"]:
                raw = str(data["otp_code"]).strip()
                updates = {"otp_code": ""}
                if not data.get("hashed_otp"):
                    updates["hashed_otp"] = hash_otp(raw)
                doc.reference.update(updates)
                stats["password_resets_cleaned"] += 1
    except Exception as e:
        logger.warning("Sanitize password_resets: %s", e)

    # 4. Clean pending_registrations
    try:
        docs = db.collection("pending_registrations").stream()
        for doc in docs:
            data = doc.to_dict()
            if "otp_code" in data and data["otp_code"]:
                raw = str(data["otp_code"]).strip()
                updates = {"otp_code": ""}
                if not data.get("hashed_otp"):
                    updates["hashed_otp"] = hash_otp(raw)
                doc.reference.update(updates)
                stats["pending_cleaned"] += 1
    except Exception as e:
        logger.warning("Sanitize pending_registrations: %s", e)

    logger.info("[SECURITY] OTP sanitization completed: %s", stats)
    return stats


# ============================================================
# TEAMS
# ============================================================

def search_student_for_team(reg_no: str, event_id: int) -> Tuple[bool, str, Optional[dict]]:
    """
    Searches student in DB by registration number and verifies they are not
    already participating in the SAME event (individually or in another team).
    """
    if not reg_no or not reg_no.strip():
        return False, "Please enter a registration number.", None

    clean_reg_no = reg_no.strip()
    student = get_user_by_reg_no(clean_reg_no)
    if not student or not student.is_active:
        return False, f"Student with registration number {clean_reg_no} is not available.", None

    if student.role != RoleEnum.student and (hasattr(student.role, "value") and student.role.value != "student"):
        return False, f"Student with registration number {clean_reg_no} is not a student account.", None

    db = get_firestore_db()

    # 1. Check if student already registered for this event
    regs = (
        db.collection("registrations")
        .where("event_id", "==", int(event_id))
        .where("student_id", "==", int(student.id))
        .stream()
    )
    for r_doc in regs:
        r_data = r_doc.to_dict()
        if r_data.get("status") != "cancelled" and r_data.get("status") != RegistrationStatus.cancelled.value:
            if r_data.get("team_name"):
                return False, f"Student with registration number {clean_reg_no} is already registered with team \"{r_data.get('team_name')}\" for this event.", None
            return False, f"Student with registration number {clean_reg_no} is already individually registered for this event.", None

    # 2. Check if student is already in a team for this event in teams collection
    teams = (
        db.collection("teams")
        .where("event_id", "==", int(event_id))
        .stream()
    )
    for t_doc in teams:
        t_data = t_doc.to_dict()
        if t_data.get("status") == "cancelled":
            continue
        # Check leader
        if int(t_data.get("leader_id", 0)) == int(student.id):
            return False, f"Student with registration number {clean_reg_no} is already registered with team \"{t_data.get('name')}\" for this event.", None
        # Check members
        for m in t_data.get("members", []):
            if int(m.get("student_id", 0)) == int(student.id) or str(m.get("registration_number", "")).strip().lower() == clean_reg_no.lower():
                return False, f"Student with registration number {clean_reg_no} is already registered with team \"{t_data.get('name')}\" for this event.", None

    return True, "Student found", {
        "id": student.id,
        "name": student.name,
        "registration_number": student.registration_number or clean_reg_no,
        "department": student.department or "N/A",
        "email": student.email,
    }


def create_team_registration(
    event_id: int,
    team_name: str,
    leader_user: User,
    member_reg_nos: List[str],
) -> Tuple[bool, str, Optional[Team]]:
    db = get_firestore_db()
    clean_team_name = team_name.strip()
    if not clean_team_name:
        return False, "Team name is required.", None

    event = get_event_by_id(event_id)
    if not event:
        return False, "Event not found.", None

    if event.registration_type == "individual":
        return False, "This event only allows individual registration.", None

    max_size = event.max_team_size or 4
    total_members_count = 1 + len(member_reg_nos)
    if total_members_count > max_size:
        return False, f"Team is full. Maximum team size is {max_size}.", None

    # Check team name uniqueness within this event
    existing_teams = (
        db.collection("teams")
        .where("event_id", "==", int(event_id))
        .stream()
    )
    for t_doc in existing_teams:
        t_data = t_doc.to_dict()
        if t_data.get("status") != "cancelled" and str(t_data.get("name", "")).strip().lower() == clean_team_name.lower():
            return False, "A team with this name already exists for this event.", None

    # Verify leader eligibility for this event
    leader_ok, leader_msg, _ = search_student_for_team(leader_user.registration_number or "", event_id)
    if not leader_ok:
        return False, f"Team Leader error: {leader_msg}", None

    # Verify all members eligibility
    resolved_members: List[TeamMember] = []
    resolved_members.append(
        TeamMember(
            student_id=leader_user.id,
            registration_number=leader_user.registration_number or "",
            name=leader_user.name,
            role="leader",
            department=leader_user.department,
            email=leader_user.email,
        )
    )

    seen_reg_nos = { (leader_user.registration_number or "").lower() }

    for reg_no in member_reg_nos:
        clean_reg = reg_no.strip()
        if not clean_reg:
            continue
        if clean_reg.lower() in seen_reg_nos:
            return False, f"Duplicate member {clean_reg} specified in team.", None
        seen_reg_nos.add(clean_reg.lower())

        ok, msg, m_info = search_student_for_team(clean_reg, event_id)
        if not ok:
            return False, msg, None

        resolved_members.append(
            TeamMember(
                student_id=m_info["id"],
                registration_number=m_info["registration_number"],
                name=m_info["name"],
                role="member",
                department=m_info["department"],
                email=m_info["email"],
            )
        )

    needed_seats = len(resolved_members)
    team_id = get_next_id("teams")
    reg_ids = [get_next_id("registrations") for _ in resolved_members]
    now_utc = datetime.now(timezone.utc)

    from app.utils.qr_utils import generate_ticket_code, generate_qr_code
    import hashlib

    team = Team(
        id=team_id,
        event_id=event_id,
        name=clean_team_name,
        leader_id=leader_user.id,
        leader_name=leader_user.name,
        leader_reg_no=leader_user.registration_number or "",
        members=resolved_members,
        status=TeamStatus.registered,
        created_at=now_utc,
        updated_at=now_utc,
        event_title=event.title,
    )

    member_regs: List[Tuple[int, TeamMember, Registration]] = []
    for idx, m in enumerate(resolved_members):
        reg_id = reg_ids[idx]
        ticket_code = generate_ticket_code()
        qr_payload = f"TICKET:{ticket_code}|EVENT:{event_id}|STUDENT:{m.student_id}|TEAM:{team_id}"
        qr_path = generate_qr_code(qr_payload)
        reg = Registration(
            id=reg_id,
            event_id=event_id,
            student_id=m.student_id,
            ticket_code=ticket_code,
            status=RegistrationStatus.registered,
            qr_code_path=qr_path,
            registered_at=now_utc,
            team_id=team_id,
            team_name=clean_team_name,
            team_role=m.role,
        )
        member_regs.append((reg_id, m, reg))

    event_ref = db.collection("events").document(str(event_id))
    team_ref = db.collection("teams").document(str(team_id))
    name_hash = hashlib.sha256(f"{event_id}:{clean_team_name.lower()}".encode("utf-8")).hexdigest()[:32]
    team_name_lock_ref = db.collection("team_name_locks").document(name_hash)
    member_lock_refs = [
        (m.student_id, db.collection("registration_locks").document(f"{event_id}_{m.student_id}"))
        for m in resolved_members
    ]

    @transactional
    def _team_register_txn(txn: Transaction) -> Tuple[bool, str]:
        event_snap = event_ref.get(transaction=txn)
        if not event_snap.exists:
            return False, "Event not found."
        name_lock_snap = team_name_lock_ref.get(transaction=txn)
        if name_lock_snap.exists and (name_lock_snap.to_dict() or {}).get("active"):
            return False, "A team with this name already exists for this event."

        lock_snaps = [(sid, lref, lref.get(transaction=txn)) for sid, lref in member_lock_refs]
        for sid, _lref, lsnap in lock_snaps:
            if lsnap.exists and (lsnap.to_dict() or {}).get("active"):
                return False, f"Student ID {sid} is already actively registered for this event."

        ev_data = event_snap.to_dict() or {}
        total_cap = int(ev_data.get("total_seats", 0))
        raw_avail = ev_data.get("available_seats")
        avail = min(total_cap, int(raw_avail)) if raw_avail is not None else total_cap
        if avail < needed_seats:
            return False, f"This event has reached its maximum capacity (needed {needed_seats}, available {avail})."

        txn.set(team_name_lock_ref, {"active": True, "team_id": team_id, "event_id": event_id, "updated_at": now_utc})
        txn.set(team_ref, team.to_dict())
        for reg_id, m, reg in member_regs:
            lref = db.collection("registration_locks").document(f"{event_id}_{m.student_id}")
            txn.set(lref, {
                "active": True,
                "registration_id": reg_id,
                "event_id": event_id,
                "student_id": m.student_id,
                "team_id": team_id,
                "updated_at": now_utc,
            })
            txn.set(db.collection("registrations").document(str(reg_id)), reg.to_dict())
        txn.update(event_ref, {"available_seats": avail - needed_seats, "updated_at": now_utc})
        return True, "Team registered successfully"

    txn = db.transaction()
    if not isinstance(txn, Transaction):
        return False, "Transaction required for team registration", None

    ok, msg = _team_register_txn(txn)
    if not ok:
        return False, msg, None

    for _, m, _ in member_regs:
        create_notification(
            user_id=m.student_id,
            title="Team Registration",
            message=f"You are registered as a team member of '{clean_team_name}' for '{event.title}'.",
            type=NotificationType.registration_approved,
        )
        invalidate_registration_caches(event_id, m.student_id)

    return True, "Team registered successfully", team


def get_event_teams(event_id: int) -> List[Team]:
    db = get_firestore_db()
    docs = (
        db.collection("teams")
        .where("event_id", "==", int(event_id))
        .stream()
    )
    teams = [Team.from_dict(d.to_dict()) for d in docs]
    teams.sort(key=lambda t: t.created_at, reverse=True)
    return teams


def get_my_teams(student_id: int) -> List[Team]:
    db = get_firestore_db()
    docs = db.collection("teams").limit(500).stream()
    my_teams = []
    for d in docs:
        t_data = d.to_dict()
        if int(t_data.get("leader_id", 0)) == int(student_id):
            my_teams.append(Team.from_dict(t_data))
            continue
        for m in t_data.get("members", []):
            if int(m.get("student_id", 0)) == int(student_id):
                my_teams.append(Team.from_dict(t_data))
                break
    my_teams.sort(key=lambda t: t.created_at, reverse=True)
    return my_teams


def get_team_by_id(team_id: int) -> Optional[Team]:
    if team_id is None:
        return None
    db = get_firestore_db()
    doc = db.collection("teams").document(str(team_id)).get()
    if not doc.exists:
        return None
    return Team.from_dict(doc.to_dict())


# ============================================================
# AUDIT LOGS
# ============================================================

# Audit logs helper is defined above (unified create_audit_log).


# ============================================================
# ANALYTICS
# ============================================================

def get_student_analytics(student_id: int, registration_number: Optional[str]) -> dict:
    cache_key = f"student_analytics:{student_id}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    registrations = get_my_registrations(student_id)
    active_regs = [
        r for r in registrations
        if (r.status.value if hasattr(r.status, "value") else str(r.status)) != "cancelled"
    ]

    today = date.today()
    completed = 0
    upcoming = 0
    attended = 0
    category_breakdown = defaultdict(int)
    monthly = defaultdict(int)
    timeline = []

    for reg in active_regs:
        event = reg.event
        if not event:
            continue
        status_val = reg.status.value if hasattr(reg.status, "value") else str(reg.status)
        is_past = event.event_date < today
        if is_past:
            completed += 1
            if status_val in ("attended", "completed", "approved"):
                attended += 1
        else:
            upcoming += 1
            if status_val in ("attended", "completed"):
                attended += 1

        category_breakdown[event.category] += 1
        month_key = reg.registered_at.strftime("%Y-%m") if reg.registered_at else "unknown"
        monthly[month_key] += 1

        timeline.append({
            "id": reg.id,
            "title": event.title,
            "category": event.category,
            "date": str(event.event_date),
            "status": status_val,
            "team_name": reg.team_name,
        })

    my_teams = get_my_teams(student_id)
    certs = get_certificates_by_registration_number(registration_number) if registration_number else []
    total_certificates = len(certs)
    monthly_list = [{"month": k, "count": v} for k, v in sorted(monthly.items())]

    # Calculate Attendance Rate
    total_past_registered = max(1, completed)
    attendance_rate = round((attended / total_past_registered) * 100, 1) if completed > 0 else (100.0 if active_regs else 0.0)

    # Dynamic achievements earned
    achievements = []
    if len(active_regs) >= 1:
        achievements.append({
            "key": "first_event",
            "title": "Pioneer",
            "desc": "Registered for your first campus event",
            "icon": "FiCompass",
            "unlocked": True,
        })
    if len(active_regs) >= 5:
        achievements.append({
            "key": "five_events",
            "title": "Campus Enthusiast",
            "desc": "Participated in 5 or more events",
            "icon": "FiStar",
            "unlocked": True,
        })
    if total_certificates >= 1:
        achievements.append({
            "key": "first_cert",
            "title": "Certified Achiever",
            "desc": "Earned your first official certificate",
            "icon": "FiAward",
            "unlocked": True,
        })
    if len(my_teams) >= 1:
        achievements.append({
            "key": "team_player",
            "title": "Team Player",
            "desc": "Collaborated with peers in a team event",
            "icon": "FiUsers",
            "unlocked": True,
        })
    if attendance_rate >= 80.0 and completed >= 2:
        achievements.append({
            "key": "perfect_att",
            "title": "Committed Attendee",
            "desc": "Maintained over 80% event attendance rate",
            "icon": "FiCheckCircle",
            "unlocked": True,
        })

    # Recommendations based on categories
    all_events = get_all_events()
    registered_event_ids = {r.event_id for r in active_regs}
    top_categories = set(sorted(category_breakdown.keys(), key=lambda c: category_breakdown[c], reverse=True)[:2])

    recs = []
    for ev in all_events:
        if ev.id not in registered_event_ids and ev.available_seats > 0 and ev.event_date >= today:
            score = 2 if ev.category in top_categories else 1
            recs.append({
                "id": ev.id,
                "title": ev.title,
                "category": ev.category,
                "event_date": str(ev.event_date),
                "venue": ev.venue,
                "available_seats": ev.available_seats,
                "total_seats": ev.total_seats,
                "registration_type": ev.registration_type,
                "score": score,
            })
    recs.sort(key=lambda x: x["score"], reverse=True)

    res = {
        "total_registrations": len(active_regs),
        "completed_events": completed,
        "upcoming_events": upcoming,
        "attended_events": attended,
        "total_certificates": total_certificates,
        "teams_joined": len(my_teams),
        "attendance_rate": attendance_rate,
        "monthly_registrations": monthly_list,
        "category_breakdown": dict(category_breakdown),
        "timeline": timeline[:8],
        "achievements": achievements,
        "recommendations": recs[:4],
    }
    cache.set(cache_key, res, ttl_seconds=15.0)
    return res


def get_faculty_analytics(faculty_id: int) -> dict:
    cache_key = f"faculty_analytics:{faculty_id}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    events = get_events_by_organizer(faculty_id)
    event_ids = {e.id: e for e in events}
    db = get_firestore_db()

    total_registrations = 0
    total_attended = 0
    monthly = defaultdict(int)
    top_events = []
    event_performance = []
    dept_participation = defaultdict(int)

    student_cache = {}
    # Collect registrations across faculty events
    for e in events:
        docs = db.collection("registrations").where("event_id", "==", int(e.id)).stream()
        reg_list = [d.to_dict() for d in docs]
        active_regs = [r for r in reg_list if r.get("status") != "cancelled"]
        reg_count = len(active_regs)
        attended_count = sum(1 for r in active_regs if r.get("status") in ("attended", "completed", "approved"))

        total_registrations += reg_count
        total_attended += attended_count

        att_pct = round((attended_count / max(1, reg_count)) * 100, 1) if reg_count > 0 else 0.0
        cap_pct = round((reg_count / max(1, e.total_seats)) * 100, 1)
        perf_score = round((att_pct * 0.6) + (cap_pct * 0.4), 1)

        event_performance.append({
            "event_id": e.id,
            "title": e.title,
            "category": e.category,
            "event_date": str(e.event_date),
            "total_seats": e.total_seats,
            "registrations": reg_count,
            "attended": attended_count,
            "attendance_pct": att_pct,
            "score": perf_score,
        })

        top_events.append({
            "event_id": e.id,
            "title": e.title,
            "registrations": reg_count,
            "category": e.category,
        })

        month_key = e.created_at.strftime("%Y-%m") if e.created_at else "unknown"
        monthly[month_key] += 1

        # Look up student departments for dynamic department participation
        for r in active_regs:
            sid = r.get("student_id")
            if sid not in student_cache:
                student_cache[sid] = get_user_by_id(sid)
            st = student_cache[sid]
            dept_name = (st.department.strip().upper() if st and st.department else "GENERAL")
            dept_participation[dept_name] += 1

    top_events.sort(key=lambda x: x["registrations"], reverse=True)
    event_performance.sort(key=lambda x: x["score"], reverse=True)

    total_certificates_issued = len(get_certificates_by_faculty(faculty_id))
    monthly_list = [{"month": k, "count": v} for k, v in sorted(monthly.items())]
    avg_att_rate = round((total_attended / max(1, total_registrations)) * 100, 1) if total_registrations > 0 else 0.0

    # Attendance Funnel (strictly derived from real counts)
    attendance_funnel = {
        "views": total_registrations,
        "registrations": total_registrations,
        "confirmed": total_registrations,
        "checked_in": total_attended,
        "completed": total_attended,
    }

    # Feedback sentiment computed from real feedback records for organizer's events
    all_ratings = []
    pos_count = 0
    neu_count = 0
    neg_count = 0
    for e in events:
        try:
            fb_docs = db.collection("feedbacks").where("event_id", "==", int(e.id)).stream()
            for fb_d in fb_docs:
                rating_val = int((fb_d.to_dict() or {}).get("rating") or 0)
                if rating_val > 0:
                    all_ratings.append(rating_val)
                    if rating_val >= 4:
                        pos_count += 1
                    elif rating_val == 3:
                        neu_count += 1
                    else:
                        neg_count += 1
        except Exception:
            pass
    total_reviews = len(all_ratings)
    avg_rating = round(sum(all_ratings) / total_reviews, 2) if total_reviews > 0 else 0.0
    feedback_insights = {
        "average_rating": avg_rating,
        "total_reviews": total_reviews,
        "positive": round((pos_count / total_reviews) * 100) if total_reviews > 0 else 0,
        "neutral": round((neu_count / total_reviews) * 100) if total_reviews > 0 else 0,
        "negative": round((neg_count / total_reviews) * 100) if total_reviews > 0 else 0,
    }

    # Faculty Activity logs scoped to organizer
    faculty_activity = []
    try:
        hist_docs = db.collection("event_edit_history").where("faculty_id", "==", int(faculty_id)).limit(10).stream()
        for h in hist_docs:
            h_data = h.to_dict()
            faculty_activity.append({
                "id": h_data.get("id"),
                "event_id": h_data.get("event_id"),
                "faculty_name": h_data.get("faculty_name", "Faculty Organizer"),
                "action": h_data.get("action", "Updated Event"),
                "date": str(h_data.get("created_at") or datetime.now(timezone.utc)),
            })
    except Exception:
        pass

    res = {
        "total_events_created": len(events),
        "total_registrations_received": total_registrations,
        "total_attendance": total_attended,
        "total_certificates_issued": total_certificates_issued,
        "average_attendance_rate": avg_att_rate,
        "average_rating": avg_rating,
        "monthly_event_creation": monthly_list,
        "top_events_by_registration": top_events[:5],
        "event_performance": event_performance[:8],
        "department_participation": dict(dept_participation),
        "attendance_funnel": attendance_funnel,
        "feedback_insights": feedback_insights,
        "faculty_activity": faculty_activity[:6],
    }
    cache.set(cache_key, res, ttl_seconds=15.0)
    return res


# ============================================================
# EVENT FEEDBACK
# ============================================================

def create_feedback(
    event_id: int,
    student_id: int,
    student_name: str,
    student_reg_no: Optional[str],
    rating: int,
    comment: str,
) -> Tuple[bool, str, Optional[Feedback]]:
    db = get_firestore_db()
    event = get_event_by_id(event_id)
    if not event:
        return False, "Event not found", None

    # Check student is registered for this event
    reg_docs = (
        db.collection("registrations")
        .where("event_id", "==", int(event_id))
        .where("student_id", "==", int(student_id))
        .stream()
    )
    my_regs = [d.to_dict() for d in reg_docs if d.to_dict().get("status") != "cancelled"]
    if not my_regs:
        return False, "You must be registered for this event to submit feedback.", None

    # Check for duplicate feedback
    existing_docs = (
        db.collection("feedbacks")
        .where("event_id", "==", int(event_id))
        .where("student_id", "==", int(student_id))
        .stream()
    )
    if any(True for _ in existing_docs):
        return False, "You have already submitted feedback for this event.", None

    fb_id = get_next_id("feedbacks")
    fb = Feedback(
        id=fb_id,
        event_id=event_id,
        student_id=student_id,
        student_name=student_name,
        student_reg_no=student_reg_no,
        rating=max(1, min(5, int(rating))),
        comment=comment or "",
        created_at=datetime.now(timezone.utc),
    )
    db.collection("feedbacks").document(str(fb_id)).set(fb.to_dict())
    invalidate_event_caches(event_id)
    return True, "Feedback submitted successfully", fb


def update_feedback(
    feedback_id: int,
    student_id: int,
    rating: int,
    comment: str,
) -> Tuple[bool, str, Optional[Feedback]]:
    db = get_firestore_db()
    doc_ref = db.collection("feedbacks").document(str(feedback_id))
    snap = doc_ref.get()
    if not snap.exists:
        return False, "Review not found.", None
    data = snap.to_dict() or {}
    if int(data.get("student_id") or 0) != int(student_id):
        return False, "FORBIDDEN", None

    clean_rating = max(1, min(5, int(rating)))
    clean_comment = (comment or "").strip()
    doc_ref.update({"rating": clean_rating, "comment": clean_comment})
    data["rating"] = clean_rating
    data["comment"] = clean_comment
    ev_id = data.get("event_id")
    if ev_id is not None:
        invalidate_event_caches(int(ev_id))
    return True, "Review updated successfully", Feedback.from_dict(data)


def delete_feedback(feedback_id: int, student_id: int) -> Tuple[bool, str, Optional[int]]:
    db = get_firestore_db()
    doc_ref = db.collection("feedbacks").document(str(feedback_id))
    snap = doc_ref.get()
    if not snap.exists:
        return False, "Review not found.", None
    data = snap.to_dict() or {}
    if int(data.get("student_id") or 0) != int(student_id):
        return False, "FORBIDDEN", None

    ev_id = data.get("event_id")
    doc_ref.delete()
    if ev_id is not None:
        invalidate_event_caches(int(ev_id))
    return True, "Review deleted successfully", int(ev_id) if ev_id is not None else None


def get_event_feedbacks(event_id: int) -> List[Feedback]:
    db = get_firestore_db()
    docs = db.collection("feedbacks").where("event_id", "==", int(event_id)).stream()
    feedbacks = [fb for fb in (Feedback.from_dict(d.to_dict()) for d in docs) if fb is not None]
    feedbacks.sort(key=lambda f: _safe_dt_sort_key(f.created_at), reverse=True)
    return feedbacks


def get_event_feedback_summary(event_id: int) -> dict:
    event = get_event_by_id(event_id)
    event_title = event.title if event else "Campus Event"

    feedbacks = get_event_feedbacks(event_id)
    dist = {"5": 0, "4": 0, "3": 0, "2": 0, "1": 0}
    total_rating = 0
    for f in feedbacks:
        r_str = str(f.rating)
        if r_str in dist:
            dist[r_str] += 1
        total_rating += f.rating

    total_responses = len(feedbacks)
    avg = round(total_rating / total_responses, 1) if total_responses > 0 else 0.0

    return {
        "event_id": event_id,
        "event_title": event_title,
        "average_rating": avg,
        "total_responses": total_responses,
        "rating_distribution": dist,
        "recent_feedback": [f.to_dict() for f in feedbacks[:25]],
    }


def get_faculty_feedback_summary(
    faculty_id: int,
    include_all: bool = False,
    event_id: Optional[int] = None,
) -> dict:
    # Scope to events organized by this faculty member (unless Admin).
    events = get_all_events() if include_all else get_events_by_organizer(faculty_id)
    if event_id is not None:
        events = [ev for ev in events if int(ev.id) == int(event_id)]

    all_feedbacks = []
    per_event = []
    for ev in events:
        ev_fbs = get_event_feedbacks(ev.id)
        ev_total = len(ev_fbs)
        ev_avg = round(sum(f.rating for f in ev_fbs) / ev_total, 1) if ev_total > 0 else 0.0
        per_event.append({
            "event_id": ev.id,
            "event_title": ev.title,
            "event_date": str(ev.event_date) if ev.event_date else None,
            "category": ev.category,
            "total_responses": ev_total,
            "average_rating": ev_avg,
        })
        for fb in ev_fbs:
            item = fb.to_dict()
            item["event_title"] = ev.title
            item["event_date"] = str(ev.event_date) if ev.event_date else None
            item["event_category"] = ev.category
            all_feedbacks.append((fb.created_at, item))

    all_feedbacks.sort(key=lambda pair: _safe_dt_sort_key(pair[0]), reverse=True)
    enriched_list = [pair[1] for pair in all_feedbacks]

    dist = {"5": 0, "4": 0, "3": 0, "2": 0, "1": 0}
    total_rating = 0
    for item in enriched_list:
        r_str = str(item.get("rating", 0))
        if r_str in dist:
            dist[r_str] += 1
        total_rating += int(item.get("rating", 0))

    total_responses = len(enriched_list)
    avg = round(total_rating / total_responses, 1) if total_responses > 0 else 0.0

    return {
        "total_events": len(events),
        "average_rating": avg,
        "total_responses": total_responses,
        "rating_distribution": dist,
        "events": per_event,
        "recent_feedback": enriched_list[:50],
    }


def get_student_feedbacks(student_id: int) -> List[Feedback]:
    db = get_firestore_db()
    docs = db.collection("feedbacks").where("student_id", "==", int(student_id)).stream()
    feedbacks = [Feedback.from_dict(d.to_dict()) for d in docs]
    feedbacks.sort(key=lambda f: f.created_at, reverse=True)
    return feedbacks


# ============================================================
# VOLUNTEER & ATTENDANCE
# ============================================================

def verify_ticket_for_volunteer(
    volunteer_user: User,
    ticket_code_or_payload: str,
    event_id: Optional[int] = None,
) -> Tuple[bool, str, Optional[dict]]:
    raw_str = (ticket_code_or_payload or "").strip()
    if not raw_str:
        return False, "Invalid registration QR code.", None

    target_ticket_code = raw_str

    # Extract if scanned payload is JSON
    if raw_str.startswith("{") and raw_str.endswith("}"):
        try:
            import json
            parsed = json.loads(raw_str)
            if isinstance(parsed, dict):
                if parsed.get("ticket_code"):
                    target_ticket_code = str(parsed["ticket_code"]).strip()
                elif parsed.get("ticket"):
                    target_ticket_code = str(parsed["ticket"]).strip()
                elif parsed.get("registration_id"):
                    target_ticket_code = f"REG-{parsed['registration_id']}"
                elif parsed.get("id"):
                    target_ticket_code = f"REG-{parsed['id']}"
                if parsed.get("event_id") and not event_id:
                    try:
                        event_id = int(parsed["event_id"])
                    except Exception:
                        pass
        except Exception:
            pass

    # Extract ticket code if scanned string is a URL (e.g. /ticket/{code} or /registrations/{id}/qr)
    if "/ticket/" in raw_str:
        try:
            target_ticket_code = raw_str.split("/ticket/")[1].split("/")[0].split("?")[0].strip()
        except Exception:
            pass
    elif "/registrations/" in raw_str and "/qr" in raw_str:
        try:
            candidate = raw_str.split("/registrations/")[1].split("/")[0].split("?")[0].strip()
            if candidate.isdigit():
                target_ticket_code = f"REG-{candidate}"
        except Exception:
            pass

    if "TICKET:" in target_ticket_code:
        parts = target_ticket_code.split("|")
        for p in parts:
            if p.startswith("TICKET:"):
                target_ticket_code = p.replace("TICKET:", "").strip()
            elif p.startswith("EVENT:") and not event_id:
                try:
                    event_id = int(p.replace("EVENT:", "").strip())
                except Exception:
                    pass

    # Normalize ticket code (strip leading # and whitespace, uppercase)
    target_ticket_code = target_ticket_code.lstrip("#").strip().upper()

    db = get_firestore_db()
    # Query registration by ticket code
    matched_reg = None
    reg_docs = list(db.collection("registrations").where("ticket_code", "==", target_ticket_code).stream())
    if reg_docs:
        matched_reg = reg_docs[0].to_dict()

    if not matched_reg:
        reg_docs = list(db.collection("registrations").where("ticket_code", "==", target_ticket_code.lower()).stream())
        if reg_docs:
            matched_reg = reg_docs[0].to_dict()

    if not matched_reg:
        numeric_id = None
        if target_ticket_code.startswith("REG-"):
            try:
                numeric_id = int(target_ticket_code.replace("REG-", ""))
            except Exception:
                pass
        elif target_ticket_code.isdigit():
            numeric_id = int(target_ticket_code)

        if numeric_id is not None:
            doc = db.collection("registrations").document(str(numeric_id)).get()
            if doc.exists:
                matched_reg = doc.to_dict()

    if not matched_reg:
        return False, "Registration not found.", None

    reg_status = str(matched_reg.get("status", "")).strip().lower()
    if reg_status in ("cancelled", "rejected"):
        return False, "Registration is cancelled. Attendance cannot be recorded.", None

    if reg_status == "pending":
        return False, "Registration is pending approval. Attendance cannot be recorded until approved.", None

    reg_event_id = int(matched_reg.get("event_id"))
    event = get_event_by_id(reg_event_id)
    if not event:
        return False, "Event not found for this registration.", None

    if event_id and int(event_id) != reg_event_id:
        return False, f"This registration belongs to another event ('{event.title}').", None

    student = get_user_by_id(matched_reg.get("student_id"))
    if not student:
        return False, "Student is not registered for this event.", None

    is_already_attended = matched_reg.get("status") in ("attended", "completed") or bool(matched_reg.get("checked_in_at"))

    chk_time_str = None
    if matched_reg.get("checked_in_at"):
        chk_val = matched_reg.get("checked_in_at")
        if isinstance(chk_val, datetime):
            chk_time_str = chk_val.strftime("%d %b %Y, %I:%M %p")
        else:
            chk_time_str = str(chk_val)

    attendee_info = {
        "registration_id": int(matched_reg.get("id")),
        "student_id": student.id,
        "student_name": student.name,
        "registration_number": student.registration_number or "N/A",
        "department": student.department or "N/A",
        "event_id": event.id,
        "event_title": event.title,
        "event_date": str(event.event_date),
        "event_time": event.event_time or "N/A",
        "venue": event.venue or "Auditorium",
        "registration_type": event.registration_type or "individual",
        "ticket_code": matched_reg.get("ticket_code"),
        "status": matched_reg.get("status", "registered"),
        "team_name": matched_reg.get("team_name"),
        "already_attended": is_already_attended,
        "checked_in_at": chk_time_str,
        "checked_in_by": matched_reg.get("checked_in_by"),
    }

    if is_already_attended:
        return False, "Attendance already confirmed.", attendee_info

    return True, "Attendee verified successfully", attendee_info


def confirm_attendance_atomic(
    volunteer_user: User,
    registration_id: int,
    event_id: Optional[int] = None,
) -> Tuple[bool, str, Optional[Registration], Optional[Event], Optional[User]]:
    db = get_firestore_db()
    reg_ref = db.collection("registrations").document(str(registration_id))
    reg_doc = reg_ref.get()
    if not reg_doc.exists:
        return False, "Registration not found", None, None, None

    reg_data = reg_doc.to_dict() or {}
    cur_status = str(reg_data.get("status", "")).strip().lower()

    if cur_status in ("cancelled", "rejected"):
        return False, "Registration is cancelled. Attendance cannot be recorded.", None, None, None

    if cur_status == "pending":
        return False, "Registration is pending approval. Attendance cannot be recorded until approved.", None, None, None

    if cur_status in ("attended", "completed") or reg_data.get("checked_in_at"):
        return False, "Attendance already confirmed.", None, None, None

    if event_id and int(reg_data.get("event_id")) != int(event_id):
        return False, "This registration belongs to another event.", None, None, None

    event = get_event_by_id(reg_data.get("event_id"))
    student = get_user_by_id(reg_data.get("student_id"))
    now_utc = datetime.now(timezone.utc)
    vol_name = volunteer_user.name or f"Volunteer #{volunteer_user.id}"

    # Atomic transaction to prevent double check-in race conditions
    @transactional
    def _confirm_txn(txn: Transaction):
        snap = reg_ref.get(transaction=txn)
        if not snap.exists:
            return False, "Registration not found"
        curr = snap.to_dict() or {}
        c_st = str(curr.get("status", "")).strip().lower()
        if c_st in ("cancelled", "rejected"):
            return False, "Registration is cancelled. Attendance cannot be recorded."
        if c_st == "pending":
            return False, "Registration is pending approval."
        if c_st in ("attended", "completed") or curr.get("checked_in_at"):
            return False, "Attendance already confirmed."

        txn.update(reg_ref, {
            "status": RegistrationStatus.attended.value,
            "checked_in_at": now_utc,
            "checked_in_by": vol_name,
            "checked_in_by_id": volunteer_user.id,
        })
        return True, "Attendance confirmed"

    txn = db.transaction()
    if not isinstance(txn, Transaction):
        return False, "Transaction required for attendance confirmation", None, None, None
    ok, msg = _confirm_txn(txn)
    if not ok:
        return False, msg, None, None, None

    # Log into volunteer_scans collection for volunteer dashboard history
    scan_id = get_next_id("volunteer_scans")
    db.collection("volunteer_scans").document(str(scan_id)).set({
        "id": scan_id,
        "registration_id": registration_id,
        "student_id": student.id if student else None,
        "student_name": student.name if student else "Student",
        "student_reg_no": student.registration_number if student else "N/A",
        "event_id": event.id if event else reg_data.get("event_id"),
        "event_title": event.title if event else "Campus Event",
        "status": "Present",
        "volunteer_id": volunteer_user.id,
        "volunteer_name": vol_name,
        "scanned_at": now_utc,
    })

    updated_reg = get_registration_by_id(registration_id)
    return True, "Attendance confirmed successfully", updated_reg, event, student


def get_volunteer_dashboard_data(volunteer_user: User) -> dict:
    db = get_firestore_db()
    today_d = date.today()
    all_events = get_all_events()

    today_events = []
    assigned_events = []
    for ev in all_events:
        docs = db.collection("registrations").where("event_id", "==", int(ev.id)).stream()
        active_regs = [d.to_dict() for d in docs if d.to_dict().get("status") != "cancelled"]
        reg_count = len(active_regs)
        attended_count = sum(1 for r in active_regs if r.get("status") in ("attended", "completed") or r.get("checked_in_at"))
        ev_summary = {
            "id": ev.id,
            "title": ev.title,
            "category": ev.category,
            "event_date": str(ev.event_date),
            "event_time": ev.event_time or "N/A",
            "venue": ev.venue or "Auditorium",
            "total_seats": ev.total_seats,
            "registered": reg_count,
            "checked_in": attended_count,
            "remaining": max(0, reg_count - attended_count),
        }
        if str(ev.event_date) == str(today_d) or ev.event_date == today_d:
            today_events.append(ev_summary)
        assigned_events.append(ev_summary)

    # Scans performed by this volunteer
    scan_docs = db.collection("volunteer_scans").where("volunteer_id", "==", int(volunteer_user.id)).stream()
    scans = [d.to_dict() for d in scan_docs]
    scans.sort(key=lambda s: s.get("scanned_at") or "", reverse=True)

    today_str_prefix = today_d.isoformat()
    today_scanned_count = sum(
        1 for s in scans
        if str(s.get("scanned_at", "")).startswith(today_str_prefix)
    )

    recent_scan_list = []
    for s in scans[:15]:
        scanned_at_val = s.get("scanned_at")
        time_str = "Recently"
        if isinstance(scanned_at_val, datetime):
            time_str = scanned_at_val.strftime("%d %b %Y, %I:%M %p")
        elif isinstance(scanned_at_val, str):
            try:
                dt_obj = datetime.fromisoformat(scanned_at_val.replace("Z", "+00:00"))
                time_str = dt_obj.strftime("%d %b %Y, %I:%M %p")
            except Exception:
                time_str = scanned_at_val

        recent_scan_list.append({
            "registration_id": s.get("registration_id", 0),
            "student_name": s.get("student_name", "Student"),
            "registration_number": s.get("student_reg_no", "N/A"),
            "event_id": s.get("event_id", 0),
            "event_title": s.get("event_title", "Event"),
            "status": s.get("status", "Present"),
            "scanned_at": time_str,
            "actioned_by": s.get("volunteer_name", volunteer_user.name),
        })

    return {
        "volunteer_name": volunteer_user.name,
        "volunteer_id": volunteer_user.id,
        "assigned_events": assigned_events[:8],
        "today_events": today_events if today_events else assigned_events[:3],
        "total_scanned": len(scans),
        "today_scanned": today_scanned_count,
        "recent_scans": recent_scan_list,
    }


def get_faculty_event_attendance_stats(faculty_id: int, event_id: Optional[int] = None) -> dict:
    db = get_firestore_db()
    if event_id:
        events = [get_event_by_id(event_id)]
    else:
        events = get_events_by_organizer(faculty_id) or get_all_events()

    total_registered = 0
    total_attended = 0

    for ev in events:
        if not ev:
            continue
        docs = db.collection("registrations").where("event_id", "==", int(ev.id)).stream()
        active_regs = [d.to_dict() for d in docs if d.to_dict().get("status") != "cancelled"]
        reg_count = len(active_regs)
        att_count = sum(1 for r in active_regs if r.get("status") in ("attended", "completed") or r.get("checked_in_at"))
        total_registered += reg_count
        total_attended += att_count

    not_attended = max(0, total_registered - total_attended)
    pct = round((total_attended / max(1, total_registered)) * 100, 1) if total_registered > 0 else 0.0

    return {
        "registered": total_registered,
        "attended": total_attended,
        "not_attended": not_attended,
        "attendance_percentage": pct,
    }


# ============================================================
# FACULTY DIRECTORY & WORK ASSIGNMENTS (ADMIN / PRINCIPAL)
# ============================================================

def get_all_faculty_members() -> List[User]:
    """Retrieve all verified, active faculty members."""
    db = get_firestore_db()
    docs = db.collection("users").where("role", "==", RoleEnum.faculty.value).stream()
    faculties = []
    for d in docs:
        data = d.to_dict() or {}
        if not data.get("is_active", True):
            continue
        if "id" not in data or data["id"] is None:
            try:
                data["id"] = int(d.id)
            except Exception:
                data["id"] = d.id
        faculties.append(User.from_dict(data))
    faculties.sort(key=lambda u: (u.name or "").lower())
    return faculties


def get_all_faculty_with_stats() -> List[dict]:
    """
    Returns list of all faculty members enriched with their active task counts,
    events created count, and contact details for real-time admin view.
    """
    cached = cache.get("faculty_stats")
    if cached is not None:
        return cached

    db = get_firestore_db()
    faculties = get_all_faculty_members()

    # Load all assignments
    assignment_docs = list(db.collection("assignments").stream())
    assignments_by_fac = defaultdict(list)
    for ad in assignment_docs:
        a_data = ad.to_dict() or {}
        fid = a_data.get("faculty_id")
        if fid:
            assignments_by_fac[int(fid)].append(a_data)

    # Load all events
    events = get_all_events()
    events_by_fac = defaultdict(list)
    for ev in events:
        if ev.created_by:
            events_by_fac[int(ev.created_by)].append(ev)

    results = []
    for fac in faculties:
        fac_tasks = assignments_by_fac.get(int(fac.id), [])
        active_tasks = [t for t in fac_tasks if t.get("status") in ("pending", "in_progress")]
        completed_tasks = [t for t in fac_tasks if t.get("status") == "completed"]
        fac_events = events_by_fac.get(int(fac.id), [])

        results.append({
            "id": fac.id,
            "name": fac.name,
            "email": fac.email,
            "phone": fac.phone or "N/A",
            "department": fac.department or "General Faculty",
            "registration_number": fac.registration_number or f"FAC-{fac.id:04d}",
            "role": "faculty",
            "is_active": fac.is_active,
            "is_email_verified": fac.is_email_verified,
            "profile_picture": fac.profile_picture,
            "created_at": fac.created_at,
            "total_assigned_tasks": len(fac_tasks),
            "active_tasks_count": len(active_tasks),
            "completed_tasks_count": len(completed_tasks),
            "events_organized_count": len(fac_events),
        })

    cache.set("faculty_stats", results, ttl_seconds=10.0)
    return results


def create_assignment(
    faculty_id: int,
    title: str,
    description: str,
    assigned_by: int,
    assigned_by_name: str = "Administrator",
    event_id: Optional[int] = None,
    priority: TaskPriority = TaskPriority.medium,
    deadline: Optional[str] = None,
) -> FacultyAssignment:
    """Create a new work assignment for a faculty member."""
    db = get_firestore_db()
    assignment_id = get_next_id("assignments")
    faculty = get_user_by_id(faculty_id)
    event = get_event_by_id(event_id) if event_id else None

    assignment = FacultyAssignment(
        id=assignment_id,
        faculty_id=faculty_id,
        faculty_name=faculty.name if faculty else f"Faculty #{faculty_id}",
        faculty_email=faculty.email if faculty else "",
        faculty_department=faculty.department if faculty else None,
        title=title.strip(),
        description=description.strip(),
        event_id=event_id,
        event_title=event.title if event else None,
        priority=priority,
        deadline=deadline,
        status=TaskStatus.pending,
        assigned_by=assigned_by,
        assigned_by_name=assigned_by_name,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )

    db.collection("assignments").document(str(assignment_id)).set(assignment.to_dict())
    return assignment


def get_assignment_by_id(assignment_id: int) -> Optional[FacultyAssignment]:
    if assignment_id is None:
        return None
    db = get_firestore_db()
    doc = db.collection("assignments").document(str(assignment_id)).get()
    if not doc.exists:
        return None
    data = doc.to_dict() or {}
    if "id" not in data or data["id"] is None:
        data["id"] = int(doc.id) if doc.id.isdigit() else doc.id
    return FacultyAssignment.from_dict(data)


def get_all_assignments() -> List[FacultyAssignment]:
    db = get_firestore_db()
    docs = db.collection("assignments").stream()
    assignments = []
    for d in docs:
        data = d.to_dict() or {}
        if "id" not in data or data["id"] is None:
            data["id"] = int(d.id) if d.id.isdigit() else d.id
        assignments.append(FacultyAssignment.from_dict(data))
    assignments.sort(key=lambda a: (a.created_at or datetime.min), reverse=True)
    return assignments


def get_faculty_assignments(faculty_id: int) -> List[FacultyAssignment]:
    db = get_firestore_db()
    docs = db.collection("assignments").where("faculty_id", "==", int(faculty_id)).stream()
    assignments = []
    for d in docs:
        data = d.to_dict() or {}
        if "id" not in data or data["id"] is None:
            data["id"] = int(d.id) if d.id.isdigit() else d.id
        assignments.append(FacultyAssignment.from_dict(data))
    assignments.sort(key=lambda a: (a.created_at or datetime.min), reverse=True)
    return assignments


def update_assignment(assignment_id: int, updates: dict) -> Optional[FacultyAssignment]:
    db = get_firestore_db()
    doc_ref = db.collection("assignments").document(str(assignment_id))
    doc = doc_ref.get()
    if not doc.exists:
        return None

    clean_updates = {k: v for k, v in updates.items() if v is not None}
    clean_updates["updated_at"] = datetime.now(timezone.utc)
    if "priority" in clean_updates and hasattr(clean_updates["priority"], "value"):
        clean_updates["priority"] = clean_updates["priority"].value
    if "status" in clean_updates and hasattr(clean_updates["status"], "value"):
        clean_updates["status"] = clean_updates["status"].value
    if "event_id" in clean_updates and clean_updates["event_id"]:
        ev = get_event_by_id(clean_updates["event_id"])
        if ev:
            clean_updates["event_title"] = ev.title

    doc_ref.update(clean_updates)
    return get_assignment_by_id(assignment_id)


def delete_assignment(assignment_id: int) -> bool:
    db = get_firestore_db()
    doc_ref = db.collection("assignments").document(str(assignment_id))
    doc = doc_ref.get()
    if not doc.exists:
        return False
    doc_ref.delete()
    return True


# ============================================================
# EVENT RESULTS & WINNERS
# ============================================================

def create_event_result(
    event_id: int,
    registration_number: str,
    position: str,
    declared_by: int,
    declared_by_name: str = "Faculty Coordinator",
    score_or_remarks: Optional[str] = None,
    certificate_id: Optional[int] = None,
) -> Tuple[bool, str, Optional[EventResult]]:
    """
    Declare a result/winner for an event. Verifies student and event exist,
    links certificate if provided.
    """
    db = get_firestore_db()
    clean_reg = registration_number.strip().upper()

    event = get_event_by_id(event_id)
    if not event:
        return False, "Event not found", None

    student = get_user_by_reg_no(clean_reg)
    if not student:
        return False, f"No student found with registration number '{clean_reg}'", None

    cert = get_certificate_by_id(certificate_id) if certificate_id else None

    result_id = get_next_id("event_results")
    res = EventResult(
        id=result_id,
        event_id=event_id,
        event_title=event.title,
        student_id=student.id,
        student_name=student.name,
        registration_number=student.registration_number or clean_reg,
        student_email=student.email,
        student_department=student.department,
        position=position.strip(),
        score_or_remarks=score_or_remarks.strip() if score_or_remarks else None,
        certificate_id=cert.id if cert else None,
        certificate_title=cert.title if cert else None,
        certificate_file_path=cert.file_path if cert else None,
        declared_by=declared_by,
        declared_by_name=declared_by_name,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )

    db.collection("event_results").document(str(result_id)).set(res.to_dict())
    return True, "Result declared successfully", res


def get_event_results(event_id: int) -> List[EventResult]:
    db = get_firestore_db()
    docs = db.collection("event_results").where("event_id", "==", int(event_id)).stream()
    results = []
    for d in docs:
        data = d.to_dict() or {}
        if "id" not in data or data["id"] is None:
            data["id"] = int(d.id) if d.id.isdigit() else d.id
        results.append(EventResult.from_dict(data))
    
    # Custom ordering: Winner / 1st -> Runner-up / 2nd -> Second Runner-up / 3rd -> others
    def pos_rank(r: EventResult):
        p = (r.position or "").lower()
        if "1st" in p or "winner" in p and "runner" not in p:
            return 1
        elif "2nd" in p or "runner" in p and "second" not in p:
            return 2
        elif "3rd" in p or "second runner" in p or "2nd runner" in p:
            return 3
        return 4

    results.sort(key=lambda r: (pos_rank(r), r.created_at or datetime.min))
    return results


def get_result_by_id(result_id: int) -> Optional[EventResult]:
    if result_id is None:
        return None
    db = get_firestore_db()
    doc = db.collection("event_results").document(str(result_id)).get()
    if not doc.exists:
        return None
    data = doc.to_dict() or {}
    if "id" not in data or data["id"] is None:
        data["id"] = int(doc.id) if doc.id.isdigit() else doc.id
    return EventResult.from_dict(data)


def update_event_result(result_id: int, updates: dict) -> Optional[EventResult]:
    db = get_firestore_db()
    doc_ref = db.collection("event_results").document(str(result_id))
    doc = doc_ref.get()
    if not doc.exists:
        return None

    clean_updates = {k: v for k, v in updates.items() if v is not None}
    clean_updates["updated_at"] = datetime.now(timezone.utc)

    if "certificate_id" in clean_updates and clean_updates["certificate_id"]:
        cert = get_certificate_by_id(clean_updates["certificate_id"])
        if cert:
            clean_updates["certificate_title"] = cert.title
            clean_updates["certificate_file_path"] = cert.file_path

    doc_ref.update(clean_updates)
    return get_result_by_id(result_id)


def delete_event_result(result_id: int) -> bool:
    db = get_firestore_db()
    doc_ref = db.collection("event_results").document(str(result_id))
    doc = doc_ref.get()
    if not doc.exists:
        return False
    doc_ref.delete()
    return True


# ============================================================
# EVENT REPORT & REAL-TIME ANALYTICS ENGINES
# ============================================================

def get_certificates_by_event(event_id: int) -> List[Certificate]:
    """Retrieve all issued certificates associated with an event."""
    db = get_firestore_db()
    try:
        eid_int = int(event_id)
    except (ValueError, TypeError):
        eid_int = event_id
    certs = []
    for d in db.collection("certificates").where("event_id", "==", eid_int).stream():
        d_dict = d.to_dict() or {}
        if "id" not in d_dict:
            d_dict["id"] = d.id
        c_obj = Certificate.from_dict(d_dict)
        if c_obj:
            certs.append(c_obj)
    return certs


def get_event_report_data(event_id: int) -> Optional[dict]:
    """
    Authoritative event report data aggregator from real Firestore records.
    Computes registration breakdowns, attendance rates, department rosters,
    and certificate issuance status with zero fictional metrics.
    """
    cache_key = f"event_report:{event_id}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    event = get_event_by_id(event_id)
    if not event:
        return None

    registrations = get_event_registrations(event_id)
    certificates = get_certificates_by_event(event_id)
    feedback_summary = get_event_feedback_summary(event_id)

    total_reg = len(registrations)
    confirmed_regs = [r for r in registrations if r.status in (RegistrationStatus.approved, RegistrationStatus.attended, RegistrationStatus.completed, "confirmed")]
    pending_regs = [r for r in registrations if r.status == RegistrationStatus.pending]
    cancelled_regs = [r for r in registrations if r.status == RegistrationStatus.cancelled]
    rejected_regs = [r for r in registrations if getattr(r, "status", "") == "rejected"]

    # Real attendance tracking from check-in logs and status
    present_attendees = [
        r for r in registrations
        if (r.status in (RegistrationStatus.attended, RegistrationStatus.completed) or bool(r.checked_in_at))
        and r.status != RegistrationStatus.cancelled
    ]
    present_count = len(present_attendees)
    eligible_attendees = [r for r in registrations if r.status not in (RegistrationStatus.cancelled, "rejected")]
    absent_count = max(0, len(eligible_attendees) - present_count)
    att_rate = round((present_count / max(1, len(eligible_attendees))) * 100, 1) if eligible_attendees else 0.0

    # Real certificate status
    cert_reg_numbers = {c.registration_number.strip().upper() for c in certificates if c.registration_number}
    cert_reg_ids = {c.registration_id for c in certificates if hasattr(c, "registration_id") and c.registration_id}
    cert_count = len(certificates)
    pending_certs = max(0, present_count - cert_count)

    # Department and timeline distributions
    dept_map = defaultdict(lambda: {"registered": 0, "attended": 0, "certificates": 0})
    timeline_map = defaultdict(int)

    attendee_items = []
    for r in registrations:
        st = r.student
        dept = (st.department if st and st.department else getattr(r, "department", "General")) or "General"
        reg_no = (st.registration_number if st and st.registration_number else getattr(r, "registration_number", "N/A")) or "N/A"
        name = (st.name if st and st.name else getattr(r, "student_name", "Student")) or "Student"
        email = (st.email if st and st.email else getattr(r, "email", "")) or ""
        sem = str(st.semester if st and st.semester else getattr(r, "semester", ""))

        is_present = (r.status in (RegistrationStatus.attended, RegistrationStatus.completed) or bool(r.checked_in_at)) and r.status != RegistrationStatus.cancelled
        has_cert = (reg_no.strip().upper() in cert_reg_numbers) or (r.id in cert_reg_ids)

        if r.status not in (RegistrationStatus.cancelled, "rejected"):
            dept_map[dept]["registered"] += 1
            if is_present:
                dept_map[dept]["attended"] += 1
            if has_cert:
                dept_map[dept]["certificates"] += 1

        reg_date_str = r.registered_at.strftime("%Y-%m-%d") if r.registered_at else (event.created_at.strftime("%Y-%m-%d") if event.created_at else "Earlier")
        timeline_map[reg_date_str] += 1

        status_val = r.status.value if hasattr(r.status, "value") else str(r.status)
        attendee_items.append({
            "registration_id": r.id,
            "student_id": r.student_id,
            "student_name": name,
            "registration_number": reg_no,
            "email": email,
            "department": dept,
            "semester": sem,
            "ticket_code": r.ticket_code,
            "status": status_val,
            "attendance_status": "Present" if is_present else ("Cancelled" if r.status == RegistrationStatus.cancelled else ("Rejected" if status_val == "rejected" else "Absent")),
            "checked_in_at": r.checked_in_at.isoformat() if r.checked_in_at else None,
            "checked_in_by": getattr(r, "checked_in_by", None),
            "certificate_issued": has_cert,
            "registered_at": r.registered_at.isoformat() if r.registered_at else None,
        })

    # Timeline sorted chronologically
    timeline_sorted = sorted(timeline_map.items(), key=lambda x: x[0])
    cum = 0
    registration_timeline = []
    for d_str, cnt in timeline_sorted:
        cum += cnt
        registration_timeline.append({"date": d_str, "count": cnt, "cumulative": cum})

    branch_breakdown = [
        {"department": d, "registered": v["registered"], "attended": v["attended"], "certificates": v["certificates"]}
        for d, v in sorted(dept_map.items(), key=lambda x: x[1]["registered"], reverse=True)
    ]

    today = date.today()
    event_status = (
        "completed"
        if (event.event_date and event.event_date < today)
        else ("active" if (event.event_date and event.event_date == today) else "upcoming")
    )

    report = {
        "event": {
            "id": event.id,
            "title": event.title,
            "description": event.description or "",
            "category": event.category,
            "event_date": str(event.event_date) if event.event_date else None,
            "event_time": event.event_time or "",
            "venue": event.venue or "Campus Venue",
            "status": event_status,
            "total_seats": event.total_seats,
            "available_seats": event.available_seats,
            "created_by": event.created_by,
            "organizer_name": event.organizer_name or getattr(event, "updated_by_name", None) or "Faculty Coordinator",
            "faculty_name": event.organizer_name or getattr(event, "updated_by_name", None) or "Faculty Coordinator",
            "organizer_email": event.organizer_email or "",
            "organizer_department": event.organizer_department or "",
            "poster_url": event.poster_url or "",
            "created_at": event.created_at.isoformat() if event.created_at else None,
        },
        "summary": {
            "total_registrations": total_reg,
            "confirmed_registrations": len(confirmed_regs),
            "pending_registrations": len(pending_regs),
            "approved_registrations": len(confirmed_regs),
            "rejected_registrations": len(rejected_regs),
            "cancelled_registrations": len(cancelled_regs),
            "total_capacity": event.total_seats,
            "available_seats": event.available_seats,
            "seat_occupancy_pct": round(((event.total_seats - event.available_seats) / max(1, event.total_seats)) * 100, 1),
            "total_attendance": present_count,
            "present_attendees": present_count,
            "absent_attendees": absent_count,
            "attendance_rate": att_rate,
            "certificates_issued": cert_count,
            "certificates_pending": pending_certs,
            "average_rating": feedback_summary.get("average_rating", 0.0),
            "total_feedback_responses": feedback_summary.get("total_responses", 0),
            "generated_at": datetime.now(timezone.utc).isoformat(),
        },
        "feedback": feedback_summary,
        "registration_timeline": registration_timeline,
        "branch_breakdown": branch_breakdown,
        "attendees": attendee_items,
    }
    cache.set(cache_key, report, ttl_seconds=10.0)
    return report


def get_admin_analytics(
    time_range: Optional[str] = None,
    event_id: Optional[int] = None,
    category: Optional[str] = None,
    registration_status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> dict:
    """
    Authoritative Admin analytics engine backed 100% by live Firestore records.
    Provides multi-dimensional metrics across all platform domains:
    Users, Events, Registrations, Attendance, Certificates, and Infrastructure.
    Supports comprehensive filtering: time_range, event_id, category, registration_status, date_from, date_to.
    Generates all 8 advanced chart suites and live database-backed KPI metrics.
    """
    cache_key = f"admin_analytics:{time_range}:{event_id}:{category}:{registration_status}:{date_from}:{date_to}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    all_users = get_all_users()
    all_events = get_all_events()
    all_assignments = get_all_assignments()

    # Apply event category filter
    if category and category.strip().lower() not in ("all", ""):
        cat_lower = category.strip().lower()
        all_events = [e for e in all_events if (e.category or "").strip().lower() == cat_lower]

    # Apply event ID filter
    if event_id:
        try:
            eid_num = int(event_id)
            all_events = [e for e in all_events if e.id == eid_num]
        except (ValueError, TypeError):
            pass

    # Apply event date range filters
    parsed_date_from = None
    parsed_date_to = None
    if date_from and date_from.strip():
        try:
            parsed_date_from = date.fromisoformat(date_from.strip()[:10])
            all_events = [e for e in all_events if e.event_date and e.event_date >= parsed_date_from]
        except Exception:
            pass

    if date_to and date_to.strip():
        try:
            parsed_date_to = date.fromisoformat(date_to.strip()[:10])
            all_events = [e for e in all_events if e.event_date and e.event_date <= parsed_date_to]
        except Exception:
            pass

    cutoff_date = None
    if time_range == "7d":
        cutoff_date = (datetime.now(timezone.utc) - timedelta(days=7)).date()
    elif time_range == "30d":
        cutoff_date = (datetime.now(timezone.utc) - timedelta(days=30)).date()
    elif time_range == "90d":
        cutoff_date = (datetime.now(timezone.utc) - timedelta(days=90)).date()

    if parsed_date_from and (not cutoff_date or parsed_date_from > cutoff_date):
        cutoff_date = parsed_date_from

    db = get_firestore_db()

    # User breakdown by role and status
    students = [u for u in all_users if u.role == RoleEnum.student]
    faculty = [u for u in all_users if u.role == RoleEnum.faculty]
    volunteers = [u for u in all_users if u.role == RoleEnum.volunteer]
    admins = [u for u in all_users if u.role == RoleEnum.admin]

    active_volunteers = sum(
        1 for v in volunteers
        if getattr(v, "is_active", True)
        and (getattr(v, "approval_status", "") or "APPROVED").upper() in ("APPROVED", "ACTIVE")
    )

    approved_users = sum(1 for u in all_users if (u.approval_status or "PENDING").upper() in ("APPROVED", "ACTIVE") or u.role == RoleEnum.admin)
    pending_users = sum(1 for u in all_users if (u.approval_status or "PENDING").upper() == "PENDING" and u.role != RoleEnum.admin)
    rejected_users = sum(1 for u in all_users if (u.approval_status or "PENDING").upper() == "REJECTED")

    # Events breakdown
    today = date.today()
    upcoming_events = sum(1 for e in all_events if e.event_date and e.event_date > today)
    active_events = sum(1 for e in all_events if e.event_date and e.event_date == today)
    completed_events = sum(1 for e in all_events if e.event_date and e.event_date < today)
    total_seat_capacity = sum(e.total_seats for e in all_events)

    valid_event_ids = {e.id for e in all_events if e.id is not None}

    # Fetch registrations
    reg_docs = db.collection("registrations").stream()
    all_regs = [d.to_dict() for d in reg_docs]

    # Filter registrations by valid events
    all_regs = [r for r in all_regs if r.get("event_id") in valid_event_ids]

    # Filter registrations by status
    if registration_status and registration_status.strip().lower() not in ("all", ""):
        target_status = registration_status.strip().lower()
        if target_status == "attended":
            all_regs = [r for r in all_regs if bool(r.get("checked_in_at")) or str(r.get("status", "")).lower() in ("attended", "completed")]
        elif target_status == "approved":
            all_regs = [r for r in all_regs if str(r.get("status", "")).lower() in ("approved", "confirmed")]
        elif target_status == "pending":
            all_regs = [r for r in all_regs if str(r.get("status", "")).lower() in ("pending", "registered")]
        elif target_status == "cancelled":
            all_regs = [r for r in all_regs if str(r.get("status", "")).lower() == "cancelled"]

    # Filter registrations by registration date
    if cutoff_date or parsed_date_to:
        filtered_regs = []
        for r in all_regs:
            reg_at = r.get("registered_at")
            if reg_at:
                try:
                    if hasattr(reg_at, "date"):
                        r_date = reg_at.date()
                    else:
                        r_date = datetime.fromisoformat(str(reg_at)[:10]).date()
                    if cutoff_date and r_date < cutoff_date:
                        continue
                    if parsed_date_to and r_date > parsed_date_to:
                        continue
                    filtered_regs.append(r)
                except Exception:
                    filtered_regs.append(r)
            else:
                filtered_regs.append(r)
        all_regs = filtered_regs

    # Metrics calculation
    total_registrations = 0
    total_attended = 0
    total_confirmed = 0
    total_cancelled = 0
    total_pending = 0
    distinct_students = set()

    daily_reg_counts = defaultdict(int)
    monthly_participation = defaultdict(lambda: {"registrations": 0, "attended": 0})
    cat_map = defaultdict(lambda: {"events": 0, "registrations": 0, "attended": 0, "capacity": 0})
    top_events_list = []

    for r in all_regs:
        status = str(r.get("status", "registered")).lower()
        checked_in = bool(r.get("checked_in_at")) or status in ("attended", "completed")
        s_id = r.get("student_id")

        if status != "cancelled":
            total_registrations += 1
            if s_id:
                distinct_students.add(s_id)
            if checked_in:
                total_attended += 1
            if status in ("approved", "attended", "completed", "confirmed"):
                total_confirmed += 1
            if status in ("pending", "registered"):
                total_pending += 1

            reg_at = r.get("registered_at")
            if reg_at:
                if hasattr(reg_at, "strftime"):
                    d_str = reg_at.strftime("%Y-%m-%d")
                    m_str = reg_at.strftime("%b %Y")
                else:
                    d_str = str(reg_at)[:10]
                    try:
                        m_str = datetime.fromisoformat(d_str).strftime("%b %Y")
                    except Exception:
                        m_str = d_str[:7]
                daily_reg_counts[d_str] += 1
                monthly_participation[m_str]["registrations"] += 1
                if checked_in:
                    monthly_participation[m_str]["attended"] += 1
        else:
            total_cancelled += 1

    # Event metrics & Category metrics
    for e in all_events:
        e_regs = [r for r in all_regs if r.get("event_id") == e.id and str(r.get("status", "")).lower() != "cancelled"]
        e_attended = sum(1 for r in e_regs if bool(r.get("checked_in_at")) or str(r.get("status", "")).lower() in ("attended", "completed"))
        reg_count = len(e_regs)

        cat = e.category or "General"
        cat_map[cat]["events"] += 1
        cat_map[cat]["registrations"] += reg_count
        cat_map[cat]["attended"] += e_attended
        cat_map[cat]["capacity"] += e.total_seats

        att_pct = round((e_attended / max(1, reg_count)) * 100, 1) if reg_count > 0 else 0.0
        top_events_list.append({
            "event_id": e.id,
            "title": e.title,
            "category": cat,
            "date": str(e.event_date) if e.event_date else "TBD",
            "capacity": e.total_seats,
            "registrations": reg_count,
            "attended": e_attended,
            "attendance_rate": att_pct,
            "occupancy_rate": round((reg_count / max(1, e.total_seats)) * 100, 1),
        })

    top_events_list.sort(key=lambda x: x["registrations"], reverse=True)

    # Certificates count
    cert_docs = db.collection("certificates").stream()
    all_certs = [d.to_dict() for d in cert_docs]
    total_certs = len(all_certs)

    cert_positions = defaultdict(int)
    for c in all_certs:
        pos = (c.get("award_standing") or c.get("position") or "Certificate of Participation").strip()
        cert_positions[pos] += 1

    category_analytics = [
        {
            "category": cat,
            "events_count": v["events"],
            "total_registrations": v["registrations"],
            "total_attended": v["attended"],
            "total_capacity": v["capacity"],
            "attendance_rate": round((v["attended"] / max(1, v["registrations"])) * 100, 1) if v["registrations"] > 0 else 0.0,
        }
        for cat, v in sorted(cat_map.items(), key=lambda x: x[1]["registrations"], reverse=True)
    ]

    # User timeline
    user_timeline = defaultdict(int)
    for u in all_users:
        if u.created_at:
            m_str = u.created_at.strftime("%Y-%m-%d")
            user_timeline[m_str] += 1

    cum_users = 0
    user_growth_chart = []
    for d_str, count in sorted(user_timeline.items(), key=lambda x: x[0]):
        cum_users += count
        user_growth_chart.append({"date": d_str, "new_users": count, "total_users": cum_users})

    # Registration trends (Line chart) & Cumulative growth (Area chart)
    cum_regs = 0
    registration_growth_chart = []
    reg_trend_labels = []
    reg_trend_daily = []
    reg_trend_cumulative = []

    for d_str, count in sorted(daily_reg_counts.items(), key=lambda x: x[0]):
        cum_regs += count
        registration_growth_chart.append({"date": d_str, "new_registrations": count, "cumulative_registrations": cum_regs})
        reg_trend_labels.append(d_str)
        reg_trend_daily.append(count)
        reg_trend_cumulative.append(cum_regs)

    # If no registrations yet, provide clean placeholder labels
    if not reg_trend_labels:
        reg_trend_labels = [today.strftime("%Y-%m-%d")]
        reg_trend_daily = [0]
        reg_trend_cumulative = [0]

    # Grouped Bar: Top 6 Events (Registrations vs Attendance)
    bar_events = top_events_list[:6]
    event_bar_labels = [ev["title"][:22] + ("…" if len(ev["title"]) > 22 else "") for ev in bar_events]
    event_bar_regs = [ev["registrations"] for ev in bar_events]
    event_bar_att = [ev["attended"] for ev in bar_events]

    # Donut: Registration Status Distribution
    status_dist_labels = ["Approved", "Attended", "Pending", "Cancelled"]
    status_dist_data = [total_confirmed, total_attended, total_pending, total_cancelled]
    status_dist_colors = ["#10b981", "#3b82f6", "#f59e0b", "#ef4444"]

    # Donut: Category Distribution
    cat_dist_labels = [c["category"] for c in category_analytics] or ["General"]
    cat_dist_data = [c["events_count"] for c in category_analytics] or [len(all_events)]
    cat_colors = ["#8b5cf6", "#06b6d4", "#f59e0b", "#ec4899", "#10b981", "#3b82f6", "#f97316", "#a855f7"]

    # Horizontal Bar: Top Events Ranking by Attendance Rate
    rank_events = sorted(top_events_list, key=lambda x: (x["attendance_rate"], x["registrations"]), reverse=True)[:5]
    rank_labels = [ev["title"][:20] + ("…" if len(ev["title"]) > 20 else "") for ev in rank_events]
    rank_data = [ev["registrations"] for ev in rank_events]
    rank_attended = [ev["attended"] for ev in rank_events]
    rank_rates = [ev["attendance_rate"] for ev in rank_events]

    # Attendance Ratio: Registered vs Attended
    att_ratio_labels = ["Attended Participants", "Absent / Not Checked In"]
    att_ratio_data = [total_attended, max(0, total_registrations - total_attended)]
    att_ratio_colors = ["#10b981", "rgba(148, 163, 184, 0.25)"]

    # Time-based Participation Timeline
    timeline_labels = list(monthly_participation.keys()) or [today.strftime("%b %Y")]
    timeline_regs = [monthly_participation[m]["registrations"] for m in timeline_labels]
    timeline_att = [monthly_participation[m]["attended"] for m in timeline_labels]

    overall_occ = round((total_registrations / max(1, total_seat_capacity)) * 100, 1) if total_seat_capacity > 0 else 0.0
    overall_att = round((total_attended / max(1, total_registrations)) * 100, 1) if total_registrations > 0 else 0.0

    res = {
        "overview": {
            "total_users": len(all_users),
            "total_students": len(students),
            "total_faculty": len(faculty),
            "total_volunteers": len(volunteers),
            "active_volunteers": active_volunteers,
            "total_admins": len(admins),
            "approved_users": approved_users,
            "pending_users": pending_users,
            "rejected_users": rejected_users,
            "total_events": len(all_events),
            "upcoming_events": upcoming_events,
            "active_events": active_events,
            "completed_events": completed_events,
            "total_seat_capacity": total_seat_capacity,
            "total_registrations": total_registrations,
            "total_registered_students": len(distinct_students) if distinct_students else total_registrations,
            "confirmed_registrations": total_confirmed,
            "approved_registrations": total_confirmed,
            "pending_registrations": total_pending,
            "cancelled_registrations": total_cancelled,
            "total_attendance": total_attended,
            "attendance_rate": overall_att,
            "overall_occupancy_rate": overall_occ,
            "overall_attendance_rate": overall_att,
            "total_certificates_issued": total_certs,
            "total_assignments": len(all_assignments),
            "active_assignments": sum(1 for a in all_assignments if a.status in ("pending", "in_progress")),
            "completed_assignments": sum(1 for a in all_assignments if a.status == "completed"),
            "server_timestamp": datetime.now(timezone.utc).isoformat(),
            "registration_growth_pct": round(((reg_trend_daily[-1] if reg_trend_daily else 0) / max(1, total_registrations)) * 100, 1) if total_registrations > 0 else 0.0,
        },
        "charts": {
            # 1. Line chart: registration trends over time
            "registration_trends": {
                "labels": reg_trend_labels,
                "data": reg_trend_daily,
            },
            # 2. Bar chart: registrations and attendance by event
            "event_registrations_attendance": {
                "labels": event_bar_labels,
                "registrations": event_bar_regs,
                "attended": event_bar_att,
            },
            # 3. Donut chart: registration status distribution
            "registration_status_distribution": {
                "labels": status_dist_labels,
                "data": status_dist_data,
                "colors": status_dist_colors,
            },
            # 4. Pie or donut chart: event category distribution
            "category_distribution": {
                "labels": cat_dist_labels,
                "data": cat_dist_data,
                "colors": cat_colors[:len(cat_dist_labels)],
            },
            # 5. Area chart: cumulative registration growth
            "cumulative_registration_growth": {
                "labels": reg_trend_labels,
                "data": reg_trend_cumulative,
            },
            # 6. Horizontal bar chart: top events by attendance rate
            "top_events_ranking": {
                "labels": rank_labels,
                "attendance_rates": rank_rates,
                "registrations": rank_data,
                "attended": rank_attended,
            },
            # 7. Attendance chart: registered versus attended participants
            "attendance_ratio": {
                "labels": att_ratio_labels,
                "data": att_ratio_data,
                "colors": att_ratio_colors,
            },
            # 8. Time-based chart: event participation trends
            "participation_timeline": {
                "labels": timeline_labels,
                "registrations": timeline_regs,
                "attendees": timeline_att,
            },
        },
        "role_distribution": [
            {"role": "Students", "count": len(students), "color": "#8b5cf6"},
            {"role": "Faculty", "count": len(faculty), "color": "#0ea5e9"},
            {"role": "Volunteers", "count": len(volunteers), "color": "#10b981"},
            {"role": "Admins", "count": len(admins), "color": "#f59e0b"},
        ],
        "user_approval_breakdown": [
            {"status": "Approved", "count": approved_users, "color": "#10b981"},
            {"status": "Pending", "count": pending_users, "color": "#f59e0b"},
            {"status": "Rejected", "count": rejected_users, "color": "#ef4444"},
        ],
        "attendance_composition": [
            {"label": "Present Attendees", "value": total_attended, "color": "#10b981"},
            {"label": "Absent / Unchecked", "value": max(0, total_registrations - total_attended), "color": "#64748b"},
        ],
        "category_analytics": category_analytics,
        "popular_events": top_events_list[:6],
        "all_events_comparison": top_events_list,
        "user_growth": user_growth_chart,
        "registration_growth": registration_growth_chart,
        "certificate_breakdown": [{"award": k, "count": v} for k, v in cert_positions.items()],
        "system_health": {
            "database": "Google Cloud Firestore (Live)",
            "status": "Healthy",
            "smtp_configured": settings.is_smtp_configured,
            "realtime_engine": "WebSocket & Reactive Streams",
            "last_updated": datetime.now(timezone.utc).isoformat(),
        }
    }
    cache.set(cache_key, res, ttl_seconds=5.0)
    return res



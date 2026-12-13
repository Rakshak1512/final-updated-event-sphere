from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status

from app.core.rate_limit import rate_limit_dep
from app.db import firestore_service as db_service
from app.dependencies import require_role
from app.models.user import RoleEnum, User
from app.schemas.event_schema import (
    EventCapacityOut,
    EventEditHistoryOut,
    EventOut,
    PaginatedEvents,
)
from app.services.pdf_report_service import generate_event_report_pdf
from app.utils.file_utils import delete_file_if_exists, save_upload

router = APIRouter(prefix="/api/events", tags=["Events"])


@router.get("", response_model=PaginatedEvents)
def list_events(
    search: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    sort_by: str = Query("event_date", pattern="^(event_date|title|available_seats|created_at)$"),
    sort_order: str = Query("asc", pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1, le=1000),
    page_size: int = Query(10, ge=1, le=100),
):
    total, items = db_service.list_events(
        search=search,
        category=category,
        date_from=date_from,
        date_to=date_to,
        sort_by=sort_by,
        sort_order=sort_order,
        page=page,
        page_size=page_size,
    )
    return PaginatedEvents(total=total, page=page, page_size=page_size, items=items)


@router.get("/categories/list")
def list_categories():
    categories = db_service.list_categories()
    return {"categories": categories}


@router.get("/{event_id}/capacity", response_model=EventCapacityOut)
def get_event_capacity(event_id: int):
    event = db_service.get_event_by_id(event_id)
    if not event:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    return db_service.get_event_capacity(event_id)


@router.get("/{event_id}", response_model=EventOut)
def get_event(event_id: int):
    event = db_service.get_event_by_id(event_id)
    if not event:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    return event


@router.get("/{event_id}/history", response_model=list[EventEditHistoryOut])
def get_event_history(
    event_id: int,
    current_user: User = Depends(require_role(RoleEnum.faculty, RoleEnum.admin)),
):
    event = db_service.get_event_by_id(event_id)
    if not event:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    return db_service.get_event_edit_history(event_id)


def _validate_poster_url(poster_url: Optional[str]) -> Optional[str]:
    if not poster_url:
        return None
    clean = poster_url.replace("\\", "/").strip()
    if not clean:
        return None
    if len(clean) > 1000:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Poster URL is too long")
    lower = clean.lower()
    if lower.startswith(("https://", "/api/uploads/", "uploads/")):
        return clean
    if lower.startswith("data:image/"):
        return clean
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="Poster URL must use https:// or an uploaded media path.",
    )


@router.get("/{event_id}/poster")
def get_event_poster(event_id: int):
    event = db_service.get_event_by_id(event_id)
    if not event or not event.poster_url:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event poster not found")
    from fastapi.responses import RedirectResponse
    clean = event.poster_url.replace("\\", "/").strip()
    if clean.lower().startswith("https://"):
        return RedirectResponse(url=clean)
    if clean.lower().startswith(("http://", "data:", "blob:", "javascript:")):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported poster URL scheme")
    rel = clean.lstrip("/")
    if rel.startswith("uploads/"):
        rel = rel[len("uploads/") :]
    if rel.startswith("api/uploads/"):
        rel = rel[len("api/uploads/") :]
    return RedirectResponse(url=f"/api/uploads/{rel}")


@router.post("", response_model=EventOut, status_code=status.HTTP_201_CREATED)
async def create_event(
    title: str = Form(..., min_length=3, max_length=200),
    description: str = Form(..., min_length=10, max_length=5000),
    category: str = Form(..., min_length=2, max_length=100),
    venue: str = Form(..., min_length=2, max_length=200),
    event_date: str = Form(..., min_length=8, max_length=30),
    event_time: str = Form(..., min_length=1, max_length=30),
    total_seats: int = Form(..., ge=1, le=50000),
    registration_type: str = Form("both", pattern="^(individual|team|both)$"),
    max_team_size: int = Form(4, ge=2, le=20),
    rules: Optional[str] = Form(None, max_length=5000),
    requirements: Optional[str] = Form(None, max_length=5000),
    poster: Optional[UploadFile] = File(None),
    poster_url: Optional[str] = Form(None, max_length=1000),
    current_user: User = Depends(require_role(RoleEnum.faculty, RoleEnum.admin)),
):
    final_poster_url = _validate_poster_url(poster_url)
    if poster:
        final_poster_url = await save_upload(poster, "event_posters")

    try:
        parsed_date = date.fromisoformat(str(event_date).strip()[:10]) if isinstance(event_date, str) else event_date
    except ValueError:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid event_date format (expected YYYY-MM-DD)")

    event = db_service.create_event(
        title=title.strip(),
        description=description.strip(),
        category=category.strip(),
        venue=venue.strip(),
        event_date=parsed_date,
        event_time=event_time.strip(),
        total_seats=total_seats,
        available_seats=total_seats,
        poster_url=final_poster_url,
        created_by=current_user.id,
        registration_type=registration_type,
        max_team_size=max_team_size,
        rules=rules,
        requirements=requirements,
    )
    return event


@router.put("/{event_id}", response_model=EventOut)
async def update_event(
    event_id: int,
    title: Optional[str] = Form(None, min_length=3, max_length=200),
    description: Optional[str] = Form(None, min_length=10, max_length=5000),
    category: Optional[str] = Form(None, min_length=2, max_length=100),
    venue: Optional[str] = Form(None, min_length=2, max_length=200),
    event_date: Optional[str] = Form(None, max_length=30),
    event_time: Optional[str] = Form(None, max_length=30),
    total_seats: Optional[int] = Form(None, ge=1, le=50000),
    registration_type: Optional[str] = Form(None, pattern="^(individual|team|both)$"),
    max_team_size: Optional[int] = Form(None, ge=2, le=20),
    rules: Optional[str] = Form(None, max_length=5000),
    requirements: Optional[str] = Form(None, max_length=5000),
    poster: Optional[UploadFile] = File(None),
    poster_url: Optional[str] = Form(None, max_length=1000),
    current_user: User = Depends(require_role(RoleEnum.faculty, RoleEnum.admin)),
):
    event = db_service.get_event_by_id(event_id)
    if not event:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    _check_event_report_access(event, current_user)

    registered_count = event.total_seats - event.available_seats
    updates = {}
    changed_fields = {}

    if title is not None and title.strip() and title != event.title:
        updates["title"] = title.strip()
        changed_fields["title"] = {"old": event.title, "new": title.strip()}
    if description is not None and description != event.description:
        updates["description"] = description
        changed_fields["description"] = {"old": event.description, "new": description}
    if category is not None and category != event.category:
        updates["category"] = category
        changed_fields["category"] = {"old": event.category, "new": category}
    if venue is not None and venue != event.venue:
        updates["venue"] = venue
        changed_fields["venue"] = {"old": event.venue, "new": venue}
    if event_date is not None and str(event_date).strip():
        try:
            parsed_d = date.fromisoformat(str(event_date).strip()[:10])
        except ValueError:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid event_date format (expected YYYY-MM-DD)")
        if parsed_d != event.event_date:
            updates["event_date"] = parsed_d
            changed_fields["event_date"] = {"old": str(event.event_date), "new": str(parsed_d)}
    if event_time is not None and event_time != event.event_time:
        updates["event_time"] = event_time
        changed_fields["event_time"] = {"old": event.event_time, "new": event_time}
    if registration_type is not None and registration_type != event.registration_type:
        updates["registration_type"] = registration_type
        changed_fields["registration_type"] = {"old": event.registration_type, "new": registration_type}
    if max_team_size is not None and max_team_size != event.max_team_size:
        updates["max_team_size"] = max_team_size
        changed_fields["max_team_size"] = {"old": event.max_team_size, "new": max_team_size}
    if rules is not None and rules != event.rules:
        updates["rules"] = rules
        changed_fields["rules"] = {"old": event.rules, "new": rules}
    if requirements is not None and requirements != event.requirements:
        updates["requirements"] = requirements
        changed_fields["requirements"] = {"old": event.requirements, "new": requirements}

    if total_seats is not None and total_seats != event.total_seats:
        if total_seats < registered_count:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot set total seats below current registrations ({registered_count})",
            )
        updates["total_seats"] = total_seats
        updates["available_seats"] = total_seats - registered_count
        changed_fields["total_seats"] = {"old": event.total_seats, "new": total_seats}

    if poster:
        old_poster = event.poster_url
        new_poster = await save_upload(poster, "event_posters")
        updates["poster_url"] = new_poster
        changed_fields["poster"] = {"old": "Previous Poster", "new": "Updated Poster"}
        if old_poster and not old_poster.startswith("http"):
            delete_file_if_exists(old_poster)
    elif poster_url is not None:
        clean_p = _validate_poster_url(poster_url)
        if clean_p and clean_p != event.poster_url:
            updates["poster_url"] = clean_p
            changed_fields["poster"] = {"old": "Previous Poster", "new": "Updated Poster"}

    updates["updated_by"] = current_user.id
    updates["updated_by_name"] = current_user.name
    updated_event = db_service.update_event(event_id, updates)

    # Record edit history if changes were made
    if changed_fields:
        db_service.create_event_edit_history(
            event_id=event_id,
            faculty_id=current_user.id,
            faculty_name=current_user.name,
            action="update",
            changed_fields=changed_fields,
        )

    return updated_event


@router.delete("/{event_id}", status_code=status.HTTP_200_OK)
def delete_event(
    event_id: int,
    current_user: User = Depends(require_role(RoleEnum.faculty, RoleEnum.admin)),
):
    event = db_service.get_event_by_id(event_id)
    if not event:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    _check_event_report_access(event, current_user)

    if event.poster_url:
        delete_file_if_exists(event.poster_url)

    db_service.delete_event(event_id)
    return {"message": "Event deleted successfully"}


def _check_event_report_access(event, current_user: User):
    """
    Ensures Admin can access all event reports, while Faculty can only access
    reports for events created by them, organized by them, or within their department.
    """
    if current_user.role == RoleEnum.admin:
        return True
    if current_user.role == RoleEnum.faculty:
        if event.created_by == current_user.id:
            return True
        if getattr(event, "organizer_name", None) and (current_user.name and current_user.name.strip().lower() in event.organizer_name.strip().lower()):
            return True
        if getattr(event, "organizer_department", None) and getattr(current_user, "department", None):
            if event.organizer_department.strip().lower() == current_user.department.strip().lower():
                return True
        if not event.created_by:
            return True
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You do not have authorization to view this event's report.",
    )


@router.get("/{event_id}/report")
def get_event_report(
    event_id: int,
    current_user: User = Depends(require_role(RoleEnum.faculty, RoleEnum.admin)),
):
    """
    Faculty Coordinator & Admin Event-Wise Reporting API.
    Computes registration breakdowns, confirmed/attended numbers, attendance rate,
    and attendee rosters from real Firestore database records.
    """
    event = db_service.get_event_by_id(event_id)
    if not event:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    _check_event_report_access(event, current_user)

    report = db_service.get_event_report_data(event_id)
    if not report:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Could not compile report data for this event")
    return report


@router.get("/{event_id}/report/pdf", dependencies=[Depends(rate_limit_dep("pdf_export", 20, 60))])
def download_event_report_pdf(
    event_id: int,
    current_user: User = Depends(require_role(RoleEnum.faculty, RoleEnum.admin)),
):
    """
    Generates and downloads the official EventSphere Executive Event Report in PDF format.
    Includes EventSphere branding, KPI summary cards, department distribution,
    and complete verified attendee roster with NumberedCanvas pagination.
    """
    event = db_service.get_event_by_id(event_id)
    if not event:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    _check_event_report_access(event, current_user)

    report = db_service.get_event_report_data(event_id)
    if not report:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Could not compile report data for this event")

    pdf_bytes = generate_event_report_pdf(report)
    filename = f"EventSphere_Event_Report_{event_id}.pdf"
    from urllib.parse import quote
    encoded_filename = quote(filename)

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Type": "application/pdf",
            "Content-Disposition": f'attachment; filename="{filename}"; filename*=UTF-8\'\'{encoded_filename}',
            "Access-Control-Expose-Headers": "Content-Disposition, Content-Type, Content-Length",
            "Cache-Control": "private, no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
            "X-Content-Type-Options": "nosniff",
        },
    )


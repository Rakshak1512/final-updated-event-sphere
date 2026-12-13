from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class CertificateUploadMeta(BaseModel):
    registration_number: str = Field(..., min_length=1, max_length=50)
    title: str = Field(..., min_length=1, max_length=200)
    event_id: Optional[int] = Field(None, ge=1)
    award_standing: Optional[str] = Field(None, max_length=120)
    achievement_wording: Optional[str] = Field(None, max_length=300)
    score_or_remarks: Optional[str] = Field(None, max_length=300)


class CertificateGenerateRequest(BaseModel):
    registration_number: str = Field(..., min_length=1, max_length=50)
    student_name: Optional[str] = Field(None, max_length=150)
    event_id: Optional[int] = Field(None, ge=1)
    event_title: Optional[str] = Field(None, max_length=200)
    position: Optional[str] = Field(default="1st Place", max_length=120)
    award_standing: Optional[str] = Field(None, max_length=120)
    achievement_wording: Optional[str] = Field(None, max_length=300)
    score_or_remarks: Optional[str] = Field(None, max_length=300)
    title: Optional[str] = Field(None, max_length=200)
    department: Optional[str] = Field(None, max_length=100)
    semester: Optional[str] = Field(None, max_length=20)


class CertificateAutoGenerateRequest(BaseModel):
    registration_number: str = Field(..., min_length=1, max_length=50)
    event_id: Optional[int] = Field(None, ge=1)
    event_title: Optional[str] = Field(None, max_length=200)
    position: Optional[str] = Field(default="1st Place", max_length=120)
    award_standing: Optional[str] = Field(None, max_length=120)
    achievement_wording: Optional[str] = Field(None, max_length=300)
    score_or_remarks: Optional[str] = Field(None, max_length=300)
    title: Optional[str] = Field(None, max_length=200)
    result_id: Optional[int] = Field(None, ge=1)
    department: Optional[str] = Field(None, max_length=100)
    semester: Optional[str] = Field(None, max_length=20)


class CertificateOut(BaseModel):
    id: int
    registration_number: str
    event_id: Optional[int] = None
    title: str
    file_path: str
    uploaded_by: Optional[int] = None
    uploaded_at: datetime
    student_id: Optional[int] = None
    student_name: Optional[str] = None
    department: Optional[str] = None
    semester: Optional[str] = None
    event_title: Optional[str] = None
    award_standing: Optional[str] = None
    achievement_wording: Optional[str] = None
    score_or_remarks: Optional[str] = None
    certificate_issuance_mode: Optional[str] = None
    email_notification_status: Optional[str] = None
    student_email: Optional[str] = None

    model_config = {"from_attributes": True}


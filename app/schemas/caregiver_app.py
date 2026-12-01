from datetime import datetime
from typing import Any, Dict, List, Optional, Union
import uuid

from pydantic import BaseModel, ConfigDict, Field

from app.db.models.booking import BookingStatus
from app.schemas.booking import PackageMarker


class AvailabilityRequest(BaseModel):
    is_available: bool = Field(strict=True)


class AvailabilityResponse(BaseModel):
    is_available: bool


class HomeVisit(BaseModel):
    """A visit assigned to the caregiver (accepted, en_route or in_progress)."""
    id: uuid.UUID
    booking_code: str
    service_type: str
    status: BookingStatus
    dispatch_state: Optional[str] = None
    scheduled_date: datetime
    scheduled_end_date: datetime
    duration_minutes: int
    duration_hours: Union[int, float]
    patient_name: Optional[str] = None
    patient_address: Optional[str] = None
    patient_city: str
    patient_state: str
    recurrence: Optional[Dict[str, Any]] = Field(
        None, description="A recurring booking's recipe; null for an ordinary visit. scheduled_date is then the current day's start.")
    visit_day: Optional[Dict[str, Any]] = Field(
        None, description="A recurring booking's current visit day with days_total / days_completed / days_remaining; null otherwise.")
    package: Optional[PackageMarker] = Field(
        None, description="Set when the visit is one slot of a paid care package (kind, month of the term, how many are needed); "
                          "null for an ordinary visit. Never carries money or any identity.")


class HomeOffer(BaseModel):
    """A visit request not yet accepted. Deliberately carries no patient details."""
    booking_id: uuid.UUID
    service_type: str
    scheduled_date: datetime
    scheduled_end_date: datetime
    duration_minutes: int
    duration_hours: Union[int, float]
    area: str
    state: str
    offered_at: datetime
    recurrence: Optional[Dict[str, Any]] = Field(
        None, description="Set when the offer is a recurring booking (several visit days for one caregiver); null otherwise.")
    package: Optional[PackageMarker] = Field(
        None, description="Set when the offer is one slot of a paid care package (kind, month of the term, how many are needed); "
                          "null for an ordinary offer. Never carries money or any identity.")


class HomeRole(BaseModel):
    service_type: str
    label: str


class CaregiverHome(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    profile_status: str
    is_available: bool
    location_updated_at: Optional[datetime] = Field(
        None, description="When the caregiver's position was last reported; null if never.")
    today_visits: List[HomeVisit]
    upcoming_visits: List[HomeVisit]
    open_offers: List[HomeOffer]
    wallet_balance_naira: float = Field(description="Wallet balance in NAIRA (the /caregiver/wallet endpoint is kobo).")
    roles: List[HomeRole] = Field(
        default_factory=list,
        description="The roles an admin has confirmed for this caregiver (e.g. Nurse, Physiotherapist), in the platform's "
                    "order; empty until approved. Use it for the role label instead of assuming 'Nurse'.")
    can_author_care_plans: bool = Field(
        description="True for a caregiver with the admin-assigned nurse skill: show the Care plan entry points. The skill is "
                    "not visible anywhere else in the app.")
    currency: str

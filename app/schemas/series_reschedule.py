"""Request and response bodies for moving one visit day of a recurring booking (``app/services/series_reschedule.py``)."""
import uuid
from datetime import date, datetime
from typing import List, Optional

from pydantic import BaseModel, Field

from app.schemas.booking import _Price


class VisitDayRescheduleRequest(BaseModel):
    new_scheduled_date: datetime = Field(description="The new start time of this visit day (ISO 8601; an offset is converted to UTC). The visit keeps its length.")
    request_id: Optional[str] = Field(None, max_length=64, description="A client-generated id (a UUID) for this tap. Sending the same id again returns the first result with already_rescheduled true and changes nothing.")
    accepted_total_kobo: Optional[int] = Field(None, ge=0, description="new_amount_kobo from the terms: the price the person saw. A series price never changes when a day moves, so this only guards against a stale screen (409 price_changed).")


class SeriesDayOut(BaseModel):
    id: uuid.UUID = Field(description="The visit day's id: use it in the reschedule URLs. Stable when days are renumbered; day_index is not.")
    day_index: int = Field(description="1-based order of the days. Open days are renumbered in date order when one moves, so do not store it.")
    day_date: date = Field(description="The local calendar date of the visit")
    starts_at: datetime
    ends_at: datetime
    status: str = Field(description="scheduled, in_progress, completed, missed or cancelled")
    can_reschedule: bool = Field(description="Whether this day can be moved right now. Hide the button when false; the server decides again when they confirm.")
    reason: Optional[str] = Field(None, description="Why not: booking_already_cancelled, booking_not_reschedulable, booking_unpaid, series_not_staffed, visit_day_not_reschedulable, reschedule_window_closed or reschedule_limit_reached")
    message: Optional[str] = None
    reschedules_used: int
    reschedules_left: int


class SeriesDaysResponse(BaseModel):
    booking_id: uuid.UUID
    booking_code: str
    status: str
    free_hours: int
    reschedules_allowed_per_day: int
    term_start: date = Field(description="The first date of the booking: a day can only move inside term_start to term_end")
    term_end: date
    caregiver_assigned: bool
    earliest_new_time: datetime = Field(description="The earliest start a day may move to (now plus the free window, exclusive)")
    latest_new_time: datetime = Field(description="The latest start a day may move to (now plus the maximum days ahead, inclusive; also never past term_end)")
    as_of: datetime
    visit_days: List[SeriesDayOut]


class SeriesDayRef(BaseModel):
    id: uuid.UUID
    day_index: int
    day_date: date
    starts_at: datetime
    ends_at: datetime
    status: str


class VisitDayTermsResponse(BaseModel):
    booking_id: uuid.UUID
    booking_code: str
    visit_day: SeriesDayRef
    can_reschedule: bool
    reason: Optional[str] = Field(None, description="Why not; the same codes as the days list")
    message: Optional[str] = None
    free_hours: int
    reschedules_used: int = Field(description="Reschedules already made of THIS day")
    reschedules_allowed: int
    reschedules_left: int
    term_start: date
    term_end: date
    earliest_new_time: datetime
    latest_new_time: datetime
    caregiver_assigned: bool
    price: Optional[_Price] = Field(None, description="Always unchanged for a series: paid and new are the series total, the difference is 0, handling none")
    new_time_ok: Optional[bool] = Field(None, description="Only when new_scheduled_date was sent. The caregiver's own visits are not checked here, only when the person confirms")
    new_time_reason: Optional[str] = Field(None, description="same_time, new_time_too_soon, new_time_too_far, new_time_outside_series, or another_visit_that_day. caregiver_unavailable is only ever answered when the person confirms (POST), never here")
    new_time_message: Optional[str] = None
    as_of: datetime


class VisitDayRescheduleResponse(BaseModel):
    booking_id: uuid.UUID
    booking_code: str
    status: str
    already_rescheduled: bool = Field(description="True when this repeated a move already made: nothing changed and the first result is returned again")
    visit_day: SeriesDayRef = Field(description="The day as it is now (its day_index may have changed)")
    previous_starts_at: datetime
    reschedules_used: int
    reschedules_left: int
    caregiver_kept: bool = Field(description="Always true: the caregiver stays on the series and is told")
    price: _Price

"""Vitals are recorded by a caregiver (a patient only reads them), so tests that need a reading to exist
write it as the caregiver who is on a visit with that patient."""

from sqlalchemy.orm import object_session

from app.db.models.booking import BookingStatus
from app.tests.factories import auth_headers, make_booking, make_caregiver

_VISITING = {}


def visiting_caregiver(patient):
    """A caregiver with an in-progress visit with `patient` (made once per patient), allowed to write vitals."""
    if patient.id not in _VISITING:
        db = object_session(patient)
        caregiver = make_caregiver(db)
        make_booking(db, patient, caregiver, status=BookingStatus.IN_PROGRESS)
        _VISITING[patient.id] = caregiver
    return _VISITING[patient.id]


def caregiver_headers(patient):
    return auth_headers(visiting_caregiver(patient).user)

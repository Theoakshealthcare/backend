import uuid
from datetime import datetime
from sqlalchemy import Column, DateTime, String, Float, ForeignKey, Enum, Index, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from app.db.base import Base
import enum
from app.core.security import encrypt, decrypt

class VitalSource(enum.Enum):
    manual = "manual"
    wearable = "wearable"

class PatientVital(Base):
    __tablename__ = "patient_vitals"
    __table_args__ = (
        # An offline retry carries the same client_entry_id: one reading per (recorder, id), so a replay never duplicates it.
        Index("uq_patient_vitals_client_entry", "recorded_by_user_id", "client_entry_id", unique=True,
              postgresql_where=text("client_entry_id IS NOT NULL")),
        # A reading is superseded at most once: two corrections of the same reading cannot both be saved (migration 0042).
        Index("uq_patient_vitals_corrects", "corrects_vital_id", unique=True, postgresql_where=text("corrects_vital_id IS NOT NULL")),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_id = Column(UUID(as_uuid=True), ForeignKey("patients.id"), nullable=False)
    recorded_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    source = Column(Enum(VitalSource), nullable=False, default=VitalSource.manual)
    vital_type = Column(String, nullable=False)  # e.g., blood_pressure, heart_rate, temperature
    _value = Column("value", String, nullable=False)
    unit = Column(String, nullable=True)
    recorded_at = Column(DateTime, default=datetime.utcnow)
    _notes = Column("notes", String, nullable=True)
    # The server's clock when the row was saved: authoritative, and the one a late offline sync cannot move.
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=text("(now() at time zone 'utc')"))
    client_entry_id = Column(UUID(as_uuid=True), nullable=True)  # the phone's idempotency key (offline retries)
    client_created_at = Column(DateTime, nullable=True)  # the phone's clock when the reading was written (audit only)
    # A correction is a NEW reading that points at the one it supersedes; the earlier reading stays on the record, unchanged.
    corrects_vital_id = Column(UUID(as_uuid=True), ForeignKey("patient_vitals.id"), nullable=True)

    patient = relationship("Patient", backref="vitals")
    recorder = relationship("User")

    @property
    def value(self):
        try:
            return decrypt(self._value)
        except Exception:
            return self._value  # fallback for legacy/plaintext

    @value.setter
    def value(self, val):
        self._value = encrypt(val)

    @property
    def notes(self):
        if self._notes is None:
            return None
        try:
            return decrypt(self._notes)
        except Exception:
            return self._notes

    @notes.setter
    def notes(self, val):
        if val is None:
            self._notes = None
        else:
            self._notes = encrypt(val) 
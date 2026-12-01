import uuid
from datetime import datetime
from sqlalchemy import BigInteger, CheckConstraint, Column, Identity, String, Integer, DateTime, ForeignKey, Boolean, Text, Index, event, text
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import relationship
from app.db.base import Base
from app.core.security import encrypt, decrypt
import json

class FallGuardQuestion(Base):
    """The superseded 24-question screener (v1). FallGuard v2.0 reads its questionnaire from versioned JSON
    (``app/services/fallguard_data``), so nothing reads or writes this table any more. It stays until a later contract
    migration drops it (the handover PDF allows no destructive migration during the pilot)."""
    __tablename__ = "fallguard_questions"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    question = Column(Text, nullable=False)
    options = Column(Text, nullable=False)  # JSON string: [{"text": ..., "score": ...}, ...]
    order = Column(Integer, nullable=False)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class FallGuardAssessment(Base):
    __tablename__ = "fallguard_assessments"
    __table_args__ = (
        # One stored result per (patient, Idempotency-Key): a retry of a submit returns the first result (migration 0045).
        Index("uq_fallguard_assessments_idempotency", "patient_id", "idempotency_key", unique=True,
              postgresql_where=text("idempotency_key IS NOT NULL")),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_id = Column(UUID(as_uuid=True), ForeignKey("patients.id"), nullable=False)
    # v2.0: the Part B points total; NULL for an under-60 result (no score, no tier). v1 rows keep their old total.
    total_score = Column(Integer, nullable=True)
    # v2.0 result columns. NULL on v1 rows. Immutable once written (SR-8): trigger ``trg_fallguard_result_immutable``.
    questionnaire_version = Column(String(20), nullable=True)
    algorithm_version = Column(String(20), nullable=True)
    content_version = Column(String(20), nullable=True)
    eligible = Column(Boolean, nullable=True)
    gate_tier = Column(String(16), nullable=True)
    score_tier = Column(String(16), nullable=True)
    final_tier = Column(String(16), nullable=True)
    urgent = Column(Boolean, nullable=True)
    incomplete = Column(Boolean, nullable=True)
    # Sealed JSON (Fernet): the answers as scored, and the full scoring output with its recommendations.
    answers_encrypted = Column(Text, nullable=True)
    result_encrypted = Column(Text, nullable=True)
    ai_summary_encrypted = Column(Text, nullable=True)
    ai_recommendations_encrypted = Column(Text, nullable=True)
    # ``Idempotency-Key`` of the submit that stored this row, and a SHA-256 of what that request said (answers and the date of
    # birth it carried), so the same key with a different body is refused instead of returning an unrelated result.
    idempotency_key = Column(String(128), nullable=True)
    request_hash = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    answers = relationship("FallGuardAnswer", back_populates="assessment")
    # A clinician's reviews of the tier, oldest first (the last one stands). The result above is never edited: see FallGuardOverride.
    overrides = relationship("FallGuardOverride", order_by="FallGuardOverride.seq", viewonly=True)

    @property
    def answers_json(self):
        return json.loads(decrypt(self.answers_encrypted)) if self.answers_encrypted else None

    @answers_json.setter
    def answers_json(self, value):
        self.answers_encrypted = encrypt(json.dumps(value)) if value is not None else None

    @property
    def result_json(self):
        return json.loads(decrypt(self.result_encrypted)) if self.result_encrypted else None

    @result_json.setter
    def result_json(self, value):
        self.result_encrypted = encrypt(json.dumps(value)) if value is not None else None

    @property
    def ai_summary(self):
        return decrypt(self.ai_summary_encrypted) if self.ai_summary_encrypted else None

    @ai_summary.setter
    def ai_summary(self, value):
        self.ai_summary_encrypted = encrypt(value) if value else None

    @property
    def ai_recommendations(self):
        if self.ai_recommendations_encrypted:
            decrypted = decrypt(self.ai_recommendations_encrypted)
            try:
                return json.loads(decrypted)
            except Exception:
                return decrypted
        return None

    @ai_recommendations.setter
    def ai_recommendations(self, value):
        if value is not None:
            self.ai_recommendations_encrypted = encrypt(json.dumps(value))
        else:
            self.ai_recommendations_encrypted = None

class FallGuardAnswer(Base):
    __tablename__ = "fallguard_answers"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    assessment_id = Column(UUID(as_uuid=True), ForeignKey("fallguard_assessments.id"), nullable=False)
    question_id = Column(UUID(as_uuid=True), ForeignKey("fallguard_questions.id"), nullable=False)
    answer_encrypted = Column(Text, nullable=False)
    score = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    assessment = relationship("FallGuardAssessment", back_populates="answers")
    question = relationship("FallGuardQuestion")

    @property
    def answer(self):
        return decrypt(self.answer_encrypted)

    @answer.setter
    def answer(self, value):
        self.answer_encrypted = encrypt(value)


FG_CONSENT_TYPES = ("SERVICE", "SHARING", "RESEARCH_TRAINING")
FG_CONSENT_GIVEN_BY = ("CLIENT", "FAMILY", "CARER", "NURSE")


class FallGuardConsent(Base):
    """One FallGuard consent decision (handover PDF section 9, ``fg_consent``). Append-only: withdrawing is a new row with
    ``granted = false``, never an edit, so the record of what the subject agreed to and when cannot be rewritten. The current
    answer for a subject and type is the latest row; the ORM refuses UPDATE and DELETE below and migration 0037 adds a trigger
    that refuses them for any client. This table is also the audit trail of consent changes (PDF section 14).

    No health data lives here. ``text_version`` is the version of the consent wording the subject saw; a row only counts while it
    matches the current version (a new version asks again). ``subject_id`` of the PDF is ``patient_id`` here, like every other
    FallGuard table."""
    __tablename__ = "fg_consent"
    __table_args__ = (
        CheckConstraint("consent_type IN ('SERVICE', 'SHARING', 'RESEARCH_TRAINING')", name="ck_fg_consent_type"),
        CheckConstraint("given_by_role IN ('CLIENT', 'FAMILY', 'CARER', 'NURSE')", name="ck_fg_consent_given_by_role"),
        Index("ix_fg_consent_patient_type_recorded", "patient_id", "consent_type", "recorded_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_id = Column(UUID(as_uuid=True), ForeignKey("patients.id"), nullable=False)
    consent_type = Column(String, nullable=False)
    granted = Column(Boolean, nullable=False)
    text_version = Column(String, nullable=False)
    given_by_role = Column(String, nullable=False)
    # True when someone other than the subject answered and ticked the proxy line ("I am answering for someone else").
    proxy_attested = Column(Boolean, nullable=False, default=False, server_default="false")
    # The signed-in account that sent the decision (the subject's own account today).
    recorded_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    # The retention period (years) the text showed, so the record says exactly what was agreed. NULL for SHARING and RESEARCH.
    retention_years = Column(Integer, nullable=True)
    recorded_at = Column(DateTime, nullable=False, default=datetime.utcnow)


@event.listens_for(FallGuardConsent, "before_update")
def _refuse_consent_update(mapper, connection, target):
    raise RuntimeError("fg_consent is append-only")


@event.listens_for(FallGuardConsent, "before_delete")
def _refuse_consent_delete(mapper, connection, target):
    raise RuntimeError("fg_consent is append-only")


FG_RED_FLAG_ACTIONS = ("CALL_TAPPED", "CARER_ALERTED", "DISMISSED")


class FallGuardRedFlagEvent(Base):
    """One display of the red-flag outcome (handover PDF section 6 and 9, ``fg_red_flag_event``): when, which of R1 to R7 were yes
    (item ids only), whether it was Urgent, and what the person did. No answer text, no free text, no date of birth. The app queues
    these offline and sends them later, so ``client_event_id`` makes a retry harmless and ``occurred_at`` is the moment on the
    phone when the server can believe it (``recorded_at`` is always the server's)."""
    __tablename__ = "fg_red_flag_event"
    __table_args__ = (
        CheckConstraint("action IS NULL OR action IN ('CALL_TAPPED', 'CARER_ALERTED', 'DISMISSED')",
                        name="ck_fg_red_flag_event_action"),
        Index("uq_fg_red_flag_event_client", "patient_id", "client_event_id", unique=True,
              postgresql_where=text("client_event_id IS NOT NULL")),
        Index("ix_fg_red_flag_event_patient_occurred", "patient_id", "occurred_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_id = Column(UUID(as_uuid=True), ForeignKey("patients.id"), nullable=False)
    client_event_id = Column(UUID(as_uuid=True), nullable=True)
    triggered = Column(ARRAY(String), nullable=False)
    urgent = Column(Boolean, nullable=False)
    prompt_attention = Column(Boolean, nullable=False, default=False, server_default="false")
    action = Column(String, nullable=True)
    occurred_at = Column(DateTime, nullable=False)
    recorded_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class FallGuardDraft(Base):
    """The in-progress assessment of one patient (at most one: ``patient_id`` is unique), saved after every answer so a phone swap
    or a reinstall does not lose it. The answers are sealed (Fernet) like a stored result and deleted on submit, on discard, and
    ``expires_at`` (30 days after the last save, PDF section 17) by the purge. Nothing is scored here."""
    __tablename__ = "fg_assessment_draft"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_id = Column(UUID(as_uuid=True), ForeignKey("patients.id"), nullable=False, unique=True)
    questionnaire_version = Column(String(20), nullable=False)
    draft_encrypted = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False, index=True)

    @property
    def draft_json(self):
        return json.loads(decrypt(self.draft_encrypted))

    @draft_json.setter
    def draft_json(self, value):
        self.draft_encrypted = encrypt(json.dumps(value))


FG_CARER_ALERT_OUTCOMES = ("SENT", "NOT_DELIVERED", "NO_CARER")


class FallGuardCarerAlert(Base):
    """The record of every 'Alert my carer' that got past the consent check: append-only (ORM and trigger refuse UPDATE and DELETE),
    so it is both the rate-limit ledger and the audit trail of who was told and when. It holds ids, counts and times only: the
    message sent is fixed and generic, and no health detail is stored here. ``SENT`` means the push provider accepted at least one
    message; ``NOT_DELIVERED`` means carers were found but nothing was accepted (no device, provider down), which does not use up
    the 5-minute allowance; ``NO_CARER`` means the patient has no current or next booking with a carer."""
    __tablename__ = "fg_carer_alert"
    __table_args__ = (
        CheckConstraint("outcome IN ('SENT', 'NOT_DELIVERED', 'NO_CARER')", name="ck_fg_carer_alert_outcome"),
        Index("uq_fg_carer_alert_idempotency", "patient_id", "idempotency_key", unique=True,
              postgresql_where=text("idempotency_key IS NOT NULL AND outcome = 'SENT'")),
        Index("ix_fg_carer_alert_patient_requested", "patient_id", "requested_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_id = Column(UUID(as_uuid=True), ForeignKey("patients.id"), nullable=False)
    outcome = Column(String, nullable=False)
    idempotency_key = Column(String(128), nullable=True)
    red_flag_event_id = Column(UUID(as_uuid=True), ForeignKey("fg_red_flag_event.id"), nullable=True)
    booking_ids = Column(ARRAY(UUID(as_uuid=True)), nullable=False)
    recipient_user_ids = Column(ARRAY(UUID(as_uuid=True)), nullable=False)
    delivered_count = Column(Integer, nullable=False, default=0, server_default="0")
    requested_at = Column(DateTime, nullable=False, default=datetime.utcnow)


@event.listens_for(FallGuardCarerAlert, "before_update")
def _refuse_alert_update(mapper, connection, target):
    raise RuntimeError("fg_carer_alert is append-only")


@event.listens_for(FallGuardCarerAlert, "before_delete")
def _refuse_alert_delete(mapper, connection, target):
    raise RuntimeError("fg_carer_alert is append-only")


class FallGuardAuditLog(Base):
    """The FallGuard audit trail (handover PDF section 9 ``fg_audit_log`` and section 14: every export is audited). Append-only: the ORM
    and a trigger (migration 0047) refuse UPDATE and DELETE. Ids and an action word only: never a name, an answer or a tier.
    ``object_id`` is the id of the thing acted on (an assessment, for an export)."""
    __tablename__ = "fg_audit_log"
    __table_args__ = (Index("ix_fg_audit_log_subject_occurred", "subject_id", "occurred_at"),)

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    actor_id = Column(UUID(as_uuid=True), nullable=True)
    actor_role = Column(String, nullable=True)
    action = Column(String, nullable=False)
    object_type = Column(String, nullable=False)
    object_id = Column(String, nullable=False)
    subject_id = Column(UUID(as_uuid=True), nullable=True)
    occurred_at = Column(DateTime, nullable=False, default=datetime.utcnow)


@event.listens_for(FallGuardAuditLog, "before_update")
def _refuse_audit_update(mapper, connection, target):
    raise RuntimeError("fg_audit_log is append-only")


@event.listens_for(FallGuardAuditLog, "before_delete")
def _refuse_audit_delete(mapper, connection, target):
    raise RuntimeError("fg_audit_log is append-only")


FG_OVERRIDE_TIERS = ("LOW", "INTERMEDIATE", "HIGH")
FG_OVERRIDE_REASONS = (
    "RECENT_FALL_NOT_CAPTURED", "COGNITIVE_IMPAIRMENT_AFFECTED_ANSWERS", "INFORMANT_DISAGREES", "SCORE_UNDERSTATED_RISK",
    "SCORE_OVERSTATED_RISK", "OBJECTIVE_TEST_FINDINGS", "OTHER",
)


class FallGuardOverride(Base):
    """A clinician's review of a result's tier (handover PDF rule 14, SR-9, ``fg_override``). The stored result is never edited
    (SR-8): an override is a separate record, and the latest one for an assessment is the tier shown. A second override supersedes
    the first by being newer; nothing is deleted, so the history of who changed what stays whole.

    Append-only: the ORM refuses UPDATE and DELETE, and migration 0049 adds a trigger that refuses DELETE and any UPDATE except to
    ``note_encrypted`` (the two things that must touch it: key rotation, and erasure of the person's free text, which sets it NULL).
    ``note_encrypted`` is the clinician's note, sealed (Fernet) like the answers: shown to clinicians and admins, never to the patient.
    ``lowered_below_gate`` is always false: a review may not go under the floor the safety gate set (a CHECK enforces it)."""
    __tablename__ = "fg_override"
    __table_args__ = (
        CheckConstraint("new_tier IN ('LOW', 'INTERMEDIATE', 'HIGH')", name="ck_fg_override_new_tier"),
        CheckConstraint(
            "reason_code IN ('RECENT_FALL_NOT_CAPTURED', 'COGNITIVE_IMPAIRMENT_AFFECTED_ANSWERS', 'INFORMANT_DISAGREES', "
            "'SCORE_UNDERSTATED_RISK', 'SCORE_OVERSTATED_RISK', 'OBJECTIVE_TEST_FINDINGS', 'OTHER')", name="ck_fg_override_reason_code"),
        CheckConstraint("lowered_below_gate = false", name="ck_fg_override_never_below_gate"),
        Index("ix_fg_override_assessment_seq", "assessment_id", "seq"),
        Index("uq_fg_override_idempotency", "assessment_id", "clinician_id", "idempotency_key", unique=True,
              postgresql_where=text("idempotency_key IS NOT NULL")),
        Index("ix_fg_override_clinician_created", "clinician_id", "created_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Strictly increasing: orders the overrides of one assessment (two in the same microsecond still have an order).
    seq = Column(BigInteger, Identity(always=True), nullable=False, unique=True)
    assessment_id = Column(UUID(as_uuid=True), ForeignKey("fallguard_assessments.id"), nullable=False)
    patient_id = Column(UUID(as_uuid=True), ForeignKey("patients.id"), nullable=False)
    clinician_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)  # the clinician's account (the audit actor)
    clinician_role = Column(String, nullable=False)  # nurse, physiotherapist or doctor: the capacity they acted in
    original_tier = Column(String, nullable=False)  # the stored final_tier of the result
    previous_tier = Column(String, nullable=False)  # the tier shown just before this review (the original, or an earlier override)
    gate_tier = Column(String, nullable=False)  # the floor the safety gate set
    new_tier = Column(String, nullable=False)
    reason_code = Column(String, nullable=False)
    note_encrypted = Column(Text, nullable=True)  # NULL only after the person's data was erased
    idempotency_key = Column(String(128), nullable=True)  # the clinician's retry key: one review per (assessment, clinician, key)
    lowered_below_gate = Column(Boolean, nullable=False, default=False, server_default="false")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    @property
    def note(self):
        return decrypt(self.note_encrypted) if self.note_encrypted else None

    @note.setter
    def note(self, value):
        self.note_encrypted = encrypt(value) if value else None


@event.listens_for(FallGuardOverride, "before_update")
def _refuse_override_update(mapper, connection, target):
    raise RuntimeError("fg_override is append-only")


@event.listens_for(FallGuardOverride, "before_delete")
def _refuse_override_delete(mapper, connection, target):
    raise RuntimeError("fg_override is append-only")

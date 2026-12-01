"""POST /fallguard/alert-carer: 'Alert my carer' (handover PDF section 6), guarded by an active SHARING consent.

Pins: the consent guard cannot be skipped, only the carers on the current or next booking are told, the message is fixed and
generic, one SENT alert per 5 minutes, an honest answer when nothing was delivered, an idempotent retry, and an append-only record.
"""

import logging
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.clock import utcnow
from app.core.config import settings
from app.db.models.booking import BookingStatus
from app.db.models.care import CareRecipient, CareRelationship
from app.db.models.fallguard import FallGuardCarerAlert, FallGuardConsent
from app.db.models.push_token import PushToken
from app.services import fallguard_carer_alert
from app.services.fallguard_carer_alert import CarerAlertService
from app.tests.factories import auth_headers, grant_fallguard_consent, make_booking, make_caregiver, make_patient
from app.tests.fakes import expo  # noqa: F401  (fixture)

URL = "/api/v1/fallguard/alert-carer"
A = BookingStatus


def _token(db, user):
    token = f"ExponentPushToken[{uuid.uuid4().hex}]"
    db.add(PushToken(user_id=user.id, token=token, platform="android"))
    db.commit()
    return token


@pytest.fixture
def patient(db):
    p = make_patient(db, full_name="Ada Okafor")
    grant_fallguard_consent(db, p, "SERVICE", "SHARING")
    return p


@pytest.fixture
def carer(db):
    cg = make_caregiver(db)
    _token(db, cg.user)
    return cg


def send(client, user, body=None, **headers):
    return client.post(URL, json=body, headers={**auth_headers(user), **headers}) if body is not None else \
        client.post(URL, headers={**auth_headers(user), **headers})


def records(db, patient):
    db.expire_all()
    return db.query(FallGuardCarerAlert).filter(FallGuardCarerAlert.patient_id == patient.id).order_by(
        FallGuardCarerAlert.requested_at).all()


def booked(db, patient, carer, status, start_in=timedelta(hours=-1), hours=4, **extra):
    start = utcnow() + start_in
    return make_booking(db, patient, carer, status=status, scheduled_date=start,
                        scheduled_end_date=start + timedelta(hours=hours), **extra)


# --- the consent guard ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("setup,reason", [("none", "missing"), ("withdrawn", "withdrawn"), ("outdated", "outdated")])
def test_without_an_active_sharing_consent_nothing_is_looked_up_sent_or_recorded(client, db, expo, carer, setup, reason):  # noqa: F811
    p = make_patient(db)
    grant_fallguard_consent(db, p, "SERVICE")  # SERVICE is not SHARING
    if setup == "withdrawn":
        grant_fallguard_consent(db, p, "SHARING")
        db.add(FallGuardConsent(patient_id=p.id, consent_type="SHARING", granted=False, text_version="x", given_by_role="CLIENT"))
        db.commit()
    elif setup == "outdated":
        db.add(FallGuardConsent(patient_id=p.id, consent_type="SHARING", granted=True, text_version="old", given_by_role="CLIENT"))
        db.commit()
    booked(db, p, carer, A.IN_PROGRESS)
    r = send(client, p.user)
    assert r.status_code == 403, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "fallguard_consent_required" and detail["fields"]["consent_type"] == "SHARING"
    assert detail["fields"]["reason"] == reason
    assert expo.messages == [] and records(db, p) == []


def test_the_guard_lives_in_the_service_so_a_caller_cannot_skip_it(db, carer):
    p = make_patient(db)
    booked(db, p, carer, A.IN_PROGRESS)
    from app.services.fallguard_errors import FallGuardSubmissionError
    with pytest.raises(FallGuardSubmissionError) as err:
        CarerAlertService(db).alert(p)
    assert err.value.http_status == 403 and err.value.code == "fallguard_consent_required"


def test_the_service_consent_alone_does_not_open_sharing(client, db, expo, carer):  # noqa: F811
    p = make_patient(db)
    grant_fallguard_consent(db, p, "SERVICE", "RESEARCH_TRAINING")
    booked(db, p, carer, A.IN_PROGRESS)
    assert send(client, p.user).status_code == 403 and expo.messages == []


def test_only_a_patient_may_send(client, db, carer):
    assert send(client, carer.user).status_code in (401, 403)
    assert client.post(URL).status_code in (401, 403)


# --- who is told -----------------------------------------------------------------------------------------------------------------

def test_the_carer_on_a_booking_in_progress_gets_one_generic_push(client, db, expo, patient, carer):  # noqa: F811
    b = booked(db, patient, carer, A.IN_PROGRESS)
    r = send(client, patient.user)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "SENT" and body["carers_notified"] == 1 and body["delivered"] is True and body["replayed"] is False
    assert len(expo.messages) == 1
    msg = expo.messages[0]
    assert msg["body"] == "Please check on Ada now." and msg["title"] == "Oakly"
    assert msg["data"] == {"type": "check_in_request", "booking_id": str(b.id)}
    sent = (msg["title"] + msg["body"] + str(msg["data"])).lower()
    for word in ("fall", "red", "urgent", "tier", "risk", "okafor", "high"):
        assert word not in sent


def test_en_route_and_an_accepted_booking_whose_window_covers_now_count_as_current(client, db, expo, patient, carer):  # noqa: F811
    booked(db, patient, carer, A.ACCEPTED, start_in=timedelta(minutes=-30))
    assert send(client, patient.user).status_code == 200 and len(expo.messages) == 1


def test_with_no_current_booking_the_next_one_is_used_and_the_current_one_wins(client, db, expo, patient, carer):  # noqa: F811
    later = make_caregiver(db)
    _token(db, later.user)
    booked(db, patient, later, A.ACCEPTED, start_in=timedelta(hours=30))
    booked(db, patient, carer, A.ACCEPTED, start_in=timedelta(hours=5))  # earlier, so it is "next"
    assert send(client, patient.user).status_code == 200
    assert [m["to"] for m in expo.messages] == [t for (t,) in db.query(PushToken.token).filter(PushToken.user_id == carer.user_id)]
    # a carer on a booking in progress now is current, and "next" is then not used
    expo.batches.clear()
    current = make_caregiver(db)
    tok = _token(db, current.user)
    booked(db, patient, current, A.IN_PROGRESS)
    assert fallguard_carer_alert.carer_bookings(db, patient, utcnow())[0].caregiver_id == current.id
    assert tok  # (the rate limit stops a second send here; the selection is what this part pins)


def test_two_bookings_starting_together_alert_both_carers(client, db, expo, patient, carer):  # noqa: F811
    other = make_caregiver(db)
    _token(db, other.user)
    start = timedelta(hours=3)
    booked(db, patient, carer, A.ACCEPTED, start_in=start)
    b2 = make_booking(db, patient, other, status=A.ACCEPTED, scheduled_date=utcnow() + start,
                      scheduled_end_date=utcnow() + start + timedelta(hours=2))
    assert b2.caregiver_id == other.id
    # same start time to the microsecond is what "together" means: align them
    db.query(type(b2)).filter(type(b2).id == b2.id).update({"scheduled_date": db.query(type(b2)).filter(
        type(b2).caregiver_id == carer.id).first().scheduled_date})
    db.commit()
    r = send(client, patient.user)
    assert r.json()["carers_notified"] == 2 and len(expo.messages) == 2


@pytest.mark.parametrize("make", [
    lambda db, p, c: booked(db, p, c, A.ACCEPTED, start_in=timedelta(hours=72)),  # beyond the 48 h horizon
    lambda db, p, c: booked(db, p, c, A.COMPLETED, start_in=timedelta(hours=-6)),
    lambda db, p, c: booked(db, p, c, A.CANCELLED, start_in=timedelta(hours=-1)),
    lambda db, p, c: booked(db, p, c, A.PENDING, start_in=timedelta(hours=2)),  # nobody accepted yet
    lambda db, p, c: booked(db, p, None, A.IN_PROGRESS),  # a booking with no carer on it
])
def test_no_carer_to_tell_is_a_clear_409_and_is_recorded(client, db, expo, patient, carer, make):  # noqa: F811
    make(db, patient, carer)
    r = send(client, patient.user)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "fallguard_no_carer_booking", r.text
    assert "emergency number" in r.json()["detail"]["message"]
    assert expo.messages == []
    assert [x.outcome for x in records(db, patient)] == ["NO_CARER"]


def test_nobody_else_is_ever_told(client, db, expo, patient, carer):  # noqa: F811
    stranger = make_patient(db)
    booked(db, stranger, make_caregiver(db), A.IN_PROGRESS)  # another patient's carer
    family = make_patient(db)
    recipient = CareRecipient(full_name="Family", created_by_user_id=patient.user_id)
    db.add(recipient)
    db.flush()
    db.add(CareRelationship(contact_user_id=family.user_id, recipient_id=recipient.id, role="family", clinical_access=True))
    db.commit()
    _token(db, family.user)
    assert send(client, patient.user).status_code == 409 and expo.messages == []  # no booking of the patient's own


def test_a_visit_booked_for_a_relative_is_not_the_patients_visit(client, db, expo, patient, carer):  # noqa: F811
    relative = CareRecipient(full_name="Their Mother", created_by_user_id=patient.user_id)
    db.add(relative)
    db.commit()
    booked(db, patient, carer, A.IN_PROGRESS, care_recipient_id=relative.id)
    assert send(client, patient.user).status_code == 409 and expo.messages == []


@pytest.mark.parametrize("who", ["mother", "Father", "someone else"])
def test_an_app_booking_made_for_a_relative_is_not_the_patients_visit(client, db, expo, patient, carer, who):  # noqa: F811
    # App bookings leave care_recipient_id empty and say who the visit is for in booking_for.
    booked(db, patient, carer, A.IN_PROGRESS, booking_for=who)
    assert send(client, patient.user).status_code == 409 and expo.messages == []


def test_booking_for_myself_is_matched_case_insensitively(client, db, expo, patient, carer):  # noqa: F811
    booked(db, patient, carer, A.IN_PROGRESS, booking_for=" Myself ")  # the app sends "Myself", WhatsApp "myself"
    assert send(client, patient.user).status_code == 200


def test_a_visit_for_the_patients_own_recipient_row_counts(client, db, expo, patient, carer):  # noqa: F811
    me = CareRecipient(full_name="Ada Okafor", created_by_user_id=patient.user_id)
    db.add(me)
    db.flush()
    db.add(CareRelationship(contact_user_id=patient.user_id, recipient_id=me.id, role="self", clinical_access=True))
    db.commit()
    booked(db, patient, carer, A.IN_PROGRESS, care_recipient_id=me.id)
    assert send(client, patient.user).status_code == 200


def test_a_suspended_carer_is_not_told(client, db, expo, patient):  # noqa: F811
    cg = make_caregiver(db, approved=False)
    _token(db, cg.user)
    booked(db, patient, cg, A.IN_PROGRESS)
    assert send(client, patient.user).status_code == 409 and expo.messages == []


# --- delivery honesty, rate limit, idempotency -----------------------------------------------------------------------------------

def test_a_carer_with_no_device_is_not_delivered_and_does_not_use_up_the_allowance(client, db, expo, patient):  # noqa: F811
    cg = make_caregiver(db)  # no push token registered
    booked(db, patient, cg, A.IN_PROGRESS)
    r = send(client, patient.user)
    assert r.status_code == 502 and r.json()["detail"]["code"] == "fallguard_alert_not_delivered"
    assert [x.outcome for x in records(db, patient)] == ["NOT_DELIVERED"]
    _token(db, cg.user)  # the carer opens the app; the patient tries again straight away
    again = send(client, patient.user)
    assert again.status_code == 200 and again.json()["status"] == "SENT"


def test_the_push_provider_being_down_is_not_delivered_too(client, db, expo, patient, carer):  # noqa: F811
    expo.status_code = 500
    booked(db, patient, carer, A.IN_PROGRESS)
    r = send(client, patient.user)
    assert r.status_code == 502 and records(db, patient)[0].outcome == "NOT_DELIVERED"


def test_a_dead_device_token_is_pruned_and_the_answer_is_still_honest(client, db, expo, patient):  # noqa: F811
    cg = make_caregiver(db)
    token = _token(db, cg.user)
    expo.not_registered.add(token)
    booked(db, patient, cg, A.IN_PROGRESS)
    r = send(client, patient.user)
    assert r.status_code == 502 and records(db, patient)[0].outcome == "NOT_DELIVERED"
    assert db.query(PushToken).filter(PushToken.token == token).count() == 0  # the push service pruned it on its own session


def test_a_second_alert_within_five_minutes_is_429_with_a_wait_time(client, db, expo, patient, carer):  # noqa: F811
    booked(db, patient, carer, A.IN_PROGRESS)
    assert send(client, patient.user).status_code == 200
    r = send(client, patient.user)
    assert r.status_code == 429
    detail = r.json()["detail"]
    assert detail["code"] == "fallguard_alert_rate_limited" and 1 <= detail["fields"]["retry_after_seconds"] <= 301
    assert r.headers["Retry-After"] == str(detail["fields"]["retry_after_seconds"])
    assert len(expo.messages) == 1  # nothing was sent the second time


def test_after_the_interval_another_alert_goes_out(client, db, expo, patient, carer):  # noqa: F811
    booked(db, patient, carer, A.IN_PROGRESS)
    assert send(client, patient.user).status_code == 200
    # the append-only record cannot be edited, so move the clock instead
    from app.core import clock
    later = utcnow() + timedelta(minutes=settings.FALLGUARD_CARER_ALERT_MIN_INTERVAL_MINUTES, seconds=5)
    import app.services.fallguard_carer_alert as mod
    original = mod.utcnow
    mod.utcnow = lambda: later
    try:
        assert send(client, patient.user).status_code == 200
    finally:
        mod.utcnow = original
    assert clock and len(expo.messages) == 2


def test_the_hourly_attempt_cap_stops_a_stuck_client(client, db, expo, patient, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "FALLGUARD_CARER_ALERT_MAX_ATTEMPTS_PER_HOUR", 3)
    for _ in range(3):
        assert send(client, patient.user).status_code == 409  # no carer: each attempt is recorded
    r = send(client, patient.user)
    assert r.status_code == 429 and r.json()["detail"]["fields"]["retry_after_seconds"] == 3600


def test_a_retry_with_the_same_idempotency_key_sends_nothing_more(client, db, expo, patient, carer):  # noqa: F811
    booked(db, patient, carer, A.IN_PROGRESS)
    key = {"Idempotency-Key": "alert-" + uuid.uuid4().hex}
    first = send(client, patient.user, **key)
    again = send(client, patient.user, **key)
    assert first.status_code == 200 and again.status_code == 200
    assert again.json()["id"] == first.json()["id"] and again.json()["replayed"] is True and first.json()["replayed"] is False
    assert len(expo.messages) == 1 and len(records(db, patient)) == 1


def test_a_malformed_idempotency_key_is_refused_not_ignored(client, db, expo, patient, carer):  # noqa: F811
    booked(db, patient, carer, A.IN_PROGRESS)
    r = send(client, patient.user, **{"Idempotency-Key": "no"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "fallguard_invalid_idempotency_key" and expo.messages == []


def test_the_alert_can_point_at_the_red_flag_event_but_only_the_patients_own(client, db, expo, patient, carer):  # noqa: F811
    booked(db, patient, carer, A.IN_PROGRESS)
    ev = client.post("/api/v1/fallguard/red-flag-events", json={"triggered": ["R2"]}, headers=auth_headers(patient.user)).json()
    other = make_patient(db)
    other_ev = client.post("/api/v1/fallguard/red-flag-events", json={"triggered": ["R2"]}, headers=auth_headers(other.user)).json()
    missing = send(client, patient.user, {"red_flag_event_id": other_ev["id"]})
    assert missing.status_code == 404 and missing.json()["detail"]["code"] == "fallguard_red_flag_event_not_found"
    assert send(client, patient.user, {"red_flag_event_id": ev["id"]}).status_code == 200
    assert records(db, patient)[0].red_flag_event_id is not None and str(records(db, patient)[0].red_flag_event_id) == ev["id"]


# --- the record --------------------------------------------------------------------------------------------------------------------

def test_the_record_holds_ids_and_counts_only_and_cannot_be_changed(client, db, expo, patient, carer):  # noqa: F811
    b = booked(db, patient, carer, A.IN_PROGRESS)
    assert send(client, patient.user).status_code == 200
    row = records(db, patient)[0]
    assert row.booking_ids == [b.id] and row.recipient_user_ids == [carer.user_id] and row.delivered_count == 1
    assert {c.name for c in FallGuardCarerAlert.__table__.columns} == {
        "id", "patient_id", "outcome", "idempotency_key", "red_flag_event_id", "booking_ids", "recipient_user_ids",
        "delivered_count", "requested_at"}
    row.delivered_count = 5
    with pytest.raises(RuntimeError, match="append-only"):
        db.commit()
    db.rollback()
    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(text("UPDATE fg_carer_alert SET delivered_count = 9"))
    db.rollback()


def test_the_log_line_has_counts_and_no_names_or_ids(client, db, expo, patient, carer, caplog):  # noqa: F811
    booked(db, patient, carer, A.IN_PROGRESS)
    with caplog.at_level(logging.INFO):
        send(client, patient.user)
    lines = " ".join(r.getMessage() for r in caplog.records if "carer alert" in r.getMessage())
    assert "outcome=SENT carers=1 delivered=1" in lines
    assert "Ada" not in lines and str(patient.id) not in lines and str(carer.user_id) not in lines


def test_two_taps_at_once_send_one_alert(db, expo, patient, carer):  # noqa: F811
    import threading
    from app.db.models.patient import Patient
    from app.db.session import SessionLocal
    from app.services.fallguard_errors import FallGuardSubmissionError

    booked(db, patient, carer, A.IN_PROGRESS)
    results, barrier, pid = [None, None], threading.Barrier(2), patient.id

    def run(i):
        s = SessionLocal()
        try:
            barrier.wait()
            row, replayed = CarerAlertService(s).alert(s.get(Patient, pid))
            results[i] = row.outcome
        except FallGuardSubmissionError as exc:
            results[i] = exc.code
        finally:
            s.close()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["SENT", "fallguard_alert_rate_limited"], results
    assert len(expo.messages) == 1 and [r.outcome for r in records(db, patient)] == ["SENT"]

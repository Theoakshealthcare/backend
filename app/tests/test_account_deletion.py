"""DELETE /auth/profile: an erasure request handled as anonymisation.

PII is wiped, the account is closed, and the financial / consent / audit records stay. Active work
(bookings in flight, money owed) blocks it with a 409 that says what to do.
"""

import uuid
from datetime import datetime

import pytest
from sqlalchemy import select

from app.db.models.booking import Booking, BookingStatus, PaymentStatus
from app.db.models.care import CareRecipient, CareRelationship
from app.db.models.caregiver import (
    Caregiver, CaregiverBankAccount, CaregiverTransaction, CaregiverWallet,
)
from app.db.models.consent import Consent
from app.db.models.patient import Patient
from app.db.models.push_token import PushToken
from app.db.models.support import SupportConversation
from app.db.models.user import User
from app.db.models.whatsapp import WhatsAppContact, WhatsAppConversation
from app.tests.factories import (
    DEFAULT_PASSWORD, auth_headers, make_booking, make_caregiver, make_caregiver_wallet,
    make_patient, refresh_headers,
)
from app.tests.factories_whatsapp import make_contact
from app.tests.fake_meta import fake_paystack  # noqa: F401,F811  (fixture)

URL = "/api/v1/auth/profile"


def _add_history(db, caregiver, patient):
    """A completed visit, its earning, a consent and a support ticket for the caregiver's user."""
    booking = make_booking(db, patient, caregiver, status=BookingStatus.COMPLETED,
                           payment_status=PaymentStatus.PAID)
    db.add(CaregiverTransaction(caregiver_id=caregiver.id, type="earning", amount=3_000_000,
                                status="successful", reference=f"EARN_{uuid.uuid4().hex[:8]}"))
    db.add(Consent(subject_user_id=caregiver.user_id, granted_by_user_id=caregiver.user_id, type="terms",
                   decision="granted", policy_version="v1", channel="app"))
    db.commit()
    return booking


def _reload(db, model, pk):
    db.expire_all()
    return db.get(model, pk)


def test_delete_requires_auth(client):
    assert client.delete(URL).status_code == 401


def test_fresh_caregiver_is_erased(db, client):
    cg = make_caregiver(db, date_of_birth=datetime(1990, 1, 1).date(), address="5 Some Road",
                        emergency_contact_name="Next Of Kin", emergency_contact_phone="+2348000000000",
                        emergency_contact_address="6 Other Road")
    user_id, old_email = cg.user_id, cg.user.email
    cg.user.profile_image_url = None
    db.commit()

    r = client.delete(URL, headers=auth_headers(cg.user))
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"detail"}

    user = _reload(db, User, user_id)
    assert user.is_active is False
    assert user.full_name == "Deleted user"
    assert user.email != old_email and user.email.startswith("deleted+")
    assert user.phone_number is None
    cg = db.scalar(select(Caregiver).where(Caregiver.user_id == user_id))
    assert cg.full_name == "Deleted user" and cg.email == user.email and cg.phone_number is None
    for field in ("date_of_birth", "address", "emergency_contact_name", "emergency_contact_phone",
                  "emergency_contact_address"):
        assert getattr(cg, field) is None, field


def test_caregiver_with_history_keeps_the_records_and_loses_the_pii(db, client):
    cg = make_caregiver(db, address="5 Some Road")
    patient = make_patient(db)
    make_caregiver_wallet(db, cg, balance_kobo=0)
    booking = _add_history(db, cg, patient)
    ids = (cg.id, cg.user_id, booking.id)

    r = client.delete(URL, headers=auth_headers(cg.user))
    assert r.status_code == 200, r.text

    db.expire_all()
    assert db.get(Booking, ids[2]) is not None
    assert db.scalar(select(CaregiverTransaction).where(CaregiverTransaction.caregiver_id == ids[0])) is not None
    assert db.get(CaregiverWallet, db.scalar(select(CaregiverWallet.id))) is not None
    assert db.scalar(select(CaregiverBankAccount)) is None  # payout details are PII, the ledger is not
    grants = db.scalars(select(Consent).where(Consent.subject_user_id == ids[1], Consent.decision == "granted")).all()
    assert len(grants) == 1  # the original grant is untouched (append-only)
    withdrawals = db.scalars(select(Consent).where(Consent.subject_user_id == ids[1],
                                                   Consent.decision == "withdrawn")).all()
    assert withdrawals and all(w.granted_by_user_id == ids[1] and w.channel == "account_erasure"
                               for w in withdrawals)
    assert db.get(User, ids[1]).full_name == "Deleted user"
    assert db.scalar(select(Caregiver.address).where(Caregiver.id == ids[0])) is None


def test_transactions_keep_amounts_but_not_account_details(db, client):
    cg = make_caregiver(db)
    make_caregiver_wallet(db, cg, balance_kobo=0)
    db.add(CaregiverTransaction(caregiver_id=cg.id, type="withdrawal", amount=500_000, status="successful",
                                bank_name="Test Bank", account_number="0123456789", account_name="Real Name",
                                reference="WD_1"))
    db.commit()
    assert client.delete(URL, headers=auth_headers(cg.user)).status_code == 200
    db.expire_all()
    tx = db.scalar(select(CaregiverTransaction))
    assert tx.amount == 500_000 and tx.status == "successful" and tx.reference == "WD_1"
    assert tx.account_name is None
    assert tx.account_number == "******6789"


@pytest.mark.parametrize("status", [BookingStatus.ACCEPTED, BookingStatus.EN_ROUTE, BookingStatus.IN_PROGRESS])
def test_caregiver_with_an_active_booking_is_refused(db, client, status):
    cg = make_caregiver(db)
    make_booking(db, make_patient(db), cg, status=status)
    r = client.delete(URL, headers=auth_headers(cg.user))
    assert r.status_code == 409
    assert "booking" in r.json()["detail"].lower()
    db.expire_all()
    assert db.get(User, cg.user_id).is_active is True
    assert db.get(User, cg.user_id).full_name != "Deleted user"


def test_caregiver_with_a_positive_balance_is_refused(db, client):
    cg = make_caregiver(db)
    make_caregiver_wallet(db, cg, balance_kobo=250_000)
    r = client.delete(URL, headers=auth_headers(cg.user))
    assert r.status_code == 409
    assert "payout" in r.json()["detail"].lower()
    db.expire_all()
    assert db.get(User, cg.user_id).is_active is True


def test_caregiver_with_a_pending_withdrawal_is_refused(db, client):
    cg = make_caregiver(db)
    make_caregiver_wallet(db, cg, balance_kobo=0)
    db.add(CaregiverTransaction(caregiver_id=cg.id, type="withdrawal", amount=300_000, status="pending",
                                reference="WD_P"))
    db.commit()
    r = client.delete(URL, headers=auth_headers(cg.user))
    assert r.status_code == 409
    assert "payout" in r.json()["detail"].lower()
    db.expire_all()
    assert db.get(User, cg.user_id).is_active is True


def test_patient_with_an_active_paid_booking_is_refused(db, client):
    patient = make_patient(db)
    make_booking(db, patient, make_caregiver(db), status=BookingStatus.ACCEPTED,
                 payment_status=PaymentStatus.PAID)
    r = client.delete(URL, headers=auth_headers(patient.user))
    assert r.status_code == 409
    assert "cancel" in r.json()["detail"].lower()
    db.expire_all()
    assert db.get(User, patient.user_id).is_active is True


def test_patient_with_history_and_an_unpaid_booking_is_erased(db, client):
    patient = make_patient(db, address="1 Road", date_of_birth=datetime(1980, 5, 5).date(),
                           emergency_contact_name="Kin", allergies="penicillin")
    cg = make_caregiver(db)
    done = make_booking(db, patient, cg, status=BookingStatus.COMPLETED)
    unpaid = make_booking(db, patient, None, status=BookingStatus.PENDING, payment_status=PaymentStatus.PENDING)
    r = client.delete(URL, headers=auth_headers(patient.user))
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Booking, done.id) is not None and db.get(Booking, unpaid.id) is not None
    p = db.scalar(select(Patient).where(Patient.user_id == patient.user_id))
    assert p.full_name == "Deleted user" and p.phone_number is None and p.email.startswith("deleted+")
    for field in ("address", "date_of_birth", "emergency_contact_name", "allergies"):
        assert getattr(p, field) is None, field
    assert db.get(User, patient.user_id).is_active is False


def test_old_tokens_and_login_are_refused_after_deletion(db, client):
    cg = make_caregiver(db)
    email = cg.user.email
    access, refresh = auth_headers(cg.user), refresh_headers(cg.user)
    assert client.delete(URL, headers=access).status_code == 200

    assert client.get("/api/v1/auth/me", headers=access).status_code in (401, 403)
    assert client.delete(URL, headers=access).status_code in (401, 403)  # not a 500 on a repeat
    token = refresh["Authorization"].split()[1]
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": token}).status_code in (400, 401, 403)
    assert client.post("/api/v1/auth/login", data={"username": email, "password": DEFAULT_PASSWORD}
                       ).status_code in (400, 401)
    assert client.post("/api/v1/auth/login/mobile", json={"email_or_phone": email, "password": DEFAULT_PASSWORD}
                       ).status_code in (400, 401)


def test_the_same_email_can_register_again(db, client, sent_emails):
    cg = make_caregiver(db)
    email, phone = cg.user.email, cg.user.phone_number
    assert client.delete(URL, headers=auth_headers(cg.user)).status_code == 200
    r = client.post("/api/v1/auth/register", json={
        "email": email, "phone_number": phone, "full_name": "Back Again", "password": DEFAULT_PASSWORD,
        "user_type": "caregiver"})
    assert r.status_code == 200, r.text
    assert db.query(User).filter(User.email == email).count() == 1


def test_push_tokens_are_deleted(db, client):
    cg = make_caregiver(db)
    db.add(PushToken(user_id=cg.user_id, token=f"ExponentPushToken[{uuid.uuid4().hex}]", platform="android"))
    db.commit()
    assert client.delete(URL, headers=auth_headers(cg.user)).status_code == 200
    assert db.query(PushToken).filter(PushToken.user_id == cg.user_id).count() == 0


def test_profile_image_is_deleted_after_commit_and_a_cloudinary_failure_is_harmless(db, client, monkeypatch):
    from app.api.v1.endpoints import auth as auth_endpoint
    seen = {}

    def fake_delete(public_id):
        db.expire_all()
        seen["erased_when_called"] = db.get(User, cg.user_id).is_active is False  # the commit already happened
        seen["public_id"] = public_id
        raise RuntimeError("cloudinary is down")

    cg = make_caregiver(db)
    cg.user.profile_image_url = "https://res.cloudinary.com/demo/image/upload/v1/profile_images/abc123.jpg"
    db.commit()
    monkeypatch.setattr(auth_endpoint.cloudinary_service, "delete_image", fake_delete)
    r = client.delete(URL, headers=auth_headers(cg.user))
    assert r.status_code == 200, r.text
    assert seen == {"erased_when_called": True, "public_id": "profile_images/abc123"}
    db.expire_all()
    assert db.get(User, cg.user_id).profile_image_url is None


def test_whatsapp_contact_is_unlinked_anonymised_and_opted_out_like_stop_data(db, client):
    patient = make_patient(db)
    contact = make_contact(db, state="idle", user_id=patient.user_id, display_name="Real Name")
    old_wa, old_phone = contact.wa_id, contact.phone_e164
    db.add(Consent(contact_id=contact.id, subject_user_id=patient.user_id, type="terms", decision="granted",
                   policy_version="v1", channel="whatsapp_button"))
    db.commit()

    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 200

    db.expire_all()
    c = db.get(WhatsAppContact, contact.id)
    assert c.user_id is None and c.display_name is None
    assert c.wa_id != old_wa and c.phone_e164 != old_phone
    assert c.opted_out_at is not None and c.marketing_opt_in is False
    assert db.scalar(select(WhatsAppConversation.state).where(WhatsAppConversation.contact_id == c.id)) == "declined"
    reasons = db.scalars(select(SupportConversation.reason).where(SupportConversation.contact_id == c.id)).all()
    assert reasons == ["data_withdrawal"]
    withdrawn = {x.type for x in db.scalars(select(Consent).where(Consent.contact_id == c.id,
                                                                  Consent.decision == "withdrawn"))}
    assert {"terms", "health_processing", "marketing"} >= withdrawn and "terms" in withdrawn


def test_self_care_recipient_is_anonymised(db, client):
    patient = make_patient(db)
    rec = CareRecipient(full_name="Real Name", phone_e164="+2348011111111", address="1 Road",
                        created_by_user_id=patient.user_id)
    db.add(rec)
    db.flush()
    db.add(CareRelationship(contact_user_id=patient.user_id, recipient_id=rec.id, role="self"))
    db.commit()
    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 200
    db.expire_all()
    rec = db.get(CareRecipient, rec.id)
    assert rec.full_name == "Deleted user" and rec.phone_e164 is None and rec.address is None


# --- privacy review fixes ------------------------------------------------------------------------
import hashlib  # noqa: E402
import hmac  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.db.models.booking import BookingNote, CaregiverLocation, ChatMessage  # noqa: E402
from app.db.models.caregiver import CaregiverDocument  # noqa: E402
from app.db.models.media_purge import PendingMediaPurge  # noqa: E402
from app.db.models.patient import PatientRefundRequest, PatientTransaction, PatientWallet  # noqa: E402
from app.db.models.patient_caregiver_access import PatientCaregiverAccess  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402
from app.services import dispatch  # noqa: E402
from app.services.location import LocationService  # noqa: E402
from app.services.websocket_manager import websocket_manager  # noqa: E402

WEBHOOK = "/api/v1/payment/paystack/webhook"
CAREGIVER_WS = "/api/v1/booking/ws/caregiver/location"


def _webhook(client, reference, kobo):
    data = {"reference": reference, "amount": kobo, "status": "success", "channel": "card",
            "customer": {"email": "p@example.com"}}
    body = json.dumps({"event": "charge.success", "data": data}).encode()
    sig = hmac.new(settings.PAYSTACK_SECRET_KEY.encode(), body, hashlib.sha512).hexdigest()
    return client.post(WEBHOOK, content=body, headers={"content-type": "application/json",
                                                       "x-paystack-signature": sig})


@pytest.fixture
def dispatched(monkeypatch):
    calls = []
    monkeypatch.setattr(dispatch, "start_dispatch", lambda db, booking_id, now=None: calls.append(booking_id))
    return calls


@pytest.fixture(autouse=True)
def _reset_ws_manager():
    yield
    websocket_manager.caregiver_connections.clear()
    websocket_manager.patient_connections.clear()
    websocket_manager.tracking_subscriptions.clear()
    websocket_manager.last_heartbeat.clear()


def test_unpaid_booking_is_cancelled_and_a_late_payment_is_refunded_not_dispatched(db, client, dispatched):
    patient = make_patient(db)
    unpaid = make_booking(db, patient, None, status=BookingStatus.PENDING, payment_status=PaymentStatus.PENDING,
                          total_amount_kobo=4_400_000)
    ref = unpaid.paystack_reference
    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 200
    b = _reload(db, Booking, unpaid.id)
    assert b.status == BookingStatus.CANCELLED and b.cancel_reason == "account_erased"

    assert _webhook(client, ref, 4_400_000).status_code == 200
    b = _reload(db, Booking, unpaid.id)
    assert b.payment_status == PaymentStatus.PAID and b.refund_required is True
    assert b.refund_required_reason == "paid_after_cancellation"
    assert dispatched == []


def test_erased_caregiver_is_never_matchable(db, client):
    cg = make_caregiver(db)
    db.add(CaregiverLocation(caregiver_id=cg.id, latitude=6.45, longitude=3.47, is_available=True))
    db.commit()
    assert client.delete(URL, headers=auth_headers(cg.user)).status_code == 200
    cg = _reload(db, Caregiver, cg.id)
    assert cg.suspended_at is not None and cg.profile_status != "approved"
    assert db.query(CaregiverLocation).count() == 0
    # even if a location row reappears, the matcher refuses an inactive user and a suspended caregiver
    db.add(CaregiverLocation(caregiver_id=cg.id, latitude=6.45, longitude=3.47, is_available=True))
    db.commit()
    assert LocationService(db).find_nearby_caregivers(6.45, 3.47) == []


def test_matching_skips_a_caregiver_whose_user_is_inactive(db):
    cg = make_caregiver(db)
    db.add(CaregiverLocation(caregiver_id=cg.id, latitude=6.45, longitude=3.47, is_available=True))
    db.commit()
    assert len(LocationService(db).find_nearby_caregivers(6.45, 3.47)) == 1
    cg.user.is_active = False
    db.commit()
    assert LocationService(db).find_nearby_caregivers(6.45, 3.47) == []


def test_erasure_closes_the_open_caregiver_socket(db, client):
    cg = make_caregiver(db)
    headers = auth_headers(cg.user)
    token = headers["Authorization"].split()[1]
    with client.websocket_connect(f"{CAREGIVER_WS}?token={token}") as ws:
        assert json.loads(ws.receive_text())["type"] == "connection_status"
        assert client.delete(URL, headers=headers).status_code == 200
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    assert str(cg.user_id) not in websocket_manager.caregiver_connections


def test_a_location_ping_from_an_inactive_user_creates_nothing(db, client):
    cg = make_caregiver(db)
    token = auth_headers(cg.user)["Authorization"].split()[1]
    with client.websocket_connect(f"{CAREGIVER_WS}?token={token}") as ws:
        assert json.loads(ws.receive_text())["type"] == "connection_status"
        cg.user.is_active = False
        db.commit()
        ws.send_text(json.dumps({"type": "location_update", "data": {
            "latitude": 6.45, "longitude": 3.47, "is_available": True}}))
        ws.send_text(json.dumps({"type": "heartbeat"}))
        try:
            while json.loads(ws.receive_text())["type"] != "heartbeat":
                pass
        except WebSocketDisconnect:
            pass
    db.expire_all()
    assert db.query(CaregiverLocation).count() == 0


def test_caregiver_access_to_the_erased_patients_data_is_revoked(db, client):
    from app.services.patient_caregiver_access import PatientCaregiverAccessService
    patient, cg = make_patient(db), make_caregiver(db)
    db.add(PatientCaregiverAccess(patient_id=patient.id, caregiver_id=cg.id))
    db.commit()
    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 200
    db.expire_all()
    row = db.query(PatientCaregiverAccess).one()
    assert row.revoked_at is not None
    assert PatientCaregiverAccessService(db).has_access(patient.id, cg.id) is False


def _wallet(db, patient, balance=0):
    w = PatientWallet(patient_id=patient.id, balance_kobo=balance)
    db.add(w)
    db.commit()
    return w


def _tx(db, patient, wallet, status):
    t = PatientTransaction(patient_id=patient.id, wallet_id=wallet.id, type="deposit", amount_kobo=100_000,
                           status=status, paystack_reference=f"DEP_{uuid.uuid4().hex[:10]}")
    db.add(t)
    db.commit()
    return t


def test_patient_with_a_pending_deposit_is_refused(db, client):
    patient = make_patient(db)
    _tx(db, patient, _wallet(db, patient), "pending")
    r = client.delete(URL, headers=auth_headers(patient.user))
    assert r.status_code == 409 and "payment" in r.json()["detail"].lower()
    assert _reload(db, User, patient.user_id).is_active is True


@pytest.mark.parametrize("status", ["pending", "processing"])
def test_patient_with_an_open_refund_request_is_refused(db, client, status):
    patient = make_patient(db)
    tx = _tx(db, patient, _wallet(db, patient), "successful")
    db.add(PatientRefundRequest(patient_id=patient.id, transaction_id=tx.id, amount_kobo=50_000,
                                reason="x", status=status))
    db.commit()
    r = client.delete(URL, headers=auth_headers(patient.user))
    assert r.status_code == 409 and "refund" in r.json()["detail"].lower()
    assert _reload(db, User, patient.user_id).is_active is True


def test_patient_with_only_settled_money_is_erased(db, client):
    patient = make_patient(db)
    tx = _tx(db, patient, _wallet(db, patient), "successful")
    db.add(PatientRefundRequest(patient_id=patient.id, transaction_id=tx.id, amount_kobo=50_000,
                                reason="x", status="approved"))
    db.commit()
    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 200


def _erase_with_image(db, client, monkeypatch, result):
    from app.api.v1.endpoints import auth as auth_endpoint
    cg = make_caregiver(db)
    cg.user.profile_image_url = "https://res.cloudinary.com/demo/image/upload/v1/profile_images/abc123.jpg"
    db.commit()

    def fake_delete(public_id):
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(auth_endpoint.cloudinary_service, "delete_image", fake_delete)
    return cg


@pytest.mark.parametrize("result", [False, RuntimeError("down")])
def test_a_failed_image_delete_is_logged_without_the_url_and_queued_for_purge(db, client, monkeypatch, caplog,
                                                                              result):
    cg = _erase_with_image(db, client, monkeypatch, result)
    with caplog.at_level(logging.WARNING):
        assert client.delete(URL, headers=auth_headers(cg.user)).status_code == 200
    db.expire_all()
    purge = db.query(PendingMediaPurge).one()
    assert purge.public_id == "profile_images/abc123" and purge.provider == "cloudinary"
    assert purge.purged_at is None
    text = " ".join(r.getMessage() for r in caplog.records)
    assert str(cg.user_id) in text and "cloudinary.com" not in text and "abc123" not in text


def test_a_successful_image_delete_queues_nothing(db, client, monkeypatch):
    cg = _erase_with_image(db, client, monkeypatch, True)
    assert client.delete(URL, headers=auth_headers(cg.user)).status_code == 200
    assert db.query(PendingMediaPurge).count() == 0


def test_finished_bookings_lose_their_location_and_free_text_but_keep_the_money(db, client):
    patient = make_patient(db)
    cg = make_caregiver(db)
    done = make_booking(db, patient, cg, status=BookingStatus.COMPLETED, condition="diabetes",
                        condition_encrypted="gAAAA-fake", special_instructions="gate code 1234")
    cancelled = make_booking(db, patient, cg, status=BookingStatus.CANCELLED, payment_status=PaymentStatus.REFUNDED,
                             condition="asthma")
    db.add(ChatMessage(booking_id=done.id, sender_id=patient.user_id, message="my pain is bad",
                       attachment_url="https://x/y.jpg"))
    db.add(ChatMessage(booking_id=done.id, sender_id=cg.user_id, message="on my way"))
    note = BookingNote(booking_id=done.id, caregiver_id=cg.id, title="t", content="clinical note")
    db.add(note)
    db.commit()
    total = done.total_amount_kobo

    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 200
    db.expire_all()
    for bid in (done.id, cancelled.id):
        b = db.get(Booking, bid)
        assert b.patient_address is None and b.patient_latitude is None and b.patient_longitude is None
        assert b.special_instructions is None and b.condition is None and b.condition_encrypted is None
    kept = db.get(Booking, done.id)
    assert kept.total_amount_kobo == total and kept.paystack_reference and kept.patient_city == "Lagos"
    msgs = {m.sender_id: m for m in db.query(ChatMessage)}
    assert msgs[patient.user_id].message == "[deleted]" and msgs[patient.user_id].attachment_url is None
    assert msgs[cg.user_id].message == "on my way"
    assert db.get(BookingNote, note.id).content == "clinical note"  # clinical record, kept


def test_wiped_booking_still_serialises_for_the_caregiver(db, client):
    patient = make_patient(db)
    cg = make_caregiver(db)
    done = make_booking(db, patient, cg, status=BookingStatus.COMPLETED)
    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 200
    for url in (f"/api/v1/booking/booking/{done.id}", "/api/v1/booking/caregiver/bookings"):
        r = client.get(url, headers=auth_headers(cg.user))
        assert r.status_code == 200, (url, r.text)


def test_caregiver_compliance_records_are_kept(db, client):
    cg = make_caregiver(db, background_check_evidence={"notes": "cleared", "provider_reference": "R1"},
                        rejection_reason="earlier note", changes_requested={"items": ["x"]})
    db.add(CaregiverDocument(caregiver_id=cg.id, document_type="id_document", document_name="id.png",
                             file_path="/p/id.png", extraction_data={"n": 1}))
    db.commit()
    assert client.delete(URL, headers=auth_headers(cg.user)).status_code == 200
    db.expire_all()
    cg = db.get(Caregiver, cg.id)
    assert cg.background_check_evidence == {"notes": "cleared", "provider_reference": "R1"}
    assert cg.rejection_reason == "earlier note" and cg.changes_requested == {"items": ["x"]}
    doc = db.query(CaregiverDocument).one()
    assert doc.extraction_data is None


def test_a_concurrent_accept_cannot_slip_past_the_erasure_check(db):
    """An accept holds the booking lock, then locks the caregiver row. Erasure must wait for it and see the result."""
    cg = make_caregiver(db)
    patient = make_patient(db)
    booking = make_booking(db, patient, None, status=BookingStatus.PENDING, payment_status=PaymentStatus.PAID)
    headers = auth_headers(cg.user)
    locked, result = threading.Event(), {}

    def accept():
        s = SessionLocal()
        try:
            s.query(Booking).filter(Booking.id == booking.id).with_for_update().one()
            s.query(Caregiver).filter(Caregiver.id == cg.id).with_for_update(read=True).one()
            locked.set()
            time.sleep(1.5)
            s.query(Booking).filter(Booking.id == booking.id).update(
                {"caregiver_id": cg.id, "status": BookingStatus.ACCEPTED})
            s.commit()
        finally:
            s.close()

    def erase():
        locked.wait(5)
        c = TestClient(fastapi_app, raise_server_exceptions=False)
        result["r"] = c.delete(URL, headers=headers)

    threads = [threading.Thread(target=accept), threading.Thread(target=erase)]
    [t.start() for t in threads]
    [t.join(20) for t in threads]
    assert result["r"].status_code == 409, result["r"].text
    assert _reload(db, User, cg.user_id).is_active is True


def test_an_unlinked_whatsapp_contact_with_the_same_phone_is_anonymised_too(db, client):
    patient = make_patient(db)
    local = "0803" + str(uuid.uuid4().int % 10**7).zfill(7)
    patient.user.phone_number = local
    db.commit()
    e164 = "+234" + local[1:]
    contact = make_contact(db, wa_id=e164[1:], state="idle")
    assert contact.user_id is None and contact.phone_e164 == e164

    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 200
    db.expire_all()
    c = db.get(WhatsAppContact, contact.id)
    assert c.phone_e164 != e164 and c.wa_id != e164[1:] and c.opted_out_at is not None
    assert db.scalar(select(WhatsAppConversation.state).where(WhatsAppConversation.contact_id == c.id)) == "declined"


# --- re-review fixes -----------------------------------------------------------------------------
from datetime import timedelta  # noqa: E402

from app.schemas.patient import PatientDepositRequest, PatientRefundRequestCreate  # noqa: E402
from app.services.paystack import PaystackService  # noqa: E402
from app.services.patient_wallet import PatientWalletService  # noqa: E402
from app.tests.factories import make_admin  # noqa: E402
from app.tests.fake_meta import fake_paystack  # noqa: E402,F401


def _deposit(db, patient, age_hours=0):
    PatientWalletService(db).initiate_deposit(patient.id, PatientDepositRequest(amount="1000"))
    tx = db.query(PatientTransaction).filter(PatientTransaction.patient_id == patient.id).one()
    if age_hours:
        tx.created_at = datetime.utcnow() - timedelta(hours=age_hours)
        db.commit()
    return tx.paystack_reference


def test_an_abandoned_deposit_does_not_block_deletion(db, client, fake_paystack):
    patient = make_patient(db)
    ref = _deposit(db, patient)  # initialised at Paystack, never paid: Paystack says "abandoned"
    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 200
    db.expire_all()
    assert db.query(PatientTransaction).one().status == "failed"
    assert ref in fake_paystack.verified


def test_a_deposit_that_turns_out_paid_is_credited_and_then_blocks(db, client, fake_paystack):
    patient = make_patient(db)
    ref = _deposit(db, patient)
    fake_paystack.paid.add(ref)
    r = client.delete(URL, headers=auth_headers(patient.user))
    assert r.status_code == 409 and "wallet" in r.json()["detail"].lower()
    db.expire_all()
    assert db.query(PatientTransaction).one().status == "successful"
    assert db.query(PatientWallet).one().balance_kobo == 100_000
    assert _reload(db, User, patient.user_id).is_active is True


def test_a_deposit_still_in_progress_blocks(db, client, fake_paystack, monkeypatch):
    patient = make_patient(db)
    _deposit(db, patient)
    monkeypatch.setattr(PaystackService, "verify_transaction", lambda self, ref: {
        "status": True, "data": {"status": "ongoing", "amount_kobo": 100_000}})
    r = client.delete(URL, headers=auth_headers(patient.user))
    assert r.status_code == 409 and "payment" in r.json()["detail"].lower()
    assert db.query(PatientTransaction).one().status == "pending"


def test_an_unreachable_paystack_blocks(db, client, fake_paystack, monkeypatch):
    patient = make_patient(db)
    _deposit(db, patient, age_hours=1)

    def boom(self, ref):
        raise ConnectionError("down")

    monkeypatch.setattr(PaystackService, "verify_transaction", boom)
    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 409
    monkeypatch.setattr(PaystackService, "verify_transaction", lambda self, ref: {"status": False, "message": "x"})
    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 409


def test_an_old_unsettled_deposit_counts_as_abandoned(db, client, fake_paystack, monkeypatch):
    patient = make_patient(db)
    _deposit(db, patient, age_hours=30)
    monkeypatch.setattr(PaystackService, "verify_transaction", lambda self, ref: {
        "status": True, "data": {"status": "ongoing", "amount_kobo": 100_000}})
    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 200
    assert db.query(PatientTransaction).one().status == "failed"


def test_admin_cannot_reinstate_an_erased_caregiver(db, client):
    cg = make_caregiver(db)
    assert client.delete(URL, headers=auth_headers(cg.user)).status_code == 200
    admin = make_admin(db, password=None)
    r = client.post(f"/api/v1/admin/caregivers/{cg.id}/reinstate", headers=auth_headers(admin))
    assert r.status_code == 409 and "deleted" in r.json()["detail"].lower()
    db.expire_all()
    assert db.get(Caregiver, cg.id).profile_status == "suspended"


def test_admin_cannot_assign_a_caregiver_whose_user_is_inactive(db, client):
    cg = make_caregiver(db)
    cg.user.is_active = False
    db.commit()
    b = make_booking(db, make_patient(db), None, status=BookingStatus.PENDING, payment_status=PaymentStatus.PAID,
                     dispatch_state="unmatched")
    h = auth_headers(make_admin(db, ["super_admin"], password=None))
    for body in ({}, {"force": True}):
        r = client.post(f"/api/v1/admin/bookings/{b.id}/assign", headers=h,
                        json={"caregiver_id": str(cg.id), "reason": "x", **body})
        assert r.status_code == 409 and "closed" in r.json()["detail"].lower(), r.text


def test_live_tracking_of_an_erased_patients_booking_is_404_not_500(db, client):
    patient, cg = make_patient(db), make_caregiver(db)
    done = make_booking(db, patient, cg, status=BookingStatus.COMPLETED)
    db.add(CaregiverLocation(caregiver_id=cg.id, latitude=6.45, longitude=3.47))
    db.commit()
    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 200
    admin = make_admin(db, password=None)
    r = client.get(f"/api/v1/booking/booking/{done.id}/live-tracking", headers=auth_headers(admin))
    assert r.status_code == 404, r.text


def test_a_deposit_or_refund_request_in_flight_cannot_land_after_the_erasure(db, fake_paystack):
    """The request takes the wallet lock first, so it waits for the erasure and then refuses."""
    patient = make_patient(db)
    wallet = _wallet(db, patient)
    tx = _tx(db, patient, wallet, "successful")
    held, outcome = threading.Event(), {}

    def holder():  # stands in for the erasure transaction: wallet row locked, user then closed
        s = SessionLocal()
        try:
            s.query(PatientWallet).filter(PatientWallet.id == wallet.id).with_for_update().one()
            held.set()
            time.sleep(1.5)
            s.query(User).filter(User.id == patient.user_id).update({"is_active": False})
            s.commit()
        finally:
            s.close()

    def request(name, call):
        held.wait(5)
        s = SessionLocal()
        try:
            call(PatientWalletService(s))
            outcome[name] = "accepted"
        except ValueError as e:
            outcome[name] = str(e)
        finally:
            s.close()

    threads = [
        threading.Thread(target=holder),
        threading.Thread(target=request, args=("deposit", lambda svc: svc.initiate_deposit(
            patient.id, PatientDepositRequest(amount="500")))),
        threading.Thread(target=request, args=("refund", lambda svc: svc.request_refund(
            patient.id, PatientRefundRequestCreate(transaction_id=tx.id, amount="1", reason="changed my mind about this")))),
    ]
    [t.start() for t in threads]
    [t.join(20) for t in threads]
    assert outcome["deposit"] != "accepted" and outcome["refund"] != "accepted", outcome
    db.expire_all()
    assert db.query(PatientTransaction).filter(PatientTransaction.status == "pending").count() == 0
    assert db.query(PatientRefundRequest).count() == 0


# --- caregiver KYC (Dojah) ----------------------------------------------------------------
def _kyc_history(db, cg):
    from app.db.models.identity_verification import IdentityVerification, IdentityVerificationEvent, KycWebhookEvent

    passed = IdentityVerification(
        caregiver_id=cg.id, attempt_no=2, status="passed", provider_session_id="sdk_session_mine", provider_reference="PREM-REF-1",
        id_fingerprint="f" * 64, id_type="nin", face_confidence=93, liveness_confidence=90, face_threshold=85, name_match=True,
        dob_match=True, decided_via="provider", reason_codes=[])
    failed = IdentityVerification(caregiver_id=cg.id, attempt_no=1, status="failed", provider_session_id="sdk_session_first",
                                  reason_codes=["face_mismatch"])
    db.add_all([passed, failed])
    db.flush()
    other_user = make_caregiver(db, approved=False)
    theirs = IdentityVerification(caregiver_id=other_user.id, attempt_no=1, status="passed", provider_session_id="sdk_session_other",
                                  provider_reference="PREM-REF-OTHER", id_fingerprint="a" * 64)
    db.add(theirs)
    db.flush()
    db.add_all([
        KycWebhookEvent(token="t-matched", signature_ok=True, provider_session_id="sdk_session_mine", verification_id=passed.id),
        KycWebhookEvent(token="t-orphan", signature_ok=True, provider_session_id="sdk_session_first"),  # never matched an attempt
        KycWebhookEvent(token="t-theirs", signature_ok=True, provider_session_id="sdk_session_other", verification_id=theirs.id),
        IdentityVerificationEvent(verification_id=passed.id, caregiver_id=cg.id, actor="provider", from_status="awaiting_result",
                                  to_status="passed"),
    ])
    db.commit()
    return passed.id, failed.id, theirs.id


def test_erasure_removes_what_identifies_the_caregiver_to_the_kyc_provider(db, client):
    from app.db.models.identity_verification import IdentityVerification, IdentityVerificationEvent, KycWebhookEvent

    cg = make_caregiver(db, approved=False)
    passed_id, failed_id, theirs_id = _kyc_history(db, cg)
    assert client.delete(URL, headers=auth_headers(cg.user)).status_code == 200
    db.expire_all()

    for attempt_id in (passed_id, failed_id):
        a = db.get(IdentityVerification, attempt_id)
        assert a.provider_session_id is None and a.provider_reference is None and a.id_fingerprint is None
    passed = db.get(IdentityVerification, passed_id)
    # the audit and fraud trail stays: status, scores, timestamps, Oakly's own reference
    assert passed.status == "passed" and passed.attempt_no == 2 and passed.id_type == "nin" and passed.reference is not None
    assert float(passed.face_confidence) == 93 and passed.name_match is True and passed.decided_via == "provider"
    assert db.get(IdentityVerification, failed_id).reason_codes == ["face_mismatch"]
    ledger = {e.token: e.provider_session_id for e in db.scalars(select(KycWebhookEvent))}
    assert ledger["t-matched"] is None and ledger["t-orphan"] is None  # including the row that never matched an attempt
    assert ledger["t-theirs"] == "sdk_session_other"  # another caregiver's rows are untouched
    other = db.get(IdentityVerification, theirs_id)
    assert other.provider_session_id == "sdk_session_other" and other.provider_reference == "PREM-REF-OTHER"
    assert other.id_fingerprint == "a" * 64
    assert db.scalar(select(IdentityVerificationEvent)) is not None  # the trail holds no PII and is append-only


def test_erasure_expires_an_attempt_still_in_flight(db, client):
    from app.db.models.identity_verification import IdentityVerification

    cg = make_caregiver(db, approved=False)
    active = IdentityVerification(caregiver_id=cg.id, attempt_no=1, status="awaiting_result", provider_session_id="sdk_session_live")
    db.add(active)
    db.commit()
    assert client.delete(URL, headers=auth_headers(cg.user)).status_code == 200
    db.expire_all()
    a = db.get(IdentityVerification, active.id)
    assert a.status == "expired" and a.completed_at is not None and a.provider_session_id is None


def test_erasure_withdraws_the_identity_consent_only_if_it_was_given(db, client):
    given = make_caregiver(db, approved=False)
    db.add(Consent(subject_user_id=given.user_id, granted_by_user_id=given.user_id, type="identity_verification",
                   decision="granted", policy_version="kyc-2026-10", channel="caregiver_app"))
    db.commit()
    never = make_caregiver(db, approved=False)
    assert client.delete(URL, headers=auth_headers(given.user)).status_code == 200
    assert client.delete(URL, headers=auth_headers(never.user)).status_code == 200
    rows = db.scalars(select(Consent).where(Consent.type == "identity_verification")).all()
    assert sorted((r.subject_user_id == given.user_id, r.decision) for r in rows) == [(True, "granted"), (True, "withdrawn")]
    assert {r.policy_version for r in rows if r.decision == "withdrawn"} == {"kyc-2026-10"}


def test_erasing_a_caregiver_with_no_kyc_history_still_works(db, client):
    cg = make_caregiver(db, approved=False)
    assert client.delete(URL, headers=auth_headers(cg.user)).status_code == 200


# --- care package orders --------------------------------------------------------------------------------------------------------------
def _order(client, patient, **kw):
    payload = dict(idempotency_key=uuid.uuid4().hex, task_codes=["laundry"], condition_codes=["stroke"], term_months=1, tier="basic",
                   patient_address="12 Placeholder Street, Ikeja", patient_latitude=6.6018, patient_longitude=3.3515,
                   patient_city="Lagos", patient_state="Lagos", booking_for="Myself", **kw)
    r = client.post("/api/v1/packages/orders", json=payload, headers=auth_headers(patient.user))
    assert r.status_code == 201, r.text
    return r.json()


def _orders(db):
    from app.db.models.care_package_order import CarePackageOrder

    db.expire_all()
    return {o.id: o for o in db.query(CarePackageOrder)}


def _pay(db, order_id, **fields):
    from app.db.models.care_package_order import CarePackageOrder

    o = db.get(CarePackageOrder, uuid.UUID(order_id))
    for k, v in fields.items():
        setattr(o, k, v)
    db.commit()


def test_a_paid_care_package_that_has_not_ended_blocks_erasure(db, client, fake_paystack):
    patient = make_patient(db)
    order = _order(client, patient)
    _pay(db, order["id"], status="active", payment_status="paid", paid_at=datetime.utcnow(), paid_kobo=17_000_000)
    r = client.delete(URL, headers=auth_headers(patient.user))
    assert r.status_code == 409 and "care package" in r.json()["detail"]
    assert db.get(User, patient.user_id).is_active is True and next(iter(_orders(db).values())).patient_address is not None


def test_a_payment_waiting_for_a_refund_decision_blocks_erasure(db, client, fake_paystack):
    patient = make_patient(db)
    order = _order(client, patient)
    _pay(db, order["id"], status="expired", refund_required=True, refund_required_reason="payment_amount_mismatch")
    r = client.delete(URL, headers=auth_headers(patient.user))
    assert r.status_code == 409 and "refund" in r.json()["detail"]


def test_orders_lose_their_location_tasks_and_conditions_but_keep_the_money(db, client, fake_paystack):
    from datetime import timedelta

    patient = make_patient(db)
    ended = _order(client, patient)
    _pay(db, ended["id"], status="active", payment_status="paid", paid_at=datetime.utcnow(), paid_kobo=17_000_000,
         starts_on=datetime.utcnow().date() - timedelta(days=40), ends_on=datetime.utcnow().date() - timedelta(days=10))
    expired = _order(client, patient)
    _pay(db, expired["id"], status="expired")
    r = client.delete(URL, headers=auth_headers(patient.user))
    assert r.status_code == 200, r.text
    for o in _orders(db).values():
        assert (o.patient_address, o.patient_latitude, o.patient_longitude, o.condition_codes_encrypted) == (None, None, None, None)
        assert o.task_codes == []
        assert (o.total_kobo, o.pay_terms["cut_percent"], o.paystack_reference) == (17_000_000, 20, o.paystack_reference)  # the financial row stays
    done = _orders(db)[uuid.UUID(ended["id"])]
    assert (done.status, done.payment_status, done.paid_kobo) == ("active", "paid", 17_000_000)


def test_an_unpaid_order_is_cancelled_and_a_late_payment_is_flagged_not_activated(db, client, fake_paystack):
    import hashlib
    import hmac
    import json

    from app.core.config import settings

    patient = make_patient(db)
    order = _order(client, patient)
    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 200
    stored = _orders(db)[uuid.UUID(order["id"])]
    assert (stored.status, stored.payment_status, stored.patient_address, stored.task_codes) == ("cancelled", "pending", None, [])
    body = json.dumps({"event": "charge.success", "data": {"reference": order["paystack_reference"], "amount": 17_000_000,
                                                            "currency": "NGN", "status": "success"}}).encode()
    sig = hmac.new(settings.PAYSTACK_SECRET_KEY.encode(), body, hashlib.sha512).hexdigest()
    assert client.post("/api/v1/payment/paystack/webhook", content=body, headers={"x-paystack-signature": sig}).status_code == 200
    late = _orders(db)[uuid.UUID(order["id"])]
    assert (late.status, late.payment_status, late.refund_required, late.refund_required_reason) == (
        "cancelled", "paid", True, "paid_after_cancellation")

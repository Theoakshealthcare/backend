"""Care package staffing, admin side (slice 4b): the order label on the booking queues, the staffing queue, a manual assignment that
respects the slot's skill, a caregiver's drop-out from a child, and the staffed-month flag that keeps Finance in the loop."""

import uuid
from datetime import datetime, timedelta

import pytest

from app.core.config import settings
from app.db.models.booking import BookingStatus
from app.db.models.caregiver import CaregiverSkill
from app.db.models.refund import Refund
from app.db.session import SessionLocal
from app.schemas.booking import BookingActionRequest
from app.services import care_package_staffing as staffing
from app.services import dispatch
from app.services.booking import BookingActionForbidden, BookingService
from app.tests.factories import auth_headers, make_admin, make_booking, make_caregiver, make_patient
from app.tests.fake_meta import fake_paystack  # noqa: F401  (fixture)
from app.tests.test_care_package_staffing import accept, candidate, child, paid_order, slots

ADMIN = "/api/v1/admin"


@pytest.fixture
def patient(db):
    return make_patient(db)


def unmatch(db):
    """The dispatch window passes with nobody left to offer (the real tick, a clock 31 minutes ahead)."""
    dispatch.dispatch_tick(db, datetime.utcnow() + timedelta(minutes=settings.DISPATCH_ESCALATE_MINUTES + 1))


# --- labels ---------------------------------------------------------------------------------------------------------------------
def test_the_unmatched_queue_the_list_and_the_detail_say_which_order_and_slot_a_booking_is(db, client, patient, fake_paystack):
    oid = paid_order(db, client, patient.user)
    admin = make_admin(db)
    ordinary = make_booking(db, make_patient(db), payment_status="paid")
    first, second = slots(db, oid)
    unmatch(db)
    code = client.get(f"{ADMIN}/packages/orders/{oid}", headers=auth_headers(admin)).json()["order_code"]

    queue = client.get(f"{ADMIN}/bookings/unmatched", headers=auth_headers(admin)).json()["items"]
    mine = {i["id"]: i for i in queue}
    label = mine[str(first.booking_id)]["package"]
    assert label["order_code"] == code and (label["provider_kind"], label["ordinal"], label["month_index"], label["months_total"]) == ("carer", 1, 1, 1)
    assert label["slot_status"] == "unfilled" and label["label"] == f"{code}: Carer 1, month 1 of 1"
    assert mine[str(second.booking_id)]["package"]["ordinal"] == 2

    listed = client.get(f"{ADMIN}/bookings", headers=auth_headers(admin), params={"limit": 50}).json()["items"]
    assert {i["id"]: i["package"] for i in listed}[str(ordinary.id)] is None  # an ordinary booking carries no label
    assert {i["id"]: i["package"] for i in listed}[str(first.booking_id)]["order_code"] == code

    detail = client.get(f"{ADMIN}/bookings/{first.booking_id}", headers=auth_headers(admin)).json()
    assert detail["package"]["slot_id"] == str(first.id) and detail["package"]["order_id"] == str(oid)
    assert client.get(f"{ADMIN}/bookings/{ordinary.id}", headers=auth_headers(admin)).json()["package"] is None


# --- the staffing queue ---------------------------------------------------------------------------------------------------------
def test_the_staffing_queue_lists_what_needs_a_caregiver_most_urgent_first(db, client, patient, fake_paystack):
    a = candidate(db)
    done_order = paid_order(db, client, patient.user)
    accept(db, slots(db, done_order)[0].booking_id, a.id)  # slot 1 filled: not in the queue
    admin = make_admin(db)
    h = auth_headers(admin)

    body = client.get(f"{ADMIN}/packages/staffing-queue", headers=h).json()
    assert body["total"] == 1 and body["items"][0]["status"] == "open" and body["items"][0]["ordinal"] == 2
    unmatch(db)
    other = paid_order(db, client, patient.user)  # a fresh order: two open slots
    body = client.get(f"{ADMIN}/packages/staffing-queue", headers=h).json()
    assert [(i["status"], i["order_id"] == str(other)) for i in body["items"]] == [("unfilled", False), ("open", True), ("open", True)]  # unfilled first
    item = body["items"][0]
    assert set(item) == {"slot_id", "status", "month_index", "months_total", "provider_kind", "ordinal", "required_skill", "provider_pay_kobo",
                         "order_id", "order_code", "patient", "city", "state", "booking_id", "booking_code", "dispatch_state",
                         "first_visit_at", "waiting_minutes", "label", "pending_offer", "unstaffed_days", "overdue", "refund_option_open"}
    assert item["required_skill"] == "caregiver" and item["provider_pay_kobo"] == 6_800_000 and item["dispatch_state"] == "unmatched"
    assert item["patient"]["masked"] is False  # a Super Admin has people.pii

    only = client.get(f"{ADMIN}/packages/staffing-queue", headers=h, params={"status": "unfilled"}).json()
    assert [i["status"] for i in only["items"]] == ["unfilled"] and only["total"] == 1
    assert client.get(f"{ADMIN}/packages/staffing-queue", headers=h, params={"status": "done"}).status_code == 422
    page = client.get(f"{ADMIN}/packages/staffing-queue", headers=h, params={"limit": 1, "offset": 1}).json()
    assert page["total"] == 3 and len(page["items"]) == 1


def test_the_staffing_queue_masks_the_patient_without_people_pii_and_ignores_unpaid_orders(db, client, patient, fake_paystack):
    from app.tests.test_care_package_staffing import checkout
    checkout(client, patient.user)  # unpaid: never in the queue
    paid_order(db, client, patient.user)
    support = make_admin(db, ("support",))
    items = client.get(f"{ADMIN}/packages/staffing-queue", headers=auth_headers(support)).json()["items"]
    assert len(items) == 2 and all(i["patient"]["masked"] is True for i in items)
    analyst = make_admin(db, ("read_only_analyst",))  # ADM-11: reads the queue, patient shortened (no people.pii)
    items = client.get(f"{ADMIN}/packages/staffing-queue", headers=auth_headers(analyst)).json()["items"]
    assert len(items) == 2 and all(i["patient"]["masked"] is True for i in items)
    assert client.get(f"{ADMIN}/packages/staffing-queue", headers=auth_headers(make_admin(db, ()))).status_code == 403


def test_a_replacing_slot_is_in_the_queue_with_its_new_state(db, client, patient, fake_paystack):
    a = candidate(db)
    oid = paid_order(db, client, patient.user)
    first = slots(db, oid)[0]
    accept(db, first.booking_id, a.id)
    BookingService(db).handle_booking_action(first.booking_id, a.id, BookingActionRequest(action="cancel"))
    items = client.get(f"{ADMIN}/packages/staffing-queue", headers=auth_headers(make_admin(db)), params={"status": "replacing"}).json()["items"]
    assert [(i["slot_id"], i["status"]) for i in items] == [(str(first.id), "replacing")]


# --- manual assignment respects the skill --------------------------------------------------------------------------------------------
def skilled(db, skill):
    cg = make_caregiver(db, approved=True)
    db.add(CaregiverSkill(caregiver_id=cg.id, service_type=skill))
    db.commit()
    return cg


def test_an_admin_can_only_assign_a_caregiver_whose_skill_matches_the_slot(db, client, patient, fake_paystack):
    oid = paid_order(db, client, patient.user)
    first = slots(db, oid)[0]
    admin = make_admin(db)
    h = auth_headers(admin)
    nurse_only, carer = skilled(db, "nurse"), skilled(db, "caregiver")
    for force in (False, True):
        r = client.post(f"{ADMIN}/bookings/{first.booking_id}/assign",
                        json={"caregiver_id": str(nurse_only.id), "reason": "manual", "force": force}, headers=h)
        assert r.status_code == 409 and "does not hold the caregiver skill" in r.text, r.text
    assert child(db, first).caregiver_id is None
    # the matching caregiver: an offer (they accept) and a forced assignment both work
    r = client.post(f"{ADMIN}/bookings/{first.booking_id}/assign", json={"caregiver_id": str(carer.id), "reason": "manual", "force": False}, headers=h)
    assert r.status_code == 200, r.text
    accept(db, first.booking_id, carer.id)
    assert slots(db, oid)[0].caregiver_id == carer.id
    # reassigning to someone without the skill is refused too
    r = client.post(f"{ADMIN}/bookings/{first.booking_id}/reassign", json={"caregiver_id": str(nurse_only.id), "reason": "manual"}, headers=h)
    assert r.status_code == 409 and "skill" in r.text


def test_an_offer_by_hand_shows_as_pending_on_all_three_admin_reads_until_the_caregiver_answers(db, client, patient, fake_paystack):
    # ADM-12: after "Offer to caregiver" the queue rows said "Dispatch found nobody" with no sign an offer was waiting
    oid = paid_order(db, client, patient.user)
    first, second = slots(db, oid)
    unmatch(db)
    admin, support = make_admin(db), make_admin(db, ("support",))
    h = auth_headers(admin)
    carer, other = skilled(db, "caregiver"), skilled(db, "caregiver")
    carer.full_name = "Placeholder Carer"
    db.commit()

    def reads(headers):
        queue = {i["booking_id"]: i["pending_offer"] for i in client.get(f"{ADMIN}/packages/staffing-queue", headers=headers).json()["items"]}
        order = {s["booking_id"]: s["pending_offer"] for s in client.get(f"{ADMIN}/packages/orders/{oid}", headers=headers).json()["slots"]}
        unmatched = {i["id"]: i["pending_offer"] for i in client.get(f"{ADMIN}/bookings/unmatched", headers=headers).json()["items"]}
        return queue, order, unmatched

    assert all(v is None for read in reads(h) for v in read.values())  # nobody offered anything by hand yet
    r = client.post(f"{ADMIN}/bookings/{first.booking_id}/assign", json={"caregiver_id": str(carer.id), "reason": "manual", "force": False}, headers=h)
    assert r.status_code == 200, r.text
    for read in reads(h):
        offer = read[str(first.booking_id)]
        assert offer["caregiver_id"] == str(carer.id) and offer["caregiver_name"] == "Placeholder Carer"
        assert offer["offered_by"] == admin.full_name and offer["offered_at"]
        assert read[str(second.booking_id)] is None  # only the slot that was offered
    assert all(read[str(first.booking_id)]["caregiver_name"] == "Placeholder C." for read in reads(auth_headers(support)))  # no people.pii

    # a decline ends it; a second offer to someone else is the one shown; an accept removes it (the row leaves the queues)
    BookingService(db).handle_booking_action(first.booking_id, carer.id, BookingActionRequest(action="decline"))
    assert all(read[str(first.booking_id)] is None for read in reads(h))
    client.post(f"{ADMIN}/bookings/{first.booking_id}/assign", json={"caregiver_id": str(other.id), "reason": "again", "force": False}, headers=h)
    assert all(read[str(first.booking_id)]["caregiver_id"] == str(other.id) for read in reads(h))
    accept(db, first.booking_id, other.id)
    queue, order, unmatched = reads(h)
    assert str(first.booking_id) not in queue and str(first.booking_id) not in unmatched and order[str(first.booking_id)] is None


def test_a_nurse_slot_needs_the_nurse_skill_and_an_ordinary_booking_is_unchanged(db, client, patient, fake_paystack):
    from app.tests.test_care_package_staffing import NURSE_TASKS
    oid = paid_order(db, client, patient.user, tasks=NURSE_TASKS)
    slot = slots(db, oid)[0]
    carer_only, nurse = skilled(db, "caregiver"), skilled(db, "nurse")
    h = auth_headers(make_admin(db))
    assert client.post(f"{ADMIN}/bookings/{slot.booking_id}/assign", json={"caregiver_id": str(carer_only.id), "reason": "m", "force": True},
                       headers=h).status_code == 409
    assert client.post(f"{ADMIN}/bookings/{slot.booking_id}/assign", json={"caregiver_id": str(nurse.id), "reason": "m", "force": True},
                       headers=h).status_code == 200
    ordinary = make_booking(db, make_patient(db), payment_status="paid")
    assert staffing.lacks_skill(db, ordinary, uuid.uuid4()) is False  # an ordinary booking's assignment rules are untouched


# --- drop-out and refund guard ----------------------------------------------------------------------------------------------------------
def test_a_caregiver_dropping_out_of_a_child_reopens_it_and_never_opens_a_refund(db, client, patient, fake_paystack):
    a, b = candidate(db, 0), candidate(db, 1)
    oid = paid_order(db, client, patient.user)
    first = slots(db, oid)[0]
    accept(db, first.booking_id, a.id)
    BookingService(db).handle_booking_action(first.booking_id, a.id, BookingActionRequest(action="cancel"))
    booking = child(db, first)
    assert (booking.status, booking.caregiver_id, booking.dispatch_state) == (BookingStatus.PENDING, None, "dispatching")
    assert booking.refund_required is False and booking.refund_amount_kobo is None
    assert db.query(Refund).count() == 0
    assert slots(db, oid)[0].status == "replacing"
    accept(db, first.booking_id, b.id)  # someone else takes the rest of the month
    assert slots(db, oid)[0].caregiver_id == b.id
    from app.services import care_package_orders as orders
    from app.db.models.care_package_order import CarePackageOrder
    assert db.get(CarePackageOrder, oid).refund_required is False


def test_the_order_says_when_a_staffed_month_means_finance_must_review_any_refund(db, client, patient, fake_paystack):
    a = candidate(db)
    oid = paid_order(db, client, patient.user)
    admin = make_admin(db)
    before = client.get(f"{ADMIN}/packages/orders/{oid}", headers=auth_headers(admin)).json()
    assert (before["staffed_months"], before["refund_needs_finance_review"]) == ([], False)
    accept(db, slots(db, oid)[0].booking_id, a.id)
    after = client.get(f"{ADMIN}/packages/orders/{oid}", headers=auth_headers(admin)).json()
    assert (after["staffed_months"], after["refund_needs_finance_review"]) == ([1], True)


def test_a_worked_month_stays_flagged_after_a_dropout_or_a_cancel(db, client, patient, fake_paystack):
    a, b = candidate(db, 0), candidate(db, 1)
    oid = paid_order(db, client, patient.user)
    first, second = slots(db, oid)
    admin = make_admin(db)

    def flags():
        d = client.get(f"{ADMIN}/packages/orders/{oid}", headers=auth_headers(admin)).json()
        return d["staffed_months"], d["refund_needs_finance_review"]

    accept(db, first.booking_id, a.id)
    BookingService(db).handle_booking_action(first.booking_id, a.id, BookingActionRequest(action="cancel"))  # a drops out
    assert slots(db, oid)[0].status == "replacing" and flags() == ([1], True)  # worked once: still flagged
    accept(db, second.booking_id, b.id)
    r = client.post(f"{ADMIN}/bookings/{second.booking_id}/cancel", headers=auth_headers(admin),
                    json={"reason_code": "other", "reason": "test", "refund": "none"})
    assert r.status_code == 200 and slots(db, oid)[1].status == "void" and flags() == ([1], True)


# --- PII on the package admin reads: the same rule as the admin booking endpoints -------------------------------------------------------
def test_the_package_admin_reads_mask_the_patient_and_the_address_like_the_booking_endpoints(db, client, fake_paystack):
    patient = make_patient(db, full_name="Adaeze Okafor")
    cg = candidate(db)
    oid = paid_order(db, client, patient.user)
    accept(db, slots(db, oid)[0].booking_id, cg.id)
    full, support = make_admin(db), make_admin(db, ("support",))  # Super Admin: people.pii and bookings.address; Support: neither
    assert "people.pii" not in support.permissions and "bookings.address" not in support.permissions

    detail = client.get(f"{ADMIN}/packages/orders/{oid}", headers=auth_headers(support)).json()
    assert (detail["patient_name"], detail["patient_masked"]) == ("Adaeze O.", True)
    assert detail["patient_address"] is None and detail["address_visible"] is False
    assert (detail["patient_city"], detail["patient_state"]) == ("Lagos", "Lagos")  # the area is always shown, as on a booking
    held = [s for s in detail["slots"] if s["caregiver_id"]][0]
    assert held["caregiver_name"] != cg.full_name and held["caregiver_name"].endswith(".")  # shortened too
    listed = client.get(f"{ADMIN}/packages/orders", headers=auth_headers(support)).json()["items"][0]
    assert (listed["patient_name"], listed["patient_masked"]) == ("Adaeze O.", True)
    # the same admin sees the same thing on the booking endpoints (the rule the package reads now follow)
    booking = client.get(f"{ADMIN}/bookings/{slots(db, oid)[0].booking_id}", headers=auth_headers(support)).json()
    assert booking["patient"]["full_name"] == "Adaeze O." and booking["address"]["visible"] is False

    detail = client.get(f"{ADMIN}/packages/orders/{oid}", headers=auth_headers(full)).json()
    assert (detail["patient_name"], detail["patient_masked"]) == ("Adaeze Okafor", False)
    assert detail["patient_address"] == "12 Placeholder Street, Ikeja" and detail["address_visible"] is True
    assert [s["caregiver_name"] for s in detail["slots"] if s["caregiver_id"]] == [cg.full_name]
    assert client.get(f"{ADMIN}/packages/orders", headers=auth_headers(full)).json()["items"][0]["patient_name"] == "Adaeze Okafor"


def test_a_caregiver_whose_skill_was_removed_after_the_offer_cannot_accept_the_slot(db, client, patient, fake_paystack):
    cg = candidate(db)  # holds the caregiver skill and is offered both slots in wave 1
    oid = paid_order(db, client, patient.user)
    first = slots(db, oid)[0]
    db.query(CaregiverSkill).filter_by(caregiver_id=cg.id).delete()
    db.commit()
    with pytest.raises(BookingActionForbidden) as exc:
        accept(db, first.booking_id, cg.id)
    assert exc.value.code == "package_skill_missing"
    assert child(db, first).caregiver_id is None

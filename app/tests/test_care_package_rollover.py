"""Care package rollover and provider pay (slice 6): month k+1 is staffed about a week before month k ends, the previous holder is pre-assigned
when still eligible, the cron is idempotent and race-safe, and a completed child credits exactly its share through the existing earnings.
"""

import threading
import uuid
from datetime import datetime, timedelta

import pytest

from app.core.config import settings
from app.db.models.booking import Booking, BookingNotification, BookingStatus
from app.db.models.care_package_order import CarePackageOrder, CarePackagePayWeight
from app.db.models.care_package_slot import CarePackageSlot
from app.db.models.caregiver import Caregiver, CaregiverSkill
from app.db.models.dropout import CaregiverDropout
from app.db.models.user import User
from app.db.session import SessionLocal
from app.services import care_package_rollover as rollover
from app.services import care_package_staffing as staffing
from app.services import care_package_visits as visits
from app.services import visit_days
from app.tests.factories import auth_headers, make_patient
from app.tests.fake_meta import fake_paystack  # noqa: F401  (fixture)
from app.tests.test_care_package_staffing import accept, candidate, paid_order, reload, slots
from app.tests.test_caregiver_earnings import txs


@pytest.fixture
def patient(db):
    return make_patient(db)


def three_months(db, client, user, **kw):
    """A paid Carers Basic order of three months: two carers a month (6,800,000 kobo each)."""
    return paid_order(db, client, user, term=3, **kw)


def due(db, order_id, month=2, days_before=7):
    """A clock inside month ``month``'s lead window: the given number of days before its first Lagos day, mid-morning UTC."""
    start, _ = visits.month_window(reload(db, order_id), month)
    return datetime.combine(start - timedelta(days=days_before), datetime.min.time()) + timedelta(hours=9)


def month(db, order_id, k):
    return [s for s in slots(db, order_id) if s.month_index == k]


def staffed_order(db, client, user, **kw):
    """A paid three-month order whose two month-1 positions are accepted by two carers (who were nearby when it was paid, so wave 1
    offered them both). Returns ``(order_id, carer_one, carer_two)``."""
    a, b = candidate(db, 0), candidate(db, 1)
    oid = three_months(db, client, user, **kw)
    first, second = month(db, oid, 1)
    accept(db, first.booking_id, a.id)
    accept(db, second.booking_id, b.id)
    return oid, a, b


# --- when ----------------------------------------------------------------------------------------------------------------------------------
def test_nothing_is_created_before_the_lead_window_and_month_two_appears_inside_it(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    assert rollover.rollover_due_orders(db, due(db, oid, days_before=settings.CARE_PACKAGE_ROLLOVER_LEAD_DAYS + 1)) == 0
    assert month(db, oid, 2) == []
    assert rollover.rollover_due_orders(db, due(db, oid)) == 1
    two = month(db, oid, 2)
    assert [(s.provider_kind, s.ordinal, s.status, s.provider_pay_kobo) for s in two] == [
        ("carer", 1, "open", 6_800_000), ("carer", 2, "open", 6_800_000)]
    assert month(db, oid, 3) == []  # month 3 is not due yet


def test_month_two_starts_on_its_first_day_and_its_children_are_dispatched_like_month_one(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    candidate(db, 0)
    rollover.rollover_due_orders(db, due(db, oid))
    start, _ = visits.month_window(reload(db, oid), 2)
    for s in month(db, oid, 2):
        b = db.get(Booking, s.booking_id)
        first = datetime.fromisoformat(b.recurrence["start_date"]).date()  # the first WEEKDAY on or after the month's first day
        assert 0 <= (first - start).days <= 2 and first.weekday() < 5 and b.package_slot_id == s.id
        assert (b.service_type, b.dispatch_state, b.payment_status.value) == ("caregiver", "dispatching", "paid")
        assert (b.total_amount_kobo, b.service_fee_kobo, b.platform_fee_kobo) == (6_800_000, 6_800_000, 0)
        assert b.earnings_terms["visit_share_percent"] == 100
        assert db.query(BookingNotification).filter_by(booking_id=b.id, notification_type="new_booking").count() >= 1  # wave 1 went out


def test_the_next_month_is_created_when_its_own_lead_window_opens_and_a_finished_month_never_is(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    rollover.rollover_due_orders(db, due(db, oid, 2))
    assert [len(month(db, oid, k)) for k in (1, 2, 3)] == [2, 2, 0]
    assert rollover.rollover_due_orders(db, due(db, oid, 3)) == 1
    assert len(month(db, oid, 3)) == 2
    assert rollover.rollover_due_orders(db, due(db, oid, 3)) == 0  # and never a fourth: the term is three months

    other = three_months(db, client, patient.user)
    _, end2 = visits.month_window(reload(db, other), 2)
    late = datetime.combine(end2 + timedelta(days=1), datetime.min.time()) + timedelta(hours=9)  # month 2 is already over
    rollover.rollover_due_orders(db, late)
    assert month(db, other, 2) == []  # nobody can work a month that has ended


def test_a_one_month_order_an_unpaid_one_and_a_cancelled_one_are_left_alone(db, client, patient, fake_paystack):
    one = paid_order(db, client, patient.user)
    cancelled = three_months(db, client, patient.user)
    db.query(CarePackageOrder).filter(CarePackageOrder.id == cancelled).update({"status": "cancelled"})
    db.commit()
    assert rollover.rollover_due_orders(db, datetime.utcnow() + timedelta(days=25)) == 0
    assert month(db, one, 2) == [] and month(db, cancelled, 2) == []


def test_an_order_whose_first_month_was_never_staffed_is_not_rolled(db, client, patient, fake_paystack, monkeypatch):
    monkeypatch.setattr(staffing, "create_month", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("staffing bug")))
    oid = three_months(db, client, patient.user)  # paid, but month 1 could not be staffed
    assert slots(db, oid) == []
    assert rollover.rollover_due_orders(db, due(db, oid)) == 0 and slots(db, oid) == []  # staff_paid_orders makes month 1 first


# --- who ------------------------------------------------------------------------------------------------------------------------------------
def test_each_position_is_pre_assigned_to_last_months_holder_with_a_code_and_both_sides_told(db, client, patient, fake_paystack):
    oid, a, b = staffed_order(db, client, patient.user)
    assert rollover.rollover_due_orders(db, due(db, oid)) == 1
    one, two = month(db, oid, 2)
    assert (one.status, one.caregiver_id, two.status, two.caregiver_id) == ("filled", a.id, "filled", b.id)  # same position, same person
    for s, cg in ((one, a), (two, b)):
        child = db.get(Booking, s.booking_id)
        assert (child.status, child.caregiver_id, child.dispatch_state) == (BookingStatus.ACCEPTED, cg.id, "matched")
        assert child.visit_code_enc is not None and child.recurrence["visit_days"] >= 20
        note = db.query(BookingNotification).filter_by(booking_id=child.id, caregiver_id=cg.id, title="Your care package continues").one()
        assert note.response == "continued" and "month 2 of 3" in note.message
        assert db.query(BookingNotification).filter_by(booking_id=child.id, notification_type="new_booking", response=None).count() == 0
    team = client.get(f"/api/v1/packages/orders/{oid}", headers=auth_headers(patient.user)).json()
    assert team["staffing"] == "full"  # month 1 is still the current month and is full
    assert [(m["month_index"], m["status"]) for m in team["care_team"]] == [(1, "filled"), (1, "filled"), (2, "filled"), (2, "filled")]


@pytest.mark.parametrize("why", ["suspended", "lost_skill", "closed_account"])
def test_a_holder_who_is_no_longer_eligible_goes_to_ordinary_dispatch_and_the_other_position_still_continues(db, client, patient, fake_paystack, why):
    oid, a, b = staffed_order(db, client, patient.user)
    if why == "suspended":
        db.query(Caregiver).filter(Caregiver.id == a.id).update({"profile_status": "suspended"})
    elif why == "lost_skill":
        db.query(CaregiverSkill).filter_by(caregiver_id=a.id, service_type="caregiver").delete()
    else:
        db.query(User).filter(User.id == a.user_id).update({"is_active": False})
    db.commit()
    candidate(db, 3)  # someone else is nearby to be offered it
    rollover.rollover_due_orders(db, due(db, oid))
    one, two = month(db, oid, 2)
    assert (one.status, one.caregiver_id) == ("open", None)
    assert db.get(Booking, one.booking_id).dispatch_state == "dispatching"
    assert (two.status, two.caregiver_id) == ("filled", b.id)


def test_a_position_nobody_held_last_month_is_dispatched_normally(db, client, patient, fake_paystack):
    a = candidate(db, 0)
    oid = three_months(db, client, patient.user)
    accept(db, month(db, oid, 1)[0].booking_id, a.id)  # only carer 1 was ever filled
    rollover.rollover_due_orders(db, due(db, oid))
    one, two = month(db, oid, 2)
    assert (one.status, one.caregiver_id, two.status, two.caregiver_id) == ("filled", a.id, "open", None)


def test_a_replacement_who_took_over_mid_month_is_the_one_who_continues(db, client, patient, fake_paystack):
    oid, a, b = staffed_order(db, client, patient.user)
    from app.schemas.booking import BookingActionRequest
    from app.services.booking import BookingService
    first = month(db, oid, 1)[0]
    replacement = candidate(db, 4)  # nearby when a drops out, so the replacement wave offers it to them
    BookingService(db).handle_booking_action(first.booking_id, a.id, BookingActionRequest(action="cancel"))
    accept(db, first.booking_id, replacement.id)
    rollover.rollover_due_orders(db, due(db, oid))
    assert month(db, oid, 2)[0].caregiver_id == replacement.id  # who holds the position now, not who dropped out
    assert db.query(CaregiverDropout).filter_by(caregiver_id=a.id).count() == 1


# --- idempotent and race-safe -----------------------------------------------------------------------------------------------------------------
def test_running_twice_creates_nothing_the_second_time(db, client, patient, fake_paystack):
    oid, _a, _b = staffed_order(db, client, patient.user)
    when = due(db, oid)
    assert rollover.rollover_due_orders(db, when) == 1
    ids = [s.id for s in month(db, oid, 2)]
    assert rollover.rollover_due_orders(db, when) == 0 and rollover.rollover_due_orders(db, when) == 0
    assert [s.id for s in month(db, oid, 2)] == ids
    assert db.query(Booking).filter(Booking.package_slot_id.isnot(None)).count() == 4


def test_two_workers_at_once_create_one_set_of_children(db, client, patient, fake_paystack):
    oid, _a, _b = staffed_order(db, client, patient.user)
    when, barrier, out = due(db, oid), threading.Barrier(3), []

    def run():
        s = SessionLocal()
        try:
            barrier.wait()
            out.append(rollover.rollover_due_orders(s, when))
        finally:
            s.close()

    threads = [threading.Thread(target=run) for _ in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(out) == 1
    assert len(month(db, oid, 2)) == 2 and db.query(Booking).filter(Booking.package_slot_id.isnot(None)).count() == 4


def test_a_failure_in_one_order_never_stops_the_others_and_leaves_no_half_month(db, client, patient, fake_paystack, monkeypatch):
    bad, good = three_months(db, client, patient.user), three_months(db, client, patient.user)
    real = staffing.create_recurring_booking
    calls = {"n": 0}

    def flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 2:  # the second child of the first order
            raise RuntimeError("database trouble")
        return real(*a, **kw)

    monkeypatch.setattr(staffing, "create_recurring_booking", flaky)
    when = max(due(db, bad), due(db, good))
    assert rollover.rollover_due_orders(db, when) == 1  # one order rolled, the other failed whole
    counts = sorted(len(month(db, o, 2)) for o in (bad, good))
    assert counts == [0, 2]  # all or nothing per order
    monkeypatch.setattr(staffing, "create_recurring_booking", real)
    assert rollover.rollover_due_orders(db, when) == 1  # the next run finishes the other
    assert [len(month(db, o, 2)) for o in (bad, good)] == [2, 2]


# --- built from the sale -----------------------------------------------------------------------------------------------------------------------
def test_pay_and_pattern_are_the_ones_the_order_was_sold_with(db, client, patient, fake_paystack, monkeypatch):
    oid = three_months(db, client, patient.user)
    monkeypatch.setattr(settings, "CARE_PACKAGE_SLOT_PATTERN", "daily")
    db.query(CarePackagePayWeight).filter_by(kind="carer").update({"weight": 5})
    db.commit()
    rollover.rollover_due_orders(db, due(db, oid))
    for s in month(db, oid, 2):
        b = db.get(Booking, s.booking_id)
        assert (s.provider_pay_kobo, b.recurrence["pattern"], b.recurrence["minutes_per_day"]) == (6_800_000, "weekdays", 240)


def test_a_shorter_month_caps_the_visit_term_so_two_months_never_overlap(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    order = reload(db, oid)
    made = staffing.create_month(db, order, 2, datetime.utcnow(), start_date=visits.month_window(order, 2)[0], term_days_cap=10,
                                 continue_previous=False)
    db.commit()
    for child in made.created:
        start = datetime.fromisoformat(child.recurrence["start_date"]).date()
        assert (datetime.fromisoformat(child.recurrence["end_date"]).date() - start).days <= 9  # the last weekday within 10 days
    assert all(s.visit_days <= 8 for s in month(db, oid, 2))


def test_month_two_visits_do_not_overlap_month_one_for_a_caregiver_who_continues(db, client, patient, fake_paystack):
    oid, a, _b = staffed_order(db, client, patient.user)
    rollover.rollover_due_orders(db, due(db, oid))
    one, two = (db.get(Booking, s.booking_id) for s in month(db, oid, 1)[:1] + month(db, oid, 2)[:1])
    assert datetime.fromisoformat(one.recurrence["end_date"]) < datetime.fromisoformat(two.recurrence["start_date"])


# --- provider pay ------------------------------------------------------------------------------------------------------------------------------
def long_ago(db, booking, *, completed, caregiver, on_site_minutes=240):
    """Every day of the month's series far in the past; the first ``completed`` days were worked by ``caregiver`` (``on_site_minutes`` each)."""
    base = datetime.utcnow() - timedelta(days=90)
    for d in visit_days.days_of(db, booking):
        d.starts_at, d.ends_at = base + timedelta(days=d.day_index), base + timedelta(days=d.day_index, hours=4)
        if d.day_index <= completed:
            d.status, d.caregiver_id = "completed", caregiver.id
            d.actual_start_time, d.actual_end_time = d.starts_at, d.starts_at + timedelta(minutes=on_site_minutes)
    db.commit()


def worked_month(db, oid, cg, completed, k=2):
    """Month k's first position, held by ``cg``, with ``completed`` of its days worked in the past and the sweep closing the rest."""
    child = db.get(Booking, month(db, oid, k)[0].booking_id)
    long_ago(db, child, completed=completed, caregiver=cg)
    visit_days.sweep_missed(db)
    db.expire_all()
    return db.get(Booking, child.id)


def test_a_completed_month_two_child_credits_exactly_the_slots_share_once(db, client, patient, fake_paystack):
    oid, a, _b = staffed_order(db, client, patient.user)
    rollover.rollover_due_orders(db, due(db, oid))
    child = db.get(Booking, month(db, oid, 2)[0].booking_id)
    total = child.recurrence["visit_days"]
    done = worked_month(db, oid, a, completed=total - 1)  # the last day is missed and the sweep closes the month
    assert done.status == BookingStatus.COMPLETED
    [tx] = txs(db, a, type="earning")
    assert tx.amount == 6_800_000 and tx.status == "pending_clearance"  # the share, whole: no platform cut taken a second time
    assert month(db, oid, 2)[0].status == "done"
    assert visit_days.sweep_missed(db) == 0 and len(txs(db, a, type="earning")) == 1  # a second run credits nothing more


def test_short_attendance_holds_the_credit_but_a_month_long_child_is_never_held_as_a_short_visit(db, client, patient, fake_paystack):
    oid, a, _b = staffed_order(db, client, patient.user)
    rollover.rollover_due_orders(db, due(db, oid))
    child = db.get(Booking, month(db, oid, 2)[0].booking_id)
    worked_month(db, oid, a, completed=max(1, child.recurrence["visit_days"] // 4))
    [tx] = txs(db, a, type="earning")
    assert tx.status == "held" and tx.status_reason == visit_days.attendance_hold_reason(50)
    assert "short visit" not in (tx.status_reason or "").lower()  # the one-visit rule does not apply to a month of days


def test_a_replacement_who_closes_the_month_is_credited_the_whole_share_held_for_finance(db, client, patient, fake_paystack):
    oid, a, _b = staffed_order(db, client, patient.user)
    rollover.rollover_due_orders(db, due(db, oid))
    child = db.get(Booking, month(db, oid, 2)[0].booking_id)
    other = candidate(db, 5)
    days = visit_days.days_of(db, child)
    long_ago(db, child, completed=len(days) - 1, caregiver=a)
    for d in days[len(days) // 2:]:  # the second half of the month was worked by the replacement
        d.caregiver_id = other.id
    child.caregiver_id = other.id
    db.commit()
    visit_days.sweep_missed(db)
    [tx] = txs(db, other, type="earning")
    assert tx.amount == 6_800_000  # default 7: the month's one earning goes whole to whoever closes it, no pro-ration
    assert tx.status == "held" and tx.status_reason == visit_days.HOLD_CHANGED_HANDS  # and Finance releases it
    assert txs(db, a, type="earning") == []


def test_the_rollover_job_is_registered_and_runs_through_the_worker(db, client, patient, fake_paystack):
    import asyncio

    from app import worker
    assert "rollover_package_orders_job" in {c.coroutine.__name__ for c in worker.WorkerSettings.cron_jobs}
    assert asyncio.run(worker.rollover_package_orders_job({})) >= 0


# --- review fixes -------------------------------------------------------------------------------------------------------------------------------
def test_a_caregiver_who_walked_out_of_last_month_is_not_carried_into_the_next(db, client, patient, fake_paystack):
    oid, a, b = staffed_order(db, client, patient.user)
    first = month(db, oid, 1)[0]
    db.add(CaregiverDropout(caregiver_id=a.id, booking_id=first.booking_id, dropped_at=datetime.utcnow(), minutes_before_start=600, was_en_route=False))
    # the series nobody took over closed under the last person who worked it: the slot is `done` under the caregiver who dropped out
    db.query(CarePackageSlot).filter(CarePackageSlot.id == first.id).update({"status": "done", "caregiver_id": a.id})
    db.commit()
    candidate(db, 6)
    rollover.rollover_due_orders(db, due(db, oid))
    one, two = month(db, oid, 2)
    assert (one.status, one.caregiver_id) == ("open", None) and two.caregiver_id == b.id


def test_a_month_created_late_never_runs_past_its_own_window(db, client, patient, fake_paystack):
    oid, a, b = staffed_order(db, client, patient.user)
    start2, end2 = visits.month_window(reload(db, oid), 2)
    late = datetime.combine(end2 - timedelta(days=8), datetime.min.time()) + timedelta(hours=9)  # eight days before month 2 ends
    assert rollover.rollover_due_orders(db, late) == 1
    for s in month(db, oid, 2):
        r = db.get(Booking, s.booking_id).recurrence
        first, last = datetime.fromisoformat(r["start_date"]).date(), datetime.fromisoformat(r["end_date"]).date()
        assert start2 <= first and last <= end2 and (end2 - first).days <= 9


def test_month_one_is_capped_to_its_window_too(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    order = reload(db, oid)
    _, end1 = visits.month_window(order, 1)
    db.query(CarePackageSlot).filter(CarePackageSlot.order_id == oid).update({"booking_id": None})
    db.query(Booking).filter(Booking.package_slot_id.isnot(None)).update({"package_slot_id": None})
    db.query(CarePackageSlot).filter(CarePackageSlot.order_id == oid).delete()
    db.commit()
    made = staffing.create_month(db, order, 1, datetime.utcnow(), start_date=end1 - timedelta(days=5))
    db.commit()
    for child in made.created:
        assert datetime.fromisoformat(child.recurrence["end_date"]).date() <= end1


def test_a_month_the_cron_missed_does_not_block_the_later_ones(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    start3, _ = visits.month_window(reload(db, oid), 3)
    first_day_of_month_three = datetime.combine(start3, datetime.min.time()) + timedelta(hours=9)  # month 2 is over, never created
    assert rollover.rollover_due_orders(db, first_day_of_month_three) == 1
    assert month(db, oid, 2) == [] and len(month(db, oid, 3)) == 2

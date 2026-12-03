"""ADM-13/14: the admin console reads labels, never raw event or audit keys."""
import re

from app.db.models.whatsapp_booking import BOOKING_EVENTS
from app.services import admin_labels


def test_every_booking_event_has_a_label():
    missing = sorted(set(BOOKING_EVENTS) - set(admin_labels.EVENT_LABELS))
    assert missing == [], f"add a label for {missing} in app/services/admin_labels.py"


def test_every_booking_and_caregiver_audit_action_written_by_the_code_has_a_label():
    """The actions the booking timeline and the application history show: a new one needs a label too."""
    from pathlib import Path
    root = Path(admin_labels.__file__).resolve().parents[1]
    written = set()
    for path in list((root / "services").glob("*.py")) + list((root / "api").rglob("*.py")):
        written |= set(re.findall(r'action="((?:booking|caregiver|bank_account)\.[a-z_]+)"', path.read_text()))
    written |= {"caregiver_document.verified", "caregiver_document.rejected"}  # f"caregiver_document.{decision}"
    assert written, "the scan found nothing: the pattern is out of date"
    missing = sorted(written - set(admin_labels.ACTION_LABELS))
    assert missing == [], f"add a label for {missing} in app/services/admin_labels.py"


def test_an_unknown_key_still_reads_as_words():
    assert admin_labels.event_label("some_new_event") == "Some new event"
    assert admin_labels.action_label("payout.retry") == "Payout retry"
    assert admin_labels.action_label("booking.assign") == "Offered to a caregiver"


def test_offer_responses_read_as_words():
    assert admin_labels.offer_response_label("booking_cancelled") == "Offer withdrawn: booking cancelled"
    assert admin_labels.offer_response_label("something_new") == "Offer something new"

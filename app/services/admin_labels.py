"""Human labels for the keys the admin console shows: booking outbox events and admin audit actions.

The stored keys stay the source of truth (they are what the code, the audit log and the tests compare); these labels are
only for reading. A key without a label here still reads as words (``_humanise``), never as a raw dotted key, and every
response that carries a label also carries the key, so a console can map it differently if it wants to.
"""
from typing import Dict

# What the person was told (or is about to be told) about the booking: one entry per BookingEvent.event (a test keeps
# this map and ``BOOKING_EVENTS`` in step).
EVENT_LABELS: Dict[str, str] = {
    "payment_received": "Payment received",
    "payment_link_expiring": "Payment link expiring",
    "booking_cancelled_unpaid": "Cancelled: not paid in time",
    "payment_refund_pending": "Refund pending",
    "caregiver_assigned": "Caregiver assigned",
    "visit_code_issued": "Visit code issued",
    "caregiver_en_route": "Caregiver on the way",
    "visit_started": "Visit started",
    "visit_completed": "Visit completed",
    "booking_cancelled_by_caregiver": "Cancelled by the caregiver",
    "booking_cancelled_by_admin": "Cancelled by Oakly",
    "refund_flagged": "Refund flagged",
    "refund_processed": "Refund paid",
    "caregiver_reassigned": "Caregiver changed",
    "caregiver_dropped_replacing": "Caregiver dropped out, finding a replacement",
    "dropout_choice_needed": "Caregiver dropped out, family to choose",
    "dropout_handed_over": "Caregiver dropped out, handed to the team",
    "refund_needs_bank_details": "Refund needs bank details",
    "caregiver_arrived": "Caregiver arrived",
    "no_caregiver_found": "No caregiver found",
    "caregiver_booking_cancelled": "Caregiver told the visit is cancelled",
}

# How a caregiver's offer ended (BookingNotification.response on a "new_booking" offer).
OFFER_RESPONSE_LABELS: Dict[str, str] = {
    "accept": "Offer accepted",
    "declined": "Offer declined",
    "auto_declined": "Offer lapsed",
    "booking_cancelled": "Offer withdrawn: booking cancelled",
    "reassigned": "Offer withdrawn: given to another caregiver",
    "rescheduled": "Offer withdrawn: booking rescheduled",
    "continued": "Offer continued",
    "info": "Offer: caregiver asked for details",
}

# What an admin did. Keys are AdminAuditLog.action values.
ACTION_LABELS: Dict[str, str] = {
    # bookings
    "booking.assign": "Offered to a caregiver",
    "booking.force_assign": "Assigned a caregiver",
    "booking.reassign": "Changed the caregiver",
    "booking.redispatch": "Sent out again",
    "booking.cancel": "Cancelled the booking",
    "booking.correct_status": "Corrected the status",
    "booking.confirm_address": "Confirmed the address",
    "booking.flag_no_show": "Flagged a no-show",
    "booking.clinical_view": "Viewed clinical details",
    # caregivers
    "caregiver.view": "Viewed the application",
    "caregiver.approve": "Approved",
    "caregiver.reject": "Rejected",
    "caregiver.request_changes": "Asked for changes",
    "caregiver.reinstate": "Reinstated",
    "caregiver.suspend": "Suspended",
    "caregiver.auto_suspend": "Suspended automatically",
    "caregiver.skills_set": "Set the skills",
    "caregiver.identity_reset": "Reset the identity check",
    "caregiver.identity_decision": "Decided the identity check",
    "caregiver.background_check_decision": "Decided the background check",
    "caregiver.fallguard_training_set": "Recorded FallGuard training",
    "caregiver_document.verified": "Verified a document",
    "caregiver_document.rejected": "Rejected a document",
    "bank_account.change": "Bank account changed",
    "bank_account.name_approve": "Approved the bank account name",
    "bank_account.name_reject": "Rejected the bank account name",
}


def _humanise(key: str) -> str:
    words = key.replace(".", " ").replace("_", " ").strip()
    return words[:1].upper() + words[1:] if words else key


def event_label(key: str) -> str:
    return EVENT_LABELS.get(key) or _humanise(key)


def action_label(key: str) -> str:
    return ACTION_LABELS.get(key) or _humanise(key)


def offer_response_label(key: str) -> str:
    return OFFER_RESPONSE_LABELS.get(key) or f"Offer {_humanise(key).lower()}"

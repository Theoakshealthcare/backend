"""Telling the caregiver what Finance decided about a payout account that was held for a holder-name review.

Same shape as ``kyc_notify``: push through the Expo service plus the ``caregiver_decision`` e-mail, best effort, sent AFTER the
decision is committed, and nothing here raises. The caregiver's app also reads the held state from ``GET /caregiver/wallet`` and
``GET /caregiver/bank-account``, so a notification is never the source of truth.

The wording is deliberately plain and coarse: it never says which name the account is held in, and the reviewer's reason (free text
written for Finance) never leaves the server. A rejection says what to do next.
"""
import logging
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import settings
from app.services import email as email_service
from app.services import push as push_service

logger = logging.getLogger(__name__)

APPROVED, REJECTED = "approved", "rejected"
COPY = {
    APPROVED: ("Payout account approved",
               "Your payout account has been checked and approved. Payouts to it will go out on the next payout day."),
    REJECTED: ("Payout account not accepted",
               "We could not accept the payout account you saved because the account name does not match your profile. "
               "Please add an account in your own name in the Bank account screen, or contact support if you think this is a mistake."),
}
PUSH_TYPE = {APPROVED: "bank_account_approved", REJECTED: "bank_account_rejected"}


def deliver(db: Session, *, kind: str, user_id: UUID, email: str | None, full_name: str) -> None:
    """Push and e-mail the caregiver. Never raises."""
    heading, message = COPY[kind]
    try:
        push_service.get_push_service().send_to_users(db, [user_id], title=heading, body=message, data={"type": PUSH_TYPE[kind]})
    except Exception:  # noqa: BLE001 - push is best effort
        logger.warning("bank decision push failed kind=%s", kind, exc_info=True)
    if not email:
        return
    try:
        body = email_service.render_template(
            "caregiver_decision", {"project_name": settings.PROJECT_NAME, "heading": heading, "message": message,
                                   "full_name": full_name, "reason": None, "items": None, "note": None})
        email_service.send_email(email, f"{settings.PROJECT_NAME} - {heading}", body)
    except Exception:  # noqa: BLE001
        logger.warning("bank decision email failed kind=%s", kind, exc_info=True)

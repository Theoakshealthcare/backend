"""The refusal every FallGuard service raises and the endpoints turn into ``HTTPException(detail={code, message[, question_id][, fields]})``,
plus the one rule for an ``Idempotency-Key`` header (handover PDF section 8: every write accepts one)."""

import re
from typing import Dict, Optional

from app.services.fallguard_consent import ConsentError  # noqa: F401  (re-exported: the endpoints catch both)


class FallGuardSubmissionError(Exception):
    """A request the server refuses. ``code`` and ``message`` are stable: the app may switch on them. HTTP 422 unless
    ``http_status`` says otherwise (403 consent, 404, 409 reused key or no carer, 429 rate limit, 502/503 delivery or scoring)."""

    def __init__(self, code: str, message: str, question_id=None, fields: Optional[Dict[str, object]] = None,
                 http_status: int = 422):
        super().__init__(message)
        self.code, self.message, self.question_id = code, message, question_id
        self.fields, self.http_status = dict(fields or {}), http_status


_KEY = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")


def parse_idempotency_key(header: Optional[str]) -> Optional[str]:
    """The key as sent, or None when the header is absent. A malformed key is a 422, never silently ignored: a client that
    believes it is idempotent and is not would double-submit on a retry."""
    if header is None:
        return None
    key = header.strip()
    if not _KEY.match(key):
        raise FallGuardSubmissionError(
            "fallguard_invalid_idempotency_key",
            "The Idempotency-Key must be 8 to 128 letters, digits or - _ . : characters.",
            fields={"Idempotency-Key": "invalid"})
    return key

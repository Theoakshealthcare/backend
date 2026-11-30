"""Caregiver own-documentation schemas (see app/services/visit_documentation.py)."""

from datetime import datetime
from typing import Annotated, List, Optional
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

DocumentText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class DocumentIn(BaseModel):
    body: DocumentText = Field(description="The caregiver's own note for this visit. Private: never shown to the family.")
    client_entry_id: Optional[UUID] = Field(None, description="The phone's idempotency key, minted once per Save. A retry with the "
                                                              "same id returns the stored entry (200) instead of a second one. "
                                                              "The `Idempotency-Key` header is accepted as a synonym.")
    client_created_at: Optional[datetime] = Field(None, description="The phone's clock when the entry was written (audit). "
                                                                    "A closed window still accepts an entry written inside it.")
    addendum_to_id: Optional[UUID] = Field(None, description="Make this a follow-up to one of your earlier entries on this visit.")


class DocumentOut(BaseModel):
    id: UUID
    booking_id: UUID
    plan_id: Optional[UUID] = Field(None, description="The client's active care plan when it was written; null if none.")
    body: str
    created_at: datetime = Field(description="When the server saved it: authoritative, shown to the caregiver with date and time.")
    client_created_at: Optional[datetime] = Field(None, description="When the phone says it was written; null when sent online "
                                                                    "without one.")
    addendum_to_id: Optional[UUID] = Field(None, description="The earlier entry this one continues; null for a first entry.")


class DocumentList(BaseModel):
    items: List[DocumentOut] = Field(description="The caller's own entries for this visit, newest first.")
    can_add: bool = Field(description="false once the 2-hour window after the visit has closed.")
    closes_at: Optional[datetime] = Field(None, description="When adding closes (2 h after completion); null while the visit "
                                                            "is in progress.")
    readable_until: Optional[datetime] = Field(None, description="When the caregiver stops seeing their entries (24 h after "
                                                                 "the visit ended); null until the visit is completed.")


class AdminDocumentAuthor(BaseModel):
    id: UUID
    name: str


class AdminDocumentOut(DocumentOut):
    caregiver: AdminDocumentAuthor


class AdminDocumentList(BaseModel):
    items: List[AdminDocumentOut]
    total: int
    limit: int
    offset: int

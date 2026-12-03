"""A caregiver's monthly payslip as a PDF (CG-X, verification pass 2026-12-02): ``GET /caregiver/wallet/payslip?format=pdf``.

The app used to build a plain ``.txt`` on the phone; the owner asked for a real PDF from the server. **Generated on demand and never
stored.** It lists every earning of the month with where it stands (the CSV lists released earnings only, so pending and held visits
were missing), a total per status, and the money that left the wallet (payouts to the bank, refund take-backs).

Two layers, like ``fallguard_pdf``: ``build`` is pure (rows in, sections out, testable without reading a PDF) and ``render`` turns the
sections into bytes with reportlab, with the same embedded DejaVu Sans (a Yoruba name needs letters the built-in fonts lack).

The month is a calendar month of ``created_at`` in UTC, the same window as the CSV. Amounts are integer kobo printed as naira. No
patient name, address or condition appears: a line names the visit by its booking code only.
"""

import io
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

from app.db.models.caregiver import (
    EARNING_TYPES, TX_HELD, TX_LATE_CANCEL, TX_PAYOUT, TX_PENDING_CLEARANCE, TX_REFUND_TAKE_BACK, TX_SUCCESSFUL, TX_VOIDED, TX_WITHDRAWAL,
)
from app.services.fallguard_pdf import _fonts, _nfc, escape

LAGOS = ZoneInfo("Africa/Lagos")
FOOTNOTE = ("Amounts are in Nigerian naira. Only the Available total is in your balance; Pending earnings become available after the "
            "clearing period, and earnings under review are paid once Oakly has checked the visit.")
PAYOUT_STATUS = {"pending_approval": "Waiting for approval", "pending": "On its way to your bank", "successful": "Paid",
                 "failed": "Failed, back in your balance", "cancelled": "Cancelled, back in your balance"}

# (status, heading, note): earnings, in the order a caregiver cares about
EARNING_SECTIONS = (
    (TX_SUCCESSFUL, "Available", "Cleared and in your balance."),
    (TX_PENDING_CLEARANCE, "Pending", "Clearing after the visit; paid out once available."),
    (TX_HELD, "Under review", "Oakly is reviewing these visits before they are paid."),
    (TX_VOIDED, "Cancelled", "Not paid."),
)


@dataclass
class Line:
    when: datetime
    title: str
    detail: str
    amount_kobo: int


@dataclass
class Section:
    heading: str
    note: Optional[str]
    lines: List[Line] = field(default_factory=list)

    @property
    def total_kobo(self) -> int:
        return sum(line.amount_kobo for line in self.lines)


@dataclass
class Payslip:
    caregiver_name: str
    month: datetime  # the first day of the month
    sections: List[Section]
    generated_at: datetime

    @property
    def empty(self) -> bool:
        return not any(s.lines for s in self.sections)


def naira(kobo: int) -> str:
    sign = "-" if kobo < 0 else ""
    return f"{sign}₦{abs(kobo) / 100:,.2f}"


def _title(tx: Any, code: Optional[str]) -> str:
    if tx.type == TX_LATE_CANCEL:
        return f"Late cancellation pay{f', visit {code}' if code else ''}"
    if tx.type in (TX_PAYOUT, TX_WITHDRAWAL):
        return "Payout to your bank"
    if tx.type == TX_REFUND_TAKE_BACK:
        return f"Taken back after a refund{f', visit {code}' if code else ''}"
    return f"Visit {code}" if code else "Visit"


def build(caregiver_name: str, month: datetime, rows: Iterable[Tuple[Any, Optional[str]]], now: datetime) -> Payslip:
    """``rows``: (transaction, booking code or None), any order. Earnings go under their status; payouts and take-backs under
    "Money out" (a take-back is printed negative). Sections with no line are left out."""
    rows = sorted(rows, key=lambda r: (r[0].created_at, str(r[0].id)))
    sections = [Section(heading, note) for _, heading, note in EARNING_SECTIONS]
    by_status = {status: sections[i] for i, (status, _, _) in enumerate(EARNING_SECTIONS)}
    money_out = Section("Money out", "Payouts to your bank and earnings taken back after a refund.")
    for tx, code in rows:
        amount = int(tx.amount or 0)
        if tx.type in EARNING_TYPES and tx.status in by_status:
            # an earning's reference IS its booking code, already in the title: printed once (L-2)
            detail = "" if code and tx.reference == code else (tx.reference or "")
            by_status[tx.status].lines.append(Line(tx.created_at, _title(tx, code), detail, amount))
        elif tx.type in (TX_PAYOUT, TX_WITHDRAWAL):
            money_out.lines.append(Line(tx.created_at, _title(tx, code), PAYOUT_STATUS.get(tx.status, tx.status), amount))
        elif tx.type == TX_REFUND_TAKE_BACK and tx.status == TX_SUCCESSFUL:  # a voided one only shrank a pending earning
            money_out.lines.append(Line(tx.created_at, _title(tx, code), tx.narration or "", -abs(amount)))
    return Payslip(caregiver_name, month, [s for s in sections + [money_out] if s.lines], now)


def render(slip: Payslip) -> bytes:
    """The payslip as an A4 PDF: a heading, one table per section with its total, the footnote and a page number."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    regular, bold = _fonts()
    base = ParagraphStyle("base", fontName=regular, fontSize=10, leading=13)
    title = ParagraphStyle("title", parent=base, fontName=bold, fontSize=18, leading=23, spaceAfter=4)
    h2 = ParagraphStyle("h2", parent=base, fontName=bold, fontSize=13, leading=17, spaceBefore=12, spaceAfter=2)
    small = ParagraphStyle("small", parent=base, fontSize=9, leading=12, textColor=colors.HexColor("#555555"))
    right = ParagraphStyle("right", parent=base, alignment=2)
    right_bold = ParagraphStyle("right_bold", parent=right, fontName=bold)

    def p(text: str, style: ParagraphStyle = base) -> Paragraph:
        return Paragraph(escape(_nfc(text)), style)

    month_label = slip.month.strftime("%B %Y")
    story: List[Any] = [
        p(f"Oakly payslip: {month_label}", title),
        p(slip.caregiver_name),
        p(f"Made on {slip.generated_at.replace(tzinfo=ZoneInfo('UTC')).astimezone(LAGOS).strftime('%d %b %Y, %I:%M %p')} (Lagos time)",
          small),
    ]
    if slip.empty:
        story += [Spacer(1, 10), p(f"No earnings or payouts in {month_label}.")]
    for section in slip.sections:
        story.append(p(f"{section.heading} ({len(section.lines)}, {naira(section.total_kobo)})", h2))
        if section.note:
            story.append(p(section.note, small))
        rows = [[p(line.when.replace(tzinfo=ZoneInfo("UTC")).astimezone(LAGOS).strftime("%d %b %Y")), p(line.title), p(line.detail, small),
                 p(naira(line.amount_kobo), right)] for line in section.lines]
        rows.append(["", p("Total", ParagraphStyle("tb", parent=base, fontName=bold)), "", p(naira(section.total_kobo), right_bold)])
        table = Table(rows, colWidths=[28 * mm, 62 * mm, 50 * mm, 30 * mm])
        table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                   ("LINEBELOW", (0, 0), (-1, -2), 0.25, colors.HexColor("#CCCCCC")),
                                   ("LINEABOVE", (0, -1), (-1, -1), 0.75, colors.HexColor("#333333")),
                                   ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
        story += [Spacer(1, 4), table]
    story += [Spacer(1, 14), p(FOOTNOTE, small)]

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(regular, 8)
        canvas.setFillColor(colors.HexColor("#555555"))
        canvas.drawString(20 * mm, 10 * mm, f"Oakly payslip, {month_label}")
        canvas.drawRightString(A4[0] - 20 * mm, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
                            title=f"Oakly payslip {month_label}", author="Oakly", subject="Caregiver payslip", invariant=1)
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()

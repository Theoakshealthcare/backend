"""The FallGuard result summary as a PDF (handover PDF sections 8 and 17: ``GET /assessments/{id}/pdf``).

**Generated on demand and never stored** (PDF section 17). It holds exactly what the PDF lists: the person's name, the assessment
date, the tier, the reasons, all recommendations, a summary of the answers, the three versions and the disclaimer. Nothing else:
no date of birth, no free text (C7), no demographics (C8), no email or phone, no ids except the result's own.

Two layers, so the content can be tested without reading a PDF:

* ``build_document`` is pure: the stored result and the person's name in, a plain list of blocks out. Every sentence in it is either
  the PDF's own wording (``content_v2_0.json``: the tier meaning, the provisional and prompt-attention messages, the disclaimer), the
  gate sentences and ``explain`` strings the app screen shows, the recommendation text as stored with the result, or a label from the
  questionnaire JSON. The headings are the only words written here.
* ``render`` turns the blocks into bytes with reportlab. DejaVu Sans is embedded (``fallguard_data/fonts``, licence beside it) because the
  built-in PDF fonts have no ẹ, ọ or ṣ, which a Yoruba name needs; text is normalised to NFC so a name typed with combining marks
  still draws as one letter.

The tier is the server's (``final_tier``); this file never works one out. An under-60 result prints the referral message and no tier; a
row of the retired 24-question screener has nothing to print and is refused by the caller.
"""

import io
import unicodedata
from html import escape as _html_escape
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from app.core.config import settings
from app.services import fallguard_questionnaire as questionnaire

FONT_DIR = Path(__file__).parent / "fallguard_data" / "fonts"
TIER_LABELS = {"LOW": "Low risk", "INTERMEDIATE": "Intermediate risk", "HIGH": "High risk"}
# The handover's tier colours (section 10, contrast 4.5:1 or better on white). The tier WORD is always printed beside the colour.
TIER_COLOURS = {"LOW": "#1E7B34", "INTERMEDIATE": "#B45F06", "HIGH": "#C0392B"}
SKIPPED_PART_B = "I don't know"
NOT_ANSWERED = "Not answered"
_TEXT_ITEMS = ("C7", "C8")  # free text and demographics: never printed
Block = Tuple[Any, ...]


def escape(text: str) -> str:
    """Make text safe inside reportlab's Paragraph markup (it reads & < > as markup). Quotes need no escaping in element text."""
    return _html_escape(text, quote=False)


class NothingToPrint(Exception):
    """The assessment has no v2.0 result (a row of the retired screener), so there is no summary to make."""


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


_UNMATCHED = object()


def _label(item: Dict[str, Any], code: Any) -> Any:
    """The questionnaire's label for a code, or ``_UNMATCHED`` when the code is not one of the item's options."""
    for option in item.get("options", []):
        if type(option["code"]) is type(code) and option["code"] == code:
            return questionnaire.say(option.get("label")) or str(code)
    return _UNMATCHED


def answer_text(item: Dict[str, Any], value: Any) -> Optional[str]:
    """One stored answer as words, from the questionnaire's own labels. ``UNKNOWN`` is "I don't know" (Part B only). Returns None for a
    value that is not one of the item's codes: only the questionnaire's own words are ever printed, never what a client sent (an under-60
    submit is not shape-checked by the scoring library, so a stored value can be anything)."""
    if value in (None, "", []):
        return NOT_ANSWERED
    if value == "UNKNOWN":
        return SKIPPED_PART_B
    values = value if isinstance(value, list) else [value]
    labels = [_label(item, v) if isinstance(v, (str, int)) and not isinstance(v, bool) else _UNMATCHED for v in values]
    if any(label is _UNMATCHED for label in labels):
        return None
    return ", ".join(labels)


def answer_summary(answers: Dict[str, Any]) -> List[Tuple[str, str]]:
    """(question, answer) for every coded item the person answered, in questionnaire order. Part A to C only, free text left out."""
    out: List[Tuple[str, str]] = []
    for item_id in questionnaire.ITEM_ORDER:
        item = questionnaire.ITEMS[item_id]
        if item["type"] in ("derived", "text_list", "demographics") or item_id in _TEXT_ITEMS:
            continue
        part = answers.get(f"part_{item['part'].lower()}") or {}
        if item_id not in part:
            continue
        said = answer_text(item, part[item_id])
        if said is not None:  # a value that is not one of the item's codes is left out, not printed
            out.append((questionnaire.say(item.get("text")) or item_id, said))
    return out


def _why_lines(result: Dict[str, Any]) -> List[str]:
    sentences = questionnaire.CONTENT["gate_reasons"]["sentences"]
    lines = [sentences[code] for code in result.get("gate_reasons") or [] if code in sentences]  # a code with no sentence prints nothing
    unknown = set(result.get("unknown_items") or [])
    for item_id in result.get("top_factors") or []:
        item = questionnaire.ITEMS.get(item_id)
        if not item or not item.get("explain"):
            continue
        if item_id in unknown:  # scored 1 but the person did not say it applies: show the question, not "You have ..."
            lines.append(f"Not answered: {questionnaire.say(item.get('text'))}")
        else:
            lines.append(questionnaire.say(item["explain"]) or "")
    return [line for line in lines if line]


why_lines = _why_lines  # the same sentences the clinician's review screen shows


def _local(created_at: datetime) -> datetime:
    """The stored time is naive UTC; the person's date is the Lagos date (the same rule as the assessment date)."""
    return created_at.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(settings.HOME_TIMEZONE))


def assessment_date_text(created_at: Optional[datetime]) -> str:
    if created_at is None:
        return ""
    local = _local(created_at)
    return f"{local.day} {local.strftime('%B %Y')}"


def file_name(created_at: Optional[datetime]) -> str:
    """The suggested file name: only the Lagos date, never a name or an id."""
    return f"fallguard-result-{_local(created_at):%Y-%m-%d}.pdf" if created_at else "fallguard-result.pdf"


def build_document(*, name: str, created_at: Optional[datetime], answers: Dict[str, Any], result: Dict[str, Any],
                   recommendations: Dict[str, List[Dict[str, Any]]], questionnaire_version: Optional[str],
                   algorithm_version: Optional[str], content_version: Optional[str],
                   override: Optional[Dict[str, Any]] = None) -> List[Block]:
    """The blocks of the summary. Pure. Raises ``NothingToPrint`` when there is no v2.0 result. ``override`` is what the patient may
    see of a clinician's review (``overridden_view``: label, tier, original_tier, reviewed_at; never the reason or the note): the PDF
    then prints both tiers, the reviewed one as the result and the original beside it."""
    if not result:
        raise NothingToPrint()
    messages = questionnaire.CONTENT["messages"]
    blocks: List[Block] = [("title", "Oakly FallGuard result"), ("kv", "Name", name), ("kv", "Assessment date", assessment_date_text(created_at))]
    if result.get("urgent"):
        blocks.append(("alert", messages["urgent.message"]))
    if result.get("eligible") is False:
        blocks.append(("p", messages["referral.under60"]))
    else:
        original = result["final_tier"]
        tier = override["tier"] if override else original
        if override:
            blocks.append(("note", override["label"]))
        blocks.append(("tier", TIER_LABELS[tier], TIER_COLOURS[tier], messages[f"result.{tier.lower()}"]))
        if override:
            blocks.append(("kv", "Original result", TIER_LABELS[override["original_tier"]]))
            blocks.append(("kv", "Reviewed on", assessment_date_text(override["reviewed_at"])))
        if result.get("provisional") or result.get("incomplete"):
            blocks.append(("note", messages["provisional.label"]))
        if result.get("prompt_attention"):
            blocks.append(("note", messages["prompt.message"]))
        why = _why_lines(result)
        if why:
            blocks += [("h2", "Why the original result" if override else "Why this result"), ("bullets", why)]
        everything = recommendations.get("all") or []
        if everything:
            blocks += [("h2", "What you can do"), ("bullets", [r["text"] for r in everything if r.get("text")])]
    summary = answer_summary(answers)
    if summary:
        blocks += [("h2", "Your answers"), ("qa", summary)]
    versions = f"Questions {questionnaire_version}, scoring {algorithm_version}, content {content_version}"
    blocks += [("h2", "About this summary"), ("p", messages["disclaimer"]), ("small", versions)]
    return blocks


def _fonts() -> Tuple[str, str]:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    if "FGSans" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("FGSans", str(FONT_DIR / "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont("FGSans-Bold", str(FONT_DIR / "DejaVuSans-Bold.ttf")))
    return "FGSans", "FGSans-Bold"


def render(blocks: List[Block]) -> bytes:
    """The blocks as a PDF. A4, 200%-friendly sizes (11 pt body), the tier word beside its colour, a page number on each page."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    regular, bold = _fonts()
    base = ParagraphStyle("base", fontName=regular, fontSize=11, leading=15, alignment=TA_LEFT)
    styles = {
        "title": ParagraphStyle("title", parent=base, fontName=bold, fontSize=20, leading=25, spaceAfter=8),
        "h2": ParagraphStyle("h2", parent=base, fontName=bold, fontSize=14, leading=18, spaceBefore=14, spaceAfter=4),
        "small": ParagraphStyle("small", parent=base, fontSize=9, leading=12, textColor=colors.HexColor("#555555")),
        "note": ParagraphStyle("note", parent=base, fontName=bold),
        "alert": ParagraphStyle("alert", parent=base, fontName=bold, fontSize=12, leading=16, textColor=colors.HexColor("#7B0000"),
                                borderColor=colors.HexColor("#7B0000"), borderWidth=1.5, borderPadding=6, spaceBefore=6, spaceAfter=10),
    }

    def para(text: str, style: str = "base") -> Paragraph:
        return Paragraph(escape(_nfc(text)), styles.get(style, base))

    story: List[Any] = []
    for block in blocks:
        kind = block[0]
        if kind == "kv":
            story.append(Paragraph(f"<b>{escape(_nfc(block[1]))}:</b> {escape(_nfc(block[2]))}", base))
        elif kind == "tier":
            _, word, colour, meaning = block
            story += [Spacer(1, 6), Paragraph(f'<font color="{colour}"><b>{escape(word)}</b></font>', ParagraphStyle(
                "tier", parent=base, fontName=bold, fontSize=18, leading=22)), para(meaning)]
        elif kind == "bullets":
            story.append(ListFlowable([ListItem(para(t), leftIndent=12) for t in block[1]], bulletType="bullet", leftIndent=12,
                                      bulletFontName=regular))
        elif kind == "qa":
            rows = [[para(q), para(a, "note")] for q, a in block[1]]
            table = Table(rows, colWidths=[110 * mm, 60 * mm], repeatRows=0)
            table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#CCCCCC")),
                                       ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
            story.append(table)
        else:
            story.append(para(block[1], kind))

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(regular, 8)
        canvas.setFillColor(colors.HexColor("#555555"))
        canvas.drawString(20 * mm, 10 * mm, "Oakly FallGuard result summary")
        canvas.drawRightString(A4[0] - 20 * mm, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
                            title="Oakly FallGuard result", author="Oakly", subject="FallGuard result summary", invariant=1)
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()

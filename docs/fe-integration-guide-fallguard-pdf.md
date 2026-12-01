# FE integration guide: patient app, FallGuard result summary PDF

| | |
|---|---|
| **Backend work package** | branch `feature/fallguard-result-pdf` (migration `0047_fallguard_audit_log`, stacked on backend #108 / `0045`) |
| **Audience** | `apps/patient`, the result screen's "Download PDF" and "Share" (handover PDF screen S11). **The app buttons are not built yet**; this guide is the contract. |
| **Base URL** | `http://127.0.0.1:8000` for the local run; the path starts with `/api/v1` |
| **Source of truth** | Every status, header and error below was **copied from a real response** captured by `scripts/capture_fallguard_pdf.py` against the running API (accounts registered through the endpoints, a scratch database migrated to head). Files: [`docs/fe-captures/fallguard-pdf/`](fe-captures/fallguard-pdf/). The PDF is binary, so its capture holds the headers, the size, and **the text read back out of the downloaded file with `pdftotext`**, which is what is really printed. |
| **Spec** | Handover PDF sections 8 (`GET /assessments/{id}/pdf`), 14 (every export is audited) and 17 ("Generated on demand, not stored"). |

## 0. How to read this guide

- Examples are generated, not typed: `poetry run python -m scripts.render_fe_guide docs/fe-integration-guide-fallguard-pdf.md docs/fe-captures/fallguard-pdf` (`--check` fails if stale).
- All data is placeholder (`example.com`, "Ada Placeholder"). Timestamps and ids are from the local run.

## 1. The endpoint: `GET /api/v1/fallguard/assessments/{assessment_id}/pdf`

Patient only. Send the normal `Authorization: Bearer ...`. The answer is **the file itself** (`application/pdf`), not JSON. It is made when asked and never stored, so there is nothing to cache and no link to share.

<!-- capture: 003-p-pdf.json response.headers -->
```json
{
  "content-disposition": "attachment; filename=\"fallguard-result-2026-12-01.pdf\"",
  "cache-control": "no-store",
  "content-type": "application/pdf"
}
```

<!-- capture: 003-p-pdf.json response.body keys=bytes,starts_with -->
```json
{
  "bytes": 24690,
  "starts_with": "%PDF-"
}
```

- The suggested file name is in `Content-Disposition` (`fallguard-result-<date>.pdf`, the date in Lagos, like the date printed in the file). Use it, or name the file yourself.
- `Cache-Control: no-store`: do not keep the bytes in a cache or an image store.
- **Download it as bytes.** An `Accept: application/json` header or a JSON parser on this call will fail; read the body as a blob/array buffer and write it to a temporary file.

### 1.1 What is printed (read back from the file)

<!-- capture: 003-p-pdf.json response.body path=text_read_back_with_pdftotext first=40 -->
```json
[
  " Oakly FallGuard result",
  " Name: Ada Placeholder",
  " Assessment date: 1 December 2026",
  "",
  " High risk",
  " Several factors raise your risk. You have several factors that raise your risk of falling.",
  " A clinical assessment is recommended.",
  "",
  " Why this result",
  " • You told us you have fallen once in the last 12 months.",
  " • You told us you sometimes or often feel unsteady when standing or walking.",
  " • You told us you worry a lot about falling.",
  " • Pain or stiffness makes walking harder",
  " • Your usual footwear gives little support or grip",
  " • You use a walking aid",
  "",
  " What you can do",
  " • A clinical assessment is recommended. A nurse can visit you at home to look at",
  "   your balance, medicines, eyesight, home and more.",
  " • Strength and balance exercise is the best-proven way to reduce falls. Join a",
  "   structured programme such as a supervised class, Tai Chi or a physiotherapist-led",
  "   plan.",
  " • Book a nurse home visit to look at your risk in more detail.",
  " • Some medicines can make falls more likely. Do not stop any medicine on your",
  "   own. Ask a pharmacist or doctor to review all your medicines, including herbal",
  "   ones.",
  " • Feeling dizzy when you stand up should be checked. Stand up slowly and tell a",
  "   nurse or doctor.",
  " • Plan for what to do if you fall: keep a phone within reach, know how to get help,",
  "   and ask a clinician about bone health.",
  " • Make your home safer. Fix or remove the hazards you ticked, add handrails and",
  "   non-slip mats, and keep a rechargeable lamp or torch for power cuts.",
  " • Have your eyes checked every year. If you wear multifocal glasses, take extra care",
  "   outside and on stairs.",
  " • Wear well-fitting shoes with a firm sole and grip. See a nurse or foot specialist",
  "   about foot pain or numbness.",
  " • Bladder urgency and night-time toilet trips can lead to falls. A nurse or doctor can",
  "   help.",
  " • Pain or stiffness that makes walking harder can often be treated. Speak to a nurse,",
  "   physiotherapist or doctor."
]
```

The page holds exactly what the handover lists: **name, assessment date, tier, reasons, all recommendations, a summary of the answers, the three versions and the disclaimer.** It never holds the date of birth, free text (C7), the C8 demographics, an e-mail or a phone number. Every sentence is the server's wording (the PDF's tier meaning, the gate sentences and `explain` strings the result screen shows, the stored recommendations, the questionnaire's own answer labels). An **Urgent** result starts with the Urgent message in a box; a **provisional** result carries the provisional label; **prompt attention** carries its sentence. The tier is the server's `final_tier`; the file is made from the stored result, so it always agrees with the result screen.

An under-60 result prints the referral sentence and **no tier**:

<!-- capture: 004-p-pdf-under-60.json response.body path=text_read_back_with_pdftotext first=6 -->
```json
[
  " Oakly FallGuard result",
  " Name: Ada Placeholder",
  " Assessment date: 1 December 2026",
  " This screener is designed for people aged 60 and over. If you have fallen or feel",
  " unsteady, please speak to a nurse or doctor.",
  ""
]
```

### 1.2 Errors

| Capture | Status | Body |
|---|---|---|
| `005` another patient's id | 404 | `detail.code` `fallguard_assessment_not_found` |
| `006` an id that does not exist | 404 | the **same** body (no hint that an id exists) |
| `007` a caregiver token | 403 | FastAPI's own |
| `008` no token | 401 | FastAPI's own |

<!-- capture: 005-p2-pdf-other-patient.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_assessment_not_found",
    "message": "That assessment was not found."
  }
}
```

A check from before FallGuard 2.0 (the old 24-question screener) has no summary: **404 `fallguard_no_summary`** ("This check has no summary to download."). **[not live]** (asserted in `app/tests/test_fallguard_pdf.py`; the scratch database had no old row.) The app should not offer the button for a row with no tier.

A malformed id is a 422 with FastAPI's list-shaped `detail` **[not live]** (asserted in the tests). No consent is needed to download your own result.

### 1.3 The audit record

Every download that succeeds writes one row to the append-only audit table (who, what, when; ids and an action word only). Failures write none. The app cannot read it.

<!-- capture: 009-db-audit-rows.json response.body -->
```json
[
  {
    "action": "RESULT_PDF_EXPORTED",
    "object_type": "assessment",
    "actor_role": "CLIENT",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "RESULT_PDF_EXPORTED",
    "object_type": "assessment",
    "actor_role": "CLIENT",
    "has_subject": true,
    "has_actor": true
  }
]
```

## 2. UX consequences the app must surface

1. **The file carries the person's name and their result.** Before the share sheet opens say who it will go to ("Choose who to send this to"); never share silently, never attach it to anything automatically.
2. **Show "Download PDF" and "Share" only on a result that has a tier or the under-60 referral**, never on a row from before FallGuard 2.0 (it would be a 404).
3. **Do not keep the file.** Write it to a temporary location, hand it to the share sheet, and delete it afterwards. Do not put it in the photo library or in a synced folder.
4. **Do not log the file or its name** (the file name holds only a date, but the bytes are health data).
5. **A failed download is not "no result".** Say "We could not prepare your summary. Try again." and keep the result screen as it is. A 404 here means the result is not this person's: send them back to history.
6. Downloads are audited: do not retry in a loop.
7. **The print uses the DRAFT gate-reason sentences until the clinical lead approves them**, exactly as the result screen does; nothing in the app needs to change when the wording does.

## 3. Verification table

| Behaviour | Verified live? | Evidence / reason |
|---|---|---|
| 200 with `application/pdf`, `no-store`, attachment file name, the file starts `%PDF-` | **Yes** | 003 |
| The printed text: name, date, tier, reasons, all recommendations, answers, versions, disclaimer | **Yes** (read back with `pdftotext`) | 003 |
| An under-60 summary: referral sentence, no tier | **Yes** | 004 |
| Other patient and unknown id: the same 404; caregiver 403; no token 401 | **Yes** | 005 to 008 |
| One audit row per successful download, none for failures | **Yes** (direct table read) | 009 |
| 404 `fallguard_no_summary` for a pre-2.0 check; bad id 422; no consent needed | No (**unit tests only**) | `app/tests/test_fallguard_pdf.py` |
| Diacritics in a name (ẹ, ọ, ṣ) draw correctly; very long content paginates | No (**unit tests only**, with `pdftotext` where installed) | `app/tests/test_fallguard_pdf.py` |
| Opening or sharing the file on a phone | **No** | the app buttons are not built |

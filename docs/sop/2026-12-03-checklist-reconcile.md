# SOP: master checklist reconcile (2026-12-03)

| | |
|---|---|
| **What shipped** | `docs/checklist/MASTER_CHECKLIST.md` reconciled with what has actually shipped up to backend `oakly/develop` `c5e4a35` (alembic head `0053`) and monorepo `oakly/main` `e2a9282`. Branch `docs/checklist-reconcile-1203`, one docs-only PR to `develop`. A small companion PR to the monorepo (`docs/checklist-readme-1203`) corrects stale "not pushed" / "backend not deployed" notes in `caregiver/docs/checklist/README.md`. No code, no tests, no migration. |
| **Why** | The checklist had not been reconciled since 2026-11-30 while about 40 PRs merged (care packages slices 1 to 9, FallGuard v2 follow-ups, bank decisions, specialists, recurring visits, series reschedule, three simulator passes and the leftovers batch). It showed 269 open boxes, many of them done, and section headers still said "PR open, not merged". A new lead could not tell what was real. |
| **Result** | 469 done, 17 built but unverified, 138 planned, 39 deferred or parked, 18 cut or obsolete, 11 unknown (692 task lines). Of the 269 boxes that were open: 62 ticked, 17 built-unverified, 36 deferred, 17 cut, 11 unknown, 126 still planned. 16 new boxes added from the master handoff. |

## How it was done

| Step | What |
|---|---|
| Evidence | Merged PR lists of `Theoakshealthcare/backend` (120) and `Theoakshealthcare/oaklycare-caregiver-mobile` (110) via `gh pr list --state merged`; both SOP folders, especially the 2026-12-02 simulator passes (patient #100, caregiver #101, admin #102) and the 2026-12-03 leftovers SOP (#109); the master handoff and the owner-decision memory notes; targeted greps of the code where a PR could not settle it (examples below). |
| Rule for ticking | Backend: merged with its tests and live captures (usually against local fakes). Apps and console: merged and walked on the simulator or in a browser. Real third-party runs (Paystack, push, e-mail, Dojah, a real phone) stay as their own open boxes. Nothing was ticked on a PR alone when no walk covered it: those are 🔶. |
| Marks | `[x]` done; `[ ] 🔶` built, unverified; plain `[ ]` planned; `[ ] ⏸️` deferred or parked by the owner; `[ ] ⛔ ~~…~~` cut or obsolete (reason given, never ticked); `[ ] ❓` unknown. Each reconciled line ends with `— **<mark> 12-03:** <evidence>`. |
| Mechanics | A small script keyed each change by line number and asserted a snippet of that line before editing, so no note could land on the wrong box (kept in the session scratchpad, not committed). Section headers were rewritten to their current status; the second "21." became "21b." (recurring visits). |
| Kept | Every existing "Update" paragraph and the 2026-10-27 snapshot (marked as history). Nothing was deleted; struck items keep their text. |

## Examples of code checks used

| Question | Evidence |
|---|---|
| App login still unlimited? | `app/api/v1/endpoints/auth.py`: only reset-code and change-password limits |
| Legacy reset token still on? | `PASSWORD_RESET_LEGACY_TOKEN_ENABLED: bool = True` (`app/core/config.py:193`) |
| WebSocket state across workers? | No WebSocket router is mounted; tracking and chat are polled: struck as obsolete |
| Typed notes encrypted? | `booking_notes.content` is plain `Text` (`app/db/models/booking.py:362`): still open |
| Console pages that exist | `apps/admin/src/app/(console)/**/page.tsx`: no overview data (placeholder), people, payments, audit or package-visits page |
| Patient app on SDK 57, secure store, API URL? | `apps/patient/package.json` `~57.0.27`, `src/auth/secureStorage.ts`, `src/api/config.ts` |

## Owner decisions applied (not re-asked)

WhatsApp channel and Meta business verification parked; family view out of v1; Bluetooth deferred; wallet and drug reminders will NOT be built; medication AI check stays OFF; FallGuard v1 tables held until the pilot ends; analyst reads of payments/caregivers held for PII masking.

## Verification

Counts re-derived with `grep -c` over `^\s*- \[x\]`, `^\s*- \[ \]` and each mark after the edit; every line-keyed edit asserted its snippet first. Docs only: CI's docs path skips the test, build and e2e jobs.

## Follow-ups

- The 11 unknowns listed at the end of the checklist (secret rotations, restore test and smoke on the VPS, staging stalls, production Environment, two Opus reviews, A1-A11 and template sign-off, a push on a real phone).
- Re-run this reconcile after the second simulator pass and the APK, and tick the 🔶 lines it covers.

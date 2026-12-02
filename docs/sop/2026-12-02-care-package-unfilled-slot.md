# SOP: care package slot nobody fills (alert, term extension, refund option)

| | |
|---|---|
| **What shipped** | The rule for a month-1 carer/nurse place nobody takes (design [care packages](../plans/2026-11-30-care-packages.md) section 11 "A slot is never filled", question 6, owner-accepted default): an **admin alert** (e-mail + staffing-queue flag) and patient notice after `CARE_PACKAGE_STAFFING_GRACE_DAYS` (3); the order's **end date extended by the unstaffed days**, with the days delivered as **make-up care** on that place's last-month child (no patient money moves); after `CARE_PACKAGE_UNFILLED_REFUND_DAYS` (14) the patient may **cancel that place** for the rest of the term, or **the whole order when every place is empty**, for a refund REQUEST that Finance approves through the existing refund flow. Migration `0052_care_package_unfilled_slot`. Branch `feature/care-package-unfilled-slot` (contains #116, the cancel slice, until it merges) |
| **Why** | A paid package whose carer never comes was neither compensated nor refundable: slice 8 counts a started month as used whether or not anyone worked it, and nothing extended `ends_on`. The owner wants this before real customers |
| **Status** | Backend tested on a scratch Postgres (files below); captured live against my own uvicorn with a local fake Paystack and a SIMULATED clock ([FE guide](../fe-integration-guide-care-package-unfilled-slot.md)). Not verified: a real worker, a delivered push or e-mail, a real Paystack refund, any app or console screen |

## The rules

**Counting (whole Lagos days).** For a month-1 slot, `lost_days = [first visit day, stop)` where `stop` is the Lagos day the place was FIRST filled (that day counts as staffed) or, while still unfilled, today (today is not over, it may still be filled), never past month 1's last day as sold. The first visit day is the child's `recurrence.start_date` (an order paid late starts the day after payment). The count is a pure function of the rows (`first_filled_at`, new, set once by the slot sync and never cleared), recomputed every run and stored as a maximum: a re-run, two workers or a missed run never count a day twice or lose one. A refill after a drop-out does not count (that is the drop-out flow, question 7).

**Extension.** `extension_days = max(lost_days)` over the places still live; `ends_on = sold end + extension_days` (the column holds the moved date, so every reader of the end date, renewal included, sees it). Each place gets back only ITS OWN lost days (`makeup_days = min(own lost days, extension_days)`), so a place that was staffed never works extra days. A cancelled place stops extending the term (the extension can shrink).

**Make-up care.** The place's LAST-month child gets `makeup_days` extra calendar days of the same pattern (`visit_days.extend_series`, existing day rows untouched; or `create_month` builds them in when the last month is created later). `month_window` now ends the last month on `ends_on`; every place's sold visits are still capped by the end AS SOLD, only make-up uses the extra days.

| Term | Who works the make-up | Pay |
|---|---|---|
| 1 month | the very child that lost the days (it simply runs later) | no change: no money moves for anyone |
| 2+ months | the last month's child of that place | top-up `floor(share x makeup_days / sold_term_days)` added to the child's `service_fee_kobo` (credited by the existing earnings at completion), from the platform's side; the patient pays nothing. The month-1 late carer is still paid the whole month (question 7), so **the platform pays for the lost days twice** on a longer order. **Open question for the owner**, see Follow-ups |

**Refund option (14 days).** Allowed when nobody EVER filled the place in any month, the order is running, paid and not cancelled, no other refund of the order is open, and it is not the last live place (`last_position`: use the whole-order cancel).

| Action | Refund suggested (integer kobo, then capped by what is left to refund) |
|---|---|
| One place | re-price the order without it: `v = floor(monthly_package_kobo x weight(kind) / sum of weights of every unit of a month)` from the `pay_terms` snapshot (the provider-pay split applied to the PRICE); `total(C) = S - min(discount, S)` with `S = subtotal - term x sum(v of cancelled places C)`; refund = `total(before) - total(after)`. The flat discount stays while the order still qualifies |
| Whole order (every place empty) | `paid - months_used x monthly_list' - already_refunded`, floored at 0, where `monthly_list' = package + add-ons - every place's v` (specialist visits and add-ons of the started months stay used) |
| Ordinary package cancel later (slice 8) | its quote uses `monthly_list'`; with a cancelled place the suggestion is the TOTAL owed (the places' re-priced refunds + the slice 8 quote) less what was actually refunded: a place refund paid in full is never suggested again, one Finance rejected or lowered is suggested again (Finance decides again) |
| Whole order after a place was cancelled | the same "total owed less actually refunded" rule (`paid - months_used x monthly_list' - already_refunded`) |

### Worked examples (pinned by tests)
| Order | Action | Maths | Suggested |
|---|---|---|---|
| Carers Basic, 1 month, paid 17,000,000 | one place on day 15 | v = 17,000,000 / 2 = 8,500,000; total 17,000,000 -> 8,500,000 | **8,500,000** |
| Carers Basic, 3 months, paid 50,500,000 (discount 500,000) | one place | v = 8,500,000; S = 51,000,000 - 25,500,000 = 25,500,000, total 25,000,000; 50,500,000 - 25,000,000 | **25,500,000** |
| ... then the package is cancelled in month 2 | ordinary cancel | monthly_list' = 8,500,000; 1 unused month: 8,500,000 - 500,000 | **8,000,000** (no double refund: Oakly keeps exactly 2 months of the one place, 17,000,000) |
| Carers Gold, 3 months, paid 65,500,000 | one place | v = floor(22,000,000 / 3) = 7,333,333; 3 x 7,333,333 | **21,999,999** |
| Carers Basic, 1 month, nobody ever came | whole order | 17,000,000 - 1 x 0 | **17,000,000** (effective today: nothing continues) |
| Carers Gold, 1 month, nobody ever came | whole order | monthly_list' = 22,000,000 - 2 x 7,333,333 = 7,333,334; 22,000,000 - 7,333,334 | **14,666,666** (the visit's share kept; it may still happen) |
| Make-up top-up, Carers Basic 3 months, place 2 filled on day 9 | last-month child | floor(6,800,000 x 9 / 30) | **2,040,000** added to that child |

## How, and the decisions that matter
| Decision | Why / alternative rejected |
|---|---|
| **Scope: month-1 slots** | The design names month 1 and the owner accepted it. A later month's place the rollover could not pre-assign is in the staffing queue as before; extending it too is a follow-up |
| **Per-place make-up on the last month, one end date for the order** | The order has one `ends_on`. Extending every place by the largest loss would make staffed carers work unpaid days. Shifting each place's later months was rejected (per-place month windows through rollover, cancel and visits) |
| **A cron recount (`unfilled_package_slots_job`, minutes 18 and 48), never waiting for a lock** | Children then order, both `FOR UPDATE SKIP LOCKED`: it cannot deadlock with an accept (booking then order) or a cancel (children then order); a locked order is retried next run. Candidates: running paid orders whose month 1 started in the last 40 days (after month 1 the count is capped and nothing changes) |
| **Notices claimed once on the slot** (`unstaffed_alerted_at`, `refund_option_notified_at`), feed rows with an id derived from the key, push and e-mail after the commit | Same pattern as the renewal notice; best effort after the commit |
| **Renewal:** an unpaid renewal moves with the end date (starts the day after, its link expires at the new end); a PAID renewal freezes the extension | A paid renewal's month 1 already starts the day after the old end: moving it would overlap carers. The frozen days are left to the 14-day option or Finance |
| **The patient's cancel locks the place's children, then the order** (the accept path's order) and re-checks under the lock | A carer accepting at the same moment either wins (the cancel answers `slot_filled`) or loses (the accept fails on a cancelled child): tested 3 times in threads |
| **One open refund per order** (slice 8's index) | A second cancel while one is reviewed is `409 refund_in_progress` rather than a second request |
| **Renewals are locked before the extension decides** | A renewal being paid at that moment is seen as paid (frozen), never moved under a settlement |
| **Whole-order cancel = slice 8's cancel with `unfilled=True`** | Reuses its Paystack check, voiding, refund request, idempotency; adds: every place voided for the whole term, its own refund formula, effective today when no visit is left, its own notice text |
| **Reason `no_caregiver_found`** (existing refund reason) | No CHECK change |

## What's involved
| Area | Where |
|---|---|
| Migration | `app/alembic/versions/0052_care_package_unfilled_slot.py` (`down_revision` `0051_care_package_cancel`): slot `first_filled_at` (backfilled from `filled_at`), `unstaffed_days`, `unstaffed_alerted_at`, `refund_option_notified_at`, `makeup_days`, `makeup_pay_kobo`, `position_cancelled_at`; order `extension_days`; two CHECKs. Downgrade moves `ends_on` back first |
| Rule | `app/services/care_package_unfilled.py` (pure rules, sweep, view, `cancel_position`, `void_position`, `apply_extension`, `apply_makeup`) |
| Changed | `care_package_slot.py` (`first_filled_at` set once), `care_package_visits.month_window` (last month ends on `ends_on`), `care_package_staffing.create_month` (skips cancelled places, caps sold visits by the sold end, builds make-up and top-up), `visit_days.extend_series`, `care_package_cancel.py` (`monthly_list'`, `unfilled` mode, `unfilled_preview`), `admin_notify.notify_package_order`, `admin_package_staffing` (`overdue` flag and filter), order reads (`extension_days`, slot fields), `worker.py` |
| Settings | `CARE_PACKAGE_STAFFING_GRACE_DAYS=3`, `CARE_PACKAGE_UNFILLED_REFUND_DAYS=14` (`.env.example`, `deploy/env.example`) |
| API | patient `GET /packages/orders/{id}/unfilled-slots`, `POST .../slots/{slot_id}/cancel`, `POST .../cancel-unfilled`; admin the same three under `/admin/packages/orders/{id}/` (`bookings.read`, `bookings.cancel` + reason, audited); `GET /admin/packages/staffing-queue?overdue=` |
| Docs | [FE guide](../fe-integration-guide-care-package-unfilled-slot.md), captures `docs/fe-captures/care-package-unfilled-slot/` (`scripts/capture_care_package_unfilled.py`, rendered in CI), design doc 3.4 / 11 / 14, checklist section 20 |

## Verification
Local fast checks only (CI runs the full suite): `ruff check --select E9,F63,F7,F82 .`, `scripts.ci_smoke`, `render_fe_guide --check`, `security-scan.sh`. Test files: `test_care_package_unfilled.py` (counting boundaries, money examples, alert once, extension and make-up on a 1-month and a 3-month order, a late-filled place counted though never swept while waiting, make-up reaching an existing last-month child, renewal moved / frozen, option dates, cancel a place, last place, refund in progress, whole order (Basic and Gold), no double refund with the ordinary cancel, admin queue / detail / cancel as staff, 404 for another patient, the admin e-mail content, and three race tests), `test_care_package_unfilled_migration.py`, plus the bounded neighbours that exercise the changed code: `test_migrations`, `test_care_package_cancel(_migration)`, `_staffing(_admin)`, `_rollover`, `_renewal`, `_visits`, `test_admin_notify`, `test_worker`, `test_admin_rbac`.

Live: 25 captures against my own uvicorn and scratch database (time simulated by moving rows back whole weeks, then the real sweep in-process). Not verified: a real worker run, a delivered push or admin e-mail, a real Paystack refund, screens.

## Review (one Opus pass, money path)
Verified against the code and fixed, each with a test where it can be: (1) **important**: the paid-renewal check read the renewal without a lock, so a renewal being settled at that moment could be paid after the check and keep its old start while the term moved (overlap; or a gap on a shrink): every live renewal is now LOCKED first and decided from the locked rows (slice 8's pattern); (2) a place refund Finance rejected or approved for less was lost in a later ordinary cancel (or re-suggested in full by the whole-order cancel): both now suggest the total owed less what was actually refunded; (3) the whole-order "nobody came" cancel kept the extension, so visits and add-ons ran into days owed only to the refunded places: the extension is dropped (never before today) before the effective date is set; (4) children were locked from a snapshot taken before the order lock, so a month the rollover created in between was touched without its lock (a deadlock with an accept): the sweep now skips such an order until its next run, and the place cancel re-reads and retries (409 `try_again` after three tries); (5) wording: on a longer order the platform pays the lost days twice (owner question, unchanged). Not changed: the same snapshot gap in slice 8's own cancel (documented there).

## Operate / roll back
- Tune with the two settings; `CARE_PACKAGE_UNFILLED_REFUND_DAYS` larger than a month effectively disables the option for 1-month orders.
- Support: `GET /admin/packages/orders/{id}/unfilled-slots` explains the extension and the option; refunds are in `GET /admin/refunds?order_id=...` with reason `no_caregiver_found`.
- To stop extensions without a rollback: stop the `unfilled_package_slots_job` cron (counts catch up when it restarts, since they are recomputed from the rows).
- Roll back: revert the PR; `alembic downgrade -1` moves every `ends_on` back by `extension_days` and drops the columns. Make-up days already added to child bookings and top-ups already credited are NOT undone: after real use, write a forward migration instead.

## Follow-ups
- **Owner question:** the make-up top-up of a longer order is Oakly's cost (the late month-1 carer is still paid the whole month under question 7). Alternative: pro-rate the late carer's month-1 pay instead, so the total paid out stays the budgeted share.
- A later month's place nobody takes (month 2+), and a drop-out that is never replaced: no extension or option yet.
- A paid renewal freezes the extension; the days frozen out are left to the option or Finance.
- Push and e-mail delivery unverified; patient app and console screens.

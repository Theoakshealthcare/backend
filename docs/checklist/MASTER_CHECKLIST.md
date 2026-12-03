# Oakly — Master Build Checklist

This covers all three repos: `backend` (FastAPI), `patient` (Expo), and `caregiver` (Expo). The backend is the hub, so the master checklist lives here.

**Remotes (2026-10-12):** `innocent98` GitHub Actions is billing-blocked, so backend PRs and CI now run on `Theoakshealthcare/backend` (remote `oakly`); `origin` is resynced after each work spree.

**Update (2026-12-03, admin sim-pass leftovers, backend half; branch `fix/admin-sim-pass-leftovers`, no migration; [SOP](../sop/2026-12-03-admin-sim-pass-leftovers.md), [FE guide](../fe-integration-guide-admin-sim-pass-leftovers.md), live-captured; section 24):** the owner's batch approval of the admin pass's Low/Info items: labels instead of raw keys in the booking timeline and application history (with the admin's name), "₦" in catalogue messages, a stated candidate order (skill match, then distance) and raising a refund by booking code. Additive fields only; no migration.

**Update (2026-12-02, care package slot nobody fills; branch `feature/care-package-unfilled-slot`, migration `0052_care_package_unfilled_slot` (on `0051`); [SOP](../sop/2026-12-02-care-package-unfilled-slot.md), [FE guide](../fe-integration-guide-care-package-unfilled-slot.md), live-captured with a LOCAL FAKE Paystack and a SIMULATED clock):** a month-1 carer/nurse place nobody takes raises an admin alert and a patient notice after 3 days; the package's end date moves by the unstaffed days and the place gets them back as make-up care on its last month (no patient money moves; a longer order's last-month carer is topped up by the platform); after 14 days the patient may cancel the place (or the whole package when every place is empty) for a refund request Finance approves. Not verified with a real worker, push, e-mail or refund.

**Update (2026-12-01, care package cancel and refund, slice 8; branch `feature/care-package-cancel` (slice 7 merged as #115), migration `0051_care_package_cancel`; [SOP](../sop/2026-12-01-care-package-cancel.md), [FE guide](../fe-integration-guide-patient-care-package-cancel.md), live-captured with a LOCAL FAKE Paystack, a SIMULATED clock and the real refund send job):** a patient (or an admin) cancels a package: care ends with the month that has started, later months are voided (positions, visits, carers released), and a refund REQUEST for the unused months is created (monthly price x unused months, less the upfront discount that no longer applies; the whole payment before the start; never more than is left to refund). Finance approves it through the existing refund flow, which now handles refunds of an ORDER as well as a booking. Not verified with a real Paystack refund, push or e-mail for the notices, or any screen.

**Update (2026-12-01, care package renewal, slice 7; branch `feature/care-package-renewal`, migration `0050_care_package_renewal` (on `0049_fallguard_override`); [SOP](../sop/2026-12-01-care-package-renewal.md), [FE guide](../fe-integration-guide-patient-care-package-renewal.md), live-captured with a LOCAL FAKE Paystack and a SIMULATED clock):** a cron makes the renewal order a week before the term ends (same package, today's catalogue price, a payment link, a push + in-app notice + verified e-mail once); unpaid it expires the moment the old term ends and is never made again (nothing is ever charged without the patient paying the link); paid it starts the day after the old term and the same carers are pre-assigned; the patient can renew with another tier or term through the checkout (`renews_order_id`). Idempotent, race-safe, one renewal per order. Not verified with a real worker, a real Paystack payment, or a delivered push or e-mail.

**Update (2026-12-01, care packages slice 2: admin catalogue and pay-weight editing; branch `feature/care-package-catalogue-admin`, no migration, no new permission; [SOP](../sop/2026-12-01-care-package-catalogue-admin.md), [FE guide](../fe-integration-guide-admin-care-package-catalogue.md), live-captured):** audited, versioned (409 `stale_version`) PUTs for plans, add-ons, the discount ladder, tasks, conditions and the five pay weights, `GET /admin/packages/catalogue`, and a pay-weights preview. Reads `bookings.read`, writes `pricing.write`. Orders already sold keep their price and pay shares (tested). Not verified on a real console.

**Update (2026-12-01, caregiver package marker; branch `feature/caregiver-package-marker`, no migration; [SOP](../sop/2026-12-01-care-package-staffing.md) "Update", [FE guide](../fe-integration-guide-patient-care-package-staffing.md) section 3, live-captured against a LOCAL FAKE Paystack):** a nullable `package` object (`kind`, `slot_label`, `month_index`, `term_months`, `term_label`, `slots_needed`; no money or identity) on the caregiver new-requests list, the notification list's booking, the booking detail, the accept action's booking, the home `open_offers` and `today_visits` / `upcoming_visits` and the patient's own booking views, so the caregiver app can badge a package offer and an accepted package job without reading notification text. Not verified on a real device or app screen.

**Update (2026-12-01, series reschedule; branch `feature/series-reschedule`, no migration; [SOP](../sop/2026-12-01-series-reschedule.md), [FE guide](../fe-integration-guide-patient-series-reschedule.md), live-captured; section 22):** a patient can move ONE visit day of a recurring booking (owner decision 2026-12-01): free more than 12 h before that day, 2 free moves per day, new time inside the booking's dates on a day without another visit and a time the assigned caregiver can make; the caregiver stays and is told; the price and earnings do not change; the whole series and a whole-series cancel stay with support. Open PR, not merged.

**Update (2026-12-01, FallGuard tier override; branch `feature/fallguard-override`, migration `0049` (on `0048_care_package_visits`); [SOP](../sop/2026-12-01-fallguard-tier-override.md); [FE guide](../fe-integration-guide-fallguard-override.md)):** see section 19, FallGuard v2.0.

**Update (2026-12-01, FallGuard red-flag events, Alert my carer, server drafts, result by id and submit `Idempotency-Key`; branch `feature/fallguard-alerts-drafts`, migration `0045` (on `0044_care_package_slots`; re-point if another migration lands first); [SOP](../sop/2026-12-01-fallguard-alerts-drafts.md); [FE guide](../fe-integration-guide-fallguard-alerts-drafts.md)):** see section 19, FallGuard v2.0.

**Update (2026-11-30, specialist providers; branch `feature/specialist-providers`, migration `0040` (on `0039`; the lead re-points the chain); [SOP](../sop/2026-11-30-specialist-providers.md) with the per-role audit; [FE guide](../fe-integration-guide-specialist-providers.md), live-captured):** doctors, physiotherapists, nutritionists / dietitians (one type, label "Nutritionist / Dietitian") and carers can join, be approved per role and be matched. A licence document is tied to a role (issuing body, number), the licence rule is per GRANTED role and owner-editable (`/admin/provider-roles`; a carer needs none by default, **owner to confirm**), the admin can filter by requested role / granted skill and sees a licence checklist and a per-specialty summary, the caregiver app can name its roles. The specialist catalogue rows (from 60 min, 30-minute steps, nutritionist from 30) have no price and are not offered; unpriced stays "not bookable on its own". **Open:** per-role specialization lists (G1), matching score noise (G3), ratings (G4), owner decisions on licence wording and prices; app and console are the monorepo PR; device check pending.

**Update (2026-12-01, care package staffing admin, slice 4b; branch `feature/care-package-staffing-admin` stacked on 4a, no migration; [SOP](../sop/2026-12-01-care-package-staffing-admin.md), [FE guide](../fe-integration-guide-patient-care-package-staffing.md) section 6):** the admin booking queues label a package slot with its order code, `GET /admin/packages/staffing-queue` lists the slots that need a caregiver, assign/reassign check the slot's skill, and the order detail warns Finance that a staffed month exists. Not verified on a real console.

**Update (2026-12-01, care package rollover and provider pay, slice 6; branch `feature/care-package-rollover` stacked on slice 5, no migration; [SOP](../sop/2026-12-01-care-package-rollover.md), [FE guide](../fe-integration-guide-patient-care-package-rollover.md), live-captured with a LOCAL FAKE Paystack and a SIMULATED clock):** a cron staffs month k+1 of a multi-month order a week before month k ends; last month's holder of the same position continues (child created accepted, code and notices) when still approved, active and skilled, otherwise ordinary dispatch; built from the sale; idempotent and race-safe. Provider pay needs no new code: a closed month child credits exactly its share through the existing earnings; a replaced month is credited whole to whoever closes it and held for Finance. Not verified with a real worker.

**Update (2026-12-01, care package visits, slice 5; branch `feature/care-package-visits`, migration `0048_care_package_visits`; [SOP](../sop/2026-12-01-care-package-visits.md), [FE guide](../fe-integration-guide-patient-care-package-visits.md), live-captured against a LOCAL FAKE Paystack):** a paid order now owns its specialist and add-on visits as rows (every month, from `pay_terms`); an admin sets a visit's date, which creates a paid child booking of the visit's service type that the normal dispatch offers by skill; the visit follows its child (scheduled, done, unfilled, dispatching after a drop-out), can be skipped or lapses at month end with an admin e-mail; every money guard of slot children now covers visit children; the existing earnings credit exactly the share. Not verified with a real Paystack payment or a real worker.

**Update (2026-12-01, care package staffing, slice 4a; branch `feature/care-package-staffing`, migration `0044_care_package_slots` (on `0043_care_package_orders`); [SOP](../sop/2026-12-01-care-package-staffing.md), [FE guide](../fe-integration-guide-patient-care-package-staffing.md), live-captured against a LOCAL FAKE Paystack):** a paid order now gets its first month staffed: one slot per carer/nurse position and one recurring child booking per slot, offered by the normal dispatch with package offer text; one provider never holds two slots of an order in a month (candidate filter, accept and admin-assign guard, database index); the slot follows its child booking; settlement stages staffing in a savepoint so a staffing failure never undoes a payment, and a cron sweep retries. Orders gain `staffing` and `care_team`. A completed child credits through the existing earnings path (no new crediting code; slice 6 owns the rules). Not verified with a real Paystack payment or a real worker.

**Update (2026-11-30, care package orders and payment, slice 3; branch `feature/care-package-orders`, migration `0043` (on `0042_vital_superseded_once`); [SOP](../sop/2026-11-30-care-package-orders.md), [FE guide](../fe-integration-guide-patient-care-package-orders.md)):** a patient can buy a package: the server re-prices and snapshots the order, starts the Paystack payment, and one idempotent settlement (webhook or verify) marks it paid after checking the amount against the snapshot. Nothing is staffed, refunded or credited yet. Not verified with a real Paystack payment.

**Update (2026-11-30, care notes security fixes; branch `fix/care-notes-security`, migration `0042` (dedupes then unique index; re-point at merge); [SOP](../sop/2026-11-30-care-notes-security-fixes.md); FE guide rule 5 and section 5.1, live-captured):** only the person who recorded a vital reading can supersede it (anyone else's correction is saved as an independent reading, `correction_not_applied: true`); `recorded_by_user_id` must be the caller on every create; an implausible phone time (future, before the visit start, older than 72 h) is never stored as a claim and never opens a closed visit; a closed visit with no recorded start takes no late entry. **Open:** admin audited supersede route, app message for `correction_not_applied`, medication in-place edit rule. Open PR, not merged.

**Update (2026-11-30, append-only care notes and offline sync; branch `feature/care-notes-append-only`, migration `0039` (re-point at merge); [SOP](../sop/2026-11-30-care-notes-append-only-offline.md); [FE guide](../fe-integration-guide-care-notes-append-only.md), live-captured):** care documentation is final once saved (`409 entry_is_final` on edit/delete for own documentation, visit notes, vitals and saved voice notes); follow-ups link to the entry they continue (`addendum_to_id`); `client_entry_id` / `Idempotency-Key` make a retry return the stored entry; an entry the phone wrote inside the note window is accepted when it syncs late (72 h bound). **Open:** real-phone airplane-mode test, the owner's call on unticking tasks and the 72 h bound, voice notes are not queued offline, medication change notes (PR #93) and plan edits are not covered. Open PR, not merged.

**Update (2026-11-30, care package slot schedule; branch `fix/care-package-slot-schedule`, no migration; [SOP](../sop/2026-11-30-care-package-slot-schedule.md)):** the owner's default monthly schedule for one carer or nurse slot replaces the placeholder: WEEKDAYS (Monday to Friday), 4 hours, over a 30-day term (22 visit days, 88 hours, about N773 an hour per Carers Basic carer; the placeholder paid about N567). New setting `CARE_PACKAGE_SLOT_PATTERN` (`weekdays` | `daily`), `visit_pattern` on every catalogue and quote provider, `care_packages.slot_recurrence` builds the `visit_days` recipe. `CARE_PACKAGE_SLOT_SCHEDULE_CONFIRMED` stays false.

**Update (2026-11-30, care packages: design + slice 1 catalogue/selection/pricing/quote; branch `feature/care-packages-catalogue`, migration `0038` (points at `0037`; the lead re-points when 0036/0037 merge); [design](../plans/2026-11-30-care-packages.md), [SOP](../sop/2026-11-30-care-packages-catalogue.md), [FE guide](../fe-integration-guide-patient-care-packages.md), live-captured; section 20):** the owner's Care Services Document pricing model is designed end to end and its read side is built: five seeded catalogue tables (9 plans at the PDF's monthly prices, 2 add-ons, 3 upfront discounts, 24 tasks, 33 conditions), a pure `select_family` (tasks + conditions to carer / nurse / combo), a pure `price_package` (kobo, term, add-ons, flat per-order discount at 3/6/9 months), `GET /packages/catalogue` and `POST /packages/quote`. **No order, payment, staffing or visit exists yet.** The slot schedule (one 4-hour visit each weekday of a 30-day term, about 22 days) is the owner's configurable default, not yet marked confirmed. Provider pay is decided (a share of the package price, design section 8).

**Update (2026-11-29, medication changes; branch `feature/medication-changes`, migration `0036_medication_history` (down_revision `0035_care_alerts`); [SOP](../sop/2026-11-29-medication-changes.md); [FE guide](../fe-integration-guide-medication-changes.md), live-captured on the test harness):** any caregiver with a live visit may add and edit medicines (a non-nurse must send `supervisor_confirmed: true`, the "liaise with the Clinical/Nursing Supervisor" of the clinician pack; only a nurse may stop), every write keeps a sealed before/after revision, the notice ends with "call the family doctor or the designated doctor", `GET /admin/care-plans/{id}/medication-record` (`careplans.read`) returns the notice, the history and the latest AI check, and a pluggable AI interaction and dose check exists behind `MEDICATION_AI_CHECK_ENABLED` (**off by default; owner decision**: it would send medicine names, strengths, doses, routes and frequencies to an outside AI service). No reminders, no wallet, no pharmacy links. **Open:** the AI check never ran against a real model; notice wording vs an active AI check needs clinical and legal review.

**Update (2026-11-29, vitals are read-only for the patient; branch `feature/patient-vitals-readonly`, no migration; [SOP](../sop/2026-11-29-vitals-patient-read-only.md); [FE guide](../fe-integration-guide-patient-vitals-readonly.md), live-captured):** `POST/PUT/DELETE /vitals` answer 403 `Vitals are recorded by your caregiver during a visit.` for a patient (user feedback from the Android phone test); caregivers on an in-progress visit or with a grant still record exactly as before (caregiver app unchanged); reads stay open to the patient. Open as a PR, not merged. Same day, patient app (monorepo `feature/patient-vitals-readonly-gps`): Vitals tab read-only, and the booking location read reworked (last known first, Balanced then Low, plain errors, Open settings); **device check needed** on the owner's Android phone after the next build (steps in the monorepo SOP `2026-11-29-patient-booking-location-gps.md`).

**Update (2026-11-25, care templates, caregiver own-documentation space, nurse 2 h note window; branch `feature/care-templates-docs-space`, migration `0031`; [SOP](../sop/2026-11-25-care-templates-docs-space.md); [FE guide](../fe-integration-guide-care-templates-docs-space.md)):** four templates carry the clinician-approved text (version 2), the Elderly template is usable by any caregiver (medicines stay nurse-only), a private `visit_documentation` space exists with an audited admin read (console: Clinical > Caregiver documentation), and the assigned nurse can add care-plan notes for 2 h after the visit. Open PRs, not merged; templates stay `pending` clinical review until signed off in the admin API.

**Update (2026-11-25, post-visit windows and location matching; branch `feature/post-visit-windows-location`, migration `0029`; [SOP](../sop/2026-11-25-post-visit-windows-location.md); [FE guide](../fe-integration-guide-post-visit-windows-location.md), live-captured on the test harness):** (1) matching uses an available caregiver's last known location for up to 6 h (`AVAILABLE_LOCATION_MAX_HOURS`; a fix older than 15 min ranks below a fresh one); (2) an ARQ cron (`location_nudge_job`, every 15 min) pushes `{type: "location_stale"}` "Update your location" to available, approved caregivers with a push token and a fix older than 6 h, at most once per 24 h, never 21:00-07:00 Lagos, not during an en-route or in-progress visit (`caregiver_locations.location_nudged_at`); (3) a booking chat is read-only 24 h after the visit completes and at once when cancelled: `409 chat_closed`, plus `chat_open` / `chat_closes_at` on `GET /caregiver/chats` items and every `BookingResponse`; (4) typed booking notes follow the voice-note windows (add in progress + 2 h, read 24 h) via `app/services/visit_windows.py`, with `notes_open` / `notes_closes_at` / `notes_readable_until` on the caregiver's own booking payloads. **Open:** there is no mounted chat WebSocket (`endpoints/websocket.py` is dead code), so only REST is enforced; care-plan observations stay "in progress only" (a 2 h grace needs a plan-access decision); the cron firing on schedule and a real push are not exercised; the mobile apps must adopt the new fields and the push.

**Update (2026-11-25, chat push, chat-list photos, payment return page; branch `fix/chat-push-payment-return`, no migration; [SOP](../sop/2026-11-25-chat-push-payment-return.md); [FE guide](../fe-integration-guide-chat-push-payment-return.md), live-captured on the test harness):** a saved chat message now pushes the other person (title = sender's first name, a patient's first name and last initial; body cut to 100; `data` = `{type: "chat_message", booking_id}`; best effort, never the sender); `GET /caregiver/chats` items carry `patient_photo_url` (absolute URL or `null`; the patient side already has `caregiver_details.profile_image_url` on booking payloads); `GET /api/v1/payment/callback` is the page Paystack's redirect lands on (static, CSP, never echoes the reference, marks nothing paid) and `PAYMENT_CALLBACK_URL` now derives from the API's public origin when empty. **Open:** set `PAYMENT_CALLBACK_URL` on staging and production after merge; a real push to a phone and a real Paystack redirect are not exercised; the WebSocket chat path does not save or push.

**Update (2026-11-24, caregiver "I apply as", backend; branch `feat/caregiver-requested-role`, migration `0028`; [SOP](../sop/2026-11-24-caregiver-requested-role.md); [caregiver guide](../fe-integration-guide-caregiver.md) section 4, [admin guide](../fe-integration-guide-admin.md) 12.15, live-captured):** setup step 2 takes `applying_as` (1 to 5 of the five roles; optional on the server, required by the app UI), stored as a request; the admin detail returns `requested_skills`. Skills stay admin-confirmed and approval is unchanged (`409 NO_SKILLS` until an admin assigns one). **Open:** the app step 2 and console screens (monorepo PR), the pre-ticked "Add skills" dialog.

**Update (2026-11-24, patient booking e-mails; branch `feat/patient-booking-emails`, no migration; [SOP](../sop/2026-11-24-patient-booking-emails.md)):** app patients now get an e-mail for payment received (receipt), caregiver assigned/changed, visit completed, cancelled by caregiver or Oakly, no caregiver found and refund sent, once per outbox event (de-duplicated by the feed row's `event_id`), best effort after the commit; none for en-route/started/arrived or WhatsApp bookings. Not yet read in a real inbox; a patient's own cancellation is not e-mailed (no outbox event).

**Update (2026-11-08, phase 2 slice 2, booking minutes; branch `feature/booking-minutes`, migration `0027`, stacked on the catalogue, not pushed; [SOP](../sop/2026-11-08-booking-minutes.md)):** bookings are stored and priced in minutes (30-minute steps; nutritionist from 30), `duration_hours` is derived and may now be `1.5`, preview and create take `duration_minutes` or the older `duration_hours`, a bad length is `422 invalid_duration` with the allowed values, one rounding rule prorates the price, and the short-visit rule uses booked minutes. **The apps and console are not changed; see the SOP's compatibility risks (fractional hours, the new 422 object, OpenAPI type drift).**

**Update (2026-11-08, phase 2 slice 1, service catalogue; branch `feature/service-catalogue`, migration `0026`, not pushed; [SOP](../sop/2026-11-08-service-catalogue.md), section 17):** which services are on offer is now an admin-controlled catalogue with no prices: bookable = enabled AND priced (a multiplier in Pricing; the nurse still counts as priced at 1.0 with none set). `GET /booking/services`, `422 service_unavailable` on preview and create, admin `GET`/`PUT /admin/service-catalog`, and the WhatsApp Flow offers only bookable services. **The patient app must read the list; the console screen is not built.**

**Update (2026-11-08, staging deploy kit, prepared):** everything for the first staging deploy is written and the offline-checkable parts are checked, **none of it run on a server** (PR #52; [runbook](../deploy/staging.md), [SOP](../sop/2026-11-08-staging-deploy-kit.md), section 16). The owner has no VPS yet; the first run on a real server, real mail, Paystack/Dojah callbacks, push and the app rebuild are all still open.

**Update (2026-11-08, arrived errors, admin cancel terms, Gemini audio proof; branch `fix/arrived-errors-admin-cancel-terms`, not pushed; [SOP](../sop/2026-11-08-arrived-errors-admin-cancel-terms.md)):** the caregiver `arrived` action's errors are now `detail = {code, message}` (`booking_not_assigned`, `caregiver_not_approved`, `booking_not_found`, `caregiver_profile_not_found`, `booking_not_arrivable`; other actions keep plain strings; **the caregiver app must be changed to read the object**), `GET /admin/bookings/{id}` carries `cancel_terms` (live-captured, admin guide 12.4a), and the real Gemini call was run once with synthetic speech: `gemini-3.5-flash` accepts m4a and mp3 and transcribes English and a Pidgin sentence ([SOP](../sop/2026-11-08-ai-note-transcription.md)). The caregiver's `arrived` is now refused earlier than 60 minutes before the visit (`422` `arrived_too_early` with `earliest_at`; `ARRIVAL_EARLIEST_MINUTES_BEFORE`; [SOP](../sop/2026-11-08-arrival-window.md)). **Still open:** a real device recording, an app booking's cancel-policy snapshot is frozen at cancel, not at create (WhatsApp bookings keep the quote's).

**Update (2026-11-25, bank-holder name review; `feature/bank-name-review`, migration `0030`; [SOP](../sop/2026-11-25-bank-name-review.md)):** a payout account in another name is no longer refused (the DP2-05 `422` is gone): it is saved and held, Finance approves or rejects it at `/admin/payouts/bank-reviews`, and the match accepts short forms of a name (Tosin / Oluwatosin). Verified by tests and live captures against a **fake** Paystack; **open:** admin console page for the queue, telling the caregiver when it is decided, a live Paystack name lookup, CI on the pushed head, not yet pushed or merged.

**Update (2026-11-08, Gemini model + bank-holder name; PR #50; [SOP](../sop/2026-11-08-gemini-model-bank-name.md)):** the Gemini model is now `Settings.GEMINI_MODEL` (default `gemini-3.5-flash`, because the hard-coded `gemini-2.5-flash` answers 404 for the production key and FallGuard advice always fell back) with a 404 fallback to `gemini-3.1-flash-lite` and a warning log of class and status only; a caregiver's bank account holder must now match the profile name (DP2-05, `422` `bank_account_name_mismatch` on resolve and save). **Not verified live:** no real Gemini call and no real Paystack name lookup were made from this branch; the `422` is not in the live captures.

**Update (2026-11-08, AI note transcription, built):** the backend is built on `feature/ai-note-transcription` (migration `0025`, not pushed; [plan](../plans/2026-11-07-ai-note-transcription.md), [SOP](../sop/2026-11-08-ai-note-transcription.md), [FE guide](../fe-integration-guide-caregiver-ai-notes.md)). Off by default (`VOICE_NOTES_ENABLED`). **The real Gemini call has never run**; live smoke, counsel review of the consent copy, retention days and the patient opt-out are open.

**Update (2026-11-07, caregiver arrival, earning, short-visit policy; on top of the merged stored link, #46):** the caregiver's own `caregiver_earning` is on their booking views (from the snapshotted terms), an `arrived` caregiver action stamps `arrived_at` and fires the `caregiver_arrived` patient notice (assigned caregiver, accepted / en route, idempotent), `short_visit_min_percent` is an admin policy field copied onto each booking, the family's cancel reason is stored on `bookings.cancel_note`, and CI checks four more FE guides. Migration `0024`, branch `feature/caregiver-arrived-earning` (rebased onto `main` after #46, not pushed; [SOP](../sop/2026-11-07-caregiver-arrived-earning-policy.md); caregiver, admin, patient bookings and notifications guides, live-captured on a scratch stack). **Not shown live:** a delivered `caregiver_arrived` push; no app changes yet.

**Update (2026-11-07, stored payment link):** the Paystack `authorization_url` / `access_code` are stored on the booking at create (migration `0023`, branch `feature/payment-url-persist`, not pushed; [SOP](../sop/2026-11-07-payment-link-persist.md); [FE guide](../fe-integration-guide-patient-bookings.md) section 10, live-captured against a duplicate-refusing fake Paystack), so `POST /booking/{id}/payment-link` returns the link `/create` got instead of re-initialising a reference the real Paystack refuses; columns are named `paystack_*` so no booking view can copy them; `ci_smoke` now checks Alembic has one head. **Not proven against the real Paystack.**

**Update (2026-11-07, password reset code):** password reset now uses a short emailed 5-digit code for both apps (migration `0022`, branch `feature/password-reset-code`, PR #42; [SOP](../sop/2026-11-07-password-reset-code.md); [FE guide](../fe-integration-guide-password-reset.md), live-captured): hashed, 15 minutes, once, 5 wrong tries per code and 20 per day, 3 emails an hour, identical answers for unknown addresses; a reset applies the password policy and signs out other sessions. The long token still works for the shipped caregiver app (deprecated). The app screens are open.

**Update (2026-11-07, FallGuard scoring + payment link):** `POST /fallguard/submit` now scores on the server from the stored option values (the client's `score` is accepted and ignored; empty list, duplicate, unknown or invalid answers are a 422 with a stable code instead of a kept 99 or a 500); the seeded Q21, Q23 and Q24 values look reversed and are **not changed, owner to confirm** ([SOP](../sop/2026-11-07-fallguard-server-scoring.md), [FE guide](../fe-integration-guide-patient-fallguard.md)). `POST /booking/{id}/payment-link` hands the booker the Paystack link of an unpaid booking after an app restart (one reference per booking, settles a late-webhook payment first, never cancels on a Paystack failure), and an empty `booking_settings` table is now a 503 `booking_settings_not_configured` instead of a 500 ([SOP](../sop/2026-11-07-patient-payment-link.md), [FE guide](../fe-integration-guide-patient-bookings.md)). No migration so far. Branch `feature/fallguard-score-payment-link`, not pushed. **Fixed afterwards by `0023` (below): the link is stored at create.**

**Update (2026-11-07, profile and vitals fixes, DP1-16, DP1-33):** three backend fixes the patient-app live captures found, branch `fix/profile-vitals-validation` (no migration, not pushed): `PUT /auth/profile` now saves name and phone (the photo stays upload-only) (root cause: the endpoint committed a different DB session from the one `current_user` lived in), `null` clears, a different email is refused (`email_change_not_supported`) and so is a password (`use_change_password`) ([SOP](../sop/2026-11-07-profile-update-persistence.md)); vitals are validated on write: six types, units, plausible ranges ([SOP](../sop/2026-11-07-vitals-validation.md)); a patient can grant, list and revoke caregiver access to their vitals and a caregiver lists who shared ([SOP](../sop/2026-11-07-vitals-access-grants.md)). [FE guide](../fe-integration-guide-patient-profile-vitals.md) rendered from 58 live captures (test harness).

**Update (2026-11-07, P4-BE patient cancel):** the patient app can cancel a booking and see the fee first: `GET /booking/{id}/cancel-terms` and `POST /booking/{id}/cancel` over the shared `booking_cancellation` rules (booker only, idempotent replay, verify-before-cancel for unpaid bookings, refund queued for approval to the original method, never the wallet), and `BookingResponse` carries `cancel_fee_tier`, `cancel_fee` and a `refund` summary. No migration. Verified by 60 tests (incl. real concurrent races and the 12 h / 2 h boundaries), an Opus money review (fixed) and 60 live captures against a fake Paystack ([SOP](../sop/2026-11-07-patient-cancel.md), [FE guide](../fe-integration-guide-patient-bookings.md)). Branch `feature/patient-cancel`, not pushed.

**Update (2026-11-07, patient notifications, P8-BE):** the backend half of the patient app's notifications is built (migration `0021`, branch `feature/patient-notifications`, not pushed or merged; [SOP](../sop/2026-11-07-patient-notifications.md); [FE guide](../fe-integration-guide-patient-notifications.md), live-captured): an in-app feed plus Expo push for app bookers, through the existing booking-event outbox; WhatsApp bookings are unchanged. A real push to a device and the `caregiver_arrived` trigger are open.

**Update (2026-10-30, change password):** the backend endpoint is built (migration `0020`: `users.token_version`; app-user tokens now carry a `tv` claim, so a password change ends every older session). The app screen waits for the backend PR to merge. Login for app users still has **no** lockout or rate limit (only this endpoint's wrong-current-password backoff); see the deferred follow-ups.

**Update (2026-10-27, follow-ups):** WhatsApp and JWT follow-ups ([SOP](../sop/2026-10-27-whatsapp-jwt-followups.md), branch `fix/whatsapp-jwt-followups`, PR pending): the fake Meta carries the business-scoped user ids real payloads have, uvicorn's access log no longer prints the webhook's `hub.verify_token`, the 413 constant is no longer deprecated, and `get_user_or_admin` verifies a token before choosing its decoder (the Semgrep-flagged unverified peek is gone). The live Meta test of 2026-10-19 proved the pipeline end to end, but **WhatsApp delivery is still blocked by Meta business verification** (started 2026-10-27, takes days).

**Update (2026-10-27, A3 slice 3):** refunds v2 is **MERGED** as Theoakshealthcare/backend#19 (`f4b2f80`, 2026-10-27, migration `0014`), on top of PR #18 (migration `0013`). One refund queue; a person approves every refund (Finance up to the ₦50,000 cumulative limit, a Super Admin above it or for wallet credit); one destination; Paystack refunds with webhooks, reconcile and bank details; caregiver take-back; the legacy refund routes answer `410`. Verified by tests, 100 random sequences, forced races and live captures against a **fake** Paystack ([SOP](../sop/2026-10-21-refunds-v2.md), admin FE guide 12.12); a live Paystack run and the console screens are open.

**Update (2026-10-19):** Finance may approve and cancel payout batches and payouts (`payouts.execute`); retry, resolve, force and unfreeze stay Super Admin only ([SOP](../sop/2026-10-19-finance-approves-payouts.md)). The slice-2 screens are merged: admin payouts console and caregiver bank-account screen (Theoakshealthcare/oaklycare-caregiver-mobile #1–#3). The console's per-role action gating follows in its own PR. Finance also reads the audit log (`audit.read`, migration `0013`, [SOP](../sop/2026-10-19-finance-audit-read.md)).

**Update (2026-10-12, A3 slice 2):** caregiver payouts are MERGED (Theoakshealthcare/backend#14, b88bdf0, migration `0012`, with the money reviews' double-payment fixes folded in and the dispute handling replaced by one invariant, 2026-10-12): weekly, admin-approved Paystack Transfer batches replace self-withdrawal. Verified by tests and live captures against a **fake** Paystack; a live Paystack run, and Paystack OTP disabled for API transfers, are still open. Refunds v2 and ledger adjustments are next.

**Update (2026-10-07, A3 slice 1):** caregiver earnings are credited on completion, held, and released by a worker job (migration `0011`, merged as innocent98/backend#34, ba61e65). Payouts, refunds v2 and ledger adjustments are next.

**Update (2026-10-07):** Backend PRs #1–#32 and caregiver monorepo PRs #1–#11 are merged. Done since the last roll-up: admin A0 (#21) and A1 console (monorepo #6); tech debt (#23); WhatsApp W1–W3 (#22, #24, #27), default multipliers and geocoding (#28), drop-out re-dispatch with two-tier fees and the booking policy (#30), caregiver cancel window (#32); A2 bookings ops API (#26, backend only); account deletion as anonymisation (#29); pricing settings audit (#31); caregiver app account, wallet, notifications and directions screens (monorepo #7–#11). Migrations `0001`–`0010` are on `main`. Still open: A2 console screens, A3–A5, W4–W5, the remaining caregiver app screens (section 8), and the owner and device items.

**Snapshot (2026-10-27):** 
- **Items:** 210 done (`[x]`), 158 open (`[ ]`), counted over every task line (the 2026-10-21 count was 209 and 156).
- **Sections done:** 11 (tech debt), 12 (account deletion), 13 (pricing audit). Section 8 (Phase C) has C0–C4 and the post-C4 fixes merged, but its remaining screens are not built and the device run is pending, so it is in progress, not done.
- **Sections in progress:** 0, 6, 7, 8, 9 (A0, A1, the A2 API, A3 slices 1, 2 and 3 merged on the backend; slice 2's screens are merged; slice 3's console screens and a live Paystack run remain for payouts and refunds), 10 (W1–W3b done; the live Meta check proved the pipeline but delivery waits on Meta business verification).
- **KYC (2026-10-27, design only):** section 14 adds 14 open items (counts above not recounted; they exclude these).
- **Sections planned or not started:** 1 and 2 (open items are mostly the owner's secret rotation and the remaining hardening list), 3–5, plus A2 screens, A3–A5, W4 and W5.

**Baseline:** the full review of all three repos on 2026-09-24 (it predates this file).

**Legend:**
- `[x]` done and verified
- `[ ]` not done
- ⚠️ critical: security or money

---

## 0. Foundation / tooling — 🟡 in progress
- [x] Backend on Poetry (`pyproject.toml` + `poetry.lock`), with Docker updated — 2026-09-29, #1, see [SOP](../sop/2026-09-29-poetry-migration.md)
- [x] Backend CI: lock check, bug-class lint, app smoke test — 2026-09-29
- [x] Backend `.gitignore` — 2026-09-29
- [x] Merge `chore/poetry-migration` (the deploy target is Docker). 2026-10-05, #1
- [x] pytest harness: throwaway Postgres (testcontainers), factories, network guard, run in CI. 2026-10-05, #3, [SOP](../sop/2026-10-05-test-harness.md)
- [x] Phase 0 WP-A–D merged to `main` (harness, secrets, access control, money). 2026-10-05, PRs #3–#8
- [x] Phase 0 WP-E (E1–E5 all merged, #11–#14, 2026-10-05): [plan](../plans/2026-10-05-phase-0-security-foundations.md#wp-e-foundations-so-a-booking-can-complete-branches-from-main-which-now-includes-wpad)
  - [x] E2 money in kobo. 2026-10-05, #11, migration `68b8941cfc28`, [SOP](../sop/2026-10-05-money-in-kobo.md)
  - [x] E5 caregiver approval API (mandatory background check) + audit log. 2026-10-05, #12, migration `2e543a04ee5d`, [SOP](../sop/2026-10-05-caregiver-approval.md)
  - [x] E3 Redis + ARQ worker, unpaid-booking expiry. 2026-10-05, #13, migration `9b1d4e7a3c52`, [SOP](../sop/2026-10-05-jobs-and-dispatch.md)
  - [x] E4 skills-based matching + dispatch waves. 2026-10-05, #13, same migration and SOP
  - [x] E1 migration baseline: one migration `0001_baseline`, built from the models; the test harness uses it. 2026-10-05, [SOP](../sop/2026-10-05-migration-baseline.md). No production data exists, so there was nothing to preserve.
- [ ] Clean the ruff backlog, then enforce the full ruleset and `ruff format`
- [x] Python 3.11 → 3.13. 2026-10-06, #23, [SOP](../sop/2026-10-06-tech-debt.md)
- [x] Library swaps: passlib → pwdlib · python-jose → PyJWT · google-generativeai → google-genai. 2026-10-06, same SOP

## 1. Secrets & repo hygiene — 🟡 in progress (code fixes merged; key rotation is an owner action)
- [ ] ⚠️ **Owner:** rotate every secret in the committed backend `.env` ([runbook](../sop/2026-10-05-secrets-and-rotation.md)): JWT secret, SMTP, Gemini, Paystack keys and webhook secret, Cloudinary, Supabase DB password
- [x] Re-encryption script for vitals and FallGuard data with multi-key support. 2026-10-05, `security/secrets`, [SOP + runbook](../sop/2026-10-05-secrets-and-rotation.md)
- [x] `.env` untracked; configuration comes from the server env file (Docker). 2026-10-05, `security/secrets`
- [x] Removed the hardcoded DB password and credentials from the code; required settings fail fast. 2026-10-05, `security/secrets`
- [ ] ⚠️ Patient app: remove the committed release keystore and its passwords (`android/gradle.properties`), and decide whether to reset the Play upload key
- [ ] Decide on a history rewrite (`git filter-repo`) for each repo
- [x] Backend `__pycache__` files untracked. 2026-10-05
- [ ] Untrack the caregiver app's `.env`

## 2. Backend security & money fixes — 🟡 in progress (most fixes merged; remaining items below)
- [x] ⚠️ Authenticate the booking WebSockets (they currently use hardcoded demo users) — `security/access-control`, 2026-10-05
- [x] ⚠️ Require auth and ownership checks on the prescription endpoints — `security/access-control`, 2026-10-05
- [ ] ⚠️ Admin approval for caregiver identity; stop accepting the verification result from the client. Designed 2026-10-27: the provider's signed webhook, confirmed by an authenticated pull, is the only source of `verified`; the client route answers 410 (section 14, slices K2–K4, [design](../plans/2026-10-27-caregiver-kyc-design.md)). Note: the route is already non-authoritative in code (`process_verification_result` only moves to `in_progress`), but it still stores arbitrary client JSON
- [x] ⚠️ Make the caregiver document uploads private (they're under the public `/uploads` mount) — 2026-10-05, `security/access-control` (no legacy files to migrate)
- [x] ⚠️ Reject refresh tokens used as access tokens (check the `type` claim) — `security/access-control`, 2026-10-05
- [x] ⚠️ Validate that withdrawal amounts are positive, and lock the wallet row — 2026-10-05, `security/money`
- [x] ⚠️ Fix refund approval paying twice (wallet credit plus a Paystack refund) — 2026-10-05, `security/money`
- [x] ⚠️ Make the Paystack webhook safe to replay, and check the paid amount against the booking — 2026-10-05, `security/money` (also `verify-payment`)
- [x] Wallet transactions: remove the nested `db.begin()` — 2026-10-05, `security/money`
- [x] Password reset: fix the email arguments that cause a 500 — 2026-11-07, `fix/forgot-password-email` (device-pass-1 DP1-01; unknown emails now get the same 200; [SOP](../sop/2026-11-07-forgot-password-email.md))
- [x] Password reset: a short emailed code instead of the ~200-character JWT — 2026-11-07, `feature/password-reset-code` (migration `0022`, PR #42; hashed 5-digit code, 15 min, 5 tries, 3 emails/h, 20 wrong/24 h; reset applies the policy and ends other sessions; legacy token form kept, deprecated; [SOP](../sop/2026-11-07-password-reset-code.md), [FE guide](../fe-integration-guide-password-reset.md), live-captured)
    - [ ] **App** patient `resetPassword({code, newPassword})` adapter sends `{email, code, new_password}`; caregiver `ResetPassword.tsx` to a 5-digit code field; then switch the legacy token form off (`PASSWORD_RESET_LEGACY_TOKEN_ENABLED=false`) and delete it

- [x] Visit rules from device pass 1 (DP1-05, DP1-06, cancel follow-up #1) — 2026-11-07, `feature/visit-rules` (not pushed; [SOP](../sop/2026-11-07-visit-rules.md); no migration, 0021 stays reserved)
  - [x] Short-visit hold: a visit completed after under 50% of the booked time on site is credited `held` for Finance (constant `SHORT_VISIT_MIN_PERCENT`); `start` unchanged by decision
  - [x] Final decline: accept after decline is `403 "You declined this offer"`; `response` added to the caregiver notification list
  - [x] Wallet-credit refunds off in v1: `REFUND_WALLET_CREDIT_ENABLED` (default false), `409 wallet_refunds_disabled`
  - [ ] Re-run the caregiver and admin FE captures so the guides' **[not live]** passages become captures
- [ ] Password reset: build a real reset experience: the email carries a ~200-character JWT the caregiver must paste as a "code"; use a short code or a working deep link (needs a product decision and an app change)
- [x] Vitals access grant: stop comparing a user ID with a patient ID: grant, revoke and list fixed 2026-11-07 (`fix/profile-vitals-validation`, [SOP](../sop/2026-11-07-vitals-access-grants.md)). The `accepted`-status half was fixed 2026-10-27: only an `in_progress` visit or a grant gives a caregiver access
- [x] Only the booking's own caregiver can cancel it or change its state; only paid bookings can be accepted — `security/access-control`, 2026-10-05
- [x] Public diagnostics removed: `/booking/ws/stats` is admin-only, `/auth/test-cloudinary` deleted — 2026-10-05
- [x] `GET /caregiver/verification-status` returned 500 instead of 403/404 — 2026-09-29
- [ ] Rate limiting on login, OTP and password recovery
- [ ] Fix the Alembic migration graph (two roots) so `upgrade head` works on an empty DB
- [ ] Share WebSocket state across workers (Redis), or run a single worker
- [ ] Move document storage off the local disk (Cloudinary or S3)

## 3. Patient app — ⏸️ paused (patients use WhatsApp, see sections 6 and 10)
- [x] Auth: login, register, verify email, profile edit
- [x] Booking: preview, create, Paystack pay, list, details
- [x] FallGuard: questions, submit, result, history
- [x] Vitals: manual entry, list, history, CSV export (manual entry is the **caregiver's** since 2026-11-29: a patient only reads, see the update at the top)
- [x] ⚠️ Cancel booking calls an endpoint that doesn't exist: **backend built 2026-11-07** (P4-BE: `GET /booking/{id}/cancel-terms`, `POST /booking/{id}/cancel`, fee and refund status on the booking; branch `feature/patient-cancel`, [SOP](../sop/2026-11-07-patient-cancel.md), [FE guide](../fe-integration-guide-patient-bookings.md)). The patient app screen (P5) is still to build
- [x] FallGuard scored on the server, bad submissions a stable 422 (2026-11-07, `feature/fallguard-score-payment-link`, [SOP](../sop/2026-11-07-fallguard-server-scoring.md), [FE guide](../fe-integration-guide-patient-fallguard.md))
- [x] Bank account in another name is held for Finance review instead of refused; name match accepts short forms (2026-11-25, `feature/bank-name-review`, migration `0030`, [SOP](../sop/2026-11-25-bank-name-review.md)); **open:** console page for the queue, live Paystack lookup, push + CI
  - [x] Caregiver told when Finance decides a held account (push + e-mail, once, no other name in the text) and the wallet summary shows `payout_account_hold` / `payout_held_kobo` (2026-12-01, `feature/bank-decision-notifications`, no migration, [SOP](../sop/2026-11-25-bank-name-review.md), [FE guide 10.2/10.3](../fe-integration-guide-caregiver.md)); verified by tests and live captures against fake Paystack and fake Expo; **open:** real device push, caregiver app banner (`feature/held-payout-wallet`)
- [x] FallGuard advice works with the owner's key: `GEMINI_MODEL` setting (default `gemini-3.5-flash`), 404 fallback to `gemini-3.1-flash-lite`, failures logged (class + status), submit never raises (2026-11-08, `fix/gemini-model-bank-name`, [SOP](../sop/2026-11-08-gemini-model-bank-name.md)); **a real Gemini call from the API is still unverified**
  - [ ] Owner: confirm the seeded option values (Q21, Q23, Q24 look reversed; Q10 overlaps). Not changed in code
  - [ ] Require every active question to be answered? (today a partial submission is accepted)
- [x] "Pay now" after an app restart: `POST /booking/{id}/payment-link` (merged #44, [SOP](../sop/2026-11-07-patient-payment-link.md))
  - [x] Paystack link stored at create (`bookings.paystack_authorization_url` / `paystack_access_code`, migration `0023`), route returns it instead of re-initialising a seen reference; old bookings with no stored link fall back to 503 and drain with the 30-minute window; Alembic single-head check in `scripts/ci_smoke.py` (2026-11-07, `feature/payment-url-persist`, [SOP](../sop/2026-11-07-payment-link-persist.md), [FE guide](../fe-integration-guide-patient-bookings.md) section 10; Opus reviewed; **not proven against the real Paystack**)
  - [ ] Prove the stored link against Paystack test mode; re-point the patient "Pay now" screen
  - [x] Optional Paystack `channels` (`card`, `bank_transfer`) on `POST /booking/create` and, for a booking with no stored link, `POST /booking/{id}/payment-link`; absent = today's payload byte for byte; the first link wins (2026-11-24, `feat/booking-paylink-channels`, no migration, [SOP](../sop/2026-11-24-booking-paylink-channels.md), [FE guide section 14](../fe-integration-guide-patient-bookings.md)); open: Paystack test-mode check that `bank_transfer` is enabled for the integration, Opus review of the money-path diff
  - [ ] **Store the create-time `authorization_url` (migration) so the link works against the real Paystack**: Paystack refuses a repeated reference; the fake accepts it. Lead to decide
- [x] Empty `booking_settings` is a 503 `booking_settings_not_configured`; every new environment needs its first pricing version (`POST /booking-settings/`), never auto-seeded
- [ ] Profile edit clears `user.patient`, which silently breaks vitals

- [ ] Profile edit clears `user.patient`, which silently breaks vitals (backend: `PUT /auth/profile` now saves and answers flat; the app must re-read `/auth/me`, see the [FE guide](../fe-integration-guide-patient-profile-vitals.md))
- [ ] Token refresh can deadlock on a 401
- [ ] Vitals insights and caregiver-access response shapes don't match the backend
- [ ] Password reset flow, full logout. Delete account: the backend is fixed (section 12); the apps still need the screen and the 409 message
- [ ] Replace mocks: home, notifications, chat, AI note taker, tracking map, wallet, prescriptions
  - [x] **Backend for notifications (P8-BE)** 2026-11-07, `feature/patient-notifications`, migration `0021`: `notifications` table, `GET /patient/notifications` (paged, `unread_count`), `POST .../{id}/read`, `POST .../read-all`, outbox delivery to feed + Expo push for confirmed/paid, caregiver found/changed/on the way/arrived, visit started/completed, cancelled (caregiver or Oakly), no caregiver found, refund started/completed/needs bank details; lock-screen-safe text; failures never touch the booking; erasure deletes the feed
  - [ ] App screen: notification list, badge, push registration and tap-to-open (slice P8, needs EAS project and APNs/FCM keys)
  - [x] A caregiver "I've arrived" step so `caregiver_arrived` is sent: the `arrived` action stamps `bookings.arrived_at` and fires it, once per assignment, app bookings (2026-11-07, `feature/caregiver-arrived-earning`, migration `0024`, [SOP](../sop/2026-11-07-caregiver-arrived-earning-policy.md)); caregiver app button and a device delivery proof still to do
- [ ] Remove about 4.5k lines of dead code (`FallguardAssessment1–24`, `VitalDetails`, old hooks)
- [ ] Move tokens to `expo-secure-store`; base URL from `EXPO_PUBLIC_API_URL`
- [ ] Expo SDK 53 → 57, one SDK at a time; new architecture on; MMKV 4

## 4. Caregiver app (old prototype list) — ➡️ superseded by section 8
- [ ] Expo SDK 53 → 57 (before the bug fixes); `expo-av` → `expo-audio`
- [ ] Login navigation after the first success; session restore and auth gate; token refresh
- [ ] Setup step 1 sends `house_address` but the backend expects `address`
- [ ] Service calls: throw on failure, or check `.success`; unwrap `.data`
- [ ] Bookings status filter; register the `BookingDetails`, chat and notes screens
- [ ] Real Home: earnings, wallet, availability, job requests
- [ ] Identity verification against the real backend flow (now section 14, KYC with Dojah)

## 5. Cross-repo — ⚪ planned
- [ ] Shared package: UI kit, theme, auth store, API client (about 30 files are duplicated today)
- [ ] API types generated from `/api/v1/openapi.json`
- [ ] Single source for docs: the backend `docs/` replaces the copied `*_INTEGRATION_GUIDE.md` files
- [ ] FE integration guides rebuilt from captured live responses

## 6. WhatsApp patient channel — 🟡 in progress (W1–W3b merged; see section 10)
Spec: [PRD](../prd/PRD-whatsapp-patient-channel.md) · [proposal](../proposals/2026-09-29-whatsapp-patient-channel.md). The IDs below refer to requirements in the PRD.
- [ ] **Launch prerequisites (PRD §6):**
  - [x] Caregiver approval flow exists (P1). 2026-10-05, E5
  - [x] Matching uses structured skills (P2). 2026-10-05, E4
  - [ ] Caregiver app reports location (P3). Met in code by C4; needs device verification
  - [x] Dispatch waves and timeout (P4). 2026-10-05, E4
  - [x] Paystack webhook safe to replay and checks the amount (P5). 2026-10-05, WP-D
  - [x] Scheduler, including expiry of unpaid bookings (P6). 2026-10-05, E3
  - [x] Bookings no longer require an email (P7). 2026-10-06, W1 (phone-first users)
  - [x] Caregiver actions check ownership (P8). 2026-10-05, WP-A
  - [ ] Critical security items closed (P9)
  - [x] Money stored in kobo (P10). 2026-10-05, E2
  - [ ] Meta business verified (P11)
- [ ] **Meta onboarding:** business portfolio, verification, dedicated number, display name, WhatsApp Business Account, payment method, templates (PRD §13–14)
- [ ] **Infrastructure:**
  - [x] Redis. 2026-10-05, E3
  - [x] Worker queue and scheduler. 2026-10-05, E3 (ARQ)
  - [ ] Non-sleeping hosting plan
- [ ] **Data model:** contacts, conversations, message metadata, care recipients and relationships, consents, quotes, dispatch waves, ratings, templates (PRD §10). Done: W1 tables, `quotes` and booking columns (W2, `0005_whatsapp_booking`), dispatch waves (earlier). Missing: ratings, a `message_templates` table (the registry is code for now)
- [x] **Webhook, Flow data endpoint and outbound sender** (WA-FR-1–4, §11). Webhook and sender 2026-10-06, W1 (own httpx client, not PyWa); Flow data endpoint (RSA-OAEP + AES-GCM, signature, ping/INIT/data_exchange/BACK) 2026-10-06, W2
- [x] **Consent and opt-out** (WA-FR-5–9). 2026-10-06, W1, #22 (button consent, STOP / STOP DATA / START; the consent Flow is deferred)
- [x] **Menu and navigation** (WA-FR-10–12). Menu and two-miss handover W1; 30-minute idle expiry that never loses a created booking W2
- [x] **Booking Flow and location request** (WA-FR-13–17). 2026-10-06, W2, #24 (verified locally against the fake Meta; not yet on Meta's Flow builder). No pin: the typed address is geocoded (Google, optional key) and a confident in-city result is used; otherwise the booking is held for an address check (2026-10-06, #28)
- [x] **Quote with 30-minute price lock** (WA-FR-18–21). 2026-10-06, W2. A service with no configured multiplier is priced at the default 1.0 in both channels, one shared lookup, logged for ops (2026-10-06, #28); admins make multipliers configurable in A4
- [x] **Paystack link, expiry and webhook confirmation** (WA-FR-22–27). 2026-10-06, W2 (WA-FR-26 callback page waits for the web companion, W4)
- [ ] **Matching and assignment notifications** (WA-FR-28–31). Caregiver-assigned message shipped in W3 (#27, 2026-10-06); `matching_delayed` and `no_caregiver_found` (WA-FR-29/31) are not built
- [ ] **Visit lifecycle notifications and visit code** (WA-FR-32–37). Visit code, on my way, started and completed messages shipped in W3 (#27, 2026-10-06); the 24 h / 1 h reminders are not built
- [x] **My bookings and cancellation policy** (WA-FR-38–39). 2026-10-06, W3, #27; two-tier fee and admin policy 2026-10-07, #30
- [x] **Emergency screen, human handover, no-medical-advice guard** (WA-FR-40–42). 2026-10-06, W1 (state emergency numbers still to be verified)
- [ ] **Web companion:** magic links, step-up authentication, tracking and booking pages (WA-FR-43–48). Planned as W4 (section 10)
- [ ] **Phase 2:**
  - [ ] FallGuard via a WhatsApp Flow, scored on the server (WA-FR-49–51)
  - [ ] Vitals reminders (WA-FR-52)
  - [ ] Recipient consent and care circle (WA-FR-53–55)
  - [ ] Pidgin
  - [ ] Abuja launch
- [ ] **Phase 3:** doctor teleconsultation (WA-FR-56–58)
- [ ] **Compliance:** impact assessment (DPIA), privacy notice, data protection officer, NDPC registration check, retention periods (WA-NFR-9–10)

## 7. Admin Console — 🟡 in progress (A0, A1 merged; A2 API merged; see section 9)
Spec: [PRD](../prd/PRD-admin-console.md). v1 must ship before the WhatsApp closed pilot.
- [x] **Admin auth:** separate admin identity, TOTP MFA, a single `require_permission` check, roles and permissions, invite flow, bootstrap CLI. (AD-FR-81–84) Done in A0 (#21, 2026-10-06), see section 9. `create_test_admin.py` and the default credentials were already removed in Phase 0.
- [x] **Append-only audit log and audit viewer** (AD-FR-85): the log was Phase 0; the viewer API `GET /admin/audit` is A0. The console screen is not built (moved to A5).
- [ ] **Overview:** KPIs, items needing attention, current supply (AD-FR-1–6)
- [x] **Caregiver verification:** queue, detail, document, identity and background decisions, approve/reject, structured skills, suspend (AD-FR-7–14). 2026-10-06, backend E5 (#12) and the A1 console (monorepo #6)
- [ ] **Private document storage:** signed URLs, migrate existing files, remove the public `/uploads` access (AD-FR-15–18)
- [ ] **Bookings:** list and detail, unmatched queue, assign/reassign, admin cancel, status correction (AD-FR-19–25). API merged 2026-10-06 (A2, #26); console screens not built
- [ ] **Payments:** payment list, webhook exceptions, daily reconciliation (AD-FR-28–31)
- [x] **Refunds v2:** exactly one destination per refund, approval limits, refund webhooks, notifications (AD-FR-32–36). Built and verified locally 2026-10-21, merged 2026-10-27 (#19, `f4b2f80`); API only (console screens, a live Paystack run and app-patient notifications open)
- [ ] **Caregiver pay:** earnings credited on completion and ledger done (A3 slice 1); scheduled Paystack Transfer payout batches with admin approval done in code, tested against a fake Paystack (A3 slice 2, 2026-10-12, not yet run against live Paystack); ledger adjustments (AD-FR-42) open
- [ ] **People:** search, masked view, suspend, consent records (AD-FR-45–48)
- [ ] **Pricing:** (APIs `/booking-settings` and `/admin/booking-policy` exist; console screens are A4) versioned price books with preview and publish; service areas; Nigerian form options (AD-FR-51–56)
- [ ] **Support inbox:** WhatsApp handovers, 24-hour window enforcement, urgent alerts (AD-FR-59–63)
- [ ] **Ratings list and low-rating review tasks** (AD-FR-65)
- [ ] **FallGuard question editor with versioning;** remove the admin calls from the patient app (AD-FR-68–69). *Superseded 2026-11-25: FallGuard v2.0 questions are versioned JSON released with the code (PDF SR-14), so there is no editor; the admin create, update and delete routes answer 410.*
- [ ] **Break-glass clinical access, with every access audited** (AD-FR-73–74)
- [ ] **WhatsApp ops:** templates, number health, opt-outs (AD-FR-75–77)
- [ ] **CSV exports with masking** (AD-FR-88)
- [ ] **v1.1:** partial refunds, scheduled payouts, city pricing, prescription ops, quality card, charts, live map
- [ ] **v2:** clinicians and MDCN checks, pharmacy partners (AD-FR-79–80, 72)

## 8. Phase C: Caregiver app (supply side) — 🟡 in progress (C0–C4 and the post-C4 fixes merged; remaining screens not built; device verification pending)
Plan: `docs/plans/2026-10-05-caregiver-app.md` in the caregiver monorepo. Goal: nurses and caregivers sign up, get approved, go available, receive offers by push, accept, and run the visit.
- [x] **C0 Monorepo scaffold**: pnpm workspace, `packages/api-client`, CI. Merged 2026-10-06, caregiver#1
- [x] **C1 Expo SDK 57 upgrade and cleanup**: continuous native generation, unused dependencies removed, `expo-secure-store`, typecheck/lint/test in CI. Merged 2026-10-06, caregiver#2. ⚠️ The iOS Simulator run is pending a newer Xcode (26.2 can't build SDK 57).
- [x] **C3 Backend support for the app**: push tokens and job-offer push, availability, `on_my_way` and the visit code, `GET /caregiver/home`, offer-view redaction, FE guide generated from live captures. Merged 2026-10-06, backend#15, [SOP](../sop/2026-10-05-caregiver-mobile-support.md), migration `0002_caregiver_mobile`.
  - [x] 1. Push tokens: `push_tokens`, `POST`/`DELETE /devices/push-token`, `PushService` (Expo, batches, prunes `DeviceNotRegistered`, mocked in tests)
  - [x] 2. Job offers by push from dispatch waves (after commit, best effort, no patient data)
  - [x] 3. Availability: `POST /caregiver/availability` (approved only; going unavailable stops new offers)
  - [x] 4. Visit lifecycle: `en_route` status, `on_my_way`, 4-digit visit code (encrypted; `start` requires it; 3 wrong tries lock it for 15 minutes). Partly covers WA-FR-34/35 (the WhatsApp message with the code is not built)
  - [x] 5. `GET /caregiver/home`
  - [x] 6. [FE integration guide](../fe-integration-guide-caregiver.md) with live captures (`docs/fe-captures/caregiver/`, `scripts/capture_caregiver_flow.py`)
  - [x] 7. One Alembic migration on top of `0001_baseline`
  - [x] 8. Opus review (approve-with-fixes; offer-view, ping-availability and suspension fixes applied), merged as backend#15
- [x] **C2 Core flows on the typed client**: React Query, single-flight refresh, auth gate, onboarding and verification status, bookings and offers (offer view only), 51 tests. Merged 2026-10-06, caregiver#3. The review also fixed an api-client retry bug for requests with a body.
- [x] **C4 Supply features**: availability toggle, foreground location (and background only from on my way until complete; pings never carry `is_available`), serialised tracking controller, push registration and tap-to-open, visit flow with code and lockout, live Home on `/caregiver/home`. 168 tests. Merged 2026-10-06, caregiver#4
  - [ ] Verify on a device or Simulator against a local backend (blocked: Xcode 26.2 can't build SDK 57)
  - [ ] Real push: EAS project + `projectId`, APNs/FCM credentials (owner)
- [x] **Post-C4 screens and fixes** (caregiver monorepo)
  - [x] Account, wallet, notifications and directions screens. 2026-10-07, #7
  - [x] About and FAQ open the Oakly website. 2026-10-07, #8
  - [x] Fix: every API call failed in the real app (React Native `Response` instanceof in the api-client). 2026-10-07, #9
  - [x] Fixed, width-responsive type scale; no mid-word wraps; onboarding and nav fixes. 2026-10-07, #10
  - [x] On-my-way window; drop-out button only for WhatsApp bookings more than 2 h out. 2026-10-07, #11
  - [x] Expo SDK 57 patch bumps. 2026-10-06, #5
- [ ] **Remaining screens from the [gap analysis](../plans/2026-10-06-caregiver-design-gap-analysis.md)** (backend #25 is the analysis only; none built)
  - [x] Client profile: `GET /caregiver/bookings/{booking_id}/client` (assigned caregiver, live visit only, one 404 otherwise; Opus-reviewed; FE guide with captures), `feat/caregiver-client-profile` stacked on the vitals fix, [SOP](../sop/2026-10-27-caregiver-client-profile.md). App screen in the monorepo (stacked on the Vitals tab). Not yet merged. Care plan section awaits care plans; vitals per relative awaits `care_recipient_id` on vitals
  - [x] Chats list: `GET /caregiver/chats` (2026-11-24, `feat/caregiver-chats-list`, no migration; [SOP](../sop/2026-11-24-caregiver-chats-list.md); FE guide section 7 from live captures `250`-`256`): the caregiver's conversations with patient name, service, status, visit start and a 140-character last message, cursor paged, no `unread_count` (the chat records no read state). Not merged. Follow-ups: read tracking + unread badge, index on `chat_messages.booking_id`
  - [x] Vitals backend fix: caregivers got a 500 on every `/vitals` call (`'active'` is not a booking status). Fixed with 12 new tests, `fix/vitals-caregiver-access`, [SOP](../sop/2026-10-27-vitals-caregiver-access-fix.md). Not yet merged
  - [ ] Vitals tab: manual entry, charts, report (app built on `feat/caregiver-vitals`, SOP in the monorepo `docs/sop/2026-10-27-caregiver-vitals-tab.md`; needs the fix above deployed; Critical/Normal chips, insights, device pass pending)
  - [ ] FallGuard incident log and questionnaire
  - [ ] **Care plans** (design and slice plan: [2026-10-27-caregiver-care-plans-design.md](../plans/2026-10-27-caregiver-care-plans-design.md); owner decisions of 2026-10-27: nurses and a Clinical Reviewer create/edit, other caregivers view and tick tasks, no family view in v1, seeded templates, medications record-only, plan follows the client and is visible only while assigned, Fernet at rest). Four backend slices and three app slices, one PR each, none merged yet
    - [ ] Design doc, builder check, seeded template drafts and slice plan: written 2026-10-27 on branch `docs/care-plans-design` (docs only, not merged)
    - [ ] Owner confirms the design's assumptions A1-A11 (section 12 of the doc), and a clinician reviews the seeded templates and the medication "not clinical advice" copy before go-live. **Clinician review pack written 2026-11-07 ([docs/clinical/clinician-review-pack.md](../clinical/clinician-review-pack.md): templates, medication notice, vitals ranges and flags, FallGuard questions and bands, emergency handling), awaiting the clinical lead's sign-off; nothing is signed off yet**
    - [x] **B1 Foundation** (2026-10-27, `feat/care-plans-core`, stacked on K1's `feat/kyc-foundation`, migration `0016_care_plans_core`, not merged; [SOP](../sop/2026-10-27-care-plans-core.md); Opus-reviewed; FE guide section 16 from live captures): subject and access rule shared with the client profile; `can_author_care_plans` on `GET /caregiver/home`; `care_plan_templates` + 5 seeds, `care_plans`, `care_plan_goals`, `care_plan_tasks`, `care_plan_events`; templates list/preview, assigned list, candidates, visit summary, create (blank or from a template), get, patch (allergies, special instructions, complete/archive), goals add/edit/remove; `family_visible` (default false) on goals/tasks plus the tested family access check over `CareRelationship` and consent (not exposed); erasure hook; `reencrypt_health_data` column list; Opus review; SOP, FE guide from captures
    - [x] **B2 Ticks, notes, progress** (2026-10-28, `feat/care-plans-tasks`, stacked on B1's `feat/care-plans-core` (#26), migration `0017_care_plan_ticks_and_notes`, not merged; [SOP](../sop/2026-10-28-care-plans-ticks-notes.md); Opus-reviewed; FE guide sections 16.13-16.20 from live captures): `care_plan_task_completions`, `care_plan_observations` (`family_visible` default false, settable by no request); task add/edit/remove, day view, idempotent tick/untick (today in Africa/Lagos, own in-progress visit, share-locked against plan completion), observations (append-only, keyset paged), progress over visit days, `progress_percent` on the assigned list; `capabilities.can_tick_tasks`/`can_add_observation`; erasure wipes note bodies; re-encrypt list and an introspection test over every `care_plan*` table
    - [x] **B3 Medications** (2026-10-28, `feat/care-plans-medications`, cut from `oakly/main` 11f7e48, migration `0018_care_plan_medications`, not pushed or merged; [SOP](../sop/2026-10-28-care-plans-medications.md); Opus-reviewed; FE guide sections 16.21-16.25 from live captures `240`-`244`): `care_plan_medications` (name, strength, dose, route, reason, prescriber and note are one Fernet JSON; frequency, times and dates plaintext); add, edit, stop (stopped, never deleted; a stopped one is not editable); `medications` on the plan detail; record only (D4), the "not clinical advice" wording is one constant (`MEDICATION_NOTICE`) used in the OpenAPI descriptions; erasure nulls the ciphertext, re-encrypt list extended. **Go-live gate unchanged: a clinician signs off the notice wording**
    - [x] **B4 Admin API** (2026-10-28, `feat/care-plans-admin`, stacked on B3, migration `0019_care_plan_admin_permissions`, data only; [SOP](../sop/2026-10-28-care-plans-admin.md); Opus-reviewed, 2 MED fixed; admin FE guide section 12.13 from live captures `500`-`513`): `careplans.read/write/templates` for the Clinical Reviewer and Super Admin; 17 admin routes (list, open, create, edit, goal/task/medication writes, notes read/write, template list and sign-off) over the same services as the caregiver routes; every admin write is an `admin_audit_log` row in the same transaction, and so is opening a plan, reading its notes, a stale-version `409` and a no-change write; no plan text in any audit row. **No console screens in v1** (the Clinical Reviewer authors through the API). **Go-live gate unchanged: every seeded template reviewed (now possible through the review route) or removed**. Follow-up: caregiver B1-B3 `404`/`409` responses lack `no-store`
    - [ ] **M1 App: hub, create, details, goals** (monorepo `feat/caregiver-care-plans-hub`, after B1): Home card (nurse only), Assigned/Templates tabs, template preview and client picker, create form, details accordions, add goal, Edit Plan, client-profile "Care plan" row
    - [ ] **M2 App: ticks, notes, progress** (monorepo, after B2): day tabs and ticks, add task, observations and special notes, View Progress, "add notes before clock-out" prompt
    - [ ] **M3 App: medications** (monorepo, after B3): list, add form, "not clinical advice" banner
    - [ ] Device pass for the care plan screens (with the rest of the caregiver app)
  - [ ] Chat relay via WhatsApp
  - [ ] Masked calling (no recording)
  - [ ] Change password
    - [x] **Backend** `POST /api/v1/auth/change-password` (2026-10-30, `feature/change-password`, migration `0020_user_token_version`, not pushed or merged; [SOP](../sop/2026-10-30-change-password.md); FE guide section 17, live-captured): current password required, 8-72 byte policy, per-account backoff after 5 wrong current passwords, every older token revoked and a fresh pair returned
    - [ ] **App** Change password screen (monorepo `feature/change-password-screen`, after the backend PR merges and `pnpm api:sync`): current / new / confirm, show-hide, an inline error per code, success toast, stay signed in
  - [ ] KYC: ID and face (Dojah; section 14 below, slices K0–K8, [design](../plans/2026-10-27-caregiver-kyc-design.md))
  - [ ] Learn
  - [ ] Refer and earn
  - [ ] Complaints
  - [ ] Account and data export
- Launch prerequisite P3 (caregiver app reports location) is met in code by C4; it still needs device verification.

## 9. Phase A: Admin Console v1 — 🟡 in progress (A0, A1 merged; A2 backend merged)
Plan: [`docs/plans/2026-10-06-admin-console.md`](../plans/2026-10-06-admin-console.md). PRD: [`docs/prd/PRD-admin-console.md`](../prd/PRD-admin-console.md).
- [x] **A0** Admin identity: separate `admin_users`, TOTP MFA, roles and permissions, `require_permission` on every admin route, invites, bootstrap CLI, rate limits and lockout. merged 2026-10-06, #21, migration `0003_admin_identity`, [SOP](../sop/2026-10-06-admin-auth.md), [FE guide](../fe-integration-guide-admin.md). Opus review findings fixed 2026-10-06 (trusted proxies, password throttle vs MFA lock, single-use `mfa_token`, logout/refresh race); see the SOP addendum.
  - [x] 1. Tables: `admin_users`, `admin_roles`, `admin_role_permissions`, `admin_user_roles`, `admin_refresh_tokens`, `admin_rate_limits`; old `admins` dropped; audit and approval columns re-pointed at `admin_users`
  - [x] 2. Roles and 33 permissions seeded from PRD 8.2 (code catalogue + frozen copy in the migration, drift test)
  - [x] 3. Admin JWT (`aud=admin`, 15 minutes) and rotating refresh tokens with reuse detection, 30-minute idle timeout, 12-hour cap
  - [x] 4. TOTP MFA (Fernet-encrypted secret, forced enrolment, replay refusal per time step)
  - [x] 5. Login lockout (10 failures, 423 + `Retry-After`) and per-IP rate limit in Postgres
  - [x] 6. `require_permission` on every existing admin route (caregivers, booking settings, prescription settings and writes, FallGuard, refund admin, `ws/stats`); shared booking, document and prescription reads accept an admin token with the permission
  - [x] 7. Invites (single use, 48 hours), admin list, role and status changes, MFA reset, last-Super-Admin guard
  - [x] 8. `GET /admin/audit` (filter by entity, admin, action, date; paginated)
  - [x] 9. Bootstrap CLI `python -m scripts.create_super_admin`
  - [x] 10. Tests: permission matrix (about 40 routes x 7 roles), token audience both ways, MFA replay, refresh reuse, lockout, invite, last Super Admin (with a race test), CLI, migration
  - [x] 11. FE guide from live captures (`scripts/capture_admin_flow.py`, `docs/fe-captures/admin/`), `--check` in CI
  - [x] 12. Opus review (auth and permission code): 1 high, 1 medium, 4 low findings fixed with tests, 2026-10-06
  - [x] 13. Final read of the review-fix diff before merge (merged as #21)
- [x] **A1** Console scaffold (`apps/admin`, Next.js 16): login and MFA, permission-gated shell, caregiver queue and detail with all decisions, admin users — merged 2026-10-06 (innocent98/oaklycare-caregiver-mobile#6, 8267a0b)
  - [x] BFF with httpOnly refresh cookie, single-flight refresh (browser + per-token in the BFF, 2 s late-caller grace)
  - [x] Security review fixes: proxy segment validation + allowlist (`admin/`, `caregiver/documents/`), 1 MB body cap, CSP with per-request nonce, HSTS in production, open-redirect guard; Opus re-review clean
  - [x] Verified: 121 admin tests, Playwright e2e 8/8 against the local docker stack, production build checked in Chromium (no CSP violations)
  - [ ] Audit log viewer page (API exists; moved to A5)
- [ ] **A2** Bookings ops: list and detail with timeline, unmatched queue, assign, reassign, cancel, status correction. **Backend merged 2026-10-06 (#26)**, migration `0006_admin_bookings_ops`, [SOP](../sop/2026-10-06-admin-bookings-ops.md), [FE guide](../fe-integration-guide-admin.md) section 12. Console screens not built (item 10).
  - [x] 1. `GET /admin/bookings`: filters (status, payment, dispatch state, channel, city, service, caregiver, date ranges, address check, no-show), search (code, names, phone), sort, pagination, masking by permission
  - [x] 2. `GET /admin/bookings/{id}`: price, payment, dispatch waves and offers, outbox events, timeline, `available_actions`; address behind `bookings.address`; condition decrypted only with `clinical.read` and every reveal audited
  - [x] 3. Unmatched queue: `address_check` (WhatsApp hold), `unmatched`, `sla_breached` (`UNMATCHED_SLA_MINUTES`)
  - [x] 4. Re-dispatch (wider radius, re-offer), candidates, assign (offer, or Super Admin force), reassign
  - [x] 5. Cancel with reason code and refund choice (flags `refund_required`, moves no money), confirm address (starts dispatch), no-show flag, Super Admin status correction
  - [x] 6. Every action: required reason, permission, booking row lock, audit row in the same transaction
  - [x] 7. Tests: route x role matrix, each action's effects and audit, clinical masking, two race tests (admin assign vs caregiver accept, two simultaneous cancels)
  - [x] 8. FE guide section 12 from live captures 079 to 118 (`capture_admin_flow.py --section bookings`), `--check` clean
  - [x] 9. Opus review of the lock, permission and clinical paths: clean, 2 findings fixed with tests
  - [ ] 10. **A2 console screens:** list, detail with timeline, unmatched queue, action dialogs (backend done)
- [ ] **A3** Money. Slice 1 (caregiver earnings, API only) done 2026-10-07, [SOP](../sop/2026-10-07-caregiver-earnings.md), migration `0011_caregiver_earnings`. Slice 2 (caregiver payouts, API only) merged 2026-10-12 (#14), [SOP](../sop/2026-10-12-caregiver-payouts.md), migration `0012_caregiver_payouts`. Slice 3 (refunds v2, API only) merged 2026-10-27 (#19, `f4b2f80`), [SOP](../sop/2026-10-21-refunds-v2.md), migration `0014_refunds_v2`
  - [x] Slice 1: earnings credited on completion (80% of the service fee, snapshotted on the booking, held 24 hours, admin-editable in `booking_policies`)
  - [x] Slice 1: caregiver ledger rows (`caregiver_transactions`: pending clearance, held, voided, released), unique per booking and type
  - [x] Slice 1: `GET /caregiver/wallet` adds `available_balance`, `pending_balance`, `held_balance`
  - [x] Slice 1: ARQ `earnings_release_job` every five minutes (SKIP LOCKED, idempotent)
  - [x] Slice 1: admin `GET /admin/earnings`, hold, release hold, void (audited, reason required); the A2 no-show flag holds that booking's earning
  - [x] 80% caregiver share of qualifying late-cancel fees (`late_cancel_compensation`, same hold)
  - [x] Slice 1: FE guides (caregiver section 10, admin section 12.10) from live captures
  - [x] Slice 2: self-withdrawal removed: `POST /caregiver/wallet/withdraw` answers `410` with a message (the app is dropping the button)
  - [x] Slice 2: bank details: `GET /caregiver/banks` (Paystack list, cached a day), `POST /caregiver/bank-account/resolve` (rate limited), `PUT /caregiver/bank-account` stores the resolved name and a Paystack transfer recipient; a changed account blocks payouts for 24 hours and writes `caregiver_bank_events`
  - [x] Bank account holder must match the profile name (DP2-05, 2026-11-08, `fix/gemini-model-bank-name`, [SOP](../sop/2026-11-08-gemini-model-bank-name.md)): tolerant first-and-last-word rule, `422` `bank_account_name_mismatch` on resolve and save, 24 h pause unchanged; guide section 10.3 (the `422` body is test-asserted, not live-captured)
  - [x] Slice 2: payout batch: daily ARQ job acts on a payout day per `payout_cadence`, reserves each eligible caregiver's whole available balance (>= `payout_min_naira`) as a `payout` debit under the wallet lock; erased, suspended, cooling-down and unverified caregivers excluded; one live payout per caregiver (partial unique index); one batch per payout date
  - [x] Slice 2: admin `/admin/payouts`: list batches and payouts (`payments.read`); approve a batch, cancel a batch or payout (`payouts.execute`, Finance and Super Admin since 2026-10-19), retry a failed or reversed one (`ledger.adjust`, reason required, audited); approval re-checks each caregiver
  - [x] Slice 2: ARQ send job posts one Paystack `POST /transfer` per approved payout with a per-attempt reference; `transfer.success` / `transfer.failed` / `transfer.reversed` webhooks (signature verified, idempotent) and a reconcile job settle; failed and reversed payouts return the money
  - [x] Slice 2: money tests: reservation invariant, concurrent batch runs, concurrent webhooks, two send workers, approve vs cancel, retry rules, erasure, RBAC matrix, migration round trip
  - [x] Slice 2: FE guides (caregiver section 10, admin section 12.11) from live captures against a fake Paystack
  - [x] Slice 2 hardening (money review, 2026-10-12): a success after the money was returned takes it back and sets `needs_attention` (shortfall recorded, retry refused); the third review replaced the per-case patches with the freeze invariant (next items)
  - [x] Slice 2 invariant (third money review, 2026-10-12): once a caregiver's payouts are disputed, automatic code only lowers what they can be paid; money returns only through an admin action. `caregiver_wallets.payouts_frozen_at` / `payouts_frozen_reason` (migration `0012`, edited in place) freeze the caregiver on any contradiction (success after failed/reversed/cancelled, success on a non-current attempt, amount mismatch, "no record", reversal after success); `needs_attention` is no longer in the one-live-payout index
  - [x] Slice 2 invariant: batch and send job skip a frozen caregiver; retry refused; every event on a frozen caregiver's payouts records the outcome and credits nothing; take-back cancels an unsent newer payout (its reservation pays) and debits at most the balance, the rest is `shortfall_kobo`; the newer payout is re-queried after the wallet lock (batch race)
  - [x] Slice 2 invariant: `resolve` as `failed` nets the reservation against the shortfall (`returned_kobo`, `netted_kobo`); `POST /admin/payouts/caregivers/{id}/unfreeze` (`ledger.adjust`, audited, `write_off_shortfall`, refused while a payout needs attention or processes); RBAC matrix updated; erasure takes payout locks before the wallet and is refused while frozen
  - [x] Slice 2 invariant: invariant helper in every dispute test and a seeded random sequence test (100 sequences of up to 14 steps; paid less recorded shortfall plus available plus reserved never exceeds earned, what can be paid never rises, a frozen balance is never credited)
  - [x] Slice 2 hardening: `payout_attempts` table; events matched by attempt reference; retry asks Paystack about the current attempt first and keeps failure history on the attempt rows
  - [x] Slice 2 hardening: reconcile "no record at Paystack after 30 minutes" keeps the money reserved and sets `needs_attention` (no longer returns it)
  - [x] Slice 2 hardening: the send job re-checks the caregiver (approved or active, account open, not erased) and cancels as the system, returning the money
  - [x] Slice 2 hardening: `POST /admin/payouts/{id}/resolve` (paid or failed, Paystack asked first, `force` only for non-final answers) and `POST /admin/payouts/batches/{id}/cancel`, both `ledger.adjust` and audited; RBAC matrix updated
  - [x] Slice 2 hardening: a first bank account saved while the wallet holds money starts the 24 hour cool-down; worker cron comment fixed (06:00:10 UTC)
  - [x] Slice 2 hardening: admin and caregiver FE guides re-captured live (admin captures 183 to 270)
  - [x] Slice 2 fourth money review (2026-10-12): `resolve` locks all attempts under the lock and refuses (`409`) when a late webhook paid another attempt (or changed the verified one) while Paystack was being asked; `retry` reads eligibility and the freeze after the wallet lock; an amount mismatch flags the payout `needs_attention` whatever its status; a failure or reversal after an admin-forced `paid` (`payout_attempts.forced`) needs attention, freezes and credits nothing; unfreeze debits the shortfall from earnings that built up while frozen and refuses a leftover unless written off; resolve is money-safe for a payout flagged after its money returned
  - [x] Slice 2 fourth review: property test reads paid from the fake Paystack and asserts the overpayment is on record (`paid + available + reserved <= earned + shortfall + written off`), with unfreeze both ways; admin FE guide re-captured live (258 and 259 changed, numbering unchanged)
  - [x] Slice 2 invariant: admin FE guide re-captured live (payouts captures 183 to 301: freeze fields, resolve netting, unfreeze, the sent-newer-payout case); caregiver wallet response unchanged, so its captures are as they were (prose note only)
  - [ ] Slice 2: **run one real payout against a live Paystack test account** (transfer, webhook, balance, bank list, name lookup) before any real money
  - [ ] Slice 2: **disable OTP for API transfers in the Paystack dashboard** (a transfer in the `otp` state stays `processing` until an admin resolves it with `POST /admin/payouts/{id}/resolve`)
  - [x] Slice 2: console screens for batches and payouts and the caregiver app's bank-account screen. Merged 2026-10-19, Theoakshealthcare/oaklycare-caregiver-mobile #1–#3
  - [x] Finance can approve and cancel payouts (2026-10-19, owner decision): approve batch, cancel batch, cancel payout on `payouts.execute` (already in Finance's role since `0003`, so no migration); retry, resolve, unfreeze stay `ledger.adjust`. Admin FE guide re-captured live (payouts captures 183 to 302). [SOP](../sop/2026-10-19-finance-approves-payouts.md)
  - [ ] Console: gate Approve/Cancel on `payouts.execute` and Retry/Resolve/Unfreeze on `ledger.adjust` (follows this backend change)
  - [x] Slice 3 (refunds v2, built 2026-10-21, merged 2026-10-27 as #19, `f4b2f80`): refunds queue, replacing the `refund_required` flag as the work list. Tasks (plan `docs/plans/2026-10-21-refunds-v2-plan.md`):
    - [x] T1: migration `0014_refunds_v2` (`refunds`, `refund_attempts`, `partially_refunded`, `owed_kobo`, `refund_take_back`, `refunds.approve_above_limit`), models, one open refund per booking
    - [x] T2: Paystack edge: create / fetch / list / retry-with-customer-details, fake refund endpoints, Paystack fee recorded at settlement
    - [x] T3: a refund is queued from every cancel path (admin, WhatsApp booker, drop-out decisions, late payment) with the policy's suggested amount
    - [x] T4: approve / reject: cumulative Finance limit, Super Admin above it and for the wallet, requester is not the approver, one destination
    - [x] T5: send job (never resends on silence), `refund.*` webhooks, reconcile every 15 minutes, contradictions go to `needs_review`
    - [x] T6: caregiver take-back follows what she received (reduce unreleased / debit wallet / owed), owed recovered at release and at payout reservation, payout retry refused while owed
    - [x] T7: retry, bank details (number never stored, separation of duties), switch to wallet, close, resolve
    - [x] T8: admin API `/admin/refunds` with `available_actions`; legacy refund routes retired (`410`) and the legacy flow and tests removed
    - [x] T9: 100 random event sequences and four forced races; two mutations caught
    - [x] T10: SOP, this checklist, admin FE guide 12.12 from live captures 303 to 415 (fake Paystack), local CI; found and fixed the admin booking `partially_refunded` 500
    - [x] Final Opus review and two re-review waves (wave 3: no new Critical or Important)
  - [x] Gap closed (RF-D8): on the app channel a caregiver cancel of a paid booking now queues a full refund (it used to return early with no flag)
  - [ ] Payments list, daily reconciliation and the webhook-exceptions queue (AD-FR-28–31)
  - [ ] Slice 3: **run one real refund against a live Paystack test account** (create by transaction reference, `refund.*` webhooks, the numeric bank id on bank details, list/fetch) before any real money
  - [ ] Slice 3: console screens for the refunds queue (the contract is the FE guide section 12.12)
  - [ ] Bank list and account-name resolve endpoints
- [ ] **A4** Pricing and policy console screens: versioned price books, service areas, form options, policies. The APIs exist (`/booking-settings` #31, `/admin/booking-policy` #30); no screens
- [ ] **A5** People (masked), break-glass clinical access, audit viewer page (API exists), CSV exports
- [ ] **FE integration guide for admin** (`docs/fe-integration-guide-admin.md`), generated from live captures. A0 part done (sign-in, admin management, audit, permissions); extend it with each later package

## 10. Phase W: WhatsApp patient channel (same backend) — 🟡 in progress (W1–W3b merged; W4, W5 planned)
Plan: [`docs/plans/2026-10-06-whatsapp-channel.md`](../plans/2026-10-06-whatsapp-channel.md). Built and tested locally against a fake Meta; real phone tests later need a Meta developer test number (not business verification).
- [x] **W1** Foundations: phone-first users, contacts, conversations, message metadata, consents, care recipients, support conversations; signed webhook and queue; Cloud API client; state machine with consent, STOP/START, menu, emergency screen, handover; fake Meta. 2026-10-06, #22, migration `0004_whatsapp_foundations`, [SOP](../sop/2026-10-06-whatsapp-foundations.md). Verified locally and by `scripts/whatsapp_local_e2e.py` on the Docker stack; not run against real Meta. Opus security review fixes applied 2026-10-06 (no message body in Redis, keyed contact refs, wider emergency lexicon and captions, 503 message-loss, chunked body cap, hostile payloads, blocked-contact emergencies, phone-only Paystack email): see the SOP addendum.
  - [x] Phone-first users (`users.email` nullable, E.164 helper); app registration still requires an email
  - [x] Seven tables; `consents` append-only (trigger + ORM guard); `whatsapp_messages` has no body column
  - [x] Webhook: handshake, HMAC over the raw body (empty secret refused), dedupe on Meta message id, ARQ job, status callbacks
  - [x] `MetaCloudClient`: timeout, retry on 429/5xx and connect errors, metadata recorded
  - [x] Pure conversation engine: first contact, button consent, STOP / STOP DATA / START, menu, two-miss handover, emergency screen (English + Pidgin), clinical-advice guard
  - [x] Fake Meta (`app/tests/fake_meta.py`) and the Docker end-to-end script
  - [ ] **Owner:** real-Meta check with a developer test number and a tunnel ([steps in the SOP](../sop/2026-10-06-whatsapp-foundations.md#local-testing-with-a-meta-developer-test-number--tunnel)). Partly done 2026-10-19: handshake, signed POST, dedupe, queue, engine and the consent reply send all ran live; **delivery of the reply is blocked** (Meta error 131031 "Business Account locked") until Meta business verification completes (started 2026-10-27). Left open until a message is delivered and the script in the SOP passes
  - [ ] Deferred to W2: consent Flow (checkboxes) replaces the buttons; one-time-code linking of an existing app account; idle expiry (WA-FR-12)
- [x] **W2** Booking in chat: booking Flow and encrypted data endpoint, location, locked quote, Paystack link, templates. 2026-10-06, #24, migration `0005_whatsapp_booking`, [SOP](../sop/2026-10-06-whatsapp-booking.md). Verified locally and by `scripts/whatsapp_local_e2e.py` on the Docker stack against a fake Meta and a fake Paystack; not run against real Meta.
  - [x] Booking Flow JSON (`app/channels/whatsapp/flows/booking.json`, version 6.3) with a structure test; six screens (who, new recipient, service with per-hour price, date and slots, duration/condition/instructions, address and city)
  - [x] Flow data endpoint `POST /api/v1/whatsapp/flows/data`: signature (432), RSA-OAEP + AES-128-GCM with flipped-IV reply (421 on tamper), ping, INIT, data_exchange, BACK; the condition is encrypted straight into the draft and never returned
  - [x] Location request after the Flow; no pin = placeholder coordinates, `needs_address_check`, paid but not dispatched
  - [x] No pin: geocode the typed address (`app/services/geocoding.py`, optional `GOOGLE_MAPS_API_KEY`), accept street-level results inside the city box, run off every lock after the commit; `location_source` pin / geocoded / placeholder on the quote payload. [SOP](../sop/2026-10-06-default-multipliers-and-geocoding.md)
  - [x] Default multiplier 1.0 for every service in both channels (`pricing.service_multiplier`)
  - [x] Service-area check (Lagos, Abuja, from a setting) with a waitlist offer for anywhere else
  - [x] Quote: `price_service` (same `compute_price`, strict about the multiplier), `quotes` row locked 30 minutes, itemised in naira with the cancellation line; price change after the lock does not change the booking
  - [x] Confirm creates one booking (conversation, quote and unique `quotes.booking_id` locks; two-worker test), Paystack link with `paystack_email_for`, "Pay now" CTA
  - [x] Payment journey: reminder at 20 minutes, cancellation at 30 (existing expiry job), `payment_received`; Paystack verify when the person returns first; `booking_events` outbox
  - [x] Template registry in code (5 W2 templates, utility; `payment_refund_pending` added by the security review) and the 24-hour window rule enforced in `send_and_record`
  - [x] Conversation states `booking_flow -> awaiting_location -> quoted -> awaiting_payment -> idle`; 30-minute idle expiry
  - [x] Condition encrypted on the booking (`condition_encrypted`), never in a message, table, log or Redis (asserted)
  - [ ] **Owner:** upload the Flow to Meta's builder, set the endpoint, upload the public key, submit the 4 templates, set `WHATSAPP_BOOKING_FLOW_ID` (steps in the SOP)
  - [ ] Deferred: operator action to clear `needs_address_check` and start dispatch (API in A2, #26; console screen not built); supply-aware time slots; web-companion payment return page (W4); `message_templates` table with Meta approval status
- [x] **W3** Notifications (channel-agnostic) and my bookings/cancel. 2026-10-06, #27, migration `0007_whatsapp_notifications` (on top of A2's `0006_admin_bookings_ops`), [SOP](../sop/2026-10-06-whatsapp-notifications.md). Verified locally and by `scripts/whatsapp_local_e2e.py`; not run against real Meta.
  - [x] `NotificationService` (`app/services/notification_service.py`): domain change -> outbox rows in the same transaction; WhatsApp for the booker, Expo push for the caregiver; nothing sent inline
  - [x] Events from the existing transitions: caregiver assigned, visit code issued, on my way, started, completed, cancelled by the caregiver (refund flagged, booker told), admin cancel and refund started/done (hooks for A2)
  - [x] Visit code to the booker (Fernet field, never logged or stored in the outbox; shown again in My bookings to the booker only); no health data in any message (asserted)
  - [x] My bookings: 5 most recent for the contact, their recipients and their app bookings; detail with status-driven actions; stateless buttons, ownership re-checked on every tap
  - [x] Cancel in chat: policy shown before confirming; full refund before assignment or >12 h out; a fee of the service fee inside 12 h (now two tiers from the admin policy, see the drop-out item below); in progress hands to a human; refund queued with `refund_amount_kobo`; unpaid reuses W2's verify-before-cancel; race with the caregiver tested (mutation-checked)
  - [x] Seven templates added to the registry (essential flags decide who still hears after STOP); migration `0007`
  - [ ] **Owner:** submit the 12 templates (list in the [W3 SOP](../sop/2026-10-06-whatsapp-notifications.md#owner-steps-nothing-here-has-been-done)); decide the cancellation fee; check `visit_code` category with Meta
  - [ ] Deferred: visit reminders 24 h/1 h, `matching_delayed`, `no_caregiver_found` (WA-FR-29/31/32/33); ~~re-dispatch after a caregiver drops out~~ (done, below); rating buttons, photo header, tracking and View-booking links (W4); the A2 admin cancel/refund hooks are wired (#26)
- [x] **W3b** Caregiver drop-out re-dispatch, two-tier cancellation fee, admin-editable booking policy. 2026-10-07, #30, migration `0010_dropout_fee_tiers`, [SOP](../sop/2026-10-07-dropout-redispatch-and-fee-tiers.md). Verified locally and by `scripts/whatsapp_local_e2e.py`; not run against real Meta.
  - [x] Drop-out of a paid WhatsApp booking: reopened and re-dispatched (never back to the caregiver who dropped), booker told with no action needed; app bookings unchanged
  - [x] No replacement by the decision lead, a drop-out inside the re-dispatch lead, or after "on my way": the booker gets Keep waiting / Pick another time / Full refund (stateless `bk:*` buttons, ownership and state re-checked under the lock); Keep waiting hands over to a person at the start time; Pick another time opens a ticket; Full refund is the whole amount, no fee
  - [x] Worker `dropout_tick_job` for the time-driven steps; drop-outs recorded per caregiver (`caregiver_dropouts`)
  - [x] Two-tier family fee (free, 20%, 50% of the service fee), tier stored on the booking, `late_cancel_compensable` decided under the lock from a qualifying on-my-way (movement check unit-tested)
  - [x] `booking_policies` row + `GET`/`PATCH /admin/booking-policy` (reason, audit old to new, `settings.write`); cancellation tiers snapshotted on quote and booking; `WHATSAPP_CANCEL_*` env settings removed
  - [x] Two templates (`dropout_replacing`, `dropout_choice`) added to the registry and the SOP owner list
  - [ ] **Owner:** submit templates 13 and 14; tell the caregiver app team a dropped WhatsApp booking now comes back as `pending` from `cancel`
  - [x] Caregiver cancel window (owner decision; merged 2026-10-07, #32), [SOP](../sop/2026-10-07-caregiver-cancel-window.md): `POST /booking/caregiver/action/{id}` `cancel` on a WhatsApp booking is refused with `409` unless it is `accepted` and more than `dropout_redispatch_min_lead_minutes` before the start; inside that, en route or in progress the caregiver contacts support (admins reassign or cancel through the A2 routes); app bookings unchanged; `channel` now returned on the caregiver booking responses
  - [x] Caregiver paid from `late_cancel_compensable` and `caregiver_late_fee_share_percent` (A3 slice 1, 2026-10-07)
  - [ ] Deferred: admin console views of drop-outs and a policy page; rescheduling ("Pick another time" is a person for now)
- [ ] **W4** Web companion: API and `apps/companion` (magic links, step-up auth, tracking and booking pages, Paystack return page; not started)
- [ ] **W5** FallGuard Flow, vitals reminders, care circle, Pidgin (not started)

## 11. Tech debt — 🟢 done, merged 2026-10-06 (#23, [SOP](../sop/2026-10-06-tech-debt.md))
- [x] passlib → pwdlib, python-jose → PyJWT (app tokens), google-generativeai → google-genai
- [x] Python 3.11 → 3.13 (Docker, CI via `.python-version`, ruff target)
- [x] Typed response models for verification-status, form-options, the booking action response and the admin caregiver list/detail (no shape change; golden shape test)
- [x] `TRUSTED_PROXIES=` (as in `.env.example`) crashed Settings; list settings now accept empty, comma-separated or JSON

## 12. Account deletion (erasure as anonymisation) — 🟢 done, merged 2026-10-07 (#29, [SOP](../sop/2026-10-07-account-deletion.md))
- [x] ⚠️ `DELETE /auth/profile` returned 500 for any user with history (bookings, wallet, consents, tickets, WhatsApp contact, vitals). Reproduced with 16 failing tests first
- [x] Erasure request handled as anonymisation in one transaction: PII wiped on User and Caregiver/Patient, account closed, push tokens deleted, payout details removed or masked
- [x] Bookings, wallet and transactions, consents, support tickets, vitals and prescriptions kept; erasure recorded as `account_erasure` consent withdrawals
- [x] 409 with an actionable `detail` for active bookings, a positive wallet balance or a pending withdrawal (caregiver), and paid active bookings or a wallet balance (patient)
- [x] WhatsApp contact unlinked and anonymised through the STOP DATA code (`app/channels/whatsapp/withdrawal.py`, now shared with the processor)
- [x] Profile image deleted from Cloudinary after commit, never failing the request
- [x] Response model `DetailResponse`; caregiver FE guide section 3 re-captured live
- [x] Privacy review fixes (8): unpaid bookings cancelled, erased caregivers never matchable, vitals access revoked, pending money blocks, purge queue, retained-data wipes, locked caregiver check, unlinked WhatsApp contacts. Migration `0009_account_erasure`, on `main`

## 13. Pricing settings hardening — 🟢 done, merged 2026-10-07 (#31, [SOP](../sop/2026-10-07-pricing-settings-audit.md))
- [x] ⚠️ `PUT /booking-settings/{id}` edited the row in place, silently re-pricing quotes that point at it. Every write now inserts a new version; old rows are never changed
- [x] ⚠️ `POST`/`PUT`/`DELETE` wrote no audit row and took no reason. `reason` required; `booking_settings.create` / `booking_settings.update` audit rows with before and after
- [x] ⚠️ Unchecked values (negative fee, percent over 100). Strict typed model with bounds, known service keys, unknown fields refused
- [x] `DELETE` always refused (`409`); stale `PUT` refused (`409`); concurrent writers serialised
- [x] Both `GET`s need an admin with `bookings.read` (no client calls them)
- [x] Admin FE guide section 13 captured live (132 to 149)

## 14. Caregiver KYC (identity verification; provider is **Dojah** as of 2026-10-30, was Prembly) — 🟡 K1–K7b built and merged (backend #35 adapter, #36 hosted widget page; monorepo #13 admin console, #14 app screens, #15 widget launcher); **K8 (live pass from the apps on a real phone) open**; the app step is off by default behind `EXPO_PUBLIC_KYC_MODE`; nothing has run from the apps against real Dojah
Design and slice plan: [docs/plans/2026-10-27-caregiver-kyc-design.md](../plans/2026-10-27-caregiver-kyc-design.md). **Provider change 2026-10-30:** the owner dropped Prembly (unresponsive) and chose Dojah; the design stands and the delta is [docs/plans/2026-10-30-caregiver-kyc-dojah-delta.md](../plans/2026-10-30-caregiver-kyc-dojah-delta.md). Owner decisions 2026-10-27: (provider was Prembly); mandatory before approval with the admin override kept; failures to the review queue, never auto-reject; store only the provider reference and result (no images); the provider's signed webhook is the source of truth. Order and parallelism are in design section 14. K1, K2, K3, K4 and K5 are ticked.
- [x] **K0** ~~Spike and provider setup~~ **closed 2026-10-30: Prembly dropped** (unresponsive); replaced by KD1 below, the K7b spike and the K8 live pass. (Original text: owner gets a Prembly account, a dashboard widget, sandbox keys and a funded wallet; spike the RN SDK on Expo 57 in a dev build; capture a real webhook and session body; settle the open questions Q1–Q10 and decide widget vs own-camera fallback)
- [x] ⚠️ **KD1** Dojah backend adapter (2026-10-30, branch `feat/kyc-dojah-adapter`, no migration (0015 edited in place, greenfield), [SOP](../sop/2026-10-30-kyc-dojah-adapter.md); Opus review done on webhook auth, pull authority, reference binding and PII; built against a fake from the Timp/Weysure shapes, **nothing verified against real Dojah**): `app/services/dojah.py` (client, whitelisted parse) replaces `prembly.py`; `x-dojah-signature` hex HMAC over the raw body, derived ledger dedupe key (no idempotency header exists), server-minted `OKL-<uuid4 hex>` reference stored on the attempt before the widget opens and bound by exact match, `Completed` is not a pass (government + selfie + `DOJAH_FACE_MATCH_THRESHOLD`), liveness is a boolean, reconcile pulls every quiet attempt by its own reference (undelivered-list discovery removed), `POST .../sessions` returns `{app_id, public_key, widget_id, reference_id, ...}`, `DOJAH_*` config and boot guard, fake Dojah, tests, both FE guides re-captured
  - [ ] Owner: Dojah sandbox account, App ID / public key / secret key / widget id and the webhook Secret (K8)
- [x] ⚠️ **KD2** Hosted Dojah widget page (2026-10-30, merged as #36 (branch `feat/kyc-widget-page`), no migration, [SOP](../sop/2026-10-30-kyc-widget-page.md); Opus review done on the token, output encoding, CSP and return link; **the page was never run against Dojah's real widget**, the CSP allows all of `*.dojah.io` for that reason): the app opens a page we host in the in-app browser instead of Dojah's native SDK (owner decision 2026-10-30). `GET /api/v1/kyc/widget/{token}` (no auth header, hidden from OpenAPI) renders only the public values and the `OKL-` reference; the token is a 30-minute HMAC link keyed by a key derived from `SECRET_KEY` (no table); `POST .../sessions` gains `widget_url`; `KYC_WIDGET_PUBLIC_BASE_URL` (required, https, in production) and `KYC_RETURN_URL` (scheme allow-list); CSP with a per-response nonce, `Permissions-Policy` for the camera, no-store, and the access log redacts the token
- [x] **K1** Foundation (2026-10-27, branch `feat/kyc-foundation`, [SOP](../sop/2026-10-27-kyc-foundation.md); built against the public docs, nothing verified against real Prembly) (migration `0015_caregiver_kyc`): `identity_verifications`, `kyc_webhook_events`, `identity_verification_events`; CHECK on `identity_verification_status` (adds `needs_review`); drop the Onfido columns and the client-JSON columns; `consents` type `identity_verification`; `app/services/prembly.py`; `FakePrembly`; delete `onfido.py` and `ONFIDO_*`; erasure update
- [x] **K2** Caregiver API (2026-10-28, branch `feat/kyc-caregiver-api`, [SOP](../sop/2026-10-28-kyc-caregiver-api.md); no Prembly call exists yet, FE guide captured against the test harness with seeded attempt rows): `GET /identity-verification`, `POST .../sessions` (consent recorded, attempt cap, one active attempt), `client-event` (non-authoritative), `defer`; `POST .../result` answers 410; FE guide section
- [x] ⚠️ **K3** Webhook ingest and confirm (2026-10-28, branch `feat/kyc-webhook` stacked on K2, [SOP](../sop/2026-10-28-kyc-webhook.md); Opus review done; built against documented shapes, nothing verified against real Prembly): `POST /api/v1/kyc/prembly/webhook`, HMAC over the raw body, capped body, `token` dedupe, ARQ job `kyc_process_event` that PULLS the session and records scores/reason codes (no status changes: K4), compensation on enqueue failure, caregiver-then-attempt lock order, production boot refusal for empty Prembly/fingerprint keys
- [x] ⚠️ **K4** Decision engine (2026-10-28, branch `feat/kyc-decision-engine`, no migration, [SOP](../sop/2026-10-28-kyc-decision-engine.md); Opus review done; built against documented shapes and a fake, **nothing verified against real Prembly**): outcome mapping in the same locked section as K3's pull (pass -> `verified`, clean failure -> try again, last failure and every ambiguity -> `needs_review`, never `failed`), name and DOB match, duplicate NIN/BVN fingerprint under an advisory lock, attempts and expiry, `kyc_reconcile_job` cron (every 10 minutes), provider-availability flag and wallet-empty alert, push + e-mail to the caregiver, `identity_verification_events` writes, a provider event never overwrites a human decision; forced-race, advisory-lock and property tests; FE guide from the capture harness over the fake
- [x] ⚠️ **K5** Admin API (2026-10-29, branch `feat/kyc-admin-api`, no migration, [SOP](../sop/2026-10-28-kyc-admin-api.md); Opus quick pass on reset and permissions; the attempts are decided by the real engine over a fake provider, **nothing verified against real Prembly**): `identity` block on `GET /admin/caregivers/{id}` (attempts, scores, yes/no matches, reason codes, `review_reason`, `duplicate_of_caregiver_id`, never an ID number or image), `?identity=needs_review|stuck|failed` queue filter plus `needs_review_count`/`stuck_count`, `identity-decision` closes the review attempt and any open one and writes the event rows, `identity-reset` (`caregivers.approve`; fresh set of attempts via the `admin_reset` marker that `attempts_used` skips), audit rows, admin FE guide section 12.14 from live captures 600-604, permission tests (Finance denied)
- [x] **K6** (merged, monorepo #13, 2026-10-30; Vitest/RTL only, **no live browser pass**; monorepo SOP `2026-10-30-admin-kyc-console.md`) Admin console (monorepo): queue filter and badge, identity card with the provider summary, reset action
- [x] **K7a** (merged, monorepo #14, 2026-10-30; Jest only with a mocked service, **not device-verified**; monorepo SOP `2026-10-30-caregiver-kyc-screens.md`) Caregiver app screens and states (monorepo): identity route after Step 2, intro and consent, checking, verified, try again, under review, unavailable, expired, error; `setupRouteFor` and gate tests
- [x] **K7b** (merged, monorepo #15, 2026-10-30; Jest only, **not device-verified**; monorepo SOP `2026-10-30-caregiver-kyc-launch.md`) Caregiver app widget integration (monorepo): open `widget_url` (KD2) with `expo-web-browser`'s auth session (owner decision 2026-10-30: no native Dojah SDK), camera permissions, client events, return deep link
- [ ] **K8** Live sandbox pass on a device, one live-key check by the owner, FE guide rows marked verified live, SOP, reconcile this section; settle every UNCONFIRMED item D1-D14 in `kyc_seam.py` and the KD1 SOP
- [ ] Owner: a Data Processing Agreement and processing location from Dojah; counsel check of the NDPA lawful basis and the consent wording; retention after erasure (proposed 12 months of status + timestamp + reference); keep or drop the NIN/BVN fingerprint
- [ ] Owner: a person and channel for the "Dojah wallet low or empty" alert (an empty wallet fails every verification at once)
- [x] **Admin e-mails for caregiver onboarding** (2026-11-24, branch `feat/admin-notify-emails`, no migration, [SOP](../sop/2026-11-24-admin-notify-emails.md)): active admins holding `caregivers.approve` (plus optional `ADMIN_NOTIFY_EMAIL`) are mailed when a profile is submitted/resubmitted, an identity check ends as `needs_review`, or a document is added while `under_review`/`changes_requested` (one per caregiver per 30 minutes); best effort, after the commit, name and console link only. Real Resend delivery not yet seen on staging.

## 15. AI voice notes (caregiver note transcription) — 🟡 built, not merged; real Gemini unverified
- [x] Plan, API contract, data model and test plan (2026-11-07, merged #47)
- [x] B1-B3 in one pass (2026-11-08, branch `feature/ai-note-transcription`, migration `0025`): models, provider interface with `FakeGemini`, access, caregiver routes with consent and raw-body audio, worker job with claim, retries and concurrency cap, booker and `clinical.read` reads, sweeper, erasure, audit, rotation columns
- [x] FE guide from live captures, checked in CI (`docs/fe-integration-guide-caregiver-ai-notes.md`)
- [ ] B4: live smoke with the owner's Gemini key (m4a accepted? latency, tokens, Pidgin quality), then switch `VOICE_NOTES_ENABLED` on
- [ ] Counsel review of the consent copy and the NDPA position; a data processing agreement; decide retention (proposed 365 days)
- [ ] Patient opt-out; booker sees transcript or only the summary (owner)
- [ ] Encrypt or move the plaintext typed notes (`booking_notes`)

## 16. Staging deploy kit — 🟡 prepared, NOT run on a server (waiting for the owner's VPS). Partly superseded 2026-11-21 by section 18: one compose file, encrypted env files, shared VPS
Runbook [`docs/deploy/staging.md`](../deploy/staging.md), [SOP](../sop/2026-11-08-staging-deploy-kit.md). Items are ticked only where the thing was actually checked; "prepared" means written and checked offline, never run on a server.
- [x] Runbook for a fresh Ubuntu VPS: owner's list, sizing, DNS, server prep, Docker, code and secrets, nginx + Let's Encrypt, first deploy, backups, first-run steps, smoke, mobile rebuild, rollback, voice-notes switch-on, operate, verified-vs-not (prepared, not run on a server)
- [x] `docker-compose.staging.yml` (since 2026-11-21 the one `docker-compose.prod.yml` for both environments): db, redis, api, worker, no host db/redis ports, restart policies, healthchecks, log rotation, volumes (`config` parses; `db` and `redis` services run live on a throwaway project; api/worker services not run)
- [x] nginx server blocks (`deploy/nginx/`): HTTP bootstrap + TLS block (`nginx -t` on 1.24 and stable; not run with real certificates)
- [x] `deploy/staging.env.example` (now `deploy/env.example`): all 140 backend settings, grouped, placeholders only, kept in step by `app/tests/test_staging_env_example.py`
- [x] Deploy, rollback, backup and restore-test scripts (now `scripts/remote_deploy.sh`, `backup_cron.sh`, `restore_test.sh`; `deploy/deploy.sh` and `compose.sh` are gone; shellcheck clean; backup, restore test and restore-over-live run live on a throwaway Postgres; `deploy.sh` tested with a stub, not end to end)
- [x] `scripts/staging_smoke.py` (health, webhooks, pricing, email code, login, Paystack link, push token, optional Expo receipt) and `scripts/staging_set_pricing.py` (one-time pricing row, never auto-seeded): tested against fake servers only
- [x] ~~`.github/workflows/deploy-staging.yml` (draft)~~ replaced 2026-11-21 by `cd-staging.yml` / `cd-production.yml` (section 18)
- [x] Proposed `EXPO_PUBLIC_API_URL` diff for both `eas.json` files, written in the runbook (NOT applied to the monorepo)
- [ ] Owner provides: domain, VPS (**decided: 8 GB RAM / 4 vCPU, one server for both environments**, EU region for now), email provider (Resend, replaced SMTP/Zoho 2026-11-23), Paystack test keys, Dojah sandbox values, Gemini key, Cloudinary, first price list, Super Admin email
- [ ] **First real deploy** following the runbook; then fix what it finds and update the runbook's section 16
- [ ] Restore test passes on the real schema; nightly backup cron running
- [ ] Smoke script all PASS against the real server (sign-up code arrives by email, Paystack test payment credits the wallet via the webhook)
- [ ] Apply the `eas.json` diff, rebuild both Android preview APKs, upload the Firebase Admin key to Expo with `eas credentials`, push test on a real phone
- [ ] Turn `VOICE_NOTES_ENABLED` on (after push works; real Gemini smoke)
- [ ] Switch on the deploy workflow (Environments, secrets, `STAGING_DEPLOY_ENABLED`): section 18, WP6

## 17. Phase 2: service catalogue and half-hour bookings — 🟡 both backend slices merged (#55 `fb1f16b`, #56 `a4d6b79`, 2026-11-08/09); apps and console not built (prices and surge UNKNOWN: all configurable, nothing invented)
Owner decisions 2026-11-08: a service with no price stays hidden; every service is a home visit (video deferred); durations move to half-hour steps with a shortest booking per service. [SOP slice 1](../sop/2026-11-08-service-catalogue.md).
- [x] Slice 1 (`feature/service-catalogue`, migration `0026`): `service_catalog` table seeded without prices (nurse on, other four off)
- [x] Bookable rule: enabled AND priced (multiplier in `booking_settings`; nurse priced at 1.0 when none set)
- [x] `GET /booking/services` (no prices); `422 service_unavailable` on preview and create
- [x] Admin `GET`/`PUT /admin/service-catalog` (`bookings.read` / `pricing.write`, audited, idempotent, `422 service_has_no_price`)
- [x] WhatsApp Flow offers only bookable services
- [x] Live captures (patient 200-208, admin 900-916) and both FE guides
- [x] Slice 2 (`feature/booking-minutes`, migration `0027`, [SOP](../sop/2026-11-08-booking-minutes.md)): `duration_minutes` on bookings (hours is derived), 30-minute steps, `422 invalid_duration`, one rounding rule, every `duration_hours` use walked, property tests, live captures (patient 300-319, admin 920)
- [ ] WhatsApp half-hour bookings (the channel stays whole hours)
- [ ] Apps and console: send `duration_minutes`, handle `invalid_duration`, type `duration_hours` as a number (compatibility risks are in the SOP)
- [ ] Admin console screens for the catalogue, pricing and surge (separate slice)
- [ ] Patient and caregiver apps read `/booking/services` and the minutes fields (separate slices)
- [ ] Video visits: no provider chosen (deferred)

## 18. Deployment pipeline (adopt `backend-devops-template`) — 🟡 WP1-WP5 merged 2026-11-21 (backend #58, `91b9cbf`, CI green); WP6 owner clicks and WP7 live run wait
[Plan](../plans/2026-11-21-deployment-workflow.md), [SOP](../sop/2026-11-21-deployment-adoption.md), guides in [`docs/deployment/`](../deployment/). Model: `develop` builds one image, staging tests it, `main` redeploys that exact image by digest. Staging and production are two stacks on **one** VPS. **All CD jobs are off** until the repository variables `STAGING_DEPLOY_ENABLED` / `PRODUCTION_DEPLOY_ENABLED` are `true`. The template has never run live; Oakly's first deploy is its first test.
- [x] Owner decisions DEP-1 (two branches: yes), DEP-2 (encrypted `.env.<env>.enc` in git, one shared key; none committed until the leaked keys are rotated), DEP-3 (repo now private), DEP-4 (one VPS for both, 8 GB / 4 vCPU), DEP-5 (first production release waits for sign-off and live passes). All answered 2026-11-21.
- [x] WP1 `develop` created from `main` on `oakly` at `1cf9c75` (2026-11-21). Not done: `develop` as the default branch (an owner click in WP6); the stale 2025 `oakly/staging` branch is still there (owner deletes it).
- [x] WP2 template installed by hand-merge (no `--force`): CI merged (our checks kept, template structure, `CI gate`), `cd-staging.yml`, `cd-production.yml`, `registry-cleanup.yml`, `actions/deploy-stack`, `dependabot.yml`, `docs/deployment/` tailored. `actionlint`, `shellcheck`, pinned-SHA check clean. Merged 2026-11-21 as #58 (`91b9cbf`), CI green: 4 test shards ran in 10-17 minutes wall, Semgrep and Trivy pass (Trivy first found 12 fixable CVEs: lockfile bumps and pip removed from the image).
- [x] WP3 one compose file for both environments; `scripts/remote_deploy.sh` with the pre-migration backup, `--wait` health gate and rollback of api and worker; nginx for two sites. **Verified on a scratch stack** (first deploy, redeploy, backup, restore test, rollback of a broken image). Merged 2026-11-21 as #58 (`91b9cbf`), CI green: 4 test shards ran in 10-17 minutes wall, Semgrep and Trivy pass (Trivy first found 12 fixable CVEs: lockfile bumps and pip removed from the image).
- [x] WP4 backend tests in 4 shards (`pytest-split`). **Wall time is measured by the PR's first CI run**; billed minutes do not fall. Merged 2026-11-21 as #58 (`91b9cbf`), CI green: 4 test shards ran in 10-17 minutes wall, Semgrep and Trivy pass (Trivy first found 12 fixable CVEs: lockfile bumps and pip removed from the image).
- [x] WP5 staging smoke test from `scripts/staging_smoke.py` as the `staging-e2e` job. **Verified against the scratch stack.** Merged 2026-11-21 as #58 (`91b9cbf`), CI green: 4 test shards ran in 10-17 minutes wall, Semgrep and Trivy pass (Trivy first found 12 fixable CVEs: lockfile bumps and pip removed from the image).
- [x] Staging deployed and reachable at `https://staging-api.oaklycare.com` (2026-11-22, after fixes in #61-#65; mark-verified fix in #66). Not yet: pricing row, first admin, a verified image.
- [x] Email moved from SMTP (Zoho refused the login) to Resend (2026-11-23, [SOP](../sop/2026-11-23-email-resend.md)); real delivery on staging not yet seen
- [ ] Staging API stalls (owner's phone test, 2026-11-23): 1 gunicorn worker restarting about every 80 s; raised to 3 workers, recycle limit 5000 ([SOP](../sop/2026-11-23-staging-api-workers.md)). Not proven on staging yet; the source of about 13 requests/s and the 120 s waits still to find
- [x] KYC hosted page hung on "Loading the verification widget..." (CSP blocked Dojah's eval; the loader looped): fixed 2026-11-24, [SOP](../sop/2026-11-24-kyc-widget-csp-eval.md); real-credential run on a phone still to do
- [ ] WP6 GitHub Environments, secrets (including `VPS_SSH_FINGERPRINT`), branch rules, off-switch variables (default branch already switched to `develop` by the owner, 2026-11-21) (owner clicks: [`GITHUB_ACTIONS_SETUP.md`](../deployment/GITHUB_ACTIONS_SETUP.md))
- [ ] Rotate the leaked Paystack, Zoho, Gemini, Cloudinary and Prembly keys, then create and commit `.env.staging.enc` (owner)
- [ ] WP7 first live run on the VPS; exercise auto-rollback and manual rollback once; then production only after DEP-5 sign-off
- [ ] Follow-ups: read the PR's first Semgrep and Trivy results; commit `.test_durations`; off-server backups and an alert; gitleaks in CI; feed three fixes back to the template repo (SOP follow-ups)

## 19. Clinician review, Phase 2 sign-off and FallGuard v2.0 — 🔵 in progress (FallGuard backend scoring built 2026-11-25, PR open) ([build map](../plans/2026-11-25-clinician-phase2-build-map.md))
- [ ] Settle conflicts: wallet (owner refuses), drug reminders vs the medication notice, family details spec, who is alerted
- [x] The three files the PDF ships (`fallguard_scoring.py`, `test_fallguard_scoring.py` TV1-TV17, `questionnaire_v2_0.json`) were supplied by the owner on 2026-11-25 and are vendored unmodified into backend #85; our earlier hand-made re-implementation was deleted ([SOP](../sop/2026-11-25-fallguard-v2-backend.md), "What changed when the reference arrived")
- [x] 1a care template text (version 2, clinician-approved), caregiver own-documentation space (private, audited admin read), Elderly template for nurse or caregiver, nurse 2 h grace for care-plan notes. Built 2026-11-25 (backend `feature/care-templates-docs-space`, migration `0031`; [SOP](../sop/2026-11-25-care-templates-docs-space.md); [FE guide](../fe-integration-guide-care-templates-docs-space.md)). PRs open, not merged; app screens need a simulator pass; templates still `pending` until an admin signs them off
- [x] 1b vitals flag engine and badges: server flags on every vitals response (no migration), badges in the caregiver and patient apps; 2026-11-25, `feature/vitals-flags` + monorepo `feature/vitals-flags-badges`, [SOP](../sop/2026-11-25-vitals-flags.md), [FE guide](../fe-integration-guide-vitals-flags.md). Open: seven clinician questions in the SOP; visual pass on a device pending
  - [x] Flags engine, glucose label (Random / Fasting / After meal), diabetes and kidney BP line, 112 message on critical; weight and sleep never flagged
  - [x] Hook for 1c: `stored_reading_is_out_of_range`
- [x] 1c care alerts, built 2026-11-25 (backend `feature/care-alerts`, migration `0035_care_alerts`, stacked on #84; console `feature/care-alerts-console`, stacked on monorepo #75; [SOP](../sop/2026-11-25-care-alerts.md), [FE guide](../fe-integration-guide-care-alerts.md), live-captured). Owner decision 2026-11-25: alerts go to the family contact and the admin queue. Open: five owner/clinician questions in the SOP (app-profile family members get no alerts; slot hours), real mail/push and the cron on a real worker not exercised
  - [x] Alert record (type, severity, patient/booking/reading ref, status open/acknowledged/resolved, who and when) and occurrence ledger
  - [x] Out-of-range reading hook (uses the 1b engine; critical = emergency) and missed-task sweep (task due in a completed visit, not ticked that day)
  - [x] Debounce per patient + type + severity (warning 4 h, critical 30 min, task 12 h), idempotent by source
  - [x] Family delivery: e-mail + push, only consenting (`share_with_family`), verified contacts; first name + one sentence + "call 112" for critical; best effort after commit
  - [x] Admin API under `support.inbox` (list, detail, acknowledge, resolve with note), audited; critical e-mail through `admin_notify`
  - [x] Console page (monorepo PR)
  - [ ] Family screen in the apps and WhatsApp delivery (parked by the owner)
- [ ] Reschedule (free more than 12 h before, 2 free, 28 days, re-match, dynamic price): 🟡 backend built on `feature/booking-reschedule`, migration `0034` (after 0033), PR #87 open, **not merged, needs the Opus money review** ([design](../plans/2026-11-25-booking-reschedule.md), [SOP](../sop/2026-11-25-booking-reschedule.md), [FE guide](../fe-integration-guide-patient-booking-reschedule.md))
  - [x] Rules: strictly more than 12 h away, 2 free per booking (the 3rd is refused), new time more than 12 h and at most 28 days from now; the three numbers are admin settings (`/admin/booking-policy`)
  - [x] Caregiver released (visit code, on-my-way, arrived, no-show marks cleared), told by in-app notice and push; stale offers closed; accept refuses a stale offer
  - [x] Re-match by the normal wave dispatch; nobody accepts leads to the existing admin unmatched queue
  - [x] Price recomputed at the live settings: the booking keeps what was paid, a lower price is recorded as `credit_due`, a higher one is refused (`price_increase_needs_support`); no money moves
  - [x] Idempotent (`request_id`, or the same target time), race tests for double submit and reschedule against a caregiver accept
  - [x] Admin booking detail shows the history; FE guide with live captures (`docs/fe-captures/booking-reschedule/`)
  - [ ] Patient app screens (hide the option when `can_reschedule` is false), admin console fields and history
  - [ ] Admin-made manual reschedule (beyond 28 days, past the limit, price increase) with a patient notice event
  - [x] The `credit_due` difference is the latest quote only and is queued as a pending refund when the visit is completed (follow-up PR after the Opus review; a cancel needs nothing extra); matching restarts at a reschedule; a decline stays final
  - [ ] Owner decisions: what a price increase should do (absorb, top-up payment, cancel and rebook); whether a booking under 12 h away with no caregiver may move
- [x] Medications: caregiver add and edit with a supervisor statement, before/after history, admin read and console page, AI interaction check built but OFF by default (2026-11-29, `feature/medication-changes`, migration `0036_medication_history`, [SOP](../sop/2026-11-29-medication-changes.md); open: owner decides whether to switch the AI check on, notice wording review, caregiver stop, real supervisor approval)
- [ ] FallGuard v2.0 (replaces the 24-question screener):
  - [x] Backend scoring and config, branch `feature/fallguard-v2-scoring`, PR open, not merged (2026-11-25): questionnaire JSON, pure scoring library, recommendation catalogue, immutable versioned results (`0033`), `/questions`, `/config`, `/submit`, `/history`, 10 per hour limit, 503 `SCORING_UNAVAILABLE`, old seed script and admin editor retired ([SOP](../sop/2026-11-25-fallguard-v2-backend.md), [FE guide](../fe-integration-guide-patient-fallguard.md))
  - [x] Appendix E sign-off: the owner signed off FallGuard v2.0 on 2026-11-29 and said it can launch (the PDF names the clinical lead as signer; [SOP](../sop/2026-11-25-fallguard-v2-backend.md), open question 1)
  - [ ] Still open: the clinical lead approves the DRAFT gate-reason sentences (served by `/config` since 2026-11-29), per-state emergency numbers, content version number, the outside AI service stays OFF (SOP open questions 2, 3, 6, 7)
  - [ ] Patient app screens (after the backend is reviewed)
  - [x] Consent (S4) and gate-reason sentences, DRAFT text (2026-11-29, branch `feature/fallguard-consent`, migration `0037`, PR open, not merged): `GET`/`POST /fallguard/consents`, append-only `fg_consent`, `submit` refused without an active SERVICE consent (SR-10), SHARING guard ready (no sharing route yet), RESEARCH_TRAINING flag only; **legal approves the consent text and the retention period (placeholder 7 years); the clinical lead approves the gate sentences** ([SOP](../sop/2026-11-29-fallguard-consent-gate-reasons.md), [FE guide](../fe-integration-guide-patient-fallguard.md)). Patient-app side: monorepo `feature/fallguard-consent-app`, stacked on #80
  - [x] Red-flag events, 'Alert my carer' (SHARING guard, carers on the current or next booking only, 1 per 5 min, audited, honest 409/502), server drafts (30 days, sealed), result by id, `Idempotency-Key` on submit: built 2026-12-01, branch `feature/fallguard-alerts-drafts`, migration `0045`, PR open, not merged ([SOP](../sop/2026-12-01-fallguard-alerts-drafts.md), [FE guide](../fe-integration-guide-fallguard-alerts-drafts.md), live-captured). Open: five owner questions in the SOP (next-booking horizon 48 h is ours; carer-app push tap; other recipients)
  - [x] Result summary PDF (on demand, never stored, every download audited in the new `fg_audit_log`): built 2026-12-01, branch `feature/fallguard-result-pdf`, migration `0047` (stacked on #108), PR open ([SOP](../sop/2026-12-01-fallguard-result-pdf.md), [FE guide](../fe-integration-guide-fallguard-pdf.md), live-captured). App buttons not built
  - [x] **Tier override, backend** (owner's seven answers of 2026-12-01; built 2026-12-01, branch `feature/fallguard-override`, migration `0049`, PR open, not merged): trained nurse, physio or doctor with a verified licence, only for a client they have a visit with (48 h) who shares, raise or lower to the safety floor only (lowering below it refused), sealed 500-character note never shown to the patient, `result.overridden`, push and feed row, PDF prints both tiers, admin training flag and review history, audited ([SOP](../sop/2026-12-01-fallguard-tier-override.md), [FE guide](../fe-integration-guide-fallguard-override.md), live-captured)
    - [ ] Patient app: "Reviewed by your clinician" label, both tiers, push opens the result (monorepo, PR 2)
    - [ ] Carer app: the clinician's review screen (monorepo, PR 3) and the admin console switch on the caregiver detail page
    - [ ] The clinical lead approves the seven reason labels
  - [ ] **Drop the v1 tables and code: held** (handover: no destructive migration during the pilot); only the dead seed script is gone
  - [ ] Patient app wiring of the above (button with consent prompt, resume a draft, reopen a result): PR 2, monorepo `feature/fallguard-app-wiring`
  - [ ] Access grants, override, Part D clinical tests, care plans, recommendation flags
  - [ ] Check-ins, reassessment reminders, PDF export
  - [ ] Caregiver module, admin console (version registry, flags, kill switch, go-live lock), monitors, analytics, hardening
- [ ] Server enforcement of the caregiver name lock
- [x] 2 h grace for care-plan observations (owner said yes 2026-11-25; assigned nurse only; built in 1a)

## 21. Specialist providers (doctor, physiotherapist, nutritionist / dietitian, carer, nurse) — 🟡 backend built and PR open (`feature/specialist-providers`, migration `0040`); app and console PR open (monorepo `feature/specialist-providers-app`); nothing merged, no device check ([SOP](../sop/2026-11-30-specialist-providers.md))
Owner decision 2026-11-30: specialists become real platform providers; care packages create their visits as child bookings.
- [x] Audit of the whole path per role (SOP table); every gap listed
- [x] Label: one type `nutritionist`, "Nutritionist / Dietitian" (no new DB value)
- [x] Licence document tied to a role, with issuing body and number (`caregiver_documents`, `0040`)
- [x] Licence rule per granted role; owner-editable per role (`provider_role_rules`, `GET`/`PUT /admin/provider-roles`); carer: none by default
- [x] Granting a licensed role to an approved provider needs its verified licence
- [x] Admin API: `requested_role` / `skill` filters, `licence_checklist` on the detail, `GET /admin/caregivers/specialties`
- [x] Caregiver API: `roles` on home, `GET /caregiver/documents`, licence wording on `form-options`, upload fields
- [x] Catalogue rows for doctor / physiotherapist / nutritionist (from 60 min, 30-minute steps, nutritionist from 30), unpriced and off; unpriced = "not bookable on its own" proven for all three
- [x] Live captures and FE guide
- [ ] Caregiver app: role-aware onboarding copy, per-role licence upload, documents screen, role labels (monorepo PR open)
- [ ] Admin console: roles filter, licence checklist per role, approved providers per specialty, role rules page (monorepo PR open)
- [ ] Owner decisions: licence wording per role, carer licence yes/no, standalone prices, visit lengths
- [ ] G1 per-role specialization / service-area lists; G3 skill-based ranking; G5 per-role suspension; ratings (none exist)
- [ ] Real-device pass: a specialist joins, is approved, is offered a package child booking and does a visit

## 20. Care packages (Care Services Document: monthly packages, specialist visits, add-ons) — 🔵 designed 2026-11-30, slice 1 built (PR open); everything else planned ([design](../plans/2026-11-30-care-packages.md) section 12 has sizes and the owner questions)
- [x] Design document: data model, order/slot/visit state machines, selection pseudocode, pricing maths with worked examples, staffing and matching, caregiver pay, admin screens, API list, failure modes, migration plan, open questions with defaults (2026-11-30)
- [x] Slice 1: catalogue tables seeded from the PDF (migration `0038`), pure family selection, pure package pricing with the 3/6/9-month discount, `GET /packages/catalogue`, `POST /packages/quote`, FE guide live-captured ([SOP](../sop/2026-11-30-care-packages-catalogue.md)); PR open, not merged
  - [x] `care_package_plans` (9), `_addons` (2), `_term_discounts` (3), `_tasks` (24), `_conditions` (33, twelve combo triggers)
  - [x] `select_family` with named rules (`mixed_without_condition`, `condition_alone_promotes_to_combo`), exhaustive unit tests
  - [x] `price_package` (integer kobo, flat per-order discount, boundaries 1/2/3/5/6/8/9/12 pinned)
  - [x] Config: `CARE_PACKAGE_VIP_WHATSAPP`, `CARE_PACKAGE_MAX_TERM_MONTHS`, `CARE_PACKAGE_MIXED_NO_CONDITION_FAMILY`
- [x] Slice 2: admin catalogue edit (BUILT 2026-12-01, branch `feature/care-package-catalogue-admin`, no migration, PR open, not merged; [SOP](../sop/2026-12-01-care-package-catalogue-admin.md), [FE guide](../fe-integration-guide-admin-care-package-catalogue.md)): money-config, own PR
  - [x] `GET /admin/packages/catalogue`; audited PUTs: plans, add-ons, discount ladder, tasks, conditions, pay weights (`bookings.read` / `pricing.write`)
  - [x] `version` (409 `stale_version`), idempotent retries, tier and family price order, `last_enabled_task`, reason required for money
  - [x] `POST /admin/packages/pay-weights/preview` (what proposed weights pay per plan)
  - [x] Sold orders never change (test); RBAC matrix updated
  - [ ] Console screens (slice B): BUILT, walked in a real browser, PR open `Theoakshealthcare/oaklycare-caregiver-mobile#97`, not merged, so not checked yet; needs this PR merged first
- [ ] Slice 3: orders and payment (BUILT 2026-11-30, branch `feature/care-package-orders`, migration `0043`, PR open, not merged, so not checked yet; [SOP](../sop/2026-11-30-care-package-orders.md), [FE guide](../fe-integration-guide-patient-care-package-orders.md), captures against a LOCAL FAKE Paystack): no staffing; money, own PR
  - [x] `care_package_orders` + `care_package_pay_weights` (seeded 1.0), CHECKs on the money columns and the paid fields
  - [x] `POST /packages/orders`: server re-prices with the quote's function, snapshots price/term/discount/add-ons/tasks/conditions/picks/address, `expected_total_kobo` guard (`409 price_changed`), idempotency key (replay, reuse, race)
  - [x] Provider pay snapshot (`pay_terms`): the cut, the weights, each unit's monthly pay (`care_package_pay`, the design's worked examples are tests)
  - [x] Payment through the existing Paystack path: pay-link (stored link, Paystack asked first, advisory lock, `channels`), `PKG_` webhook branch, `verify-payment`, ONE row-locked idempotent settlement that checks the amount against the snapshot
  - [x] Money after expiry is flagged `refund_required` (nothing refunded or credited); expiry sweep + worker cron
  - [x] Patient reads (own order, own list); admin read (`bookings.read`) with the pay terms
  - [ ] Verified with a REAL Paystack test payment (the captures and tests use a fake)
  - [x] Review fixes: key-rotation list, account erasure (refuse running/owed, wipe the rest), mismatch and non-NGN charges flagged `refund_required`, pay terms from the quoted price
  - [x] The resolved slot schedule is snapshotted in `plan_snapshot.slot_schedule`
  - [ ] Refund/credit of `refund_required` orders (slice 8)
- [ ] Slice 4a-pre: recurring child bookings (one booking per slot per month with a per-day visit table; design section 7a; the existing booking model cannot express a recurring window)
- [ ] Slice 4a: staffing, children and dispatch (BUILT 2026-12-01, branch `feature/care-package-staffing`, migration `0044`, PR open, not merged, so not checked yet; [SOP](../sop/2026-12-01-care-package-staffing.md), [FE guide](../fe-integration-guide-patient-care-package-staffing.md)): money-adjacent, own PR. Proceeds on the owner's default schedule (one 4-hour visit each weekday of a 30-day term, about 22 days; configurable; `schedule_confirmed` stays false until the owner confirms)
  - [x] `care_package_slots` + `bookings.package_slot_id` (migration `0044`, round trip tested, one head)
  - [x] On payment: month-1 slots (one per provider position) and one recurring child booking per slot (service type carer to caregiver, nurse to nurse, channel app, paid), built from the order's snapshots; `provider_pay_kobo` snapshotted
  - [x] Dispatched through the normal offer waves, package offer text and push; first visit never before tomorrow
  - [x] Same-order exclusion: candidate filter, accept and admin assign/reassign guard under the order lock, database partial unique index
  - [x] Slot status follows the child booking (one function, `before_flush` listener): filled, unfilled, replacing, done, void
  - [x] Idempotent on webhook replay, races and the sweep; staffing in a savepoint so it never undoes a payment; `staff_paid_orders` cron
  - [x] Orders gain `staffing` and `care_team` (patient), `staffing` and `slots` (admin)
  - [x] `package` marker on the caregiver-facing booking payloads and the home `open_offers` (branch `feature/caregiver-package-marker`, PR open, not merged)
  - [ ] Verified with a real Paystack payment and a real worker run
  - [ ] Conditions on the child booking (owner: what may a carer or nurse see)
- [ ] Slice 4b: staffing, admin and guards (BUILT 2026-12-01, branch `feature/care-package-staffing-admin`, stacked on 4a, no migration, PR open, not merged, so not checked yet; [SOP](../sop/2026-12-01-care-package-staffing-admin.md), [FE guide](../fe-integration-guide-patient-care-package-staffing.md) section 6, live-captured)
  - [x] `package` (order code + slot) on the admin booking list, unmatched queue and detail
  - [x] `GET /admin/packages/staffing-queue` (unfilled, replacing, open; most urgent first; masked patient; `bookings.read`)
  - [x] Assign / reassign refuse a caregiver without the slot's skill (carer slot: `caregiver`, nurse slot: `nurse`), forced or not
  - [x] Drop-out of a child: reopened for a replacement, never a refund (tested end to end)
  - [x] Refund guard: booking paths refuse a child (4a); order detail reports `staffed_months` and `refund_needs_finance_review`
  - [ ] Order-level refund enforcing the Finance review (slice 8)
  - [ ] Slot-keyed assign route; admin console screens
- [ ] Slice 5: specialist and add-on visits as **platform providers** (BUILT 2026-12-01, branch `feature/care-package-visits`, migration `0048_care_package_visits`, PR open, not merged, so not checked yet; [SOP](../sop/2026-12-01-care-package-visits.md), [FE guide](../fe-integration-guide-patient-care-package-visits.md), live-captured). Defaults of design section 14 applied: Q18 an admin sets the date, Q19 a visit nobody took lapses at month end with an admin e-mail
  - [x] `care_package_visits` rows for every month created at payment from `pay_terms` (plan visits and add-ons), pay snapshotted; savepoint plus sweep, idempotent
  - [x] Admin sets the date (`PUT /admin/packages/visits/{id}`): one paid child booking of the visit's service type, dispatched by skill; `scheduled` on accept, `done` on completion (existing earnings credit exactly the share, `visit_share_percent` 100)
  - [x] `unfilled` then manual assign with the skill check; drop-out reopens the same child (never a refund); `skipped` (admin, audited) and `lapsed` (cron, admin e-mail); a cancelled child frees the visit for a new date
  - [x] Guards on `package_visit_id` mirroring `package_slot_id` (`Booking.is_package_child`): refunds, fees, late-cancel credit, patient amounts hidden, patient cancel and reschedule `409 package_booking`, WhatsApp list
  - [x] Patient read `GET /packages/orders/{id}/visits`; admin queue `GET /admin/packages/visits`
  - [ ] Verified with a real Paystack payment and a real worker run
  - [ ] Patient notifications (date set, provider accepted, lapsed); a "move the date" action; patient date requests; console screens
- [ ] Slice 6: monthly rollover and provider pay (BUILT 2026-12-01, branch `feature/care-package-rollover`, stacked on slice 5, no migration, PR open, not merged, so not checked yet; [SOP](../sop/2026-12-01-care-package-rollover.md), [FE guide](../fe-integration-guide-patient-care-package-rollover.md), live-captured with a simulated clock). **Pay is decided 2026-11-30:** pool = package price x (1 - platform cut), split by per-kind weights (default 1.0), floor, remainder to the platform; add-on visits paid in full after the cut
  - [x] `rollover_package_orders_job`: month k+1 staffed 7 days before month k ends (`CARE_PACKAGE_ROLLOVER_LEAD_DAYS`), in order, never a finished month, idempotent and race-safe under the order lock
  - [x] Previous holder of the same position pre-assigned when still eligible (child born accepted, code, notices); otherwise ordinary dispatch
  - [x] Built from the sale (pay, pattern); month capped to its own length so months never overlap
  - [x] Provider pay through the existing earnings: exactly the position's share once per child; short-visit exemption (attendance rule only); replacement credited whole and held for Finance (design default 7)
  - [ ] Verified with a real worker run
  - [ ] Patient notified of a new month's team; clash detection for a continuing caregiver; STAFFING_GRACE_DAYS alert; automatic release of a changed-hands credit (owner)
- [ ] Slice 7: renewal (BUILT 2026-12-01, branch `feature/care-package-renewal`, migration `0050_care_package_renewal`, PR open, not merged, so not checked yet; [SOP](../sop/2026-12-01-care-package-renewal.md), [FE guide](../fe-integration-guide-patient-care-package-renewal.md), live-captured): owner decisions of 2026-12-01 (re-price at the then-current catalogue, pay link only, same carers first); money, own PR
  - [x] `renew_package_orders_job`: the renewal order 7 days before the term ends (`CARE_PACKAGE_RENEWAL_LEAD_DAYS`), same selection, tier, term, add-ons, picks, address; re-priced at today's catalogue; idempotent, race-safe, one live renewal per order (index + key + lock)
  - [x] Payment link, and push + in-app notice + verified e-mail ONCE (`renewal_notified_at` claim); price change shown (`renewal_of`)
  - [x] Unpaid: expires at the old term's end (nothing charged), never recreated by the job; late payment flagged `refund_required`
  - [x] Paid: starts the day after the old term (no gap, no overlap); the same carers pre-assigned (like the rollover); an unfilled position dispatched
  - [x] Patient renews with another tier or term through the checkout (`renews_order_id`); an unpaid automatic renewal is replaced, a paid one is final
  - [x] Admin list: `renews_order_id`, `ends_on`, filters `is_renewal`, `ends_within_days`
  - [ ] Verified with a real worker run, a real Paystack payment, a delivered push and e-mail
  - [ ] Admin alert when a plan or add-on is no longer sold and no renewal can be made; patient app and console screens
- [ ] Slice 8: cancel and refund (BUILT 2026-12-01, branch `feature/care-package-cancel`, stacked on slice 7, migration `0051_care_package_cancel`, PR open, not merged, so not checked yet; [SOP](../sop/2026-12-01-care-package-cancel.md), [FE guide](../fe-integration-guide-patient-care-package-cancel.md), live-captured); money, own PR
  - [x] `GET /packages/orders/{id}/cancellation-preview` and `POST .../cancel` (patient); admin `POST /admin/packages/orders/{id}/cancel` (`bookings.cancel`, audited, reason required)
  - [x] Effective at the end of the current month: started months used and never refunded; later months' slots, visits and child bookings voided, carers released and told; started or finished children never touched; the rollover and renewal skip a cancelled order
  - [x] Refund formula (integer kobo): unused months at the monthly price less the upfront discount clawed back; the whole payment before the start; tested at terms 1/2/3/5/6/8/9/12 for every number of months used
  - [x] The refund machine handles refunds of an order (`refunds.order_id`, `subject_id`): Finance approves through the existing flow, Paystack send once, webhook and reconcile; no wallet and no caregiver take-back for a package; never more than paid
  - [x] Idempotent, race-safe (order lock, one open refund per order); unpaid order closed (Paystack asked first); an unpaid renewal closed with its package, a paid one must be cancelled first
  - [x] Admin refund queue shows package refunds with an `order` context
  - [x] `POST /admin/packages/orders/{id}/refund-request`: the way back for a payment that arrived after an order expired or was cancelled (`refund_required`), the slice 3 follow-up
  - [ ] Verified with a real Paystack refund; push and e-mail for the notices; patient app and console screens
  - [x] A slot nobody ever filled: built in its own slice below (2026-12-02)
- [ ] Slot nobody fills (design 11, question 6; BUILT 2026-12-02, branch `feature/care-package-unfilled-slot`, migration `0052_care_package_unfilled_slot`, PR open, not merged, so not checked yet; [SOP](../sop/2026-12-02-care-package-unfilled-slot.md), [FE guide](../fe-integration-guide-care-package-unfilled-slot.md), live-captured with a simulated clock); money, own PR
  - [x] Whole Lagos days counted from the first visit day to the first fill (recomputed, stored as a maximum, idempotent); `first_filled_at` on slots
  - [x] Admin alert (e-mail to `bookings.assign`, `overdue` flag and filter in the staffing queue) and patient notice after `CARE_PACKAGE_STAFFING_GRACE_DAYS` (3), once
  - [x] `ends_on` extended by the largest loss among live places (`extension_days`); each place's own days delivered as make-up on its last-month child (extended series or built in by the rollover); top-up for a longer order; sold visits capped by the sold end
  - [x] Renewal: an unpaid renewal moves with the end; a paid renewal freezes the extension
  - [x] After `CARE_PACKAGE_UNFILLED_REFUND_DAYS` (14): cancel a never-filled place (re-priced refund request) or the whole order when every place is empty; Finance approves through the existing flow; the ordinary cancel never refunds a place twice
  - [x] Race-safe (SKIP LOCKED cron, children then order for the cancel; accept-vs-cancel, sweep-vs-cancel, sweep-vs-sweep tested); admin routes in the RBAC matrix; cron in `test_worker`
  - [ ] Owner: who pays a longer order's make-up (platform top-up today, or pro-rate the late carer's month 1)
  - [ ] Later months' unfilled places and never-replaced drop-outs; verified with a real worker, push and e-mail; app and console screens
- [ ] Patient app: questionnaire (tasks, conditions, no provider category), tiers, term and add-ons, checkout, My package (monorepo, several PRs)
- [ ] Admin console: catalogue, orders, slots, visits queue (orders, staffing, catalogue and pay weights BUILT in `Theoakshealthcare/oaklycare-caregiver-mobile#97`, PR open; the visits queue waits for slice 5)
- [ ] Caregiver app: slot offer card, package badge

## 21. Recurring visits (care-packages slice 4a-pre) — 🟡 backend built 2026-11-30, PR open, not merged; app screens in a separate PR
([design addendum](../plans/2026-11-30-recurring-visits.md), [SOP](../sop/2026-11-30-recurring-visits.md), [FE guide](../fe-integration-guide-recurring-visits.md); migration `0041`, points at `0040_specialist_providers`, the lead re-points)
- [x] Design addendum: model, mirror rule, accept, missed day, drop-out, earnings, windows, refusals, what stays unchanged
- [x] `bookings.recurrence` + `booking_visit_days` (migration `0041_recurring_visits`, round trip tested)
- [x] Recipe: daily, selected weekdays, N a week, explicit dates; minutes per day; at most 93 days
- [x] Internal creator `recurring_visits.create_recurring_booking` (no public route)
- [x] Accept the whole series once (caregiver or admin assign); day-aware on-my-way, arrived, start (time-gated), complete; `visit_day` staleness guard
- [x] Per-day completion hook `earnings.on_visit_day_completed` (no-op until the packages money slice); ONE earning at series close, held on short attendance or when the series changed hands
- [x] Missed-day sweep (ARQ cron), drop-out reopens the remaining days, admin detail shows the days, admin cancel cancels open days
- [x] Series reschedule and patient cancel refused with codes; `correct_status` refused for a series
- [x] Existing booking, dispatch, arrival, reschedule, earnings, chat/notes and drop-out test files run unchanged and green
- [ ] Caregiver app: today's visit card and day-aware actions (monorepo branch `feature/recurring-visits-app`)
- [ ] Opus review of the money-adjacent parts (see the SOP) before merge
- [x] Series reschedule: one day at a time, built 2026-12-01 (section 22)
- [ ] Not built: admin reinstate/override of a day, notifications for a missed day, per-person earning split

## 22. Series reschedule: the patient moves one visit day (2026-12-01) — 🟡 backend PR open, not merged; patient and caregiver apps in separate PRs
([SOP](../sop/2026-12-01-series-reschedule.md), [FE guide](../fe-integration-guide-patient-series-reschedule.md), live-captured; branch `feature/series-reschedule`, **no migration**)
- [x] Owner decision 2026-12-01: one visit day at a time, same free rules as a single booking; whole-series move and whole-series patient cancel stay refused
- [x] `GET /booking/{id}/visit-days`, `GET .../visit-days/{day_id}/reschedule-terms`, `POST .../visit-days/{day_id}/reschedule` (booker only, idempotent)
- [x] Rules: day starts more than 12 h away, 2 free moves PER DAY, new time inside the booking's dates, one visit per date, a time the assigned caregiver can make, 28 days ahead; series price never changes; earnings untouched
- [x] Caregiver stays on the series and is told (notice + `booking_visit_day_rescheduled` push); open days renumbered in date order, the mirror re-pointed
- [x] Audit and idempotency through `booking_reschedules` rows; whole-series refusal message points at the day move
- [x] 51 tests, 20 live captures, FE guide
- [ ] Opus review of the booking and money rules (in progress with the PR)
- [ ] Patient app: "Reschedule this visit" per day (monorepo `feature/series-reschedule-app`); caregiver app: open the job from the notice
- [ ] Deferred: admin label for day-move rows, admin-made day move, `visit_day_id` column, package-order veto once a package link exists

## 23. Simulator-pass decisions, backend half (2026-12-02) — ✅ merged 2026-12-03 as #118
([SOP](../sop/2026-12-02-sim-pass-decisions-backend.md), [FE guide](../fe-integration-guide-sim-pass-decisions.md), live-captured; branch `fix/sim-pass-decisions-backend`, migration `0053_sim_pass_data_fixes`)
- [x] ADM-12 `pending_offer` on the staffing queue, order slots and unmatched queue (no migration; audit row + notification)
- [x] ADM-11 Read-only Analyst: `bookings.read` + `people.read` (migration `0053`)
- [ ] ADM-11 rest: `payments.read` / `caregivers.read` for the analyst, after those endpoints mask by `people.pii` (owner)
- [x] SP-09 verified: an unmatched paid booking cancels with a full refund (test added)
- [x] CG-X PDF payslip (`format=pdf`), CG-AB `provider_available` includes the widget settings, CG-N sibling slot leaves `open_offers`
- [x] SP-07 clinician `score`; SP-18 condition label; SP-08 deletion SOP lists what stays
- [ ] SP-08 purge job for kept records after their legal period (owner / counsel)
- [x] `0053` re-pointed to `0052` after slice 9 (#117) merged

## 24. Admin sim-pass leftovers, backend half (2026-12-03) — 🟡 PR open, not merged
([SOP](../sop/2026-12-03-admin-sim-pass-leftovers.md), [FE guide](../fe-integration-guide-admin-sim-pass-leftovers.md), live-captured; branch `fix/admin-sim-pass-leftovers`, no migration; console half: monorepo `fix/admin-console-sim-pass-leftovers`)
- [x] ADM-13 booking timeline titles are labels; `timeline[].code` carries the raw key (notices, offer responses, admin actions)
- [x] ADM-14 application history: `audit_history[].action_label` and `admin_name`
- [x] ADM-15 catalogue tier-order and discount-order messages use "₦" (catalogue captures re-run)
- [x] ADM-23 assign candidates sorted by `skill_match` (exact, partial, none), then distance; dispatch waves unchanged
- [x] ADM-30 `POST /admin/refunds` accepts `booking_code` (any case, spaces, `#`) as well as `booking_id`, exactly one
- [x] ADM-29 needs no API change (fields already returned); ADM-25 no change (read-only rules intended)
- [x] Tests: label coverage, timeline, history, candidate order, refund by code (+404/422), catalogue message, golden shape

## 25. Caregiver sim pass 2, backend fixes M-1 and M-2 (2026-12-03) — 🟡 PR open, not merged
([SOP](../sop/2026-12-03-caregiver-clockout-start-and-sibling-slot.md), [FE guide](../fe-integration-guide-sim-pass-2-caregiver.md), live-captured; branch `fix/caregiver-clockout-and-sibling-slot`, no migration)
- [x] M-2 `actual_start_time` on the assigned caregiver's booking views (top level + `visit_day`; a series shows the current day's start)
- [x] M-1 sibling package slot leaves New Request and Notifications (shared `is_held_slot_sibling`, CG-M refusal unchanged)
- [ ] Caregiver app: regenerate `packages/api-client` types; simulator re-check of the clock-out warning after a reload

## Backlog / upcoming
- [ ] **Founder decisions** for WhatsApp (PRD §16, D1–D11) and the Admin Console (PRD §14, A1–A10), including caregiver payout share, city pricing and the refund approval limit
- [x] Push notifications for caregiver job offers (Expo). 2026-10-05, C3, [SOP](../sop/2026-10-05-caregiver-mobile-support.md). Patient-side pushes for app bookers: built 2026-11-07 (P8-BE, see section 3).
- [ ] Medical records and family members endpoints (tables exist, no API)

## Deferred follow-ups
- [x] (Test determinism) Care-plan progress tests failed when CI ran across Lagos midnight (23:00-24:00 UTC; PRs #88 and #89 on 2026-11-25): fixed 2026-11-29 with one care-plan clock, `app/core/clock.py`, pinned by `app/tests/clock_helpers.py`; reproduced 10 of 20 failures on the old code with a simulated clock and 0 on the new ([SOP](../sop/2026-11-29-test-time-determinism.md)). Other services (`fallguard.py`, `caregiver_home.py`, `dispatch.py`, `location_nudge.py`) still read the real clock; move them onto the seam when a test needs to pin them
- [ ] (Staging kit) Admin console on staging; off-server backups and a backup-failure alert; Trivy and Semgrep (now in CI, results pending); pin `requires-python` below 3.14; (unused settings removed 2026-11-21, `Settings` ignores unknown keys); `/docs` is public on staging ([SOP](../sop/2026-11-08-staging-deploy-kit.md))
- [x] (Patient notifications, bookings, password reset, fallguard) their FE guides are in CI's `render_fe_guide --check` (2026-11-07, `feature/caregiver-arrived-earning`).
- [ ] (Patient notifications) ~~Add the guide to CI's `render_fe_guide --check`~~ done; feed retention period; `refund_needs_bank_details` wording changes once the app has a bank-details flow ([SOP](../sop/2026-11-07-patient-notifications.md))
- [x] (Change password) Password reset bumps `token_version` — done 2026-11-07 with the reset code ([SOP](../sop/2026-11-07-password-reset-code.md))
- [ ] (Change password) App-user `register` has no server-side password policy (`reset-password` now has it); `register`'s 422 also still echoes the password in `input`
- [ ] (Password reset code) Per-IP / global limiter on `/auth/reset-password` and `/auth/password-recovery`; case-insensitive account lookup; `PUT /auth/profile` does not persist `full_name`/`email`/`password` (pre-existing); add the new FE guide to CI's `render_fe_guide --check` ([SOP](../sop/2026-11-07-password-reset-code.md))


- [x] (Visit rules) The 50% short-visit threshold is the `booking_policy` field `short_visit_min_percent`, snapshotted into `earnings_terms` (migration `0024`, [SOP](../sop/2026-11-07-caregiver-arrived-earning-policy.md))
- [ ] (Visit rules) Admin console (`apps/admin`): hide the Oakly-wallet refund destination and "Switch to wallet" while `REFUND_WALLET_CREDIT_ENABLED` is off, read the coded 409 (`detail.code`), show a held short-visit earning's reason
- [ ] (Visit rules) Caregiver app: hide Accept/Decline when the notification `response` is not `null`; label a held earning "Under review"
- [ ] (Visit rules) Decide whether a caregiver who declined may be re-offered the visit by a drop-out wave or an operator (today yes, as a new offer); a system hold leaves no `admin_audit_log` row (the column is NOT NULL); `start` is still not time-gated (owner: follow the backend)
- [ ] (Change password) Password reset by email (`/auth/reset-password`) should also bump `token_version` so a reset ends every session; today only change-password does
- [ ] (Change password) App-user `register` and `reset-password` have no server-side password policy (change-password enforces 8 characters, 72 bytes, 5 distinct); `register`'s 422 also still echoes the password in `input`
- [ ] (Change password) App-user login and refresh have no lockout or rate limit (only admin login does); `/auth/login/mobile` can be guessed without a wait
- [ ] (Change password) App-user auth events are not audited (`admin_audit_log` is admin-only); a password change is logged by user id only. Add an app-user audit table, and an email or push notice "your password was changed"
- [ ] (Care plans, after v1) Family read-only view through W4; admin console screens for plans and templates, and template create/edit; medication reminders and a per-dose record (clinical sign-off); creating a `CareRecipient` for app bookings that have none (today they get no plan); merging the plan's allergies with the patient record's; per-recipient vitals (same subject problem); retention period for plans ([design](../plans/2026-10-27-caregiver-care-plans-design.md) section 15)
- [ ] (WhatsApp) Business-scoped user ids (`contacts[].user_id`, `messages[].from_user_id`, `statuses[].recipient_user_id`, `NG.<digits>`) are accepted and ignored, not stored. Decide whether to store them (a stable id if Meta stops sending phone numbers) before relying on them ([SOP](../sop/2026-10-27-whatsapp-jwt-followups.md))
- [ ] (WhatsApp) Rotate the webhook verify token (`WHATSAPP_VERIFY_TOKEN`): the current one was printed once in a live access log before the redaction filter existed (owner, at the next Meta test)
- [x] (A0) `get_user_or_admin` decoded the token unverified to read `aud` (Semgrep): now verified admin-first, then app-user, 2026-10-27 ([SOP](../sop/2026-10-27-whatsapp-jwt-followups.md))
- [x] (Admin auth tests) Per-IP limiter tests flaked when a burst crossed a minute boundary: fixed 2026-10-12 with the shared `pinned_ip_window` fixture on all seven 429 tests ([SOP](../sop/2026-10-06-admin-auth.md#test-fix-per-ip-limit-flake-at-a-minute-boundary-2026-10-12))
- [x] (A3 payouts) Manual resolve for a transfer left in `otp` or one the reconcile job cannot settle: done as `POST /admin/payouts/{id}/resolve` (Paystack checked first)
- [ ] (A3 payouts) Erasure with a balance between 0 and 5,000.00 NGN, and reversals after erasure: need a one-off payout or manual handling
- [ ] (A3 payouts) Batch creation holds every eligible wallet lock until a single commit; consider per-caregiver commits as volume grows
- [ ] (A3 payouts) Alert on old `pending_approval` batches (and on any `needs_attention` payout)
- [ ] (A3 payouts) A `shortfall_kobo` is recovered only at unfreeze (debited from the earnings that built up while frozen, the rest written off); no automatic recovery otherwise
- [ ] (A3 payouts) Earnings keep accruing while a caregiver is frozen: intended (only payouts are held), but decide whether the caregiver app should say so
- [ ] (A3 payouts) Narrow `_locate` re-query deadlock: a batch holding the wallet while waiting for a payout row an event holds, and that event waiting for the wallet; Postgres aborts one side and Paystack retries. Fix by taking the wallet lock first in `_locate`
- [ ] (A3 payouts) `resolve` as `paid` for a payout whose money had been returned takes it back from the balance only (it does not also cancel a newer unsent payout's reservation)
- [ ] (A3 payouts) The caregiver wallet response does not show the freeze; decide whether the app should say "payout being checked" (needs the caregiver guide re-captured)
- [ ] (A3 payouts) A frozen caregiver's unsent `processing` payout is never sent by the job; an admin settles it with `resolve` (needs `force`). Consider a cancel route for it
- [ ] (A3 payouts) Alert on any frozen caregiver (`caregiver_wallets.payouts_frozen_at` not null)
- [ ] (A3 payouts) No admin route to make a batch by hand if the daily job missed a payout day (a developer can run `create_batch`); add one under `ledger.adjust`
- [ ] (A3 payouts) A caregiver whose balance stays below `payout_min_naira` can never be paid or delete their account; add an admin sweep or a ledger adjustment (AD-FR-42)
- [ ] (A3 payouts) The account-name lookup limiter and the bank-list cache are per process; move them to Redis if the API scales out
- [ ] (A3 payouts) Compare the resolved account name with the caregiver's profile name (flag a mismatch for review)
- [ ] (A3 payouts) Finance cannot approve payouts today (`ledger.adjust` is Super Admin only); decide whether Finance should get `payouts.execute` for approval
- [ ] (A3 payouts) Webhook and job settlements write no `admin_audit_log` row (the payout row is their record); add a system audit actor if auditors need one
- [ ] (A3 payouts) The transfer webhook has no recipient check (the signature makes it low risk); compare the event's recipient with `recipient_code`
- [ ] (A3 payouts) `resolve(failed, force)` does not re-check `initiated_at`; consider refusing it for a sent payout whose Paystack answer is not final
- [ ] (A3 payouts) The first bank-account cool-down ignores earnings still clearing (it reads the wallet balance only)
- [x] (A3 payouts) Late success while a newer payout is live, reversal over-credit after a shortfall, amount mismatch, 408/409 on transfer: fixed in the second money review; the first three were then replaced by the freeze invariant in the third review (SOP "The invariant")
- [x] ~~(A3) Refunds v2 (slice 3): void/adjust the `late_cancel_compensation` earning when a late-cancel fee is later waived/refunded~~ **Decided won't-do (owner, RF-D7, 2026-10-19):** the caregiver always keeps it. A debt from another refund's take-back is still recovered from a later release of one (unconfirmed ruling, below)
- [ ] (A3 refunds) **Owner to confirm:** owed is recovered from any release, including a `late_cancel_compensation`; ring-fence it?
- [ ] (A3 refunds) **Owner to decide:** compare the resolved bank account holder's name with the patient's name on bank details (fuzzy match; not enforced today)
- [ ] (A3 refunds) Confirm whether Paystack charges a fee on refunds (RF-D1 has Oakly absorb it either way)
- [ ] (A3 refunds) App-patient refund notifications (no app delivery for refund events; app bookers see only `payment_status`)
- [ ] (A3 refunds) Show `owed_kobo` in the caregiver app (the wallet API shows nothing for it)
- [ ] (A3 refunds) `POST /wallet/payment` with a `booking_id` debits the wallet but never marks the booking paid, so it cannot produce a refundable booking
- [ ] (A3 refunds) Deposit refunds (the legacy routes are retired; a deposit refund is a follow-up if ever needed)
- [ ] (A3 refunds) `POST /admin/refunds` too-much message is in kobo while approve's is naira; make it naira
- [ ] (A3 refunds) Alert on any refund in `needs_review` / flagged, `processing` for an hour, or `approved` for more than a few minutes
- [ ] (A3 refunds) The reviews' deferred minors (listed in the [SOP](../sop/2026-10-21-refunds-v2.md) follow-ups): `flag_refund` overwrites on a repeat, redundant `ix_refunds_booking`, unindexed `patient_transactions.refund_id`, reconcile starvation with Paystack unreachable, `max_approvable_naira` on non-pending refunds, and others
- [ ] (A3) Product: consider waiving the late-cancel fee for a no-show-flagged booking
- [ ] (Pricing) `/prescription/settings` routes still edit in place with no audit row; give them the same versioning and audit
- [ ] (Pricing) A public price-preview route if a client ever needs one (none calls `/booking-settings` today)
- [ ] ⚠️ (Erasure review) `Booking.condition` is plaintext for app bookings (WhatsApp bookings encrypt it as `condition_encrypted`); encrypt it and migrate existing rows
- [ ] (Erasure review) A media purge job for `pending_media_purges`, and for caregiver document files (not purged on erasure)
- [ ] (Erasure) Caregiver document files (`file_path` targets) and the ID-verification files at the providers are not deleted from storage, only the database references are blanked; add a purge job. Medical records and care recipients created for other people are kept (clinical and booking retention); decide the retention period with counsel
- [ ] (Erasure) The admin console has no view of erased accounts; they are recognisable by `email LIKE 'deleted+%@example.com'`
- [x] `patient.py` admin refund routes checked `user_type != "admin"` (never true). Fixed: they use `require_permission("refunds.approve")` (A0)
- [ ] Chat and notes routes in `endpoints/booking.py` don't let admins in; decide whether support staff should read them (an admin token is rejected there since A0, as an app token was before)
- [ ] (A0) Admin invites are not emailed: the API returns the token and the console shows the link. Add an email, and an endpoint to re-issue an expired invite (today an expired invite blocks that email)
- [ ] (A0) MFA recovery codes, and an optional IP allowlist for the console (AD-FR-87)
- [ ] (A0) Admin access to the live-tracking WebSocket (admins used to reach it with an app token; the A2 booking detail does not show live tracking yet)
- [x] (A0) Per-IP limits and audit `ip` honour `TRUSTED_PROXIES`; set it to the reverse proxy's address when one is deployed
- [ ] (A0) Admin `POST /prescription/create` is user-only now (an admin used to pass the patient-ownership check); prescription operations move to the console in v1.1
- [ ] (Verification) Real Paystack has not been exercised; everything runs against fakes and local e2e. Real Meta was exercised on 2026-10-19 up to the send (pipeline proven live), but no message has been delivered yet: blocked by Meta business verification (started 2026-10-27)
- [ ] (Verification) Xcode upgrade so a dev build of the caregiver app works; push and background location are untested on a device
- [ ] (Owner) Content: the WhatsApp support number
- [ ] (Owner) EAS project, plus APNs/FCM credentials, for real push
- [ ] Upgrade Poetry to 2.5.x everywhere (local, Docker, CI)
- [x] Docker image size was 828 MB; now 520 MB after the `google-genai` swap and Python 3.13 (2026-10-06)
- [ ] (C3) `GET /booking/caregiver/bookings?status=new_requests` and `/booking/caregiver/notifications` expose condition, instructions, address and patient contact to caregivers who have not accepted; trim them to the offer fields
- [x] (C3) Typed the caregiver action response (2026-10-06, `CaregiverActionResponse`)
- [ ] (C3) Trim the internal fields from the caregiver action response (`paystack_reference`, `*_kobo`, refund fields) and store `reason` on decline/cancel; the typed model now documents them as served today
- [ ] (C3) Move the Expo push off the settlement request onto the ARQ worker if it ever slows the Paystack webhook; poll Expo receipts to prune late-failing tokens
- [x] (A2) Tell the patient about an admin cancel and a reassignment; a partial refund's amount now has a real column (`refund_amount_kobo`). Closed by W3 on `feat/whatsapp-notifications`. See the [A2 SOP](../sop/2026-10-06-admin-bookings-ops.md)
- [ ] (P4-BE patient cancel) Owner call: should a Super Admin still be able to refund a patient-app cancel to the wallet (RF-D4) while the app hides the wallet? The family's cancel reason is now kept on `bookings.cancel_note` for a free unpaid cancel too (migration `0024`; not shown to admins yet: follow-up); `dispatch_state` stays `dispatching` on a booking cancelled while dispatching; live Paystack refund run and the caregiver push delivery are untested for this flow ([SOP](../sop/2026-11-07-patient-cancel.md))
- [ ] (Profile and vitals fixes) Verified email-change flow (code to the new address, `token_version` bump); remove the second `get_db` (`app.db.session` vs `app.api.deps`: two sessions per request in `auth.py`); normalise phone numbers to one form; unique partial index on active vitals grants (migration after `0022`); whole-number checks for blood pressure, heart rate and respiration once the patient app enforces them; patient and caregiver app screens for sharing vitals ([SOPs](../sop/2026-11-07-profile-update-persistence.md))
- [x] (Live-in) Configurable 24-hour "Live-in" length (`LIVE_IN_MINUTES`, default 1440, 0 = off), accepted above the catalogue maximum, priced by the ordinary rule, `live_in_minutes` on `GET /booking/services`; no migration; branch `feature/live-in-duration` ([SOP](../sop/2026-11-29-live-in-duration.md), [FE guide](../fe-integration-guide-patient-live-in.md)); scratch-Postgres tests only, not run on staging
- [ ] (Live-in) Owner's real answer (length, day or week price, payout, rest rules); console-editable length (column and migration); WhatsApp flow; look at the caregiver app with a 24-hour visit


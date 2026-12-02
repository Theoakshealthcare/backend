# Care packages: design (2026-11-30)

Source of truth: `Care-Services-Document.pdf` (3 pages, from the owner) plus the owner's verbal answers of 2026-11-30 (prices are **per month**; add-ons are a monthly doctor visit at N50,000 and a monthly nurse visit at N30,000; build exactly what the PDF says). Money is **integer kobo** everywhere (N170,000 = 17,000,000 kobo).

**Revision 2026-11-30 (owner decision, relayed by the lead): specialists are PLATFORM PROVIDERS, not admin-typed free text.** Every specialist or add-on visit is a child booking of a platform service type, matched by the existing dispatch to approved caregivers who hold that skill; `care_package_visits` is the monthly schedule of those child bookings. The PDF's "dietitian" and "nutritionist" are ONE type, `nutritionist` (label "Nutritionist / Dietitian"). Sections 2, 3.1, 3.4, 4, 7, 9, 11, 12, 14 and the new section 16 changed. **Second revision, same day (owner: "use a share of the package price"): section 8 is one pay rule, a share of the package price split by per-kind weights, replacing the earlier slot/visit pay proposals (questions 8 and 17 are decided);** slice 1 (catalogue, selection, pricing, quote) is unchanged in logic and only its seed lost the separate `dietitian` kind.

Status: design for review. **Slice 1 (catalogue, selection, pricing, read endpoints) is built with this document; nothing else is.** Slices are listed in section 12 with sizes. The booking, dispatch, payment and earnings code it builds on is described as it is today (read 2026-11-30 on `oakly/develop`, migration head `0035`).

## 1. What the PDF asks for, in one table

| PDF | In the system |
|---|---|
| Three families, each with Basic / Gold / Premium | `care_package_plans`: 9 rows (family, tier, monthly price, provider slots, monthly specialist visits) |
| Carers: Basic 2 carers N170k; Gold + one dietitian OR physiotherapist visit N220k; Premium + dietitian AND physiotherapist, 1 visit each monthly N270k | rows `carer/basic|gold|premium` |
| Nurses: Basic 2 nurses N270k; Gold + nutritionist OR physiotherapist, 1 visit N290k; Premium + nutritionist and physiotherapist, 2 visits N376k | rows `nurse/...` |
| Combo (2 nurses + 2 carers): Basic N395k; Gold + nutritionist/dietitian, 1 visit N430k; Premium + nutritionist and physiotherapist, 2 visits each N485k | rows `combo/...` |
| Custom VIP subscription: WhatsApp +353 83 026 6153 | not a plan: a `vip` block in the catalogue response, number from `CARE_PACKAGE_VIP_WHATSAPP` (config, it may change) |
| Discounts for upfront payment: N5,000 for 3 months, N10,000 for 6, N15,000 for 9 and above | `care_package_term_discounts` (min_months, discount_kobo), editable |
| Add-ons (owner, verbal): monthly doctor visit N50,000, monthly nurse visit N30,000 | `care_package_addons` |
| Patient picks tasks from the Carer list (12) and Nurse list (12) | `care_package_tasks` (seeded, 24 rows) |
| ~34 common conditions; twelve of them route to the Combo | `care_package_conditions` (33 unique, `triggers_combo` on twelve) |
| "The algorithm defaults to the carer's option / nurse package / picks the combo"; step 8 (choosing a provider category) is removed | server-side `select_family` (section 5); the app never sends a category |
| "The real price will be determined at checkout" (Combo) | the quote carries `final_price_at_checkout: true` for Combo; the order slice re-prices on the server and snapshots (section 6) |

PDF typos are normalised in the seed: "Alzhemier's" is Alzheimer's disease, "Conjuctivtits" is Conjunctivitis, "Diabetes" appears twice (one row), "cancer care" in the combo rule is the `cancer` condition. The PDF's "General notes" (load time, append-only notes, offline documentation) and the "Who are you booking for?" list are other slices (`notes-offline`, the patient form content) and are out of scope here.

## 2. Concepts

* **Plan**: one (family, tier) with a **monthly** price. Its composition is data: `provider_slots` (who is matched: `[{"kind":"carer","count":2}]`) and `monthly_visits` (specialist visits per month: `[{"kinds":["nutritionist","physiotherapist"],"count":1}]`; two kinds in one entry means the patient chooses ONE of them, two entries mean both).
* **Order** (parent): what a patient bought: plan, term in months, add-ons, price snapshot, payment, status.
* **Slot**: one provider position in one month of an order (carer 1 of 2, month 3 of 6). Each slot is matched by **one child booking**, so the existing one-caregiver-per-booking machinery runs unchanged.
* **Visit**: one specialist or add-on visit of a platform service type: `nutritionist` (Nutritionist / Dietitian), `physiotherapist`, `doctor`, or `nurse` (the nurse-visit add-on). The visit kind IS the service type, so a visit is a **child booking** matched by the existing dispatch to approved caregivers holding that skill (section 7); `care_package_visits` is the per-month schedule of those child bookings. The specialist types are being enabled end to end by the `specialists` session (section 16).
* **Term**: 1 to 12 months, paid upfront in one payment (with the discount from 3 months). **Renewal** is a new order with a pay-link; nothing is ever debited automatically.

## 3. Data model

Slice 1 creates the first five tables. The rest is the target model (sections 3.2 to 3.4) so later slices do not reshape what slice 1 ships.

### 3.1 Catalogue (slice 1, migration `0038`)

| Table | Columns (all have `created_at`, `updated_at`, `updated_by` -> `admin_users` SET NULL) | Rules |
|---|---|---|
| `care_package_plans` | `id`, `family` (carer, nurse, combo), `tier` (basic, gold, premium), `display_name`, `description`, `monthly_price_kobo` bigint, `provider_slots` jsonb, `monthly_visits` jsonb, `enabled`, `sort_order` | unique (family, tier); price > 0; both jsonb are arrays (CHECK); seed 9 rows, all enabled (the owner supplied every price) |
| `care_package_addons` | `code` unique (`doctor_visit`, `nurse_visit`), `display_name`, `visit_kind`, `monthly_price_kobo` bigint, `families` jsonb (which families may buy it), `enabled`, `sort_order` | seed: doctor 5,000,000 kobo for all families; nurse 3,000,000 kobo for the **carer family only** (a nurse visit on top of two nurses is meaningless; editable) |
| `care_package_term_discounts` | `min_months` unique, `discount_kobo` bigint | seed 3 -> 500,000; 6 -> 1,000,000; 9 -> 1,500,000. The largest `min_months` not above the term applies |
| `care_package_tasks` | `code` unique, `category` (carer, nurse), `label`, `enabled`, `sort_order` | seed 12 + 12 from the PDF |
| `care_package_conditions` | `code` unique, `label`, `triggers_combo`, `enabled`, `sort_order` | seed 33; the twelve combo triggers flagged |

Visit kinds are `nutritionist`, `physiotherapist`, `doctor`, `nurse`: each is also a value of `SERVICE_TYPES` (`app/db/models/caregiver.py`), so no mapping table is needed. The seed uses `nutritionist` for both the PDF's "dietitian" and "nutritionist", which turns Carers Gold into "nutritionist OR physiotherapist", Carers Premium into one nutritionist plus one physiotherapist visit, and Combo Gold into a single nutritionist visit (no either/or).

Nothing in slice 1 touches an existing table.

### 3.2 Orders (slice 3)

`care_package_orders`: `id`, `order_code` (`PKG-` + 8 chars, unique), `patient_id`, `plan_id` (RESTRICT), `family`, `tier` (copied, so a later plan edit changes nothing), `term_months`, `starts_on` date, `ends_on` date, **price snapshot** (`monthly_package_kobo`, `addons` jsonb `[{code, visit_kind, monthly_price_kobo}]`, `monthly_addons_kobo`, `subtotal_kobo`, `discount_kobo`, `total_kobo`), **selection snapshot** (`task_codes`, `condition_codes_encrypted`: conditions are health data, stored with the same Fernet helper as `bookings.condition_encrypted`), `specialist_choices` jsonb (the picks for either/or visits), the care address block copied from the booking create payload (`patient_address`, latitude, longitude, city, state) and `booking_for`, `status`, Paystack fields named like the booking's (`paystack_reference`, `paystack_authorization_url`, `paystack_access_code`), `payment_status`, `paid_at`, `paid_kobo`, `payment_expires_at`, `renews_order_id` (self FK), `pay_terms` jsonb (the platform cut percent and the per-kind weights at creation, section 8), `cancelled_at`, `cancel_reason`, `refund_kobo`. Checks: `term_months BETWEEN 1 AND 12`, `total_kobo = subtotal_kobo - discount_kobo`, `discount_kobo <= subtotal_kobo`.

**As built (slice 3, migration `0043`):** the order also stores `plan_snapshot` (name, `provider_slots`, `monthly_visits` and the resolved `slot_schedule` as sold), `idempotency_key` + `request_hash` (one order per checkout), `refund_required` / `refund_required_reason` (money received for an order that could not take it), `paystack_fee_kobo`, `payment_failure_reason`, and the pay shares as `pay_terms` (the cut, the weights, and each unit's `provider_pay_kobo` for one month; there are no slot rows yet). `renews_order_id`, `cancelled_at`, `cancel_reason` and `refund_kobo` are not created yet (renewal and cancel slices). `status` follows section 4 (`pending_payment`, `active` once `payment_status` is `paid`, `expired`; `completed` and `cancelled` are allowed but unused); `care_package_pay_weights` is created and seeded 1.0 for carer, nurse, nutritionist, physiotherapist and doctor.

### 3.3 Slots (slice 4)

`care_package_slots`: `id`, `order_id`, `month_index` (1..term), `provider_kind` (carer, nurse), `ordinal` (1..count), `booking_id` (the child booking, unique, nullable until created), `provider_pay_kobo` (this slot's share of the month's pool, section 8), `visit_minutes` and `visit_days` (the schedule snapshotted at creation, section 7a), `status`, `filled_at`. Unique (order, month, kind, ordinal).

Child bookings are ordinary rows in `bookings` plus one new nullable column `package_slot_id` (migration in slice 4). They carry `service_type` carer->`caregiver`, nurse->`nurse`; `channel='app'`; the order's address, task list as `assistance_type`, `booking_for`; `payment_status='paid'` from the start (the order paid for them); `service_fee_kobo = provider_pay_kobo` (section 8), `platform_fee_kobo = 0`; `earnings_terms` and `cancel_policy` snapshotted when the child is created, like any booking.

**Why one child per slot per MONTH, not one per slot for the whole term.** The earning is credited when a booking completes. A 9-month booking would pay the caregiver after nine months. Monthly children pay each month, bound a drop-out replacement to the current month, make a mid-term cancel clean (future months are simply never created or are voided), and match the monthly price. Month 1 children are created on payment; month k+1 children are created by a cron about 7 days before month k ends (section 7).

**As built (slice 4a, migration `0044`, [SOP](../sop/2026-12-01-care-package-staffing.md)):** `care_package_slots` also stores `caregiver_id` (copied from the child booking, with the partial unique index `(order_id, month_index, caregiver_id)` that keeps one provider off two slots of an order in a month) and `created_at` / `updated_at`; `visit_days` is the COUNT of visit days the child was built with (the recipe itself is on the child's `recurrence`), and there is no `starts_on` column. Slots are created on payment for month 1 only (rollover is slice 6). The slot's `status` is copied from the child by one pure function (`care_package_slot.derive`) applied by a `before_flush` listener, not by hooks at call sites. A series that loses its caregiver keeps `dropout_state` NULL, so `replacing` is read from the existing `caregiver_dropouts` row. Children are built from the order's `plan_snapshot.slot_schedule` and `pay_terms`, never from live settings, start no earlier than tomorrow (Lagos), and begin at `CARE_PACKAGE_SLOT_START_LOCAL` (09:00, a placeholder). Staffing runs in a SAVEPOINT of the settlement transaction and `staff_paid_orders` (cron) retries it, so a staffing failure can never undo a payment.

### 3.4 Visits (slice 5)

`care_package_visits`: the monthly **schedule of specialist child bookings**. `id`, `order_id`, `month_index`, `kind` (nutritionist, physiotherapist, doctor, nurse = the service type), `source` (plan, addon), `ordinal`, `status` (pending_schedule, dispatching, scheduled, done, skipped, lapsed, unfilled), `scheduled_for` timestamp (the date the child booking is created for), `booking_id` (the child booking once created, unique, nullable), `skipped_reason`, `recorded_by_admin_id` (set only for a manual skip or manual completion). Created when the order is paid: for every month, one row per plan entitlement (the patient's choice resolves an either/or entry) and per add-on. Unique (order, month, kind, source, ordinal). **There is no free-text provider name: the provider is `bookings.caregiver_id` of the child booking.**

A visit child booking is an ordinary `bookings` row (same `package_slot_id`-style link, a sibling column `package_visit_id`, added with the visits slice): `service_type` = the visit kind, one catalogue-default visit of the kind (60 minutes unless the `specialists` session sets otherwise), `channel='app'`, the order's address and `booking_for`, `payment_status='paid'` (the order paid), `service_fee_kobo` = the visit's `provider_pay_kobo` (a share of the package price, or the net add-on price; section 8) with `earnings_terms.visit_share_percent = 100`, `platform_fee_kobo = 0`, earnings and cancel terms snapshotted at creation. Everything a booking has works unchanged: dispatch waves, offer push, accept, chat, visit start/arrive/complete, notes, earnings, reschedule, drop-out replacement.

**As built (slice 5, migration `0048`, [SOP](../sop/2026-12-01-care-package-visits.md)):** rows for EVERY month are created at payment from the order's `pay_terms` (the plan's `visit` units and the `addon_visits`; a savepoint plus a sweep, like slots). The row also stores `provider_pay_kobo` (the visit's share), `duration_minutes` (60, or the catalogue row's longer minimum), `caregiver_id` (copied from the child), `filled_at`, `lapsed_at`. `bookings.package_visit_id` is indexed but **not unique**: the visit's own `booking_id` (unique) is the current child, so an admin who cancels a child in the booking console frees the visit (back to `pending_schedule`) for a new date, while the cancelled child keeps its link and every money guard (`Booking.is_package_child`). The visit's status is copied from the current child by one pure function (`care_package_visit.derive`) on every flush; `done`, `skipped` and `lapsed` are final. Defaults applied: question 18 (an admin sets the date, the patient cannot yet) and question 19 (a visit nobody took lapses at month end plus six hours with an e-mail to the admins who assign bookings, nothing credited or refunded). A visit a provider ACCEPTED is never lapsed by the sweep.

**As built (slice 6, no migration, [SOP](../sop/2026-12-01-care-package-rollover.md)):** `create_month` (the generalisation of `create_month_slots`) builds month k+1 from the order's snapshots; `rollover_due_orders` runs it twice an hour for each order inside the lead window (`CARE_PACKAGE_ROLLOVER_LEAD_DAYS`, 7). A month's recipe is capped to the month's own length so two months never overlap. Question 7 default applied: one earning per child to whoever closes it, no pro-ration, with the existing changed-hands hold left as the Finance review.

**As built (slice 7, migration `0050`, [SOP](../sop/2026-12-01-care-package-renewal.md)):** `care_package_orders` gains `renews_order_id` (self FK, one live renewal per order by a partial unique index) and `renewal_notified_at` (the once-only claim for the patient's notice). A renewal is an ordinary order made by the same `_create`; `renew_due_orders` (cron, twice an hour) makes it `CARE_PACKAGE_RENEWAL_LEAD_DAYS` (7) before `ends_on` for a running paid order that has no renewal of any status, priced at the then-current catalogue, starting `ends_on + 1`, expiring at the moment the old term ends, with a link and a once-only push, notice and (verified) e-mail. The patient changes tier or term through `POST /packages/orders` with `renews_order_id`. The first month of a paid renewal pre-assigns last term's carers (`continuing_caregiver` reads the previous month as the last month of the renewed order).

**As built (slice 8, migration `0051`, [SOP](../sop/2026-12-01-care-package-cancel.md)):** `care_package_orders` gains `cancelled_at`, `cancel_effective_on`, `cancel_reason`, `cancelled_by`, `cancelled_by_admin_id`, `cancel_months_used` and `refund_kobo`; `refunds` can belong to an order (`order_id`, with `booking_id` nullable, exactly one set, and a generated `subject_id`). A cancel is effective at the end of the month that has started (status `cancelled` at once, care continues to `cancel_effective_on`), voids the later months, and creates a refund REQUEST: `unused months x monthly list price - min(discount, that)`, the whole payment before the start, capped by what is left to refund (design section 11, question 5 as the owner confirmed it). The slot-never-filled rule of question 6 is not built.

**As built (slot nobody fills, migration `0052`, [SOP](../sop/2026-12-02-care-package-unfilled-slot.md)):** question 6 default applied to month-1 slots. Slots gain `first_filled_at` (set once), `unstaffed_days`, the two notice claims, `makeup_days` / `makeup_pay_kobo` and `position_cancelled_at`; orders gain `extension_days`. A cron counts whole Lagos days from a slot's first visit day to its first fill; after 3 days an admin alert and patient notice; `ends_on` moves by the largest loss among live places and each place gets its own days back as make-up on its last-month child (a longer order's last-month child is topped up by the platform); the last month of `month_window` ends on `ends_on`. After 14 days a never-filled place can be cancelled (refund = the order re-priced without it, by the pay-weight split of the price) or, every place empty, the whole order (`paid - months_used x monthly price without the places`); Finance approves. Slice 8's cancel quote excludes cancelled places.

## 4. State machines

**Order** `status`: `pending_payment` (created, link issued, `payment_expires_at` set; unpaid past it -> `expired`, the existing expiry job pattern) -> `active` (paid; slots and visits created; the term runs `starts_on`..`ends_on`) -> `completed` (past `ends_on`, nothing owed). `active`/`pending_payment` -> `cancelled` (patient or admin; money in section 11). Staffing is **derived**, not a status: `staffing` = `unstaffed` (no slot of the current month filled), `partial`, `full` (every slot of the current month filled), shown on the order.

**Slot** `status`: `open` (child booking dispatching) -> `filled` (a caregiver accepted; `bookings.caregiver_id` set) -> `done` (child booking completed). Side states: `unfilled` (dispatch ended `unmatched`, in the admin unmatched queue; an admin assignment or a late accept returns it to `filled`), `replacing` (the caregiver dropped out, the existing drop-out flow is finding a replacement; returns to `filled`), `void` (order cancelled before this month). The slot never decides anything itself: a hook on dispatch/accept/drop-out/complete copies the child booking's state onto it.

**Visit** `status`: `pending_schedule` (row created at payment; no date yet) -> `dispatching` (a date is set, the child booking exists and is being offered through the normal waves) -> `scheduled` (a caregiver with the skill accepted; `bookings.caregiver_id` set) -> `done` (the child booking completed). Side states: `unfilled` (dispatch ended `unmatched`, in the admin unmatched queue, **fallback: an admin assigns a specialist manually**, which returns it to `scheduled`), `skipped` (patient declined or was unavailable, admin records the reason; the child booking is cancelled without a charge to anyone), `lapsed` (the month ended with the visit not `done`; an admin alert, nothing refunded automatically, section 11). As with slots, the visit never decides anything itself: a hook copies the child booking's state onto it. **Who sets the date** is open question 18: default, an admin sets `scheduled_for` after talking to the patient (a patient self-service date request is a later app slice); the child booking is created, and dispatch starts, only once a date exists.

## 5. Selection: tasks and conditions to a family

Pure function, no database (`app/services/care_package_selection.py`). The catalogue it needs (task code -> category, combo-trigger condition codes) is passed in as a snapshot.

```
select_family(task_codes, condition_codes, catalogue, rules) -> Selection(family, rule, trigger_conditions)

  tasks = unique(task_codes)
  if tasks is empty                          -> error no_tasks_selected
  if any task not in catalogue               -> error unknown_task (the code)
  if any condition not in catalogue          -> error unknown_condition (the code)
  categories = { category(t) for t in tasks }
  triggers   = [ c for c in conditions if catalogue.triggers_combo(c) ]    # "skip this section" = no conditions = no triggers

  if categories == {carer}:
        if triggers and rules.condition_alone_promotes_to_combo: combo      rule "carer_only_special_condition"
        else:                                                    carer      rule "carer_only"
  if categories == {nurse}:
        if triggers and rules.condition_alone_promotes_to_combo: combo      rule "nurse_only_special_condition"
        else:                                                    nurse      rule "nurse_only"
  # both categories
  if triggers:                                                   combo      rule "both_with_special_condition"
  else rules.mixed_without_condition ("nurse" | "combo"):        nurse      rule "both_no_condition_nurse"
                                                                 combo      rule "both_no_condition_combo"
```

Named rules and their defaults (the PDF is silent or ambiguous on each; they live in `SelectionRules`, fed from config):

| Rule | Default | Why |
|---|---|---|
| `mixed_without_condition` (`CARE_PACKAGE_MIXED_NO_CONDITION_FAMILY`) | `nurse` | PDF: the Combo "must" involve both categories "with some special disease conditions"; without one it says "skip this option". The patient still needs both kinds of task done. A nurse can do personal care, a carer cannot do nursing, so the nurse family covers the selection and is cheaper than the Combo. The app tells the patient why (`selection_rule` code + message) |
| `condition_alone_promotes_to_combo` | `False` | PDF: Combo "must be a selection that involves both"; a carer-only selection "defaults to the carer's option" |
| "skip this option" | no conditions chosen = no triggers | Reading of "if the user says no to this section" |
| Conditions that are not triggers (diabetes, hypertension...) | ignored by selection | PDF lists only twelve triggers; they are still stored on the order for the caregiver |
| An unknown task or condition code | `422` | catches a mistyped or stale app list instead of guessing |

Output also carries `carer_task_codes` and `nurse_task_codes` (which tasks each provider type will do) for the order and the caregiver offer.

## 6. Pricing, discount and payment maths

Pure function (`app/services/care_package_pricing.py`), integers only, no rounding anywhere (kobo in, kobo out; a float or bool is refused).

```
price_package(monthly_package_kobo, addon_monthly_kobos[], term_months, discount_tiers[], max_term_months)
  require 1 <= term_months <= max_term_months
  monthly_addons = sum(addon_monthly_kobos)
  monthly_total  = monthly_package + monthly_addons
  subtotal       = monthly_total * term_months
  tier           = the tier with the largest min_months <= term_months   (none -> 0)
  discount       = min(tier.discount_kobo, subtotal)                      # flat, once per order, never makes the total negative
  total          = subtotal - discount
```

Rule: the discount is a **flat amount per order** ("N5,000 for three months upfront"), not per month, and it applies to the whole order including add-ons. Add-ons are monthly, so they are multiplied by the term.

Boundaries (tests pin each): term 1, 2 -> 0; 3, 4, 5 -> N5,000; 6, 7, 8 -> N10,000; 9, 10, 11, 12 -> N15,000.

Worked examples (kobo):

| Order | Maths | Total |
|---|---|---|
| Carers Basic, 1 month | 17,000,000 | **17,000,000** (N170,000) |
| Nurses Gold, 3 months | 29,000,000 x 3 = 87,000,000; discount 500,000 | **86,500,000** (N865,000) |
| Combo Premium + doctor + (no nurse add-on, combo family), 6 months | (48,500,000 + 5,000,000) x 6 = 321,000,000; discount 1,000,000 | **320,000,000** (N3,200,000) |
| Carers Premium + doctor + nurse add-ons, 9 months | (27,000,000 + 5,000,000 + 3,000,000) x 9 = 315,000,000; discount 1,500,000 | **313,500,000** (N3,135,000) |
| Carers Gold, 2 months | 22,000,000 x 2 | **44,000,000** (no discount below 3 months) |
| Nurses Premium, 12 months | 37,600,000 x 12 = 451,200,000; discount 1,500,000 | **449,700,000** |

**Checkout price.** The quote endpoint (slice 1) and order creation (slice 3) call the same function with the live catalogue; order creation stores the result as a snapshot, and payment is initialised for `total_kobo` and verified against it on settlement (like `booking_payment.expected_kobo`). For the Combo the PDF says the real price is determined at checkout: the quote flags it (`final_price_at_checkout`), the number is today's catalogue price, and the snapshot taken at order creation is the binding one. There is no platform fee on top: the package price is the all-in price the patient pays.

**Renewal.** About 7 days before `ends_on` (`CARE_PACKAGE_RENEWAL_LEAD_DAYS`) a cron creates the next order (`renews_order_id` set) from the old one's selection, tier and add-ons, re-priced at the **then-current** catalogue (a price change shows in the renewal; the patient sees it before paying), with a pay-link, and pushes and e-mails the patient. Unpaid, the renewal expires at the old order's end; the old slots end with their last month. Same caregivers are offered first (section 7). The patient may change tier or term on renewal (it is a new order).

## 7. Staffing and matching

1. **On payment** (settlement, same transaction as the order going `active`): create the slots of month 1 and one child booking per slot, all `dispatching`; create all visit rows. Then `dispatch.start_dispatch` per child, exactly as for any paid booking (the booking route already marks `dispatching` in the settlement transaction and the tick retries a failed first wave).
2. **Matching** is the existing wave dispatch per child: a caregiver is offered a *slot*, so the offer text says "Carer slot, month 1 of 6, 2 carers needed, from <date>". `find_candidates` already filters by service skill (carer -> `caregiver`, nurse -> `nurse`), distance and availability. **Two carers on the same order must be different people**: the candidate filter excludes any caregiver already holding a slot of the same order (new small rule in dispatch). How a month of daily visits fits one booking, and how matching treats the caregiver's free time, is section 7a.
3. **Fully staffed** = every slot of the current month is `filled`. The order shows `staffing: full`; the patient app shows "Your care team" with the caregivers.
4. **Unfilled**: dispatch ends `unmatched`, the child shows in the existing admin unmatched queue labelled with the order code; the admin assigns manually with the existing assign action (which fills the slot through the hook). The admin order page lists unfilled slots first.
5. **Months 2 to N**: a cron creates month k+1 children about 7 days before month k ends. The previous month's caregiver is **pre-assigned** (child created `accepted`, caregiver set) if still approved and available, otherwise the child dispatches normally. The month-1 offer text states the whole term, so accepting is a commitment to it; the caregiver can still leave through the existing drop-out flow.
6. **Drop-out mid-month**: the existing drop-out flow runs on that month's child (replacement dispatch, patient choice). The slot shows `replacing`. A package child must never refund through the booking refund path (the order owns the money): the drop-out and refund code get a guard on `package_slot_id`.
7. **Existing booking features** that apply to a child unchanged: chat, visit start/complete, notes and voice notes, care plans and vitals access, earnings, location. Features that need a decision for a month-long booking are listed as slice-4 audit items: reschedule (refused for children: `409 package_booking`), patient cancel (routed to the order), arrival window and short-visit rules (a child is one long engagement: the arrival/short-visit checks must be skipped or adapted), expiry job (children are paid, so skipped), patient booking list (children appear under their package, not as separate bookings).

8. **Specialist visits use the same machinery.** When an admin sets a visit's date (or, later, the patient requests one), a child booking of the visit's service type is created for that date and dispatched exactly like a provider slot: `find_candidates` already filters by skill (`caregiver_skills`), distance and availability, so nothing in matching changes, and the offer text says "Physiotherapist visit for <package>, <date>". If nobody accepts, the visit becomes `unfilled` and the admin assigns manually from the existing unmatched queue. Skills decide who is offered a visit, not the role a caregiver holds in the order (a nurse who also holds the `nutritionist` skill is a valid candidate). Two requirements from the `specialists` session (section 16): the types must be approvable and matchable, and the service catalogue must carry their rows.

**What a slot delivers is not in the PDF; it is the owner's default schedule (decided 2026-11-30), still flagged provisional until the owner calls the figure final.** Each carer or nurse slot delivers **ONE visit of 4 hours (240 minutes) on each WEEKDAY (Monday to Friday) of a 30-day term**, which is about 22 visit days and 88 hours. This replaces the first placeholder (a 4-hour visit every day for 30 days), which paid only about N567 an hour. All three numbers are config (`CARE_PACKAGE_SLOT_VISIT_MINUTES` = 240, `CARE_PACKAGE_SLOT_VISIT_DAYS` = 30 as the term in calendar days, `CARE_PACKAGE_SLOT_PATTERN` = `weekdays`, or `daily`), the pattern being one `app/services/visit_days.py` already expands (`weekdays` with days 0 to 4, or `daily`), and a plan can override the minutes or the term days per provider kind with `visit_minutes` / `visit_days` in its `provider_slots` entry, so a tier or a kind can differ with no code change (an admin edit in slice 2). `care_packages.slot_recurrence` builds the recipe for one slot from a start date; `visit_days_per_month` in the catalogue is the number of visit days the pattern gives in the term counted from a Monday (22). `CARE_PACKAGE_SLOT_SCHEDULE_CONFIRMED` (default false) is exposed as `schedule_confirmed` in the catalogue and quote responses so the apps show the hours as provisional until the owner flips it. The consequence for pay: Carers Basic pays each carer 6,800,000 kobo (N68,000) a month (section 8) for 22 x 4 = 88 hours, about N773 an hour (170,000 x 80% / 2 slots / 88 hours).

### 7a. Can one booking express "one visit a day for a month"? (analysis and proposal; not built)

**No, not today.** Read from `app/db/models/booking.py`, `services/booking.py`, `earnings.py`, `visit_windows.py`: a booking has exactly one `scheduled_date` / `scheduled_end_date` window, one `duration_minutes`, one status lifecycle (accepted, en route, in progress, completed), one visit code (`visit_code_enc` with its failed-attempt lock), one `on_my_way_at` / `arrived_at` / `actual_start_time` / `actual_end_time`, earnings credited once at completion, the short-visit hold comparing actual minutes on site with `duration_minutes`, and the chat and note windows keyed off the completion time. There is no recurrence, series or per-day record anywhere. Squeezing the month into one window (09:00 on day 1 to 13:00 on day 30) would give one start and one finish for the month, no record of which days were worked, no daily arrival, GPS or visit code, a short-visit rule that is meaningless, and a caregiver shown as busy round the clock. Thirty separate bookings per slot would give 60 to 120 bookings per order, a different caregiver each day and 30 chat threads: rejected.

**Proposed small extension (design only; to be built as its own slice before staffing, 4a-pre, size M to L):**

1. **One child booking per slot per month stays.** `bookings.recurrence` (jsonb, null for every ordinary booking): `{"kind": "daily", "visit_minutes": 240, "days": 30, "start_local": "09:00", "tz": "Africa/Lagos"}`. `scheduled_date` is the first visit's start and `scheduled_end_date` the last visit's end. `duration_minutes` is ONE day's visit (240), so every rule that reads it still means a visit.
2. **A per-day table**, `booking_visit_days`: `booking_id`, `day_index`, `starts_at`, `ends_at`, `status` (scheduled, en_route, in_progress, completed, missed, cancelled), `on_my_way_at`, `arrived_at`, `actual_start_time`, `actual_end_time`, the visit code (encrypted) with its attempts and lock. The 30 rows are generated when the child is created. The booking's own status stays `accepted` through the month and becomes `completed` when the last day is closed.
3. **The caregiver's visit actions** (on my way, arrived, start, complete) take an optional `day_index` (default: today's row) and act on the day row when the booking has a `recurrence`, otherwise on the booking exactly as today. The visit code is per day. The caregiver app needs a "today's visit" card for a series.
4. **Earnings stay one credit per child booking at the end of the month** (section 8). The existing short-visit hold generalises to attendance: if the completed days are under `short_visit_min_percent` of the scheduled days, the month's credit is held for Finance, using the same hold machinery.
5. **Matching**: `smart_caregiver_matching` must treat a recurring booking as busy only inside its daily windows (a caregiver with another visit at 15:00 stays eligible for a 09:00 to 13:00 series). I have not read that function's conflict test; if it compares whole `[scheduled_date, scheduled_end_date)` intervals it needs this small change, if not, nothing.
6. **Windows**: the chat window, notes window and voice-note window use the last day's end for a series.

If the owner prefers to keep it cheap, the fallback is the earlier reading (a month-long engagement, no daily record), which needs none of this but cannot show attendance. The lead's instruction is one recurring booking per slot per month, so the proposal above is the default; it is **not built** and nothing in slice 1 depends on it.


## 8. Provider pay: one rule, a share of the package price (owner decision 2026-11-30)

Owner's words, relayed by the lead: "use a share of the package price". This replaces the earlier proposals (Basic-tier pool, per-visit derived basis). It is **one rule** for every provider of a package month, carer, nurse and specialist alike.

**The rule** (per package month of an order):

```
cut_percent  = 100 - caregiver_visit_share_percent          # the existing platform cut, 20% today. OWNER MAY CHANGE
pool         = floor(monthly_package_price_kobo x (100 - cut_percent) / 100)
units        = every provider slot + every plan specialist visit of that month   (add-on visits are NOT units)
share(unit)  = floor(pool x weight(kind of unit) / sum of weights of all units)
platform     = monthly_package_price_kobo - sum of all shares                    # the cut plus every rounding remainder
add-on visit = floor(addon_monthly_price_kobo x (100 - cut_percent) / 100), paid in full to that visit's provider
```

* **Price used**: the plan's list monthly price (`monthly_price_kobo`), before the term discount. The discount is Oakly's cost; it never reduces a provider's pay. Add-ons are separate from the package pool (below).
* **Weights per kind** (`carer`, `nurse`, `nutritionist`, `physiotherapist`, `doctor`): **default 1.0 for every kind, so the default is an equal split** across all units of the month. OWNER MAY CHANGE any weight without a code change: they live in a table (`care_package_pay_weights`: kind, weight > 0, audited admin edit), created and seeded at 1.0 in the orders slice (slice 3). An example with a heavier nurse weight is below.
* **The cut** is the existing policy value, not a new setting: `booking_policies.caregiver_visit_share_percent` (80, so a 20% cut), editable today through the admin booking-policy PATCH. Not `booking_settings.platform_fee_percent`, which is the fee added on top of an ordinary booking and has no role in a package (the package price is all-in).
* **Snapshot**: when an order is created the cut and the weights are copied into the order (`pay_terms`), and each slot and visit row stores its computed `provider_pay_kobo`. A later change to the weights or the cut affects only NEW orders, never one already sold (same principle as `earnings_terms` on a booking).
* **Rounding**: floor every share to whole kobo; all remainders stay with the platform, so providers are never paid more than the pool and `sum(shares) <= pool <= price`.
* **Units per month**: provider slots from `provider_slots`, plus the plan's `monthly_visits` after the patient's either/or choice. A visit that is not in the plan (an add-on) is paid from the add-on, never from the pool. Months are independent: the same split applies to every month of the term.

**How it is credited, with the existing earnings machinery (no new earnings path).** `earnings.py` pays `service_fee_kobo x visit_share_percent` where the percent comes from the booking's own `earnings_terms` snapshot. For a package child booking (slot or visit) we set `service_fee_kobo = provider_pay_kobo` (already net of the cut) and snapshot `visit_share_percent = 100` in the child's `earnings_terms`, so the credit equals the share exactly. The hold window, clearance, admin hold/void and payout are all unchanged. Credited when the child booking completes: a visit at its completion, a slot at the end of its month. `platform_fee_kobo = 0` on children. Slice 4/5 audit items that follow: the short-visit rule (`short_visit_min_percent`, a month-long slot must not be held as "short") and any code that assumes `service_fee_kobo` is a price.

**Worked examples** (cut 20%, all weights 1.0, whole kobo; N1 = 100 kobo):

| Package month | Price | Pool (80%) | Units | Each share (floor) | Providers get | Platform keeps |
|---|---|---|---|---|---|---|
| Carers Basic | 17,000,000 | 13,600,000 | 2 carers | 6,800,000 | 13,600,000 | 3,400,000 |
| Carers Gold | 22,000,000 | 17,600,000 | 2 carers + 1 visit = 3 | 5,866,666 (17,600,000 / 3 = 5,866,666.67) | 17,599,998 | 4,400,002 |
| Nurses Premium | 37,600,000 | 30,080,000 | 2 nurses + nutritionist + physiotherapist = 4 | 7,520,000 | 30,080,000 | 7,520,000 |
| Combo Premium, **2** specialist visits (one nutritionist, one physiotherapist) | 48,500,000 | 38,800,000 | 4 + 2 = 6 | 6,466,666 | 38,799,996 | 9,700,004 |
| Combo Premium, **3** specialist visits (two nutritionist, one physiotherapist; shown to illustrate the rule) | 48,500,000 | 38,800,000 | 4 + 3 = 7 | 5,542,857 | 38,799,999 | 9,700,001 |
| Combo Premium as seeded, **4** specialist visits (2 + 2, the PDF's "2 visits each") | 48,500,000 | 38,800,000 | 4 + 4 = 8 | 4,850,000 | 38,800,000 | 9,700,000 |

A heavier weight, owner changes the nurse weight to 1.5 (Combo Premium as seeded, 4 visits): sum of weights = 2 x 1.5 + 6 x 1 = 9; a carer, nutritionist or physiotherapist unit gets floor(38,800,000 / 9) = 4,311,111 each (6 units); a nurse unit gets floor(38,800,000 x 1.5 / 9) = 6,466,666 each (2 units); providers get 38,799,998; platform keeps 9,700,002.

**Add-on visits** (bought on top, per month, paid in full to that visit's provider after the cut): a doctor visit add-on of 5,000,000 kobo pays the doctor floor(5,000,000 x 0.8) = **4,000,000**, the platform keeps 1,000,000; a nurse visit add-on of 3,000,000 kobo pays the nurse **2,400,000**, the platform keeps 600,000. Carers Gold with a doctor add-on in one month: the package month splits as above, and the doctor visit is a fourth child booking worth 4,000,000 to the doctor.

**Over a term**: Nurses Gold, 6 months, patient pays 29,000,000 x 6 - 1,000,000 = 173,000,000 kobo. Each month: pool floor(29,000,000 x 0.8) = 23,200,000 over 3 units (2 nurses + 1 specialist) = 7,733,333 each (3 x 7,733,333 = 23,199,999), platform keeps 5,800,001 of that month's price. Over six months providers get 139,199,994 and Oakly keeps 173,000,000 - 139,199,994 = 33,800,006 (the discount and the rounding included). The patient's discount comes out of Oakly's side only.

**Owner may change** (both are data, not code): the **cut** (booking policy `caregiver_visit_share_percent`) and the **weights** (`care_package_pay_weights`). Everything else in this section is the rule. The one visible consequence for providers: with the equal default, a specialist visit on a Gold tier pays the same as a month of a carer's work, so an owner who wants a specialist visit weighted differently (it is a single visit, a carer slot is a whole month) should set that weight; it is the first thing to review before slice 5 ships.

## 9. Admin screens needed (console, separate slices)

1. **Packages catalogue**: plans (price, enabled, name), add-ons, term discounts, tasks and conditions (label, enabled, combo trigger). Audited like the service catalogue.
2. **Package orders list**: filters for unfilled slots, unpaid, ending in 7 days, renewal unpaid, visits lapsed.
3. **Order detail**: price snapshot, payment, the slot grid by month (caregiver, status, assign button for an unfilled slot), the visits list (set the date, see the matched specialist and the child booking, assign a specialist by hand when `unfilled`, mark skipped with a reason), cancel and refund action, link to child bookings.
4. **Visits queue**: all `pending_schedule` and due soon, across orders.
5. The existing **unmatched queue** and **drop-out** screens gain the order code and slot label.

## 10. API list

Slice 1 (built): `GET /packages/catalogue`, `POST /packages/quote` (a POST because the selection is a list; it is a pure read, no side effects, like `/booking/preview`). Both need a logged-in app user, like `GET /booking/services`.

Slice 3 (built, [SOP](../sop/2026-11-30-care-package-orders.md)): patient `POST /packages/orders`, `GET /packages/orders`, `GET /packages/orders/{id}`, `POST /packages/orders/{id}/payment-link`, `POST /packages/orders/{id}/verify-payment` (the reconcile call), admin `GET /admin/packages/orders[/{id}]` (`bookings.read`).

Slice 5 (built, [SOP](../sop/2026-12-01-care-package-visits.md)): patient `GET /packages/orders/{id}/visits`; admin `GET /admin/packages/visits` (`bookings.read`), `PUT /admin/packages/visits/{id}` (`bookings.dispatch`: sets the date, creates and dispatches the child), `POST /admin/packages/visits/{id}/skip` (`bookings.cancel`); a provider is assigned with the existing booking assign action.

Slice 2 (built, [SOP](../sop/2026-12-01-care-package-catalogue-admin.md)): admin `GET /admin/packages/catalogue`, `PUT /admin/packages/plans/{id}`, `/addons/{code}`, `/discounts`, `/tasks/{code}`, `/conditions/{code}`, `/pay-weights`, `POST /admin/packages/pay-weights/preview` (reads `bookings.read`, writes `pricing.write`).

Slice 7 (built, [SOP](../sop/2026-12-01-care-package-renewal.md)): `POST /packages/orders` takes an optional `renews_order_id` (instead of the planned `POST /packages/orders/{id}/renewal`), order responses carry `renews_order_id`, `renewal_of`, `renewal`, `renewal_opens_on`; admin list filters `is_renewal`, `ends_within_days`.

Slice 8 (built, [SOP](../sop/2026-12-01-care-package-cancel.md)): patient `GET /packages/orders/{id}/cancellation-preview`, `POST /packages/orders/{id}/cancel`; admin `GET`/`POST /admin/packages/orders/{id}/cancellation-preview|cancel`.

Planned: admin `POST /admin/packages/orders/{id}/slots/{slot_id}/assign`; caregiver: child booking payloads gain `package: {order_code, month_index, months_total, provider_kind, term_start}`.

Config (Settings, env): `CARE_PACKAGE_VIP_WHATSAPP` (slice 1), `CARE_PACKAGE_MAX_TERM_MONTHS` = 12 (slice 1), `CARE_PACKAGE_MIXED_NO_CONDITION_FAMILY` = `nurse` (slice 1); later `CARE_PACKAGE_RENEWAL_LEAD_DAYS` = 7 (built), `CARE_PACKAGE_PAYMENT_WINDOW_HOURS`, `CARE_PACKAGE_STAFFING_GRACE_DAYS`.

## 11. Failure modes

| Situation | Behaviour (default; owner questions marked) |
|---|---|
| A slot is never filled | Unmatched queue; the admin widens the radius / assigns by hand. If a slot of month 1 is still unfilled `STAFFING_GRACE_DAYS` (3) after `starts_on`, an alert goes to the admin queue. **Money**: the term **end date is extended** by the unstaffed days (no money moves); if it is still unfilled after 14 days the patient may cancel the order for a pro-rated refund of that slot (open question 6) |
| Caregiver drops out mid-month | Existing drop-out flow on that month's child; slot `replacing`; patient notified by the existing events. Pay is **not** pro-rated in v1: the month's earning goes to whoever completes the child booking (open question 7) |
| Caregiver leaves for good during a long term | Next month's pre-assignment finds them gone -> normal dispatch for that month |
| Patient pays twice / webhook arrives late / paid after expiry | Same handling as bookings: settlement is idempotent under the order row lock; money received for an expired order goes to the refund queue (`refund_required`) |
| Patient cancels before `starts_on` | Full refund (through the existing refunds module) |
| Patient cancels mid-term | A month whose start date has passed is **consumed** (no partial-month refund). Refund = `total_paid - consumed_months x monthly_list_price` (floor 0): the upfront discount is clawed back from the unused months, never from consumed ones. Example: Nurses Gold, 6 months paid 173,000,000; cancel in month 3 (3 consumed): refund 173,000,000 - 3 x 29,000,000 = 86,000,000. Future children and visits are voided; the consumed month's caregiver is still paid (open question 5) |
| A specialist visit has no taker (no approved caregiver with the skill in range) | `unfilled`, unmatched queue, admin assigns manually or widens the radius; still unfilled at month end -> `lapsed` and an admin alert. Money: none automatic; Finance may credit or extend (open question 19) |
| A specialist cancels or drops out of a visit | Existing drop-out flow on the visit's child booking; the visit shows `dispatching` again |
| Refund after a visit lapsed | Manual, admin decision; the order page shows the lapsed visit. No automatic credit |
| Add-on or plan price edited after purchase | No effect: the order stores its snapshot; renewals use the new price |
| A plan is disabled | Existing orders continue; no new orders; a renewal of a disabled plan is blocked with a clear message and the admin contacts the patient |
| Same caregiver appears twice in one order | Prevented by the candidate filter (section 7) and a unique (order, month, caregiver) check on assignment |

## 12. Migration plan and build order

Migrations: slice 1 is `0038_care_package_catalogue` (five tables, seeded, downgrade drops them). Medications (`0036`) and consent (`0037`) have merged; `0038` points at `0037_fallguard_consent`, the single head on `oakly/develop` today, and **the lead re-points `down_revision` if another migration merges first**. No test names `0038` as THE head: they assert `down_revision` and `len(get_heads()) == 1`. Later migrations: slice 3 (orders), slice 4 (slots + `bookings.package_slot_id`), slice 5 (visits), numbered at merge time.

| # | Slice | Contents | Size | Money? |
|---|---|---|---|---|
| 1 | Catalogue + selection + pricing + read endpoints | this PR | M (about 1,200 lines with tests) | prices only, no payment |
| 2 | Admin catalogue edit | plans, add-ons, discounts, tasks, conditions: audited GET/PUT | S | yes (price edit), own PR |
| 3 | Orders and payment (**built**, see the SOP) | `POST /packages/orders`, pay-link, settlement, expiry, order reads; no staffing. Also **creates `care_package_pay_weights` (kind, weight, default 1.0 each, audited admin edit) and snapshots the cut and weights into the order (`pay_terms`) with each slot's and visit's `provider_pay_kobo` computed at creation** (section 8) | L | **yes**, own PR |
| 4a-pre | Recurring child bookings (section 7a): `bookings.recurrence`, `booking_visit_days`, day-aware visit actions, attendance-based hold, matching by daily window | M to L | no (touches caregiver app visit flow) |
| 4a | Staffing: children and dispatch | create month-1 slots and children on payment, offer text, same-order exclusion, slot sync hooks | L | no |
| 4b | Staffing: admin and drop-out | admin unmatched labels, manual assign, drop-out guard, refund guard | M | touches refunds, own review |
| 5 | Specialist visits | `care_package_visits`, child booking per visit via dispatch, admin sets the date and assigns manually, patient read. **Depends on the `specialists` session** (types enabled, catalogue rows) and the pay rule of section 8 (already decided) | M to L | credits earnings (existing machinery) |
| 6 | Monthly rollover and provider pay | month k+1 children, pre-assignment, crediting each child's `provider_pay_kobo` through the existing earnings code (`visit_share_percent = 100` snapshot), short-visit rule exemption for month-long children | M | **yes** |
| 7 | Renewal (**built**, see the SOP) | renewal order and pay-link, notices, expiry | M | **yes** |
| 8 | Cancel and refund (**built**, see the SOP) | patient/admin cancel, refund of the unused months, void children | M | **yes** |
| A | Patient app | questionnaire (tasks, conditions, no provider category), tiers, term/add-ons, checkout, My package | L (monorepo, several PRs) | |
| B | Admin console | screens in section 9 | L | |
| C | Caregiver app | slot offer card, package badge, term label | S | |

Slices 1 and 2 do not depend on the open questions. Slice 3 depends on 1 and 5 on 3. **Slice 4 proceeds on the default weekday schedule** (question 1) but needs the recurring-booking extension of section 7a first (new slice 4a-pre, M to L, touches the caregiver app's visit actions). Provider pay is decided (section 8). Slices 7 and 8 still need owner decisions (questions 5 and 10 to 14 in section 14).

## 13. How slice 1 is tested

Selection: every family outcome, every one of the twelve triggers, both mixed-no-condition settings, `condition_alone_promotes_to_combo` on and off, duplicates, unknown codes, empty lists. Pricing: each tier of each family, each add-on, discount boundaries at 1, 2, 3, 5, 6, 8, 9, 12, discount capped at subtotal, type refusals. Catalogue: migration seed matches the PDF exactly (9 prices, 24 tasks, 33 conditions, 12 triggers, the discounts, add-ons), constraints, endpoints (auth, shape, ordering, disabled rows hidden, error codes). FE guide payloads are captured from the running app (`scripts/capture_care_package_quote.py`).

## 14. Open questions, with the default chosen

| # | Question | Default built or assumed | Who decides / when |
|---|---|---|---|
| 1 | **What does "2 carers" deliver in a month?** The PDF gives no hours | **Owner's default (2026-11-30): one 4-hour visit on each weekday (Monday to Friday) of a 30-day term, about 22 visit days, per carer or nurse slot**, config (`CARE_PACKAGE_SLOT_PATTERN`) and per-plan/kind overridable, exposed as `schedule_confirmed: false` until the owner flips it; one recurring child booking per slot per month needs the small extension in section 7a | **Owner confirms** (not a blocker: staffing proceeds on the placeholder) |
| 2 | Mixed carer + nurse tasks with no special condition | Nurse family (rule `mixed_without_condition = nurse`, config) | Owner may flip to `combo` |
| 3 | Is a special condition on a single-category selection enough for Combo? | No (PDF: Combo "must involve both") | Owner |
| 4 | "2 visits" (Nurses Premium) and "2 visits each" (Combo Premium) | Nurses Premium: one nutritionist + one physiotherapist per month; Combo Premium literally two of each (4 visits per month) | Owner confirms |
| 5 | Mid-term cancellation | Consumed months are not refunded; the upfront discount is clawed back from unused months (section 11) | Owner, before slice 8 |
| 6 | A slot unfilled after the term starts | Extend the end date; refund pro-rata after 14 days. **Accepted by the owner; built 2026-12-02 for month-1 slots** (see the SOP for the counting and the formula; open: who pays a longer order's make-up) | decided |
| 7 | Replacement mid-month | The month's earning goes to whoever completes the child booking; no pro-ration | Owner, before slice 6 |
| 8 | Caregiver pay per slot | **Decided 2026-11-30: a share of the package price**, pool = price x (1 - platform cut), split by per-kind weights (default 1.0 each), floor each share, remainder to the platform (section 8). The cut and the weights are the owner's to change | decided |
| 9 | Discount: flat per order or per month? | Flat once per order, includes add-ons | Owner |
| 10 | "Real price determined at checkout" for Combo | Same catalogue price, re-priced and snapshotted by the server at order creation; the quote flags it | Owner (if the price is meant to depend on something else, say what) |
| 11 | Dietitian vs nutritionist | **Decided 2026-11-30: one provider type, `nutritionist`, label "Nutritionist / Dietitian"** | decided |
| 12 | Either/or visits (Gold): who chooses and when | The patient at checkout; the quote lists `choices_required` | Owner |
| 13 | Nurse-visit add-on on Nurses/Combo families | Not offered (carer family only); editable data | Owner |
| 14 | Terms | 1 to 12 months, any integer; the app suggests 1, 3, 6, 9, 12 (`CARE_PACKAGE_MAX_TERM_MONTHS`) | Owner |
| 15 | "Medication reminder" is a listed carer task | Kept as a label; no reminders are built (owner, 2026-11-30) | decided |
| 16 | VIP subscription | A contact block only, no plan, no order | decided |
| 17 | Pay per specialist visit | **Decided 2026-11-30: same rule as slots** (a unit of the month's pool by weight); add-on visits are paid the add-on price x (1 - cut) in full (section 8) | decided |
| 18 | Who sets a specialist visit's date, and when in the month | An admin sets it after speaking to the patient; dispatch starts only once a date exists. Patient date requests come later with the app | Owner / lead |
| 19 | A specialist visit nobody accepted | Admin assigns manually; `lapsed` at month end with an alert; no automatic credit | Owner, before slice 5 |

## 15. What the owner must decide first

1. **Review the default weights** (all 1.0): confirm an equal split across providers and specialist visits is what they want (section 8). Pay itself is decided.
2. **Confirm what a slot delivers** (question 1): the default is one 4-hour visit on each weekday of a 30-day term (about 22 days, N773 an hour for a Carers Basic carer); the owner flips `CARE_PACKAGE_SLOT_SCHEDULE_CONFIRMED` when the figure is final. Not blocking.
3. Confirm the readings in questions 2, 4 and 9 (they change prices shown).


## 16. What this design needs from the `specialists` session

This design depends on that session and does not duplicate it. What slices 4 to 6 need, so it can be checked against what that session delivers:

| Need | Detail | Used by |
|---|---|---|
| The four provider types approvable and matchable end to end | `nurse`, `doctor`, `physiotherapist`, `nutritionist` (one type for dietitian and nutritionist) with onboarding documents per role, approval, and `find_candidates` offering visits to approved caregivers holding the skill | slice 5 |
| **Service catalogue rows, enabled and priced** | `doctor`, `physiotherapist`, `nutritionist` and `nurse`, each `enabled` with a usable multiplier, default visit **60 minutes** (`min_minutes = step_minutes = 60` is fine; package visits are created by the service, not through the booking API, so the catalogue's validation is not applied, but the **display name and duration** are read for the offer text and the child booking's `duration_minutes`) | slice 5 |
| **Earning rate per specialist visit** | **Not needed from that session any more.** Pay follows section 8: a child booking's `service_fee_kobo` is its share of the package price and its `earnings_terms` snapshot says `visit_share_percent = 100`, so the existing earnings code pays it. That session must not add a specialist-specific rate that the earnings code would apply to package visits | slice 5 |
| Caregiver app: a specialist sees only the visits of their type, with an offer card that can say it belongs to a package | small, the offer text comes from this design (`package_visit_id` on the booking payload) | slice 5 / app C |
| Admin: assign-by-hand works for these types | the existing assign action must accept a caregiver whose skill matches the booking's service type | slice 4b/5 |

Nothing in slice 1 depends on any of this: the quote only reads the catalogue and prices.

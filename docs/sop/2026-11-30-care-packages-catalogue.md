# SOP: care packages, slice 1: the catalogue, family selection, package pricing and the quote endpoints

| | |
|---|---|
| **What shipped** | Five seeded catalogue tables (migration `0038`), a pure `select_family`, a pure `price_package`, `GET /packages/catalogue` and `POST /packages/quote` for the patient app. **Read-only: no order, payment, staffing, visit or renewal.** The whole feature is designed in [the design document](../plans/2026-11-30-care-packages.md), which also lists the later slices. |
| **Branch / PR** | `feature/care-packages-catalogue`, PR against `develop` (not merged). `0038` points at `0037_fallguard_consent`, the single head on develop when last updated; **the lead re-points `down_revision` if another migration merges first**. |
| **Owner inputs** | `Care-Services-Document.pdf` (3 pages), and, 2026-11-30, verbally: prices are per month; add-ons are a monthly doctor visit N50,000 and a monthly nurse visit N30,000; build exactly as the PDF says. |

## Why
The owner replaced "pick a provider category and hours" with monthly packages (Carers, Nurses, Combo, each Basic / Gold / Premium), upfront-term discounts and add-ons. Before anything can be sold, the catalogue, the rule that picks the family from what the patient ticks, and the price maths must exist, be data-driven, and be right to the kobo.

## How (decisions)
| Decision | Why / alternative rejected |
|---|---|
| **Everything the owner may change is a table row**, seeded by the migration: plans, add-ons, discount tiers, the 24 tasks, the 33 conditions (with the twelve combo triggers) | Same pattern as `service_catalog`. Admin edit endpoints are slice 2 so that a price-editing PR is reviewed on its own |
| **Selection and pricing are pure modules** (`care_package_selection.py`, `care_package_pricing.py`) taking plain data | Exhaustively testable without a database; the order slice will call the same functions the quote does, so the quote and the checkout cannot drift |
| **PDF ambiguities become named rules**: `mixed_without_condition` (default `nurse`, config `CARE_PACKAGE_MIXED_NO_CONDITION_FAMILY`), `condition_alone_promotes_to_combo` (default off) | The PDF gives the Combo only to mixed selections with a special condition; without one it says "skip". Nurses can do personal care, so Nurses is the covering and cheaper default. Rejected: refusing the selection, or silently choosing Combo |
| **Discount is a flat amount per order, once, including add-ons**; the largest tier not above the term applies; capped at the subtotal | PDF: "N5,000 for three months upfront payments". Rejected: per-month discount (not what is written). Open question 9 in the design |
| **Add-ons are monthly and multiply with the term**; the nurse-visit add-on is offered to the Carers family only (data: `families`) | A nurse visit on top of two nurses is meaningless; editable |
| **Terms 1 to 12 months, any whole number** (`CARE_PACKAGE_MAX_TERM_MONTHS`) | The PDF names 3, 6 and 9+ only; the app suggests those |
| **`POST /packages/quote`, not GET**, returns every enabled tier priced plus `selected` for the chosen tier | The selection is a list; one call serves both the tier screen and the confirm screen. Pure read |
| **Both endpoints need a signed-in app user** | Like `GET /booking/services` |
| **Conditions carry no combo flag in the catalogue response**; the server decides | The app must not re-implement the rule |
| **VIP is a config block, not a plan**: `CARE_PACKAGE_VIP_WHATSAPP` (`+353830266153`) | PDF: contact on WhatsApp; the number may change |
| **Combo quote returns `final_price_at_checkout: true`** | PDF: "the real price will be determined at checkout". Today the number is the catalogue price; the order slice recomputes and snapshots it |
| **The schedule is the owner's default, still provisional** (2026-11-30, updated by [care-package-slot-schedule](2026-11-30-care-package-slot-schedule.md)): each carer or nurse slot is one 4-hour visit on each weekday (Monday to Friday) of a 30-day term, about 22 visit days. Config `CARE_PACKAGE_SLOT_VISIT_MINUTES` (240), `CARE_PACKAGE_SLOT_VISIT_DAYS` (30, the term in days), `CARE_PACKAGE_SLOT_PATTERN` (`weekdays` or `daily`), per-plan/kind override via `visit_minutes` / `visit_days` in `provider_slots`; `CARE_PACKAGE_SLOT_SCHEDULE_CONFIRMED` (false) is returned as `schedule_confirmed` so the apps show the hours as provisional | The PDF gives no hours. Slice 1 only exposes the numbers (`providers[].visit_minutes`, `visit_pattern`, `visit_days_per_month`); the recurring visits that carry them are built (see the recurring-visits SOP) |
| **Combo Premium "2 visits each" is two nutritionist + two physiotherapist visits a month; Nurses Premium "(2 visits)" is one of each** | Literal readings; flagged as open question 4 |
| **Dietitian and nutritionist are one provider type, `nutritionist`** (label "Nutritionist / Dietitian"), and every visit kind (`nutritionist`, `physiotherapist`, `doctor`, `nurse`) is a platform service type | Owner decision 2026-11-30: specialists are platform providers, each visit a child booking matched by dispatch (design sections 3.4, 7, 16). So Carers Gold is "nutritionist OR physiotherapist" and Combo Gold is one nutritionist visit with no choice. The catalogue response carries `visit_kinds` (kind, label) |

## What's involved
| Path | Change |
|---|---|
| `app/alembic/versions/0038_care_package_catalogue.py` | creates and seeds the five tables; downgrade drops them |
| `app/db/models/care_package.py` | `CarePackagePlan`, `...Addon`, `...TermDiscount`, `...Task`, `...Condition` (check constraints; `updated_by` -> `admin_users` SET NULL) |
| `app/services/care_package_selection.py`, `care_package_pricing.py` (new, pure) | `select_family`, `SelectionRules`, `price_package`, `discount_for_term` |
| `app/services/care_packages.py` (new) | loads rows, `catalogue()`, `quote()`, plan summaries, the VIP block |
| `app/api/v1/endpoints/packages.py`, `app/schemas/care_package.py`, `app/api/v1/api.py` | the two routes under `/api/v1/packages` |
| `app/core/config.py` | seven `CARE_PACKAGE_*` settings (VIP number, max term, mixed rule, and the four schedule settings: minutes, term days, pattern, confirmed) |
| `app/tests/conftest.py` | restores the five seeded tables after each test's TRUNCATE (like the service catalogue and care-plan templates) |
| `app/tests/test_care_package_{selection,pricing,catalogue}.py` | 163 tests |
| `scripts/capture_care_package_quote.py`, `docs/fe-captures/patient-care-packages/`, `docs/fe-integration-guide-patient-care-packages.md`, `.github/workflows/ci.yml` | live captures, the FE guide, and its `--check` line in CI |

## Verification
| Check | Result |
|---|---|
| Unit tests | selection (every outcome, all twelve triggers, both rule flags, hygiene, errors) and pricing (all nine plans, discount boundaries 1/2/3/4/5/6/7/8/9/10/11/12 and 24/100, add-ons, the design's worked examples, refusals of floats, bools and bad terms) pass |
| Catalogue and endpoints | seed equals the PDF (nine prices, slots, visits, add-ons, discounts, 12 + 12 tasks, 33 conditions, twelve triggers), DB constraints, migration round trip on a scratch Postgres (up, seed counts, down, up), single head, auth, shapes, ordering, disabled rows hidden, all error codes; `test_app_tokens` and `test_admin_rbac` still pass |
| Live | `scripts/capture_care_package_quote.py` against a running API on a scratch Postgres: 21 captures; the FE guide is rendered from them and `render_fe_guide --check` is green |
| CI | the full suite runs on the PR, not locally |

## Operate / roll back
* Nothing is sold yet, so nothing depends on the tables. Roll back: `alembic downgrade 0035_care_alerts` drops them; revert the commit.
* To change a price before slice 2 ships, edit the row in SQL (an audited admin endpoint comes in slice 2). The quote reads the live rows on every call.
* Change the VIP number with `CARE_PACKAGE_VIP_WHATSAPP`; flip the mixed-selection rule with `CARE_PACKAGE_MIXED_NO_CONDITION_FAMILY=combo`.

## Follow-ups
* Slice 2: admin catalogue edit. Slice 3: orders and payment. Then staffing, visits, rollover and caregiver pay, renewal, cancel/refund (design section 12).
* **Owner decisions** (design section 15): what a package slot delivers per day (before staffing), and confirm the readings behind open questions 2, 4 and 9 and the default pay weights. **Provider pay is decided (2026-11-30): a share of the package price, pool = price x (1 - the existing platform cut), per-kind weights default 1.0, floor each share, remainder to the platform, add-on visits paid the add-on price x (1 - cut) in full ([design section 8](../plans/2026-11-30-care-packages.md)); built in the orders slice, not here.**
* `package_unavailable` is covered by tests only (needs an admin edit to capture live).

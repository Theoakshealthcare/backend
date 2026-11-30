# SOP: the default monthly schedule of a care-package slot (weekdays, 4 hours, 30-day term)

| | |
|---|---|
| **What shipped** | The owner's default schedule for ONE carer or nurse slot of a package: one visit of 4 hours on each **weekday (Monday to Friday)** of a **30-day term**, about **22 visit days and 88 hours**. It replaces the placeholder of a 4-hour visit every day for 30 days. PR: branch `fix/care-package-slot-schedule` (PR number in the checklist note when opened) |
| **Why** | The placeholder paid a Carers Basic carer N68,000 (170,000 x 80% / 2 slots) for 120 hours, about N567 an hour. The owner's weekday schedule is 88 hours, about N773 an hour (170,000 x 80% / 2 / 88). Pay itself is unchanged (a share of the package price, design section 8); only the hours it is spread over changed |
| **Status** | Backend tested on a scratch Postgres; no migration; nothing deployed. `CARE_PACKAGE_SLOT_SCHEDULE_CONFIRMED` stays **false**: the owner flips it when the figure is final |

## How
| Decision | Why |
|---|---|
| New setting `CARE_PACKAGE_SLOT_PATTERN`: `weekdays` (default) or `daily`, validated as a `Literal`, so a typo fails at boot | Everything stays configurable; the two values are exactly the recurrence patterns `app/services/visit_days.py` already expands (`weekdays` with days 0 to 4, `daily`) |
| `CARE_PACKAGE_SLOT_VISIT_DAYS` (30) is now the **term in calendar days** the pattern runs over, `CARE_PACKAGE_SLOT_VISIT_MINUTES` (240) is unchanged | Keeps both existing settings; a plan's `provider_slots` entry may still override `visit_minutes` or `visit_days` (now also a term in days) per provider kind |
| `care_packages.slot_recurrence(slot, start_date, start_local, tz)` builds the recipe that `visit_days.expand` / `recurring_visits` read | The staffing slice needs one source for "what does a slot's month look like"; the catalogue number is derived from the same recipe, so the advertised count cannot drift from what runs |
| `visit_days_per_month` in the catalogue and quote is the day count the recipe gives from a **Monday** start (22). A real start date can give fewer (a Saturday start gives 20) | The owner's figure is 22; the actual start date is only known at order time, and the recipe is what runs |
| `visit_pattern` is a new field on every provider in the catalogue and the quote | The apps must not hard-code "weekdays" (the owner can switch to `daily` with no release) |
| Rejected: a per-plan pattern override | Nobody asked for it; the setting is global, the plan override can follow when needed |

## What's involved
| Area | Where |
|---|---|
| Settings | `app/core/config.py` (`CARE_PACKAGE_SLOT_PATTERN`), `.env.example` and `deploy/env.example` (kept in step by `app/tests/test_staging_env_example.py`) |
| Service | `app/services/care_packages.py` (`slot_minutes`, `slot_term_days`, `slot_recurrence`, `slot_visit_days`, `slot_out`) |
| Schema | `app/schemas/care_package.py` (`ProviderSlotOut.visit_pattern`) |
| Tests | `app/tests/test_care_package_catalogue.py` (default schedule, N773 an hour, pattern switch, bad value refused, recipe read by `visit_days.expand`, Saturday start, daily, config + per-kind override) |
| Docs | design doc section 7, the slice 1 SOP, the patient care-packages FE guide and its re-captured bodies (`docs/fe-captures/patient-care-packages/`) |

## Verification
`app/tests/test_care_package_catalogue.py`, `test_staging_env_example.py` and `test_settings_env_file.py` pass on a scratch Postgres. The catalogue and quote captures were re-recorded against the running API and `render_fe_guide --check` is clean. Not run on staging, not run from the apps.

## Operate / roll back
Set `CARE_PACKAGE_SLOT_PATTERN=daily` to get every day (`visit_days_per_month` 30). Set `CARE_PACKAGE_SLOT_SCHEDULE_CONFIRMED=true` when the owner confirms. Roll back by reverting the PR: no migration, no stored data depends on it (no order exists yet; when slice 3 snapshots an order it will not snapshot this schedule, staffing reads it live).

## Follow-ups
- Staffing (slice 4) must call `care_packages.slot_recurrence` for each slot's child booking, with a real start date.
- The owner flips `CARE_PACKAGE_SLOT_SCHEDULE_CONFIRMED` when the figure is final.

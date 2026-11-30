# FE integration guide: care packages, catalogue and quote (patient app)

| | |
|---|---|
| **Backend work package** | branch `feature/care-packages-catalogue`, migration `0038`, slice 1 of care packages; [design](plans/2026-11-30-care-packages.md), [SOP](sop/2026-11-30-care-packages-catalogue.md) |
| **Audience** | `apps/patient` (questionnaire, package screen). The admin console and caregiver app are not touched by this slice |
| **Base URL** | every path starts with `/api/v1`; both endpoints need `Authorization: Bearer <access token>` of a signed-in app user |
| **Source of truth** | Every body below is copied from a capture in [`docs/fe-captures/patient-care-packages/`](fe-captures/patient-care-packages/), written by `scripts/capture_care_package_quote.py` against the running API (Postgres, the migration's seed). `render_fe_guide --check` in CI fails if this file drifts from the captures. Long bodies are trimmed with `first=` / `keys=` and say so |

## 1. What this is, in the app's terms

The owner's *Care Services Document* replaces "pick a provider category and hours" with **packages**: a monthly plan in one of three families (Carers, Nurses, Combo of both), each in Basic / Gold / Premium, optionally paid for several months upfront with a discount, plus monthly add-ons (a doctor visit, a nurse visit).

**The patient never chooses the family.** They tick tasks (12 carer tasks, 12 nurse tasks) and, optionally, conditions; the **server** decides the family and returns it. Remove the old "which kind of caregiver" step (the PDF's step 8).

**The two calls in this guide are read-only.** Buying a package (the order and its payment) is a separate guide: [care packages, orders and payment](fe-integration-guide-patient-care-package-orders.md). Build the questionnaire result and the package/price screen against these two calls, then the checkout against the order calls.

| Call | Use it for |
|---|---|
| `GET /packages/catalogue` | The task lists, the condition chips, the add-ons, the discount tiers, the three families with their tiers, and the VIP WhatsApp contact. Fetch once per session |
| `POST /packages/quote` | After the questionnaire (and again when the patient changes tier, term or add-ons): which family, and the price of every tier. It changes nothing (POST only because the selection is a list) |

## 2. `GET /packages/catalogue`

No request body. Response **200**, in parts (each part below is a top-level key of the one response). `families` is trimmed to the first family; the other two have the same shape:

<!-- capture: 001-catalogue.json response.body path=families first=1 -->
```json
[
  {
    "family": "carer",
    "display_name": "Carers",
    "plans": [
      {
        "tier": "basic",
        "display_name": "Carers Basic",
        "monthly_price_kobo": 17000000,
        "providers": [
          {
            "kind": "carer",
            "count": 2,
            "visit_minutes": 240,
            "visit_pattern": "weekdays",
            "visit_days_per_month": 22
          }
        ],
        "monthly_visits": [],
        "summary": "2 carers"
      },
      {
        "tier": "gold",
        "display_name": "Carers Gold",
        "monthly_price_kobo": 22000000,
        "providers": [
          {
            "kind": "carer",
            "count": 2,
            "visit_minutes": 240,
            "visit_pattern": "weekdays",
            "visit_days_per_month": 22
          }
        ],
        "monthly_visits": [
          {
            "kinds": [
              "nutritionist",
              "physiotherapist"
            ],
            "count": 1,
            "choose_one": true
          }
        ],
        "summary": "2 carers + 1 nutritionist/dietitian or physiotherapist visit a month"
      },
      {
        "tier": "premium",
        "display_name": "Carers Premium",
        "monthly_price_kobo": 27000000,
        "providers": [
          {
            "kind": "carer",
            "count": 2,
            "visit_minutes": 240,
            "visit_pattern": "weekdays",
            "visit_days_per_month": 22
          }
        ],
        "monthly_visits": [
          {
            "kinds": [
              "nutritionist"
            ],
            "count": 1,
            "choose_one": false
          },
          {
            "kinds": [
              "physiotherapist"
            ],
            "count": 1,
            "choose_one": false
          }
        ],
        "summary": "2 carers + 1 nutritionist/dietitian visit + 1 physiotherapist visit a month"
      }
    ]
  }
]
```

<!-- capture: 001-catalogue.json response.body path=addons -->
```json
[
  {
    "code": "doctor_visit",
    "display_name": "Monthly doctor visit",
    "monthly_price_kobo": 5000000,
    "families": [
      "carer",
      "nurse",
      "combo"
    ]
  },
  {
    "code": "nurse_visit",
    "display_name": "Monthly nurse visit",
    "monthly_price_kobo": 3000000,
    "families": [
      "carer"
    ]
  }
]
```

<!-- capture: 001-catalogue.json response.body path=term_discounts -->
```json
[
  {
    "min_months": 3,
    "discount_kobo": 500000
  },
  {
    "min_months": 6,
    "discount_kobo": 1000000
  },
  {
    "min_months": 9,
    "discount_kobo": 1500000
  }
]
```

<!-- capture: 001-catalogue.json response.body path=visit_kinds -->
```json
[
  {
    "kind": "nutritionist",
    "label": "Nutritionist / Dietitian"
  },
  {
    "kind": "physiotherapist",
    "label": "Physiotherapist"
  },
  {
    "kind": "doctor",
    "label": "Doctor"
  },
  {
    "kind": "nurse",
    "label": "Nurse"
  }
]
```

<!-- capture: 001-catalogue.json response.body path=schedule_confirmed -->
```json
false
```

<!-- capture: 001-catalogue.json response.body path=vip -->
```json
{
  "display_name": "Custom VIP subscription",
  "whatsapp_number": "+353830266153",
  "whatsapp_url": "https://wa.me/353830266153"
}
```

The task and condition lists are trimmed to two items here; the real lists have 12 carer tasks, 12 nurse tasks and 33 conditions:

<!-- capture: 001-catalogue.json response.body path=tasks.carer first=2 -->
```json
[
  {
    "code": "bathing_grooming",
    "label": "Bathing and grooming assistance"
  },
  {
    "code": "toileting",
    "label": "Toileting"
  }
]
```

<!-- capture: 001-catalogue.json response.body path=conditions first=2 -->
```json
[
  {
    "code": "diabetes",
    "label": "Diabetes"
  },
  {
    "code": "hypertension",
    "label": "Hypertension"
  }
]
```

`tasks.nurse` has the same shape as `tasks.carer`; `max_term_months` is a top-level integer (`12`).

**The schedule is the owner's default and is still PROVISIONAL.** The PDF does not say how many hours a carer or nurse works; the owner's default is **one visit of `visit_minutes` (240, four hours) on each weekday (`visit_pattern` is `weekdays`, Monday to Friday) of a 30-day term, `visit_days_per_month` (22) visit days**. `visit_pattern` can also be `daily` (every day; then `visit_days_per_month` is 30). The top-level `schedule_confirmed` is `false` (it is also in every quote response) until the owner confirms. While it is `false`: show the hours as provisional ("about 4 hours a weekday, to be confirmed"), never as a promise, and take every number and the pattern from these fields, do not hard-code them: they are configurable and a plan can override them for one provider kind without an app release. When `schedule_confirmed` becomes `true` the numbers are final.

Without a token: **401**.

<!-- capture: 002-catalogue-no-token.json response.body -->
```json
{
  "detail": "Not authenticated"
}
```

## 3. `POST /packages/quote`

Request fields: `task_codes` (codes from `tasks`; required), `condition_codes` (from `conditions`; leave empty or omit when the patient skips the step), `term_months` (whole number 1 to `max_term_months`, default 1), `addon_codes` (from `addons`), `tier` (`basic` / `gold` / `premium`; optional). Unknown fields are refused.

### 3.1 Only carer tasks: the Carers family, all three tiers priced

Request (no `tier`, so `selected` is `null` and every tier is in `options`):

<!-- capture: 003-quote-carer-only.json request.body -->
```json
{
  "task_codes": [
    "bathing_grooming",
    "companionship",
    "laundry"
  ]
}
```

Response **200**, in two parts. The scalar fields:

<!-- capture: 003-quote-carer-only.json response.body keys=family,family_display_name,selection_rule,selection_message,carer_task_codes,nurse_task_codes,trigger_conditions,term_months,addons,selected,choices_required,schedule_confirmed,final_price_at_checkout -->
```json
{
  "family": "carer",
  "family_display_name": "Carers",
  "selection_rule": "carer_only",
  "selection_message": "The tasks you chose are done by carers, so we matched you with the Carers package.",
  "carer_task_codes": [
    "bathing_grooming",
    "companionship",
    "laundry"
  ],
  "nurse_task_codes": [],
  "trigger_conditions": [],
  "term_months": 1,
  "addons": [],
  "selected": null,
  "choices_required": [],
  "schedule_confirmed": false,
  "final_price_at_checkout": false
}
```

and `options` (trimmed to the first entry; there is one per enabled tier, in the order basic, gold, premium):

<!-- capture: 003-quote-carer-only.json response.body path=options first=1 -->
```json
[
  {
    "plan": {
      "tier": "basic",
      "display_name": "Carers Basic",
      "monthly_price_kobo": 17000000,
      "providers": [
        {
          "kind": "carer",
          "count": 2,
          "visit_minutes": 240,
          "visit_pattern": "weekdays",
          "visit_days_per_month": 22
        }
      ],
      "monthly_visits": [],
      "summary": "2 carers"
    },
    "price": {
      "term_months": 1,
      "monthly_package_kobo": 17000000,
      "monthly_addons_kobo": 0,
      "monthly_total_kobo": 17000000,
      "subtotal_kobo": 17000000,
      "discount_kobo": 0,
      "total_kobo": 17000000
    }
  }
]
```

### 3.2 Only nurse tasks, with a tier chosen

<!-- capture: 004-quote-nurse-only.json request.body -->
```json
{
  "task_codes": [
    "wound_dressing",
    "vital_signs"
  ],
  "tier": "gold",
  "term_months": 1
}
```

`selected` is now the Gold option; `options` still lists all three (not shown):

<!-- capture: 004-quote-nurse-only.json response.body keys=family,selection_rule,selected,choices_required,final_price_at_checkout -->
```json
{
  "family": "nurse",
  "selection_rule": "nurse_only",
  "selected": {
    "plan": {
      "tier": "gold",
      "display_name": "Nurses Gold",
      "monthly_price_kobo": 29000000,
      "providers": [
        {
          "kind": "nurse",
          "count": 2,
          "visit_minutes": 240,
          "visit_pattern": "weekdays",
          "visit_days_per_month": 22
        }
      ],
      "monthly_visits": [
        {
          "kinds": [
            "nutritionist",
            "physiotherapist"
          ],
          "count": 1,
          "choose_one": true
        }
      ],
      "summary": "2 nurses + 1 nutritionist/dietitian or physiotherapist visit a month"
    },
    "price": {
      "term_months": 1,
      "monthly_package_kobo": 29000000,
      "monthly_addons_kobo": 0,
      "monthly_total_kobo": 29000000,
      "subtotal_kobo": 29000000,
      "discount_kobo": 0,
      "total_kobo": 29000000
    }
  },
  "choices_required": [
    {
      "kinds": [
        "nutritionist",
        "physiotherapist"
      ],
      "count": 1,
      "choose_one": true
    }
  ],
  "final_price_at_checkout": false
}
```

### 3.3 Both kinds of task and a special condition: the Combo

<!-- capture: 005-quote-combo-special-condition.json request.body -->
```json
{
  "task_codes": [
    "bathing_grooming",
    "injections_iv"
  ],
  "condition_codes": [
    "stroke",
    "diabetes"
  ],
  "tier": "gold",
  "term_months": 3
}
```

<!-- capture: 005-quote-combo-special-condition.json response.body keys=family,family_display_name,selection_rule,selection_message,carer_task_codes,nurse_task_codes,trigger_conditions,term_months,addons,choices_required,final_price_at_checkout -->
```json
{
  "family": "combo",
  "family_display_name": "Nurses and carers (Combo)",
  "selection_rule": "both_with_special_condition",
  "selection_message": "You chose tasks for both carers and nurses and a condition that needs both, so we matched you with the Combo package.",
  "carer_task_codes": [
    "bathing_grooming"
  ],
  "nurse_task_codes": [
    "injections_iv"
  ],
  "trigger_conditions": [
    "stroke"
  ],
  "term_months": 3,
  "addons": [],
  "choices_required": [],
  "final_price_at_checkout": true
}
```

`final_price_at_checkout` is **`true`** only for the Combo. The number in `price` is today's catalogue price; the order slice recomputes it on the server at checkout and that figure is binding. Show it as "Final price confirmed at checkout". `choices_required` is empty here: Combo Gold has a single nutritionist/dietitian visit, so there is nothing to choose. It is filled for the Gold tiers of Carers and Nurses (nutritionist/dietitian OR physiotherapist), see section 5.

### 3.4 Both kinds of task, no special condition

<!-- capture: 006-quote-both-no-condition.json response.body keys=family,family_display_name,selection_rule,selection_message,term_months,final_price_at_checkout -->
```json
{
  "family": "nurse",
  "family_display_name": "Nurses",
  "selection_rule": "both_no_condition_nurse",
  "selection_message": "You chose tasks for both carers and nurses. Nurses can do both, so we matched you with the Nurses package.",
  "term_months": 1,
  "final_price_at_checkout": false
}
```

The PDF offers the Combo only with a special condition, so a mixed selection without one gets the **Nurses** package (a nurse can do personal care too). **Show `selection_message` to the patient**: otherwise someone who ticked carer tasks is surprised to be offered nurses. A condition that is not one of the twelve triggers changes nothing (capture `007-quote-both-plain-condition.json`: same family, `trigger_conditions` is `[]`).

### 3.5 Term, add-ons and the discount

Carers Premium, six months, both add-ons:

<!-- capture: 008-quote-six-months-with-addons.json request.body -->
```json
{
  "task_codes": [
    "laundry"
  ],
  "tier": "premium",
  "term_months": 6,
  "addon_codes": [
    "doctor_visit",
    "nurse_visit"
  ]
}
```

<!-- capture: 008-quote-six-months-with-addons.json response.body keys=addons,selected -->
```json
{
  "addons": [
    {
      "code": "doctor_visit",
      "display_name": "Monthly doctor visit",
      "monthly_price_kobo": 5000000
    },
    {
      "code": "nurse_visit",
      "display_name": "Monthly nurse visit",
      "monthly_price_kobo": 3000000
    }
  ],
  "selected": {
    "plan": {
      "tier": "premium",
      "display_name": "Carers Premium",
      "monthly_price_kobo": 27000000,
      "providers": [
        {
          "kind": "carer",
          "count": 2,
          "visit_minutes": 240,
          "visit_pattern": "weekdays",
          "visit_days_per_month": 22
        }
      ],
      "monthly_visits": [
        {
          "kinds": [
            "nutritionist"
          ],
          "count": 1,
          "choose_one": false
        },
        {
          "kinds": [
            "physiotherapist"
          ],
          "count": 1,
          "choose_one": false
        }
      ],
      "summary": "2 carers + 1 nutritionist/dietitian visit + 1 physiotherapist visit a month"
    },
    "price": {
      "term_months": 6,
      "monthly_package_kobo": 27000000,
      "monthly_addons_kobo": 8000000,
      "monthly_total_kobo": 35000000,
      "subtotal_kobo": 210000000,
      "discount_kobo": 1000000,
      "total_kobo": 209000000
    }
  }
}
```

`total_kobo = (monthly_package_kobo + monthly_addons_kobo) x term_months - discount_kobo`, here `(27,000,000 + 8,000,000) x 6 - 1,000,000 = 209,000,000` kobo (N2,090,000). Add-ons are **monthly**, so they multiply with the term. The discount is **one flat amount per order**, taken from the whole total:

| `term_months` | `discount_kobo` | Capture |
|---|---|---|
| 1, 2 | `0` | 009 (term 2) |
| 3, 4, 5 | `500000` (N5,000) | 010 (term 3) |
| 6, 7, 8 | `1000000` (N10,000) | 008 (term 6) |
| 9 to 12 | `1500000` (N15,000) | 011 (term 9) |

Read the tiers from `term_discounts` in the catalogue (do not hard-code them): they are admin-editable later. Captures 009, 010 and 011 are the same call with `tier: "basic"` and `term_months` 2, 3 and 9; the price of the 3- and 9-month ones:

<!-- capture: 010-quote-term-3-months.json response.body path=selected.price -->
```json
{
  "term_months": 3,
  "monthly_package_kobo": 17000000,
  "monthly_addons_kobo": 0,
  "monthly_total_kobo": 17000000,
  "subtotal_kobo": 51000000,
  "discount_kobo": 500000,
  "total_kobo": 50500000
}
```

<!-- capture: 011-quote-term-9-months.json response.body path=selected.price -->
```json
{
  "term_months": 9,
  "monthly_package_kobo": 17000000,
  "monthly_addons_kobo": 0,
  "monthly_total_kobo": 17000000,
  "subtotal_kobo": 153000000,
  "discount_kobo": 1500000,
  "total_kobo": 151500000
}
```

### 3.6 Errors

All business refusals are **HTTP 422** with `detail = {code, message}`; switch on `code`, not on the message.

| `code` | When | Exact `message` (captured) |
|---|---|---|
| `no_tasks_selected` | `task_codes` is empty | `Choose at least one task.` |
| `unknown_task` | a task code not in the catalogue (or a condition code sent as a task) | `Unknown task: wizardry` |
| `unknown_condition` | a condition code not in the catalogue | `Unknown condition: gout` |
| `unknown_addon` | an add-on code not in the catalogue | `Unknown add-on: spa_day` |
| `addon_not_available` | the add-on is not offered with this family (the nurse visit is for the Carers family only) | `Monthly nurse visit is not available with this package.` |
| `tier_unavailable` | `tier` is not one of the family's enabled tiers | `The platinum tier is not available for this package.` |
| `invalid_term` | `term_months` below 1 or above `max_term_months` | `term_months must be a whole number from 1 to 12` |
| `package_unavailable` | an admin disabled every plan of the family | `This package is not available right now.` (not captured, see section 6) |

<!-- capture: 013-error-unknown-task.json response.body -->
```json
{
  "detail": {
    "code": "unknown_task",
    "message": "Unknown task: wizardry"
  }
}
```

<!-- capture: 015-error-nurse-addon-on-nurse-family.json response.body -->
```json
{
  "detail": {
    "code": "addon_not_available",
    "message": "Monthly nurse visit is not available with this package."
  }
}
```

<!-- capture: 018-error-term-13.json response.body -->
```json
{
  "detail": {
    "code": "invalid_term",
    "message": "term_months must be a whole number from 1 to 12"
  }
}
```

**Trap: a second 422 shape.** A body of the wrong type (a string where a list belongs, `"6"` for `term_months`, an unknown field) is FastAPI's standard validation error, where `detail` is a **list**, not an object:

<!-- capture: 020-error-body-validation.json response.body -->
```json
{
  "detail": [
    {
      "type": "list_type",
      "loc": [
        "body",
        "task_codes"
      ],
      "msg": "Input should be a valid list",
      "input": "laundry"
    },
    {
      "type": "int_type",
      "loc": [
        "body",
        "term_months"
      ],
      "msg": "Input should be a valid integer",
      "input": "6"
    }
  ]
}
```

Handle both: `Array.isArray(detail)` means a programming error (fix the app), an object means a message to show. `term_months` must be a JSON **integer**: `6`, not `"6"` and not `6.0`.

Without a token: **401** `{"detail": "Not authenticated"}` (capture 021).

## 4. Field-nesting traps

* **Prices are per month, in kobo.** `monthly_price_kobo` (catalogue and `plan`) is one month. `price.total_kobo` is the whole upfront payment for `term_months`. Divide by 100 to show naira; never use floats for kobo.
* **`plan` and `price` sit side by side inside each option**: `options[i].plan.monthly_price_kobo` and `options[i].price.monthly_package_kobo` are the same number; `price.total_kobo` is the one to charge.
* **`selected` is `null` (present, not absent) when no `tier` was sent**, and is an object shaped exactly like one `options` entry when it was.
* **`choices_required` is for the selected tier only** and is `[]` when no tier was sent.
* **Condition rows carry no combo flag.** The app must not re-implement the rule; send the codes and read `family`.
* **`carer_task_codes` / `nurse_task_codes`** split the patient's tasks by who does them (a Combo caregiver offer will need this later); `trigger_conditions` lists the special conditions that were found.

## 5. State, polling and UX the app must surface

There is no state to poll: both calls are pure reads. Re-call `quote` whenever the patient changes a task, condition, tier, term or add-on.

**Explicit instructions:**

1. **Show the monthly price AND the total.** A 6-month order shows the upfront total and the discount; do not present `total_kobo` as a monthly price.
2. **Show the discount line** when `discount_kobo > 0`, and use `term_discounts` to nudge ("pay 3 months upfront and save N5,000").
3. **Show `selection_message`** whenever you show a family (always safe).
4. **Combo: say the final price is confirmed at checkout** (`final_price_at_checkout`).
5. **Either/or visits (Gold tiers):** `monthly_visits[].choose_one` is `true` when the patient gets ONE of the listed specialists a month (for example "a nutritionist/dietitian or a physiotherapist"). Tell them they will choose at checkout; do not imply both. Premium tiers list each specialist as its own entry (`choose_one: false`). `kinds` are codes; show the `label` from `visit_kinds` (the PDF's dietitian and nutritionist are one provider type, "Nutritionist / Dietitian"). Each kind is also a platform provider type: these visits will be matched to real specialists, not typed in by staff.
6. **"Medication reminder" is a listed carer task label only.** No reminder alarms exist; do not promise any.
7. **Do not show the Custom VIP plan as buyable.** It is a contact: open `vip.whatsapp_url`.
8. **Specialist visits are arranged by Oakly** (matched to a specialist on the platform and scheduled for you; nothing to book in this slice). Say "Oakly will arrange your specialist visit" rather than showing a calendar.

9. **Daily hours are provisional while `schedule_confirmed` is `false`** (section 2): the price is a monthly package price, not an hourly one; do not show an hourly rate and do not promise the hours.

## 6. Verification

| Behaviour | Status |
|---|---|
| Catalogue shape, prices, tasks, conditions, add-ons, discounts, visit kinds, VIP block | verified live (capture 001) |
| The default schedule (`visit_minutes` 240, `visit_pattern` weekdays, `visit_days_per_month` 22, `schedule_confirmed` false) on the catalogue and the quote | verified live (captures 001, 003); the config overrides (per kind, and `schedule_confirmed: true`) are verified by tests only |
| 401 without a token on both endpoints | verified live (captures 002, 021) |
| Carer-only, nurse-only, both + condition, both without condition, non-trigger condition | verified live (captures 003 to 007) |
| Term, add-on and discount arithmetic, boundaries 2 / 3 / 9 | verified live (captures 008 to 011) |
| `no_tasks_selected`, `unknown_task`, `unknown_condition`, `unknown_addon`, `addon_not_available`, `tier_unavailable`, `invalid_term` | verified live (captures 012 to 019) |
| The list-shaped FastAPI 422 for a wrongly typed body | verified live (capture 020) |
| `package_unavailable` (an admin disables a whole family) | **not captured live** (needs an admin edit; the admin endpoint is slice 2); verified by `test_care_package_catalogue.py`, message copied from the code |
| Boundaries 4, 5, 7, 8, 10 to 12 months | verified by the unit tests, not captured |
| The `mixed_without_condition = combo` configuration | verified by tests only (the default, `nurse`, is what is captured) |
| Ordering and payment | see the [orders guide](fe-integration-guide-patient-care-package-orders.md) |
| Anything about staffing, visits, renewal, cancel, refund | **does not exist yet** (later slices) |

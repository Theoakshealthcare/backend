# FE integration guide: care packages, catalogue and pay-weight editing (admin console)

| | |
|---|---|
| **Backend work package** | branch `feature/care-package-catalogue-admin` (slice 2 of care packages, no migration); [design](plans/2026-11-30-care-packages.md) (sections 3.1, 8, 9, 10), [SOP](sop/2026-12-01-care-package-catalogue-admin.md). What the patient app reads from the same catalogue is [its own guide](fe-integration-guide-patient-care-packages.md) |
| **Audience** | `apps/admin`: the "Packages" catalogue screens (plans, add-ons, discounts, tasks, conditions) and the provider pay weights |
| **Base URL** | every path starts with `/api/v1/admin/packages`; every call needs `Authorization: Bearer <admin access token>` |
| **Source of truth** | Every body below is copied from a capture in [`docs/fe-captures/admin-care-package-catalogue/`](fe-captures/admin-care-package-catalogue/), written by `scripts/capture_care_package_catalogue_admin.py` against the running API and Postgres. **Paystack was a local fake**, used only to create one unpaid order (section 6). `render_fe_guide --check` in CI fails if this file drifts from the captures. Long bodies are trimmed with `first=` / `path=` / `keys=` and say so. IDs, versions and timestamps change on every capture run; the personal data is placeholder |

## 1. What this is, in the admin's terms

The catalogue the patient app sells from is data, and this is how an admin changes it. An admin can change **prices, names, on/off, order, the add-on families, the discount steps, the task and condition lists and the provider pay weights**. An admin cannot change **what a plan contains** (how many carers, which visits): that drives staffing and stays a migration. There is no create or delete: the nine plans, two add-ons, 24 tasks and 33 conditions are the PDF's; "off" is how something leaves the app.

Three rules the screens must show, in the admin's words:

* **A change reaches the next quote and the next order, never an order already sold.** An order keeps the price, the discount and the provider pay shares it was sold with. Say so in every confirm dialog for a price, a discount or a weight.
* **Money edits need a reason** (3 characters or more), kept in the audit log. Task and condition edits take an optional reason.
* **Two admins cannot overwrite each other.** Every part carries a `version`; send back the one you were shown. If it changed meanwhile you get a `409 stale_version` (section 5).

| Who | Can |
|---|---|
| `pricing.read` (Super Admin, Operations, Finance; since 2026-12-03, ADM2-03: it was `bookings.read`, see [the role scope guide](fe-integration-guide-role-scope-server-text.md)) | read the catalogue, preview pay weights |
| `pricing.write` (**Super Admin only** today; the same permission as the Prices page and the service catalogue) | every PUT |
| anyone else | `403 detail: "Access denied. Missing permission: pricing.write"` on a PUT; the read and the preview are `403 "Access denied. Missing permission: pricing.read"` for Support, Clinical Reviewer, Read-only Analyst and Verification |

## 2. Read everything: `GET /catalogue`

One call returns every editable part, **including what is switched off** (the patient app hides it; the admin must see it), each with the `version` to send back. Plans are ordered carer, nurse, combo, then basic, gold, premium. The first plan, the first add-on, the discount ladder and the first two tasks and conditions:

<!-- capture: 001-get-catalogue.json response.body path=plans first=1 -->
```json
[
  {
    "version": "157637c205f97f65",
    "updated_at": "2026-12-03T10:31:38.026849",
    "updated_by_name": null,
    "id": "ef59c42f-e6bc-4b30-a72b-36f094733913",
    "family": "carer",
    "tier": "basic",
    "display_name": "Carers Basic",
    "description": null,
    "monthly_price_kobo": 17000000,
    "enabled": true,
    "sort_order": 1,
    "summary": "2 carers"
  }
]
```

<!-- capture: 001-get-catalogue.json response.body path=addons first=1 -->
```json
[
  {
    "version": "c8f7f00bf2aea2e1",
    "updated_at": "2026-12-03T10:31:38.026849",
    "updated_by_name": null,
    "code": "doctor_visit",
    "display_name": "Monthly doctor visit",
    "description": null,
    "visit_kind": "doctor",
    "monthly_price_kobo": 5000000,
    "families": [
      "carer",
      "nurse",
      "combo"
    ],
    "enabled": true,
    "sort_order": 1
  }
]
```

<!-- capture: 001-get-catalogue.json response.body path=discounts -->
```json
{
  "version": "81542a617d85090a",
  "tiers": [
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
  ],
  "updated_at": "2026-12-03T10:31:38.026849",
  "updated_by_name": null,
  "max_term_months": 12
}
```

<!-- capture: 001-get-catalogue.json response.body path=tasks first=2 -->
```json
[
  {
    "version": "5c27e8f66da9c559",
    "updated_at": "2026-12-03T10:31:38.026849",
    "updated_by_name": null,
    "code": "bathing_grooming",
    "category": "carer",
    "label": "Bathing and grooming assistance",
    "enabled": true,
    "sort_order": 1
  },
  {
    "version": "aa516653d0ddc443",
    "updated_at": "2026-12-03T10:31:38.026849",
    "updated_by_name": null,
    "code": "toileting",
    "category": "carer",
    "label": "Toileting",
    "enabled": true,
    "sort_order": 2
  }
]
```

<!-- capture: 001-get-catalogue.json response.body path=conditions first=2 -->
```json
[
  {
    "version": "e16456f49f84003d",
    "updated_at": "2026-12-03T10:31:38.026849",
    "updated_by_name": null,
    "code": "diabetes",
    "label": "Diabetes",
    "triggers_combo": false,
    "enabled": true,
    "sort_order": 1
  },
  {
    "version": "7926210e16228913",
    "updated_at": "2026-12-03T10:31:38.026849",
    "updated_by_name": null,
    "code": "hypertension",
    "label": "Hypertension",
    "triggers_combo": false,
    "enabled": true,
    "sort_order": 2
  }
]
```

The pay part (section 7), trimmed to its header and two plan rows:

<!-- capture: 001-get-catalogue.json response.body path=pay keys=version,weights,cut_percent,updated_at,updated_by_name -->
```json
{
  "version": "86173b81044b1e72",
  "weights": [
    {
      "kind": "carer",
      "label": "Carer",
      "weight": "1.000"
    },
    {
      "kind": "nurse",
      "label": "Nurse",
      "weight": "1.000"
    },
    {
      "kind": "nutritionist",
      "label": "Nutritionist / Dietitian",
      "weight": "1.000"
    },
    {
      "kind": "physiotherapist",
      "label": "Physiotherapist",
      "weight": "1.000"
    },
    {
      "kind": "doctor",
      "label": "Doctor",
      "weight": "1.000"
    }
  ],
  "cut_percent": 20,
  "updated_at": "2026-12-03T10:31:38.080246",
  "updated_by_name": null
}
```

<!-- capture: 001-get-catalogue.json response.body path=pay.plan_shares first=2 -->
```json
[
  {
    "plan_id": "ef59c42f-e6bc-4b30-a72b-36f094733913",
    "display_name": "Carers Basic",
    "monthly_price_kobo": 17000000,
    "choice": null,
    "pool_kobo": 13600000,
    "platform_kobo": 3400000,
    "shares": [
      {
        "kind": "carer",
        "label": "Carer",
        "count": 2,
        "each_kobo": 6800000
      }
    ]
  },
  {
    "plan_id": "4b1ae9c7-8c69-4ddd-a0f5-ed1e3b793b70",
    "display_name": "Carers Gold",
    "monthly_price_kobo": 22000000,
    "choice": "Nutritionist / Dietitian",
    "pool_kobo": 17600000,
    "platform_kobo": 4400002,
    "shares": [
      {
        "kind": "carer",
        "label": "Carer",
        "count": 2,
        "each_kobo": 5866666
      },
      {
        "kind": "nutritionist",
        "label": "Nutritionist / Dietitian",
        "count": 1,
        "each_kobo": 5866666
      }
    ]
  }
]
```

Top-level keys of the reply: `plans` (9), `addons` (2), `discounts`, `tasks` (24), `conditions` (33), `pay`, `max_term_months` (12, the longest term a patient can buy; no discount step may start beyond it).

**Field-nesting traps**

* `version`, `updated_at` and `updated_by_name` sit **on each item** (each plan, add-on, task, condition) and **on `discounts` and on `pay`** as a whole. A discount step and a single weight have no version of their own: the ladder and the five weights are replaced together.
* `updated_by_name` is `null` for what has never been edited (the seed). `updated_at` is a UTC time without a zone suffix, like every other time in this API.
* `description` is `null` when empty, not absent.
* `summary` on a plan is read-only text built from what the plan contains. Do not send it (or `family`, `tier`, `code`, `category`, `visit_kind`): a PUT with an unknown field is a 422.
* `monthly_price_kobo` is **per month**, in whole kobo (N170,000 is `17000000`). Show naira; send kobo as an integer. A decimal, a string or a boolean is a 422.
* A weight is a **string** with three decimals (`"1.500"`). You may send a string or a number; always show the string you were given.

## 3. Plans: `PUT /plans/{id}`

Editable: `display_name`, `description`, `monthly_price_kobo`, `enabled`, `sort_order`, plus `version` and `reason` (required). The body replaces all five fields, so send the current values for the ones you did not change.

<!-- capture: 003-put-plan.json request.body -->
```json
{
  "display_name": "Carers Basic",
  "description": null,
  "monthly_price_kobo": 18000000,
  "enabled": true,
  "sort_order": 1,
  "version": "157637c205f97f65",
  "reason": "Owner raised the Carers Basic price"
}
```

<!-- capture: 003-put-plan.json response.body -->
```json
{
  "version": "206b15c1f9f87139",
  "updated_at": "2026-12-03T10:32:21.593101",
  "updated_by_name": "Placeholder Admin",
  "id": "ef59c42f-e6bc-4b30-a72b-36f094733913",
  "family": "carer",
  "tier": "basic",
  "display_name": "Carers Basic",
  "description": null,
  "monthly_price_kobo": 18000000,
  "enabled": true,
  "sort_order": 1,
  "summary": "2 carers"
}
```

Price rule: **a higher tier costs more, and at one tier Carers cost less than Nurses and Nurses less than the Combo** (the Combo contains both). Equal is refused. Only the neighbours of the plan you are editing are checked. Answer `422`:

<!-- capture: 006-error-price-order.json response.body -->
```json
{
  "detail": {
    "code": "price_order",
    "message": "Carers Gold must cost more than Carers Basic (₦180,000 a month). A higher tier costs more, and at the same tier Carers cost less than Nurses and Nurses less than the Combo.",
    "dearer": "Carers Gold",
    "cheaper": "Carers Basic"
  }
}
```

Switching a plan **off** removes it from the patient catalogue and from quotes; orders already bought continue. Switching off all three plans of a family removes the family from the app.

The same request sent again (a retry after a timeout, a double click) succeeds with the same body and writes no second audit row, **even though it carries the old `version`**, because it is already the current state:

<!-- capture: 004-put-plan-retry.json response.body keys=version,monthly_price_kobo -->
```json
{
  "version": "206b15c1f9f87139",
  "monthly_price_kobo": 18000000
}
```

## 4. Add-ons, discounts, tasks, conditions

### Add-on: `PUT /addons/{code}` (`doctor_visit`, `nurse_visit`)

Editable: `display_name`, `description`, `monthly_price_kobo` (up to N5,000,000), `families` (a non-empty set of `carer`, `nurse`, `combo`: who may buy it), `enabled`, `sort_order`, `version`, `reason` (required). `visit_kind` is fixed.

<!-- capture: 011-put-addon.json request.body -->
```json
{
  "display_name": "Monthly nurse visit",
  "description": null,
  "monthly_price_kobo": 3500000,
  "families": [
    "nurse",
    "carer"
  ],
  "enabled": true,
  "sort_order": 2,
  "version": "f69a0caf8121e79b",
  "reason": "Nurse visit add-on up to N35,000; also offered with Nurses"
}
```

<!-- capture: 011-put-addon.json response.body -->
```json
{
  "version": "e028f8fd838523c6",
  "updated_at": "2026-12-03T10:32:21.683088",
  "updated_by_name": "Placeholder Admin",
  "code": "nurse_visit",
  "display_name": "Monthly nurse visit",
  "description": null,
  "visit_kind": "nurse",
  "monthly_price_kobo": 3500000,
  "families": [
    "carer",
    "nurse"
  ],
  "enabled": true,
  "sort_order": 2
}
```

`families` always comes back in the order carer, nurse, combo, whatever order you sent.

### Discount ladder: `PUT /discounts`

The **whole ladder** is replaced in one call (an empty `tiers` list means no discount). Each step is a **flat amount off the whole order** once, not per month; the step with the largest `min_months` not above the term applies. Rules: each `min_months` once, none above `max_term_months`, and a longer term never gets a smaller discount.

<!-- capture: 012-put-discounts.json request.body -->
```json
{
  "tiers": [
    {
      "min_months": 3,
      "discount_kobo": 500000
    },
    {
      "min_months": 6,
      "discount_kobo": 1200000
    },
    {
      "min_months": 12,
      "discount_kobo": 2500000
    }
  ],
  "version": "81542a617d85090a",
  "reason": "Bigger discount for 6 and 12 months"
}
```

<!-- capture: 012-put-discounts.json response.body -->
```json
{
  "version": "d9e78db2b55a67d5",
  "tiers": [
    {
      "min_months": 3,
      "discount_kobo": 500000
    },
    {
      "min_months": 6,
      "discount_kobo": 1200000
    },
    {
      "min_months": 12,
      "discount_kobo": 2500000
    }
  ],
  "updated_at": "2026-12-03T10:32:21.704865",
  "updated_by_name": "Placeholder Admin",
  "max_term_months": 12
}
```

<!-- capture: 013-error-discount-order.json response.body -->
```json
{
  "detail": {
    "code": "discount_order",
    "message": "The discount for 6 months (₦8,000) must not be smaller than the one for 3 months (₦9,000)."
  }
}
```

Other codes on this route: `duplicate_discount_months` and `discount_beyond_term` (both `{code, message}`; the messages are written for the admin to read).

### Task: `PUT /tasks/{code}` and condition: `PUT /conditions/{code}`

Task editable: `label`, `enabled`, `sort_order`, `version`, optional `reason`. Condition editable: `label`, `triggers_combo`, `enabled`, `sort_order`, `version`, optional `reason`. `triggers_combo` decides whether the condition, chosen together with tasks of both kinds, sends the patient to the Combo.

<!-- capture: 014-put-task.json response.body -->
```json
{
  "version": "e9146b22ae9f0a72",
  "updated_at": "2026-12-03T10:32:21.757463",
  "updated_by_name": "Placeholder Admin",
  "code": "laundry",
  "category": "carer",
  "label": "Laundry and ironing",
  "enabled": true,
  "sort_order": 9
}
```

<!-- capture: 016-put-condition.json response.body -->
```json
{
  "version": "71855d513d16149b",
  "updated_at": "2026-12-03T10:32:21.990170",
  "updated_by_name": "Placeholder Admin",
  "code": "stroke",
  "label": "Stroke",
  "triggers_combo": false,
  "enabled": true,
  "sort_order": 3
}
```

The last enabled task of a category cannot be switched off (a patient could no longer choose a package):

<!-- capture: 015-error-last-enabled-task.json response.body -->
```json
{
  "detail": {
    "code": "last_enabled_task",
    "message": "At least one carer task must stay on, or patients cannot choose a package. Turn on another carer task first."
  }
}
```

## 5. Errors the screens must handle

| Status | `detail` | When | What the screen does |
|---|---|---|---|
| `409` | `{code: "stale_version", message, current_version}` | somebody changed it after you opened it | show the message, **reload** (`GET /catalogue`), keep the admin's typed values visible so they can re-apply; never retry silently |
| `422` | `{code, message, ...}` with `code` one of `price_order`, `discount_order`, `duplicate_discount_months`, `discount_beyond_term`, `last_enabled_task`, `weights_incomplete` | a rule refused it | show `message` as written, next to the field |
| `422` | a **list** of `{type, loc, msg, input, ctx}` | the body is malformed (a decimal price, a missing or short reason, a weight with 4 decimals, an unknown field) | pydantic's own shape: use `loc` to find the field, show a plain sentence of your own (do not show `msg`) |
| `404` | `{code: "not_found", message}` | an id or code that does not exist | reload the screen |
| `403` | **a plain string** | a role without the permission | the whole page should not offer the edit buttons; this is the safety net |
| `401` | `"Not authenticated"` | no or expired token | the console's sign-in flow |

**The `detail` shape differs by error** (object, list, string). Branch on `typeof detail`, then on `detail.code`.

<!-- capture: 005-error-stale-version.json response.body -->
```json
{
  "detail": {
    "code": "stale_version",
    "message": "Somebody changed this after you opened it. Reload it and make your change again.",
    "current_version": "206b15c1f9f87139"
  }
}
```

<!-- capture: 007-error-validation-float-price.json response.body -->
```json
{
  "detail": [
    {
      "type": "int_type",
      "loc": [
        "body",
        "monthly_price_kobo"
      ],
      "msg": "Input should be a valid integer",
      "input": 180000.5
    }
  ]
}
```

<!-- capture: 008-error-validation-no-reason.json response.body -->
```json
{
  "detail": [
    {
      "type": "string_too_short",
      "loc": [
        "body",
        "reason"
      ],
      "msg": "String should have at least 3 characters",
      "input": "",
      "ctx": {
        "min_length": 3
      }
    }
  ]
}
```

<!-- capture: 022-error-put-as-operations.json response.body -->
```json
{
  "detail": "Access denied. Missing permission: pricing.write"
}
```

<!-- capture: 023-error-no-token.json response.body -->
```json
{
  "detail": "Not authenticated"
}
```

## 6. What an edit does to everything else

An order made before the edit keeps its price. The capture creates an unpaid Carers Basic order at N170,000, edits the plan to N180,000, and reads the order again (the `price` block of each):

<!-- capture: 002-create-order-before-edit.json response.body path=price -->
```json
{
  "monthly_package_kobo": 17000000,
  "monthly_addons_kobo": 0,
  "subtotal_kobo": 17000000,
  "discount_kobo": 0,
  "total_kobo": 17000000
}
```

<!-- capture: 009-get-order-after-edit.json response.body path=price -->
```json
{
  "monthly_package_kobo": 17000000,
  "monthly_addons_kobo": 0,
  "subtotal_kobo": 17000000,
  "discount_kobo": 0,
  "total_kobo": 17000000
}
```

A **new** quote uses the new price (`selected.price`):

<!-- capture: 010-patient-quote-after-edit.json response.body path=selected.price -->
```json
{
  "term_months": 1,
  "monthly_package_kobo": 18000000,
  "monthly_addons_kobo": 0,
  "monthly_total_kobo": 18000000,
  "subtotal_kobo": 18000000,
  "discount_kobo": 0,
  "total_kobo": 18000000
}
```

## 7. Provider pay weights: `GET /catalogue` (`pay`), `POST /pay-weights/preview`, `PUT /pay-weights`

What a provider is paid for one package month is **a share of the plan's monthly price** after Oakly's cut, split by weight (design section 8). All five weights start at `1.000` (an equal split). `cut_percent` is shown for context: it is the booking policy's, **not edited here**.

`pay.plan_shares` shows, per plan, what each kind of provider gets per month with the weights as stored: `pool_kobo` (the price after the cut), `platform_kobo` (the cut plus rounding), and `shares` (`count` units of that kind at `each_kobo` each). **An either/or plan has one row per choice** (`choice` is set; it is `null` for a plan with no choice), because the patient's pick changes the split.

**Preview before saving.** `POST /pay-weights/preview` takes the proposed weights and returns the same `plan_shares` for them, changing nothing. Any admin with `pricing.read` may call it. The weight editor should call it on every edit and show **old and new per plan side by side**.

<!-- capture: 017-preview-pay-weights.json request.body -->
```json
{
  "weights": {
    "carer": "1",
    "nurse": "1.5",
    "nutritionist": "1",
    "physiotherapist": "1",
    "doctor": "2"
  }
}
```

<!-- capture: 017-preview-pay-weights.json response.body keys=cut_percent,weights -->
```json
{
  "cut_percent": 20,
  "weights": [
    {
      "kind": "carer",
      "label": "Carer",
      "weight": "1.000"
    },
    {
      "kind": "nurse",
      "label": "Nurse",
      "weight": "1.500"
    },
    {
      "kind": "nutritionist",
      "label": "Nutritionist / Dietitian",
      "weight": "1.000"
    },
    {
      "kind": "physiotherapist",
      "label": "Physiotherapist",
      "weight": "1.000"
    },
    {
      "kind": "doctor",
      "label": "Doctor",
      "weight": "2.000"
    }
  ]
}
```

<!-- capture: 017-preview-pay-weights.json response.body path=plan_shares first=1 -->
```json
[
  {
    "plan_id": "ef59c42f-e6bc-4b30-a72b-36f094733913",
    "display_name": "Carers Basic",
    "monthly_price_kobo": 18000000,
    "choice": null,
    "pool_kobo": 14400000,
    "platform_kobo": 3600000,
    "shares": [
      {
        "kind": "carer",
        "label": "Carer",
        "count": 2,
        "each_kobo": 7200000
      }
    ]
  }
]
```

`PUT /pay-weights` replaces **all five at once** (a set that was half changed is never visible to an order being priced). Each weight is more than 0, at most 100, with at most 3 decimals.

<!-- capture: 018-put-pay-weights.json request.body -->
```json
{
  "weights": {
    "carer": "1",
    "nurse": "1.5",
    "nutritionist": "1",
    "physiotherapist": "1",
    "doctor": "2"
  },
  "version": "86173b81044b1e72",
  "reason": "Nurses weigh 1.5, doctor visits 2"
}
```

<!-- capture: 018-put-pay-weights.json response.body keys=version,cut_percent -->
```json
{
  "version": "2924c8486f814b83",
  "cut_percent": 20
}
```

<!-- capture: 019-error-weights-incomplete.json response.body -->
```json
{
  "detail": {
    "code": "weights_incomplete",
    "message": "Send a weight for every kind of provider (missing: doctor, nurse, nutritionist, physiotherapist)."
  }
}
```

<!-- capture: 020-error-weight-too-precise.json response.body path=detail first=1 -->
```json
[
  {
    "type": "value_error",
    "loc": [
      "body",
      "weights"
    ],
    "msg": "Value error, the weight of carer may have at most 3 decimal places",
    "input": {
      "carer": "1.2345",
      "nurse": "1.5",
      "nutritionist": "1",
      "physiotherapist": "1",
      "doctor": "2"
    },
    "ctx": {
      "error": {}
    }
  }
]
```

## 8. UX consequences the screens must surface

1. **Every confirm dialog shows old and new numbers**, in naira (kobo divided by 100) for prices and discounts, and per plan for weights (use the preview). Show the sentence "This applies to new orders only. Orders already bought keep the price they were sold at." The plain-word reason field is required for every money edit.
2. **A price edit is visible to patients at once.** The next quote they ask for uses it. A renewal (not built yet) will be priced at the then-current catalogue, so the patient will see the change before paying.
3. **A weight edit changes what caregivers will earn on new orders**, which is a promise to people. The dialog must say "Changes what carers, nurses and specialists are paid on new package orders" and show the per-plan before and after.
4. **Switching a task off or a plan off hides it from patients immediately.** Say so. Existing orders keep working.
5. **The Combo price is "final at checkout"** for the patient (the quote says so); editing a Combo plan changes the number they will see.
6. **Show who last changed it** (`updated_by_name`, `updated_at`) on each row; "never edited" when `null`.
7. **The edit controls are for `pricing.write` holders only.** Hide them for everyone else (read only), instead of relying on the 403.

## 9. Verification table

| Behaviour | Status |
|---|---|
| `GET /catalogue` as Super Admin and as Operations (body identical in shape) | verified live (capture 001, 021) |
| `PUT /plans/{id}`: success, retry-as-no-op, `stale_version`, `price_order`, float price, missing reason | verified live (003 to 008) |
| An order made before a plan edit keeps its price; a new quote uses the new one | verified live (002, 009, 010) |
| `PUT /addons/{code}` including the canonical `families` order | verified live (011) |
| `PUT /discounts`: success, `discount_order` | verified live (012, 013). `duplicate_discount_months` and `discount_beyond_term` are covered by the backend tests only, not captured |
| `PUT /tasks/{code}`, `last_enabled_task`, `PUT /conditions/{code}` | verified live (014 to 016) |
| `POST /pay-weights/preview`, `PUT /pay-weights`, `weights_incomplete`, 4-decimal weight | verified live (017 to 020) |
| `403` for a role without `pricing.write`, `401` without a token | verified live (022, 023) |
| `404 not_found` for an unknown id or code | backend tests only, not captured |
| Existing **paid** orders (pay shares) unchanged by a weight or price edit | backend test only (`test_an_order_already_sold_keeps_its_price_and_pay_shares`); the capture covers an unpaid order |
| Two admins editing at the same moment (a true race) | not exercised: the row locks and the advisory lock are code, the `409` is verified sequentially |
| Paystack | local fake, only to create the unpaid order; nothing here proves a live account |

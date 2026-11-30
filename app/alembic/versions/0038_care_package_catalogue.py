"""Care package catalogue: plans, add-ons, term discounts, tasks and conditions, seeded from the owner's Care Services Document.

Revision ID: 0038_care_package_catalogue
Revises: 0036_medication_history
Create Date: 2026-11-30

Slice 1 of care packages (docs/plans/2026-11-30-care-packages.md). Five new tables, no change to an existing one. All money is
integer kobo and every price is PER MONTH. Seed (the PDF, verbatim apart from normalised typos):

* 9 plans: carer 170k / 220k / 270k, nurse 270k / 290k / 376k, combo 395k / 430k / 485k;
* add-ons: a monthly doctor visit N50,000 (every family) and a monthly nurse visit N30,000 (carer family only);
* upfront discounts: N5,000 from 3 months, N10,000 from 6, N15,000 from 9;
* the 12 carer and 12 nurse tasks; 33 conditions (the PDF's 34 with "Diabetes" listed once), twelve of which route a mixed
  selection to the Combo.

``down_revision`` is 0036, the single head on develop when this was last updated (the medications slice merged). Open PR 0037 (#95) merges next: the lead re-points this revision then. Downgrade drops the five tables (the seed and any admin edits are lost; nothing depends on them yet).
"""
import uuid
from datetime import datetime
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0038_care_package_catalogue'
down_revision: Union[str, None] = '0036_medication_history'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NAIRA = 100  # kobo per naira

# family, tier, display name, monthly price (naira), provider slots, monthly visits. A visit kind is a platform service type;
# the PDF's "dietitian" and "nutritionist" are one type, ``nutritionist`` (owner decision 2026-11-30), so Carers Gold is
# "nutritionist OR physiotherapist" and Combo Gold is a single nutritionist visit.
PLANS = (
    ("carer", "basic", "Carers Basic", 170_000, [{"kind": "carer", "count": 2}], []),
    ("carer", "gold", "Carers Gold", 220_000, [{"kind": "carer", "count": 2}],
     [{"kinds": ["nutritionist", "physiotherapist"], "count": 1}]),
    ("carer", "premium", "Carers Premium", 270_000, [{"kind": "carer", "count": 2}],
     [{"kinds": ["nutritionist"], "count": 1}, {"kinds": ["physiotherapist"], "count": 1}]),
    ("nurse", "basic", "Nurses Basic", 270_000, [{"kind": "nurse", "count": 2}], []),
    ("nurse", "gold", "Nurses Gold", 290_000, [{"kind": "nurse", "count": 2}],
     [{"kinds": ["nutritionist", "physiotherapist"], "count": 1}]),
    ("nurse", "premium", "Nurses Premium", 376_000, [{"kind": "nurse", "count": 2}],
     [{"kinds": ["nutritionist"], "count": 1}, {"kinds": ["physiotherapist"], "count": 1}]),
    ("combo", "basic", "Combo Basic", 395_000, [{"kind": "nurse", "count": 2}, {"kind": "carer", "count": 2}], []),
    ("combo", "gold", "Combo Gold", 430_000, [{"kind": "nurse", "count": 2}, {"kind": "carer", "count": 2}],
     [{"kinds": ["nutritionist"], "count": 1}]),
    ("combo", "premium", "Combo Premium", 485_000, [{"kind": "nurse", "count": 2}, {"kind": "carer", "count": 2}],
     [{"kinds": ["nutritionist"], "count": 2}, {"kinds": ["physiotherapist"], "count": 2}]),
)

# code, display name, visit kind, monthly price (naira), families that may buy it
ADDONS = (
    ("doctor_visit", "Monthly doctor visit", "doctor", 50_000, ["carer", "nurse", "combo"]),
    ("nurse_visit", "Monthly nurse visit", "nurse", 30_000, ["carer"]),
)

DISCOUNTS = ((3, 5_000), (6, 10_000), (9, 15_000))  # min months, naira off the whole order

CARER_TASKS = (
    ("bathing_grooming", "Bathing and grooming assistance"), ("toileting", "Toileting"),
    ("incontinence_care", "Incontinence care"), ("bed_wheelchair_transfer", "Bed-to-wheelchair transfer"),
    ("walking_assistance", "Walking assistance"), ("companionship", "Friendly companionship"),
    ("meal_preparation_feeding", "Meal preparation and feeding"), ("light_cleaning", "Light cleaning and tidying"),
    ("laundry", "Laundry services"), ("medication_reminder", "Medication reminder"),
    ("grocery_shopping", "Grocery shopping"), ("accompany_patient", "Accompany patient around"),
)
NURSE_TASKS = (
    ("injections_iv", "Administer injections and IV fluids"), ("medication_management", "Medication management"),
    ("vital_signs", "Checking vital signs (blood pressure, temperature, heart rate, etc.)"),
    ("blood_sugar_monitoring", "Blood sugar monitoring"), ("wound_dressing", "Wound dressing"),
    ("infection_management", "Infection management"), ("post_surgical_care", "Post-surgical care"),
    ("emergency_care_response", "Emergency care response"), ("hospital_escort", "Hospital escort"),
    ("catheter_care", "Catheter care and management"), ("tube_feeding_assist", "Assist with tube feeding"),
    ("health_education", "Health education"),
)

# code, label, triggers the Combo (the PDF's list: stroke, dementia, Alzheimer's, MS, urinary and fecal incontinence, cancer,
# fracture, sickle-cell crisis, cataract, glaucoma, COPD)
CONDITIONS = (
    ("diabetes", "Diabetes", False), ("hypertension", "Hypertension", False), ("stroke", "Stroke", True),
    ("arthritis", "Arthritis", False), ("asthma", "Asthma", False), ("copd", "COPD", True),
    ("cataract", "Cataract", True), ("glaucoma", "Glaucoma", True), ("diabetic_wound", "Diabetes wound", False),
    ("post_surgery_pain", "Post-surgery pain management", False), ("cancer", "Cancer", True),
    ("urinary_incontinence", "Urinary incontinence", True), ("fecal_incontinence", "Fecal incontinence", True),
    ("dementia", "Dementia", True), ("alzheimers", "Alzheimer's disease", True),
    ("multiple_sclerosis", "Multiple sclerosis", True), ("tuberculosis", "Tuberculosis", False),
    ("malaria", "Malaria", False), ("fracture", "Fracture", True), ("hip_replacement", "Hip replacement", False),
    ("osteoporosis", "Osteoporosis", False), ("pneumonia", "Pneumonia", False), ("urtis", "URTIs", False),
    ("hepatitis", "Hepatitis", False), ("jaundice", "Jaundice", False), ("epilepsy", "Epilepsy", False),
    ("sickle_cell_crisis", "Sickle-cell crisis", True), ("measles", "Measles", False),
    ("conjunctivitis", "Conjunctivitis", False), ("diarrhoea", "Diarrhoea", False),
    ("dehydration", "Dehydration", False), ("fever", "Fever", False), ("minor_injuries", "Minor injuries", False),
)


def _audit_columns():
    return [
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('updated_by', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('admin_users.id', ondelete='SET NULL'), nullable=True),
    ]


def upgrade() -> None:
    plans = op.create_table(
        'care_package_plans',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('family', sa.String(), nullable=False),
        sa.Column('tier', sa.String(), nullable=False),
        sa.Column('display_name', sa.String(), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('monthly_price_kobo', sa.BigInteger(), nullable=False),
        sa.Column('provider_slots', postgresql.JSONB(), nullable=False),
        sa.Column('monthly_visits', postgresql.JSONB(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default=sa.text('0')),
        *_audit_columns(),
        sa.UniqueConstraint('family', 'tier', name='uq_care_package_plans_family_tier'),
        sa.CheckConstraint("family IN ('carer','nurse','combo')", name='ck_care_package_plans_family'),
        sa.CheckConstraint("tier IN ('basic','gold','premium')", name='ck_care_package_plans_tier'),
        sa.CheckConstraint('monthly_price_kobo > 0', name='ck_care_package_plans_price'),
        sa.CheckConstraint("jsonb_typeof(provider_slots) = 'array'", name='ck_care_package_plans_slots'),
        sa.CheckConstraint("jsonb_typeof(monthly_visits) = 'array'", name='ck_care_package_plans_visits'),
    )
    addons = op.create_table(
        'care_package_addons',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('code', sa.String(), nullable=False),
        sa.Column('display_name', sa.String(), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('visit_kind', sa.String(), nullable=False),
        sa.Column('monthly_price_kobo', sa.BigInteger(), nullable=False),
        sa.Column('families', postgresql.JSONB(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default=sa.text('0')),
        *_audit_columns(),
        sa.UniqueConstraint('code', name='uq_care_package_addons_code'),
        sa.CheckConstraint('monthly_price_kobo > 0', name='ck_care_package_addons_price'),
        sa.CheckConstraint("jsonb_typeof(families) = 'array'", name='ck_care_package_addons_families'),
        sa.CheckConstraint("visit_kind IN ('nutritionist','physiotherapist','doctor','nurse')",
                           name='ck_care_package_addons_visit_kind'),
    )
    discounts = op.create_table(
        'care_package_term_discounts',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('min_months', sa.Integer(), nullable=False),
        sa.Column('discount_kobo', sa.BigInteger(), nullable=False),
        *_audit_columns(),
        sa.UniqueConstraint('min_months', name='uq_care_package_term_discounts_min_months'),
        sa.CheckConstraint('min_months > 0', name='ck_care_package_term_discounts_months'),
        sa.CheckConstraint('discount_kobo >= 0', name='ck_care_package_term_discounts_amount'),
    )
    tasks = op.create_table(
        'care_package_tasks',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('code', sa.String(), nullable=False),
        sa.Column('category', sa.String(), nullable=False),
        sa.Column('label', sa.String(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default=sa.text('0')),
        *_audit_columns(),
        sa.UniqueConstraint('code', name='uq_care_package_tasks_code'),
        sa.CheckConstraint("category IN ('carer','nurse')", name='ck_care_package_tasks_category'),
    )
    conditions = op.create_table(
        'care_package_conditions',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('code', sa.String(), nullable=False),
        sa.Column('label', sa.String(), nullable=False),
        sa.Column('triggers_combo', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default=sa.text('0')),
        *_audit_columns(),
        sa.UniqueConstraint('code', name='uq_care_package_conditions_code'),
    )

    now = datetime.utcnow()
    stamp = {"created_at": now, "updated_at": now}
    op.bulk_insert(plans, [
        {"id": uuid.uuid4(), "family": family, "tier": tier, "display_name": name, "monthly_price_kobo": naira * NAIRA,
         "provider_slots": slots, "monthly_visits": visits, "enabled": True, "sort_order": order, **stamp}
        for order, (family, tier, name, naira, slots, visits) in enumerate(PLANS, start=1)
    ])
    op.bulk_insert(addons, [
        {"id": uuid.uuid4(), "code": code, "display_name": name, "visit_kind": kind, "monthly_price_kobo": naira * NAIRA,
         "families": families, "enabled": True, "sort_order": order, **stamp}
        for order, (code, name, kind, naira, families) in enumerate(ADDONS, start=1)
    ])
    op.bulk_insert(discounts, [
        {"id": uuid.uuid4(), "min_months": months, "discount_kobo": naira * NAIRA, **stamp} for months, naira in DISCOUNTS
    ])
    op.bulk_insert(tasks, [
        {"id": uuid.uuid4(), "code": code, "category": category, "label": label, "enabled": True, "sort_order": order, **stamp}
        for category, items in (("carer", CARER_TASKS), ("nurse", NURSE_TASKS))
        for order, (code, label) in enumerate(items, start=1)
    ])
    op.bulk_insert(conditions, [
        {"id": uuid.uuid4(), "code": code, "label": label, "triggers_combo": trigger, "enabled": True, "sort_order": order,
         **stamp}
        for order, (code, label, trigger) in enumerate(CONDITIONS, start=1)
    ])


def downgrade() -> None:
    for table in ('care_package_conditions', 'care_package_tasks', 'care_package_term_discounts',
                  'care_package_addons', 'care_package_plans'):
        op.drop_table(table)

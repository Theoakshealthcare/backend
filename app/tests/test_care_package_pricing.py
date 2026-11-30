"""Care packages: the pure pricing function. Integer kobo in, integer kobo out, no rounding, no database."""

import pytest

from app.services.care_package_pricing import (
    DiscountTier, PricingError, discount_for_term, price_package)

NAIRA = 100
TIERS = [DiscountTier(3, 5_000 * NAIRA), DiscountTier(6, 10_000 * NAIRA), DiscountTier(9, 15_000 * NAIRA)]

# family, tier -> monthly price in naira (the PDF)
PLANS = {("carer", "basic"): 170_000, ("carer", "gold"): 220_000, ("carer", "premium"): 270_000,
         ("nurse", "basic"): 270_000, ("nurse", "gold"): 290_000, ("nurse", "premium"): 376_000,
         ("combo", "basic"): 395_000, ("combo", "gold"): 430_000, ("combo", "premium"): 485_000}
DOCTOR, NURSE_VISIT = 50_000 * NAIRA, 30_000 * NAIRA


def price(plan_naira, term=1, addons=(), **kw):
    return price_package(monthly_package_kobo=plan_naira * NAIRA, addon_monthly_kobos=list(addons), term_months=term,
                         discount_tiers=TIERS, **kw)


@pytest.mark.parametrize("plan, naira", list(PLANS.items()))
def test_one_month_of_each_plan_is_its_monthly_price_in_kobo_with_no_discount(plan, naira):
    p = price(naira)
    assert (p.monthly_package_kobo, p.subtotal_kobo, p.discount_kobo, p.total_kobo) == (naira * NAIRA,) * 2 + (0, naira * NAIRA)


# --- the discount's boundaries: 3 / 6 / 9 months -----------------------------------------------------------------------------
@pytest.mark.parametrize("term, discount_naira", [
    (1, 0), (2, 0), (3, 5_000), (4, 5_000), (5, 5_000), (6, 10_000), (7, 10_000), (8, 10_000),
    (9, 15_000), (10, 15_000), (11, 15_000), (12, 15_000)])
def test_the_discount_steps_up_at_3_6_and_9_months(term, discount_naira):
    p = price(170_000, term)
    assert p.discount_kobo == discount_naira * NAIRA
    assert p.total_kobo == 170_000 * NAIRA * term - discount_naira * NAIRA


@pytest.mark.parametrize("term", [24, 100])
def test_9_months_upward_stays_at_the_top_tier(term):
    assert discount_for_term(term, TIERS) == 15_000 * NAIRA


def test_the_discount_is_flat_per_order_not_per_month():
    assert price(170_000, 3).discount_kobo == price(170_000, 3, [DOCTOR]).discount_kobo == 5_000 * NAIRA


def test_the_discount_never_exceeds_the_subtotal_and_the_total_never_goes_negative():
    huge = [DiscountTier(1, 10**12)]
    p = price_package(monthly_package_kobo=100, term_months=1, discount_tiers=huge)
    assert (p.discount_kobo, p.total_kobo) == (100, 0)


def test_with_no_tiers_there_is_no_discount():
    assert price_package(monthly_package_kobo=100, term_months=9).discount_kobo == 0


def test_tiers_may_be_given_in_any_order():
    assert price(170_000, 7).discount_kobo == price_package(
        monthly_package_kobo=170_000 * NAIRA, term_months=7, discount_tiers=list(reversed(TIERS))).discount_kobo


# --- add-ons are monthly, so they multiply with the term ---------------------------------------------------------------------
def test_add_ons_are_added_to_every_month():
    p = price(170_000, 1, [DOCTOR, NURSE_VISIT])
    assert (p.monthly_addons_kobo, p.monthly_total_kobo, p.total_kobo) == (
        (50_000 + 30_000) * NAIRA, (170_000 + 80_000) * NAIRA, 250_000 * NAIRA)


def test_add_ons_multiply_with_the_term():
    p = price(170_000, 6, [DOCTOR])
    assert p.subtotal_kobo == (170_000 + 50_000) * NAIRA * 6


# --- the design document's worked examples, pinned -------------------------------------------------------------------------------
@pytest.mark.parametrize("plan, term, addons, total_kobo", [
    (("carer", "basic"), 1, [], 17_000_000),
    (("nurse", "gold"), 3, [], 86_500_000),
    (("combo", "premium"), 6, [DOCTOR], 320_000_000),
    (("carer", "premium"), 9, [DOCTOR, NURSE_VISIT], 313_500_000),
    (("carer", "gold"), 2, [], 44_000_000),
    (("nurse", "premium"), 12, [], 449_700_000),
])
def test_the_design_documents_worked_examples(plan, term, addons, total_kobo):
    assert price(PLANS[plan], term, addons).total_kobo == total_kobo


def test_total_is_always_subtotal_minus_discount_and_subtotal_is_monthly_times_term():
    for naira in PLANS.values():
        for term in range(1, 13):
            for addons in ([], [DOCTOR], [DOCTOR, NURSE_VISIT]):
                p = price(naira, term, addons)
                assert p.subtotal_kobo == p.monthly_total_kobo * term
                assert p.total_kobo == p.subtotal_kobo - p.discount_kobo >= 0


# --- refusals ----------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("term", [0, -1, 13, 1.0, 1.5, "3", None, True])
def test_a_term_outside_1_to_12_or_not_a_whole_number_is_refused(term):
    with pytest.raises(PricingError) as exc:
        price_package(monthly_package_kobo=100, term_months=term, discount_tiers=TIERS)
    assert exc.value.code == "invalid_term"


def test_the_maximum_term_is_a_parameter():
    assert price_package(monthly_package_kobo=100, term_months=24, max_term_months=24).subtotal_kobo == 2400
    with pytest.raises(PricingError):
        price_package(monthly_package_kobo=100, term_months=25, max_term_months=24)


@pytest.mark.parametrize("bad", [0, -5, 1.5, 100.0, "100", None, True])
def test_a_package_price_that_is_not_positive_whole_kobo_is_refused(bad):
    with pytest.raises(PricingError) as exc:
        price_package(monthly_package_kobo=bad, term_months=1)
    assert exc.value.code == "invalid_amount"


@pytest.mark.parametrize("bad", [0, -5, 1.5, "100", None, True])
def test_an_add_on_price_that_is_not_positive_whole_kobo_is_refused(bad):
    with pytest.raises(PricingError) as exc:
        price_package(monthly_package_kobo=100, addon_monthly_kobos=[bad], term_months=1)
    assert exc.value.code == "invalid_amount"


@pytest.mark.parametrize("tier", [DiscountTier(0, 100), DiscountTier(3, -1), DiscountTier(3, 1.5), DiscountTier(True, 5)])
def test_a_malformed_discount_tier_is_refused(tier):
    with pytest.raises(PricingError):
        price_package(monthly_package_kobo=100, term_months=3, discount_tiers=[tier])

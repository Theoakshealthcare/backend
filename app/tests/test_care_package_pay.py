"""The provider pay split of one package month (design section 8): the worked examples of the design, to the kobo."""

from decimal import Decimal

import pytest

from app.services.care_package_pay import PayError, addon_visit_pay, after_cut, split_month, weight_of

ONE = {k: "1" for k in ("carer", "nurse", "nutritionist", "physiotherapist", "doctor")}
S, V = "slot", "visit"


def split(price, units, weights=None, cut=20):
    return split_month(price, cut, units, weights or ONE)


@pytest.mark.parametrize("price,units,pool,share,platform", [
    # Carers Basic: 2 carers
    (17_000_000, [(S, "carer")] * 2, 13_600_000, 6_800_000, 3_400_000),
    # Carers Gold: 2 carers + 1 either/or visit = 3 units (17,600,000 / 3 = 5,866,666.67)
    (22_000_000, [(S, "carer")] * 2 + [(V, "nutritionist")], 17_600_000, 5_866_666, 4_400_002),
    # Nurses Premium: 2 nurses + nutritionist + physiotherapist
    (37_600_000, [(S, "nurse")] * 2 + [(V, "nutritionist"), (V, "physiotherapist")], 30_080_000, 7_520_000, 7_520_000),
    # Combo Premium with 2, 3 and 4 specialist visits
    (48_500_000, [(S, "nurse")] * 2 + [(S, "carer")] * 2 + [(V, "nutritionist"), (V, "physiotherapist")], 38_800_000, 6_466_666, 9_700_004),
    (48_500_000, [(S, "nurse")] * 2 + [(S, "carer")] * 2 + [(V, "nutritionist")] * 2 + [(V, "physiotherapist")], 38_800_000, 5_542_857, 9_700_001),
    (48_500_000, [(S, "nurse")] * 2 + [(S, "carer")] * 2 + [(V, "nutritionist")] * 2 + [(V, "physiotherapist")] * 2, 38_800_000, 4_850_000, 9_700_000),
    # Nurses Gold over a month of a 6-month term: 3 units
    (29_000_000, [(S, "nurse")] * 2 + [(V, "nutritionist")], 23_200_000, 7_733_333, 5_800_001),
])
def test_the_design_worked_examples_with_equal_weights(price, units, pool, share, platform):
    out = split(price, units)
    assert out.pool_kobo == pool
    assert {u["provider_pay_kobo"] for u in out.units} == {share}
    assert out.platform_kobo == platform
    assert sum(u["provider_pay_kobo"] for u in out.units) + out.platform_kobo == price


def test_a_heavier_nurse_weight_splits_unequally_exactly_as_the_design_shows():
    units = [(S, "nurse")] * 2 + [(S, "carer")] * 2 + [(V, "nutritionist")] * 2 + [(V, "physiotherapist")] * 2
    out = split(48_500_000, units, {**ONE, "nurse": "1.5"})
    by_kind = {u["kind"]: u["provider_pay_kobo"] for u in out.units}
    assert by_kind == {"nurse": 6_466_666, "carer": 4_311_111, "nutritionist": 4_311_111, "physiotherapist": 4_311_111}
    assert sum(u["provider_pay_kobo"] for u in out.units) == 38_799_998 and out.platform_kobo == 9_700_002


def test_each_unit_of_a_kind_gets_its_own_ordinal_and_the_weight_is_recorded():
    out = split(22_000_000, [(S, "carer"), (S, "carer"), (V, "nutritionist")])
    assert [(u["unit"], u["kind"], u["ordinal"], u["weight"]) for u in out.units] == [
        ("slot", "carer", 1, "1"), ("slot", "carer", 2, "1"), ("visit", "nutritionist", 1, "1")]


def test_add_on_visits_pay_the_add_on_price_after_the_cut_in_full():
    assert addon_visit_pay(5_000_000, 20) == 4_000_000  # doctor
    assert addon_visit_pay(3_000_000, 20) == 2_400_000  # nurse
    assert addon_visit_pay(3_333_333, 20) == 2_666_666  # floored, the remainder stays with the platform


def test_the_cut_is_a_parameter_not_a_constant():
    assert split(17_000_000, [(S, "carer")] * 2, cut=30).pool_kobo == 11_900_000
    assert split(17_000_000, [(S, "carer")] * 2, cut=0).platform_kobo == 0
    assert split(17_000_000, [(S, "carer")] * 2, cut=100).pool_kobo == 0


def test_providers_are_never_paid_more_than_the_pool_whatever_the_weights():
    for price in (1, 99, 17_000_001, 48_500_000):
        for w in ("0.001", "0.333", "1", "2.5", "7.777"):
            out = split(price, [(S, "nurse"), (S, "carer"), (V, "doctor")], {**ONE, "nurse": w, "doctor": "3.333"})
            paid = sum(u["provider_pay_kobo"] for u in out.units)
            assert paid <= out.pool_kobo <= price and out.platform_kobo == price - paid >= 0


@pytest.mark.parametrize("bad", [0, -1, "0", "-2", "nan", "inf", 1.5, True])
def test_a_weight_must_be_a_positive_exact_decimal(bad):
    with pytest.raises(PayError):
        weight_of(bad)


def test_decimal_and_string_weights_agree():
    assert weight_of(Decimal("1.500")) == weight_of("1.5") == Decimal("1.5")


@pytest.mark.parametrize("call", [
    lambda: split_month(17_000_000, 20, [], ONE),  # no unit
    lambda: split_month(17_000_000, 101, [(S, "carer")], ONE),  # a cut over 100
    lambda: split_month(17_000_000, -1, [(S, "carer")], ONE),
    lambda: split_month(17_000_000, 20.5, [(S, "carer")], ONE),
    lambda: split_month(17_000_000.0, 20, [(S, "carer")], ONE),  # a float price
    lambda: split_month(True, 20, [(S, "carer")], ONE),
    lambda: split_month(17_000_000, 20, [(S, "carer")], {"nurse": "1"}),  # no weight for carer
    lambda: split_month(17_000_000, 20, [(S, "gardener")], ONE),  # unknown kind
    lambda: split_month(17_000_000, 20, [("shift", "carer")], ONE),  # unknown unit
    lambda: after_cut(-1, 20),
])
def test_bad_inputs_are_refused(call):
    with pytest.raises(PayError):
        call()

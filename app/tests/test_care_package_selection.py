"""Care packages: the pure selection function (tasks + conditions -> family). No database is used by anything here."""

import pytest

from app.services.care_package_selection import (
    RULE_MESSAGES, SelectionCatalogue, SelectionError, SelectionRules, select_family)

CARERS = ("c1", "c2", "c3")
NURSES = ("n1", "n2", "n3")
TRIGGERS = ("stroke", "dementia", "alzheimers", "multiple_sclerosis", "urinary_incontinence", "fecal_incontinence", "cancer",
            "fracture", "sickle_cell_crisis", "cataract", "glaucoma", "copd")
PLAIN = ("diabetes", "hypertension", "malaria")

CAT = SelectionCatalogue(
    task_categories={**{c: "carer" for c in CARERS}, **{n: "nurse" for n in NURSES}},
    condition_triggers={**{t: True for t in TRIGGERS}, **{p: False for p in PLAIN}})


def pick(tasks, conditions=(), **rules):
    return select_family(tasks, conditions, CAT, SelectionRules(**rules))


# --- the PDF's three plain rules -------------------------------------------------------------------------------------
@pytest.mark.parametrize("tasks", [["c1"], ["c1", "c2"], list(CARERS)])
def test_only_carer_tasks_is_the_carer_family(tasks):
    s = pick(tasks)
    assert (s.family, s.rule) == ("carer", "carer_only")
    assert s.carer_task_codes == tuple(tasks) and s.nurse_task_codes == ()


@pytest.mark.parametrize("tasks", [["n1"], ["n1", "n3"], list(NURSES)])
def test_only_nurse_tasks_is_the_nurse_family(tasks):
    s = pick(tasks)
    assert (s.family, s.rule) == ("nurse", "nurse_only")
    assert s.nurse_task_codes == tuple(tasks) and s.carer_task_codes == ()


@pytest.mark.parametrize("trigger", TRIGGERS)
def test_both_categories_with_any_one_trigger_is_the_combo(trigger):
    s = pick(["c1", "n1"], [trigger])
    assert (s.family, s.rule, s.trigger_conditions) == ("combo", "both_with_special_condition", (trigger,))
    assert s.carer_task_codes == ("c1",) and s.nurse_task_codes == ("n1",)


def test_there_are_exactly_the_twelve_triggers_the_pdf_lists():
    assert len(TRIGGERS) == 12 and len(set(TRIGGERS)) == 12


def test_several_triggers_are_all_reported_in_the_order_given():
    s = pick(["c1", "n1"], ["cancer", "diabetes", "stroke"])
    assert s.family == "combo" and s.trigger_conditions == ("cancer", "stroke")


# --- both categories without a special condition ("skip this option") -----------------------------------------------
@pytest.mark.parametrize("conditions", [[], ["diabetes"], ["diabetes", "hypertension", "malaria"]])
def test_both_categories_without_a_trigger_follow_the_configured_rule_default_nurse(conditions):
    s = pick(["c1", "n1"], conditions)
    assert (s.family, s.rule, s.trigger_conditions) == ("nurse", "both_no_condition_nurse", ())


def test_both_categories_without_a_trigger_can_be_configured_to_combo():
    s = pick(["c1", "n1"], [], mixed_without_condition="combo")
    assert (s.family, s.rule) == ("combo", "both_no_condition_combo")


def test_the_mixed_rule_setting_does_not_change_the_special_condition_result():
    for setting in ("nurse", "combo"):
        assert pick(["c1", "n1"], ["stroke"], mixed_without_condition=setting).rule == "both_with_special_condition"


def test_the_mixed_rule_setting_refuses_a_family_that_makes_no_sense():
    with pytest.raises(ValueError):
        SelectionRules(mixed_without_condition="carer")


# --- a trigger on a single-category selection ---------------------------------------------------------------------------
@pytest.mark.parametrize("trigger", TRIGGERS)
def test_a_trigger_alone_does_not_promote_a_single_category_by_default(trigger):
    assert pick(["c1"], [trigger]).family == "carer"
    assert pick(["n1"], [trigger]).family == "nurse"


def test_a_trigger_alone_can_be_configured_to_promote_to_the_combo():
    assert pick(["c1"], ["stroke"], condition_alone_promotes_to_combo=True).rule == "carer_only_special_condition"
    assert pick(["n1"], ["stroke"], condition_alone_promotes_to_combo=True).rule == "nurse_only_special_condition"
    assert pick(["n1"], ["diabetes"], condition_alone_promotes_to_combo=True).family == "nurse"  # not a trigger


def test_a_non_trigger_never_changes_the_family():
    for tasks in (["c1"], ["n1"], ["c1", "n1"]):
        assert pick(tasks, PLAIN).family == pick(tasks).family


# --- input hygiene -------------------------------------------------------------------------------------------------------
def test_duplicate_codes_count_once_and_keep_first_order():
    s = pick(["c2", "n1", "c2", "c1", "n1"], ["stroke", "stroke"])
    assert s.carer_task_codes == ("c2", "c1") and s.nurse_task_codes == ("n1",) and s.trigger_conditions == ("stroke",)


def test_the_input_order_does_not_change_the_family():
    assert pick(["n1", "c1"], ["cancer"]).family == pick(["c1", "n1"], ["cancer"]).family == "combo"


def test_tasks_and_conditions_may_be_any_iterable():
    assert pick(iter(["c1"]), iter([])).family == "carer"
    assert pick(("c1", "n1"), {"stroke"}).family == "combo"


@pytest.mark.parametrize("tasks", [[], ()])
def test_no_tasks_is_an_error(tasks):
    with pytest.raises(SelectionError) as exc:
        pick(tasks, ["stroke"])
    assert exc.value.code == "no_tasks_selected"


def test_conditions_alone_never_select_anything():
    with pytest.raises(SelectionError) as exc:
        pick([], list(TRIGGERS))
    assert exc.value.code == "no_tasks_selected"


def test_an_unknown_task_is_an_error_naming_it():
    with pytest.raises(SelectionError) as exc:
        pick(["c1", "wizardry"])
    assert (exc.value.code, exc.value.value) == ("unknown_task", "wizardry")


def test_an_unknown_condition_is_an_error_naming_it():
    with pytest.raises(SelectionError) as exc:
        pick(["c1"], ["stroke", "gout"])
    assert (exc.value.code, exc.value.value) == ("unknown_condition", "gout")


def test_a_condition_code_is_not_a_task_code_and_the_other_way_round():
    with pytest.raises(SelectionError):
        pick(["stroke"])
    with pytest.raises(SelectionError):
        pick(["c1"], ["c1"])


def test_every_rule_has_a_message_and_the_selection_exposes_it():
    assert pick(["c1"]).message == RULE_MESSAGES["carer_only"]
    assert pick(["c1", "n1"], ["stroke"]).message == RULE_MESSAGES["both_with_special_condition"]
    assert set(RULE_MESSAGES) == {
        "carer_only", "nurse_only", "carer_only_special_condition", "nurse_only_special_condition",
        "both_with_special_condition", "both_no_condition_nurse", "both_no_condition_combo"}

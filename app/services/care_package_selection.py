"""Care packages: which package family does a selection of tasks and conditions lead to? (pure, no database)

The patient no longer chooses a provider category: the system derives it from what they pick (Care Services Document, general
note 4). The rules, with the PDF's wording where it speaks and a named, configurable rule where it does not
(docs/plans/2026-11-30-care-packages.md section 5):

* only carer tasks -> the carer family; only nurse tasks -> the nurse family;
* both categories AND at least one special condition (stroke, dementia, Alzheimer's disease, multiple sclerosis, urinary or
  fecal incontinence, cancer, fracture, sickle-cell crisis, cataract, glaucoma, COPD) -> the combo family;
* both categories and no special condition: the PDF offers the combo only with a condition. ``SelectionRules.mixed_without_condition``
  says what happens instead (default ``nurse``: a nurse can do personal care, a carer cannot do nursing);
* a special condition on a single-category selection promotes to the combo only if ``condition_alone_promotes_to_combo``
  (default False: the PDF says the combo "must involve both" categories);
* "skip this option" = the patient chose no conditions, which means no triggers;
* conditions that are not triggers are ignored here (the order keeps them for the caregiver);
* an empty selection, or a code the catalogue does not know, is an error (a stale or mistyped list must not be guessed at).

The catalogue (task code -> category, condition code -> triggers the combo) is passed in, so this module never reads the database.
"""

from dataclasses import dataclass
from typing import Iterable, List, Mapping, Tuple

FAMILY_CARER, FAMILY_NURSE, FAMILY_COMBO = "carer", "nurse", "combo"

RULE_CARER_ONLY = "carer_only"
RULE_NURSE_ONLY = "nurse_only"
RULE_CARER_ONLY_SPECIAL = "carer_only_special_condition"
RULE_NURSE_ONLY_SPECIAL = "nurse_only_special_condition"
RULE_BOTH_SPECIAL = "both_with_special_condition"
RULE_BOTH_NO_CONDITION_NURSE = "both_no_condition_nurse"
RULE_BOTH_NO_CONDITION_COMBO = "both_no_condition_combo"

RULE_MESSAGES = {
    RULE_CARER_ONLY: "The tasks you chose are done by carers, so we matched you with the Carers package.",
    RULE_NURSE_ONLY: "The tasks you chose are done by nurses, so we matched you with the Nurses package.",
    RULE_CARER_ONLY_SPECIAL: "Because of the condition you chose, we matched you with the Combo package (nurses and carers).",
    RULE_NURSE_ONLY_SPECIAL: "Because of the condition you chose, we matched you with the Combo package (nurses and carers).",
    RULE_BOTH_SPECIAL: ("You chose tasks for both carers and nurses and a condition that needs both, "
                        "so we matched you with the Combo package."),
    RULE_BOTH_NO_CONDITION_NURSE: ("You chose tasks for both carers and nurses. Nurses can do both, "
                                   "so we matched you with the Nurses package."),
    RULE_BOTH_NO_CONDITION_COMBO: "You chose tasks for both carers and nurses, so we matched you with the Combo package.",
}

MIXED_FAMILIES = (FAMILY_NURSE, FAMILY_COMBO)


@dataclass(frozen=True)
class SelectionCatalogue:
    """What selection needs to know: each task's category ('carer'/'nurse') and whether each condition triggers the combo."""
    task_categories: Mapping[str, str]
    condition_triggers: Mapping[str, bool]


@dataclass(frozen=True)
class SelectionRules:
    mixed_without_condition: str = FAMILY_NURSE
    condition_alone_promotes_to_combo: bool = False

    def __post_init__(self) -> None:
        if self.mixed_without_condition not in MIXED_FAMILIES:
            raise ValueError(f"mixed_without_condition must be one of {MIXED_FAMILIES}")


@dataclass(frozen=True)
class Selection:
    family: str
    rule: str
    trigger_conditions: Tuple[str, ...]
    carer_task_codes: Tuple[str, ...]
    nurse_task_codes: Tuple[str, ...]

    @property
    def message(self) -> str:
        return RULE_MESSAGES[self.rule]


class SelectionError(Exception):
    """The selection cannot be turned into a family. ``code`` is stable (the app switches on it); ``value`` is the offending code, if any."""

    def __init__(self, code: str, message: str, value: str = ""):
        super().__init__(message)
        self.code, self.message, self.value = code, message, value


def _unique(codes: Iterable[str]) -> List[str]:
    return list(dict.fromkeys(codes))


def select_family(
    task_codes: Iterable[str],
    condition_codes: Iterable[str],
    catalogue: SelectionCatalogue,
    rules: SelectionRules = SelectionRules(),
) -> Selection:
    tasks = _unique(task_codes)
    conditions = _unique(condition_codes)
    if not tasks:
        raise SelectionError("no_tasks_selected", "Choose at least one task.")
    for code in tasks:
        if code not in catalogue.task_categories:
            raise SelectionError("unknown_task", f"Unknown task: {code}", code)
    for code in conditions:
        if code not in catalogue.condition_triggers:
            raise SelectionError("unknown_condition", f"Unknown condition: {code}", code)

    carer_tasks = tuple(c for c in tasks if catalogue.task_categories[c] == "carer")
    nurse_tasks = tuple(c for c in tasks if catalogue.task_categories[c] == "nurse")
    triggers = tuple(c for c in conditions if catalogue.condition_triggers[c])

    def result(family: str, rule: str) -> Selection:
        return Selection(family, rule, triggers, carer_tasks, nurse_tasks)

    if carer_tasks and nurse_tasks:
        if triggers:
            return result(FAMILY_COMBO, RULE_BOTH_SPECIAL)
        if rules.mixed_without_condition == FAMILY_COMBO:
            return result(FAMILY_COMBO, RULE_BOTH_NO_CONDITION_COMBO)
        return result(FAMILY_NURSE, RULE_BOTH_NO_CONDITION_NURSE)
    if carer_tasks:
        if triggers and rules.condition_alone_promotes_to_combo:
            return result(FAMILY_COMBO, RULE_CARER_ONLY_SPECIAL)
        return result(FAMILY_CARER, RULE_CARER_ONLY)
    if triggers and rules.condition_alone_promotes_to_combo:
        return result(FAMILY_COMBO, RULE_NURSE_ONLY_SPECIAL)
    return result(FAMILY_NURSE, RULE_NURSE_ONLY)

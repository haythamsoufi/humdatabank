"""How each monitoring question is entered on the country form.

Pure functions, no database access. The importer turns the result into form items and the
analysis reads stored matrix cells back with :func:`reported_total`.

A question is one of:

* a **single value** (number, percentage, yes/no, text);
* a **monthly** matrix when its disaggregation includes month. Each round collects three
  months, each with a Planned and an Actual column. Rows are Male, Female and Unknown when
  the question is also split by sex, otherwise a single Total row;
* a **five_point** matrix for a household-survey scale (All, Most, Half, Some, None): one
  percentage per response, which must add up to 100;
* a **survey_category** matrix for a household survey whose result is one category of
  several (Food Consumption Score: Poor, Borderline, Acceptable): the number of households
  in each category and the total surveyed, so the others are reported with the target one.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

from plugins.global_award.constants import (
    DEFAULT_SURVEY_CATEGORIES,
    FIVE_POINT_SCALE_CODES,
    SURVEY_CATEGORY_CODES,
)

KIND_MONTHLY = "monthly"
KIND_FIVE_POINT = "five_point"
KIND_SURVEY_CATEGORY = "survey_category"

MONTHS_PER_ROUND = 3
# Built-in form token for month N of the assignment's quarter (see VariableResolutionService).
MONTH_TOKEN_PREFIX = "assignment_month_"
PLANNED = "planned"
ACTUAL = "actual"
SEX_ROWS = ("Male", "Female", "Unknown")
TOTAL_ROW = "Total"
FIVE_POINT_ROWS = ("All", "Most", "Half", "Some", "None")
PERCENT_COLUMN = "pct"
PERCENT_TARGET = 100

FIVE_POINT_HINT = (
    "Enter the percentage of surveyed households for each response. The five percentages "
    "must add up to 100. Half means about half; Some means less than half. The planned "
    "percentage in the logframe is a country-planning benchmark, not the survey result."
)

HOUSEHOLDS_COLUMN = "households"
SURVEY_TOTAL_ROW = "Total surveyed"
# The category the logframe target is set for (FS01: "households with acceptable FCS").
SURVEY_TARGET_CATEGORY = "Acceptable"
SURVEY_CATEGORY_HINT = (
    "Enter the number of surveyed households in each category and the total number of "
    "households surveyed in this round. Report every category, not only the one the "
    "logframe sets a target for. The categories should add up to the total surveyed. "
    "The planned percentage in the logframe is a country-planning benchmark, not the "
    "survey result."
)


def month_column(month: int, kind: str) -> str:
    """Column code such as ``m1_actual``; the code is what saved cell keys end with."""
    return f"m{month}_{kind}"


def _measure(question: Any) -> str:
    return (getattr(question, "measurement_type", "") or "").strip().casefold()


def question_item_type(question: Any, fallback: str = "number") -> str:
    """Stored data type for a single-value question, from its "Type of measurement"."""
    measure = _measure(question)
    unit = (getattr(question, "unit", "") or "").casefold()
    if measure.startswith("yes/no") or measure == "yes_no":
        return "yesno"
    if measure.startswith("percent"):
        return "percentage"
    if measure.startswith("text"):
        return "textarea"
    if measure.startswith("number") and "mean" in unit and "median" in unit:
        return "textarea"
    if measure.startswith(("number", "currency")):
        return "number"
    return fallback


def _is_percent_question(question: Any) -> bool:
    """A percentage question, including one whose only clue is a percent unit.

    The mastersheet in some annexes has no "Type of measurement" column, so the question
    arrives untyped and the unit ("Percent (of beneficiary households)") is all there is.
    """
    measure = _measure(question)
    if measure.startswith("percent"):
        return True
    if measure:
        return False
    return "percent" in (getattr(question, "unit", "") or "").casefold()


def _is_decimal_measure(question: Any) -> bool:
    unit = (getattr(question, "unit", "") or "").casefold()
    return _measure(question).startswith("currency") or "usd" in unit or "percent" in unit


def entry_kind(indicator: Any, question: Any) -> Optional[str]:
    """Which matrix a question needs, or ``None`` for an ordinary single-value item."""
    code = (getattr(indicator, "display_code", "") or "").strip().upper()
    if code in FIVE_POINT_SCALE_CODES and _is_percent_question(question):
        return KIND_FIVE_POINT
    # A workbook without "Type of measurement" leaves it blank; that still counts.
    measure = _measure(question)
    if code in SURVEY_CATEGORY_CODES and (not measure or measure.startswith("percent")):
        return KIND_SURVEY_CATEGORY
    if "month" in (getattr(question, "disaggregation", "") or "").casefold():
        return KIND_MONTHLY
    return None


def month_rule(aggregation_rule: str) -> str:
    """How the months of a round combine: ``max`` for "Highest month", else ``sum``."""
    return "max" if re.match(r"\s*highest month", aggregation_rule or "", flags=re.IGNORECASE) else "sum"


def monthly_matrix_config(question: Any) -> Dict[str, Any]:
    decimals = _is_decimal_measure(question)
    columns: List[Dict[str, Any]] = []
    for month in range(1, MONTHS_PER_ROUND + 1):
        # Core resolves this to the cycle's calendar month (Oct 2026); the column codes below
        # stay fixed so saved cells do not depend on the cycle.
        group = f"[{MONTH_TOKEN_PREFIX}{month}]"
        for kind, label in ((PLANNED, "Planned"), (ACTUAL, "Actual")):
            column: Dict[str, Any] = {
                "name": month_column(month, kind),
                "type": "number_decimal" if decimals else "number_whole",
                "name_translations": {"en": label},
                "group": group,
            }
            if decimals:
                column["decimals"] = 2
            columns.append(column)
    by_sex = "sex" in (getattr(question, "disaggregation", "") or "").casefold()
    rows = [{"text": name} for name in (SEX_ROWS if by_sex else (TOTAL_ROW,))]
    return {
        "type": "matrix",
        "row_mode": "manual",
        "columns": columns,
        "rows": rows,
        "show_row_totals": False,
        "show_column_totals": by_sex,
    }


def five_point_matrix_config() -> Dict[str, Any]:
    return {
        "type": "matrix",
        "row_mode": "manual",
        "columns": [
            {
                "name": PERCENT_COLUMN,
                "type": "number_decimal",
                "decimals": 2,
                "name_translations": {"en": "% of surveyed households"},
                "total_must_equal": PERCENT_TARGET,
            }
        ],
        "rows": [{"text": name} for name in FIVE_POINT_ROWS],
        "show_row_totals": False,
        "show_column_totals": True,
    }


def survey_categories(indicator: Any) -> List[str]:
    """The response categories to collect: those the ITT lists for the indicator, else the default."""
    found = [
        " ".join(str(name).split())
        for name in (getattr(indicator, "response_categories", None) or [])
        if str(name or "").strip()
    ]
    unique = list(dict.fromkeys(found))
    return unique or list(DEFAULT_SURVEY_CATEGORIES)


def survey_category_matrix_config(categories: Sequence[str]) -> Dict[str, Any]:
    """One row per category plus the total surveyed, one column of household counts."""
    rows = [{"text": name} for name in categories if name.casefold() != SURVEY_TOTAL_ROW.casefold()]
    rows.append({"text": SURVEY_TOTAL_ROW})
    return {
        "type": "matrix",
        "row_mode": "manual",
        "columns": [
            {
                "name": HOUSEHOLDS_COLUMN,
                "type": "number_whole",
                "name_translations": {"en": "Households"},
            }
        ],
        "rows": rows,
        "show_row_totals": False,
        "show_column_totals": False,
    }


def build_entry(indicator: Any, question: Any) -> Optional[Dict[str, Any]]:
    """The matrix for a question: ``{kind, matrix_config, hint_text?, month_rule?}``, or ``None``."""
    kind = entry_kind(indicator, question)
    if kind == KIND_FIVE_POINT:
        return {"kind": kind, "matrix_config": five_point_matrix_config(), "hint_text": FIVE_POINT_HINT}
    if kind == KIND_SURVEY_CATEGORY:
        return {
            "kind": kind,
            "matrix_config": survey_category_matrix_config(survey_categories(indicator)),
            "hint_text": SURVEY_CATEGORY_HINT,
        }
    if kind == KIND_MONTHLY:
        return {
            "kind": kind,
            "matrix_config": monthly_matrix_config(question),
            "month_rule": month_rule(getattr(indicator, "aggregation_rule", "")),
        }
    return None


def indicator_value_question(indicator: Any, questions: Sequence[Any]) -> Optional[Any]:
    """The question whose answer is the indicator's result, or ``None`` when it is calculated.

    A percentage question is the result of a percentage indicator. A percentage indicator
    asked as counts (for example sites observed and how many had a facility) has no single
    answer: the result is worked out from the parts. When the first question only asks
    whether a survey took place, the result is the last numeric question after it. Any
    other indicator's result is its first question.
    """
    questions = list(questions)
    for question in questions:
        if _measure(question).startswith("percent"):
            return question
    if "percent" in (getattr(indicator, "unit", "") or "").casefold():
        return None
    if len(questions) > 1 and _measure(questions[0]).startswith("yes/no"):
        numeric = [q for q in questions[1:] if _measure(q).startswith(("number", "currency"))]
        return numeric[-1] if numeric else None
    return questions[0] if questions else None


_SKIP_RULE = re.compile(r"if\s+question\s+(\d+)\s*(>=|<=|!=|=|>|<)\s*(.+)", re.IGNORECASE)
_NUMERIC_OPERATORS = {
    "=": "equal_to",
    "!=": "not_equal_to",
    ">": "greater_than",
    ">=": "greater_than_or_equal_to",
    "<": "less_than",
    "<=": "less_than_or_equal_to",
}


def parse_skip_logic(skip_logic: str) -> Optional[Dict[str, str]]:
    """``"If question 1 = Yes"`` -> ``{"question": "1", "operator": "=", "value": "Yes"}``."""
    match = _SKIP_RULE.match((skip_logic or "").strip().rstrip("."))
    if not match:
        return None
    return {"question": match.group(1), "operator": match.group(2), "value": match.group(3).strip()}


def skip_condition(skip_logic: str, target_type: str, target_id: int) -> Optional[Dict[str, str]]:
    """A form condition on the earlier question ``target_id``, or ``None`` when the rule
    cannot be expressed for that question's type.

    A matrix can only be tested for "has a value", so ``> 0`` on a monthly question becomes
    "is not empty".
    """
    rule = parse_skip_logic(skip_logic)
    if rule is None:
        return None
    item_id = str(target_id)
    value = rule["value"]
    if target_type == "yesno":
        answer = value.casefold()
        if rule["operator"] not in ("=", "!=") or answer not in ("yes", "no"):
            return None
        is_yes = (answer == "yes") == (rule["operator"] == "=")
        return {"item_id": item_id, "condition_type": "is_yes" if is_yes else "is_no", "value": ""}
    if target_type in ("number", "percentage"):
        try:
            float(value.replace(",", ""))
        except ValueError:
            return None
        return {
            "item_id": item_id,
            "condition_type": _NUMERIC_OPERATORS[rule["operator"]],
            "value": value.replace(",", ""),
        }
    if target_type == "matrix":
        return {"item_id": item_id, "condition_type": "is_not_empty", "value": ""}
    return None


def _cell_number(raw: Any) -> Optional[float]:
    if isinstance(raw, dict):
        raw = raw.get("modified") if raw.get("modified") not in (None, "") else raw.get("original")
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    try:
        return float(str(raw).replace(",", "").strip())
    except ValueError:
        return None


def survey_share(disagg_data: Any) -> Optional[float]:
    """Households in the target category over households surveyed, as a fraction (0.7 = 70%).

    ``None`` until both are entered and the total surveyed is above zero. It is a fraction
    because the logframe states its targets that way (0.7).
    """
    if not isinstance(disagg_data, dict):
        return None
    target = _cell_number(disagg_data.get(f"{SURVEY_TARGET_CATEGORY}_{HOUSEHOLDS_COLUMN}"))
    total = _cell_number(disagg_data.get(f"{SURVEY_TOTAL_ROW}_{HOUSEHOLDS_COLUMN}"))
    if target is None or total is None or total <= 0:
        return None
    return target / total


def is_ratio_entry(entry: Optional[dict]) -> bool:
    """True when the indicator's figure is a share (so countries are averaged, not added up)."""
    return isinstance(entry, dict) and entry.get("kind") == KIND_SURVEY_CATEGORY


def reported_total(disagg_data: Any, entry: Optional[dict]) -> Optional[float]:
    """The round's reported figure from a matrix, or ``None`` when nothing was entered.

    A monthly matrix adds up the Actual cells of each month (every row), then combines the
    months by the indicator's rule (sum, or the highest month). A survey-category matrix gives
    the target category's share of the households surveyed (see :func:`survey_share`). Other
    matrices have no single figure.
    """
    if is_ratio_entry(entry):
        return survey_share(disagg_data)
    if not isinstance(disagg_data, dict) or not isinstance(entry, dict) or entry.get("kind") != KIND_MONTHLY:
        return None
    per_month: Dict[int, float] = {}
    for month in range(1, MONTHS_PER_ROUND + 1):
        suffix = f"_{month_column(month, ACTUAL)}"
        values = [
            number
            for key, raw in disagg_data.items()
            if isinstance(key, str) and key.endswith(suffix)
            for number in (_cell_number(raw),)
            if number is not None
        ]
        if values:
            per_month[month] = sum(values)
    if not per_month:
        return None
    if entry.get("month_rule") == "max":
        return max(per_month.values())
    return sum(per_month.values())

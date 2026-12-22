"""How each monitoring question is entered on the country form.

Pure functions, no database access. The importer turns the result into form items and the
analysis reads stored matrix cells back with :func:`reported_total`.

A question is one of:

* a **single value** (number, percentage, yes/no, text);
* a **monthly** matrix when its disaggregation includes month. Each round collects three
  months. The column header is that month of the cycle, with no planned column. Rows are
  Male, Female and Unknown when the question is also split by sex, otherwise a single
  Total row;
* a **percent_scale** matrix for a household-survey scale: one percentage per answer
  option, which must add up to 100. Basic needs uses All … None plus Do not wish to
  respond; satisfaction uses Very satisfied … Very dissatisfied plus Do not know and
  Do not wish to respond;
* an **item_type** matrix for non-food items: the National Society adds one row per
  item type, with the number distributed in each month and the actual cost per item
  in USD;
* a **survey_category** matrix for a household survey whose result is one category of
  several (Food Consumption Score: Poor, Borderline, Acceptable): the number of households
  in each category and the total surveyed, so the others are reported with the target one;
* a **mean_median** matrix when the question asks for both a mean and a median (the rCSI
  score): one number for each. The indicator's figure is the median;
* a **yes_no_choice** matrix when one yes/no is asked per criterion. The rows are the
  named parts of the question's disaggregation (``Scalable: … Timely: …``). A Yes tick
  and a No tick sit on each row, and only one of them can be ticked. The National
  Society meets the indicator when every row is Yes.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

from plugins.global_award.constants import (
    BASIC_NEEDS_POSITIVE_ROWS,
    BASIC_NEEDS_ROWS,
    BASIC_NEEDS_SCALE_CODES,
    CRITERIA_CHOICE_CODES,
    CRITERIA_CHOICE_ROWS,
    DEFAULT_SURVEY_CATEGORIES,
    NFI_ITEM_TYPE_CODES,
    NFI_LOOKUP_DISPLAY_COLUMN,
    SATISFACTION_POSITIVE_ROWS,
    SATISFACTION_ROWS,
    SATISFACTION_SCALE_CODES,
    SURVEY_CATEGORY_CODES,
    is_form_hidden,
)

KIND_MONTHLY = "monthly"
KIND_FIVE_POINT = "five_point"
KIND_PERCENT_SCALE = "percent_scale"
KIND_ITEM_TYPE = "item_type"
KIND_SURVEY_CATEGORY = "survey_category"
KIND_MEAN_MEDIAN = "mean_median"
KIND_YES_NO_CHOICE = "yes_no_choice"
KIND_CATEGORY_COUNT = "category_count"
COUNT_COLUMN = "count"

MONTHS_PER_ROUND = 3
# Built-in form token for month N of the assignment's quarter (see VariableResolutionService).
MONTH_TOKEN_PREFIX = "assignment_month_"
ACTUAL = "actual"
SEX_ROWS = ("Male", "Female", "Unknown")
TOTAL_ROW = "Total"
FIVE_POINT_ROWS = BASIC_NEEDS_ROWS
PERCENT_COLUMN = "pct"
PERCENT_TARGET = 100
COST_COLUMN = "cost_usd"

HOUSEHOLDS_COLUMN = "households"
SURVEY_TOTAL_ROW = "Total surveyed"
# The category the logframe target is set for (FS01: "households with acceptable FCS").
SURVEY_TARGET_CATEGORY = "Acceptable"

MEAN_COLUMN = "mean"
MEDIAN_COLUMN = "median"
SCORE_ROW = "rCSI"

YES_COLUMN = "yes"
NO_COLUMN = "no"
# Columns that share this name are one choice: ticking one clears the others on that row.
YES_NO_EXCLUSIVE_GROUP = "yes_no"


def month_column(month: int) -> str:
    """Column code such as ``m1_actual``; saved cell keys end with this and do not follow the cycle.

    The ``_actual`` suffix stays so answers saved before the planned columns were removed
    still load. The visible header is the calendar month, not this code.
    """
    return f"m{month}_{ACTUAL}"


def _measure(question: Any) -> str:
    return (getattr(question, "measurement_type", "") or "").strip().casefold()


def question_item_type(question: Any, fallback: str = "number") -> str:
    """Stored data type for a single-value question, from its "Type of measurement"."""
    measure = _measure(question)
    if measure.startswith("yes/no") or measure == "yes_no":
        return "yesno"
    if measure.startswith("percent"):
        return "percentage"
    if measure.startswith("select multiple") or measure.startswith("multiple"):
        return "multiple_choice"
    if measure.startswith("select one") or measure.startswith("single"):
        return "single_choice"
    if measure.startswith("date"):
        return "date"
    if measure.startswith("text"):
        return "textarea"
    if measure.startswith(("number", "currency")):
        return "number"
    return fallback


_PAREN_LIST = re.compile(r"\(([^)]+)\)")
_HAZARD_COUNT = re.compile(r"^\d+\s+types(?:,?\s*including)?$", re.IGNORECASE)


def options_from_disaggregation(text: str) -> List[str]:
    """Choice labels written in parentheses, split on semicolons.

    ``Modality (cash; vouchers)`` -> ``["cash", "vouchers"]``. A hazard list that
    ends with ``Other with specification`` drops that token; the form's Other box
    collects the specification. A count such as ``24 types, including`` is a
    placeholder, not a choice, so the caller can reuse the enumerated hazard list.
    """
    blob = " ".join(str(text or "").split())
    lists = re.findall(r"\(([^()]*;[^()]*)\)", blob)
    inner = lists[-1] if lists else ""
    if not inner:
        match = _PAREN_LIST.search(blob)
        if not match:
            return []
        inner = match.group(1)
    inner = re.sub(r"^select one from the hazard list\s*\(\s*", "", inner, flags=re.IGNORECASE)
    inner = re.sub(r"^\d+\s+types:\s*", "", inner, flags=re.IGNORECASE)
    names = []
    for part in re.split(r";", inner):
        name = part.strip(" .")
        name = re.sub(r",?\s*other(?:\s+with specification)?$", "", name, flags=re.IGNORECASE).strip(" .")
        if not name:
            continue
        if name.casefold().startswith("other"):
            continue
        if _HAZARD_COUNT.fullmatch(name):
            continue
        names.append(name)
    return names


def allows_other_option(text: str) -> bool:
    return "other" in (text or "").casefold()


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


def _is_mean_median_question(question: Any) -> bool:
    """A number asked as both a mean and a median, such as the rCSI score."""
    measure = _measure(question)
    if measure and not measure.startswith("number"):
        return False
    blob = f"{getattr(question, 'unit', '')} {getattr(question, 'text', '')}".casefold()
    return "mean" in blob and "median" in blob


def _is_decimal_measure(question: Any) -> bool:
    unit = (getattr(question, "unit", "") or "").casefold()
    return _measure(question).startswith("currency") or "usd" in unit or "percent" in unit


# "Scalable: Is the National Society …? Timely: …" in the disaggregation column.
_CRITERION_MARK = re.compile(r"(?:^|\s)([A-Z][A-Za-z]+):\s+")


def criteria_from_disaggregation(text: str) -> List[tuple]:
    """Named criteria written in a disaggregation cell, as ``(name, definition)``.

    A cell such as ``Scalable: Is the Society able to …? Timely: …`` is one row per
    name. Anything else (``Sex; month``, ``None``, a single note) is not a row list.
    """
    blob = " ".join(str(text or "").split())
    marks = list(_CRITERION_MARK.finditer(blob))
    if len(marks) < 2:
        return []
    rows: List[tuple] = []
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(blob)
        name = mark.group(1).strip()
        detail = blob[mark.end() : end].strip()
        if name and detail:
            rows.append((name, detail))
    return rows if len(rows) >= 2 else []


def _is_yesno_measure(question: Any) -> bool:
    measure = _measure(question)
    return not measure or measure.startswith("yes/no") or measure == "yes_no"


def criteria_choice_rows(indicator: Any, question: Any) -> List[Dict[str, Any]]:
    """Rows for a yes/no-per-criterion table, or empty when this question is not one.

    The disaggregation column supplies the rows when it names them. Otherwise a listed
    indicator code keeps the built-in Scalable / Timely / Accountable rows.
    """
    if not _is_yesno_measure(question):
        return []
    # A blank measure is only trusted for the listed indicator codes. For any other
    # indicator, a disaggregation such as ``Sex: Male, Female Age: 0-17`` must not turn
    # a question into a yes/no table: the question has to say it is yes/no.
    explicit_yesno = bool(_measure(question))
    parsed = criteria_from_disaggregation(getattr(question, "disaggregation", "")) if explicit_yesno else []
    if parsed:
        return [
            {"text": name, "name_translations": {"en": f"{name}: {detail}"}}
            for name, detail in parsed
        ]
    # The 22 Dec annex asks Scalable, Timely and Accountable as three yes/no questions.
    if re.match(r"^(scalable|timely|accountable)\s*:", (getattr(question, "text", "") or "").strip(), re.IGNORECASE):
        return []
    code = (getattr(indicator, "display_code", "") or "").strip().upper()
    if code in CRITERIA_CHOICE_CODES:
        return [{"text": name} for name in CRITERIA_CHOICE_ROWS]
    return []


def _disaggregation(question: Any) -> str:
    return (getattr(question, "disaggregation", "") or "").casefold()


def percent_scale_rows(indicator: Any) -> tuple:
    """Answer options for a perception-scale indicator, or empty when it is not one."""
    code = (getattr(indicator, "display_code", "") or "").strip().upper()
    if code in SATISFACTION_SCALE_CODES:
        return SATISFACTION_ROWS
    if code in BASIC_NEEDS_SCALE_CODES:
        return BASIC_NEEDS_ROWS
    return ()


def entry_kind(indicator: Any, question: Any) -> Optional[str]:
    """Which matrix a question needs, or ``None`` for an ordinary single-value item."""
    code = (getattr(indicator, "display_code", "") or "").strip().upper()
    if percent_scale_rows(indicator) and _is_percent_question(question):
        return KIND_PERCENT_SCALE
    # A workbook without "Type of measurement" leaves it blank; that still counts.
    measure = _measure(question)
    if code in SURVEY_CATEGORY_CODES and (not measure or measure.startswith("percent")):
        return KIND_SURVEY_CATEGORY
    if criteria_choice_rows(indicator, question):
        return KIND_YES_NO_CHOICE
    if _is_mean_median_question(question):
        return KIND_MEAN_MEDIAN
    # Item type before month: "Item type; month" is a table of item types, not a Total row.
    if "item type" in _disaggregation(question) or (
        code in NFI_ITEM_TYPE_CODES and (
            measure.startswith(("number", "currency")) or "number" in measure
        )
    ):
        return KIND_ITEM_TYPE
    if "organisation type" in _disaggregation(question) or "organization type" in _disaggregation(question):
        return KIND_CATEGORY_COUNT
    if "month" in _disaggregation(question):
        return KIND_MONTHLY
    return None


def month_rule(aggregation_rule: str) -> str:
    """How the months of a round combine: ``max`` for "Highest month", else ``sum``."""
    return "max" if re.match(r"\s*highest month", aggregation_rule or "", flags=re.IGNORECASE) else "sum"


def monthly_matrix_config(question: Any) -> Dict[str, Any]:
    decimals = _is_decimal_measure(question)
    columns: List[Dict[str, Any]] = []
    for month in range(1, MONTHS_PER_ROUND + 1):
        # The label resolves to the cycle's calendar month (Oct 2026). It is the only header:
        # there is no group, so no Planned/Actual row under it. The token must not go in
        # ``name`` — saved cell keys are built from the column code.
        column: Dict[str, Any] = {
            "name": month_column(month),
            "type": "number_decimal" if decimals else "number_whole",
            "name_translations": {"en": f"[{MONTH_TOKEN_PREFIX}{month}]"},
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


def percent_scale_matrix_config(rows: Sequence[str]) -> Dict[str, Any]:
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
        "rows": [{"text": name} for name in rows],
        "show_row_totals": False,
        "show_column_totals": True,
    }


def five_point_matrix_config() -> Dict[str, Any]:
    return percent_scale_matrix_config(BASIC_NEEDS_ROWS)


def item_type_matrix_config(question: Any) -> Dict[str, Any]:
    """Dynamic rows: one item type, monthly quantities, and cost per item in USD.

    ``lookup_list_id`` is filled in at import, once the lookup list exists.
    """
    columns: List[Dict[str, Any]] = []
    if "month" in _disaggregation(question):
        for month in range(1, MONTHS_PER_ROUND + 1):
            columns.append(
                {
                    "name": month_column(month),
                    "type": "number_whole",
                    "name_translations": {"en": f"[{MONTH_TOKEN_PREFIX}{month}]"},
                }
            )
    else:
        columns.append(
            {
                "name": "items",
                "type": "number_whole",
                "name_translations": {"en": "Number of items"},
            }
        )
    columns.append(
        {
            "name": COST_COLUMN,
            "type": "number_decimal",
            "decimals": 2,
            "name_translations": {"en": "Cost per item (USD)"},
            # Unit cost is not a count: row totals stay the number of items, and
            # activation slices repeat the cost instead of adding it up.
            "include_in_row_total": False,
        }
    )
    return {
        "type": "matrix",
        "row_mode": "list_library",
        "allow_other": True,
        "list_display_column": NFI_LOOKUP_DISPLAY_COLUMN,
        "search_placeholder": "Search or type an item type…",
        "columns": columns,
        "rows": [],
        "show_row_totals": "month" in _disaggregation(question),
        "show_column_totals": True,
    }


def category_count_rows(question: Any) -> List[str]:
    """Row labels for a count-by-category matrix, from the disaggregation cell."""
    return options_from_disaggregation(getattr(question, "disaggregation", "") or "")


def category_count_matrix_config(rows: Sequence[str]) -> Dict[str, Any]:
    """One number per named category. The indicator value is the sum of the rows."""
    return {
        "type": "matrix",
        "row_mode": "manual",
        "columns": [
            {
                "name": COUNT_COLUMN,
                "type": "number_whole",
                "name_translations": {"en": "Number"},
            }
        ],
        "rows": [{"text": name} for name in rows],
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


def mean_median_matrix_config() -> Dict[str, Any]:
    """One row, two numbers: the mean and the median of the same score."""
    column = {
        "type": "number_decimal",
        "decimals": 2,
    }
    return {
        "type": "matrix",
        "row_mode": "manual",
        "columns": [
            {**column, "name": MEAN_COLUMN, "name_translations": {"en": "Mean"}},
            {**column, "name": MEDIAN_COLUMN, "name_translations": {"en": "Median"}},
        ],
        "rows": [{"text": SCORE_ROW}],
        "show_row_totals": False,
        "show_column_totals": False,
    }


def yes_no_choice_matrix_config(rows: Sequence[Any] = CRITERIA_CHOICE_ROWS) -> Dict[str, Any]:
    """One row per criterion, with a Yes tick and a No tick that cannot both be selected.

    ``rows`` is a list of names, or of row dicts that already carry ``text``.
    """
    tick = {"type": "tick", "exclusive_group": YES_NO_EXCLUSIVE_GROUP}
    built = []
    for row in rows:
        built.append(row if isinstance(row, dict) else {"text": row})
    return {
        "type": "matrix",
        "row_mode": "manual",
        "columns": [
            {**tick, "name": YES_COLUMN, "name_translations": {"en": "Yes"}},
            {**tick, "name": NO_COLUMN, "name_translations": {"en": "No"}},
        ],
        "rows": built,
        "show_row_totals": False,
        "show_column_totals": False,
    }


def build_entry(indicator: Any, question: Any) -> Optional[Dict[str, Any]]:
    """The matrix for a question: ``{kind, matrix_config, month_rule?}``, or ``None``."""
    kind = entry_kind(indicator, question)
    if kind in (KIND_FIVE_POINT, KIND_PERCENT_SCALE):
        rows = percent_scale_rows(indicator) or BASIC_NEEDS_ROWS
        return {
            "kind": KIND_PERCENT_SCALE,
            "matrix_config": percent_scale_matrix_config(rows),
        }
    if kind == KIND_ITEM_TYPE:
        return {
            "kind": kind,
            "matrix_config": item_type_matrix_config(question),
            "month_rule": month_rule(getattr(indicator, "aggregation_rule", "")),
        }
    if kind == KIND_SURVEY_CATEGORY:
        return {
            "kind": kind,
            "matrix_config": survey_category_matrix_config(survey_categories(indicator)),
        }
    if kind == KIND_MEAN_MEDIAN:
        return {"kind": kind, "matrix_config": mean_median_matrix_config()}
    if kind == KIND_YES_NO_CHOICE:
        return {
            "kind": kind,
            "matrix_config": yes_no_choice_matrix_config(criteria_choice_rows(indicator, question)),
        }
    if kind == KIND_CATEGORY_COUNT:
        rows = category_count_rows(question)
        if not rows:
            return None
        return {"kind": kind, "matrix_config": category_count_matrix_config(rows)}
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
# "If question 1 = Yes" or "If P3-1 = Yes". Several of these can be joined with ";".
_SKIP_CLAUSE = re.compile(
    r"if\s+(?:question\s+)?([A-Za-z][A-Za-z0-9.-]*|\d+)\s*(>=|<=|!=|=|>|<)\s*(.+)",
    re.IGNORECASE,
)
_SKIP_NOT_YES = re.compile(
    r"if\s+question\s+(\d+)\s+is\s+not\s+yes",
    re.IGNORECASE,
)
_SKIP_REQUIRED_IF = re.compile(
    r"required if question\s+(\d+)\s*(>=|<=|!=|=|>|<)\s*(.+)",
    re.IGNORECASE,
)
_SKIP_PER_ACTIVATION = re.compile(r"^per(?:\s+pillar\s*3)?\s+activation$", re.IGNORECASE)
_SKIP_SECTORS = re.compile(r"for sectors selected in\s+([A-Za-z0-9-]+)", re.IGNORECASE)
_SKIP_MODALITY = re.compile(
    r"if\s+([A-Za-z0-9.-]+)\s+modality includes\s+(.+)",
    re.IGNORECASE,
)
_SKIP_OTHER_INDICATOR = re.compile(
    r"if\s+(?:pillar\s*2\s+country\s+and\s+)?([A-Za-z0-9.-]+)\s+question\s+(\d+)\s*=\s*(.+)",
    re.IGNORECASE,
)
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


def parse_skip_clauses(skip_logic: str) -> List[Dict[str, str]]:
    """Every skip clause in a cell, including the 22 Dec annex wording.

    ``If P3-1 = Yes; if question 1 = Yes``, ``If question 1 is not Yes``,
    ``None (required if question 1 > 0)``, ``Per activation``,
    ``If CC-CVA-02 modality includes vouchers``.
    """
    text = (skip_logic or "").strip()
    if not text:
        return []
    found: List[Dict[str, str]] = []
    if _SKIP_PER_ACTIVATION.match(text.rstrip(".")):
        found.append({"question": "activation", "operator": "=", "value": "Yes"})
        return found
    sectors = _SKIP_SECTORS.search(text)
    if sectors:
        # The 22 Dec sheet writes P1A-9 here; the sector question is the one before it.
        ref = sectors.group(1).upper()
        if ref == "P1A-9":
            ref = "P1A-8"
        found.append({"question": ref, "operator": "sectors", "value": ""})
        return found
    modality = _SKIP_MODALITY.search(text)
    if modality:
        found.append(
            {
                "question": modality.group(1),
                "operator": "contains",
                "value": modality.group(2).strip().rstrip("."),
            }
        )
        return found
    other = _SKIP_OTHER_INDICATOR.search(text)
    if other:
        found.append(
            {
                "question": f"{other.group(1).upper()}:{other.group(2)}",
                "operator": "=",
                "value": other.group(3).strip().rstrip("."),
                "pillar2": "yes" if "pillar 2" in text.casefold() else "",
            }
        )
        return found
    for piece in re.split(r";", text):
        piece = piece.strip().rstrip(".")
        if not piece:
            continue
        not_yes = _SKIP_NOT_YES.match(piece)
        if not_yes:
            found.append({"question": not_yes.group(1), "operator": "not_yes", "value": "Yes"})
            continue
        match = _SKIP_CLAUSE.match(piece)
        if not match:
            continue
        found.append(
            {
                "question": match.group(1),
                "operator": match.group(2),
                "value": match.group(3).strip().rstrip("."),
            }
        )
    return found


def condition_for_rule(rule: Dict[str, str], target_type: str, target_id: int) -> Optional[Dict[str, str]]:
    """A form condition on ``target_id`` for one parsed clause, or ``None`` when the
    rule cannot be expressed for that question's type.

    A matrix can only be tested for "has a value", so ``> 0`` on a monthly question becomes
    "is not empty".
    """
    item_id = str(target_id)
    value = rule["value"]
    if rule.get("operator") == "not_yes":
        return {"item_id": item_id, "condition_type": "not_equal_to", "value": "yes"}
    if rule.get("operator") == "contains":
        return {"item_id": item_id, "condition_type": "contains", "value": value}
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
    if target_type in ("matrix", "multiple_choice", "single_choice", "date", "text", "textarea"):
        if rule.get("operator") in (">", ">=") and target_type in ("text", "textarea", "date"):
            return {"item_id": item_id, "condition_type": "is_not_empty", "value": ""}
        if target_type == "matrix":
            return {"item_id": item_id, "condition_type": "is_not_empty", "value": ""}
        if rule.get("operator") in ("=", "!="):
            return {
                "item_id": item_id,
                "condition_type": "equal_to" if rule["operator"] == "=" else "not_equal_to",
                "value": value,
            }
        return {"item_id": item_id, "condition_type": "is_not_empty", "value": ""}
    return None


def skip_condition(skip_logic: str, target_type: str, target_id: int) -> Optional[Dict[str, str]]:
    """A form condition on the earlier question ``target_id``, or ``None`` when the rule
    cannot be expressed for that question's type.
    """
    rule = parse_skip_logic(skip_logic)
    if rule is None:
        return None
    return condition_for_rule(rule, target_type, target_id)


def _norm(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def question_signature(question: Any) -> tuple:
    """What makes two monitoring questions the same question, ignoring which indicator asks it."""
    return (
        _norm(getattr(question, "text", "")),
        _norm(getattr(question, "measurement_type", "")),
        _norm(getattr(question, "unit", "")),
        _norm(getattr(question, "disaggregation", "")),
        _norm(getattr(question, "skip_logic", "")),
        getattr(question, "required", None),
    )


def _result_question_number(indicator: Any) -> int:
    """The question that must stay on this indicator: its result, or the first when there is none."""
    questions = list(indicator.effective_questions())
    value = indicator_value_question(indicator, questions)
    if value is not None:
        return int(value.number)
    return int(questions[0].number) if questions else 1


class SharedOpening:
    """Leading questions asked once for every indicator in ``members``.

    ``members`` is in workbook order. The first keeps the shared items; the others
    drop their copies and show only the questions that follow the opening.
    """

    def __init__(self, section_key: str, length: int, members: Sequence[Any]):
        self.section_key = section_key
        self.length = length
        self.members = list(members)
        self.iso3: List[str] = []
        self.country_names: List[str] = []

    @property
    def lead_key(self) -> str:
        return self.members[0].key

    @property
    def codes(self) -> List[str]:
        return [member.display_code for member in self.members]


def shared_openings(indicators: Sequence[Any]) -> Dict[str, SharedOpening]:
    """Indicators in one section that open with the same questions share that opening.

    A shared opening is at least two questions long (the survey yes/no and the
    households surveyed, for example) and stops before any question that is an
    indicator's own result. The same wording in another section stays separate:
    a food survey and a cash survey are not one question. Returns
    ``indicator.key -> opening`` for every member, lead included.
    """
    by_section: Dict[str, List[Any]] = {}
    for indicator in indicators:
        if is_form_hidden(getattr(indicator, "display_code", "") or ""):
            continue
        by_section.setdefault(getattr(indicator, "section_key", "") or "", []).append(indicator)

    found: Dict[str, SharedOpening] = {}
    for section_key, members in by_section.items():
        clusters: Dict[tuple, List[Any]] = {}
        for indicator in members:
            questions = list(indicator.effective_questions())
            if len(questions) < 2:
                continue
            if _result_question_number(indicator) <= 2:
                continue
            clusters.setdefault((question_signature(questions[0]), question_signature(questions[1])), []).append(
                indicator
            )
        for cluster in clusters.values():
            if len(cluster) < 2:
                continue
            lists = [list(indicator.effective_questions()) for indicator in cluster]
            # The result question stays on each indicator, so the opening ends before it.
            limit = min(_result_question_number(indicator) for indicator in cluster)
            length = 2
            while length < limit - 1 and all(
                len(questions) > length and question_signature(questions[length]) == question_signature(lists[0][length])
                for questions in lists
            ):
                length += 1
            opening = SharedOpening(section_key, length, cluster)
            for indicator in cluster:
                found[indicator.key] = opening
    return found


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
    if not isinstance(entry, dict):
        return False
    if entry.get("kind") == KIND_SURVEY_CATEGORY:
        return True
    rows = [
        row.get("text") if isinstance(row, dict) else row
        for row in (entry.get("matrix_config") or {}).get("rows") or []
    ]
    if entry.get("kind") not in (KIND_PERCENT_SCALE, KIND_FIVE_POINT):
        return False
    return tuple(rows) in (SATISFACTION_ROWS, BASIC_NEEDS_ROWS)


def _ticked(disagg_data: dict, key: str) -> bool:
    return _cell_number(disagg_data.get(key)) == 1


def criteria_met(disagg_data: Any, rows: Sequence[str] = CRITERIA_CHOICE_ROWS) -> Optional[float]:
    """1 when every criterion is Yes, 0 when every row is answered and one is No.

    ``None`` until each row has exactly one tick. The logframe counts National Societies
    that meet every criterion, so a half-answered row is not yet a no.
    """
    if not isinstance(disagg_data, dict):
        return None
    answers: List[bool] = []
    for row in rows:
        yes = _ticked(disagg_data, f"{row}_{YES_COLUMN}")
        no = _ticked(disagg_data, f"{row}_{NO_COLUMN}")
        if yes == no:
            return None
        answers.append(yes)
    return 1.0 if all(answers) else 0.0


def is_score_entry(entry: Optional[dict]) -> bool:
    """True when the figure is a score (mean and median). Countries are averaged, not added up."""
    return isinstance(entry, dict) and entry.get("kind") == KIND_MEAN_MEDIAN


def _median_score(disagg_data: Any) -> Optional[float]:
    """The median cell. The mean is collected beside it and is not the indicator's figure."""
    if not isinstance(disagg_data, dict):
        return None
    return _cell_number(disagg_data.get(f"{SCORE_ROW}_{MEDIAN_COLUMN}"))


def _positive_share(disagg_data: Any, rows: Sequence[str]) -> Optional[float]:
    """The named options added up, as a fraction (0.8 = 80%).

    ``None`` until at least one of those options is entered.
    """
    if not isinstance(disagg_data, dict):
        return None
    values = [_cell_number(disagg_data.get(f"{row}_{PERCENT_COLUMN}")) for row in rows]
    if all(value is None for value in values):
        return None
    return sum(value or 0.0 for value in values) / 100.0


def satisfaction_share(disagg_data: Any) -> Optional[float]:
    """Very satisfied plus Satisfied, as a fraction (0.8 = 80%).

    ``None`` until at least one of those two options is entered.
    """
    return _positive_share(disagg_data, SATISFACTION_POSITIVE_ROWS)


def basic_needs_share(disagg_data: Any) -> Optional[float]:
    """All plus Most, as a fraction (0.7 = 70%).

    The form still collects every response option. The logframe line is the share of
    households that report they can meet their basic needs, which is All and Most.
    ``None`` until at least one of those two options is entered.
    """
    return _positive_share(disagg_data, BASIC_NEEDS_POSITIVE_ROWS)


def _monthly_cells_total(disagg_data: dict, month_rule_name: str) -> Optional[float]:
    per_month: Dict[int, float] = {}
    for month in range(1, MONTHS_PER_ROUND + 1):
        suffix = f"_{month_column(month)}"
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
        items = [
            number
            for key, raw in disagg_data.items()
            if isinstance(key, str) and key.endswith("_items")
            for number in (_cell_number(raw),)
            if number is not None
        ]
        return sum(items) if items else None
    if month_rule_name == "max":
        return max(per_month.values())
    return sum(per_month.values())


def reported_total(disagg_data: Any, entry: Optional[dict]) -> Optional[float]:
    """The round's reported figure from a matrix, or ``None`` when nothing was entered.

    A monthly matrix adds up each month's cells (every row), then combines the months by
    the indicator's rule (sum, or the highest month). Cells saved under the old planned
    columns are ignored. A survey-category matrix gives
    the target category's share of the households surveyed (see :func:`survey_share`). A
    mean-and-median matrix gives the median. A yes/no choice gives 1 when every row is
    Yes and 0 when every row is answered but one is No. Other matrices have no single figure.
    """
    if isinstance(entry, dict) and entry.get("kind") == KIND_SURVEY_CATEGORY:
        return survey_share(disagg_data)
    if is_ratio_entry(entry):
        rows = [
            row.get("text") if isinstance(row, dict) else row
            for row in (entry.get("matrix_config") or {}).get("rows") or []
        ]
        if tuple(rows) == BASIC_NEEDS_ROWS:
            return basic_needs_share(disagg_data)
        return satisfaction_share(disagg_data)
    if is_score_entry(entry):
        return _median_score(disagg_data)
    if isinstance(entry, dict) and entry.get("kind") == KIND_YES_NO_CHOICE:
        names = [
            row.get("text") if isinstance(row, dict) else row
            for row in (entry.get("matrix_config") or {}).get("rows") or []
        ]
        return criteria_met(disagg_data, [name for name in names if name] or CRITERIA_CHOICE_ROWS)
    if not isinstance(disagg_data, dict) or not isinstance(entry, dict):
        return None
    if entry.get("kind") == KIND_CATEGORY_COUNT:
        values = [
            number
            for key, raw in disagg_data.items()
            if isinstance(key, str) and key.endswith(f"_{COUNT_COLUMN}")
            for number in (_cell_number(raw),)
            if number is not None
        ]
        return sum(values) if values else None
    if entry.get("kind") not in (KIND_MONTHLY, KIND_ITEM_TYPE):
        return None
    return _monthly_cells_total(disagg_data, str(entry.get("month_rule") or "sum"))

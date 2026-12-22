"""Global Award (IFRC MARC logframe) on top of core project reporting."""

from __future__ import annotations

from pathlib import Path

from app.models.enums import EntityType

PLUGIN_ID = "global_award"
TEMPLATE_NAME = "Global Award"
# Second form built by the same import, using the earlier two activation slots.
TEMPLATE_NAME_SLOTS = "Global Award — activation slots"
PORTFOLIO = "Global Award"
FUND = "MARC"
ENTITY_TYPE = EntityType.project.value

ADMIN_PERMISSION = "admin.global_award.manage"
ADMIN_ROLE = "admin_global_award"

EXPLORE_TAB_ID = "global-award"
EXPLORE_PERMISSION = "admin.data_explore.global_award"
EXPLORE_ROLE = "admin_data_explorer_global_award"

PROJECT_REFERENCE_PREFIX = "GA-"

# Access Group (``rbac_role.kind = 'group'``) that every imported focal point joins.
ACCESS_GROUP_NAME = "Global Award"
ACCESS_GROUP_CODE = "group_global_award"
# Role given to a user the sectoral import creates; existing users keep their roles.
DEFAULT_USER_ROLE_CODE = "assignment_viewer"
SHEET_NAME = "Logframe_Mastersheet"

# Portfolio counts. Data Explorer derives these; they are not questions on the
# country entry form. G-02 counts countries with an award-funded intervention.
ANALYSIS_LEVEL_CODES = frozenset({"G-02"})
# Indicators the 22 Dec annex calculates from activation blocks. They stay on the
# logframe and in Data Explorer, and they are not asked on the country form.
CALCULATED_CODES = frozenset({"O1-OC1.2-01", "O3-OC3.1-01"})


def is_analysis_level(code: str) -> bool:
    """True when this logframe line is calculated for the award, not reported by a country."""
    return (code or "").strip().upper() in ANALYSIS_LEVEL_CODES


def is_form_hidden(code: str) -> bool:
    """True when a country does not enter this logframe line."""
    token = (code or "").strip().upper()
    return token in ANALYSIS_LEVEL_CODES or token in CALCULATED_CODES

# Household-survey lines reported as one percentage per answer option, adding up to 100.
# Basic needs includes "Do not wish to respond"; satisfaction also includes "Do not know".
BASIC_NEEDS_SCALE_CODES = frozenset({"O2-OC2.1-01", "O3-OC3.2-01", "CC-CVA-03"})
SATISFACTION_SCALE_CODES = frozenset({"O2-OC2.1-02"})
# Kept so older imports and tests that still name the five-point list keep working.
FIVE_POINT_SCALE_CODES = BASIC_NEEDS_SCALE_CODES

BASIC_NEEDS_ROWS = (
    "All",
    "Most",
    "About half",
    "Some (less than half)",
    "None",
    "Do not wish to respond",
)
SATISFACTION_ROWS = (
    "Very satisfied",
    "Satisfied",
    "Neither satisfied nor dissatisfied",
    "Dissatisfied",
    "Very dissatisfied",
    "Do not know",
    "Do not wish to respond",
)
# Positive answers that make up the satisfaction indicator.
SATISFACTION_POSITIVE_ROWS = ("Very satisfied", "Satisfied")
# Households that report they can meet all or most of their basic needs.
BASIC_NEEDS_POSITIVE_ROWS = ("All", "Most")

# Non-food items (CC-SHL-01): one row per item type, months of quantity, cost per item.
NFI_ITEM_TYPE_CODES = frozenset({"CC-SHL-01"})
NFI_LOOKUP_LIST_NAME = "Global Award NFI item types"
NFI_LOOKUP_DISPLAY_COLUMN = "Item type"
NFI_LOOKUP_SEED_ROWS = (
    "Blankets",
    "Kitchen sets",
    "Tarpaulins",
    "Shelter tool kits",
    "Sleeping mats",
    "Jerry cans",
    "Mosquito nets",
    "Hygiene kits",
)

# Household-survey lines reported as households per response category (CC-FOOD-02 is FS01,
# the Food Consumption Score: Poor, Borderline, Acceptable). The logframe target covers one
# category only, so the form also collects the others and the surveyed total. The categories
# come from the ITT sheet's "Response category" column; this is the fallback.
SURVEY_CATEGORY_CODES = frozenset({"CC-FOOD-02"})
DEFAULT_SURVEY_CATEGORIES = ("Poor", "Borderline", "Acceptable")

# One yes/no asked as a row per criterion (CC-CVA-01: scalable, timely, accountable).
# Each row has a Yes tick and a No tick, and only one of them can be ticked.
CRITERIA_CHOICE_CODES = frozenset({"CC-CVA-01"})
CRITERIA_CHOICE_ROWS = ("Scalable", "Timely", "Accountable")
ITT_SHEET_NAME = "ITT"

# Core documentation page linked from the country entry form.
GUIDANCE_DOC = "data-reporting/data-guidance-global-award"

PLUGIN_DIR = Path(__file__).resolve().parent
# Backoffice/plugins/global_award -> repository root
REPO_ROOT = PLUGIN_DIR.parents[2]

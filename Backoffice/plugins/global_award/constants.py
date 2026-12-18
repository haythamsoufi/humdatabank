"""Global Award (IFRC MARC logframe) on top of core project reporting."""

from __future__ import annotations

from pathlib import Path

from app.models.enums import EntityType

PLUGIN_ID = "global_award"
TEMPLATE_NAME = "Global Award"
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


def is_analysis_level(code: str) -> bool:
    """True when this logframe line is calculated for the award, not reported by a country."""
    return (code or "").strip().upper() in ANALYSIS_LEVEL_CODES

# Household-survey lines reported as five percentages (All, Most, Half, Some, None) that add
# up to 100. The ITT lists the same categories for each of these.
FIVE_POINT_SCALE_CODES = frozenset({"O2-OC2.1-01", "O3-OC3.2-01", "CC-CVA-03"})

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

PLUGIN_DIR = Path(__file__).resolve().parent
# Backoffice/plugins/global_award -> repository root
REPO_ROOT = PLUGIN_DIR.parents[2]

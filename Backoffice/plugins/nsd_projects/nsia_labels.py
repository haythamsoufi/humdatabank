"""MOMO's wording for the NSIA reports (quarterly, semi-annual, annual, final).

One place, used by the template builder (ensure_templates), the importer (importer/apply.py), the overview data
(overview/data.py) and the badges, so a label is never spelled two ways. Trailing colons of MOMO's labels are dropped,
as on the CBF pages.
"""

# --- the report kinds (MOMO's report types, also the schedule's ``report_type``) ---------------------------------
QUARTER, SEMI, ANNUAL, FINAL = "NSIA quarter", "NSIA half", "NSIA year", "NSIA final report"
KINDS = (QUARTER, SEMI, ANNUAL, FINAL)

# --- project information (MOMO order) ---------------------------------------------------------------------------
LEVEL = "Level of implementation"
CURRENT_YEAR = "Current Year"
SUB_THEMATIC = "Sub-Thematic"
ANNUAL_BUDGET = "Annual approved budget"
ICRC_LIAISON = "ICRC Liaison"
INFO_FIELDS = (
    ("National Society", "text"),
    ("Title", "text"),
    (LEVEL, "text"),
    (CURRENT_YEAR, "text"),
    ("Reference", "text"),
    ("Funding Modality", "text"),
    ("Categories/Thematics", "text"),
    (SUB_THEMATIC, "text"),
    ("Start Date", "text"),
    ("End Date", "text"),
    ("Amount Granted (in CHF)", "text"),
    (ANNUAL_BUDGET, "text"),
    ("NS Focal Person", "text"),
    ("IFRC Project Manager", "text"),
    (ICRC_LIAISON, "text"),
)

# --- the spending table (expected, actual, rate) ----------------------------------------------------------------
ACTUAL_COLUMN = "Actual amount spent to date"
RATE_COLUMN = "Spending rate (%)"
EXPECTED_COLUMN = {
    QUARTER: "Expected amount of spending as per approved budget",
    SEMI: "Expected amount of spending to date as per approved semi-annual budget",
    ANNUAL: "Expected amount of spending to date as per approved annual budget",
    FINAL: "Expected amount of spending to date as per approved annual budget",
}
SPENDING = "Spending"
SPENDING_ROW = "Amount (CHF)"

ACTIVITIES = "Activities' implementation according to the plan"
ACTIVITIES_OPTIONS = ("On track", "Partially on track", "Not on track")
FINAL_ACTIVITIES_OPTIONS = ("All achieved", "Partially achieved", "Not achieved")
OVERALL = "Overall implementation assessment"
OVERALL_OPTIONS = ("All on track", "Partially on track", "Not on track")
FINAL_OVERALL = "Overall results assessment"
FINAL_OVERALL_OPTIONS = ("Results achieved beyond expectations", "Results achieved as expected",
                         "Expected results partially achieved", "Results not achieved")
FINAL_OVERALL_NOTE = ("Note: You may provide comments on your overall assessment in section 8. Lessons learned and good "
                      "practices, below.")

ACTION_NEEDED = "Action needed"
ACTION_NEEDED_HINT = (
    "List challenges/issues that need to be addressed and/or discussed with the IFRC PM, ICRC Liaison and/or NSIA "
    "Office to ensure the project success; please indicate what measure(s) must be taken, by whom and by when."
)

# --- sections ---------------------------------------------------------------------------------------------------
SECTION_REVIEW = "1. Implementation review"
SECTION_OUTPUTS = "2. Outputs review"
SECTION_OUTCOMES_ANNUAL = "2. Outcome and Output Review"
SECTION_OUTCOMES_FINAL = "2. Outcomes and Outputs Review"
SECTION_IMPACTS = "3. Project's emerging impacts and/or tangible effects and/or significative contribution"
SECTION_ADDITIONAL = "4. Additional key information"
SECTION_ADDITIONAL_OPTIONAL = "4. Additional key information (optional)"
SECTION_SUPPORT = "5. Supporting material"
SECTION_SUSTAINABILITY = "4. Sustainability"
SECTION_COLLABORATION = "5. Collaboration and partnerships"
SECTION_INEQUALITIES = "6. Contribution to addressing gender and/or other social inequalities (only if relevant)"
SECTION_LESSONS = "7. Lessons learned and good practices"
SECTION_ADDITIONAL_FINAL = "8. Additional key information"
SECTION_SUPPORT_FINAL = "10. Supporting material"
SECTION_HEAD = {
    QUARTER: "NSIA Quarterly review - [assignment_period]",
    SEMI: "NSIA semi-annual report - [assignment_period]",
    ANNUAL: "NSIA Annual Report - [assignment_period]",
    FINAL: "NSIA Final Report - [assignment_period]",
}

# --- impacts (semi-annual and annual: "by email", final: "in annex") ----------------------------------------------
NS_DEVELOPMENT = "To the National Society development"
HUMANITARIAN = "To the National Society humanitarian impacts and resilience of communities"
UNEXPECTED = "Does the initiative contributed to achieve any unexpected positive and/or negative effects or impacts?"
UNEXPECTED_HINT = (
    "Please share evidence such as data, information, examples and/or stories as much as possible. Do not hesitate to "
    "share negative impacts as these are usually key learning for future similar initiatives."
)
_NSD_HINT = (
    "Does the initiative contribute to stimulate or achieve some emerging impacts or effects that reinforce your "
    "National Society development? This may include positive effects on NSD priorities, i.e. Financial "
    "Sustainability, Integrity, transparency, accountability, Strong volunteers base, as well as to the Safer Access "
    "Framework and its eight dimensions. If any, share identified emerging impacts, supported by evidence such as "
    "data, information, examples and/or stories. (Further details may be shared {where})."
)
_HUMANITARIAN_HINT = (
    "Does the initiative contribute to stimulate or achieve some emerging impacts or effects that reinforce your "
    "National Society as a strong partner and/or that supports in reaching people and communities or providing more "
    "services? If any, share identified emerging impacts, supported by evidence such as data, information, examples "
    "and/or stories. (Further details may be shared {where})."
)


def impact_hints(kind: str) -> dict:
    where = "in annex" if kind == FINAL else "separately by email"
    return {NS_DEVELOPMENT: _NSD_HINT.format(where=where), HUMANITARIAN: _HUMANITARIAN_HINT.format(where=where)}


SUSTAINABILITY = "How are you ensuring that the achieved results are and will be sustainable over time?"
INEQUALITIES = (
    "Please share identified contribution(s) to addressing social inequalities and/or other diversity factors such as "
    "age, disability, sexual orientation, ethnicity, etc. drawing from key points mentioned in the application form "
    "and/or beyond? Share evidence such as data, information, examples and/or stories, as much as possible."
)
LESSONS = "Lessons learned"
LESSONS_HINT = (
    "Share key lessons learned from the implementation and results of the initiative (in particular, if the expected "
    "results of the initiative were not reached), drawing from the learning agenda set during the planning phase "
    "and/or beyond. Also, if you were to carry out this initiative again, what would you do differently and why?"
)
GOOD_PRACTICES = "Good practices"
GOOD_PRACTICES_HINT = (
    "Share key good practices from the implementation and results of the initiative, in particular tips you would "
    "share with National Societies implementing similar initiatives. Did you develop any tools, templates, or "
    "insights that could benefit other National Societies?"
)
ADDITIONAL_HINT = (
    "Only if any; may include significant contextual developments and/or key elements to follow up during next "
    "semester; lessons learned, or good practices identified during the reporting period; etc."
)
ADDITIONAL = "Additional key information"

# --- collaboration (final) uses the same items as the CBF final report (final_labels.py) --------------------------
HOME_GOVERNMENT = "Home government"
RCRC_PARTNERS = "RCRC partners"

# --- supporting material ----------------------------------------------------------------------------------------
DOCUMENTS = "Please attach any documents that provide additional information such as further details on evidence of impact(s)"
MEDIA = (
    "Please attach videos and/or high resolution pictures (size around 2MB or 1200*1800 pixels) each with a "
    "descriptive filename to understand what it refers to"
)

OUTCOME_COMMENT_HINT = (
    'To what extent the results you achieved through this initiative contribute to reinforce "Sustained resources '
    'Mobilization" and/or "Effective Management Processes" and/or "Strengthened Organization & Services"'
)

# --- the outcomes and outputs table (logframe field), per report ------------------------------------------------
LOGFRAME = "Outcomes and outputs"
TRACKING = "Outcomes & outputs indicators tracking table"

PLACEHOLDERS = {
    "Author(s)": "e.g., Jane Doe, John Smith",
}

# labels that get a hint line under them (label -> text)
HINTS = {
    ACTION_NEEDED: ACTION_NEEDED_HINT,
    UNEXPECTED: UNEXPECTED_HINT,
    LESSONS: LESSONS_HINT,
    GOOD_PRACTICES: GOOD_PRACTICES_HINT,
    ADDITIONAL: ADDITIONAL_HINT,
}

TEMPLATE_NAMES = {
    QUARTER: "NSD Quarterly report - NSIA",
    SEMI: "NSD Semi-annual report - NSIA",
    ANNUAL: "NSD Annual report - NSIA",
    FINAL: "NSD Final report - NSIA",
}

# title of the report page (the heading above the form), per kind
TITLE = {SEMI: "NSIA semi-annual report", ANNUAL: "NSIA Annual Report"}


def spending_cells(kind: str) -> tuple:
    """(expected cell, actual cell) keys of the spending table of one report kind (the rate is calculated)."""
    return (f"{SPENDING_ROW}_{EXPECTED_COLUMN[kind]}", f"{SPENDING_ROW}_{ACTUAL_COLUMN}")

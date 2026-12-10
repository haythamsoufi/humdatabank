"""MOMO's wording for the CBF final report (and the placeholders shown inside its boxes).

One place, used by the template builder (ensure_templates), the importer (importer/apply.py), the overview data
(overview/data.py) and the partner list conversion, so a label is never spelled two ways.
"""

PLAN_CHANGES = (
    "During the course of your initiative, were there any major changes to the scope, timeline, budget or means of "
    "implementation? If so, what adjustments were made and why?"
)
OVERALL = "Please assess your overall implementation"
ACTIVITIES = "Please assess the implementation of your planned activities"
UNEXPECTED = "Does the initiative contributed to achieve any unexpected positive and/or negative effects or impacts ?"
COLLABORATION = (
    "Collaboration: During the implementation of the initiative, was there collaboration (including, technical "
    "support, exchange of experience, etc.) with one or more of the following type of partners:"
)
OTHER_PARTNERS = "Other"
NEW_PARTNERSHIPS = (
    "New Partnerships: Did the initiative lead to established new partnership(s)? If yes with which of the following:"
)
LESSONS = (
    "Share key lessons learned from the implementation and results of the initiative drawing from the learning "
    "agenda set during the planning phase and/or beyond."
)
DIFFERENTLY = "If you were to carry out this initiative again, what would you do differently and why?"
TIPS = (
    "Did you develop any tips or tools you would like to share with National Societies implementing similar "
    "initiatives?"
)
ADDITIONAL = "Additional information you may want to share"
DOCUMENTS = "Please upload any additional documents you would like to share"
MEDIA = (
    "Please upload any videos and/or at least 5 high resolution pictures (Size around 2MB or 1200*1800 pixels) each "
    "with a description filename to understand what it refers to."
)

# what an item of the final report template was called before -> its MOMO wording
RENAMES = {
    "Major changes from the original plan": PLAN_CHANGES,
    "Overall implementation assessment": OVERALL,
    "Activities' implementation": ACTIVITIES,
    "Unexpected outcomes or impacts": UNEXPECTED,
    "Collaboration": COLLABORATION,
    "Other partners": OTHER_PARTNERS,
    "New partnerships": NEW_PARTNERSHIPS,
    "Share key lessons learned from the implementation and results of the initiative": LESSONS,
    "What would you do differently next time?": DIFFERENTLY,
    "Any tips or tools you would like to share with other National Societies?": TIPS,
    "Additional information": ADDITIONAL,
}
# the old names of the two partner lists, for conversions that run before the rename
OLD_OTHER_PARTNERS = "Other partners"
OLD_NEW_PARTNERSHIPS = "New partnerships"

SECTION_RENAMES = {
    "Project's emerging impacts": "Project's emerging impacts and/or tangible effects and/or significative contribution",
    "Outcomes and Outputs Review": "Overview of achieved results",
}

# items MOMO's form does not have (the importer no longer fills them)
DROPPED = ("Actual beneficiaries reached",)

IMPACTS_SECTION = SECTION_RENAMES["Project's emerging impacts"]

# placeholder shown inside the empty box, by item label
PLACEHOLDERS = {
    "Author(s)": "e.g., Jane Doe, John Smith",
    "Overview of achieved results":
        "Please provide high-level achievements, which will be elaborated in more details in the subsequent section.",
    "To the National Society development": (
        "Does the initiative contribute to stimulate or achieve some emerging impacts or effects that reinforce your "
        "National Society development? This may include positive effects on NSD priorities, i.e. \"Improved community "
        "reach and access\", \"Increase in financial and human resources mobilized\", \"Strengthened systems of "
        "accountability and transparency\", \"Enhanced partnerships with public authorities and other actors\", "
        "and/or \"Extended reach and operational efficiency through use of technologies\". If any, share identified "
        "emerging impacts, supported by evidence such as data, information, examples and/or stories. (Further details "
        "may be shared separately by email)."
    ),
    "To the National Society humanitarian impacts and resilience of communities": (
        "Does the initiative contribute to stimulate or achieve some emerging impacts or effects that reinforce your "
        "National Society as a strong partner and/or that supports in reaching people and communities or providing "
        "more services? If any, share identified emerging impacts, supported by evidence such as data, information, "
        "examples and/or stories. (Further details may be shared separately by email)."
    ),
    UNEXPECTED: (
        "Please share evidence such as data, information, examples and/or stories as much as possible. Do not "
        "hesitate to share negative impacts as these are usually key learning for future similar initiatives."
    ),
}

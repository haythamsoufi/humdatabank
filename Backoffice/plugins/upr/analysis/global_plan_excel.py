"""Excel workbook for the Global Plan executive-summary view.

One sheet per visual, in the same order as the view. Row 1 is the visual's
title (the executive-summary wording). The sheet tab is a short name because
Excel allows only 31 characters.
"""

from __future__ import annotations

import io
import re
from typing import Any, Mapping

# Visual id -> sheet tab. Order follows the view, not this map.
_SHEET_TABS = {
    "gp_people_share": "01 People reached",
    "gp_geo_million": "02 Funding by region",
    "gp_ifrc_network": "03 Thematic funding",
    "gp_overview_hero": "04 Network total",
    "gp_funding_matrix": "05 Funding requirements",
    "gp_appeals": "06 Emergencies",
    "gp_pns_providers": "07 Top 10 PNS",
    "gp_pns_recipients": "08 Top 10 countries",
}

_INVALID_SHEET = re.compile(r"[\[\]:\\/?*]")


def executive_summary_xlsx(view: Mapping[str, Any] | None) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    workbook = Workbook()
    visuals = list((view or {}).get("visuals") or [])
    used: set[str] = set()
    if not visuals:
        sheet = workbook.active
        sheet.title = _unique_tab("Executive summary", used)
        sheet["A1"] = str((view or {}).get("title") or "Executive summary")
        sheet["A1"].font = Font(bold=True, size=14)
    else:
        for index, visual in enumerate(visuals):
            sheet = workbook.active if index == 0 else workbook.create_sheet()
            _write_visual(sheet, visual, used)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _write_visual(sheet, visual: Mapping[str, Any], used: set[str]) -> None:
    from openpyxl.styles import Alignment, Font

    table = visual.get("table") or {}
    title = str(visual.get("title") or table.get("title") or "Sheet")
    sheet.title = _unique_tab(_SHEET_TABS.get(str(visual.get("id") or ""), title), used)
    sheet["A1"] = title
    sheet["A1"].font = Font(bold=True, size=14)
    sheet["A1"].alignment = Alignment(wrap_text=True)
    row_index = 2
    note = table.get("note")
    if note:
        sheet.cell(row_index, 1, str(note))
        sheet.cell(row_index, 1).alignment = Alignment(wrap_text=True)
        row_index += 1
    columns = list(table.get("columns") or [])
    for column, name in enumerate(columns, start=1):
        cell = sheet.cell(row_index, column, name)
        cell.font = Font(bold=True)
    header_row = row_index
    if columns:
        row_index += 1
    for record in table.get("rows") or []:
        row_index = _write_row(sheet, row_index, record, indent=0)
    width = max(len(columns), 1)
    for column in range(1, width + 1):
        letter = sheet.cell(1, column).column_letter
        sheet.column_dimensions[letter].width = 36 if column == 1 else 22
    sheet.row_dimensions[1].height = 32
    sheet.freeze_panes = f"A{header_row + 1}"
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToPage = True
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 1
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.oddHeader.left.text = title
    sheet.oddFooter.right.text = "Page &P of &N"


def _write_row(sheet, row_index: int, record: Mapping[str, Any], indent: int) -> int:
    from openpyxl.styles import Font

    cells = list(record.get("cells") or [])
    bold = record.get("tone") in {"section", "subtotal", "total"}
    if record.get("span"):
        value = cells[0] if cells else ""
        cell = sheet.cell(row_index, 1, "" if value is None else value)
        if bold:
            cell.font = Font(bold=True)
        row_index += 1
    else:
        for column, value in enumerate(cells, start=1):
            text = "" if value is None else value
            if column == 1 and indent and isinstance(text, str):
                text = ("  " * indent) + text
            cell = sheet.cell(row_index, column, text)
            if bold:
                cell.font = Font(bold=True)
        row_index += 1
        for child in record.get("countries") or []:
            row_index = _write_row(sheet, row_index, child, indent + 1)
    return row_index


def _unique_tab(name: str, used: set[str]) -> str:
    cleaned = _INVALID_SHEET.sub(" ", str(name or "Sheet")).strip() or "Sheet"
    base = cleaned[:31]
    candidate = base
    number = 2
    while candidate.lower() in used:
        suffix = f" {number}"
        candidate = base[: 31 - len(suffix)] + suffix
        number += 1
    used.add(candidate.lower())
    return candidate

"""Renderer-independent views for the Global Plan Analysis subtab."""

from __future__ import annotations

import copy
from typing import Any, Mapping

from plugins.upr.analysis.analysis_labels import analysis_labels, fill
from plugins.upr.analysis.analysis_spec import (
    COLORS,
    axis,
    chart,
    country_rows,
    kpi,
    plain_rows,
    series,
    table,
    table_row,
    visual,
)
from plugins.upr.analysis.global_plan import ENTITY_ORDER, SECTION_IDS, THEME_CODES

ENTITY_COLORS = {
    "HNS": COLORS["purple"],
    "PNS": COLORS["teal"],
    "IFRC Secretariat": COLORS["navy"],
}
THEME_COLORS = {
    "SP1": "#9B6AAE",
    "SP2": "#5CB8B2",
    "SP3": "#4B9CD3",
    "SP4": "#F2C94C",
    "SP5": "#F58220",
    "EFs": COLORS["grey"],
    "EAs": COLORS["red"],
    "Total": "#6B7280",
}


def build_global_plan_views(payload: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    labels = analysis_labels()
    return {section: build_global_plan_view(payload, section, labels) for section in SECTION_IDS}


def build_global_plan_view(
    payload: Mapping[str, Any] | None,
    section: str = "overview",
    labels: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    labels = labels or analysis_labels()
    view: dict[str, Any] = {
        "section": section,
        "title": labels.get(f"gp_section_{section}", labels["gp_title"]),
        "lead": labels.get(f"gp_lead_{section}", labels["gp_lead"]),
        "kpis": [],
        "visuals": [],
        "notes": [],
        "warnings": [],
        "has_data": False,
    }
    if not payload or not payload.get("has_data"):
        return view

    year = payload.get("year")
    area_labels = dict(payload.get("area_labels") or {})
    if labels.get("gp_theme_total"):
        area_labels["Total"] = labels["gp_theme_total"]
    view["has_data"] = True
    builders = {
        "executive": _executive,
        "overview": _overview,
        "secretariat": _secretariat,
        "pns": _pns,
        "yearly": _yearly,
        "regional": _regional,
        "divisional": _divisional,
        "geo": _geo,
        "people_reached": _people_reached,
        "emergencies": _emergencies,
        "countries": _countries,
        "prioritisation": _prioritisation,
    }
    builder = builders.get(section, _overview)
    kpis, visuals, notes = builder(payload, labels, year, area_labels)
    view["kpis"] = kpis
    view["visuals"] = visuals
    view["notes"] = notes
    return view


def _area_name(code: str, area_labels: Mapping[str, str]) -> str:
    return str(area_labels.get(code) or code)


# NSIF focus, then the rest. Shared by the two-slice pies.
SLICE_COLORS = (COLORS["navy"], COLORS["amber"])


def _theme_series(rows: list[Mapping[str, Any]], area_labels: Mapping[str, str], fmt: str) -> list[dict[str, Any]]:
    return [
        series(
            _area_name(area, area_labels),
            [r.get(area) for r in rows],
            kind="column",
            color=THEME_COLORS.get(area, COLORS["grey"]),
            fmt=fmt,
        )
        for area in THEME_CODES
        if any(r.get(area) for r in rows)
    ]


def _two_slice_pie(names: list[str], values: list[Any], *, series_name: str, fmt: str, height: int = 280) -> dict[str, Any]:
    return chart(
        names,
        [series(series_name, values, kind="pie", color=SLICE_COLORS[0], fmt=fmt)],
        axes={"primary": axis(fmt)},
        pie=True,
        colors=list(SLICE_COLORS),
        height=height,
    )


def _region_composition(
    visual_id: str,
    title: str,
    hint: str,
    rows: list[Mapping[str, Any]],
    area_labels: Mapping[str, str],
    labels: Mapping[str, str],
    *,
    fmt: str,
    height: int,
) -> dict[str, Any]:
    """100% stacked bars (share of each region), with a values toggle for the same stack."""
    table_spec = table(
        title,
        [labels["gp_col_region"], *[_area_name(a, area_labels) for a in THEME_CODES]],
        plain_rows([[r.get("key"), *[r.get(a) for a in THEME_CODES]] for r in rows]),
    )
    series_list = _theme_series(rows, area_labels, fmt)
    if not series_list:
        return visual(
            visual_id,
            title,
            hint,
            chart=chart([], [], axes={"primary": axis(fmt)}),
            table=table_spec,
        )
    categories = [str(r.get("key") or "") for r in rows]
    share = chart(
        categories,
        series_list,
        axes={"primary": axis(fmt)},
        stacked=True,
        stack_type="100%",
        horizontal=True,
        height=height,
    )
    amounts = chart(
        categories,
        series_list,
        axes={"primary": axis(fmt)},
        stacked=True,
        horizontal=True,
        height=height,
    )
    built = visual(visual_id, title, hint, chart=share, table=table_spec)
    built["modes"] = [
        {"id": "share", "label": labels["gp_mode_share"], "chart": share},
        {"id": "values", "label": labels["gp_mode_values"], "chart": amounts},
    ]
    built["modes_label"] = labels["gp_chart_mode"]
    return built


def _kpi(kpi_id: str, label: str, value: Any, fmt: str, labels: Mapping[str, str], year: Any = None) -> dict[str, Any]:
    delta = {"latest": value, "latest_year": year} if year is not None else None
    return kpi(kpi_id, label, value, fmt, delta, labels)


def _words_amount(value: Any) -> str:
    """Total / people callouts like ``3.4 billion`` / ``238 million``."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    abs_n = abs(number)
    if abs_n >= 1_000_000_000:
        text = f"{number / 1_000_000_000:.1f}".rstrip("0").rstrip(".")
        return f"{text} billion"
    if abs_n >= 1_000_000:
        text = f"{number / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return f"{text} million"
    if abs_n >= 1_000:
        text = f"{number / 1_000:.1f}".rstrip("0").rstrip(".")
        return f"{text} thousand"
    return str(int(round(number)))


def _bubble_amount(value: Any) -> str:
    """Bubble callouts like ``1.9B`` / ``740.8M``."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    abs_n = abs(number)
    if abs_n >= 1_000_000_000:
        text = f"{number / 1_000_000_000:.1f}".rstrip("0").rstrip(".")
        return f"{text}B"
    if abs_n >= 1_000_000:
        text = f"{number / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return f"{text}M"
    if abs_n >= 1_000:
        text = f"{number / 1_000:.1f}".rstrip("0").rstrip(".")
        return f"{text}K"
    return str(int(round(number)))


def _chf_million(value: Any) -> str:
    """One-decimal CHF millions, as the Global Plan tables print them."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    return f"{number / 1_000_000:,.1f}"


def _as_float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


# Databank codes are not the Strategy 2030 numbers: SP1 is climate and SP2 is
# disasters. The executive summary groups disasters and appeals as Response,
# climate, health and migration as Resilience, and values as Respect.
_PEOPLE_THEMES = (
    ("response", "EAs"),
    ("response", "SP2"),
    ("resilience", "SP1"),
    ("resilience", "SP3"),
    ("resilience", "SP4"),
    ("respect", "SP5"),
)
_FUNDING_THEMES = _PEOPLE_THEMES + (("", "EFs"),)
_GEO_CODES = ("SP2", "SP1", "SP3", "SP4", "SP5", "EFs")
_REGION_COLORS = (
    ("africa", "#E23B4A"),
    ("americas", "#E8923A"),
    ("asia pacific", "#2A9D8F"),
    ("asia-pacific", "#2A9D8F"),
    ("europe", "#2F8F55"),
    ("mena", "#6B5B95"),
    ("middle east", "#6B5B95"),
    ("global", "#607D8B"),
)
_REGION_FALLBACK = ("#457B9D", "#C4A35A", "#1D3557", "#B56576", "#4B9CD3")
_IFRC_BAR = "#6C5CE7"
_NETWORK_BAR = "#F07167"


def _region_sort_key(name: Any) -> tuple:
    key = str(name or "").lower()
    for index, (token, _color) in enumerate(_REGION_COLORS):
        if token in key:
            return (index, key)
    return (len(_REGION_COLORS), key)


def _region_color(name: Any, index: int) -> str:
    key = str(name or "").lower()
    for token, color in _REGION_COLORS:
        if token in key:
            return color
    return _REGION_FALLBACK[index % len(_REGION_FALLBACK)]


def _group_label(group: str, labels: Mapping[str, str]) -> str:
    return {
        "response": labels["gp_group_response"],
        "resilience": labels["gp_group_resilience"],
        "respect": labels["gp_group_respect"],
    }.get(group, "")


def _axis_label(group: str, name: str, labels: Mapping[str, str]) -> list[str]:
    heading = _group_label(group, labels)
    if heading:
        return [heading, name]
    return [name]


def _theme_name(code: str, area_labels: Mapping[str, str], labels: Mapping[str, str], *, emergencies: bool = False) -> str:
    if code == "EAs":
        return labels["gp_theme_emergencies"] if emergencies else labels["gp_theme_eas"]
    if code == "SPF":
        return labels["gp_theme_spf"]
    if code == "Total":
        return str(labels.get("gp_theme_total") or area_labels.get(code) or code)
    return _area_name(code, area_labels)


def _year_rows(rows: list[Mapping[str, Any]] | None, year: Any) -> list[Mapping[str, Any]]:
    return [row for row in rows or [] if row.get("year") == year]


def _entity_theme_map(payload: Mapping[str, Any], year: Any) -> dict[tuple, float]:
    found: dict[tuple, float] = {}
    for row in _year_rows((payload.get("funding") or {}).get("by_theme_entity"), year):
        entity = row.get("key")
        for area in THEME_CODES:
            found[(entity, area)] = _as_float(row.get(area))
    return found


def _overlay_amount(year_block: Mapping[str, Any], key: str) -> float | None:
    if year_block.get(key) is None:
        return None
    return _as_float(year_block.get(key))


def _toned(cells: list[Any], tone: str | None = None, *, span: int | None = None) -> dict[str, Any]:
    row = table_row(cells)
    if tone:
        row["tone"] = tone
    if span:
        row["span"] = span
    return row


def _people_share_visual(payload, labels, year, area_labels) -> dict[str, Any]:
    """100% bars: one row per thematic area, regions as the coloured segments."""
    region_rows = sorted(
        _year_rows((payload.get("reach") or {}).get("by_theme_region"), year),
        key=lambda row: _region_sort_key(row.get("key")),
    )
    themes = [
        (group, code)
        for group, code in _PEOPLE_THEMES
        if any(_as_float(row.get(code)) for row in region_rows)
    ]
    shown = [
        row for row in region_rows if any(_as_float(row.get(code)) for _group, code in themes)
    ]
    categories = [
        _axis_label(group, _theme_name(code, area_labels, labels), labels) for group, code in themes
    ]
    series_list = [
        series(
            str(row.get("key") or ""),
            [_as_float(row.get(code)) for _group, code in themes],
            kind="column",
            color=_region_color(row.get("key"), index),
            fmt="int",
        )
        for index, row in enumerate(shown)
    ]
    table_rows = []
    for group, code in themes:
        values = [_as_float(row.get(code)) for row in shown]
        table_rows.append(
            [
                " — ".join(_axis_label(group, _theme_name(code, area_labels, labels), labels)),
                *values,
                sum(values),
            ]
        )
    return visual(
        "gp_people_share",
        fill(labels["gp_people_share_title"], year=year or ""),
        labels["gp_people_share_hint"],
        chart=chart(
            categories,
            series_list,
            axes={"primary": axis("int")},
            stacked=True,
            stack_type="100%",
            horizontal=True,
            data_labels=True,
            height=360,
        ),
        table=table(
            fill(labels["gp_people_share_title"], year=year or ""),
            [
                labels["gp_col_theme"],
                *[str(row.get("key") or "") for row in shown],
                labels["gp_col_total"],
            ],
            plain_rows(table_rows),
        ),
    )


def _ifrc_network_visual(payload, labels, year, area_labels) -> dict[str, Any]:
    """Grouped columns: IFRC Secretariat beside the whole network, in CHF million."""
    mapping = _entity_theme_map(payload, year)
    year_block = ((payload.get("overlay") or {}).get("year") or {})
    new_estimate = _overlay_amount(year_block, "new_emergency_appeals_estimate") or 0.0
    special_purpose = _overlay_amount(year_block, "special_purpose_funds")
    points: list[tuple[str, str, float, float]] = []
    for group, code in _FUNDING_THEMES:
        ifrc = _as_float(mapping.get(("IFRC Secretariat", code)))
        network = sum(_as_float(mapping.get((entity, code))) for entity in ENTITY_ORDER)
        if code == "EAs":
            ifrc += new_estimate
            network += new_estimate
        if ifrc or network:
            points.append((group, _theme_name(code, area_labels, labels, emergencies=code == "EAs"), ifrc, network))
    if special_purpose:
        points.append(("", labels["gp_theme_spf"], special_purpose, special_purpose))
    undis_ifrc = _as_float(mapping.get(("IFRC Secretariat", "Total")))
    undis_network = sum(_as_float(mapping.get((entity, "Total"))) for entity in ENTITY_ORDER)
    if undis_ifrc or undis_network:
        points.append(("", _theme_name("Total", area_labels, labels), undis_ifrc, undis_network))
    categories = [_axis_label(group, name, labels) for group, name, _ifrc, _network in points]
    ifrc_values = [ifrc for _group, _name, ifrc, _network in points]
    network_values = [network for _group, _name, _ifrc, network in points]
    return visual(
        "gp_ifrc_network",
        fill(labels["gp_ifrc_network_title"], year=year or ""),
        labels["gp_ifrc_network_hint"],
        chart=chart(
            categories,
            [
                series(labels["gp_series_ifrc"], ifrc_values, kind="column", color=_IFRC_BAR, fmt="million"),
                series(labels["gp_series_network"], network_values, kind="column", color=_NETWORK_BAR, fmt="million"),
            ],
            axes={"primary": axis("million")},
            data_labels=True,
            height=380,
        ),
        table=table(
            fill(labels["gp_ifrc_network_title"], year=year or ""),
            [labels["gp_col_theme"], labels["gp_series_ifrc"], labels["gp_series_network"]],
            plain_rows(
                [
                    [" — ".join(_axis_label(group, name, labels)), _chf_million(ifrc), _chf_million(network)]
                    for group, name, ifrc, network in points
                ]
            ),
        ),
    )


def _geo_million_visual(payload, labels, year, area_labels) -> dict[str, Any]:
    """Geographic funding table in CHF million, Emergency Appeals excluded."""
    region_rows = sorted(
        _year_rows((payload.get("funding") or {}).get("by_theme_region"), year),
        key=lambda row: _region_sort_key(row.get("key")),
    )
    body = []
    undisaggregated = 0.0
    for row in region_rows:
        included = [_as_float(row.get(code)) for code in _GEO_CODES]
        extra = _as_float(row.get("Total"))
        total = sum(included) + extra
        if not total:
            continue
        undisaggregated += extra
        body.append((str(row.get("key") or ""), included, total))
    totals = [sum(values[index] for _name, values, _total in body) for index in range(len(_GEO_CODES))]
    grand = sum(totals) + undisaggregated
    data_rows = [
        _toned([name, *[_chf_million(value) for value in included], _chf_million(total)])
        for name, included, total in body
    ]
    grand_text = _chf_million(grand) + ("*" if undisaggregated else "")
    data_rows.append(
        _toned(
            [labels["gp_col_total"], *[_chf_million(value) for value in totals], grand_text],
            "total",
        )
    )
    if undisaggregated:
        note = fill(labels["gp_geo_million_note"], amount=_chf_million(undisaggregated))
    else:
        note = labels["gp_geo_million_note_plain"]
    return visual(
        "gp_geo_million",
        fill(labels["gp_geo_million_title"], year=year or ""),
        labels["gp_geo_million_hint"],
        kind="table",
        table=table(
            fill(labels["gp_geo_million_title"], year=year or ""),
            [
                labels["gp_col_region"],
                *[_theme_name(code, area_labels, labels) for code in _GEO_CODES],
                labels["gp_col_total"],
            ],
            data_rows,
            note=note,
        ),
    )


def _matrix_amount_row(label: str, ifrc: Any, pns: Any, hns: Any, tone: str | None = None) -> dict[str, Any]:
    return _toned([label, _chf_million(ifrc), _chf_million(pns), _chf_million(hns)], tone)


def _funding_matrix_visual(payload, labels, year, area_labels) -> dict[str, Any]:
    """Funding-requirement table: thematic rows, subtotals, then the three grand totals."""
    mapping = _entity_theme_map(payload, year)
    year_block = ((payload.get("overlay") or {}).get("year") or {})
    selected = (payload.get("funding") or {}).get("selected_entity") or {}
    new_estimate = _overlay_amount(year_block, "new_emergency_appeals_estimate")
    special_purpose = _overlay_amount(year_block, "special_purpose_funds")
    columns = 4

    def entity_sum(codes: tuple[str, ...]) -> tuple[float, float, float]:
        totals = []
        for entity in ("IFRC Secretariat", "PNS", "HNS"):
            totals.append(sum(_as_float(mapping.get((entity, code))) for code in codes))
        return totals[0], totals[1], totals[2]

    rows: list[dict[str, Any]] = []
    priority_codes = [code for _group, code in _PEOPLE_THEMES if code != "EAs"]
    priority_rows = []
    for code in priority_codes:
        amounts = entity_sum((code,))
        if any(amounts):
            priority_rows.append(_matrix_amount_row(_theme_name(code, area_labels, labels), *amounts))
    if priority_rows:
        rows.append(_toned([labels["gp_matrix_sp"]], "section", span=columns))
        rows.extend(priority_rows)
        rows.append(_matrix_amount_row(labels["gp_matrix_subtotal_sp"], *entity_sum(tuple(priority_codes)), tone="subtotal"))

    enabling = entity_sum(("EFs",))
    if any(enabling):
        rows.append(_toned([labels["gp_matrix_ef"]], "section", span=columns))
        rows.append(_matrix_amount_row(labels["gp_matrix_ef_row"], *enabling))
        rows.append(_matrix_amount_row(labels["gp_matrix_subtotal_ef"], *enabling, tone="subtotal"))

    if special_purpose:
        rows.append(_toned([labels["gp_matrix_spf"]], "section", span=columns))
        rows.append(_matrix_amount_row(labels["gp_theme_spf"], special_purpose, None, None))
        rows.append(_matrix_amount_row(labels["gp_matrix_subtotal_spf"], special_purpose, None, None, tone="subtotal"))

    appeals = entity_sum(("EAs",))
    if any(appeals) or new_estimate:
        rows.append(_toned([labels["gp_matrix_ea"]], "section", span=columns))
        if any(appeals):
            rows.append(
                _matrix_amount_row(fill(labels["gp_matrix_ea_rolling"], year=year or ""), *appeals)
            )
        if new_estimate:
            rows.append(
                _matrix_amount_row(
                    fill(labels["gp_matrix_ea_new"], year=year or ""),
                    new_estimate,
                    None,
                    None,
                )
            )
        rows.append(
            _matrix_amount_row(
                labels["gp_matrix_subtotal_ea"],
                appeals[0] + (new_estimate or 0),
                appeals[1],
                appeals[2],
                tone="subtotal",
            )
        )

    ifrc_grand = _as_float(selected.get("IFRC Secretariat")) + (special_purpose or 0) + (new_estimate or 0)
    pns_grand = _as_float(selected.get("PNS"))
    hns_grand = _as_float(selected.get("HNS"))
    network = ifrc_grand + pns_grand + hns_grand
    rows.append(_matrix_amount_row(fill(labels["gp_matrix_grand_ifrc"], year=year or ""), ifrc_grand, None, None, tone="subtotal"))
    rows.append(_matrix_amount_row(labels["gp_matrix_pns_total"], None, pns_grand, None))
    rows.append(_matrix_amount_row(labels["gp_matrix_hns_total"], None, None, hns_grand))
    rows.append(
        _toned(
            [fill(labels["gp_matrix_grand_network"], year=year or "") + "  " + _chf_million(network)],
            "total",
            span=columns,
        )
    )
    undisaggregated = sum(_as_float(mapping.get((entity, "Total"))) for entity in ENTITY_ORDER)
    undis_text = (
        fill(labels["gp_matrix_undisaggregated"], amount=_chf_million(undisaggregated))
        if undisaggregated
        else ""
    )
    note = fill(labels["gp_matrix_note"], undisaggregated=undis_text).strip()
    note = f"{note} {labels['gp_matrix_pns_note']}".strip()
    return visual(
        "gp_funding_matrix",
        fill(labels["gp_matrix_title"], year=year or ""),
        labels["gp_matrix_hint"],
        kind="table",
        wide=True,
        table=table(
            fill(labels["gp_matrix_title"], year=year or ""),
            [labels["gp_col_theme"], labels["gp_matrix_ifrc"], labels["gp_matrix_pns"], labels["gp_matrix_hns"]],
            rows,
            note=note,
        ),
    )


def _overview_hero(payload, labels, year) -> dict[str, Any]:
    funding = payload.get("funding") or {}
    reach = payload.get("reach") or {}
    selected = funding.get("selected_entity") or {}
    year_block = ((payload.get("overlay") or {}).get("year") or {})
    # Same additions as the funding-requirement table: special purpose funds and
    # the estimate of new emergency appeals sit with the IFRC Secretariat.
    ifrc = _as_float(selected.get("IFRC Secretariat"))
    ifrc += _overlay_amount(year_block, "special_purpose_funds") or 0.0
    ifrc += _overlay_amount(year_block, "new_emergency_appeals_estimate") or 0.0
    hns = _as_float(selected.get("HNS"))
    pns = _as_float(selected.get("PNS"))
    total = ifrc + hns + pns
    people = reach.get("selected_total")
    pns_providers = (payload.get("pns") or {}).get("providers") or (payload.get("pns") or {}).get("top_providers") or []
    rows = [
        {
            "id": "ifrc",
            "label": labels["gp_overview_ifrc"],
            "value": ifrc,
            "display": _bubble_amount(ifrc),
            "color": "#E36B73",
        },
        {
            "id": "hns",
            "label": labels["gp_overview_hns"],
            "value": hns,
            "display": _bubble_amount(hns),
            "color": "#E2A04A",
        },
        {
            "id": "pns",
            "label": labels["gp_overview_pns"],
            "value": pns,
            "display": _bubble_amount(pns),
            "color": "#7D6AAD",
        },
    ]
    table_rows = [
        table_row([labels["gp_overview_ifrc"], ifrc]),
        table_row([labels["gp_overview_hns"], hns]),
        table_row(
            [labels["gp_overview_pns"], pns],
            country_rows([[r.get("name"), r.get("value")] for r in pns_providers]),
        ),
        table_row([labels["gp_col_total"], total]),
    ]
    return visual(
        "gp_overview_hero",
        fill(labels["gp_overview_hint"], year=year or ""),
        labels["gp_overview_bubbles_hint"],
        kind="overview",
        overview={
            "year": year,
            "total": total,
            "total_display": _bubble_amount(total),
            "total_label": labels["gp_col_total"],
            "total_caption": fill(labels["gp_overview_total_caption"], year=year or ""),
            "people": people,
            "people_display": _words_amount(people),
            "people_caption": labels["gp_overview_people_caption"],
            "rows": rows,
        },
        table=table(
            fill(labels["gp_overview_title"], year=year or ""),
            [labels["gp_col_group"], labels["gp_col_fr"]],
            table_rows,
            note=labels.get("gp_overview_table_note") or "",
        ),
    )


def _title_visual(item: dict[str, Any], title: str) -> dict[str, Any]:
    item["title"] = title
    table_spec = item.get("table")
    if isinstance(table_spec, dict):
        table_spec["title"] = title
    return item


def _million_cells(row: dict[str, Any], indexes: tuple[int, ...]) -> dict[str, Any]:
    """Print selected money cells as CHF millions. Blank cells stay blank."""
    if row.get("span"):
        return row
    cells = list(row.get("cells") or [])
    for index in indexes:
        if index >= len(cells) or cells[index] in ("", None):
            continue
        cells[index] = _chf_million(cells[index])
    updated = dict(row)
    updated["cells"] = cells
    if row.get("countries"):
        updated["countries"] = [_million_cells(dict(child), indexes) for child in row["countries"]]
    return updated


def _money_table(
    item: dict[str, Any],
    title: str,
    *,
    limit: int | None,
    money_indexes: tuple[int, ...],
    million_label: str,
) -> dict[str, Any]:
    """Retitle a list visual and show its amounts in CHF million, optionally the top N."""
    item = _title_visual(copy.deepcopy(item), title)
    table_spec = item.get("table")
    if not isinstance(table_spec, dict):
        return item
    columns = list(table_spec.get("columns") or [])
    for index in money_indexes:
        if 0 <= index < len(columns) and million_label not in columns[index]:
            columns[index] = f"{columns[index]} ({million_label})"
    table_spec["columns"] = columns
    rows = list(table_spec.get("rows") or [])
    body = [row for row in rows if row.get("tone") != "total"]
    if limit is not None:
        body = body[:limit]
    shown = [_million_cells(copy.deepcopy(row), money_indexes) for row in body]
    total_src = next((row for row in rows if row.get("tone") == "total"), None)
    if total_src is not None and body:
        width = len(columns)
        raw = [""] * width
        raw[0] = (total_src.get("cells") or [""])[0]
        for index in money_indexes:
            raw[index] = sum(
                _as_float((row.get("cells") or [None])[index])
                for row in body
                if index < len(row.get("cells") or [])
            )
        shown.append(_million_cells(_toned(raw, "total"), money_indexes))
    table_spec["rows"] = shown
    return item


def _executive(payload, labels, year, area_labels):
    """One page of the executive-summary visuals, in the PDF's order and wording."""
    year_text = year or ""
    people = _title_visual(
        _people_share_visual(payload, labels, year, area_labels),
        fill(labels["gp_exec_people_title"], year=year_text),
    )
    geo = _title_visual(
        _geo_million_visual(payload, labels, year, area_labels),
        fill(labels["gp_exec_geo_title"], year=year_text),
    )
    compare = _title_visual(
        _ifrc_network_visual(payload, labels, year, area_labels),
        fill(labels["gp_exec_theme_title"], year=year_text),
    )
    hero = _money_table(
        _overview_hero(payload, labels, year),
        fill(labels["gp_exec_bubbles_title"], year=year_text),
        limit=None,
        money_indexes=(1,),
        million_label=labels["gp_exec_million"],
    )
    matrix = _title_visual(
        _funding_matrix_visual(payload, labels, year, area_labels),
        fill(labels["gp_exec_matrix_title"], year=year_text),
    )
    _appeal_kpis, appeal_visuals, _appeal_notes = _emergencies(payload, labels, year, area_labels)
    emergencies = _money_table(
        appeal_visuals[0],
        fill(labels["gp_exec_emergencies_title"], year=year_text),
        limit=10,
        money_indexes=(3, 4),
        million_label=labels["gp_exec_million"],
    )
    _pns_kpis, pns_visuals, _pns_notes = _pns(payload, labels, year, area_labels)
    providers = _money_table(
        pns_visuals[0],
        fill(labels["gp_exec_pns_title"], year=year_text),
        limit=10,
        money_indexes=(1,),
        million_label=labels["gp_exec_million"],
    )
    recipients = _money_table(
        pns_visuals[1],
        fill(labels["gp_exec_countries_title"], year=year_text),
        limit=10,
        money_indexes=(1,),
        million_label=labels["gp_exec_million"],
    )
    notes = [labels["gp_note_live"], labels["gp_note_round_year"]]
    overlay_year = ((payload.get("overlay") or {}).get("year") or {})
    if overlay_year.get("use_manual_ea_rollover"):
        notes.append(labels["gp_note_emergencies"])
    if overlay_year.get("note"):
        notes.append(str(overlay_year["note"]))
    return [], [people, geo, compare, hero, matrix, emergencies, providers, recipients], notes


def _overview(payload, labels, year, area_labels):
    overlay_year = ((payload.get("overlay") or {}).get("year") or {})
    kpis = [
        _kpi("gp_countries", labels["gp_kpi_countries"], payload.get("countries_submitting"), "int", labels, year),
    ]
    if overlay_year.get("special_purpose_funds") is not None:
        kpis.append(
            _kpi("gp_spf", labels["gp_kpi_spf"], overlay_year.get("special_purpose_funds"), "money", labels, year)
        )
    if overlay_year.get("new_emergency_appeals_estimate") is not None:
        kpis.append(
            _kpi(
                "gp_ea_est",
                labels["gp_kpi_ea_estimate"],
                overlay_year.get("new_emergency_appeals_estimate"),
                "money",
                labels,
                year,
            )
        )

    people_visual = _people_share_visual(payload, labels, year, area_labels)
    geo_visual = _geo_million_visual(payload, labels, year, area_labels)
    compare_visual = _ifrc_network_visual(payload, labels, year, area_labels)
    hero = _overview_hero(payload, labels, year)
    matrix_visual = _funding_matrix_visual(payload, labels, year, area_labels)

    nsif_share = (payload.get("secretariat") or {}).get("nsif_share") or {}
    countries = payload.get("countries") or []
    nsif_count = sum(1 for c in countries if c.get("nsif") and c.get("plan_submitted"))
    other_count = sum(1 for c in countries if not c.get("nsif") and c.get("plan_submitted"))
    submit_visual = visual(
        "gp_submit_priority",
        labels["gp_submit_title"],
        labels["gp_submit_hint"],
        chart=_two_slice_pie(
            [labels["gp_nsif"], labels["gp_other"]],
            [nsif_count, other_count],
            series_name=labels["gp_kpi_countries"],
            fmt="int",
        ),
        table=table(
            labels["gp_submit_title"],
            [labels["gp_col_group"], labels["gp_kpi_countries"], labels["gp_col_fr"]],
            plain_rows(
                [
                    [labels["gp_nsif"], nsif_count, nsif_share.get("nsif")],
                    [labels["gp_other"], other_count, nsif_share.get("other")],
                ]
            ),
        ),
    )

    notes = [labels["gp_note_live"], labels["gp_note_round_year"]]
    if overlay_year.get("use_manual_ea_rollover"):
        notes.append(labels["gp_note_emergencies"])
    if overlay_year.get("note"):
        notes.append(str(overlay_year["note"]))
    return kpis, [people_visual, geo_visual, compare_visual, hero, matrix_visual, submit_visual], notes


def _secretariat(payload, labels, year, area_labels):
    sec = payload.get("secretariat") or {}
    by_theme = sec.get("by_theme") or {}
    themes = [c for c in THEME_CODES if by_theme.get(c)] or list(THEME_CODES)
    share = sec.get("nsif_share") or {}
    kpis = [
        _kpi("sec_total", labels["gp_kpi_secretariat"], sec.get("total"), "money", labels, year),
        _kpi("sec_nsif", labels["gp_kpi_nsif_fr"], share.get("nsif"), "money", labels, year),
        _kpi("sec_other", labels["gp_kpi_other_fr"], share.get("other"), "money", labels, year),
    ]
    theme_visual = visual(
        "gp_sec_theme",
        fill(labels["gp_sec_theme_title"], year=year or ""),
        labels["gp_sec_theme_hint"],
        chart=chart(
            [_area_name(a, area_labels) for a in themes],
            [
                series(
                    labels["gp_kpi_secretariat"],
                    [by_theme.get(a) for a in themes],
                    kind="column",
                    color=COLORS["navy"],
                    fmt="money",
                )
            ],
            axes={"primary": axis("money")},
        ),
        table=table(
            fill(labels["gp_sec_theme_title"], year=year or ""),
            [labels["gp_col_theme"], labels["gp_col_fr"]],
            plain_rows([[_area_name(a, area_labels), by_theme.get(a)] for a in themes]),
        ),
    )
    top = sec.get("top_recipients") or []
    top_visual = visual(
        "gp_sec_top",
        labels["gp_sec_top_title"],
        labels["gp_sec_top_hint"],
        chart=chart(
            [r.get("country") for r in top[:12]],
            [
                series(
                    labels["gp_col_fr"],
                    [r.get("value") for r in top[:12]],
                    kind="column",
                    color=COLORS["red"],
                    fmt="money",
                )
            ],
            axes={"primary": axis("money")},
            legend=False,
            horizontal=True,
            height=320,
        ),
        table=table(
            labels["gp_sec_top_title"],
            [labels["gp_col_country"], labels["gp_col_fr"], labels["gp_nsif"]],
            plain_rows([[r.get("country"), r.get("value"), labels["gp_yes"] if r.get("nsif") else labels["gp_no"]] for r in top]),
        ),
    )
    share_visual = visual(
        "gp_sec_share",
        labels["gp_sec_share_title"],
        labels["gp_sec_share_hint"],
        chart=_two_slice_pie(
            [labels["gp_nsif"], labels["gp_other"]],
            [share.get("nsif"), share.get("other")],
            series_name=labels["gp_col_fr"],
            fmt="money",
        ),
    )
    return kpis, [theme_visual, top_visual, share_visual], [labels["gp_note_live"]]


def _pns(payload, labels, year, area_labels):
    pns = payload.get("pns") or {}
    kpis = [
        _kpi("pns_providers", labels["gp_kpi_pns_providers"], pns.get("provider_count"), "int", labels, year),
        _kpi("pns_recipients", labels["gp_kpi_pns_recipients"], pns.get("recipient_count"), "int", labels, year),
    ]
    providers = pns.get("providers") or pns.get("top_providers") or []
    chart_providers = pns.get("top_providers") or providers[:15]
    recipients = pns.get("top_recipients") or []
    provider_visual = visual(
        "gp_pns_providers",
        labels["gp_pns_providers_title"],
        labels["gp_pns_providers_hint"],
        chart=chart(
            [r.get("name") for r in chart_providers[:10]],
            [
                series(
                    labels["gp_col_fr"],
                    [r.get("value") for r in chart_providers[:10]],
                    kind="column",
                    color=COLORS["teal"],
                    fmt="money",
                )
            ],
            axes={"primary": axis("money")},
            legend=False,
            horizontal=True,
            data_labels=True,
            height=320,
        ),
        table=table(
            labels["gp_pns_providers_title"],
            [labels["gp_col_pns"], labels["gp_col_fr"]],
            plain_rows([[r.get("name"), r.get("value")] for r in providers]),
            note=labels.get("gp_pns_providers_table_note") or "",
        ),
    )
    recipient_visual = visual(
        "gp_pns_recipients",
        labels["gp_pns_recipients_title"],
        labels["gp_pns_recipients_hint"],
        chart=chart(
            [r.get("country") for r in recipients[:10]],
            [
                series(
                    labels["gp_col_fr"],
                    [r.get("value") for r in recipients[:10]],
                    kind="column",
                    color=COLORS["purple"],
                    fmt="money",
                )
            ],
            axes={"primary": axis("money")},
            legend=False,
            horizontal=True,
            data_labels=True,
            height=320,
        ),
        table=table(
            labels["gp_pns_recipients_title"],
            [labels["gp_col_country"], labels["gp_col_fr"], labels["gp_nsif"]],
            plain_rows(
                [[r.get("country"), r.get("value"), labels["gp_yes"] if r.get("nsif") else labels["gp_no"]] for r in recipients]
            ),
        ),
    )
    return kpis, [provider_visual, recipient_visual], [labels["gp_note_live"]]


def _yearly(payload, labels, year, area_labels):
    funding = payload.get("funding") or {}
    by_year = funding.get("by_theme_year") or []
    years = [r.get("year") for r in by_year]
    theme_series = []
    for area in THEME_CODES:
        theme_series.append(
            series(
                _area_name(area, area_labels),
                [r.get(area) for r in by_year],
                kind="column",
                color=THEME_COLORS.get(area, COLORS["grey"]),
                fmt="money",
            )
        )
    entity_year = funding.get("by_entity_year") or []
    entity_series = [
        series(
            ent,
            [r.get(ent) for r in entity_year],
            kind="line",
            color=ENTITY_COLORS.get(ent, COLORS["grey"]),
            fmt="money",
        )
        for ent in payload.get("entity_order") or []
    ]
    kpis = [
        _kpi("yr_total", labels["gp_kpi_total_fr"], funding.get("selected_total"), "money", labels, year),
    ]
    theme_visual = visual(
        "gp_yearly_theme",
        labels["gp_yearly_theme_title"],
        labels["gp_yearly_theme_hint"],
        chart=chart(years, theme_series, axes={"primary": axis("money")}, stacked=True, height=340),
        table=table(
            labels["gp_yearly_theme_title"],
            [labels["year"], *[_area_name(a, area_labels) for a in THEME_CODES]],
            plain_rows([[r.get("year"), *[r.get(a) for a in THEME_CODES]] for r in by_year]),
        ),
    )
    entity_visual = visual(
        "gp_yearly_entity",
        labels["gp_yearly_entity_title"],
        labels["gp_yearly_entity_hint"],
        chart=chart(
            [r.get("year") for r in entity_year],
            entity_series,
            axes={"primary": axis("money")},
            height=300,
        ),
        table=table(
            labels["gp_yearly_entity_title"],
            [labels["year"], *(payload.get("entity_order") or []), labels["gp_col_total"]],
            plain_rows(
                [[r.get("year"), *[r.get(e) for e in (payload.get("entity_order") or [])], r.get("total")] for r in entity_year]
            ),
        ),
    )
    return kpis, [theme_visual, entity_visual], [labels["gp_note_live"]]


def _regional(payload, labels, year, area_labels):
    rows = [
        r
        for r in ((payload.get("funding") or {}).get("by_theme_region") or [])
        if r.get("year") == year
    ]
    regions = [r.get("key") for r in rows]
    kpis = [_kpi("reg_count", labels["gp_kpi_regions"], len(regions), "int", labels, year)]
    series_list = []
    for area in THEME_CODES:
        if any(r.get(area) for r in rows):
            series_list.append(
                series(
                    _area_name(area, area_labels),
                    [r.get(area) for r in rows],
                    kind="column",
                    color=THEME_COLORS.get(area, COLORS["grey"]),
                    fmt="money",
                )
            )
    visual_chart = visual(
        "gp_regional_theme",
        fill(labels["gp_regional_title"], year=year or ""),
        labels["gp_regional_hint"],
        chart=chart(regions, series_list, axes={"primary": axis("money")}, stacked=True, height=340)
        if regions
        else chart([], [], axes={"primary": axis("money")}),
        table=table(
            fill(labels["gp_regional_title"], year=year or ""),
            [labels["gp_col_region"], *[_area_name(a, area_labels) for a in THEME_CODES], labels["gp_col_total"]],
            plain_rows(
                [
                    [
                        r.get("key"),
                        *[r.get(a) for a in THEME_CODES],
                        sum(float(r.get(a) or 0) for a in THEME_CODES),
                    ]
                    for r in rows
                ]
            ),
        ),
    )
    return kpis, [visual_chart], [labels["gp_note_live"]]


def _divisional(payload, labels, year, area_labels):
    divisions = (payload.get("overlay") or {}).get("divisions") or []
    by_div: dict[str, float] = {}
    for row in divisions:
        name = str(row.get("division") or "").strip()
        if not name:
            continue
        by_div[name] = by_div.get(name, 0.0) + float(row.get("value") or 0)
    names = sorted(by_div, key=lambda n: (-by_div[n], n.lower()))
    kpis = [
        _kpi("div_total", labels["gp_kpi_divisional"], sum(by_div.values()) or None, "money", labels, year),
        _kpi("div_count", labels["gp_kpi_divisions"], len(names) or None, "int", labels, year),
    ]
    visual_chart = visual(
        "gp_divisional",
        fill(labels["gp_divisional_title"], year=year or ""),
        labels["gp_divisional_hint"],
        chart=chart(
            names,
            [
                series(
                    labels["gp_col_fr"],
                    [by_div[n] for n in names],
                    kind="column",
                    color=COLORS["navy"],
                    fmt="money",
                )
            ],
            axes={"primary": axis("money")},
            legend=False,
            horizontal=True,
            height=320,
        )
        if names
        else chart([], [], axes={"primary": axis("money")}),
        table=table(
            fill(labels["gp_divisional_title"], year=year or ""),
            [labels["gp_col_division"], labels["gp_col_department"], labels["gp_col_theme"], labels["gp_col_fr"]],
            plain_rows(
                [
                    [
                        d.get("division"),
                        d.get("department"),
                        _area_name(str(d.get("area") or ""), area_labels),
                        d.get("value"),
                    ]
                    for d in divisions
                ]
            ),
        ),
    )
    notes = [labels["gp_note_divisional"]]
    if not divisions:
        notes.append(labels["gp_note_divisional_empty"])
    return kpis, [visual_chart], notes


def _geo(payload, labels, year, area_labels):
    rows = [
        r
        for r in ((payload.get("funding") or {}).get("by_theme_region") or [])
        if r.get("year") == year
    ]
    nsif_countries = sorted(
        (c for c in payload.get("countries") or [] if c.get("nsif") and c.get("total")),
        key=lambda c: (-float(c.get("total") or 0), str(c.get("country")).lower()),
    )[:10]
    kpis = [
        _kpi("geo_nsif", labels["gp_kpi_nsif_countries"], len([c for c in payload.get("countries") or [] if c.get("nsif")]), "int", labels, year),
    ]
    regional = _region_composition(
        "gp_geo_region",
        fill(labels["gp_geo_title"], year=year or ""),
        labels["gp_geo_hint"],
        rows,
        area_labels,
        labels,
        fmt="money",
        height=340,
    )
    nsif_visual = visual(
        "gp_geo_nsif",
        labels["gp_geo_nsif_title"],
        labels["gp_geo_nsif_hint"],
        chart=chart(
            [c.get("country") for c in nsif_countries],
            [
                series(
                    labels["gp_col_fr"],
                    [c.get("total") for c in nsif_countries],
                    kind="column",
                    color=COLORS["red"],
                    fmt="money",
                )
            ],
            axes={"primary": axis("money")},
            legend=False,
            horizontal=True,
            height=300,
        ),
        table=table(
            labels["gp_geo_nsif_title"],
            [labels["gp_col_country"], labels["gp_col_region"], labels["gp_col_fr"]],
            plain_rows([[c.get("country"), c.get("region"), c.get("total")] for c in nsif_countries]),
        ),
    )
    return kpis, [regional, nsif_visual], [labels["gp_note_live"]]


def _people_reached(payload, labels, year, area_labels):
    reach = payload.get("reach") or {}
    selected = reach.get("selected_theme") or {}
    codes = [c for c in THEME_CODES if selected.get(c)] or list(THEME_CODES)
    rows = [r for r in reach.get("by_theme_region") or [] if r.get("year") == year]
    kpis = [_kpi("reach_total", labels["gp_kpi_reach"], reach.get("selected_total"), "int", labels, year)]
    theme_visual = visual(
        "gp_people_theme",
        fill(labels["gp_people_theme_title"], year=year or ""),
        labels["gp_people_theme_hint"],
        chart=chart(
            [_area_name(a, area_labels) for a in codes],
            [
                series(
                    labels["gp_kpi_reach"],
                    [selected.get(a) for a in codes],
                    kind="column",
                    color=COLORS["teal"],
                    fmt="int",
                )
            ],
            axes={"primary": axis("int")},
            legend=False,
        ),
        table=table(
            fill(labels["gp_people_theme_title"], year=year or ""),
            [labels["gp_col_theme"], labels["gp_kpi_reach"]],
            plain_rows([[_area_name(a, area_labels), selected.get(a)] for a in codes]),
        ),
    )
    region_visual = _region_composition(
        "gp_people_region",
        fill(labels["gp_people_region_title"], year=year or ""),
        labels["gp_people_region_hint"],
        rows,
        area_labels,
        labels,
        fmt="int",
        height=320,
    )
    return kpis, [theme_visual, region_visual], [labels["gp_note_live"]]


def _emergencies(payload, labels, year, area_labels):
    overlay = payload.get("overlay") or {}
    appeals = overlay.get("appeals") or []
    year_block = overlay.get("year") or {}
    ea_theme = ((payload.get("funding") or {}).get("selected_theme") or {}).get("EAs")
    kpis = [
        _kpi("ea_plan", labels["gp_kpi_ea_plan"], ea_theme, "money", labels, year),
        _kpi("ea_sprm", labels["gp_kpi_ea_sprm"], payload.get("eas_sprm_total"), "money", labels, year),
        _kpi(
            "ea_est",
            labels["gp_kpi_ea_estimate"],
            year_block.get("new_emergency_appeals_estimate"),
            "money",
            labels,
            year,
        ),
        _kpi("ea_appeals", labels["gp_kpi_appeals"], len(appeals) or None, "int", labels, year),
    ]
    if year_block.get("use_manual_ea_rollover"):
        kpis.insert(
            1,
            _kpi(
                "ea_rollover",
                labels["gp_kpi_ea_rollover"],
                year_block.get("emergency_appeals_rollover"),
                "money",
                labels,
                year,
            ),
        )
    ranked = sorted(appeals, key=lambda row: (-_as_float(row.get("amount_requested")), str(row.get("name") or "")))
    appeal_rows = plain_rows(
        [
            [
                a.get("name"),
                a.get("country") or a.get("iso3"),
                a.get("region"),
                a.get("amount_requested"),
                a.get("amount_funded"),
            ]
            for a in ranked
        ]
    )
    if ranked:
        appeal_rows.append(
            _toned(
                [
                    labels["gp_col_total"],
                    "",
                    "",
                    sum(_as_float(a.get("amount_requested")) for a in ranked),
                    sum(_as_float(a.get("amount_funded")) for a in ranked),
                ],
                "total",
            )
        )
    appeal_visual = visual(
        "gp_appeals",
        labels["gp_appeals_title"],
        labels["gp_appeals_hint"],
        chart=chart(
            [a.get("name") or a.get("country") or a.get("iso3") for a in ranked[:10]],
            [
                series(
                    labels["gp_col_requested"],
                    [a.get("amount_requested") for a in ranked[:10]],
                    kind="column",
                    color=COLORS["navy"],
                    fmt="money",
                )
            ],
            axes={"primary": axis("money")},
            legend=False,
            horizontal=True,
            data_labels=True,
            height=320,
        )
        if ranked
        else chart([], [], axes={"primary": axis("money")}),
        table=table(
            labels["gp_appeals_title"],
            [
                labels["gp_col_appeal"],
                labels["gp_col_country"],
                labels["gp_col_region"],
                labels["gp_col_requested"],
                labels["gp_col_funded"],
            ],
            appeal_rows,
        ),
    )
    notes = [labels["gp_note_emergencies"]]
    return kpis, [appeal_visual], notes


def _countries(payload, labels, year, area_labels):
    rows = payload.get("countries") or []
    kpis = [
        _kpi("c_submit", labels["gp_kpi_countries"], payload.get("countries_submitting"), "int", labels, year),
        _kpi("c_fr", labels["gp_kpi_countries_fr"], payload.get("countries_with_fr"), "int", labels, year),
        _kpi("c_nsif", labels["gp_kpi_nsif_countries"], sum(1 for r in rows if r.get("nsif")), "int", labels, year),
    ]
    visual_table = visual(
        "gp_countries",
        labels["gp_countries_title"],
        labels["gp_countries_hint"],
        wide=True,
        kind="chart",
        chart=chart(
            [r.get("country") for r in rows[:20]],
            [
                series(
                    labels["gp_col_fr"],
                    [r.get("total") for r in rows[:20]],
                    kind="column",
                    color=COLORS["navy"],
                    fmt="money",
                )
            ],
            axes={"primary": axis("money")},
            legend=False,
            horizontal=True,
            height=300,
        ),
        table=table(
            labels["gp_countries_title"],
            [
                labels["gp_col_country"],
                labels["gp_col_region"],
                labels["gp_nsif"],
                labels["gp_oda"],
                labels["gp_col_inform"],
                labels["gp_col_submitted"],
                labels["gp_col_fr"],
            ],
            plain_rows(
                [
                    [
                        r.get("country"),
                        r.get("region"),
                        labels["gp_yes"] if r.get("nsif") else labels["gp_no"],
                        labels["gp_yes"] if r.get("oda") else labels["gp_no"],
                        r.get("inform"),
                        labels["gp_yes"] if r.get("plan_submitted") else labels["gp_no"],
                        r.get("total"),
                    ]
                    for r in rows
                ]
            ),
        ),
    )
    return kpis, [visual_table], [labels["gp_note_categories"]]


def _prioritisation(payload, labels, year, area_labels):
    prio = payload.get("prioritisation") or {}
    rows = prio.get("rows") or []
    groups = prio.get("group_counts") or []
    flags = prio.get("flag_counts") or {}
    kpis = [
        _kpi("pr_eligible", labels["gp_kpi_eligible"], prio.get("eligible"), "int", labels, year),
        _kpi("pr_part", labels["gp_kpi_participation"], prio.get("participation_up"), "int", labels, year),
        _kpi(
            "pr_pns",
            labels["gp_kpi_pns_among"],
            prio.get("pns_among_participants"),
            "int",
            labels,
            year,
        ),
        _kpi(
            "pr_pns_pct",
            labels["gp_kpi_pns_among_pct"],
            prio.get("pns_among_participants_pct"),
            "pct",
            labels,
            year,
        ),
    ]
    group_visual = visual(
        "gp_prio_groups",
        labels["gp_prio_groups_title"],
        labels["gp_prio_groups_hint"],
        chart=chart(
            [g.get("group") for g in groups],
            [
                series(
                    labels["gp_kpi_countries"],
                    [g.get("count") for g in groups],
                    kind="column",
                    color=COLORS["teal"],
                    fmt="int",
                )
            ],
            axes={"primary": axis("int")},
            legend=False,
            height=280,
        ),
        table=table(
            labels["gp_prio_groups_title"],
            [labels["gp_col_group"], labels["gp_kpi_countries"]],
            plain_rows([[g.get("group"), g.get("count")] for g in groups]),
        ),
    )
    flag_visual = visual(
        "gp_prio_flags",
        labels["gp_prio_flags_title"],
        labels["gp_prio_flags_hint"],
        chart=chart(
            [
                labels["gp_flag_inform"],
                labels["gp_oda"],
                labels["gp_nsif"],
                labels["gp_flag_large"],
                labels["gp_flag_pns"],
            ],
            [
                series(
                    labels["gp_kpi_countries"],
                    [
                        flags.get("inform"),
                        flags.get("oda"),
                        flags.get("nsif"),
                        flags.get("large_emergency"),
                        flags.get("pns"),
                    ],
                    kind="column",
                    color=COLORS["amber"],
                    fmt="int",
                )
            ],
            axes={"primary": axis("int")},
            legend=False,
            height=280,
        ),
    )
    table_visual = visual(
        "gp_prio_table",
        labels["gp_prio_table_title"],
        labels["gp_prio_table_hint"],
        wide=True,
        chart=chart(
            [r.get("country") for r in rows[:20]],
            [
                series(
                    labels["gp_col_score"],
                    [r.get("prioritisation_score") for r in rows[:20]],
                    kind="column",
                    color=COLORS["navy"],
                    fmt="int",
                )
            ],
            axes={"primary": axis("int")},
            legend=False,
            horizontal=True,
            height=300,
        ),
        table=table(
            labels["gp_prio_table_title"],
            [
                labels["gp_col_country"],
                labels["gp_col_region"],
                labels["gp_col_score"],
                labels["gp_col_group"],
                labels["gp_col_inform"],
                labels["gp_oda"],
                labels["gp_nsif"],
                labels["gp_flag_large"],
                labels["gp_flag_pns"],
                labels["gp_col_submitted"],
            ],
            plain_rows(
                [
                    [
                        r.get("country"),
                        r.get("region"),
                        r.get("prioritisation_score"),
                        r.get("prioritisation_group"),
                        r.get("inform"),
                        labels["gp_yes"] if r.get("oda") else labels["gp_no"],
                        labels["gp_yes"] if r.get("nsif") else labels["gp_no"],
                        labels["gp_yes"] if r.get("large_emergency") else labels["gp_no"],
                        labels["gp_yes"] if r.get("pns") else labels["gp_no"],
                        labels["gp_yes"] if r.get("participation_up") else labels["gp_no"],
                    ]
                    for r in rows
                ]
            ),
        ),
    )
    return kpis, [group_visual, flag_visual, table_visual], [labels["gp_note_prioritisation"]]

"""Canonical form-item types.

``form_item.item_type`` is the data type of a field (``number``, ``yesno``,
``text``, ...) or a structural kind (``matrix``, ``document_field``, ``image``,
``plugin_*``). A standard indicator is an optional ``indicator_bank_id`` on any
compatible field, not a separate item type.

Older rows still store ``item_type`` as ``indicator`` or ``question`` and keep
the data type in the ``type`` column. Readers accept both vocabularies.
"""

from __future__ import annotations

SCALAR_ITEM_TYPES = (
    "text",
    "textarea",
    "number",
    "percentage",
    "yesno",
    "single_choice",
    "multiple_choice",
    "date",
    "datetime",
    "blank",
)

STRUCTURAL_ITEM_TYPES = ("matrix", "document_field", "image")

LEGACY_ITEM_TYPES = ("indicator", "question")

# Data types the indicator entry widget can render (disaggregation, reporting mode).
INDICATOR_WIDGET_DATA_TYPES = frozenset({
    "number",
    "percentage",
    "yesno",
    "date",
    "datetime",
    "text",
    "textarea",
    "currency",
})

CHOICE_DATA_TYPES = frozenset({"single_choice", "multiple_choice"})

# Data types that can prefill a default value on a blank assignment (a literal or a
# template variable). It is a property of the data type, not of a standard-indicator link.
DEFAULT_VALUE_DATA_TYPES = frozenset({"number", "percentage"})

FIELD_ITEM_TYPES = SCALAR_ITEM_TYPES + LEGACY_ITEM_TYPES

# Item types that can hold a submitted value or a matrix (label search, AI retrieval).
DATA_BEARING_ITEM_TYPES = FIELD_ITEM_TYPES + ("matrix",)

PLUGIN_PREFIX = "plugin_"

FAMILY_FIELD = "field"
FAMILY_MATRIX = "matrix"
FAMILY_DOCUMENT = "document"
FAMILY_IMAGE = "image"
FAMILY_PLUGIN = "plugin"

# Indicator-bank measurement codes -> stored field data type.
BANK_TYPE_TO_ITEM_TYPE = {
    "number": "number",
    "integer": "number",
    "percentage": "percentage",
    "text": "text",
    "yesno": "yesno",
    "boolean": "yesno",
    "date": "date",
}

_TYPE_ALIASES = {
    "count": "number",
    "integer": "number",
    "currency": "number",
    "string": "text",
    "boolean": "yesno",
    "bool": "yesno",
    "yes/no": "yesno",
    "yes_no": "yesno",
    "long_text": "textarea",
    "note": "blank",
}

# Aliases the data migration rewrites, in addition to the scalar vocabulary.
MIGRATABLE_TYPE_VALUES = frozenset(SCALAR_ITEM_TYPES) | frozenset(_TYPE_ALIASES)


def _clean(value) -> str:
    if value is None:
        return ""
    return str(value).strip().lower()


def is_plugin_type(item_type) -> bool:
    return _clean(item_type).startswith(PLUGIN_PREFIX)


def is_scalar_item_type(item_type) -> bool:
    return _clean(item_type) in SCALAR_ITEM_TYPES


def is_legacy_item_type(item_type) -> bool:
    return _clean(item_type) in LEGACY_ITEM_TYPES


def family(item_type) -> str | None:
    """Structural family. Legacy indicator/question rows are fields."""
    kind = _clean(item_type)
    if not kind:
        return None
    if kind in SCALAR_ITEM_TYPES or kind in LEGACY_ITEM_TYPES or kind in _TYPE_ALIASES:
        return FAMILY_FIELD
    if kind == "matrix":
        return FAMILY_MATRIX
    if kind in ("document_field", "document"):
        return FAMILY_DOCUMENT
    if kind == "image":
        return FAMILY_IMAGE
    if kind.startswith(PLUGIN_PREFIX):
        return FAMILY_PLUGIN
    return None


def _map_data_type(raw: str) -> str | None:
    if not raw:
        return None
    if raw in SCALAR_ITEM_TYPES:
        return raw
    return _TYPE_ALIASES.get(raw)


def bank_type_to_item_type(bank_type) -> str | None:
    """Map an indicator-bank measurement code onto a field data type."""
    raw = _clean(bank_type)
    if not raw:
        return None
    mapped = BANK_TYPE_TO_ITEM_TYPE.get(raw)
    if mapped:
        return mapped
    return _map_data_type(raw)


def bank_types_compatible_with(item_type) -> frozenset[str]:
    """Bank measurement codes that store as this field data type."""
    target = _clean(item_type)
    if target in LEGACY_ITEM_TYPES:
        return frozenset()
    return frozenset(
        code for code, stored in BANK_TYPE_TO_ITEM_TYPE.items() if stored == target
    )


def can_link_indicator(item_type, type_value=None) -> bool:
    """True when this item may carry a standard-indicator link.

    Any item that holds data can: data fields, matrix tables, document uploads and
    plugin items. Display-only items (``blank`` notes and ``image``) hold no value,
    so there is nothing to measure.
    """
    kind = _clean(item_type)
    fam = family(kind)
    if fam is None or fam == FAMILY_IMAGE:
        return False
    if fam == FAMILY_FIELD:
        return (data_type_of(kind, type_value) or kind) != "blank"
    return True


def bank_link_compatible(item_type, bank_type, type_value=None) -> bool:
    """True when linking this item to a bank row is consistent with its kind.

    A data field must share the bank's measurement type. Matrix, document and
    plugin items have no single data type, so any bank row fits.
    """
    if not can_link_indicator(item_type, type_value):
        return False
    if family(item_type) != FAMILY_FIELD:
        return True
    target = data_type_of(item_type, type_value)
    mapped = bank_type_to_item_type(bank_type)
    if not target or not mapped:
        return False
    return target == mapped


def data_type_of(item_type, type_value=None) -> str | None:
    """Data type of a field, or None for structural items and unknown legacy rows."""
    kind = _clean(item_type)
    data = _clean(type_value)
    if kind in SCALAR_ITEM_TYPES:
        return kind
    if kind in LEGACY_ITEM_TYPES:
        return _map_data_type(data)
    return None


def normalize_legacy(item_type, type_value=None, bank_id=None) -> str | None:
    """Canonical ``item_type`` for a stored or imported row.

    Structural kinds and plugin types pass through. Legacy ``indicator`` /
    ``question`` resolve to the data type in ``type_value``. ``bank_id`` is
    accepted so callers can pass the link without a second signature; it does
    not change the data type. Returns None when a legacy row has no known type.
    """
    del bank_id  # link is metadata; the data type comes from the type columns
    kind = _clean(item_type)
    if not kind:
        return None
    if kind in SCALAR_ITEM_TYPES or kind in STRUCTURAL_ITEM_TYPES or is_plugin_type(kind):
        return kind
    if kind in ("document",):
        return "document_field"
    if kind in LEGACY_ITEM_TYPES:
        return _map_data_type(_clean(type_value))
    aliased = _TYPE_ALIASES.get(kind)
    if aliased:
        return aliased
    return None


_DATA_TYPE_LABELS = {
    "yesno": "Yes / No",
    "blank": "Blank / Note",
}


def data_type_label(data_type) -> str:
    """Builder label for a data type: ``number`` -> ``Number``, ``yesno`` -> ``Yes / No``."""
    key = _clean(data_type) or ""
    return _DATA_TYPE_LABELS.get(key) or key.replace("_", " ").title()


def canonical_field_type(data_type, fallback: str | None = None) -> str | None:
    """Stored data type for a field, or ``fallback`` when the value is unknown."""
    mapped = _map_data_type(_clean(data_type)) or bank_type_to_item_type(data_type)
    if mapped:
        return mapped
    return fallback


def assign_stored_field_type(item, data_type, fallback: str = "text") -> str:
    """Write the same canonical data type to ``item_type`` and ``type``."""
    canonical = canonical_field_type(data_type, fallback=fallback) or fallback
    item.item_type = canonical
    item.type = canonical
    return canonical


def supports_default_value(item_type, type_value=None) -> bool:
    """True when a field of this data type can carry ``config.default_value``."""
    return data_type_of(item_type, type_value) in DEFAULT_VALUE_DATA_TYPES


def widget_family_of(item_type, type_value=None, indicator_bank_id=None) -> str:
    """Entry-form widget.

    First release: a bank-linked field uses the indicator widget when that
    widget can render its data type. Choice and blank fields stay on the
    question widget so their options are not dropped. Legacy ``item_type``
    ``indicator`` always uses the indicator widget.
    """
    fam = family(item_type)
    if fam != FAMILY_FIELD:
        return fam or (_clean(item_type) or FAMILY_FIELD)
    if _clean(item_type) == "indicator":
        return "indicator"
    data_type = data_type_of(item_type, type_value)
    if indicator_bank_id is not None and data_type in INDICATOR_WIDGET_DATA_TYPES:
        return "indicator"
    return "question"


def legacy_api_type(item_type, type_value=None, indicator_bank_id=None) -> str | None:
    """Deprecated public API ``type`` / ``form_item_type``.

    Fields still report ``indicator`` or ``question``. Structural kinds are
    unchanged. New clients should read ``data_type`` and ``indicator_bank_id``.
    """
    kind = _clean(item_type)
    fam = family(kind)
    if fam == FAMILY_FIELD:
        return widget_family_of(kind, type_value, indicator_bank_id)
    if kind == "document":
        return "document_field"
    return kind or None


def expand_item_type_list(types) -> list[str]:
    """Widen a legacy indicator/question type list so data-type rows match."""
    requested = [str(value) for value in (types or []) if value]
    widened = set(requested)
    if "indicator" in widened or "question" in widened:
        widened.update(SCALAR_ITEM_TYPES)
        widened.update(LEGACY_ITEM_TYPES)
    return list(widened)


def item_type_filter(item_type_column, type_column, bank_column, requested: str):
    """SQLAlchemy clause matching a requested item type in both vocabularies.

    ``indicator`` means the indicator entry widget (legacy rows, or a linked
    field whose data type that widget renders). ``question`` means every other
    field. A scalar name matches that data type on new rows and on the legacy
    ``type`` column.
    """
    from sqlalchemy import and_, func, or_

    req = _clean(requested)
    if req == "indicator":
        return or_(
            item_type_column == "indicator",
            and_(
                bank_column.isnot(None),
                item_type_column.in_(tuple(INDICATOR_WIDGET_DATA_TYPES)),
            ),
        )
    if req == "question":
        widget_types = tuple(INDICATOR_WIDGET_DATA_TYPES)
        type_not_widget = func.lower(func.coalesce(type_column, "")).notin_(widget_types)
        return or_(
            and_(
                item_type_column == "question",
                or_(bank_column.is_(None), type_not_widget),
            ),
            and_(
                item_type_column.in_(SCALAR_ITEM_TYPES),
                or_(
                    bank_column.is_(None),
                    item_type_column.notin_(widget_types),
                ),
            ),
        )
    return or_(
        item_type_column == req,
        and_(
            item_type_column.in_(LEGACY_ITEM_TYPES),
            func.lower(func.coalesce(type_column, "")) == req,
        ),
    )

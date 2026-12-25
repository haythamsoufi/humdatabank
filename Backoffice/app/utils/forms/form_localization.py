# ========== Form Localization Utilities ==========
"""
Unified localization utilities for form elements.
Uses Flask-Babel for proper internationalization.
"""

import logging
from contextlib import suppress

from flask import has_request_context, session

logger = logging.getLogger(__name__)
from flask_babel import gettext as _
from flask_babel import get_locale as babel_get_locale
from typing import Dict, Any, Optional


# Central configuration
from config import Config

# NOTE:
# We do not use legacy per-language DB columns (name_french, etc.) anymore.
# All translations are JSON dicts keyed by ISO language code in *_translations fields.


def get_locale():
    """
    Active language for JSON translation dictionaries.

    Uses Flask-Babel so ``force_locale()`` wins over the request selector.
    The request selector alone follows the browsing user and would keep a
    submitter's language while an email is rendered for someone else.
    """
    babel_locale = None
    with suppress(Exception):
        babel_locale = babel_get_locale()
    if babel_locale:
        return str(babel_locale)

    with suppress(Exception):
        if has_request_context():
            from app.i18n import get_locale as request_get_locale
            return request_get_locale()
    return None


def get_translation_key(locale: Optional[str] = None) -> str:
    """
    Canonical session/request language code. Use this instead of ad-hoc
    session.get('language') or get_locale() when resolving the current language.

    Returns the ISO language code for the current or specified locale (e.g., 'en', 'fr', 'ar').

    IMPORTANT:
    - We standardize JSON translation dictionaries across the app to use ISO codes only.
    - This function intentionally does NOT return language-name keys; it uses ISO codes only.
    - Callers that pass an explicit locale, or wrap work in ``force_locale()``, get that
      language even when the current request belongs to a user with another preference.
    """
    resolved_locale = None
    if not locale:
        detected = get_locale()
        if detected:
            resolved_locale = str(detected)
        else:
            with suppress(Exception):
                resolved_locale = session.get('language')
    current_locale = locale or resolved_locale or 'en'
    # Normalize 'en_US' -> 'en'
    if isinstance(current_locale, str) and '_' in current_locale:
        current_locale = current_locale.split('_', 1)[0]
    return (str(current_locale).strip().lower() or 'en')


def get_localized_indicator_type(indicator_type: str) -> str:
    """
    Get the localized indicator type name using Flask-Babel translations.
    Falls back to the original type if no translation is available.

    Args:
        indicator_type: The indicator type string (e.g., 'number', 'percentage')

    Returns:
        str: Localized indicator type name or original type
    """
    if not indicator_type:
        return ''

    with suppress(Exception):
        from flask import has_app_context

        if has_app_context():
            from app.extensions import db
            from app.models import IndicatorBankType

            row = IndicatorBankType.query.filter(
                db.func.lower(IndicatorBankType.code) == str(indicator_type).strip().lower()
            ).first()
            if row and row.is_active:
                loc = get_translation_key()
                lab = row.get_name_translation(loc)
                if lab:
                    return lab

    # Map indicator types to translation keys
    type_translation_map = {
        'number': _('Number'),
        'Number': _('Number'),
        'percentage': _('Percentage'),
        'Percentage': _('Percentage'),
        'text': _('Text'),
        'Text': _('Text'),
        'yesno': _('Yes/No'),
        'YesNo': _('Yes/No'),
        'date': _('Date'),
        'Date': _('Date'),
        'boolean': _('Boolean'),
        'integer': _('Integer')
    }

    # Try exact match first, then lowercase match for backward compatibility
    if indicator_type in type_translation_map:
        return type_translation_map[indicator_type]

    type_key = indicator_type.lower()
    if type_key in type_translation_map:
        return type_translation_map[type_key]
    s = str(indicator_type).strip()
    if not s:
        return ""
    if s.islower() or s.isupper():
        return " ".join(w.capitalize() for w in s.replace("_", " ").split())
    return indicator_type


def get_localized_indicator_unit(indicator_unit: str) -> str:
    """
    Get the localized indicator unit name using Flask-Babel translations.
    Falls back to the original unit if no translation is available.

    Args:
        indicator_unit: The indicator unit string (e.g., 'people', 'volunteers')

    Returns:
        str: Localized indicator unit name or original unit
    """
    if not indicator_unit:
        return ''

    # Authoritative code → friendly-label overrides. Defined early so the DB-lookup path
    # can also apply them when the catalog stores a raw code (e.g. name = "ns").
    unit_translation_map = {
        'people': _('People'),
        'volunteers': _('Volunteers'),
        'staff': _('Staff'),
        'units': _('Units'),
        'percent': _('Percent'),
        'usd': _('USD'),
        'eur': _('EUR'),
        'items': _('Items'),
        'sessions': _('Sessions'),
        'trainings': _('Trainings'),
        'beneficiaries': _('Beneficiaries'),
        'households': _('Households'),
        'communities': _('Communities'),
        'organizations': _('Organizations'),
        'facilities': _('Facilities'),
        'centers': _('Centers'),
        'clinics': _('Clinics'),
        'hospitals': _('Hospitals'),
        'schools': _('Schools'),
        'students': _('Students'),
        'teachers': _('Teachers'),
        'professionals': _('Professionals'),
        'specialists': _('Specialists'),
        'experts': _('Experts'),
        'instructors': _('Instructors'),
        'participants': _('Participants'),
        'recipients': _('Recipients'),
        'victims': _('Victims'),
        'survivors': _('Survivors'),
        'refugees': _('Refugees'),
        'migrants': _('Migrants'),
        'displaced': _('Displaced'),
        'ns': _('National Society'),
    }

    with suppress(Exception):
        from flask import has_app_context

        if has_app_context():
            from app.extensions import db
            from app.models import IndicatorBankUnit

            key = " ".join(str(indicator_unit).strip().lower().split())
            row = IndicatorBankUnit.query.filter(
                db.func.lower(IndicatorBankUnit.code) == key
            ).first()
            if not row:
                row = IndicatorBankUnit.query.filter(
                    db.func.lower(IndicatorBankUnit.name) == key
                ).first()
            if row and row.is_active:
                loc = get_translation_key()
                lab = row.get_name_translation(loc)
                if lab:
                    # If the catalog stored a raw code (e.g. "ns") rather than a human
                    # label, resolve it through the translation map before returning.
                    return unit_translation_map.get(lab.lower(), lab)

    unit_key = indicator_unit.lower()
    unmapped = unit_translation_map.get(unit_key, None)
    if unmapped is not None:
        return unmapped
    s = str(indicator_unit).strip()
    if not s:
        return ""
    if s.islower() or s.isupper():
        return " ".join(w.capitalize() for w in s.replace("-", " ").split())
    return indicator_unit


def get_indicator_bank_type_display(indicator_bank) -> str:
    """Type label for admin grids: catalog name (locale-aware) when FK is set, else localized code string."""
    if indicator_bank is None:
        return ""
    mt = getattr(indicator_bank, "measurement_type", None)
    if mt is not None:
        loc = get_translation_key()
        return (mt.get_name_translation(loc) or mt.name or "").strip()
    return get_localized_indicator_type(getattr(indicator_bank, "type", None) or "")


def get_indicator_bank_unit_display(indicator_bank) -> str:
    """Unit label for admin grids: catalog name (locale-aware) when FK is set, else localized code string."""
    if indicator_bank is None:
        return ""
    mu = getattr(indicator_bank, "measurement_unit", None)
    if mu is not None:
        loc = get_translation_key()
        raw = (mu.get_name_translation(loc) or mu.name or "").strip()
        # Run the raw catalog value through the unit localizer so that units whose
        # catalog name is still a raw code (e.g. "ns") are rendered with their
        # human-readable label ("National Society") instead.
        return get_localized_indicator_unit(raw) if raw else ""
    return get_localized_indicator_unit(getattr(indicator_bank, "unit", None) or "")


def _get_localized_from_json(translations: Any, default_value: str) -> str:
    """Return translation for current language from a JSON dict, else English, else default."""
    locale_code = get_translation_key()
    if isinstance(translations, dict) and translations:
        val = translations.get(locale_code)
        if val and str(val).strip():
            return str(val).strip()
        val = translations.get("en")
        if val and str(val).strip():
            return str(val).strip()
    return default_value


def get_localized_indicator_name(indicator_bank) -> str:
    """
    Get the localized indicator name based on the current session language.
    Now uses JSONB translations for better performance.
    Falls back to the default name if localized version is not available.

    Args:
        indicator_bank: IndicatorBank instance

    Returns:
        str: Localized indicator name or default name
    """
    if not indicator_bank:
        return _('Unknown Indicator')

    # JSONB translations (no legacy per-language columns)
    translations = getattr(indicator_bank, "name_translations", None)
    localized = _get_localized_from_json(translations, "")
    if localized:
        return localized
    return getattr(indicator_bank, "name", None) or _("Unknown Indicator")


def get_localized_indicator_definition(indicator_bank) -> str:
    """
    Get the localized indicator definition based on the current session language.
    Now uses JSONB translations for better performance.
    Falls back to the default definition if localized version is not available.

    Args:
        indicator_bank: IndicatorBank instance

    Returns:
        str: Localized indicator definition or default definition
    """
    if not indicator_bank:
        return ''

    translations = getattr(indicator_bank, "definition_translations", None)
    localized = _get_localized_from_json(translations, "")
    if localized:
        return localized
    return getattr(indicator_bank, "definition", "") or ""


def get_localized_validation_message(item, locale: Optional[str] = None) -> str:
    """Localized custom validation message, falling back to English then the default text."""
    return get_localized_name_from_translations(
        item,
        name_attr='validation_message',
        translations_attr='validation_message_translations',
        locale=locale,
    )


def get_localized_name_from_translations(
    entity, name_attr: str = 'name', translations_attr: str = 'name_translations',
    locale: Optional[str] = None,
) -> str:
    """
    Get localized name for an entity from session language.
    Use for any entity with {name_attr} and {translations_attr} (e.g. name_translations).
    Falls back to the entity's default name if no translation is available.
    """
    if not entity:
        return ''
    lang = get_translation_key(locale)
    translations = getattr(entity, translations_attr, None)
    if isinstance(translations, dict):
        val = translations.get(lang)
        if isinstance(val, str) and val.strip():
            return val.strip()
        val = translations.get('en')
        if isinstance(val, str) and val.strip():
            return val.strip()
    return getattr(entity, name_attr, '') or ''


def get_localized_sector_name(sector) -> str:
    """
    Get the localized sector name based on the current session language.
    Falls back to the default name if localized version is not available.
    """
    if not sector:
        return _('Other')

    locale_code = get_translation_key()
    translations = getattr(sector, 'name_translations', None)
    if isinstance(translations, dict) and translations:
        val = translations.get(locale_code)
        if val and str(val).strip():
            return str(val).strip()
        val = translations.get('en')
        if val and str(val).strip():
            return str(val).strip()

    return getattr(sector, "name", None) or _("Other")


def get_localized_subsector_name(subsector) -> str:
    """
    Get the localized subsector name based on the current session language.
    Falls back to the default name if localized version is not available.
    """
    if not subsector:
        return _('Other')

    locale_code = get_translation_key()
    translations = getattr(subsector, 'name_translations', None)
    if isinstance(translations, dict) and translations:
        val = translations.get(locale_code)
        if val and str(val).strip():
            return str(val).strip()
        val = translations.get('en')
        if val and str(val).strip():
            return str(val).strip()

    return getattr(subsector, "name", None) or _("Other")


def get_localized_page_name(page) -> str:
    """
    Get the localized page name based on the current session language.
    Falls back to the default name if localized version is not available.
    """
    if not page:
        return _("Data Entry")

    locale_code = get_translation_key()
    translations = page.name_translations
    if isinstance(translations, str):
        try:
            import json
            translations = json.loads(translations)
        except Exception as e:
            logger.debug("Could not parse page name_translations JSON: %s", e)
            translations = None

    if isinstance(translations, dict) and translations:
        val = translations.get(locale_code)
        if val and str(val).strip():
            return str(val).strip()
        val = translations.get('en')
        if val and str(val).strip():
            return str(val).strip()

    return page.name or _("Data Entry")


def get_localized_section_name(section) -> str:
    """
    Get the localized section name with translation support.
    """
    if not section:
        return _("Unknown Section")

    locale_code = get_translation_key()
    translations = section.name_translations
    if isinstance(translations, str):
        try:
            import json
            translations = json.loads(translations)
        except Exception as e:
            logger.debug("Could not parse section name_translations JSON: %s", e)
            translations = None

    if isinstance(translations, dict) and translations:
        val = translations.get(locale_code)
        if val and str(val).strip():
            return str(val).strip()
        val = translations.get('en')
        if val and str(val).strip():
            return str(val).strip()

    return section.name or _("Unknown Section")


def get_localized_template_name(template, locale: Optional[str] = None, version=None) -> str:
    """
    Get the localized template name based on the current session language.
    Falls back to the default name if localized version is not available.

    Args:
        template: FormTemplate object
        locale: Optional locale code (e.g., 'ar', 'fr', 'es'). If not provided, uses session language.
        version: Optional FormTemplateVersion object. If provided, uses version-specific name/translations.
                  If not provided, uses the template's published version.

    Note:
        Template name_translations are stored with ISO locale codes (e.g., 'ar', 'fr', 'es'),
        ISO codes only (not language-name keys).
        Names are now stored only in versions, not in templates.
    """
    if not template:
        return _("Unknown Template")

    # Use provided version, or fall back to published version, or first version
    if not version:
        version = template.published_version if template.published_version else template.versions.order_by('created_at').first()

    if not version:
        return _("Unknown Template")

    # Use version name and translations
    name_to_use = version.name if version.name else "Unnamed Template"
    translations_to_use = version.name_translations

    if translations_to_use:
        # Get locale from parameter or canonical session/request language
        current_locale = locale or get_translation_key()

        # Version name_translations use ISO codes directly (e.g., 'ar', 'fr', 'es')
        # Check if we have a translation for this locale
        # Handle both dict and JSON string formats
        translations_dict = translations_to_use
        if isinstance(translations_dict, str):
            import json
            try:
                translations_dict = json.loads(translations_dict)
            except (json.JSONDecodeError, TypeError):
                translations_dict = {}

        if isinstance(translations_dict, dict):
            # Try exact locale match first
            translated_name = translations_dict.get(current_locale)
            if translated_name and translated_name.strip():
                return translated_name

            # Fallback: try lowercase version of locale
            translated_name = translations_dict.get(current_locale.lower())
            if translated_name and translated_name.strip():
                return translated_name

    return name_to_use


def build_template_select_choices(templates):
    """
    Build (id, label) pairs for template SelectField choices.

    When multiple templates share the same localized name, append ``(id:N)``
    to disambiguate — matching the templates admin list behaviour.
    """
    if not templates:
        return []

    sorted_templates = sorted(
        templates,
        key=lambda t: get_localized_template_name(t) or "",
    )

    name_counts = {}
    for template in sorted_templates:
        name = get_localized_template_name(template)
        name_counts[name] = name_counts.get(name, 0) + 1
    duplicate_names = {name for name, count in name_counts.items() if count > 1}

    choices = []
    for template in sorted_templates:
        name = get_localized_template_name(template)
        label = f"{name} (id:{template.id})" if name in duplicate_names else name
        choices.append((template.id, label))
    return choices


def get_localized_country_name(country):
    """
    Get the localized country name based on the current session language.
    Falls back to the default name if localized version is not available.

    Supports real Country models and lightweight preview mocks that may only
    expose ``name`` / ``name_translations`` without ``get_name_translation``.
    """
    if not country:
        return _('Unknown Country')
    locale_code = get_translation_key()
    getter = getattr(country, "get_name_translation", None)
    if callable(getter):
        try:
            translated = getter(locale_code)
            if translated and str(translated).strip():
                return str(translated).strip()
        except Exception as e:
            logger.debug("get_localized_country_name failed: %s", e)
    localized = get_localized_name_from_translations(country)
    if localized:
        return localized
    return getattr(country, "name", None) or _("Unknown Country")


def get_localized_national_society_name(country):
    """
    Get the localized National Society name based on the current session language.
    Falls back to the default name if localized version is not available.
    """
    if not country:
        return _('Unknown')
    try:
        # Prefer active NS ordered by display_order, then id
        nss = list(getattr(country, 'national_societies', []) or [])
        if not nss:
            # Fallback to country name if no NS exists
            return getattr(country, 'name', _('Unknown'))
        active = [ns for ns in nss if getattr(ns, 'is_active', True)]
        candidates = active if active else nss
        candidates.sort(key=lambda ns: ((getattr(ns, 'display_order', 0) or 0), getattr(ns, 'id', 0) or 0))
        ns = candidates[0]

        # Get current locale code (e.g., 'fr', 'es', 'ar')
        current_locale = get_translation_key()

        # NS name_translations use locale codes directly (e.g., 'fr', 'es', 'ar')
        if getattr(ns, 'name_translations', None):
            # Try exact locale match first
            translated = ns.get_name_translation(current_locale)
            if translated and translated.strip() and translated != ns.name:
                return translated
            # Fallback: try lowercase version
            translated = ns.get_name_translation(current_locale.lower())
            if translated and translated.strip() and translated != ns.name:
                return translated

        return ns.name
    except Exception as e:
        logger.debug("get_localized_national_society_name failed: %s", e)
        return getattr(country, 'name', _('Unknown'))


ATTACHED_PREPOSITION_LANGS = frozenset({'ar', 'fa', 'he', 'ur'})
_LAM_TATWEEL_SUFFIXES = ('ل\u0640', 'لـ')


def _split_trailing_lam(prefix: str) -> tuple:
    """Return (base, has_trailing_lam) for prefixes ending in ل or لـ."""
    for suffix in _LAM_TATWEEL_SUFFIXES:
        if prefix.endswith(suffix):
            return prefix[:-len(suffix)], True
    if prefix.endswith('ل'):
        return prefix[:-1], True
    return prefix, False


def join_localized_entity_phrase(prefix: str, entity_name: str, locale: Optional[str] = None) -> str:
    """
    Join a translated prefix to an entity name with locale-aware spacing.

    LTR languages keep a word space ("Past Assignments for Netherlands").
    RTL attach languages omit the space and apply lam assimilation before
    definite nouns: ل + ال → لل ("… للهلال" not "… لالهلال").
    """
    prefix = (prefix or '').rstrip()
    entity_name = (entity_name or '').strip()
    if not entity_name:
        return prefix
    if not prefix:
        return entity_name

    lang = get_translation_key(locale)
    if lang not in ATTACHED_PREPOSITION_LANGS:
        return f"{prefix} {entity_name}"

    base, has_lam = _split_trailing_lam(prefix)
    if not has_lam:
        return prefix + entity_name

    if entity_name.startswith('ال') and len(entity_name) > 2:
        return base + 'لل' + entity_name[2:]
    return prefix + entity_name


def normalize_arabic_lam_definite_assimilation(text: str) -> str:
    """Fix lam + definite article after string interpolation: لال → لل."""
    if not text:
        return text
    import re
    return re.sub(r'لال([\u0600-\u06FF])', r'لل\1', text)

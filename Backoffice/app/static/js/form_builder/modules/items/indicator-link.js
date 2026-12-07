// Shared "Standard indicator" link for every item that holds data.
//
// There is no "indicator" item kind: Number, Yes/No, Percentage, ... fields, matrix,
// document and plugin items can all be tagged with an indicator bank row. Notes and
// images are display-only and cannot be linked. The section posts `indicator_bank_id`;
// an empty value unlinks.
//
// A linked data field also gets the indicator reporting options (default value,
// disaggregation, age groups) plus the indirect-reach and disability properties.

import { DataManager } from '../data-manager.js';

// Bank measurement code -> field data type (mirrors BANK_TYPE_TO_ITEM_TYPE in item_types.py).
const BANK_TYPE_TO_DATA_TYPE = {
    number: 'number',
    integer: 'number',
    percentage: 'percentage',
    text: 'text',
    yesno: 'yesno',
    boolean: 'yesno',
    date: 'date',
};

const NOT_LINKABLE_ITEM_TYPES = new Set(['image']);

// Data types the indicator entry widget can render (mirrors INDICATOR_WIDGET_DATA_TYPES).
const WIDGET_DATA_TYPES = new Set([
    'number', 'percentage', 'yesno', 'date', 'datetime', 'text', 'textarea', 'currency',
]);
const DISAGG_UNITS = ['people', 'volunteers', 'staff'];

const state = {
    itemType: null,
    dataType: null,
    selectedId: '',
    reportingBankId: '', // bank the disaggregation checkboxes were last built for
    useName: false,
    useDefinition: false,
    applyingBind: false,
    isExisting: false, // editing a saved item (has answers that a widget switch can affect)
    initialLinked: false, // whether the saved item was linked when the modal opened
};

const searchIndex = new Map();

function bankId(bank) {
    return bank ? String(bank.value ?? bank.id ?? '') : '';
}

function banks() {
    return (DataManager.getData('indicatorBankChoices') || []).filter((b) => bankId(b));
}

function searchText(bank) {
    const id = bankId(bank);
    if (!searchIndex.has(id)) {
        searchIndex.set(
            id,
            [bank.name, bank.code, bank.unit, bank.type, bank.area, bank.definition]
                .filter(Boolean)
                .join(' ')
                .toLowerCase(),
        );
    }
    return searchIndex.get(id);
}

function bankDataType(bank) {
    return BANK_TYPE_TO_DATA_TYPE[String(bank?.type || '').toLowerCase()] || null;
}

function isLinkable() {
    if (!state.itemType || NOT_LINKABLE_ITEM_TYPES.has(state.itemType)) return false;
    if (state.itemType === 'question' && (!state.dataType || state.dataType === 'blank')) return false;
    return true;
}

function isDataField() {
    return state.itemType === 'question';
}

function parts(modalElement) {
    const overlay = modalElement.querySelector('#item-indicator-link-modal');
    const root = modalElement.querySelector('#item-indicator-link');
    if (!root) return null;
    const q = (sel) => root.querySelector(sel);
    const openBtn = modalElement.querySelector('#item-link-open-btn');
    return {
        overlay,
        panel: modalElement.querySelector('#item-indicator-link-panel'),
        root,
        openBtn,
        openLabel: openBtn ? openBtn.querySelector('.item-link-open-label') : null,
        select: q('#item-link-bank-select'),
        matchType: q('#item-link-match-type'),
        matchTypeRow: q('#item-link-match-type-row'),
        unitFilter: q('#item-link-unit-filter'),
        showArchived: q('#item-link-show-archived'),
        count: q('#item-link-count'),
        emptyHint: q('#item-link-empty-hint'),
        warning: q('#item-link-warning'),
        warningText: q('[data-link-warning-text]'),
        switchNotice: q('#item-link-switch-notice'),
        switchNoticeText: q('[data-link-switch-text]'),
        preview: q('#item-link-preview'),
        previewName: q('#item-link-preview-name'),
        previewChips: q('#item-link-preview-chips'),
        previewArea: q('#item-link-preview-area'),
        previewDefinition: q('#item-link-preview-definition'),
        status: q('#item-link-status'),
        statusText: q('[data-link-status-text]'),
        unlink: q('#item-link-unlink-btn'),
        reporting: q('#item-link-reporting'),
        disaggWrapper: q('#add_item_indicator_disaggregation_options_wrapper'),
        disaggContainer: q('#add_item_indicator_allowed_disaggregation_options_container'),
        ageWrapper: q('#add_item_indicator_age_groups_config_wrapper'),
        ageInput: q('#add_item_modal_indicator_age_groups_input'),
        useNameInput: q('#item-link-use-name'),
        useDefInput: q('#item-link-use-definition'),
    };
}

function chip(text, classes) {
    const el = document.createElement('span');
    el.className = `inline-flex items-center px-1.5 py-0.5 rounded text-xs font-medium ${classes}`;
    el.textContent = text;
    return el;
}

function fireInput(el) {
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
}

/** The label/description controls of the active item panel, or null when none is shown. */
function activeTargets(modalElement) {
    const candidates = [
        { label: '#item-question-label', description: '#item-question-definition', panel: '#item-question-fields' },
        { label: '#item-document-label', description: '#item-document-description', panel: '#item-document-fields' },
        { label: '#item-matrix-label', description: '#item-matrix-description', panel: '#item-matrix-fields' },
        {
            label: '#item-plugin-fields-container [data-field-type="label"]',
            description: '#item-plugin-fields-container [data-field-type="description"]',
            panel: '#item-plugin-fields-container',
        },
    ];
    for (const c of candidates) {
        const panel = modalElement.querySelector(c.panel);
        if (!panel || panel.classList.contains('hidden')) continue;
        return {
            label: modalElement.querySelector(c.label),
            description: modalElement.querySelector(c.description),
            panel,
        };
    }
    return null;
}

function selectedBank() {
    return state.selectedId ? DataManager.getIndicatorById(state.selectedId) : null;
}

/**
 * Linking or unlinking a saved Number / Yes-No / ... field switches its entry widget
 * (indicator vs single value). Say what happens to the answers already saved.
 */
function renderSwitchNotice(p) {
    if (!p.switchNotice) return;
    const linked = !!selectedBank();
    const flips = state.isExisting
        && isDataField()
        && WIDGET_DATA_TYPES.has(state.dataType)
        && linked !== state.initialLinked;
    p.switchNotice.classList.toggle('hidden', !flips);
    if (!flips || !p.switchNoticeText) return;
    p.switchNoticeText.textContent = linked
        ? 'Linking changes this field to the indicator widget. Answers already saved are kept and shown as totals; '
          + 'disaggregation applies to new entries.'
        : 'Unlinking changes this field to a single value. Answers already saved are kept, but a sex/age breakdown '
          + 'is hidden and replaced by the total the next time that form is saved.';
}

function mismatchMessage(bank) {
    if (!bank || !isDataField() || !state.dataType) return '';
    const bankType = bankDataType(bank);
    if (bankType === state.dataType) return '';
    const bankLabel = bank.type || 'unknown';
    return `This indicator is measured as "${bankLabel}", but this item stores "${state.dataType}". `
        + 'It is saved without the link unless the types match.';
}

function initSelect2(p, modalElement) {
    const $ = window.jQuery;
    if (!$ || !$.fn || !$.fn.select2 || $(p.select).hasClass('select2-hidden-accessible')) return;
    $(p.select).select2({
        dropdownParent: $(p.panel || p.overlay || modalElement),
        width: '100%',
        theme: 'default',
        placeholder: 'Search standard indicators…',
        allowClear: false,
        matcher(params, data) {
            const term = (params.term || '').trim().toLowerCase();
            if (!term) return data;
            if (!data.id) return null;
            const bank = DataManager.getIndicatorById(data.id);
            if (!bank) return null;
            const haystack = searchText(bank);
            return term.split(/\s+/).every((word) => haystack.includes(word)) ? data : null;
        },
        templateResult(option) {
            if (!option.id) return option.text;
            const bank = DataManager.getIndicatorById(option.id);
            if (!bank) return option.text;
            const wrap = document.createElement('div');
            const title = document.createElement('div');
            title.className = 'text-sm font-medium text-gray-900';
            title.textContent = bank.name || option.text;
            wrap.appendChild(title);
            const meta = [bank.type, bank.unit, bank.code].filter(Boolean).join(' · ');
            if (meta || bank.archived) {
                const metaEl = document.createElement('div');
                metaEl.className = 'text-xs text-gray-500';
                metaEl.textContent = bank.archived ? `${meta}${meta ? ' · ' : ''}archived` : meta;
                wrap.appendChild(metaEl);
            }
            if (bank.definition) {
                const def = document.createElement('div');
                def.className = 'text-xs text-gray-400 truncate';
                def.textContent = bank.definition;
                wrap.appendChild(def);
            }
            return $(wrap);
        },
        templateSelection(option) {
            return option.text;
        },
    });
}

function buildOptions(p) {
    const showArchived = !!p.showArchived?.checked;
    const matchType = isDataField() && !!p.matchType?.checked;
    const unitWanted = p.unitFilter?.value || '';

    // Pool before the unit filter feeds the unit dropdown.
    const pool = banks().filter((b) => {
        if (b.archived && !showArchived && bankId(b) !== state.selectedId) return false;
        if (matchType && state.dataType && bankDataType(b) !== state.dataType && bankId(b) !== state.selectedId) {
            return false;
        }
        return true;
    });

    const units = [...new Set(pool.map((b) => b.unit).filter(Boolean))].sort((a, b) => a.localeCompare(b));
    const unitOptions = [new Option('All units', '')];
    units.forEach((u) => unitOptions.push(new Option(u, u)));
    p.unitFilter.replaceChildren(...unitOptions);
    p.unitFilter.value = units.includes(unitWanted) ? unitWanted : '';

    const wantedUnit = p.unitFilter.value;
    const candidates = pool.filter((b) => !wantedUnit || b.unit === wantedUnit || bankId(b) === state.selectedId);

    const options = [new Option('Not linked', '')];
    candidates.forEach((b) => options.push(new Option(b.name || b.label || `Indicator ${bankId(b)}`, bankId(b))));
    p.select.replaceChildren(...options);
    p.select.value = candidates.some((b) => bankId(b) === state.selectedId) ? state.selectedId : '';
    if (p.select.value !== state.selectedId) state.selectedId = p.select.value;

    return candidates.length;
}

function renderPreview(p) {
    const bank = selectedBank();
    const linked = !!bank;

    p.preview.classList.toggle('hidden', !linked);
    p.emptyHint.classList.toggle('hidden', linked);
    p.status.className = `inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium ${
        linked ? 'bg-teal-100 text-teal-800' : 'bg-gray-100 text-gray-600'}`;
    p.statusText.textContent = linked ? window.t('Linked') : window.t('Not linked');
    const statusIcon = p.status.querySelector('i');
    if (statusIcon) statusIcon.className = linked ? 'fas fa-link' : 'fas fa-unlink';

    const warning = mismatchMessage(bank);
    p.warning.classList.toggle('hidden', !warning);
    p.warningText.textContent = warning;

    if (!linked) return;

    p.previewName.textContent = bank.name || bank.label || '';
    const chips = [];
    if (bank.type) chips.push(chip(bank.type, 'bg-gray-100 text-gray-700'));
    if (bank.unit) chips.push(chip(bank.unit, 'bg-blue-50 text-blue-700'));
    if (bank.code) chips.push(chip(bank.code, 'bg-purple-50 text-purple-700'));
    if (bank.emergency) chips.push(chip('Emergency', 'bg-red-50 text-red-700'));
    if (bank.archived) chips.push(chip('Archived', 'bg-amber-100 text-amber-800'));
    p.previewChips.replaceChildren(...chips);

    p.previewArea.textContent = bank.area || '';
    p.previewArea.classList.toggle('hidden', !bank.area);
    p.previewDefinition.textContent = bank.definition || '';
    p.previewDefinition.classList.toggle('hidden', !bank.definition);
}

function lower(v) {
    return String(v ?? '').trim().toLowerCase();
}

/** True when a translations map holds at least one non-empty value. */
function hasTranslations(map) {
    let parsed = map;
    if (typeof parsed === 'string') {
        try { parsed = JSON.parse(parsed); } catch (_e) { return false; }
    }
    if (!parsed || typeof parsed !== 'object') return false;
    return Object.values(parsed).some((v) => typeof v === 'string' && v.trim() !== '');
}

function bankIsNumber(bank) {
    return lower(bank?.type) === 'number';
}

function supportsDisaggregation(bank) {
    return bankIsNumber(bank) && DISAGG_UNITS.includes(lower(bank.unit));
}

function supportsAgeGroups(bank) {
    return bankIsNumber(bank) && lower(bank.unit) === 'people';
}

/** Reporting options apply to a linked data field the indicator widget can render. */
function reportingActive() {
    return isDataField() && !!selectedBank() && WIDGET_DATA_TYPES.has(state.dataType);
}

function syncGeneratedDisaggInputs(modalElement, container, enabled) {
    const form = modalElement.querySelector('#item-modal-form') || document.getElementById('item-modal-form');
    if (!form) return;
    form.querySelectorAll('input[type="hidden"][data-fb-generated="disagg"]').forEach((n) => n.remove());
    if (!enabled || !container) return;
    // Canonical hidden copy: checkboxes can be re-rendered or disabled and drop out of FormData.
    container.querySelectorAll('input[type="checkbox"]:checked').forEach((cb) => {
        if (!cb.value) return;
        const input = document.createElement('input');
        input.type = 'hidden';
        input.name = 'allowed_disaggregation_options';
        input.value = cb.value;
        input.dataset.fbGenerated = 'disagg';
        form.appendChild(input);
    });
}

function renderDisaggregation(p, modalElement, bank, preserve) {
    const show = supportsDisaggregation(bank);
    p.disaggWrapper.classList.toggle('hidden', !show);
    if (!show) {
        p.disaggContainer.replaceChildren();
        syncGeneratedDisaggInputs(modalElement, p.disaggContainer, false);
        return;
    }
    const choices = DataManager.getData('disaggregationChoices') || [];
    const keep = preserve
        ? Array.from(p.disaggContainer.querySelectorAll('input[type="checkbox"]:checked')).map((cb) => cb.value)
        : null;
    const boxes = choices.map(([value, label]) => {
        const row = document.createElement('div');
        row.className = 'flex items-center';
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.id = `disagg-${value}`;
        cb.value = value;
        cb.className = 'form-checkbox h-4 w-4 text-purple-600 border-gray-300 rounded focus:ring-purple-500';
        cb.checked = keep ? keep.includes(value) : true;
        const lbl = document.createElement('label');
        lbl.htmlFor = cb.id;
        lbl.className = 'ml-2 text-sm text-gray-700';
        lbl.textContent = label;
        row.append(cb, lbl);
        return row;
    });
    p.disaggContainer.replaceChildren(...boxes);
    if (!p.disaggContainer.dataset.fbDisaggWired) {
        p.disaggContainer.dataset.fbDisaggWired = '1';
        p.disaggContainer.addEventListener('change', () => syncGeneratedDisaggInputs(modalElement, p.disaggContainer, true));
    }
    syncGeneratedDisaggInputs(modalElement, p.disaggContainer, true);
}

/** Indirect-reach and disability live in the Properties section, shared by every item kind. */
function renderPropertyRows(modalElement, active, bank) {
    const reach = modalElement.querySelector('#indirect-reach-row');
    const reachCb = modalElement.querySelector('#item-indirect-reach');
    const disability = modalElement.querySelector('#disability-questions-row');
    const disabilityCb = modalElement.querySelector('#item-allow-disability-questions');

    const showReach = active && bankIsNumber(bank) && ['volunteers', 'staff', 'people'].includes(lower(bank.unit));
    if (reach) reach.style.display = showReach ? '' : 'none';
    if (reachCb) {
        // Hidden checkboxes still submit; clear them so a stale value cannot hide behind the UI.
        if (!showReach) reachCb.checked = false;
        reachCb.disabled = !showReach;
    }
    if (disability) disability.style.display = active ? '' : 'none';
    if (disabilityCb) {
        if (!active) disabilityCb.checked = false;
        disabilityCb.disabled = !active;
    }
}

function renderReporting(p, modalElement, { preserve }) {
    const active = reportingActive();
    const bank = active ? selectedBank() : null;
    p.reporting.classList.toggle('hidden', !active);
    renderPropertyRows(modalElement, active, bank);
    if (!active) {
        state.reportingBankId = '';
        renderDisaggregation(p, modalElement, null, false);
        p.ageWrapper.classList.add('hidden');
        return;
    }
    const bankChanged = state.reportingBankId !== state.selectedId;
    renderDisaggregation(p, modalElement, bank, preserve && !bankChanged);
    state.reportingBankId = state.selectedId;
    p.ageWrapper.classList.toggle('hidden', !supportsAgeGroups(bank));
}

function applySavedReporting(p, modalElement, itemData) {
    if (!reportingActive()) return;
    const saved = Array.isArray(itemData?.allowed_disaggregation_options)
        ? itemData.allowed_disaggregation_options
        : null;
    if (saved && saved.length && !p.disaggWrapper.classList.contains('hidden')) {
        p.disaggContainer.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
            cb.checked = saved.includes(cb.value);
        });
        syncGeneratedDisaggInputs(modalElement, p.disaggContainer, true);
    }
    if (p.ageInput) p.ageInput.value = itemData?.age_groups_config || '';
}

function clearReporting(p, modalElement) {
    if (p.ageInput) p.ageInput.value = '';
    p.disaggContainer.replaceChildren();
    syncGeneratedDisaggInputs(modalElement, p.disaggContainer, false);
    state.reportingBankId = '';
}

function setBindButton(btn, bound) {
    if (!btn) return;
    btn.setAttribute('aria-pressed', bound ? 'true' : 'false');
    const label = btn.querySelector('.item-link-bind-label');
    const offLabel = btn.dataset.offLabel;
    const onLabel = btn.dataset.onLabel;
    if (label && (bound ? onLabel : offLabel)) {
        label.textContent = bound ? onLabel : offLabel;
    }
    const title = bound ? (btn.dataset.onTitle || '') : (btn.dataset.offTitle || '');
    if (title) btn.setAttribute('title', title);
    const icon = btn.querySelector('i');
    if (icon) icon.className = `fas ${bound ? 'fa-check' : 'fa-link'} shrink-0`;
}

function setBoundField(el, bound) {
    if (!el) return;
    el.readOnly = !!bound;
    el.classList.toggle('item-link-bound-field', bound);
    if (bound) el.setAttribute('aria-readonly', 'true');
    else el.removeAttribute('aria-readonly');
}

function syncBindInputs(p) {
    if (!p) return;
    if (p.useNameInput) p.useNameInput.value = state.useName ? 'true' : 'false';
    if (p.useDefInput) p.useDefInput.value = state.useDefinition ? 'true' : 'false';
}

function showDescription(targets) {
    const toggle = targets?.panel?.querySelector('.item-show-description-toggle');
    if (toggle && !toggle.checked) {
        toggle.checked = true;
        toggle.dispatchEvent(new Event('change', { bubbles: true }));
    }
}

function fillBoundFields(modalElement) {
    const bank = selectedBank();
    const targets = activeTargets(modalElement);
    if (!bank || !targets) return;
    state.applyingBind = true;
    try {
        if (state.useName && targets.label) {
            targets.label.value = bank.name || '';
            fireInput(targets.label);
        }
        if (state.useDefinition && targets.description) {
            showDescription(targets);
            targets.description.value = bank.definition || '';
            fireInput(targets.description);
        }
    } finally {
        state.applyingBind = false;
    }
}

function renderApplyButtons(modalElement) {
    const p = parts(modalElement);
    const bank = selectedBank();
    const linked = !!bank;
    if (!linked) {
        state.useName = false;
        state.useDefinition = false;
    }
    const hasDef = !!(bank && bank.definition);
    const targets = activeTargets(modalElement);
    modalElement.querySelectorAll('.item-link-use-name-btn').forEach((btn) => {
        btn.classList.toggle('hidden', !linked || !targets?.label);
        setBindButton(btn, state.useName);
    });
    modalElement.querySelectorAll('.item-link-use-definition-btn').forEach((btn) => {
        btn.classList.toggle('hidden', !linked || (!hasDef && !state.useDefinition) || !targets?.description);
        setBindButton(btn, state.useDefinition);
    });
    setBoundField(targets?.label, linked && state.useName);
    setBoundField(targets?.description, linked && state.useDefinition);
    const descToggle = targets?.panel?.querySelector('.item-show-description-toggle');
    if (descToggle) descToggle.disabled = linked && state.useDefinition;
    const labelTr = targets?.panel?.querySelector(
        '#question-translations-btn, #document-translations-btn, #matrix-translations-btn, #plugin-translations-btn',
    );
    const defTr = targets?.panel?.querySelector('.item-description-translations-btn');
    if (labelTr) labelTr.classList.toggle('hidden', linked && state.useName);
    if (defTr) {
        const descOn = !!targets?.panel?.querySelector('.item-show-description-toggle')?.checked;
        defTr.classList.toggle('hidden', (linked && state.useDefinition) || !descOn);
    }
    syncBindInputs(p);
}

function toggleBind(modalElement, which) {
    const bank = selectedBank();
    const targets = activeTargets(modalElement);
    if (!bank || !targets) return;
    if (which === 'name' && targets.label) {
        state.useName = !state.useName;
        if (state.useName) fillBoundFields(modalElement);
    } else if (which === 'definition' && targets.description) {
        if (!state.useDefinition && !bank.definition) return;
        state.useDefinition = !state.useDefinition;
        if (state.useDefinition) fillBoundFields(modalElement);
    }
    renderApplyButtons(modalElement);
}

function unbindFromTyping(modalElement, which) {
    if (state.applyingBind) return;
    if (which === 'name' && state.useName) {
        state.useName = false;
        renderApplyButtons(modalElement);
    } else if (which === 'definition' && state.useDefinition) {
        state.useDefinition = false;
        renderApplyButtons(modalElement);
    }
}

function overlayIsOpen(p) {
    return !!(p.overlay && !p.overlay.classList.contains('hidden'));
}

function openOverlay(modalElement) {
    const p = parts(modalElement);
    if (!p?.overlay || !isLinkable()) return;
    p.overlay.classList.remove('hidden');
    p.overlay.classList.add('flex');
    if (p.openBtn) p.openBtn.setAttribute('aria-expanded', 'true');
    render(modalElement);
    const select = p.select;
    setTimeout(() => {
        try { select && select.focus(); } catch (_e) {}
    }, 50);
}

function closeOverlay(modalElement) {
    const p = parts(modalElement);
    if (!p?.overlay) return;
    p.overlay.classList.add('hidden');
    p.overlay.classList.remove('flex');
    if (p.openBtn) p.openBtn.setAttribute('aria-expanded', 'false');
    try {
        if (window.jQuery && window.jQuery(p.select).hasClass('select2-hidden-accessible')) {
            window.jQuery(p.select).select2('close');
        }
    } catch (_e) {}
}

function renderOpenButton(p) {
    if (!p.openBtn) return;
    const linkable = isLinkable();
    p.openBtn.classList.toggle('hidden', !linkable);
    if (!linkable) return;
    const bank = selectedBank();
    const linked = !!bank;
    p.openBtn.classList.toggle('border-teal-200', linked);
    p.openBtn.classList.toggle('bg-teal-50', linked);
    p.openBtn.classList.toggle('text-teal-800', linked);
    p.openBtn.classList.toggle('border-gray-300', !linked);
    p.openBtn.classList.toggle('bg-white', !linked);
    p.openBtn.classList.toggle('text-gray-700', !linked);
    if (p.openLabel) p.openLabel.textContent = linked ? (bank.name || window.t('Linked')) : window.t('Link indicator');
    p.openBtn.title = linked ? (bank.name || window.t('Linked')) : window.t('Link a standard indicator');
    const icon = p.openBtn.querySelector('i');
    if (icon) icon.className = `fas ${linked ? 'fa-link' : 'fa-link'} ${linked ? 'text-teal-600' : 'text-gray-400'} shrink-0`;
}

function render(modalElement, { preserve = true } = {}) {
    const p = parts(modalElement);
    if (!p || !p.select) return;

    const linkable = isLinkable();
    renderOpenButton(p);
    if (!linkable) {
        state.selectedId = '';
        state.useName = false;
        state.useDefinition = false;
        if (p.select) p.select.value = '';
        renderSwitchNotice(p);
        closeOverlay(modalElement);
        renderReporting(p, modalElement, { preserve: false });
        renderApplyButtons(modalElement);
        return;
    }

    p.matchTypeRow.classList.toggle('hidden', !isDataField());
    const total = buildOptions(p);
    initSelect2(p, modalElement);
    if (window.jQuery && window.jQuery(p.select).hasClass('select2-hidden-accessible')) {
        window.jQuery(p.select).val(state.selectedId).trigger('change.select2');
    }

    if (total === 0) {
        p.count.textContent = isDataField() && p.matchType.checked
            ? 'No indicators share this measurement type. Untick "Same measurement type only" to browse all.'
            : 'No indicators match these filters.';
    } else {
        p.count.textContent = `${total} indicator${total === 1 ? '' : 's'}`;
    }

    renderPreview(p);
    renderSwitchNotice(p);
    renderApplyButtons(modalElement);
    renderReporting(p, modalElement, { preserve });
}

function onSelectionChanged(modalElement) {
    const p = parts(modalElement);
    if (!p) return;
    state.selectedId = p.select.value || '';
    const bank = selectedBank();
    if (bank && isDataField() && bank.unit) {
        const unitInput = modalElement.querySelector('#item-question-unit');
        if (unitInput && !unitInput.value.trim()) {
            unitInput.value = bank.unit;
            unitInput.dispatchEvent(new Event('input', { bubbles: true }));
        }
    }
    render(modalElement);
    if (state.useName || state.useDefinition) fillBoundFields(modalElement);
    // Percentage-measured indicators change the "allow over 100%" property.
    const host = window.ItemModal;
    if (host && typeof host.invalidateIsPercentageCache === 'function') {
        host.invalidateIsPercentageCache();
        host.ensureAllowOver100Field(host.currentItemType);
    }
}

function ensureInit(modalElement) {
    const p = parts(modalElement);
    if (!p || p.root.dataset.linkReady === '1') return p;
    p.root.dataset.linkReady = '1';

    const rerender = () => render(modalElement);
    [p.matchType, p.unitFilter, p.showArchived].forEach((el) => el && el.addEventListener('change', rerender));

    if (window.jQuery) {
        window.jQuery(p.select).on('change', () => onSelectionChanged(modalElement));
    } else if (p.select) {
        p.select.addEventListener('change', () => onSelectionChanged(modalElement));
    }

    if (p.unlink) {
        p.unlink.addEventListener('click', () => {
            state.selectedId = '';
            state.useName = false;
            state.useDefinition = false;
            clearReporting(p, modalElement);
            render(modalElement);
        });
    }
    if (p.openBtn) {
        p.openBtn.addEventListener('click', () => openOverlay(modalElement));
    }
    modalElement.querySelectorAll('.item-link-modal-close').forEach((btn) => {
        btn.addEventListener('click', () => closeOverlay(modalElement));
    });
    if (p.overlay) {
        p.overlay.addEventListener('click', (e) => {
            if (e.target === p.overlay) closeOverlay(modalElement);
        });
    }
    modalElement.addEventListener('click', (e) => {
        const useName = e.target.closest('.item-link-use-name-btn');
        const useDef = e.target.closest('.item-link-use-definition-btn');
        if (useName) toggleBind(modalElement, 'name');
        if (useDef) toggleBind(modalElement, 'definition');
    });
    modalElement.addEventListener('input', (e) => {
        const targets = activeTargets(modalElement);
        if (!targets) return;
        if (targets.label && e.target === targets.label) unbindFromTyping(modalElement, 'name');
        if (targets.description && e.target === targets.description) unbindFromTyping(modalElement, 'definition');
    });
    return p;
}

export const IndicatorLink = {
    /** Show or hide the link section for the active item kind (and data type for fields). */
    sync(modalElement, itemType, dataType) {
        if (!modalElement || !ensureInit(modalElement)) return;
        state.itemType = itemType || null;
        state.dataType = itemType === 'question' ? String(dataType || '').toLowerCase() : null;
        render(modalElement);
    },

    /** Load the saved link of the item being edited. */
    populate(modalElement, itemData) {
        if (!modalElement || !ensureInit(modalElement)) return;
        state.selectedId = itemData && itemData.indicator_bank_id ? String(itemData.indicator_bank_id) : '';
        state.isExisting = true; // populate() only runs when editing a saved item
        state.initialLinked = !!state.selectedId;
        if (state.itemType === 'question' && itemData?.question_type) {
            state.dataType = String(itemData.question_type).toLowerCase();
        }
        state.reportingBankId = '';
        const cfg = (itemData && itemData.config && typeof itemData.config === 'object') ? itemData.config : {};
        const bank = state.selectedId ? DataManager.getIndicatorById(state.selectedId) : null;
        // Rows saved before the bind flags existed: guess "bound" only when the stored text
        // is the bank text AND the item has no translations of its own. Saving a bound item
        // drops its translations, so guessing wrong here would silently delete them.
        if ('use_indicator_name' in cfg) {
            state.useName = !!cfg.use_indicator_name;
        } else {
            state.useName = !!(
                bank
                && itemData?.label
                && String(itemData.label).trim() === String(bank.name || '').trim()
                && !hasTranslations(itemData.label_translations)
            );
        }
        const storedDef = itemData?.definition || itemData?.description || '';
        const defTranslations = itemData?.definition_translations || itemData?.description_translations;
        if ('use_indicator_definition' in cfg) {
            state.useDefinition = !!cfg.use_indicator_definition;
        } else {
            state.useDefinition = !!(
                bank
                && bank.definition
                && storedDef
                && String(storedDef).trim() === String(bank.definition).trim()
                && !hasTranslations(defTranslations)
            );
        }
        render(modalElement, { preserve: false });
        const p = parts(modalElement);
        if (p) applySavedReporting(p, modalElement, itemData);
        if (state.useName || state.useDefinition) fillBoundFields(modalElement);
    },

    /** Clear the link and filters when the modal opens for a new item or is closed. */
    reset(modalElement) {
        if (!modalElement) return;
        const p = ensureInit(modalElement);
        state.selectedId = '';
        state.useName = false;
        state.useDefinition = false;
        state.isExisting = false;
        state.initialLinked = false;
        if (!p) return;
        if (p.matchType) p.matchType.checked = true;
        if (p.showArchived) p.showArchived.checked = false;
        if (p.unitFilter) p.unitFilter.value = '';
        if (p.select) p.select.value = '';
        clearReporting(p, modalElement);
        closeOverlay(modalElement);
        if (state.itemType) render(modalElement);
    },

    isOpen(modalElement) {
        const p = parts(modalElement || document.getElementById('item-modal'));
        return !!(p && overlayIsOpen(p));
    },

    close(modalElement) {
        closeOverlay(modalElement || document.getElementById('item-modal'));
    },
};

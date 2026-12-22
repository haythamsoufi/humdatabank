/**
 * Item multi-select for the "Equals sum of" condition. Same controls as the
 * country list: a summary button opens a searchable checklist, and the list
 * button shows the chosen items. Labels wrap in full, since near-identical
 * questions often differ only at the end.
 */

const _t = (key) => (window.t ? window.t(key) : key);

export const numericItemId = (prefixedId) => Number(String(prefixedId || '').match(/(\d+)$/)?.[1]);

function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
}

function icon(name) {
    const node = el('i', `fas ${name}`);
    node.setAttribute('aria-hidden', 'true');
    return node;
}

function ensureStyles() {
    if (document.getElementById('rule-sum-picker-styles')) return;
    const style = el('style');
    style.id = 'rule-sum-picker-styles';
    style.textContent = `
        .rule-sum-picker { width: 100%; }
        .rule-sum-option { align-items: flex-start; }
        .rule-sum-option input { margin-top: 0.2rem; flex: none; }
        .rule-sum-option-text { min-width: 0; }
        .rule-sum-option-label { display: block; overflow-wrap: anywhere; }
        .rule-sum-option-meta { display: block; font-size: 0.75rem; color: #6b7280; }
        .rule-sum-empty { margin: 0.25rem 0.15rem; font-size: 0.875rem; color: #6b7280; }
        .rule-sum-empty[hidden] { display: none !important; }
        .rule-sum-chip { white-space: normal; align-items: flex-start; max-width: 100%; }
        .rule-sum-chip button { margin-top: 0.15rem; }
    `;
    document.head.appendChild(style);
}

/**
 * @param {Array<{id: string, label: string, summable?: boolean, archived?: boolean, section_id?: number}>} items
 * @param {{totalId: string, selectedIds?: Array<number|string>, sectionNames?: Map<number, string>}} options
 */
export function buildSumItemPicker(items, { totalId, selectedIds = [], sectionNames = new Map() }) {
    ensureStyles();
    const choices = items
        .filter((item) => item.summable && !item.archived && item.id !== totalId)
        .map((item) => {
            const id = numericItemId(item.id);
            const meta = [sectionNames.get(item.section_id), `#${id}`].filter(Boolean).join(' · ');
            return { id, label: item.label || `#${id}`, meta, haystack: `${item.label} ${meta}`.toLowerCase() };
        });
    const chosen = new Set(selectedIds.map(Number).filter((id) => choices.some((choice) => choice.id === id)));

    const picker = el('div', 'rule-country-picker rule-sum-picker');
    const controls = el('div', 'rule-country-controls');
    const toggle = el('button', 'rule-country-toggle');
    toggle.type = 'button';
    const summary = el('span');
    toggle.append(summary, icon('fa-chevron-down'));
    const expand = el('button', 'rule-country-expand');
    expand.type = 'button';
    expand.appendChild(icon('fa-list'));

    const panel = el('div', 'rule-country-panel');
    panel.hidden = true;
    const search = el('input', 'rule-country-search');
    search.type = 'search';
    search.placeholder = _t('Search items...');
    search.setAttribute('aria-label', _t('Search items...'));
    const list = el('div', 'rule-country-options');
    const empty = el('p', 'rule-sum-empty', _t('No matching items'));
    empty.hidden = true;
    panel.append(search, list, empty);

    const sheet = el('div', 'rule-country-sheet');
    sheet.hidden = true;
    const chips = el('div', 'rule-country-chips');
    sheet.appendChild(chips);

    controls.append(toggle, expand);
    picker.append(controls, panel);
    picker._sheet = sheet;

    let expanded = false;

    const renderSummary = () => {
        const count = chosen.size;
        summary.textContent = count === 0 ? _t('Select items')
            : count === 1 ? _t('1 item')
            : `${count} ${_t('items')}`;
        toggle.setAttribute('aria-expanded', panel.hidden ? 'false' : 'true');
        expand.title = expanded ? _t('Hide selected items') : _t('Show selected items');
        expand.classList.toggle('is-open', expanded);
        expand.disabled = count === 0 && !expanded;
    };

    const renderChips = () => {
        chips.replaceChildren();
        choices.filter((choice) => chosen.has(choice.id)).forEach((choice) => {
            const chip = el('span', 'rule-country-chip rule-sum-chip');
            chip.append(document.createTextNode(`${choice.label} (${choice.meta})`));
            const remove = el('button', '', '×');
            remove.type = 'button';
            remove.setAttribute('aria-label', _t('Remove'));
            remove.addEventListener('click', () => setChecked(choice.id, false));
            chip.appendChild(remove);
            chips.appendChild(chip);
        });
    };

    const renderOptions = () => {
        const query = search.value.trim().toLowerCase();
        list.replaceChildren();
        const visible = choices.filter((choice) => !query || choice.haystack.includes(query));
        visible.forEach((choice) => {
            const row = el('label', 'rule-country-option rule-sum-option');
            const box = el('input', 'rule-sum-item');
            box.type = 'checkbox';
            box.value = String(choice.id);
            box.checked = chosen.has(choice.id);
            box.addEventListener('change', () => setChecked(choice.id, box.checked));
            const text = el('span', 'rule-sum-option-text');
            text.append(
                el('span', 'rule-sum-option-label', choice.label),
                el('span', 'rule-sum-option-meta', choice.meta),
            );
            row.append(box, text);
            list.appendChild(row);
        });
        empty.hidden = visible.length > 0;
    };

    function setChecked(id, on) {
        if (on) chosen.add(id);
        else chosen.delete(id);
        picker._selectedIds = [...chosen];
        const box = list.querySelector(`input[value="${id}"]`);
        if (box) box.checked = on;
        if (chosen.size === 0 && expanded) showSheet(false);
        renderSummary();
        renderChips();
    }

    function showSheet(open) {
        expanded = open;
        sheet.hidden = !open;
        renderSummary();
        renderChips();
    }

    const positionPanel = () => {
        const rect = toggle.getBoundingClientRect();
        const width = Math.min(Math.max(rect.width, 360), window.innerWidth - 16);
        panel.style.width = `${width}px`;
        panel.style.left = `${Math.max(8, Math.min(rect.left, window.innerWidth - width - 8))}px`;
        const spaceBelow = window.innerHeight - rect.bottom;
        if (spaceBelow < 280 && rect.top > spaceBelow) {
            panel.style.top = 'auto';
            panel.style.bottom = `${window.innerHeight - rect.top + 4}px`;
        } else {
            panel.style.bottom = 'auto';
            panel.style.top = `${rect.bottom + 4}px`;
        }
    };

    const closePanel = () => {
        panel.hidden = true;
        renderSummary();
    };
    const openPanel = () => {
        panel.hidden = false;
        positionPanel();
        renderSummary();
        search.focus();
    };

    const onDocumentClick = (event) => {
        if (!panel.hidden && !picker.contains(event.target)) closePanel();
    };
    const onKeyDown = (event) => {
        if (event.key === 'Escape' && !panel.hidden) closePanel();
        if (event.key === 'Enter' && event.target === search) event.preventDefault();
    };
    const onDialogScroll = (event) => {
        if (!panel.hidden && !panel.contains(event.target)) positionPanel();
    };
    const onResize = () => {
        if (!panel.hidden) positionPanel();
    };

    toggle.addEventListener('click', () => (panel.hidden ? openPanel() : closePanel()));
    expand.addEventListener('click', () => showSheet(!expanded));
    search.addEventListener('input', renderOptions);
    document.addEventListener('click', onDocumentClick);
    document.addEventListener('keydown', onKeyDown);
    window.addEventListener('resize', onResize);

    picker._cleanup = () => {
        document.removeEventListener('click', onDocumentClick);
        document.removeEventListener('keydown', onKeyDown);
        window.removeEventListener('resize', onResize);
        picker.closest('[role="dialog"]')?.removeEventListener('scroll', onDialogScroll);
        sheet.remove();
    };
    queueMicrotask(() => picker.closest('[role="dialog"]')?.addEventListener('scroll', onDialogScroll));

    picker._selectedIds = [...chosen];
    renderOptions();
    renderSummary();
    return picker;
}

export const selectedSumItemIds = (container) =>
    [...(container.querySelector('.rule-sum-picker')?._selectedIds || [])];

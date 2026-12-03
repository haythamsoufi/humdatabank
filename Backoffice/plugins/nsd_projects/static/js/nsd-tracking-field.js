/*
 * NSD tracking table (plugin nsd_projects, field type "nsd_tracking"): MOMO's read-only
 * "Outcomes & outputs indicators tracking table" of an NSIA project.
 *
 * Rows: outcomes (actual expense, % expense, indicators) and, behind "Show outputs", the outputs. Columns:
 * baseline, target, then per project year the half-year (semi-annual) and annual (last year: final) values, and a
 * total. The data come from /nsd-funds/tracking/<reference> (the project's reports); nothing is stored here.
 *
 * Used by the report pages (a section at the end of the half-year, annual and final report) and by the project page
 * (renderTracking).
 */
const esc = (v) => String(v == null ? '' : v).replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const money = (n) => (n == null ? '' : Math.round(n).toLocaleString('en-US'));
const pct = (n) => (n == null ? '' : `${n}%`);

function head(years) {
    let cols = '';
    for (let y = 1; y <= years; y++) {
        cols += `<th colspan="2" class="nsdtr-year">Year ${y}</th>`;
    }
    let sub = '';
    for (let y = 1; y <= years; y++) {
        sub += `<th>semi-annual</th><th>${y === years ? 'final' : 'annual'}</th>`;
    }
    return `<thead><tr><th rowspan="2" class="nsdtr-name">Outcome / Output / Indicator</th><th rowspan="2" class="nsdtr-base">Baseline</th>
        <th rowspan="2" class="nsdtr-base">Target</th>${cols}<th rowspan="2" class="nsdtr-total">Total</th></tr><tr>${sub}</tr></thead>`;
}

function indicatorRows(list, years, cls) {
    return list.map((ind) => {
        let cells = '';
        for (let y = 1; y <= years; y++) {
            const v = ind.values[y] || {};
            cells += `<td>${esc(v.semi)}</td><td>${esc(v.annual)}</td>`;
        }
        return `<tr class="${cls}"><td class="nsdtr-name">&bull; ${esc(ind.name || 'Indicator')}</td><td>${esc(ind.baseline || '-')}</td>
            <td>${esc(ind.target || '-')}</td>${cells}<td>${esc(ind.total)}</td></tr>`;
    }).join('');
}

function expenseRows(label, expense, years, cls) {
    const spent = (key) => { let c = ''; for (let y = 1; y <= years; y++) c += `<td></td><td>${key(y)}</td>`; return c; };
    return `<tr class="${cls}"><td class="nsdtr-name"><em>Actual expense</em></td><td></td><td>${money(expense.planned)}</td>
            ${spent((y) => money(expense.by_year[y]))}<td>${money(expense.total)}</td></tr>
        <tr class="${cls}"><td class="nsdtr-name"><em>% expense</em></td><td></td><td></td>
            ${spent((y) => pct(expense.pct[y]))}<td>${pct(expense.total_pct)}</td></tr>`;
}

export function renderTracking(el, data) {
    const years = data.years;
    const body = data.outcomes.map((oc, oi) => {
        const outputs = (oc.outputs || []).map((op, ui) => `
            <tr class="nsdtr-output nsdtr-hidden" data-parent="${oi}"><td class="nsdtr-title" colspan="${3 + 2 * years + 1}"><div class="nsdtr-clip"><strong>Output ${ui + 1}: ${esc(op.name || '-')}</strong></div></td></tr>
            ${expenseRows('', op.expense, years, 'nsdtr-output nsdtr-hidden" data-parent="' + oi)}
            ${indicatorRows(op.indicators || [], years, 'nsdtr-output nsdtr-hidden" data-parent="' + oi)}`).join('');
        return `<tr class="nsdtr-outcome"><td class="nsdtr-title" colspan="${3 + 2 * years + 1}"><div class="nsdtr-clip"><strong>Outcome ${oi + 1}: ${esc(oc.category || oc.definition || '-')}</strong>
                ${outputs ? `<button type="button" class="nsdtr-toggle" data-outcome="${oi}">Show outputs</button>` : ''}</div></td></tr>
            ${expenseRows('', oc.expense, years, 'nsdtr-outcome')}
            ${indicatorRows(oc.indicators || [], years, 'nsdtr-outcome')}
            ${outputs}`;
    }).join('');
    const markup = `<div class="nsdtr"><div class="nsdtr-scroll"><table class="nsdtr-table">${head(years)}<tbody>${body}</tbody></table></div>
        <p class="nsdtr-note"><strong>Note:</strong> This table tracks the progression of outcomes, outputs, and indicators across the project lifecycle. Values are automatically filled based on annual report submissions and final project results.</p></div>`;
    el.replaceChildren(...new DOMParser().parseFromString(markup, 'text/html').body.childNodes);
    // title rows are as wide as the visible area (not the scrolling table) and stay at the left while scrolling
    const scroll = el.querySelector('.nsdtr-scroll');
    const fit = () => scroll.style.setProperty('--nsdtr-visible', `${Math.max(240, scroll.clientWidth - 24)}px`);
    fit();
    if (window.ResizeObserver) new ResizeObserver(fit).observe(scroll);
    el.querySelectorAll('.nsdtr-toggle').forEach((btn) => btn.addEventListener('click', () => {
        const rows = el.querySelectorAll(`.nsdtr-output[data-parent="${btn.dataset.outcome}"]`);
        const show = rows[0] && rows[0].classList.contains('nsdtr-hidden');
        rows.forEach((r) => r.classList.toggle('nsdtr-hidden', !show));
        btn.textContent = show ? 'Hide outputs' : 'Show outputs';
    }));
}

export async function loadTracking(el, reference) {
    const section = el.closest('[id^="section-container-"]');
    try {
        const resp = await fetch(`/nsd-funds/tracking/${encodeURIComponent(reference)}`, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
        const data = resp.ok ? await resp.json() : null;
        if (!data || !data.outcomes || !data.outcomes.length) {
            if (section) section.style.display = 'none'; // nothing to track: no empty card
            else el.style.display = 'none';
            return;
        }
        if (section) section.style.display = '';
        renderTracking(el, data);
    } catch (e) {
        if (section) section.style.display = 'none';
    }
}

export class NsdTrackingField {
    constructor(fieldId) { this.fieldId = String(fieldId); }

    async mount(container) {
        if (container.__nsdMounted) return;
        container.__nsdMounted = true;
        let root = container.querySelector(`div[data-field-id="${this.fieldId}"]`);
        if (!root) {
            root = document.createElement('div');
            root.setAttribute('data-field-id', this.fieldId);
            container.appendChild(root);
        }
        const label = container.closest('.form-item-block') && container.closest('.form-item-block').querySelector('label');
        if (label) label.style.display = 'none'; // the card already carries the title
        const section = container.closest('[id^="section-container-"]');
        if (section) section.style.display = 'none'; // shown once there is something to show
        // the project's reference is the locked "Reference" value of the report (a summary card or a locked box)
        let reference = '';
        const term = [...document.querySelectorAll('.project-summary dt')].find((t) => t.textContent.trim() === 'Reference');
        if (term && term.nextElementSibling) reference = term.nextElementSibling.textContent.trim();
        if (!reference) {
            const block = [...document.querySelectorAll('.form-item-block')].find((bl) => {
                const l = bl.querySelector('label');
                return l && l.textContent.replace(/\*/g, '').trim() === 'Reference';
            });
            const input = block && block.querySelector('input,textarea');
            reference = input ? input.value.trim() : '';
        }
        if (reference) await loadTracking(root, reference);
    }

    serialize() { /* read-only: nothing to store */ }
}

export default NsdTrackingField;

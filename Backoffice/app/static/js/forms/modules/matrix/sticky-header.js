/**
 * Keep a matrix's column headers on screen while the page is scrolled past them.
 *
 * The table lives in a horizontal scroller, so position:sticky cannot follow the
 * window. A fixed copy of the header is shown instead, lined up with the columns.
 */

const pins = new Set();
let listening = false;
let scheduled = false;
let navEl = null;

/** With a pinned page header, take over as soon as the real header starts to be covered. */
export function shouldPinMatrixHeader(headerRect, tableRect, pinTop, hasPinnedPageHeader = false) {
    const height = headerRect.bottom - headerRect.top;
    if (!(height > 0)) return false;
    const crossingEdge = hasPinnedPageHeader ? headerRect.top : headerRect.bottom;
    if (crossingEdge > pinTop) return false;
    if (tableRect.bottom <= pinTop + height) return false;
    return true;
}

function visibleBottom(el) {
    if (!el || el.hidden) return 0;
    const rect = el.getBoundingClientRect();
    if (!(rect.height > 0) || !(rect.bottom > 0)) return 0;
    return rect.bottom;
}

/** Layout bottom is not the painted edge while the page header is clipping shut. */
export function pageHeaderVisualBottom(header) {
    if (!header || header.hidden) return 0;
    const rect = header.getBoundingClientRect();
    if (!(rect.height > 0)) return 0;
    let insetBottom = 0;
    const clip = window.getComputedStyle(header).clipPath || '';
    if (clip.startsWith('inset(') && clip.endsWith(')')) {
        const parts = clip.slice(6, -1).trim().split(/\s+/);
        if (parts.length === 1 || parts.length === 2) {
            insetBottom = parseFloat(parts[0]) || 0;
        } else if (parts.length >= 3) {
            insetBottom = parseFloat(parts[2]) || 0;
        }
    }
    const bottom = rect.bottom - insetBottom;
    return bottom > 0 ? bottom : 0;
}

/** Pin matrix headers below the lowest visible piece of sticky navigation. */
export function matrixHeaderPinTop(metrics = {}) {
    const { navBottom = 0, pageHeaderBottom = 0, stepperBottom = 0 } = metrics;
    return Math.max(navBottom, pageHeaderBottom, stepperBottom);
}

const PAGE_HEADER = '.entry-form-root .fb-toolbar-header.page-header--collapsible';
const STEPPER = '.entry-form-root[data-section-nav="stepper"] #section-navigation-sidebar';

function pinBoundary() {
    if (!navEl || !navEl.isConnected) {
        navEl = document.getElementById('appTopNav');
    }
    const pageHeader = document.querySelector(`${PAGE_HEADER}.is-collapsed, ${PAGE_HEADER}.is-header-pinning`);
    const pageHeaderBottom = pageHeaderVisualBottom(pageHeader);
    const stepper = document.querySelector(STEPPER);
    const stepperPosition = stepper && window.getComputedStyle(stepper).position;
    return {
        top: matrixHeaderPinTop({
            navBottom: visibleBottom(navEl),
            pageHeaderBottom,
            stepperBottom: stepperPosition === 'sticky' || stepperPosition === 'fixed' ? visibleBottom(stepper) : 0,
        }),
        hasPinnedPageHeader: pageHeaderBottom > 0,
    };
}

function readRowWidths(row) {
    const cells = row ? row.children : [];
    const widths = new Array(cells.length);
    for (let i = 0; i < cells.length; i += 1) {
        widths[i] = cells[i].getBoundingClientRect().width;
    }
    return widths;
}

function applyRowWidths(row, widths) {
    const cells = row ? row.children : [];
    for (let i = 0; i < cells.length; i += 1) {
        const width = widths[i] || 0;
        const cell = cells[i];
        cell.style.boxSizing = 'border-box';
        cell.style.width = `${width}px`;
        cell.style.minWidth = `${width}px`;
        cell.style.maxWidth = `${width}px`;
    }
}

/** Copy live header cell widths onto the clone so columns stay aligned. */
function syncCloneWidths(pin) {
    if (!pin?.thead || !pin.clone) return;
    const sourceRows = pin.thead.rows;
    const cloneRows = pin.clone.rows;
    for (let i = 0; i < cloneRows.length; i += 1) {
        applyRowWidths(cloneRows[i], readRowWidths(sourceRows[i]));
    }
    pin.widthsDirty = false;
}

/** Visual copy of the live thead. Ids/names are stripped so the clone cannot steal form fields. */
function cloneMatrixThead(thead) {
    const clone = thead.cloneNode(true);
    clone.querySelectorAll('[id]').forEach((el) => el.removeAttribute('id'));
    clone.querySelectorAll('[name]').forEach((el) => el.removeAttribute('name'));
    return clone;
}

/**
 * Selectable headers finish loading after the pin is created, and later change
 * when a column value is chosen. The pinned bar is a snapshot, so recopy the
 * live thead whenever that markup changes.
 */
function refreshPinClone(pin) {
    if (!pin?.thead?.isConnected || !pin.clone?.parentElement) return;

    const active = document.activeElement;
    const focusedInPin = !!(active && pin.bar.contains(active));
    const focusedCol = focusedInPin ? headerSelectForControl(active)?.dataset?.colName : null;
    const focusedOther = focusedInPin && active.classList?.contains('matrix-header-other-input');

    const next = cloneMatrixThead(pin.thead);
    pin.clone.parentElement.replaceChild(next, pin.clone);
    pin.clone = next;
    pin.cloneRefreshPending = false;
    // The replacement has no measured widths yet; copy them before the next paint.
    syncCloneWidths(pin);

    if (focusedCol && !focusedOther) {
        liveSelectForCol(pin.clone, focusedCol)
            ?.closest('.matrix-header-picker')
            ?.querySelector('.matrix-header-picker-trigger')
            ?.focus();
    }
}

function pinForBar(bar) {
    if (!bar) return null;
    for (const pin of pins) {
        if (pin.bar === bar) return pin;
    }
    return null;
}

function pinForLiveNode(node) {
    if (!node) return null;
    for (const pin of pins) {
        if (pin.thead.contains(node)) return pin;
    }
    return null;
}

function headerSelectForControl(el) {
    if (!el) return null;
    if (el.classList?.contains('matrix-header-select')) return el;
    return el.closest?.('.matrix-header-picker')?.querySelector('.matrix-header-select')
        || el.closest?.('th')?.querySelector('.matrix-header-select')
        || null;
}

function liveSelectForCol(thead, colName) {
    if (!thead || !colName) return null;
    return Array.from(thead.querySelectorAll('.matrix-header-select'))
        .find((select) => select.dataset.colName === colName) || null;
}

/**
 * True while a pinned header is being edited. Recopying the clone then would
 * drop focus, close the in-progress Other field, or fight an open live menu.
 */
export function pinnedMatrixHeaderCloneLocked() {
    if (document.querySelector('.matrix-container thead .matrix-header-picker.is-open')) return true;
    const active = document.activeElement;
    return !!(active?.classList?.contains('matrix-header-other-input')
        && active.closest?.('.matrix-pinned-header'));
}

function flushPinCloneRefresh(pin) {
    if (!pin?.cloneRefreshPending) return;
    if (pinnedMatrixHeaderCloneLocked()) return;
    refreshPinClone(pin);
}

/**
 * Map a control inside the pinned clone back to the live header control.
 * Persistence and picker state stay on the real thead.
 */
export function liveMatrixHeaderControl(el) {
    if (!el) return el;
    const bar = el.closest?.('.matrix-pinned-header');
    if (!bar) return el;

    const pin = pinForBar(bar);
    if (!pin?.thead) return el;

    const cloneSelect = headerSelectForControl(el);
    const colName = cloneSelect?.dataset?.colName || el.dataset?.colName;
    const liveSelect = liveSelectForCol(pin.thead, colName);
    if (!liveSelect) return el;

    if (el.classList?.contains('matrix-header-other-input')) {
        return Array.from(pin.thead.querySelectorAll('.matrix-header-other-input'))
            .find((input) => input.dataset.colName === colName) || el;
    }
    if (el.classList?.contains('matrix-header-select')) return liveSelect;
    if (el.classList?.contains('matrix-header-picker-trigger') || el.closest?.('.matrix-header-picker-trigger')) {
        return liveSelect.closest('.matrix-header-picker')
            ?.querySelector('.matrix-header-picker-trigger') || el;
    }
    return liveSelect.closest('.matrix-header-picker') || el;
}

/** Visible trigger for an open picker: the pinned clone while the header is pinned. */
export function visibleMatrixHeaderPickerTrigger(picker) {
    const liveTrigger = picker?.querySelector('.matrix-header-picker-trigger') || null;
    const pin = pinForLiveNode(picker);
    if (!pin?.bar.classList.contains('is-active')) return liveTrigger;

    const colName = picker.querySelector('.matrix-header-select')?.dataset?.colName;
    const cloneSelect = liveSelectForCol(pin.clone, colName);
    return cloneSelect?.closest('.matrix-header-picker')
        ?.querySelector('.matrix-header-picker-trigger') || liveTrigger;
}

function setPinAccessibility(pin, active) {
    const alreadyActive = pin.thead.inert === true;
    if (active === alreadyActive) return;
    if (active) {
        pin.bar.removeAttribute('aria-hidden');
        pin.thead.setAttribute('aria-hidden', 'true');
        pin.thead.inert = true;
    } else {
        pin.bar.setAttribute('aria-hidden', 'true');
        pin.thead.removeAttribute('aria-hidden');
        pin.thead.inert = false;
    }
}

function measurePin(pin, { top, hasPinnedPageHeader }) {
    const { scrollEl, table, thead } = pin;
    if (!scrollEl.isConnected || !thead.isConnected) {
        return { pin, visible: false };
    }
    // Hidden sections (relevance / pagination) collapse the scroller; skip layout work.
    if (scrollEl.clientWidth === 0 && scrollEl.clientHeight === 0) {
        return { pin, visible: false };
    }

    const headerRect = thead.getBoundingClientRect();
    const tableRect = table.getBoundingClientRect();
    if (!shouldPinMatrixHeader(headerRect, tableRect, top, hasPinnedPageHeader)) {
        return { pin, visible: false };
    }

    const scrollRect = scrollEl.getBoundingClientRect();
    const tableWidth = table.getBoundingClientRect().width;
    return {
        pin,
        visible: true,
        top,
        left: scrollRect.left,
        width: scrollRect.width,
        tableWidth,
        scrollLeft: scrollEl.scrollLeft,
        widthsDirty: pin.widthsDirty,
    };
}

function applyPin(measurement) {
    const { pin } = measurement;
    if (!measurement.visible) {
        if (pin.bar.classList.contains('is-active')) {
            pin.bar.classList.remove('is-active');
            setPinAccessibility(pin, false);
        }
        return;
    }

    pin.bar.style.top = `${measurement.top}px`;
    pin.bar.style.left = `${measurement.left}px`;
    pin.bar.style.width = `${measurement.width}px`;
    pin.bar.classList.add('is-active');
    setPinAccessibility(pin, true);
    pin.shift.style.width = `${measurement.tableWidth}px`;
    pin.shift.style.transform = `translateX(${-measurement.scrollLeft}px)`;

    if (measurement.widthsDirty) {
        syncCloneWidths(pin);
    }
}

function updateAllPins() {
    const boundary = pinBoundary();
    const measurements = [];
    pins.forEach((pin) => {
        flushPinCloneRefresh(pin);
        measurements.push(measurePin(pin, boundary));
    });
    for (let i = 0; i < measurements.length; i += 1) {
        applyPin(measurements[i]);
    }
}

function markWidthsDirty() {
    pins.forEach((pin) => {
        pin.widthsDirty = true;
    });
}

function schedule() {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => {
        scheduled = false;
        updateAllPins();
    });
}

function scheduleFromResize() {
    markWidthsDirty();
    schedule();
}

function ensureListening() {
    if (listening) return;
    listening = true;
    window.addEventListener('scroll', schedule, { passive: true });
    window.addEventListener('resize', scheduleFromResize);
    document.addEventListener('scroll', schedule, { passive: true, capture: true });
    document.addEventListener('pageHeaderPinFrame', updateAllPins);
    document.addEventListener('pageHeaderCollapse', schedule);
    if (typeof ResizeObserver === 'function') {
        const observer = new ResizeObserver(schedule);
        document.querySelectorAll('.entry-form-root .fb-toolbar-header, .entry-form-root #section-navigation-sidebar')
            .forEach((el) => observer.observe(el));
    }
}

export function pinMatrixColumnHeaders(container) {
    const scrollEl = container.querySelector('.matrix-table-scroll');
    const table = scrollEl ? scrollEl.querySelector('table') : null;
    const thead = table ? table.querySelector('thead') : null;
    if (!scrollEl || !thead || thead.rows.length === 0) return;

    const bar = document.createElement('div');
    bar.className = 'matrix-pinned-header';
    bar.setAttribute('aria-hidden', 'true');

    const shift = document.createElement('div');
    const cloneTable = document.createElement('table');
    cloneTable.className = table.className;
    const clone = cloneMatrixThead(thead);
    cloneTable.appendChild(clone);
    shift.appendChild(cloneTable);
    bar.appendChild(shift);
    document.body.appendChild(bar);

    const pin = { scrollEl, table, thead, bar, shift, clone, widthsDirty: true };
    pins.add(pin);
    ensureListening();

    if (typeof MutationObserver === 'function') {
        const headerObserver = new MutationObserver(() => {
            if (pinnedMatrixHeaderCloneLocked()) {
                pin.cloneRefreshPending = true;
                return;
            }
            refreshPinClone(pin);
            scheduleFromResize();
        });
        headerObserver.observe(thead, {
            subtree: true,
            childList: true,
            characterData: true,
            attributes: true,
        });
        pin.headerObserver = headerObserver;
    }

    bar.addEventListener('focusout', () => {
        requestAnimationFrame(() => {
            flushPinCloneRefresh(pin);
            scheduleFromResize();
        });
    });

    if (typeof ResizeObserver === 'function') {
        const observer = new ResizeObserver(scheduleFromResize);
        observer.observe(table);
        observer.observe(scrollEl);
        pin.observer = observer;
    }
    schedule();
}

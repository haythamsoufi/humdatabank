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
    if (!el || el.getClientRects().length === 0) return 0;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return 0;
    const bottom = el.getBoundingClientRect().bottom;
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
    const pageHeaderBottom = visibleBottom(document.querySelector(`${PAGE_HEADER}.is-collapsed`));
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
    let widths = null;
    if (pin.widthsDirty) {
        const sourceRows = thead.rows;
        widths = new Array(sourceRows.length);
        for (let i = 0; i < sourceRows.length; i += 1) {
            widths[i] = readRowWidths(sourceRows[i]);
        }
    }
    return {
        pin,
        visible: true,
        top,
        left: scrollRect.left,
        width: scrollRect.width,
        tableWidth,
        scrollLeft: scrollEl.scrollLeft,
        widths,
    };
}

function applyPin(measurement) {
    const { pin } = measurement;
    if (!measurement.visible) {
        if (pin.bar.classList.contains('is-active')) {
            pin.bar.classList.remove('is-active');
        }
        return;
    }

    pin.bar.style.top = `${measurement.top}px`;
    pin.bar.style.left = `${measurement.left}px`;
    pin.bar.style.width = `${measurement.width}px`;
    pin.bar.classList.add('is-active');
    pin.shift.style.width = `${measurement.tableWidth}px`;
    pin.shift.style.transform = `translateX(${-measurement.scrollLeft}px)`;

    if (measurement.widths) {
        const cloneRows = pin.clone.rows;
        for (let i = 0; i < cloneRows.length; i += 1) {
            applyRowWidths(cloneRows[i], measurement.widths[i] || []);
        }
        pin.widthsDirty = false;
    }
}

function updateAllPins() {
    const boundary = pinBoundary();
    const measurements = [];
    pins.forEach((pin) => {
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
    const clone = thead.cloneNode(true);
    clone.querySelectorAll('[id]').forEach((el) => el.removeAttribute('id'));
    clone.querySelectorAll('[name]').forEach((el) => el.removeAttribute('name'));
    cloneTable.appendChild(clone);
    shift.appendChild(cloneTable);
    bar.appendChild(shift);
    document.body.appendChild(bar);

    const pin = { scrollEl, table, thead, bar, shift, clone, widthsDirty: true };
    pins.add(pin);
    ensureListening();

    if (typeof ResizeObserver === 'function') {
        const observer = new ResizeObserver(scheduleFromResize);
        observer.observe(table);
        observer.observe(scrollEl);
        pin.observer = observer;
    }
    schedule();
}

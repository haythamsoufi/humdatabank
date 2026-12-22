// Collapse long relevance and validation summaries in the form-builder Properties column.
// Up to 5 rendered lines stay fully visible. Longer text is clamped to 2 lines
// with a Show more / Show less toggle.

export const RELEVANCE_VISIBLE_LINE_LIMIT = 5;
export const RELEVANCE_COLLAPSED_LINE_COUNT = 2;

const WRAP_SELECTOR = '[data-rule-clamp]';
const TEXT_SELECTOR = '.fb-rule-clamp__text';
const TOGGLE_SELECTOR = '.fb-rule-clamp__toggle';

const observedWidths = new WeakMap();
let clickBound = false;
let resizeBound = false;

export function shouldCollapseRuleText(lineCount) {
    return Number(lineCount) > RELEVANCE_VISIBLE_LINE_LIMIT;
}

export function measureRuleTextLines(textEl) {
    if (!textEl) return 0;
    const style = window.getComputedStyle(textEl);
    let lineHeight = parseFloat(style.lineHeight);
    if (!Number.isFinite(lineHeight) || lineHeight <= 0) {
        const fontSize = parseFloat(style.fontSize);
        lineHeight = Number.isFinite(fontSize) && fontSize > 0 ? fontSize * 1.25 : 0;
    }
    if (!lineHeight) return 0;
    return Math.max(1, Math.round(textEl.scrollHeight / lineHeight));
}

function setToggleState(toggle, expanded) {
    if (!toggle) return;
    const label = expanded
        ? (toggle.dataset.showLess || 'Show less')
        : (toggle.dataset.showMore || 'Show more');
    toggle.textContent = label;
    toggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    toggle.setAttribute('aria-label', label);
}

function ensureToggle(wrap) {
    let toggle = wrap.querySelector(TOGGLE_SELECTOR);
    if (toggle) return toggle;
    toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'fb-rule-clamp__toggle hidden';
    toggle.dataset.showMore = 'Show more';
    toggle.dataset.showLess = 'Show less';
    wrap.appendChild(toggle);
    return toggle;
}

export function syncRuleClamp(wrap, measureLines = measureRuleTextLines) {
    if (!wrap) return;
    const textEl = wrap.querySelector(TEXT_SELECTOR);
    if (!textEl) return;

    const wasExpanded = wrap.classList.contains('is-expanded');
    wrap.classList.remove('is-collapsed', 'is-expanded');

    // Hidden columns (mobile, collapsed sections, loading gate) cannot be measured yet.
    if (textEl.clientWidth === 0 && textEl.scrollHeight === 0) {
        const toggle = wrap.querySelector(TOGGLE_SELECTOR);
        if (toggle) toggle.classList.add('hidden');
        return;
    }

    const lines = measureLines(textEl);
    const toggle = ensureToggle(wrap);
    if (!shouldCollapseRuleText(lines)) {
        toggle.classList.add('hidden');
        setToggleState(toggle, false);
        return;
    }

    toggle.classList.remove('hidden');
    if (wasExpanded) {
        wrap.classList.add('is-expanded');
        setToggleState(toggle, true);
    } else {
        wrap.classList.add('is-collapsed');
        setToggleState(toggle, false);
    }
}

function observeWrap(wrap) {
    if (!wrap || typeof ResizeObserver === 'undefined' || observedWidths.has(wrap)) return;
    observedWidths.set(wrap, wrap.clientWidth);
    const observer = new ResizeObserver(() => {
        const width = wrap.clientWidth;
        if (observedWidths.get(wrap) === width) return;
        observedWidths.set(wrap, width);
        syncRuleClamp(wrap);
    });
    observer.observe(wrap);
}

function bindToggleClicks() {
    if (clickBound) return;
    clickBound = true;
    document.addEventListener('click', (event) => {
        const toggle = event.target.closest(TOGGLE_SELECTOR);
        if (!toggle) return;
        const wrap = toggle.closest(WRAP_SELECTOR);
        if (!wrap || toggle.classList.contains('hidden')) return;
        event.preventDefault();
        const expand = !wrap.classList.contains('is-expanded');
        wrap.classList.toggle('is-expanded', expand);
        wrap.classList.toggle('is-collapsed', !expand);
        setToggleState(toggle, expand);
    });
}

function bindResize() {
    if (resizeBound) return;
    resizeBound = true;
    let timer = null;
    window.addEventListener('resize', () => {
        clearTimeout(timer);
        timer = setTimeout(() => syncAllRuleClamps(), 100);
    });
}

export function syncAllRuleClamps(root = document) {
    bindToggleClicks();
    bindResize();
    const wraps = root.querySelectorAll(WRAP_SELECTOR);
    wraps.forEach((wrap) => {
        observeWrap(wrap);
        syncRuleClamp(wrap);
    });
}

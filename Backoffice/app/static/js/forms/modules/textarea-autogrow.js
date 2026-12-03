/**
 * Text areas of the entry form without a scroll bar.
 *
 * - Table cells (.matrix-text-cell) grow with their text, so long text wraps onto the next line. Every form.
 * - Forms opened in the plain project report layout (#entry-form-ui[data-textarea-fold="true"]): every other text
 *   area stays small (its normal rows). When the text is longer, a button under it shows the full text and folds
 *   it again. The button only appears when there is something to expand. Other forms keep their text areas as is.
 *
 * Add data-no-autogrow to opt a text area out.
 */
const SKIP = '[data-no-autogrow]';
const CELL = '.matrix-text-cell';

function labels(form) {
    return {
        expand: form.dataset.i18nExpand || 'Show full text',
        collapse: form.dataset.i18nCollapse || 'Show less',
    };
}

/** Height of the text area when it shows all its text. */
function fullHeight(el) {
    return el.scrollHeight + (el.offsetHeight - el.clientHeight);
}

function fitCell(el) {
    el.style.overflowY = 'hidden';
    el.style.height = 'auto';
    el.style.height = `${fullHeight(el)}px`;
}

function toggleFor(el, form) {
    let button = el._expandToggle;
    if (button) return button;
    button = document.createElement('button');
    button.type = 'button';
    button.className = 'textarea-expand-toggle mt-1 inline-flex items-center gap-1 text-xs font-medium text-blue-700 hover:text-blue-900 focus:outline-none focus:underline';
    button.hidden = true;
    button.addEventListener('click', () => {
        el.dataset.expanded = el.dataset.expanded === 'true' ? 'false' : 'true';
        fitLong(el, form);
    });
    el.insertAdjacentElement('afterend', button);
    el._expandToggle = button;
    return button;
}

function paintToggle(button, expanded, form) {
    const text = labels(form);
    button.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    button.textContent = '';
    const icon = document.createElement('i');
    icon.className = `fas ${expanded ? 'fa-chevron-up' : 'fa-chevron-down'} text-[10px]`;
    icon.setAttribute('aria-hidden', 'true');
    button.appendChild(icon);
    button.appendChild(document.createTextNode(` ${expanded ? text.collapse : text.expand}`));
}

function fitLong(el, form) {
    const button = toggleFor(el, form);
    el.style.overflowY = 'hidden';
    el.style.height = '';
    const base = el.offsetHeight;          // the height its rows give it
    const full = fullHeight(el);
    if (full <= base + 1) {                // everything fits: nothing to expand
        button.hidden = true;
        return;
    }
    const expanded = el.dataset.expanded === 'true';
    el.style.height = `${expanded ? full : base}px`;
    button.hidden = false;
    paintToggle(button, expanded, form);
}

function fit(el, form) {
    if (!el || !el.isConnected || el.matches(SKIP) || el.offsetParent === null) return;
    if (el.matches(CELL)) fitCell(el);
    else if (form.dataset.textareaFold === 'true') fitLong(el, form);
}

export function initTextareaAutogrow() {
    const form = document.getElementById('entry-form-ui') || document.body;
    if (!form || form.dataset.autogrowReady === 'true') return;
    form.dataset.autogrowReady = 'true';

    // A text area that is hidden (folded section, loading) has no height yet: fit it when it appears.
    const seen = typeof IntersectionObserver === 'function'
        ? new IntersectionObserver((entries) => entries.forEach((e) => e.isIntersecting && fit(e.target, form)))
        : null;
    const watch = (root) => {
        const list = root.matches && root.matches('textarea')
            ? [root]
            : Array.from(root.querySelectorAll ? root.querySelectorAll('textarea') : []);
        list.forEach((el) => {
            if (seen) seen.observe(el);
            fit(el, form);
        });
    };

    form.addEventListener('input', (e) => {
        if (e.target && e.target.matches && e.target.matches('textarea')) fit(e.target, form);
    });
    let resizeFrame = 0;
    window.addEventListener('resize', () => {
        if (resizeFrame) return;
        resizeFrame = window.requestAnimationFrame(() => {
            resizeFrame = 0;
            form.querySelectorAll('textarea').forEach((el) => fit(el, form));
        });
    });
    new MutationObserver((mutations) => {
        mutations.forEach((m) => m.addedNodes.forEach((n) => n.nodeType === 1 && watch(n)));
    }).observe(form, { childList: true, subtree: true });
    watch(form);
}

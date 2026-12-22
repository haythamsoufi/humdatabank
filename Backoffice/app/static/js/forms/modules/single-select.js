/**
 * Custom single-choice dropdowns for the entry form.
 *
 * The native <select> stays in the DOM as the source of truth so existing
 * save, validation, calculated-list, and Other-option code keeps working.
 * The visible control matches the multi-choice button + menu.
 */

import { debugLog } from './debug.js';

const MODULE = 'single-select';
const WRAP_SELECTOR = '.single-select';
const ENHANCED_CLASS = 'single-select--enhanced';

const enhancedWraps = new WeakSet();
let listenersAdded = false;
let valuePatchInstalled = false;
let activeIndex = -1;

export function initSingleSelect() {
    debugLog(MODULE, 'Initializing single-select dropdowns');
    installSelectValuePatch();
    attachDocumentListeners();
    enhanceAllSingleSelects(document);
}

export function enhanceAllSingleSelects(scope) {
    const root = scope || document;
    root.querySelectorAll(WRAP_SELECTOR).forEach(enhanceSingleSelect);
}

export function syncSingleSelect(select) {
    const wrap = select?.closest?.(WRAP_SELECTOR);
    if (!wrap) return;
    syncFromSelect(wrap);
}

function enhanceSingleSelect(wrap) {
    if (!wrap) return;
    if (enhancedWraps.has(wrap)) {
        syncFromSelect(wrap);
        return;
    }

    const select = wrap.querySelector('select');
    const button = wrap.querySelector('.single-select-btn');
    const dropdown = wrap.querySelector('.single-select-dropdown');
    if (!select || !button || !dropdown) return;

    enhancedWraps.add(wrap);
    wrap.classList.add(ENHANCED_CLASS);
    select.classList.add('single-select-native');
    select.setAttribute('tabindex', '-1');
    select.setAttribute('aria-hidden', 'true');

    const observer = new MutationObserver(() => syncFromSelect(wrap));
    observer.observe(select, {
        childList: true,
        subtree: true,
        characterData: true,
        attributes: true,
        attributeFilter: ['disabled', 'hidden', 'selected', 'class', 'label'],
    });
    wrap._singleSelectObserver = observer;

    select.addEventListener('change', () => syncFromSelect(wrap));
    select.addEventListener('input', () => syncFromSelect(wrap));

    syncFromSelect(wrap);
}

function attachDocumentListeners() {
    if (listenersAdded) return;
    listenersAdded = true;

    document.addEventListener('click', onDocumentClick);
    document.addEventListener('keydown', onDocumentKeydown);
    window.addEventListener('resize', closeAllSingleSelects);
    document.addEventListener('repeatEntryAdded', () => {
        enhanceAllSingleSelects(document);
    });
}

function onDocumentClick(event) {
    const target = event.target;
    const button = target.closest?.('.single-select-btn');
    if (button) {
        event.preventDefault();
        event.stopPropagation();
        toggleDropdown(button);
        return;
    }

    const option = target.closest?.('.single-select-option');
    if (option) {
        event.preventDefault();
        event.stopPropagation();
        chooseOption(option);
        return;
    }

    if (!target.closest?.('.single-select-dropdown')) {
        closeAllSingleSelects();
    }
}

function onDocumentKeydown(event) {
    const openWrap = document.querySelector(`${WRAP_SELECTOR}.${ENHANCED_CLASS} .single-select-dropdown:not(.hidden)`)
        ?.closest(WRAP_SELECTOR);
    const button = event.target.closest?.('.single-select-btn');

    if (button && (event.key === 'ArrowDown' || event.key === 'ArrowUp' || event.key === 'Enter' || event.key === ' ')) {
        event.preventDefault();
        if (!isDropdownOpen(button.closest(WRAP_SELECTOR))) {
            openDropdown(button);
        } else if (event.key === 'Enter' || event.key === ' ') {
            const wrap = button.closest(WRAP_SELECTOR);
            const option = visibleOptions(wrap)[activeIndex];
            if (option) chooseOption(option);
        } else {
            moveActive(button.closest(WRAP_SELECTOR), event.key === 'ArrowDown' ? 1 : -1);
        }
        return;
    }

    if (!openWrap) return;

    if (event.key === 'Escape') {
        event.preventDefault();
        closeDropdown(openWrap);
        openWrap.querySelector('.single-select-btn')?.focus();
        return;
    }

    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        moveActive(openWrap, event.key === 'ArrowDown' ? 1 : -1);
        return;
    }

    if (event.key === 'Enter') {
        event.preventDefault();
        const option = visibleOptions(openWrap)[activeIndex];
        if (option) chooseOption(option);
    }
}

function toggleDropdown(button) {
    const wrap = button.closest(WRAP_SELECTOR);
    if (!wrap || button.disabled || button.getAttribute('data-availability-disabled') === 'true') {
        return;
    }
    if (isDropdownOpen(wrap)) {
        closeDropdown(wrap);
    } else {
        openDropdown(button);
    }
}

function openDropdown(button) {
    const wrap = button.closest(WRAP_SELECTOR);
    if (!wrap) return;

    closeAllChoiceDropdowns();
    syncFromSelect(wrap);

    const dropdown = wrap.querySelector('.single-select-dropdown');
    if (!dropdown) return;

    dropdown.classList.remove('hidden');
    positionDropdown(button, dropdown);
    button.setAttribute('aria-expanded', 'true');

    const options = visibleOptions(wrap);
    const selectedIdx = options.findIndex((opt) => opt.classList.contains('is-selected'));
    activeIndex = selectedIdx >= 0 ? selectedIdx : 0;
    highlightActive(wrap);
}

function closeDropdown(wrap) {
    const dropdown = wrap?.querySelector('.single-select-dropdown');
    const button = wrap?.querySelector('.single-select-btn');
    dropdown?.classList.add('hidden');
    button?.setAttribute('aria-expanded', 'false');
    activeIndex = -1;
}

function closeAllSingleSelects() {
    document.querySelectorAll(WRAP_SELECTOR).forEach(closeDropdown);
}

function closeAllChoiceDropdowns() {
    closeAllSingleSelects();
    document.querySelectorAll('.multi-select-dropdown').forEach((dropdown) => {
        dropdown.classList.add('hidden');
    });
    document.querySelectorAll('.multi-select-btn').forEach((button) => {
        button.setAttribute('aria-expanded', 'false');
    });
}

function isDropdownOpen(wrap) {
    const dropdown = wrap?.querySelector('.single-select-dropdown');
    return !!(dropdown && !dropdown.classList.contains('hidden'));
}

function positionDropdown(button, dropdown) {
    const buttonRect = button.getBoundingClientRect();
    dropdown.style.position = 'fixed';
    dropdown.style.top = `${buttonRect.bottom + 4}px`;
    dropdown.style.left = `${buttonRect.left}px`;
    dropdown.style.width = `${buttonRect.width}px`;
    dropdown.style.zIndex = '9999';

    const dropdownRect = dropdown.getBoundingClientRect();
    const viewportHeight = window.innerHeight;
    const viewportWidth = window.innerWidth;

    if (dropdownRect.bottom > viewportHeight) {
        dropdown.style.top = `${Math.max(8, buttonRect.top - dropdownRect.height - 4)}px`;
    }
    if (dropdownRect.right > viewportWidth) {
        dropdown.style.left = `${Math.max(8, viewportWidth - dropdownRect.width - 10)}px`;
    }
    if (dropdownRect.left < 0) {
        dropdown.style.left = '10px';
    }
}

function chooseOption(optionEl) {
    if (!optionEl || optionEl.classList.contains('is-disabled') || optionEl.getAttribute('aria-disabled') === 'true') {
        return;
    }
    const wrap = optionEl.closest(WRAP_SELECTOR);
    const select = wrap?.querySelector('select');
    if (!wrap || !select || select.disabled) return;

    const nextValue = optionEl.dataset.value ?? '';
    if (select.value !== nextValue) {
        select.value = nextValue;
        select.dispatchEvent(new Event('input', { bubbles: true }));
        select.dispatchEvent(new Event('change', { bubbles: true }));
    } else {
        syncFromSelect(wrap);
    }
    closeDropdown(wrap);
    wrap.querySelector('.single-select-btn')?.focus();
}

function syncFromSelect(wrap) {
    const select = wrap.querySelector('select');
    const button = wrap.querySelector('.single-select-btn');
    const dropdown = wrap.querySelector('.single-select-dropdown');
    const textSpan = wrap.querySelector('.single-select-text');
    if (!select || !button || !dropdown || !textSpan) return;

    const availabilityDisabled = select.getAttribute('data-availability-disabled') === 'true'
        || button.getAttribute('data-availability-disabled') === 'true';
    button.disabled = !!select.disabled || availabilityDisabled;
    if (availabilityDisabled) {
        button.setAttribute('data-availability-disabled', 'true');
    }

    rebuildDropdown(select, dropdown);

    const selected = select.options[select.selectedIndex];
    const placeholder = window.t ? window.t('Select...') : 'Select...';
    const label = selected && selected.value
        ? (selected.textContent || selected.value).trim()
        : placeholder;
    textSpan.textContent = label;
    textSpan.classList.toggle('single-select-text--placeholder', !selected || !selected.value);

    wrap.classList.toggle('single-select--title', select.classList.contains('repeat-entry__title-select'));
    wrap.classList.toggle('single-select--stale', select.classList.contains('calculated-select--stale-saved'));
    button.classList.toggle('single-select-btn--loading', select.classList.contains('repeat-entry__title-select--loading'));

    if (select.disabled || availabilityDisabled) {
        closeDropdown(wrap);
    }
}

function rebuildDropdown(select, dropdown) {
    const current = select.value;
    dropdown.replaceChildren();

    Array.from(select.options).forEach((opt) => {
        if (opt.hidden) return;

        const item = document.createElement('div');
        item.className = 'option-item single-select-option';
        item.setAttribute('role', 'option');
        item.dataset.value = opt.value;
        const selected = opt.value === current;
        item.classList.toggle('is-selected', selected);
        item.setAttribute('aria-selected', selected ? 'true' : 'false');

        if (opt.disabled) {
            item.classList.add('is-disabled');
            item.setAttribute('aria-disabled', 'true');
        }
        if (!opt.value) {
            item.classList.add('is-placeholder');
        }
        if (opt.value === '__other__') {
            item.classList.add('border-t', 'border-gray-100', 'mt-1', 'pt-1');
        }

        const label = document.createElement('span');
        label.className = !opt.value || opt.value === '__other__'
            ? 'text-sm text-gray-500 italic'
            : 'text-sm text-gray-700';
        label.textContent = (opt.textContent || opt.value || '').trim();
        item.appendChild(label);
        dropdown.appendChild(item);
    });
}

function visibleOptions(wrap) {
    return Array.from(wrap.querySelectorAll('.single-select-option:not(.is-disabled)'));
}

function moveActive(wrap, delta) {
    const options = visibleOptions(wrap);
    if (!options.length) return;
    if (activeIndex < 0) activeIndex = 0;
    else activeIndex = (activeIndex + delta + options.length) % options.length;
    highlightActive(wrap);
}

function highlightActive(wrap) {
    const options = visibleOptions(wrap);
    wrap.querySelectorAll('.single-select-option').forEach((opt) => opt.classList.remove('is-active'));
    const current = options[activeIndex];
    if (current) {
        current.classList.add('is-active');
        if (typeof current.scrollIntoView === 'function') {
            current.scrollIntoView({ block: 'nearest' });
        }
    }
}

function installSelectValuePatch() {
    if (valuePatchInstalled || HTMLSelectElement.prototype._singleSelectValuePatched) {
        valuePatchInstalled = true;
        return;
    }
    valuePatchInstalled = true;
    HTMLSelectElement.prototype._singleSelectValuePatched = true;

    patchSelectProperty('value');
    patchSelectProperty('selectedIndex');
}

function patchSelectProperty(prop) {
    const descriptor = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, prop);
    if (!descriptor?.set || !descriptor?.get) return;

    Object.defineProperty(HTMLSelectElement.prototype, prop, {
        configurable: true,
        enumerable: descriptor.enumerable,
        get() {
            return descriptor.get.call(this);
        },
        set(next) {
            descriptor.set.call(this, next);
            if (this.classList?.contains('single-select-native') || this.closest?.(WRAP_SELECTOR)) {
                syncSingleSelect(this);
            }
        },
    });
}

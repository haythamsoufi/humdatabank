/**
 * Centralized modal open/close utilities for Backoffice.
 * Wires existing modal elements with Escape key, backdrop click, and close buttons,
 * and provides accessible focus management for every modal dialog:
 *   - remembers the opener and restores focus to it on close
 *   - moves focus into the dialog on open (unless focus is already inside)
 *   - traps Tab / Shift+Tab inside the top-most dialog
 *   - marks everything outside the top-most dialog `inert` (aria-hidden fallback)
 *   - ONE shared Escape handler + modal stack: only the top-most managed modal closes
 *
 * Dialogs that are toggled directly (classList hidden) rather than through makeModal are
 * picked up automatically when they carry role="dialog" + aria-modal="true" (see the
 * MutationObserver below); they get focus management but keep their own close logic.
 *
 * Usage:
 *   const { openModal, closeModal, isOpen } = ModalUtils.makeModal('#my-modal', {
 *     closeSelector: '.close-modal, .close-modal-btn',
 *     onClose: () => { },
 *     onOpen: () => { }
 *   });
 */
(function() {
    'use strict';

    const HIDDEN_CLASS = 'hidden';
    const DIALOG_SELECTOR = '[role="dialog"][aria-modal="true"]';
    const FOCUSABLE_SELECTOR = [
        'a[href]',
        'button:not([disabled])',
        'input:not([disabled]):not([type="hidden"])',
        'select:not([disabled])',
        'textarea:not([disabled])',
        '[tabindex]:not([tabindex="-1"])',
        '[contenteditable="true"]'
    ].join(',');
    // Live regions / toast hosts must stay readable while a modal is open.
    const KEEP_ACCESSIBLE_SELECTOR = '[aria-live], [role="alert"], [role="status"], [data-modal-keep-accessible], .toast-container, #toast-container';
    const SKIP_TAGS = { SCRIPT: 1, STYLE: 1, LINK: 1, META: 1, NOSCRIPT: 1, TEMPLATE: 1 };
    const SUPPORTS_INERT = typeof HTMLElement !== 'undefined' && 'inert' in HTMLElement.prototype;

    /** @type {Array<{modal: HTMLElement, opener: Element|null, close: (function|null)}>} */
    const stack = [];
    let inertedByUs = [];
    let lastOutsideFocus = null;
    let listenersBound = false;

    function isVisible(el) {
        if (!el || !el.isConnected || el.classList.contains(HIDDEN_CLASS) || el.hidden) return false;
        if (el.hasAttribute('data-no-focus-trap')) return false;
        if (el.getAttribute('aria-hidden') === 'true') return false;
        return el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
    }

    function findEntry(modal) {
        for (let i = 0; i < stack.length; i++) {
            if (stack[i].modal === modal) return i;
        }
        return -1;
    }

    function getFocusable(container) {
        return Array.prototype.filter.call(container.querySelectorAll(FOCUSABLE_SELECTOR), function(el) {
            if (el.closest('[inert]')) return false;
            return el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
        });
    }

    function releaseInert() {
        inertedByUs.forEach(function(el) {
            if (SUPPORTS_INERT) el.inert = false;
            else el.removeAttribute('aria-hidden');
        });
        inertedByUs = [];
    }

    /** Make everything outside the top-most modal inert (recomputed from the stack). */
    function applyInert() {
        releaseInert();
        if (!stack.length) return;
        const top = stack[stack.length - 1].modal;
        let node = top;
        while (node && node !== document.body && node.parentElement) {
            const parent = node.parentElement;
            Array.prototype.forEach.call(parent.children, function(sib) {
                if (sib === node || SKIP_TAGS[sib.tagName]) return;
                if (sib.inert || sib.getAttribute('aria-hidden') === 'true') return;
                if (sib.matches(KEEP_ACCESSIBLE_SELECTOR)) return;
                if (sib.querySelector(KEEP_ACCESSIBLE_SELECTOR) && !sib.querySelector(FOCUSABLE_SELECTOR)) return;
                if (SUPPORTS_INERT) sib.inert = true;
                else sib.setAttribute('aria-hidden', 'true');
                inertedByUs.push(sib);
            });
            node = parent;
        }
    }

    function focusInto(modal) {
        if (modal.contains(document.activeElement) && document.activeElement !== modal) return;
        const explicit = modal.querySelector('[data-modal-initial-focus], [autofocus]');
        let target = explicit && getFocusable(modal).indexOf(explicit) !== -1 ? explicit : null;
        if (!target) {
            const items = getFocusable(modal);
            target = items.find(function(el) { return !el.classList.contains('btn-close-icon'); }) || items[0] || null;
        }
        if (!target) {
            if (!modal.hasAttribute('tabindex')) modal.setAttribute('tabindex', '-1');
            target = modal;
        }
        try { target.focus({ preventScroll: true }); } catch (e) { /* ignore */ }
    }

    function activate(modal, closeFn) {
        if (!modal) return;
        bindListeners();
        const idx = findEntry(modal);
        if (idx !== -1) {
            if (typeof closeFn === 'function') stack[idx].close = closeFn;
            if (idx !== stack.length - 1) {
                // Re-opened/raised: move to top.
                const entry = stack.splice(idx, 1)[0];
                stack.push(entry);
                applyInert();
            }
            return;
        }
        let opener = document.activeElement;
        if (!opener || opener === document.body || modal.contains(opener)) opener = lastOutsideFocus;
        stack.push({ modal: modal, opener: opener || null, close: typeof closeFn === 'function' ? closeFn : null });
        applyInert();
        focusInto(modal);
    }

    function deactivate(modal) {
        const idx = findEntry(modal);
        if (idx === -1) return;
        const wasTop = idx === stack.length - 1;
        const entry = stack.splice(idx, 1)[0];
        applyInert();
        if (wasTop) {
            const opener = entry.opener;
            const next = stack.length ? stack[stack.length - 1].modal : null;
            const focusTarget = opener && opener.isConnected && (!next || next.contains(opener)) ? opener : null;
            if (focusTarget) {
                try { focusTarget.focus({ preventScroll: true }); } catch (e) { /* ignore */ }
            } else if (next) {
                focusInto(next);
            }
        }
    }

    function onKeydown(e) {
        if (!stack.length || e.defaultPrevented) return;
        const top = stack[stack.length - 1];
        if (e.key === 'Escape') {
            // Only the top-most managed modal closes; modals with their own handler are left alone.
            if (typeof top.close === 'function') {
                e.preventDefault();
                top.close();
            }
            return;
        }
        if (e.key !== 'Tab') return;
        const items = getFocusable(top.modal);
        if (!items.length) {
            e.preventDefault();
            if (!top.modal.hasAttribute('tabindex')) top.modal.setAttribute('tabindex', '-1');
            top.modal.focus();
            return;
        }
        const first = items[0];
        const last = items[items.length - 1];
        const active = document.activeElement;
        const outside = !top.modal.contains(active) || active === top.modal;
        if (e.shiftKey) {
            if (active === first || outside) { e.preventDefault(); last.focus(); }
        } else if (active === last || outside) {
            e.preventDefault();
            first.focus();
        }
    }

    function syncDialog(el) {
        if (isVisible(el)) activate(el, null);
        else deactivate(el);
    }

    function bindListeners() {
        if (listenersBound || typeof document === 'undefined') return;
        listenersBound = true;
        document.addEventListener('keydown', onKeydown);
        document.addEventListener('focusin', function(e) {
            const t = e.target;
            if (t && t.nodeType === 1 && !t.closest(DIALOG_SELECTOR)) lastOutsideFocus = t;
        });
        if (typeof MutationObserver === 'undefined' || !document.body) return;
        // Pick up dialogs toggled directly via classList/hidden/inline display.
        new MutationObserver(function(mutations) {
            mutations.forEach(function(m) {
                if (m.type === 'attributes') {
                    if (m.target.nodeType === 1 && m.target.matches(DIALOG_SELECTOR)) syncDialog(m.target);
                    return;
                }
                m.addedNodes.forEach(function(n) {
                    if (n.nodeType !== 1) return;
                    if (n.matches(DIALOG_SELECTOR)) syncDialog(n);
                    else if (n.childElementCount) n.querySelectorAll(DIALOG_SELECTOR).forEach(syncDialog);
                });
                m.removedNodes.forEach(function(n) {
                    if (n.nodeType !== 1) return;
                    stack.slice().forEach(function(entry) {
                        if (!entry.modal.isConnected) deactivate(entry.modal);
                    });
                });
            });
        }).observe(document.body, {
            subtree: true,
            childList: true,
            attributes: true,
            attributeFilter: ['class', 'hidden', 'style']
        });
    }

    /**
     * Wire an existing modal element for open/close with Escape and backdrop click.
     *
     * @param {HTMLElement|string} modalOrSelector - Modal element or CSS selector
     * @param {Object} [options]
     * @param {string} [options.closeSelector='.close-modal, .close-modal-btn'] - Selector for close buttons (scoped to modal)
     * @param {function} [options.onClose] - Called when closing, before adding hidden
     * @param {function} [options.onOpen] - Called when opening, after removing hidden
     * @returns {{ openModal: function, closeModal: function, isOpen: function }}
     */
    function makeModal(modalOrSelector, options = {}) {
        const modal = typeof modalOrSelector === 'string'
            ? document.querySelector(modalOrSelector)
            : modalOrSelector;
        if (!modal) {
            return {
                openModal: function() {},
                closeModal: function() {},
                isOpen: function() { return false; }
            };
        }

        const {
            closeSelector = '.close-modal, .close-modal-btn',
            onClose,
            onOpen
        } = options;

        function closeModal() {
            if (modal.classList.contains(HIDDEN_CLASS)) return;
            if (typeof onClose === 'function') onClose();
            modal.classList.add(HIDDEN_CLASS);
            deactivate(modal);
        }

        function openModal() {
            modal.classList.remove(HIDDEN_CLASS);
            if (typeof onOpen === 'function') onOpen();
            activate(modal, closeModal);
        }

        function isOpen() {
            return modal && !modal.classList.contains(HIDDEN_CLASS);
        }

        // Wire close buttons
        modal.querySelectorAll(closeSelector).forEach(function(btn) {
            btn.addEventListener('click', function(e) {
                e.preventDefault();
                closeModal();
            });
        });

        // Backdrop click (click on modal overlay, not inner content)
        modal.addEventListener('click', function(e) {
            if (e.target === modal) closeModal();
        });

        return { openModal, closeModal, isOpen };
    }

    if (typeof window !== 'undefined') {
        window.ModalUtils = {
            makeModal,
            // Focus-management primitives for modals not created through makeModal.
            activate: activate,
            deactivate: deactivate,
            getTopModal: function() { return stack.length ? stack[stack.length - 1].modal : null; }
        };
        if (typeof document !== 'undefined') {
            if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bindListeners);
            else bindListeners();
        }
    }
})();

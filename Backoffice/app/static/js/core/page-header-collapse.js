/**
 * New-theme toolbar header on every page that renders it: full header at
 * the top, compact sticky header after the user scrolls down. Stays compact
 * until the scroll sentinel returns to the top of the main scroll area.
 */
(function () {
    'use strict';

    var MOBILE_QUERY = '(max-width: 767px)';

    function findScrollParent(el) {
        var parent = el.parentElement;
        while (parent && parent !== document.body) {
            var overflowY = window.getComputedStyle(parent).overflowY;
            if (overflowY === 'auto' || overflowY === 'scroll' || overflowY === 'overlay') {
                return parent;
            }
            parent = parent.parentElement;
        }
        return document.scrollingElement || document.documentElement;
    }

    function isToolbarVisible(header) {
        return header && !header.hasAttribute('hidden') && window.getComputedStyle(header).display !== 'none';
    }

    function actionLabel(control) {
        var full = control.querySelector('.fb-header-label-full');
        if (full && full.textContent.trim()) {
            return full.textContent.trim();
        }
        return (control.getAttribute('aria-label') || control.textContent || '').replace(/\s+/g, ' ').trim();
    }

    function actionIconClass(control) {
        var icon = control.querySelector('i');
        return icon ? icon.className : '';
    }

    function isDropdownMenuControl(control) {
        return !!(control.closest('.action-dropdown-menu') || control.closest('.action-dropdown [role="menu"]'));
    }

    function isDropdownTrigger(control) {
        var dropdown = control.closest('.action-dropdown');
        return !!(dropdown && dropdown.contains(control) && !isDropdownMenuControl(control));
    }

    function toolbarActions(header, flattenDropdowns) {
        var toolbar = header.querySelector('[data-fb-header-actions-slot]');
        if (!toolbar) {
            return [];
        }
        return Array.prototype.slice.call(toolbar.querySelectorAll('a, button')).filter(function (control) {
            if (control.classList.contains('hidden') || control.hidden || control.closest('[data-fb-header-meta]')) {
                return false;
            }
            if (isDropdownMenuControl(control)) {
                return !!flattenDropdowns;
            }
            if (flattenDropdowns && isDropdownTrigger(control)) {
                return false;
            }
            return true;
        });
    }

    function bindHeader(header) {
        if (!header || header.dataset.pageHeaderCollapseBound === '1') {
            return;
        }
        header.dataset.pageHeaderCollapseBound = '1';

        if (header.getAttribute('data-page-header-collapse') === 'off') {
            return;
        }

        var sentinel = header.previousElementSibling;
        if (!sentinel || !sentinel.classList.contains('page-header-collapse-sentinel')) {
            return;
        }

        var toggle = header.querySelector('.page-header__actions-toggle');
        var menu = header.querySelector('.page-header__actions-menu');
        var collapsed = false;
        var menuOpen = false;
        var observer = null;
        var entryForm = header.closest('.entry-form-root');
        var formContent = entryForm && entryForm.querySelector('#main-form-area');
        var clipFrame = 0;

        header.classList.add('page-header--collapsible');

        function updateFormClip() {
            clipFrame = 0;
            var covered = collapsed && formContent.getClientRects().length
                ? header.getBoundingClientRect().bottom - formContent.getBoundingClientRect().top
                : 0;
            if (covered > 0) {
                // Only clip the top edge; leave room for fields and popovers on the other sides.
                formContent.style.setProperty('--entry-form-content-clip', 'inset(' + covered + 'px -100vmax -100vmax)');
            } else {
                formContent.style.removeProperty('--entry-form-content-clip');
            }
        }

        function scheduleFormClip() {
            if (formContent && !clipFrame) {
                clipFrame = window.requestAnimationFrame(updateFormClip);
            }
        }

        function setCollapsed(next) {
            var want = !!next && isToolbarVisible(header);
            if (want === collapsed) {
                return;
            }
            collapsed = want;
            header.classList.toggle('is-collapsed', collapsed);
            header.dispatchEvent(new CustomEvent('pageHeaderCollapse', {
                bubbles: true,
                detail: { collapsed: collapsed }
            }));
            syncPinnedHeaderHeight();
            window.requestAnimationFrame(syncPinnedHeaderHeight);
            scheduleFormClip();
            if (!collapsed) {
                closeMenu(false);
            }
        }

        function syncPinnedHeaderHeight() {
            var root = document.documentElement;
            if (!collapsed || !isToolbarVisible(header)) {
                if (!document.querySelector('.fb-toolbar-header.is-collapsed')) {
                    root.style.removeProperty('--pinned-page-header-height');
                }
                return;
            }
            var height = Math.ceil(header.getBoundingClientRect().height);
            if (height > 0) {
                header.dataset.collapsedHeight = String(height);
                root.style.setProperty('--pinned-page-header-height', height + 'px');
            }
        }

        function closeMenu(restoreFocus) {
            if (!menu || !toggle) {
                return;
            }
            menuOpen = false;
            menu.hidden = true;
            toggle.setAttribute('aria-expanded', 'false');
            if (restoreFocus) {
                toggle.focus({ preventScroll: true });
            }
        }

        function menuItems() {
            return menu ? Array.prototype.slice.call(menu.querySelectorAll('[role="menuitem"]')) : [];
        }

        function buildMenu() {
            if (!menu) {
                return;
            }
            menu.innerHTML = '';
            toolbarActions(header, true).forEach(function (control, index) {
                var item = document.createElement('button');
                item.type = 'button';
                item.className = 'page-header__actions-item';
                if (control.classList.contains('professional-action-btn-orange')) {
                    item.classList.add('page-header__actions-item--warning');
                } else if (control.classList.contains('professional-action-btn-red')) {
                    item.classList.add('page-header__actions-item--danger');
                } else if (
                    control.classList.contains('professional-action-btn-green') &&
                    (control.hasAttribute('data-confirm-title') || control.closest('.approve-assignment-form') || control.querySelector('.fa-save'))
                ) {
                    item.classList.add('page-header__actions-item--success');
                }
                item.setAttribute('role', 'menuitem');
                item.setAttribute('tabindex', '-1');
                item.dataset.actionIndex = String(index);
                var iconClass = actionIconClass(control);
                if (iconClass) {
                    var icon = document.createElement('i');
                    icon.className = iconClass;
                    icon.setAttribute('aria-hidden', 'true');
                    item.appendChild(icon);
                }
                var label = document.createElement('span');
                label.textContent = actionLabel(control);
                item.appendChild(label);
                if (control.disabled) {
                    item.disabled = true;
                }
                item.addEventListener('click', function () {
                    closeMenu(false);
                    control.click();
                });
                menu.appendChild(item);
            });
        }

        function openMenu() {
            if (!menu || !toggle || !collapsed || !window.matchMedia(MOBILE_QUERY).matches) {
                return;
            }
            buildMenu();
            menuOpen = true;
            menu.hidden = false;
            toggle.setAttribute('aria-expanded', 'true');
            var first = menuItems()[0];
            if (first) {
                first.focus({ preventScroll: true });
            }
        }

        function focusItem(index) {
            var items = menuItems();
            if (!items.length) {
                return;
            }
            var next = (index + items.length) % items.length;
            items[next].focus({ preventScroll: true });
        }

        if (toggle && menu) {
            toggle.addEventListener('click', function () {
                if (menuOpen) {
                    closeMenu(true);
                } else {
                    openMenu();
                }
            });
            toggle.addEventListener('keydown', function (event) {
                if (event.key === 'ArrowDown' || event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault();
                    openMenu();
                }
            });
            menu.addEventListener('keydown', function (event) {
                var items = menuItems();
                var current = items.indexOf(document.activeElement);
                if (event.key === 'Escape') {
                    event.preventDefault();
                    closeMenu(true);
                } else if (event.key === 'ArrowDown') {
                    event.preventDefault();
                    focusItem(current + 1);
                } else if (event.key === 'ArrowUp') {
                    event.preventDefault();
                    focusItem(current - 1);
                } else if (event.key === 'Home') {
                    event.preventDefault();
                    focusItem(0);
                } else if (event.key === 'End') {
                    event.preventDefault();
                    focusItem(items.length - 1);
                } else if (event.key === 'Tab') {
                    closeMenu(false);
                }
            });
            document.addEventListener('click', function (event) {
                if (!menuOpen) {
                    return;
                }
                if (header.contains(event.target)) {
                    return;
                }
                closeMenu(false);
            });
            document.addEventListener('keydown', function (event) {
                if (menuOpen && event.key === 'Escape') {
                    event.preventDefault();
                    closeMenu(true);
                }
            });
        }

        function syncEnabled() {
            var enabled = isToolbarVisible(header);
            var actions = toolbarActions(header);
            sentinel.hidden = !enabled;
            header.classList.toggle('page-header--collapsible', enabled);
            header.classList.toggle('has-page-header-actions', enabled && actions.length > 0);
            if (menu && !menu.id) {
                menu.id = 'page-header-actions-menu';
            }
            if (toggle && menu && menu.id) {
                toggle.setAttribute('aria-controls', menu.id);
            }
            if (!enabled) {
                setCollapsed(false);
                closeMenu(false);
            } else if (!actions.length) {
                closeMenu(false);
            }
        }

        function observerRoot() {
            var scrollParent = findScrollParent(header);
            if (scrollParent && scrollParent !== document.body && scrollParent !== document.documentElement) {
                return scrollParent;
            }
            return null;
        }

        function connectObserver() {
            if (typeof IntersectionObserver === 'undefined') {
                return;
            }
            if (observer) {
                observer.disconnect();
            }
            observer = new IntersectionObserver(function (entries) {
                var entry = entries[0];
                if (!entry || sentinel.hidden) {
                    return;
                }
                setCollapsed(!entry.isIntersecting);
            }, { root: observerRoot(), threshold: 0 });
            if (!sentinel.hidden) {
                observer.observe(sentinel);
            }
        }

        function refresh() {
            syncEnabled();
            connectObserver();
            if (collapsed && !isToolbarVisible(header)) {
                setCollapsed(false);
            }
            syncPinnedHeaderHeight();
            scheduleFormClip();
        }

        if (formContent) {
            document.addEventListener('scroll', function (event) {
                if (event.target.contains(header)) {
                    scheduleFormClip();
                }
            }, { capture: true, passive: true });
            if (typeof ResizeObserver === 'function') {
                var clipObserver = new ResizeObserver(scheduleFormClip);
                clipObserver.observe(header);
                clipObserver.observe(formContent);
            }
        }
        document.addEventListener('uiStylePreview:theme', refresh);
        var actionSlot = header.querySelector('[data-fb-header-actions-slot]');
        if (actionSlot && typeof MutationObserver === 'function') {
            var actionObserver = new MutationObserver(function () {
                refresh();
            });
            actionObserver.observe(actionSlot, {
                attributes: true,
                subtree: true,
                attributeFilter: ['class', 'hidden']
            });
        }
        window.addEventListener('resize', function () {
            if (!window.matchMedia(MOBILE_QUERY).matches) {
                closeMenu(false);
            }
            refresh();
            syncPinnedHeaderHeight();
        }, { passive: true });

        refresh();
    }

    function init() {
        document.querySelectorAll('.fb-toolbar-header').forEach(bindHeader);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();

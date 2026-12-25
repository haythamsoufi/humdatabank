/**
 * Applies the shipped UI theme, and on local DEBUG the Dev tools switcher.
 * Theme preview switches IFRC / GO / ERP / Legacy / New. The New theme
 * turns on the toolbar page header and the editor modal style together.
 * Entry-form section-nav preview stays page-specific.
 * The pane starts collapsed. Drag the header to move it; position,
 * open/closed state, and the active tool are saved in this browser.
 * Dropping it on the hide target dismisses it until the next page load.
 */
(function () {
    'use strict';

    var STORAGE_KEY = 'uiStylePreview';
    var LEGACY_STORAGE_KEY = 'dashboardStylePreview';
    var PANE_KEY = 'devToolsPane';
    var LEGACY_PANE_KEY = 'uiStylePreviewPane';
    var ALLOWED = ['ifrc', 'go', 'erp', 'legacy', 'new'];
    var DEFAULT_STYLE = (function () {
        var shipped = document.documentElement.getAttribute('data-ui-style-default');
        return ALLOWED.indexOf(shipped) !== -1 ? shipped : 'legacy';
    })();
    var NAV_STORAGE_KEY = 'sectionNavPreview';
    var NAV_ALLOWED = ['side', 'stepper'];
    var DEFAULT_NAV = 'side';
    var FB_HEADER_STORAGE_KEY = 'fbHeaderStylePreview';
    var MODAL_STORAGE_KEY = 'modalStylePreview';
    var FB_HEADER_ALLOWED = ['current', 'toolbar'];
    var FB_HEADER_DEFAULT = 'current';
    var DRAG_THRESHOLD = 4;
    var VIEWPORT_PAD = 8;

    function normalizeStyle(value) {
        return ALLOWED.indexOf(value) !== -1 ? value : DEFAULT_STYLE;
    }

    function headerStyleForTheme(theme) {
        return theme === 'new' ? 'toolbar' : 'current';
    }

    function modalStyleForTheme(theme) {
        return theme === 'new' ? 'editor' : 'current';
    }

    function readStoredStyle() {
        try {
            var stored = window.localStorage.getItem(STORAGE_KEY);
            if (stored == null) {
                stored = window.localStorage.getItem(LEGACY_STORAGE_KEY);
            }
            if (stored === 'new') {
                return 'new';
            }
            var storedHeader = window.localStorage.getItem(FB_HEADER_STORAGE_KEY);
            var storedModal = window.localStorage.getItem(MODAL_STORAGE_KEY);
            if (storedHeader === 'toolbar' || storedModal === 'editor') {
                return 'new';
            }
            return normalizeStyle(stored);
        } catch (err) {
            return DEFAULT_STYLE;
        }
    }

    function writeStoredStyle(style) {
        try {
            window.localStorage.setItem(STORAGE_KEY, style);
            window.localStorage.setItem(FB_HEADER_STORAGE_KEY, headerStyleForTheme(style));
            window.localStorage.setItem(MODAL_STORAGE_KEY, modalStyleForTheme(style));
        } catch (err) {
            /* ignore quota / private mode */
        }
    }

    function applyStyle(root, style, previewEnabled) {
        var next = previewEnabled ? normalizeStyle(style) : DEFAULT_STYLE;
        root.setAttribute('data-ui-style', next);
        return next;
    }

    function syncButtons(switcher, activeStyle) {
        if (!switcher) {
            return;
        }
        switcher.querySelectorAll('[data-ui-style-option]').forEach(function (btn) {
            var option = btn.getAttribute('data-ui-style-option');
            var isActive = option === activeStyle;
            btn.classList.toggle('is-active', isActive);
            btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');
        });
    }

    function normalizeFbHeaderStyle(value) {
        return FB_HEADER_ALLOWED.indexOf(value) !== -1 ? value : FB_HEADER_DEFAULT;
    }

    function moveChildren(from, to) {
        if (!from || !to) {
            return;
        }
        while (from.firstChild) {
            to.appendChild(from.firstChild);
        }
    }

    function stripWhitespaceNodes(el) {
        if (!el) {
            return;
        }
        Array.prototype.slice.call(el.childNodes).forEach(function (node) {
            if (node.nodeType === 3 && !String(node.textContent || '').trim()) {
                el.removeChild(node);
            }
        });
    }

    function rememberHome(el) {
        if (el && !el._fbHeaderHome) {
            el._fbHeaderHome = el.parentNode;
            el._fbHeaderNext = el.nextSibling;
        }
    }

    function restoreHome(el) {
        if (!el || !el._fbHeaderHome) {
            return;
        }
        if (el._fbHeaderNext && el._fbHeaderNext.parentNode === el._fbHeaderHome) {
            el._fbHeaderHome.insertBefore(el, el._fbHeaderNext);
        } else {
            el._fbHeaderHome.appendChild(el);
        }
    }

    function syncHeaderDetails(root, toolbarMode) {
        var toolbarHeader = root.querySelector('.fb-toolbar-header');
        var slot = toolbarHeader ? toolbarHeader.querySelector('[data-fb-header-details-slot]') : null;
        var toolbar = toolbarHeader ? toolbarHeader.querySelector('[data-fb-header-actions-slot]') : null;
        var nodes = root.querySelectorAll('[data-fb-header-subtitle], [data-fb-header-meta]');
        nodes.forEach(function (el) {
            rememberHome(el);
            if (toolbarMode && el.hasAttribute('data-fb-header-meta')) {
                var pinned = toolbarHeader && toolbarHeader.classList.contains('is-collapsed');
                if (pinned && slot) {
                    if (el.parentNode !== slot) {
                        slot.appendChild(el);
                    }
                } else if (toolbar) {
                    if (el.parentNode !== toolbar || toolbar.firstElementChild !== el) {
                        toolbar.insertBefore(el, toolbar.firstChild);
                    }
                }
            } else if (toolbarMode && slot) {
                if (el.parentNode !== slot) {
                    slot.appendChild(el);
                }
            } else {
                restoreHome(el);
            }
        });
    }

    function syncPinnedHeaderMeta(header) {
        var root = header && header.closest('[data-fb-header-style-root]');
        if (!root) {
            return;
        }
        var toolbarMode = root.getAttribute('data-fb-header-style') === 'toolbar';
        var toolbar = header.querySelector('[data-fb-header-actions-slot]');
        syncHeaderDetails(root, toolbarMode);
        syncFbHeaderDividers(toolbar, toolbarMode);
    }

    function syncHeaderHeadingControls(root, toolbarMode) {
        var toolbarHeader = root.querySelector('.fb-toolbar-header');
        var slot = toolbarHeader ? toolbarHeader.querySelector('[data-fb-header-heading-slot]') : null;
        var nodes = root.querySelectorAll('[data-fb-header-heading]');
        nodes.forEach(function (el) {
            rememberHome(el);
            if (toolbarMode && slot) {
                slot.appendChild(el);
            } else {
                restoreHome(el);
            }
        });
    }

    function isToolbarActionSlot(el) {
        return el.matches('a, button, form, .upr-scope, .action-dropdown');
    }

    function isVisibleToolbarControl(el) {
        return el && !el.classList.contains('hidden') && !el.hidden;
    }

    function isIgnorableToolbarChild(el) {
        if (!el) {
            return true;
        }
        if (!isVisibleToolbarControl(el)) {
            return true;
        }
        return el.matches('input[type="hidden"], script, style, template, [role="dialog"], .modal-backdrop');
    }

    function toolbarActionSlotCount(toolbar) {
        var count = 0;
        Array.prototype.forEach.call(toolbar.children, function (el) {
            if (el.matches('form')) {
                Array.prototype.forEach.call(el.children, function (child) {
                    if (child.matches('a, button') && isVisibleToolbarControl(child)) {
                        count += 1;
                    }
                });
                return;
            }
            if ((el.matches('a, button, .upr-scope, .action-dropdown')) && isVisibleToolbarControl(el)) {
                count += 1;
            }
        });
        return count;
    }

    function syncFbHeaderDividers(toolbar, enabled) {
        if (!toolbar) {
            return;
        }
        var mixed = false;
        Array.prototype.forEach.call(toolbar.children, function (el) {
            if (!isIgnorableToolbarChild(el) && !isToolbarActionSlot(el)) {
                mixed = true;
            }
        });
        toolbar.classList.toggle('has-mixed-controls', mixed);
        var actions = Array.prototype.filter.call(toolbar.querySelectorAll('a, button'), function (el) {
            return !el.closest('[data-fb-header-meta]');
        });
        actions.forEach(function (el, index) {
            el.classList.toggle('action-divider', enabled && index > 0);
        });
        toolbar.style.setProperty('--fb-header-action-count', String(Math.max(toolbarActionSlotCount(toolbar), 1)));
    }

    function syncFbTranslateIcon(toolbarMode) {
        var btn = document.getElementById('auto-translate-all-btn');
        if (!btn) {
            return;
        }
        var icon = btn.querySelector('i');
        if (!icon) {
            return;
        }
        if (toolbarMode) {
            if (!icon.getAttribute('data-fb-icon-home')) {
                icon.setAttribute('data-fb-icon-home', icon.className);
            }
            icon.className = 'fas fa-language';
        } else if (icon.getAttribute('data-fb-icon-home')) {
            icon.className = icon.getAttribute('data-fb-icon-home');
        }
    }

    function applyFbHeaderStyle(root, style) {
        var next = normalizeFbHeaderStyle(style);
        var currentHeader = root.querySelector('.executive-page-header');
        var toolbarHeader = root.querySelector('.fb-toolbar-header');
        var currentActions = currentHeader ? currentHeader.querySelector('.action-controls') : null;
        var toolbar = toolbarHeader ? toolbarHeader.querySelector('[data-fb-header-actions-slot]') : null;
        var versionBtn = document.getElementById('versions-modal-btn');
        var versionBadge = document.getElementById('version-badge');
        var versionSlot = toolbarHeader ? toolbarHeader.querySelector('[data-fb-header-version-slot]') : null;
        var titleHome = currentHeader ? currentHeader.querySelector('.main-title') : null;
        if (versionBadge) {
            rememberHome(versionBadge);
        }

        root.setAttribute('data-fb-header-style', next);
        document.documentElement.setAttribute('data-fb-header-style', next);

        if (next === 'toolbar') {
            if (toolbarHeader) {
                toolbarHeader.removeAttribute('hidden');
            }
            syncHeaderHeadingControls(root, true);
            moveChildren(currentActions, toolbar);
            stripWhitespaceNodes(toolbar);
            stripWhitespaceNodes(currentActions);
            syncHeaderDetails(root, true);
            if (versionBtn && versionSlot && versionBtn.parentNode !== versionSlot) {
                versionSlot.appendChild(versionBtn);
            }
            if (versionBadge && versionSlot && versionBadge.parentNode !== versionSlot) {
                versionSlot.appendChild(versionBadge);
            }
            syncFbHeaderDividers(toolbar, true);
            syncFbTranslateIcon(true);
        } else {
            syncHeaderDetails(root, false);
            syncHeaderHeadingControls(root, false);
            moveChildren(toolbar, currentActions);
            stripWhitespaceNodes(currentActions);
            if (versionBtn && titleHome && versionBtn.parentNode !== titleHome) {
                titleHome.appendChild(versionBtn);
            }
            restoreHome(versionBadge);
            syncFbHeaderDividers(toolbar, false);
            syncFbTranslateIcon(false);
            if (toolbarHeader) {
                toolbarHeader.setAttribute('hidden', '');
            }
        }
        return next;
    }

    function headerRoots() {
        return Array.prototype.slice.call(document.querySelectorAll('[data-fb-header-style-root]'));
    }

    function applyFbHeaderStyleToAll(style) {
        var next = normalizeFbHeaderStyle(style);
        if (!headerRoots().length) {
            document.documentElement.setAttribute('data-fb-header-style', next);
            return next;
        }
        headerRoots().forEach(function (root) {
            applyFbHeaderStyle(root, next);
        });
        return next;
    }

    function applyTheme(style, previewEnabled) {
        var next = previewEnabled ? normalizeStyle(style) : DEFAULT_STYLE;
        var root = document.querySelector('.ui-style-root');
        if (root) {
            applyStyle(root, next, previewEnabled && root.getAttribute('data-style-preview') === '1');
        }
        applyFbHeaderStyleToAll(headerStyleForTheme(next));
        document.documentElement.setAttribute('data-modal-style', modalStyleForTheme(next));
        document.dispatchEvent(new CustomEvent('uiStylePreview:theme', { detail: { style: next } }));
        return next;
    }

    function initUiStylePreview(switcher) {
        var root = document.querySelector('.ui-style-root');
        var previewEnabled = true;
        if (root && root.getAttribute('data-style-preview') !== '1') {
            previewEnabled = false;
        }

        var active = applyTheme(previewEnabled ? readStoredStyle() : DEFAULT_STYLE, previewEnabled);
        if (previewEnabled) {
            writeStoredStyle(active);
        }
        syncButtons(switcher, active);
        if (root) {
            initSectionNavPreview(root, switcher);
        }

        if (!previewEnabled || !switcher) {
            return;
        }

        switcher.addEventListener('click', function (event) {
            var btn = event.target.closest('[data-ui-style-option]');
            if (!btn || !switcher.contains(btn)) {
                return;
            }
            var next = normalizeStyle(btn.getAttribute('data-ui-style-option'));
            writeStoredStyle(next);
            active = applyTheme(next, true);
            syncButtons(switcher, active);
        });
    }

    function init() {
        if (window.__uiStylePreviewInit) {
            return;
        }
        window.__uiStylePreviewInit = true;

        document.addEventListener('pageHeaderCollapse', function (event) {
            if (event.target && event.target.classList && event.target.classList.contains('fb-toolbar-header')) {
                syncPinnedHeaderMeta(event.target);
            }
        });

        var switcher = document.getElementById('dev-tools');
        initUiStylePreview(switcher);
        if (switcher) {
            initPane(switcher);
        }
    }

    function normalizeNav(value) {
        return NAV_ALLOWED.indexOf(value) !== -1 ? value : DEFAULT_NAV;
    }

    function readStoredNav() {
        try {
            return normalizeNav(window.localStorage.getItem(NAV_STORAGE_KEY));
        } catch (err) {
            return DEFAULT_NAV;
        }
    }

    function writeStoredNav(nav) {
        try {
            window.localStorage.setItem(NAV_STORAGE_KEY, nav);
        } catch (err) {
            /* ignore quota / private mode */
        }
    }

    function applySectionNav(root, nav) {
        var next = normalizeNav(nav);
        root.setAttribute('data-section-nav', next);
        placeSectionNavActions(next);
        return next;
    }

    var PAGE_FOOTER_ID = 'section-nav-page-footer';

    function sectionNavPageFooter(create) {
        var footer = document.getElementById(PAGE_FOOTER_ID);
        if (footer || !create) {
            return footer;
        }
        var host = document.getElementById('focalDataEntryForm')
            || document.getElementById('main-form-area')
            || document.getElementById('entry-form-layout');
        if (!host) {
            return null;
        }
        footer = document.createElement('div');
        footer.id = PAGE_FOOTER_ID;
        footer.className = 'section-nav-page-footer';
        host.appendChild(footer);
        return footer;
    }

    function rememberSectionNavHome(el) {
        if (el && !el._sectionNavHome) {
            el._sectionNavHome = el.parentElement;
        }
    }

    /* Stepper keeps the steps at the top. Save, submit, and the other
       pane actions move to the end of the form. */
    function placeSectionNavActions(nav) {
        var buttons = document.getElementById('sidebar-action-buttons');
        var scopes = Array.prototype.slice.call(document.querySelectorAll('.sidebar-scope-actions'));
        if (nav !== 'stepper') {
            scopes.forEach(function (el) {
                if (el._sectionNavHome) {
                    el._sectionNavHome.appendChild(el);
                }
            });
            if (buttons && buttons._sectionNavHome) {
                buttons._sectionNavHome.appendChild(buttons);
            }
            var existing = document.getElementById(PAGE_FOOTER_ID);
            if (existing) {
                existing.remove();
            }
            return;
        }
        var footer = sectionNavPageFooter(true);
        if (!footer) {
            return;
        }
        scopes.forEach(function (el) {
            rememberSectionNavHome(el);
            footer.appendChild(el);
        });
        if (buttons) {
            rememberSectionNavHome(buttons);
            footer.appendChild(buttons);
        }
    }

    function syncNavButtons(switcher, activeNav) {
        if (!switcher) {
            return;
        }
        switcher.querySelectorAll('[data-section-nav-option]').forEach(function (btn) {
            var option = btn.getAttribute('data-section-nav-option');
            var isActive = option === activeNav;
            btn.classList.toggle('is-active', isActive);
            btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');
        });
    }

    function initSectionNavPreview(root, switcher) {
        if (!root || root.getAttribute('data-section-nav-preview') !== '1') {
            return;
        }
        var active = applySectionNav(root, readStoredNav());
        syncNavButtons(switcher, active);
        if (!switcher) {
            return;
        }
        switcher.addEventListener('click', function (event) {
            var btn = event.target.closest('[data-section-nav-option]');
            if (!btn || !switcher.contains(btn)) {
                return;
            }
            var next = normalizeNav(btn.getAttribute('data-section-nav-option'));
            writeStoredNav(next);
            active = applySectionNav(root, next);
            syncNavButtons(switcher, active);
            window.dispatchEvent(new Event('resize'));
        });
    }

    function readPane() {
        var empty = { open: false, x: null, y: null, tool: 'style' };
        try {
            var raw = window.localStorage.getItem(PANE_KEY);
            if (raw == null) {
                raw = window.localStorage.getItem(LEGACY_PANE_KEY);
            }
            var data = JSON.parse(raw || 'null');
            if (!data || typeof data !== 'object') {
                return empty;
            }
            var x = Number(data.x);
            var y = Number(data.y);
            return {
                open: data.open === true,
                x: isFinite(x) ? x : null,
                y: isFinite(y) ? y : null,
                tool: typeof data.tool === 'string' && data.tool ? data.tool : 'style'
            };
        } catch (err) {
            return empty;
        }
    }

    function writePane(state) {
        try {
            var payload = {
                open: state.open === true,
                tool: state.tool || 'style'
            };
            if (typeof state.x === 'number' && typeof state.y === 'number') {
                payload.x = Math.round(state.x);
                payload.y = Math.round(state.y);
            }
            window.localStorage.setItem(PANE_KEY, JSON.stringify(payload));
        } catch (err) {
            /* ignore quota / private mode */
        }
    }

    function initPane(switcher) {
        var dragHandle = switcher.querySelector('[data-dev-tools-drag]');
        var toggle = switcher.querySelector('[data-dev-tools-toggle]');
        var body = switcher.querySelector('[data-dev-tools-body]');
        if (!dragHandle || !toggle || !body) {
            return;
        }

        var state = readPane();
        var positioned = switcher.classList.contains('is-positioned');
        var dragging = false;
        var moved = false;
        var suppressClick = false;
        var sessionHidden = false;
        var startX = 0;
        var startY = 0;
        var originLeft = 0;
        var originTop = 0;
        var lastPointerX = 0;
        var lastPointerY = 0;
        var hideZone = null;
        var hideZoneHot = false;
        var hideZoneShown = false;

        function ensureHideZone() {
            if (hideZone && hideZone.isConnected) {
                return hideZone;
            }
            hideZone = document.getElementById('aiChatbotFabHideZone')
                || document.getElementById('devToolsHideZone');
            if (hideZone) {
                return hideZone;
            }
            hideZone = document.createElement('div');
            hideZone.id = 'devToolsHideZone';
            hideZone.className = 'fab-hide-zone';
            hideZone.setAttribute('role', 'status');
            hideZone.setAttribute('aria-hidden', 'true');
            hideZone.innerHTML =
                '<div class="fab-hide-zone-inner">' +
                '<i class="fas fa-eye-slash" aria-hidden="true"></i>' +
                '<span class="fab-hide-zone-label">Drop to hide</span>' +
                '</div>';
            document.body.appendChild(hideZone);
            return hideZone;
        }

        function showHideZone() {
            var zone = ensureHideZone();
            hideZoneShown = true;
            zone.setAttribute('aria-hidden', 'false');
            window.requestAnimationFrame(function () {
                if (hideZoneShown) {
                    zone.classList.add('fab-hide-zone--visible');
                }
            });
        }

        function hideHideZone() {
            hideZoneShown = false;
            if (!hideZone) {
                return;
            }
            hideZone.classList.remove('fab-hide-zone--visible', 'fab-hide-zone--hot');
            hideZone.setAttribute('aria-hidden', 'true');
        }

        function pointInHideZone(clientX, clientY) {
            if (!hideZone || !hideZoneShown) {
                return false;
            }
            var rect = hideZone.getBoundingClientRect();
            var pad = 12;
            return clientX >= rect.left - pad && clientX <= rect.right + pad
                && clientY >= rect.top - pad && clientY <= rect.bottom + pad;
        }

        function paneOverlapsHideZone() {
            if (!hideZone || !hideZoneShown) {
                return false;
            }
            var pane = switcher.getBoundingClientRect();
            var zone = hideZone.getBoundingClientRect();
            return pane.left < zone.right && pane.right > zone.left
                && pane.top < zone.bottom && pane.bottom > zone.top;
        }

        function setHideZoneHot(hot) {
            hideZoneHot = !!hot;
            if (hideZone) {
                hideZone.classList.toggle('fab-hide-zone--hot', hideZoneHot);
            }
            switcher.classList.toggle('is-dragging-over-hide', hideZoneHot);
        }

        function dismissForSession() {
            sessionHidden = true;
            hideHideZone();
            setHideZoneHot(false);
            switcher.classList.remove('is-dragging');
            switcher.classList.add('is-session-hidden');
            switcher.hidden = true;
            switcher.setAttribute('aria-hidden', 'true');
        }

        function place(left, top) {
            switcher.classList.add('is-positioned');
            switcher.style.left = Math.round(left) + 'px';
            switcher.style.top = Math.round(top) + 'px';
            switcher.style.right = 'auto';
            switcher.style.bottom = 'auto';
            switcher.style.insetInlineEnd = 'auto';
            positioned = true;
            state.x = Math.round(left);
            state.y = Math.round(top);
        }

        function clampIntoView(persist) {
            var rect = switcher.getBoundingClientRect();
            var maxLeft = Math.max(VIEWPORT_PAD, window.innerWidth - rect.width - VIEWPORT_PAD);
            var maxTop = Math.max(VIEWPORT_PAD, window.innerHeight - rect.height - VIEWPORT_PAD);
            var nextLeft = Math.min(Math.max(rect.left, VIEWPORT_PAD), maxLeft);
            var nextTop = Math.min(Math.max(rect.top, VIEWPORT_PAD), maxTop);
            if (Math.abs(nextLeft - rect.left) < 0.5 && Math.abs(nextTop - rect.top) < 0.5) {
                return;
            }
            place(nextLeft, nextTop);
            if (persist) {
                writePane(state);
            }
        }

        function setOpen(open) {
            state.open = open === true;
            switcher.classList.toggle('is-collapsed', !state.open);
            if (state.open) {
                body.removeAttribute('hidden');
            } else {
                body.setAttribute('hidden', '');
            }
            toggle.setAttribute('aria-expanded', state.open ? 'true' : 'false');
            writePane(state);
            window.requestAnimationFrame(function () {
                if (positioned || state.open) {
                    clampIntoView(positioned);
                }
            });
        }

        function selectTool(toolId, persist) {
            var safeId = /^[a-z0-9-]+$/.test(toolId) ? toolId : '';
            var known = safeId && switcher.querySelector('[data-dev-tool-panel="' + safeId + '"]');
            var next = known ? safeId : 'style';
            state.tool = next;
            switcher.querySelectorAll('[data-dev-tool]').forEach(function (tab) {
                var on = tab.getAttribute('data-dev-tool') === next;
                tab.classList.toggle('is-active', on);
                tab.setAttribute('aria-selected', on ? 'true' : 'false');
            });
            switcher.querySelectorAll('[data-dev-tool-panel]').forEach(function (panel) {
                if (panel.getAttribute('data-dev-tool-panel') === next) {
                    panel.removeAttribute('hidden');
                } else {
                    panel.setAttribute('hidden', '');
                }
            });
            if (persist) {
                writePane(state);
            }
        }

        if (positioned && state.x != null && state.y != null) {
            place(state.x, state.y);
            clampIntoView(true);
        }
        selectTool(state.tool, false);
        setOpen(state.open);

        switcher.addEventListener('click', function (event) {
            var tab = event.target.closest('[data-dev-tool]');
            if (!tab || !switcher.contains(tab)) {
                return;
            }
            selectTool(tab.getAttribute('data-dev-tool'), true);
        });

        /* Pointer capture retargets the click to the bar, so listen here
           rather than on the button. Keyboard activation still bubbles up. */
        dragHandle.addEventListener('click', function (event) {
            if (suppressClick) {
                suppressClick = false;
                event.preventDefault();
                event.stopPropagation();
                return;
            }
            setOpen(!state.open);
        });

        dragHandle.addEventListener('pointerdown', function (event) {
            if (sessionHidden) {
                return;
            }
            if (event.pointerType === 'mouse' && event.button !== 0) {
                return;
            }
            if (event.target.closest('[data-ui-style-option]')) {
                return;
            }
            var rect = switcher.getBoundingClientRect();
            dragging = true;
            moved = false;
            startX = event.clientX;
            startY = event.clientY;
            originLeft = rect.left;
            originTop = rect.top;
            dragHandle.setPointerCapture(event.pointerId);
        });

        dragHandle.addEventListener('pointermove', function (event) {
            if (!dragging) {
                return;
            }
            var dx = event.clientX - startX;
            var dy = event.clientY - startY;
            if (!moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) {
                return;
            }
            if (!moved) {
                moved = true;
                switcher.classList.add('is-dragging');
                showHideZone();
            }
            var width = switcher.offsetWidth;
            var height = switcher.offsetHeight;
            var maxLeft = Math.max(VIEWPORT_PAD, window.innerWidth - width - VIEWPORT_PAD);
            var maxTop = Math.max(VIEWPORT_PAD, window.innerHeight - height - VIEWPORT_PAD);
            var left = Math.min(Math.max(originLeft + dx, VIEWPORT_PAD), maxLeft);
            var top = Math.min(Math.max(originTop + dy, VIEWPORT_PAD), maxTop);
            place(left, top);
            lastPointerX = event.clientX;
            lastPointerY = event.clientY;
            setHideZoneHot(pointInHideZone(event.clientX, event.clientY) || paneOverlapsHideZone());
        });

        function endDrag(event) {
            if (!dragging) {
                return;
            }
            dragging = false;
            if (moved) {
                suppressClick = true;
                var releaseX = isFinite(event.clientX) ? event.clientX : lastPointerX;
                var releaseY = isFinite(event.clientY) ? event.clientY : lastPointerY;
                var overHide = hideZoneHot
                    || pointInHideZone(releaseX, releaseY)
                    || paneOverlapsHideZone();
                if (overHide) {
                    dismissForSession();
                } else {
                    setHideZoneHot(false);
                    hideHideZone();
                    switcher.classList.remove('is-dragging');
                    writePane(state);
                }
            } else {
                setHideZoneHot(false);
                hideHideZone();
                switcher.classList.remove('is-dragging');
            }
            try {
                dragHandle.releasePointerCapture(event.pointerId);
            } catch (err) {
                /* capture may already be released */
            }
        }

        dragHandle.addEventListener('pointerup', endDrag);
        dragHandle.addEventListener('pointercancel', endDrag);

        window.addEventListener('resize', function () {
            if (sessionHidden || !positioned) {
                return;
            }
            clampIntoView(true);
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();

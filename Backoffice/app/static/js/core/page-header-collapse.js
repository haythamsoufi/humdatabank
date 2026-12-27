/**
 * New-theme toolbar header on every page that renders it: full header at
 * the top, compact sticky header after the user scrolls down. Stays compact
 * until the scroll sentinel returns to the top of the main scroll area.
 */
(function () {
    'use strict';

    var MOBILE_QUERY = '(max-width: 767px)';
    var REDUCE_MOTION_QUERY = '(prefers-reduced-motion: reduce)';
    var PIN_EASE = 'cubic-bezier(0.22, 1, 0.36, 1)';
    var PIN_CONTENT_SELECTOR = [
        '.page-header__title',
        '.page-header__version',
        '.page-header__heading-controls',
        '.page-header__subtitle'
    ].join(',');
    var PIN_ACTION_SELECTOR = [
        ':scope > a',
        ':scope > button',
        ':scope > form',
        ':scope > .action-dropdown',
        ':scope > .upr-scope',
        ':scope > [data-fb-header-meta]'
    ].join(',');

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
        if (!header || header.hasAttribute('hidden')) {
            return false;
        }
        var root = header.closest('[data-fb-header-style-root]');
        if (root && root.getAttribute('data-fb-header-style') === 'current') {
            return false;
        }
        return true;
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
        var pinAnim = { height: null, flips: [], flipPieces: [], timer: null, chromeFrame: 0, entryMotion: false, visualFrom: 0, visualTo: 0, layoutHeight: 0 };
        var sidebar = entryForm && entryForm.querySelector('#section-navigation-sidebar');
        var sidebarResizer = entryForm && entryForm.querySelector('#entry-form-sidebar-resizer');
        var lastHeaderWidth = 0;
        var lastFormClip = '';

        header.classList.add('page-header--collapsible');
        syncCollapsibleHeaderClasses(true);
        if (formContent) {
            formContent.classList.add('has-header-clip');
        }

        function pageMain() {
            return header.closest('main') || document.querySelector('main.admin-scroll-main');
        }

        function syncCollapsibleHeaderClasses(enabled) {
            var styleRoot = header.closest('.page-header-style-root');
            var pageContent = document.getElementById('pageContentContainer');
            if (styleRoot) {
                styleRoot.classList.toggle('has-collapsible-page-header', !!enabled);
            }
            if (pageContent) {
                pageContent.classList.toggle('has-collapsible-page-header', !!enabled);
            }
            if (formContent) {
                formContent.classList.toggle('has-header-clip', !!enabled);
            }
        }

        function syncPinnedMainClass() {
            var mainEl = pageMain();
            if (!mainEl) {
                return;
            }
            var pinned = isToolbarVisible(header) && (collapsed || header.classList.contains('is-header-pinning'));
            mainEl.classList.toggle('has-pinned-page-header', pinned);
        }

        function pinnedHeightConsumers() {
            var consumers = [];
            var mainEl = pageMain();
            if (mainEl) {
                consumers.push(mainEl);
            }
            if (sidebar) {
                consumers.push(sidebar);
            }
            var scope = entryForm || document;
            Array.prototype.forEach.call(scope.querySelectorAll('.page-locked-banner'), function (banner) {
                consumers.push(banner);
            });
            return consumers;
        }

        function writePinnedHeaderHeight(height) {
            var value = height + 'px';
            pinnedHeightConsumers().forEach(function (el) {
                if (el.style.getPropertyValue('--pinned-page-header-height') !== value) {
                    el.style.setProperty('--pinned-page-header-height', value);
                }
            });
        }

        function clearPinnedHeaderHeight() {
            pinnedHeightConsumers().forEach(function (el) {
                el.style.removeProperty('--pinned-page-header-height');
            });
        }

        function headerIsStuck() {
            if (!isToolbarVisible(header)) {
                return false;
            }
            var mainEl = pageMain();
            var mainTop = mainEl ? mainEl.getBoundingClientRect().top : 0;
            return header.getBoundingClientRect().top <= mainTop + 1;
        }

        function collapseSpacer() {
            var next = header.nextElementSibling;
            if (next && next.classList.contains('page-header-collapse-spacer')) {
                return next;
            }
            var spacer = document.createElement('div');
            spacer.className = 'page-header-collapse-spacer';
            spacer.setAttribute('aria-hidden', 'true');
            if (header.parentNode) {
                header.parentNode.insertBefore(spacer, header.nextSibling);
            }
            return spacer;
        }

        function rememberExpandedHeight(height) {
            if (height > 0) {
                header.dataset.expandedHeight = String(Math.ceil(height));
            }
        }

        function syncCollapseSpacer() {
            var spacer = collapseSpacer();
            var pinning = header.classList.contains('is-header-pinning');
            if ((!collapsed && !pinning) || !isToolbarVisible(header)) {
                if (spacer.style.height !== '0px') {
                    spacer.style.height = '0px';
                }
                if (!pinning) {
                    delete header.dataset.expandedHeight;
                }
                return;
            }
            var expanded = parseFloat(header.dataset.expandedHeight || '');
            if (!(expanded > 0)) {
                return;
            }
            // Use the in-flow box, not the clipped entry-form paint height.
            // While the entry header keeps its open layout height, the spacer
            // stays empty and the form shift covers the motion.
            var occupied = header.getBoundingClientRect().height;
            var next = Math.max(0, Math.round(expanded - occupied)) + 'px';
            if (spacer.style.height !== next) {
                spacer.style.height = next;
            }
        }

        function updateFormClip() {
            clipFrame = 0;
            if (!formContent) {
                return;
            }
            var covered = formContent.getClientRects().length
                ? headerVisualBottom() - formContent.getBoundingClientRect().top
                : 0;
            var next = covered > 0
                // Only clip the top edge; leave room for fields and popovers on the other sides.
                ? 'inset(' + covered + 'px -100vmax -100vmax)'
                : '';
            if (next === lastFormClip) {
                return;
            }
            lastFormClip = next;
            formContent.style.clipPath = next;
        }

        function scheduleFormClip() {
            if (formContent && !clipFrame) {
                clipFrame = window.requestAnimationFrame(updateFormClip);
            }
        }

        function prefersReducedMotion() {
            return !!(window.matchMedia && window.matchMedia(REDUCE_MOTION_QUERY).matches);
        }

        function collapseDurationMs() {
            if (prefersReducedMotion()) {
                return 0;
            }
            var raw = (window.getComputedStyle(header).getPropertyValue('--page-header-collapse-ms') || '').trim();
            var ms = 360;
            if (raw.slice(-2) === 'ms') {
                ms = parseFloat(raw);
            } else if (raw.slice(-1) === 's') {
                ms = parseFloat(raw) * 1000;
            }
            return Number.isFinite(ms) && ms > 0 ? ms : 360;
        }

        function hasBox(el) {
            return !!(el && el.getClientRects().length > 0);
        }

        function pinPieces() {
            var pieces = [];
            Array.prototype.forEach.call(header.querySelectorAll(PIN_CONTENT_SELECTOR), function (el) {
                if (hasBox(el)) {
                    pieces.push(el);
                }
            });
            var meta = header.querySelector('[data-fb-header-meta]');
            if (hasBox(meta) && pieces.indexOf(meta) === -1) {
                pieces.push(meta);
            }
            var toolbar = header.querySelector('.page-header__toolbar');
            if (toolbar) {
                Array.prototype.forEach.call(toolbar.querySelectorAll(PIN_ACTION_SELECTOR), function (el) {
                    if (hasBox(el)) {
                        if (pieces.indexOf(el) === -1) {
                            pieces.push(el);
                        }
                        return;
                    }
                    Array.prototype.forEach.call(el.querySelectorAll('a, button'), function (inner) {
                        if (hasBox(inner) && !inner.closest('[role="menu"]')) {
                            pieces.push(inner);
                        }
                    });
                });
            }
            var mobileActions = header.querySelector('.page-header__mobile-actions');
            if (hasBox(mobileActions)) {
                pieces.push(mobileActions);
            }
            return pieces;
        }

        function isRtl() {
            return (document.documentElement.getAttribute('dir') || '').toLowerCase() === 'rtl';
        }

        function isActionPiece(el) {
            return !!(el && !el.hasAttribute('data-fb-header-meta')
                && el.matches('a, button, form, .action-dropdown, .upr-scope, .page-header__mobile-actions'));
        }

        function readPieceState(el) {
            var rect = el.getBoundingClientRect();
            var style = window.getComputedStyle(el);
            var fontSize = parseFloat(style.fontSize) || 0;
            var lineHeight = parseFloat(style.lineHeight);
            if (!(lineHeight > 0)) {
                lineHeight = fontSize * 1.4;
            }
            var padTop = parseFloat(style.paddingTop) || 0;
            var padBottom = parseFloat(style.paddingBottom) || 0;
            var padLeft = parseFloat(style.paddingLeft) || 0;
            var padRight = parseFloat(style.paddingRight) || 0;
            var contentHeight = Math.max(0, rect.height - padTop - padBottom);
            return {
                rect: rect,
                fontSize: fontSize,
                lineHeight: lineHeight,
                padTop: padTop,
                padLeft: padLeft,
                padRight: padRight,
                lines: lineHeight > 0 ? Math.max(1, Math.round(contentHeight / lineHeight)) : 1,
                action: isActionPiece(el)
            };
        }

        function readPieceStates(pieces) {
            var states = [];
            for (var i = 0; i < pieces.length; i += 1) {
                states.push(readPieceState(pieces[i]));
            }
            return states;
        }

        function pieceAnchor(state) {
            var rect = state.rect;
            if (state.action) {
                return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
            }
            if (isRtl()) {
                return { x: rect.right - state.padRight, y: rect.top + state.padTop };
            }
            return { x: rect.left + state.padLeft, y: rect.top + state.padTop };
        }

        function entryShiftTargets() {
            var targets = [];
            if (formContent) {
                targets.push(formContent);
            }
            if (sidebar && !sidebar.classList.contains('force-mobile-mode')) {
                targets.push(sidebar);
            }
            if (sidebarResizer) {
                targets.push(sidebarResizer);
            }
            return targets;
        }

        function setEntryShift(y) {
            var value = y ? 'translateY(' + y + 'px)' : '';
            entryShiftTargets().forEach(function (el) {
                el.style.transform = value;
                el.style.willChange = value ? 'transform' : '';
            });
        }

        function clearFlipOrigins() {
            pinAnim.flipPieces.forEach(function (el) {
                el.style.transformOrigin = '';
            });
            pinAnim.flipPieces = [];
        }

        function clearEntryPinMotion() {
            header.style.clipPath = '';
            header.style.removeProperty('clip-path');
            header.style.removeProperty('--page-header-painted-height');
            setEntryShift(0);
            if (entryForm) {
                entryForm.classList.remove('is-entry-header-shifting');
            }
            header.classList.remove('is-entry-header-pinning');
            header.classList.remove('is-entry-divider-pending');
            pinAnim.entryMotion = false;
            pinAnim.visualFrom = 0;
            pinAnim.visualTo = 0;
            pinAnim.layoutHeight = 0;
        }

        function stopPinAnimation() {
            if (pinAnim.height) {
                try {
                    pinAnim.height.cancel();
                } catch (e) { /* ignore */ }
                pinAnim.height = null;
            }
            pinAnim.flips.forEach(function (anim) {
                try {
                    anim.cancel();
                } catch (e) { /* ignore */ }
            });
            pinAnim.flips = [];
            clearFlipOrigins();
            if (pinAnim.timer) {
                clearTimeout(pinAnim.timer);
                pinAnim.timer = null;
            }
            header.style.height = '';
            header.style.overflow = '';
            clearEntryPinMotion();
            header.querySelectorAll('.page-header__breadcrumbs, .page-header__prefix').forEach(function (el) {
                el.style.opacity = '';
            });
            header.classList.remove('is-header-pinning');
            header.classList.remove('is-header-pin-measure');
            stopPinChromeLoop();
            clearSidebarPinTop();
            syncPinnedMainClass();
        }

        function finishPinAnimation() {
            if (pinAnim.timer) {
                clearTimeout(pinAnim.timer);
                pinAnim.timer = null;
            }
            if (pinAnim.height) {
                try {
                    pinAnim.height.cancel();
                } catch (e) { /* ignore */ }
                pinAnim.height = null;
            }
            pinAnim.flips.forEach(function (anim) {
                try {
                    anim.cancel();
                } catch (e) { /* ignore */ }
            });
            pinAnim.flips = [];
            clearFlipOrigins();
            header.style.height = '';
            header.style.overflow = '';
            clearEntryPinMotion();
            header.querySelectorAll('.page-header__breadcrumbs, .page-header__prefix').forEach(function (el) {
                el.style.opacity = '';
            });
            header.classList.remove('is-header-pinning');
            header.classList.remove('is-header-pin-measure');
            stopPinChromeLoop();
            clearSidebarPinTop();
            syncPinnedMainClass();
            syncPinnedHeaderHeight();
            syncCollapseSpacer();
            syncSidebarToHeader();
            scheduleFormClip();
            header.dispatchEvent(new CustomEvent('pageHeaderPinFrame', { bubbles: true }));
            resyncCollapseObserver();
        }

        function clearSidebarPinTop() {
            if (sidebar) {
                sidebar.style.removeProperty('top');
            }
        }

        function syncSidebarToHeader() {
            if (!sidebar || sidebar.classList.contains('force-mobile-mode')) {
                return;
            }
            if (pinAnim.entryMotion && header.classList.contains('is-header-pinning')) {
                return;
            }
            if (!collapsed && !header.classList.contains('is-header-pinning') && !headerIsStuck()) {
                clearSidebarPinTop();
                return;
            }
            var mainEl = pageMain();
            var mainTop = mainEl ? mainEl.getBoundingClientRect().top : 0;
            var top = headerVisualBottom() - mainTop + 8;
            sidebar.style.setProperty('top', Math.max(0, Math.round(top)) + 'px', 'important');
        }

        function setSidebarPinTop(height) {
            if (!sidebar || sidebar.classList.contains('force-mobile-mode')) {
                return;
            }
            var mainEl = pageMain();
            var mainTop = mainEl ? mainEl.getBoundingClientRect().top : 0;
            var headerTop = header.getBoundingClientRect().top;
            sidebar.style.setProperty('top', Math.max(0, Math.round(headerTop - mainTop + height + 8)) + 'px', 'important');
        }

        function pinProgress() {
            if (!pinAnim.height || !pinAnim.height.effect || typeof pinAnim.height.effect.getComputedTiming !== 'function') {
                return 1;
            }
            var progress = pinAnim.height.effect.getComputedTiming().progress;
            return progress == null ? 1 : progress;
        }

        function headerVisualHeight() {
            if (!pinAnim.entryMotion) {
                return header.getBoundingClientRect().height;
            }
            var progress = pinProgress();
            return pinAnim.visualFrom + (pinAnim.visualTo - pinAnim.visualFrom) * progress;
        }

        function headerVisualBottom() {
            var rect = header.getBoundingClientRect();
            if (!pinAnim.entryMotion) {
                return rect.bottom;
            }
            return rect.top + headerVisualHeight();
        }

        function syncEntryDivider() {
            if (!header.classList.contains('is-entry-header-pinning')) {
                header.classList.remove('is-entry-divider-pending');
                return;
            }
            // Collapse already hides the divider. On expand the divider
            // comes back as soon as is-collapsed drops, while the clip
            // edge and ::after line are still sitting on that same row.
            if (collapsed) {
                header.classList.add('is-entry-divider-pending');
                return;
            }
            var toolbar = header.querySelector('.page-header__toolbar');
            if (!toolbar) {
                header.classList.remove('is-entry-divider-pending');
                return;
            }
            var dividerTop = toolbar.getBoundingClientRect().top;
            header.classList.toggle(
                'is-entry-divider-pending',
                headerVisualBottom() < dividerTop + 2
            );
        }

        function stopPinChromeLoop() {
            if (pinAnim.chromeFrame) {
                window.cancelAnimationFrame(pinAnim.chromeFrame);
                pinAnim.chromeFrame = 0;
            }
        }

        function startPinChromeLoop() {
            stopPinChromeLoop();
            function tick() {
                pinAnim.chromeFrame = 0;
                if (!header.classList.contains('is-header-pinning')) {
                    return;
                }
                if (pinAnim.entryMotion) {
                    scheduleFormClip();
                    syncEntryDivider();
                }
                syncCollapseSpacer();
                header.dispatchEvent(new CustomEvent('pageHeaderPinFrame', { bubbles: true }));
                pinAnim.chromeFrame = window.requestAnimationFrame(tick);
            }
            pinAnim.chromeFrame = window.requestAnimationFrame(tick);
        }

        function measureCollapsedHeight() {
            var cachedCollapsed = parseFloat(header.dataset.collapsedHeight || '');
            if (cachedCollapsed > 0) {
                return cachedCollapsed;
            }
            // Measuring the live header would drop the height lock and
            // reflow the matrix. Read the compact height from a clone.
            var clone = header.cloneNode(true);
            clone.setAttribute('aria-hidden', 'true');
            clone.removeAttribute('id');
            Array.prototype.forEach.call(clone.querySelectorAll('[id]'), function (el) {
                el.removeAttribute('id');
            });
            clone.style.position = 'absolute';
            clone.style.visibility = 'hidden';
            clone.style.pointerEvents = 'none';
            clone.style.height = 'auto';
            clone.style.clipPath = 'none';
            clone.style.overflow = 'hidden';
            header.parentNode.appendChild(clone);
            var height = clone.getBoundingClientRect().height;
            clone.remove();
            if (height > 0) {
                header.dataset.collapsedHeight = String(Math.ceil(height));
            }
            return height;
        }

        function playPinAnimation(fromVisual, fromPieces, fromStates, duration, layoutHeight) {
            if (typeof header.animate !== 'function') {
                finishPinAnimation();
                return;
            }

            header.classList.add('is-header-pinning');
            syncPinnedMainClass();
            var heldHeight = header.style.height;
            var toHeight = 0;
            var entryMotion = !!(entryForm && formContent);
            if (collapsed) {
                // Never drop the live height lock to measure. That reflow can
                // erase a short page's overflow and snap the header open again.
                toHeight = measureCollapsedHeight();
            } else if (heldHeight && entryForm) {
                toHeight = measureCollapsedHeight();
            } else {
                header.style.height = '';
                toHeight = header.getBoundingClientRect().height;
                header.style.height = heldHeight;
            }
            if (!(fromVisual > 0) || !(toHeight > 0) || Math.abs(fromVisual - toHeight) < 1) {
                finishPinAnimation();
                return;
            }

            var lastPieces = pinPieces();
            var lastByEl = [];
            for (var i = 0; i < lastPieces.length; i += 1) {
                lastByEl.push({ el: lastPieces[i], state: readPieceState(lastPieces[i]) });
            }

            var layout = layoutHeight > 0 ? layoutHeight : Math.max(fromVisual, toHeight);
            if (entryMotion && !collapsed) {
                header.style.height = '';
                layout = header.getBoundingClientRect().height;
            }
            pinAnim.entryMotion = entryMotion;
            pinAnim.visualFrom = fromVisual;
            pinAnim.visualTo = toHeight;
            pinAnim.layoutHeight = layout;

            if (entryMotion) {
                // Keep the entry-form layout height steady. Animating header
                // height reflows the matrix on every frame and drops frames.
                header.style.height = layout + 'px';
                header.style.overflow = 'hidden';
                header.classList.add('is-entry-header-pinning');
                if (!collapsed) {
                    header.classList.add('is-entry-divider-pending');
                }
                if (entryForm) {
                    entryForm.classList.add('is-entry-header-shifting');
                }
                header.style.clipPath = 'inset(0 0 ' + Math.max(0, layout - fromVisual) + 'px 0)';
                setEntryShift(fromVisual - layout);
            } else {
                header.style.height = fromVisual + 'px';
            }

            pinAnim.flips = [];
            for (var p = 0; p < fromPieces.length; p += 1) {
                var piece = fromPieces[p];
                var first = fromStates[p];
                var last = null;
                for (var j = 0; j < lastByEl.length; j += 1) {
                    if (lastByEl[j].el === piece) {
                        last = lastByEl[j].state;
                        break;
                    }
                }
                if (!first || !last || !(last.rect.width > 0) || !(last.rect.height > 0)) {
                    continue;
                }
                var fromAnchor = pieceAnchor(first);
                var toAnchor = pieceAnchor(last);
                var dx = fromAnchor.x - toAnchor.x;
                var dy = fromAnchor.y - toAnchor.y;
                var scale = 1;
                if (!first.action && first.lines === last.lines && first.fontSize > 0 && last.fontSize > 0) {
                    scale = first.fontSize / last.fontSize;
                }
                if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5 && Math.abs(scale - 1) < 0.01) {
                    continue;
                }
                var origin = first.action ? 'center center' : (isRtl() ? 'right top' : 'left top');
                piece.style.transformOrigin = origin;
                pinAnim.flipPieces.push(piece);
                pinAnim.flips.push(piece.animate(
                    [
                        { transform: 'translate(' + dx + 'px, ' + dy + 'px) scale(' + scale + ')' },
                        { transform: 'translate(0, 0) scale(1)' }
                    ],
                    { duration: duration, easing: PIN_EASE }
                ));
            }

            if (entryMotion) {
                var clipFrom = 'inset(0 0 ' + Math.max(0, layout - fromVisual) + 'px 0)';
                var clipTo = 'inset(0 0 ' + Math.max(0, layout - toHeight) + 'px 0)';
                var shiftFrom = 'translateY(' + (fromVisual - layout) + 'px)';
                var shiftTo = 'translateY(' + (toHeight - layout) + 'px)';
                pinAnim.height = header.animate(
                    [
                        { clipPath: clipFrom },
                        { clipPath: clipTo }
                    ],
                    { duration: duration, easing: PIN_EASE, fill: 'forwards' }
                );
                entryShiftTargets().forEach(function (el) {
                    pinAnim.flips.push(el.animate(
                        [
                            { transform: shiftFrom },
                            { transform: shiftTo }
                        ],
                        { duration: duration, easing: PIN_EASE, fill: 'forwards' }
                    ));
                });
                try {
                    pinAnim.flips.push(header.animate(
                        [
                            { top: Math.max(0, fromVisual - 1) + 'px' },
                            { top: Math.max(0, toHeight - 1) + 'px' }
                        ],
                        { duration: duration, easing: PIN_EASE, fill: 'forwards', pseudoElement: '::after' }
                    ));
                } catch (e) { /* pseudoElement animation is optional */ }
                setSidebarPinTop(layout);
            } else {
                pinAnim.height = header.animate(
                    [
                        { height: fromVisual + 'px' },
                        { height: toHeight + 'px' }
                    ],
                    { duration: duration, easing: PIN_EASE }
                );
            }
            header.querySelectorAll('.page-header__breadcrumbs, .page-header__prefix').forEach(function (el) {
                pinAnim.flips.push(el.animate(
                    collapsed ? [{ opacity: 1 }, { opacity: 0 }] : [{ opacity: 0 }, { opacity: 1 }],
                    { duration: duration, easing: PIN_EASE }
                ));
            });
            pinAnim.height.onfinish = finishPinAnimation;
            pinAnim.timer = setTimeout(finishPinAnimation, duration + 40);
            syncPinnedHeaderHeight();
            syncCollapseSpacer();
            if (entryMotion) {
                scheduleFormClip();
            }
            startPinChromeLoop();
        }

        function applyCollapsedState(want) {
            collapsed = want;
            header.classList.toggle('is-collapsed', collapsed);
            syncPinnedMainClass();
            header.dispatchEvent(new CustomEvent('pageHeaderCollapse', {
                bubbles: true,
                detail: { collapsed: collapsed }
            }));
            if (!collapsed) {
                closeMenu(false);
            }
        }

        function setCollapsed(next) {
            var want = !!next && isToolbarVisible(header);
            if (want === collapsed) {
                return;
            }

            var duration = collapseDurationMs();
            var canAnimate = duration > 0 && typeof header.animate === 'function' && header.getClientRects().length > 0;
            var fromVisual = 0;
            var layoutHeight = 0;
            var fromPieces = [];
            var fromStates = [];
            if (canAnimate) {
                layoutHeight = pinAnim.layoutHeight > 0
                    ? pinAnim.layoutHeight
                    : header.getBoundingClientRect().height;
                fromVisual = pinAnim.entryMotion ? headerVisualHeight() : header.getBoundingClientRect().height;
                fromPieces = pinPieces();
                fromStates = readPieceStates(fromPieces);
            }
            stopPinAnimation();
            if (want) {
                rememberExpandedHeight(layoutHeight || header.getBoundingClientRect().height);
            }
            if (canAnimate) {
                header.classList.add('is-header-pin-measure');
            }
            if (canAnimate && want && layoutHeight > 0) {
                // Hold the open height so collapse does not reflow the page
                // before the pin animation starts.
                header.style.height = layoutHeight + 'px';
                header.style.overflow = 'hidden';
            }
            applyCollapsedState(want);
            if (canAnimate && !want) {
                header.querySelectorAll('.page-header__breadcrumbs, .page-header__prefix').forEach(function (el) {
                    el.style.opacity = '0';
                });
            }

            if (canAnimate) {
                playPinAnimation(fromVisual, fromPieces, fromStates, duration, layoutHeight);
                header.classList.remove('is-header-pin-measure');
            } else {
                syncPinnedHeaderHeight();
                window.requestAnimationFrame(syncPinnedHeaderHeight);
            }
            syncCollapseSpacer();
            scheduleFormClip();
        }

        function syncPinnedHeaderHeight() {
            var pinning = header.classList.contains('is-header-pinning');
            syncPinnedMainClass();
            if ((!collapsed && !pinning) || !isToolbarVisible(header)) {
                if (!document.querySelector('.fb-toolbar-header.is-collapsed, .fb-toolbar-header.is-header-pinning')) {
                    clearPinnedHeaderHeight();
                }
                return;
            }
            if (pinning) {
                return;
            }
            var height = Math.ceil(headerVisualHeight());
            if (height > 0) {
                header.dataset.collapsedHeight = String(height);
                writePinnedHeaderHeight(height);
            }
            syncCollapseSpacer();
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
            syncCollapsibleHeaderClasses(enabled);
            syncPinnedMainClass();
            if (menu && !menu.id) {
                menu.id = 'page-header-actions-menu';
            }
            if (toggle && menu && menu.id) {
                toggle.setAttribute('aria-controls', menu.id);
            }
            if (!enabled) {
                stopPinAnimation();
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

        function resyncCollapseObserver() {
            if (!observer || sentinel.hidden) {
                return;
            }
            if (typeof observer.unobserve === 'function') {
                observer.unobserve(sentinel);
            }
            observer.observe(sentinel);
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
            syncCollapseSpacer();
            syncSidebarToHeader();
            scheduleFormClip();
        }

        document.addEventListener('scroll', function (event) {
            if (event.target.contains(header)) {
                syncSidebarToHeader();
                scheduleFormClip();
            }
        }, { capture: true, passive: true });
        if (typeof ResizeObserver === 'function') {
            var sizeObserver = new ResizeObserver(function () {
                var width = header.getBoundingClientRect().width;
                if (lastHeaderWidth && Math.abs(width - lastHeaderWidth) > 0.5) {
                    delete header.dataset.collapsedHeight;
                }
                lastHeaderWidth = width;
                syncPinnedHeaderHeight();
                syncCollapseSpacer();
                syncSidebarToHeader();
                scheduleFormClip();
            });
            sizeObserver.observe(header);
            if (formContent) {
                sizeObserver.observe(formContent);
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
            syncCollapseSpacer();
            syncSidebarToHeader();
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

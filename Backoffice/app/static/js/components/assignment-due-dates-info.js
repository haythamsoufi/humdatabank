/**
 * Keep the reporting-calendar tooltip inside the viewport.
 */
(function () {
    'use strict';

    const PAD = 12;

    function tooltipOf(info) {
        return info.querySelector(':scope > .assignment-due-dates-info-tooltip');
    }

    function reset(tip) {
        tip.style.insetInlineStart = '';
        tip.style.left = '';
        tip.style.right = '';
    }

    function place(info) {
        const tip = tooltipOf(info);
        if (!tip) return;
        reset(tip);
        const tipRect = tip.getBoundingClientRect();
        if (!tipRect.width) return;
        const infoRect = info.getBoundingClientRect();
        const vw = window.innerWidth;
        let shift = 0;
        if (tipRect.right > vw - PAD) {
            shift -= tipRect.right - (vw - PAD);
        }
        if (tipRect.left + shift < PAD) {
            shift += PAD - (tipRect.left + shift);
        }
        if (!shift) return;
        tip.style.left = (tipRect.left + shift - infoRect.left) + 'px';
        tip.style.right = 'auto';
    }

    function bind(info) {
        if (info.dataset.dueDatesBound === '1') return;
        info.dataset.dueDatesBound = '1';
        const run = function () {
            requestAnimationFrame(function () { place(info); });
        };
        info.addEventListener('mouseenter', run);
        info.addEventListener('focusin', run);
        info.addEventListener('mouseleave', function () {
            const tip = tooltipOf(info);
            if (tip) reset(tip);
        });
        info.addEventListener('focusout', function () {
            const tip = tooltipOf(info);
            if (tip) reset(tip);
        });
    }

    function init() {
        document.querySelectorAll('.assignment-due-dates-info').forEach(bind);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();

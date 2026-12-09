(function () {
    'use strict';

    var MIN_SCALE = 0.4;
    var MAX_SCALE = 3;

    var modal = document.getElementById('dref-how-modal');
    var trigger = document.getElementById('dref-how-open');
    var dialog = modal && window.ModalUtils ? window.ModalUtils.makeModal(modal) : null;
    var scroll = modal ? modal.querySelector('.dref-flow-scroll') : null;
    var zoom = modal ? modal.querySelector('.dref-flow-zoom') : null;
    var flow = modal ? modal.querySelector('.dref-flow') : null;
    var scale = 1;
    var panX = 0;
    var panY = 0;
    var baseWidth = 0;
    var baseHeight = 0;
    var dragging = false;

    function measure() {
        if (!flow) {
            return;
        }
        flow.style.transform = 'none';
        baseWidth = flow.offsetWidth;
        baseHeight = flow.offsetHeight;
    }

    function clampPan() {
        if (!scroll || !baseWidth) {
            return;
        }
        var viewW = scroll.clientWidth;
        var viewH = scroll.clientHeight || baseHeight;
        var keep = 64;
        panX = Math.min(viewW - keep, Math.max(keep - baseWidth * scale, panX));
        panY = Math.min(viewH - keep, Math.max(keep - baseHeight * scale, panY));
    }

    function layout() {
        if (!zoom || !flow || !baseWidth) {
            return;
        }
        scroll.style.height = baseHeight + 'px';
        zoom.style.width = Math.round(baseWidth * scale) + 'px';
        zoom.style.height = Math.round(baseHeight * scale) + 'px';
        zoom.style.transform = 'translate(' + panX + 'px, ' + panY + 'px)';
        flow.style.transform = 'scale(' + scale + ')';
    }

    function resetZoom() {
        scale = 1;
        measure();
        if (scroll) {
            scroll.style.height = baseHeight + 'px';
            panX = Math.max(0, (scroll.clientWidth - baseWidth) / 2);
            panY = 0;
        }
        layout();
    }

    function wheelDelta(event) {
        var amount = event.deltaY;
        if (event.deltaMode === 1) {
            amount *= 16;
        } else if (event.deltaMode === 2) {
            amount *= scroll.clientHeight || 800;
        }
        return amount;
    }

    if (scroll && zoom && flow) {
        scroll.addEventListener('wheel', function (event) {
            var amount = wheelDelta(event);
            if (!amount) {
                return;
            }
            event.preventDefault();
            if (!baseWidth) {
                measure();
            }
            var next = Math.min(MAX_SCALE, Math.max(MIN_SCALE, scale * Math.exp(-amount * 0.0015)));
            if (next === scale || !baseWidth) {
                return;
            }
            var zoomBox = zoom.getBoundingClientRect();
            var viewBox = scroll.getBoundingClientRect();
            var localX = (event.clientX - zoomBox.left) / scale;
            var localY = (event.clientY - zoomBox.top) / scale;
            scale = next;
            panX = (event.clientX - viewBox.left) - localX * scale;
            panY = (event.clientY - viewBox.top) - localY * scale;
            clampPan();
            layout();
        }, { passive: false });

        scroll.addEventListener('pointerdown', function (event) {
            if (event.button !== 0) {
                return;
            }
            if (event.target.closest('a, button, input, textarea, select')) {
                return;
            }
            dragging = true;
            scroll.classList.add('is-dragging');
            scroll.setPointerCapture(event.pointerId);
            scroll.dataset.dragX = String(event.clientX);
            scroll.dataset.dragY = String(event.clientY);
            scroll.dataset.panX = String(panX);
            scroll.dataset.panY = String(panY);
            event.preventDefault();
        });

        scroll.addEventListener('pointermove', function (event) {
            if (!dragging) {
                return;
            }
            panX = Number(scroll.dataset.panX) + (event.clientX - Number(scroll.dataset.dragX));
            panY = Number(scroll.dataset.panY) + (event.clientY - Number(scroll.dataset.dragY));
            clampPan();
            layout();
        });

        function stopDrag() {
            dragging = false;
            scroll.classList.remove('is-dragging');
        }

        scroll.addEventListener('pointerup', stopDrag);
        scroll.addEventListener('pointercancel', stopDrag);
    }

    if (trigger && dialog) {
        trigger.addEventListener('click', function () {
            dialog.openModal();
            resetZoom();
        });
    }
})();

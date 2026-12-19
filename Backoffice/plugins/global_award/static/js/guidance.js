/* Reporting guidance banner on the Global Award entry form. */
(function () {
    function _t(key) {
        return typeof window.t === 'function' ? window.t(key) : key;
    }

    function guidanceUrl() {
        var node = document.getElementById('ga-guidance-url');
        return node ? node.getAttribute('data-url') || '' : '';
    }

    function insertBanner() {
        if (document.getElementById('ga-guidance-banner')) return;
        var url = guidanceUrl();
        if (!url) return;
        var form = document.getElementById('focalDataEntryForm')
            || document.querySelector('.entry-form-container')
            || document.querySelector('main');
        if (!form || !form.parentNode) return;

        var banner = document.createElement('div');
        banner.id = 'ga-guidance-banner';
        banner.className = 'ga-guidance-banner';
        banner.setAttribute('role', 'status');

        var text = document.createElement('p');
        text.className = 'ga-guidance-banner__text';
        var title = document.createElement('strong');
        title.textContent = _t('Reporting guidance');
        text.appendChild(title);
        text.appendChild(document.createTextNode(' — ' + _t(
            'Read how to complete this form, including unique counts, monthly estimates, survey options and item types.'
        ) + ' '));

        var link = document.createElement('a');
        link.href = url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.textContent = _t('Open data guidance');
        text.appendChild(link);
        banner.appendChild(text);

        var dismiss = document.createElement('button');
        dismiss.type = 'button';
        dismiss.className = 'ga-guidance-banner__dismiss';
        dismiss.setAttribute('aria-label', _t('Dismiss notice'));
        dismiss.textContent = '×';
        dismiss.addEventListener('click', function () {
            banner.remove();
        });
        banner.appendChild(dismiss);

        form.parentNode.insertBefore(banner, form);
    }

    function paintUnitCostColumnTotals() {
        // Core sums every numeric column. A unit cost is not a quantity, so the
        // Total row leaves that cell blank.
        document.querySelectorAll('.matrix-container').forEach(function (container) {
            var parsed;
            try {
                parsed = JSON.parse(container.getAttribute('data-matrix-config') || '{}');
            } catch (error) {
                return;
            }
            var config = parsed.matrix_config || parsed;
            var columns = Array.isArray(config.columns) ? config.columns : [];
            var hide = columns.some(function (column) {
                return column && column.name === 'cost_usd' && column.include_in_row_total === false;
            });
            if (!hide) return;
            var total = container.querySelector('.matrix-column-total[data-column="cost_usd"]');
            if (total && total.textContent !== '—') {
                total.textContent = '—';
            }
        });
    }

    function hideUnitCostColumnTotals() {
        // Core writes the summed cost on the same input event, so paint after it.
        paintUnitCostColumnTotals();
        setTimeout(paintUnitCostColumnTotals, 0);
    }

    function boot() {
        insertBanner();
        hideUnitCostColumnTotals();
        document.addEventListener('input', hideUnitCostColumnTotals, true);
        document.addEventListener('change', hideUnitCostColumnTotals, true);
        if (window.MutationObserver) {
            new MutationObserver(paintUnitCostColumnTotals).observe(document.body, {
                childList: true,
                subtree: true,
                characterData: true
            });
        }
        setTimeout(hideUnitCostColumnTotals, 500);
        setTimeout(hideUnitCostColumnTotals, 1500);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }
})();

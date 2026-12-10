/* Deadlines tab of the NSD programme page: filters over the server-rendered rows, and the "sent" marks. */
(function () {
    'use strict';

function start(root) {
    if (!root || root.getAttribute('data-started')) return;
    root.setAttribute('data-started', '1');

    var today = root.getAttribute('data-today');
    var canMark = root.getAttribute('data-can-mark') === 'true';
    var rows = Array.prototype.slice.call(root.querySelectorAll('tr[data-row]'));
    var state = { fund: null, status: 'open', from: '', to: '', pm: '', chips: {} };

    function iso(d) {
        var m = String(d.getMonth() + 1).padStart(2, '0');
        var day = String(d.getDate()).padStart(2, '0');
        return d.getFullYear() + '-' + m + '-' + day;
    }

    function shift(code) {
        var d = new Date(today + 'T00:00:00');
        var match = /^([+-]?)(\d+)([wm]?)$/.exec(code);
        if (!match) return iso(d);
        var sign = match[1] === '-' ? -1 : 1;
        var n = sign * parseInt(match[2], 10);
        if (match[3] === 'w') d.setDate(d.getDate() + 7 * n);
        else if (match[3] === 'm') d.setMonth(d.getMonth() + n);
        else d.setDate(d.getDate() + n);
        return iso(d);
    }

    var fundButtons = root.querySelectorAll('[data-fund]:not(tr)');
    if (fundButtons.length) state.fund = fundButtons[0].getAttribute('data-fund');
    state.from = shift('-1m');
    state.to = shift('+1m');

    var fromInput = root.querySelector('[data-filter="from"]');
    var toInput = root.querySelector('[data-filter="to"]');

    function matches(tr) {
        var d = tr.dataset;
        if (state.fund && d.fund !== state.fund) return false;
        if (state.status === 'open' && d.open !== '1') return false;
        if (state.from && d.due < state.from) return false;
        if (state.to && d.due > state.to) return false;
        if (state.pm && d.pm !== state.pm) return false;
        var submitted = d.progress === 'submitted';
        var c = state.chips;
        if (c.mail_sent && !d.mail) return false;
        if (c.mail_not_sent && d.mail) return false;
        if (c.mail_overdue && !(!submitted && !d.mail && d.mailDue < today)) return false;
        if (c.report_overdue && d.reportOverdue !== '1') return false;
        if (c.followup_overdue && !(!submitted && d.mail && !d.followup && d.followupDue && d.followupDue < today)) return false;
        return true;
    }

    function paint() {
        var shown = 0;
        rows.forEach(function (tr) {
            var ok = matches(tr);
            tr.hidden = !ok;
            if (ok) shown += 1;
        });
        root.querySelector('[data-count]').textContent = shown;
        root.querySelectorAll('[data-fund]:not(tr)').forEach(function (b) {
            b.classList.toggle('is-active', b.getAttribute('data-fund') === state.fund);
        });
        root.querySelectorAll('[data-chip]').forEach(function (b) {
            b.classList.toggle('is-active', !!state.chips[b.getAttribute('data-chip')]);
        });
        root.querySelectorAll('[data-from]').forEach(function (b) {
            b.classList.toggle('is-active', shift(b.getAttribute('data-from')) === state.from);
        });
        root.querySelectorAll('[data-to]').forEach(function (b) {
            b.classList.toggle('is-active', shift(b.getAttribute('data-to')) === state.to);
        });
        fromInput.value = state.from;
        toInput.value = state.to;
    }

    root.addEventListener('click', function (e) {
        var t = e.target.closest('button');
        if (!t || !root.contains(t)) return;
        if (t.hasAttribute('data-fund')) { state.fund = t.getAttribute('data-fund'); paint(); }
        else if (t.hasAttribute('data-chip')) {
            var key = t.getAttribute('data-chip');
            state.chips[key] = !state.chips[key];
            if (key === 'mail_sent' && state.chips[key]) state.chips.mail_not_sent = false;
            if (key === 'mail_not_sent' && state.chips[key]) state.chips.mail_sent = false;
            paint();
        } else if (t.hasAttribute('data-from')) { state.from = shift(t.getAttribute('data-from')); paint(); }
        else if (t.hasAttribute('data-to')) { state.to = shift(t.getAttribute('data-to')); paint(); }
        else if (t.hasAttribute('data-reset')) {
            state.status = 'open'; state.pm = ''; state.chips = {};
            state.from = shift('-1m'); state.to = shift('+1m');
            root.querySelector('[data-filter="status"]').value = 'open';
            root.querySelector('[data-filter="pm"]').value = '';
            paint();
        } else if (t.hasAttribute('data-mark')) {
            if (canMark) mark(t.closest('tr'), t.getAttribute('data-mark'), today);
        } else if (t.hasAttribute('data-undo')) {
            if (canMark && window.confirm(root.getAttribute('data-confirm-undo') || '')) {
                mark(t.closest('tr'), t.getAttribute('data-undo'), null);
            }
        }
    });

    root.addEventListener('change', function (e) {
        var f = e.target.getAttribute && e.target.getAttribute('data-filter');
        if (!f) return;
        if (f === 'status') state.status = e.target.value;
        else if (f === 'pm') state.pm = e.target.value.toLowerCase();
        else if (f === 'from') state.from = e.target.value;
        else if (f === 'to') state.to = e.target.value;
        paint();
    });

    function csrf() {
        var meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.getAttribute('content') : '';
    }

    function fmt(isoDate) {
        return isoDate ? isoDate.slice(8, 10) + '/' + isoDate.slice(5, 7) + '/' + isoDate.slice(0, 4) : '';
    }

    function mark(tr, field, value) {
        fetch(root.getAttribute('data-mark-url'), {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
            body: JSON.stringify({ aes_id: parseInt(tr.getAttribute('data-aes'), 10), field: field, value: value })
        }).then(function (r) { return r.ok ? r.json() : Promise.reject(r); }).then(function () {
            // reload the tab's rows from the server so the follow-up dates stay right
            window.location.reload();
        }).catch(function () {
            window.alert(root.getAttribute('data-error-save') || 'Could not save the mark.');
        });
    }

    paint();
}

    // The tab is loaded when it is first opened (programme page); start then, or now if it is already there.
    document.addEventListener('portfolio:tab-loaded', function (e) {
        start(e.detail && e.detail.panel ? e.detail.panel.querySelector('[data-nsd-deadlines]') : null);
    });
    start(document.querySelector('[data-nsd-deadlines]'));
})();

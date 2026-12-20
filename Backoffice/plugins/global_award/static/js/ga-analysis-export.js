/* Global Award presentation (16:9) and A4 PDF report. */
(function (global) {
    'use strict';

    var root = global.GaAnalysis = global.GaAnalysis || {};
    var STAGE = { width: 1280, height: 720 };
    var SLIDE_CHART = { width: 1150, height: 460 };
    var PAGE_CHART = { width: 640, height: 300 };
    var currentDeck = null;
    var currentReport = null;
    var pendingSummary = null;

    function node(tag, className, text) {
        var el = document.createElement(tag);
        if (className) el.className = className;
        if (text != null) el.textContent = text;
        return el;
    }
    function iconButton(className, iconName, label) {
        var btn = node('button', className);
        btn.type = 'button';
        btn.title = label;
        btn.setAttribute('aria-label', label);
        var i = node('i', 'fas ' + iconName);
        i.setAttribute('aria-hidden', 'true');
        btn.appendChild(i);
        return btn;
    }

    function coverBlock(analysis, options) {
        var meta = analysis.meta || {};
        var cover = node('div', 'gai-cover');
        if (options.logoUrl) {
            var logo = node('img', 'gai-cover__logo');
            logo.src = options.logoUrl;
            logo.alt = 'IFRC';
            cover.appendChild(logo);
        }
        cover.appendChild(node('h1', 'gai-cover__title', 'Global Award'));
        cover.appendChild(node('p', 'gai-cover__line', meta.award_label || ''));
        var filterBits = [];
        if (meta.region) filterBits.push(meta.region);
        var allCycles = ((analysis.filters || {}).cycles || []).length;
        if (meta.cycles && meta.cycles.length && meta.cycles.length < allCycles) filterBits.push(meta.cycles.join(', '));
        else if (meta.cycle) filterBits.push(meta.cycle);
        if (filterBits.length) cover.appendChild(node('p', 'gai-cover__line', filterBits.join(' · ')));
        cover.appendChild(node('p', 'gai-cover__lead', (options.ui && options.ui.export_cover_lead) || ''));
        return { type: 'cover', title: 'Global Award', element: cover };
    }

    function kpisBlock(analysis, ui) {
        var title = (ui && ui.kpis) || 'Headline figures';
        var wrap = node('div', 'gai-kpis-block');
        wrap.appendChild(node('h3', 'gai-card__title', title));
        var grid = node('div', 'gai-kpis');
        (analysis.kpis || []).forEach(function (kpi) {
            var card = node('div', 'gai-kpi');
            card.appendChild(node('p', 'gai-kpi__label', kpi.label || ''));
            card.appendChild(node('p', 'gai-kpi__value', kpi.value == null ? '—' : String(kpi.value)));
            if (kpi.meta) card.appendChild(node('p', 'gai-kpi__meta', kpi.meta));
            grid.appendChild(card);
        });
        wrap.appendChild(grid);
        return { type: 'kpis', title: title, element: wrap };
    }

    function calendarBlock(analysis, ui) {
        var title = ui.calendar || 'Reporting calendar';
        var wrap = node('div', 'gai-calendar-block');
        wrap.appendChild(node('h3', 'gai-card__title', title));
        var grid = node('div', 'gai-calendar');
        (analysis.cycles || []).forEach(function (cycle) {
            var card = node('div', 'gai-cycle');
            card.appendChild(node('p', 'gai-cycle__slot', cycle.slot || ''));
            card.appendChild(node('p', 'gai-cycle__meta', (ui.due || 'Country due') + ' ' + (cycle.country_due || '')));
            var total = cycle.total || 0;
            var bar = node('div', 'gai-cycle__bar');
            [['approved', '#6ba543'], ['submitted', '#3d7ea6'], ['progress', '#f39200'], ['pending', '#d1d5db']].forEach(function (pair) {
                var count = cycle[pair[0]] || 0;
                if (!total || !count) return;
                var seg = node('span', 'gai-cycle__seg');
                seg.style.width = (100 * count / total) + '%';
                seg.style.background = pair[1];
                bar.appendChild(seg);
            });
            card.appendChild(bar);
            grid.appendChild(card);
        });
        wrap.appendChild(grid);
        return { type: 'calendar', title: title, element: wrap };
    }

    function chartBlock(spec) {
        var card = node('article', 'gai-card');
        var head = node('div', 'gai-card__text');
        head.appendChild(node('h3', 'gai-card__title', spec.title || ''));
        if (spec.hint) head.appendChild(node('p', 'gai-card__hint', spec.hint));
        card.appendChild(head);
        var plot = node('div', 'gai-chart');
        card.appendChild(plot);
        return { type: 'visual', id: spec.id, title: spec.title, spec: spec, element: card, plot: plot, section: spec.section };
    }

    var TABLE_COL_WIDTH = {
        code: '9%',
        label: '18%',
        section: '13%',
        countries: '12%',
        target: '10%',
        actual: '12%',
        detail: '14%',
        countries_reported: '12%',
        country: '18%',
        region: '16%',
        in_scope: '11%',
        reported: '13%',
        latest_slot: '11%',
        latest_status: '14%',
        cycles_submitted: '17%',
        cycle: '10%',
        indicator: '36%',
        slice: '16%',
        figures: '20%'
    };

    function tableBlock(table) {
        if (!table || !(table.rows || []).length) return null;
        var wrap = node('div', 'gai-table-wrap');
        wrap.appendChild(node('h3', 'gai-card__title', table.title || ''));
        var el = node('table', 'gai-table');
        var cols = table.columns || [];
        var group = node('colgroup');
        cols.forEach(function (col) {
            var colEl = node('col');
            if (TABLE_COL_WIDTH[col.key]) colEl.style.width = TABLE_COL_WIDTH[col.key];
            group.appendChild(colEl);
        });
        el.appendChild(group);
        var thead = node('thead');
        var tr = node('tr');
        cols.forEach(function (col) {
            tr.appendChild(node('th', '', col.label || col.key));
        });
        thead.appendChild(tr);
        el.appendChild(thead);
        var tbody = node('tbody');
        table.rows.forEach(function (row) {
            var line = node('tr');
            (table.columns || []).forEach(function (col) {
                line.appendChild(node('td', '', row[col.key] == null ? '—' : String(row[col.key])));
            });
            tbody.appendChild(line);
        });
        el.appendChild(tbody);
        wrap.appendChild(el);
        return { type: 'table', title: table.title, element: wrap };
    }

    function tableBlocks(table, maxRows, continued) {
        if (!table || !(table.rows || []).length) return [];
        var rows = table.rows;
        var size = maxRows > 0 ? maxRows : rows.length;
        var blocks = [];
        for (var start = 0; start < rows.length; start += size) {
            var title = table.title || '';
            if (start) title = title + ' (' + (continued || 'continued') + ')';
            var block = tableBlock({ title: title, columns: table.columns, rows: rows.slice(start, start + size) });
            if (block) blocks.push(block);
        }
        return blocks;
    }

    function sectionHead(title, lead) {
        var head = node('div', 'gai-section-head');
        head.appendChild(node('p', 'gai-section-head__kicker', 'Global Award'));
        head.appendChild(node('h2', 'gai-section-head__title', title));
        if (lead) head.appendChild(node('p', 'gai-section-head__lead', lead));
        return { type: 'section', title: title, element: head };
    }

    function stackBlocks(title, parts, extra) {
        var present = (parts || []).filter(Boolean);
        if (!present.length) return null;
        if (present.length === 1) return present[0];
        var wrap = node('div', 'gai-combo' + (extra ? ' gai-combo--' + extra : ''));
        var plot = null;
        var spec = null;
        var chartSize = null;
        present.forEach(function (part) {
            wrap.appendChild(part.element);
            if (part.plot) {
                plot = part.plot;
                spec = part.spec;
                chartSize = part.chartSize || chartSize;
            }
        });
        return {
            type: 'combo',
            title: title || present[0].title || '',
            element: wrap,
            plot: plot,
            spec: spec,
            chartSize: chartSize,
            section: present[0].section
        };
    }

    function briefingOf(analysis) {
        return (analysis && analysis.briefing) || {};
    }

    function barRow(label, valueText, ratio, tone) {
        var row = node('div', 'gai-meter');
        var head = node('div', 'gai-meter__head');
        head.appendChild(node('span', 'gai-meter__label', label || ''));
        head.appendChild(node('span', 'gai-meter__value', valueText || '—'));
        row.appendChild(head);
        if (ratio != null) {
            var track = node('div', 'gai-meter__track');
            var fill = node('span', 'gai-meter__fill' + (tone ? ' gai-meter__fill--' + tone : ''));
            var width = Math.max(0, Math.min(1, ratio));
            fill.style.width = (width * 100) + '%';
            if (width > 0 && width < 0.02) fill.style.minWidth = '0.35rem';
            track.appendChild(fill);
            row.appendChild(track);
        }
        return row;
    }

    function findingsBlock(analysis, ui) {
        var findings = briefingOf(analysis).findings || [];
        if (!findings.length) return null;
        var wrap = node('div', 'gai-findings');
        wrap.appendChild(node('h3', 'gai-card__title', ui.findings || 'What the figures show'));
        var list = node('ol', 'gai-findings__list');
        findings.forEach(function (text) { list.appendChild(node('li', '', text)); });
        wrap.appendChild(list);
        return { type: 'findings', title: ui.findings || 'What the figures show', element: wrap };
    }

    function reportingBlock(analysis, ui) {
        var reporting = briefingOf(analysis).reporting;
        if (!reporting || !reporting.total) return null;
        var wrap = node('div', 'gai-brief');
        wrap.appendChild(node('h3', 'gai-card__title', (ui.reporting_now || 'Reporting this cycle') + (reporting.slot ? ' · ' + reporting.slot : '')));
        if (reporting.due) wrap.appendChild(node('p', 'gai-card__hint', (ui.due || 'Country due') + ' ' + reporting.due));
        var stats = node('div', 'gai-brief__stats');
        [
            [reporting.in_hand + ' / ' + reporting.total, ui.reports_in || 'Reports in', reporting.share_text],
            [String(reporting.approved || 0), ui.approved || 'Approved', ''],
            [String(reporting.submitted || 0), ui.submitted || 'Submitted', ''],
            [String(reporting.progress || 0), ui.in_progress || 'In progress', ''],
            [String(reporting.pending || 0), ui.not_started || 'Not started', '']
        ].forEach(function (item) {
            var card = node('div', 'gai-brief__stat');
            card.appendChild(node('p', 'gai-brief__value', item[0]));
            card.appendChild(node('p', 'gai-brief__label', item[1]));
            if (item[2]) card.appendChild(node('p', 'gai-brief__meta', item[2]));
            stats.appendChild(card);
        });
        wrap.appendChild(stats);
        wrap.appendChild(barRow(ui.reports_in || 'Reports in', reporting.share_text, reporting.share, reporting.share != null && reporting.share < 0.75 ? 'amber' : 'teal'));
        return { type: 'brief', title: ui.reporting_now || 'Reporting this cycle', element: wrap };
    }

    function attentionBlock(analysis, ui) {
        var rows = briefingOf(analysis).attention || [];
        if (!rows.length) return null;
        var wrap = node('div', 'gai-brief');
        wrap.appendChild(node('h3', 'gai-card__title', ui.attention_title || 'Countries that still need a report'));
        wrap.appendChild(node('p', 'gai-card__hint', ui.attention_hint || 'Not started or still in progress on the latest open cycle.'));
        var grid = node('div', 'gai-attention');
        rows.slice(0, 12).forEach(function (row) {
            var card = node('div', 'gai-attention__card gai-attention__card--' + (row.bucket || 'pending'));
            card.appendChild(node('p', 'gai-attention__country', row.country || ''));
            card.appendChild(node('p', 'gai-attention__meta', (row.region || '') + (row.latest_slot ? ' · ' + row.latest_slot : '')));
            var status = row.bucket === 'pending' ? (ui.not_started || 'Not started') : (ui.in_progress || 'In progress');
            card.appendChild(node('p', 'gai-attention__status', status + ' · ' + (row.reported || 0) + ' / ' + (row.in_scope || 0)));
            grid.appendChild(card);
        });
        wrap.appendChild(grid);
        if (rows.length > 12) {
            wrap.appendChild(node('p', 'gai-card__hint', (ui.and_more || 'and {n} more').replace('{n}', String(rows.length - 12))));
        }
        return { type: 'brief', title: ui.attention_title || 'Countries that still need a report', element: wrap };
    }

    function toneFor(ratio) {
        if (ratio == null) return '';
        if (ratio >= 1) return 'teal';
        if (ratio < 0.5) return 'red';
        return 'amber';
    }

    function outcomesBlock(analysis, ui) {
        var rows = briefingOf(analysis).outcomes || [];
        if (!rows.length) return null;
        var lines = 0;
        var reported = 0;
        var complete = 0;
        rows.forEach(function (row) {
            lines += row.indicators || 0;
            reported += row.with_data || 0;
            if (row.coverage != null && row.coverage >= 1) complete += 1;
        });
        var wrap = node('div', 'gai-brief');
        wrap.appendChild(node('h3', 'gai-card__title', ui.coverage_title || 'Reporting coverage by outcome'));
        wrap.appendChild(node('p', 'gai-card__hint', ui.coverage_hint || 'Share of logframe lines in each outcome that already have a reported value.'));
        var stats = node('div', 'gai-brief__stats gai-brief__stats--compact');
        [
            [reported + ' / ' + lines, ui.coverage_lines || 'Lines reported'],
            [complete + ' / ' + rows.length, ui.coverage_complete || 'Outcomes complete']
        ].forEach(function (item) {
            var card = node('div', 'gai-brief__stat');
            card.appendChild(node('p', 'gai-brief__value', item[0]));
            card.appendChild(node('p', 'gai-brief__label', item[1]));
            stats.appendChild(card);
        });
        wrap.appendChild(stats);
        var grid = node('div', 'gai-outcomes');
        rows.forEach(function (row) {
            var tone = toneFor(row.coverage);
            var card = node('article', 'gai-outcome' + (tone ? ' gai-outcome--' + tone : ''));
            var top = node('div', 'gai-outcome__top');
            top.appendChild(node('p', 'gai-outcome__name', row.name || row.short || ''));
            top.appendChild(node('strong', 'gai-outcome__pct', row.coverage_text || '—'));
            card.appendChild(top);
            card.appendChild(node('span', 'gai-outcome__count', (row.with_data || 0) + ' / ' + (row.indicators || 0)));
            if (row.coverage != null) {
                var track = node('div', 'gai-outcome__track');
                var fill = node('span', 'gai-outcome__fill');
                fill.style.width = (Math.max(0, Math.min(1, row.coverage)) * 100) + '%';
                track.appendChild(fill);
                card.appendChild(track);
            }
            grid.appendChild(card);
        });
        wrap.appendChild(grid);
        return { type: 'brief', title: ui.coverage_title || 'Reporting coverage by outcome', element: wrap };
    }

    function progressBlock(analysis, ui) {
        var rows = (briefingOf(analysis).progress || []).filter(function (row) { return row.pct != null; });
        if (!rows.length) return null;
        rows = rows.slice().sort(function (a, b) { return a.pct - b.pct; }).slice(0, 8);
        var wrap = node('div', 'gai-brief');
        wrap.appendChild(node('h3', 'gai-card__title', ui.progress_title || 'Furthest from target'));
        wrap.appendChild(node('p', 'gai-card__hint', ui.progress_hint || 'Reported figure as a share of the logframe target.'));
        var list = node('div', 'gai-progress-list');
        rows.forEach(function (row) {
            var tone = toneFor(row.pct);
            var item = node('article', 'gai-progress' + (tone ? ' gai-progress--' + tone : ''));
            var top = node('div', 'gai-progress__top');
            top.appendChild(node('p', 'gai-progress__label', row.label || row.short || ''));
            top.appendChild(node('p', 'gai-progress__pct', row.pct_text || '—'));
            item.appendChild(top);
            item.appendChild(node('p', 'gai-progress__meta', (row.actual_text || '—') + ' / ' + (row.target_text || '—')));
            var track = node('div', 'gai-progress__track');
            var fill = node('span', 'gai-progress__fill');
            var width = Math.max(0, Math.min(1, row.pct));
            fill.style.width = (width * 100) + '%';
            if (width > 0 && width < 0.02) fill.style.minWidth = '0.35rem';
            track.appendChild(fill);
            item.appendChild(track);
            list.appendChild(item);
        });
        wrap.appendChild(list);
        return { type: 'brief', title: ui.progress_title || 'Furthest from target', element: wrap };
    }

    function scorecardCard(card) {
        var box = node('article', 'gai-scorecard');
        box.appendChild(node('h4', 'gai-scorecard__title', card.name || card.short || ''));
        (card.rows || []).forEach(function (row) {
            var tone = toneFor(row.pct);
            var item = node('div', 'gai-score-row' + (tone ? ' gai-score-row--' + tone : ''));
            var top = node('div', 'gai-score-row__top');
            top.appendChild(node('p', 'gai-score-row__label', row.label || row.short || ''));
            top.appendChild(node('p', 'gai-score-row__pct', row.pct != null ? (row.pct_text || '—') : (row.actual_text || '—')));
            item.appendChild(top);
            if (row.pct != null && (row.actual_text || row.target_text)) {
                item.appendChild(node('p', 'gai-score-row__meta', (row.actual_text || '—') + ' / ' + (row.target_text || '—')));
            } else if (row.pct == null && row.target_text && row.target_text !== '—') {
                item.appendChild(node('p', 'gai-score-row__meta', (row.actual_text || '—') + ' / ' + row.target_text));
            }
            if (row.pct != null) {
                var track = node('div', 'gai-score-row__track');
                var fill = node('span', 'gai-score-row__fill');
                var width = Math.max(0, Math.min(1, row.pct));
                fill.style.width = (width * 100) + '%';
                if (width > 0 && width < 0.02) fill.style.minWidth = '0.3rem';
                track.appendChild(fill);
                item.appendChild(track);
            }
            box.appendChild(item);
        });
        return box;
    }

    function scorecardBlocks(analysis, ui, options) {
        var cards = briefingOf(analysis).scorecards || [];
        var deck = !!(options && options.deck);
        var maxCards = deck ? 4 : 2;
        var maxStacked = deck ? 7 : 99;
        var blocks = [];
        var batch = [];
        function stackedRows(list) {
            var total = 0;
            for (var i = 0; i < list.length; i += 2) {
                var left = (list[i].rows || []).length;
                var right = list[i + 1] ? (list[i + 1].rows || []).length : 0;
                total += Math.max(left, right);
            }
            return total;
        }
        function flush() {
            if (!batch.length) return;
            var wrap = node('div', 'gai-scorecards');
            wrap.appendChild(node('h3', 'gai-card__title', ui.scorecards || 'Progress by outcome'));
            var grid = node('div', 'gai-scorecards__grid');
            batch.forEach(function (card) { grid.appendChild(scorecardCard(card)); });
            wrap.appendChild(grid);
            blocks.push({ type: 'brief', title: ui.scorecards || 'Progress by outcome', element: wrap });
            batch = [];
        }
        cards.forEach(function (card) {
            if (batch.length && (batch.length >= maxCards || stackedRows(batch.concat([card])) > maxStacked)) flush();
            batch.push(card);
        });
        flush();
        return blocks;
    }

    function countriesBlock(analysis, ui) {
        var rows = analysis.countries || [];
        if (!rows.length) return null;
        var counts = { approved: 0, submitted: 0, progress: 0, pending: 0 };
        rows.forEach(function (row) {
            var status = String(row.latest_status || 'pending');
            if (status === 'approved') counts.approved += 1;
            else if (status === 'submitted') counts.submitted += 1;
            else if (status === 'in_progress' || status === 'sent_for_review' || status === 'requires_revision') counts.progress += 1;
            else counts.pending += 1;
        });
        var wrap = node('div', 'gai-brief');
        wrap.appendChild(node('h3', 'gai-card__title', ui.country_status || 'Latest country reports'));
        wrap.appendChild(node('p', 'gai-card__hint', ui.country_status_hint || 'Status of each country’s latest open cycle.'));
        var stats = node('div', 'gai-brief__stats');
        [
            [counts.approved, ui.approved || 'Approved'],
            [counts.submitted, ui.submitted || 'Submitted'],
            [counts.progress, ui.in_progress || 'In progress'],
            [counts.pending, ui.not_started || 'Not started']
        ].forEach(function (item) {
            var card = node('div', 'gai-brief__stat');
            card.appendChild(node('p', 'gai-brief__value', String(item[0])));
            card.appendChild(node('p', 'gai-brief__label', item[1]));
            stats.appendChild(card);
        });
        wrap.appendChild(stats);
        return { type: 'brief', title: ui.country_status || 'Latest country reports', element: wrap };
    }

    function chartsFor(analysis, section) {
        // Coverage, progress and reporting already have briefing slides.
        var skip = { reporting_by_cycle: 1, logframe_sections: 1, target_vs_actual: 1 };
        return (analysis.charts || []).filter(function (spec) {
            return (spec.section || 'overview') === section && !skip[spec.id];
        });
    }

    function activationsBlock(analysis, ui) {
        var summary = briefingOf(analysis).activations || {};
        var named = summary.named || [];
        if (!summary.countries && !named.length) return null;
        var wrap = node('div', 'gai-brief');
        wrap.appendChild(node('h3', 'gai-card__title', ui.activation_summary || 'Activation split'));
        wrap.appendChild(node('p', 'gai-card__hint', ui.activation_hint || 'Countries that filed cross-cutting figures once per named activation, plus the overall figure.'));
        var stats = node('div', 'gai-brief__stats');
        var card = node('div', 'gai-brief__stat');
        card.appendChild(node('p', 'gai-brief__value', String(summary.countries || 0)));
        card.appendChild(node('p', 'gai-brief__label', ui.activation_countries || 'Countries with a split'));
        stats.appendChild(card);
        named.slice(0, 4).forEach(function (row) {
            var item = node('div', 'gai-brief__stat');
            item.appendChild(node('p', 'gai-brief__value', String(row.countries || 0)));
            item.appendChild(node('p', 'gai-brief__label', row.name || ''));
            stats.appendChild(item);
        });
        wrap.appendChild(stats);
        if (named.length) {
            var max = named.reduce(function (best, row) { return Math.max(best, row.countries || 0); }, 1);
            var list = node('div', 'gai-progress-list gai-progress-list--activations');
            named.forEach(function (row) {
                var item = node('article', 'gai-progress gai-progress--navy');
                var top = node('div', 'gai-progress__top');
                top.appendChild(node('p', 'gai-progress__label', row.name || ''));
                top.appendChild(node('p', 'gai-progress__pct', String(row.countries || 0)));
                item.appendChild(top);
                item.appendChild(node('p', 'gai-progress__meta', (ui.countries || 'Countries')));
                var track = node('div', 'gai-progress__track');
                var fill = node('span', 'gai-progress__fill');
                fill.style.width = (100 * (row.countries || 0) / max) + '%';
                track.appendChild(fill);
                item.appendChild(track);
                list.appendChild(item);
            });
            wrap.appendChild(list);
        }
        return { type: 'brief', title: ui.activation_summary || 'Activation split', element: wrap };
    }

    var AI_SECTIONS = ['overview', 'logframe', 'countries'];

    function aiColumn(title, items, tone) {
        if (!items || !items.length) return null;
        var col = node('div', 'gai-ai__col gai-ai__col--' + tone);
        col.appendChild(node('h4', 'gai-ai__label', title));
        var list = node('ul', 'gai-ai__list');
        items.forEach(function (text) { list.appendChild(node('li', '', text)); });
        col.appendChild(list);
        return col;
    }

    function aiBlock(sectionId, summary, ui) {
        var wrap = node('div', 'gai-ai');
        wrap.appendChild(node('p', 'gai-ai__badge', ui.ai_badge || 'AI-generated summary. Review before sharing.'));
        if (summary.headline) wrap.appendChild(node('h3', 'gai-ai__headline', summary.headline));
        if (summary.summary) wrap.appendChild(node('p', 'gai-ai__summary', summary.summary));
        var cols = node('div', 'gai-ai__cols');
        [
            aiColumn(ui.ai_findings || 'Key findings', summary.findings, 'findings'),
            aiColumn(ui.ai_attention || 'Needs attention', summary.attention, 'attention'),
            aiColumn(ui.ai_next_steps || 'Next steps', summary.next_steps, 'steps')
        ].forEach(function (col) { if (col) cols.appendChild(col); });
        if (cols.children.length) wrap.appendChild(cols);
        return { type: 'ai', title: summary.headline || '', element: wrap, owner: sectionId };
    }

    function csrfToken() {
        var meta = document.querySelector('meta[name="csrf-token"]');
        return (meta && meta.getAttribute('content')) || '';
    }

    function requestSummaries(cfg, analysis, sections, signal) {
        var meta = analysis.meta || {};
        return fetch(cfg.aiUrl, {
            method: 'POST',
            credentials: 'same-origin',
            signal: signal,
            headers: {
                'Content-Type': 'application/json',
                Accept: 'application/json',
                'X-CSRFToken': csrfToken()
            },
            body: JSON.stringify({
                sections: sections,
                filters: { region: meta.region || '', country_id: meta.country_id || null, cycle: meta.cycle || '' }
            })
        }).then(function (response) {
            return response.json().catch(function () { return {}; }).then(function (payload) {
                if (!response.ok || !payload || !payload.summaries) throw new Error('ai summary failed');
                return payload.summaries;
            });
        });
    }

    function buildOutline(analysis, options) {
        var selected = options.selected || [];
        var include = function (id) { return !selected.length || selected.indexOf(id) !== -1; };
        var blocks = [];
        var ui = options.ui || {};
        var deck = !!options.deck;
        function sectionLabel(owner) {
            if (owner === 'overview') return ui.overview || 'Overview';
            if (owner === 'logframe') return ui.logframe || 'Logframe';
            if (owner === 'countries') return ui.countries || 'Countries';
            if (owner === 'activations') return ui.activations || 'Activations';
            return '';
        }
        function add(block, owner) {
            if (!block) return;
            block.owner = owner;
            if (owner && owner !== 'cover') block.section = sectionLabel(owner);
            blocks.push(block);
        }
        if (include('cover')) add(coverBlock(analysis, options), 'cover');
        function addSection(title, lead, owner) {
            add(sectionHead(title, lead), owner);
        }
        if (include('overview')) {
            addSection(ui.overview || 'Overview', analysis.meta && analysis.meta.goal, 'overview');
            add(kpisBlock(analysis, ui), 'overview');
            add(findingsBlock(analysis, ui), 'overview');
            add(stackBlocks(
                ui.reporting_now || 'Reporting this cycle',
                [reportingBlock(analysis, ui), (analysis.cycles || []).length ? calendarBlock(analysis, ui) : null],
                'reporting'
            ), 'overview');
            add(attentionBlock(analysis, ui), 'overview');
            chartsFor(analysis, 'overview').forEach(function (spec) { add(chartBlock(spec), 'overview'); });
        }
        if (include('logframe')) {
            addSection(ui.logframe || 'Logframe', ui.logframe_lead || 'Coverage and progress against country targets.', 'logframe');
            add(outcomesBlock(analysis, ui), 'logframe');
            add(progressBlock(analysis, ui), 'logframe');
            scorecardBlocks(analysis, ui, options).forEach(function (block) { add(block, 'logframe'); });
            chartsFor(analysis, 'logframe').forEach(function (spec) { add(chartBlock(spec), 'logframe'); });
        }
        if (include('countries')) {
            addSection(ui.countries || 'Countries', ui.countries_lead || 'Where the country projects sit, and how far reporting has got.', 'countries');
            var countryCharts = chartsFor(analysis, 'countries').map(function (spec) {
                var block = chartBlock(spec);
                block.chartSize = deck ? { width: 1100, height: 360 } : { width: 640, height: 240 };
                return block;
            });
            add(stackBlocks(ui.country_status || 'Latest country reports', [countriesBlock(analysis, ui)].concat(countryCharts), 'countries'), 'countries');
        }
        if (include('activations')) {
            addSection(ui.activations || 'Activations', ui.activation_hint || '', 'activations');
            add(activationsBlock(analysis, ui), 'activations');
        }
        var continued = ui.export_continued || 'continued';
        var rowLimits = options.tableRows || {};
        function addTables(table, owner, limitKey) {
            tableBlocks(table, rowLimits[limitKey] || 0, continued).forEach(function (block) {
                add(block, owner);
            });
        }
        if (options.includeTables) {
            if (include('countries')) addTables((analysis.tables || {}).countries, 'countries', 'countries');
            if (include('logframe')) addTables((analysis.tables || {}).indicators, 'logframe', 'indicators');
            if (include('activations')) addTables((analysis.tables || {}).activations, 'activations', 'activations');
        }
        // AI summaries (only present when the user asked for them) close each section.
        var ai = options.ai || {};
        AI_SECTIONS.forEach(function (id) {
            if (!ai[id] || !include(id)) return;
            var block = aiBlock(id, ai[id], options.ui || {});
            var last = -1;
            blocks.forEach(function (existing, i) {
                if (existing.owner === id && existing.type !== 'table') last = i;
            });
            if (last === -1) blocks.push(block);
            else blocks.splice(last + 1, 0, block);
        });
        return blocks;
    }

    function exportSections(analysis, ui) {
        var charts = analysis.charts || [];
        return [
            { id: 'cover', label: 'Cover', available: true },
            { id: 'overview', label: ui.overview || 'Overview', available: true },
            { id: 'logframe', label: ui.logframe || 'Logframe', available: charts.some(function (c) { return c.section === 'logframe'; }) },
            { id: 'countries', label: ui.countries || 'Countries', available: !!(analysis.tables && analysis.tables.countries && analysis.tables.countries.rows && analysis.tables.countries.rows.length) },
            { id: 'activations', label: ui.activations || 'Activations', available: !!(
                (analysis.briefing && analysis.briefing.activations && analysis.briefing.activations.countries) ||
                (analysis.tables && analysis.tables.activations && analysis.tables.activations.rows && analysis.tables.activations.rows.length)
            ) }
        ];
    }

    function mountCharts(blocks, size) {
        var charts = [];
        blocks.forEach(function (block) {
            if (!block.plot || !root.charts) return;
            var chart = root.charts.mount(block.plot, block.spec, block.chartSize || size);
            if (chart) charts.push(chart);
        });
        return charts;
    }

    function openDeck(blocks, options) {
        if (currentDeck) currentDeck.close();
        var ui = options.ui || {};
        var overlay = node('div', 'gai-overlay gai-deck');
        overlay.setAttribute('role', 'dialog');
        overlay.setAttribute('aria-modal', 'true');
        overlay.tabIndex = -1;
        var viewport = node('div', 'gai-deck__viewport');
        var stage = node('div', 'gai-deck__stage');
        stage.style.width = STAGE.width + 'px';
        stage.style.height = STAGE.height + 'px';
        var slides = [];
        blocks.forEach(function (block) {
            var slide = node('section', 'gai-slide gai-slide--' + block.type);
            slide.setAttribute('aria-roledescription', 'slide');
            if (block.type !== 'cover' && block.type !== 'section') {
                var head = node('header', 'gai-slide__head');
                if (block.section) head.appendChild(node('p', 'gai-slide__kicker', block.section));
                var title = String(block.title || '').trim();
                var section = String(block.section || '').trim();
                if (title && title.toLowerCase() !== section.toLowerCase()) {
                    head.appendChild(node('h2', 'gai-slide__title', title));
                    Array.prototype.forEach.call(block.element.querySelectorAll('.gai-card__title'), function (el) {
                        var inner = (el.textContent || '').trim();
                        if (inner === title || inner.indexOf(title + ' ·') === 0) el.hidden = true;
                    });
                }
                if (head.children.length) slide.appendChild(head);
            }
            slide.appendChild(block.element);
            stage.appendChild(slide);
            slides.push(slide);
        });
        viewport.appendChild(stage);
        overlay.appendChild(viewport);

        var bar = node('div', 'gai-deck__bar');
        var prev = iconButton('gai-deck__btn', 'fa-chevron-left', ui.export_prev || 'Previous slide');
        var next = iconButton('gai-deck__btn', 'fa-chevron-right', ui.export_next || 'Next slide');
        var counter = node('span', 'gai-deck__counter');
        var nav = node('div', 'gai-deck__nav');
        nav.appendChild(prev);
        nav.appendChild(counter);
        nav.appendChild(next);
        bar.appendChild(nav);
        var tools = node('div', 'gai-deck__tools');
        var full = iconButton('gai-deck__btn', 'fa-expand', ui.export_fullscreen || 'Full screen');
        var closeBtn = iconButton('gai-deck__btn', 'fa-times', ui.close || 'Close');
        if (typeof overlay.requestFullscreen === 'function') tools.appendChild(full);
        tools.appendChild(closeBtn);
        bar.appendChild(tools);
        stage.appendChild(bar);
        var progress = node('div', 'gai-deck__progress');
        var fill = node('span');
        progress.appendChild(fill);
        stage.appendChild(progress);

        document.body.appendChild(overlay);
        document.body.classList.add('gai-locked');
        var charts = mountCharts(blocks, SLIDE_CHART);
        var index = 0;

        function go(to) {
            index = Math.max(0, Math.min(slides.length - 1, to));
            slides.forEach(function (slide, i) {
                slide.classList.toggle('is-active', i === index);
            });
            var dark = slides[index] && (slides[index].classList.contains('gai-slide--cover') || slides[index].classList.contains('gai-slide--section'));
            overlay.classList.toggle('is-on-cover', !!dark);
            counter.textContent = (index + 1) + ' / ' + slides.length;
            prev.disabled = index === 0;
            next.disabled = index === slides.length - 1;
            fill.style.width = ((index + 1) / slides.length * 100) + '%';
        }
        function fit() {
            var w = viewport.clientWidth;
            var h = viewport.clientHeight;
            if (!w || !h) return;
            var scale = Math.min(w / STAGE.width, h / STAGE.height);
            stage.style.transform = 'translate(-50%, -50%) scale(' + scale + ')';
        }
        function onKey(event) {
            if (event.key === 'Escape') { event.preventDefault(); api.close(); }
            if (event.key === 'ArrowRight' || event.key === 'PageDown') { event.preventDefault(); go(index + 1); }
            if (event.key === 'ArrowLeft' || event.key === 'PageUp') { event.preventDefault(); go(index - 1); }
        }
        var chromeTimer = null;
        function setChrome(on) {
            overlay.classList.toggle('is-chrome', !!on);
        }
        function hideChromeSoon(delay) {
            clearTimeout(chromeTimer);
            chromeTimer = setTimeout(function () { setChrome(false); }, delay == null ? 280 : delay);
        }
        function pointerInBottom(event) {
            var box = overlay.getBoundingClientRect();
            return event.clientY >= box.bottom - 96;
        }
        function onPointerMove(event) {
            if (pointerInBottom(event) || bar.contains(event.target)) {
                clearTimeout(chromeTimer);
                setChrome(true);
            } else if (overlay.classList.contains('is-chrome')) {
                hideChromeSoon();
            }
        }
        function onPointerLeave() {
            hideChromeSoon();
        }
        var api = {
            close: function () {
                clearTimeout(chromeTimer);
                document.removeEventListener('keydown', onKey, true);
                overlay.removeEventListener('mousemove', onPointerMove);
                overlay.removeEventListener('mouseleave', onPointerLeave);
                global.removeEventListener('resize', fit);
                charts.forEach(function (chart) { try { chart.destroy(); } catch (e) { /* noop */ } });
                overlay.remove();
                document.body.classList.remove('gai-locked');
                if (currentDeck === api) currentDeck = null;
            }
        };
        prev.addEventListener('click', function () { go(index - 1); });
        next.addEventListener('click', function () { go(index + 1); });
        closeBtn.addEventListener('click', api.close);
        if (full) {
            full.addEventListener('click', function () {
                if (document.fullscreenElement === overlay) document.exitFullscreen();
                else overlay.requestFullscreen();
            });
        }
        document.addEventListener('keydown', onKey, true);
        overlay.addEventListener('mousemove', onPointerMove);
        overlay.addEventListener('mouseleave', onPointerLeave);
        global.addEventListener('resize', fit);
        go(0);
        fit();
        setChrome(true);
        hideChromeSoon(2200);
        currentDeck = api;
        overlay.focus();
        return api;
    }

    function overflows(body) {
        return body.scrollHeight > body.clientHeight + 1;
    }

    function openReport(blocks, options) {
        if (currentReport) currentReport.close();
        var ui = options.ui || {};
        var overlay = node('div', 'gai-overlay gai-report');
        overlay.setAttribute('role', 'dialog');
        overlay.setAttribute('aria-modal', 'true');
        var bar = node('div', 'gai-report__bar');
        var copy = node('div', 'gai-report__copy');
        copy.appendChild(node('div', 'gai-report__title', options.title || 'Global Award'));
        var hint = node('p', 'gai-report__hint', ui.export_cover_lead || '');
        copy.appendChild(hint);
        bar.appendChild(copy);
        var actions = node('div', 'gai-report__actions');
        var printBtn = node('button', 'gai-btn gai-btn--primary', ui.export_print || 'Download PDF');
        printBtn.type = 'button';
        var closeBtn = node('button', 'gai-btn', ui.close || 'Close');
        closeBtn.type = 'button';
        actions.appendChild(printBtn);
        actions.appendChild(closeBtn);
        bar.appendChild(actions);
        overlay.appendChild(bar);
        var frame = node('div', 'gai-report__frame');
        var pagesEl = node('div', 'gai-report__pages');
        frame.appendChild(pagesEl);
        overlay.appendChild(frame);
        document.body.appendChild(overlay);
        document.body.classList.add('gai-locked');

        function newPage(extra) {
            var page = node('div', 'gai-page' + (extra ? ' ' + extra : ''));
            var body = node('div', 'gai-page__body');
            page.appendChild(body);
            if (!extra) {
                var foot = node('footer', 'gai-page__foot');
                foot.appendChild(node('span'));
                foot.appendChild(node('span'));
                page.appendChild(foot);
            }
            pagesEl.appendChild(page);
            return { page: page, body: body };
        }

        var charts = [];
        var cur = null;
        blocks.forEach(function (block) {
            if (block.type === 'cover') {
                var cover = newPage('gai-page--cover');
                cover.body.appendChild(block.element);
                cur = null;
                return;
            }
            if (!cur || (block.type === 'section' && cur.body.children.length)) {
                cur = newPage();
            }
            cur.body.appendChild(block.element);
            if (cur.body.children.length > 1 && overflows(cur.body)) {
                cur.body.removeChild(block.element);
                cur = newPage();
                cur.body.appendChild(block.element);
            }
        });
        charts = mountCharts(blocks, PAGE_CHART);

        var contentPages = Array.prototype.filter.call(pagesEl.children, function (page) {
            return !page.classList.contains('gai-page--cover');
        });
        contentPages.forEach(function (page, i) {
            var spans = page.querySelectorAll('.gai-page__foot span');
            if (spans[0]) spans[0].textContent = options.title || 'Global Award';
            if (spans[1]) spans[1].textContent = (ui.page || 'Page') + ' ' + (i + 1) + ' ' + (ui.of || 'of') + ' ' + contentPages.length;
        });

        function fit() {
            var first = pagesEl.querySelector('.gai-page');
            if (!first) return;
            var natural = first.offsetWidth;
            var avail = overlay.clientWidth - 32;
            if (!natural || avail <= 0) return;
            var scale = Math.min(1, avail / natural);
            pagesEl.style.width = natural + 'px';
            pagesEl.style.transform = 'translateX(-50%) scale(' + scale + ')';
            frame.style.height = Math.ceil(pagesEl.offsetHeight * scale) + 'px';
        }

        function loadScript(src) {
            return new Promise(function (resolve, reject) {
                if (!src) { reject(new Error('missing pdf library')); return; }
                var script = document.createElement('script');
                script.src = src;
                script.async = true;
                if (options.pdf && options.pdf.nonce) script.nonce = options.pdf.nonce;
                script.onload = function () { resolve(); };
                script.onerror = function () { reject(new Error('pdf library failed')); };
                document.head.appendChild(script);
            });
        }
        function ensureLibs() {
            var urls = options.pdf || {};
            var jobs = [];
            if (typeof global.html2canvas !== 'function') jobs.push(loadScript(urls.html2canvas));
            if (!global.jspdf || !global.jspdf.jsPDF) jobs.push(loadScript(urls.jspdf));
            return jobs.length ? Promise.all(jobs) : Promise.resolve();
        }
        function capturePage(pageEl) {
            var host = node('div');
            host.setAttribute('aria-hidden', 'true');
            host.style.cssText = 'position:fixed;left:0;top:0;width:210mm;z-index:-1;pointer-events:none;';
            var clone = pageEl.cloneNode(true);
            host.appendChild(clone);
            document.body.appendChild(host);
            return global.html2canvas(clone, { scale: 2, backgroundColor: '#ffffff', logging: false }).then(function (canvas) {
                host.remove();
                return canvas;
            }, function (error) {
                host.remove();
                throw error;
            });
        }
        function download() {
            printBtn.disabled = true;
            ensureLibs().then(function () {
                var pdf = new global.jspdf.jsPDF({ unit: 'mm', format: 'a4', orientation: 'portrait', compress: true });
                var pages = Array.prototype.slice.call(pagesEl.querySelectorAll('.gai-page'));
                var index = 0;
                function next() {
                    if (index >= pages.length) {
                        pdf.save('Global Award.pdf');
                        return;
                    }
                    var first = index === 0;
                    var pageEl = pages[index];
                    index += 1;
                    return capturePage(pageEl).then(function (canvas) {
                        if (!first) pdf.addPage();
                        var height = 210 * canvas.height / canvas.width;
                        pdf.addImage(canvas.toDataURL('image/jpeg', 0.92), 'JPEG', 0, 0, 210, Math.min(height, 297));
                        return next();
                    });
                }
                return next();
            }).catch(function () {
                hint.textContent = ui.export_pdf_failed || 'Could not create the PDF. Try again.';
            }).then(function () {
                printBtn.disabled = false;
            });
        }

        var api = {
            close: function () {
                global.removeEventListener('resize', fit);
                document.removeEventListener('keydown', onKey, true);
                charts.forEach(function (chart) { try { chart.destroy(); } catch (e) { /* noop */ } });
                overlay.remove();
                document.body.classList.remove('gai-locked');
                if (currentReport === api) currentReport = null;
            }
        };
        function onKey(event) {
            if (event.key === 'Escape') { event.preventDefault(); api.close(); }
        }
        printBtn.addEventListener('click', download);
        closeBtn.addEventListener('click', api.close);
        document.addEventListener('keydown', onKey, true);
        global.addEventListener('resize', fit);
        fit();
        currentReport = api;
        return api;
    }

    function open(button, analysis, cfg) {
        var ui = (cfg && cfg.ui) || {};
        var dialog = document.getElementById('gai-export-dialog');
        var list = document.getElementById('gai-export-list');
        var title = document.getElementById('gai-export-title');
        var go = document.getElementById('gai-export-go');
        var tablesRow = document.getElementById('gai-export-tables-row');
        var tables = document.getElementById('gai-export-tables');
        var empty = document.getElementById('gai-export-empty');
        var form = document.getElementById('gai-export-form');
        if (!dialog || !list || !form) return;
        var mode = button.getAttribute('data-gai-export');
        var entries = exportSections(analysis, ui);
        list.replaceChildren();
        entries.forEach(function (entry) {
            var label = node('label', 'gai-check' + (entry.available ? '' : ' is-disabled'));
            var input = document.createElement('input');
            input.type = 'checkbox';
            input.value = entry.id;
            input.checked = entry.available;
            input.disabled = !entry.available;
            label.appendChild(input);
            label.appendChild(node('span', '', entry.label));
            list.appendChild(label);
        });
        // Cycles to present. The core marks each cycle active, passed or upcoming;
        // active and passed are ticked, unless the tab is already filtered to one.
        var cycleHost = document.getElementById('gai-export-cycles');
        var cycleFields = document.getElementById('gai-export-cycles-fields');
        var cycleList = ((analysis.filters || {}).cycles || []).filter(function (row) { return row && row.slot; });
        var pinned = (analysis.meta && analysis.meta.cycle) || '';
        if (cycleHost) cycleHost.replaceChildren();
        if (cycleFields) cycleFields.hidden = !cycleList.length;
        cycleList.forEach(function (row) {
            if (!cycleHost) return;
            var label = node('label', 'gai-check');
            var input = document.createElement('input');
            input.type = 'checkbox';
            input.value = row.slot;
            input.checked = pinned ? row.slot === pinned : !!row.present;
            label.appendChild(input);
            var phase = ui['cycle_phase_' + row.phase] || row.phase || '';
            var text = node('span', '', row.slot + ' ');
            if (phase) text.appendChild(node('span', 'gai-export__phase', '(' + phase + ')'));
            label.appendChild(text);
            cycleHost.appendChild(label);
        });
        title.textContent = button.textContent.trim();
        go.textContent = button.getAttribute('data-go-label') || '';
        tablesRow.hidden = mode !== 'report';
        if (tables) tables.checked = mode === 'report';
        empty.hidden = true;
        var aiRow = document.getElementById('gai-export-ai-row');
        var aiBox = document.getElementById('gai-export-ai');
        var status = document.getElementById('gai-export-status');
        var goLabel = go.textContent;
        function setStatus(text) {
            if (!status) return;
            status.textContent = text || '';
            status.hidden = !text;
        }
        function setBusy(on) {
            go.disabled = on;
            if (aiBox) aiBox.disabled = on;
            go.textContent = on ? (ui.ai_working || 'Writing AI summaries…') : goLabel;
        }
        // Off every time the dialog opens: nothing is sent to the AI unless it is ticked.
        if (aiRow) aiRow.hidden = !cfg.aiUrl;
        if (aiBox) aiBox.checked = false;
        setBusy(false);
        setStatus('');
        if (!dialog.dataset.gaiAbortBound) {
            dialog.dataset.gaiAbortBound = '1';
            dialog.addEventListener('close', function () {
                if (pendingSummary) {
                    pendingSummary.abort();
                    pendingSummary = null;
                }
            });
        }
        dialog.showModal();
        form.onsubmit = function (event) {
            event.preventDefault();
            if (pendingSummary) return;
            var chosenCycles = cycleHost
                ? Array.prototype.map.call(cycleHost.querySelectorAll('input:checked'), function (box) { return box.value; })
                : [];
            if (cycleList.length && !chosenCycles.length) {
                setStatus(ui.export_no_cycles || 'Select at least one cycle.');
                return;
            }
            setStatus('');
            go.disabled = true;
            dataForCycles(analysis, cfg, cycleList.length ? chosenCycles : null).then(function (loaded) {
                go.disabled = false;
                proceed(loaded);
            }, function () {
                go.disabled = false;
                setStatus(ui.export_failed || 'Could not load the selected cycles. Try again.');
            });

            function proceed(analysis) {
            var selected = Array.prototype.map.call(list.querySelectorAll('input:checked'), function (box) { return box.value; });
            var availableIds = entries.filter(function (entry) { return entry.available; }).map(function (entry) { return entry.id; });
            var scope = selected.length ? selected : availableIds;
            var aiSections = AI_SECTIONS.filter(function (id) {
                return scope.indexOf(id) !== -1 && availableIds.indexOf(id) !== -1;
            });
            var wantAi = !!(cfg.aiUrl && aiBox && aiBox.checked && aiSections.length);

            function finish(summaries) {
                var blocks = buildOutline(analysis, {
                    ui: ui,
                    logoUrl: cfg.logoUrl,
                    selected: selected,
                    includeTables: mode === 'report' && tables && tables.checked,
                    deck: mode === 'present',
                    tableRows: { indicators: 5, countries: 18, activations: 4 },
                    ai: summaries || null
                });
                dialog.close();
                if (!blocks.length) return;
                var options = { ui: ui, logoUrl: cfg.logoUrl, title: 'Global Award', pdf: cfg.pdf };
                if (mode === 'present') openDeck(blocks, options);
                else openReport(blocks, options);
            }

            if (!wantAi) {
                finish(null);
                return;
            }
            var controller = typeof AbortController === 'function' ? new AbortController() : { abort: function () {}, signal: undefined };
            pendingSummary = controller;
            setStatus('');
            setBusy(true);
            requestSummaries(cfg, analysis, aiSections, controller.signal).then(function (summaries) {
                if (pendingSummary !== controller) return;
                pendingSummary = null;
                setBusy(false);
                finish(summaries);
            }, function () {
                if (pendingSummary !== controller) return;
                pendingSummary = null;
                setBusy(false);
                setStatus(ui.ai_failed || 'Could not create the AI summaries. Try again.');
            });
            }
        };
    }

    function sameSlots(a, b) {
        if (a.length !== b.length) return false;
        return a.every(function (slot) { return b.indexOf(slot) !== -1; });
    }

    // The tab data already covers the chosen cycles, or it is fetched again for exactly them.
    function dataForCycles(analysis, cfg, chosen) {
        var loaded = (analysis.meta && analysis.meta.cycles) || [];
        if (!chosen || sameSlots(chosen, loaded)) return Promise.resolve(analysis);
        var meta = analysis.meta || {};
        var params = new URLSearchParams();
        if (meta.region) params.set('region', meta.region);
        if (meta.country_id) params.set('country_id', String(meta.country_id));
        params.set('cycles', chosen.join(','));
        return fetch(cfg.dataUrl + '?' + params.toString(), { credentials: 'same-origin', headers: { Accept: 'application/json' } })
            .then(function (response) {
                if (!response.ok) throw new Error('request failed');
                return response.json();
            })
            .then(function (payload) { return payload.analysis || payload; });
    }

    root.export = { open: open, buildOutline: buildOutline };
})(window);

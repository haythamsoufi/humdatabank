/* UPR Analysis — turns a view "chart" (plugins/upr/analysis/analysis_spec.py) into
 * ApexCharts options. Pure: no DOM and no globals beyond UprAnalysis.format, so
 * the tab, a browser presentation or a chart-to-image export all draw the same
 * chart from the same description. */
(function (global) {
    'use strict';

    var root = global.UprAnalysis = global.UprAnalysis || {};

    var AXIS_TITLE_STYLE = { fontSize: '11px', color: '#6b7280' };
    var MARKER_SIZE = 4;
    var DASH = 5;

    function formatters() {
        return root.format;
    }

    function uniqueAxisIds(series) {
        var ids = [];
        series.forEach(function (s) {
            if (ids.indexOf(s.axis) === -1) ids.push(s.axis);
        });
        return ids;
    }

    function axisOptions(spec, axisId, firstSeriesName) {
        var axis = (spec.axes || {})[axisId] || {};
        var out = {
            seriesName: firstSeriesName,
            labels: { formatter: formatters().formatter(axis.format) }
        };
        if (axis.opposite) out.opposite = true;
        if (axis.min != null) out.min = axis.min;
        if (axis.max != null) out.max = axis.max;
        if (axis.tick_amount != null) out.tickAmount = axis.tick_amount;
        return out;
    }

    // Apex wants one y-axis entry per series: the first series on an axis owns
    // it, the others point at it and stay hidden.
    function yAxes(spec) {
        var series = spec.series || [];
        var ids = uniqueAxisIds(series);
        var owners = {};
        series.forEach(function (s) {
            if (owners[s.axis] == null) owners[s.axis] = s.name;
        });
        if (ids.length <= 1) {
            var single = axisOptions(spec, ids[0], undefined);
            delete single.seriesName;
            return single;
        }
        return series.map(function (s) {
            if (owners[s.axis] === s.name) return axisOptions(spec, s.axis, s.name);
            return { seriesName: owners[s.axis], show: false };
        });
    }

    function kindsOf(series) {
        var kinds = [];
        series.forEach(function (s) {
            if (kinds.indexOf(s.kind) === -1) kinds.push(s.kind);
        });
        return kinds;
    }

    function baseChartType(kinds) {
        if (kinds.length === 1) return kinds[0] === 'column' ? 'bar' : kinds[0];
        return 'line';
    }

    function tooltipFormatter(series, spec) {
        return function (value, opts) {
            var index = opts && opts.seriesIndex != null ? opts.seriesIndex : 0;
            var s = series[index] || {};
            var text = formatters().format(value, s.format);
            // 100% stacks draw shares on the axis; the tooltip keeps the amount and adds the share.
            if (spec && spec.stack_type === '100%' && typeof value === 'number' && opts) {
                var point = opts.dataPointIndex;
                var total = 0;
                series.forEach(function (item) {
                    var n = item.data ? item.data[point] : null;
                    if (typeof n === 'number') total += Math.abs(n);
                });
                if (total) text += ' (' + formatters().pct(Math.abs(value) / total * 100) + ')';
            }
            return text;
        };
    }

    function isPie(spec) {
        if (spec.pie) return true;
        var kinds = kindsOf(spec.series || []);
        return kinds.length === 1 && kinds[0] === 'pie';
    }

    function pieNumber(value) {
        return typeof value === 'number' && !isNaN(value) ? value : 0;
    }

    /** One series whose points are the slices named by ``categories``. */
    function buildPieOptions(spec) {
        var series = spec.series || [];
        var source = series[0] || {};
        var values = (source.data || []).map(pieNumber);
        var labels = spec.categories || [];
        var colors = (spec.colors && spec.colors.length) ? spec.colors : series.map(function (s) { return s.color; });
        var fmt = source.format || 'int';
        var options = {
            chart: { type: 'pie', height: spec.height || 280 },
            series: values,
            labels: labels,
            colors: colors,
            stroke: { width: 2, colors: ['#fff'] },
            grid: { show: false },
            legend: { show: spec.legend !== false, position: 'bottom', fontSize: '12px' },
            dataLabels: {
                enabled: true,
                formatter: function (val) {
                    var n = typeof val === 'number' ? val : parseFloat(val);
                    return formatters().pct(n);
                },
                style: { fontSize: '12px', fontWeight: 600 },
                dropShadow: { enabled: false }
            },
            plotOptions: { pie: { expandOnClick: false } },
            tooltip: {
                shared: false,
                intersect: true,
                y: { formatter: function (value) { return formatters().format(value, fmt); } }
            }
        };
        if (spec.width) options.chart.width = spec.width;
        return options;
    }

    function applyPercentStack(options, spec) {
        if (!spec.stacked || spec.stack_type !== '100%') return;
        options.chart.stackType = '100%';
        var pctFmt = formatters().formatter('pct');
        if (spec.horizontal) {
            options.xaxis.min = 0;
            options.xaxis.max = 100;
            options.xaxis.tickAmount = 4;
            options.xaxis.labels = Object.assign({}, options.xaxis.labels, { formatter: pctFmt });
            return;
        }
        if (options.yaxis && !Array.isArray(options.yaxis)) {
            options.yaxis.min = 0;
            options.yaxis.max = 100;
            options.yaxis.tickAmount = 4;
            options.yaxis.labels = Object.assign({}, options.yaxis.labels, { formatter: pctFmt });
        }
    }

    /** ApexCharts options for one view chart. */
    function buildOptions(spec) {
        if (isPie(spec)) return buildPieOptions(spec);
        var series = spec.series || [];
        var kinds = kindsOf(series);
        var options = {
            chart: { type: baseChartType(kinds), height: spec.height || 300 },
            colors: series.map(function (s) { return s.color; }),
            series: series.map(function (s) {
                var item = { name: s.name, data: s.data };
                if (kinds.length > 1) item.type = s.kind;
                return item;
            }),
            xaxis: { categories: spec.categories || [] },
            yaxis: yAxes(spec),
            tooltip: { y: { formatter: tooltipFormatter(series, spec) } }
        };

        if (spec.stacked) options.chart.stacked = true;
        // A fixed width lets a chart draw inside a scaled stage (slides) or a
        // fixed-size page (A4 report), where measuring the container is unreliable.
        if (spec.width) options.chart.width = spec.width;

        if (series.some(function (s) { return s.kind === 'column'; })) {
            options.plotOptions = {
                bar: { columnWidth: spec.column_width, borderRadius: spec.border_radius }
            };
        }

        // Long names (countries, National Societies) sit on the value axis as
        // columns and collide once the card is only a grid column wide.
        // Horizontal bars keep every name on its own row, inside the card.
        if (spec.horizontal) {
            var valueAxis = ((spec.axes || {}).primary || {});
            var rows = (spec.categories || []).length;
            options.chart.height = Math.max(spec.height || 240, rows * 28 + 48);
            options.plotOptions = options.plotOptions || {};
            options.plotOptions.bar = {
                horizontal: true,
                barHeight: spec.column_width || '60%',
                borderRadius: spec.border_radius
            };
            options.xaxis.labels = { formatter: formatters().formatter(valueAxis.format) };
            options.yaxis = {
                labels: {
                    maxWidth: 220,
                    style: { fontSize: '11px', colors: '#374151' }
                }
            };
        } else if (series.some(function (s) { return s.kind === 'column'; })) {
            options.xaxis.labels = {
                rotate: -40,
                trim: true,
                hideOverlappingLabels: true,
                maxHeight: 72
            };
        }

        if (series.some(function (s) { return s.kind !== 'column'; })) {
            options.stroke = {
                width: series.map(function (s) { return s.kind === 'column' ? 0 : spec.stroke_width; }),
                curve: spec.curve,
                dashArray: series.map(function (s) { return s.dashed ? DASH : 0; })
            };
            options.markers = {
                size: series.map(function (s) { return s.kind === 'column' ? 0 : MARKER_SIZE; })
            };
        }

        if (spec.gradient && series.some(function (s) { return s.kind === 'area'; })) {
            options.fill = {
                type: 'gradient',
                gradient: {
                    shadeIntensity: spec.gradient[0],
                    opacityFrom: spec.gradient[1],
                    opacityTo: spec.gradient[2]
                }
            };
        }

        if (spec.legend === false) options.legend = { show: false };
        if (spec.data_labels) {
            var onShare = spec.stack_type === '100%';
            options.dataLabels = {
                enabled: true,
                formatter: function (val, opts) {
                    if (onShare) {
                        // Apex passes the drawn percent for a 100% stack, which is not the series value.
                        var p = null;
                        var globals = opts && opts.w && opts.w.globals;
                        var percents = globals && globals.seriesPercent;
                        if (percents && opts && percents[opts.seriesIndex]) {
                            p = percents[opts.seriesIndex][opts.dataPointIndex];
                        }
                        if (typeof p !== 'number' && typeof val === 'number') {
                            var point = opts && opts.dataPointIndex;
                            var total = 0;
                            series.forEach(function (item) {
                                var n = item.data ? item.data[point] : null;
                                if (typeof n === 'number') total += Math.abs(n);
                            });
                            if (total) p = Math.abs(val) / total * 100;
                        }
                        if (typeof p !== 'number' || p < 4) return '';
                        return formatters().pct(p);
                    }
                    if (typeof val !== 'number' || isNaN(val) || val === 0) return '';
                    var item = series[(opts && opts.seriesIndex) || 0] || {};
                    return formatters().format(val, item.format || 'int');
                },
                style: {
                    fontSize: onShare ? '10px' : '11px',
                    fontWeight: 700,
                    colors: [onShare ? '#ffffff' : '#1f2937']
                },
                background: { enabled: false },
                dropShadow: { enabled: false }
            };
            if (options.plotOptions && options.plotOptions.bar) {
                options.plotOptions.bar.dataLabels = {
                    position: onShare ? 'center' : 'top',
                    hideOverflowingLabels: !onShare
                };
            }
        }
        if (spec.x_title) options.xaxis.title = { text: spec.x_title, style: AXIS_TITLE_STYLE };
        applyPercentStack(options, spec);
        return options;
    }

    var BASE = {
        chart: {
            fontFamily: 'inherit',
            toolbar: { show: false },
            animations: { enabled: true, easing: 'easeinout', speed: 500 }
        },
        grid: { borderColor: '#eef0f2', strokeDashArray: 3 },
        dataLabels: { enabled: false },
        legend: { position: 'top', horizontalAlign: 'left', fontSize: '12px' },
        tooltip: { shared: true, intersect: false }
    };

    /** Full Apex configuration: house style plus the chart's own options. */
    function withBaseStyle(options) {
        var merged = Object.assign({}, BASE, options);
        merged.chart = Object.assign({}, BASE.chart, options.chart || {});
        merged.tooltip = Object.assign({}, BASE.tooltip, options.tooltip || {});
        return merged;
    }

    /** Draw ``spec`` into ``container``; returns the Apex instance (or null when Apex is missing). */
    function mount(container, spec, settings) {
        var Apex = global.ApexCharts;
        if (!Apex || !container) return null;
        var config = withBaseStyle(buildOptions(spec));
        // Exports draw every chart at once and print them, so skip the entrance animation.
        if (settings && settings.animate === false) config.chart.animations = { enabled: false };
        var chart = new Apex(container, config);
        chart.render();
        return chart;
    }

    /** Mount every ``{host, chart}`` pair a renderer reported; returns the Apex instances. */
    function mountAll(plots, settings) {
        var charts = [];
        (plots || []).forEach(function (plot) {
            var chart = mount(plot.host, plot.chart, settings);
            if (chart) charts.push(chart);
        });
        return charts;
    }

    var FOCUS_COLOR = '#f5333f';

    /**
     * Highlight the chart categories a finding is about (``{categories: [...]}``
     * from the view), replacing any earlier highlight; a falsy ``spec`` clears it.
     */
    function focus(chart, spec) {
        if (!chart || typeof chart.clearAnnotations !== 'function') return;
        chart.clearAnnotations();
        var seen = {};
        ((spec && spec.categories) || []).forEach(function (category) {
            if (seen[category]) return;
            seen[category] = true;
            chart.addXaxisAnnotation({
                x: category,
                borderColor: FOCUS_COLOR,
                borderWidth: 3,
                strokeDashArray: 0,
                opacity: 0.9
            });
        });
    }

    root.charts = { buildOptions: buildOptions, withBaseStyle: withBaseStyle, mount: mount, mountAll: mountAll, focus: focus };
})(typeof window !== 'undefined' ? window : globalThis);

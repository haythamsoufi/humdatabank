function getSecureConfirmMessage(key, fallback = window.t('Are you sure?')) {
    try {
        if (typeof confirmMessages === 'object' && confirmMessages !== null) {
            const message = confirmMessages[key];
            if (typeof message === 'string') {
                // Basic XSS prevention for confirm messages
                return message.replace(/[<>"']/g, function(match) {
                    const htmlEntities = {
                        '<': '&lt;',
                        '>': '&gt;',
                        '"': '&quot;',
                        "'": '&#39;'
                    };
                    return htmlEntities[match];
                });
            }
        }
        console.warn(`Confirm message not found for key: ${key}`);
        return fallback;
    } catch (error) {
        console.error('Error accessing confirm message:', error);
        return fallback;
    }
}

// SECURITY: Sanitize text content before DOM manipulation
function sanitizeTextContent(text) {
    if (typeof text !== 'string') return '';
    // Remove HTML tags and encode dangerous characters
    return text.replace(/<[^>]*>/g, '') // Strip HTML tags
               .replace(/[<>"'&]/g, function(match) {
                   const htmlEntities = {
                       '<': '&lt;',
                       '>': '&gt;',
                       '"': '&quot;',
                       "'": '&#39;',
                       '&': '&amp;'
                   };
                   return htmlEntities[match];
               });
}

const DASHBOARD_CARD_ACTIONS_OVERFLOW_BTN_WIDTH = 40;
const DASHBOARD_CARD_BASE_WIDTH_REM = 22;
const DASHBOARD_CARD_MAX_WIDTH_REM = 26.5;

function dashboardCssRemPx() {
    return parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
}

function resetCurrentAssignmentCardWidths() {
    document.querySelectorAll('#current-assignments-section .dash-assignment-row').forEach((row) => {
        row.style.width = '';
    });
}

function fitCurrentAssignmentCards() {
    const section = document.getElementById('current-assignments-section');
    resetCurrentAssignmentCardWidths();
    if (!section || section.getAttribute('data-assignment-view') !== 'cards') {
        return;
    }
    if (window.matchMedia('(max-width: 767px)').matches) {
        return;
    }

    const wrap = section.querySelector('.dash-assignments tbody');
    if (!wrap) {
        return;
    }

    const rem = dashboardCssRemPx();
    const baseWidth = DASHBOARD_CARD_BASE_WIDTH_REM * rem;
    const maxWidth = Math.min(DASHBOARD_CARD_MAX_WIDTH_REM * rem, wrap.clientWidth);

    section.querySelectorAll('[data-dashboard-card-actions]').forEach((container) => {
        const inline = container.querySelector('.dashboard-card-actions-inline');
        const overflowMenu = container.querySelector('.dashboard-card-actions-overflow-menu');
        const overflowWrap = container.querySelector('.dashboard-card-actions-overflow');
        if (!inline || !overflowMenu) {
            return;
        }
        while (overflowMenu.firstElementChild) {
            inline.appendChild(overflowMenu.firstElementChild);
        }
        if (overflowWrap) {
            overflowWrap.classList.add('hidden');
        }
    });

    section.querySelectorAll('.dash-assignment-row').forEach((row) => {
        const completion = row.querySelector('.dash-assignment-row__completion');
        const actions = row.querySelector('.dash-assignment-row__actions');
        if (!completion || !actions) {
            return;
        }

        const styles = getComputedStyle(row);
        const padding = (parseFloat(styles.paddingLeft) || 0) + (parseFloat(styles.paddingRight) || 0);
        const gap = parseFloat(styles.columnGap) || 0;
        const value = completion.querySelector('.dash-progress__value');
        const track = completion.querySelector('.dash-progress__track');
        const trackMin = track ? (parseFloat(getComputedStyle(track).minWidth) || 0) : 0;
        let labelWidth = 0;
        if (value) {
            const range = document.createRange();
            range.selectNodeContents(value);
            labelWidth = range.getBoundingClientRect().width;
        }
        const completionNeed = Math.ceil(Math.max(labelWidth, trackMin));
        const actionsInner = actions.querySelector('[data-dashboard-card-actions]') || actions;
        const previousWidth = actionsInner.style.width;
        actionsInner.style.width = 'max-content';
        const actionsNeed = Math.ceil(actionsInner.getBoundingClientRect().width);
        actionsInner.style.width = previousWidth;
        const needed = Math.ceil(padding + completionNeed + gap + actionsNeed + 2);
        const current = row.getBoundingClientRect().width;

        if (needed <= current + 1 || maxWidth <= baseWidth + 1) {
            return;
        }

        row.style.width = Math.min(needed, maxWidth) + 'px';
    });
}

function getDashboardStyleId() {
    const root = document.getElementById('dashboard-root') || document.querySelector('.ui-style-root');
    return (root && root.getAttribute('data-ui-style')) || 'legacy';
}

/** Chart / pillar colors: purple only for the legacy preview; otherwise CSS tokens. */
function getDashboardDqAccentColors() {
    const styleId = getDashboardStyleId();
    if (styleId === 'legacy') {
        return {
            solid: 'rgb(124, 58, 237)',
            solidStrong: 'rgb(147, 51, 234)',
            solidSoft: 'rgb(168, 85, 247)',
            fillSoft: 'rgba(124, 58, 237, 0.08)',
            iconDefault: '#6d28d9',
            iconBgDefault: '#f5f3ff',
        };
    }
    const root = document.getElementById('dashboard-root');
    const cs = root ? window.getComputedStyle(root) : null;
    const ring = ((cs && cs.getPropertyValue('--dash-dq-ring')) || '#0d9488').trim();
    const accent = ((cs && cs.getPropertyValue('--dash-dq-accent')) || '#0f3d6e').trim();
    const soft = ((cs && cs.getPropertyValue('--dash-dq-accent-soft')) || '#eef4fa').trim();
    return {
        solid: ring,
        solidStrong: accent,
        solidSoft: ring,
        fillSoft: soft,
        iconDefault: accent,
        iconBgDefault: soft,
    };
}

function closeDashboardCardActionsOverflowMenus(exceptMenu) {
    document.querySelectorAll('.dashboard-card-actions-overflow-menu').forEach((menu) => {
        if (menu === exceptMenu) {
            return;
        }
        menu.classList.add('hidden');
        const toggle = menu.closest('.dashboard-card-actions-overflow')
            ?.querySelector('.dashboard-card-actions-overflow-btn');
        if (toggle) {
            toggle.setAttribute('aria-expanded', 'false');
        }
    });
}

function markDashboardCardActionsLayoutReady(container) {
    container.setAttribute('data-actions-layout-ready', '');
}

function layoutDashboardCardActions(container) {
    const bar = container.querySelector('.dashboard-card-actions-bar');
    const inline = container.querySelector('.dashboard-card-actions-inline');
    const overflowWrap = container.querySelector('.dashboard-card-actions-overflow');
    const overflowMenu = container.querySelector('.dashboard-card-actions-overflow-menu');

    if (!bar || !inline || !overflowWrap || !overflowMenu) {
        markDashboardCardActionsLayoutReady(container);
        return;
    }

    while (overflowMenu.firstElementChild) {
        inline.appendChild(overflowMenu.firstElementChild);
    }
    overflowWrap.classList.add('hidden');
    overflowMenu.classList.add('hidden');
    const overflowBtn = overflowWrap.querySelector('.dashboard-card-actions-overflow-btn');
    if (overflowBtn) {
        overflowBtn.setAttribute('aria-expanded', 'false');
    }

    if (inline.children.length) {
        const primary = container.querySelector('.dashboard-card-actions-primary');
        const needsOverflow = () => {
            const reserved = overflowWrap.classList.contains('hidden')
                ? 0
                : DASHBOARD_CARD_ACTIONS_OVERFLOW_BTN_WIDTH;
            const primaryWidth = primary ? primary.getBoundingClientRect().width : 0;
            const gap = primaryWidth ? 8 : 0;
            const available = Math.max(0, container.clientWidth - primaryWidth - gap);
            return inline.scrollWidth > available - reserved + 1;
        };

        while (needsOverflow() && inline.lastElementChild) {
            overflowMenu.insertBefore(inline.lastElementChild, overflowMenu.firstElementChild);
            overflowWrap.classList.remove('hidden');
        }
    }

    markDashboardCardActionsLayoutReady(container);
}

let dashboardCardActionsOverflowListenersBound = false;

function initializeDashboardCardActionsOverflow() {
    const containers = document.querySelectorAll('[data-dashboard-card-actions]');
    if (!containers.length) {
        return;
    }

    const relayoutAll = () => {
        fitCurrentAssignmentCards();
        containers.forEach((container) => layoutDashboardCardActions(container));
    };

    relayoutAll();

    if (document.fonts && document.fonts.ready) {
        document.fonts.ready.then(relayoutAll).catch(() => {});
    }

    if (typeof ResizeObserver !== 'undefined') {
        const observer = new ResizeObserver(relayoutAll);
        containers.forEach((container) => observer.observe(container));
        const wrap = document.querySelector('#current-assignments-section .dash-assignments-wrap');
        if (wrap) {
            observer.observe(wrap);
        }
    } else {
        window.addEventListener('resize', relayoutAll);
    }

    if (dashboardCardActionsOverflowListenersBound) {
        return;
    }
    dashboardCardActionsOverflowListenersBound = true;

    document.addEventListener('click', (event) => {
        const toggle = event.target.closest('.dashboard-card-actions-overflow-btn');
        if (toggle) {
            event.stopPropagation();
            const wrap = toggle.closest('.dashboard-card-actions-overflow');
            const menu = wrap?.querySelector('.dashboard-card-actions-overflow-menu');
            if (!menu) {
                return;
            }
            const isOpen = !menu.classList.contains('hidden');
            closeDashboardCardActionsOverflowMenus(isOpen ? null : menu);
            if (isOpen) {
                menu.classList.add('hidden');
                toggle.setAttribute('aria-expanded', 'false');
            } else {
                menu.classList.remove('hidden');
                toggle.setAttribute('aria-expanded', 'true');
            }
            return;
        }

        if (!event.target.closest('.dashboard-card-actions-overflow')) {
            closeDashboardCardActionsOverflowMenus();
        }
    });
}

function bootDashboardCardActionsOverflow() {
    initializeDashboardCardActionsOverflow();
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootDashboardCardActionsOverflow);
} else {
    bootDashboardCardActionsOverflow();
}

// Set background colors for profile avatars from data attributes
document.addEventListener('DOMContentLoaded', function() {
    const avatars = document.querySelectorAll('[data-bg-color]');
    avatars.forEach(avatar => {
        const bgColor = avatar.dataset.bgColor;
        if (bgColor) {
            avatar.style.backgroundColor = bgColor;
        }
    });
});

// Function to toggle additional changes visibility
function toggleAdditionalChanges(button, activityIndex) {
    const container = document.querySelector(`.additional-changes-${activityIndex}`);
    const showMoreText = button.querySelector('.show-more-text');
    const showLessText = button.querySelector('.show-less-text');
    const isExpanded = button.getAttribute('aria-expanded') === 'true';

    // Toggle visibility
    container.classList.toggle('hidden');
    showMoreText.classList.toggle('hidden');
    showLessText.classList.toggle('hidden');

    // Update aria-expanded state
    button.setAttribute('aria-expanded', !isExpanded);

    // Smooth scroll to show newly revealed content if expanding
    if (!isExpanded) {
        container.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
}

// Function to render the Completion Rate Line Chart
function renderCompletionRateChart() {
    const ctx = document.getElementById('completionRateChart');

    // Absent on no-access / other dashboard variants
    if (!ctx) {
        return;
    }

    // Fake data for demonstration
    const data = {
        labels: ['Period 1', 'Period 2', 'Period 3', 'Period 4', 'Period 5'], // Example periods
        datasets: [{
            label: window.t('Completion Rate (%)'),
            data: [65, 72, 78, 85, 90], // Example completion rates
            borderColor: 'rgb(59, 130, 246)', // Blue color
            tension: 0.1,
            fill: false
        }]
    };

    new Chart(ctx, {
        type: 'line',
        data: data,
        options: {
            responsive: true,
            maintainAspectRatio: false, // Allow height to be controlled by container
            plugins: {
                title: {
                    display: true,
                    text: getSecureConfirmMessage('completionRateOverTime', window.t('Completion Rate Over Time'))
                },
                legend: {
                    display: false // Hide legend if only one dataset
                }
            },
            scales: {
                y: {
                    beginAtZero: true,
                    max: 100,
                    title: {
                        display: true,
                        text: 'Completion (%)'
                    }
                }
            }
        }
    });
}

// Function to render the Data Quality Bar Chart
function renderDataQualityChart() {
    const ctx = document.getElementById('dataQualityChart');

    // Absent on no-access / other dashboard variants
    if (!ctx) {
        return;
    }

    const dqColors = getDashboardDqAccentColors();
    // Fake data for demonstration
    const data = {
        labels: ['Period 1', 'Period 2', 'Period 3', 'Period 4', 'Period 5'], // Example periods
        datasets: [{
            label: getSecureConfirmMessage('dataQualityIndex', window.t('Data Quality Index')),
            data: [7.5, 8.0, 8.5, 8.8, 9.1], // Example quality scores (out of 10)
            backgroundColor: dqColors.solidSoft,
            borderColor: dqColors.solidStrong,
            borderWidth: 1
        }]
    };

    new Chart(ctx, {
        type: 'bar',
        data: data,
         options: {
            responsive: true,
            maintainAspectRatio: false, // Allow height to be controlled by container
            plugins: {
                title: {
                    display: true,
                    text: getSecureConfirmMessage('dataQualityIndexTrend', window.t('Data Quality Index Trend'))
                },
                 legend: {
                    display: false // Hide legend if only one dataset
                }
            },
            scales: {
                y: {
                    beginAtZero: true,
                    max: 10, // Assuming index is out of 10
                     title: {
                        display: true,
                        text: getSecureConfirmMessage('qualityIndex', window.t('Quality Index'))
                    }
                }
            }
        }
    });
}

function scoreColorClass(pct) {
    if (pct >= 80) return 'text-green-700';
    if (pct >= 50) return 'text-amber-600';
    return 'text-red-600';
}

function scoreHexColor(pct) {
    if (pct >= 80) return '#15803d';
    if (pct >= 50) return '#d97706';
    return '#dc2626';
}

function scoreRingColor(pct) {
    if (pct >= 80) return '#16a34a';
    if (pct >= 50) return '#d97706';
    return '#dc2626';
}

function formatDataQualityOverallPct(pct) {
    return Math.round(Math.max(0, Math.min(100, Number(pct) || 0)));
}

function renderDataQualityScoreRing(pct) {
    const displayPct = formatDataQualityOverallPct(pct);
    const color = scoreRingColor(displayPct);
    const label = `${getSecureConfirmMessage('overallScore', 'Overall score')}: ${displayPct}%`;

    return `
        <div class="dash-dq-ring" style="--dq-pct: ${displayPct}; --dq-color: ${color};" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${displayPct}" aria-label="${label}">
            <span class="dash-dq-ring__value" style="color: ${color}">${displayPct}%</span>
        </div>
    `;
}

const DATA_QUALITY_DETAILS_STORAGE_KEY = 'dataQualityPillarDetailsExpanded';
const DATA_QUALITY_TREND_MODE_STORAGE_KEY = 'dataQualityTrendMode';
const DATA_QUALITY_COMPONENT_STORAGE_PREFIX = 'dataQualityComponentExpanded:';

function isDataQualityPillarDetailsExpanded() {
    try {
        return sessionStorage.getItem(DATA_QUALITY_DETAILS_STORAGE_KEY) === 'true';
    } catch (e) {
        return false;
    }
}

function setDataQualityPillarDetailsExpanded(expanded) {
    try {
        sessionStorage.setItem(DATA_QUALITY_DETAILS_STORAGE_KEY, expanded ? 'true' : 'false');
    } catch (e) {
        /* sessionStorage unavailable */
    }
}

function updateDataQualityDetailsToggleButton(expanded) {
    const btn = document.getElementById('data-quality-pillar-details-toggle');
    if (!btn) return;
    btn.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    btn.classList.toggle('is-expanded', expanded);
    const actionLabel = expanded
        ? getSecureConfirmMessage('pillarBreakdownCollapse', window.t('Hide score breakdown'))
        : getSecureConfirmMessage('pillarBreakdownExpand', window.t('Show score breakdown'));
    btn.setAttribute('aria-label', actionLabel);
}

function getDataQualityTrendMode() {
    try {
        const mode = sessionStorage.getItem(DATA_QUALITY_TREND_MODE_STORAGE_KEY);
        return mode === 'pillars' ? 'pillars' : 'overall';
    } catch (e) {
        return 'overall';
    }
}

function setDataQualityTrendMode(mode) {
    try {
        sessionStorage.setItem(
            DATA_QUALITY_TREND_MODE_STORAGE_KEY,
            mode === 'pillars' ? 'pillars' : 'overall'
        );
    } catch (e) {
        /* sessionStorage unavailable */
    }
}

function setDataQualityTrendToggleUi(mode) {
    const toggle = document.getElementById('data-quality-trend-toggle');
    if (!toggle) return;
    toggle.querySelectorAll('[data-trend-mode]').forEach((btn) => {
        const btnMode = btn.getAttribute('data-trend-mode');
        const active = btnMode === mode;
        btn.classList.toggle('is-active', active);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
}

function applyDataQualityTrendMode(mode) {
    if (!dataQualityTrendData.length) return;
    const resolvedMode = mode || getDataQualityTrendMode();
    renderDataQualityTrendChart(dataQualityTrendData, resolvedMode);
    setDataQualityTrendToggleUi(resolvedMode);
}

function applyDataQualityPillarDetailsVisibility(expanded) {
    document.querySelectorAll('.data-quality-sub-pillars').forEach((el) => {
        el.classList.toggle('is-collapsed', !expanded);
    });
    updateDataQualityDetailsToggleButton(expanded);
}

function dataQualityComponentStorageKey(pillarKey, subPillarKey) {
    return `${DATA_QUALITY_COMPONENT_STORAGE_PREFIX}${pillarKey}:${subPillarKey}`;
}

function isDataQualityComponentExpanded(pillarKey, subPillarKey) {
    try {
        return sessionStorage.getItem(dataQualityComponentStorageKey(pillarKey, subPillarKey)) === 'true';
    } catch (e) {
        return false;
    }
}

function setDataQualityComponentExpanded(pillarKey, subPillarKey, expanded) {
    try {
        sessionStorage.setItem(
            dataQualityComponentStorageKey(pillarKey, subPillarKey),
            expanded ? 'true' : 'false'
        );
    } catch (e) {
        /* sessionStorage unavailable */
    }
}

function subPillarHasComponents(pillarKey, subPillarKey, pillarComponentDetails) {
    const meta = getDataQualityComponentMeta()[pillarKey];
    if (!meta || !meta[subPillarKey]) {
        return false;
    }
    const detail = pillarComponentDetails && pillarComponentDetails[subPillarKey];
    return Boolean(detail && typeof detail === 'object' && Object.keys(detail).length);
}

function dataQualityComponentListId(pillarKey, subPillarKey) {
    return `dq-components-${pillarKey}-${subPillarKey}`;
}

function updateDataQualitySubPillarToggleLabel(btn, expanded) {
    const label = expanded
        ? getSecureConfirmMessage('subPillarComponentsCollapse', window.t('Hide score components'))
        : getSecureConfirmMessage('subPillarComponentsExpand', window.t('Show score components'));
    btn.setAttribute('aria-label', label);
}

function syncDataQualityPillarDetailsToggle() {
    const toggleWrap = document.getElementById('data-quality-details-toggle-wrap');
    const hasSubPillars = document.querySelector('.data-quality-sub-pillars');
    if (!hasSubPillars) {
        if (toggleWrap) toggleWrap.classList.add('is-unavailable');
        return;
    }
    if (toggleWrap) toggleWrap.classList.remove('is-unavailable');
    applyDataQualityPillarDetailsVisibility(isDataQualityPillarDetailsExpanded());
}

function syncDataQualityTrendToggle() {
    applyDataQualityTrendMode(getDataQualityTrendMode());
}

function bindDataQualityPillarDetailsToggle() {
    const btn = document.getElementById('data-quality-pillar-details-toggle');
    if (!btn || btn.dataset.bound === 'true') return;
    btn.dataset.bound = 'true';
    btn.addEventListener('click', () => {
        const nextExpanded = btn.getAttribute('aria-expanded') !== 'true';
        setDataQualityPillarDetailsExpanded(nextExpanded);
        applyDataQualityPillarDetailsVisibility(nextExpanded);
    });
}

function bindDataQualitySubPillarComponentToggles() {
    document.querySelectorAll('.data-quality-sub-pillar__toggle').forEach((btn) => {
        if (btn.dataset.bound === 'true') {
            return;
        }
        btn.dataset.bound = 'true';

        const pillarKey = btn.dataset.pillarKey;
        const subPillarKey = btn.dataset.subPillarKey;
        const listId = btn.getAttribute('aria-controls');
        const list = listId ? document.getElementById(listId) : null;
        const expanded = isDataQualityComponentExpanded(pillarKey, subPillarKey);

        btn.setAttribute('aria-expanded', expanded ? 'true' : 'false');
        btn.classList.toggle('is-expanded', expanded);
        updateDataQualitySubPillarToggleLabel(btn, expanded);
        if (list) {
            list.classList.toggle('is-collapsed', !expanded);
        }

        btn.addEventListener('click', () => {
            const nextExpanded = btn.getAttribute('aria-expanded') !== 'true';
            setDataQualityComponentExpanded(pillarKey, subPillarKey, nextExpanded);
            btn.setAttribute('aria-expanded', nextExpanded ? 'true' : 'false');
            btn.classList.toggle('is-expanded', nextExpanded);
            updateDataQualitySubPillarToggleLabel(btn, nextExpanded);
            if (list) {
                list.classList.toggle('is-collapsed', !nextExpanded);
            }
        });
    });
}

function getDataQualitySubPillarMeta() {
    return {
        documents: [
            { key: 'annual_report', label: getSecureConfirmMessage('subAnnualReport', window.t('Annual Report')), format: 'binary' },
            { key: 'audited_financial_statement', label: getSecureConfirmMessage('subAuditedFinancial', window.t('Audited Financial Statement')), format: 'binary' }
        ],
        reporting: [
            { key: 'governance_structure', label: getSecureConfirmMessage('subGovernance', 'Governance & structure'), format: 'fraction' },
            { key: 'finance_partnership', label: getSecureConfirmMessage('subFinance', 'Finance & partnership'), format: 'fraction' },
            { key: 'people_reached', label: getSecureConfirmMessage('subPeopleReached', window.t('People reached')), format: 'fraction' }
        ],
        disaggregation: [
            { key: 'sex', label: getSecureConfirmMessage('subSex', window.t('Sex disaggregation')), format: 'fraction' },
            { key: 'age', label: getSecureConfirmMessage('subAge', window.t('Age disaggregation')), format: 'fraction' },
            { key: 'disability', label: getSecureConfirmMessage('subDisability', 'Disability'), format: 'fraction' }
        ]
    };
}

function getDataQualityComponentMeta() {
    return {
        reporting: {
            finance_partnership: [
                { key: 'reported_income', label: getSecureConfirmMessage('subReportedIncome', window.t('Reported income')), weight: 35, format: 'binary' },
                { key: 'reported_expenditure', label: getSecureConfirmMessage('subReportedExpenditure', window.t('Reported expenditure')), weight: 35, format: 'binary' },
                { key: 'income_sources', label: getSecureConfirmMessage('subIncomeSources', window.t('Income sources')), weight: 30, format: 'fraction' }
            ]
        },
        disaggregation: {
            disability: [
                { key: 'disaggregated_disability', label: getSecureConfirmMessage('subDisaggregatedDisability', window.t('Disaggregated disability')), weight: 80, format: 'fraction' },
                { key: 'washington_group_questions', label: getSecureConfirmMessage('subWashingtonGroup', window.t('Washington Group questions')), weight: 20, format: 'fraction' }
            ]
        }
    };
}

function formatSubPillarPct(value, format) {
    if (value == null || value === '') {
        return null;
    }
    const n = Number(value);
    if (Number.isNaN(n)) {
        return null;
    }
    if (format === 'binary') {
        return n >= 1 ? 100 : 0;
    }
    return Math.round(n * 1000) / 10;
}

function renderDataQualityComponentRows(pillarKey, subPillarKey, componentDetail) {
    const spec = getDataQualityComponentMeta()[pillarKey];
    const items = spec && spec[subPillarKey];
    if (!items || !componentDetail || typeof componentDetail !== 'object') {
        return '';
    }

    const listId = dataQualityComponentListId(pillarKey, subPillarKey);
    const expanded = isDataQualityComponentExpanded(pillarKey, subPillarKey);
    const collapsedClass = expanded ? '' : ' is-collapsed';
    const weightLabel = getSecureConfirmMessage('weightLabel', 'Weight');
    const rows = items.map((item) => {
        if (componentDetail[item.key] == null) {
            return null;
        }
        const label = sanitizeTextContent(item.label);
        const weightHtml = item.weight != null
            ? `<span class="data-quality-component-row__weight">${weightLabel}: ${item.weight}%</span>`
            : '';

        if (item.format === 'binary') {
            const isPresent = Number(componentDetail[item.key]) >= 1;
            const statusLabel = isPresent
                ? getSecureConfirmMessage('subPillarPresent', 'Present')
                : getSecureConfirmMessage('subPillarMissing', 'Missing');
            return `
                <li class="data-quality-component-row">
                    <div class="data-quality-component-row__label-wrap">
                        <span class="data-quality-component-row__label" title="${label}">${label}</span>
                        ${weightHtml}
                    </div>
                    <span class="data-quality-component-row__status ${isPresent ? 'is-present' : 'is-missing'}"
                          aria-label="${label}: ${statusLabel}">
                        <i class="fas ${isPresent ? 'fa-check-circle' : 'fa-times-circle'}" aria-hidden="true"></i>
                    </span>
                </li>
            `;
        }

        const pct = formatSubPillarPct(componentDetail[item.key], item.format);
        if (pct == null) {
            return null;
        }
        const barWidth = Math.max(0, Math.min(100, pct));
        const scoreColor = scoreHexColor(pct);
        const barColor = scoreHexColor(pct);
        return `
            <li class="data-quality-component-row">
                <div class="data-quality-component-row__label-wrap">
                    <span class="data-quality-component-row__label" title="${label}">${label}</span>
                    ${weightHtml}
                </div>
                <span class="data-quality-component-row__score" style="color: ${scoreColor}">${pct}%</span>
                <div class="data-quality-component-row__bar-track" role="progressbar"
                     aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100"
                     aria-label="${label}">
                    <div class="data-quality-component-row__bar-fill"
                         style="width: ${barWidth}%; background-color: ${barColor};"></div>
                </div>
            </li>
        `;
    }).filter(Boolean);

    if (!rows.length) {
        return '';
    }

    return `<ul id="${listId}" class="data-quality-component-list${collapsedClass}" aria-label="${getSecureConfirmMessage('componentBreakdownLabel', 'Score components')}">${rows.join('')}</ul>`;
}

function renderDataQualitySubPillarLabel(item, pillarKey, hasComponents) {
    if (!hasComponents) {
        return `<span class="data-quality-sub-pillar__label">${sanitizeTextContent(item.label)}</span>`;
    }

    const listId = dataQualityComponentListId(pillarKey, item.key);
    const expanded = isDataQualityComponentExpanded(pillarKey, item.key);
    const actionLabel = expanded
        ? getSecureConfirmMessage('subPillarComponentsCollapse', window.t('Hide score components'))
        : getSecureConfirmMessage('subPillarComponentsExpand', window.t('Show score components'));

    return `
        <button type="button"
                class="data-quality-sub-pillar__toggle${expanded ? ' is-expanded' : ''}"
                data-pillar-key="${pillarKey}"
                data-sub-pillar-key="${sanitizeTextContent(item.key)}"
                aria-expanded="${expanded ? 'true' : 'false'}"
                aria-controls="${listId}"
                aria-label="${actionLabel}">
            <span class="data-quality-sub-pillar__label">${sanitizeTextContent(item.label)}</span>
            <i class="fas fa-chevron-right data-quality-sub-pillar__chevron" aria-hidden="true"></i>
        </button>
    `;
}

function renderDataQualitySubPillars(pillarKey, subDetail, pillarComponentDetails) {
    const spec = getDataQualitySubPillarMeta()[pillarKey];
    if (!spec || !subDetail || typeof subDetail !== 'object') {
        return '';
    }

    const rows = spec
        .map((item) => {
            if (subDetail[item.key] == null) {
                return null;
            }
            const hasComponents = subPillarHasComponents(
                pillarKey,
                item.key,
                pillarComponentDetails
            );
            const componentRowsHtml = hasComponents
                ? renderDataQualityComponentRows(
                    pillarKey,
                    item.key,
                    pillarComponentDetails[item.key]
                )
                : '';
            const labelHtml = renderDataQualitySubPillarLabel(item, pillarKey, hasComponents);
            const expandableClass = hasComponents ? ' data-quality-sub-pillar--expandable' : '';

            if (item.format === 'binary') {
                const isPresent = Number(subDetail[item.key]) >= 1;
                const statusLabel = isPresent
                    ? getSecureConfirmMessage('subPillarPresent', 'Present')
                    : getSecureConfirmMessage('subPillarMissing', 'Missing');
                return `
                    <li class="data-quality-sub-pillar data-quality-sub-pillar--binary${expandableClass}">
                        ${labelHtml}
                        <span class="data-quality-sub-pillar__status ${isPresent ? 'is-present' : 'is-missing'}"
                              aria-label="${sanitizeTextContent(item.label)}: ${statusLabel}">
                            <i class="fas ${isPresent ? 'fa-check-circle' : 'fa-times-circle'}" aria-hidden="true"></i>
                        </span>
                        ${componentRowsHtml}
                    </li>
                `;
            }

            const pct = formatSubPillarPct(subDetail[item.key], item.format);
            if (pct == null) {
                return null;
            }
            const barWidth = Math.max(0, Math.min(100, pct));
            const scoreColor = scoreHexColor(pct);
            const barColor = scoreHexColor(pct);
            return `
                <li class="data-quality-sub-pillar${expandableClass}">
                    ${labelHtml}
                    <span class="data-quality-sub-pillar__score" style="color: ${scoreColor}">${pct}%</span>
                    <div class="data-quality-sub-pillar__bar-track" role="progressbar"
                         aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100"
                         aria-label="${sanitizeTextContent(item.label)}">
                        <div class="data-quality-sub-pillar__bar-fill"
                             style="width: ${barWidth}%; background-color: ${barColor};"></div>
                    </div>
                    ${componentRowsHtml}
                </li>
            `;
        })
        .filter(Boolean);

    if (!rows.length) {
        return '';
    }

    const expanded = isDataQualityPillarDetailsExpanded();
    const collapsedClass = expanded ? '' : ' is-collapsed';

    return `<ul class="data-quality-sub-pillars${collapsedClass}" aria-label="${getSecureConfirmMessage('subPillarsLabel', 'Components')}">
        ${rows.join('')}
    </ul>`;
}

function renderDataQualityPillarCard(key, meta, pillars, weightLabel, subDetail, pillarComponentDetails) {
    const pct = pillars[key];
    const hasScore = pct != null;
    const score = hasScore ? Number(pct) : null;
    const barWidth = hasScore ? Math.max(0, Math.min(100, score)) : 0;
    const scoreColor = hasScore ? scoreHexColor(score) : '#9ca3af';
    const barColor = hasScore ? scoreHexColor(score) : '#d1d5db';
    const dqAccent = getDashboardDqAccentColors();
    const iconColor = meta.color || dqAccent.iconDefault;
    const iconBg = meta.bg || dqAccent.iconBgDefault;
    const subPillarsHtml = renderDataQualitySubPillars(key, subDetail, pillarComponentDetails);

    return `
        <div class="data-quality-pillar-card">
            <div class="dash-pillar-name">
                <i class="fas ${sanitizeTextContent(meta.icon || 'fa-chart-bar')} dash-pillar-icon" aria-hidden="true"></i>
                <div class="dash-pillar-copy">
                    <p class="data-quality-pillar-card__label">${sanitizeTextContent(meta.label)}</p>
                    <p class="data-quality-pillar-card__desc">${sanitizeTextContent(meta.description)}</p>
                </div>
            </div>
            <p class="data-quality-pillar-card__score" style="color: ${scoreColor}">
                ${hasScore ? `${score}%` : '—'}
            </p>
            <div class="dash-pillar-meter">
                <p class="dash-pillar-weight">${sanitizeTextContent(weightLabel)} ${meta.weight}%</p>
                <div class="data-quality-pillar-card__bar-track" role="progressbar"
                     aria-valuemin="0" aria-valuemax="100" aria-valuenow="${hasScore ? barWidth : 0}"
                     aria-label="${sanitizeTextContent(meta.label)}">
                    <div class="data-quality-pillar-card__bar-fill"
                         style="width: ${barWidth}%; background-color: ${barColor};"></div>
                </div>
            </div>
            ${subPillarsHtml}
        </div>
    `;
}

function getDataQualityPillarColors() {
    return {
        documents: { color: '#6366f1', bg: '#eef2ff' },
        reporting: { color: '#0891b2', bg: '#ecfeff' },
        disaggregation: { color: '#059669', bg: '#ecfdf5' },
        timeliness: { color: '#d97706', bg: '#fffbeb' },
        validation_questions: { color: '#db2777', bg: '#fdf2f8' }
    };
}

function getDataQualityPillarMeta() {
    const colors = getDataQualityPillarColors();
    return {
        documents: {
            label: getSecureConfirmMessage('pillarDocuments', 'Documents'),
            weight: 20,
            icon: 'fa-file-alt',
            color: colors.documents.color,
            bg: colors.documents.bg,
            description: getSecureConfirmMessage('pillarDocumentsDesc', window.t('Annual Report and Audited Financial Statement uploads'))
        },
        reporting: {
            label: getSecureConfirmMessage('pillarReporting', 'Reporting'),
            weight: 30,
            icon: 'fa-chart-bar',
            color: colors.reporting.color,
            bg: colors.reporting.bg,
            description: getSecureConfirmMessage('pillarReportingDesc', 'Governance, finance, and people-reached indicators')
        },
        disaggregation: {
            label: getSecureConfirmMessage('pillarDisaggregation', 'Disaggregation'),
            weight: 30,
            icon: 'fa-users',
            color: colors.disaggregation.color,
            bg: colors.disaggregation.bg,
            description: getSecureConfirmMessage('pillarDisaggregationDesc', 'Sex, age, and disability breakdowns where applicable')
        },
        timeliness: {
            label: getSecureConfirmMessage('pillarTimeliness', 'Timeliness'),
            weight: 10,
            icon: 'fa-clock',
            color: colors.timeliness.color,
            bg: colors.timeliness.bg,
            description: getSecureConfirmMessage('pillarTimelinessDesc', window.t('Whether sections were submitted before the cutoff'))
        },
        validation_questions: {
            label: getSecureConfirmMessage('pillarValidationQuestions', window.t('Validation questions')),
            weight: 10,
            icon: 'fa-check-circle',
            color: colors.validation_questions.color,
            bg: colors.validation_questions.bg,
            description: getSecureConfirmMessage('pillarValidationDesc', window.t('Responses to automatic data checks'))
        }
    };
}

function buildDataQualityTrendDatasets(trend, mode, pillarMeta) {
    if (mode === 'pillars') {
        return Object.keys(pillarMeta).map((key) => {
            const lineColor = pillarMeta[key].color || getDashboardDqAccentColors().iconDefault;
            return {
                label: pillarMeta[key].label,
                data: trend.map((entry) => {
                    const pillars = entry.pillars || {};
                    return pillars[key] != null ? Number(pillars[key]) : null;
                }),
                borderColor: lineColor,
                backgroundColor: lineColor,
                pointBackgroundColor: lineColor,
                pointRadius: 3,
                pointHoverRadius: 4,
                tension: 0.25,
                fill: false,
                clip: false
            };
        });
    }

    const latestPct = trend.length
        ? formatDataQualityOverallPct(trend[trend.length - 1].overall_pct)
        : 0;
    const lineColor = scoreRingColor(latestPct);
    return [{
        label: getSecureConfirmMessage('dataQualityIndex', window.t('Data Quality Index')),
        data: trend.map((entry) => formatDataQualityOverallPct(entry.overall_pct)),
        borderColor: lineColor,
        backgroundColor: lineColor,
        pointBackgroundColor: lineColor,
        pointRadius: 4,
        pointHoverRadius: 5,
        tension: 0.25,
        fill: false,
        clip: false
    }];
}

let dataQualityTrendChartInstance = null;
let dataQualityTrendData = [];

function destroyDataQualityTrendChart() {
    if (dataQualityTrendChartInstance) {
        dataQualityTrendChartInstance.destroy();
        dataQualityTrendChartInstance = null;
    }
}

function renderDataQualityTrendChart(trend, mode) {
    const ctx = document.getElementById('dataQualityTrendChart');
    if (!ctx || typeof Chart === 'undefined' || !trend.length) {
        return;
    }

    destroyDataQualityTrendChart();
    const pillarMeta = getDataQualityPillarMeta();
    const datasets = buildDataQualityTrendDatasets(trend, mode, pillarMeta);
    const showLegend = mode === 'pillars';
    const chartWrap = ctx.closest('.data-quality-trend-chart-wrap');
    if (chartWrap) {
        chartWrap.classList.toggle('data-quality-trend-chart-wrap--pillars', showLegend);
    }

    dataQualityTrendChartInstance = new Chart(ctx, {
        type: 'line',
        data: {
            labels: trend.map((entry) => entry.period),
            datasets
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            layout: {
                padding: { top: 16, right: 18, left: 4, bottom: 0 }
            },
            plugins: {
                legend: {
                    display: showLegend,
                    position: 'bottom',
                    labels: {
                        boxWidth: 10,
                        boxHeight: 10,
                        padding: 12,
                        font: { size: 11 }
                    }
                }
            },
            scales: {
                y: {
                    beginAtZero: true,
                    min: 0,
                    max: 100,
                    grace: '4%',
                    ticks: { callback: (value) => `${value}%` }
                }
            }
        },
        plugins: mode === 'overall' ? [{
            id: 'dqLastPointLabel',
            afterDatasetsDraw(chart) {
                const meta = chart.getDatasetMeta(0);
                const last = meta && meta.data && meta.data[meta.data.length - 1];
                const value = chart.data.datasets[0] && chart.data.datasets[0].data.slice(-1)[0];
                if (!last || value == null) return;
                const { ctx } = chart;
                ctx.save();
                ctx.fillStyle = scoreRingColor(value);
                ctx.font = '600 11px sans-serif';
                ctx.textAlign = 'center';
                ctx.fillText(`${value}%`, last.x, last.y - 10);
                ctx.restore();
            }
        }] : []
    });
}

function bindDataQualityTrendToggle() {
    const dashboard = document.getElementById('data-quality-dashboard');
    if (!dashboard || dashboard.dataset.trendToggleBound === 'true') return;
    dashboard.dataset.trendToggleBound = 'true';

    dashboard.addEventListener('click', (event) => {
        const button = event.target.closest('[data-trend-mode]');
        const toggle = document.getElementById('data-quality-trend-toggle');
        if (!button || !toggle || !toggle.contains(button) || button.classList.contains('is-active')) {
            return;
        }
        const mode = button.getAttribute('data-trend-mode');
        if (!mode) return;
        setDataQualityTrendMode(mode);
        applyDataQualityTrendMode(mode);
    });
}

function renderDataQualityTrendSection(trend) {
    if (!trend.length) {
        return `<div class="rounded-lg border border-dashed border-gray-200 bg-gray-50/40 px-4 py-6 text-center text-sm text-gray-500">
            ${getSecureConfirmMessage('noTrendData', 'Not enough history to show a trend yet.')}
        </div>`;
    }

    const trendMode = getDataQualityTrendMode();
    const overallActive = trendMode === 'overall';
    const pillarsActive = trendMode === 'pillars';

    return `<div class="rounded-lg border border-gray-200 bg-gray-50/60 p-4" id="data-quality-trend-section">
        <div class="data-quality-trend-header">
            <h4 class="data-quality-trend-header__title">${getSecureConfirmMessage('scoreTrend', 'Score trend')}</h4>
            <div class="data-quality-trend-toggle" id="data-quality-trend-toggle" role="group" aria-label="${getSecureConfirmMessage('scoreTrend', 'Score trend')}">
                <button type="button"
                        class="data-quality-trend-toggle__btn${overallActive ? ' is-active' : ''}"
                        data-trend-mode="overall"
                        aria-pressed="${overallActive ? 'true' : 'false'}">
                    ${getSecureConfirmMessage('trendOverall', 'Overall')}
                </button>
                <button type="button"
                        class="data-quality-trend-toggle__btn${pillarsActive ? ' is-active' : ''}"
                        data-trend-mode="pillars"
                        aria-pressed="${pillarsActive ? 'true' : 'false'}">
                    ${getSecureConfirmMessage('trendByPillar', 'By pillar')}
                </button>
            </div>
        </div>
        <div class="data-quality-trend-chart-wrap"><canvas id="dataQualityTrendChart" aria-label="${getSecureConfirmMessage('dataQualityIndexTrend', 'Data Quality Index Trend')}"></canvas></div>
    </div>`;
}

function renderDataQualityLoadingSkeleton() {
    return `
        <div class="space-y-4" id="data-quality-loading">
            <div class="data-quality-pillars-grid">
                ${Array.from({ length: 5 }).map(() => `
                    <div class="data-quality-skeleton data-quality-pillar-card" style="min-height: 7.5rem;"></div>
                `).join('')}
            </div>
        </div>
    `;
}

function renderDataQualityPanel(data) {
    const panelContent = document.getElementById('data-quality-panel-content');
    const ringSlot = document.getElementById('data-quality-ring-slot');
    const validationSlot = document.getElementById('data-quality-validation-slot');
    const periodSelect = document.getElementById('data-quality-period-select');
    if (!panelContent || !data) return;

    const pillars = data.pillars || {};
    const subPillars = data.sub_pillars || {};
    const componentDetails = data.component_details || {};
    const val = data.validation_summary || {};
    const pillarMeta = getDataQualityPillarMeta();
    const overallPct = Number(data.overall_pct) || 0;
    const weightLabel = getSecureConfirmMessage('weightLabel', 'Weight');

    if (ringSlot) {
        ringSlot.innerHTML = renderDataQualityScoreRing(overallPct);
    }

    if (periodSelect && data.period_name) {
        periodSelect.value = data.period_name;
    }

    if (validationSlot) {
        if (val.asked) {
            const allAnswered = (val.answered || 0) >= val.asked;
            const validationLabel = `${val.answered || 0}/${val.asked} ${getSecureConfirmMessage('validationAnswered', 'validation questions answered')}`;
            validationSlot.innerHTML = window.StatusLabels
                ? window.StatusLabels.render(validationLabel, allAnswered ? 'success' : 'pending')
                : `<span class="status-label status-label--${allAnswered ? 'success' : 'pending'}">${validationLabel}</span>`;
        } else {
            validationSlot.innerHTML = '';
        }
    }

    const warningsHtml = (data.warnings || []).length
        ? `<div class="mt-4 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">
            ${data.warnings.map((w) => `<p>${sanitizeTextContent(w)}</p>`).join('')}
        </div>`
        : '';

    const pillarCards = Object.keys(pillarMeta).map((key) =>
        renderDataQualityPillarCard(key, pillarMeta[key], pillars, weightLabel, subPillars[key], componentDetails[key])
    ).join('');

    const trend = data.trend || [];
    dataQualityTrendData = trend;
    const trendSection = renderDataQualityTrendSection(trend);
    const trendSlot = document.getElementById('data-quality-trend-slot');

    destroyDataQualityTrendChart();

    panelContent.innerHTML = `
        <div class="data-quality-pillars-grid">
            ${pillarCards}
        </div>
        ${warningsHtml}
    `;
    if (trendSlot) {
        trendSlot.innerHTML = trendSection;
    }

    syncDataQualityPillarDetailsToggle();
    syncDataQualityTrendToggle();
    bindDataQualitySubPillarComponentToggles();
}

async function loadDataQualityScore(templateId, period, entityType, entityId) {
    const panelContent = document.getElementById('data-quality-panel-content');
    const ringSlot = document.getElementById('data-quality-ring-slot');
    const toggleWrap = document.getElementById('data-quality-details-toggle-wrap');
    if (toggleWrap) toggleWrap.classList.add('is-unavailable');
    dataQualityTrendData = [];
    if (panelContent) {
        panelContent.innerHTML = renderDataQualityLoadingSkeleton();
    }
    destroyDataQualityTrendChart();
    if (ringSlot) {
        ringSlot.innerHTML = '<div class="data-quality-skeleton dash-dq-ring" aria-hidden="true"></div>';
    }
    const trendSlot = document.getElementById('data-quality-trend-slot');
    if (trendSlot) {
        trendSlot.innerHTML = '';
    }

    if (!templateId || !period || !entityType || entityId == null || entityId === '') {
        if (panelContent) {
            panelContent.innerHTML = '<p class="text-gray-500 text-sm py-6 text-center">' + window.escapeHtml(window.t('No reporting period available for this template.')) + '</p>';
        }
        return;
    }

    const params = new URLSearchParams({
        entity_type: entityType,
        entity_id: entityId,
        template_id: templateId,
        period: period
    });

    try {
        const resp = await fetch(`/api/v1/dashboard/data-quality?${params.toString()}`, {
            headers: { 'Accept': 'application/json' },
            credentials: 'same-origin'
        });
        const contentType = resp.headers.get('content-type') || '';
        let data = null;
        if (contentType.includes('application/json')) {
            data = await resp.json();
        } else {
            const text = await resp.text();
            console.error('Data quality API returned non-JSON response', resp.status, text.slice(0, 200));
            if (panelContent) {
                panelContent.innerHTML = '<p class="text-red-600 text-sm">' + window.escapeHtml(window.t('Failed to load data quality score. Please refresh or contact support.')) + '</p>';
            }
            if (trendSlot) trendSlot.innerHTML = '';
            return;
        }
        if (!resp.ok) {
            if (panelContent) panelContent.innerHTML = `<p class="text-red-600 text-sm">${sanitizeTextContent(data.error || window.t('Failed to load score'))}</p>`;
            if (trendSlot) trendSlot.innerHTML = '';
            return;
        }
        renderDataQualityPanel(data);
    } catch (err) {
        console.error('Data quality fetch failed', err);
        if (panelContent) {
            panelContent.innerHTML = '<p class="text-red-600 text-sm">' + window.escapeHtml(window.t('Failed to load data quality score. Please refresh or contact support.')) + '</p>';
        }
        if (trendSlot) trendSlot.innerHTML = '';
    }
}

function initDataQualityDashboard() {
    const root = document.getElementById('data-quality-dashboard');
    if (!root) return;

    bindDataQualityPillarDetailsToggle();
    bindDataQualityTrendToggle();

    const entityType = root.dataset.entityType;
    const entityId = root.dataset.entityId;
    const periodSelect = document.getElementById('data-quality-period-select');
    const periodWrap = document.getElementById('data-quality-period-wrap');
    let templates = [];
    try {
        templates = JSON.parse(root.dataset.templates || '[]');
    } catch (e) {
        templates = [];
    }

    const templatesById = {};
    templates.forEach((t) => {
        if (t && t.template_id != null) {
            templatesById[String(t.template_id)] = t;
        }
    });

    function populatePeriodSelect(templateId, preferredPeriod) {
        if (!periodSelect) return;
        const tmpl = templatesById[String(templateId)];
        const periods = (tmpl && Array.isArray(tmpl.periods)) ? tmpl.periods : [];
        const previous = preferredPeriod || periodSelect.value;
        periodSelect.innerHTML = '';
        periods.forEach((period) => {
            const option = document.createElement('option');
            option.value = period;
            option.textContent = period;
            periodSelect.appendChild(option);
        });
        if (previous && periods.includes(previous)) {
            periodSelect.value = previous;
        }
        periodSelect.disabled = periods.length <= 1;
        if (periodWrap) {
            periodWrap.classList.toggle('is-interactive', periods.length > 1);
        }
    }

    function loadActiveScore() {
        const activeTab = root.querySelector('.data-quality-tab[aria-selected="true"]');
        if (!activeTab) return;
        const templateId = activeTab.dataset.templateId;
        const period = periodSelect ? periodSelect.value : '';
        if (templateId && period) {
            loadDataQualityScore(templateId, period, entityType, entityId);
        }
    }

    const tabs = root.querySelectorAll('.data-quality-tab');
    const activate = (tab) => {
        tabs.forEach((t) => {
            const active = t === tab;
            t.setAttribute('aria-selected', active ? 'true' : 'false');
            if (window.AdminUnderlineTabs) {
                window.AdminUnderlineTabs.setStripButtonActive(t, active);
            }
        });
        populatePeriodSelect(tab.dataset.templateId);
        loadActiveScore();
    };

    if (periodSelect) {
        periodSelect.addEventListener('change', loadActiveScore);
    }
    tabs.forEach((tab) => tab.addEventListener('click', () => activate(tab)));
    if (tabs.length) activate(tabs[0]);
}

// Temporarily force cards-only. Set true to restore list view + toggle.
const ASSIGNMENT_LIST_VIEW_ENABLED = false;

function resolvedAssignmentView(view) {
    if (!ASSIGNMENT_LIST_VIEW_ENABLED) return 'cards';
    return view === 'list' ? 'list' : 'cards';
}

function assignmentViewStorageKey() {
    const section = document.getElementById('current-assignments-section');
    const userId = section && section.getAttribute('data-assignment-view-user');
    return 'dashboardAssignmentView:' + (userId || '');
}

function readBrowserAssignmentView() {
    try {
        const stored = window.localStorage.getItem(assignmentViewStorageKey());
        return stored === 'cards' || stored === 'list' ? stored : null;
    } catch (e) {
        return null;
    }
}

function writeBrowserAssignmentView(view) {
    try {
        window.localStorage.setItem(assignmentViewStorageKey(), resolvedAssignmentView(view));
    } catch (e) {
        /* localStorage unavailable */
    }
}

function getAssignmentViewPreference() {
    const browserView = readBrowserAssignmentView();
    if (browserView) return browserView;
    const section = document.getElementById('current-assignments-section');
    return resolvedAssignmentView(section && section.getAttribute('data-assignment-view'));
}

function hideAssignmentViewNotice() {
    const notice = document.getElementById('assignment-view-notice');
    if (notice) notice.remove();
    const toggle = document.querySelector('#current-assignments-section .dash-view-toggle');
    if (toggle) toggle.classList.remove('is-coached');
    document.body.classList.remove('dash-view-coach-open');
    const section = document.getElementById('current-assignments-section');
    if (section) section.setAttribute('data-assignment-view-chosen', '1');
}

function positionAssignmentViewCoach() {
    const notice = document.getElementById('assignment-view-notice');
    const toggle = document.querySelector('#current-assignments-section .dash-view-toggle');
    const popover = notice && notice.querySelector('.dash-view-coach__popover');
    if (!notice || !toggle || !popover) return;
    const rect = toggle.getBoundingClientRect();
    const popoverWidth = Math.min(320, window.innerWidth - 24);
    popover.style.width = popoverWidth + 'px';
    let left = rect.right - popoverWidth;
    if (left < 12) left = 12;
    if (left + popoverWidth > window.innerWidth - 12) {
        left = Math.max(12, window.innerWidth - popoverWidth - 12);
    }
    let top = rect.bottom + 12;
    const popoverHeight = popover.offsetHeight || 96;
    const placeAbove = top + popoverHeight > window.innerHeight - 12;
    if (placeAbove) {
        top = Math.max(12, rect.top - popoverHeight - 12);
    }
    popover.classList.toggle('is-above', placeAbove);
    popover.style.left = left + 'px';
    popover.style.top = top + 'px';
}

function showAssignmentViewCoach() {
    const section = document.getElementById('current-assignments-section');
    const notice = document.getElementById('assignment-view-notice');
    const toggle = section && section.querySelector('.dash-view-toggle');
    if (!section || !notice || !toggle) return;
    if (section.getAttribute('data-assignment-view-chosen') === '1') return;
    document.body.classList.add('dash-view-coach-open');
    toggle.classList.add('is-coached');
    toggle.scrollIntoView({ block: 'center', inline: 'nearest' });
    positionAssignmentViewCoach();
    const firstBtn = toggle.querySelector('[data-assignment-view-btn]');
    if (firstBtn) firstBtn.focus();
}

function saveAssignmentViewPreference(view) {
    const section = document.getElementById('current-assignments-section');
    const url = section && section.getAttribute('data-assignment-view-url');
    if (!url) return Promise.resolve(false);
    const fetchFn = (typeof window.getCsrfAwareFetch === 'function' && window.getCsrfAwareFetch())
        || (typeof window.csrfFetch === 'function' && window.csrfFetch)
        || fetch;
    return fetchFn(url, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        },
        credentials: 'same-origin',
        body: JSON.stringify({ view: resolvedAssignmentView(view) })
    }).then((response) => {
        if (!response.ok) return false;
        return response.json().then((payload) => !!(payload && payload.success)).catch(() => true);
    }).catch(() => false);
}

function applyAssignmentView(view) {
    const section = document.getElementById('current-assignments-section');
    if (!section) return;
    const resolved = resolvedAssignmentView(view);
    section.setAttribute('data-assignment-view', resolved);
    section.querySelectorAll('[data-assignment-view-btn]').forEach((btn) => {
        const active = btn.getAttribute('data-assignment-view-btn') === resolved;
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        btn.classList.toggle('is-active', active);
    });
    fitCurrentAssignmentCards();
    document.querySelectorAll('#current-assignments-section [data-dashboard-card-actions]').forEach((container) => {
        layoutDashboardCardActions(container);
    });
}

function chooseAssignmentView(view) {
    const section = document.getElementById('current-assignments-section');
    const resolved = resolvedAssignmentView(view);
    const alreadyChosen = section && section.getAttribute('data-assignment-view-chosen') === '1';
    const current = getAssignmentViewPreference();
    if (alreadyChosen && current === resolved) return;
    applyAssignmentView(resolved);
    writeBrowserAssignmentView(resolved);
    if (section) section.setAttribute('data-assignment-view-chosen', '1');
    saveAssignmentViewPreference(resolved).then((saved) => {
        if (saved) hideAssignmentViewNotice();
    });
}

function initializeAssignmentViewToggle() {
    const section = document.getElementById('current-assignments-section');
    if (!section) return;
    if (!ASSIGNMENT_LIST_VIEW_ENABLED) {
        applyAssignmentView('cards');
        hideAssignmentViewNotice();
        return;
    }
    if (!section.querySelector('[data-assignment-view-btn]')) return;
    const browserView = readBrowserAssignmentView();
    if (browserView) {
        applyAssignmentView(browserView);
        section.setAttribute('data-assignment-view-chosen', '1');
        hideAssignmentViewNotice();
    } else {
        const dbView = resolvedAssignmentView(section.getAttribute('data-assignment-view'));
        applyAssignmentView(dbView);
        if (section.getAttribute('data-assignment-view-chosen') === '1') {
            writeBrowserAssignmentView(dbView);
        }
    }
    section.querySelectorAll('[data-assignment-view-btn]').forEach((btn) => {
        btn.addEventListener('click', function () {
            chooseAssignmentView(this.getAttribute('data-assignment-view-btn'));
        });
    });
    if (document.getElementById('assignment-view-notice')) {
        showAssignmentViewCoach();
        window.addEventListener('resize', positionAssignmentViewCoach);
        window.addEventListener('scroll', positionAssignmentViewCoach, true);
    }
}

// Render charts and set up event listeners when the DOM is fully loaded
document.addEventListener('DOMContentLoaded', function() {
    initializeAssignmentViewToggle();

    if (document.getElementById('data-quality-dashboard')) {
        initDataQualityDashboard();
    } else if (document.getElementById('completionRateChart') || document.getElementById('dataQualityChart')) {
        renderCompletionRateChart();
        renderDataQualityChart();
    }

    // Initialize filtering and pagination for Past Assignments
    initializeFilteringAndPagination();

    // NEW: JavaScript for the Self-Report Templates button and dropdown
    const selfReportButton = document.getElementById('self-report-templates-button');
    const selfReportDropdown = document.getElementById('self-report-templates-dropdown');

    if (selfReportButton && selfReportDropdown) {
        selfReportButton.addEventListener('click', function() {
            const isExpanded = selfReportButton.getAttribute('aria-expanded') === 'true';
            selfReportButton.setAttribute('aria-expanded', !isExpanded);
            selfReportDropdown.classList.toggle('hidden');
        });

        // Close the dropdown if the user clicks outside of it
        document.addEventListener('click', function(event) {
            if (!selfReportButton.contains(event.target) && !selfReportDropdown.contains(event.target)) {
                selfReportDropdown.classList.add('hidden');
                selfReportButton.setAttribute('aria-expanded', 'false');
            }
        });
    }

    // NEW: JavaScript for the Past Assignments section toggle
    const approvedAssignmentsHeader = document.getElementById('approved-assignments-header');
    const approvedAssignmentsContent = document.getElementById('approved-assignments-content');
    const toggleApprovedAssignmentsButton = document.getElementById('toggle-approved-assignments');
    const approvedAssignmentsHint = document.getElementById('approved-assignments-hint');
    const approvedAssignmentsToggleText = document.getElementById('approved-assignments-toggle-text');

    if (approvedAssignmentsHeader && approvedAssignmentsContent && toggleApprovedAssignmentsButton) {
        function setExpandedState(isExpanded) {
            // aria-expanded on both header (role=button) and the actual button
            approvedAssignmentsHeader.setAttribute('aria-expanded', String(isExpanded));
            toggleApprovedAssignmentsButton.setAttribute('aria-expanded', String(isExpanded));

            // Rotate only the arrow icon (not the Show/Hide text)
            const chevron = document.getElementById('approved-assignments-chevron');
            if (chevron) {
                if (isExpanded) {
                    chevron.classList.remove('rotate-0');
                    chevron.classList.add('rotate-180'); // Rotate up when expanded
                } else {
                    chevron.classList.remove('rotate-180');
                    chevron.classList.add('rotate-0'); // Rotate down when collapsed
                }
            }

            // Update microcopy (optional elements)
            if (approvedAssignmentsHint) {
                approvedAssignmentsHint.textContent = isExpanded
                    ? getSecureConfirmMessage('clickToCollapse', window.t('Click to collapse'))
                    : getSecureConfirmMessage('clickToExpand', window.t('Click to expand'));
            }
            if (approvedAssignmentsToggleText) {
                approvedAssignmentsToggleText.textContent = isExpanded
                    ? getSecureConfirmMessage('hide', 'Hide')
                    : getSecureConfirmMessage('show', 'Show');
            }
            toggleApprovedAssignmentsButton.title = isExpanded
                ? getSecureConfirmMessage('hidePastAssignments', window.t('Hide past assignments'))
                : getSecureConfirmMessage('showPastAssignments', window.t('Show past assignments'));
        }

        function toggleApprovedAssignments() {
            const isHidden = approvedAssignmentsContent.classList.contains('hidden');
            // if it was hidden, we're expanding; if it was visible, we're collapsing
            approvedAssignmentsContent.classList.toggle('hidden');
            setExpandedState(isHidden);
        }

        // Click anywhere on the header row toggles
        approvedAssignmentsHeader.addEventListener('click', function() {
            toggleApprovedAssignments();
        });

        // Keyboard support for the header "button"
        approvedAssignmentsHeader.addEventListener('keydown', function(event) {
            if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                toggleApprovedAssignments();
            }
        });

        // Also make the chevron/button itself clickable (without double-triggering)
        toggleApprovedAssignmentsButton.addEventListener('click', function(event) {
            event.stopPropagation();
            toggleApprovedAssignments();
        });

        // Ensure initial state is consistent
        setExpandedState(!approvedAssignmentsContent.classList.contains('hidden'));
    }

    // NEW: JavaScript for filtering and pagination of Past Assignments
    function initializeFilteringAndPagination() {
        const periodSlicer = document.getElementById('period-slicer');
        const templateSlicer = document.getElementById('template-slicer');
        const statusSlicer = document.getElementById('status-slicer');
        const approvedAssignmentsList = document.getElementById('approved-assignments-list'); // Get the table

        // Pagination variables
        let currentPage = 1;
        const recordsPerPage = 10;

        if (periodSlicer && templateSlicer && statusSlicer && approvedAssignmentsList) {



            // Function to get all visible rows after filtering
            function getVisibleRows() {
                const allRows = approvedAssignmentsList.querySelectorAll('tbody tr.approved-assignment-item');
                const visibleRows = [];

                allRows.forEach((row, index) => {
                    const itemPeriod = row.getAttribute('data-period') || '';
                    const itemTemplate = row.getAttribute('data-template') || '';
                    const itemStatus = row.getAttribute('data-status') || '';
                    const selectedPeriod = periodSlicer.value;
                    const selectedTemplate = templateSlicer.value;
                    const selectedStatus = statusSlicer.value;

                    // Check if the item matches the selected filters
                    const periodMatch = (selectedPeriod === '' || itemPeriod === selectedPeriod);
                    const templateMatch = (selectedTemplate === '' || itemTemplate === selectedTemplate);
                    const statusMatch = (selectedStatus === '' || itemStatus === selectedStatus);

                    if (periodMatch && templateMatch && statusMatch) {
                        visibleRows.push(row);
                    }
                });

                return visibleRows;
            }

            // Function to show/hide rows based on current page
            function showPage(page) {
                const visibleRows = getVisibleRows();
                const totalPages = Math.ceil(visibleRows.length / recordsPerPage);

                // Ensure page is within valid range
                if (page < 1) page = 1;
                if (page > totalPages) page = totalPages;

                currentPage = page;

                // First, hide all rows
                const allRows = approvedAssignmentsList.querySelectorAll('tbody tr.approved-assignment-item');
                allRows.forEach(row => {
                    row.style.display = 'none';
                });

                // Then show only the filtered rows for current page
                const startIndex = (currentPage - 1) * recordsPerPage;
                const endIndex = startIndex + recordsPerPage;

                for (let i = startIndex; i < endIndex && i < visibleRows.length; i++) {
                    visibleRows[i].style.display = '';
                }

                // Update pagination controls
                updatePaginationControls(visibleRows.length, totalPages);
            }

            // Function to update pagination controls
            function updatePaginationControls(totalRecords, totalPages) {
                const startRecord = totalRecords > 0 ? (currentPage - 1) * recordsPerPage + 1 : 0;
                const endRecord = Math.min(currentPage * recordsPerPage, totalRecords);

                // Update record count display
                document.getElementById('start-record').textContent = startRecord;
                document.getElementById('end-record').textContent = endRecord;
                document.getElementById('total-records').textContent = totalRecords;

                // Update previous/next buttons
                const prevButtons = document.querySelectorAll('#prev-page, #prev-page-mobile');
                const nextButtons = document.querySelectorAll('#next-page, #next-page-mobile');

                prevButtons.forEach(btn => {
                    btn.disabled = currentPage <= 1;
                });

                nextButtons.forEach(btn => {
                    btn.disabled = currentPage >= totalPages;
                });

                // Generate page numbers
                const pageNumbersContainer = document.getElementById('page-numbers');
                pageNumbersContainer.replaceChildren();

                const maxVisiblePages = 5;
                let startPage = Math.max(1, currentPage - Math.floor(maxVisiblePages / 2));
                let endPage = Math.min(totalPages, startPage + maxVisiblePages - 1);

                if (endPage - startPage + 1 < maxVisiblePages) {
                    startPage = Math.max(1, endPage - maxVisiblePages + 1);
                }

                for (let i = startPage; i <= endPage; i++) {
                    const pageButton = document.createElement('button');
                    pageButton.className = `relative inline-flex items-center px-4 py-2 border text-sm font-medium ${
                        i === currentPage
                            ? 'z-10 bg-blue-50 border-blue-500 text-blue-600'
                            : 'bg-white border-gray-300 text-gray-500 hover:bg-gray-50'
                    }`;
                    pageButton.textContent = i;
                    pageButton.addEventListener('click', () => showPage(i));
                    pageNumbersContainer.appendChild(pageButton);
                }
            }

            // Function to apply filters and reset pagination
            function applyFilters() {
                currentPage = 1; // Reset to first page when filters change
                showPage(currentPage);
            }

            // Add event listeners to the slicers
            try {
                periodSlicer.addEventListener('change', function(e) {
                    applyFilters();
                });
                templateSlicer.addEventListener('change', function(e) {
                    applyFilters();
                });
                statusSlicer.addEventListener('change', function(e) {
                    applyFilters();
                });
            } catch (error) {
                console.error('Error attaching event listeners:', error);
            }

            // Add event listeners to pagination buttons
            try {
                document.getElementById('prev-page').addEventListener('click', () => {
                    if (currentPage > 1) showPage(currentPage - 1);
                });

                document.getElementById('next-page').addEventListener('click', () => {
                    const visibleRows = getVisibleRows();
                    const totalPages = Math.ceil(visibleRows.length / recordsPerPage);
                    if (currentPage < totalPages) showPage(currentPage + 1);
                });

                document.getElementById('prev-page-mobile').addEventListener('click', () => {
                    if (currentPage > 1) showPage(currentPage - 1);
                });

                document.getElementById('next-page-mobile').addEventListener('click', () => {
                    const visibleRows = getVisibleRows();
                    const totalPages = Math.ceil(visibleRows.length / recordsPerPage);
                    if (currentPage < totalPages) showPage(currentPage + 1);
                });
            } catch (error) {
                console.error('Error attaching pagination event listeners:', error);
            }

            // Initialize pagination on page load
            showPage(1);
        }
    }

    // Initialize Enhanced Search Dropdown for Countries (only if elements exist)
    if (typeof EnhancedSearchDropdown !== 'undefined') {
        const searchInput = document.getElementById('search_input');
        const searchDropdown = document.getElementById('search_dropdown');
        if (searchInput && searchDropdown) {
            new EnhancedSearchDropdown({
                searchInputId: 'search_input',
                dropdownId: 'search_dropdown',
                listId: 'search_list',
                noResultsId: 'no_results',
                formId: 'search_form',
                selectId: 'search_select',
                clearSearchId: 'clear_search'
            });
        }
    }

    // Handle submission dropdown menus
    document.addEventListener('click', function(event) {
        if (!event.target.closest('.dashboard-card-actions-overflow')) {
            closeDashboardCardActionsOverflowMenus();
        }

        // Close all dropdowns when clicking outside
        if (!event.target.closest('.relative.inline-block.text-left')) {
            document.querySelectorAll('[id^="submission-dropdown-menu-"]').forEach(menu => {
                menu.classList.add('hidden');
            });
            document.querySelectorAll('[id^="submission-dropdown-"]').forEach(button => {
                button.setAttribute('aria-expanded', 'false');
            });
        }
    });

    // Handle dropdown button clicks
    document.querySelectorAll('[id^="submission-dropdown-"]').forEach(button => {
        button.addEventListener('click', function(event) {
            event.stopPropagation();
            const menuId = this.id.replace('submission-dropdown-', 'submission-dropdown-menu-');
            const menu = document.getElementById(menuId);
            const isOpen = !menu.classList.contains('hidden');

            // Close all other dropdowns
            document.querySelectorAll('[id^="submission-dropdown-menu-"]').forEach(otherMenu => {
                if (otherMenu.id !== menuId) {
                    otherMenu.classList.add('hidden');
                }
            });
            document.querySelectorAll('[id^="submission-dropdown-"]').forEach(otherButton => {
                if (otherButton.id !== this.id) {
                    otherButton.setAttribute('aria-expanded', 'false');
                }
            });

            // Toggle current dropdown
            if (isOpen) {
                menu.classList.add('hidden');
                this.setAttribute('aria-expanded', 'false');
            } else {
                menu.classList.remove('hidden');
                this.setAttribute('aria-expanded', 'true');
            }
        });
    });

    // Handle toggle additional changes buttons (replaced inline onclick handlers for CSP compliance)
    document.querySelectorAll('.toggle-additional-changes').forEach(button => {
        button.addEventListener('click', function(event) {
            const activityIndex = this.getAttribute('data-activity-index');
            toggleAdditionalChanges(this, activityIndex);
        });
    });

    document.querySelectorAll('[data-project-dashboard-card] [data-dashboard-card-actions]').forEach(function (actions) {
        layoutDashboardCardActions(actions);
    });

    // Project card cycle switcher popover
    function closeCycleMenus(except) {
        document.querySelectorAll('[data-project-cycle-nav]').forEach(function (nav) {
            if (nav === except) return;
            const menu = nav.querySelector('.project-cycle-nav-menu');
            const btn = nav.querySelector('[data-project-cycle-nav-toggle]');
            if (menu) menu.classList.add('hidden');
            if (btn) btn.setAttribute('aria-expanded', 'false');
        });
    }

    document.addEventListener('click', function (event) {
        const toggle = event.target.closest('[data-project-cycle-nav-toggle]');
        if (toggle) {
            event.preventDefault();
            event.stopPropagation();
            const nav = toggle.closest('[data-project-cycle-nav]');
            const menu = nav.querySelector('.project-cycle-nav-menu');
            const willOpen = menu.classList.contains('hidden');
            closeCycleMenus(nav);
            menu.classList.toggle('hidden', !willOpen);
            toggle.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
            if (willOpen) {
                const current = menu.querySelector('.project-cycle-nav-item.is-current');
                if (current) current.scrollIntoView({ block: 'nearest' });
            }
            return;
        }
        if (!event.target.closest('[data-project-cycle-nav]')) {
            closeCycleMenus(null);
        }
    });

    document.addEventListener('keydown', function (event) {
        if (event.key === 'Escape') closeCycleMenus(null);
    });

});

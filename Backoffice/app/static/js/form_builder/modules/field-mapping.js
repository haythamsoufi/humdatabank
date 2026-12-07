/**
 * Field mapping review page — link draft fields to published stable_key identity.
 */

function msg(key, fallback) {
    const el = document.getElementById('field-mapping-i18n');
    return (el && el.dataset[key]) || fallback;
}

function fmt(template, params) {
    return String(template).replace(/%\((\w+)\)s/g, (m, k) => (params && k in params ? String(params[k]) : m));
}

function notify(message, type) {
    if (typeof window.showAlert === 'function') {
        window.showAlert(message, type || 'error');
    } else if (typeof console !== 'undefined') {
        console.warn(message);
    }
}

function getCsrfToken() {
    const el = document.getElementById('field-mapping-csrf');
    return el ? el.value : '';
}

async function postJson(url, body) {
    const resp = await fetch(url, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            Accept: 'application/json',
            'X-CSRFToken': getCsrfToken(),
        },
        credentials: 'same-origin',
        body: JSON.stringify(body || {}),
    });
    const data = await resp.json().catch(() => ({}));
    return { resp, data };
}

function setButtonsLoading(rowEl, loading) {
    rowEl.querySelectorAll('button[data-action]').forEach((btn) => {
        btn.classList.toggle('is-loading', loading);
        btn.disabled = loading;
    });
}

async function linkRow(rowEl, publishedStableKey, confirmReassign = false, confirmTypeMismatch = false) {
    const linkUrl = rowEl.dataset.linkUrl;
    if (!linkUrl || !publishedStableKey) return;
    setButtonsLoading(rowEl, true);
    try {
        const { resp, data } = await postJson(linkUrl, {
            published_stable_key: publishedStableKey,
            confirm_reassign: confirmReassign,
            confirm_type_mismatch: confirmTypeMismatch,
        });
        if (resp.status === 409 && data.type_mismatch) {
            const mismatchMessage =
                `${data.error || msg('fieldsDiffer', 'These fields differ.')}\n\n` +
                msg('mismatchBody', window.t('Link them anyway? Check the field mapping guide before confirming.'));
            setButtonsLoading(rowEl, false);
            if (window.showConfirmation) {
                window.showConfirmation(
                    mismatchMessage,
                    () => { linkRow(rowEl, publishedStableKey, confirmReassign, true); },
                    null,
                    msg('linkAnyway', window.t('Link anyway')),
                    msg('cancel', 'Cancel'),
                    msg('fieldsDifferTitle', window.t('Fields differ'))
                );
            }
            return;
        }
        if (resp.status === 409 && data.conflict) {
            const existing = data.existing_draft_item || data.existing_draft_section;
            const published = data.published_item || data.published_section;
            const existingLabel = existing?.label || existing?.name || existing?.id;
            const publishedLabel = published?.label || published?.name || published?.id;
            const draftLabel = rowEl.dataset.draftLabel || msg('thisField', 'this field');
            const message = fmt(
                msg('reassignMessage', ''),
                { published: publishedLabel, existing: existingLabel, draft: draftLabel }
            );
            setButtonsLoading(rowEl, false);
            if (window.showConfirmation) {
                window.showConfirmation(
                    message,
                    () => { linkRow(rowEl, publishedStableKey, true, confirmTypeMismatch); },
                    null,
                    msg('reassignConfirm', window.t('Confirm reassign')),
                    msg('cancel', 'Cancel'),
                    msg('reassignTitle', window.t('Reassign field link?'))
                );
            }
            return;
        }
        if (!resp.ok || !data.success) {
            notify(data.error || msg('linkFailed', window.t('Link failed.')), 'error');
            return;
        }
        if (data.warnings && data.warnings.length) {
            // Warnings are server-provided text; show them, then reload once the user acknowledges.
            if (typeof window.showAlert === 'function') {
                window.showAlert(data.warnings.join('\n'), 'warning', null, () => location.reload());
                return;
            }
        }
        location.reload();
    } catch (err) {
        notify((err && err.message) || msg('linkFailed', window.t('Link failed.')), 'error');
    } finally {
        setButtonsLoading(rowEl, false);
    }
}

async function unlinkRow(rowEl) {
    const unlinkUrl = rowEl.dataset.unlinkUrl;
    if (!unlinkUrl) return;
    setButtonsLoading(rowEl, true);
    try {
        const { resp, data } = await postJson(unlinkUrl, {});
        if (!resp.ok || !data.success) {
            notify(data.error || msg('unlinkFailed', window.t('Could not mark as new field.')), 'error');
            return;
        }
        location.reload();
    } catch (err) {
        notify((err && err.message) || msg('unlinkFailed', window.t('Could not mark as new field.')), 'error');
    } finally {
        setButtonsLoading(rowEl, false);
    }
}

function rowMatchesFilter(rowEl, filter) {
    const confidence = rowEl.dataset.confidence || '';
    if (filter === 'all') return true;
    if (filter === 'needs_review') return confidence === 'suggested';
    return confidence === filter;
}

function updateEmptyFilterRows(panelEl) {
    if (!panelEl) return;
    const rows = panelEl.querySelectorAll('[data-field-mapping-row]');
    const emptyRow = panelEl.querySelector('[data-empty-filter-row]');
    if (!emptyRow) return;
    const visibleCount = Array.from(rows).filter((row) => !row.hidden).length;
    emptyRow.hidden = visibleCount > 0;
}

function applyStatusFilter(filter) {
    document.querySelectorAll('.field-mapping-filter-btn').forEach((btn) => {
        const active = btn.dataset.filter === filter;
        btn.classList.toggle('is-active', active);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    document.querySelectorAll('[data-field-mapping-row]').forEach((rowEl) => {
        rowEl.hidden = !rowMatchesFilter(rowEl, filter);
    });
    document.querySelectorAll('[data-entity-panel]').forEach(updateEmptyFilterRows);
}

function switchEntityTab(entity) {
    const itemsTab = document.getElementById('field-mapping-tab-items');
    const sectionsTab = document.getElementById('field-mapping-tab-sections');
    const itemsPanel = document.getElementById('field-mapping-panel-items');
    const sectionsPanel = document.getElementById('field-mapping-panel-sections');

    const isItems = entity === 'items';
    if (itemsTab) {
        itemsTab.setAttribute('aria-selected', isItems ? 'true' : 'false');
        itemsTab.classList.toggle('border-blue-600', isItems);
        itemsTab.classList.toggle('text-blue-600', isItems);
        itemsTab.classList.toggle('border-transparent', !isItems);
        itemsTab.classList.toggle('text-gray-600', !isItems);
    }
    if (sectionsTab) {
        sectionsTab.setAttribute('aria-selected', !isItems ? 'true' : 'false');
        sectionsTab.classList.toggle('border-blue-600', !isItems);
        sectionsTab.classList.toggle('text-blue-600', !isItems);
        sectionsTab.classList.toggle('border-transparent', isItems);
        sectionsTab.classList.toggle('text-gray-600', isItems);
    }
    if (itemsPanel) itemsPanel.hidden = !isItems;
    if (sectionsPanel) sectionsPanel.hidden = isItems;
}

function wireFieldMappingPage() {
    document.querySelectorAll('[data-entity-tab]').forEach((tab) => {
        tab.addEventListener('click', () => {
            switchEntityTab(tab.dataset.entityTab || 'items');
        });
    });

    document.querySelectorAll('.field-mapping-filter-btn').forEach((btn) => {
        btn.addEventListener('click', () => {
            applyStatusFilter(btn.dataset.filter || 'all');
        });
    });

    document.querySelectorAll('[data-field-mapping-row]').forEach((rowEl) => {
        const confirmBtn = rowEl.querySelector('[data-action="confirm-link"]');
        if (confirmBtn) {
            confirmBtn.addEventListener('click', () => {
                const key = confirmBtn.dataset.publishedStableKey;
                if (key) linkRow(rowEl, key, false);
            });
        }

        const applyBtn = rowEl.querySelector('[data-action="apply-link"]');
        const selectEl = rowEl.querySelector('[data-published-key-select]');
        if (applyBtn && selectEl) {
            applyBtn.addEventListener('click', () => {
                const key = selectEl.value;
                if (!key) {
                    notify(msg('selectFirst', window.t('Select a published field or section first.')), 'warning');
                    return;
                }
                linkRow(rowEl, key, false);
            });
        }

        const unlinkBtn = rowEl.querySelector('[data-action="unlink"]');
        if (unlinkBtn) {
            unlinkBtn.addEventListener('click', () => {
                if (window.showConfirmation) {
                    window.showConfirmation(
                        msg('markNewMessage', ''),
                        () => unlinkRow(rowEl),
                        null,
                        msg('markNewConfirm', window.t('Mark as new')),
                        msg('cancel', 'Cancel')
                    );
                }
            });
        }
    });

    applyStatusFilter('all');
}

document.addEventListener('DOMContentLoaded', wireFieldMappingPage);

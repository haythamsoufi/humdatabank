/**
 * Admin Communication Center - email delivery grid actions
 * Grid refresh, load-more, retry/cancel/dismiss of failed email deliveries and bulk email actions.
 * Classic script: must load after communication-grids.js and BEFORE communication.js, which
 * installs these methods on AdminNotifications.prototype (see applyAdminNotificationsMixins).
 * Methods moved verbatim from communication.js (FE-22); `this` is the AdminNotifications instance.
 */
(function () {
    'use strict';
    const methods = {
    /**
     * Reload notifications grid data from the API and update the table + failed-email notice.
     * @returns {Promise<boolean>}
     */
    async refreshNotificationsGrid() {
        try {
            const data = await _anFetch('/admin/api/notifications/all');
            if (!data || !data.success || !Array.isArray(data.notifications)) {
                return false;
            }
            const rows = data.notifications;
            window.notificationsData = rows;
            if (window.communicationPageConfig) {
                window.communicationPageConfig.failedEmailDeliveryCount =
                    data.failed_email_delivery_count ?? countFailedEmailsInNotificationsData(rows);
            }
            const manager = window.communicationsGridManager || window.notificationsGridManager;
            if (manager && typeof manager.setRowData === 'function') {
                manager.setRowData(rows);
            } else {
                const helper = window.notificationsGridHelper;
                if (helper && typeof helper.setRowData === 'function') {
                    helper.setRowData(rows);
                }
            }
            updateFailedEmailNotice(rows);
            this.clearGridEmailSelection();
            return true;
        } catch (error) {
            console.error('Failed to refresh notifications grid:', error);
            return false;
        }
    },

    /**
     * Fetch the next page of communications and append (de-duplicated) to the grid.
     * Backs the "Load more" button — server paginates via /admin/api/notifications/all
     * so the initial page load only serializes communicationsPageSize rows instead of
     * the full history (see fetch_communications_center_page).
     */
    async loadMoreCommunications() {
        if (this._loadingMoreCommunications) {
            return;
        }
        const t = window.COMMUNICATION_TRANSLATIONS || {};
        const btn = document.getElementById('communications-load-more-btn');
        const originalHtml = btn ? btn.innerHTML : null;
        const cfg = window.communicationPageConfig || (window.communicationPageConfig = {});
        const pagination = cfg.pagination || { page: 1, perPage: 50, total: 0, hasMore: false };

        this._loadingMoreCommunications = true;
        if (btn) {
            btn.disabled = true;
            btn.innerHTML = `<i class="fas fa-spinner fa-spin fa-fw mr-1"></i>${t.loadingMore || 'Loading more…'}`;
        }
        try {
            const nextPage = (Number(pagination.page) || 1) + 1;
            const perPage = Number(pagination.perPage) || 50;
            const data = await _anFetch(communicationsListUrl(nextPage, perPage));
            if (!data || !data.success || !Array.isArray(data.notifications)) {
                throw new Error((data && data.error) || 'Failed to load more communications');
            }

            const existing = Array.isArray(window.notificationsData) ? window.notificationsData : [];
            const seen = new Set(existing.map((row) => row.grid_row_id));
            const merged = existing.slice();
            data.notifications.forEach((row) => {
                if (!seen.has(row.grid_row_id)) {
                    merged.push(row);
                    seen.add(row.grid_row_id);
                }
            });

            const manager = window.communicationsGridManager || window.notificationsGridManager;
            if (manager && typeof manager.setRowData === 'function') {
                manager.setRowData(merged);
            } else {
                window.notificationsData = merged;
            }

            const serverPagination = data.pagination || {};
            cfg.pagination = {
                page: nextPage,
                perPage,
                total: data.total_count ?? serverPagination.total ?? pagination.total,
                hasMore: (data.has_more ?? serverPagination.has_more) === true,
            };
            updateFailedEmailNotice(merged);
            updateCommunicationsLoadMoreUi();
        } catch (error) {
            console.error('Failed to load more communications:', error);
            if (window.showAlert) {
                window.showAlert(t.loadMoreError || 'Could not load more communications. Please try again.', 'error');
            }
        } finally {
            this._loadingMoreCommunications = false;
            if (btn) {
                btn.disabled = false;
                if (originalHtml !== null) {
                    btn.innerHTML = originalHtml;
                }
            }
        }
    },

    async retryEmailDelivery(logId, triggerButton) {
        const t = window.COMMUNICATION_TRANSLATIONS || {};
        const btn = triggerButton;
        const originalHtml = btn ? btn.innerHTML : null;
        if (btn) {
            btn.disabled = true;
            btn.innerHTML = `<i class="fas fa-spinner fa-spin fa-fw"></i>`;
        }
        try {
            const data = await _anFetch(`/admin/api/communications/email-delivery/${encodeURIComponent(logId)}/retry`, {
                method: 'POST',
            });
            if (data.success) {
                if (window.showAlert) {
                    window.showAlert(data.message || t.emailSent || 'Email sent successfully', 'success');
                }
            } else if (window.showAlert) {
                window.showAlert(data.error || data.message || 'Email retry failed', 'error');
            }
            await this.refreshNotificationsGrid();
        } catch (error) {
            console.error('Email retry failed:', error);
            if (window.showAlert) {
                window.showAlert(window.t('An error occurred while retrying the email.'), 'error');
            }
        } finally {
            if (btn) {
                btn.disabled = false;
                if (originalHtml !== null) {
                    btn.innerHTML = originalHtml;
                }
            }
        }
    },

    getSelectedEmailLogIds() {
        const manager = window.communicationsGridManager || window.notificationsGridManager;
        if (manager && typeof manager.getSelectedEmailLogIds === 'function') {
            return manager.getSelectedEmailLogIds();
        }
        return [];
    },

    updateGridEmailSelectionToolbar() {
        const toolbar = document.getElementById('grid-email-selection-toolbar');
        const countEl = document.getElementById('grid-email-selection-count');
        if (!toolbar || !countEl) {
            return;
        }
        const logIds = this.getSelectedEmailLogIds();
        if (!logIds.length) {
            toolbar.classList.add('hidden');
            countEl.textContent = '0';
            return;
        }
        toolbar.classList.remove('hidden');
        countEl.textContent = String(logIds.length);
    },

    clearGridEmailSelection() {
        const manager = window.communicationsGridManager || window.notificationsGridManager;
        if (manager && typeof manager.clearEmailRowSelection === 'function') {
            manager.clearEmailRowSelection();
        }
        this.updateGridEmailSelectionToolbar();
    },

    async cancelEmailDelivery(logId, triggerButton) {
        const t = window.COMMUNICATION_TRANSLATIONS || {};
        const btn = triggerButton;
        const originalHtml = btn ? btn.innerHTML : null;
        if (btn) {
            btn.disabled = true;
            btn.innerHTML = '<i class="fas fa-spinner fa-spin fa-fw"></i>';
        }
        try {
            const data = await _anFetch(`/admin/api/communications/email-delivery/${encodeURIComponent(logId)}/cancel`, {
                method: 'POST',
            });
            if (data.success) {
                if (window.showAlert) {
                    window.showAlert(data.message || t.dismissedEmail || 'Email failure dismissed', 'success');
                }
            } else if (window.showAlert) {
                window.showAlert(data.error || data.message || 'Could not dismiss email failure', 'error');
            }
            await this.refreshNotificationsGrid();
        } catch (error) {
            console.error('Email dismiss failed:', error);
            if (window.showAlert) {
                window.showAlert(window.t('An error occurred while dismissing the email failure.'), 'error');
            }
        } finally {
            if (btn) {
                btn.disabled = false;
                if (originalHtml !== null) {
                    btn.innerHTML = originalHtml;
                }
            }
        }
    },

    async dismissAllFailedEmails() {
        const t = window.COMMUNICATION_TRANSLATIONS || {};
        if (!(await window.confirmAsync(t.confirmDismissAll || window.t('Dismiss all failed emails without retrying?')))) {
            return;
        }
        const button = document.getElementById('dismiss-all-failed-emails');
        const originalHtml = button ? button.innerHTML : null;
        if (button) {
            button.disabled = true;
            button.innerHTML = `<i class="fas fa-spinner fa-spin mr-2"></i>${t.dismissingEmail || 'Dismissing...'}`;
        }
        try {
            const data = await _anFetch('/admin/api/communications/email-delivery/cancel-failed', {
                method: 'POST',
                body: JSON.stringify({}),
            });
            if (window.showAlert) {
                window.showAlert(data.message || t.dismissedEmail || 'Dismissed', data.success ? 'success' : 'warning');
            }
            await this.refreshNotificationsGrid();
        } catch (error) {
            console.error('Bulk email dismiss failed:', error);
            if (window.showAlert) {
                window.showAlert(window.t('An error occurred while dismissing failed emails.'), 'error');
            }
        } finally {
            if (button) {
                button.disabled = false;
                if (originalHtml !== null) {
                    button.innerHTML = originalHtml;
                }
            }
        }
    },

    async retrySelectedFailedEmails() {
        const logIds = this.getSelectedEmailLogIds();
        if (!logIds.length) {
            return;
        }
        await this._bulkEmailDeliveryAction('retry', logIds, 'retry-selected-failed-emails');
    },

    async dismissSelectedFailedEmails() {
        const t = window.COMMUNICATION_TRANSLATIONS || {};
        const logIds = this.getSelectedEmailLogIds();
        if (!logIds.length) {
            return;
        }
        if (!(await window.confirmAsync(t.confirmDismissSelected || window.t('Dismiss selected email failure(s) without retrying?')))) {
            return;
        }
        await this._bulkEmailDeliveryAction('cancel', logIds, 'dismiss-selected-failed-emails');
    },

    async _bulkEmailDeliveryAction(action, logIds, buttonId) {
        const t = window.COMMUNICATION_TRANSLATIONS || {};
        const button = document.getElementById(buttonId);
        const spinnerLabel = action === 'retry'
            ? (t.retryingEmail || 'Retrying...')
            : (t.dismissingEmail || 'Dismissing...');
        const endpoint = action === 'retry'
            ? '/admin/api/communications/email-delivery/retry-failed'
            : '/admin/api/communications/email-delivery/cancel-failed';
        await this._runBulkEmailAction(endpoint, { log_ids: logIds }, button, spinnerLabel);
    },

    async retryAllFailedEmails() {
        const t = window.COMMUNICATION_TRANSLATIONS || {};
        const button = document.getElementById('retry-all-failed-emails');
        await this._runBulkEmailAction(
            '/admin/api/communications/email-delivery/retry-failed',
            {},
            button,
            t.retryingEmail || 'Retrying...'
        );
    },

    /**
     * POST to a bulk email-delivery endpoint, automatically re-calling it while the
     * server reports `remaining_count` (retry-failed processes a bounded batch per
     * call — see EMAIL_RETRY_BATCH_MAX_PER_CALL server-side — so one click still
     * clears a large backlog without holding a single request open for minutes).
     * Capped at maxRounds as a client-side safety net against an unexpected loop.
     */
    async _runBulkEmailAction(endpoint, body, button, spinnerLabel) {
        const t = window.COMMUNICATION_TRANSLATIONS || {};
        const originalHtml = button ? button.innerHTML : null;
        const maxRounds = 10;
        let totalSuccess = 0;
        let totalFailure = 0;
        let lastData = null;

        if (button) {
            button.disabled = true;
            button.innerHTML = `<i class="fas fa-spinner fa-spin mr-2"></i>${spinnerLabel}`;
        }
        try {
            for (let round = 0; round < maxRounds; round += 1) {
                const data = await _anFetch(endpoint, {
                    method: 'POST',
                    body: JSON.stringify(body),
                });
                lastData = data;
                totalSuccess += data.success_count || 0;
                totalFailure += data.failure_count || 0;
                const remaining = data.remaining_count || 0;
                if (!remaining) {
                    break;
                }
                if (button) {
                    const progress = (t.retryBatchProgress || 'Retrying\u2026 (__DONE__ done, __REMAINING__ queued)')
                        .replace('__DONE__', String(totalSuccess + totalFailure))
                        .replace('__REMAINING__', String(remaining));
                    button.innerHTML = `<i class="fas fa-spinner fa-spin mr-2"></i>${progress}`;
                }
            }
            if (window.showAlert && lastData) {
                window.showAlert(
                    lastData.message || 'Done',
                    lastData.success !== false && totalFailure === 0 ? 'success' : 'warning'
                );
            }
            await this.refreshNotificationsGrid();
        } catch (error) {
            console.error(`Bulk email action failed (${endpoint}):`, error);
            if (window.showAlert) {
                window.showAlert(window.t('An error occurred while processing emails.'), 'error');
            }
        } finally {
            if (button) {
                button.disabled = false;
                if (originalHtml !== null) {
                    button.innerHTML = originalHtml;
                }
            }
        }
    },
    };

    (window.__adminNotificationsMixins = window.__adminNotificationsMixins || []).push(methods);
})();

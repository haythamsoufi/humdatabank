/**
 * Shared import-status labels for Knowledge Base import tables.
 * A row is already imported, not available, still pending, or ready to import.
 */

import { cfg, escapeAttr, escapeHtml } from './shared.js';

function processingLabel(status) {
    const key = String(status || '').trim().toLowerCase();
    if (key === 'failed') {
        return { key: 'failed', label: cfg.t.failed_d7c8c85b || 'Failed', variant: 'danger' };
    }
    if (key === 'pending') {
        return { key: 'pending', label: cfg.t.pending_2d13df6f || 'Pending', variant: 'pending' };
    }
    if (key === 'processing') {
        return { key: 'processing', label: cfg.t.processing_643562a9 || 'Processing', variant: 'active' };
    }
    return {
        key: 'imported',
        label: cfg.t.already_imported || 'Already imported',
        variant: 'success',
    };
}

export function resolveImportStatus(data) {
    const row = data || {};
    const imported = !!(row.ai_processed || row.already_imported);
    if (imported) {
        return processingLabel(row.ai_status);
    }
    const missingUrl = Object.prototype.hasOwnProperty.call(row, 'url') && !String(row.url || '').trim();
    if (row.source_url_unreachable || missingUrl) {
        return {
            key: 'unavailable',
            label: cfg.t.not_available || 'Not available',
            variant: 'danger',
            title: row.source_url_unreachable
                ? (cfg.t.file_url_unavailable_hint_1d6e8a3f || '')
                : (cfg.t.file_url_empty_9c3d1e7a || 'No URL'),
        };
    }
    if (row.file_pending) {
        return {
            key: 'file_pending',
            label: cfg.t.pending_2d13df6f || 'Pending',
            variant: 'pending',
        };
    }
    return {
        key: 'not_imported',
        label: cfg.t.not_imported || 'Not imported',
        variant: 'neutral',
    };
}

export function importStatusBadgeHtml(data) {
    const status = resolveImportStatus(data);
    const titleAttr = status.title ? ' title="' + escapeAttr(status.title) + '"' : '';
    if (window.StatusLabels && typeof window.StatusLabels.render === 'function') {
        return window.StatusLabels.render(status.label, status.variant).replace('<span ', '<span' + titleAttr + ' ');
    }
    return '<span class="status-label status-label--' + escapeAttr(status.variant) + '"' + titleAttr + '>' +
        escapeHtml(status.label) + '</span>';
}

export function importStatusColumnDef() {
    return {
        field: 'import_status',
        headerName: cfg.t.import_status || 'Import status',
        width: 186,
        minWidth: 176,
        maxWidth: 240,
        pinned: 'left',
        suppressSizeToFit: true,
        filter: 'customSetFilter',
        sortable: true,
        valueGetter: function (params) {
            return resolveImportStatus(params.data || {}).label;
        },
        cellRenderer: function (params) {
            return importStatusBadgeHtml(params.data || {});
        },
    };
}

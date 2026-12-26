import { annotateDuplicateRows, summarizeDuplicateRows } from '../../../app/static/js/admin/ai-documents/duplicates.js';
import { resolveImportStatus } from '../../../app/static/js/admin/ai-documents/import-status.js';
import { renderMarkdown, sanitizeHtml } from '../../../app/static/js/admin/ai-documents/markdown.js';

describe('ai document duplicate grouping', () => {
    test('keeps the linked copy and does not mix a hashed file with a URL-only copy', () => {
        const rows = annotateDuplicateRows([
            { id: 1, content_hash: 'abc', source_url: 'https://example.org/a.pdf', processing_status: 'completed', total_chunks: 2 },
            { id: 2, content_hash: 'abc', source_url: 'https://example.org/a.pdf', processing_status: 'failed', total_chunks: 9, submitted_document_id: 9 },
            { id: 3, content_hash: '', source_url: 'https://example.org/a.pdf', processing_status: 'completed', total_chunks: 4 },
        ]);
        const byId = Object.fromEntries(rows.map((row) => [row.id, row]));
        expect(byId[2].is_duplicate_keeper).toBe(true);
        expect(byId[1].duplicate_keeper_id).toBe(2);
        expect(byId[3].is_duplicate).toBe(false);
        expect(summarizeDuplicateRows(rows)).toMatchObject({ groups: 1, extras: 1 });
    });
});

describe('import table status', () => {
    beforeEach(() => {
        window.aiDocumentsConfig = {
            t: {
                already_imported: 'Already imported',
                not_imported: 'Not imported',
                not_available: 'Not available',
                failed_d7c8c85b: 'Failed',
                pending_2d13df6f: 'Pending',
                processing_643562a9: 'Processing',
            },
            urls: {},
        };
    });

    test('marks imported, unavailable, and ready rows', () => {
        expect(resolveImportStatus({ ai_processed: true, ai_status: 'completed' }).key).toBe('imported');
        expect(resolveImportStatus({ already_imported: true }).label).toBe('Already imported');
        expect(resolveImportStatus({ ai_processed: true, ai_status: 'failed' }).key).toBe('failed');
        expect(resolveImportStatus({ source_url_unreachable: true }).key).toBe('unavailable');
        expect(resolveImportStatus({ url: '' }).key).toBe('unavailable');
        expect(resolveImportStatus({ filename: 'plan.pdf' }).key).toBe('not_imported');
        expect(resolveImportStatus({ url: 'https://example.org/a.pdf' }).label).toBe('Not imported');
    });
});

describe('ai documents page entry', () => {
    test('loads the module graph', async () => {
        window.aiDocumentsConfig = window.aiDocumentsConfig || { t: {}, urls: {} };
        vi.stubGlobal('fetch', vi.fn(async () => ({
            ok: false,
            json: async () => ({ success: false, error: 'offline' }),
        })));
        await import('../../../app/static/js/admin/ai-documents.js');
    });
});

describe('ai answer markdown', () => {
    test('keeps nested lists when the list is flushed', () => {
        const html = renderMarkdown('- outer\n  - inner\n');
        expect(html).toContain('<li>outer<ul><li>inner</li></ul></li>');
    });

    test('strips event handlers from answer html', () => {
        const clean = sanitizeHtml('<p onclick="alert(1)">ok</p><a href="javascript:alert(1)">x</a>');
        expect(clean).not.toContain('onclick');
        expect(clean).not.toContain('javascript:');
        expect(clean).toContain('ok');
    });
});

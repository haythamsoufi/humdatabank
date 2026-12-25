/**
 * Settings email-template change detection.
 *
 * Hidden inputs use the HTML default value mode, so a later defaultValue read
 * cannot stand in for the page-load snapshot.
 */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { beforeEach, describe, expect, it } from 'vitest';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
const SCRIPT = readFileSync(
    path.join(ROOT, 'app/static/js/admin/settings/email-template-change.js'),
    'utf8',
);

function loadHelper() {
    window.eval(SCRIPT);
    return window.SettingsEmailTemplateChange;
}

function mountTemplateHiddens() {
    document.body.innerHTML = `
        <input type="hidden" id="email_template_notification-translations"
               data-settings-email-template-hidden="1"
               value='{"en":"<p>Hello</p>"}' />
        <input type="hidden" id="campaign_template_general_announcement-translations"
               data-campaign-email-template-hidden="1"
               value='{"en":"<p>Campaign</p>"}' />
        <input type="hidden" id="campaign-template-metadata-json"
               data-campaign-email-metadata-hidden="1"
               value='{"campaign_template_general_announcement":{"label":"General","title":"Hello","message":"Body","priority":"normal"}}' />
    `;
}

describe('SettingsEmailTemplateChange', () => {
    beforeEach(() => {
        mountTemplateHiddens();
        loadHelper();
    });

    it('does not treat hidden-input defaultValue as a stable original snapshot', () => {
        const inp = document.getElementById('email_template_notification-translations');
        const original = inp.value;
        inp.value = '{"en":"<p>Hello</p>","es":"<p>Hola</p>"}';

        // type=hidden uses the default value mode: .value writes update defaultValue.
        expect(inp.defaultValue).toBe(inp.value);
        expect(inp.defaultValue).not.toBe(original);
    });

    it('detects a newly added Spanish email-template translation', () => {
        const helper = window.SettingsEmailTemplateChange;
        const initial = helper.snapshotSystemTemplates();
        const inp = document.getElementById('email_template_notification-translations');
        inp.value = JSON.stringify({
            es: '<p>Hola</p>',
            en: '<p>Hello</p>',
        });
        const current = helper.snapshotSystemTemplates();

        expect(helper.langMapsChanged(initial, current)).toBe(true);
        expect(current.email_template_notification.es).toBe('<p>Hola</p>');
    });

    it('ignores key order and surrounding whitespace when nothing changed', () => {
        const helper = window.SettingsEmailTemplateChange;
        const initial = helper.snapshotSystemTemplates();
        const inp = document.getElementById('email_template_notification-translations');
        inp.value = JSON.stringify({ en: '  <p>Hello</p>  ' });
        const current = helper.snapshotSystemTemplates();

        expect(helper.langMapsChanged(initial, current)).toBe(false);
    });

    it('detects campaign template translation edits', () => {
        const helper = window.SettingsEmailTemplateChange;
        const initial = helper.snapshotCampaignTemplates();
        const inp = document.getElementById('campaign_template_general_announcement-translations');
        inp.value = JSON.stringify({
            en: '<p>Campaign</p>',
            es: '<p>Campana</p>',
        });

        expect(helper.langMapsChanged(initial, helper.snapshotCampaignTemplates())).toBe(true);
    });

    it('keeps HTML tags when window.decodeHtmlEntities parses markup as a document', () => {
        window.decodeHtmlEntities = (value) => {
            const doc = new DOMParser().parseFromString(String(value), 'text/html');
            return doc.documentElement.textContent || '';
        };
        loadHelper();
        const helper = window.SettingsEmailTemplateChange;
        const html = '<!DOCTYPE html><html><head><style>body{margin:0}</style></head><body><p>Hello</p></body></html>';
        const inp = document.getElementById('email_template_notification-translations');
        inp.value = JSON.stringify({ en: html, es: '<p>Hola</p>' });

        const parsed = helper.parseJson(inp.value, {});
        const snap = helper.snapshotSystemTemplates();

        expect(parsed.en).toBe(html);
        expect(parsed.es).toBe('<p>Hola</p>');
        expect(snap.email_template_notification.en).toBe(html);
        expect(snap.email_template_notification.es).toBe('<p>Hola</p>');
    });

    it('treats stored title/message metadata as compose_title/compose_message', () => {
        const helper = window.SettingsEmailTemplateChange;
        const initial = helper.snapshotCampaignMetadata();
        const collected = {
            campaign_template_general_announcement: {
                label: 'General',
                priority: 'normal',
                compose_title: 'Hello',
                compose_message: 'Body',
            },
        };

        expect(helper.metadataChanged(initial, collected)).toBe(false);

        collected.campaign_template_general_announcement.compose_title = 'Hola';
        expect(helper.metadataChanged(initial, collected)).toBe(true);
    });
});

/**
 * Inactive plugins 404 on /admin/plugins/<id>/settings, so the list must not
 * offer a live settings gear until the plugin is active.
 */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
const SCRIPT = readFileSync(path.join(ROOT, 'app/static/js/admin/plugin-management.js'), 'utf8');
const SAFE_DOM = readFileSync(path.join(ROOT, 'app/static/js/lib/safe-dom.js'), 'utf8');

const I18N = {
    title_view_details: 'View Details',
    title_settings: 'Settings',
    title_settings_inactive: 'Activate the plugin to open settings',
    title_deactivate: 'Deactivate',
    title_activate: 'Activate',
    title_reload: 'Reload',
    title_uninstall: 'Uninstall',
    status_active: 'Active',
    status_inactive: 'Inactive',
    notice_bundled: 'Bundled with the application',
    error_failed_load_plugins_prefix: 'Failed to load plugins:',
};

function mountPage() {
    document.body.innerHTML = `
        <meta name="csrf-token" content="test-csrf">
        <script type="application/json" id="plugin-mgmt-i18n">${JSON.stringify(I18N)}</script>
        <p id="total-plugins-count"></p>
        <p id="active-plugins-count"></p>
        <p id="field-types-count"></p>
        <p id="inactive-plugins-count"></p>
        <table><tbody id="plugins-table-body"></tbody></table>
        <div id="loading-spinner" class="hidden"></div>
    `;
}

async function loadManagement(plugins) {
    vi.stubGlobal('fetch', vi.fn(async () => ({
        ok: true,
        json: async () => ({ success: true, plugins }),
    })));
    window.eval(SAFE_DOM);
    window.eval(SCRIPT);
    document.dispatchEvent(new Event('DOMContentLoaded'));
    await vi.waitFor(() => {
        expect(document.querySelectorAll('#plugins-table-body tr').length).toBe(plugins.length);
    });
}

function settingsControl(pluginId) {
    const actions = document.querySelector(`.plugin-actions[data-plugin-name="${pluginId}"]`);
    return actions.querySelector('[data-action="settings"]')
        || Array.from(actions.querySelectorAll('[aria-disabled="true"]')).find((el) => el.querySelector('.fa-cog'));
}

describe('plugin management settings action', () => {
    beforeEach(() => {
        mountPage();
    });

    afterEach(() => {
        vi.unstubAllGlobals();
        vi.restoreAllMocks();
    });

    it('enables settings for an active plugin and disables it when inactive', async () => {
        await loadManagement([
            { plugin_id: 'global_award', display_name: 'Global Award', is_active: true, has_settings: true, version: '0.12.2' },
            { plugin_id: 'interactive_map', display_name: 'Interactive Map', is_active: false, has_settings: true, version: '1.0.0' },
        ]);

        const active = settingsControl('global_award');
        const inactive = settingsControl('interactive_map');

        expect(active.tagName).toBe('BUTTON');
        expect(active.getAttribute('data-action')).toBe('settings');
        expect(active.getAttribute('title')).toBe('Settings');

        expect(inactive.tagName).toBe('SPAN');
        expect(inactive.getAttribute('aria-disabled')).toBe('true');
        expect(inactive.getAttribute('title')).toBe('Activate the plugin to open settings');
        expect(inactive.querySelector('[data-action="settings"]')).toBeNull();
    });
});

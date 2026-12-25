/**
 * Change detection for System / Campaign email templates on /admin/settings.
 *
 * Hidden inputs use the HTML "default" value mode: assigning .value also updates
 * defaultValue and the value content attribute. Snapshot originals at page load
 * and compare canonical JSON; never treat defaultValue as the pre-edit baseline.
 */
(function (global) {
  'use strict';

  function decodeBasicEntities(s) {
    return String(s == null ? '' : s)
      .replace(/&quot;/g, '"')
      .replace(/&#34;/g, '"')
      .replace(/&#39;/g, "'")
      .replace(/&lt;/g, '<')
      .replace(/&gt;/g, '>')
      .replace(/&amp;/g, '&');
  }

  function parseJson(raw, fallback) {
    // Hidden input .value is already decoded by the browser. Never run the
    // payload through an HTML parser / decodeHtmlEntities: email-template JSON
    // contains tags, and DOMParser textContent would strip them on save.
    var text = raw == null ? '' : String(raw).trim();
    if (!text) return fallback;
    try {
      return JSON.parse(text);
    } catch (_) {
      try {
        return JSON.parse(decodeBasicEntities(text));
      } catch (__) {
        return fallback;
      }
    }
  }

  function sortKeysDeep(val) {
    if (val === null || typeof val !== 'object') return val;
    if (Array.isArray(val)) return val.map(sortKeysDeep);
    var out = {};
    Object.keys(val).sort().forEach(function (k) {
      out[k] = sortKeysDeep(val[k]);
    });
    return out;
  }

  function canonicalJson(val) {
    try {
      return JSON.stringify(sortKeysDeep(val == null ? {} : val));
    } catch (_) {
      return '{}';
    }
  }

  function normalizeLangMap(input) {
    var parsed = input;
    if (typeof parsed === 'string') parsed = parseJson(parsed, {});
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    var out = {};
    Object.keys(parsed).forEach(function (lang) {
      var val = parsed[lang];
      if (typeof val !== 'string') return;
      var trimmed = val.trim();
      if (!trimmed) return;
      out[String(lang)] = trimmed;
    });
    return out;
  }

  function collectLangMaps(selector) {
    var out = {};
    if (!selector || typeof document === 'undefined') return out;
    document.querySelectorAll(selector).forEach(function (inp) {
      var id = inp.id || '';
      if (!id || id.indexOf('-translations') === -1) return;
      var key = id.replace(/-translations$/, '');
      out[key] = normalizeLangMap(inp.value || '');
    });
    return out;
  }

  function normalizeCampaignMetadataRow(row) {
    var src = row && typeof row === 'object' && !Array.isArray(row) ? row : {};
    return {
      label: String(src.label || '').trim(),
      priority: String(src.priority || 'normal').trim() || 'normal',
      compose_title: String(src.compose_title || src.title || '').trim(),
      compose_message: String(src.compose_message || src.message || '').trim()
    };
  }

  function normalizeCampaignMetadataMap(raw) {
    var parsed = raw;
    if (typeof parsed === 'string') parsed = parseJson(parsed, {});
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    var out = {};
    Object.keys(parsed).forEach(function (key) {
      out[key] = normalizeCampaignMetadataRow(parsed[key]);
    });
    return out;
  }

  function snapshotCampaignMetadata() {
    if (typeof document === 'undefined') return {};
    var hidden = document.getElementById('campaign-template-metadata-json');
    return normalizeCampaignMetadataMap(hidden ? hidden.value : '{}');
  }

  function langMapsEqual(a, b) {
    return canonicalJson(a || {}) === canonicalJson(b || {});
  }

  function langMapsChanged(initial, current) {
    var keys = {};
    Object.keys(initial || {}).forEach(function (k) { keys[k] = true; });
    Object.keys(current || {}).forEach(function (k) { keys[k] = true; });
    return Object.keys(keys).some(function (k) {
      return !langMapsEqual(
        normalizeLangMap((initial || {})[k]),
        normalizeLangMap((current || {})[k])
      );
    });
  }

  function metadataChanged(initial, current) {
    return canonicalJson(normalizeCampaignMetadataMap(initial)) !==
      canonicalJson(normalizeCampaignMetadataMap(current));
  }

  global.SettingsEmailTemplateChange = {
    parseJson: parseJson,
    canonicalJson: canonicalJson,
    normalizeLangMap: normalizeLangMap,
    collectLangMaps: collectLangMaps,
    normalizeCampaignMetadataMap: normalizeCampaignMetadataMap,
    snapshotCampaignMetadata: snapshotCampaignMetadata,
    langMapsEqual: langMapsEqual,
    langMapsChanged: langMapsChanged,
    metadataChanged: metadataChanged,
    snapshotSystemTemplates: function () {
      return collectLangMaps('input[data-settings-email-template-hidden="1"]');
    },
    snapshotCampaignTemplates: function () {
      return collectLangMaps('input[data-campaign-email-template-hidden="1"]');
    }
  };
})(typeof window !== 'undefined' ? window : this);

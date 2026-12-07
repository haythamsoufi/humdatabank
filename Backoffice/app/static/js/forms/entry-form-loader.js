/* Entry form module loader (moved out of forms/entry_form/entry_form.html, FE-15).
 * Loaded with `defer` from the template, which sets data-entry-module to the versioned
 * static_url('js/forms/entry-form.js'). Behaviour is unchanged from the former inline script. */
(function() {
    'use strict';

    // Must be read synchronously: document.currentScript is null after the script returns.
    const ENTRY_MODULE_URL = (document.currentScript && document.currentScript.dataset.entryModule) || '';

    // Enable verbose module load logging by:
    // - URL: ?debugModules=1
    // - Console (persisted): window.debug.setModule('forms-loader', true); then reload
    const DEBUG_MODULES = (function() {
        try {
            const url = new URL(window.location.href);
            // Back-compat: humdb:debugModules=1 (and legacy ifrc: keys)
            const legacy = localStorage.getItem('humdb:debugModules') === '1' || localStorage.getItem('ifrc:debugModules') === '1';
            const persisted = localStorage.getItem('humdb:debug:module:forms-loader') === '1' || localStorage.getItem('ifrc:debug:module:forms-loader') === '1';
            return url.searchParams.get('debugModules') === '1' || legacy || persisted;
        } catch (e) { return false; }
    })();

    // Retry configuration
    const MAX_RETRIES = 2;
    const RETRY_DELAY = 1000; // 1 second

    // Critical modules that must load
    // URL (with ?v= cache-bust) is rendered by the template onto this script tag.
    const criticalModules = [ENTRY_MODULE_URL].filter(Boolean);

    // Compute an app-origin fallback URL for a CDN module URL.
    // When the storage-account CORS list is missing the current hostname
    // (e.g. a new staging domain), ES-module fetches from CDN are blocked
    // by the browser even though the server returns 200 — CORS headers are
    // absent so the browser rejects the response.  Retrying the same CDN
    // URL will never succeed in that case; loading from /static/ (same
    // origin) bypasses CORS entirely and keeps the form usable.
    // The import map already includes app-origin scopes (see static_import_map.py)
    // so relative imports inside the fallback module still get versioned URLs.
    function getAppOriginFallback(src) {
        const cdnBase = (typeof window !== 'undefined' && window.__staticCdnBase) || null;
        if (!cdnBase) return null;
        const srcNoQuery = src.replace(/\?.*$/, '');
        const normalizedCdn = cdnBase.replace(/\/$/, '');
        if (!srcNoQuery.startsWith(normalizedCdn + '/')) return null;
        const path = srcNoQuery.slice(normalizedCdn.length + 1);
        const version = (typeof window !== 'undefined' && window.ASSET_VERSION) || '';
        const fallback = '/static/' + path + (version ? '?v=' + version : '');
        if (fallback === src) return null; // already on app origin
        return fallback;
    }

    // Function to load a module with retry
    function loadModuleWithRetry(src, isCritical = false, retryCount = 0) {
        return new Promise((resolve, reject) => {
            const start = (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now();
            if (DEBUG_MODULES) {
                // eslint-disable-next-line no-console
                window.__clientDebug && window.__clientDebug(`[forms-loader] loading module${isCritical ? ' (critical)' : ''}:`, src, `attempt ${retryCount + 1}/${MAX_RETRIES + 1}`);
            }

            const script = document.createElement('script');
            script.type = 'module';
            script.src = src;

            script.onload = () => {
                const end = (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now();
                let cacheHint = 'unknown';
                try {
                    if (typeof performance !== 'undefined' && performance.getEntriesByName) {
                        const entries = performance.getEntriesByName(src) || [];
                        const e = entries.length ? entries[entries.length - 1] : null;
                        // transferSize === 0 is commonly memory/disk cache (or opaque), but it's the best hint we have.
                        if (e && typeof e.transferSize === 'number') {
                            cacheHint = e.transferSize === 0 ? 'cache' : 'network';
                        }
                    }
                } catch (_) { /* no-op */ }

                // Log only when forms-loader debug is on (debug.js modules['forms-loader'] / DEBUG_MODULES)
                if (DEBUG_MODULES) {
                    // eslint-disable-next-line no-console
                    window.__clientLog && window.__clientLog('✓ Module loaded:', src);
                    // eslint-disable-next-line no-console
                    window.__clientDebug && window.__clientDebug(`[forms-loader] loaded:`, src, `in ${Math.round(end - start)}ms`, `source=${cacheHint}`);
                }
                resolve();
            };

            script.onerror = (error) => {
                // eslint-disable-next-line no-console
                console.error('✗ Module load failed:', src, error);

                if (retryCount < MAX_RETRIES) {
                    // eslint-disable-next-line no-console
                    window.__clientLog && window.__clientLog(`Retrying ${src} (attempt ${retryCount + 1}/${MAX_RETRIES})...`);
                    setTimeout(() => {
                        loadModuleWithRetry(src, isCritical, retryCount + 1)
                            .then(resolve)
                            .catch(reject);
                    }, RETRY_DELAY * (retryCount + 1)); // Exponential backoff
                } else {
                    // All CDN retries exhausted.  Before giving up, attempt one load from
                    // the app origin — this sidesteps CORS issues that arise when the
                    // blob-storage CORS list doesn't include the current hostname (common
                    // on staging or when a new custom domain is added).
                    const fallbackSrc = getAppOriginFallback(src);
                    if (fallbackSrc) {
                        if (DEBUG_MODULES) {
                            // eslint-disable-next-line no-console
                            window.__clientDebug && window.__clientDebug('[forms-loader] CDN CORS failure suspected — trying app-origin fallback:', fallbackSrc);
                        }
                        loadModuleWithRetry(fallbackSrc, isCritical, 0)
                            .then(resolve)
                            .catch(reject);
                        return;
                    }
                    // eslint-disable-next-line no-console
                    console.error('Module load failed after retries:', src);
                    if (isCritical) {
                        // Critical module failed - trigger error detection
                        window.dispatchEvent(new CustomEvent('critical-module-failed', {
                            detail: { module: src }
                        }));
                        // Confirmed failure: show reload prompt in the loading box (generic message).
                        try {
                            if (window.__entryFormLoader && typeof window.__entryFormLoader.setError === 'function') {
                                window.__entryFormLoader.setError();
                            }
                        } catch (e) { /* no-op */ }
                    }
                    reject(new Error(`Failed to load module after ${MAX_RETRIES} retries: ${src}`));
                }
            };

            document.head.appendChild(script);
        });
    }

    // Load critical modules with retry
    Promise.all(criticalModules.map(src =>
        loadModuleWithRetry(src, true).catch(err => {
            console.error('Critical module failed:', err);
        })
    )).then(() => {
        if (DEBUG_MODULES) {
            // eslint-disable-next-line no-console
            window.__clientLog && window.__clientLog('All critical modules loaded');
        }
    });
})();

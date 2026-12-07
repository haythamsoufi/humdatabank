/**
 * jsdom implements window.scrollTo / Element.scrollTo as "not implemented"
 * stubs that print to stderr. Entry-form validation and pagination call them
 * after submit / page change; replace with no-ops for the whole suite.
 *
 * jsdom also omits CompressionStream, which form-builder saves use to keep
 * large matrix bodies under the WAF combined-argument limit.
 */
import { beforeEach } from 'vitest';
import { CompressionStream, DecompressionStream } from 'node:stream/web';

if (typeof globalThis.CompressionStream !== 'function') {
    globalThis.CompressionStream = CompressionStream;
}
if (typeof globalThis.DecompressionStream !== 'function') {
    globalThis.DecompressionStream = DecompressionStream;
}

function stubUnimplementedScroll() {
    if (typeof window !== 'undefined') {
        window.scrollTo = () => {};
        window.scroll = () => {};
    }
    if (typeof Element !== 'undefined' && Element.prototype) {
        Element.prototype.scrollTo = function scrollTo() {};
        Element.prototype.scroll = function scroll() {};
    }
}

stubUnimplementedScroll();
beforeEach(stubUnimplementedScroll);

// core/layout.html defines window.t / window.tf (UI translation lookup). Modules call them
// directly, so give jsdom the same English-identity behaviour the layout has for locale "en".
function installTranslationShim() {
    if (typeof window === 'undefined') return;
    if (typeof window.t !== 'function') {
        window.t = (key, fallback) => (fallback !== undefined ? fallback : key);
    }
    if (typeof window.tf !== 'function') {
        window.tf = (key, params) =>
            String(window.t(key)).replace(/%\((\w+)\)s/g, (m, k) =>
                params && Object.prototype.hasOwnProperty.call(params, k) ? String(params[k]) : m);
    }
}
installTranslationShim();
beforeEach(installTranslationShim);

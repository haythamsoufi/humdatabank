// Tells the service worker to drop any cached user data when the session ends (FE-14).
// - Clicking a logout link posts CLEAR_USER_DATA before navigation.
// - Any page rendered for an anonymous visitor (login page after logout / expiry) does the same.
// The worker (js/sw.js) only keeps static assets; this is defence in depth for entries written
// by older worker versions and for shared devices.
(function () {
    'use strict';

    if (!('serviceWorker' in navigator)) return;

    function clearUserData() {
        try {
            var controller = navigator.serviceWorker.controller;
            if (controller) {
                controller.postMessage({ type: 'CLEAR_USER_DATA' });
            }
        } catch (e) { /* no-op */ }
    }

    document.addEventListener('click', function (event) {
        var target = event.target;
        var link = target && target.closest ? target.closest('a[href]') : null;
        if (!link) return;
        var href = link.getAttribute('href') || '';
        if (/\/logout(?:[?#].*)?$/.test(href)) {
            clearUserData();
        }
    }, true);

    if (window.__userIsAuthenticated === false) {
        clearUserData();
    }
})();

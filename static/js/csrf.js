/*
 * csrf.js — ajoute automatiquement le jeton CSRF :
 *   - dans tous les formulaires method="POST" (champ caché csrf_token)
 *   - dans tous les fetch() / XMLHttpRequest same-origin non-GET (en-tête X-CSRFToken)
 * Le jeton est lu dans <meta name="csrf-token">, injecté par security.py.
 */
(function () {
    'use strict';
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (!meta) return;

    function token() { return meta.getAttribute('content'); }

    function sameOrigin(url) {
        try { return new URL(url, window.location.href).origin === window.location.origin; }
        catch (e) { return true; }
    }

    // ── Formulaires ──
    function addToken(form) {
        if (!form || String(form.method || 'get').toLowerCase() !== 'post') return;
        if (!sameOrigin(form.getAttribute('action') || window.location.href)) return;
        if (form.querySelector('input[name="csrf_token"]')) return;
        var input = document.createElement('input');
        input.type = 'hidden';
        input.name = 'csrf_token';
        input.value = token();
        form.appendChild(input);
    }
    document.addEventListener('submit', function (e) { addToken(e.target); }, true);

    // form.submit() ne déclenche pas l'évènement "submit"
    var nativeSubmit = HTMLFormElement.prototype.submit;
    HTMLFormElement.prototype.submit = function () {
        addToken(this);
        return nativeSubmit.apply(this, arguments);
    };

    // ── fetch ──
    if (window.fetch) {
        var nativeFetch = window.fetch;
        window.fetch = function (input, init) {
            init = init || {};
            var method = String(init.method || (input && input.method) || 'GET').toUpperCase();
            var url = typeof input === 'string' ? input : ((input && input.url) || '');
            if (['GET', 'HEAD', 'OPTIONS'].indexOf(method) === -1 && sameOrigin(url)) {
                var headers = new Headers(init.headers || (input && input.headers) || {});
                if (!headers.has('X-CSRFToken')) headers.set('X-CSRFToken', token());
                init.headers = headers;
            }
            return nativeFetch.call(this, input, init);
        };
    }

    // ── XMLHttpRequest ──
    var nativeOpen = XMLHttpRequest.prototype.open;
    var nativeSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (method, url) {
        this._csrfMethod = String(method || 'GET').toUpperCase();
        this._csrfUrl = url;
        return nativeOpen.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function () {
        if (['GET', 'HEAD', 'OPTIONS'].indexOf(this._csrfMethod) === -1 && sameOrigin(this._csrfUrl)) {
            try { this.setRequestHeader('X-CSRFToken', token()); } catch (e) {}
        }
        return nativeSend.apply(this, arguments);
    };
})();
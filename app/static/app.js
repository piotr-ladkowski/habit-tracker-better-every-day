/* Small enhancements. No framework, no inline script, no eval (CSP: script-src 'self'). */
(function () {
  'use strict';
  var lastTrigger = null;

  function rowOf(el) { return el && el.closest ? el.closest('[data-row]') : null; }
  function live(msg) { var l = document.getElementById('live'); if (l) l.textContent = msg; }
  function setMsg(row, state, text) {
    if (!row) { live(text); return; }
    row.setAttribute('data-save', state);
    var m = row.querySelector('.save-msg [data-msg]');
    if (m) m.textContent = text;
    var retry = row.querySelector('[data-retry]');
    if (retry) retry.hidden = state !== 'failed';
  }

  document.body.addEventListener('htmx:beforeRequest', function (e) {
    lastTrigger = e.detail.elt;
    setMsg(rowOf(e.detail.elt), 'pending', 'Zapisuję…');
  });

  // Never swap anything that is not an app fragment (e.g. a login page after Access expiry).
  document.body.addEventListener('htmx:beforeSwap', function (e) {
    var xhr = e.detail.xhr;
    var isFragment = xhr.getResponseHeader('X-Bed-Fragment') === '1';
    if (!isFragment) { e.detail.shouldSwap = false; e.detail.isError = true; return; }
    if (xhr.status === 409) { e.detail.shouldSwap = true; e.detail.isError = false; }
  });

  document.body.addEventListener('htmx:afterRequest', function (e) {
    var d = e.detail, row = rowOf(d.elt);
    var xhr = d.xhr;
    var msg = xhr && xhr.getResponseHeader ? xhr.getResponseHeader('X-Bed-Message') : null;
    if (msg) { try { msg = decodeURIComponent(msg); } catch (_) {} }
    if (d.successful && xhr.getResponseHeader('X-Bed-Fragment') === '1') {
      if (xhr.status === 409 && msg) live(msg);
      return;
    }
    var text;
    if (xhr && xhr.getResponseHeader('X-Bed-Auth') === 'required') {
      text = 'Sesja wygasła. Odśwież stronę i zaloguj się ponownie. Nic nie zapisano.';
    } else if (xhr && xhr.getResponseHeader('X-Bed-Csrf') === 'invalid') {
      text = 'Ta strona jest nieaktualna. Odśwież ją i spróbuj ponownie. Nic nie zapisano.';
    } else if (xhr && xhr.status === 503) {
      text = msg || 'Baza jest chwilowo zajęta. Nic nie zapisano. Spróbuj ponownie.';
    } else if (xhr && xhr.status >= 400 && msg) {
      text = msg;
    } else {
      text = 'Nie zapisano. Sprawdź połączenie i spróbuj ponownie.';
    }
    var r = row || rowOf(lastTrigger);
    setMsg(r, 'failed', text);
    live(text);
  });

  document.body.addEventListener('htmx:sendError', function () {
    setMsg(rowOf(lastTrigger), 'failed', 'Brak połączenia. Nic nie zapisano. Spróbuj ponownie.');
  });
  document.body.addEventListener('htmx:timeout', function () {
    setMsg(rowOf(lastTrigger), 'failed', 'Serwer nie odpowiedział. Nie wiem, czy zapisano. Odśwież widok.');
  });

  document.addEventListener('click', function (e) {
    var b = e.target.closest ? e.target.closest('[data-retry]') : null;
    if (b && lastTrigger) { e.preventDefault(); htmx.trigger(lastTrigger, lastTrigger.tagName === 'FORM' ? 'submit' : 'click'); }
  });

  // Icon picker: choosing a preset clears the custom emoji, typing an emoji clears the preset.
  document.addEventListener('change', function (e) {
    var t = e.target;
    if (t.name === 'icon' && t.type === 'radio') {
      var picker = t.closest('[data-icon-picker]');
      var custom = picker && picker.querySelector('[data-icon-custom]');
      if (custom) custom.value = '';
    }
  });
  document.addEventListener('input', function (e) {
    var t = e.target;
    if (t.hasAttribute && t.hasAttribute('data-icon-custom') && t.value.trim()) {
      var picker = t.closest('[data-icon-picker]');
      if (picker) picker.querySelectorAll('input[name="icon"]').forEach(function (r) { r.checked = false; });
    }
  });

  // Charts: the configuration is JSON in a data attribute (htmx strips <script> from fragments).
  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
  function initCharts(root) {
    if (typeof Chart === 'undefined') return;
    (root || document).querySelectorAll('canvas[data-chart]').forEach(function (cv) {
      if (cv.__chart) { cv.__chart.destroy(); }
      var raw = cv.getAttribute('data-config');
      if (!raw) return;
      var cfg = JSON.parse(raw);
      var text = css('--muted'), grid = css('--border');
      var palette = (cfg.colors || []).map(function (c) { return css(c) || c; });
      cfg.datasets.forEach(function (ds, i) {
        ds.borderColor = palette[i] || css('--accent'); ds.backgroundColor = palette[i] || css('--accent');
        ds.tension = 0; ds.pointRadius = 2; ds.borderWidth = 2;
        if (ds.dashed) ds.borderDash = [5, 4];
      });
      cv.__chart = new Chart(cv, {
        type: cfg.type || 'line',
        data: { labels: cfg.labels, datasets: cfg.datasets },
        options: {
          responsive: true, maintainAspectRatio: false, animation: false,
          scales: { y: { min: 0, max: cfg.max || 100, grid: { color: grid }, ticks: { color: text } },
                    x: { grid: { display: false }, ticks: { color: text, maxRotation: 0, autoSkip: true } } },
          plugins: { legend: { labels: { color: text } } }
        }
      });
    });
  }
  document.addEventListener('DOMContentLoaded', function () { initCharts(); });
  document.body.addEventListener('htmx:load', function (e) { initCharts(e.target); });
})();

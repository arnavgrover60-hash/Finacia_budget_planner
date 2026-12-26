/* Theme preference: light / dark / follow system.
   The first paint is handled by a tiny inline script in <head>; this file
   binds the switches, keeps the browser UI colour in sync and persists the
   choice to the signed-in user's profile. */
(function () {
  var KEY = "emi-theme";
  var root = document.documentElement;
  var mql = window.matchMedia("(prefers-color-scheme: dark)");

  function stored() {
    try { return localStorage.getItem(KEY); } catch (e) { return null; }
  }

  function resolve(pref) {
    if (pref === "system") return mql.matches ? "dark" : "light";
    return pref === "dark" ? "dark" : "light";
  }

  function currentPref() {
    return root.dataset.themePref || stored() || "system";
  }

  function syncButtons(pref) {
    document.querySelectorAll("[data-theme-set]").forEach(function (btn) {
      var on = btn.getAttribute("data-theme-set") === pref;
      btn.setAttribute("aria-pressed", on ? "true" : "false");
    });
    document.querySelectorAll("[data-theme-value]").forEach(function (el) {
      el.textContent = pref;
    });
  }

  function syncMeta(theme) {
    var meta = document.querySelector('meta[name="theme-color"]:not([media])');
    if (meta) meta.setAttribute("content", theme === "dark" ? "#0a1120" : "#0f172a");
  }

  function persistToServer(pref) {
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (!meta || !meta.content) return;
    if (root.dataset.auth !== "1") return;   // guests keep it in localStorage only
    fetch("/theme", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": meta.content },
      body: JSON.stringify({ theme: pref }),
      credentials: "same-origin"
    }).catch(function () { /* offline: localStorage still applies */ });
  }

  function apply(pref, options) {
    options = options || {};
    if (["light", "dark", "system"].indexOf(pref) === -1) pref = "system";
    var theme = resolve(pref);
    root.dataset.theme = theme;
    root.dataset.themePref = pref;
    if (options.persist !== false) {
      try { localStorage.setItem(KEY, pref); } catch (e) {}
    }
    syncButtons(pref);
    syncMeta(theme);
    if (options.push !== false) persistToServer(pref);
    document.dispatchEvent(new CustomEvent("themechange", { detail: { theme: theme, pref: pref } }));
  }

  document.addEventListener("click", function (event) {
    var btn = event.target.closest("[data-theme-set]");
    if (!btn) return;
    event.preventDefault();
    apply(btn.getAttribute("data-theme-set"));
  });

  if (mql.addEventListener) {
    mql.addEventListener("change", function () {
      if (currentPref() === "system") apply("system", { persist: false, push: false });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    var pref = stored() || currentPref();
    apply(pref, { persist: false, push: false });
  });

  window.EmiTheme = { apply: apply, resolve: resolve, current: currentPref };
})();

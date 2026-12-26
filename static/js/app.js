/* Small progressive enhancements: mobile nav, destructive-action confirms,
   password strength meters, copy buttons, PWA install + offline caching. */
(function () {
  "use strict";

  document.addEventListener("DOMContentLoaded", function () {
    /* ---- mobile navigation ------------------------------------------- */
    var toggle = document.querySelector("[data-nav-toggle]");
    var links = document.getElementById("primary-nav");
    if (toggle && links) {
      toggle.addEventListener("click", function () {
        var open = links.classList.toggle("open");
        toggle.setAttribute("aria-expanded", open ? "true" : "false");
      });
    }

    /* ---- confirm destructive submits (replaces inline onsubmit) ------ */
    document.addEventListener("submit", function (event) {
      var form = event.target;
      var message = form.getAttribute("data-confirm");
      if (message && !window.confirm(message)) {
        event.preventDefault();
      }
    });

    /* ---- password strength meters ------------------------------------ */
    document.querySelectorAll("[data-strength-for]").forEach(function (meter) {
      var input = document.getElementById(meter.getAttribute("data-strength-for"));
      if (!input) return;
      var label = document.querySelector('[data-strength-label="' + input.id + '"]');
      function score(value) {
        if (!value) return 0;
        var s = Math.min(value.length * 6, 50);
        if (/[a-z]/.test(value)) s += 10;
        if (/[A-Z]/.test(value)) s += 12;
        if (/\d/.test(value)) s += 12;
        if (/[^A-Za-z0-9]/.test(value)) s += 16;
        if (/(.)\1\1/.test(value)) s -= 15;
        if (value.length >= 14) s += 8;
        return Math.max(0, Math.min(100, s));
      }
      function update() {
        var value = input.value || "";
        var pct = score(value);
        var level = !value ? 0 : pct < 35 ? 1 : pct < 55 ? 2 : pct < 75 ? 3 : 4;
        meter.setAttribute("data-score", String(level));
        if (label) {
          label.textContent = !value ? "" :
            ["", "Weak", "Fair", "Good", "Strong"][level] + " · " + pct + "/100";
        }
      }
      input.addEventListener("input", update);
      update();
    });

    /* ---- language picker submits its form on change ------------------ */
    document.querySelectorAll("[data-lang-select]").forEach(function (select) {
      select.addEventListener("change", function () {
        if (select.form) select.form.submit();
      });
    });

    /* ---- brand colour presets --------------------------------------- */
    var colorInput = document.querySelector('input[name="brand_color"]');
    document.querySelectorAll("[data-brand-preset]").forEach(function (swatch) {
      swatch.addEventListener("click", function () {
        var value = swatch.getAttribute("data-brand-preset");
        if (colorInput) colorInput.value = value;
        var label = document.querySelector("[data-brand-value]");
        if (label) label.textContent = value;
      });
    });

    /* ---- copy to clipboard ------------------------------------------ */
    document.querySelectorAll("[data-copy]").forEach(function (button) {
      button.addEventListener("click", function () {
        var value = button.getAttribute("data-copy");
        var done = function () {
          var old = button.textContent;
          button.textContent = "Copied ✓";
          setTimeout(function () { button.textContent = old; }, 1600);
        };
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(value).then(done).catch(function () {});
        }
      });
    });

    /* ---- service worker (static shell + offline page only) ---------- */
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(function () {});
    }
  });
})();

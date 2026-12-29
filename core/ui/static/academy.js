/* Academy lesson player and catalog filters. Plain progressive enhancement: every section is readable without it. */
(function () {
  "use strict";
  function ready(fn) { if (document.readyState !== "loading") fn(); else document.addEventListener("DOMContentLoaded", fn); }

  function initSlides(root) {
    var list = root.querySelector("[data-academy-list]");
    var slides = list ? Array.prototype.slice.call(list.children) : [];
    var controls = root.querySelector("[data-academy-controls]");
    if (slides.length < 2 || !controls) return;
    var prev = controls.querySelector("[data-academy-prev]"), next = controls.querySelector("[data-academy-next]");
    var count = root.querySelector("[data-academy-count]"), bar = root.querySelector("[data-academy-progress]");
    var index = 0;
    controls.hidden = false;
    function show(i) {
      index = Math.max(0, Math.min(slides.length - 1, i));
      slides.forEach(function (s, n) { s.hidden = n !== index; });
      prev.disabled = index === 0; next.disabled = index === slides.length - 1;
      if (count) count.textContent = "Step " + (index + 1) + " of " + slides.length;
      if (bar) bar.style.width = Math.round(100 * (index + 1) / slides.length) + "%";
    }
    prev.addEventListener("click", function () { show(index - 1); });
    next.addEventListener("click", function () { show(index + 1); });
    root.addEventListener("keydown", function (e) {
      var t = e.target, tag = t && t.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (t && t.isContentEditable)) return;
      if (e.altKey || e.ctrlKey || e.metaKey) return;
      if (e.key === "ArrowRight") { show(index + 1); e.preventDefault(); }
      else if (e.key === "ArrowLeft") { show(index - 1); e.preventDefault(); }
    });
    root.tabIndex = -1;
    show(0);
  }

  function initCheck(box) {
    var answer = parseInt(box.getAttribute("data-answer"), 10);
    var feedback = box.querySelector("[data-academy-feedback]");
    var why = box.querySelector("[data-academy-explanation]");
    box.querySelectorAll("[data-academy-option]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var right = parseInt(btn.getAttribute("data-academy-option"), 10) === answer;
        feedback.hidden = false;
        feedback.textContent = right ? "Correct." : "Not quite. Try another, or read the explanation.";
        if (why && why.textContent.trim()) why.hidden = false;
        btn.setAttribute("aria-pressed", "true");
      });
    });
  }

  function initCopy() {
    document.querySelectorAll("[data-academy-copy]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var code = btn.parentNode.querySelector("code");
        if (!code || !navigator.clipboard) return;
        navigator.clipboard.writeText(code.textContent).then(function () {
          btn.textContent = "Copied"; setTimeout(function () { btn.textContent = "Copy"; }, 1500);
        });
      });
    });
  }

  function initFilters(nav) {
    var buttons = nav.querySelectorAll("[data-track]");
    function apply(track) {
      buttons.forEach(function (b) { b.setAttribute("aria-pressed", b.getAttribute("data-track") === track ? "true" : "false"); });
      document.querySelectorAll("[data-track-group]").forEach(function (g) {
        g.hidden = !!track && g.getAttribute("data-track-group") !== track;
      });
    }
    buttons.forEach(function (b) { b.addEventListener("click", function () { apply(b.getAttribute("data-track")); }); });
  }

  ready(function () {
    document.querySelectorAll("[data-academy-slides]").forEach(initSlides);
    document.querySelectorAll("[data-academy-check]").forEach(initCheck);
    document.querySelectorAll("[data-academy-filters]").forEach(initFilters);
    initCopy();
  });
})();

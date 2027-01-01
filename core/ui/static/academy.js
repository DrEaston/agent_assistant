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

  function initDiscussion(root) {
    var start = root.querySelector("button"), log = root.querySelector("div");
    var reply = root.querySelector("form"), input = reply.querySelector("textarea");
    var status = root.querySelector("[role=status]"), assess = root.querySelector("[data-academy-submit]");
    var turns = [], question = "";
    function line(text) {
      var p = document.createElement("p");
      p.textContent = text;
      log.appendChild(p);
    }
    async function ask() {
      start.hidden = reply.hidden = assess.hidden = true;
      status.textContent = "Asking Deeter with your subscription?";
      var controller = new AbortController();
      var timer = setTimeout(function () { controller.abort(); }, 100000);
      try {
        var result = await fetch(root.dataset.discussion, {
          method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify(turns), signal: controller.signal, redirect: "error"
        });
        if (!result.ok) throw new Error(String(result.status));
        question = (await result.json()).question;
        if (question && turns.length < 12) {
          line("Deeter: " + question);
          status.textContent = "Replies stay on this page until you submit for assessment.";
          reply.hidden = false;
          input.focus();
        } else {
          status.textContent = "Ready for independent assessment.";
          assess.hidden = false;
          assess.querySelector("button").focus();
        }
      } catch (error) {
        if (error.message === "409") {
          status.textContent = "Check your latest attempt before continuing.";
          return;
        }
        status.textContent = "Deeter is unavailable. Your replies are still on this page.";
        start.textContent = "Try again";
        start.hidden = false;
        assess.hidden = !turns.length;
      } finally {
        clearTimeout(timer);
      }
    }
    start.addEventListener("click", ask);
    reply.addEventListener("submit", function (event) {
      event.preventDefault();
      var text = input.value.trim();
      if (!text || reply.hidden) return;
      turns.push({question: question, reply: text});
      assess.elements.answer.value = JSON.stringify(turns.map(function (turn) { return turn.reply; }));
      line("You: " + text);
      input.value = "";
      ask();
    });
    root.hidden = false;
  }

  function initAttempt(form) {
    var button = form.querySelector("button");
    var status = form.querySelector("[role=status]");
    var answer = form.elements.answer;
    function announce(text) {
      status.textContent = text;
      status.focus();
      status.scrollIntoView({block: "center"});
    }
    async function post(url, step, body) {
      var controller = new AbortController();
      var timer = setTimeout(function () { controller.abort(); }, step === "save" ? 20000 : 100000);
      try {
        var response = await fetch(url, {
          method: "POST", body: body, signal: controller.signal,
          headers: {"X-Academy-Submit": step}, redirect: "error"
        });
        if (!response.ok) throw new Error(String(response.status));
        return await response.json();
      } finally {
        clearTimeout(timer);
      }
    }
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      if (button.disabled) return;
      if (answer && !answer.value.trim()) return announce("Enter an answer first.");
      if (answer && answer.id === "revision" && answer.value.trim() === answer.defaultValue.trim()) {
        return announce("Edit your answer before submitting a revision.");
      }
      button.disabled = true;
      var review = form.dataset.academyGrade;
      try {
        if (!review) {
          answer.readOnly = true;
          announce("Saving your answer…");
          var saved = await post(form.action, "save", new FormData(form));
          review = saved.review;
          if (!saved.grade) return location.replace(review);
        }
        // Refresh during grading must open the saved attempt, never replay a POST.
        history.replaceState(null, "", review + "?grading=1");
        announce("Answer saved. Grading with your subscription…");
        await post(review + "/grade", "grade");
      } catch (error) {
        if (!review) {
          answer.readOnly = false;
          button.disabled = false;
          announce(error.message === "409" ? "A newer attempt exists. Keep your edits and check the latest attempt."
            : "Could not confirm the save. Your answer is still here. Check your connection and try again.");
          return;
        }
        // A timeout can race a successful grade. Read the stored result either way.
      }
      location.replace(review + "#academy-result");
    });
    window.addEventListener("pageshow", function (event) {
      if (event.persisted && button.disabled) location.reload();
    });
    // A refresh can interrupt the browser's wait while the server finishes.
    // Only read the result here. A new grade always requires a user action.
    if (form.dataset.academyGrade && location.search === "?grading=1") {
      var remaining = 32;
      setTimeout(async function check() {
        if (button.disabled) return;
        try {
          var response = await fetch(form.dataset.academyGrade, {
            cache: "no-store", headers: {"X-Academy-Submit": "status"}
          });
          if ((await response.json()).graded) {
            location.replace(form.dataset.academyGrade + "#academy-result");
            return;
          }
        } catch (_) { /* Grade now remains available. */ }
        if (--remaining) setTimeout(check, 3000);
      }, 3000);
    }
  }

  ready(function () {
    document.querySelectorAll("[data-academy-slides]").forEach(initSlides);
    document.querySelectorAll("[data-academy-check]").forEach(initCheck);
    document.querySelectorAll("[data-academy-filters]").forEach(initFilters);
    if (window.fetch && window.AbortController) {
      document.querySelectorAll("[data-discussion]").forEach(initDiscussion);
      document.querySelectorAll("[data-academy-submit], [data-academy-grade]").forEach(initAttempt);
    }
    initCopy();
  });
})();

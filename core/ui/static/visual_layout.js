/* Applies a saved page layout (core/ui/page_layouts.py) to a [data-visual-canvas] container. Everyone's browser runs
   this; it only reorders, hides, offsets and colours blocks and sets plain text with textContent. The editor
   (visual_editor.js, admin only) uses the same render() so what you edit is what visitors see. */
(function () {
  "use strict";
  const TOKENS = {
    trainer: "var(--brand-blue)", kitchen: "var(--brand-orange)", studio: "var(--brand-magenta)",
    deeter: "var(--brand-indigo)", neutral: "var(--line-strong)", accent: "var(--accent)",
    border: "var(--line)", surface: "var(--panel)",
  };
  const HEX = /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i;
  const TEXT_SELECTOR = "h1,h2,h3,h4,p,li,[data-visual-text]";
  const color = (v) => (TOKENS[v] || (HEX.test(v || "") ? v : ""));

  function blocksOf(canvas) { return Array.from(canvas.querySelectorAll(":scope > [data-visual-block]")); }
  function editableTexts(block) {
    return Array.from(block.querySelectorAll(TEXT_SELECTOR)).filter((el) => !el.children.length && !el.closest(".ve-ui"));
  }
  function init(canvas) {
    if (canvas._ve) return canvas._ve;
    const blocks = blocksOf(canvas);
    const last = blocks[blocks.length - 1];
    const state = { originals: new Map(blocks.map((b) => [b.dataset.visualBlock, b])), ids: blocks.map((b) => b.dataset.visualBlock),
      after: last ? last.nextSibling : null, texts: new Map() };
    canvas._ve = state;
    return state;
  }
  function makeCustom(spec) {
    const el = document.createElement("section");
    el.className = "ve-custom ve-custom-" + spec.kind;
    el.dataset.visualBlock = spec.id;
    el.dataset.visualCustom = "1";
    const head = document.createElement(spec.kind === "header" ? "h2" : "h3");
    head.textContent = spec.title || "";
    el.appendChild(head);
    if (spec.kind !== "header" || spec.body) {
      const p = document.createElement("p");
      p.textContent = spec.body || "";
      el.appendChild(p);
    }
    return el;
  }
  function glow(target, style, page) {
    let g = target.querySelector(":scope > .ve-glow");
    const on = style && style.gradient_enabled && (style.gradient_alpha || 0) > 0;
    if (!on) { if (g) g.remove(); return; }
    if (!g) { g = document.createElement("span"); g.className = "ve-glow"; g.setAttribute("aria-hidden", "true"); target.insertBefore(g, target.firstChild); }
    g.classList.toggle("ve-glow-page", !!page);
    const a = style.gradient_alpha;
    const from = color(style.gradient_from) || color(style.accent_color) || TOKENS.deeter;
    const to = color(style.gradient_to) || TOKENS.studio;
    const mix = (c) => "color-mix(in srgb, " + c + " " + a + "%, transparent)";
    const kind = style.gradient_style || "sheen";
    const angle = Number.isFinite(style.gradient_angle) ? style.gradient_angle : 180;
    g.style.backgroundImage = kind === "glow" ? "radial-gradient(circle at 50% 0%, " + mix(from) + ", transparent 70%)"
      : kind === "linear" ? "linear-gradient(" + angle + "deg, " + mix(from) + ", " + mix(to) + ")"
      : "linear-gradient(" + angle + "deg, " + mix(from) + ", transparent 60%)";
  }
  function paint(el, style, page) {
    style = style || {};
    ["--ve-accent", "--ve-title", "--ve-border"].forEach((p) => el.style.removeProperty(p));
    const set = (prop, v) => { if (color(v)) el.style.setProperty(prop, color(v)); };
    set("--ve-accent", style.accent_color); set("--ve-title", style.title_color); set("--ve-border", style.border_color);
    el.classList.toggle("ve-styled", !!(style.accent_color || style.title_color || style.border_color || style.gradient_enabled));
    glow(el, style, page);
  }
  function render(canvas, layout, opts) {
    layout = layout || {};
    opts = opts || {};
    const state = init(canvas);
    canvas.querySelectorAll(":scope > [data-visual-custom]").forEach((el) => el.remove());
    const all = new Map(state.originals);
    (layout.custom || []).forEach((spec) => all.set(spec.id, makeCustom(spec)));
    const known = Array.from(all.keys());
    const order = (layout.order || []).filter((id) => all.has(id));
    known.forEach((id) => { if (!order.includes(id)) order.push(id); });
    order.forEach((id) => canvas.insertBefore(all.get(id), state.after));
    const wide = window.innerWidth >= 900;
    const free = layout.mode === "free" && wide;
    canvas.classList.toggle("ve-free", free);
    all.forEach((el, id) => {
      el.hidden = false;
      el.classList.toggle("ve-hidden", (layout.hidden || []).includes(id));
      const box = free ? (layout.free || {})[id] : null;
      el.style.transform = box ? "translate(" + box.x + "px," + box.y + "px)" : "";
      el.style.width = box && box.w ? box.w + "px" : "";
      el.style.maxWidth = box && box.w ? "none" : "";
      el.style.minHeight = box && box.h ? box.h + "px" : "";
      const z = (layout.z || {})[id];
      el.style.position = z ? "relative" : "";
      el.style.zIndex = z ? String(z) : "";
      editableTexts(el).forEach((t, i) => {
        const key = id + ":" + i;
        if (!state.texts.has(key)) state.texts.set(key, t.textContent);
        const edit = ((layout.texts || {})[id] || {})[String(i)];
        t.textContent = typeof edit === "string" ? edit : state.texts.get(key);
      });
      paint(el, (layout.styles || {})[id]);
    });
    paint(canvas, (layout.styles || {})._page, true);
    if (opts.onRendered) opts.onRendered(all);
    return all;
  }
  function autoApply() {
    document.querySelectorAll("[data-visual-canvas]").forEach((canvas) => {
      const holder = document.querySelector('script[type="application/json"][data-visual-layout="' + canvas.dataset.visualCanvas + '"]');
      if (!holder || canvas._veEditing) return;
      try { render(canvas, JSON.parse(holder.textContent)); } catch (e) { /* a bad layout never breaks the page */ }
    });
  }
  window.DieterVisual = { render, init, blocksOf, editableTexts, color, TOKENS };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", autoApply); else autoApply();
})();

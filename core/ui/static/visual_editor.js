/* Visual Edit Mode: click a block, drag it, resize it, edit its text, colour it, save it. Admin only: the server
   only adds this file (and the Edit button) for a signed-in admin. Needs visual_layout.js first. It builds a layout
   (structured data, see core/ui/page_layouts.py), shows it with the same render() visitors get, and saves it to
   /api/admin/page-layouts/<page>. No libraries. */
(function () {
  "use strict";
  const V = window.DieterVisual;
  const canvas = document.querySelector("[data-visual-canvas]");
  if (!V || !canvas || !document.querySelector("[data-visual-editor]")) return;
  const page = canvas.dataset.visualCanvas;
  const api = "/api/admin/page-layouts/" + encodeURIComponent(page);
  const SNAP = 16;
  const KINDS = { card: "Card", header: "Section Header", callout: "Callout", split: "2-Column Split", note: "Visual Note" };
  const SWATCHES = [["trainer", "Trainer blue"], ["kitchen", "Kitchen orange"], ["studio", "Studio magenta"], ["deeter", "Deeter indigo"], ["neutral", "Neutral"]];
  const empty = () => ({ mode: "flow", order: [], hidden: [], free: {}, z: {}, texts: {}, custom: [], styles: {} });
  let layout = empty(), saved = "", selected = null, editing = false, snap = true, clip = null;
  const undo = [], redo = [];
  const h = (tag, cls, text, attrs) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text) el.textContent = text;
    Object.entries(attrs || {}).forEach(([k, v]) => el.setAttribute(k, v));
    return el;
  };
  const btn = (label, fn, cls) => { const b = h("button", cls || "", label, { type: "button" }); b.addEventListener("click", fn); return b; };
  const clone = (o) => JSON.parse(JSON.stringify(o));

  /* ---- layout helpers ---- */
  const ids = () => Array.from(canvas.querySelectorAll(":scope > [data-visual-block]")).map((b) => b.dataset.visualBlock);
  const blockEl = (id) => canvas.querySelector(':scope > [data-visual-block="' + id + '"]');
  function commit(next, skipHistory) {
    if (!skipHistory) { undo.push(JSON.stringify(layout)); if (undo.length > 100) undo.shift(); redo.length = 0; }
    layout = next;
    show();
  }
  function show() {
    V.render(canvas, layout);
    canvas.classList.toggle("ve-editing", editing);
    if (selected && !blockEl(selected)) selected = null;
    canvas.querySelectorAll(".ve-selected").forEach((b) => b.classList.remove("ve-selected"));
    canvas.querySelectorAll(".ve-resize").forEach((r) => r.remove());
    const el = selected && blockEl(selected);
    if (el && editing) { el.classList.add("ve-selected"); if (layout.mode === "free") el.appendChild(h("span", "ve-resize ve-ui", "", { "aria-hidden": "true" })); }
    placeToolbar();
    refresh();
  }
  function mutate(fn) { const next = clone(layout); next.order = ids(); fn(next); commit(next); }
  const history = (from, to) => { if (!from.length) return; to.push(JSON.stringify(layout)); layout = JSON.parse(from.pop()); show(); };

  /* ---- chrome ---- */
  const bar = h("div", "ve-bar ve-ui", "", { role: "toolbar", "aria-label": "Visual Edit Mode" });
  const tool = h("div", "ve-tool ve-ui", "", { role: "toolbar", "aria-label": "Selected block" });
  const inspector = h("div", "ve-inspector ve-ui", "", { "aria-label": "Colour and gradient" });
  const status = h("span", "ve-status", "", { role: "status" });
  tool.hidden = inspector.hidden = true;
  document.body.append(bar, tool, inspector);
  const toggle = btn("Enter Edit Mode", () => setEditing(!editing), "ve-primary");
  const flow = btn("Snap Flow", () => setMode("flow")), free = btn("Free Canvas", () => setMode("free"));
  const snapBox = h("input", "", "", { type: "checkbox", checked: "" });
  snapBox.addEventListener("change", () => { snap = snapBox.checked; });
  const snapLabel = h("label", "ve-check"); snapLabel.append(snapBox, " 16px grid");
  const palette = h("select", "", "", { "aria-label": "Insert block" });
  palette.append(new Option("Insert block…", ""));
  Object.entries(KINDS).forEach(([k, label]) => palette.append(new Option(label, k)));
  palette.addEventListener("change", () => { if (palette.value) insert(palette.value); palette.value = ""; });
  const glowBtn = btn("Page glow", () => select("_page"));
  const live = [btn("Undo", () => history(undo, redo)), btn("Redo", () => history(redo, undo)), flow, free, snapLabel, palette, glowBtn,
    btn("Save Live", save, "ve-primary"), btn("Reset", reset), btn("Export JSON", exportJson)];
  bar.append(toggle, ...live, status);

  function setEditing(on) {
    editing = on;
    toggle.textContent = on ? "Exit Edit Mode" : "Enter Edit Mode";
    bar.classList.toggle("ve-on", on);
    if (!on) selected = null;
    show();
  }
  function setMode(mode) { if (layout.mode !== mode) { const n = clone(layout); n.order = ids(); n.mode = mode; commit(n); } }
  function say(text) { status.textContent = text; }
  function refresh() {
    flow.setAttribute("aria-pressed", String(layout.mode === "flow"));
    free.setAttribute("aria-pressed", String(layout.mode === "free"));
    live.forEach((b) => { b.hidden = !editing; });
    bar.querySelectorAll(".ve-check").forEach((c) => { c.hidden = !editing || layout.mode !== "free"; });
    inspector.hidden = !(editing && selected);
    if (!inspector.hidden) buildInspector();
  }

  /* ---- selection toolbar ---- */
  function placeToolbar() {
    const el = selected && selected !== "_page" && blockEl(selected);
    tool.hidden = !(editing && el);
    if (tool.hidden) return;
    const r = el.getBoundingClientRect();
    tool.style.top = Math.max(8, r.top + window.scrollY - 46) + "px";
    tool.style.left = Math.max(8, Math.min(r.left + window.scrollX, window.innerWidth - 330)) + "px";
  }
  [["▲ Up", () => move(-1)], ["▼ Down", () => move(1)], ["Duplicate", duplicate], ["Edit text", editText],
   ["Forward", () => zStep(1)], ["Back", () => zStep(-1)], ["Delete", del]].forEach(([l, fn]) => tool.append(btn(l, fn)));
  function select(id) { selected = id; show(); }
  function move(step) {
    mutate((n) => { const i = n.order.indexOf(selected), j = i + step; if (i < 0 || j < 0 || j >= n.order.length) return;
      n.order.splice(j, 0, n.order.splice(i, 1)[0]); });
  }
  function zStep(step) { mutate((n) => { n.z[selected] = Math.max(-5, Math.min(50, (n.z[selected] || 0) + step)); }); }
  function del() {
    const id = selected;
    mutate((n) => {
      if (id.startsWith("custom-")) { n.custom = n.custom.filter((c) => c.id !== id); n.order = n.order.filter((o) => o !== id); }
      else if (!n.hidden.includes(id)) n.hidden.push(id);
    });
    selected = null; show();
  }
  const newId = () => "custom-" + Math.random().toString(36).slice(2, 8);
  function insert(kind) {
    const id = newId();
    mutate((n) => { n.custom.push({ id, kind, title: KINDS[kind], body: kind === "header" ? "" : "Double-click to edit this text." });
      n.order.push(id); });
    select(id);
  }
  function duplicate() {
    const el = blockEl(selected); if (!el) return;
    const texts = V.editableTexts(el).map((t) => t.textContent.trim()).filter(Boolean);
    const id = newId();
    mutate((n) => { n.custom.push({ id, kind: "card", title: (texts[0] || "Copy").slice(0, 200), body: texts.slice(1, 4).join("\n").slice(0, 2000) });
      n.order.splice(n.order.indexOf(selected) + 1, 0, id); });
    select(id);
  }
  function editText() {
    const el = blockEl(selected), t = el && V.editableTexts(el)[0];
    if (t) startText(t); else say("Nothing to edit in this block.");
  }
  function startText(t) {
    const block = t.closest("[data-visual-block]");
    t.contentEditable = "plaintext-only"; if (t.contentEditable !== "plaintext-only") t.contentEditable = "true";
    t.classList.add("ve-typing"); t.focus();
    const done = () => {
      t.removeEventListener("blur", done); t.contentEditable = "false"; t.classList.remove("ve-typing");
      const id = block.dataset.visualBlock, text = t.textContent.replace(/[<>]/g, "").trim();
      if (id.startsWith("custom-")) {
        mutate((n) => { const spec = n.custom.find((c) => c.id === id); if (spec) { if (t.tagName === "P") spec.body = text; else spec.title = text; } });
      } else {
        const i = V.editableTexts(block).indexOf(t);
        mutate((n) => { (n.texts[id] = n.texts[id] || {})[String(i)] = text; });
      }
    };
    t.addEventListener("blur", done);
    t.addEventListener("keydown", (e) => { if (e.key === "Escape" || (e.key === "Enter" && !e.shiftKey)) { e.preventDefault(); t.blur(); } });
  }

  /* ---- colour & gradient inspector ---- */
  function styleOf(id) { return (layout.styles || {})[id] || {}; }
  function setStyle(patch) {
    mutate((n) => { n.styles[selected] = Object.assign({}, n.styles[selected] || {}, patch); });
  }
  function buildInspector() {
    const s = styleOf(selected), key = selected;
    if (inspector.dataset.for === key + JSON.stringify(s)) return;
    inspector.dataset.for = key + JSON.stringify(s);
    inspector.replaceChildren(h("strong", "", key === "_page" ? "Page glow" : "Colour & gradient"));
    const row = h("div", "ve-row");
    SWATCHES.forEach(([tok, label]) => { const b = btn("", () => setStyle({ accent_color: tok }), "ve-swatch"); b.title = label; b.setAttribute("aria-label", label);
      b.style.setProperty("--sw", V.TOKENS[tok]); b.setAttribute("aria-pressed", String(s.accent_color === tok)); row.append(b); });
    inspector.append(row);
    const picker = (label, field, fallback) => {
      const l = h("label", "ve-check", label + " "), i = h("input", "", "", { type: "color" });
      i.value = /^#[0-9a-f]{6}$/i.test(s[field] || "") ? s[field] : fallback;
      i.addEventListener("change", () => setStyle({ [field]: i.value })); l.append(i); return l;
    };
    inspector.append(picker("Accent", "accent_color", "#5149b8"), picker("Title", "title_color", "#eceef1"), picker("Border", "border_color", "#454b54"));
    inspector.append(btn("Copy style", () => { clip = clone(s); say("Style copied."); }),
      btn("Match copied", () => { if (clip) setStyle(clip); else say("Copy a block's style first."); }),
      btn("Clear style", () => mutate((n) => { delete n.styles[selected]; })));
    const g = h("label", "ve-check", "Gradient "), on = h("input", "", "", { type: "checkbox" });
    on.checked = !!s.gradient_enabled; on.addEventListener("change", () => setStyle({ gradient_enabled: on.checked, gradient_alpha: s.gradient_alpha || 12 })); g.append(on);
    const kind = h("select", "", "", { "aria-label": "Gradient style" });
    [["sheen", "Top sheen"], ["glow", "Radial glow"], ["linear", "Linear blend"]].forEach(([v, l]) => kind.append(new Option(l, v)));
    kind.value = s.gradient_style || "sheen"; kind.addEventListener("change", () => setStyle({ gradient_style: kind.value }));
    const tokenSelect = (field, label) => { const sel = h("select", "", "", { "aria-label": label });
      SWATCHES.concat([["accent", "Accent"]]).forEach(([v, l]) => sel.append(new Option(label + ": " + l, v)));
      sel.value = V.TOKENS[s[field]] ? s[field] : (field === "gradient_from" ? "deeter" : "studio");
      sel.addEventListener("change", () => setStyle({ [field]: sel.value })); return sel; };
    const angle = h("input", "", "", { type: "range", min: "0", max: "360", "aria-label": "Angle" }); angle.value = s.gradient_angle == null ? 180 : s.gradient_angle;
    angle.addEventListener("change", () => setStyle({ gradient_angle: +angle.value }));
    const alpha = h("input", "", "", { type: "range", min: "0", max: "30", "aria-label": "Intensity (0-30%)" }); alpha.value = s.gradient_alpha || 0;
    alpha.addEventListener("change", () => setStyle({ gradient_alpha: +alpha.value, gradient_enabled: +alpha.value > 0 }));
    inspector.append(g, kind, tokenSelect("gradient_from", "From"), tokenSelect("gradient_to", "To"), h("label", "ve-check", "Angle "), angle, h("label", "ve-check", "Intensity "), alpha);
  }

  /* ---- pointer: select, drag to reorder (flow), drag and resize (free) ---- */
  canvas.addEventListener("click", (e) => {
    if (!editing) return;
    const block = e.target.closest("[data-visual-block]");
    if (e.target.closest(".ve-typing")) return;
    e.preventDefault(); e.stopPropagation();
    if (block && block.parentNode === canvas && !e.target.closest(".ve-resize")) select(block.dataset.visualBlock);
  }, true);
  canvas.addEventListener("dblclick", (e) => {
    if (!editing) return;
    const t = e.target.closest("h1,h2,h3,h4,p,li,[data-visual-text]");
    if (t && !t.children.length && t.closest("[data-visual-block]")) { select(t.closest("[data-visual-block]").dataset.visualBlock); startText(t); }
  });
  let drag = null, marker = h("div", "ve-drop ve-ui");
  canvas.addEventListener("pointerdown", (e) => {
    if (!editing || e.button !== 0 || e.target.closest(".ve-typing")) return;
    const block = e.target.closest("[data-visual-block]");
    if (!block || block.parentNode !== canvas) return;
    const id = block.dataset.visualBlock, box = (layout.free || {})[id] || { x: 0, y: 0 };
    drag = { id, block, x: e.clientX, y: e.clientY, start: box, resize: !!e.target.closest(".ve-resize"), moved: false,
      w: block.offsetWidth, h: block.offsetHeight };
    block.setPointerCapture(e.pointerId);
  });
  const grid = (v) => (snap ? Math.round(v / SNAP) * SNAP : Math.round(v));
  canvas.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!drag.moved && Math.hypot(dx, dy) < 5) return;
    drag.moved = true;
    if (layout.mode === "free" && window.innerWidth >= 900) {
      const next = clone(layout), cur = next.free[drag.id] = Object.assign({}, drag.start);
      if (drag.resize) { cur.w = Math.max(80, grid(drag.w + dx)); cur.h = Math.max(60, grid(drag.h + dy)); }
      else { cur.x = grid(drag.start.x + dx); cur.y = grid(drag.start.y + dy); }
      drag.next = next; V.render(canvas, next); drag.block.classList.add("ve-selected");
    } else {
      const over = Array.from(canvas.querySelectorAll(":scope > [data-visual-block]")).filter((b) => b !== drag.block && !b.classList.contains("ve-hidden"))
        .find((b) => { const r = b.getBoundingClientRect(); return e.clientY < r.top + r.height / 2; });
      drag.before = over || null;
      canvas.insertBefore(marker, over || canvas.querySelector(".landing-foot") || null);
    }
  });
  canvas.addEventListener("pointerup", () => {
    if (!drag) return;
    const d = drag; drag = null; marker.remove();
    if (!d.moved) return;
    if (d.next) { selected = d.id; commit(d.next); }
    else { const order = ids().filter((i) => i !== d.id); const at = d.before ? order.indexOf(d.before.dataset.visualBlock) : order.length;
      order.splice(at, 0, d.id); const n = clone(layout); n.order = order; selected = d.id; commit(n); }
  });
  document.addEventListener("keydown", (e) => {
    if (!editing || e.target.closest("input,select,textarea,[contenteditable='true'],[contenteditable='plaintext-only']")) return;
    const mod = e.ctrlKey || e.metaKey;
    if (mod && e.key.toLowerCase() === "z") { e.preventDefault(); history(e.shiftKey ? redo : undo, e.shiftKey ? undo : redo); }
    else if (mod && e.key.toLowerCase() === "y") { e.preventDefault(); history(redo, undo); }
    else if ((e.key === "Delete" || e.key === "Backspace") && selected && selected !== "_page") { e.preventDefault(); del(); }
    else if (e.key === "Escape") { selected = null; show(); }
  });
  window.addEventListener("resize", placeToolbar);

  /* ---- save, reset, export ---- */
  async function call(method, body) {
    const res = await fetch(api, { method, credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "Couldn't reach Dieter.");
    return res.json();
  }
  async function save() {
    try { const out = await call("POST", { layout: Object.assign({}, layout, { order: ids() }) }); layout = out.layout; saved = JSON.stringify(layout); say("Saved. The live page now uses this layout."); show(); }
    catch (err) { say("Not saved: " + err.message); }
  }
  async function reset() {
    if (!window.confirm("Put this page back to its original layout?")) return;
    try { await call("DELETE"); undo.push(JSON.stringify(layout)); layout = empty(); saved = JSON.stringify(layout); say("Back to the original layout."); show(); }
    catch (err) { say("Couldn't reset: " + err.message); }
  }
  function exportJson() {
    const text = JSON.stringify({ page_key: page, layout: Object.assign({}, layout, { order: ids() }) }, null, 2);
    const a = h("a", "", "", { href: URL.createObjectURL(new Blob([text], { type: "application/json" })), download: page + "-layout.json" });
    document.body.append(a); a.click(); a.remove();
    if (navigator.clipboard) navigator.clipboard.writeText(text).then(() => say("Layout JSON downloaded and copied."), () => say("Layout JSON downloaded."));
  }
  window.addEventListener("beforeunload", (e) => { if (editing && JSON.stringify(layout) !== saved) { e.preventDefault(); e.returnValue = ""; } });
  call("GET").then((out) => { layout = Object.assign(empty(), out.layout || {}); saved = JSON.stringify(layout); show(); }, () => say("Couldn't load the saved layout."));
  refresh();
})();

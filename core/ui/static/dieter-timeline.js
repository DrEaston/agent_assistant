(() => {
  const root = document.querySelector("[data-timeline]");
  if (!root) return;
  const svg = root.querySelector("svg"), status = root.querySelector(".timeline-status"), NS = "http://www.w3.org/2000/svg";
  const W = 720, LEFT = 12, RIGHT = 12, TOP = 20, ROW = 30, GAP = 4, AXIS = 28;
  let data, hours = matchMedia("(max-width: 600px)").matches ? 6 : 24, pan = 0, zoom = 1;
  const el = (name, attrs = {}, text = "") => {
    const node = document.createElementNS(NS, name);
    Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, value));
    if (text) node.textContent = text;
    return node;
  };
  const label = build => build.report_id ? `#${build.report_id}` : (build.project_id ? "Project" : build.outcome.replace("_", " "));
  const usageText = build => {
    const usage = build.token_usage || {}, names = [["input_tokens", "input"], ["cached_input_tokens", "cached input"],
      ["cache_write_tokens", "cache write"], ["output_tokens", "output"], ["reasoning_tokens", "reasoning"]];
    const counts = names.map(([key, name]) => `${name}: ${usage[key] == null ? "Not available" : usage[key].toLocaleString()}`).join("; ");
    const sessions = (build.usage_sessions || []).map(session => {
      const id = session.session_id ? ` session ${session.session_id.slice(0, 8)}` : "";
      const model = session.model ? ` ${session.model}` : "";
      const duration = session.duration_seconds == null ? "" : `, ${Math.round(session.duration_seconds)}s`;
      return `${session.provider || "provider"}${model}, ${session.runner || "runner"}${id}${duration}`;
    }).join("; ");
    return `${counts}${sessions ? `. ${sessions}` : ". Usage: Not available"}`;
  };
  function arrange(builds) {
    return ["codex", "claude"].map(runner => {
      const selected = builds.filter(build => build.runner === runner), rows = [];
      selected.forEach(build => {
        let row = rows.findIndex(end => end <= build.start);
        if (row < 0) { row = rows.length; rows.push(0); }
        rows[row] = build.end; build.stack = row;
      });
      return { runner, builds: selected, rows: Math.max(rows.length, 1) };
    });
  }
  function draw() {
    if (!data) return;
    svg.replaceChildren();
    const end = data.now - pan * 3600, span = hours * 3600 / zoom, start = end - span;
    const visible = data.builds.filter(build => build.end >= start && build.start <= end), lanes = arrange(visible);
    let y = TOP; const laneY = {};
    lanes.forEach(lane => { laneY[lane.runner] = y; y += 20 + lane.rows * (ROW + GAP) + 12; });
    const height = y + AXIS;
    svg.setAttribute("viewBox", `0 0 ${W} ${height}`);
    const x = when => LEFT + Math.max(0, Math.min(1, (when - start) / span)) * (W - LEFT - RIGHT);
    const tick = span <= 3 * 3600 ? 1800 : span <= 12 * 3600 ? 3600 : span <= 2 * 86400 ? 3 * 3600 : 86400;
    for (let when = Math.ceil(start / tick) * tick; when <= end; when += tick) {
      const px = x(when), options = span > 2 * 86400 ? { weekday: "short" } : { hour: "numeric", minute: tick < 3600 ? "2-digit" : undefined };
      svg.append(el("line", { x1: px, y1: TOP, x2: px, y2: height - AXIS, class: "timeline-grid" }));
      svg.append(el("text", { x: px + 3, y: height - 8, class: "timeline-axis" }, new Date(when * 1000).toLocaleString([], options)));
    }
    lanes.forEach(lane => {
      const ly = laneY[lane.runner];
      svg.append(el("text", { x: LEFT, y: ly + 12, class: "timeline-lane-name" }, lane.runner === "codex" ? "Codex on laptop" : "Claude in cloud"));
      svg.append(el("rect", { x: LEFT, y: ly + 18, width: W - LEFT - RIGHT, height: lane.rows * (ROW + GAP), rx: 6, class: "timeline-lane" }));
      lane.builds.forEach(build => {
        const bx = x(Math.max(build.start, start)), width = Math.max(x(Math.min(build.end, end)) - bx, 3);
        const by = ly + 20 + build.stack * (ROW + GAP);
        const link = el("a", { href: build.url, class: "timeline-build-link", "aria-label": `${label(build)}, ${build.outcome}` });
        link.append(el("title", {}, `${label(build)} · ${usageText(build)}`));
        link.append(el("rect", { x: bx, y: by, width, height: ROW, class: `timeline-build timeline-build-${build.outcome}` }));
        if (width > 42) link.append(el("text", { x: bx + 5, y: by + 19, class: "timeline-bar-label" }, label(build)));
        svg.append(link);
      });
    });
    data.markers.filter(marker => marker.time >= start && marker.time <= end).forEach(marker => {
      const mx = x(marker.time);
      svg.append(el("line", { x1: mx, y1: 2, x2: mx, y2: TOP - 2, class: "timeline-marker" }));
      svg.append(el("text", { x: mx + 3, y: 9, class: "timeline-marker-label" }, `PR #${marker.pull_request}`));
    });
    const total = visible.reduce((sum, build) => sum + Object.values(build.token_usage || {}).reduce((part, value) => part + (value || 0), 0), 0);
    status.textContent = visible.length ? `${visible.length} build${visible.length === 1 ? "" : "s"} in view${total ? ` · ${total.toLocaleString()} attributable tokens` : " · token counts Not available"}` : "No builds in this range.";
  }
  root.querySelectorAll("[data-hours]").forEach(button => button.addEventListener("click", () => {
    hours = Number(button.dataset.hours); zoom = 1; pan = 0;
    root.querySelectorAll("[data-hours]").forEach(item => item.setAttribute("aria-pressed", String(item === button)));
    draw();
  }));
  let pointers = new Map(), lastDistance = 0, lastX = 0;
  svg.addEventListener("pointerdown", event => { svg.setPointerCapture(event.pointerId); pointers.set(event.pointerId, event.clientX); lastX = event.clientX; });
  // Dragging follows the finger: drag right to bring earlier hours in from the left (Dec 9, Curtis).
  svg.addEventListener("pointermove", event => {
    if (!pointers.has(event.pointerId)) return;
    pointers.set(event.pointerId, event.clientX); const xs = [...pointers.values()];
    if (xs.length === 2) {
      const distance = Math.abs(xs[0] - xs[1]);
      if (lastDistance) zoom = Math.max(1, Math.min(24, zoom * distance / lastDistance));
      lastDistance = distance;
    } else { pan = Math.max(0, pan + (event.clientX - lastX) / svg.clientWidth * hours / zoom); lastX = event.clientX; }
    draw();
  });
  const release = event => { pointers.delete(event.pointerId); lastDistance = 0; };
  svg.addEventListener("pointerup", release); svg.addEventListener("pointercancel", release);
  async function load() {
    try { const response = await fetch(root.dataset.source); if (!response.ok) throw Error(); data = await response.json(); draw(); }
    catch (_) { status.textContent = "Build history is unavailable right now."; }
  }
  load(); setInterval(load, 15000);
})();

(() => {
  const root = document.querySelector("[data-timeline]");
  if (!root) return;
  const svg = root.querySelector("svg"), status = root.querySelector(".timeline-status"), NS = "http://www.w3.org/2000/svg";
  const mobile = matchMedia("(max-width: 600px)").matches;
  const LEFT = 12, RIGHT = 12, TOP = 20;
  const ROW = mobile ? 44 : 30, GAP = mobile ? 8 : 4, AXIS = mobile ? 34 : 28;
  let data, hours = matchMedia("(max-width: 600px)").matches ? 6 : 24, pan = 0, zoom = 1, expandedMarkers = "";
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
  function arrange(builds, activeLanes = []) {
    const fixed = [["claude_duet", "Claude Duet"], ["claude_code", "Claude Code"], ["antigravity", "Antigravity"], ["deepseek", "DeepSeek"]];
    const groups = new Map(fixed.map(([key, name]) => [key, { key, name, builds: [], rows: 1 }]));
    activeLanes.forEach(lane => groups.set(lane.key, { ...lane, builds: [], rows: 1 }));
    builds.forEach(build => {
      const fallback = build.builder || (build.runner === "codex" ? "codex" : "claude_code");
      const key = build.lane_key || fallback;
      const name = build.lane_name || ({ claude_duet: "Claude Duet", claude_code: "Claude Code", codex: "Codex (slot unknown)" }[key] || key);
      if (!groups.has(key) && key !== "codex") groups.set(key, { key, name, builds: [], rows: 1 });
      if (!groups.has(key)) return; // Old records without a real slot are history, not another active lane.
      groups.get(key).builds.push(build);
    });
    const codex = [...groups.values()].filter(lane => lane.key.startsWith("codex"))
      .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
    return [...fixed.map(([key]) => groups.get(key)), ...codex];
  }
  function draw() {
    if (!data) return;
    svg.replaceChildren();
    const width = Math.max(280, Math.floor(root.getBoundingClientRect().width));
    const end = data.now - pan * 3600, span = hours * 3600 / zoom, start = end - span;
    const visible = data.builds.filter(build => build.end >= start && build.start <= end);
    const lanes = arrange(visible, data.active_lanes || []);
    let y = TOP; const laneY = {};
    lanes.forEach(lane => { laneY[lane.key] = y; y += 20 + lane.rows * (ROW + GAP) + 12; });
    const height = y + AXIS;
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    const x = when => LEFT + Math.max(0, Math.min(1, (when - start) / span)) * (width - LEFT - RIGHT);
    const tick = span <= 3 * 3600 ? 1800 : span <= 12 * 3600 ? 3600 : span <= 2 * 86400 ? 3 * 3600 : 86400;
    for (let when = Math.ceil(start / tick) * tick; when <= end; when += tick) {
      const px = x(when), options = span > 2 * 86400 ? { weekday: "short" } : { hour: "numeric", minute: tick < 3600 ? "2-digit" : undefined };
      svg.append(el("line", { x1: px, y1: TOP, x2: px, y2: height - AXIS, class: "timeline-grid" }));
      svg.append(el("text", { x: px + 3, y: height - 8, class: "timeline-axis" }, new Date(when * 1000).toLocaleString([], options)));
    }
    const buildPositions = new Map();
    lanes.forEach(lane => {
      const ly = laneY[lane.key];
      svg.append(el("text", { x: LEFT, y: ly + 12, class: "timeline-lane-name" }, lane.name));
      svg.append(el("rect", { x: LEFT, y: ly + 18, width: width - LEFT - RIGHT, height: lane.rows * (ROW + GAP), rx: 6, class: "timeline-lane" }));
      lane.builds.forEach(build => {
        const bx = x(Math.max(build.start, start)), width = Math.max(x(Math.min(build.end, end)) - bx, 3);
        const by = ly + 20;
        const position = { y: by, height: ROW, start: build.start, end: build.end };
        buildPositions.set(build.id, position);
        const attempts = buildPositions.get(build.build_id) || [];
        buildPositions.set(build.build_id, Array.isArray(attempts) ? [...attempts, position] : [attempts, position]);
        const stop = build.recovery_note ? build.recovery_note + " " :
          build.stop_source ? `Stopped by ${build.stopped_by} via ${build.stop_source}. ` : "";
        const link = el("a", { href: build.url, class: "timeline-build-link", "aria-label": `${label(build)}, ${build.outcome} ${stop}`.trim() });
        const failure = build.failure_reason ? `Failure: ${build.failure_reason.replaceAll("_", " ")}; recovery: ${(build.recovery_disposition || "none").replaceAll("_", " ")}; PR: ${build.pull_request_state}. ` : "";
        link.append(el("title", {}, `${label(build)} · ${stop || failure}${usageText(build)}`));
        link.append(el("rect", { x: bx, y: by, width, height: ROW, class: `timeline-build timeline-build-${build.outcome}` }));
        const buildLabel = label(build), labelWidth = buildLabel.length * (mobile ? 8 : 7) + 10;
        if (width >= labelWidth) link.append(el("text", { x: bx + 5, y: by + 19,
          class: "timeline-label timeline-bar-label" }, buildLabel));
        svg.append(link);
      });
    });
    const markerPoints = data.markers.filter(marker => marker.time >= start && marker.time <= end).map(marker => {
      const candidates = buildPositions.get(marker.build_id) || [];
      const position = (Array.isArray(candidates) ? candidates : [candidates])
        .find(item => marker.time >= item.start && marker.time <= item.end);
      return position ? { ...marker, x: x(marker.time), y: position.y,
        height: position.height, target: `build-${marker.build_id}` } : null;
    }).filter(Boolean).sort((a, b) => a.target.localeCompare(b.target) || a.x - b.x);
    const groups = [];
    markerPoints.forEach(marker => {
      const previous = groups[groups.length - 1];
      if (previous && previous.target === marker.target) {
        previous.markers.push(marker); previous.lastX = marker.x;
      } else groups.push({ target: marker.target, markers: [marker], lastX: marker.x });
    });
    groups.forEach(group => {
      const first = group.markers[0], key = `${group.target}-${group.markers.map(item => item.pull_request).join("-")}`;
      const gx = group.markers.reduce((sum, item) => sum + item.x, 0) / group.markers.length;
      const node = el("g", { class: "timeline-marker-group", role: "button", tabindex: "0",
        "aria-label": group.markers.map(item => `pull request ${item.pull_request}`).join(", ") });
      node.append(el("line", { x1: gx, y1: first.y, x2: gx, y2: first.y + first.height, class: "timeline-marker" }));
      if (group.markers.length > 1) node.append(el("text", { x: gx + 3, y: first.y + 12, class: "timeline-label timeline-marker-label" }, `${group.markers.length} PRs`));
      node.append(el("title", {}, group.markers.map(item => `PR #${item.pull_request}`).join(", ")));
      const toggle = event => { event.preventDefault(); expandedMarkers = expandedMarkers === key ? "" : key; draw(); };
      node.addEventListener("click", toggle);
      node.addEventListener("keydown", event => { if (event.key === "Enter" || event.key === " ") toggle(event); });
      svg.append(node);
      if (group.markers.length === 1 || expandedMarkers === key) group.markers.forEach((marker, index) => {
        const link = el("a", { href: `https://github.com/DrEaston/agent_assistant/pull/${marker.pull_request}`,
          target: "_blank", rel: "noopener", class: "timeline-marker-link" });
        link.append(el("text", { x: gx + 4, y: first.y + 20 + index * 13, class: "timeline-label timeline-marker-label" }, `#${marker.pull_request}`));
        svg.append(link);
      });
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
  new ResizeObserver(() => draw()).observe(root);
  load();
  setInterval(() => { if (!document.hidden) load(); }, 15000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
})();

/* VIGICam recordings card. No camera credentials, server clip storage, or autoplay. */
const COLORS = ["#80cfc2", "#e4bd77", "#9fafe4", "#dd99ae", "#a5c47f", "#c5a1dd"];
const PLAYBACK_SPEEDS = [1, 2, 4];
const DOWNLOAD_MEMORY_LIMIT = 128 * 1024 * 1024;
const MESSAGES = {
  playback_busy: "Playback in use", camera_playback_busy: "Camera playback in use",
  camera_unavailable: "Camera unavailable", no_recording: "No recording at this time",
  camera_timezone_unknown: "Camera timezone could not be read",
  recording_time_mismatch: "Camera returned a different recording",
  recording_timestamp_missing: "Recording time could not be verified",
  viewer_too_slow: "Playback stopped: connection too slow",
  stream_stalled: "Camera stream stalled", stream_disconnected: "Camera disconnected",
  not_playback_owner: "This viewer no longer owns playback",
  camera_client_limit: "Camera client-ID limit reached. No automatic retry.",
  camera_client_invalid: "Camera rejected its saved client ID. Playback needs investigation.",
  client_id_allocation_uncertain: "Camera did not confirm a client ID. Automatic allocation is blocked.",
  client_id_recovery_failed: "Camera client-ID recovery failed. Further automatic attempts are blocked.",
  recording_search_failed: "Camera could not search its recordings",
  incomplete_download: "Download incomplete. No file was saved.",
};
const label = (error) => MESSAGES[error] || String(error || "Recording unavailable").replaceAll("_", " ");
const el = (tag, text, attrs = {}) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
};
const button = (text, action, title) => {
  const node = el("button", text, {type: "button"});
  if (title) { node.title = title; node.setAttribute("aria-label", title); }
  node.addEventListener("click", action);
  return node;
};
let decoderPromise;
function decoder() {
  if (!decoderPromise) decoderPromise = new Promise((resolve, reject) => {
    if (window.mpegts) return resolve(window.mpegts);
    const script = document.createElement("script");
    script.src = new URL("./vendor/mpegts-1.8.0.js?v=0.8.4", import.meta.url).href;
    script.onload = () => resolve(window.mpegts);
    script.onerror = () => { decoderPromise = undefined; reject(new Error("Video player could not load")); };
    document.head.append(script);
  });
  return decoderPromise;
}

export class VigiRecordingsBase extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({mode: "open"});
    // getRandomValues also works on a local HTTP HA dashboard.
    this.viewer = crypto.randomUUID?.() || [...crypto.getRandomValues(new Uint8Array(16))].map(n => n.toString(16).padStart(2, "0")).join("");
    this.cameras = []; this.selected = []; this.catalogues = new Map();
    this.tiles = new Map(); this.players = new Map(); this.groups = {};
    this.stopping = new Map(); this.playSetup = null;
    this.timelineWork = null; this.needsSync = false; this.completedThrough = new Map(); this.failedCameras = new Set();
    this.skipGaps = true; this.initialPosition = true;
    this.playbackSpeed = 1;
    this.downloadJob = null; this.downloadUrl = null;
    this.epoch = Math.floor(Date.now() / 1000); this.generation = 0; this.navigation = 0; this.loading = false;
    this.playing = false; this.layout = "grid"; this.windowHours = 0;
    this.visibility = () => { if (document.hidden) this.stop(); else this.refresh(); };
    this.leaving = () => this.stop();
  }

  setConfig(config) { this.config = {...config}; }
  getCardSize() { return 10; }
  static getStubConfig() { return {title: "Recordings"}; }

  set hass(value) {
    const oldUser = this._hass?.user?.id;
    this._hass = value;
    if (typeof value.themes?.darkMode === "boolean") {
      this.style.colorScheme = value.themes.darkMode ? "dark" : "light";
    }
    if (oldUser && oldUser !== value.user?.id) {
      this.clearDownload();
      this.stop(); this.ready = false; this.started = false;
      this.shadowRoot.replaceChildren(); this.catalogues.clear(); this.tiles.clear();
    }
    if (this.isConnected && !this.started && value.user) this.init();
  }

  connectedCallback() {
    document.addEventListener("visibilitychange", this.visibility);
    window.addEventListener("pagehide", this.leaving);
    this.timer = setInterval(() => {
      if (!this.ready || document.hidden) return;
      if (this.followToday && this.day !== this.today()) this.changeDay(this.today(), true);
      else this.refresh();
    }, 60000);
    this.heartbeatTimer = setInterval(() => this.heartbeat(), 10000);
    if (this._hass && !this.started) this.init();
  }

  disconnectedCallback() {
    this.clearDownload();
    this.timelineResize?.disconnect();
    this.generation++; this.stop();
    clearInterval(this.timer); clearInterval(this.heartbeatTimer);
    document.removeEventListener("visibilitychange", this.visibility);
    window.removeEventListener("pagehide", this.leaving);
    this.started = false;
  }

  async request(method, suffix = "", body) {
    try { return await this._hass.callApi(method, `vigicam/recordings${suffix}`, body); }
    catch (error) { throw new Error(label(error?.body?.error || error?.error || "camera_unavailable")); }
  }

  today() { return new Intl.DateTimeFormat("en-CA", {timeZone: this.timezone, year: "numeric", month: "2-digit", day: "2-digit"}).format(new Date()); }
  clock(epoch = this.epoch) { return new Intl.DateTimeFormat(undefined, {timeZone: this.timezone, hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit"}).format(new Date(epoch * 1000)); }
  persist() {
    try { localStorage.setItem(this.storageKey, JSON.stringify({selected: this.selected, layout: this.layout, groups: this.groups, skipGaps:this.skipGaps, playbackSpeed:this.playbackSpeed})); } catch { /* Private browser storage may be unavailable. */ }
  }

  async init() {
    this.started = true;
    const userId = this._hass.user.id;
    try {
      const data = await this.request("GET");
      if (!this.isConnected || this._hass.user?.id !== userId) return;
      this.cameras = data.cameras; this.timezone = data.timezone;
      this.storageKey = `vigicam-recordings:${this._hass.user.id}:${this.config?.view_id || "main"}`;
      let saved;
      try { saved = JSON.parse(localStorage.getItem(this.storageKey)); } catch { /* Use first-visit defaults. */ }
      const choices = Array.isArray(saved?.selected) ? saved.selected : Array.isArray(this.config?.cameras) ? this.config.cameras : (this.cameras.length === 1 ? [this.cameras[0].id] : []);
      this.selected = choices.filter(id => this.cameras.some(camera => camera.id === id));
      this.layout = saved?.layout === "focus" ? "focus" : "grid";
      this.skipGaps = saved?.skipGaps !== false; this.initialPosition = true;
      this.playbackSpeed = PLAYBACK_SPEEDS.includes(saved?.playbackSpeed) ? saved.playbackSpeed : 1;
      this.groups = Object.fromEntries(Object.entries({...this.config?.groups, ...saved?.groups}).filter(([, ids]) => Array.isArray(ids)));
      this.day = this.today(); this.followToday = true; this.ready = true;
      this.build(); await this.refresh();
    } catch (error) {
      if (this._hass.user?.id !== userId) return;
      this.shadowRoot.replaceChildren(el("p", error.message), button("Retry", () => this.init()));
    }
  }

  build() {
    this.shadowRoot.innerHTML = `<style>
      :host{display:block;color:var(--primary-text-color,#e7eceb);font:14px/1.4 var(--primary-font-family,system-ui)}
      *{box-sizing:border-box}ha-card{display:block;overflow:hidden;background:var(--ha-card-background,#17201f)}
      header{display:flex;justify-content:space-between;align-items:center;padding:22px 24px 12px;gap:12px}
      h2{font-size:22px;letter-spacing:-.5px;margin:0}small,.muted{color:var(--secondary-text-color,#a5b3b0)}
      .eyebrow{text-transform:uppercase;letter-spacing:2px;font-size:10px;margin-bottom:4px;color:#80cfc2}
      .badge{border:1px solid #80cfc244;border-radius:18px;padding:5px 10px;color:#80cfc2;font-size:11px}
      button,input,select{font:inherit;color:inherit;border:1px solid var(--divider-color,#ffffff24);border-radius:7px;background:var(--secondary-background-color,#242e2c);padding:8px 11px}
      button{cursor:pointer;min-height:36px}button:hover{border-color:#80cfc2}button:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid #80cfc2;outline-offset:2px}
      button:disabled{opacity:.45;cursor:default}input[type=checkbox]{accent-color:#80cfc2}input[type=date]{color-scheme:dark;width:153px}
      .toolbar{display:flex;align-items:center;flex-wrap:wrap;gap:8px;padding:10px 24px}.spacer{flex:1}.primary{background:#80cfc2;color:#122321;font-weight:650}
      .time{font:600 18px ui-monospace,monospace;font-variant-numeric:tabular-nums}.notice{padding:0 24px 10px;color:var(--secondary-text-color,#a5b3b0);font-size:12px}
      details{margin:0 24px 14px;border:1px solid var(--divider-color,#ffffff20);border-radius:8px}summary{padding:10px 12px;cursor:pointer}
      .choices{padding:12px;display:flex;gap:10px;flex-wrap:wrap}.choices label{display:flex;align-items:center;gap:7px;min-height:34px;padding-right:12px}.search{width:min(100%,240px)}
      .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:10px;margin:0 24px 18px}
      .grid.focus{grid-template-columns:2fr 1fr}.grid.focus article:first-child{grid-row:span 2}.grid:empty{display:none}
      article{min-width:0;border:1px solid #ffffff20;border-radius:9px;overflow:hidden;background:#0e1514;color:#e7eceb}
      .tile-head{display:flex;align-items:center;gap:8px;padding:9px 12px;font-size:12px}.dot{width:7px;height:7px;border-radius:50%;flex-shrink:0}
      .viewport{position:relative;aspect-ratio:16/9;overflow:hidden;background:radial-gradient(ellipse at center,#1e2b28,#111918);touch-action:none;cursor:grab}
      video,canvas{display:block;width:100%;height:100%;object-fit:contain;transform-origin:50% 50%;pointer-events:none}canvas{position:absolute;inset:0}
      .status{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;padding:22px;text-align:center;font-size:13px;color:#adbbb7;pointer-events:none}
      .tile-footer{display:flex;align-items:center;flex-wrap:wrap;padding:6px 10px;gap:5px;min-height:43px}.tile-footer button{padding:2px 9px;min-height:28px;background:#26332f;color:#d3dfda;font-size:12px;flex-shrink:0}
      .tile-footer small{font-size:10px;min-width:0}.tile-footer>small{margin-right:auto;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
      .export-controls{display:flex;align-items:center;flex-wrap:wrap;gap:8px;padding:6px 10px 10px;font-size:12px}.export-controls a{color:#80cfc2}.export-message{flex:1;min-width:100px}
      .export-controls:has(.export-message:empty):has(a[hidden]){display:none}
      .zoom-controls{display:inline-flex;align-items:center;gap:5px;flex-shrink:0}.zoom-controls small{min-width:3.5ch;text-align:center;font-variant-numeric:tabular-nums}
      .empty{text-align:center;padding:56px 20px;border:1px dashed var(--divider-color,#ffffff24);border-radius:8px;margin:0 24px 18px}
      .empty strong{font-size:18px;display:block;margin-bottom:8px}.timeline{padding:10px 24px 24px;border-top:1px solid var(--divider-color,#ffffff18)}
      .tracks{margin-top:8px}.track{display:grid;grid-template-columns:130px 1fr;align-items:center;min-height:60px;gap:12px}.track-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px}.track-name .dot{display:inline-block;margin-right:6px}
      .track-lane{position:relative;height:56px;border-radius:5px;background:var(--secondary-background-color,#242e2c);overflow:hidden;cursor:grab;touch-action:pan-y;user-select:none}.tracks.dragging .track-lane,.tracks.dragging .clip{cursor:grabbing}.track-lane:focus-visible{outline:2px solid #80cfc2;outline-offset:2px}.clip{position:absolute;top:8px;height:40px;min-height:40px;min-width:3px;padding:0;border:0;border-radius:4px;opacity:.95;cursor:grab;touch-action:pan-y;color:#122321;font-size:11px;font-weight:600;white-space:nowrap}.clip-text{display:block;overflow:hidden;text-overflow:ellipsis;padding:0 5px;pointer-events:none}
      .playhead{position:absolute;top:0;bottom:0;width:2px;background:#fff;pointer-events:none;z-index:2}.ticks{display:flex;justify-content:space-between;font:10px ui-monospace,monospace;color:var(--secondary-text-color,#a5b3b0);padding-left:142px}
      .clip::before{content:"";position:absolute;inset:-10px -9px}.clip:hover{opacity:1;box-shadow:0 0 0 2px #ffffff88}.clip:focus-visible{outline:2px solid #fff;outline-offset:3px}
      .timeline-hint{font-size:11px;color:var(--secondary-text-color,#a5b3b0);margin:10px 0}.timeline-title{display:flex;align-items:center;flex-wrap:wrap;gap:8px;font-size:12px}.timeline-title select{margin-left:auto;font-size:12px}
      .playback-controls{display:flex;align-items:center;flex-wrap:wrap;gap:8px;padding:6px 0 16px}.playback-controls .time{margin-left:auto}.speed-label{display:inline-flex;align-items:center;gap:7px;font-size:12px}.speed-message{font-size:12px;color:#edb3a8}
      .overview{margin:12px 0}.overview-lane{position:relative;min-height:32px;display:flex;flex-direction:column;gap:2px;padding:5px 0;background:#0e1514;border-radius:4px;cursor:pointer}.overview-band{position:relative;height:4px;flex-shrink:0}.overview-event{position:absolute;height:100%;min-width:2px;pointer-events:none}.overview-window{position:absolute;top:0;bottom:0;min-width:6px;border:1px solid #fff9;background:#ffffff14;pointer-events:none}.overview-lane:focus-visible{outline:2px solid #80cfc2;outline-offset:2px}
      .error{color:#edb3a8}.hidden,[hidden]{display:none!important}
      @media(max-width:600px){header{padding:18px 14px 8px}.toolbar{padding:8px 14px}.grid,details,.empty{margin-left:14px;margin-right:14px}.grid.focus{grid-template-columns:1fr}.grid.focus article:first-child{grid-row:auto}.timeline{padding:12px 14px}.track{grid-template-columns:84px 1fr;gap:8px}.ticks{padding-left:92px}.notice{padding-left:14px}.badge{display:none}.time{font-size:16px}}
    </style>`;
    const card = el("ha-card"); this.shadowRoot.append(card);
    const header = el("header"), heading = el("div");
    heading.append(el("div", "CAMERA ARCHIVE", {class: "eyebrow"}), el("h2", this.config?.title || "Recordings"));
    header.append(heading, el("span", "SD recordings · preview", {class: "badge"})); card.append(header);
    const toolbar = el("div", undefined, {class: "toolbar"});
    this.playButton = button("▶ Play", () => this.playing ? this.pause() : this.play()); this.playButton.className = "primary";
    this.dateInput = el("input", undefined, {type: "date", "aria-label": "Recording date"}); this.dateInput.value = this.day;
    this.dateInput.addEventListener("change", () => { if (this.dateInput.value) this.changeDay(this.dateInput.value); });
    this.timeLabel = el("span", this.clock(), {class: "time"});
    toolbar.append(this.dateInput, button("Today", () => this.changeDay(this.today(), true)),
      button("↻", () => this.refresh(true), "Refresh recordings"));
    card.append(toolbar, el("div", `Times in ${this.timezone} · Video starts only when you press Play`, {class: "notice"}));
    this.chooser = el("details"); this.chooser.open = this.selected.length === 0;
    this.summary = el("summary"); this.chooser.append(this.summary);
    const tools = el("div", undefined, {class: "choices"});
    this.search = el("input", undefined, {type: "search", placeholder: "Find a camera…", "aria-label": "Find a camera", class: "search"});
    this.search.addEventListener("input", () => this.renderChoices());
    this.groupSelect = el("select", undefined, {"aria-label": "Saved camera group"});
    this.groupSelect.addEventListener("change", () => { if (this.groupSelect.value) this.select(this.groups[this.groupSelect.value]); });
    tools.append(this.search, button("All", () => this.select(this.cameras.map(c => c.id))), button("Clear", () => this.select([])),
      this.groupSelect, button("Save group", () => { const name = window.prompt("Name this camera group"); if (name?.trim()) { this.groups[name.trim()] = [...this.selected]; this.persist(); this.renderGroups(); } }));
    this.choices = el("div", undefined, {class: "choices"}); this.chooser.append(tools, this.choices); card.append(this.chooser);
    const viewTools = el("div", undefined, {class: "toolbar"});
    this.coverage = el("small", "Select cameras to load their recordings");
    viewTools.append(this.coverage, el("span", undefined, {class: "spacer"}), button("Grid / Focus", () => { this.layout = this.layout === "grid" ? "focus" : "grid"; this.grid.className = `grid ${this.layout}`; this.persist(); }));
    card.append(viewTools);
    this.grid = el("div", undefined, {class: `grid ${this.layout}`}); card.append(this.grid);
    this.empty = el("div", undefined, {class: "empty"});
    this.empty.append(el("strong", "Where would you like to look?"), el("span", "Choose one camera, a group, or all cameras to see today's recordings.")); card.append(this.empty);
    const timeline = el("section", undefined, {class: "timeline", "aria-label": "Recording timeline"});
    const playbackControls = el("div", undefined, {class:"playback-controls", role:"group", "aria-label":"Playback controls"});
    const speedLabel = el("label", "Speed", {class:"speed-label"});
    this.speedSelect = el("select", undefined, {"aria-label":"Playback speed", title:"Camera playback speed; higher speeds show fewer frames"});
    for (const speed of PLAYBACK_SPEEDS) this.speedSelect.append(el("option", `${speed}×`, {value:speed}));
    this.speedSelect.value = String(this.playbackSpeed);
    this.speedSelect.addEventListener("change", () => this.setPlaybackSpeed(Number(this.speedSelect.value)));
    speedLabel.append(this.speedSelect);
    this.speedMessage = el("span", "", {class:"speed-message", role:"status"});
    playbackControls.append(this.playButton, speedLabel, this.speedMessage, this.timeLabel);
    const title = el("div", undefined, {class: "timeline-title"});
    const zoom = el("select", undefined, {"aria-label": "Timeline window"});
    for (const [value, text] of [[0,"Fit short events"], [24, "24 hours"], [6, "6 hours"], [1, "1 hour"], [0.25, "15 minutes"], [1/12, "5 minutes"], [1/60, "1 minute"]]) zoom.append(el("option", text, {value}));
    zoom.value = String(this.windowHours);
    zoom.onchange = () => { this.windowHours = Number(zoom.value); this.renderTimeline(); };
    title.append(el("strong", "Recording coverage"), button("Next event →", () => this.jumpEvent(false)), button("Latest", () => this.jumpEvent(true)), zoom);
    const skipLabel = el("label"), skip = el("input", undefined, {type:"checkbox"}); skip.checked = this.skipGaps;
    skip.addEventListener("change", () => { this.skipGaps = skip.checked; this.persist(); this.seek(this.epoch); });
    skipLabel.append(skip, " Skip gaps"); title.insertBefore(skipLabel, zoom);
    this.ticks = el("div", undefined, {class: "ticks"}); this.tracks = el("div", undefined, {class: "tracks"});
    this.overview = el("div", undefined, {class:"overview track"});
    this.overviewSignature = null;
    const overviewName = el("span", "Day overview", {class:"track-name"});
    this.overviewLane = el("div", undefined, {class:"overview-lane", role:"slider", tabindex:"0", "aria-label":"Day overview"});
    this.overview.append(overviewName, this.overviewLane);
    this.overviewLane.addEventListener("click", event => {
      const day = this.dayCoverage(); if (!day) return;
      const rect = this.overviewLane.getBoundingClientRect();
      this.seek(Math.max(day.start, Math.min(day.end - 1, day.start + (event.clientX - rect.left) / rect.width * (day.end - day.start))));
    });
    this.overviewLane.addEventListener("keydown", event => {
      const day = this.dayCoverage(); if (!day) return;
      const target = {ArrowLeft:this.epoch - 60, ArrowRight:this.epoch + 60, Home:day.start, End:day.end - 1}[event.key];
      if (target !== undefined) { event.preventDefault(); this.seek(Math.max(day.start, Math.min(day.end - 1, target))); }
    });
    this.timelineGestures();
    timeline.append(playbackControls, title, this.overview, el("p", "Tap the day overview to navigate · drag the detailed rows beneath the white line", {class: "timeline-hint"}), this.ticks, this.tracks); card.append(timeline);
    this.timelineResize?.disconnect();
    let timelineWidth = 0;
    this.timelineResize = new ResizeObserver(entries => {
      const width = entries[0].contentRect.width;
      if (Math.abs(width - timelineWidth) > 1) { timelineWidth = width; this.renderTimeline(); }
    });
    this.timelineResize.observe(this.tracks);
    this.renderGroups(); this.renderChoices(); this.renderTiles(); this.renderTimeline();
  }

  renderGroups() {
    this.groupSelect.replaceChildren(el("option", "Saved groups", {value: ""}));
    for (const name of Object.keys(this.groups)) this.groupSelect.append(el("option", name, {value: name}));
  }

  renderChoices() {
    this.summary.textContent = `Cameras · ${this.selected.length} of ${this.cameras.length} selected`;
    this.choices.replaceChildren();
    const query = (this.search.value || "").toLowerCase();
    this.cameras.filter(camera => camera.name.toLowerCase().includes(query)).forEach(camera => {
      const row = el("label"), checkbox = el("input", undefined, {type: "checkbox"}); checkbox.checked = this.selected.includes(camera.id);
      checkbox.onchange = () => this.select(checkbox.checked ? [...this.selected, camera.id] : this.selected.filter(id => id !== camera.id));
      row.append(checkbox, el("span", camera.name + (camera.enabled ? "" : " · viewer disabled"))); this.choices.append(row);
    });
  }

  async select(ids) {
    this.timelineDrag = null;
    const navigation = ++this.navigation;
    this.selected = [...new Set(ids)].filter(id => this.cameras.some(c => c.id === id));
    await this.stop(false);
    if (navigation !== this.navigation) return;
    this.generation++;
    this.persist(); this.renderChoices(); this.renderTiles(); this.renderTimeline();
    if (!this.selected.length) this.coverage.textContent = "No cameras selected";
    await this.refresh();
  }

  renderTiles() {
    for (const [id, tile] of this.tiles) if (!this.selected.includes(id)) { tile.node.remove(); this.tiles.delete(id); }
    for (const id of this.selected) {
      if (this.tiles.has(id)) { this.grid.append(this.tiles.get(id).node); continue; }
      const camera = this.cameras.find(c => c.id === id), node = el("article");
      const head = el("div", undefined, {class: "tile-head"}), dot = el("span", undefined, {class: "dot"}); dot.style.background = this.color(id);
      head.append(dot, el("strong", camera.name), el("span", undefined, {class: "spacer"}), button("Focus", () => { this.grid.prepend(node); this.layout = "focus"; this.grid.className = "grid focus"; this.persist(); }));
      const viewport = el("div", undefined, {class: "viewport", tabindex: "0", "aria-label": `${camera.name}: drag to pan, plus/minus to zoom, zero to fit`});
      const video = el("video", undefined, {playsinline: "", preload: "none"}); video.muted = true;
      video.defaultPlaybackRate = video.playbackRate = 1;
      const still = el("canvas"); still.hidden = true;
      const status = el("div", "Select a recording on the timeline", {class: "status"}); viewport.append(video, still, status);
      const footer = el("div", undefined, {class: "tile-footer"}), stamp = el("small", "No stream open"), zoomLabel = el("small", "1×");
      const tile = {node, viewport, video, still, status, stamp, zoomLabel, zoom: 1, x: 0, y: 0, pointers: new Map()};
      const zoomControls = el("div", undefined, {class: "zoom-controls", role: "group", "aria-label": "Digital zoom"});
      zoomControls.append(button("−", () => this.zoom(tile, tile.zoom / 1.4), "Zoom out"), zoomLabel,
        button("+", () => this.zoom(tile, tile.zoom * 1.4), "Zoom in"), button("Fit", () => this.zoom(tile, 1), "Reset digital zoom"));
      const exports = el("div", undefined, {class:"export-controls"});
      tile.downloadButton = button("Download", () => this.downloadRecording(id), `Download selected recording from ${camera.name}`);
      tile.downloadMessage = el("span", "", {class:"export-message", role:"status"});
      tile.saveLink = el("a", "Save file"); tile.saveLink.hidden = true;
      footer.append(stamp, tile.downloadButton, zoomControls);
      exports.append(tile.downloadMessage, tile.saveLink);
      node.append(head, viewport, footer, exports); this.grid.append(node); this.tiles.set(id, tile); this.gestures(tile);
      video.addEventListener("timeupdate", () => this.updateTime(id));
      video.addEventListener("progress", () => {
        if (this.players.has(id) && video.buffered.length && video.buffered.end(video.buffered.length - 1) - video.currentTime > 30) {
          status.textContent = "Playback stopped: camera is sending faster than this viewer can play";
          this.failedCameras.add(id); this.stopOne(id); this.schedulePlayback();
        }
      });
      video.addEventListener("playing", () => { status.textContent = ""; });
      video.addEventListener("waiting", () => { if (this.players.has(id)) status.textContent = "Buffering…"; });
      video.addEventListener("ended", () => { if (video.ended) this.finishCamera(id); });
    }
    this.empty.hidden = this.selected.length > 0; this.updateDownloadControls();
  }

  color(id) { return COLORS[this.cameras.findIndex(c => c.id === id) % COLORS.length]; }
  zoom(tile, value, cx = 0, cy = 0) {
    const next = Math.max(1, Math.min(8, value)), ratio = next / tile.zoom;
    tile.x = cx - (cx - tile.x) * ratio; tile.y = cy - (cy - tile.y) * ratio; tile.zoom = next; this.transform(tile);
  }
  transform(tile) {
    const width = tile.viewport.clientWidth, height = tile.viewport.clientHeight;
    const aspect = tile.video.videoWidth ? tile.video.videoWidth / tile.video.videoHeight :
      (!tile.still.hidden && tile.still.width ? tile.still.width / tile.still.height : width / height);
    const maxX = Math.max(0, Math.min(width, height * aspect) * tile.zoom - width) / 2;
    const maxY = Math.max(0, Math.min(height, width / aspect) * tile.zoom - height) / 2;
    tile.x = Math.max(-maxX, Math.min(maxX, tile.x)); tile.y = Math.max(-maxY, Math.min(maxY, tile.y));
    tile.video.style.transform = `translate(${tile.x}px,${tile.y}px) scale(${tile.zoom})`;
    tile.still.style.transform = tile.video.style.transform; tile.zoomLabel.textContent = `${tile.zoom.toFixed(1)}×`;
  }
  gestures(tile) {
    const view = tile.viewport;
    view.addEventListener("wheel", event => { event.preventDefault(); const box = view.getBoundingClientRect(); this.zoom(tile, tile.zoom * Math.exp(-event.deltaY * .002), event.clientX - box.left - box.width / 2, event.clientY - box.top - box.height / 2); }, {passive: false});
    view.addEventListener("keydown", event => { if (["+", "=", "-", "0", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) event.preventDefault();
      if (event.key === "+" || event.key === "=") this.zoom(tile, tile.zoom * 1.4);
      if (event.key === "-") this.zoom(tile, tile.zoom / 1.4);
      if (event.key === "0") this.zoom(tile, 1);
      if (event.key === "ArrowLeft") tile.x += 25; if (event.key === "ArrowRight") tile.x -= 25;
      if (event.key === "ArrowUp") tile.y += 25; if (event.key === "ArrowDown") tile.y -= 25; this.transform(tile);
    });
    view.addEventListener("pointerdown", event => { view.setPointerCapture(event.pointerId); tile.pointers.set(event.pointerId, [event.clientX, event.clientY]); });
    view.addEventListener("pointermove", event => {
      if (!tile.pointers.has(event.pointerId)) return;
      const old = tile.pointers.get(event.pointerId), before = [...tile.pointers.values()];
      tile.pointers.set(event.pointerId, [event.clientX, event.clientY]);
      if (tile.pointers.size === 1) { tile.x += event.clientX - old[0]; tile.y += event.clientY - old[1]; this.transform(tile); }
      if (tile.pointers.size === 2) { const after = [...tile.pointers.values()], distance = points => Math.hypot(points[0][0] - points[1][0], points[0][1] - points[1][1]);
        const previous = distance(before); if (previous > 0) this.zoom(tile, tile.zoom * distance(after) / previous); }
    });
    for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) view.addEventListener(name, event => tile.pointers.delete(event.pointerId));
  }

  async refresh(force = false) {
    if (!this.ready || !this.isConnected || document.hidden || this.loading) return;
    this.loading = true; const generation = this.generation, day = this.day;
    this.coverage.textContent = this.selected.length ? "Loading recording coverage…" : "No cameras selected";
    // Small worker pool: selecting twelve cameras must not create a burst of requests.
    const pending = [...this.selected];
    const worker = async () => {
      while (pending.length && generation === this.generation) {
        const id = pending.shift(), camera = this.cameras.find(c => c.id === id);
        let data;
        if (!camera.enabled) data = {error: "Enable Recordings viewer in this camera's integration options"};
        else { try { data = await this.request("GET", `/${id}?date=${day}${force ? "&refresh=1" : ""}`); } catch (error) { data = {error: error.message}; } }
        if (generation === this.generation) this.catalogues.set(id, data);
      }
    };
    try { await Promise.all([worker(), worker()]); }
    finally { this.loading = false; }
    if (generation !== this.generation) { if (this.isConnected) this.refresh(); return; }
    const loaded = this.selected.map(id => this.catalogues.get(id));
    const available = loaded.find(data => data?.start);
    if (available && (this.epoch < available.start || this.epoch >= available.end)) {
      this.epoch = available.start; this.timeLabel.textContent = this.clock();
    }
    if (this.initialPosition && available && !this.playing && !this.timelineDrag) {
      this.initialPosition = false;
      if (this.skipGaps) {
        const starts = loaded.flatMap(data => (data?.segments || []).map(s => Math.max(data.start, s.start)));
        this.epoch = this.nextRecordedTime(this.epoch) ?? starts.reduce((latest,start) => Math.max(latest,start), starts[0] ?? this.epoch);
        this.timeLabel.textContent = this.clock();
      }
    }
    const count = loaded.reduce((sum, data) => sum + (data?.segments?.length || 0), 0);
    this.coverage.textContent = `${count} recording segments · ${loaded.filter(d => d?.error).length} cameras unavailable${loaded.some(d => d?.stale) ? " · cached coverage" : ""}`;
    this.renderTimeline(); this.showGaps();
  }

  dayCoverage() { return this.selected.map(id => this.catalogues.get(id)).find(d => d?.start); }
  catalogueSignature() { return this.selected.flatMap(id => [id, this.catalogues.get(id)]); }
  sameSignature(a, b) { return a && a.length === b.length && a.every((value,index) => value === b[index]); }
  laneWidth() { return Math.max(100, (this.tracks?.clientWidth || 900) - (window.innerWidth <= 600 ? 92 : 142)); }
  detailDuration() {
    if (this.windowHours) return this.windowHours * 3600;
    const signature = this.catalogueSignature();
    if (!this.sameSignature(this.detailSignature, signature)) {
      const lengths = this.selected.flatMap(id => (this.catalogues.get(id)?.segments || []).map(s => s.end - s.start)).filter(n => n > 0).sort((a,b) => a-b);
      // Use the shorter quartile so brief detections remain selectable beside long clips.
      this.typicalDuration = lengths.length ? lengths[Math.floor((lengths.length - 1) / 4)] : 10;
      this.detailSignature = signature;
    }
    return Math.max(15, Math.min(900, this.laneWidth() * this.typicalDuration / 72));
  }
  bounds() {
    const data = this.dayCoverage();
    if (!data) return null;
    const duration = Math.min(data.end - data.start, this.detailDuration());
    const start = (this.timelineDrag?.epoch ?? this.epoch) - duration / 2;
    return [start, start + duration];
  }
  renderTimeline() {
    this.updateDownloadControls();
    if (!this.tracks) return;
    const focused = this.shadowRoot.activeElement?.classList.contains("track-lane") ? this.shadowRoot.activeElement.dataset.camera : null;
    this.tracks.replaceChildren(); this.ticks.replaceChildren();
    this.tracks.classList.toggle("dragging", Boolean(this.timelineDrag?.moved));
    const bounds = this.bounds();
    this.timelineBounds = bounds;
    this.overview.hidden = !bounds;
    if (!bounds) return;
    const [start, end] = bounds;
    const day = this.selected.map(id => this.catalogues.get(id)).find(d => d?.start);
    const epoch = this.timelineDrag?.epoch ?? this.epoch;
    this.renderOverview(day, start, end, epoch);
    const divisions = Math.max(2, Math.min(4, Math.floor(this.laneWidth() / 85)));
    for (let n = 0; n <= divisions; n++) {
      const tick = start + (end - start) * n / divisions;
      this.ticks.append(el("span", tick >= day.start && tick < day.end ? (end - start <= 300 ? this.clock(tick) : this.clock(tick).slice(0, 5)) : "—"));
    }
    for (const id of this.selected) {
      const row = el("div", undefined, {class: "track"}), camera = this.cameras.find(c => c.id === id), data = this.catalogues.get(id);
      const name = el("span", camera.name, {class: "track-name", title: camera.name}), lane = el("div", undefined, {class: "track-lane"});
      const dot = el("span", undefined, {class:"dot"}); dot.style.background = this.color(id); name.prepend(dot);
      lane.dataset.camera = id;
      for (const [key, value] of Object.entries({role:"slider", tabindex:"0", "aria-label":`${camera.name} recording time`, "aria-valuemin":day.start, "aria-valuemax":day.end - 1, "aria-valuenow":epoch, "aria-valuetext":this.clock(epoch)})) lane.setAttribute(key, value);
      for (const segment of data?.segments || []) {
        if (segment.end <= start || segment.start >= end) continue;
        const clip = button("", () => this.seek(Math.max(day.start, segment.start)), `${camera.name} · ${this.clock(segment.start)}–${this.clock(segment.end)} · event ${segment.event}`);
        clip.setAttribute("aria-label", clip.title); clip.className = "clip"; clip.style.background = this.color(id);
        clip.dataset.start = Math.max(day.start, segment.start);
        clip.style.left = `${(Math.max(segment.start, start) - start) / (end - start) * 100}%`;
        clip.style.width = `${(Math.min(segment.end, end) - Math.max(segment.start, start)) / (end - start) * 100}%`; lane.append(clip);
        const pixels = (Math.min(segment.end, end) - Math.max(segment.start, start)) / (end - start) * this.laneWidth();
        if (pixels > 36) clip.append(el("span", `${pixels > 145 ? this.clock(segment.start) + " · " : ""}${segment.end - segment.start}s`, {class:"clip-text"}));
      }
      if (data?.error) { lane.append(el("small", data.error, {class: "error"})); }
      const line = el("span", undefined, {class: "playhead", "aria-hidden":"true"}); line.style.left = "50%"; lane.append(line);
      row.append(name, lane); this.tracks.append(row);
      if (focused === id) lane.focus({preventScroll:true});
    }
  }
  renderOverview(day, start, end, epoch) {
    for (const [key,value] of Object.entries({"aria-valuemin":day.start,"aria-valuemax":day.end-1,"aria-valuenow":epoch,"aria-valuetext":this.clock(epoch)})) this.overviewLane.setAttribute(key,value);
    const signature = this.catalogueSignature();
    if (!this.sameSignature(this.overviewSignature, signature)) {
    this.overviewLane.replaceChildren();
    for (const id of this.selected) {
      const band = el("div", undefined, {class:"overview-band", "aria-hidden":"true"});
      for (const segment of this.catalogues.get(id)?.segments || []) {
        const first = Math.max(day.start, segment.start), last = Math.min(day.end, segment.end);
        if (last <= first) continue;
        const mark = el("span", undefined, {class:"overview-event"});
        mark.style.cssText = `left:${(first-day.start)/(day.end-day.start)*100}%;width:${(last-first)/(day.end-day.start)*100}%;background:${this.color(id)}`;
        band.append(mark);
      }
      this.overviewLane.append(band);
    }
    this.overviewWindow = el("span", undefined, {class:"overview-window"});
    this.overviewLane.append(this.overviewWindow);
    this.overviewSignature = signature;
    }
    const window = this.overviewWindow;
    window.style.left = `${Math.max(0,(start-day.start)/(day.end-day.start)*100)}%`;
    window.style.width = `${(Math.min(end,day.end)-Math.max(start,day.start))/(day.end-day.start)*100}%`;
  }
  timelineGestures() {
    const limits = () => this.selected.map(id => this.catalogues.get(id)).find(d => d?.start);
    const clamp = value => { const day = limits(); return Math.max(day.start, Math.min(day.end - 1, Math.floor(value))); };
    this.tracks.addEventListener("pointerdown", event => {
      const lane = event.target.closest(".track-lane");
      if (!lane || !this.timelineBounds || !event.isPrimary || event.button !== 0 || this.timelineDrag) return;
      const rect = lane.getBoundingClientRect();
      this.timelineDrag = {pointer:event.pointerId, x:event.clientX, y:event.clientY, width:rect.width,
        original:this.epoch, epoch:this.epoch, duration:this.timelineBounds[1] - this.timelineBounds[0], moved:false,
        tap:event.target.closest(".clip") ? Number(event.target.closest(".clip").dataset.start) : clamp(this.timelineBounds[0] + (event.clientX - rect.left) / rect.width * (this.timelineBounds[1] - this.timelineBounds[0]))};
      // Capture on the stable container: rows are redrawn during dragging.
      this.tracks.setPointerCapture(event.pointerId);
    });
    this.tracks.addEventListener("pointermove", event => {
      const drag = this.timelineDrag;
      if (!drag || drag.pointer !== event.pointerId) return;
      const distance = event.clientX - drag.x;
      if (!drag.moved) {
        if (Math.abs(distance) < 5 || (event.pointerType === "touch" && Math.abs(event.clientY - drag.y) > Math.abs(distance))) return;
        drag.moved = true; this.navigation++;
        this.resumeAfterSeek = this.playing || this.resumeAfterSeek;
        this.stop(false);
      }
      event.preventDefault();
      drag.epoch = clamp(drag.original - distance / drag.width * drag.duration);
      this.timeLabel.textContent = this.clock(drag.epoch); this.renderTimeline();
    });
    const finish = (event, cancelled = false) => {
      const drag = this.timelineDrag;
      if (!drag || drag.pointer !== event.pointerId) return;
      this.timelineDrag = null;
      if (this.tracks.hasPointerCapture(event.pointerId)) this.tracks.releasePointerCapture(event.pointerId);
      if (!cancelled) {
        this.suppressTimelineClick = true;
        setTimeout(() => { this.suppressTimelineClick = false; }, 0);
        this.seek(drag.moved ? drag.epoch : drag.tap); return;
      }
      if (drag.moved) this.resumeAfterSeek = false;
      this.timeLabel.textContent = this.clock(); this.renderTimeline();
    };
    this.tracks.addEventListener("pointerup", event => finish(event));
    this.tracks.addEventListener("pointercancel", event => finish(event, true));
    this.tracks.addEventListener("lostpointercapture", event => finish(event, true));
    this.tracks.addEventListener("click", event => {
      if (this.suppressTimelineClick) { event.preventDefault(); event.stopPropagation(); return; }
      const lane = event.target.closest(".track-lane");
      if (!lane || event.target.closest(".clip") || !this.timelineBounds) return;
      const box = lane.getBoundingClientRect(), [start, end] = this.timelineBounds;
      this.seek(clamp(start + (event.clientX - box.left) / box.width * (end - start)));
    }, true);
    this.tracks.addEventListener("keydown", event => {
      if (!event.target.classList.contains("track-lane") || !limits()) return;
      const day = limits(), step = event.shiftKey ? 60 : 5;
      const target = {ArrowLeft:this.epoch - step, ArrowRight:this.epoch + step, Home:day.start, End:day.end - 1}[event.key];
      if (target !== undefined) { event.preventDefault(); this.seek(clamp(target)); }
    });
  }
  showGaps() {
    for (const [id, tile] of this.tiles) {
      if (this.players.has(id) || !tile.still.hidden || this.failedCameras.has(id)) continue;
      const data = this.catalogues.get(id), match = data?.segments?.some(s => s.start <= this.epoch && this.epoch < s.end);
      const next = this.cameraTarget(id, this.epoch);
      tile.status.textContent = data?.error || (match ? "Ready · press Play" : next !== null ? `Next recording · ${this.clock(next)}` : data?.segments?.length ? "No more recordings on this day" : "No recordings on this day");
    }
  }
  cameraTarget(id, epoch) {
    const data = this.catalogues.get(id);
    if (!data || data.error) return null;
    const targets = (data.segments || []).filter(s => s.end > epoch && s.end > data.start && s.start < data.end)
      .map(s => Math.max(epoch, s.start, data.start)).filter(t => t < data.end);
    return targets.length ? Math.min(...targets) : null;
  }
  nextRecordedTime(epoch) {
    const targets = this.selected.map(id => this.cameraTarget(id, epoch)).filter(t => t !== null);
    return targets.length ? Math.min(...targets) : null;
  }
  async changeDay(day, follow = false) {
    this.timelineDrag = null;
    const navigation = ++this.navigation;
    await this.stop(false);
    if (navigation !== this.navigation) return;
    this.generation++; this.day = day; this.followToday = follow || day === this.today();
    this.dateInput.value = day; this.catalogues.clear(); await this.refresh();
    if (navigation !== this.navigation) return;
    const data = [...this.catalogues.values()].find(d => d.start);
    if (data) this.epoch = this.skipGaps ? this.nextRecordedTime(data.start) ?? data.start : data.start;
    this.timeLabel.textContent = this.clock(); this.renderTimeline(); this.showGaps();
  }
  async seek(epoch, preserveFailures = false) {
    const navigation = ++this.navigation, resume = this.playing || this.resumeAfterSeek;
    this.resumeAfterSeek = resume;
    await this.stop(false);
    if (navigation !== this.navigation) return;
    this.resumeAfterSeek = false;
    this.initialPosition = false;
    if (!preserveFailures) this.failedCameras.clear();
    this.completedThrough.clear();
    this.epoch = Math.floor(this.skipGaps ? this.nextRecordedTime(epoch) ?? epoch : epoch);
    this.timeLabel.textContent = this.clock(); this.renderTimeline(); this.showGaps();
    if (resume) await this.play(preserveFailures);
  }
  jumpEvent(latest) {
    const starts = this.selected.flatMap(id => (this.catalogues.get(id)?.segments || []).map(s => s.start)).sort((a, b) => a - b);
    const next = latest ? starts.at(-1) : starts.find(t => t > this.epoch);
    if (next !== undefined) this.seek(next);
  }
  setPlaying(value) { this.playing = value; if (this.playButton) this.playButton.textContent = value ? "Ⅱ Pause" : "▶ Play"; }
  async setPlaybackSpeed(speed) {
    if (!PLAYBACK_SPEEDS.includes(speed) || speed === this.playbackSpeed) return;
    this.playbackSpeed = speed; this.persist();
    this.speedSelect.value = String(speed);
    if (this.playing || this.resumeAfterSeek) {
      this.speedMessage.textContent = "Changing speed…";
      // Recreate the decoder at a validated recording timestamp. Never feed
      // pre-change packets into a newly scaled media timeline or overlap leases.
      await this.seek(this.epoch, true);
      if (this.playbackSpeed === speed) this.speedMessage.textContent = "";
    }
  }

  play(preserveFailures = false) {
    if (this.downloadJob) return Promise.resolve();
    if (this.playing) return this.playSetup || Promise.resolve();
    if (!preserveFailures) this.failedCameras.clear();
    this.completedThrough.clear();
    if (this.skipGaps) this.epoch = this.nextRecordedTime(this.epoch) ?? this.epoch;
    this.timeLabel.textContent = this.clock(); this.renderTimeline(); this.showGaps();
    const generation = ++this.generation, target = this.epoch, previous = this.playSetup;
    this.setPlaying(true);
    const task = this.startPlayers(generation, target, previous);
    this.playSetup = task;
    task.finally(() => { if (this.playSetup === task) { this.playSetup = null; this.schedulePlayback(); } }).catch(() => {});
    return task;
  }
  async startPlayers(generation, target, previous, ids = this.selected) {
    const speed = this.playbackSpeed;
    // Finish stale reservations and release old leases before requesting new ones.
    if (previous) await previous;
    await Promise.all([...this.stopping.values()]);
    if (generation !== this.generation || !this.isConnected || document.hidden) return;
    let mpegts;
    try { mpegts = await decoder(); if (!mpegts.getFeatureList().mseLivePlayback) throw new Error("Streaming playback is not supported in this browser"); }
    catch (error) {
      if (generation === this.generation) { for (const tile of this.tiles.values()) tile.status.textContent = error.message; this.setPlaying(false); }
      return;
    }
    for (const id of ids) {
      if (generation !== this.generation || !this.isConnected) break;
      if (this.players.has(id) || this.failedCameras.has(id)) continue;
      const tile = this.tiles.get(id), data = this.catalogues.get(id);
      if (!data?.segments?.some(s => s.start <= target && target < s.end)) continue;
      tile.video.style.visibility = "hidden";
      tile.status.textContent = "Starting…";
      let lease, item;
      try {
        const response = await this.request("POST", `/${id}`, {action: "start", viewer: this.viewer, date: this.day, start: Math.floor(target), speed});
        lease = response.lease;
        if (generation !== this.generation || !this.isConnected) { await this.request("POST", `/${id}`, {action: "stop", viewer: this.viewer, lease}); continue; }
        if (this._hass.auth.expired) await this._hass.auth.refreshAccessToken();
        if (generation !== this.generation) { await this.request("POST", `/${id}`, {action: "stop", viewer: this.viewer, lease}); continue; }
        const player = mpegts.createPlayer({type: "mpegts", isLive: true, hasAudio: false,
          url: new URL(`/api/vigicam/recordings/${id}/stream`, location.origin).href}, {
          enableWorker: false, enableStashBuffer: false, lazyLoad: false, autoCleanupSourceBuffer: true,
          autoCleanupMaxBackwardDuration: 20, autoCleanupMinBackwardDuration: 5,
          // Time-only eviction can remove through the next keyframe, including
          // frames still being played when the camera uses a long GOP.
          vigiKeyframeSafeCleanup: true,
          // Flush the last sparse PES/frame at EOF and hold it to the indexed
          // clip end. The bundled opt-in patch leaves normal playback alone.
          ...(speed > 1 ? {vigiClipDuration: () => (response.end - (item?.actual ?? target)) / speed} : {}),
          headers: {Authorization: `Bearer ${this._hass.auth.accessToken}`, "X-VIGI-Viewer": this.viewer, "X-VIGI-Lease": lease},
        });
        item = {player, lease, tile, start: target, end: response.end, speed, actual: null}; this.players.set(id, item);
        player.on(mpegts.Events.ERROR, () => {
          if (this.players.get(id) !== item) return;
          tile.status.textContent = "Playback unavailable: camera stream or video codec";
          this.failedCameras.add(id); this.stopOne(id); this.schedulePlayback();
        });
        player.attachMediaElement(tile.video); player.load();
        // Native camera replay already compresses media timestamps.
        tile.video.defaultPlaybackRate = tile.video.playbackRate = 1;
        if (this.players.get(id) !== item) continue; // load() may report an error synchronously.
        Promise.resolve(player.play()).catch(() => {
          if (this.players.get(id) !== item) return;
          tile.status.textContent = "Video could not start. Check this device's codec support.";
          this.failedCameras.add(id); this.stopOne(id); this.schedulePlayback();
        });
        item.statusTimer = setTimeout(() => this.pollStartTime(id, item), 200);
      } catch (error) {
        if (generation === this.generation) { tile.status.textContent = error.message; this.failedCameras.add(id); }
        if (item && this.players.get(id) === item) await this.stopOne(id);
        else if (lease && !item) await this.request("POST", `/${id}`, {action: "stop", viewer: this.viewer, lease}).catch(() => {});
      }
    }
  }
  finishCamera(id) {
    const item = this.players.get(id);
    if (!item) return;
    this.completedThrough.set(id, item.end);
    if (this.players.keys().next().value === id) this.epoch = Math.max(this.epoch, item.end);
    item.tile.status.textContent = "End of recording";
    this.stopOne(id); this.schedulePlayback();
  }
  schedulePlayback() {
    if (!this.playing || !this.isConnected || document.hidden) return;
    if (this.playSetup || this.timelineWork) { this.needsSync = true; return; }
    this.needsSync = false;
    const generation = this.generation;
    const task = this.synchronizePlayback(generation);
    this.timelineWork = task;
    task.finally(() => {
      if (this.timelineWork === task) this.timelineWork = null;
      if (this.needsSync) this.schedulePlayback();
    }).catch(() => {});
  }
  async synchronizePlayback(generation) {
    await Promise.all([...this.stopping.values()]);
    if (generation !== this.generation || !this.playing || document.hidden || !this.isConnected) return;
    if (!this.players.size) {
      const targets = this.selected.filter(id => !this.failedCameras.has(id)).map(id =>
        this.cameraTarget(id, Math.max(this.epoch, this.completedThrough.get(id) || 0))).filter(t => t !== null);
      const next = targets.length ? Math.min(...targets) : null;
      if (next === null || (!this.skipGaps && next > this.epoch)) {
        this.setPlaying(false); this.showGaps(); this.renderTimeline(); this.timeLabel.textContent = this.clock(); return;
      }
      this.epoch = next;
      this.timeLabel.textContent = this.clock(); this.renderTimeline();
    }
    const needed = this.selected.filter(id => !this.players.has(id) && !this.failedCameras.has(id)
      && (this.completedThrough.get(id) || 0) <= this.epoch && this.cameraTarget(id, this.epoch) === this.epoch);
    if (needed.length) await this.startPlayers(generation, this.epoch, null, needed);
    if (generation !== this.generation) return;
    this.showGaps();
    if (!this.players.size) this.setPlaying(false);
  }
  async heartbeat() {
    if (document.hidden) return;
    await Promise.all([...this.players].map(([id, item]) => this.readPlaybackStatus(id, item)));
    this.schedulePlayback();
  }
  async readPlaybackStatus(id, item) {
    try {
      const state = await this.request("POST", `/${id}`, {action: "heartbeat", viewer: this.viewer, lease: item.lease});
      if (this.players.get(id) !== item) return;
      item.actual = state.actual_start;
      if (state.reason) { this.failedCameras.add(id); item.tile.status.textContent = label(state.reason); await this.stopOne(id); }
      else this.updateTime(id);
    } catch (error) { if (this.players.get(id) === item) { this.failedCameras.add(id); item.tile.status.textContent = error.message; await this.stopOne(id); } }
  }
  async pollStartTime(id, item, attempts = 0) {
    if (this.players.get(id) !== item || document.hidden) return;
    await this.readPlaybackStatus(id, item);
    if (this.players.get(id) === item && item.actual === null && attempts < 20)
      item.statusTimer = setTimeout(() => this.pollStartTime(id, item, attempts + 1), 500);
    this.schedulePlayback();
  }
  updateTime(id) {
    const item = this.players.get(id), tile = this.tiles.get(id);
    if (!item || item.actual === null) return;
    const stamp = Math.min(item.end, item.actual + tile.video.currentTime * item.speed);
    // Decode the preceding keyframe without showing it as a restart.
    if (!item.positioned && stamp < item.start) {
      const offset = (item.start - item.actual) / item.speed;
      for (let i = 0; i < tile.video.buffered.length; i++) {
        if (tile.video.buffered.start(i) <= offset && offset < tile.video.buffered.end(i)) {
          tile.video.currentTime = offset; break;
        }
      }
      return;
    }
    item.positioned = true;
    tile.video.style.visibility = ""; tile.still.hidden = true;
    tile.stamp.textContent = this.clock(stamp);
    if (this.players.keys().next().value === id && this.playing) {
      const next = Math.max(this.epoch, Math.floor(stamp)), changed = this.epoch !== next;
      this.epoch = next; this.timeLabel.textContent = this.clock();
      if (changed && !this.timelineDrag) this.renderTimeline();
      this.schedulePlayback();
    } else if (Math.abs(stamp - this.epoch) > 2) tile.status.textContent = "Catching up · times differ";
    if (stamp >= item.end) this.finishCamera(id);
  }
  stopOne(id, keepFrame = false) {
    const item = this.players.get(id);
    if (!item) return this.stopping.get(id) || Promise.resolve();
    this.players.delete(id);
    const task = this.releasePlayer(id, item, keepFrame);
    this.stopping.set(id, task);
    task.finally(() => { if (this.stopping.get(id) === task) this.stopping.delete(id); }).catch(() => {});
    return task;
  }
  async releasePlayer(id, item, keepFrame) {
    clearTimeout(item.statusTimer);
    const tile = item.tile; tile.video.pause();
    if (!keepFrame) tile.still.hidden = true;
    if (keepFrame && item.positioned && tile.video.videoWidth) {
      tile.still.width = tile.video.videoWidth; tile.still.height = tile.video.videoHeight;
      try { tile.still.getContext("2d").drawImage(tile.video, 0, 0); tile.still.hidden = false; } catch { /* No decoded frame yet. */ }
    }
    // Pause releases the camera too; resuming starts again at the common time.
    for (const method of ["unload", "detachMediaElement", "destroy"]) {
      try { item.player[method](); } catch { /* Still release the camera after a decoder error. */ }
    }
    tile.video.removeAttribute("src"); tile.video.load();
    if (!keepFrame) tile.stamp.textContent = "No stream open";
    try {
      const result = await this.request("POST", `/${id}`, {action: "stop", viewer: this.viewer, lease: item.lease});
      if (result.state !== "idle" || result.reason) this.failedCameras.add(id);
      if (result.reason && !this.players.has(id)) tile.status.textContent = label(result.reason);
    } catch (error) { this.failedCameras.add(id); if (!this.players.has(id)) tile.status.textContent = error.message; }
  }
  async stop(cancelNavigation = true) {
    this.downloadJob?.controller.abort();
    if (cancelNavigation) { this.navigation++; this.resumeAfterSeek = false; this.timelineDrag = null; this.renderTimeline(); }
    this.generation++; this.setPlaying(false);
    const pending = Promise.all([this.downloadJob?.done, this.playSetup, this.timelineWork, ...this.stopping.values(), ...[...this.players.keys()].map(id => this.stopOne(id))]);
    this.stopPromise = pending;
    await pending;
    if (this.stopPromise === pending) this.stopPromise = null;
    for (const tile of this.tiles.values()) tile.still.hidden = true;
  }
  async pause() {
    const navigation = ++this.navigation; this.resumeAfterSeek = false;
    // Capture the displayed position before destroying the decoder. The last
    // timeupdate event can lag the frame the user actually paused on.
    const first = this.players.values().next().value;
    if (first?.actual != null) this.epoch = Math.max(first.start, Math.min(first.end, first.actual + first.tile.video.currentTime * first.speed));
    this.generation++; this.setPlaying(false);
    this.timeLabel.textContent = this.clock(); this.renderTimeline();
    await Promise.all([this.playSetup, this.timelineWork, ...this.stopping.values(), ...[...this.players.keys()].map(id => this.stopOne(id, true))]);
    if (navigation !== this.navigation) return;
    for (const [id, tile] of this.tiles) if (!tile.still.hidden && !this.failedCameras.has(id)) tile.status.textContent = "Paused";
  }

  updateDownloadControls() {
    if (this.playButton) this.playButton.disabled = !this.selected.length || Boolean(this.downloadJob);
    for (const [id, tile] of this.tiles) {
      const active = this.downloadJob?.id === id;
      const match = this.catalogues.get(id)?.segments?.some(s => s.start <= this.epoch && this.epoch < s.end);
      tile.downloadButton.textContent = active ? "Cancel download" : "Download";
      tile.downloadButton.disabled = active ? false : Boolean(this.downloadJob) || !match;
    }
  }
  clearDownload() {
    if (this.downloadUrl) URL.revokeObjectURL(this.downloadUrl);
    this.downloadUrl = null;
    for (const tile of this.tiles.values()) { tile.saveLink.hidden = true; tile.saveLink.removeAttribute("href"); }
  }
  downloadRecording(id) {
    if (this.downloadJob) { if (this.downloadJob.id === id) this.downloadJob.controller.abort(); return this.downloadJob.done; }
    const data = this.catalogues.get(id), tile = this.tiles.get(id);
    const segment = data?.segments?.filter(s => s.start <= this.epoch && this.epoch < s.end)
      .sort((a,b) => a.start - b.start || a.end - b.end)[0];
    if (!segment || !tile) return Promise.resolve();
    this.clearDownload();
    const name = this.cameras.find(c => c.id === id).name.replace(/[^a-z0-9_-]/gi, "_").slice(0,60);
    const job = {id, tile, day:this.day, start:Math.floor(this.epoch), controller:new AbortController(),
      filename:`${name}-${this.day}-${this.clock(Math.max(segment.start,data.start)).replace(/[^0-9]/g, "-")}.ts`,
      hass:this._hass, viewer:this.viewer};
    this.downloadJob = job; this.updateDownloadControls();
    job.done = this.runDownload(job);
    return job.done;
  }
  async runDownload(job) {
    const {id, tile, controller, hass, viewer} = job;
    const signal = controller.signal;
    let writer, reader, lease, saved = false;
    const parts = []; let size = 0;
    const control = async body => {
      try { return await hass.callApi("POST", `vigicam/recordings/${id}`, {...body, viewer}); }
      catch (error) { throw new Error(label(error?.body?.error || error?.error || "camera_unavailable")); }
    };
    try {
      // Invoke in the click gesture; supported desktop browsers write directly
      // to the user's chosen file. Other browsers get a bounded RAM/Save link.
      const picker = window.showSaveFilePicker?.({suggestedName:job.filename,
        types:[{description:"Recorded video (MPEG-TS)",accept:{"video/mp2t":[".ts"]}}]})
        .then(handle => ({handle}), error => ({error}));
      tile.downloadMessage.textContent = "Pausing playback…";
      await this.pause();
      const chosen = picker ? await picker : {};
      if (chosen.error) throw chosen.error;
      const handle = chosen.handle;
      signal.throwIfAborted();
      if (handle) writer = await handle.createWritable();
      signal.throwIfAborted();
      tile.downloadMessage.textContent = "Starting download…";
      const reservation = await control({action:"download",date:job.day,start:job.start});
      lease = reservation.lease;
      signal.throwIfAborted();
      if (hass.auth.expired) await hass.auth.refreshAccessToken();
      const response = await fetch(`/api/vigicam/recordings/${id}/download`, {signal, cache:"no-store",
        headers:{Authorization:`Bearer ${hass.auth.accessToken}`,"X-VIGI-Viewer":viewer,"X-VIGI-Lease":lease}});
      if (!response.ok) { const body = await response.json(); throw new Error(label(body.error)); }
      reader = response.body.getReader();
      while (true) {
        const {done,value} = await reader.read();
        if (done) break;
        signal.throwIfAborted(); size += value.byteLength;
        if (writer) await writer.write(value);
        else {
          if (size > DOWNLOAD_MEMORY_LIMIT) throw new Error("This browser supports downloads up to 128 MiB. Use Chrome on a computer for larger recordings.");
          parts.push(value);
        }
        tile.downloadMessage.textContent = `Downloading · ${(size / 1048576).toFixed(1)} MiB`;
      }
      signal.throwIfAborted();
      if (!size) throw new Error("The camera returned an empty recording");
      const result = await control({action:"stop",lease});
      if (result.state !== "idle" || result.reason) throw new Error(label(result.reason || "incomplete_download"));
      lease = null;
      signal.throwIfAborted();
      if (writer) { await writer.close(); writer = null; tile.downloadMessage.textContent = "Recording saved"; }
      else {
        this.downloadUrl = URL.createObjectURL(new Blob(parts, {type:"video/mp2t"}));
        tile.saveLink.href = this.downloadUrl; tile.saveLink.download = job.filename; tile.saveLink.hidden = false;
        tile.downloadMessage.textContent = "Recording ready";
      }
      saved = true;
    } catch (error) {
      tile.downloadMessage.textContent = signal.aborted || error.name === "AbortError" ? "Download cancelled" : error.message;
    } finally {
      controller.abort();
      await reader?.cancel().catch(() => {});
      reader?.releaseLock();
      if (writer) await writer.abort().catch(() => {});
      parts.length = 0;
      if (lease) {
        try {
          const result = await control({action:"stop",lease});
          if (result.state !== "idle")
            tile.downloadMessage.textContent = label(result.reason || "camera_unavailable");
        } catch (error) { tile.downloadMessage.textContent = error.message; }
      }
      if (!saved) tile.saveLink.hidden = true;
      if (this.downloadJob === job) this.downloadJob = null;
      this.updateDownloadControls();
    }
  }
}


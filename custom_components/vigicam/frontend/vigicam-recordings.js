/* VIGICam recordings viewer: event browsing and synchronized playback. */
import {VigiRecordingsBase as Base} from "./vigicam-player-base.js?v=0.8.1";
const make = (tag, text, attrs = {}) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
};
const action = (text, callback, attrs = {}) => {
  const node = make("button", text, {type:"button", ...attrs});
  node.addEventListener("click", callback); return node;
};
const category = s => s.category || ({26:"person",27:"vehicle"}[s.event] || "other");
const eventLabel = s => s.label || ({1:"Continuous",2:"Motion",26:"Person",27:"Vehicle"}[s.event] || "Other");
const keyOf = (id, s) => id + ":" + s.start + ":" + s.end;
const css = `
:host{container-type:inline-size;min-width:0;width:100%;
--vigi-surface:var(--ha-card-background,var(--card-background-color,#fff));
--vigi-text:var(--primary-text-color,#212121);
--vigi-muted:var(--secondary-text-color,#606060);
--vigi-control:var(--secondary-background-color,#f3f3f3);
--vigi-border:var(--divider-color,#ddd);
--vigi-accent:var(--primary-color,#03a9f4);
--vigi-selected:color-mix(in srgb,var(--vigi-accent) 16%,var(--vigi-surface));
color:var(--vigi-text)}
ha-card{overflow:hidden;background:var(--vigi-surface);color:var(--vigi-text)}
button,input,select{background:var(--vigi-control);color:var(--vigi-text);border-color:var(--vigi-border)}
button:hover{border-color:var(--vigi-accent)}
button:focus-visible,input:focus-visible,select:focus-visible,.track-lane:focus-visible,.overview-lane:focus-visible{outline-color:var(--vigi-accent)}
input[type=checkbox]{accent-color:var(--vigi-accent)}
input[type=date],input[type=time],select{color-scheme:inherit}
.primary{background:var(--vigi-selected);color:var(--vigi-text);border-color:var(--vigi-accent)}
small,.muted,.ticks,.tile-footer small{color:var(--vigi-muted)}
article{background:var(--vigi-surface);color:var(--vigi-text);border-color:var(--vigi-border)}
.tile-footer button{background:var(--vigi-control);color:var(--vigi-text)}
.track-lane,.overview-lane{background:var(--vigi-control)}
.playhead{background:var(--vigi-text)}
.overview-window{border-color:var(--vigi-text);background:color-mix(in srgb,var(--vigi-text) 10%,transparent)}
.clip:hover{box-shadow:0 0 0 2px var(--vigi-text)}
.clip:focus-visible{outline-color:var(--vigi-text)}
.error,.speed-message{color:var(--error-color,#db4437)}
.export-controls a{color:var(--vigi-text);text-decoration:underline}
header,.notice{display:none}
.review-bar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding:16px 18px;border-bottom:1px solid var(--vigi-border)}
.review-brand{font-size:17px;font-weight:650;margin-right:8px}
.review-bar select{max-width:240px}
button,input,select{min-height:44px;box-sizing:border-box}
.review-workspace{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:0;align-items:start}
.review-main{min-width:0;padding:16px 18px 0}
.grid,.grid.focus{margin:0;grid-template-columns:1fr;gap:12px}
.grid[data-count="2"]{grid-template-columns:1fr 1fr}
.grid.many{grid-template-columns:2fr 1fr}
.grid.many article:first-child{grid-row:span 2}
.grid article{border-radius:8px}
.tile-head{padding:8px 12px;min-height:28px}
.tile-head>button{margin-left:auto;min-height:32px;padding:2px 9px}
.grid[data-count="1"] .tile-head>button{display:none}
.tile-head strong{font-weight:550}
.tile-footer button{min-height:36px}
.viewport{background:#111}
.preview-image{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;pointer-events:none}
.status{z-index:2;color:#eee}
.viewport:has(.preview-image:not([hidden])) .status{inset:auto 0 0;background:#000a;padding:10px;font-size:12px;color:white}
.playback-controls{padding:12px 0;gap:8px}
.playback-controls .time{font-size:16px}
.event-panel{border-left:1px solid var(--vigi-border);min-width:0;background:var(--vigi-surface)}
.event-panel-head{padding:16px 14px 10px}
.event-heading{display:flex;align-items:center;justify-content:space-between;margin-bottom:12px}
.event-heading strong{font-size:16px}
.event-count{font-size:12px;color:var(--vigi-muted)}
.event-filters{display:flex;gap:4px}
.event-filters button{padding:5px 10px;font-size:12px;flex:1;background:transparent}
.event-filters button[aria-pressed="true"]{background:var(--vigi-selected);border-color:var(--vigi-accent);color:var(--vigi-text)}
.event-range{margin:8px 0 0;border:0;font-size:12px}
.event-range summary{padding:8px 0}
.range-fields{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.range-fields input{width:108px;min-height:38px}
.event-list{overflow-y:auto;max-height:650px;min-height:250px;padding:0 10px 12px;scrollbar-width:thin}
.event-card{display:flex;gap:11px;align-items:center;width:100%;text-align:left;background:transparent;border:1px solid transparent;border-radius:8px;padding:9px 6px;margin:3px 0;min-height:90px}
.event-card:hover{background:var(--vigi-control)}
.event-card[aria-current="true"]{background:var(--vigi-selected);border-color:var(--vigi-accent)}
.event-art{width:112px;height:70px;flex-shrink:0;position:relative;background:var(--vigi-control);border-radius:5px;overflow:hidden;display:grid;place-items:center}
.event-art img{width:100%;height:100%;object-fit:cover}
.event-art span{font-size:10px;color:var(--vigi-muted);padding:6px;text-align:center}
.event-info{min-width:0;flex:1}
.event-top{display:flex;align-items:center;justify-content:space-between;gap:6px}
.event-top strong{font-size:14px;font-variant-numeric:tabular-nums;font-weight:600}
.event-top small{font-size:11px;color:var(--vigi-muted)}
.event-camera{font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin:5px 0;color:var(--vigi-text)}
.event-camera .dot{display:inline-block;margin-right:6px}
.event-kind{font-size:11px;color:var(--vigi-muted)}
.event-state{font-size:10px;color:var(--vigi-text);font-weight:600;margin-left:6px}
.follow-event{display:block;margin:0 14px 10px;min-height:34px;font-size:12px}
.event-empty{padding:28px 12px;color:var(--vigi-muted);font-size:13px;text-align:center}
.page-events{width:100%;font-size:12px}
.timeline{padding:12px 18px 16px}
.timeline-title{gap:10px}
.timeline-title strong{font-weight:500}
.timeline-hint{display:none}
.overview-toggle{margin:6px 0;border:0}
.overview-toggle summary{font-size:12px;padding:6px 0;color:var(--vigi-muted)}
.overview{margin:5px 0}
.timeline-toggle{margin:0;border:0;border-radius:0}
.timeline-toggle>summary{display:none}
.clip.filtered{opacity:.2}
.review-status{font-size:12px;color:var(--vigi-muted);padding:0 0 10px}
.review-chooser{margin:0 18px 12px}
.empty{margin:0}
@container(max-width:899px){
.review-workspace{grid-template-columns:1fr}
.review-main{padding:12px 12px 0}
.review-bar{padding:12px}
.review-brand{display:none}
.review-bar select{max-width:190px}
.event-panel{border-left:0;border-top:1px solid var(--vigi-border)}
.event-list{max-height:520px}
.event-art{width:128px;height:78px}
.event-panel-head{padding:12px}
.timeline-toggle>summary{display:block;font-size:13px;padding:12px}
.timeline{padding:0 12px 14px}
.grid.many,.grid[data-count="2"]{grid-template-columns:1fr}
.grid.many article:first-child{grid-row:auto}
.playback-controls .time{margin-left:auto;font-size:14px}
.playback-controls{gap:6px}
}
`;

export class VigiRecordingsCard extends Base {
  getGridOptions() { return {columns:"full", rows:"auto", min_columns:6}; }
  constructor() {
    super();
    this.mainCamera = null;
    this.eventFilter = "all";
    this.rangeFrom = ""; this.rangeTo = "";
    this.eventNodes = new Map(); this.imageUrls = new Map(); this.imageRequests = new Map();
    this.thumbnailFailures = new Map(); this.imageGeneration = 0;
    this.followEvent = true; this.previewEpoch = null; this.eventPage = 0;
    this.manualUntil = 0; this.reviewNavigation = 0;
  }
  setConfig(config) {
    super.setConfig({...config, view_id:"review:" + (config.view_id || "main"),
      cameras:Array.isArray(config.cameras) ? config.cameras.slice(0,1) : config.cameras});
  }
  persist() {
    if (!this.storageKey) return;
    try { localStorage.setItem(this.storageKey, JSON.stringify({
      selected:this.mainCamera ? [this.mainCamera] : this.selected.slice(0,1),
      layout:"grid", groups:this.groups, skipGaps:this.skipGaps, playbackSpeed:this.playbackSpeed
    })); } catch {}
  }
  build() {
    this.cancelThumbnails(true);
    this.eventFilter = "all"; this.rangeFrom = this.rangeTo = "";
    this.mainCamera = this.selected[0] || null;
    this.selected = this.selected.slice(0,1);
    super.build();
    this.shadowRoot.append(make("style", css));
    const card = this.shadowRoot.querySelector("ha-card");
    const toolbar = this.shadowRoot.querySelector(".toolbar");
    toolbar.className = "review-bar";
    this.cameraSelect = make("select", undefined, {"aria-label":"Main camera"});
    this.cameraSelect.addEventListener("change", () => this.select(this.cameraSelect.value ? [this.cameraSelect.value] : []));
    toolbar.prepend(make("span","Recordings",{class:"review-brand"}), this.cameraSelect,
      action("＋ Add cameras", () => {this.chooser.hidden=!this.chooser.hidden;this.chooser.open=true;}));
    this.chooser.hidden = this.selected.length > 0; this.chooser.classList.add("review-chooser");
    const oldTools = this.coverage.parentElement; oldTools.remove();
    this.reviewStatus = make("div", "", {class:"review-status",role:"status"});
    this.workspace = make("div", undefined, {class:"review-workspace"});
    this.main = make("div", undefined, {class:"review-main"});
    this.timelineDetails = make("details", undefined, {class:"timeline-toggle"});
    this.timelineDetails.append(make("summary","Timeline"));
    const timeline = this.shadowRoot.querySelector(".timeline");
    this.playbackControls = timeline.querySelector(".playback-controls");
    this.playbackControls.prepend(action("◀",()=>this.stepEvent(-1),{"aria-label":"Previous event"}));
    this.playButton.after(action("▶|",()=>this.stepEvent(1),{"aria-label":"Next event"}));
    const title = timeline.querySelector(".timeline-title");
    title.querySelector("strong").textContent = "Timeline";
    for (const b of title.querySelectorAll("button")) b.remove();
    const overviewToggle = make("details",undefined,{class:"overview-toggle"});
    overviewToggle.append(make("summary","Day overview"),this.overview);
    title.after(overviewToggle);
    this.timelineDetails.append(timeline);
    this.main.append(this.reviewStatus,this.grid,this.empty,this.playbackControls);
    this.sidebar = make("aside",undefined,{class:"event-panel","aria-label":"Recording events"});
    const head = make("div",undefined,{class:"event-panel-head"});
    const heading = make("div",undefined,{class:"event-heading"});
    this.count = make("span","",{class:"event-count"});
    heading.append(make("strong","Events"),this.count);
    const filters = make("div",undefined,{class:"event-filters",role:"group","aria-label":"Detection filter"});
    for (const [value,label] of [["all","All"],["person","Person"],["vehicle","Vehicle"],["other","Other"]]) {
      const b=action(label,()=>this.filterEvents(value),{"aria-pressed":String(value==="all")});
      b.dataset.filter=value; filters.append(b);
    }
    const range=make("details",undefined,{class:"event-range"});
    range.append(make("summary","Time range"));
    const fields=make("div",undefined,{class:"range-fields"});
    this.fromInput=make("input",undefined,{type:"time","aria-label":"Events from"});
    this.toInput=make("input",undefined,{type:"time","aria-label":"Events until"});
    for(const input of [this.fromInput,this.toInput]) input.addEventListener("change",()=>this.filterEvents(this.eventFilter));
    fields.append(this.fromInput,make("span","to"),this.toInput,
      action("Clear",()=>{this.fromInput.value=this.toInput.value="";this.filterEvents(this.eventFilter);}));
    range.append(fields); head.append(heading,filters,range);
    this.followButton=action("Show current event",()=>{this.followEvent=true;this.syncEventSelection(true);},{class:"follow-event"});
    this.followButton.hidden=true;
    this.eventList=make("div",undefined,{class:"event-list",role:"region","aria-label":"Event list",tabindex:"0"});
    const unfollow=()=>{this.followEvent=false;this.followButton.hidden=false;};
    this.eventList.addEventListener("wheel",unfollow,{passive:true});
    this.eventList.addEventListener("touchstart",unfollow,{passive:true});
    this.eventList.addEventListener("keydown",e=>{if(["ArrowDown","ArrowUp","PageDown","PageUp","Home","End"].includes(e.key))unfollow();});
    this.sidebar.append(head,this.followButton,this.eventList);
    this.workspace.append(this.main,this.sidebar); card.append(this.workspace,this.timelineDetails);
    this.reviewResize?.disconnect();
    this.reviewResize = new ResizeObserver(entries=>{
      const narrow=entries[0].contentRect.width<900;
      if(this.narrow!==narrow){this.narrow=narrow;this.timelineDetails.open=!narrow;}
      this.eventList.style.maxHeight=narrow?"520px":Math.max(350,Math.min(850,this.main.clientHeight-140))+"px";
      this.syncEventSelection(true);this.pumpThumbnails();
    });
    this.reviewResize.observe(card);
    this.thumbnailObserver?.disconnect();
    this.thumbnailObserver = new IntersectionObserver(entries=>{
      for(const entry of entries) if(entry.isIntersecting) this.queueThumbnail(entry.target.dataset.key);
    },{root:this.eventList,rootMargin:"400px 0px"});
    this.renderChoices(); this.renderTiles(); this.renderEvents(true);
  }
  renderChoices() {
    super.renderChoices();
    if(!this.cameraSelect)return;
    this.cameraSelect.replaceChildren(make("option","Choose a camera",{value:""}));
    for(const cam of this.cameras) if(cam.enabled) this.cameraSelect.append(make("option",cam.name,{value:cam.id}));
    this.cameraSelect.value=this.mainCamera || "";
  }
  renderTiles() {
    super.renderTiles();
    if(!this.mainCamera || !this.selected.includes(this.mainCamera)) this.mainCamera=this.selected[0] || null;
    this.grid.dataset.count=String(this.selected.length);
    this.grid.className="grid"+(this.selected.length>2?" many":"");
    for(const [id,tile] of this.tiles){
      const old=tile.node.querySelector(".tile-head>button");
      if(old && !old.dataset.review){
        const focus=action("Make main",()=>this.focusCamera(id),{"aria-label":"Make "+this.cameras.find(c=>c.id===id).name+" the main camera"});
        focus.dataset.review="1";old.replaceWith(focus);
      }
      if(!tile.preview){
        tile.preview=make("img",undefined,{class:"preview-image",alt:"Recording preview"});
        tile.preview.hidden=true;tile.viewport.insertBefore(tile.preview,tile.still);
      }
    }
    if(this.mainCamera && this.tiles.has(this.mainCamera))this.grid.prepend(this.tiles.get(this.mainCamera).node);
    if(this.cameraSelect)this.cameraSelect.value=this.mainCamera || "";
  }
  focusCamera(id) {
    if(!this.selected.includes(id))return;
    this.mainCamera=id;this.renderTiles();this.persist();
  }
  async select(ids) {
    this.cancelThumbnails(true);this.mainCamera=ids.includes(this.mainCamera)?this.mainCamera:ids[0] || null;
    this.manualUntil=0;this.previewEpoch=null;this.initialReview=true;this.followEvent=true;
    await super.select(ids);
    this.renderChoices();this.renderEvents(true);
    if(this.chooser)this.chooser.hidden=this.selected.length>0;
  }
  async changeDay(day, follow=false) {
    this.cancelThumbnails(true);this.manualUntil=0;this.previewEpoch=null;this.initialReview=true;
    await super.changeDay(day,follow);
    this.chooseLatest();this.renderEvents(true);
  }
  async refresh(force=false) {
    const initial=this.initialPosition || this.initialReview;
    if(force){this.thumbnailFailures.clear();this.cancelThumbnails(false);}
    await super.refresh(force);
    if(!this.eventList)return;
    if(initial && !this.playing){this.chooseLatest();this.initialReview=false;}
    const failed=this.selected.filter(id=>this.catalogues.get(id)?.error);
    this.reviewStatus.textContent=failed.map(id=>this.cameras.find(c=>c.id===id)?.name+": "+this.catalogues.get(id).error).join(" · ");
    this.renderEvents();this.pumpThumbnails();
  }
  events(filtered=true) {
    const map=new Map();
    for(const camera of this.selected)for(const s of this.catalogues.get(camera)?.segments || []){
      const key=keyOf(camera,s);
      if(!map.has(key))map.set(key,{...s,camera,key,types:[],labels:[],sources:[]});
      const event=map.get(key);event.types.push(category(s));event.labels.push(eventLabel(s));event.sources.push(s);
    }
    return [...map.values()].filter(e=>!filtered || this.matches(e)).sort((a,b)=>a.start-b.start || a.camera.localeCompare(b.camera) || a.end-b.end);
  }
  matches(event) {
    if(this.eventFilter!=="all" && !event.types.includes(this.eventFilter))return false;
    const time=new Intl.DateTimeFormat("en-GB",{timeZone:this.timezone,hour12:false,hour:"2-digit",minute:"2-digit"}).format(new Date(event.start*1000));
    return (!this.rangeFrom || time>=this.rangeFrom) && (!this.rangeTo || time<=this.rangeTo);
  }
  chooseLatest() {
    const latest=this.events().at(-1);
    if(latest){this.epoch=latest.start;this.previewEpoch=this.epoch;this.selectedEvent=latest.key;}
    this.timeLabel.textContent=this.clock();this.renderTimeline();this.showGaps();
  }
  async filterEvents(value) {
    await this.pause();this.cancelThumbnails(false);this.manualUntil=0;
    this.eventFilter=value;this.rangeFrom=this.fromInput.value;this.rangeTo=this.toInput.value;
    for(const b of this.sidebar.querySelectorAll("[data-filter]"))b.setAttribute("aria-pressed",String(b.dataset.filter===value));
    const next=this.events().find(e=>e.start>=this.epoch) || this.events().at(-1);
    if(next){await super.seek(next.start);this.previewEpoch=next.start;this.selectedEvent=next.key;}
    else this.previewEpoch=null;
    this.followEvent=true;this.renderEvents(true);this.renderTimeline();this.showPreview();
  }
  async openEvent(event) {
    const navigation=++this.reviewNavigation;
    this.cancelThumbnails(false);this.manualUntil=0;this.previewEpoch=null;
    this.selectedEvent=event.key;this.followEvent=true;this.focusCamera(event.camera);
    await this.pause();
    if(navigation!==this.reviewNavigation)return;
    await super.seek(event.start);
    if(navigation!==this.reviewNavigation)return;
    await this.play();this.syncEventSelection(true);
  }
  async stepEvent(direction) {
    const list=this.events();if(!list.length)return;
    let chosen;
    if(direction<0)chosen=[...list].reverse().find(e=>e.start<this.epoch) || list[0];
    else chosen=list.find(e=>e.start>this.epoch);
    if(chosen)await this.openEvent(chosen);
  }
  async seek(epoch,preserveFailures=false) {
    this.previewEpoch=null;this.manualUntil=0;
    for(const tile of this.tiles.values())if(tile.preview)tile.preview.hidden=true;
    const raw=this.events(false).filter(e=>e.start<=epoch&&epoch<e.end);
    if(raw.length)this.manualUntil=Math.max(...raw.map(e=>e.end));
    await super.seek(epoch,preserveFailures);this.syncEventSelection(true);
  }
  cameraTarget(id,epoch) {
    if(!this.timezone || (this.eventFilter==="all"&&!this.rangeFrom&&!this.rangeTo) || epoch<this.manualUntil)return super.cameraTarget(id,epoch);
    const raw=this.catalogues.get(id)?.segments || [], windows=this.events();
    let next=null;
    for(const s of raw)for(const w of windows){
      const start=Math.max(epoch,s.start,w.start),end=Math.min(s.end,w.end);
      if(start<end && (next===null||start<next))next=start;
    }
    return next;
  }
  async request(method,suffix="",body) {
    const result=await super.request(method,suffix,body);
    if(method==="POST" && body?.action==="start" && this.manualUntil<=body.start && (this.eventFilter!=="all"||this.rangeFrom||this.rangeTo)){
      const windows=this.events().filter(e=>e.start<=body.start&&body.start<e.end);
      if(windows.length)result.end=Math.min(result.end,Math.max(...windows.map(e=>e.end)));
    }
    return result;
  }
  play(preserveFailures=false) {
    if(!this.events().length && !this.manualUntil)return Promise.resolve();
    this.cancelThumbnails(false);this.previewEpoch=null;
    for(const tile of this.tiles.values())if(tile.preview)tile.preview.hidden=true;
    return super.play(preserveFailures);
  }
  updateTime(id) {super.updateTime(id);this.syncEventSelection();}
  renderTimeline() {
    super.renderTimeline();
    if(!this.timezone)return;
    // Keep nonmatching recordings visible as muted context.
    for(const row of this.tracks?.children || []){
      const lane=row.querySelector(".track-lane"),id=lane?.dataset.camera;
      if(!id)continue;
      for(const clip of lane.querySelectorAll(".clip")){
        const event=this.events(false).find(e=>e.camera===id&&e.start===Number(clip.dataset.start));
        clip.classList.toggle("filtered",Boolean(event&&!this.matches(event)));
      }
    }
    this.syncEventSelection();
  }
  renderEvents(force=false) {
    if(!this.eventList || !this.timezone)return;
    const events=this.events();
    this.playButton.disabled=!events.length;
    const signature=JSON.stringify(events.map(e=>[e.key,e.labels,e.id]));
    if(!force && signature===this.eventSignature){this.syncEventSelection();this.showPreview();return;}
    this.eventSignature=signature;this.thumbnailObserver?.disconnect();
    this.eventList.replaceChildren();this.eventNodes.clear();
    const current=events.findIndex(e=>e.key===this.selectedEvent);
    if(this.followEvent && current>=0)this.eventPage=Math.floor(current/100);
    this.eventPage=Math.min(this.eventPage,Math.max(0,Math.ceil(events.length/100)-1));
    this.count.textContent=events.length+" events";
    if(!events.length){
      this.eventList.append(make("div",this.selected.length ? "No events match this day and filter." : "Choose a camera to browse its events.",{class:"event-empty"}));
    }
    const page=change=>{this.eventPage+=change;this.followEvent=false;this.renderEvents(true);this.eventList.scrollTop=0;};
    if(this.eventPage>0)this.eventList.append(action("↑ Earlier events",()=>page(-1),{class:"page-events"}));
    for(const event of events.slice(this.eventPage*100,(this.eventPage+1)*100)){
      const card=action("",()=>this.openEvent(event),{class:"event-card","aria-label":this.clock(event.start)+", "+this.cameras.find(c=>c.id===event.camera)?.name+", "+[...new Set(event.labels)].join(", ")});
      card.dataset.key=event.key;
      const art=make("div",undefined,{class:"event-art"});
      const img=make("img",undefined,{alt:"Recording preview",loading:"lazy"});img.hidden=true;
      const hint=make("span","Loading preview…");art.append(img,hint);
      const info=make("div",undefined,{class:"event-info"}),top=make("div",undefined,{class:"event-top"});
      top.append(make("strong",this.clock(event.start)),make("small",(event.end-event.start)+"s"));
      const camera=make("div",this.cameras.find(c=>c.id===event.camera)?.name,{class:"event-camera"});
      const dot=make("span",undefined,{class:"dot","aria-hidden":"true"});
      dot.style.background=this.color(event.camera);camera.prepend(dot);
      const kind=make("div",[...new Set(event.labels)].join(" · "),{class:"event-kind"});
      const state=make("span","",{class:"event-state"});kind.append(state);info.append(top,camera,kind);
      card.append(art,info);this.eventList.append(card);this.eventNodes.set(event.key,{card,img,hint,state,event});
      const url=this.imageUrls.get(event.key);
      if(url){img.src=url;img.hidden=false;hint.hidden=true;}
      else this.thumbnailObserver?.observe(card);
    }
    if((this.eventPage+1)*100<events.length)this.eventList.append(action("Later events ↓",()=>page(1),{class:"page-events"}));
    this.syncEventSelection(true);this.showPreview();
    requestAnimationFrame(()=>{if(this.isConnected){this.syncEventSelection(true);this.pumpThumbnails();}});
  }
  syncEventSelection(scroll=false) {
    if(!this.eventList)return;
    const events=this.events();
    const active=events.filter(e=>e.start<=this.epoch&&this.epoch<e.end);
    const event=active.find(e=>e.key===this.selectedEvent)||active.find(e=>e.camera===this.mainCamera)||active[0];
    const key=event?.key;
    const changed=key!==this.selectedEvent;
    if(key)this.selectedEvent=key;
    if(key && !this.eventNodes.has(key) && this.followEvent){
      this.eventPage=Math.floor(events.findIndex(e=>e.key===key)/100);this.renderEvents(true);return;
    }
    for(const [id,node] of this.eventNodes){
      node.card.setAttribute("aria-current",String(id===key));
      node.state.textContent=id===key?(this.playing?"Playing":"Selected"):"";
    }
    if(this.followEvent && key && (changed||scroll)){
      const node=this.eventNodes.get(key)?.card;
      if(node){const y=node.getBoundingClientRect().top-this.eventList.getBoundingClientRect().top+this.eventList.scrollTop;this.eventList.scrollTop=y-Math.max(0,(this.eventList.clientHeight-node.clientHeight)/2);}
    }
    this.followButton.hidden=this.followEvent;
  }
  showPreview() {
    if(this.previewEpoch===null || this.playing){for(const tile of this.tiles.values())if(tile.preview)tile.preview.hidden=true;return;}
    for(const [id,tile] of this.tiles){
      if(!tile.preview)continue;
      const event=this.events(false).find(e=>e.camera===id&&e.start<=this.epoch&&this.epoch<e.end);
      const url=event && this.imageUrls.get(event.key);
      tile.preview.hidden=!url;
      if(url){tile.preview.src=url;tile.status.textContent="Preview · press Play";tile.still.hidden=true;}
    }
  }
  queueThumbnail(key) {
    if(this.playing || this.downloadJob || document.hidden || !this.isConnected || this.imageUrls.has(key) || this.imageRequests.has(key))return;
    if((this.thumbnailFailures.get(key)||0)>Date.now())return;
    const node=this.eventNodes.get(key);if(!node)return;
    if([...this.imageRequests.values()].some(job=>job.camera===node.event.camera) || this.imageRequests.size>=2)return;
    const controller=new AbortController(), camera=node.event.camera, generation=this.imageGeneration;
    const job={controller,camera};this.imageRequests.set(key,job);
    const load=async()=>{
      let blob;
      if(this.thumbnailProvider)blob=await this.thumbnailProvider(node.event,controller.signal);
      else {
        if(!node.event.id)throw new Error("Preview unavailable");
        if(this._hass.auth.expired)await this._hass.auth.refreshAccessToken();
        const response=await fetch("/api/vigicam/recordings/"+encodeURIComponent(camera)+"/thumbnail?date="+this.day+"&event="+node.event.id,{
          signal:controller.signal,cache:"no-store",headers:{Authorization:"Bearer "+this._hass.auth.accessToken}});
        if(!response.ok)throw new Error("Preview unavailable");
        blob=await response.blob();
      }
      controller.signal.throwIfAborted();
      const url=URL.createObjectURL(blob);this.imageUrls.set(key,url);
      while(this.imageUrls.size>128){const oldest=this.imageUrls.keys().next().value;URL.revokeObjectURL(this.imageUrls.get(oldest));this.imageUrls.delete(oldest);}
      const current=this.eventNodes.get(key);
      if(current){current.img.src=url;current.img.hidden=false;current.hint.hidden=true;}
      this.showPreview();
    };
    load().catch(error=>{
      if(error.name!=="AbortError"){this.thumbnailFailures.set(key,Date.now()+60000);node.hint.textContent="Preview unavailable";}
    }).finally(()=>{
      if(this.imageRequests.get(key)===job)this.imageRequests.delete(key);
      if(this.isConnected && generation===this.imageGeneration)this.pumpThumbnails();
    });
  }
  pumpThumbnails() {
    if(!this.eventList)return;
    if(this.selectedEvent)this.queueThumbnail(this.selectedEvent);
    const root=this.eventList.getBoundingClientRect();
    for(const [key,node] of this.eventNodes){const rect=node.card.getBoundingClientRect();if(rect.bottom>=root.top-400&&rect.top<=root.bottom+400)this.queueThumbnail(key);}
  }
  cancelThumbnails(clear=false) {
    this.imageGeneration++;
    for(const job of this.imageRequests?.values() || [])job.controller.abort();
    this.imageRequests?.clear();
    if(clear){for(const url of this.imageUrls?.values() || [])URL.revokeObjectURL(url);this.imageUrls?.clear();this.thumbnailFailures?.clear();}
  }
  updateDownloadControls() {
    super.updateDownloadControls();
    if(this.playButton && this.timezone)this.playButton.disabled=Boolean(this.downloadJob)||(!this.events().length&&!this.manualUntil);
  }
  async pause() {await super.pause();this.pumpThumbnails();}
  disconnectedCallback() {
    this.reviewNavigation++;this.cancelThumbnails(true);this.thumbnailObserver?.disconnect();this.reviewResize?.disconnect();
    super.disconnectedCallback();
  }
}
if (!customElements.get("vigicam-recordings-card")) customElements.define("vigicam-recordings-card",VigiRecordingsCard);
window.customCards = window.customCards || [];
if (!window.customCards.some(card => card.type === "vigicam-recordings-card")) window.customCards.push({
  type:"vigicam-recordings-card", name:"VIGICam Recordings",
  description:"Browse SD events with thumbnails, detection filters and synchronized playback", preview:false
});

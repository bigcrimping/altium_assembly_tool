'use strict';

// ── App state ─────────────────────────────────────────────────────────────────
const state = {
  step: -1,          // current BOM row (-1 = none selected): its place in bom
  side: 'TOP',
  bom: [],           // rows in the order shown. The server knows a row by its .index instead
  bounds: {},        // { "R1": [x0,y0,x1,y1], ... }
  instances: new Map(),   // designator → [[x0,y0,x1,y1], ...] where several parts share it
  otherSides: new Map(),  // side ('TOP', 'BOTTOM' or null) of the parts that are not in the BOM
  placed: new Set(),
  units: [],         // [{id, label, done}] of the build, in order
  unitsTotal: 0,     // BOM parts per unit, which `done` counts towards
  unit: '',          // id of the unit this page is on; placed holds its parts
  variant: '',       // active assembly variant; bom holds the rows as fitted under it
  board: '',         // id of the board (a hash)
  revision: -1,      // of the server's session that this page shows (see Live sync)
  dnp: new Set(),
  partNotes: {},     // { "R1": {flag, text}, ... } on the active unit
  lineNotes: {},     // { row key: {flag, text}, ... } of the rows in bom, for every unit
  noteStyles: {},    // flag ('' for a note without one) → looks of its marker (notes.py),
                     // in order of severity
  noteScale: 1,      // size of the markers on the board
  maxNote: 0,        // longest text of a note
  hidden: { TOP: new Set(), BOTTOM: new Set() },  // hidden designators per view side
  viewbox: null,     // [x, y, w, h]
  loaded: false,
  hideFitted: false,
  issuesOnly: false,
  noteMarkers: true,
  autoZoom: false,
  labels: true,
  dnpView: false,   // show every DNP part board-wide instead of a single BOM row
  searchSn: true,   // include part numbers in search
  searchRefs: true, // include component designators in search
  silkscreenView: false, // show silkscreen layer outlines/text
  searchHits: null, // parts of the rows shown by an active search (null: no search or no match)
  searchRowCount: 0,
  found: null,      // the part that Enter in the filter box found: the only one highlighted,
                    // until something else is to be. No row is selected then, and dnpView is off
};

// Designators currently highlighted on the board: every DNP part when the DNP view is
// on, else the selected BOM row's components, else the part that was found, else the search
// matches (or null for none).
function activeDesignators() {
  if (state.found !== null) return [state.found];
  if (state.dnpView) {
    if (!state.dnp.size) return null;
    const out = [];
    state.bom.forEach(row => row.designators.forEach(d => {
      if (state.dnp.has(d)) out.push(d);
    }));
    return out;
  }
  if (state.step >= 0 && state.bom[state.step]) return state.bom[state.step].designators;
  return state.searchHits;
}

// Whether the board shows the search matches, or the part that was found: a selected row or
// the DNP view wins.
function searchDrivesView() {
  return state.step < 0 && !state.dnpView;
}

// designator → [svg elements] — rebuilt each time the base SVG is injected
const compElems = new Map();

// Undo/redo stacks of { designators, placed, wholeRow }: what this page did to a single toggled
// part, or to the parts that Place Row marked (wholeRow true)
const undoStack = [];
const redoStack = [];

// ── View / pan-zoom state ─────────────────────────────────────────────────────
const view = { scale: 1, tx: 0, ty: 0 };

// ── DOM refs ──────────────────────────────────────────────────────────────────
const boardContainer = document.getElementById('board-container');
const boardTransform = document.getElementById('board-transform');
const bomBody        = document.getElementById('bom-body');
const stepLabel      = document.getElementById('step-label');
const progressLabel  = document.getElementById('progress-label');
const boardNameEl    = document.getElementById('board-name');
const statusbar      = document.getElementById('statusbar');
const loadOverlay    = document.getElementById('load-overlay');
const loadError      = document.getElementById('load-error');
const pcbPathInput   = document.getElementById('pcb-path');
const prjPathInput   = document.getElementById('prj-path');
const searchInput    = document.getElementById('bom-search');
const variantSelect  = document.getElementById('variant-select');
const unitSelect     = document.getElementById('unit-select');
const banner         = document.getElementById('banner');

const SVG_NS = 'http://www.w3.org/2000/svg';

// Colour-blind-safe palette (Okabe-Ito) — mirror of the constants in pcb_model.py.
const SELECT_HIGHLIGHT_COLOR = '#56B4E9';  // sky blue — selected BOM row's parts
const PLACED_MARKER_COLOR    = '#009E73';  // bluish green — placed
const DNP_MARKER_COLOR       = '#D55E00';  // vermillion — DNP / no-fit
const SEARCH_HIGHLIGHT_COLOR = '#CC79A7';  // reddish purple — parts matching the search box
const SEARCH_LABEL_LIMIT = 150;  // no labels on a search highlight of more parts than this

// ── Init ──────────────────────────────────────────────────────────────────────
async function init() {
  try {
    const data = await fetchData();
    if (data.loaded) {
      applyData(data);
      await loadSvg();
    } else {
      showLoadOverlay();
    }
  } catch (e) {
    setStatus('Server error: ' + e.message);
  }
  connect();
}

function applyData(data) {
  forgetFound();
  state.bounds = data.bounds;
  state.instances = new Map(Object.entries(data.instances));
  state.otherSides = new Map(Object.entries(data.other_sides));
  state.placed = new Set(data.placed);
  state.dnp    = new Set(data.dnp);
  state.variant = data.active_variant;
  state.noteStyles = Object.fromEntries(data.note_styles.map(s => [s.flag, s]));
  state.noteScale = data.note_scale;
  state.maxNote = data.max_note;
  takeNotes(data);
  state.hidden = {
    TOP:    new Set((data.hidden && data.hidden.TOP)    || []),
    BOTTOM: new Set((data.hidden && data.hidden.BOTTOM) || []),
  };
  state.viewbox = data.viewbox || null;
  state.board  = data.board;
  state.revision = data.revision;
  state.loaded = true;
  state.step   = -1;
  state.side   = 'TOP';
  state.dnpView = false;
  state.bom    = inOrderPicked(data.bom);
  closeDetails();
  undoStack.length = 0;
  redoStack.length = 0;
  boardNameEl.textContent = data.board_name;
  showVariants(data);

  renderBomTable();
  enableControls(true);
  updateUnits(data);
  showLoadWarning(data);
  setDnpButton();
  updateSideButtons();
  updateNavigation();
  updateProgress();
  applyRowFilters();
  setStatus('Loaded ' + data.board_name + ' — ' + data.bom.length + ' BOM groups'
    + variantSuffix(data) + warningSuffix(data));
}

function showVariants(data) {
  if (data.variants && data.variants.length > 0) {
    variantSelect.innerHTML = '';
    data.variants.forEach(v => {
      const opt = document.createElement('option');
      opt.value = v;
      opt.textContent = v;
      if (v === data.active_variant) opt.selected = true;
      variantSelect.appendChild(opt);
    });
    variantSelect.disabled = data.variants.length <= 1;
  } else {
    variantSelect.innerHTML = '<option>[No Variations]</option>';
    variantSelect.disabled = true;
  }
}

// ── Load dialog ───────────────────────────────────────────────────────────────
function showLoadOverlay() {
  loadOverlay.classList.remove('hidden');
  loadError.classList.add('hidden');
  renderRecents();
  showChosenFiles();
  loadBoardList();
  pcbPathInput.focus();
}
function hideLoadOverlay() {
  loadOverlay.classList.add('hidden');
}

document.getElementById('btn-open').addEventListener('click', showLoadOverlay);
document.getElementById('btn-cancel-load').addEventListener('click', () => {
  if (uploading) uploading.abort();
  else if (state.loaded) hideLoadOverlay();
});
document.getElementById('btn-load-file').addEventListener('click', doLoad);
pcbPathInput.addEventListener('keydown', e => { if (e.key === 'Enter') doLoad(); });

function doLoad() {
  if (Object.keys(chosenFiles).length) return openUpload();
  const pcb = pcbPathInput.value.trim(), prj = prjPathInput.value.trim();
  if (!pathsAllowed) { showLoadError('Choose files to upload, or a board from the list.'); return; }
  if (!pcb) { showLoadError('PCB file path is required.'); return; }
  return openPath(pcb, prj);
}

function openPath(pcb, prj) {
  return openBoard({ pcb, prj }, () => post('/api/load', { pcb_path: pcb, prj_path: prj }));
}

// Have the server open another board, for all pages, and show it. recent: how to list it.
async function openBoard(recent, load) {
  const others = live.clients - 1, button = document.getElementById('btn-load-file');
  if (button.disabled) return;  // one is being opened
  if (others > 0 && !confirm(`${countText(others, 'other window')} or device${others > 1 ? 's are' : ' is'} `
      + 'connected and will change to this board too. Open it?')) return;
  setStatus('Loading…');
  loadError.classList.add('hidden');
  button.disabled = true;
  try {
    const resp = await load();
    if (!resp.ok) { showLoadError(resp.error); return; }
    addRecent(resp.upload ? { ...recent, upload: resp.upload } : recent);
    chooseNoFiles();
    hideLoadOverlay();
    await inOrder(async () => {
      applyData(await fetchData());
      await loadSvg();
    });
    if (resp.resumed) setStatus(statusbar.textContent + '  |  Carrying on with the progress made on it before');
  } catch (e) {
    showLoadError(e.message);
  } finally {
    button.disabled = false;
  }
}

function showLoadError(msg) {
  loadError.textContent = msg;
  loadError.classList.remove('hidden');
  setStatus('Load failed: ' + msg);
}

// ── Recent paths (localStorage) ───────────────────────────────────────────────
function getRecents() {
  try { return JSON.parse(localStorage.getItem('recentPcbPaths') || '[]'); }
  catch { return []; }
}

// item: { pcb: path, prj: path }, or { pcb: file name, upload: id } for an uploaded board
function addRecent(item) {
  const items = getRecents().filter(it => (it.upload || it.pcb) !== (item.upload || item.pcb));
  items.unshift(item);
  localStorage.setItem('recentPcbPaths', JSON.stringify(items.slice(0, 8)));
}

function renderRecents() {
  const box = document.getElementById('recent-list');
  const items = getRecents();
  box.innerHTML = '';
  if (!items.length) { box.classList.add('hidden'); return; }
  box.classList.remove('hidden');
  const title = document.createElement('label');
  title.textContent = 'Recent';
  box.appendChild(title);
  items.forEach(it => {
    const div = document.createElement('div');
    div.className = 'recent-item';
    div.textContent = it.pcb;
    div.title = it.pcb + (it.prj ? '\n' + it.prj : '');
    if (it.upload) {
      const badge = document.createElement('span');
      badge.className = 'upload-badge';
      badge.textContent = 'uploaded';
      div.prepend(badge);
      div.title += '\nUploaded from this browser. Click to open it again';
    }
    div.addEventListener('click', () => {
      if (it.upload) {
        openBoard(it, () => post('/api/load', { upload: it.upload }));
        return;
      }
      if (!pathsAllowed) {  // there are no fields to fill in
        openPath(it.pcb, it.prj || '');
        return;
      }
      chooseNoFiles();
      pcbPathInput.value = it.pcb;
      prjPathInput.value = it.prj || '';
    });
    box.appendChild(div);
  });
}

// Offer the boards in the folders shared by the server.
let maxUpload = Infinity, pathsAllowed = true;
async function loadBoardList() {
  const box = document.getElementById('board-list');
  try {
    const { boards, paths, max_upload } = await fetchJson('/api/boards');
    maxUpload = max_upload;
    pathsAllowed = paths;
    document.getElementById('path-fields').classList.toggle('hidden', !paths);
    box.innerHTML = '';
    box.classList.toggle('hidden', !boards.length);
    const title = document.createElement('label');
    title.textContent = 'Boards on the server';
    box.appendChild(title);
    boards.forEach(({ name, pcb, prj }) => {
      const div = document.createElement('div');
      div.className = 'recent-item';
      div.textContent = name;
      div.title = pcb + (prj ? '\n' + prj : '');
      div.addEventListener('click', () => openPath(pcb, prj));
      box.appendChild(div);
    });
  } catch (e) {
    showLoadError(e.message);
  }
}

// ── Upload ────────────────────────────────────────────────────────────────────
const fileInput = document.getElementById('file-input');
let chosenFiles = {};  // { pcb, prj, state }: those to upload
let uploading = null;  // the request while files are being sent

// Sort files by their extension into chosenFiles. A later one replaces one of its kind.
function chooseFiles(files) {
  loadError.classList.add('hidden');
  const unknown = [];
  [...files].forEach(file => {
    const kind = [['pcb', '.pcbdoc'], ['prj', '.prjpcb'], ['state', '.json']]
      .find(([, suffix]) => file.name.toLowerCase().endsWith(suffix));
    if (kind) chosenFiles[kind[0]] = file;
    else unknown.push(file.name);
  });
  showChosenFiles();
  if (unknown.length) {
    showLoadError(`Not a .PcbDoc, .PrjPcb or .popstate.json file: ${unknown.join(', ')}`);
  }
}

function chooseNoFiles() {
  chosenFiles = {};
  showChosenFiles();
}

function showChosenFiles() {
  const { pcb, prj, state: progress } = chosenFiles;
  document.getElementById('chosen-files').textContent = [
    pcb && `Board: ${pcb.name} (${(pcb.size / 1048576).toFixed(1)} MB)`,
    prj && `Project: ${prj.name}`, progress && `Progress: ${progress.name}`,
  ].filter(Boolean).join('\n');
  document.getElementById('btn-no-files').classList.toggle('hidden', !pcb && !prj && !progress);
  document.getElementById('btn-load-file').textContent = pcb ? 'Upload and Open' : 'Load PCB';
}

function openUpload() {
  const { pcb } = chosenFiles, files = Object.entries(chosenFiles);
  if (!pcb) { showLoadError('Choose the .PcbDoc file of the board too.'); return; }
  if (files.reduce((sum, [, file]) => sum + file.size, 0) > maxUpload) {
    showLoadError(`The files are larger than ${maxUpload / 1048576} MB.`);
    return;
  }
  return openBoard({ pcb: pcb.name }, () => sendFiles(files));
}

// With XMLHttpRequest, as fetch() does not tell how much has been sent.
function sendFiles(files) {
  const box = document.getElementById('upload-progress'), bar = box.querySelector('progress');
  const text = document.getElementById('upload-text');
  return new Promise((resolve, reject) => {
    if (live.state === 'lost') throw new Error(NOT_CONNECTED);
    const form = new FormData(), xhr = new XMLHttpRequest();
    form.append('client', clientId);
    files.forEach(([kind, file]) => form.append(kind, file));
    xhr.open('POST', '/api/upload');
    xhr.setRequestHeader('X-Requested-With', 'altium-assembly-tool');
    xhr.upload.onprogress = e => {
      bar.value = e.loaded / e.total;
      text.textContent = `Uploading… ${Math.floor(100 * bar.value)}%`;
    };
    xhr.upload.onload = () => {
      uploading = null;  // too late to cancel
      bar.removeAttribute('value');
      text.textContent = 'Reading the board…';
    };
    xhr.onload = () => {
      try { resolve(JSON.parse(xhr.responseText)); }
      catch { reject(new Error(`HTTP ${xhr.status}`)); }
    };
    xhr.onerror = () => reject(new Error('the upload was interrupted'));
    xhr.onabort = () => reject(new Error('the upload was cancelled'));
    bar.value = 0;
    text.textContent = 'Uploading…';
    box.classList.remove('hidden');
    uploading = xhr;
    xhr.send(form);
  }).finally(() => {
    uploading = null;
    box.classList.add('hidden');
  });
}

document.getElementById('btn-choose-files').addEventListener('click', () => fileInput.click());
document.getElementById('btn-no-files').addEventListener('click', chooseNoFiles);
fileInput.addEventListener('change', () => {
  chooseFiles(fileInput.files);
  fileInput.value = '';  // so that choosing the same file again is a change
});

// Files dropped anywhere on the page. With a board among them they are opened at once.
const hasFiles = e => !!e.dataTransfer && [...e.dataTransfer.types].includes('Files');
document.addEventListener('dragover', e => {
  if (!hasFiles(e)) return;
  e.preventDefault();  // or the browser would leave the page to show the file
  e.dataTransfer.dropEffect = noteDialog.open || uploading ? 'none' : 'copy';
  document.body.classList.toggle('dropping', !noteDialog.open && !uploading);
});
document.addEventListener('dragleave', e => {
  if (!e.relatedTarget) document.body.classList.remove('dropping');
});
document.addEventListener('drop', e => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  document.body.classList.remove('dropping');
  if (noteDialog.open || document.getElementById('btn-load-file').disabled) return;
  if (loadOverlay.classList.contains('hidden')) showLoadOverlay();
  chooseFiles(e.dataTransfer.files);
  if (chosenFiles.pcb && loadError.classList.contains('hidden')) openUpload();
});

// ── Live sync ─────────────────────────────────────────────────────────────────
// The server counts the changes to what all pages share: the board, its variant, and the units
// with their progress and notes. It sends each change to every page, also to the one that made
// it, which has it in the reply too. A page applies the changes in the order of their revision
// number, each once; if one is missing it fetches everything again. What a page shows and how
// (its unit, side, selection, zoom, filters, order) is its own business.
const clientId = Math.random().toString(36).slice(2, 12);  // to know this page's changes by
const NOT_CONNECTED = 'not connected to the server';
const live = {
  state: 'connecting',  // then 'live' or 'lost'. Changes are refused while it is lost
  source: null,         // the EventSource
  heard: 0,             // when the last event came
  seen: -1,             // newest revision known to exist
  session: '',          // of the server; revisions of another one don't compare
  clients: 1,           // pages connected
  catchingUp: null,     // promise of the queued catchUp()
};

function connect() {
  const source = live.source = new EventSource(`/api/events?client=${clientId}`);
  live.heard = Date.now();
  const on = (type, handle) => source.addEventListener(type, e => {
    if (source !== live.source) return;
    live.heard = Date.now();
    handle(JSON.parse(e.data));
  });
  on('ping', () => {});
  on('hello', ({ session, revision }) => {
    const restarted = session !== live.session;
    live.session = session;
    live.seen = restarted ? revision : Math.max(live.seen, revision);
    showConnection('live');
    if (restarted) state.revision = -1;
    if (state.revision < revision) catchUp();
  });
  on('full', ({ max }) => disconnected(`${max} windows and devices are connected already, which is the limit`));
  on('clients', ({ count }) => { live.clients = count; showConnection(live.state); });
  on('saved', ({ warning }) => showSaveWarning(warning));
  on('placement', change => onChange(change, applyPlacement));
  on('notes',     change => onChange(change, applyNotes));
  on('units',     change => onChange(change, applyUnits));
  on('build',     change => onChange(change));
  on('board',     change => onChange(change));
  source.onerror = () => { if (source === live.source) disconnected(); };
}

// Not left to the EventSource, which gives up for good if the server refuses it.
function disconnected(why = '') {
  live.source.close();
  live.source = null;
  showConnection('lost', why);
  setTimeout(reconnect, 1000);
}

async function reconnect() {
  try {
    if ((await fetch('/api/units')).status === 403) {  // until the link is opened, in any tab
      showConnection('lost', 'the server was started again: open the new link it printed');
      setTimeout(reconnect, 1000);
      return;
    }
  } catch { /* still away */ }
  connect();
}

// A connection can also die without an error, for example when a phone was asleep. The
// server sends something every 10 seconds.
setInterval(() => {
  if (live.source && Date.now() - live.heard > 25000) disconnected();
}, 2000);

function showConnection(connection, why = '') {
  live.state = connection;
  const chip = document.getElementById('connection'), lost = connection === 'lost';
  chip.textContent = lost ? 'Reconnecting…' : connection === 'live' ? `${live.clients} connected` : '';
  chip.classList.toggle('lost', lost);
  const box = document.getElementById('offline');
  box.classList.toggle('hidden', !lost);
  if (lost) {
    box.textContent = 'Not connected to the server' + (why ? ` (${why})` : '')
      + '. Trying again… Nothing can be changed until then.';
  }
}

function showSaveWarning(warning) {
  const chip = document.getElementById('save-warning');
  chip.classList.toggle('hidden', !warning);
  chip.title = warning || '';
}

// A change came from the server. Without `apply`, or if one before it is missing, fetch it all.
function onChange(change, apply) {
  live.seen = Math.max(live.seen, change.revision);
  if (change.revision <= state.revision) return;  // known from the reply, or fetched
  if (apply && change.revision === state.revision + 1 && change.board === state.board) {
    if (change.client !== clientId && change.designators && change.unit === state.unit) {
      forgetSteps(change.designators);
    }
    state.revision = change.revision;
    apply(change);
  } else if (change.client !== clientId) {  // else the reply is on its way
    catchUp();
  }
}

// Apply the change in a reply, unless its event was faster. Changes by others that came
// before it, and are still on their way, go first.
async function follow(resp, apply) {
  if (resp.revision === state.revision + 1) {
    state.revision = resp.revision;
    apply(resp);
    return;
  }
  for (let i = 0; i < 25 && state.revision < resp.revision; i++) {
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  if (state.revision < resp.revision) await fetchChanges();
}

// Show the unit and variant in a reply that has everything about them.
async function followBuild(resp, resort = false) {
  if (resp.revision < state.revision || resp.board !== state.board) {  // out of date by now
    if (resp.active_unit !== state.unit) forgetFound();
    state.unit = resp.active_unit;
    await fetchChanges();
  } else {
    state.revision = resp.revision;
    showBuild(resp, resort);
  }
}

// Fetch what changed, after the changes of this page under way. Does nothing if this page has
// all of it by then, unless its revision was set to -1.
function catchUp() {
  live.catchingUp ??= inOrder(async () => {
    live.catchingUp = null;
    if (state.revision < live.seen) await fetchChanges();
  }).catch(e => setStatus('Server error: ' + e.message));
}

async function fetchChanges() {
  do {
    const data = await fetchData();
    if (!data.loaded) { state.revision = data.revision; return; }
    if (data.board !== state.board) {
      const first = !state.loaded;
      applyData(data);
      if (first) hideLoadOverlay();
      await loadSvg();
      if (!first) setStatus(`${data.board_name} was opened by another window or device` + warningSuffix(data));
      continue;
    }
    const news = [];
    if (data.active_unit !== state.unit) {
      news.push(`${unitLabel()} is no longer there — now on ${data.units.find(u => u.id === data.active_unit).label}`);
    }
    if (data.active_variant !== state.variant) news.push(`Variant: ${data.active_variant}, changed by another window or device`);
    forgetSteps([...new Set([...state.placed, ...data.placed])]
      .filter(d => state.placed.has(d) !== data.placed.includes(d)));
    state.revision = data.revision;
    boardNameEl.textContent = data.board_name;
    showVariants(data);
    showBuild(data);
    if (news.length) setStatus(news.join('  |  '));
  } while (state.revision < live.seen);
}

// Everything the server has to show on this page.
async function fetchData() {
  const data = await fetchJson('/api/data?unit='
    + encodeURIComponent(state.unit || sessionStorage.getItem('unit') || ''));
  showSaveWarning(data.save_warning);
  return data;
}

// Send a change to the server, with what this page shows, on which it is based.
async function post(url, body) {
  if (live.state === 'lost') throw new Error(NOT_CONNECTED);
  try {
    return await fetchJson(url, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ variant: state.variant, ...(state.loaded ? { unit: state.unit, board: state.board } : {}), client: clientId, ...body }),
    });
  } catch (e) {
    state.revision = -1;  // it may have been made all the same
    catchUp();
    throw e;
  }
}

// Why the server refused a change. If this page was behind, it catches up first.
async function refusal(resp) {
  if (!resp.resync) return resp.error;
  await fetchChanges();
  return `${resp.error}. The page is up to date now, try again`;
}

// ── Controls ──────────────────────────────────────────────────────────────────
function enableControls(on) {
  ['btn-prev','btn-next','btn-place-row','btn-next-unplaced','btn-fit','btn-fit-sel','btn-auto-zoom','btn-labels','btn-notes','btn-silkscreen',
   'btn-clear','btn-dnp','btn-top','btn-bot','btn-hide-fitted','btn-issues-only','bom-search','btn-search-sn','btn-search-refs','bom-order','btn-export'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.disabled = !on;
  });
  updateResortButton();
  document.getElementById('btn-labels').classList.toggle('active-side', state.labels);
  document.getElementById('btn-notes').classList.toggle('active-side', state.noteMarkers);
  document.getElementById('btn-search-sn').classList.toggle('active-side', state.searchSn);
  document.getElementById('btn-search-refs').classList.toggle('active-side', state.searchRefs);
  document.getElementById('btn-silkscreen').classList.toggle('active-side', state.silkscreenView);
}

document.getElementById('btn-fit').addEventListener('click', fitView);
document.getElementById('btn-fit-sel').addEventListener('click', fitSelection);
document.getElementById('btn-clear').addEventListener('click', clearSelection);
document.getElementById('btn-prev').addEventListener('click', () => stepBy(-1));
document.getElementById('btn-next').addEventListener('click', () => stepBy(1));
document.getElementById('btn-place-row').addEventListener('click', placeRow);
document.getElementById('btn-next-unplaced').addEventListener('click', () => stepUnplaced(1));
document.getElementById('btn-top').addEventListener('click', () => setSide('TOP'));
document.getElementById('btn-bot').addEventListener('click', () => setSide('BOTTOM'));

document.getElementById('btn-auto-zoom').addEventListener('click', () => {
  state.autoZoom = !state.autoZoom;
  document.getElementById('btn-auto-zoom').classList.toggle('active-side', state.autoZoom);
  if (state.autoZoom) autoZoomNow();
});

document.getElementById('btn-labels').addEventListener('click', () => {
  state.labels = !state.labels;
  document.getElementById('btn-labels').classList.toggle('active-side', state.labels);
  updateLabels();
});

document.getElementById('btn-notes').addEventListener('click', () => {
  state.noteMarkers = !state.noteMarkers;
  document.getElementById('btn-notes').classList.toggle('active-side', state.noteMarkers);
  updateMarkers();
});

document.getElementById('btn-silkscreen').addEventListener('click', () => {
  state.silkscreenView = !state.silkscreenView;
  document.getElementById('btn-silkscreen').classList.toggle('active-side', state.silkscreenView);
  document.body.classList.toggle('show-silkscreen', state.silkscreenView);
});

document.getElementById('btn-search-sn').addEventListener('click', () => {
  state.searchSn = !state.searchSn;
  document.getElementById('btn-search-sn').classList.toggle('active-side', state.searchSn);
  onFiltersChanged();
});

document.getElementById('btn-search-refs').addEventListener('click', () => {
  state.searchRefs = !state.searchRefs;
  document.getElementById('btn-search-refs').classList.toggle('active-side', state.searchRefs);
  onFiltersChanged();
});

document.getElementById('btn-hide-fitted').addEventListener('click', () => {
  state.hideFitted = !state.hideFitted;
  document.getElementById('btn-hide-fitted').classList.toggle('active-side', state.hideFitted);
  onFiltersChanged();
});

document.getElementById('btn-issues-only').addEventListener('click', () => {
  state.issuesOnly = !state.issuesOnly;
  document.getElementById('btn-issues-only').classList.toggle('active-side', state.issuesOnly);
  onFiltersChanged();
});

document.getElementById('btn-dnp').addEventListener('click', toggleDnpView);

// Queued with the placement changes, which refer to rows of the variant they started in
variantSelect.addEventListener('change', () => {
  const varName = variantSelect.value;
  if (!varName) return;
  return inOrder(async () => {
    try {
      const resp = await post('/api/set_variant', { variant: varName });
      if (!resp.ok) {
        setStatus('Variant not changed: ' + await refusal(resp));
        variantSelect.value = state.variant;
        return;
      }
      await followBuild(resp, true);
      setStatus(`Variant: ${state.variant}  |  ${state.dnp.size} DNP part(s)`
        + variantSuffix(resp) + warningSuffix(resp));
    } catch (e) {
      variantSelect.value = state.variant;
      setStatus('Variant change error: ' + e.message);
    }
  });
});

// Show the BOM and progress of another variant or unit, keeping the selection if that part
// type is still in the BOM. The rows stay in the order they are in, if they are the same
// ones, unless resort is true.
function showBuild(resp, resort = false) {
  const selected = state.step >= 0 ? state.bom[state.step].key : null;
  const scroller = document.getElementById('bom-scroll'), scrollTop = scroller.scrollTop;
  if (resp.active_unit !== state.unit || resp.active_variant !== state.variant) forgetFound();
  if (resp.active_unit !== state.unit) {  // the steps are about the other unit
    undoStack.length = 0;
    redoStack.length = 0;
  }
  if (resp.load_warning !== loadWarning.text || resp.board_changed !== loadWarning.ask) {
    showLoadWarning(resp);  // else it may have been closed
  }
  const places = new Map(state.bom.map((row, place) => [row.index, place]));
  if (resp.active_variant !== state.variant || resp.bom.length !== places.size) resort = true;
  state.variant = variantSelect.value = resp.active_variant;
  state.placed = new Set(resp.placed);
  state.dnp = new Set(resp.dnp);
  takeNotes(resp);
  state.bom = resort ? inOrderPicked(resp.bom)
    : resp.bom.sort((a, b) => places.get(a.index) - places.get(b.index));
  showRows(selected);
  scroller.scrollTop = scrollTop;
  if (selectedRow) selectedRow.scrollIntoView({ block: 'nearest' });
  refreshBoard();
  updateUnits(resp);
}

// Fill the table with state.bom, selecting the row with a key (null: none).
function showRows(selected) {
  state.step = selected === null ? -1 : state.bom.findIndex(row => row.key === selected);
  renderBomTable();
  applyRowFilters();
  if (state.step >= 0) markSelectedRow(bomBody.children[state.step]);
}

// ── Order of the BOM ──────────────────────────────────────────────────────────
const orderSelect  = document.getElementById('bom-order');
const resortButton = document.getElementById('btn-resort');
orderSelect.value = localStorage.getItem('bomOrder') || 'designator';
if (orderSelect.selectedIndex < 0) orderSelect.value = 'designator';

// Rows sorted by the order picked. Each comes with its place in every order (bom_order.py)
// but Remaining, which is most parts to place on the viewed side first; ties, and the
// Designator order, go by index.
function inOrderPicked(rows) {
  const order = orderSelect.value;
  const place = order === 'remaining' ? row => -unplacedOnSide(row).length
    : row => row.positions[order] ?? row.index;
  return rows.map(row => [place(row), row])
    .sort(([a, rowA], [b, rowB]) => a - b || rowA.index - rowB.index).map(([, row]) => row);
}

function updateResortButton() {
  resortButton.disabled = !state.loaded || orderSelect.value !== 'remaining';
}

// Sort the BOM by the order picked. Placing parts does not do this, so that rows never move
// by themselves under the Remaining order. Queued with the placement changes, which refer to
// rows by their place.
function reorder() {
  return inOrder(() => {
    if (!state.loaded) return;
    const selected = state.step >= 0 ? state.bom[state.step].key : null;
    state.bom = inOrderPicked(state.bom);
    showRows(selected);
    if (selectedRow) selectedRow.scrollIntoView({ block: 'nearest' });
    else document.getElementById('bom-scroll').scrollTop = 0;
    updateDetails();  // it shows the row number
    setStatus(`Order: ${orderSelect.selectedOptions[0].textContent}`);
  });
}

orderSelect.addEventListener('change', () => {
  orderSelect.blur();  // the keyboard goes back to the BOM
  localStorage.setItem('bomOrder', orderSelect.value);
  updateResortButton();
  reorder();
});
resortButton.addEventListener('click', reorder);
document.querySelectorAll('#bom-table th[data-order]').forEach(th => {
  th.addEventListener('click', () => {
    if (!state.loaded) return;
    orderSelect.value = th.dataset.order;
    orderSelect.dispatchEvent(new Event('change'));
  });
});

// ── Exports ───────────────────────────────────────────────────────────────────
const exportMenu   = document.getElementById('export-menu');
const exportButton = document.getElementById('btn-export');

function showExportMenu(on) {
  exportMenu.classList.toggle('hidden', !on);
  exportMenu.style.translate = '';
  const left = exportMenu.getBoundingClientRect().left;
  if (left < 4) exportMenu.style.translate = `${4 - left}px`;  // off the edge of a narrow window
  exportButton.setAttribute('aria-expanded', on);
}
exportButton.addEventListener('click', () => showExportMenu(exportMenu.classList.contains('hidden')));
document.addEventListener('pointerdown', e => {
  if (!e.target.closest('#export-group')) showExportMenu(false);
});
exportMenu.querySelectorAll('button').forEach(button => {
  button.addEventListener('click', () => {
    showExportMenu(false);
    exportFile(button.dataset.export);
  });
});

// Download a file made by the server from the rows as shown here. Queued behind the
// placement changes, so that it has them all.
function exportFile(kind) {
  return inOrder(async () => {
    if (filterTimer) applyRowFilters();
    const query = new URLSearchParams({
      variant: state.variant, unit: state.unit, order: state.bom.map(row => row.index),
    });
    if (document.getElementById('export-shown').checked) {
      query.set('shown', state.bom.filter((_row, i) => bomBody.children[i].style.display !== 'none')
        .map(row => row.index));
    }
    if (document.getElementById('export-skip-complete').checked) query.set('skip_complete', '1');
    setStatus('Exporting…');
    try {
      const resp = await fetch(kind === 'progress' ? '/api/progress' : `/api/export/${kind}?${query}`);
      if (!resp.ok) {
        const reply = await resp.json().catch(() => ({ error: `HTTP ${resp.status}` }));
        setStatus('Nothing exported: ' + await refusal(reply));
        return;
      }
      const header = resp.headers.get('Content-Disposition');
      const coded = /filename\*=UTF-8''([^;]+)/.exec(header);
      const link = document.createElement('a');
      link.download = coded ? decodeURIComponent(coded[1]) : /filename="?([^";]+)/.exec(header)[1];
      link.href = URL.createObjectURL(await resp.blob());
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 60000);
      setStatus('Exported: ' + link.download
        + (kind === 'sheets' ? ' — open it and print it from the browser' : ''));
    } catch (e) {
      setStatus('Export error: ' + e.message);
    }
  });
}

// ── Units of the build ────────────────────────────────────────────────────────
// Take over the units and their progress from a reply or event of the server. Only a reply says
// which one to show.
function updateUnits(resp) {
  state.units = resp.units;
  state.unitsTotal = resp.units_total;
  if (resp.active_unit) {
    state.unit = resp.active_unit;
    sessionStorage.setItem('unit', state.unit);  // for a reload of this page
  }
  renderUnits();
  updateProgress();
}

// Units were added, renamed or deleted by another page.
function applyUnits(change) {
  if (change.units.some(u => u.id === state.unit)) updateUnits(change);
  else {  // this one was deleted
    state.revision = -1;
    catchUp();
  }
}

function percent(done, total) {
  return total ? Math.floor(100 * done / total) : 0;  // 100% only when complete
}

function renderUnits() {
  const { units, unit, unitsTotal } = state;
  const index = units.findIndex(u => u.id === unit);
  while (unitSelect.options.length > units.length) unitSelect.remove(units.length);
  while (unitSelect.options.length < units.length) {
    unitSelect.appendChild(document.createElement('option'));
  }
  units.forEach((u, i) => {
    unitSelect.options[i].value = u.id;
    unitSelect.options[i].textContent = `${u.label} — ${percent(u.done, unitsTotal)}%`
      + (u.issues ? ` — ${countText(u.issues, 'issue')}` : '');
  });
  unitSelect.selectedIndex = index;
  unitSelect.title = `Unit ${index + 1} of ${units.length}: ${units[index].label}`;
  ['unit-select', 'btn-new-unit', 'btn-rename-unit'].forEach(id => {
    document.getElementById(id).disabled = false;
  });
  document.getElementById('btn-prev-unit').disabled = index <= 0;
  document.getElementById('btn-next-unit').disabled = index >= units.length - 1;
  document.getElementById('btn-delete-unit').disabled = units.length < 2;
}

const unitLabel = () => state.units.find(u => u.id === state.unit).label;

// Add, rename, delete or select a unit. message: makes the status text once it is done.
// Queued with the placement changes, so that each of those is made on the unit it is for.
function changeUnits(action, body, message) {
  return inOrder(async () => {
    try {
      const resp = await post('/api/units/' + action, body);
      if (!resp.ok) {
        const why = await refusal(resp);
        renderUnits();  // the box may show the unit that could not be selected
        setStatus(`Cannot ${action} unit: ${why}`);
        return;
      }
      await followBuild(resp);
      setStatus(message() + warningSuffix(resp));
    } catch (e) {
      renderUnits();
      setStatus('Unit error: ' + e.message);
    }
  });
}

function selectUnit(id) {
  return changeUnits('select', { id }, () => `Unit: ${unitLabel()}`);
}

unitSelect.addEventListener('change', () => {
  unitSelect.blur();  // the keyboard goes back to the BOM
  selectUnit(unitSelect.value);
});

function stepUnit(dir) {
  const next = state.units[state.units.findIndex(u => u.id === state.unit) + dir];
  if (next) selectUnit(next.id);
}
document.getElementById('btn-prev-unit').addEventListener('click', () => stepUnit(-1));
document.getElementById('btn-next-unit').addEventListener('click', () => stepUnit(1));

// Mirror of PopulationState.next_label in population_state.py.
function nextUnitLabel() {
  const taken = new Set(state.units.map(u => u.label.toLowerCase()));
  let n = state.units.length + 1;
  while (taken.has(`unit ${n}`)) n++;
  return `Unit ${n}`;
}

document.getElementById('btn-new-unit').addEventListener('click', () => {
  const label = prompt('Name or serial number of the new unit:', nextUnitLabel());
  if (label !== null) changeUnits('add', { label }, () => `New unit: ${unitLabel()}`);
});

document.getElementById('btn-rename-unit').addEventListener('click', () => {
  const id = state.unit;
  const label = prompt('Name or serial number of this unit:', unitLabel());
  if (label !== null) changeUnits('rename', { id, label }, () => `Renamed to ${unitLabel()}`);
});

document.getElementById('btn-delete-unit').addEventListener('click', () => {
  const id = state.unit, label = unitLabel(), notes = Object.keys(state.partNotes).length;
  if (!confirm(`Delete ${label} and its progress (${state.placed.size} parts placed`
      + `${notes ? ', ' + countText(notes, 'note') : ''})? `
      + 'This cannot be undone.')) return;
  changeUnits('delete', { id }, () => `Deleted ${label} — now on ${unitLabel()}`);
});

// ── Banner: something is wrong with the loaded progress ───────────────────────
// boardChanged: it was saved for another version of the board, so ask whether to use it.
function showBanner(text, boardChanged) {
  document.getElementById('banner-text').textContent = text || '';
  document.getElementById('btn-use-anyway').classList.toggle('hidden', !boardChanged);
  document.getElementById('btn-start-fresh').classList.toggle('hidden', !boardChanged);
  banner.classList.toggle('hidden', !text);
}

let loadWarning = { text: null, ask: false };  // the one last shown
function showLoadWarning(resp) {
  loadWarning = { text: resp.load_warning, ask: resp.board_changed };
  showBanner(resp.load_warning, resp.board_changed);
}

function answerBoardChanged(fresh) {
  return inOrder(async () => {
    try {
      const resp = await post('/api/board_changed', { fresh });
      if (!resp.ok) { setStatus(`Not done: ${await refusal(resp)}`); return; }
      await followBuild(resp);
      setStatus((!fresh ? 'Using the saved progress for this board' : 'Started with nothing placed'
        + (resp.backup ? ` — the old progress is kept in ${resp.backup}` : '')) + warningSuffix(resp));
    } catch (e) {
      setStatus('Error: ' + e.message);
    }
  });
}
document.getElementById('btn-use-anyway').addEventListener('click', () => answerBoardChanged(false));
document.getElementById('btn-start-fresh').addEventListener('click', () => answerBoardChanged(true));
document.getElementById('btn-close-banner').addEventListener('click', () => showBanner(''));

function setDnpButton() {
  document.getElementById('btn-dnp').classList.toggle('active-side', state.dnpView);
}

function toggleDnpView() {
  state.dnpView = !state.dnpView;
  setDnpButton();
  if (state.dnpView) {
    // Whole-board DNP set drives the view — drop any single-row selection.
    forgetFound();
    state.step = -1;
    markSelectedRow(null);
    updateNavigation();
    const n = state.dnp.size;
    setStatus(n
      ? `DNP view: ${n} part(s) marked Do Not Fit`
      : 'DNP view: no parts marked Do Not Fit — load a .PrjPcb for DNP data');
  } else {
    setStatus('DNP view off');
  }
  refreshBoard();
  if (state.autoZoom) autoZoomNow();
  showSearchStatus();
}

// Typing is debounced; toggles and data changes call applyRowFilters directly.
let filterTimer = 0;
searchInput.addEventListener('input', () => {
  if (filterTimer) clearTimeout(filterTimer);
  if (state.found === null) {
    filterTimer = setTimeout(onFiltersChanged, 120);
    return;
  }
  // No debounce: the old matches would light up until the new ones do
  forgetFound();
  applyRowFilters();
  refreshBoard();
  if (state.autoZoom) autoZoomNow();
  showSearchStatus();
});

searchInput.addEventListener('keydown', e => {
  if (e.key !== 'Enter' || e.isComposing || !state.loaded) return;
  const desig = findDesignator(searchInput.value);
  if (desig !== null) findPart(desig);
});

// ── Finding one part ──────────────────────────────────────────────────────────
let foundMessage = '';  // what the status bar says about the found part

// The part on the board whose designator is the text, whatever its case and the spaces around
// it, or null. Mirror of PcbModel.find_designator in pcb_model.py.
function findDesignator(text) {
  const wanted = text.trim();
  if (!wanted) return null;
  const all = new Set([...Object.keys(state.bounds), ...state.bom.flatMap(row => row.designators)]);
  if (all.has(wanted)) return wanted;
  return [...all].filter(d => d.trim().toLowerCase() === wanted.toLowerCase()).sort()[0] ?? null;
}

// Highlight one part, wherever it is, and zoom to it.
function findPart(desig) {
  state.step = -1;
  if (state.dnpView) { state.dnpView = false; setDnpButton(); }
  markSelectedRow(null);
  state.found = desig;
  if (filterTimer) applyRowFilters();  // the table shows what matches the text, as without Enter
  updateNavigation();
  const side = sideOf(desig);
  if (side && side !== state.side) setSide(side);
  else refreshBoard();
  fitSelection();
  const box = boardContainer.getBoundingClientRect();
  identify(desig, box.left + box.width / 2, box.top + box.height / 2);  // where the part is now

  const row = rowOf(desig), count = boxesOf(desig).length;
  const parts = [desig];
  if (side) parts.push(side.toLowerCase() + ' side');
  parts.push(row ? row.comment : 'not in the BOM');
  if (state.dnp.has(desig)) parts.push('DNP, not fitted');
  if (count > 1) parts.push(`${count} parts have this designator`);
  if (!count) parts.push('nothing to see on the board');
  foundMessage = parts.join(' — ');
  setStatus(foundMessage);
  searchInput.select();  // so that the next one can be typed right away
}

// Have no found part, nor its message. The caller refreshes the board.
function forgetFound() {
  if (state.found === null) return;
  state.found = null;
  if (statusbar.textContent === foundMessage) setStatus('');
}

// Go back from the found part, if there is one, to what matches the filter box.
function leaveFound() {
  if (state.found === null) return;
  forgetFound();
  refreshBoard();
  if (state.autoZoom) autoZoomNow();
  showSearchStatus();
}

const rowOf = desig => state.bom.find(row => row.designators.includes(desig));

function clearSelection() {
  forgetFound();
  state.step = -1;
  if (state.dnpView) { state.dnpView = false; setDnpButton(); }
  markSelectedRow(null);
  updateNavigation();
  refreshBoard();
  if (state.autoZoom) autoZoomNow();
  showSearchStatus();
}

function setSide(side) {
  if (side === state.side) return;
  state.side = side;
  updateSideButtons();
  applySideFlip();
  refreshBoard();
  if (state.autoZoom) autoZoomNow();
  showSearchStatus();
}

function autoZoomNow() {
  if (activeDesignators()) fitSelection();
  else fitView();
}

function updateSideButtons() {
  document.getElementById('btn-top').classList.toggle('active-side', state.side === 'TOP');
  document.getElementById('btn-bot').classList.toggle('active-side', state.side === 'BOTTOM');
}

// Nearest unhidden BOM row before (dir = -1) or after (dir = 1) the current one (or
// `start`), or -1. With `accept`, only rows for which accept(row) is true count.
function visibleRowFrom(dir, start = state.step, accept = null) {
  for (let i = start + dir; i >= 0 && i < state.bom.length; i += dir) {
    const tr = bomBody.children[i];
    if (tr && tr.style.display !== 'none' && (!accept || accept(i))) return i;
  }
  return -1;
}

function stepBy(dir) {
  if (filterTimer) applyRowFilters();  // don't step by an out-of-date filter
  const idx = visibleRowFrom(dir);
  if (idx >= 0) selectStep(idx);
  else leaveFound();
}

// Parts of a BOM row still to be placed on the viewed side (DNP excluded).
function unplacedOnSide(row) {
  const hidden = state.hidden[state.side];
  return row.designators.filter(d =>
    !state.placed.has(d) && !state.dnp.has(d) && !hidden.has(d));
}

function unplacedRowFrom(dir, start) {
  if (filterTimer) applyRowFilters();
  return visibleRowFrom(dir, start, i => unplacedOnSide(state.bom[i]).length > 0);
}

// Go to the next (dir = 1) or previous (dir = -1) row with unplaced parts.
function stepUnplaced(dir) {
  if (!state.loaded) return;
  const idx = unplacedRowFrom(dir);
  if (idx < 0) {
    leaveFound();
    setStatus(`No more unplaced rows ${dir > 0 ? 'below' : 'above'} on this side`);
    return;
  }
  selectStep(idx);
  setStatus(`Step ${idx + 1} of ${state.bom.length}: ${state.bom[idx].comment}`
    + ` — ${unplacedOnSide(state.bom[idx]).length} to place on this side`);
}

function updateNavigation() {
  const n = state.bom.length, idx = state.step;
  document.getElementById('btn-prev').disabled = !state.loaded || visibleRowFrom(-1) < 0;
  document.getElementById('btn-next').disabled = !state.loaded || visibleRowFrom(1) < 0;
  document.getElementById('btn-place-row').disabled = !state.loaded || idx < 0;  // -1 in DNP view
  stepLabel.textContent = state.loaded
    ? (idx >= 0 ? `Step ${idx + 1} of ${n}` : `0 of ${n}`)
    : '';
}

function updateProgress() {
  if (!state.loaded) { progressLabel.textContent = ''; return; }
  let total = 0, done = 0;
  state.bom.forEach(row => {
    total += row.designators.length;
    row.designators.forEach(d => {
      if (state.placed.has(d) || state.dnp.has(d)) done++;
    });
  });
  const pct = total ? (100 * done / total) : 0;
  let text = `Fitted ${done}/${total} (${pct.toFixed(1)}%)`;
  const { units, unitsTotal } = state;
  if (units.length > 1) {
    const index = units.findIndex(u => u.id === state.unit);
    const batch = percent(units.reduce((sum, u) => sum + u.done, 0), unitsTotal * units.length);
    text += `  |  Unit ${index + 1} of ${units.length} — batch ${batch}%`;
  }
  const { issues } = units.find(u => u.id === state.unit) || {};
  if (issues) text += `  |  ${countText(issues, 'issue')}`;
  const lines = Object.values(state.lineNotes).filter(note => note.flag).length;
  if (lines) text += `  |  ${countText(lines, 'flagged BOM line')}`;
  progressLabel.textContent = text;
}

// ── BOM table ─────────────────────────────────────────────────────────────────
function escapeHtml(text) {
  return text.replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
}

function refsHtml(refs) {
  return refs.map(d => {
    const text = escapeHtml(d);
    if (state.placed.has(d)) return `<span class="ref-placed">${text}</span>`;
    if (state.dnp.has(d))    return `<span class="ref-dnp">${text}</span>`;
    return text;
  }).join(', ');
}

function renderBomTable() {
  bomBody.innerHTML = '';
  selectedRow = null;
  state.bom.forEach((row, idx) => {
    const tr = buildBomRow(row, idx);
    bomBody.appendChild(tr);
  });
}

function buildBomRow(row, idx) {
  const tr = document.createElement('tr');
  tr.dataset.idx = idx;
  tr.addEventListener('click', () => selectStep(idx));
  const cells = [
    { text: idx + 1,            center: true },
    { text: row.quantity,       center: true },
    { text: row.placed_count,   center: true, id: 'placed' },
    { text: row.to_place_count, center: true, id: 'toplace' },
    { text: row.comment,        badge: row.variant_badge },
    { text: row.part_number || '' },
    { html: refsHtml(row.top_refs), id: 'toprefs',
      sideDone: row.top_done && !row.all_done },
    { html: refsHtml(row.bot_refs), id: 'botrefs',
      sideDone: row.bot_done && !row.all_done },
  ];

  cells.forEach(c => {
    const td = document.createElement('td');
    if (c.html !== undefined) td.innerHTML = c.html;
    else td.textContent = c.text;
    if (c.badge) {
      const badge = document.createElement('span');
      badge.className = 'variant-badge';
      badge.textContent = c.badge;
      td.prepend(badge);
    }
    if (c.center) td.style.textAlign = 'center';
    if (c.sideDone) td.classList.add('cell-side-done');
    tr.appendChild(td);
  });

  if (row.all_done) tr.classList.add('row-all-done');
  if (row.variant_badge) tr.classList.add('row-variant');
  const edit = document.createElement('button');
  edit.className = 'btn line-note-button';
  edit.textContent = 'Note…';
  edit.title = 'Add or edit the note and issue flag of this BOM line, for all units';
  edit.tabIndex = -1;  // not a stop per row for the Tab key
  edit.addEventListener('mousedown', e => e.preventDefault());  // the focus stays where it is
  edit.addEventListener('click', e => { e.stopPropagation(); editLineNote(row.key); });
  tr.children[4].classList.add('name-cell');
  tr.children[4].appendChild(edit);
  showRowNotes(tr, row);
  return tr;
}

function updateBomRow(rowData) {
  const idx = state.bom.findIndex(row => row.index === rowData.index);
  state.bom[idx] = rowData;  // keep all_done etc. fresh for filters
  const tr = bomBody.children[idx];
  if (!tr) return;
  tr.children[2].textContent = rowData.placed_count;
  tr.children[3].textContent = rowData.to_place_count;
  tr.children[6].innerHTML   = refsHtml(rowData.top_refs);
  tr.children[7].innerHTML   = refsHtml(rowData.bot_refs);
  tr.classList.toggle('row-all-done', rowData.all_done);
  tr.children[6].classList.toggle('cell-side-done', rowData.top_done && !rowData.all_done);
  tr.children[7].classList.toggle('cell-side-done', rowData.bot_done && !rowData.all_done);
  // Refresh row-all-done cell backgrounds (the CSS rule targets td via row class)
  if (rowData.all_done) {
    [6, 7].forEach(i => tr.children[i].classList.remove('cell-side-done'));
  }
}

// BOM row object → its lower-cased / normalised search text, computed on first use.
// Rows are replaced (never edited) when their data changes, so entries can't go stale.
// They hold the notes too, so takeNotes() starts over.
let searchTexts = new WeakMap();

// Fields are newline-joined: a term never contains whitespace, so a match cannot
// span fields (e.g. R1+R2 normalized to "r1r2" falsely matching "1r").
function searchText(fields) {
  return {
    low:  fields.map(f => f.toLowerCase()).join('\n'),
    norm: fields.map(f => f.replace(/[^a-zA-Z0-9]/g, '').toLowerCase()).join('\n'),
  };
}

function rowSearchTexts(row) {
  let texts = searchTexts.get(row);
  if (!texts) {
    texts = {
      name: searchText([row.comment || '']),
      pn:   searchText([row.part_number || '', row.extra_text || '',
                        ...rowNotes(row).flatMap(([, note]) => noteSummary(note).split(/\s+/))]),
      refs: searchText(row.designators || []),
    };
    searchTexts.set(row, texts);
  }
  return texts;
}

function queryTerms(q) {
  return q.toLowerCase().split(/\s+/).filter(Boolean)
    .map(term => ({ term, norm: term.replace(/[^a-z0-9]/g, '') }));
}

function rowMatchesQuery(row, terms) {
  if (!terms.length) return true;
  const texts = rowSearchTexts(row);
  const groups = [texts.name];
  if (state.searchSn) groups.push(texts.pn);
  if (state.searchRefs) groups.push(texts.refs);
  return terms.every(({ term, norm }) =>
    groups.some(g => g.low.includes(term) || (norm !== '' && g.norm.includes(norm))));
}

// The user changed the search, Hide Fitted or Issues Only.
function onFiltersChanged() {
  const before = state.searchHits;
  applyRowFilters();
  if (state.autoZoom && searchDrivesView() && state.found === null && !sameParts(before, state.searchHits)) autoZoomNow();
  if (searchInput.value.trim()) showSearchStatus();  // but not over that of a found part
  else if (statusbar.textContent.startsWith('Search:')) setStatus('Search cleared');
}

function sameParts(a, b) {
  return a === b || (!!a && !!b && a.length === b.length && a.every((d, i) => d === b[i]));
}

// Say what an active search highlights on the board, if it does. A found part has a message of
// its own.
function showSearchStatus() {
  if (!state.loaded || state.found !== null || !searchDrivesView() || !searchInput.value.trim()) return;
  const hits = state.searchHits;
  if (!hits) { setStatus('Search: no matching rows'); return; }
  const rows = state.searchRowCount, hidden = state.hidden[state.side];
  const onSide = hits.filter(d => !hidden.has(d)).length;
  setStatus(`Search: ${rows} row${rows === 1 ? '' : 's'}, ${hits.length} part${hits.length === 1 ? '' : 's'}`
    + ` (${onSide} on this side)`);
}

// Hide rows per Hide Fitted, Issues Only and the search box, and highlight the parts of the rows a
// search leaves.
function applyRowFilters() {
  // Typing that was still waiting for its delay is applied here, so say what it matches as well:
  // a change from another window can get in before the delay is over.
  const typed = filterTimer !== 0;
  if (typed) { clearTimeout(filterTimer); filterTimer = 0; }
  filterRows();
  if (typed && searchInput.value.trim()) showSearchStatus();
}

function filterRows() {
  const terms = queryTerms(searchInput.value);
  const matched = [];
  state.bom.forEach((row, idx) => {
    const tr = bomBody.children[idx];
    if (!tr) return;
    const hide = (state.hideFitted && row.all_done)
      || (state.issuesOnly && !rowNotes(row).length) || !rowMatchesQuery(row, terms);
    tr.style.display = hide ? 'none' : '';
    if (terms.length && !hide) matched.push(row);
  });
  updateNavigation();
  state.searchRowCount = matched.length;
  const hits = matched.length ? matched.flatMap(row => row.designators) : null;
  if (sameParts(hits, state.searchHits)) return;
  state.searchHits = hits;
  if (searchDrivesView()) refreshBoard();
}

let selectedRow = null;  // the <tr> showing as selected

function markSelectedRow(tr) {
  if (selectedRow) selectedRow.classList.remove('selected');
  selectedRow = tr || null;
  if (selectedRow) selectedRow.classList.add('selected');
}

function selectStep(idx) {
  const wasDnp = state.dnpView;
  if (idx === state.step && !wasDnp) return;
  if (wasDnp) { state.dnpView = false; setDnpButton(); }
  forgetFound();
  state.step = idx;
  const tr = bomBody.children[idx];
  markSelectedRow(tr);
  if (tr) tr.scrollIntoView({ block: 'nearest' });
  updateNavigation();
  refreshBoard();
  if (state.autoZoom) fitSelection();
  if (state.bom[idx]) {
    setStatus(`Step ${idx + 1} of ${state.bom.length}: ${state.bom[idx].comment}`);
  }
}

// ── SVG loading ───────────────────────────────────────────────────────────────
// The base SVG is fetched ONCE per board load. Step / side changes only touch the
// components that change on the already-loaded DOM — no network, no re-parse, and the
// user's zoom/pan is preserved.
async function loadSvg() {
  try {
    const resp = await fetch('/api/svg');
    if (!resp.ok) { setStatus(`SVG load failed (HTTP ${resp.status})`); return; }
    const svgText = await resp.text();
    boardTransform.innerHTML = svgText;
    buildCompIndex();
    applySideFlip();
    refreshBoard();
    fitView();
  } catch (e) {
    setStatus('SVG load error: ' + e.message);
  }
}

// What is currently applied to the injected SVG, so that a refresh only has to touch
// what changed. Reset whenever a new SVG is injected.
let shownHidden = new Set();  // designators with .comp-hidden
let shownActive = new Set();  // designators highlighted (.comp-active)
let shownColor = '';          // … in this colour
let markerEls = [];
let labelEls = [];

function buildCompIndex() {
  compElems.clear();
  shownHidden = new Set();
  shownActive = new Set();
  markerEls = [];
  labelEls = [];
  const svg = boardTransform.querySelector('svg');
  if (!svg) return;
  svg.querySelectorAll('[data-component]').forEach(el => {
    const d = el.getAttribute('data-component');
    let arr = compElems.get(d);
    if (!arr) { arr = []; compElems.set(d, arr); }
    arr.push(el);
    // Remember the original colours so a selection highlight can be reverted.
    el._origFill   = el.getAttribute('fill');
    el._origStroke = el.getAttribute('stroke');
  });
}

// Recolour a component's real fill/stroke to a highlight colour, leaving
// 'none' fills and gradient references (e.g. the pin-1 stripe) untouched.
function highlightEl(el, color) {
  const f = el._origFill, s = el._origStroke;
  if (f && f !== 'none' && !f.startsWith('url(')) el.setAttribute('fill', color);
  if (s && s !== 'none' && !s.startsWith('url(')) el.setAttribute('stroke', color);
}

function restoreEl(el) {
  if (el._origFill   != null) el.setAttribute('fill', el._origFill);
  if (el._origStroke != null) el.setAttribute('stroke', el._origStroke);
}

// Bring dim/hide classes, markers, and labels up to date with the current step + side.
function refreshBoard() {
  applyHighlight();
  updateMarkers();
  updateLabels();
  updateDetails();
}

function applyHighlight() {
  const svg = boardTransform.querySelector('svg');
  if (!svg) return;
  const hidden = state.hidden[state.side] || new Set();
  const selected = activeDesignators();
  const active = new Set((selected || []).filter(d => !hidden.has(d)));

  // Run fn on every element of the designators that are in a but not in b
  const forNew = (a, b, fn) => a.forEach(d => {
    if (!b.has(d)) (compElems.get(d) || []).forEach(fn);
  });
  if (hidden !== shownHidden) {  // the side (or the board data) changed
    forNew(shownHidden, hidden, el => el.classList.remove('comp-hidden'));
    forNew(hidden, shownHidden, el => el.classList.add('comp-hidden'));
    shownHidden = hidden;
  }
  forNew(shownActive, active, el => { el.classList.remove('comp-active'); restoreEl(el); });
  const color = searchDrivesView() ? SEARCH_HIGHLIGHT_COLOR : SELECT_HIGHLIGHT_COLOR;
  const current = color === shownColor ? shownActive : new Set();  // already right
  forNew(active, current, el => { el.classList.add('comp-active'); highlightEl(el, color); });
  shownActive = active;
  shownColor = color;
  svg.classList.toggle('has-selection', selected !== null);  // dims the rest (style.css)
}

// Mirror the board for bottom-side view. Markers and labels live inside the
// SVG, so they flip along with the components and stay aligned automatically.
function applySideFlip() {
  const svg = boardTransform.querySelector('svg');
  if (!svg) return;
  svg.style.transformOrigin = '50% 50%';
  svg.style.transform = state.side === 'BOTTOM' ? 'scaleX(-1)' : '';
}

// ── Placed / DNP markers + designator labels ──────────────────────────────────
// The extent of each part with a designator: a board can have several.
function boxesOf(desig) {
  return state.instances.get(desig) || (Object.hasOwn(state.bounds, desig) ? [state.bounds[desig]] : []);
}

function updateMarkers() {
  const svg = boardTransform.querySelector('svg');
  if (!svg) return;
  markerEls.forEach(el => el.remove());
  markerEls = [];
  const hidden = state.hidden[state.side] || new Set();
  if (state.noteMarkers) {
    Object.keys(state.partNotes).sort().forEach(desig => {
      const b = state.bounds[desig];
      if (b && b.length >= 4 && !hidden.has(desig)) addNoteMarker(svg, b, state.partNotes[desig].flag);
    });
  }
  const active = activeDesignators();
  if (!active) return;
  active.forEach(desig => {
    if (hidden.has(desig)) return;
    boxesOf(desig).forEach(b => {
      if (state.placed.has(desig))   addPlacedMarker(svg, b);
      else if (state.dnp.has(desig)) addDnpMarker(svg, b);
    });
  });
}

function addPlacedMarker(svg, [x0, y0, x1, y1]) {
  const rect = document.createElementNS(SVG_NS, 'rect');
  rect.setAttribute('class', 'placed-marker');
  rect.setAttribute('x', x0);
  rect.setAttribute('y', y0);
  rect.setAttribute('width', Math.abs(x1 - x0));
  rect.setAttribute('height', Math.abs(y1 - y0));
  rect.setAttribute('fill', 'none');
  rect.setAttribute('stroke', PLACED_MARKER_COLOR);
  rect.setAttribute('stroke-width', '0.25');
  svg.appendChild(rect);
  markerEls.push(rect);
}

function addDnpMarker(svg, [x0, y0, x1, y1]) {
  [[x0, y0, x1, y1], [x1, y0, x0, y1]].forEach(([ax, ay, bx, by]) => {
    const ln = document.createElementNS(SVG_NS, 'line');
    ln.setAttribute('class', 'dnp-marker');
    ln.setAttribute('x1', ax);
    ln.setAttribute('y1', ay);
    ln.setAttribute('x2', bx);
    ln.setAttribute('y2', by);
    ln.setAttribute('stroke', DNP_MARKER_COLOR);
    ln.setAttribute('stroke-width', '0.25');
    ln.setAttribute('stroke-linecap', 'round');
    svg.appendChild(ln);
    markerEls.push(ln);
  });
}

// On the corner of the part that is at the top right as seen, whatever is selected. Mirror of
// PcbModel.add_note_markers in pcb_model.py.
function addNoteMarker(svg, [x0, y0, x1], flag) {
  const mirrored = state.side === 'BOTTOM', scale = state.noteScale, r = 60 * scale;
  const [x, y, w, h] = state.viewbox;
  const within = (value, from, size) => Math.min(Math.max(value, from + r), from + size - r);
  const cx = within(mirrored ? x0 - r / 2 : x1 + r / 2, x, w);
  const g = noteShape(flag);
  g.setAttribute('class', 'note-marker');
  g.setAttribute('transform', `translate(${cx} ${within(y0 - r / 2, y, h)}) scale(${mirrored ? -scale : scale} ${scale})`);
  svg.appendChild(g);
  markerEls.push(g);
}

function updateLabels() {
  const svg = boardTransform.querySelector('svg');
  if (!svg) return;
  labelEls.forEach(el => el.remove());
  labelEls = [];
  if (!state.labels) return;
  const hidden = state.hidden[state.side] || new Set();
  const active = (activeDesignators() || []).filter(d => !hidden.has(d));
  if (searchDrivesView() && active.length > SEARCH_LABEL_LIMIT) return;
  active.flatMap(desig => boxesOf(desig).map(b => [desig, b])).forEach(([desig, b]) => {
    const [x0, y0, x1, y1] = b;
    const w = x1 - x0, h = y1 - y0;
    // Fit within the part: scale to the short side, shrink for long refs,
    // floor so tiny parts still get a legible label.
    let size = Math.min(Math.min(w, h) * 0.55, (w * 1.6) / Math.max(desig.length, 1));
    size = Math.max(size, 0.25);
    const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    const t = document.createElementNS(SVG_NS, 'text');
    t.setAttribute('class', 'desig-label');
    t.setAttribute('x', cx);
    t.setAttribute('y', cy + size * 0.35);
    t.setAttribute('font-size', size);
    t.setAttribute('text-anchor', 'middle');
    t.setAttribute('fill', '#ffe000');
    t.setAttribute('font-family', 'sans-serif');
    if (state.side === 'BOTTOM') {
      // Counter-mirror so the outer CSS flip leaves the text readable
      t.setAttribute('transform', `translate(${2 * cx} 0) scale(-1 1)`);
    }
    t.textContent = desig;
    svg.appendChild(t);
    labelEls.push(t);
  });
}

// ── Component lookup + identify ───────────────────────────────────────────────
function componentFromElement(el) {
  while (el && el !== boardTransform && el !== document.body) {
    const d = el.getAttribute ? el.getAttribute('data-component') : null;
    if (d) return d;
    el = el.parentElement;
  }
  return null;
}

function componentFromPoint(cx, cy) {
  return componentFromElement(document.elementFromPoint(cx, cy));
}

// x, y: where the part was clicked (client coordinates)
function identify(desig, x, y) {
  const idx = state.bom.findIndex(r => r.designators.includes(desig));
  let msg = desig;
  if (idx >= 0) {
    const row = state.bom[idx];
    msg += ' — ' + row.comment;
    if (row.description) msg += ' — ' + row.description;
    msg += `  (row ${idx + 1})`;
    const tr = bomBody.children[idx];
    if (tr && tr.style.display !== 'none') {
      tr.scrollIntoView({ block: 'nearest' });
      tr.classList.remove('flash');
      void tr.offsetWidth;  // restart the CSS animation
      tr.classList.add('flash');
    }
  }
  setStatus(msg);
  detailsRef = desig;
  updateDetails();
  placeDetails(x, y);
}

// ── Component details card ────────────────────────────────────────────────────
const detailsCard = document.getElementById('details-card');
let detailsRef = null;  // designator shown in the card, null while it is closed

function closeDetails() {
  detailsRef = null;
  detailsCard.classList.add('hidden');
}

// [name, search URL] per distributor, or [] without a part number or comment.
// Mirror of BomEntry.distributor_links in pcb_model.py.
function distributorLinks(row) {
  const term = row.part_number || (row.comment !== '(No Comment)' ? row.comment : '');
  if (!term) return [];
  return [
    ['Digi-Key', 'https://www.digikey.com/en/products/result?keywords='],
    ['Mouser',   'https://www.mouser.com/c/?q='],
    ['LCSC',     'https://www.lcsc.com/search?q='],
    ['Octopart', 'https://octopart.com/search?q='],
  ].map(([name, base]) => [name, base + encodeURIComponent(term)]);
}

// Bring the card, if open, up to date with the placement, variant and BOM data.
function updateDetails() {
  if (detailsRef === null) return;
  const set = (id, text) => { document.getElementById(id).textContent = text || '—'; };
  const idx = state.bom.findIndex(r => r.designators.includes(detailsRef));
  const row = state.bom[idx] || {};
  const substitute = (row.substitutes || {})[detailsRef];
  set('details-ref', detailsRef);
  set('details-name', row.comment);
  set('details-pn', row.part_number);
  set('details-desc', row.description);
  set('details-footprint', (row.footprint || '') + (substitute && substitute.footprint_note
    ? ` (${substitute.footprint_note})` : ''));
  set('details-variant', substitute && substitute.details);  // most parts have none
  ['details-variant', 'details-variant-label'].forEach(id =>
    document.getElementById(id).classList.toggle('hidden', !substitute));
  set('details-side', { TOP: 'Top', BOTTOM: 'Bottom' }[sideOf(detailsRef)]);
  set('details-row', idx < 0 ? 'Not in the BOM' : `${idx + 1} (quantity ${row.quantity})`);
  document.getElementById('btn-copy-pn').classList.toggle('hidden', !row.part_number);
  [['details-note', state.partNotes[detailsRef]],
   ['details-line-note', state.lineNotes[row.key]]].forEach(([id, note]) => {
    set(id, note && noteSummary(note));
    [id, id + '-label'].forEach(el => document.getElementById(el).classList.toggle('hidden', !note));
  });

  const placed = state.placed.has(detailsRef), dnp = state.dnp.has(detailsRef);
  set('details-status', placed ? 'Placed' + (dnp ? ' (marked DNP)' : '')
    : dnp ? 'DNP — do not fit' : 'Not placed');
  document.getElementById('details-status').className =
    placed ? 'ref-placed' : dnp ? 'ref-dnp' : '';

  const links = document.getElementById('details-links');
  links.innerHTML = '';
  (idx < 0 ? [] : distributorLinks(row)).forEach(([name, url]) => {
    const a = document.createElement('a');
    a.className = 'btn';
    a.href = a.title = url;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.textContent = name;
    links.appendChild(a);
  });
}

// Show the card in a corner that is clear of the clicked point, staying put if possible:
// the second click of a double-click has to reach the board.
function placeDetails(x, y) {
  detailsCard.classList.remove('hidden', 'over-bom');
  const at = (left, bottom) => {
    detailsCard.classList.toggle('at-left', left);
    detailsCard.classList.toggle('at-bottom', bottom);
  };
  const now = [detailsCard.classList.contains('at-left'), detailsCard.classList.contains('at-bottom')];
  for (const corner of [now, [false, false], [true, false], [false, true], [true, true]]) {
    at(...corner);
    const r = detailsCard.getBoundingClientRect();
    if (x < r.left - 8 || x > r.right + 8 || y < r.top - 8 || y > r.bottom + 8) return;
  }
  detailsCard.classList.add('over-bom');  // no room beside the click (small screens)
}

async function copyText(text) {
  try {
    if (navigator.clipboard) await navigator.clipboard.writeText(text);
    else copyBySelection(text);  // the browser offers it only on this computer or with HTTPS
    setStatus('Copied ' + text);
  } catch (e) {
    setStatus('Copy failed: ' + e.message);
  }
}

function copyBySelection(text) {
  const box = document.createElement('textarea'), focused = document.activeElement;
  box.value = text;
  box.style.position = 'fixed';  // no scrolling to it
  document.body.appendChild(box);
  box.select();
  const done = document.execCommand('copy');
  box.remove();
  if (focused) focused.focus({ preventScroll: true });
  if (!done) throw new Error('not allowed by the browser');
}

document.getElementById('btn-close-details').addEventListener('click', closeDetails);
document.getElementById('btn-copy-ref').addEventListener('click', () => copyText(detailsRef));
document.getElementById('btn-copy-pn').addEventListener('click', () =>
  copyText(document.getElementById('details-pn').textContent));
// Clicking a button or link in the card leaves the keyboard focus where it was
detailsCard.addEventListener('mousedown', e => {
  if (e.target.closest('button, a')) e.preventDefault();
});

// ── Notes and issue flags ─────────────────────────────────────────────────────
// They are not part of undo and redo, which are for placement.
const noteDialog = document.getElementById('note-dialog');
const noteText   = document.getElementById('note-text');
const noteSave   = document.getElementById('btn-note-save');
const noteError  = document.getElementById('note-error');
let noteTarget = null;  // what the open editor is for: { url, body, what, note, current }

const countText = (count, what) => `${count} ${what}${count === 1 ? '' : 's'}`;

// Take over the notes from a reply of the server.
function takeNotes(resp) {
  // Without a prototype, a part called "constructor" has no note unless it has one
  state.partNotes = Object.assign(Object.create(null), resp.part_notes);
  state.lineNotes = Object.assign(Object.create(null), resp.line_notes);
  searchTexts = new WeakMap();
}

// The notes changed, on this page or another one.
function applyNotes(change) {
  takeNotes(change.unit === state.unit ? change : { ...change, part_notes: state.partNotes });
  state.bom.forEach((row, i) => showRowNotes(bomBody.children[i], row));
  applyRowFilters();
  updateMarkers();
  updateDetails();
  updateUnits(change);
  if (noteDialog.open && change.client !== clientId) {
    const { note, current } = noteTarget, now = current() || { flag: '', text: '' };
    if (now.flag !== note.flag || now.text !== note.text) showNoteConflict(now, false);
  }
}

// The looks of a flag. One the server does not know is a plain note under its own name.
const noteStyle = flag => state.noteStyles[flag] || { ...state.noteStyles[''], label: flag };

// Mirror of Note.summary in notes.py.
function noteSummary(note) {
  return [note.flag && noteStyle(note.flag).label, note.text].filter(Boolean).join(': ');
}

// [designator or null for the line, note] of each note on a BOM row and its parts.
function rowNotes(row) {
  const parts = row.designators.filter(d => state.partNotes[d]).map(d => [d, state.partNotes[d]]);
  const line = state.lineNotes[row.key];
  return line ? [[null, line], ...parts] : parts;
}

// Mirror of row_tooltip in notes.py.
function rowNotesText(notes) {
  const line = notes.filter(([d]) => d === null), parts = notes.filter(([d]) => d !== null);
  return [
    ...line.map(([, note]) => `BOM line — ${noteSummary(note)}`),
    ...parts.slice(0, 10).map(([d, note]) => `${d} — ${noteSummary(note)}`),
    ...(parts.length > 10 ? [`… and ${parts.length - 10} more`] : []),
  ].join('\n');
}

// The marker of a flag, centred on 0,0 and about 100 units across.
function noteShape(flag) {
  const style = noteStyle(flag);
  const make = (name, attributes) => {
    const el = document.createElementNS(SVG_NS, name);
    Object.entries(attributes).forEach(([key, value]) => el.setAttribute(key, value));
    return el;
  };
  const g = make('g', {});
  g.appendChild(make('path', { d: style.path, fill: style.color, stroke: style.ink, 'stroke-width': 9 }));
  const mark = make('text', { x: 0, y: 25 + style.drop, 'font-size': 72, 'font-weight': 'bold',
    'text-anchor': 'middle', fill: style.ink, 'font-family': 'sans-serif' });
  mark.textContent = style.mark;
  g.appendChild(mark);
  return g;
}

function noteIcon(flag) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('class', 'note-icon');
  svg.setAttribute('viewBox', '-68 -68 136 136');
  svg.appendChild(noteShape(flag));
  return svg;
}

// Show in the name cell of a row, and its tooltip, what is noted on it and its parts.
function showRowNotes(tr, row) {
  const notes = rowNotes(row), cell = tr.children[4];
  cell.querySelectorAll('.note-icon').forEach(el => el.remove());
  if (notes.length) {
    const rank = flag => { const i = Object.keys(state.noteStyles).indexOf(flag); return i < 0 ? 1 : i; };
    cell.prepend(noteIcon(notes.map(([, note]) => note.flag)
      .reduce((worst, flag) => (rank(flag) > rank(worst) ? flag : worst))));
  }
  cell.title = tr.children[5].title =
    [row.description, row.variant_note, rowNotesText(notes)].filter(Boolean).join('\n');
}

// Open the editor. Queued with the placement changes: a switch of the unit still under way
// would have it show, and save, the note of the wrong one. makeTarget returns null if what
// it was for is gone by then.
function editNote(makeTarget) {
  return inOrder(() => {
    const target = makeTarget();
    if (!target || noteDialog.open) return;
    const { title, subject, note } = target;
    noteTarget = target;
    document.getElementById('note-title').textContent = title;
    document.getElementById('note-subject').textContent = subject;
    const box = document.getElementById('note-flags');
    box.innerHTML = '';
    const flags = Object.keys(state.noteStyles);
    if (!flags.includes(note.flag)) flags.push(note.flag);  // of a newer version
    flags.forEach(flag => {
      const label = document.createElement('label'), radio = document.createElement('input');
      radio.type = 'radio';
      radio.name = 'flag';
      radio.value = flag;
      radio.checked = flag === note.flag;
      label.append(radio, ...(flag ? [noteIcon(flag)] : []), flag ? noteStyle(flag).label : 'No flag');
      box.appendChild(label);
    });
    noteText.value = note.text;
    noteError.textContent = '';
    noteDialog.showModal();
    noteText.focus();
    noteText.setSelectionRange(note.text.length, note.text.length);
    checkNote();
  });
}

function editPartNote(desig) {
  return editNote(() => {
    const row = state.bom.find(r => r.designators.includes(desig));
    return {
      title: `Note on ${desig}, ${unitLabel()}`,
      subject: row ? `${desig} — ${row.comment}` : desig,
      note: state.partNotes[desig] || { flag: '', text: '' },
      current: () => state.partNotes[desig],
      url: '/api/note/part', body: { designator: desig, unit: state.unit },
      what: desig,
    };
  });
}

function editLineNote(key) {
  return editNote(() => {
    const idx = state.bom.findIndex(r => r.key === key), row = state.bom[idx];
    return row && {
      title: 'Note on BOM Line, All Units',
      subject: partsText(row.designators, row.comment),
      note: state.lineNotes[key] || { flag: '', text: '' },
      current: () => state.lineNotes[key],
      url: '/api/note/line', body: { key },
      what: `BOM line ${idx + 1}`,
    };
  });
}

function checkNote() {
  const size = noteText.value.length, fits = size <= state.maxNote;
  const hint = document.getElementById('note-hint');
  hint.textContent = `${size}/${state.maxNote}`
    + (fits ? '   Enter saves, Shift+Enter starts a new line' : ' — too long to save');
  hint.classList.toggle('too-long', !fits);
  noteSave.disabled = !fits;
}

// The note in the editor was changed by another page since it was opened. refused: it kept
// this one from being saved; the next save is meant to replace it.
function showNoteConflict(now, refused) {
  const there = now.flag || now.text ? `it now says “${noteSummary(now)}”` : 'it was removed';
  noteError.textContent = refused
    ? `Not saved: someone else changed this note, ${there}. Save again to replace it, or cancel to keep it.`
    : `Someone else changed this note: ${there}.`;
  if (refused) noteTarget.note = now;
}

// Save the note in the editor, which stays open with its text if that fails.
function saveNote() {
  if (noteSave.disabled) return;
  noteSave.disabled = true;  // until this one is done
  const { url, body, what, note } = noteTarget;
  const flag = document.querySelector('#note-flags input:checked').value, text = noteText.value;
  return inOrder(async () => {
    try {
      const resp = await post(url, { ...body, flag, text, was: { flag: note.flag, text: note.text } });
      if (resp.conflict) { showNoteConflict(resp.conflict, true); return; }
      if (!resp.ok) { noteError.textContent = `Not saved: ${await refusal(resp)}`; return; }
      noteDialog.close();
      await follow(resp, applyNotes);
      setStatus((flag || text.trim() ? 'Noted on ' : 'No note on ') + what + warningSuffix(resp));
    } catch (e) {
      noteError.textContent = `Not saved: ${e.message}`;
    } finally {
      checkNote();
    }
  });
}

document.getElementById('btn-note').addEventListener('click', () => editPartNote(detailsRef));
document.getElementById('btn-note-cancel').addEventListener('click', () => noteDialog.close());
document.getElementById('btn-note-clear').addEventListener('click', () => {
  document.querySelector('#note-flags input').checked = true;
  noteText.value = '';
  noteText.focus();
  checkNote();
});
document.getElementById('note-form').addEventListener('submit', e => {
  e.preventDefault();
  saveNote();
});
noteText.addEventListener('input', checkNote);
noteText.addEventListener('keydown', e => {
  if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return;
  e.preventDefault();
  if (!e.repeat) saveNote();
});

// Placement changes run one at a time, so that each one (and its undo step) starts from
// the result of the one before, however fast the keys are pressed.
let placementQueue = Promise.resolve();
function inOrder(change) {
  const result = placementQueue.then(change);
  placementQueue = result.catch(() => {});
  return result;
}

function recordStep(change) {
  undoStack.push(change);
  if (undoStack.length > 200) undoStack.shift();
  redoStack.length = 0;
}

// Parts that someone else has changed are not this page's to undo any more.
function forgetSteps(designators) {
  const gone = new Set(designators);
  [undoStack, redoStack].forEach(stack => {
    const kept = stack.map(step => ({ ...step, designators: step.designators.filter(d => !gone.has(d)) }))
      .filter(step => step.designators.length);
    stack.splice(0, stack.length, ...kept);
  });
}

// ── Double-click / tap toggle ─────────────────────────────────────────────────
function onSvgDblClick(e) {
  const desig = componentFromElement(e.target) || componentFromPoint(e.clientX, e.clientY);
  if (!desig) return;
  if (!rowOf(desig) && !state.placed.has(desig)) {
    setStatus(`${desig} is not in the BOM, so it cannot be placed`);
    return;
  }
  const { step, side, bom } = state;
  return inOrder(async () => {
    // The step is that of the click, unless the variant was changing: its rows are gone
    const placed = !state.placed.has(desig);
    const resp = await postToggle(desig, bom === state.bom ? step : state.step, side, placed);
    if (resp && resp.designators.length) recordStep({ designators: [desig], placed, wholeRow: false });
  });
}

// On the container, not the SVG: it captures the pointer, so it is the event's target.
// onPointerEnd handles double-taps, which some browsers report as a dblclick as well.
boardContainer.addEventListener('dblclick', e => {
  if (lastPointerType !== 'touch') onSvgDblClick(e);
});

// The server's index for the row at a place in the table (-1: none).
const rowIndex = step => (step < 0 ? -1 : state.bom[step].index);

// Parts of a unit were placed or unplaced, by this page or another one.
function applyPlacement(change) {
  if (change.unit === state.unit) {
    change.designators.forEach(d => {
      if (change.now_placed) state.placed.add(d);
      else state.placed.delete(d);
    });
    change.bom_rows.forEach(updateBomRow);
    updateMarkers();
    updateDetails();
  }
  updateUnits(change);
  if (state.hideFitted || searchInput.value.trim()) applyRowFilters();
}

// Set one part placed/unplaced. Says which, rather than to change it: someone else may have.
// The reply lists the parts that this changed. Returns it, or null.
async function postToggle(desig, step, side, placed) {
  try {
    const resp = await post('/api/toggle', { designator: desig, step: rowIndex(step), side, placed });
    if (!resp.ok) {
      setStatus(`Cannot toggle ${desig}: ${await refusal(resp)}`);
      return null;
    }
    await follow(resp, applyPlacement);
    setStatus((resp.designators.length ? (placed ? 'Placed: ' : 'Unplaced: ') + desig
      : `${desig} was ${placed ? 'placed' : 'unplaced'} already, by another window or device`)
      + warningSuffix(resp));
    return resp;
  } catch (e) {
    setStatus('Toggle error: ' + e.message);
    return null;
  }
}

// ── Place row ─────────────────────────────────────────────────────────────────
// Short description of parts of one BOM row, e.g. "6 × 10k (R1…R6)".
function partsText(refs, comment) {
  const shown = refs.length <= 2 ? refs.join(', ') : `${refs[0]}…${refs[refs.length - 1]}`;
  return `${refs.length} × ${comment} (${shown})`;
}

// Set several parts placed/unplaced in one request. Returns the reply as postToggle does.
async function postSetPlaced(designators, placed, step, side) {
  try {
    const resp = await post('/api/set_placed', { designators, placed, step: rowIndex(step), side });
    if (!resp.ok) {
      setStatus(`Cannot update ${designators.join(', ')}: ${await refusal(resp)}`);
      return null;
    }
    await follow(resp, applyPlacement);
    return resp;
  } catch (e) {
    setStatus('Placement error: ' + e.message);
    return null;
  }
}

// Select the next unplaced row after `row`, or `row` itself if there is none.
// Returns the "next" part of the status message.
function advanceFrom(row) {
  const next = unplacedRowFrom(1, row);
  selectStep(next >= 0 ? next : row);
  return next >= 0 ? ` — next: ${state.bom[next].comment}`
                   : ' — no more unplaced rows below on this side';
}

// Mark the current row's parts on the viewed side placed, then advance.
function placeRow() {
  return inOrder(async () => {
    leaveFound();
    const { step, side } = state;
    if (!state.loaded || state.dnpView || step < 0) return;
    const comment = state.bom[step].comment;
    const parts = unplacedOnSide(state.bom[step]);
    let msg = `Nothing left to place in ${comment} on this side`, warning = '';
    if (parts.length) {
      const resp = await postSetPlaced(parts, true, step, side);
      if (!resp) return;
      if (resp.designators.length) {
        recordStep({ designators: resp.designators, placed: true, wholeRow: true });
      }
      msg = 'Placed ' + partsText(parts, comment);
      warning = warningSuffix(resp);
    }
    // Don't pull the user back if they picked another row in the meantime
    setStatus(msg + (state.step === step ? advanceFrom(step) : '') + warning);
  });
}

// ── Undo / redo ───────────────────────────────────────────────────────────────
// The side a part is on, null if that is not known.
function sideOf(desig) {
  if (state.otherSides.has(desig)) return state.otherSides.get(desig);
  // hidden.TOP = hidden when viewing TOP = bottom-side parts
  return state.hidden.TOP.has(desig) ? 'BOTTOM' : 'TOP';
}

function undoToggle() {
  return inOrder(() => popStep(undoStack, redoStack, 'Undo'));
}

function redoToggle() {
  return inOrder(() => popStep(redoStack, undoStack, 'Redo'));
}

async function popStep(source, dest, verb) {
  if (!source.length) return;
  const change = source.pop();
  const { designators, wholeRow } = change;
  const placed = source === undoStack ? !change.placed : change.placed;
  const side = sideOf(designators[0]);
  // step -1 skips the current-step restriction server-side. Parts placed as one row can
  // be in several by now, if the variant has changed.
  const resp = wholeRow
    ? await postSetPlaced(designators, placed, -1, side)
    : await postToggle(designators[0], -1, side, placed);
  if (!resp) { source.push(change); return; }  // nothing changed
  dest.push(change);
  const now = resp.now_placed ? 'placed' : 'unplaced';
  if (!wholeRow) {
    setStatus(`${verb}: ${designators[0]} is now ${now}` + warningSuffix(resp));
    return;
  }
  const row = state.bom.findIndex(r => r.designators.includes(designators[0]));
  let note = '';
  if (resp.now_placed) note = advanceFrom(row);
  else selectStep(row);
  setStatus(`${verb}: ${partsText(designators, state.bom[row].comment)} now ${now}`
    + note + warningSuffix(resp));
}

// ── Pan / zoom ────────────────────────────────────────────────────────────────
function applyTransform() {
  boardTransform.style.transform =
    `translate(${view.tx}px, ${view.ty}px) scale(${view.scale})`;
}

function fitView() {
  const cW = boardContainer.clientWidth;
  const cH = boardContainer.clientHeight;
  const svg = boardTransform.querySelector('svg');
  if (!svg) return;
  let svgW, svgH;
  const vbAttr = svg.getAttribute('viewBox');
  if (vbAttr) {
    const parts = vbAttr.trim().split(/[\s,]+/).map(Number);
    svgW = parts[2]; svgH = parts[3];
  } else {
    svgW = parseFloat(svg.getAttribute('width')  || '200');
    svgH = parseFloat(svg.getAttribute('height') || '200');
  }
  if (!svgW || !svgH) return;
  view.scale = Math.min(cW / svgW, cH / svgH) * 0.95;
  view.tx    = (cW - svgW * view.scale) / 2;
  view.ty    = (cH - svgH * view.scale) / 2;
  applyTransform();
}

function fitSelection() {
  const active = activeDesignators();
  if (!active || !state.viewbox) return;
  const [vbx, vby, vbw] = state.viewbox;
  const hidden = state.hidden[state.side] || new Set();
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  active.forEach(d => {
    if (hidden.has(d)) return;
    const b = state.bounds[d];
    if (!b || b.length < 4) return;
    x0 = Math.min(x0, b[0]); y0 = Math.min(y0, b[1]);
    x1 = Math.max(x1, b[2]); y1 = Math.max(y1, b[3]);
  });
  if (x0 === Infinity) return;
  // SVG user units → element-local CSS px (the element box equals the viewBox size)
  let ex0 = x0 - vbx, ex1 = x1 - vbx;
  if (state.side === 'BOTTOM') {  // the svg element is mirrored via CSS
    [ex0, ex1] = [vbw - ex1, vbw - ex0];
  }
  const ey0 = y0 - vby, ey1 = y1 - vby;
  const size = Math.max(ex1 - ex0, ey1 - ey0);
  const pad = state.found === null ? size * 0.15 + 1
    : Math.min(size / 2 + 5, Math.max(...state.viewbox.slice(2)) / 4);  // with its neighbours
  const rx0 = ex0 - pad, ry0 = ey0 - pad;
  const rw = (ex1 - ex0) + 2 * pad, rh = (ey1 - ey0) + 2 * pad;
  const cW = boardContainer.clientWidth, cH = boardContainer.clientHeight;
  const scale = Math.min(cW / rw, cH / rh);
  view.scale = Math.min(Math.max(scale, 0.02), 200);
  view.tx = (cW - rw * view.scale) / 2 - rx0 * view.scale;
  view.ty = (cH - rh * view.scale) / 2 - ry0 * view.scale;
  applyTransform();
}

boardContainer.addEventListener('wheel', e => {
  e.preventDefault();
  const rect  = boardContainer.getBoundingClientRect();
  const mx    = e.clientX - rect.left;
  const my    = e.clientY - rect.top;
  const zoom  = e.deltaY < 0 ? 1.15 : 1 / 1.15;
  const newSc = view.scale * zoom;
  if (newSc < 0.02 || newSc > 200) return;
  view.tx    = mx - zoom * (mx - view.tx);
  view.ty    = my - zoom * (my - view.ty);
  view.scale = newSc;
  applyTransform();
}, { passive: false });

// ── Pointer-based pan / pinch / tap (mouse + touch) ───────────────────────────
const activePointers = new Map();  // pointerId → {x, y}
let pressInfo = null;              // primary pointer for click/tap detection
let lastTap = { time: 0, x: 0, y: 0 };
let lastPointerType = '';

boardContainer.addEventListener('pointerdown', e => {
  lastPointerType = e.pointerType;
  if (e.pointerType === 'mouse' && e.button !== 0) return;
  try { boardContainer.setPointerCapture(e.pointerId); } catch {}
  activePointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
  if (activePointers.size === 1) {
    pressInfo = { id: e.pointerId, x: e.clientX, y: e.clientY,
                  moved: false, type: e.pointerType };
  } else {
    pressInfo = null;  // second finger down → pinch, not a tap
  }
});

boardContainer.addEventListener('pointermove', e => {
  const p = activePointers.get(e.pointerId);
  if (!p) return;
  if (pressInfo && e.pointerId === pressInfo.id
      && Math.abs(e.clientX - pressInfo.x) + Math.abs(e.clientY - pressInfo.y) > 4) {
    pressInfo.moved = true;
  }
  if (activePointers.size === 1) {
    view.tx += e.clientX - p.x;
    view.ty += e.clientY - p.y;
    p.x = e.clientX; p.y = e.clientY;
    applyTransform();
  } else if (activePointers.size === 2) {
    const [a, b] = [...activePointers.values()];
    const before = Math.hypot(a.x - b.x, a.y - b.y);
    p.x = e.clientX; p.y = e.clientY;
    const [a2, b2] = [...activePointers.values()];
    const after = Math.hypot(a2.x - b2.x, a2.y - b2.y);
    if (before > 1 && after > 1) {
      const rect = boardContainer.getBoundingClientRect();
      const mx = (a2.x + b2.x) / 2 - rect.left;
      const my = (a2.y + b2.y) / 2 - rect.top;
      const zoom = after / before;
      const newSc = view.scale * zoom;
      if (newSc >= 0.02 && newSc <= 200) {
        view.tx = mx - zoom * (mx - view.tx);
        view.ty = my - zoom * (my - view.ty);
        view.scale = newSc;
        applyTransform();
      }
    }
  }
});

function onPointerEnd(e) {
  if (!activePointers.has(e.pointerId)) return;
  activePointers.delete(e.pointerId);
  if (!pressInfo || e.pointerId !== pressInfo.id) return;
  const info = pressInfo;
  pressInfo = null;
  if (info.moved || e.type === 'pointercancel') return;

  if (info.type === 'touch') {
    // Manual double-tap detection: not every browser synthesizes dblclick with
    // touch-action:none
    const now = Date.now();
    const isDouble = now - lastTap.time < 350
      && Math.abs(e.clientX - lastTap.x) < 20
      && Math.abs(e.clientY - lastTap.y) < 20;
    lastTap = { time: now, x: e.clientX, y: e.clientY };
    const desig = componentFromPoint(e.clientX, e.clientY);
    if (isDouble) {
      lastTap.time = 0;
      if (desig) onSvgDblClick({ target: null, clientX: e.clientX, clientY: e.clientY });
    } else if (desig) {
      identify(desig, e.clientX, e.clientY);
    }
  } else {
    // Mouse click (no drag): identify. Double-click toggling stays on dblclick.
    const desig = componentFromPoint(e.clientX, e.clientY);
    if (desig) identify(desig, e.clientX, e.clientY);
  }
}
boardContainer.addEventListener('pointerup', onPointerEnd);
boardContainer.addEventListener('pointercancel', onPointerEnd);

// ── Keyboard navigation ───────────────────────────────────────────────────────
// Space (Place Row) and N / Shift+N (next / previous unplaced) work wherever the focus is,
// except in text fields and while the load dialog or the note editor is open.
function isShortcut(e, key) {
  return e.key.toLowerCase() === key && !e.ctrlKey && !e.metaKey && !e.altKey
    && !(key === ' ' && e.shiftKey)
    && e.target.tagName !== 'INPUT' && loadOverlay.classList.contains('hidden')
    && !noteDialog.open;
}

document.addEventListener('keydown', e => {
  if (noteDialog.open) return;  // the keys are for the editor; Escape closes it by itself
  if (e.key === 'Escape' && !exportMenu.classList.contains('hidden')) showExportMenu(false);
  else if (e.key === 'Escape' && loadOverlay.classList.contains('hidden')) {
    if (detailsRef !== null) closeDetails();
    else leaveFound();
  }
  if (e.target.tagName === 'INPUT') return;
  const key = e.key.toLowerCase();
  if ((e.ctrlKey || e.metaKey) && key === 'z' && !e.shiftKey) {
    e.preventDefault();
    undoToggle();
  } else if ((e.ctrlKey || e.metaKey) && (key === 'y' || (key === 'z' && e.shiftKey))) {
    e.preventDefault();
    redoToggle();
  } else if ((e.key === 'ArrowDown' || e.key === 'ArrowRight') && !e.ctrlKey) {
    e.preventDefault();
    if (state.loaded) stepBy(1);
  } else if ((e.key === 'ArrowUp' || e.key === 'ArrowLeft') && !e.ctrlKey) {
    e.preventDefault();
    if (state.loaded) stepBy(-1);
  } else if (e.key === '0') {
    fitView();
  } else if (isShortcut(e, ' ')) {
    e.preventDefault();  // no scrolling, and no press of a focused button
    if (!e.repeat) placeRow();  // holding the key must not run through the BOM
  } else if (isShortcut(e, 'n')) {
    e.preventDefault();
    stepUnplaced(e.shiftKey ? -1 : 1);
  }
});

// Some browsers press a focused button when Space is released, whatever keydown did
document.addEventListener('keyup', e => {
  if (isShortcut(e, ' ')) e.preventDefault();
});

// ── Resizable split ───────────────────────────────────────────────────────────
const resizer    = document.getElementById('resizer');
const boardPanel = document.getElementById('board-panel');
let resizing = false, resizeStartY = 0, resizeStartH = 0;

resizer.addEventListener('pointerdown', e => {
  resizing     = true;
  resizeStartY = e.clientY;
  resizeStartH = boardPanel.offsetHeight;
  try { resizer.setPointerCapture(e.pointerId); } catch {}
  document.body.style.cursor = 'row-resize';
  e.preventDefault();
});
resizer.addEventListener('pointermove', e => {
  if (!resizing) return;
  const newH = Math.max(80, resizeStartH + (e.clientY - resizeStartY));
  boardPanel.style.height = newH + 'px';
});
resizer.addEventListener('pointerup', () => {
  if (resizing) { resizing = false; document.body.style.cursor = ''; }
});

// ── Utility ───────────────────────────────────────────────────────────────────
async function fetchJson(url, options) {
  const resp = await fetch(url, options);
  if (!resp.ok) throw new Error(`HTTP ${resp.status} for ${url}`);
  return resp.json();
}

function warningSuffix(resp) {
  return resp.warning ? '  |  WARNING: ' + resp.warning : '';
}

function variantSuffix(resp) {
  return resp.variant_note ? '  |  ' + resp.variant_note : '';
}

function setStatus(msg) {
  statusbar.textContent = msg;
}

// ── Bootstrap ─────────────────────────────────────────────────────────────────
init();

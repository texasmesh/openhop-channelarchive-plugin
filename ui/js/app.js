'use strict';
/* Channel Archive page, part 3: state, tabs, banners, polling, the Channels tab with its opt-in
 * dialog, and the Connection tab (the openHop token lifecycle, as Mesh Lens). archive.js draws
 * Search, Removal requests and Audit log. Uses the helpers in api.js.
 * Everything from runtime.json, a _cmd result or openHop is untrusted: it is checked here and
 * reaches the DOM only as text (h()). */

const POLL_MS = 2000, FAST_MS = 500, STALE_S = 20, CMD_WAIT_MS = 20000, CONNECT_WAIT_MS = 30000;
const CH_RE = /^#[A-Za-z0-9_-]{1,31}$/;          // meshkit's HASHTAG_RE: names are case-sensitive
const RET_MIN = 1, RET_MAX = 31, RET_DEFAULT = 7; // A5
const CONTACT_MAX = 120;
const NEVER_TRANSMITS = 'Channel Archive never transmits.';

let rt = null, rtState = 'loading', rtError = '';   // runtime.json; state: loading | ok | empty | error
// Is the service alive? Judge by the BROWSER's clock: when did updated_at last change? Comparing
// updated_at with Date.now() would misfire whenever the repeater's clock is off.
let beatValue = null, beatSeenAt = 0, beatChanged = false;
const els = {};

const repeaterNow = () => (rt && typeof rt.updated_at === 'number' && beatSeenAt ? Math.round(rt.updated_at * 1000 + (Date.now() - beatSeenAt)) : Date.now());
const nowSec = () => Math.floor(repeaterNow() / 1000);

/* One answer to "is the service up?": checking until the heartbeat has changed at least once
 * since this page opened (a stale file from a dead service never changes), then running. */
function serviceStatus() {
  if (rtState === 'loading') return { level: 'load', pill: 'Loading' };
  if (rtState === 'error') return { level: 'bad', pill: 'Offline', title: "Can't reach the repeater", msg: 'Check your connection and that you are signed in to openHop.', detail: rtError };
  if (rtState === 'empty') return { level: 'bad', pill: 'Offline', title: "The Channel Archive service isn't running", msg: "It hasn't reported anything yet. Enable Channel Archive on openHop's Plugins page, or restart it." };
  if (Date.now() - beatSeenAt > STALE_S * 1000) return { level: 'bad', pill: 'Offline', title: "The Channel Archive service isn't running", msg: "It hasn't reported in over " + STALE_S + ' seconds. Restart it on openHop’s Plugins page.' };
  if (!beatChanged) return { level: 'load', pill: 'Checking', title: 'Checking the Channel Archive service…', msg: 'This takes a few seconds.' };
  return { level: 'ok', pill: 'Running' };
}
const running = () => serviceStatus().level === 'ok';

// ---------------------------------------------------------------- data from runtime.json, checked
const int0 = (v) => (Number.isInteger(v) && v >= 0 ? v : 0);
const numOr = (v, d = null) => (typeof v === 'number' && isFinite(v) ? v : d);
const sub = (k) => (rt && isObj(rt[k]) ? rt[k] : {});
const retOk = (n) => Number.isInteger(n) && n >= RET_MIN && n <= RET_MAX;

const CONN_STATES = ['disconnected', 'connected', 'rejected', 'unreachable'];
function conn() {
  const c = sub('connection');
  return { state: CONN_STATES.includes(c.state) ? c.state : 'disconnected', token_id: isId(c.token_id) ? c.token_id : null,
    error: str(c.error, 200), last_poll: numOr(c.last_poll), next_poll: numOr(c.next_poll), token_in_config: c.token_in_config === true };
}
const BACKFILL_STATES = ['off', 'running', 'done', 'failed'];
/* The opted-in channels. A row whose name isn't a valid hashtag name is dropped: names reach
 * ids, file names and command args, so only names we can validate are used at all. */
function channels() {
  const a = rt && Array.isArray(rt.channels) ? rt.channels : [];
  return a.filter((c) => isObj(c) && typeof c.channel === 'string' && CH_RE.test(c.channel)).map((c) => {
    const b = isObj(c.backfill) ? c.backfill : {};
    return { channel: c.channel, state: c.state === 'paused' ? 'paused' : 'active', retention_days: retOk(c.retention_days) ? c.retention_days : null,
      contact: str(c.contact, CONTACT_MAX), notice_posted_at: numOr(c.notice_posted_at), messages: int0(c.messages),
      oldest: numOr(c.oldest), newest: numOr(c.newest), evicting: c.evicting === true,
      backfill: { state: BACKFILL_STATES.includes(b.state) ? b.state : 'off', done: int0(b.done), total: int0(b.total) } };
  });
}
const findChannel = (name) => channels().find((c) => c.channel === name) || null;
function totals() { const t = sub('totals'); return { messages: int0(t.messages), db_bytes: int0(t.db_bytes) }; }
const suppressed = () => (rt && Array.isArray(rt.suppressed) ? rt.suppressed : []).filter((s) => typeof s === 'string' && s).map((s) => str(s, 32)).slice(0, 1000);

// ---------------------------------------------------------------- formatting
const fmtN = (n) => (typeof n === 'number' && isFinite(n) ? n.toLocaleString() : '—');
const tsMs = (v) => (typeof v === 'number' && isFinite(v) && v > 0 ? (v > 1e12 ? v : v * 1000) : null);
const DT = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
const DTY = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
const DAY = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
function when(v) {
  const t = tsMs(v);
  if (t === null) return '';
  return new Date(t).getFullYear() === new Date(repeaterNow()).getFullYear() ? DT.format(t) : DTY.format(t);
}
const dayOf = (v) => { const t = tsMs(v); return t === null ? '' : DAY.format(t); };
function span(s) {
  if (s < 3600) return Math.max(1, Math.floor(s / 60)) + ' min';
  if (s < 86400) return Math.floor(s / 3600) + ' h';
  return Math.floor(s / 86400) + ' d';
}
function ago(v) {
  const t = tsMs(v);
  if (t === null) return '';
  const s = (repeaterNow() - t) / 1000;
  if (s < -60) return 'in ' + span(-s);
  if (s < 60) return 'just now';
  return span(s) + ' ago';
}
const plural = (n, one, many) => fmtN(n) + ' ' + (n === 1 ? one : many);
const days = (n) => plural(n, 'day', 'days');
function bytes(n) {
  if (n < 1024) return plural(n, 'byte', 'bytes');
  const u = ['KB', 'MB', 'GB'];
  let v = n / 1024, i = 0;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return (v < 10 ? v.toFixed(1) : Math.round(v)) + ' ' + u[i];
}

// ---------------------------------------------------------------- small view helpers
const panel = (id, title, lead, ...kids) => h('section', { class: 'panel', 'aria-labelledby': 'h-' + id },
  h('h2', { class: 'display panel-title', id: 'h-' + id, text: title }), lead && h('p', { class: 'panel-lead', text: lead }), kids);
const facts = (rows) => h('dl', { class: 'facts' }, rows.filter(Boolean).map(([k, v]) => [h('dt', { text: k }), h('dd', null, v)]));
const note = (cls, title, msg, extra) => h('div', { class: 'note ' + cls, role: cls === 'bad' ? 'alert' : null },
  title && h('strong', null, title), msg && h('p', { class: 'small', text: msg }), extra);
const sr = (text) => h('span', { class: 'sr', text });
const rebuild = (el, ...kids) => el.replaceChildren(...kids.flat(3).filter(Boolean));
function focusFk(root, fk) { const b = [...root.querySelectorAll('[data-fk]')].find((x) => x.getAttribute('data-fk') === fk); if (b) b.focus(); }
/* Rebuild a container but keep keyboard focus on "the same" control, found by data-fk. */
function rebuildKeep(el, ...kids) {
  const a = document.activeElement, fk = a && el.contains(a) && a.getAttribute('data-fk');
  const val = fk && a.tagName === 'INPUT' ? a.value : null;
  rebuild(el, ...kids);
  if (fk) {
    focusFk(el, fk);
    const n = document.activeElement;
    if (val !== null && n && n.tagName === 'INPUT' && n.getAttribute('data-fk') === fk && n.value !== val) n.value = val;
  }
}
/* Redraw only when what a section shows has changed. */
const memo = {};
function changed(key, deps) { const s = JSON.stringify(deps); if (memo[key] === s) return false; memo[key] = s; return true; }
const minute = () => Math.floor(Date.now() / 60000);
const btn = (fk, label, cls, onClick, disabled) => h('button', { type: 'button', class: cls || null, 'data-fk': fk, text: label, disabled: !!disabled, on: { click: onClick } });
/* A channel name, isolated so it can't reorder what's around it (names are ASCII, but be safe). */
const chName = (name) => h('bdi', { class: 'chn', text: name });
/* Empty states share one look: what belongs here, and what to do about it. */
const empty = (title, msg, action) => h('div', { class: 'empty' }, h('p', { class: 'empty-title', text: title }), msg && h('p', { class: 'small muted', text: msg }), action);
const stat = (value, label) => h('div', { class: 'stat' }, h('span', { class: 'stat-v', text: value }), h('span', { class: 'stat-l', text: label }));
function fieldError(input, errEl, msg) {
  errEl.textContent = msg;
  if (msg) input.setAttribute('aria-invalid', 'true'); else input.removeAttribute('aria-invalid');
  return !msg;
}
const status = (msg) => h('p', { class: 'result ' + (msg ? msg.level : ''), role: 'status', text: msg ? msg.text : '' });

// ---------------------------------------------------------------- mailbox round trips
const resultFor = (id) => (rt && isObj(rt.mailbox) && isObj(rt.mailbox.results) && isObj(rt.mailbox.results[id]) ? rt.mailbox.results[id] : null);
async function waitResult(id, ms) {
  const until = Date.now() + ms;
  for (;;) {
    const r = resultFor(id);
    if (r || Date.now() > until) return r;
    await sleep(FAST_MS);
    await refreshRuntime();
  }
}
/* Send a command and wait for its answer; resolves with the result object or throws a sentence. */
async function runCmd(action, args, ms = CMD_WAIT_MS) {
  const id = await sendCmd(action, args);
  const r = await waitResult(id, ms);
  if (!r) throw new Error("Channel Archive didn't answer within " + ms / 1000 + ' seconds. Check that the service is running, then try again.');
  if (r.ok !== true) throw new Error(str(r.error, 200) || 'The service refused the request.');
  return isObj(r.result) ? r.result : {};
}

// ---------------------------------------------------------------- tabs
const TABS = [['channels', 'Channels'], ['search', 'Search'], ['removals', 'Removal requests'], ['audit', 'Audit log'], ['connection', 'Connection'], ['about', 'About']];
let tab = 'channels';
const tabBtns = {}, tabPanels = {};
function buildTabs() {
  const list = h('div', { class: 'tabs', role: 'tablist', 'aria-label': 'Channel Archive views' });
  for (const [id, label] of TABS) {
    tabBtns[id] = h('button', { type: 'button', role: 'tab', id: 'tab-' + id, 'aria-controls': 'panel-' + id, class: 'tab', text: label,
      on: { click: () => setTab(id, false), keydown: tabKey } });
    tabPanels[id] = h('div', { role: 'tabpanel', id: 'panel-' + id, 'aria-labelledby': 'tab-' + id, class: 'tabpanel', tabindex: -1, hidden: true });
    list.append(tabBtns[id]);
  }
  return list;
}
function tabKey(e) {
  const ids = TABS.map((t) => t[0]), i = ids.indexOf(tab);
  const j = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: ids.length - 1 }[e.key];
  if (j === undefined) return;
  e.preventDefault();
  setTab(ids[(j + ids.length) % ids.length], false);
  tabBtns[tab].focus();
}
function setTab(id, focusPanel) {
  if (!tabBtns[id]) return;
  tab = id;
  for (const [t] of TABS) {
    const on = t === id;
    tabBtns[t].setAttribute('aria-selected', String(on));
    tabBtns[t].tabIndex = on ? 0 : -1;
    tabPanels[t].hidden = !on;
  }
  try { history.replaceState(null, '', '#' + id); } catch (_) { /* sandboxed */ }
  render();
  if (focusPanel) (id === 'connection' && els.connPrimary && els.connPrimary.isConnected ? els.connPrimary : tabPanels[id]).focus();
}
const goTab = (id, label, cls) => h('button', { type: 'button', class: cls === undefined ? 'primary' : cls, text: label, on: { click: () => setTab(id, true) } });

// ---------------------------------------------------------------- header pill and banners
function pillState() {
  const s = serviceStatus();
  if (s.level !== 'ok') return s;
  return { connected: { level: 'ok', pill: 'Connected' }, rejected: { level: 'bad', pill: 'Token rejected' },
    unreachable: { level: 'warn', pill: 'openHop unreachable' }, disconnected: { level: '', pill: 'Not connected' } }[conn().state];
}
/* Session-only memory of notice texts the service gave us at opt-in, so a banner can offer the
 * text again. runtime.json doesn't carry it; after a reload the banner just asks for the tick. */
const notices = new Map();
const chBusy = new Map(), chMsg = new Map();   // channel -> action label / {level, text}

function drawBanners() {
  const s = serviceStatus(), c = conn(), quiet = !!flow || Date.now() - flowEndedAt < 10000;
  const unposted = channels().filter((ch) => ch.state === 'active' && ch.notice_posted_at === null).map((ch) => ch.channel);
  const gap = rt && rt.gap === true;
  if (!changed('banners', [s, c, tab, quiet, tidying, tidyMsg, unposted, gap, [...chBusy], unposted.map((n) => notices.has(n))])) return;
  const out = [];
  if (s.level === 'bad' || s.level === 'load' && s.title) out.push(note(s.level === 'bad' ? 'bad' : '', s.title, s.msg, s.detail && h('p', { class: 'small muted', text: s.detail })));
  // While our own connect runs, the token is briefly in config.json by design (R2a).
  if (c.token_in_config && !quiet) {
    out.push(note('bad', 'An openHop API token is saved in Channel Archive’s settings',
      'Anyone who can open the plugin settings can read it, and it gives full control of openHop. Remove it from the settings, then use Reconnect on the Connection tab so the exposed token is replaced.',
      h('div', { class: 'actions' }, h('button', { type: 'button', class: 'primary', 'data-fk': 'tidy', text: tidying ? 'Removing…' : 'Remove token from settings', disabled: tidying, on: { click: tidyConfig } })),
      tidyMsg && h('p', { class: 'small', role: 'status', text: tidyMsg })));
  }
  // A3: a persistent banner per active channel whose notice isn't confirmed, on every tab.
  for (const name of unposted) {
    const busy = chBusy.get(name) === 'notice';
    out.push(note('warn notice-banner', ['Archiving ', chName(name), '. Notice posted: not confirmed'],
      'Post the notice on ' + name + ' from your own radio or app, then mark it as posted. ' + NEVER_TRANSMITS,
      h('div', { class: 'actions' },
        btn('np:' + name, busy ? 'Saving…' : 'Mark notice as posted', 'primary', () => markPosted(name), busy || !running()),
        notices.has(name) && btn('nt:' + name, 'Show notice text', null, () => showNotice(name)))));
  }
  if (gap) out.push(note('warn', 'There may be a gap in the archive', 'openHop dropped some channel packets before Channel Archive read them (for example while it was stopped or disconnected), so a few messages may be missing.'));
  if (s.level === 'ok' && tab !== 'connection') {
    if (c.state === 'disconnected') out.push(note('info', 'Channel Archive isn’t connected to openHop', 'It needs an openHop API token to read the channel messages your repeater hears. Nothing is being archived until you connect.', h('div', { class: 'actions' }, goTab('connection', 'Connect on the Connection tab'))));
    else if (c.state === 'rejected') out.push(note('bad', 'openHop rejected Channel Archive’s token', 'The token was probably revoked in openHop. Reconnect to give Channel Archive a new one. Nothing is being archived meanwhile.', h('div', { class: 'actions' }, goTab('connection', 'Reconnect on the Connection tab'))));
    else if (c.state === 'unreachable') out.push(note('warn', 'Channel Archive can’t reach openHop', (c.error ? c.error + '. ' : '') + 'It keeps trying. Messages heard meanwhile are read once it reconnects, if openHop still has them.', h('div', { class: 'actions' }, goTab('connection', 'Open the Connection tab', null))));
  }
  rebuildKeep(els.banners, out);
}
/* The banner's fix: keep only the settings Channel Archive knows, and drop any connect command. */
const CONFIG_KEYS = new Set(['schema_version', 'openhop_url', 'poll_seconds', '_cmd']);
let tidying = false, tidyMsg = '';
async function tidyConfig() {
  if (tidying) return;
  tidying = true; tidyMsg = ''; drawBanners();
  try {
    await saveConfig((c) => {
      for (const k of Object.keys(c)) if (!CONFIG_KEYS.has(k)) delete c[k];
      if (isObj(c._cmd) && c._cmd.action === 'connect') delete c._cmd;
    });
    tidyMsg = 'Removed. This warning clears once Channel Archive re-reads its settings (a few seconds).';
  } catch (e) { tidyMsg = 'Not removed: ' + e.message; }
  tidying = false; drawBanners();
}

// ---------------------------------------------------------------- per-channel actions
/* Run one action on one channel; one at a time per channel. The outcome shows on its card. */
async function chAction(name, key, action, args, okText) {
  if (chBusy.has(name)) return null;
  chBusy.set(name, key); chMsg.delete(name); render();
  let r = null;
  try { r = await runCmd(action, Object.assign({ channel: name }, args)); chMsg.set(name, { level: 'ok', text: okText(r) }); }
  catch (e) { chMsg.set(name, { level: 'bad', text: e.message }); }
  chBusy.delete(name);
  await refreshRuntime();
  render();
  return r;
}
const markPosted = (name) => chAction(name, 'notice', 'notice_posted', {}, () => 'Notice marked as posted. Thank you.').then((r) => { if (r && optin.done === name) drawOptinDone(); return r; });
const pauseResume = (ch) => (ch.state === 'paused'
  ? chAction(ch.channel, 'state', 'resume', {}, () => 'Resumed: new messages on ' + ch.channel + ' are archived again.')
  : chAction(ch.channel, 'state', 'pause', {}, () => 'Paused: nothing new is stored. What’s already stored is kept, and retention still applies.'));

// ---------------------------------------------------------------- Channels tab
/* Inline editors on a card: one open at a time per card.
 * edit = {name, kind: 'retention'|'remove', value, stage: 'edit'|'checking'|'confirm', count, err} */
let edit = null;
function openEdit(name, kind) {
  const ch = findChannel(name);
  edit = { name, kind, value: kind === 'retention' ? String(ch && ch.retention_days || RET_DEFAULT) : '', stage: 'edit', count: null, err: '' };
  chMsg.delete(name);
  drawChannels();
  focusFk(els.chBody, kind === 'retention' ? 'ret-in:' + name : 'rm-in:' + name);
}
function closeEdit(focusKey) { const n = edit && edit.name; edit = null; drawChannels(); if (n && focusKey) focusFk(els.chBody, focusKey + n); }

/* Lowering retention deletes older rows at once (A5), so first count them: a search for
 * messages heard before the new cutoff, one row, read the total. */
async function checkRetention() {
  const e = edit, ch = findChannel(e.name), d = Number(e.value);
  if (!retOk(d)) { e.err = 'Enter a whole number of days from 1 to 31.'; drawChannels(); focusFk(els.chBody, 'ret-in:' + e.name); return; }
  e.err = '';
  if (ch && ch.retention_days !== null && d >= ch.retention_days) return saveRetention(d, null);
  e.stage = 'checking'; drawChannels();
  try {
    const r = await runCmd('search', { channel: e.name, until: nowSec() - d * 86400, offset: 0, limit: 1 });
    if (edit !== e) return;
    e.count = int0(r.total); e.stage = 'confirm';
  } catch (err) { if (edit !== e) return; e.stage = 'edit'; e.err = 'Couldn’t count the messages that would be deleted: ' + err.message; }
  drawChannels();
  focusFk(els.chBody, e.stage === 'confirm' ? 'ret-no:' + e.name : 'ret-in:' + e.name);
}
async function saveRetention(d) {
  const name = edit.name;
  edit = null;
  await chAction(name, 'retention', 'set_retention', { days: d },
    (r) => 'Messages are now kept for ' + days(d) + '.' + (int0(r.deleted) ? ' ' + plural(int0(r.deleted), 'older message was', 'older messages were') + ' deleted.' : ''));
  focusFk(els.chBody, 'ret:' + name);
}
async function removeChannel() {
  const name = edit.name;
  edit = null;
  const r = await chAction(name, 'remove', 'remove', {}, () => '');
  const m = chMsg.get(name);
  chMsg.delete(name);
  removedMsg = r ? { level: 'ok', text: 'Removed ' + name + ' and deleted its stored messages. They stay tombstoned, so they won’t come back if you archive it again.' }
    : { level: 'bad', text: 'Couldn’t remove ' + name + ': ' + (m ? m.text : 'unknown error') };
  if (r) notices.delete(name);
  drawChannels();
  if (els.chResult) els.chResult.focus();
}
let removedMsg = null;

function buildChannels() {
  els.chHead = h('div');
  els.chBody = h('div', { class: 'ch-list' });
  els.chResult = h('p', { class: 'result', role: 'status', tabindex: -1 });
  els.addBtn = h('button', { type: 'button', class: 'primary', 'data-fk': 'add', text: 'Archive a channel', on: { click: openOptin } });
  tabPanels.channels.append(panel('channels', 'Archived channels',
    'Public hashtag channels this repeater stores messages from. Only admins can read them, on this page. Private channels and direct messages are never archived.',
    els.chHead, h('div', { class: 'actions' }, els.addBtn), els.chResult, els.chBody));
}
function drawChannels() {
  const chs = channels(), t = totals(), live = running();
  // The typed value isn't a dependency: redrawing on each keystroke would move the caret.
  const ed = edit && { name: edit.name, kind: edit.kind, stage: edit.stage, count: edit.count, err: edit.err };
  if (!changed('channels', [chs, t, live, rtState, ed, [...chBusy], [...chMsg], removedMsg, minute()])) return;
  els.addBtn.disabled = !live;
  rebuild(els.chHead, chs.length > 0 && h('div', { class: 'stats' }, stat(fmtN(chs.length), chs.length === 1 ? 'channel' : 'channels'),
    stat(fmtN(t.messages), 'messages stored'), stat(t.db_bytes ? bytes(t.db_bytes) : '—', 'archive size')));
  els.chResult.className = 'result ' + (removedMsg ? removedMsg.level : '');
  els.chResult.textContent = removedMsg ? removedMsg.text : '';
  if (rtState === 'loading') { rebuild(els.chBody, h('p', { class: 'muted loading-block', role: 'status', text: 'Loading channels…' })); return; }
  if (!chs.length) {
    rebuildKeep(els.chBody, empty('No channels are archived', live
      ? 'Archive a public hashtag channel to search its messages here and handle removal requests. You’ll confirm that you will tell its members, and get a notice to post on it.'
      : 'Channels can be added once the Channel Archive service is running.'));
    return;
  }
  rebuildKeep(els.chBody, chs.map(channelCard));
}
function channelCard(ch) {
  const n = ch.channel, busy = chBusy.get(n), live = running(), e = edit && edit.name === n ? edit : null, msg = chMsg.get(n);
  const posted = ch.notice_posted_at !== null;
  const range = ch.messages && ch.oldest !== null && ch.newest !== null ? when(ch.oldest) + ' – ' + when(ch.newest) : 'None yet';
  const body = [
    h('div', { class: 'ch-head' }, h('h3', { class: 'ch-title' }, chName(n)),
      h('span', { class: 'badge ' + (ch.state === 'active' ? 'ok' : '') }, ch.state === 'active' ? 'Archiving' : 'Paused'),
      posted ? h('span', { class: 'badge', text: 'Notice posted ' + dayOf(ch.notice_posted_at) })
        : h('span', { class: 'badge warn', text: 'Notice not confirmed' })),
    facts([
      ['Messages', h('span', null, h('span', { class: 'strong', text: fmtN(ch.messages) }), ch.messages ? h('span', { class: 'muted', text: '  ·  ' + range }) : null)],
      ['Kept for', ch.retention_days === null ? 'unknown' : days(ch.retention_days)],
      ['Removal contact', h('bdi', { class: 'wrap', text: ch.contact || '—' })],
    ]),
  ];
  const b = ch.backfill;
  if (b.state !== 'off') {
    const pct = b.total ? Math.min(100, Math.round(b.done / b.total * 100)) : null;
    body.push(h('div', { class: 'backfill' + (b.state === 'failed' ? ' failed' : '') },
      h('p', { class: 'small', id: 'bf-' + n.slice(1) },
        h('span', { class: 'strong', text: { running: 'Backfill running', done: 'Backfilled', failed: 'Backfill failed' }[b.state] }),
        ': ' + (b.state === 'running' ? fmtN(b.done) + (b.total ? ' of ' + fmtN(b.total) : '') + ' packets read from openHop’s retained history'
          : b.state === 'done' ? fmtN(b.done) + ' packets read from openHop’s retained history'
          : 'reading openHop’s retained history stopped after ' + fmtN(b.done) + ' packets.')),
      b.state === 'running' && h('progress', { max: b.total || 1, value: b.total ? b.done : null, 'aria-labelledby': 'bf-' + n.slice(1), 'aria-valuetext': pct === null ? 'Starting' : pct + '%' }),
      h('p', { class: 'small muted', text: 'Backfilled messages were sent before this channel’s members had any notice.' })));
  }
  if (ch.evicting) body.push(note('warn', 'The archive is full, so the oldest messages are being deleted',
    'Channel Archive keeps at most 200,000 messages per channel and 1,000,000 in total. Lower the retention of a busy channel to keep a longer history elsewhere.'));

  // Actions
  if (e && e.kind === 'retention') body.push(retentionEditor(ch, e));
  else if (e && e.kind === 'remove') body.push(removeConfirm(ch, e));
  else {
    const dis = !!busy || !live;
    body.push(h('div', { class: 'actions ch-actions' },
      !posted && ch.state === 'active' && btn('np2:' + n, busy === 'notice' ? 'Saving…' : 'Mark notice as posted', 'primary', () => markPosted(n), dis),
      btn('pr:' + n, busy === 'state' ? (ch.state === 'paused' ? 'Resuming…' : 'Pausing…') : ch.state === 'paused' ? 'Resume' : 'Pause', null, () => pauseResume(ch), dis),
      btn('ret:' + n, busy === 'retention' ? 'Saving…' : 'Change retention', null, () => openEdit(n, 'retention'), dis),
      btn('rm:' + n, busy === 'remove' ? 'Removing…' : 'Remove', 'danger-ghost push', () => openEdit(n, 'remove'), dis)));
  }
  body.push(status(msg));
  return h('article', { class: 'ch' + (ch.state === 'paused' ? ' paused' : ''), 'aria-label': n }, body);
}
function retentionEditor(ch, e) {
  const n = ch.channel, id = 'ret-' + n.slice(1), checking = e.stage === 'checking';
  if (e.stage === 'confirm') {
    const d = Number(e.value);
    return h('div', { class: 'confirm', role: 'group', 'aria-label': 'Confirm retention change' },
      h('p', { class: 'small' }, e.count
        ? ['Keeping ' + n + ' for ' + days(d) + ' deletes ', h('strong', { text: plural(e.count, 'message', 'messages') }), ' older than that right away. This can’t be undone.']
        : 'No stored messages are older than ' + days(d) + ', so nothing is deleted now. Older messages will be deleted as they pass ' + days(d) + '.'),
      h('div', { class: 'actions' },
        btn('ret-yes:' + n, e.count ? 'Delete ' + plural(e.count, 'message', 'messages') + ' and keep ' + days(d) : 'Keep ' + days(d), e.count ? 'danger' : 'primary', () => saveRetention(d)),
        btn('ret-no:' + n, 'Cancel', null, () => closeEdit('ret:'))));
  }
  const input = h('input', { type: 'number', id, 'data-fk': 'ret-in:' + n, min: RET_MIN, max: RET_MAX, step: 1, inputmode: 'numeric', value: e.value,
    'aria-describedby': id + '-hint ' + id + '-err', 'aria-invalid': e.err ? 'true' : null, disabled: checking,
    on: { input: (ev) => { e.value = ev.target.value; }, keydown: (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); checkRetention(); } else if (ev.key === 'Escape') closeEdit('ret:'); } } });
  return h('div', { class: 'editor', role: 'group', 'aria-label': 'Change retention for ' + n },
    h('div', { class: 'field' }, h('label', { for: id, text: 'Keep messages for (days)' }), input,
      h('p', { class: 'err', id: id + '-err', text: e.err }),
      h('p', { class: 'hint', id: id + '-hint', text: '1 to 31. Lowering it deletes older messages right away; you’ll see how many first.' })),
    h('div', { class: 'actions' }, btn('ret-go:' + n, checking ? 'Counting…' : 'Save retention', 'primary', checkRetention, checking),
      btn('ret-no:' + n, 'Cancel', null, () => closeEdit('ret:'), checking)));
}
function removeConfirm(ch, e) {
  const n = ch.channel, id = 'rm-' + n.slice(1), match = e.value === n;
  return h('div', { class: 'confirm', role: 'group', 'aria-label': 'Confirm removing ' + n },
    h('p', { class: 'small' }, ['Removing ', h('strong', { text: n }), ' stops archiving it and deletes all its stored messages (' + plural(ch.messages, 'message', 'messages') + '). This can’t be undone. The audit log keeps a record that it was archived.']),
    h('div', { class: 'field' }, h('label', { for: id, text: 'Type ' + n + ' to confirm' }),
      h('input', { type: 'text', id, 'data-fk': 'rm-in:' + n, autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', value: e.value, maxlength: 40,
        on: { input: (ev) => { e.value = ev.target.value; const y = els.chBody.querySelector('[data-fk="rm-yes:' + n + '"]'); if (y) y.disabled = ev.target.value !== n; },
          keydown: (ev) => { if (ev.key === 'Enter' && ev.target.value === n) { ev.preventDefault(); removeChannel(); } else if (ev.key === 'Escape') closeEdit('rm:'); } } })),
    h('div', { class: 'actions' }, btn('rm-yes:' + n, 'Remove and delete all messages', 'danger', removeChannel, !match),
      btn('rm-no:' + n, 'Cancel', null, () => closeEdit('rm:'))));
}

// ---------------------------------------------------------------- opt-in dialog (A3, A4)
/* The exact A3 / A4 acknowledgement wording. */
const ACKS = [
  ['ack_not_told', 'Members are not told by this plugin'],
  ['ack_will_post', 'I will post the notice below on the channel'],
  ['ack_will_honour', 'I will honour removal requests'],
];
const ACK_BACKFILL = 'These people had no notice';
const optin = { busy: false, done: null, obscure: false, backfill: false, err: '', copyMsg: '' };
const of = {};   // opt-in form controls

function buildOptin() {
  of.name = h('input', { type: 'text', id: 'oi-name', maxlength: 32, autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', 'aria-describedby': 'oi-name-hint oi-name-err',
    on: { blur: () => { if (of.name.value.trim() && !vName(false)) vName(true); }, input: () => { if (of.name.getAttribute('aria-invalid')) vName(true); } } });
  of.nameErr = h('p', { class: 'err', id: 'oi-name-err' });
  of.confirm = h('input', { type: 'text', id: 'oi-confirm', maxlength: 32, autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', 'aria-describedby': 'oi-confirm-err',
    on: { blur: () => { if (of.confirm.value.trim() && !vConfirm(false)) vConfirm(true); }, input: () => { if (of.confirm.getAttribute('aria-invalid')) vConfirm(true); } } });
  of.confirmErr = h('p', { class: 'err', id: 'oi-confirm-err' });
  of.ret = h('input', { type: 'number', id: 'oi-ret', min: RET_MIN, max: RET_MAX, step: 1, inputmode: 'numeric', value: RET_DEFAULT, 'aria-describedby': 'oi-ret-hint oi-ret-err',
    on: { blur: () => { if (!retOk(Number(of.ret.value)) || of.ret.value.trim() === '') vRet(true); }, input: () => { if (of.ret.getAttribute('aria-invalid')) vRet(true); } } });
  of.retErr = h('p', { class: 'err', id: 'oi-ret-err' });
  of.contact = h('input', { type: 'text', id: 'oi-contact', maxlength: CONTACT_MAX, autocomplete: 'off', 'aria-describedby': 'oi-contact-hint oi-contact-err',
    on: { input: () => { if (of.contact.getAttribute('aria-invalid')) vContact(true); } } });
  of.contactErr = h('p', { class: 'err', id: 'oi-contact-err' });
  of.acks = ACKS.map(([k, label]) => h('input', { type: 'checkbox', id: 'oi-' + k, name: k, on: { change: () => { if (of.acksErr.textContent) vAcks(true); } } }));
  of.acksErr = h('p', { class: 'err', id: 'oi-acks-err' });
  of.backfill = h('input', { type: 'checkbox', id: 'oi-backfill', 'aria-describedby': 'oi-backfill-hint', 'aria-controls': 'oi-bfack-wrap',
    on: { change: () => { of.bfWrap.hidden = !of.backfill.checked; if (!of.backfill.checked) { of.bfAck.checked = false; fieldError(of.bfAck, of.bfErr, ''); } } } });
  of.bfAck = h('input', { type: 'checkbox', id: 'oi-bfack', 'aria-describedby': 'oi-bfack-hint oi-bfack-err', on: { change: () => { if (of.bfErr.textContent) vBf(true); } } });
  of.bfErr = h('p', { class: 'err', id: 'oi-bfack-err' });
  of.bfWrap = h('div', { id: 'oi-bfack-wrap', class: 'check sub-check', hidden: true }, of.bfAck,
    h('div', null, h('label', { for: 'oi-bfack', text: ACK_BACKFILL }), of.bfErr,
      h('p', { class: 'hint', id: 'oi-bfack-hint', text: 'Their past messages were sent before anyone could see your notice. Required to backfill.' })));
  of.formErr = h('div', { role: 'alert', class: 'form-alert' });
  of.submit = h('button', { type: 'submit', class: 'primary', text: 'Start archiving' });
  of.cancel = h('button', { type: 'button', text: 'Cancel', on: { click: closeOptin } });

  of.form = h('form', { novalidate: true, on: { submit: submitOptin } },
    h('p', { class: 'measure small muted', text: 'Hashtag channels are public: anyone who knows the name can read them. Archiving makes their history searchable here, which members may not expect, so you’ll be asked to tell them.' }),
    of.formErr,
    h('div', { class: 'field' }, h('label', { for: 'oi-name', text: 'Channel name' }),
      h('div', { class: 'affix' }, h('span', { class: 'affix-pre', 'aria-hidden': 'true', text: '#' }), of.name), of.nameErr,
      h('p', { class: 'hint', id: 'oi-name-hint', text: 'Exactly as members use it: 1 to 31 letters, digits, - or _. Case matters: #Bot and #bot are different channels.' })),
    h('div', { class: 'field' }, h('label', { for: 'oi-confirm', text: 'Type the channel name again' }),
      h('div', { class: 'affix' }, h('span', { class: 'affix-pre', 'aria-hidden': 'true', text: '#' }), of.confirm), of.confirmErr),
    h('div', { class: 'field' }, h('label', { for: 'oi-ret', text: 'Keep messages for (days)' }), of.ret, of.retErr,
      h('p', { class: 'hint', id: 'oi-ret-hint', text: '1 to 31. Older messages are deleted automatically.' })),
    h('div', { class: 'field' }, h('label', { for: 'oi-contact', text: 'Removal contact' }), of.contact, of.contactErr,
      h('p', { class: 'hint', id: 'oi-contact-hint', text: 'How members can ask you to remove their messages, for example “DM KB1XYZ on the mesh”. It goes into the notice.' })),
    h('fieldset', { class: 'acks', 'aria-describedby': 'oi-acks-err' }, h('legend', { text: 'Before you start' }),
      ACKS.map(([k, label], i) => h('div', { class: 'check' }, of.acks[i], h('label', { for: 'oi-' + k, text: label }))), of.acksErr),
    h('fieldset', { class: 'acks' }, h('legend', { text: 'Earlier messages' }),
      h('div', { class: 'check' }, of.backfill, h('div', null, h('label', { for: 'oi-backfill', text: 'Also import messages openHop already has (backfill)' }),
        h('p', { class: 'hint', id: 'oi-backfill-hint', text: 'openHop keeps up to 31 days of packets. Off: only messages heard from now on are archived.' }))),
      of.bfWrap),
    h('div', { class: 'actions dialog-actions' }, of.submit, of.cancel));
  of.done = h('div', { hidden: true });
  of.title = h('h2', { class: 'display panel-title', id: 'oi-title', text: 'Archive a channel' });
  of.dialog = h('dialog', { class: 'dialog', 'aria-labelledby': 'oi-title',
    on: { cancel: (ev) => { if (optin.busy) ev.preventDefault(); }, close: onOptinClosed } },
  h('div', { class: 'dialog-body' }, of.title, of.form, of.done));
  document.body.append(of.dialog);
}
const nameVal = (input) => input.value.trim().replace(/^#/, '');
function vName(show) {
  const v = nameVal(of.name), full = '#' + v;
  const msg = !v ? 'Enter the channel name.' : !CH_RE.test(full) ? 'Use only letters, digits, - and _ (1 to 31 of them), with no spaces.'
    : findChannel(full) ? full + ' is already archived.' : '';
  return show ? fieldError(of.name, of.nameErr, msg) : !msg;
}
function vConfirm(show) {
  const a = nameVal(of.name), b = nameVal(of.confirm);
  const msg = !b ? 'Type the channel name again to confirm it.' : a !== b ? (a.toLowerCase() === b.toLowerCase() ? 'The names differ in upper and lower case. Case matters: they would be different channels.' : 'The names don’t match.') : '';
  return show ? fieldError(of.confirm, of.confirmErr, msg) : !msg;
}
function vRet() {
  const n = Number(of.ret.value);
  return fieldError(of.ret, of.retErr, of.ret.value.trim() !== '' && retOk(n) ? '' : 'Enter a whole number of days from 1 to 31.');
}
function vContact() {
  const v = of.contact.value.trim();
  return fieldError(of.contact, of.contactErr, !v ? 'Enter how members can reach you to have their messages removed.' : v.length > CONTACT_MAX ? 'Keep it to 120 characters.' : '');
}
function vAcks() {
  const missing = of.acks.filter((a) => !a.checked);
  for (const a of of.acks) if (a.checked) a.removeAttribute('aria-invalid'); else a.setAttribute('aria-invalid', 'true');
  of.acksErr.textContent = missing.length ? 'Tick all three to continue. Each is something you’re agreeing to.' : '';
  return !missing.length;
}
function vBf() { return !of.backfill.checked || fieldError(of.bfAck, of.bfErr, of.bfAck.checked ? '' : 'Tick this to backfill, or turn backfill off.'); }

function openOptin() {
  if (!running()) return;
  optin.done = null; optin.err = ''; optin.copyMsg = '';
  of.form.reset();
  of.ret.value = String(RET_DEFAULT);
  of.bfWrap.hidden = true;
  for (const el of [of.name, of.confirm, of.ret, of.contact, of.bfAck, ...of.acks]) el.removeAttribute('aria-invalid');
  for (const el of [of.nameErr, of.confirmErr, of.retErr, of.contactErr, of.acksErr, of.bfErr]) el.textContent = '';
  of.formErr.replaceChildren();
  of.form.hidden = false; of.done.hidden = true; of.title.textContent = 'Archive a channel';
  of.dialog.showModal();
  of.name.focus();
}
function closeOptin() { if (!optin.busy) of.dialog.close(); }
function onOptinClosed() { optin.done = null; focusFk(document, 'add'); }

async function submitOptin(ev) {
  ev.preventDefault();
  if (optin.busy) return;
  // Validate everything, then focus the first problem.
  const checks = [[vName(true), of.name], [vConfirm(true), of.confirm], [vRet(true), of.ret], [vContact(true), of.contact], [vAcks(true), of.acks.find((a) => !a.checked)], [vBf(true), of.bfAck]];
  const bad = checks.find(([ok]) => !ok);
  if (bad) {
    of.formErr.replaceChildren(note('bad', 'Check the highlighted fields', checks.filter(([ok]) => !ok).length === 1 ? null : 'Several fields need attention.'));
    (bad[1] || of.name).focus();
    return;
  }
  of.formErr.replaceChildren();
  const name = '#' + nameVal(of.name), backfill = of.backfill.checked;
  const args = { channel: name, retention_days: Number(of.ret.value), contact: of.contact.value.trim(),
    ack_not_told: of.acks[0].checked, ack_will_post: of.acks[1].checked, ack_will_honour: of.acks[2].checked, backfill, ack_backfill: backfill ? of.bfAck.checked : false };
  optin.busy = true; of.submit.disabled = true; of.cancel.disabled = true; of.submit.textContent = 'Starting…';
  try {
    const r = await runCmd('optin', args);
    const notice = str(r.notice, 400);
    if (notice) notices.set(name, notice);
    optin.done = name; optin.obscure = r.obscure_warning === true; optin.backfill = backfill; optin.copyMsg = '';
    await refreshRuntime(); render();
    drawOptinDone();
    of.title.textContent = 'Archiving ' + name;
    of.form.hidden = true; of.done.hidden = false;
    of.title.setAttribute('tabindex', '-1'); of.title.focus();
  } catch (e) {
    of.formErr.replaceChildren(note('bad', 'Not archived', e.message));
    of.formErr.focus();
  }
  optin.busy = false; of.submit.disabled = false; of.cancel.disabled = false; of.submit.textContent = 'Start archiving';
}
/* After opt-in, and from a banner's "Show notice text": the notice to copy and post. */
function showNotice(name) {
  if (!notices.has(name) || of.dialog.open) return;
  optin.done = name; optin.obscure = false; optin.backfill = false; optin.copyMsg = '';
  of.title.textContent = 'Notice for ' + name;
  of.form.hidden = true; of.done.hidden = false;
  drawOptinDone();
  of.dialog.showModal();
  focusFk(of.done, 'copy');
}
function drawOptinDone() {
  const name = optin.done, text = notices.get(name) || '', ch = findChannel(name), posted = ch && ch.notice_posted_at !== null, busy = chBusy.get(name) === 'notice';
  const ta = h('textarea', { class: 'notice-text', id: 'oi-notice', readonly: true, rows: 3, 'aria-label': 'Notice text', text });
  const out = [];
  if (optin.obscure) out.push(note('warn', name + ' looks like a private channel',
    'Long or random-looking names are usually picked so that only people who are told the name find the channel. Its members likely think it is private and not recorded. If so, remove it from the Channels tab.'));
  out.push(h('p', { class: 'measure' }, h('strong', { text: 'Post this notice on ' + name + ' yourself, ' }), 'from your own radio or companion app. ' + NEVER_TRANSMITS + ' Until you mark it as posted, a reminder stays at the top of this page.'));
  out.push(text ? [ta, h('div', { class: 'actions' }, btn('copy', 'Copy notice', null, () => copyNotice(ta)), h('p', { class: 'small', role: 'status', text: optin.copyMsg }))]
    : note('warn', 'The service didn’t return the notice text', 'Write your own: say the channel is archived, for how long, and who to ask for removal.'));
  if (optin.backfill) out.push(note('info', 'Backfill is running', 'Messages openHop already had are being imported. Progress shows on this channel’s card. Their senders had no notice.'));
  out.push(h('div', { class: 'actions dialog-actions' },
    posted ? h('p', { class: 'result ok', text: 'Notice marked as posted.' })
      : btn('posted', busy ? 'Saving…' : 'I’ve posted it', 'primary', () => markPosted(name), busy || !running()),
    btn('close', posted ? 'Done' : 'Close, I’ll post it later', null, closeOptin)));
  const m = chMsg.get(name);
  if (m && m.level === 'bad') out.push(status(m));
  rebuildKeep(of.done, out);
}
async function copyNotice(ta) {
  let ok = false;
  try { await navigator.clipboard.writeText(ta.value); ok = true; } catch (_) { /* not a secure context, or denied */ }
  if (!ok) { ta.focus(); ta.select(); try { ok = document.execCommand('copy'); } catch (_) { ok = false; } }
  optin.copyMsg = ok ? 'Copied.' : 'Couldn’t copy automatically. The text is selected: press Ctrl+C (or ⌘C) to copy it.';
  const s = of.done.querySelector('[role="status"]');
  if (s) s.textContent = optin.copyMsg;
  if (!ok) { ta.focus(); ta.select(); }
}

// ---------------------------------------------------------------- Connection tab (R2a, R11, A17)
let flow = null, flowMsg = null, flowEndedAt = 0, confirming = null;
const ownIds = new Map();               // token id -> ms: tokens this page just created; not offered as leftovers yet
let tokens = null, tokensState = 'idle', tokensErr = '', tokensAt = 0;
const revoking = new Set();

function setFlow(level, text) { flowMsg = text ? { level, text } : null; drawConnection(); drawBanners(); }
async function loadTokens() {
  tokensState = 'loading'; tokensAt = Date.now();
  try { tokens = await listTokens(); tokensState = 'ok'; tokensErr = ''; }
  catch (e) { tokensState = 'error'; tokensErr = e.message; }
  tokensAt = Date.now();
  drawConnection();
}
const currentToken = () => (tokens && conn().token_id ? tokens.find((t) => t.id === conn().token_id) || null : null);
function orphans() {
  if (!tokens || flow) return [];
  const cur = conn().token_id, now = Date.now();
  return tokens.filter((t) => t.name.startsWith(TOKEN_PREFIX) && t.id !== cur && !(ownIds.has(t.id) && now - ownIds.get(t.id) < 60000));
}

/* Connect, or Reconnect when a token is already in use: create a token in openHop, hand it to
 * the service in one _cmd, take it straight back out of config.json, and revoke whichever token
 * lost. The token string lives only in local variables here; it is never shown, stored or logged. */
async function connectFlow() {
  if (flow || !running()) return;
  const c = conn(), oldId = c.state !== 'disconnected' ? c.token_id : null;
  flow = oldId ? 'reconnect' : 'connect'; confirming = null;
  setFlow('load', 'Creating an API token in openHop…');
  let tokenId = null, cmdIdSent = null, sent = false, result = null, err = '';
  try {
    let created = await createToken();
    tokenId = created.token_id; ownIds.set(tokenId, Date.now());
    setFlow('load', 'Handing the token to Channel Archive…');
    let args = { token: created.token, token_id: tokenId };
    created = null;
    sent = true;
    try { cmdIdSent = await sendCmd('connect', args); } finally { args = null; }
    setFlow('load', 'Channel Archive is checking the token with openHop…');
    result = await waitResult(cmdIdSent, CONNECT_WAIT_MS);
  } catch (e) { err = e.message; }
  // R2a: whatever happened, the token leaves config.json now.
  let cleanErr = '';
  if (sent) {
    try { await clearConnectCmd(tokenId); } catch (e) { cleanErr = e.message; }
    if (!result && cmdIdSent) { await refreshRuntime(); result = resultFor(cmdIdSent); }
  }
  const ok = !!(result && result.ok === true && isObj(result.result) && result.result.connected === true);
  const msgs = [];
  if (ok) {
    msgs.push(oldId ? 'Reconnected with a new token.' : 'Connected. openHop accepted the token and Channel Archive has stored it.');
    if (oldId && oldId !== tokenId) {
      try { await revokeToken(oldId); msgs.push('The old token is revoked.'); }
      catch (e) { msgs.push('The old token couldn’t be revoked (' + e.message + '); it’s listed under Leftover tokens.'); }
    }
  } else {
    msgs.push((oldId ? 'Not reconnected: ' : 'Not connected: ') + (err || (result ? str(result.error, 200) || 'Channel Archive refused the token.' : 'Channel Archive didn’t answer within ' + CONNECT_WAIT_MS / 1000 + ' seconds.')));
    if (tokenId) {
      ownIds.delete(tokenId);
      try { await revokeToken(tokenId); msgs.push('The new token was revoked again.'); }
      catch (e) { msgs.push('The new token couldn’t be revoked (' + e.message + '); revoke it under Leftover tokens.'); }
    }
    if (oldId) msgs.push('Channel Archive keeps its previous token.');
  }
  if (cleanErr) msgs.push('Couldn’t re-save the settings without the token (' + cleanErr + '). Reload this page; if a warning about a token in the settings appears, use its Remove button.');
  flow = null; flowEndedAt = Date.now();
  await refreshRuntime();
  setFlow(ok && !cleanErr ? 'ok' : ok ? 'warn' : 'bad', msgs.join(' '));
  loadTokens();
  render();
}
/* Disconnect: revoke in openHop FIRST (if that fails, stay connected: forgetting a still-valid
 * token would strand it), then tell the service to delete its copy. */
async function disconnectFlow() {
  if (flow) return;
  confirming = null; flow = 'disconnect';
  const id = conn().token_id;
  setFlow('load', 'Revoking the token in openHop…');
  try { if (id) await revokeToken(id); }
  catch (e) { flow = null; setFlow('bad', 'Couldn’t revoke the token in openHop (' + e.message + '), so Channel Archive is still connected. Try again.'); return; }
  setFlow('load', 'Telling Channel Archive to delete its copy…');
  let level = 'ok', text = 'Disconnected. The token is revoked in openHop and deleted from Channel Archive. Archived messages are kept, and retention still applies.';
  try { await runCmd('disconnect', {}); }
  catch (e) { level = 'warn'; text = 'The token is revoked in openHop, so it no longer works, but Channel Archive didn’t confirm deleting its copy: ' + e.message; }
  flow = null; flowEndedAt = Date.now();
  await refreshRuntime();
  setFlow(level, text);
  loadTokens(); render();
}
async function refreshNow() {
  if (flow) return;
  flow = 'refresh'; setFlow('load', 'Asking Channel Archive to read openHop now…');
  let level = 'ok', text = 'Read openHop just now.';
  try { await runCmd('refresh', {}); } catch (e) { level = 'bad'; text = 'Didn’t read openHop: ' + e.message; }
  flow = null; setFlow(level, text); render();
}
async function revokeOrphans(ids) {
  confirming = null;
  for (const id of ids) revoking.add(id);
  drawConnection();
  const failed = [];
  for (const id of ids) { try { await revokeToken(id); } catch (e) { failed.push(e.message); } revoking.delete(id); }
  setFlow(failed.length ? 'bad' : 'ok', failed.length ? 'Couldn’t revoke ' + plural(failed.length, 'token', 'tokens') + ': ' + failed[0]
    : 'Revoked ' + plural(ids.length, 'leftover token', 'leftover tokens') + '.');
  await loadTokens();
  if (els.orphansPanel.hidden) els.conn.querySelector('[role="status"]').focus();
}

const ask = (key, root) => { confirming = key; drawConnection(); focusFk(root, 'no'); };
const cancelAsk = () => { confirming = null; drawConnection(); };
function confirmRow(question, yesLabel, onYes) {
  return h('div', { class: 'confirm', role: 'group', 'aria-label': 'Confirm' }, h('p', { class: 'small', text: question }),
    h('div', { class: 'actions' }, btn('yes', yesLabel, 'danger', onYes), btn('no', 'Cancel', null, cancelAsk)));
}
function drawConnection() {
  if (!els.conn) return;
  const c = conn(), s = serviceStatus(), cur = currentToken(), orph = orphans();
  if (!changed('conn', [c, s.level, flow, flowMsg, confirming, tokens, tokensState === 'error' && tokensErr, [...revoking], minute(), orph.map((t) => t.id)])) return;
  const busy = !!flow, live = s.level === 'ok', out = [];
  els.connPrimary = null;
  const primary = (b) => { els.connPrimary = b; return b; };
  const notLive = !live && h('p', { class: 'hint', text: 'Connecting and refreshing need the Channel Archive service, and it isn’t running right now.' });

  if (c.state === 'disconnected') {
    out.push(h('p', { class: 'measure', text: 'Channel Archive reads the channel messages your repeater hears through openHop’s API, which needs an API token. Connecting creates a token named “' + TOKEN_PREFIX + ' ' + localDay() + '” and hands it straight to the Channel Archive service, which keeps it in a private file. This page never shows it.' }),
      note('warn', 'openHop tokens can’t be limited', 'This token has full administrator access to openHop, just like your own sign-in. Channel Archive uses it only to read channel packets and stats.'),
      h('div', { class: 'actions gap-top' }, primary(btn('connect', flow === 'connect' ? 'Connecting…' : 'Connect to openHop', 'primary', connectFlow, busy || !live))), notLive);
  } else {
    if (c.state === 'rejected') out.push(note('bad', 'openHop rejected the token', 'It was probably revoked in openHop. Reconnect to create a new token for Channel Archive.' + (c.error ? ' (' + c.error + ')' : '')));
    if (c.state === 'unreachable') out.push(note('warn', 'Channel Archive can’t reach openHop', (c.error ? c.error + '. ' : '') + 'It tries again on every poll. If this persists, check that openHop is running.'));
    const used = tokensState === 'error' && !tokens ? 'Couldn’t read openHop’s token list' : !tokens ? 'Loading…'
      : !cur ? 'Not in openHop’s token list: it may have been revoked. Reconnect to replace it.' : cur.last_used ? ago(cur.last_used) + ' (openHop updates this at most every 5 min)' : 'Never';
    out.push(h('div', { class: 'gap-top' }, facts([
      ['Status', h('span', { class: 'badge ' + (c.state === 'connected' ? 'ok' : c.state === 'rejected' ? 'bad' : 'warn'), text: { connected: 'Connected', rejected: 'Token rejected', unreachable: 'openHop unreachable' }[c.state] })],
      ['Last read', c.last_poll ? ago(c.last_poll) + ' (' + when(c.last_poll) + ')' : 'Not yet'],
      c.state === 'connected' && c.next_poll && ['Next read', ago(c.next_poll)],
      ['Token', cur ? cur.name : c.token_id ? 'id ' + c.token_id : 'unknown'],
      ['Token last used', h('span', { class: tokens && !cur ? 'warn-ink' : null, text: used })],
    ])));
    if (confirming === 'disconnect') {
      out.push(confirmRow('Disconnect Channel Archive? This revokes its token in openHop and stops archiving. Stored messages are kept, and retention still applies.', 'Yes, disconnect', disconnectFlow));
    } else {
      const fix = c.state !== 'connected';    // rejected or unreachable: Reconnect leads
      const rec = btn('reconnect', flow === 'reconnect' ? 'Reconnecting…' : 'Reconnect', fix ? 'primary' : null, connectFlow, busy || !live);
      const ref = c.state !== 'rejected' ? btn('refresh', flow === 'refresh' ? 'Reading…' : 'Read openHop now', fix ? null : 'primary', refreshNow, busy || !live) : null;
      const dis = btn('disconnect', flow === 'disconnect' ? 'Disconnecting…' : 'Disconnect', 'danger-ghost', () => ask('disconnect', els.conn), busy);
      out.push(h('div', { class: 'actions gap-top' }, fix ? [primary(rec), ref] : [primary(ref), rec], dis),
        h('p', { class: 'hint', text: (ref ? 'Read openHop now fetches new channel packets straight away. ' : '') + 'Reconnect replaces the token with a new one and revokes the old one.' }), notLive);
    }
  }
  out.push(h('p', { class: 'result ' + (flowMsg ? flowMsg.level : ''), role: 'status', tabindex: -1, text: flowMsg ? flowMsg.text : '' }));
  out.push(note('info', null, 'Disconnect before uninstalling Channel Archive, or its token stays valid in openHop.'));
  rebuildKeep(els.conn, out);

  // Leftover tokens (R11): shown only when there are some, or the list couldn't be read.
  const left = [];
  if (tokensState === 'error') left.push(note('warn', 'Couldn’t list openHop’s API tokens', tokensErr + ' Leftover Channel Archive tokens can’t be checked.', h('div', { class: 'actions' }, btn('tokretry', 'Try again', null, loadTokens))));
  else if (orph.length) {
    left.push(h('p', { class: 'small measure', text: 'These tokens were made for Channel Archive but aren’t the one it uses now, perhaps from an earlier install or an interrupted connect. Each still has full access to openHop.' }),
      h('ul', { class: 'tokens' }, orph.map((t) => h('li', null,
        h('div', { class: 'tok-info' }, h('span', { class: 'strong', text: t.name }),
          h('span', { class: 'small muted', text: 'Created ' + (when(t.created_at) || 'unknown') + ' · last used ' + (t.last_used ? ago(t.last_used) : 'never') })),
        confirming === 'tok:' + t.id ? h('div', { class: 'actions' }, btn('yes', 'Revoke', 'danger', () => revokeOrphans([t.id])), btn('no', 'Cancel', null, cancelAsk))
          : btn('tok:' + t.id, revoking.has(t.id) ? 'Revoking…' : 'Revoke', 'danger-ghost', () => ask('tok:' + t.id, els.orphans), revoking.has(t.id) || busy)))),
      orph.length > 1 && (confirming === 'tok:all' ? confirmRow('Revoke all ' + orph.length + ' leftover Channel Archive tokens? Anything still using them stops working.', 'Revoke all', () => revokeOrphans(orph.map((t) => t.id)))
        : h('div', { class: 'actions gap-top' }, btn('tokall', 'Revoke all ' + orph.length, 'danger-ghost', () => ask('tok:all', els.orphans), busy))));
  }
  els.orphansPanel.hidden = !left.length;
  rebuildKeep(els.orphans, left);
}
function buildConnection() {
  els.conn = h('div');
  els.orphans = h('div');
  els.orphansPanel = panel('orph', 'Leftover tokens', null, els.orphans);
  els.orphansPanel.hidden = true;
  els.service = h('div');
  tabPanels.connection.append(panel('conn', 'openHop connection', null, els.conn), els.orphansPanel, panel('svc', 'Service', null, els.service));
}
function drawService() {
  const s = serviceStatus(), m = sub('manager'), t = totals();
  const problems = rt && Array.isArray(rt.problems) ? rt.problems.map((p) => str(p)).filter(Boolean) : [];
  if (!changed('svc', [s, m, problems, rt && rt.version, t])) return;
  rebuild(els.service, facts([
    ['Service', s.pill],
    ['Plugin manager', m.reachable === false ? 'unreachable' : str(m.state) || 'unknown'],
    ['Version', str(rt && rt.version, 20) || 'unknown'],
    ['Archive size', t.db_bytes ? bytes(t.db_bytes) + ' (' + plural(t.messages, 'message', 'messages') + ')' : '—'],
  ]), m.reachable === false && note('warn', 'Can’t reach openHop’s plugin manager', str(m.error, 300) || null),
  problems.length && note('warn', 'Problems reported by the service', null, h('ul', null, problems.map((p) => h('li', { text: p })))));
}

// ---------------------------------------------------------------- render and polling
function render() {
  const p = pillState();
  els.pill.textContent = p.pill; els.pill.className = 'pill ' + p.level;
  drawBanners();
  if (tab === 'channels') drawChannels();
  else if (tab === 'search') drawSearch();
  else if (tab === 'removals') drawRemovals();
  else if (tab === 'audit') { drawAudit(); maybeLoadAudit(); }
  else if (tab === 'about') renderAbout(tabPanels.about);
  else {
    drawConnection(); drawService();
    if (tokensState !== 'loading' && Date.now() - tokensAt > 60000) loadTokens();
  }
  if (of.dialog && of.dialog.open && optin.done) drawOptinDone();
}
async function refreshRuntime() {
  try {
    rt = await fetchRuntime(); rtState = Object.keys(rt).length ? 'ok' : 'empty'; rtError = '';
    if (rt.updated_at !== beatValue) { if (beatValue !== null) beatChanged = true; beatValue = rt.updated_at; beatSeenAt = Date.now(); }
  } catch (e) { rtState = 'error'; rtError = e.message; if (!rt) rt = {}; }
}
async function poll() {
  await refreshRuntime();
  render();   // each section redraws only when what it shows has changed
  setTimeout(poll, document.hidden ? 8000 : POLL_MS);
}

function boot() {
  els.pill = $('#pill');
  cmdCtx.now = repeaterNow;
  cmdCtx.isProcessed = (id) => !!(rt && isObj(rt.mailbox) && (isObj(rt.mailbox.results) && isObj(rt.mailbox.results[id]) || Array.isArray(rt.mailbox.processed) && rt.mailbox.processed.includes(id)));
  cmdCtx.refresh = refreshRuntime;
  const view = $('#view');
  els.banners = h('div', { class: 'banners' });
  view.append(buildTabs(), els.banners, ...TABS.map(([id]) => tabPanels[id]));
  buildChannels(); buildSearch(); buildRemovals(); buildAudit(); buildConnection(); buildOptin();
  const fromHash = () => { const w = location.hash.slice(1); return TABS.some((t) => t[0] === w) ? w : null; };
  window.addEventListener('hashchange', () => { const w = fromHash(); if (w && w !== tab) setTab(w, false); });
  setTab(fromHash() || 'channels', false);
  loadTokens();   // R11: look for leftover tokens on every load
  poll();
}
boot();

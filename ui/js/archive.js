'use strict';
/* Channel Archive page, part 2: Search (with per-message delete and export), Removal requests
 * and the Audit log. Uses the helpers in api.js and the state in app.js (loaded after this file;
 * nothing here runs until app.js calls boot()).
 * Every message, sender name and audit detail is attacker-controlled: it reaches the DOM only as
 * text, through h() and highlight() (A1). Nothing is auto-linked. */

const SEARCH_PAGE = 200, EXPORT_MAX = 10000, AUDIT_PAGE = 50, Q_MAX = 64, SENDER_MAX = 32;
const CLAIMED = 'claimed sender, unverified';
const EXPORT_WARNING = 'This file is outside retention and deletion requests; you are responsible for it.';

/* A message row from a search result. Text and names are capped; a bad id just disables
 * "Delete this message" for that row. */
function cleanMsg(m) {
  if (!isObj(m)) return null;
  const id = Number.isInteger(m.id) && m.id > 0 ? m.id : typeof m.id === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(m.id) ? m.id : null;
  return { id, ts_sent: numOr(m.ts_sent), ts_heard: numOr(m.ts_heard), sender: str(m.sender, SENDER_MAX), text: str(m.text, 256),
    hops: Number.isInteger(m.hops) && m.hops >= 0 ? m.hops : null };
}
const cleanMsgs = (a) => (Array.isArray(a) ? a : []).map(cleanMsg).filter(Boolean);
const hopsLabel = (n) => (n === null ? '' : n === 0 ? 'direct' : plural(n, 'hop', 'hops'));
/* The args the service's search takes; empty filters are left out rather than sent empty. */
function searchArgs(f, offset, limit) {
  const a = { channel: f.channel, offset, limit };
  if (f.q) a.q = f.q;
  if (f.sender) a.sender = f.sender;
  if (f.since !== null) a.since = f.since;
  if (f.until !== null) a.until = f.until;
  return a;
}
function filterObj(f) {
  const o = {};
  if (f.q) o.q = f.q;
  if (f.sender) o.sender = f.sender;
  if (f.since !== null) o.since = f.since;
  if (f.until !== null) o.until = f.until;
  return o;
}
/* Local calendar days from <input type=date> → epoch seconds: since = that day's 00:00,
 * until = the end of that day. */
function dayStart(v) { const m = /^(\d{4})-(\d\d)-(\d\d)$/.exec(v); return m ? Math.floor(new Date(+m[1], +m[2] - 1, +m[3]).getTime() / 1000) : null; }
const dayEnd = (v) => { const s = dayStart(v); return s === null ? null : Math.floor(new Date(+v.slice(0, 4), +v.slice(5, 7) - 1, +v.slice(8, 10) + 1).getTime() / 1000) - 1; };
function describeFilter(f) {
  const parts = [];
  if (f.q) parts.push('text contains “' + f.q + '”');
  if (f.sender) parts.push('sender is “' + f.sender + '”');
  if (f.since !== null && f.until !== null) parts.push('heard ' + dayOf(f.since) + ' to ' + dayOf(f.until));
  else if (f.since !== null) parts.push('heard from ' + dayOf(f.since));
  else if (f.until !== null) parts.push('heard until ' + dayOf(f.until));
  return parts.length ? parts.join(', ') : 'all messages';
}
/* Keep a <select> of channels in step with runtime.json without losing the user's choice. */
function syncChannelSelect(sel, names, allLabel) {
  const want = (allLabel ? [''] : []).concat(names), have = [...sel.options].map((o) => o.value);
  if (JSON.stringify(want) === JSON.stringify(have)) return;
  const cur = sel.value;
  sel.replaceChildren(...(allLabel ? [h('option', { value: '', text: allLabel })] : []), ...names.map((n) => h('option', { value: n, text: n })));
  if (want.includes(cur)) sel.value = cur;
}

// ---------------------------------------------------------------- Search tab
const sf = {};                                   // search form controls
let sq = null;                                   // the search being shown: {channel, q, sender, since, until, offset}
let sRes = null, sState = 'idle', sErr = '', sBusy = false, sVer = 0, sMsg = null;
let rowDel = null;                               // {id, stage: checking|confirm|deleting|gone|error, count, err}
let exp = null;                                  // {stage: confirm|running|done|error, format, done, total, msg, cancel}
const bump = () => { sVer++; drawSearch(); };

function buildSearch() {
  sf.channel = h('select', { id: 's-ch' });
  sf.q = h('input', { type: 'search', id: 's-q', maxlength: Q_MAX, autocomplete: 'off', spellcheck: 'false', 'aria-describedby': 's-q-hint' });
  sf.sender = h('input', { type: 'text', id: 's-sender', maxlength: SENDER_MAX, autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', 'aria-describedby': 's-sender-hint' });
  sf.from = h('input', { type: 'date', id: 's-from', 'aria-describedby': 's-date-err' });
  sf.to = h('input', { type: 'date', id: 's-to', 'aria-describedby': 's-date-err' });
  sf.dateErr = h('p', { class: 'err', id: 's-date-err' });
  sf.go = h('button', { type: 'submit', class: 'primary', text: 'Search' });
  sf.form = h('form', { class: 'search-form', role: 'search', novalidate: true, on: { submit: (ev) => { ev.preventDefault(); submitSearch(); } } },
    h('div', { class: 'sgrid' },
      h('div', { class: 'field' }, h('label', { for: 's-ch', text: 'Channel' }), sf.channel),
      h('div', { class: 'field s-wide' }, h('label', { for: 's-q', text: 'Text contains' }), sf.q,
        h('p', { class: 'hint', id: 's-q-hint', text: 'Up to 64 characters, matched literally (% and _ are just characters). Case of A–Z is ignored.' })),
      h('div', { class: 'field' }, h('label', { for: 's-sender', text: 'Sender' }), sf.sender,
        h('p', { class: 'hint', id: 's-sender-hint', text: 'The exact name; case is ignored.' })),
      h('div', { class: 'field' }, h('label', { for: 's-from', text: 'Heard from' }), sf.from),
      h('div', { class: 'field' }, h('label', { for: 's-to', text: 'Heard until' }), sf.to)),
    sf.dateErr,
    h('div', { class: 'actions' }, sf.go, h('button', { type: 'button', text: 'Clear filters', on: { click: clearSearch } })));
  sf.body = h('div', { class: 'search-body' });
  sf.empty = h('div');
  tabPanels.search.append(
    h('p', { class: 'unverified small' }, h('span', { class: 'ico', 'aria-hidden': 'true', text: '!' }), 'Sender names are claimed, unverified: anyone on the mesh can send under any name.'),
    panel('search', 'Search messages', null, sf.empty, sf.form, sf.body));
}
function clearSearch() {
  sf.q.value = ''; sf.sender.value = ''; sf.from.value = ''; sf.to.value = '';
  fieldError(sf.from, sf.dateErr, '');
  submitSearch();
}
/* Read and check the form. Dates: until must not be before since. */
function readSearch() {
  const f = { channel: sf.channel.value, q: sf.q.value.slice(0, Q_MAX), sender: sf.sender.value.trim().slice(0, SENDER_MAX),
    since: sf.from.value ? dayStart(sf.from.value) : null, until: sf.to.value ? dayEnd(sf.to.value) : null };
  const bad = f.since !== null && f.until !== null && f.until < f.since;
  fieldError(sf.to, sf.dateErr, bad ? '“Heard until” is before “Heard from”. Swap the dates.' : '');
  if (bad) { sf.to.focus(); return null; }
  if (!CH_RE.test(f.channel)) return null;
  return f;
}
function submitSearch() { const f = readSearch(); if (f) runSearch(f, 0); }
/* One search in flight at a time; if the user asks for another meanwhile, the latest wins. */
async function runSearch(f, offset, keepMsg) {
  sq = Object.assign({}, f, { offset });
  if (!keepMsg) sMsg = null;
  sState = 'loading'; rowDel = null; if (exp && exp.stage !== 'running') exp = null; bump();
  if (sBusy) return;
  sBusy = true;
  for (;;) {
    const q = sq, k = JSON.stringify(q);
    try {
      const r = await runCmd('search', searchArgs(q, q.offset, SEARCH_PAGE));
      if (k === JSON.stringify(sq)) { sRes = { q, messages: cleanMsgs(r.messages), total: int0(r.total), offset: int0(r.offset) }; sState = 'ok'; }
    } catch (e) { if (k === JSON.stringify(sq)) { sState = 'error'; sErr = e.message; } }
    if (k === JSON.stringify(sq)) break;
  }
  sBusy = false; bump();
}
const rerun = () => { if (sq) runSearch(sq, sq.offset, true); };

function drawSearch() {
  const names = channels().map((c) => c.channel), live = running();
  if (!changed('search', [sVer, names, live, rtState, minute()])) return;
  syncChannelSelect(sf.channel, names, null);
  sf.form.hidden = !names.length; sf.go.disabled = !live || sBusy && sState === 'loading';
  rebuild(sf.empty, !names.length && (rtState === 'loading' ? h('p', { class: 'muted loading-block', text: 'Loading…' })
    : empty('Nothing to search yet', 'Archive a channel first. Its messages show up here as your repeater hears them.', goTab('channels', 'Go to Channels'))));
  if (!names.length) { rebuild(sf.body); return; }
  // Search the first channel as soon as there is one, so the tab never opens blank; and re-run
  // a search whose results a deletion on another tab has made stale.
  if (!sq && live && sState === 'idle') { const f = readSearch(); if (f) { runSearch(f, 0); return; } }
  if (sRes && sRes.stale && live && !sBusy) { sRes.stale = false; rerun(); return; }
  const out = [];
  if (sMsg) out.push(status(sMsg));
  const res = sRes;
  if (sState === 'error') out.push(note('bad', 'Couldn’t search', sErr, h('div', { class: 'actions' }, btn('s-retry', 'Try again', null, rerun))));
  if (!res) {
    if (sState === 'loading') out.push(h('p', { class: 'muted loading-block', role: 'status', text: 'Searching…' }));
    else if (!live) out.push(empty('Search needs the Channel Archive service', 'Start it on openHop’s Plugins page.'));
  } else {
    const q = res.q;
    out.push(h('div', { class: 'res-head' },
      h('p', { class: 'res-count', role: 'status' }, h('strong', { text: plural(res.total, 'message', 'messages') }), ' in ', chName(q.channel), h('span', { class: 'muted', text: ' · ' + describeFilter(q) })),
      res.total > 0 && !exp && btn('exp', 'Export…', null, () => { exp = { stage: 'confirm', format: 'csv' }; bump(); focusFk(sf.body, 'exp-go'); }, !live)));
    if (exp) out.push(exportBox(res));
    if (!res.messages.length) {
      out.push(empty(res.total ? 'No messages on this page' : 'No messages match',
        res.total ? 'Go back a page.' : q.q || q.sender || q.since !== null || q.until !== null ? 'Try fewer words, check the sender’s exact name, or widen the dates.' : 'Nothing has been archived on ' + q.channel + ' yet. Messages appear as your repeater hears them.'));
    } else {
      out.push(pager(res, 'top'), h('ol', { class: 'msgs', 'aria-label': 'Messages, newest first' }, res.messages.map((m) => msgRow(m, q))), pager(res, 'bottom'));
    }
  }
  sf.body.setAttribute('aria-busy', String(sState === 'loading'));
  sf.body.classList.toggle('busy', sState === 'loading' && !!res);
  rebuildKeep(sf.body, out);
}
function pager(res, where) {
  const from = res.offset + 1, to = res.offset + res.messages.length;
  if (res.total <= SEARCH_PAGE) return null;
  return h('div', { class: 'pager ' + where },
    h('p', { class: 'small muted', text: fmtN(from) + '–' + fmtN(to) + ' of ' + fmtN(res.total) }),
    h('div', { class: 'actions' },
      btn('prev-' + where, 'Previous', null, () => runSearch(res.q, Math.max(0, res.offset - SEARCH_PAGE)), res.offset <= 0 || sBusy),
      btn('next-' + where, 'Next', null, () => runSearch(res.q, res.offset + SEARCH_PAGE), to >= res.total || sBusy)));
}
function msgRow(m, q) {
  const iso = tsMs(m.ts_heard) !== null ? new Date(tsMs(m.ts_heard)).toISOString() : null;
  const skew = m.ts_sent !== null && m.ts_heard !== null && Math.abs(m.ts_sent - m.ts_heard) > 120;
  const d = rowDel && rowDel.id === m.id && m.id !== null ? rowDel : null;
  let act;
  if (!d) act = m.id !== null && btn('del:' + m.id, 'Delete this message', 'quiet small-btn', () => rowDelete(m), !running() || !!rowDel);
  else if (d.stage === 'checking') act = h('p', { class: 'small muted', role: 'status', text: 'Checking…' });
  else if (d.stage === 'confirm' || d.stage === 'deleting') {
    act = h('div', { class: 'confirm', role: 'group', 'aria-label': 'Confirm delete' }, h('p', { class: 'small', text: 'Delete this message from the archive? This can’t be undone.' }),
      h('div', { class: 'actions' }, btn('del-yes', d.stage === 'deleting' ? 'Deleting…' : 'Delete message', 'danger', () => rowDeleteYes(m, q), d.stage === 'deleting'),
        btn('del-no', 'Cancel', null, () => { rowDel = null; bump(); focusFk(sf.body, 'del:' + m.id); }, d.stage === 'deleting')));
  } else {
    act = h('div', null, h('p', { class: 'small ' + (d.stage === 'error' ? 'bad' : 'muted'), role: 'status', text: d.stage === 'gone' ? 'This message is already gone.' : 'Not deleted: ' + d.err }),
      btn('del-no', 'OK', null, () => { rowDel = null; if (d.stage === 'gone') rerun(); else bump(); }));
  }
  return h('li', { class: 'msg' + (d ? ' sel' : '') + (d && d.stage !== 'checking' ? ' acting' : '') },
    h('div', { class: 'msg-main' },
      h('div', { class: 'msg-meta small' },
        h('time', { datetime: iso, class: 'strong', text: when(m.ts_heard) || 'unknown time' }),
        m.hops !== null && h('span', { class: 'muted', text: hopsLabel(m.hops) }),
        skew && h('span', { class: 'muted', title: 'The sender’s clock, which may be wrong', text: 'their clock: ' + when(m.ts_sent) }),
        h('span', { class: 'msg-sender' }, m.sender ? h('bdi', { class: 'nm', text: m.sender }) : h('span', { class: 'muted', text: '(no name)' }),
          h('span', { class: 'claim', text: CLAIMED }))),
      h('p', { class: 'msg-text', dir: 'auto' }, highlight(m.text, q.q))),
    act && h('div', { class: 'msg-act' }, act));
}
/* "Delete this message": preview the count first (A14), then confirm. */
async function rowDelete(m) {
  if (rowDel) return;
  const ch = sRes && sRes.q.channel;
  rowDel = { id: m.id, stage: 'checking' }; sMsg = null; bump();
  const d = rowDel;
  try {
    const r = await runCmd('delete_preview', { by: 'message', value: m.id, channel: ch });
    d.count = int0(r.count); d.stage = d.count ? 'confirm' : 'gone';
  } catch (e) { d.stage = 'error'; d.err = e.message; }
  if (rowDel !== d) return;
  bump();
  focusFk(sf.body, 'del-no');
}
async function rowDeleteYes(m, q) {
  const d = rowDel;
  if (!d || d.stage !== 'confirm') return;
  d.stage = 'deleting'; bump();
  try {
    const r = await runCmd('delete', { by: 'message', value: m.id, channel: q.channel, suppress: false });
    sMsg = { level: 'ok', text: int0(r.deleted) ? 'Deleted the message from ' + (m.sender || '(no name)') + ' heard ' + when(m.ts_heard) + '.' : 'That message was already gone.' };
    rowDel = null;
    rerun();
    const s = sf.body.querySelector('[role="status"]');
    if (s) { s.setAttribute('tabindex', '-1'); s.focus(); }
  } catch (e) { d.stage = 'error'; d.err = e.message; bump(); }
}

// ---------------------------------------------------------------- Export (A10-A12)
function exportBox(res) {
  const q = res.q, n = res.total, live = running();
  const title = h('h3', { class: 'box-title', id: 'exp-title', text: 'Export these results' });
  if (exp.stage === 'running') {
    return h('div', { class: 'export', role: 'group', 'aria-labelledby': 'exp-title' }, title,
      h('p', { class: 'small', id: 'exp-prog', role: 'status', text: 'Fetching ' + fmtN(exp.done) + ' of ' + fmtN(exp.total) + ' messages…' }),
      h('progress', { max: exp.total || 1, value: exp.done, 'aria-labelledby': 'exp-prog' }),
      h('div', { class: 'actions' }, btn('exp-cancel', exp.cancel ? 'Cancelling…' : 'Cancel export', null, () => { exp.cancel = true; bump(); }, exp.cancel)));
  }
  if (exp.stage === 'done' || exp.stage === 'error') {
    return h('div', { class: 'export', role: 'group', 'aria-labelledby': 'exp-title' }, title, status(exp.msg),
      h('div', { class: 'actions' }, btn('exp-close', 'Close', null, () => { exp = null; bump(); focusFk(sf.body, 'exp'); })));
  }
  const tooMany = n > EXPORT_MAX;
  const fmt = h('fieldset', { class: 'seg' }, h('legend', { class: 'sr', text: 'File format' }),
    [['csv', 'CSV (spreadsheets)'], ['json', 'JSON']].map(([v, label]) => h('label', { class: 'seg-opt' },
      h('input', { type: 'radio', name: 'exp-fmt', value: v, checked: exp.format === v, 'data-fk': 'fmt-' + v, on: { change: () => { exp.format = v; bump(); } } }),
      h('span', { text: label }))));
  return h('div', { class: 'export', role: 'group', 'aria-labelledby': 'exp-title' }, title,
    h('p', { class: 'small' }, 'All ', h('strong', { text: plural(n, 'message', 'messages') }), ' in ', chName(q.channel), ' matching: ' + describeFilter(q) + '. Senders are labelled “' + CLAIMED + '” in the file.'),
    tooMany ? note('bad', 'Too many messages to export', 'An export holds at most ' + fmtN(EXPORT_MAX) + ' messages, and ' + fmtN(n) + ' match. Narrow the search: a shorter date range, a sender or some text.')
      : [h('div', { class: 'field' }, h('span', { class: 'label', text: 'Format' }), fmt),
        note('warn', EXPORT_WARNING, 'Once saved, the file isn’t covered by this channel’s retention or by removal requests, and it can’t be recalled. The export is recorded in the audit log.')],
    h('div', { class: 'actions gap-top' },
      !tooMany && btn('exp-go', 'Export ' + plural(n, 'message', 'messages') + ' as ' + exp.format.toUpperCase(), 'primary', () => runExport(res), !live),
      btn('exp-no', 'Cancel', null, () => { exp = null; bump(); focusFk(sf.body, 'exp'); })));
}
/* Fetch every page of the current search, build the file here, record the export with the
 * service (A12), and only then hand the file to the browser: no file leaves without an audit
 * entry. `until` is frozen at "now" so messages arriving mid-export can't shift the pages;
 * rows are de-duplicated by id in case something else moves them anyway. */
async function runExport(res) {
  if (!exp || exp.stage !== 'confirm') return;
  const startSec = nowSec(), base = res.q, format = exp.format;
  const f = { channel: base.channel, q: base.q, sender: base.sender, since: base.since, until: base.until === null ? startSec : Math.min(base.until, startSec) };
  const e = exp;
  Object.assign(e, { stage: 'running', done: 0, total: res.total, cancel: false });
  bump(); focusFk(sf.body, 'exp-cancel');
  const rows = [], seen = new Set();
  try {
    let offset = 0;
    for (;;) {
      if (e.cancel) throw Object.assign(new Error('cancelled'), { cancelled: true });
      const r = await runCmd('search', searchArgs(f, offset, SEARCH_PAGE));
      const total = int0(r.total), page = cleanMsgs(r.messages);
      if (total > EXPORT_MAX) throw new Error(fmtN(total) + ' messages match, more than the ' + fmtN(EXPORT_MAX) + ' an export can hold. Narrow the search.');
      for (const m of page) {
        const k = m.id !== null ? 'i' + m.id : JSON.stringify(m);
        if (!seen.has(k)) { seen.add(k); rows.push(m); }
      }
      e.done = Math.min(rows.length, EXPORT_MAX); e.total = Math.max(total, e.done); bump();
      offset += page.length;
      if (!page.length || offset >= total || rows.length >= EXPORT_MAX) break;
    }
    if (e.cancel) throw Object.assign(new Error('cancelled'), { cancelled: true });
    const out = rows.slice(0, EXPORT_MAX);
    const blob = format === 'json' ? buildJson(f.channel, Object.assign({ channel: f.channel }, filterObj(f)), out, startSec) : buildCsv(f.channel, out);
    const name = exportName(f.channel, format, startSec);
    await runCmd('export_done', { channel: f.channel, filter: filterObj(f), rows: out.length });
    saveBlob(blob, name);
    e.stage = 'done'; e.msg = { level: 'ok', text: 'Saved ' + name + ' (' + plural(out.length, 'message', 'messages') + '). The export is recorded in the audit log.' };
  } catch (err) {
    e.stage = 'error';
    e.msg = err.cancelled ? { level: '', text: 'Export cancelled. No file was saved.' } : { level: 'bad', text: 'Not exported: ' + err.message + ' No file was saved.' };
  }
  if (exp === e) { bump(); focusFk(sf.body, 'exp-close'); }
}

// ---------------------------------------------------------------- Removal requests (A14, A15)
/* Two forms, by sender and by text. Each previews a count, then asks to confirm exactly what
 * was previewed; editing a field after the preview throws the preview away. */
const rf = { sender: { stage: 'edit', args: null, count: 0, err: '', msg: null }, text: { stage: 'edit', args: null, count: 0, err: '', msg: null } };
const rc = {};       // removal form controls
let unsup = null;    // {sender, stage: confirm|busy}
let unsupMsg = null;

function buildRemovals() {
  const reset = (k) => () => { const s = rf[k]; if (s.stage !== 'edit' && s.stage !== 'busy') { s.stage = 'edit'; s.args = null; drawRemovalArea(k); } };
  rc.sender = h('input', { type: 'text', id: 'r-sender', maxlength: SENDER_MAX, autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', 'aria-describedby': 'r-sender-hint r-sender-err',
    on: { input: reset('sender') } });
  rc.senderErr = h('p', { class: 'err', id: 'r-sender-err' });
  rc.senderScope = h('select', { id: 'r-sender-scope', on: { change: reset('sender') } });
  rc.suppress = h('input', { type: 'checkbox', id: 'r-suppress', checked: true, 'aria-describedby': 'r-suppress-hint', on: { change: reset('sender') } });
  rc.senderArea = h('div');
  rc.text = h('input', { type: 'text', id: 'r-text', maxlength: Q_MAX, autocomplete: 'off', spellcheck: 'false', 'aria-describedby': 'r-text-hint r-text-err', on: { input: reset('text') } });
  rc.textErr = h('p', { class: 'err', id: 'r-text-err' });
  rc.textScope = h('select', { id: 'r-text-scope', on: { change: reset('text') } });
  rc.textArea = h('div');
  rc.supList = h('div');
  rc.noCh = h('div');

  const senderForm = h('form', { novalidate: true, on: { submit: (ev) => { ev.preventDefault(); previewRemoval('sender'); } } },
    h('div', { class: 'field' }, h('label', { for: 'r-sender', text: 'Sender name' }), rc.sender, rc.senderErr,
      h('p', { class: 'hint', id: 'r-sender-hint', text: 'Exactly as it appears on their messages; case is ignored.' })),
    h('div', { class: 'field' }, h('label', { for: 'r-sender-scope', text: 'Delete from' }), rc.senderScope),
    h('div', { class: 'check' }, rc.suppress, h('div', null, h('label', { for: 'r-suppress', text: 'Stop archiving this sender' }),
      h('p', { class: 'hint', id: 'r-suppress-hint', text: 'Their future messages aren’t stored, in any channel, until you unsuppress them below.' }))),
    h('div', { class: 'actions' }, h('button', { type: 'submit', class: 'primary', 'data-fk': 'r-prev-sender', text: 'Preview deletion' })),
    rc.senderArea);
  const textForm = h('form', { novalidate: true, on: { submit: (ev) => { ev.preventDefault(); previewRemoval('text'); } } },
    h('div', { class: 'field' }, h('label', { for: 'r-text', text: 'Message text contains' }), rc.text, rc.textErr,
      h('p', { class: 'hint', id: 'r-text-hint', text: 'Up to 64 characters, matched literally; case of A–Z is ignored. Check the matches in Search first if you’re unsure.' })),
    h('div', { class: 'field' }, h('label', { for: 'r-text-scope', text: 'Delete from' }), rc.textScope),
    h('div', { class: 'actions' }, h('button', { type: 'submit', class: 'primary', 'data-fk': 'r-prev-text', text: 'Preview deletion' })),
    rc.textArea);
  tabPanels.removals.append(rc.noCh,
    panel('rsender', 'Delete by sender', 'For “please remove my messages” requests.',
      note('info', null, 'Sender names are claimed, unverified: this deletes every message sent under the name, whoever actually sent it. Anyone can also ask under someone else’s name.'),
      h('div', { class: 'gap-top' }, senderForm)),
    panel('rtext', 'Delete by text', 'Removes every message containing some text, for example a phone number someone posted by mistake.', textForm),
    panel('rone', 'Delete one message', null, h('p', { class: 'small measure', text: 'Find it in Search, then use “Delete this message” on it.' }),
      h('div', { class: 'actions' }, goTab('search', 'Open Search', null))),
    panel('rsup', 'Suppressed senders', 'Messages from these names aren’t stored, in any channel. This list survives removing and re-adding a channel.', rc.supList));
}
const scopeText = (ch) => (ch ? 'in ' + ch : 'in all channels');
async function previewRemoval(k) {
  const s = rf[k];
  if (s.stage === 'busy' || s.stage === 'checking') return;
  const input = k === 'sender' ? rc.sender : rc.text, errEl = k === 'sender' ? rc.senderErr : rc.textErr;
  const value = k === 'sender' ? input.value.trim() : input.value;
  if (!fieldError(input, errEl, !value.trim() ? (k === 'sender' ? 'Enter the sender’s name.' : 'Enter the text to look for.') : '')) { input.focus(); return; }
  const scope = (k === 'sender' ? rc.senderScope : rc.textScope).value;
  const args = { by: k, value };
  if (scope) args.channel = scope;
  s.stage = 'checking'; s.args = args; s.msg = null; drawRemovalArea(k);
  try {
    const r = await runCmd('delete_preview', args);
    if (s.args !== args) return;
    s.count = int0(r.count); s.stage = 'confirm';
    s.suppress = k === 'sender' && rc.suppress.checked;
  } catch (e) { if (s.args !== args) return; s.stage = 'edit'; s.msg = { level: 'bad', text: 'Couldn’t count the matching messages: ' + e.message }; }
  drawRemovalArea(k);
  focusFk(k === 'sender' ? rc.senderArea : rc.textArea, s.stage === 'confirm' ? 'r-no' : 'r-status');
}
async function confirmRemoval(k) {
  const s = rf[k];
  if (s.stage !== 'confirm') return;
  const args = Object.assign({}, s.args, { suppress: k === 'sender' ? s.suppress : false });
  s.stage = 'busy'; drawRemovalArea(k);
  try {
    const r = await runCmd('delete', args);
    const n = int0(r.deleted), who = k === 'sender' ? '“' + args.value + '”' : null;
    const parts = [n ? 'Deleted ' + plural(n, 'message', 'messages') + (who ? ' from ' + who : ' containing “' + args.value + '”') + ' ' + scopeText(args.channel) + '.' : 'No messages were deleted.'];
    if (k === 'sender' && r.suppressed === true) parts.push(who + ' is now suppressed: their future messages aren’t stored.');
    s.msg = { level: 'ok', text: parts.join(' ') };
    (k === 'sender' ? rc.sender : rc.text).value = '';
    if (sq) sVer++;              // the Search tab re-runs its query next time it's shown
    if (sRes) sRes.stale = true;
  } catch (e) { s.msg = { level: 'bad', text: 'Not deleted: ' + e.message }; }
  s.stage = 'edit'; s.args = null;
  await refreshRuntime();
  drawRemovalArea(k); drawRemovals();
  focusFk(k === 'sender' ? rc.senderArea : rc.textArea, 'r-status');
}
function cancelRemoval(k) { rf[k].stage = 'edit'; rf[k].args = null; drawRemovalArea(k); focusFk(tabPanels.removals, 'r-prev-' + k); }
function drawRemovalArea(k) {
  const s = rf[k], area = k === 'sender' ? rc.senderArea : rc.textArea, out = [];
  if (s.stage === 'checking') out.push(h('p', { class: 'result load', role: 'status', text: 'Counting matching messages…' }));
  else if (s.stage === 'confirm' || s.stage === 'busy') {
    const a = s.args, busy = s.stage === 'busy', where = scopeText(a.channel);
    const what = k === 'sender' ? ['from ', h('bdi', { class: 'strong', text: '“' + a.value + '”' })] : ['containing ', h('bdi', { class: 'strong', text: '“' + a.value + '”' })];
    let yes;
    if (s.count) yes = 'Delete ' + plural(s.count, 'message', 'messages') + (s.suppress ? ' and stop archiving' : '');
    else if (s.suppress) yes = 'Stop archiving this sender';
    out.push(h('div', { class: 'confirm', role: 'group', 'aria-label': 'Confirm deletion' },
      h('p', { class: 'small' }, s.count ? [h('strong', { text: plural(s.count, 'message', 'messages') }), ' ', what, ' ' + where + ' will be deleted. This can’t be undone.']
        : ['No stored messages ', what, ' ' + where + '.' + (s.suppress ? ' You can still stop archiving this sender.' : ' Nothing would be deleted.')]),
      s.suppress && s.count > 0 && h('p', { class: 'small muted', text: 'Their future messages won’t be stored either.' }),
      h('div', { class: 'actions' }, yes && btn('r-yes', busy ? 'Working…' : yes, s.count ? 'danger' : 'primary', () => confirmRemoval(k), busy),
        btn('r-no', yes ? 'Cancel' : 'OK', null, () => cancelRemoval(k), busy))));
  }
  if (s.msg) out.push(h('p', { class: 'result ' + s.msg.level, role: 'status', tabindex: -1, 'data-fk': 'r-status', text: s.msg.text }));
  rebuildKeep(area, out);
}
function drawRemovals() {
  const names = channels().map((c) => c.channel), sup = suppressed(), live = running();
  if (!changed('removals', [names, sup, live, unsup, unsupMsg, rtState])) return;
  syncChannelSelect(rc.senderScope, names, 'All channels');
  syncChannelSelect(rc.textScope, names, 'All channels');
  rebuild(rc.noCh, !live && rtState !== 'loading' && note('warn', 'Removal requests need the Channel Archive service', 'It isn’t running right now. Start it on openHop’s Plugins page.'));
  const list = sup.length
    ? h('ul', { class: 'sup-list' + (sup.length > 12 ? ' scroll-y' : '') }, sup.map((name) => h('li', null,
      h('bdi', { class: 'nm strong', text: name }),
      unsup && unsup.sender === name
        ? h('div', { class: 'confirm inline', role: 'group', 'aria-label': 'Confirm unsuppress' }, h('p', { class: 'small', text: 'Archive messages from this name again? Only messages heard from now on are stored.' }),
          h('div', { class: 'actions' }, btn('u-yes', unsup.stage === 'busy' ? 'Unsuppressing…' : 'Unsuppress', 'primary', () => doUnsuppress(name), unsup.stage === 'busy'),
            btn('u-no', 'Cancel', null, () => { unsup = null; drawRemovals(); focusFk(rc.supList, 'u:' + name); }, unsup.stage === 'busy')))
        : btn('u:' + name, 'Unsuppress', null, () => { unsup = { sender: name, stage: 'confirm' }; unsupMsg = null; drawRemovals(); focusFk(rc.supList, 'u-no'); }, !live || !!unsup))))
    : empty('No suppressed senders', 'Deleting by sender with “Stop archiving this sender” ticked adds them here.');
  rebuildKeep(rc.supList, unsupMsg && status(unsupMsg), list);
}
async function doUnsuppress(name) {
  unsup.stage = 'busy'; drawRemovals();
  try { const r = await runCmd('unsuppress', { sender: name }); unsupMsg = { level: 'ok', text: r.removed === false ? '“' + name + '” wasn’t on the list.' : '“' + name + '” is archived again from now on.' }; }
  catch (e) { unsupMsg = { level: 'bad', text: 'Not unsuppressed: ' + e.message }; }
  unsup = null;
  await refreshRuntime();
  drawRemovals();
  const s = rc.supList.querySelector('[role="status"]');
  if (s) { s.setAttribute('tabindex', '-1'); s.focus(); }
}

// ---------------------------------------------------------------- Audit log (A9)
const AUDIT_ACTIONS = { optin: 'Archived a channel', pause: 'Paused', resume: 'Resumed', remove: 'Removed a channel', set_retention: 'Changed retention',
  retention: 'Changed retention', backfill: 'Backfill', export: 'Exported', export_done: 'Exported', delete: 'Deleted messages', notice_posted: 'Notice posted',
  suppress: 'Suppressed a sender', unsuppress: 'Unsuppressed a sender', evict: 'Evicted old messages', expire: 'Retention expiry' };
let audit = null, auditState = 'idle', auditErr = '', auditAt = 0, auditOffset = 0, auditBusy = false;
function buildAudit() {
  els.auditBody = h('div');
  tabPanels.audit.append(panel('audit', 'Audit log',
    'Every opt-in, retention change, backfill, export, deletion, pause and removal, kept for 400 days. It can’t say which admin acted.',
    h('div', { class: 'actions' }, btn('a-refresh', 'Refresh', null, () => loadAudit(auditOffset))), els.auditBody));
}
function maybeLoadAudit() { if (!auditBusy && running() && (auditState === 'idle' || Date.now() - auditAt > 15000)) loadAudit(auditOffset); }
async function loadAudit(offset) {
  if (auditBusy) return;
  auditBusy = true; auditState = 'loading'; auditAt = Date.now(); drawAudit();
  try {
    const r = await runCmd('audit', { offset, limit: AUDIT_PAGE });
    audit = { entries: (Array.isArray(r.entries) ? r.entries : []).filter(isObj).map((e) => ({ at: numOr(e.at), action: str(e.action, 40), detail: e.detail })),
      total: int0(r.total), offset };
    auditOffset = offset; auditState = 'ok';
  } catch (e) { auditState = 'error'; auditErr = e.message; }
  auditBusy = false; auditAt = Date.now(); drawAudit();
}
/* An audit detail is the service's JSON, but its strings (channel names, sender names, search
 * text) can be mesh-sourced: every key and value is shown as bounded text, never markup. */
function detailVal(v) {
  if (v === null || v === undefined) return '—';
  if (typeof v === 'boolean') return v ? 'yes' : 'no';
  if (typeof v === 'number') return isFinite(v) ? v.toLocaleString() : '—';
  if (typeof v === 'string') return str(v, 200);
  try { return str(JSON.stringify(v), 200); } catch (_) { return '—'; }
}
function detailNodes(d) {
  if (!isObj(d)) return d == null ? h('span', { class: 'muted', text: '—' }) : h('bdi', { text: detailVal(d) });
  const ents = Object.entries(d).slice(0, 16);
  if (!ents.length) return h('span', { class: 'muted', text: '—' });
  return h('dl', { class: 'kv' }, ents.map(([k, v]) => [h('dt', { text: str(k, 40) }), h('dd', null, h('bdi', { text: detailVal(v) }))]));
}
function drawAudit() {
  if (!els.auditBody || !changed('audit', [auditState, auditErr, audit && audit.offset, audit && audit.total, auditAt, minute(), running()])) return;
  const out = [];
  if (auditState === 'error') out.push(note('bad', 'Couldn’t load the audit log', auditErr, h('div', { class: 'actions' }, btn('a-retry', 'Try again', null, () => loadAudit(auditOffset)))));
  if (!audit) out.push(auditState === 'loading' ? h('p', { class: 'muted loading-block', role: 'status', text: 'Loading the audit log…' })
    : auditState !== 'error' && empty('The audit log appears once the Channel Archive service is running', null));
  else if (!audit.entries.length) out.push(empty('Nothing recorded yet', 'Opting in a channel, exports and deletions are recorded here.'));
  else {
    const a = audit, to = a.offset + a.entries.length;
    const pg = (where) => a.total > AUDIT_PAGE && h('div', { class: 'pager ' + where }, h('p', { class: 'small muted', text: fmtN(a.offset + 1) + '–' + fmtN(to) + ' of ' + fmtN(a.total) }),
      h('div', { class: 'actions' }, btn('ap-' + where, 'Newer', null, () => loadAudit(Math.max(0, a.offset - AUDIT_PAGE)), a.offset <= 0 || auditBusy),
        btn('an-' + where, 'Older', null, () => loadAudit(a.offset + AUDIT_PAGE), to >= a.total || auditBusy)));
    /* Server-paged, newest first: sorting one page would mislead, so the columns are not sortable. */
    out.push(pg('top'), h('div', { class: 'table-wrap' }, h('table', { class: 'grid audit' },
      h('caption', { class: 'sr', text: 'Audit log, newest first' }),
      h('thead', null, h('tr', null, h('th', { scope: 'col', 'data-sort': 'none', text: 'When' }), h('th', { scope: 'col', 'data-sort': 'none', text: 'Action' }), h('th', { scope: 'col', 'data-sort': 'none', text: 'Details' }))),
      h('tbody', null, a.entries.map((e) => h('tr', null,
        h('td', { class: 'nowrap', 'data-label': 'When' }, h('time', { datetime: tsMs(e.at) ? new Date(tsMs(e.at)).toISOString() : null, text: when(e.at) || '—' })),
        h('td', { class: 'strong', 'data-label': 'Action', text: AUDIT_ACTIONS[e.action] || e.action || '—' }),
        h('td', { 'data-label': 'Details' }, detailNodes(e.detail))))))), pg('bottom'));
  }
  els.auditBody.setAttribute('aria-busy', String(auditState === 'loading'));
  els.auditBody.classList.toggle('busy', auditState === 'loading' && !!audit);
  rebuildKeep(els.auditBody, out);
}

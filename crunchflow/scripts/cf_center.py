#!/usr/bin/env python3
"""cf_center.py - the CrunchFlow Storyboard.

One self-contained HTML page that tells the story of a run: an idea moving down
a vertical build journey through the Analyst, three competing Architects, the
Judge, a human approval gate, the Planner, a test-first Developer and an
adversarial QA - with every governance intercept landing inline, between the
stages where it actually happened.

Three modes, one renderer:

    python cf_center.py                 # write storyboard.html and stop
    python cf_center.py --serve         # same page, served live on 127.0.0.1
    python cf_center.py --launch        # serve it AND open a real browser at it
    python cf_center.py --demo          # replay the worked example

The page embeds the whole event model AND every replay frame at generation
time, so a written file works from file:// with no server and still replays the
run it recorded. When a server is running the page takes a server-sent event
stream instead, falling back to the delta poll if the stream will not hold.

Replay is not a second implementation of the storyboard. cf_events.frames()
returns the board after every single event, and replay indexes into exactly the
frames the live view already passed through - so the recording and the live
view cannot tell different stories.

**This is a reader.** It opens state.json, audit.jsonl and the context indices,
and opens nothing for writing. It cannot approve a spec, move a stage, or widen
a scope; the server binds 127.0.0.1 only and serves five read-only GET routes
and nothing else - no POST, no PUT, no DELETE, and no file from the project
directory. The page proves governance - it is not part of it, and it must never
become a way round it.

Zero dependencies: stdlib only, no CDN, no fonts fetched, no telemetry.
"""
import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cf_common  # noqa: E402  (sys.path must be set before this import)
import cf_events  # noqa: E402  (sys.path must be set before this import)
import cf_ui  # noqa: E402  (sys.path must be set before this import)

DEFAULT_OUT = "storyboard.html"
DEFAULT_PORT = 8787
PID_BASENAME = "command-center.pid"
POLL_SECONDS = 1.0
HEARTBEAT_SECONDS = 15
POLL_VIEWER_SECONDS = 3.0   # a polling page (no stream) counts as open this long

# The page below is a renderer. Every number on it was derived in
# cf_events.py under test; nothing here recomputes a fact, so the page
# cannot disagree with the recording it is drawing.
STORY_CSS = """
/* the masthead */
.top{
  position:sticky;top:0;z-index:20;
  display:grid;grid-template-columns:auto minmax(0,1fr) auto;
  grid-template-areas:"brand idea meta";
  align-items:center;gap:var(--s-2) var(--s-4);
  padding:12px var(--gutter);border-bottom:1px solid var(--border);
  background:rgba(14,15,18,.88);
  backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);
}
.brand{grid-area:brand;font-size:var(--f-3);font-weight:700;letter-spacing:-.02em}
.brand b{color:var(--live);font-weight:700}
.idea{
  grid-area:idea;color:var(--muted);font-size:var(--f-2);min-width:0;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
}
.meta{grid-area:meta;display:flex;align-items:center;gap:var(--s-3);flex:none}
.clock{font-family:var(--mono);font-size:var(--f-2);color:var(--muted)}
.conn{display:flex;align-items:center;gap:7px;font-size:var(--f-1);color:var(--muted)}
.conn i{width:7px;height:7px;border-radius:50%;background:var(--muted);flex:none}
.conn[data-mode=live] i{background:var(--ok);animation:ping 2.4s ease-out infinite}
.conn[data-mode=replay] i{background:var(--live)}
@keyframes ping{
  0%{box-shadow:0 0 0 0 rgba(63,185,80,.5)}
  70%{box-shadow:0 0 0 7px rgba(63,185,80,0)}
  100%{box-shadow:0 0 0 0 rgba(63,185,80,0)}
}
button.ghost{
  background:var(--surface-2);color:var(--text);border:1px solid var(--border);
  border-radius:var(--r-pill);padding:6px 14px;font:inherit;font-size:var(--f-1);
  font-weight:600;cursor:pointer;white-space:nowrap;
  transition:border-color var(--t-fast),color var(--t-fast),background var(--t-fast);
}
button.ghost:hover{border-color:var(--live);color:var(--live)}
button.ghost[aria-pressed=true]{border-color:var(--live);color:var(--live)}

main{
  display:grid;grid-template-columns:minmax(0,1fr) minmax(230px,300px);
  gap:var(--s-6);padding:var(--s-6) var(--gutter) var(--s-7);align-items:start;
}

/* the activity rail */
.rail{position:sticky;top:calc(var(--top-h,58px) + var(--s-4));min-width:0}
.rail ol{
  list-style:none;margin:var(--s-3) 0 0;padding:0;min-height:60px;
  max-height:calc(100vh - var(--top-h,58px) - var(--foot-h,150px) - 80px);
  overflow:auto;
}
.rail li{
  display:grid;grid-template-columns:42px 7px minmax(0,1fr);gap:9px;
  align-items:baseline;padding:4px 0;font-size:var(--f-2);
  animation:slide var(--t-fast) var(--ease) both;
}
@keyframes slide{from{opacity:0}to{opacity:1}}
.rail .tm{font-family:var(--mono);font-size:var(--f-1);color:var(--muted)}
.rail .dot{width:7px;height:7px;border-radius:50%;background:var(--muted);
  transform:translateY(3px)}
.rail li[data-sev=ok] .dot{background:var(--ok)}
.rail li[data-sev=warn] .dot{background:var(--warn)}
.rail li[data-sev=deny] .dot,.rail li[data-sev=critical] .dot{background:var(--danger)}
.rail .tx{color:var(--text);opacity:.85;overflow:hidden;text-overflow:ellipsis}
.rail li[data-sev=deny] .tx{color:#FFB3A6;opacity:1}
.empty{
  margin:var(--s-3) 0 0;border:1px dashed var(--border);border-radius:var(--r-sm);
  padding:var(--s-4);color:var(--muted);font-size:var(--f-2);line-height:1.5;
}

/* the foot: how long each stage took, and what the run produced */
footer{
  position:sticky;bottom:0;border-top:1px solid var(--border);
  padding:var(--s-4) var(--gutter);background:rgba(14,15,18,.92);
  backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);
}
.timeline{display:flex;gap:2px;height:6px;border-radius:var(--r-pill);
  overflow:hidden;background:var(--surface-2)}
.timeline span{
  min-width:3px;background:var(--border);cursor:pointer;
  transition:flex-grow var(--t-slow) var(--ease),background var(--t-fast) var(--ease);
}
.timeline span:hover{background:var(--live)}
.tl-labels{display:flex;gap:var(--s-2) var(--s-4);margin-top:9px;
  font-size:var(--f-1);color:var(--muted);flex-wrap:wrap}
.tl-labels b{color:var(--text);font-weight:500;font-family:var(--mono)}

/* the intelligence deck sits under the spine, in the spine's column */
.intel-wrap{grid-column:1;min-width:0;margin-top:var(--s-6)}
.intel-wrap[data-replay=true] .intel{opacity:.4}

/* replay transport */
.transport{display:flex;align-items:center;gap:var(--s-2);margin-top:var(--s-4);
  flex-wrap:wrap}
.transport input[type=range]{flex:1 1 160px;min-width:110px;accent-color:var(--live);
  height:4px}
.transport .at{font-family:var(--mono);font-size:var(--f-1);color:var(--muted);
  min-width:58px}
.follow{
  position:fixed;left:50%;transform:translateX(-50%);
  bottom:calc(var(--foot-h,150px) + var(--s-4));z-index:30;
  animation:reveal var(--t-fast) var(--ease) both;
}

@media (max-width:980px){
  main{grid-template-columns:minmax(0,1fr);gap:var(--s-5);
       padding:var(--s-5) var(--gutter) var(--s-6)}
  .rail{position:static;order:2}
  .rail ol{max-height:300px}
  .intel-wrap{grid-column:auto;order:1;margin-top:0}
}
@media (max-width:720px){
  .top{grid-template-columns:minmax(0,1fr) auto;
       grid-template-areas:"brand meta" "idea idea"}
  footer{position:static}
  .follow{bottom:var(--s-4)}
}
"""

STORY_JS = """
/* The page is a renderer and nothing more. Every number it shows was derived
   in cf_events.py, under test; nothing is computed here that could disagree
   with the recording. Replay indexes into the very frames the live view passed
   through, so the two cannot tell different stories. */

const M = JSON.parse(document.getElementById('model').textContent);
const LIVE = __LIVE__;
const DEMO = __DEMO__;

let events = M.events || [];
let frames = M.frames || [];
let board = M.storyboard;
let at = null;               /* null = showing live/latest; else a frame index */
let playing = false, speed = 1, ticker = null, following = true;

const $ = id => document.getElementById(id);
const el = (tag, cls) => { const n = document.createElement(tag);
                           if (cls) n.className = cls; return n; };
const ICON = {
  check: 'M20 6 9 17l-5-5',
  pause: 'M8 4v16M16 4v16',
  deny: 'M12 3a9 9 0 100 18 9 9 0 000-18zM6 6l12 12'
};
function svg(path) {
  return '<svg viewBox="0 0 24 24"><path d="' + path + '"/></svg>';
}
function clock(sec) {
  if (sec === null || sec === undefined) return '--:--';
  const m = Math.floor(sec / 60), s = sec % 60;
  return String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0');
}
function hhmm(ts) { return ts ? String(ts).slice(11, 16) : ''; }
function txt(node, value) { if (node.textContent !== value) node.textContent = value; }

/* A slot with no source renders as an em dash that says why, never a number. */
function slotValue(v) {
  if (v === null || v === undefined || v === '') {
    return '<span class="unmeasured" title="not measured - nothing recorded this">--</span>';
  }
  return String(v).replace(/&/g, '&amp;').replace(/</g, '&lt;');
}

/* ── counters that climb rather than jump ──────────────────────────── */
const counters = new Map();
function setNumber(node, target) {
  const to = Number(target) || 0;
  const from = counters.get(node) || 0;
  if (from === to) { txt(node, String(to)); return; }
  counters.set(node, to);
  const started = performance.now(), span = 600;
  (function step(now) {
    const p = Math.min(1, (now - started) / span);
    const eased = 1 - Math.pow(1 - p, 3);
    txt(node, String(Math.round(from + (to - from) * eased)));
    if (p < 1) requestAnimationFrame(step);
  })(performance.now());
}

/* ── keyed reconciler: a card already on screen is never re-mounted ── */
const nodes = new Map();
function reconcile(parent, desired) {
  let cursor = parent.firstElementChild;
  const seen = new Set();
  for (const item of desired) {
    seen.add(item.key);
    let node = nodes.get(item.key);
    if (!node) { node = item.make(); nodes.set(item.key, node); }
    item.update(node);
    if (cursor !== node) parent.insertBefore(node, cursor);
    else cursor = cursor.nextElementSibling;
  }
  for (const [key, node] of Array.from(nodes)) {
    if (!seen.has(key)) { node.remove(); nodes.delete(key); counters.delete(node); }
  }
}

/* ── stage cards ───────────────────────────────────────────────────── */
const TONE = { running: 'running', complete: 'complete', blocked: 'blocked',
               failed: 'failed', waiting: '' };
const LABEL = { running: 'running', complete: 'done', blocked: 'waiting on you',
                failed: 'failed', waiting: '' };
const GLYPH = { speed: '⚡', simplicity: '🎯', scalability: '🌍' };

function makeStage() {
  const wrap = el('section', 'stage');
  wrap.innerHTML =
    '<div class="node"><div class="ring"></div><svg viewBox="0 0 24 24">' +
      '<path d="' + ICON.check + '"/></svg></div>' +
    '<div class="card">' +
      '<div class="hd"><h3></h3><span class="role"></span>' +
        '<span class="right"><span class="dur"></span>' +
        '<span class="pill"></span></span></div>' +
      '<div class="body"></div>' +
    '</div>';
  return wrap;
}

function updateStage(node, card) {
  node.dataset.state = card.state;
  node.querySelector('h3').textContent = card.label;
  node.querySelector('.role').textContent = card.role;

  const pill = node.querySelector('.pill');
  const label = LABEL[card.state] || '';
  pill.hidden = !label;
  pill.dataset.tone = TONE[card.state] || '';
  txt(pill, label);

  const span = (board.clock.spans || []).find(s => s.stage === card.id);
  txt(node.querySelector('.dur'),
      span && span.seconds ? clock(span.seconds) : '');

  const body = node.querySelector('.body');
  const filled = card.slots.filter(s => s.v !== null && s.v !== undefined);
  let html = '';
  if (filled.length) {
    html += '<div class="slots">' + card.slots.map(s =>
      '<div class="slot"><div class="k">' + s.k + '</div><div class="v' +
      (s.mono ? ' mono' : '') + '"' +
      (s.hint ? ' title="' + s.hint + '"' : '') + '>' +
      slotValue(s.v) + '</div></div>').join('') + '</div>';
  }
  if (card.id === 'architects' && card.lenses) {
    const settled = card.lenses.some(l => l.winner);
    html += '<div class="lenses">' + card.lenses.map(l =>
      '<div class="lens" data-winner="' + !!l.winner + '" data-dim="' +
      (settled && !l.winner) + '"><div class="n">' + GLYPH[l.lens] + ' ' +
      l.lens + (l.winner ? ' <span class="star">*</span>' : '') + '</div>' +
      '<div class="s">' + (l.saved ? (l.lines ? l.lines + ' lines' : 'delivered')
                                   : (card.state === 'running' ? 'competing'
                                                               : 'not started')) +
      '</div></div>').join('') + '</div>';
  }
  if (card.id === 'judge' && card.merged) {
    html += '<div class="note">Merged in: ' + slotValue(card.merged) + '</div>';
  }
  if (card.id === 'awaiting_approval') {
    const sha = card.slots.find(s => s.k === 'Spec sha256');
    if (sha && sha.v) {
      html += '<div class="note">Approval is bound to these bytes. Change the ' +
              'spec by one byte and every code write is denied until a human ' +
              're-approves.</div>';
    } else if (card.state === 'blocked') {
      html += '<div class="note">Nothing builds until a human reads the spec ' +
              'and approves it.</div>';
    }
  }
  if (body.innerHTML !== html) body.innerHTML = html;
}

/* ── governance moments ────────────────────────────────────────────── */
function makeMoment() {
  const node = el('div', 'moment');
  node.innerHTML = '<div class="mnode"></div><h4></h4><ul></ul>';
  return node;
}
function updateMoment(node, moment) {
  const onlyGrants = moment.denied === 0 && moment.granted > 0;
  node.dataset.tone = onlyGrants ? 'warn' : 'deny';
  node.querySelector('.mnode').textContent = onlyGrants ? '!' : '⛔';
  txt(node.querySelector('h4'), moment.headline);
  const html = moment.entries.map(e =>
    '<li data-ev="' + e.event + '"><span class="verb">' +
    (e.event === 'REQUEST_FILE' ? 'GRANTED' : 'DENIED') + '</span>' +
    '<span class="tgt">' + slotValue(e.target) + '</span>' +
    (e.reason ? '<span class="why">' + slotValue(e.reason) + '</span>' : '') +
    '</li>').join('');
  const list = node.querySelector('ul');
  if (list.innerHTML !== html) list.innerHTML = html;
}

/* ── the spine: stages, with each stage's moments beneath it ───────── */
function renderSpine() {
  const desired = [];
  for (const card of board.stages) {
    desired.push({ key: 'stage:' + card.id, make: makeStage,
                   update: node => updateStage(node, card) });
    for (const moment of board.moments) {
      if (moment.stage !== card.id) continue;
      desired.push({ key: 'moment:' + moment.seq, make: makeMoment,
                     update: node => updateMoment(node, moment) });
    }
  }
  reconcile($('spine'), desired);
}

/* ── the activity rail ─────────────────────────────────────────────── */
let railShown = 0;
function renderRail(visible) {
  const list = $('rail');
  if (visible.length < railShown) { list.innerHTML = ''; railShown = 0; }
  for (let i = railShown; i < visible.length; i++) {
    const e = visible[i];
    const li = el('li');
    li.dataset.sev = e.severity;
    li.innerHTML = '<span class="tm">' + hhmm(e.ts) + '</span>' +
                   '<span class="dot"></span><span class="tx">' +
                   slotValue(e.title + (e.target ? ' · ' + e.target : '')) +
                   '</span>';
    list.appendChild(li);
  }
  railShown = visible.length;
  $('rail-empty').hidden = visible.length > 0;
  list.scrollTop = list.scrollHeight;
}

/* ── foot ──────────────────────────────────────────────────────────── */
const GROWTH = [
  ['requirements', 'Requirements'], ['criteria', 'Criteria'],
  ['tasks_done', 'Tasks'], ['files', 'Files'],
  ['tests', 'Tests'], ['denials', 'Denied']
];
function renderFoot() {
  const spans = board.clock.spans || [];
  const bar = $('timeline');
  if (bar.children.length !== spans.length) {
    bar.innerHTML = spans.map(() => '<span></span>').join('');
  }
  const total = spans.reduce((a, s) => a + s.seconds, 0) || 1;
  spans.forEach((s, i) => {
    const cell = bar.children[i];
    /* A stage that took under a second still happened, and a viewer
       should see it in the journey; it gets a sliver rather than nothing. */
    cell.style.flexGrow = String(Math.max(s.seconds, total / 40));
    cell.title = s.stage + ' - ' + clock(s.seconds);
    cell.onclick = () => jumpTo(s.stage);
  });
  $('tl-labels').innerHTML = spans.map(s =>
    '<span><b>' + clock(s.seconds) + '</b> ' + s.stage + '</span>').join('');
  $('tl-labels').title = 'measured from the audit trail timestamps';

  const strip = $('growth');
  if (!strip.children.length) {
    strip.innerHTML = GROWTH.map(([k, l]) =>
      '<div><span class="n" data-k="' + k + '">0</span>' +
      '<span class="l">' + l + '</span></div>').join('');
  }
  for (const [key] of GROWTH) {
    const node = strip.querySelector('[data-k="' + key + '"]');
    const value = board.growth[key];
    if (value === null || value === undefined) txt(node, '--');
    else setNumber(node, value);
  }
}

function renderHeader() {
  txt($('idea'), board.run.idea ? '"' + board.run.idea + '"' : '');
  txt($('clock'), clock(board.clock.elapsed));
  const conn = $('conn');
  const mode = at !== null ? 'replay' : (LIVE ? 'live' : 'recording');
  conn.dataset.mode = mode;
  txt(conn.querySelector('span'),
      mode === 'replay' ? 'replay' : (mode === 'live' ? 'live' : 'recorded run'));
}

/* -- run intelligence ------------------------------------------------------
   Six panels over the branches of the model the spine has no room for:
   twin.affinity, arena, governance, timeline and resources. Every value is
   read straight off the model. The only arithmetic here is presentational -
   a bar width, a shading level - never a fact, so these panels cannot tell a
   different story from the journey above them. */

function esc(v) {
  return String(v === null || v === undefined ? '' : v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
function panel(title, why, body, opts) {
  const o = opts || {};
  return '<section class="panel' + (o.wide ? ' panel--wide' : '') + '">' +
    '<h3><span>' + esc(title) + '</span>' + (o.pill || '') + '</h3>' +
    (why ? '<p class="why">' + esc(why) + '</p>' : '') + body + '</section>';
}
function slots(rows) {
  return '<div class="slots">' + rows.map(function (r) {
    return '<div class="slot"><div class="k">' + esc(r[0]) + '</div>' +
      '<div class="v mono"' + (r[2] ? ' title="' + esc(r[2]) + '"' : '') +
      '>' + slotValue(r[1]) + '</div></div>';
  }).join('') + '</div>';
}
function count(v) {
  return (v === null || v === undefined) ? null : Number(v).toLocaleString();
}
function pill(text, tone) {
  return '<span class="pill" data-tone="' + tone + '">' + esc(text) + '</span>';
}
function meter(share, tone) {
  return '<span class="meter"' + (tone ? ' data-tone="' + tone + '"' : '') +
    '><i style="width:' + Math.max(2, Math.round(share * 100)) + '%"></i></span>';
}

/* 1 - task affinity: the cost of the plan's shape, as a task x task matrix */
function panelAffinity() {
  const a = (M.twin && M.twin.affinity) || {};
  const pairs = a.overlapping_pairs || [];
  const groups = a.identical_scopes || [];
  const measured = pairs.length > 0 || groups.length > 0 ||
                   a.task_pairs !== undefined;

  const ids = [];
  pairs.forEach(function (p) {
    (p.tasks || []).forEach(function (t) {
      if (ids.indexOf(t) < 0) ids.push(t);
    });
  });
  groups.forEach(function (g) {
    g.forEach(function (t) { if (ids.indexOf(t) < 0) ids.push(t); });
  });
  ids.sort();

  const sharedBy = {}, identical = {};
  pairs.forEach(function (p) {
    sharedBy[p.tasks[0] + '|' + p.tasks[1]] = (p.files || []).length;
  });
  groups.forEach(function (g) {
    for (let i = 0; i < g.length; i++) {
      for (let j = i + 1; j < g.length; j++) identical[g[i] + '|' + g[j]] = true;
    }
  });
  const key = function (x, y) { return x < y ? x + '|' + y : y + '|' + x; };

  const ratio = (a.overlap_ratio === null || a.overlap_ratio === undefined)
    ? null : Math.round(a.overlap_ratio * 100) + '%';
  let body = slots([
    ['Overlap', ratio, 'share of task pairs that share at least one file'],
    ['Task pairs', count(a.task_pairs)],
    ['Identical scopes', measured ? groups.length : null]
  ]);

  if (ids.length > 1) {
    const cols = 'auto repeat(' + ids.length + ',minmax(26px,1fr))';
    let cells = '<div class="hd"></div>' +
      ids.map(function (i) { return '<div class="hd">' + esc(i) + '</div>'; }).join('');
    ids.forEach(function (row) {
      cells += '<div class="hd">' + esc(row) + '</div>';
      ids.forEach(function (col) {
        if (row === col) { cells += '<div class="self">/</div>'; return; }
        const k = key(row, col);
        const n = sharedBy[k] || 0;
        const level = identical[k] ? 3 : (n >= 2 ? 2 : (n === 1 ? 1 : 0));
        const title = n
          ? row + ' and ' + col + ' share ' + n + ' file' + (n === 1 ? '' : 's') +
            (identical[k] ? ' - identical scopes' : '')
          : row + ' and ' + col + ' share no files';
        cells += '<div data-level="' + level + '" title="' + esc(title) + '">' +
          (n || '.') + '</div>';
      });
    });
    body += '<div class="matrix" style="grid-template-columns:' + cols + '">' +
      cells + '</div>';

    /* task_pairs is n(n-1)/2, so it names how many tasks the plan had. A task
       that overlaps nothing never appears in a pair and cannot be drawn here,
       so say how many are missing rather than imply the matrix is all of them. */
    const total = (1 + Math.sqrt(1 + 8 * (a.task_pairs || 0))) / 2;
    const absent = Number.isInteger(total) ? total - ids.length : 0;
    if (absent > 0) {
      body += '<p class="why">' + absent + ' task' + (absent === 1 ? '' : 's') +
        ' share no files with any other and are not drawn.</p>';
    }
  }
  if (groups.length) {
    body += '<ul class="checks">' + groups.map(function (g) {
      return '<li><span class="mk">!</span><span>' + esc(g.join(' and ')) +
        ' have the same allowed-files list - usually one task written twice.' +
        '</span></li>';
    }).join('') + '</ul>';
  }
  const tone = groups.length ? 'failed' : (pairs.length ? 'blocked' : 'complete');
  const label = groups.length ? 'identical scopes'
                              : (pairs.length ? 'overlapping' : 'disjoint');
  return panel('Task affinity',
    'Two tasks sharing a mutable file are two developer contexts reading it ' +
    'cold. Measured, never enforced.',
    body, { pill: measured ? pill(label, tone) : '' });
}

/* 2 - the spec score, split into the half measured and the half judged */
function panelLint() {
  const a = M.arena || {};
  const measured = a.measured_score, max = a.measured_max;
  const failed = a.failed_checks || [];
  let body = slots([
    ['Spec score', (a.spec_score === null || a.spec_score === undefined)
      ? null : a.spec_score + '/10'],
    ['Measured', (measured === null || measured === undefined ||
      max === null || max === undefined) ? null : measured + '/' + max,
      'decided mechanically by cf_lint.py'],
    ['Judged', count(a.judged_points), 'awarded by the Judge']
  ]);

  if (measured !== null && measured !== undefined && max) {
    const judged = a.judged_points || 0;
    const rest = Math.max(0, 10 - measured - judged);
    body += '<div class="bar">' +
      '<span data-tone="ok" style="flex:' + measured + '"></span>' +
      '<span data-tone="live" style="flex:' + judged + '"></span>' +
      (rest ? '<span style="flex:' + rest + '"></span>' : '') + '</div>' +
      '<div class="legend">' +
      '<span><i data-tone="ok"></i><b>' + measured + '</b>measured</span>' +
      '<span><i data-tone="live"></i><b>' + judged + '</b>judged</span>' +
      (rest ? '<span><i></i><b>' + rest + '</b>not awarded</span>' : '') +
      '</div>';
  }
  if (failed.length) {
    body += '<ul class="checks">' + failed.map(function (c) {
      return '<li><span class="mk">x</span><span>' + esc(c) + '</span></li>';
    }).join('') + '</ul>';
  } else if (max) {
    body += '<ul class="checks" data-tone="ok"><li><span class="mk">+</span>' +
      '<span>All ' + max + ' measured checks passed.</span></li></ul>';
  }
  if (a.traceability) {
    const ok = a.traceability === 'pass';
    body += '<div class="status" data-tone="' + (ok ? 'ok' : 'warn') +
      '"><i></i><span>Traceability <b>' + esc(a.traceability) +
      '</b></span></div>';
  }
  return panel('Spec lint', 'Six of the ten points are decided by a script. ' +
    'The Judge may not award one of them.', body,
    { pill: failed.length ? pill(failed.length + ' failed', 'failed') : '' });
}

/* 3 - every gate decision, and which actor it was made against */
function panelGate() {
  const g = M.governance || {};
  const seen = (g.events || []).length > 0;
  const allowed = g.allowed || 0, denied = g.denied || 0;
  const grants = g.grants || 0, hatch = g.escape_hatch || 0;
  const total = allowed + denied + grants + hatch;

  let body = slots([
    ['Allowed', seen ? count(allowed) : null],
    ['Denied', seen ? count(denied) : null],
    ['Grants', seen ? count(grants) : null],
    ['Escape hatch', seen ? count(hatch) : null,
     'edits outside a run - permitted, but logged']
  ]);
  if (total) {
    body += '<div class="bar">' +
      '<span data-tone="ok" style="flex:' + allowed + '"></span>' +
      '<span data-tone="danger" style="flex:' + denied + '"></span>' +
      '<span data-tone="warn" style="flex:' + (grants + hatch) + '"></span>' +
      '</div><div class="legend">' +
      '<span><i data-tone="ok"></i><b>' + allowed + '</b>allowed</span>' +
      '<span><i data-tone="danger"></i><b>' + denied + '</b>denied</span>' +
      '<span><i data-tone="warn"></i><b>' + (grants + hatch) +
      '</b>exceptions</span></div>';
  }

  /* Where the gate actually bound. The hook logs itself as the actor on every
     decision, so grouping by actor collapses the whole run into one row - the
     stage is what names who was acting. QA reaching for src/ is the design
     working; a developer doing it means the task was cut wrong. */
  const byStage = {};
  (g.events || []).forEach(function (e) {
    const where = e.stage || 'idle';
    const row = byStage[where] ||
                (byStage[where] = { denied: 0, other: 0, actors: {} });
    if (e.event === 'BLOCKED') row.denied++; else row.other++;
    row.actors[(e.actor || 'system').split('(')[0]] = true;
  });
  const stages = Object.keys(byStage).sort(function (x, y) {
    return byStage[y].denied - byStage[x].denied;
  });
  if (stages.length) {
    body += '<div class="scroller"><table><thead><tr><th>Stage</th>' +
      '<th>Denied</th><th>Other</th></tr></thead><tbody>' +
      stages.map(function (where) {
        const row = byStage[where];
        return '<tr title="' + esc(Object.keys(row.actors).sort().join(', ')) +
          '"><td><code>' + esc(where) + '</code></td><td class="mono">' +
          row.denied + '</td><td class="mono">' + row.other + '</td></tr>';
      }).join('') + '</tbody></table></div>';
  }
  return panel('Gate decisions',
    'Every write the hook judged, and the stage it was judged in.', body,
    { pill: seen ? pill(denied + ' denied', denied ? 'failed' : 'complete') : '' });
}

/* 4 - whether the referee itself stayed up */
function panelGateHealth() {
  const g = M.governance || {};
  const errors = g.gate_errors;
  const seen = (g.events || []).length > 0 || errors !== undefined;
  const failed = (errors || 0) > 0;

  let body = slots([
    ['Gate errors', seen ? count(errors || 0) : null,
     'the hook could not judge, and denied rather than shrugging'],
    ['Escape hatch', seen ? count(g.escape_hatch || 0) : null]
  ]);
  body += '<div class="status" data-tone="' + (failed ? 'danger' : 'ok') +
    '"><i></i><span>' + (failed
      ? 'The referee failed <b>' + errors + '</b> time' +
        (errors === 1 ? '' : 's') +
        ' and denied rather than allowing an unevaluated write.'
      : 'The referee judged every call it was given.') + '</span></div>';

  const rows = (g.events || []).filter(function (e) {
    return e.event === 'GATE_ERROR';
  });
  if (rows.length) {
    body += '<ul class="checks">' + rows.map(function (e) {
      return '<li><span class="mk">!</span><span class="mono">' +
        esc(e.detail || e.title) + '</span></li>';
    }).join('') + '</ul>';
  }
  return panel('Gate reliability',
    'A gate that cannot judge denies and logs GATE_ERROR. Silence here is ' +
    'the good outcome.', body,
    { pill: seen ? pill(failed ? 'degraded' : 'healthy',
                        failed ? 'failed' : 'complete') : '' });
}

/* 5, 6, 8 - the stage profile: one row of measured facts per stage */
function panelStages() {
  const t = M.timeline || {};
  const spans = t.spans || [];
  if (!spans.length) {
    return panel('Stage profile', 'Durations from the audit trail; turns and ' +
      'tokens from transcript snapshots.',
      '<p class="why">No stage transition has been recorded yet.</p>',
      { wide: true });
  }
  const maxTurns = Math.max.apply(null, spans.map(function (s) {
    return s.turns || 0; })) || 1;
  const maxTokens = Math.max.apply(null, spans.map(function (s) {
    return s.tokens || 0; })) || 1;
  const rows = spans.map(function (s) {
    return '<tr><td><code>' + esc(s.stage) + '</code></td>' +
      '<td class="mono">' + clock(s.seconds) + '</td>' +
      '<td class="mono">' + slotValue((s.share === null || s.share === undefined)
        ? null : s.share + '%') + '</td>' +
      '<td class="mono">' + (s.visits || 1) + '</td>' +
      '<td class="mono">' + slotValue(count(s.turns)) +
        (s.turns ? meter(s.turns / maxTurns) : '') + '</td>' +
      '<td class="mono">' + slotValue(count(s.tokens)) +
        (s.tokens ? meter(s.tokens / maxTokens, 'warn') : '') + '</td></tr>';
  }).join('');
  const body = '<div class="scroller"><table><thead><tr><th>Stage</th>' +
    '<th>Duration</th><th>Share</th><th>Visits</th><th>Turns</th>' +
    '<th>Tokens</th></tr></thead><tbody>' + rows + '</tbody></table></div>' +
    (t.turns_measured ? '' : '<p class="why">Turns and tokens stay unmeasured ' +
      'until the Stop hook has written two usage snapshots.</p>');
  return panel('Stage profile',
    'Durations from the audit trail timestamps; turns and tokens from the ' +
    'harness transcript. Nothing in this table was reported by a model.',
    body, { wide: true,
            pill: pill(clock(t.total_seconds) + ' total', 'complete') });
}

/* 7 - what the run cost, per model */
function panelResources() {
  const r = M.resources || {};
  const models = r.models || [];
  let body = slots([
    ['Billed', r.measured ? count(r.billed) : null, 'input + output tokens'],
    ['Messages', r.measured ? count(r.messages) : null],
    ['From cache', (r.cache_share === null || r.cache_share === undefined)
      ? null : r.cache_share + '%',
     'share of prompt tokens served from cache - the only cache claim the ' +
     'transcript supports']
  ]);
  if (models.length) {
    body += '<div class="scroller"><table><thead><tr><th>Model</th>' +
      '<th>Msgs</th><th>In</th><th>Out</th><th>Cached</th></tr></thead>' +
      '<tbody>' + models.map(function (m) {
        return '<tr><td><code>' + esc(m.model) + '</code></td>' +
          '<td class="mono">' + count(m.messages) + '</td>' +
          '<td class="mono">' + count(m.input) + '</td>' +
          '<td class="mono">' + count(m.output) + '</td>' +
          '<td class="mono">' + count(m.cache_read) + '</td></tr>';
      }).join('') + '</tbody></table></div>';
  }
  return panel('Resource usage',
    'Summed from the harness transcript by the Stop hook, never estimated.',
    body, { pill: r.measured ? pill(models.length + ' model' +
      (models.length === 1 ? '' : 's'), 'complete') : '' });
}

function renderIntel() {
  const deck = $('intel');
  const html = panelAffinity() + panelLint() + panelGate() + panelGateHealth() +
               panelStages() + panelResources();
  if (deck.innerHTML !== html) deck.innerHTML = html;

  /* Replay walks the storyboard frames, and only those. These panels are
     whole-run figures, so during replay they would show the end of a story the
     spine has not reached - exactly the leak the frames exist to prevent. Dim
     them and say so, rather than letting them read as the moment on screen. */
  const wrap = $('intel-wrap');
  const replaying = at !== null;
  wrap.dataset.replay = String(replaying);
  txt($('intel-note'), replaying
    ? 'Final run figures - not part of the replay.'
    : 'Derived in cf_events.py. The deck renders those figures; it never ' +
      'recomputes one.');
}

function renderAll() {
  const upto = at !== null ? frames[at].seq : Infinity;
  renderHeader();
  renderSpine();
  renderRail(events.filter(e => e.seq <= upto));
  renderFoot();
  renderIntel();
  if (following) followActive();
}

/* ── auto-follow ───────────────────────────────────────────────────── */
function followActive() {
  const active = $('spine').querySelector('[data-state=running],[data-state=blocked]');
  if (!active) return;
  const box = active.getBoundingClientRect();
  if (box.top < 90 || box.bottom > window.innerHeight - 180) {
    active.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }
}
function jumpTo(stage) {
  const node = nodes.get('stage:' + stage);
  if (node) { following = false; $('follow').hidden = false;
              node.scrollIntoView({ behavior: 'smooth', block: 'center' }); }
}
window.addEventListener('wheel', () => {
  if (!following) return;
  following = false; $('follow').hidden = false;
}, { passive: true });
$('follow').addEventListener('click', () => {
  following = true; $('follow').hidden = true; followActive();
});

/* ── replay ────────────────────────────────────────────────────────── */
async function ensureFrames() {
  if (frames.length) return true;
  if (!LIVE) return false;
  try {
    const r = await fetch('api/frames', { cache: 'no-store' });
    if (!r.ok) return false;
    frames = await r.json();
    return frames.length > 0;
  } catch (_) { return false; }
}

async function enterReplay() {
  if (!(await ensureFrames())) return;
  pause();
  $('transport').hidden = false;
  $('scrub').max = String(frames.length - 1);
  seek(0);
  play();
}
function exitReplay() {
  pause();
  at = null;
  $('transport').hidden = true;
  $('replay').setAttribute('aria-pressed', 'false');
  board = M.storyboard;
  renderAll();
}
function seek(index) {
  at = Math.max(0, Math.min(frames.length - 1, index));
  board = frames[at].board;
  $('scrub').value = String(at);
  txt($('at'), (at + 1) + '/' + frames.length);
  $('replay').setAttribute('aria-pressed', 'true');
  renderAll();
}
function play() {
  if (at === null) return;
  playing = true;
  txt($('play'), 'Pause');
  clearInterval(ticker);
  ticker = setInterval(() => {
    if (at >= frames.length - 1) { pause(); return; }
    seek(at + 1);
  }, Math.max(60, 700 / speed));
}
function pause() {
  playing = false; clearInterval(ticker); ticker = null; txt($('play'), 'Play');
}

$('replay').addEventListener('click', () => {
  if (at === null) enterReplay(); else exitReplay();
});
$('play').addEventListener('click', () => { playing ? pause() : play(); });
$('scrub').addEventListener('input', e => { pause(); seek(Number(e.target.value)); });
document.querySelectorAll('[data-speed]').forEach(button => {
  button.addEventListener('click', () => {
    speed = Number(button.dataset.speed);
    document.querySelectorAll('[data-speed]').forEach(b =>
      b.setAttribute('aria-pressed', String(b === button)));
    if (playing) play();
  });
});
window.addEventListener('keydown', e => {
  if (at === null) return;
  if (e.key === ' ') { e.preventDefault(); playing ? pause() : play(); }
  if (e.key === 'ArrowRight') { pause(); seek(at + 1); }
  if (e.key === 'ArrowLeft') { pause(); seek(at - 1); }
});

/* ── live: a stream when the server offers one, polling when it does not ── */
/* The deck reads branches of the model the spine does not. A delta that
   refreshed only the storyboard would leave every panel frozen at the figures
   the page was loaded with, which is worse than not drawing them at all. */
const DECK_BRANCHES = ['governance', 'timeline', 'resources', 'twin', 'arena',
                       'graph'];

function ingest(next) {
  if (next.storyboard) M.storyboard = next.storyboard;
  for (const branch of DECK_BRANCHES) {
    if (next[branch]) M[branch] = next[branch];
  }
  if (next.events && next.events.length) {
    events = events.concat(next.events);
    M.events = events;
  }
  frames = [];                       /* the recording grew; refetch on replay */
  if (at === null) { board = M.storyboard; renderAll(); }
}

function poll() {
  const since = events.length ? events[events.length - 1].seq : 0;
  fetch('api/model?since=' + since, { cache: 'no-store' })
    .then(r => r.ok ? r.json() : null)
    .then(next => { if (next) ingest(next); })
    .catch(() => {});
}

function goLive() {
  if (!LIVE) return;
  let stream = null;
  try { stream = new EventSource('api/stream'); } catch (_) { stream = null; }
  if (!stream) { setInterval(poll, 1000); return; }
  stream.onmessage = message => {
    try { ingest(JSON.parse(message.data)); } catch (_) {}
  };
  stream.onerror = () => {
    /* A stream that will not hold is not worth retrying forever; the delta
       poll shows the same events a second later and never gives up. */
    stream.close();
    setInterval(poll, 1000);
  };
}

/* The masthead and the foot are sticky, so their real heights decide how tall
   the rail may be and where "Jump to live" sits. Measured, never guessed. */
function trackChrome() {
  const root = document.documentElement;
  const top = document.querySelector('.top');
  const foot = document.querySelector('footer');
  const set = () => {
    root.style.setProperty('--top-h', top.offsetHeight + 'px');
    root.style.setProperty('--foot-h', foot.offsetHeight + 'px');
  };
  set();
  if (window.ResizeObserver) {
    const watch = new ResizeObserver(set);
    watch.observe(top);
    watch.observe(foot);
  }
  window.addEventListener('resize', set, { passive: true });
}

trackChrome();
renderAll();
goLive();
if (DEMO) enterReplay();
"""

PAGE = ("""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CrunchFlow Storyboard</title>
<style>
"""
        + cf_ui.page_css() + cf_ui.JOURNEY_CSS + STORY_CSS
        + """
</style>
</head>
<body>

<header class="top">
  <div class="brand">Crunch<b>Flow</b></div>
  <div class="idea" id="idea"></div>
  <div class="meta">
    <div class="conn" id="conn"><i></i><span></span></div>
    <div class="clock" id="clock">--:--</div>
    <button class="ghost" id="replay" aria-pressed="false">Replay</button>
  </div>
</header>

<main>
  <section class="spine" id="spine"></section>
  <aside class="rail">
    <h2 class="eyebrow">Activity</h2>
    <ol id="rail"></ol>
    <p class="empty" id="rail-empty">Nothing yet. Every gate decision lands
      here the moment it is made.</p>
  </aside>
  <section class="intel-wrap" id="intel-wrap">
    <div class="intel-head">
      <h2 class="eyebrow">Run intelligence</h2>
      <p class="intel-note" id="intel-note">Derived in cf_events.py. The deck
        renders those figures; it never recomputes one.</p>
    </div>
    <div class="intel" id="intel"></div>
  </section>
</main>

<button class="ghost follow" id="follow" hidden>Jump to live</button>

<footer>
  <div class="timeline" id="timeline"></div>
  <div class="tl-labels" id="tl-labels"></div>
  <div class="growth" id="growth"></div>
  <div class="transport" id="transport" hidden>
    <button class="ghost" id="play">Play</button>
    <input type="range" id="scrub" min="0" max="0" value="0" aria-label="Replay position">
    <span class="at" id="at"></span>
    <button class="ghost" data-speed="1" aria-pressed="true">1x</button>
    <button class="ghost" data-speed="4" aria-pressed="false">4x</button>
    <button class="ghost" data-speed="16" aria-pressed="false">16x</button>
  </div>
</footer>

<script id="model" type="application/json">__MODEL__</script>
<script>
"""
        + STORY_JS + """
</script>
</body>
</html>""")


def render(cwd=None, live=False, demo=False):
    """The page with the whole run embedded - model and every replay frame.

    Frames are embedded rather than fetched so the written file is a complete
    artefact: opened from file://, with no server anywhere, it still replays
    the run it recorded.
    """
    data = cf_events.model(cwd, with_frames=True)
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return (PAGE.replace("__MODEL__", payload)
                .replace("__LIVE__", "true" if live else "false")
                .replace("__DEMO__", "true" if demo else "false"))


def write(out=DEFAULT_OUT, cwd=None, live=False):
    path = os.path.join(cwd or os.getcwd(), out)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(render(cwd, live=live))
    return path


def make_server(address, handler):
    """The localhost server, with no name lookup in the way of listen().

    http.server's own server_bind() calls socket.getfqdn() on the bind address
    to fill in server_name, and TCPServer runs server_bind() BEFORE
    server_activate() calls listen(). On a host whose resolver is slow to
    reverse 127.0.0.1 - a CI runner with no entry for it, say - the port stays
    shut for the whole lookup and the dashboard looks like it never started.

    We never use server_name: the page is served from one route and the model
    from another, and neither builds an absolute URL. So we bind the socket
    and skip the question.
    """
    import socketserver
    from http.server import ThreadingHTTPServer

    class LocalServer(ThreadingHTTPServer):
        def server_bind(self):                # noqa: N802 - stdlib's spelling
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    return LocalServer(address, handler)


def serve(port=DEFAULT_PORT, cwd=None, open_browser_when_up=False,
          demo=False):
    """A read-only localhost server. GET routes only, no writes, no other paths.

    Deliberately not a static file server: it will not hand out anything from
    the project directory. `/` renders the page, `/api/model`, `/api/frames`
    and `/api/stream` carry the event model, and `/api/viewers` says how many
    tabs are watching - so a second command reuses the open tab instead of
    opening another. Bound to 127.0.0.1 so it is not reachable off the machine.
    """
    from http.server import BaseHTTPRequestHandler
    from urllib.parse import urlparse, parse_qs

    base = cwd or os.getcwd()
    # Who is watching: open streams, the last poll, and a probe generation that
    # makes every stream write at once, so a tab that has closed is found out
    # (a dead socket only says so when written to).
    watch = {"streams": 0, "last_poll": 0.0, "probe": 0, "lock": threading.Lock()}

    def viewers():
        for _ in range(2):                    # the first write to a closed tab can
            with watch["lock"]:               # still succeed; the second cannot
                watch["probe"] += 1
            time.sleep(POLL_SECONDS + 0.2)
        with watch["lock"]:
            polling = time.time() - watch["last_poll"] < POLL_VIEWER_SECONDS
            return watch["streams"] + (1 if polling else 0)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send(self, body, content_type):
            raw = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):                     # noqa: N802 - stdlib's spelling
            route = urlparse(self.path)
            if route.path in ("/", "/index.html"):
                self._send(render(base, live=True, demo=demo), "text/html")
            elif route.path == "/api/model":
                with watch["lock"]:
                    watch["last_poll"] = time.time()
                since = parse_qs(route.query).get("since", ["0"])[0]
                try:
                    since = int(since)
                except ValueError:
                    since = 0
                self._send(json.dumps(cf_events.model(base, since=since)),
                           "application/json")
            elif route.path == "/api/frames":
                self._send(json.dumps(cf_events.frames(base)),
                           "application/json")
            elif route.path == "/api/stream":
                with watch["lock"]:
                    watch["streams"] += 1
                try:
                    self._stream(base)
                finally:
                    with watch["lock"]:
                        watch["streams"] -= 1
            elif route.path == "/api/viewers":
                self._send(json.dumps({"viewers": viewers()}), "application/json")
            elif route.path == "/api/project":
                # Instant, unlike /api/viewers: lets a launcher tell this server
                # is someone else's run before reusing it (see launch()).
                self._send(json.dumps({"project": os.path.realpath(base)}),
                           "application/json")
            else:
                self.send_error(404)

        def _stream(self, base):
            """Server-sent events: one message per change to the audit trail.

            No Content-Length, so the response is delimited by the connection
            closing - which is what EventSource expects and why this handler
            must not be kept alive for a second request.

            The stream is an enhancement, never a requirement: a client whose
            stream will not hold falls back to the delta poll, which shows the
            same events a second later and never gives up.
            """
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            since, signature, quiet = 0, None, 0
            probed = watch["probe"]
            while True:
                current = _audit_signature(base)
                message = None
                if watch["probe"] != probed:
                    probed = watch["probe"]
                    message = ": ping\n\n"           # is this tab still there?
                if message is None and (current != signature or since == 0):
                    signature = current
                    data = cf_events.model(base, since=since)
                    if data["events"] or since == 0:
                        if data["events"]:
                            since = data["events"][-1]["seq"]
                        message = "data: %s\n\n" % json.dumps(data)
                elif quiet >= HEARTBEAT_SECONDS:
                    # A comment, not an event: it keeps an idle connection open
                    # without the client mistaking silence for a change.
                    message = ": keep-alive\n\n"
                if message:
                    quiet = 0
                    try:
                        self.wfile.write(message.encode("utf-8"))
                        self.wfile.flush()
                    except (OSError, ValueError):
                        return            # the tab closed; nothing to report
                else:
                    quiet += 1
                time.sleep(POLL_SECONDS)

        def log_message(self, *_args):
            pass                              # a dashboard should not spam a terminal

    server = make_server(("127.0.0.1", port), Handler)
    # ASCII only: a Windows console is cp1252 by default, and a dashboard that
    # crashes on its own startup banner is a poor advertisement for governance.
    print("CrunchFlow Command Center  ->  http://127.0.0.1:%d" % port)
    print("read-only; serves the event model and nothing else. Ctrl-C to stop.")
    if open_browser_when_up:
        # serve_forever() never returns, so the knock has to happen off this
        # thread. Daemon, so a Ctrl-C during the wait still exits at once.
        threading.Thread(target=lambda: wait_for_port(port) and open_browser(port),
                         daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")
    finally:
        server.server_close()
        try:                                  # drop the pidfile we are named in
            with open(pid_path(base), "r", encoding="utf-8") as f:
                mine = int(f.read().strip()) == os.getpid()
            if mine:
                os.remove(pid_path(base))
        except (OSError, ValueError):
            pass                              # not ours, or never there
    return 0


def demo_dir():
    """The worked example, if this is a clone rather than an installed plugin.

    examples/ sits beside the plugin, not inside it, so an installed copy has
    no demo to show and says so rather than failing obscurely.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.abspath(os.path.join(here, "..", "..", "examples",
                                        "expense-tracker"))
    return path if os.path.isdir(os.path.join(path, ".crunchflow")) else None


def _audit_signature(base):
    """A cheap "has anything happened" probe: the trail's size and mtime.

    The trail is append-only, so size alone almost suffices; mtime catches the
    archive-and-restart case where it gets shorter.
    """
    try:
        stat = os.stat(cf_common.audit_path(base))
        return (stat.st_size, stat.st_mtime)
    except OSError:
        return None


def pid_path(cwd=None):
    return os.path.join(cf_common.state_dir(cwd or os.getcwd()), PID_BASENAME)


def port_is_free(port):
    """True if we could bind it.

    Deliberately no SO_REUSEADDR: a port someone else is listening on must read
    as taken, not as ours to share.
    """
    probe = socket.socket()
    try:
        probe.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def spawn_detached(port, cwd=None):
    """Start the server in its own process and record its pid. True if spawned.

    The one place a server is launched from, so `--autostart` and `--launch`
    cannot drift apart - and the one place the pidfile is written, which is
    what keeps this script's whole write surface at its page plus that pid.
    """
    base = cwd or os.getcwd()
    command = [sys.executable, os.path.abspath(__file__),
               "--serve", "--port", str(port)]
    options = {"cwd": base, "stdin": subprocess.DEVNULL,
               "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        options["creationflags"] = (subprocess.DETACHED_PROCESS |
                                    subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        options["start_new_session"] = True
    try:
        child = subprocess.Popen(command, **options)
        with open(pid_path(base), "w", encoding="utf-8") as f:
            f.write(str(child.pid))
    except (OSError, ValueError):
        return False                          # a dashboard is never worth a crash
    return True


def wait_for_port(port, timeout=8.0):
    """Block until the server accepts a connection. False if it never does.

    A browser pointed at a socket that is not listening yet shows an error
    page, and the human's first sight of the storyboard would be a failure
    that had already fixed itself. So we knock first.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        probe = socket.socket()
        probe.settimeout(0.4)
        try:
            probe.connect(("127.0.0.1", port))
            return True
        except OSError:
            time.sleep(0.1)
        finally:
            probe.close()
    return False


def open_browser(port):
    """Open the storyboard in the human's real browser. Never raises.

    Imported here rather than at module scope: `webbrowser` probes the
    environment for browsers when it is first imported, and a reader that may
    run inside a hook should not pay for that unless somebody is actually
    opening one.
    """
    url = "http://127.0.0.1:%d" % port
    try:
        import webbrowser
        return bool(webbrowser.open(url))
    except Exception:                         # noqa: BLE001 - a tab is never worth a crash
        return False


def _get_json(port, route, timeout):
    from urllib.request import urlopen
    try:
        with urlopen("http://127.0.0.1:%d%s" % (port, route), timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:                         # noqa: BLE001 - unknown means "cannot say"
        return None


def server_info(port, timeout=2.0):
    """{"project": path} for the storyboard on `port`, or None if it cannot say
    (an older server without the route, something else on the port, no answer)."""
    data = _get_json(port, "/api/project", timeout)
    return data if isinstance(data, dict) and data.get("project") else None


def viewer_count(port, timeout=6.0):
    """How many storyboard tabs the server on `port` has open, or None if it
    cannot say (an older server without the route, or no answer)."""
    data = _get_json(port, "/api/viewers", timeout)
    try:
        return int(data["viewers"])
    except (TypeError, KeyError, ValueError):
        return None


def _same_project(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


PORT_SEARCH = 20                              # how far past the configured port to look


def _port_for(base, port):
    """(port, running) for this project's storyboard, or (None, False).

    A server on the configured port that serves ANOTHER project is not ours to
    reuse: it would show that project's trail under this run's name (todo-e2e
    run). Then the next port that is free, or already ours, wins. Something
    that cannot say whose it is - an older server, a squatter - is left to the
    old rule: the page is at that port, so point the browser there.
    """
    for candidate in range(port, port + PORT_SEARCH):
        if port_is_free(candidate):
            return candidate, False
        if not wait_for_port(candidate):
            return None, False
        info = server_info(candidate)
        if info is None or _same_project(info["project"], base):
            return candidate, True
    return None, False


def launch(cwd=None, port=None):
    """Bring the live storyboard up in front of the human. Always returns 0.

    This is what a CrunchFlow command runs the moment it activates a run: make
    sure a server is up, wait for the socket, and open the page in a real
    browser. Unlike --autostart it needs no config opt-in, because it does not
    fire on its own - it fires because a human typed a command that starts a
    run, and watching that run is the point of the page.

    Every failure is silent and non-fatal. A pipeline that will not start
    because a browser would not open would be an absurd way to lose a run.
    """
    base = cwd or os.getcwd()
    settings = cf_common.load_config(base).get("command_center") or {}
    port = port or settings.get("port") or DEFAULT_PORT

    fresh = False
    port, running = _port_for(base, port)
    if port is None:
        return 0
    if not running:
        fresh = spawn_detached(port, base)
        if not fresh:
            return 0
    # A running server was already knocked on by _port_for; knocking again
    # could find a squatter's backlog full. Only a fresh one needs the wait.
    if fresh and not wait_for_port(port):
        return 0
    # One storyboard, not one per command: a tab that is still open is already
    # showing this run live, so another would only be a duplicate. Open one
    # when nobody is watching - the first command, or the human closed it.
    watching = None if fresh else viewer_count(port)
    print("CrunchFlow Storyboard  ->  http://127.0.0.1:%d%s"
          % (port, "" if fresh else "  (already open in your browser)" if watching
             else "  (already running)"))
    if settings.get("open_browser") is not False and not watching:
        open_browser(port)
    return 0


def autostart(cwd=None):
    """What the SessionStart hook runs. Returns 0 on every path, always.

    It fires before a human has typed anything, so nothing here is worth
    interrupting a session for: no project, no consent, a port already taken,
    or a spawn that will not spawn all mean the same thing - do nothing,
    quietly. The port IS the lock, so a second session finds the first
    session's server and shares it rather than starting a rival.

    It deliberately does NOT open a browser. Opening a tab is what --launch
    does, because a human typed a command and is waiting to watch; doing it at
    session start would mean opening a project stole focus from whatever the
    human was actually doing.
    """
    base = cwd or os.getcwd()
    if not os.path.isdir(cf_common.state_dir(base)):
        return 0                              # not a CrunchFlow project
    settings = cf_common.load_config(base).get("command_center") or {}
    if settings.get("autostart") is not True:
        return 0                              # nobody asked for a server
    port = settings.get("port") or DEFAULT_PORT
    if not port_is_free(port):
        # Our own server from an earlier session, or a stranger. Neither is
        # ours to evict, and both mean there is nothing left to do.
        return 0
    if not spawn_detached(port, base):
        return 0
    print("CrunchFlow Command Center  ->  http://127.0.0.1:%d" % port)
    return 0


def stop(cwd=None):
    """Stop the server this project autostarted, if it is still up."""
    base = cwd or os.getcwd()
    path = pid_path(base)
    try:
        with open(path, "r", encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        print("Command Center: not running.")
        return 0
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"],
                           capture_output=True)
        else:
            os.kill(pid, signal.SIGTERM)
    except OSError:
        pass                                  # already gone; the pidfile was stale
    try:
        os.remove(path)
    except OSError:
        pass
    print("Command Center: stopped.")
    return 0


def main():
    parser = argparse.ArgumentParser(
        prog="cf_center.py", description="Render the CrunchFlow Command Center.")
    parser.add_argument("--out", default=DEFAULT_OUT, help="output HTML path")
    parser.add_argument("--serve", action="store_true",
                        help="serve it live on 127.0.0.1 instead of writing a file")
    parser.add_argument("--autostart", action="store_true",
                        help="start it detached IF this project opted in")
    parser.add_argument("--launch", action="store_true",
                        help="start it if needed and open it in a real browser "
                             "(what a CrunchFlow command runs when a run begins)")
    parser.add_argument("--open", action="store_true",
                        help="with --serve: open a browser once the port is up")
    parser.add_argument("--stop", action="store_true",
                        help="stop the server this project autostarted")
    parser.add_argument("--demo", action="store_true",
                        help="replay the worked example through the storyboard")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()

    if args.autostart:
        return autostart()
    if args.launch:
        # Only an explicit --port overrides the configured one.
        chosen = args.port if args.port != DEFAULT_PORT else None
        return launch(port=chosen)
    if args.stop:
        return stop()
    if args.demo:
        base = demo_dir()
        if base is None:
            print("No worked example here - clone the repository to see the demo.")
            return 1
        print("Replaying the worked example: a real recorded run, 8 real denials.")
        return serve(args.port, cwd=base, open_browser_when_up=True, demo=True)
    if args.serve:
        return serve(args.port, open_browser_when_up=args.open)
    path = write(args.out)
    data = cf_events.model()
    print("storyboard written: %s" % path)
    print("  %d events | %d denied | %d allowed | stage %s"
          % (len(data["events"]), data["governance"]["denied"],
             data["governance"]["allowed"], data["run"]["stage"]))
    print("  open it directly, or run with --serve for live updates")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""cf_center.py - the CrunchFlow Command Center.

A single self-contained HTML page that renders a run as it happens: the war-room
graph, the live activity feed, the governance intercepts, the timeline, the
token centre and the project digital twin - plus full replay, because the audit
trail is already a timestamped recording of everything that occurred.

Three modes, one renderer:

    python cf_center.py                 # write command-center.html and stop
    python cf_center.py --serve         # same page, served live on 127.0.0.1
    python cf_center.py --launch        # serve it AND open a real browser at it

The page embeds the whole event model at generation time, so it works from
file:// with no server, and is a complete artefact of the run. When a server IS
running, the page polls it once a second for events after the last sequence
number it holds - a delta, not a refetch - and the war room updates as the
pipeline moves.

`--launch` is what a CrunchFlow command runs the moment it activates a run: it
starts the server if nothing is on the port, waits for the socket to accept,
and opens the page in the human's browser. It needs no config opt-in because it
never fires on its own - a human typed the command that starts the run.
`--autostart` stays browserless for the opposite reason: it fires at session
start, before anyone has asked for anything.

**This is a reader.** It opens state.json, audit.jsonl and the context indices,
and opens nothing for writing. It cannot approve a spec, move a stage, or widen
a scope; the server binds 127.0.0.1 only and serves two read-only routes. The
dashboard proves governance - it is not part of it, and it must never become a
way round it.

Zero dependencies: stdlib only, no CDN, no fonts fetched, no telemetry.
"""
import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cf_common  # noqa: E402  (sys.path must be set before this import)
import cf_events  # noqa: E402  (sys.path must be set before this import)

DEFAULT_OUT = "command-center.html"
DEFAULT_PORT = 7717
PID_BASENAME = "command-center.pid"

PAGE = """<!doctype html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CrunchFlow Command Center</title>
<style>
*,*::before,*::after{box-sizing:border-box}
:root{
  --bg:#07090d; --bg2:#0a0d14; --panel:rgba(255,255,255,.028);
  --line:rgba(255,255,255,.075); --line2:rgba(255,255,255,.13);
  --ink:#e8ecf4; --mute:#8a94a8; --dim:#5b6478;
  --cyan:#22d3ee; --blue:#4b8bff; --green:#34d399; --red:#fb5a76;
  --amber:#fbbf24; --violet:#a78bfa;
  --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;
  --sans:-apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,sans-serif;
}
html,body{height:100%}
body{
  margin:0;background:
    radial-gradient(1200px 600px at 12% -8%,rgba(75,139,255,.10),transparent 60%),
    radial-gradient(1000px 500px at 92% 0%,rgba(167,139,250,.08),transparent 55%),
    var(--bg);
  color:var(--ink);font:14px/1.5 var(--sans);
  -webkit-font-smoothing:antialiased;overflow-x:hidden;
}
.wrap{max-width:1680px;margin:0 auto;padding:18px}
.panel{
  background:linear-gradient(180deg,rgba(255,255,255,.035),rgba(255,255,255,.012));
  border:1px solid var(--line);border-radius:14px;
  backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);
  box-shadow:0 1px 0 rgba(255,255,255,.04) inset,0 18px 40px -28px rgba(0,0,0,.9);
}
.ph{display:flex;align-items:center;gap:10px;padding:13px 16px;border-bottom:1px solid var(--line)}
.ph h2{margin:0;font-size:11px;letter-spacing:.13em;text-transform:uppercase;color:var(--mute);font-weight:600}
.ph .sp{margin-left:auto;display:flex;gap:8px;align-items:center}
.pb{padding:14px 16px}
.tag{font:11px/1 var(--mono);padding:4px 8px;border-radius:999px;border:1px solid var(--line2);color:var(--mute);white-space:nowrap}
.tag.ok{color:var(--green);border-color:rgba(52,211,153,.34);background:rgba(52,211,153,.08)}
.tag.deny{color:var(--red);border-color:rgba(251,90,118,.40);background:rgba(251,90,118,.10)}
.tag.warn{color:var(--amber);border-color:rgba(251,191,36,.34);background:rgba(251,191,36,.08)}
.tag.live{color:var(--cyan);border-color:rgba(34,211,238,.40);background:rgba(34,211,238,.08)}

/* ── masthead ─────────────────────────────────────────── */
header.top{display:flex;align-items:center;gap:18px;flex-wrap:wrap;margin-bottom:16px}
.brand{display:flex;align-items:center;gap:11px}
.logo{width:34px;height:34px;border-radius:9px;display:grid;place-items:center;font-size:17px;
  background:linear-gradient(145deg,rgba(34,211,238,.22),rgba(75,139,255,.14));
  border:1px solid rgba(34,211,238,.32);box-shadow:0 0 28px -6px rgba(34,211,238,.45)}
.brand b{display:block;font-size:15px;letter-spacing:-.01em}
.brand span{display:block;font-size:11px;color:var(--dim);letter-spacing:.14em;text-transform:uppercase}
.vitals{margin-left:auto;display:flex;gap:9px;flex-wrap:wrap}
.vital{min-width:104px;padding:9px 13px;border-radius:11px;background:var(--panel);border:1px solid var(--line)}
.vital .k{font-size:10px;letter-spacing:.11em;text-transform:uppercase;color:var(--dim)}
.vital .v{font-size:17px;font-weight:650;margin-top:3px;font-family:var(--mono)}
.vital .v.ok{color:var(--green)} .vital .v.deny{color:var(--red)} .vital .v.cy{color:var(--cyan)}

/* ── layout ───────────────────────────────────────────── */
.grid{display:grid;grid-template-columns:minmax(280px,1.05fr) minmax(340px,1.5fr) minmax(300px,1.15fr);gap:16px;align-items:start}
.row2{display:grid;grid-template-columns:1.6fr 1fr;gap:16px;margin-top:16px;align-items:start}
@media(max-width:1240px){.grid{grid-template-columns:1fr 1fr}.grid>*:nth-child(3){grid-column:1/-1}.row2{grid-template-columns:1fr}}
@media(max-width:820px){.grid{grid-template-columns:1fr}.grid>*:nth-child(3){grid-column:auto}}

/* ── war room ─────────────────────────────────────────── */
.flow{display:flex;flex-direction:column;gap:0;padding:6px 4px}
.node{position:relative;display:flex;align-items:center;gap:12px;padding:11px 13px;border-radius:12px;
  border:1px solid var(--line);background:rgba(255,255,255,.018);transition:.35s}
.node .dot{width:11px;height:11px;border-radius:50%;background:var(--dim);flex:none;position:relative}
.node .nm{font-weight:600;font-size:13.5px}
.node .rl{font-size:11px;color:var(--dim)}
.node .when{margin-left:auto;font:10.5px var(--mono);color:var(--dim)}
.link{width:2px;height:15px;margin-left:24px;background:linear-gradient(180deg,var(--line2),transparent)}
.node[data-s=done]{border-color:rgba(52,211,153,.26);background:rgba(52,211,153,.055)}
.node[data-s=done] .dot{background:var(--green);box-shadow:0 0 11px rgba(52,211,153,.7)}
.node[data-s=active]{border-color:rgba(75,139,255,.55);background:linear-gradient(90deg,rgba(75,139,255,.16),rgba(75,139,255,.04));
  box-shadow:0 0 0 1px rgba(75,139,255,.18),0 0 34px -10px rgba(75,139,255,.75)}
.node[data-s=active] .dot{background:var(--blue)}
.node[data-s=active] .dot::after{content:"";position:absolute;inset:-6px;border-radius:50%;
  border:2px solid var(--blue);animation:ring 1.5s ease-out infinite}
.node[data-s=active] .nm::after{content:"";display:inline-block;width:6px;height:6px;margin-left:8px;border-radius:50%;
  background:var(--cyan);animation:blink 1.1s ease-in-out infinite;vertical-align:middle}
.node[data-s=blocked]{border-color:rgba(251,191,36,.5);background:rgba(251,191,36,.08)}
.node[data-s=blocked] .dot{background:var(--amber);box-shadow:0 0 12px rgba(251,191,36,.75)}
.node[data-s=failed]{border-color:rgba(251,90,118,.55);background:rgba(251,90,118,.10)}
.node[data-s=failed] .dot{background:var(--red);box-shadow:0 0 12px rgba(251,90,118,.8)}
@keyframes ring{0%{transform:scale(.6);opacity:.9}100%{transform:scale(1.85);opacity:0}}
@keyframes blink{0%,100%{opacity:.25}50%{opacity:1}}
.lenses{display:flex;gap:6px;margin:8px 0 0 36px;flex-wrap:wrap}
.lens{font:10.5px var(--mono);padding:3px 8px;border-radius:7px;border:1px solid rgba(167,139,250,.3);
  background:rgba(167,139,250,.09);color:var(--violet)}

/* ── feed ─────────────────────────────────────────────── */
.ctl{display:flex;gap:7px;flex-wrap:wrap;padding:11px 16px;border-bottom:1px solid var(--line)}
input.search,select.sel{background:rgba(0,0,0,.32);border:1px solid var(--line2);color:var(--ink);
  border-radius:8px;padding:6px 10px;font:12px var(--sans);outline:none}
input.search:focus,select.sel:focus{border-color:rgba(34,211,238,.55)}
input.search{flex:1;min-width:120px}
.chip{font:11px var(--sans);padding:5px 10px;border-radius:8px;border:1px solid var(--line2);
  background:transparent;color:var(--mute);cursor:pointer;transition:.18s}
.chip:hover{color:var(--ink);border-color:var(--line2)}
.chip[aria-pressed=true]{background:rgba(34,211,238,.13);border-color:rgba(34,211,238,.45);color:var(--cyan)}
.feed{max-height:520px;overflow:auto;padding:6px 8px}
.ev{display:grid;grid-template-columns:58px 10px 1fr;gap:10px;padding:9px 8px;border-radius:9px;
  border-left:2px solid transparent;animation:in .35s ease both}
.ev:hover{background:rgba(255,255,255,.032)}
.ev .t{font:10.5px var(--mono);color:var(--dim);padding-top:2px}
.ev .b{width:7px;height:7px;border-radius:50%;margin-top:6px;background:var(--dim)}
.ev .h{font-size:12.5px;font-weight:600}
.ev .d{font:11px var(--mono);color:var(--mute);word-break:break-word;margin-top:2px}
.ev .who{font-size:10px;color:var(--dim);text-transform:uppercase;letter-spacing:.09em;margin-top:3px}
.ev[data-sev=ok] .b{background:var(--green)}
.ev[data-sev=warn] .b{background:var(--amber)}
.ev[data-sev=info] .b{background:var(--blue)}
.ev[data-sev=deny]{background:linear-gradient(90deg,rgba(251,90,118,.13),transparent);border-left-color:var(--red)}
.ev[data-sev=deny] .b{background:var(--red);box-shadow:0 0 9px rgba(251,90,118,.85)}
.ev[data-sev=deny] .h{color:var(--red);letter-spacing:.03em}
.ev[data-sev=critical]{background:rgba(251,90,118,.2);border-left-color:var(--red)}
@keyframes in{from{opacity:0;transform:translateY(-5px)}to{opacity:1;transform:none}}

/* ── governance ───────────────────────────────────────── */
.radar{display:grid;grid-template-columns:repeat(2,1fr);gap:9px;padding:14px 16px}
.rc{padding:11px;border-radius:11px;border:1px solid var(--line);background:rgba(255,255,255,.02);text-align:center}
.rc .n{font:22px/1 var(--mono);font-weight:700}
.rc .l{font-size:10px;color:var(--dim);text-transform:uppercase;letter-spacing:.1em;margin-top:5px}
.rc.deny{border-color:rgba(251,90,118,.38);background:rgba(251,90,118,.09)}
.rc.deny .n{color:var(--red)} .rc.ok .n{color:var(--green)} .rc.warn .n{color:var(--amber)}
.intercepts{max-height:290px;overflow:auto;padding:0 12px 12px}
.ic{margin-top:9px;border-radius:11px;border:1px solid rgba(251,90,118,.34);overflow:hidden;
  background:linear-gradient(180deg,rgba(251,90,118,.13),rgba(251,90,118,.045))}
.ic .ih{display:flex;align-items:center;gap:7px;padding:8px 11px;background:rgba(251,90,118,.14);
  border-bottom:1px solid rgba(251,90,118,.2);font-size:11px;font-weight:700;letter-spacing:.09em;color:var(--red)}
.ic .ib{padding:9px 11px;display:grid;grid-template-columns:64px 1fr;gap:4px 9px;font-size:11.5px}
.ic .ib dt{color:var(--dim);text-transform:uppercase;font-size:9.5px;letter-spacing:.09em;padding-top:2px}
.ic .ib dd{margin:0;font-family:var(--mono);word-break:break-all}
.ic.allow{border-color:rgba(52,211,153,.26);background:rgba(52,211,153,.05)}
.ic.allow .ih{background:rgba(52,211,153,.1);border-bottom-color:rgba(52,211,153,.18);color:var(--green)}
.ic.grant{border-color:rgba(251,191,36,.3);background:rgba(251,191,36,.05)}
.ic.grant .ih{background:rgba(251,191,36,.1);border-bottom-color:rgba(251,191,36,.2);color:var(--amber)}

/* ── bars / timeline ──────────────────────────────────── */
.bars{padding:12px 16px;display:flex;flex-direction:column;gap:9px}
.bar .bl{display:flex;font-size:11.5px;margin-bottom:4px}
.bar .bl .s{font-weight:600} .bar .bl .r{margin-left:auto;font-family:var(--mono);color:var(--mute);font-size:11px}
.track{height:7px;border-radius:4px;background:rgba(255,255,255,.055);overflow:hidden}
.fill{height:100%;border-radius:4px;background:linear-gradient(90deg,var(--blue),var(--cyan));
  box-shadow:0 0 14px -2px rgba(34,211,238,.6);transition:width .7s cubic-bezier(.22,1,.36,1)}
.fill.g{background:linear-gradient(90deg,var(--green),#6ee7b7);box-shadow:0 0 14px -2px rgba(52,211,153,.55)}
.fill.v{background:linear-gradient(90deg,var(--violet),#c4b5fd)}

/* ── twin ─────────────────────────────────────────────── */
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(102px,1fr));gap:9px;padding:14px 16px}
.m{padding:11px;border-radius:11px;background:rgba(255,255,255,.02);border:1px solid var(--line)}
.m .n{font:21px/1 var(--mono);font-weight:700}
.m .l{font-size:10px;color:var(--dim);text-transform:uppercase;letter-spacing:.09em;margin-top:5px}
.files{max-height:200px;overflow:auto;padding:0 16px 14px;display:flex;flex-wrap:wrap;gap:6px}
.f{font:10.5px var(--mono);padding:4px 9px;border-radius:7px;border:1px solid var(--line2);color:var(--mute);
  animation:pop .4s cubic-bezier(.22,1,.36,1) both}
.f[data-k=code]{border-color:rgba(75,139,255,.32);background:rgba(75,139,255,.09);color:#a8c6ff}
.f[data-k=test]{border-color:rgba(52,211,153,.3);background:rgba(52,211,153,.08);color:#8ee9c4}
.f[data-k=qa_test]{border-color:rgba(167,139,250,.32);background:rgba(167,139,250,.09);color:#cdbcff}
@keyframes pop{from{opacity:0;transform:scale(.9)}to{opacity:1;transform:none}}

/* ── replay ───────────────────────────────────────────── */
.replay{display:flex;align-items:center;gap:11px;padding:12px 16px;flex-wrap:wrap}
.btn{width:34px;height:34px;border-radius:9px;border:1px solid var(--line2);background:rgba(255,255,255,.035);
  color:var(--ink);cursor:pointer;display:grid;place-items:center;font-size:13px;transition:.18s}
.btn:hover{border-color:rgba(34,211,238,.5);color:var(--cyan);background:rgba(34,211,238,.1)}
.btn:disabled{opacity:.32;cursor:default}
input[type=range]{flex:1;min-width:140px;accent-color:var(--cyan);height:4px}
.scrub{font:11.5px var(--mono);color:var(--mute);min-width:112px;text-align:right}
.empty{padding:26px 16px;text-align:center;color:var(--dim);font-size:12.5px}
.empty b{display:block;color:var(--mute);margin-bottom:5px;font-size:13px}
.note{font-size:11px;color:var(--dim);padding:0 16px 13px;line-height:1.6}
.feed::-webkit-scrollbar,.intercepts::-webkit-scrollbar,.files::-webkit-scrollbar{width:8px}
.feed::-webkit-scrollbar-thumb,.intercepts::-webkit-scrollbar-thumb,.files::-webkit-scrollbar-thumb{
  background:rgba(255,255,255,.1);border-radius:4px}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div class="brand">
      <div class="logo">📡</div>
      <div><b>CrunchFlow Command Center</b><span id="idea">—</span></div>
    </div>
    <div class="vitals" id="vitals"></div>
  </header>

  <div class="grid">
    <section class="panel">
      <div class="ph"><h2>War Room</h2><div class="sp"><span class="tag" id="stagetag">idle</span></div></div>
      <div class="flow" id="flow"></div>
    </section>

    <section class="panel">
      <div class="ph"><h2>Live Activity</h2><div class="sp"><span class="tag" id="evcount">0</span></div></div>
      <div class="ctl">
        <input class="search" id="q" placeholder="Search events…" aria-label="Search events">
        <button class="chip" data-k="all" aria-pressed="true">All</button>
        <button class="chip" data-k="governance" aria-pressed="false">Gate</button>
        <button class="chip" data-k="stage" aria-pressed="false">Stages</button>
        <button class="chip" data-k="task" aria-pressed="false">Tasks</button>
        <button class="chip" data-k="qa" aria-pressed="false">QA</button>
        <button class="chip" data-k="deny" aria-pressed="false">Denials</button>
      </div>
      <div class="feed" id="feed"></div>
    </section>

    <div style="display:flex;flex-direction:column;gap:16px">
      <section class="panel">
        <div class="ph"><h2>Governance Radar</h2><div class="sp"><span class="tag deny" id="denytag">0 denied</span></div></div>
        <div class="radar" id="radar"></div>
        <div class="intercepts" id="intercepts"></div>
      </section>
      <section class="panel">
        <div class="ph"><h2>Resource Center</h2><div class="sp"><span class="tag" id="modeltag">—</span></div></div>
        <div id="res"></div>
      </section>
    </div>
  </div>

  <div class="row2">
    <section class="panel">
      <div class="ph"><h2>Pipeline Timeline</h2><div class="sp"><span class="tag" id="ttag">—</span></div></div>
      <div class="bars" id="timeline"></div>
      <div class="ph" style="border-top:1px solid var(--line);border-bottom:none"><h2>Replay</h2></div>
      <div class="replay">
        <button class="btn" id="play" title="Play / pause">▶</button>
        <button class="btn" id="step" title="Step one event">⏭</button>
        <button class="btn" id="reset" title="Back to live">⟲</button>
        <input type="range" id="scrub" min="0" max="0" value="0" aria-label="Replay position">
        <span class="scrub" id="scrubl">live</span>
      </div>
    </section>
    <section class="panel">
      <div class="ph"><h2>Project Digital Twin</h2><div class="sp"><span class="tag ok" id="covtag">—</span></div></div>
      <div class="metrics" id="metrics"></div>
      <div class="files" id="files"></div>
    </section>
  </div>

  <section class="panel" style="margin-top:16px">
    <div class="ph"><h2>Architect Arena</h2><div class="sp"><span class="tag" id="scoretag">—</span></div></div>
    <div id="arena"></div>
  </section>
</div>

<script id="model" type="application/json">__MODEL__</script>
<script>
const M = JSON.parse(document.getElementById('model').textContent);
const LIVE = __LIVE__;
let all = M.events.slice(), cut = null, timer = null, filter = 'all', q = '';
const $ = id => document.getElementById(id);
const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const clock = ts => ts ? String(ts).slice(11, 19) : '';
const num = n => (n == null ? '—' : Number(n).toLocaleString());
const dur = s => s == null ? '—' : (s < 60 ? s + 's' : Math.floor(s/60) + 'm ' + (s%60) + 's');

/* Events up to the replay cursor. Replay is just a filter on a recording the
   audit trail already made — no separate capture, no second source of truth. */
const upto = () => cut === null ? all : all.filter(e => e.seq <= cut);

function vitals() {
  const r = M.run, g = M.governance, t = M.timeline;
  const st = r.active ? 'RUNNING' : (r.stage === 'failed' ? 'FAILED' : 'COMPLETE');
  const cls = r.active ? 'cy' : (r.stage === 'failed' ? 'deny' : 'ok');
  $('idea').textContent = r.idea || 'no run';
  $('stagetag').textContent = r.stage;
  $('stagetag').className = 'tag ' + (r.active ? 'live' : 'ok');
  $('vitals').innerHTML = [
    ['Status', st, cls], ['Stage', r.stage, ''],
    ['Run time', dur(t.total_seconds), ''],
    ['Denied', g.denied, g.denied ? 'deny' : 'ok'],
    ['Spec', r.spec_approved ? 'APPROVED' : 'UNAPPROVED', r.spec_approved ? 'ok' : 'deny'],
    ['Tokens', num(M.resources.billed), '']
  ].map(([k, v, c]) => `<div class="vital"><div class="k">${esc(k)}</div>
     <div class="v ${c}">${esc(v)}</div></div>`).join('');
}

function warRoom() {
  const seen = new Set(upto().filter(e => e.event === 'STAGE' || e.event === 'STAGE_FORCED')
                             .map(e => e.target));
  const live = cut === null;
  $('flow').innerHTML = M.graph.nodes.map((n, i) => {
    let s = n.status;
    if (!live) s = seen.has(n.id) ? (i === M.graph.nodes.length - 1 ? 'done' : 'done') : 'waiting';
    if (!live) {
      const last = [...upto()].reverse().find(e => e.event === 'STAGE' || e.event === 'STAGE_FORCED');
      if (last && last.target === n.id) s = 'active';
    }
    const lens = n.id === 'architects' && M.graph.architects.length
      ? `<div class="lenses">${M.graph.architects.map(a =>
          `<span class="lens">${esc(a.lens)}</span>`).join('')}</div>` : '';
    return `${i ? '<div class="link"></div>' : ''}
      <div class="node" data-s="${s}"><span class="dot"></span>
        <div><div class="nm">${esc(n.label)}</div><div class="rl">${esc(n.role)}</div></div>
        <span class="when">${clock(n.entered)}</span></div>${lens}`;
  }).join('');
}

function feed() {
  const rows = upto().filter(e => {
    if (filter === 'deny' && e.severity !== 'deny' && e.severity !== 'critical') return false;
    if (filter !== 'all' && filter !== 'deny' && e.kind !== filter) return false;
    if (q && !(e.title + ' ' + e.detail + ' ' + e.actor).toLowerCase().includes(q)) return false;
    return true;
  }).slice(-220).reverse();
  $('evcount').textContent = rows.length + ' events';
  $('feed').innerHTML = rows.length ? rows.map(e => `
    <div class="ev" data-sev="${e.severity}">
      <div class="t">${clock(e.ts)}</div><div class="b"></div>
      <div><div class="h">${esc(e.title)}</div>
        ${e.detail ? `<div class="d">${esc(e.detail)}</div>` : ''}
        <div class="who">${esc(e.actor)}${e.stage ? ' · ' + esc(e.stage) : ''}</div></div>
    </div>`).join('')
    : `<div class="empty"><b>No matching events</b>Adjust the filter or search.</div>`;
}

function radar() {
  const g = M.governance;
  $('denytag').textContent = g.denied + ' denied';
  $('radar').innerHTML = [
    ['deny', g.denied, 'Denied'], ['ok', g.allowed, 'Allowed'],
    ['warn', g.grants, 'Scope grants'], ['', g.escape_hatch, 'Escape hatch']
  ].map(([c, n, l]) => `<div class="rc ${c}"><div class="n">${n}</div><div class="l">${esc(l)}</div></div>`).join('');

  const seqs = new Set(upto().map(e => e.seq));
  const rows = g.events.filter(e => seqs.has(e.seq) &&
    ['BLOCKED', 'REQUEST_FILE', 'GATE_ERROR', 'ESCAPE_HATCH'].includes(e.event)).reverse();
  $('intercepts').innerHTML = rows.length ? rows.map(e => {
    const kind = e.event === 'BLOCKED' || e.event === 'GATE_ERROR' ? '' :
                 e.event === 'REQUEST_FILE' ? 'grant' : 'allow';
    const head = e.event === 'BLOCKED' ? '🚨 GOVERNANCE INTERCEPT'
      : e.event === 'GATE_ERROR' ? '🚨 GATE ERROR — FAILED CLOSED'
      : e.event === 'REQUEST_FILE' ? '⚠ SCOPE EXTENDED — LOGGED' : '⚠ UNGOVERNED WRITE — LOGGED';
    return `<div class="ic ${kind}"><div class="ih">${head}</div>
      <dl class="ib">
        <dt>Actor</dt><dd>${esc(e.actor)}</dd>
        ${e.tool ? `<dt>Attempt</dt><dd>${esc(e.tool)}</dd>` : ''}
        ${e.target ? `<dt>Target</dt><dd>${esc(e.target)}</dd>` : ''}
        <dt>Result</dt><dd>${e.event === 'BLOCKED' ? 'DENIED' : e.event === 'REQUEST_FILE' ? 'GRANTED' : 'ALLOWED'}</dd>
        ${e.reason ? `<dt>Reason</dt><dd>${esc(e.reason)}</dd>` : ''}
        <dt>Audit</dt><dd>logged · ${clock(e.ts)}</dd>
      </dl></div>`;
  }).join('') : `<div class="empty"><b>No intercepts yet</b>Every gate decision appears here as it happens.</div>`;
}

function resources() {
  const r = M.resources;
  if (!r.measured) {
    $('res').innerHTML = `<div class="empty"><b>No usage measured yet</b>
      Token counts are summed from the harness transcript by a Stop hook.</div>`;
    return;
  }
  $('modeltag').textContent = r.models.length + ' model' + (r.models.length > 1 ? 's' : '');
  const max = Math.max(...r.models.map(m => m.billed), 1);
  $('res').innerHTML = `<div class="bars">${r.models.map(m => `
    <div class="bar"><div class="bl"><span class="s">${esc(m.model)}</span>
      <span class="r">${num(m.billed)} tok · ${num(m.messages)} msgs</span></div>
      <div class="track"><div class="fill" style="width:${(m.billed / max * 100).toFixed(1)}%"></div></div></div>`).join('')}
    </div>
    <div class="metrics" style="padding-top:0">
      ${[['Billed', num(r.billed)], ['Messages', num(r.messages)],
         ['Cache read', num(r.cache_read)],
         ['Cache share', r.cache_share == null ? '—' : r.cache_share + '%']]
        .map(([l, v]) => `<div class="m"><div class="n">${v}</div><div class="l">${l}</div></div>`).join('')}
    </div>
    <div class="note">Usage is measured per <b>model</b>, because that is what the harness
    transcript records — it does not attribute a message to a subagent. Per-stage
    attribution comes from usage snapshots taken at each stage.</div>`;
}

function timeline() {
  const t = M.timeline;
  $('ttag').textContent = t.measured ? dur(t.total_seconds) + ' total' : 'not measured';
  $('timeline').innerHTML = t.measured ? t.spans.map(s => `
    <div class="bar"><div class="bl"><span class="s">${esc(s.stage)}</span>
      <span class="r">${dur(s.seconds)}${s.turns ? ' · ' + s.turns + ' turns' : ''}${s.visits > 1 ? ' · ×' + s.visits : ''}</span></div>
      <div class="track"><div class="fill ${s.stage === 'qa' ? 'v' : s.stage === 'developer' ? 'g' : ''}"
        style="width:${Math.max(2, s.share)}%"></div></div></div>`).join('')
    : `<div class="empty"><b>No stage transitions yet</b>Durations are derived from the audit trail's timestamps.</div>`;
}

function twin() {
  const w = M.twin;
  if (!w.available) {
    $('metrics').innerHTML = `<div class="empty" style="grid-column:1/-1"><b>No context index yet</b>
      Run <code>cf_index.py build</code> to populate the digital twin.</div>`;
    return;
  }
  $('covtag').textContent = w.coverage == null ? '—' : w.coverage + '% AC covered';
  $('metrics').innerHTML = [
    ['Requirements', w.requirements], ['Criteria', w.criteria],
    ['Tasks', w.tasks_done + '/' + w.tasks], ['Code files', w.code_files],
    ['Test files', w.test_files], ['Lines', num(w.lines)], ['Symbols', w.symbols]
  ].map(([l, v]) => `<div class="m"><div class="n">${v}</div><div class="l">${esc(l)}</div></div>`).join('');
  $('files').innerHTML = w.files.map((f, i) =>
    `<span class="f" data-k="${esc(f.kind)}" style="animation-delay:${Math.min(i * 28, 700)}ms">
       ${esc(f.path)}<span style="opacity:.55"> ${f.lines}L</span></span>`).join('');
}

function arena() {
  const a = M.arena;
  $('scoretag').textContent = a.spec_score == null ? 'not scored' : a.spec_score + '/10';
  const cards = a.lenses.length ? a.lenses.map(l => `
    <div class="m" style="text-align:left">
      <div class="l" style="margin:0 0 6px">Lens</div>
      <div style="font-size:15px;font-weight:650;color:var(--violet)">${esc(l.lens)}</div>
      <div class="l" style="margin-top:8px">${esc(l.design)}</div>
    </div>`).join('') : '';
  const lint = a.measured_score == null ? '' : `
    <div class="bars" style="padding-top:0">
      <div class="bar"><div class="bl"><span class="s">Measured by the linter</span>
        <span class="r">${a.measured_score}/${a.measured_max}</span></div>
        <div class="track"><div class="fill g" style="width:${a.measured_score / a.measured_max * 100}%"></div></div></div>
      <div class="bar"><div class="bl"><span class="s">Judged by the Judge</span>
        <span class="r">up to ${a.judged_points}</span></div>
        <div class="track"><div class="fill v" style="width:100%;opacity:.35"></div></div></div>
    </div>
    ${a.failed_checks.length ? `<div class="note" style="color:var(--red)">Failed checks:
       ${a.failed_checks.map(esc).join(', ')}</div>` : ''}`;
  $('arena').innerHTML = (cards ? `<div class="metrics">${cards}</div>` : '') + lint + `
    <div class="note"><b style="color:var(--mute)">Not shown, because nothing measures it:</b>
    ${a.unmeasured.map(esc).join(', ')}. The architects do not report a confidence score,
    and this dashboard will not invent one — a number a model asserted about itself is
    exactly what CrunchFlow claims not to put on a dashboard. What is shown is the
    linter's measured half of the SPEC SCORE, which is evidence.</div>`;
}

function render() { vitals(); warRoom(); feed(); radar(); resources(); timeline(); twin(); arena(); }

/* ── replay ─────────────────────────────────────────── */
function setCut(v) {
  cut = v;
  const s = $('scrub');
  s.value = v === null ? s.max : v;
  $('scrubl').textContent = v === null ? 'live' : v + ' / ' + all.length;
  render();
}
function bounds() { $('scrub').max = all.length; if (cut === null) $('scrub').value = all.length; }
$('scrub').addEventListener('input', e => { stop(); setCut(+e.target.value); });
$('step').addEventListener('click', () => setCut(Math.min((cut === null ? 0 : cut) + 1, all.length)));
$('reset').addEventListener('click', () => { stop(); setCut(null); });
function stop() { if (timer) { clearInterval(timer); timer = null; $('play').textContent = '▶'; } }
$('play').addEventListener('click', () => {
  if (timer) return stop();
  if (cut === null || cut >= all.length) cut = 0;
  $('play').textContent = '⏸';
  timer = setInterval(() => {
    if (cut >= all.length) { stop(); return; }
    setCut(cut + 1);
  }, 260);
});

document.querySelectorAll('.chip').forEach(c => c.addEventListener('click', () => {
  document.querySelectorAll('.chip').forEach(o => o.setAttribute('aria-pressed', 'false'));
  c.setAttribute('aria-pressed', 'true'); filter = c.dataset.k; feed();
}));
$('q').addEventListener('input', e => { q = e.target.value.toLowerCase(); feed(); });

/* ── live polling (only when served) ────────────────── */
async function poll() {
  try {
    const since = all.length ? all[all.length - 1].seq : 0;
    const r = await fetch('api/model?since=' + since, { cache: 'no-store' });
    if (!r.ok) return;
    const next = await r.json();
    Object.assign(M, { run: next.run, graph: next.graph, governance: next.governance,
                       timeline: next.timeline, resources: next.resources,
                       twin: next.twin, arena: next.arena });
    if (next.events.length) { all = all.concat(next.events); bounds(); }
    if (cut === null) render(); else { vitals(); radar(); }
  } catch (_) { /* the server went away; the page stays usable as a recording */ }
}

bounds(); setCut(null);
/* One second: the page is live to within a second OF THE AUDIT TRAIL, which is
   the only freshness claim the data supports - an event exists once the gate or
   cf_state.py has appended it, not before. */
if (LIVE) { setInterval(poll, 1000); }
</script>
</body>
</html>
"""


def render(cwd=None, live=False):
    data = cf_events.model(cwd)
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return PAGE.replace("__MODEL__", payload).replace("__LIVE__",
                                                      "true" if live else "false")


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


def serve(port=DEFAULT_PORT, cwd=None, open_browser_when_up=False):
    """A read-only localhost server. Two routes, no writes, no other paths.

    Deliberately not a static file server: it will not hand out anything from
    the project directory. `/` renders the page and `/api/model` returns the
    event model. Bound to 127.0.0.1 so it is not reachable off the machine.
    """
    from http.server import BaseHTTPRequestHandler
    from urllib.parse import urlparse, parse_qs

    base = cwd or os.getcwd()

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
                self._send(render(base, live=True), "text/html")
            elif route.path == "/api/model":
                since = parse_qs(route.query).get("since", ["0"])[0]
                try:
                    since = int(since)
                except ValueError:
                    since = 0
                self._send(json.dumps(cf_events.model(base, since=since)),
                           "application/json")
            else:
                self.send_error(404)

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
    if port_is_free(port):
        fresh = spawn_detached(port, base)
        if not fresh:
            return 0
    # Whoever owns it, the page is at that port; an existing server from an
    # earlier command is exactly what we want to reuse rather than rival.
    if not wait_for_port(port):
        return 0
    print("CrunchFlow Storyboard  ->  http://127.0.0.1:%d%s"
          % (port, "" if fresh else "  (already running)"))
    if settings.get("open_browser") is not False:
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
    if args.serve:
        return serve(args.port, open_browser_when_up=args.open)
    path = write(args.out)
    data = cf_events.model()
    print("command center written: %s" % path)
    print("  %d events | %d denied | %d allowed | stage %s"
          % (len(data["events"]), data["governance"]["denied"],
             data["governance"]["allowed"], data["run"]["stage"]))
    print("  open it directly, or run with --serve for live updates")
    return 0


if __name__ == "__main__":
    sys.exit(main())

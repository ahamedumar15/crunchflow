#!/usr/bin/env python3
"""cf_ui.py - the CrunchFlow design system, defined once.

The live storyboard and the final run report are the same product in two
tenses. They therefore share one palette, one type scale, one card and one set
of state colours, and they share them by importing this module rather than by
two authors agreeing to keep two stylesheets in step. A test asserts the token
block is byte-identical in both rendered pages.

Five rules hold the pages together:

1. Sans says, mono proves. Anything a human wrote - headings, role names,
   prose - is sans. Anything somebody measured - durations, counts, hashes,
   paths, token totals - is mono. You can see at a glance which half of the
   page is evidence.
2. Colour only ever means state. There is no brand accent and no decorative
   wash; a colour that means nothing is a lie about importance.
3. Rules, not boxes. A border earns its place only when the thing inside is an
   object with a state. A stage is. A statistic is not.
4. Heat is your attention: denied, then waiting on you, then done, then
   running. The coolest thing on the page is the machine working fine.
5. Absence keeps its footprint. A fact nobody measured is an em-rule holding
   its column, never a zero.

Zero network: no CDN, no webfont, no @import. The type stack resolves to SF Pro
on macOS, Segoe UI Variable on Windows and Inter where it is installed locally,
which is the same visual register with no dependency.
"""

TOKENS = """
:root{
  color-scheme: dark;
  --bg:#0E0F12; --surface:#16181D; --surface-2:#1E2128; --border:#2B2F38;
  --live:#5BC2EA; --ok:#3FB950; --warn:#E3A008; --danger:#F0533D;
  --text:#E9E7E4; --muted:#93918D;

  --live-soft:rgba(91,194,234,.42); --ok-soft:rgba(63,185,80,.40);
  --warn-soft:rgba(227,160,8,.45); --danger-soft:rgba(240,83,61,.42);

  --sans:ui-sans-serif,-apple-system,"Segoe UI Variable Display","Segoe UI",Inter,Roboto,system-ui,sans-serif;
  --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;

  --f-1:11px; --f-2:13px; --f-3:15px; --f-4:17px; --f-5:21px; --f-6:32px;

  --r-sm:4px; --r-md:10px; --r-lg:12px; --r-pill:999px;
  --s-1:4px; --s-2:8px; --s-3:12px; --s-4:16px; --s-5:24px; --s-6:32px; --s-7:48px;

  --ease:cubic-bezier(.22,1,.36,1);
  --t-fast:240ms; --t-mid:420ms; --t-slow:600ms;

  --gutter:clamp(16px,4vw,32px);
  --measure:72ch;
}
"""

BASE_CSS = """
*,*::before,*::after{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
html,body{height:100%}
body{
  margin:0; background:var(--bg); color:var(--text);
  font:var(--f-3)/1.55 var(--sans); font-variant-numeric:tabular-nums;
  -webkit-font-smoothing:antialiased; text-rendering:optimizeLegibility;
  overflow-wrap:anywhere;
}
h1,h2,h3,h4{margin:0;font-weight:600;letter-spacing:-.012em}
h1{font-size:var(--f-6);line-height:1.15;letter-spacing:-.028em}
h2{font-size:var(--f-4);line-height:1.3}
h3{font-size:var(--f-4)}
p{margin:0 0 var(--s-3);max-width:var(--measure)}
a{color:var(--live);text-underline-offset:2px}

/* Mono is the voice of evidence: measured values, paths, hashes, durations. */
code,.mono{font-family:var(--mono);font-variant-numeric:tabular-nums;font-size:.92em}

/* One label treatment, sentence case. The value beside it does the work. */
.eyebrow,.k,.growth .l{
  font-size:var(--f-1);line-height:1.4;letter-spacing:.01em;
  color:var(--muted);font-weight:500;
}
.muted{color:var(--muted)}
.unmeasured{color:var(--muted);opacity:.55;cursor:help;font-family:var(--mono)}

/* Keyboard users get the same affordances a pointer gets. */
:where(a,button,input,summary,[tabindex]):focus-visible{
  outline:2px solid var(--live); outline-offset:2px; border-radius:var(--r-sm);
}

.card{
  background:var(--surface); border:1px solid var(--border);
  border-radius:var(--r-md); padding:var(--s-5);
  transition:border-color var(--t-mid) var(--ease),
             box-shadow var(--t-mid) var(--ease),
             background var(--t-mid) var(--ease),
             opacity var(--t-mid) var(--ease);
}
.pill{
  display:inline-flex;align-items:center;gap:6px;
  padding:3px 10px;border-radius:var(--r-pill);
  border:1px solid var(--border); background:var(--surface-2);
  font-size:var(--f-1);font-weight:600;letter-spacing:.01em;color:var(--muted);
  white-space:nowrap;
}
.pill[data-tone=running]{color:var(--live);border-color:var(--live-soft)}
.pill[data-tone=complete]{color:var(--ok);border-color:var(--ok-soft)}
.pill[data-tone=blocked]{color:var(--warn);border-color:var(--warn-soft)}
.pill[data-tone=failed]{color:var(--danger);border-color:var(--danger-soft)}

.slots{display:grid;grid-template-columns:repeat(auto-fit,minmax(124px,1fr));gap:var(--s-4)}
.slot .v{
  font-family:var(--mono);font-size:var(--f-4);font-weight:500;
  margin-top:3px;letter-spacing:-.01em;line-height:1.25;
}

/* Tables are records. They scroll inside their own rail, never sideways
   against the page, and their header stays put while the rows move. */
.scroller{overflow-x:auto;overscroll-behavior-x:contain}
table{width:100%;border-collapse:collapse;font-size:var(--f-2)}
th,td{text-align:left;padding:9px var(--s-3);border-bottom:1px solid var(--border)}
th{
  color:var(--muted);font-weight:500;font-size:var(--f-1);letter-spacing:.01em;
  white-space:nowrap;
}
thead th{position:sticky;top:0;z-index:1;background:var(--bg)}
tbody tr:last-child :is(td,th){border-bottom:0}
td code{
  background:var(--surface-2);padding:2px 6px;border-radius:var(--r-sm);
  font-size:var(--f-1);
}

@media (prefers-reduced-motion: reduce){
  *,*::before,*::after{
    animation-duration:1ms !important; animation-iteration-count:1 !important;
    transition-duration:120ms !important; transition-property:opacity !important;
    scroll-behavior:auto !important;
  }
}
"""

JOURNEY_CSS = """
/* the spine */
.spine{position:relative;padding-left:34px;min-width:0}
.spine::before{
  content:"";position:absolute;left:11px;top:16px;bottom:16px;width:1px;
  background:linear-gradient(180deg,var(--border) 0%,var(--border) 70%,transparent 100%);
}
.stage{position:relative;margin-bottom:var(--s-3)}
.node{
  position:absolute;left:-34px;top:13px;width:24px;height:24px;border-radius:50%;
  border:1px solid var(--border);background:var(--bg);display:grid;place-items:center;
  transition:border-color var(--t-mid) var(--ease),background var(--t-mid) var(--ease);
}
.node svg{width:13px;height:13px;fill:none;stroke-width:2.6;stroke-linecap:round;
  stroke-linejoin:round;opacity:0;transition:opacity var(--t-fast) var(--ease)}
.ring{
  position:absolute;inset:-4px;border-radius:50%;border:1px solid transparent;
  border-top-color:var(--live);opacity:0;
}
.stage[data-state=running] .ring{opacity:1;animation:spin 2.4s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
.stage[data-state=complete] .node{border-color:var(--ok);background:var(--ok)}
.stage[data-state=complete] .node svg{opacity:1;stroke:#06220d}
.stage[data-state=running] .node{border-color:var(--live)}
.stage[data-state=blocked] .node{border-color:var(--warn)}
.stage[data-state=blocked] .node svg{opacity:1;stroke:var(--warn)}
.stage[data-state=failed] .node{border-color:var(--danger);background:var(--danger)}
.stage[data-state=failed] .node svg{opacity:1;stroke:#2a0a0a}

.stage .card{padding:var(--s-4) var(--s-5)}
.stage[data-state=waiting] .card{
  opacity:.45;background:transparent;border-color:transparent;padding:8px var(--s-5);
}
.stage[data-state=waiting] .body{display:none}
/* The one shadow on the page belongs to the one stage that is alive. */
.stage[data-state=running] .card{
  border-color:var(--live-soft);
  box-shadow:0 18px 44px -34px rgba(91,194,234,.9);
}
.stage[data-state=blocked] .card{border-color:var(--warn-soft)}
.stage[data-state=failed] .card{border-color:var(--danger-soft)}

.hd{display:flex;align-items:baseline;gap:var(--s-3);flex-wrap:wrap;min-height:24px}
.hd h3{font-weight:620}
.hd .role{color:var(--muted);font-size:var(--f-2);min-width:0}
.hd .right{margin-left:auto;display:flex;gap:var(--s-2);align-items:center;flex:none}
.hd .dur{font-family:var(--mono);font-size:var(--f-1);color:var(--muted)}

.body{margin-top:var(--s-4)}
@keyframes reveal{from{opacity:0;transform:translateY(-6px)}to{opacity:1;transform:none}}
.note{margin-top:var(--s-3);font-size:var(--f-2);color:var(--muted);
  line-height:1.55;max-width:var(--measure)}

/* the tournament: three designs compete, one is merged */
.lenses{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:var(--s-3)}
.lens{
  border:1px solid var(--border);border-radius:var(--r-sm);padding:var(--s-3);
  background:var(--surface-2);
  transition:opacity var(--t-mid) var(--ease),border-color var(--t-mid) var(--ease),
             box-shadow var(--t-mid) var(--ease);
}
.lens .n{font-weight:600;font-size:var(--f-2);text-transform:capitalize;display:flex;
  align-items:center;gap:6px}
.lens .s{font-size:var(--f-1);color:var(--muted);margin-top:4px;font-family:var(--mono)}
.lens[data-winner=true]{border-color:var(--live-soft)}
.lens[data-dim=true]{opacity:.5}
.star{color:var(--live)}

/* governance moments: the loudest thing on the page */
.moment{
  position:relative;margin:0 0 var(--s-3) 0;
  border:1px solid var(--danger-soft);border-left:3px solid var(--danger);
  border-radius:0 var(--r-sm) var(--r-sm) 0;
  background:rgba(240,83,61,.06);
  padding:var(--s-3) var(--s-4);
  animation:land 320ms var(--ease) both;
}
@keyframes land{from{opacity:0;transform:scale(.99)}to{opacity:1;transform:none}}
.moment::before{
  content:"";position:absolute;left:-23px;top:18px;width:23px;height:1px;
  background:var(--danger-soft);
}
.moment .mnode{
  position:absolute;left:-34px;top:11px;width:24px;height:24px;border-radius:50%;
  border:1px solid var(--danger);background:var(--bg);display:grid;place-items:center;
  font-size:12px;line-height:1;
}
.moment h4{margin:0;font-size:var(--f-2);font-weight:650;color:#FFB3A6}
.moment[data-tone=warn]{
  border-color:var(--warn-soft);border-left-color:var(--warn);
  background:rgba(227,160,8,.06);
}
.moment[data-tone=warn] h4{color:#F5CE7A}
.moment[data-tone=warn]::before{background:var(--warn-soft)}
.moment[data-tone=warn] .mnode{border-color:var(--warn)}
.moment ul{margin:var(--s-2) 0 0;padding:0;list-style:none}
.moment li{display:flex;gap:10px;padding:3px 0;font-size:var(--f-2);
  align-items:baseline;flex-wrap:wrap}
.moment li .verb{
  font-size:var(--f-1);font-weight:700;letter-spacing:.02em;color:var(--danger);
  flex:none;width:58px;
}
.moment li[data-ev=REQUEST_FILE] .verb{color:var(--warn)}
.moment li .tgt{font-family:var(--mono);color:var(--text);min-width:0;
  word-break:break-all}
.moment li .why{color:var(--muted)}

/* the growth strip: what the run produced, drawn by both pages */
.growth{display:flex;gap:var(--s-5) var(--s-6);flex-wrap:wrap;margin-top:var(--s-4)}
.growth div{display:flex;flex-direction:column-reverse;gap:2px}
.growth .n{font-family:var(--mono);font-size:var(--f-5);font-weight:500;
  letter-spacing:-.02em;line-height:1.15}
"""

# Stroke-only glyphs on a 24-box, drawn at 1.5px. Inline because the page
# fetches nothing.
PANELS_CSS = """
/* -- run intelligence -------------------------------------------------------
   The measurements the journey itself has no room for. Every figure in this
   deck was derived in cf_events.py under test; these rules render it and
   never recompute it, so a panel cannot disagree with the spine above it.
   Shared by import for the same reason the journey is: the live page and the
   run report draw one deck in two tenses. */
.intel{
  display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));
  gap:var(--s-4);
}
.intel-head{
  display:flex;align-items:baseline;justify-content:space-between;
  gap:var(--s-3);flex-wrap:wrap;margin-bottom:var(--s-3);
}
.intel-note{font-size:var(--f-1);color:var(--muted);margin:0;max-width:none}

.panel{
  background:var(--surface);border:1px solid var(--border);
  border-radius:var(--r-md);padding:var(--s-4);min-width:0;
}
.panel > h3{
  font-size:var(--f-2);font-weight:600;letter-spacing:.01em;
  display:flex;align-items:center;justify-content:space-between;gap:var(--s-2);
}
.panel .why{
  font-size:var(--f-1);color:var(--muted);line-height:1.45;
  margin:6px 0 var(--s-3);max-width:none;
}
.panel .slots{gap:var(--s-3)}
.panel .slot .v{font-size:var(--f-3)}
.panel table{margin-top:var(--s-2)}
.panel table th,.panel table td{padding:6px var(--s-2)}
.panel--wide{grid-column:1/-1}

/* a proportional bar - one row, segments sized by share of the whole */
.bar{
  display:flex;height:8px;border-radius:var(--r-pill);overflow:hidden;
  background:var(--surface-2);margin:var(--s-3) 0 var(--s-2);
}
.bar span{min-width:2px;background:var(--border)}
.bar span[data-tone=ok]{background:var(--ok)}
.bar span[data-tone=warn]{background:var(--warn)}
.bar span[data-tone=danger]{background:var(--danger)}
.bar span[data-tone=live]{background:var(--live)}
.legend{
  display:flex;flex-wrap:wrap;gap:var(--s-1) var(--s-3);
  font-size:var(--f-1);color:var(--muted);
}
.legend span{display:inline-flex;align-items:center;white-space:nowrap}
.legend i{width:8px;height:8px;border-radius:2px;display:inline-block;margin-right:6px;
  background:var(--border)}
.legend i[data-tone=ok]{background:var(--ok)}
.legend i[data-tone=warn]{background:var(--warn)}
.legend i[data-tone=danger]{background:var(--danger)}
.legend i[data-tone=live]{background:var(--live)}
.legend b{color:var(--text);font-weight:500;font-family:var(--mono);margin-right:4px}

/* an inline meter, for a magnitude that belongs beside its own number */
.meter{
  display:block;height:4px;border-radius:var(--r-pill);
  background:var(--surface-2);margin-top:5px;min-width:40px;
}
.meter i{
  display:block;height:100%;border-radius:var(--r-pill);
  background:var(--live);opacity:.8;
}
.meter[data-tone=warn] i{background:var(--warn)}

/* the affinity matrix - task against task, shaded by shared files */
.matrix{
  display:grid;gap:2px;margin-top:var(--s-3);
  font-family:var(--mono);font-size:var(--f-1);
}
.matrix div{
  display:flex;align-items:center;justify-content:center;min-height:26px;
  border-radius:var(--r-sm);background:var(--surface-2);color:var(--muted);
}
.matrix .hd{background:transparent;color:var(--muted);font-weight:600}
.matrix .self{background:transparent;color:var(--border)}
.matrix [data-level="1"]{background:rgba(227,160,8,.16);color:var(--text)}
.matrix [data-level="2"]{background:rgba(227,160,8,.32);color:var(--text)}
.matrix [data-level="3"]{background:rgba(240,83,61,.34);color:var(--text)}

/* a list of named findings - failed checks, identical scopes */
.checks{list-style:none;margin:var(--s-2) 0 0;padding:0;display:grid;gap:7px}
.checks li{
  display:grid;grid-template-columns:auto minmax(0,1fr);gap:var(--s-2);
  align-items:start;font-size:var(--f-2);line-height:1.45;
}
.checks .mk{font-family:var(--mono);color:var(--danger)}
.checks[data-tone=ok] .mk{color:var(--ok)}
.checks[data-tone=warn] .mk{color:var(--warn)}

/* one line that states a condition and its tone */
.status{
  display:flex;align-items:center;gap:var(--s-2);
  font-size:var(--f-2);margin-top:var(--s-2);
}
.status i{width:8px;height:8px;border-radius:50%;flex:none;background:var(--muted)}
.status[data-tone=ok] i{background:var(--ok)}
.status[data-tone=warn] i{background:var(--warn)}
.status[data-tone=danger] i{background:var(--danger)}
.status b{font-weight:600}
"""

ICONS = {
    "check": "M20 6 9 17l-5-5",
    "shield": "M12 3l7 3v6c0 4.5-3 7.7-7 9-4-1.3-7-4.5-7-9V6z",
    "deny": "M12 3a9 9 0 100 18 9 9 0 000-18zM6 6l12 12",
    "play": "M7 4v16l13-8z",
    "pause": "M8 4v16M16 4v16",
    "replay": "M3 12a9 9 0 109-9 9 9 0 00-7 3.4M3 3v5h5",
}


def page_css():
    """The complete stylesheet both renderers start from."""
    return TOKENS + BASE_CSS + PANELS_CSS


def journey_css():
    """The build journey itself - spine, stage cards, tournament, moments.

    Shared deliberately. The live storyboard and the finished run report draw
    the same journey in two tenses, and a second copy of these rules is the
    thing that would let them drift apart.
    """
    return page_css() + JOURNEY_CSS

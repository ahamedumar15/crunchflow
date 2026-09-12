#!/usr/bin/env python3
"""cf_ui.py - the CrunchFlow design system, defined once.

The live storyboard and the final dashboard are the same product in two
tenses. They therefore share one palette, one type scale, one card and one set
of state colours, and they share them by importing this module rather than by
two authors agreeing to keep two stylesheets in step. A test asserts the token
block is byte-identical in both rendered pages.

Zero network: no CDN, no webfont, no @import. The type stack resolves to SF Pro
on macOS, Segoe UI Variable on Windows and Inter where it is installed locally,
which is the same visual register with no dependency.
"""

TOKENS = """
:root{
  color-scheme: dark;
  --bg:#0B1020; --surface:#121A2B; --border:#25314D;
  --primary:#4F8CFF; --ok:#22C55E; --warn:#F59E0B; --danger:#EF4444;
  --text:#E6ECFF; --muted:#94A3B8;

  --surface-2:#162034;
  --sans:ui-sans-serif,-apple-system,"Segoe UI Variable Display","Segoe UI",Inter,Roboto,system-ui,sans-serif;
  --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;

  --r-sm:8px; --r-md:12px; --r-lg:16px;
  --s-1:4px; --s-2:8px; --s-3:12px; --s-4:16px; --s-5:24px; --s-6:32px; --s-7:48px;

  --ease:cubic-bezier(.22,1,.36,1);
  --t-fast:240ms; --t-mid:420ms; --t-slow:600ms;
}
"""

BASE_CSS = """
*,*::before,*::after{box-sizing:border-box}
html,body{height:100%}
body{
  margin:0; background:var(--bg); color:var(--text);
  font:15px/1.55 var(--sans); font-variant-numeric:tabular-nums;
  -webkit-font-smoothing:antialiased; text-rendering:optimizeLegibility;
}
h1,h2,h3{margin:0;font-weight:600;letter-spacing:-.011em}
a{color:var(--primary)}
code,.mono{font-family:var(--mono);font-size:.92em}

.eyebrow{
  font-size:11px;letter-spacing:.14em;text-transform:uppercase;
  color:var(--muted);font-weight:600;
}
.muted{color:var(--muted)}
.unmeasured{color:var(--muted);opacity:.5;cursor:help}

.card{
  background:var(--surface); border:1px solid var(--border);
  border-radius:var(--r-lg); padding:var(--s-5);
  transition:border-color var(--t-mid) var(--ease),
             box-shadow var(--t-mid) var(--ease),
             background var(--t-mid) var(--ease),
             opacity var(--t-mid) var(--ease);
}
.pill{
  display:inline-flex;align-items:center;gap:6px;
  padding:3px 10px;border-radius:999px;
  border:1px solid var(--border); background:var(--surface-2);
  font-size:11px;font-weight:600;letter-spacing:.04em;color:var(--muted);
  white-space:nowrap;
}
.pill[data-tone=running]{color:var(--primary);border-color:rgba(79,140,255,.45)}
.pill[data-tone=complete]{color:var(--ok);border-color:rgba(34,197,94,.40)}
.pill[data-tone=blocked]{color:var(--warn);border-color:rgba(245,158,11,.45)}
.pill[data-tone=failed]{color:var(--danger);border-color:rgba(239,68,68,.45)}

.slots{display:grid;grid-template-columns:repeat(auto-fit,minmax(132px,1fr));gap:var(--s-4)}
.slot .k{font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}
.slot .v{font-size:20px;font-weight:650;margin-top:2px;letter-spacing:-.02em}

@media (prefers-reduced-motion: reduce){
  *,*::before,*::after{
    animation-duration:1ms !important; animation-iteration-count:1 !important;
    transition-duration:120ms !important; transition-property:opacity !important;
    scroll-behavior:auto !important;
  }
}
"""

JOURNEY_CSS = """
/* ── the spine ───────────────────────────────────────────────────── */
.spine{position:relative;padding-left:36px;min-width:0}
.spine::before{
  content:"";position:absolute;left:11px;top:16px;bottom:16px;width:2px;
  background:linear-gradient(180deg,var(--border) 0%,var(--border) 70%,transparent 100%);
}
.stage{position:relative;margin-bottom:var(--s-4)}
.node{
  position:absolute;left:-36px;top:13px;width:24px;height:24px;border-radius:50%;
  border:2px solid var(--border);background:var(--bg);display:grid;place-items:center;
  transition:border-color var(--t-mid) var(--ease),background var(--t-mid) var(--ease);
}
.node svg{width:13px;height:13px;fill:none;stroke-width:2.6;stroke-linecap:round;
  stroke-linejoin:round;opacity:0;transition:opacity var(--t-fast) var(--ease)}
.ring{
  position:absolute;inset:-5px;border-radius:50%;border:2px solid transparent;
  border-top-color:var(--primary);opacity:0;
}
.stage[data-state=running] .ring{opacity:1;animation:spin 2.4s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
.stage[data-state=complete] .node{border-color:var(--ok);background:var(--ok)}
.stage[data-state=complete] .node svg{opacity:1;stroke:#04210f}
.stage[data-state=running] .node{border-color:var(--primary)}
.stage[data-state=blocked] .node{border-color:var(--warn)}
.stage[data-state=blocked] .node svg{opacity:1;stroke:var(--warn)}
.stage[data-state=failed] .node{border-color:var(--danger);background:var(--danger)}
.stage[data-state=failed] .node svg{opacity:1;stroke:#2a0a0a}

.stage .card{padding:var(--s-4) var(--s-5)}
.stage[data-state=waiting] .card{
  opacity:.42;background:transparent;border-color:transparent;padding:9px var(--s-5);
}
.stage[data-state=waiting] .body{display:none}
.stage[data-state=running] .card{
  border-color:rgba(79,140,255,.42);
  box-shadow:0 0 0 1px rgba(79,140,255,.08),0 22px 50px -34px rgba(79,140,255,.95);
}
.stage[data-state=blocked] .card{
  border-color:rgba(245,158,11,.45);
  box-shadow:0 22px 50px -36px rgba(245,158,11,.8);
}
.stage[data-state=failed] .card{border-color:rgba(239,68,68,.5)}

.hd{display:flex;align-items:center;gap:var(--s-3);min-height:24px}
.hd h3{font-size:15px;font-weight:620}
.hd .role{color:var(--muted);font-size:12px}
.hd .right{margin-left:auto;display:flex;gap:var(--s-2);align-items:center;flex:none}
.hd .dur{font-family:var(--mono);font-size:11px;color:var(--muted);opacity:.75}
.stage[data-state=running] .pill[data-tone=running]{animation:breathe 2s ease-in-out infinite}
@keyframes breathe{0%,100%{opacity:1}50%{opacity:.58}}

.body{margin-top:var(--s-4);animation:reveal var(--t-mid) var(--ease) both 160ms}
@keyframes reveal{from{opacity:0;transform:translateY(-7px)}to{opacity:1;transform:none}}
.note{margin-top:var(--s-3);font-size:12px;color:var(--muted);line-height:1.5}
.sha{font-family:var(--mono);font-size:12px;word-break:break-all;color:var(--text);opacity:.82}
.cmd{font-family:var(--mono);font-size:12px;color:var(--text);opacity:.82}

/* the tournament */
.lenses{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:var(--s-3)}
.lens{
  border:1px solid var(--border);border-radius:var(--r-md);padding:var(--s-3);
  background:var(--surface-2);
  transition:opacity var(--t-mid) var(--ease),border-color var(--t-mid) var(--ease),
             transform var(--t-mid) var(--ease),box-shadow var(--t-mid) var(--ease);
}
.lens .n{font-weight:650;font-size:13px;text-transform:capitalize;display:flex;
  align-items:center;gap:6px}
.lens .s{font-size:11px;color:var(--muted);margin-top:3px}
.lens[data-winner=true]{
  border-color:rgba(79,140,255,.6);transform:translateY(-3px);
  box-shadow:0 16px 34px -24px rgba(79,140,255,.95);
}
.lens[data-dim=true]{opacity:.52}
.star{color:var(--primary)}

/* ── governance moments ──────────────────────────────────────────── */
.moment{
  position:relative;margin:0 0 var(--s-4) 0;
  border:1px solid rgba(239,68,68,.34);border-radius:var(--r-md);
  background:linear-gradient(180deg,rgba(239,68,68,.10),rgba(239,68,68,0));
  padding:var(--s-3) var(--s-4);
  animation:land 320ms var(--ease) both;
}
@keyframes land{from{opacity:0;transform:scale(.985)}to{opacity:1;transform:none}}
.moment::before{
  content:"";position:absolute;left:-36px;right:100%;top:18px;width:26px;height:1px;
  background:rgba(239,68,68,.45);
}
.moment .mnode{
  position:absolute;left:-36px;top:11px;width:24px;height:24px;border-radius:50%;
  border:2px solid rgba(239,68,68,.7);background:var(--bg);display:grid;place-items:center;
  font-size:12px;line-height:1;
}
.moment h4{margin:0;font-size:13px;font-weight:650;color:#ffc0c0}
.moment[data-tone=warn]{
  border-color:rgba(245,158,11,.34);
  background:linear-gradient(180deg,rgba(245,158,11,.10),rgba(245,158,11,0));
}
.moment[data-tone=warn] h4{color:#ffd89a}
.moment[data-tone=warn]::before{background:rgba(245,158,11,.45)}
.moment[data-tone=warn] .mnode{border-color:rgba(245,158,11,.7)}
.moment ul{margin:var(--s-2) 0 0;padding:0;list-style:none}
.moment li{display:flex;gap:10px;padding:3px 0;font-size:12px;align-items:baseline}
.moment li .verb{
  font-size:10px;font-weight:700;letter-spacing:.06em;color:var(--danger);
  flex:none;width:58px;
}
.moment li[data-ev=REQUEST_FILE] .verb{color:var(--warn)}
.moment li .tgt{font-family:var(--mono);color:var(--text);opacity:.88;word-break:break-all}
.moment li .why{color:var(--muted);opacity:.85}
"""

# Stroke-only glyphs on a 24-box, drawn at 1.5px. Inline because the page
# fetches nothing.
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
    return TOKENS + BASE_CSS


def journey_css():
    """The build journey itself - spine, stage cards, tournament, moments.

    Shared deliberately. The live storyboard and the finished run report draw
    the same journey in two tenses, and a second copy of these rules is the
    thing that would let them drift apart.
    """
    return page_css() + JOURNEY_CSS

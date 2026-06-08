#!/usr/bin/env python3
"""mcptax dashboard — a local, interactive web view of your MCP token budget.

    python dashboard.py            # analyze, open browser, serve until Ctrl-C

Shows, in the browser:
  - global context-token cost, and per-project fixed cost (global + local servers)
  - each server's scope (global / local / both), token cost, real usage count
  - a 4-way recommendation (delete / consider / keep / unknown)
  - a Delete button per server -> safely edits ~/.claude.json (backup + atomic).

Config path is overridable via $MCPTAX_CONFIG (used by the tests so deletes never
touch your real config).
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analyze as analyzer
import panorama as pano

_PANO_CACHE = None


def _get_panorama(refresh=False):
    global _PANO_CACHE
    if refresh or _PANO_CACHE is None:
        _PANO_CACHE = pano.analyze()
    return _PANO_CACHE

CONFIG_PATH = os.environ.get("MCPTAX_CONFIG", os.path.expanduser("~/.claude.json"))

# The page sends a heartbeat every few seconds; if it stops (tab closed), the
# server shuts itself down after IDLE_TIMEOUT — no lingering background process.
# Default 600s (10 min): browsers throttle background-tab timers to ~once/min, so a
# shorter window kills the server whenever you switch tabs for a bit. The frontend
# also detects a dead backend and shows a Retry overlay. Override w/ MCPTAX_IDLE.
IDLE_TIMEOUT = float(os.environ.get("MCPTAX_IDLE", "600"))
_LAST_SEEN = time.time()
_SEEN_LOCK = threading.Lock()


def _touch():
    global _LAST_SEEN
    with _SEEN_LOCK:
        _LAST_SEEN = time.time()


# All safe config writes live in edits.py (backup + atomic + preserve-other-keys).
import edits
from edits import delete_server_safely  # re-export (tests call dashboard.delete_server_safely)


# ---------------------------------------------------------------------------
# HTML  (English UI, styled after microsoft.github.io/SkillOpt)
# ---------------------------------------------------------------------------
PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Context Token Budget · mcptax</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,400..700&family=Inter:wght@300;400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet">
<style>
:root{
 --paper:#f8f9fc;--paper2:#eef2ff;--ink:#1e293b;--muted:#64748b;--quiet:#94a3b8;
 --line:#e2e8f0;--line2:#c7d2fe;--panel:#fff;
 --blue:#4f46e5;--teal:#0ea5e9;--pink:#ec4899;--gold:#f59e0b;--green:#16a34a;--violet:#7c3aed;
 --shadow:0 12px 30px rgba(79,70,229,.10);
 --display:"Fraunces",Georgia,serif;
 --sans:"Inter",-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
 --mono:"JetBrains Mono","SFMono-Regular",Consolas,monospace;
 --grad:linear-gradient(110deg,#0ea5e9,#4f46e5 28%,#7c3aed 52%,#ec4899 78%,#f59e0b);
 --accent:linear-gradient(135deg,#4f46e5,#7c3aed 56%,#ec4899);
}
*{box-sizing:border-box}
body{margin:0;color:var(--ink);font-family:var(--sans);font-size:14px;line-height:1.55;
 background:linear-gradient(160deg,#eef2ff 0%,#f8f9fc 42%,#eef2ff 100%);
 min-height:100vh;-webkit-font-smoothing:antialiased}
.wrap{max-width:1400px;margin:0 auto;padding:42px 32px 90px}
.eyebrow{display:inline-block;font-size:11px;font-weight:600;letter-spacing:.12em;
 text-transform:uppercase;color:var(--violet);background:#fff;border:1px solid var(--line2);
 padding:5px 13px;border-radius:999px;box-shadow:var(--shadow)}
h1{font-family:var(--display);font-weight:600;font-size:46px;line-height:1.05;margin:20px 0 6px;
 background:var(--grad);-webkit-background-clip:text;background-clip:text;color:transparent;
 letter-spacing:-.01em}
.sub{color:var(--muted);margin:0 0 32px;font-size:15px}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin-bottom:40px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:18px;padding:20px;
 box-shadow:var(--shadow)}
.card .n{font-family:var(--display);font-weight:600;font-size:34px;line-height:1}
.card .l{color:var(--muted);font-size:12.5px;margin-top:9px}
.card.hot .n{color:var(--pink)} .card.warn .n{color:var(--gold)}
section{background:var(--panel);border:1px solid var(--line);border-radius:18px;
 box-shadow:var(--shadow);padding:6px 4px;margin-bottom:26px;overflow:hidden}
.shead{display:flex;align-items:center;justify-content:space-between;
 flex-wrap:wrap;gap:8px;padding:16px 20px 8px}
.shead h2{font-size:13px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;
 color:var(--ink);margin:0}
.legend{font-size:12px;color:var(--muted)}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin:0 5px 0 14px;vertical-align:middle}
table{width:100%;border-collapse:collapse}
th,td{text-align:left;padding:11px 20px;border-top:1px solid var(--line)}
thead th{border-top:none;color:var(--quiet);font-weight:600;font-size:11px;
 letter-spacing:.06em;text-transform:uppercase}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;font-family:var(--mono)}
tbody tr:hover{background:#fafbff}
.name{font-weight:600}
.tag{display:inline-block;padding:2px 11px;border-radius:999px;font-size:11px;font-weight:600}
.t-delete{background:rgba(236,72,153,.12);color:var(--pink)}
.t-consider{background:rgba(245,158,11,.16);color:#b45309}
.t-keep{background:rgba(22,163,74,.12);color:var(--green)}
.t-unknown{background:rgba(148,163,184,.18);color:var(--muted)}
.scope{color:var(--muted);font-size:12.5px}
.mono{font-family:var(--mono);font-size:12px}
button.del{background:#fff;border:1px solid var(--line);color:var(--muted);font-family:var(--sans);
 font-size:12px;border-radius:999px;padding:5px 14px;cursor:pointer;transition:.15s}
button.del:hover{border-color:transparent;color:#fff;background:var(--accent);box-shadow:var(--shadow)}
.note{color:var(--muted);font-size:12.5px;line-height:1.85;margin:8px 6px 0}
.note code{font-family:var(--mono);background:var(--paper2);padding:1px 6px;border-radius:6px;font-size:11px}
#toast{position:fixed;left:50%;bottom:28px;transform:translateX(-50%) translateY(8px);
 background:#fff;border:1px solid var(--line2);color:var(--ink);padding:11px 18px;
 border-radius:12px;box-shadow:var(--shadow);opacity:0;transition:.2s;pointer-events:none;font-size:13px}
#toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
@media(max-width:820px){.cards{grid-template-columns:repeat(2,1fr)}h1{font-size:36px}}
@keyframes mcpspin{to{transform:rotate(360deg)}}
#loading{position:fixed;inset:0;z-index:60;display:flex;flex-direction:column;align-items:center;
 justify-content:center;gap:16px;background:rgba(248,249,252,.92);backdrop-filter:blur(4px)}
#loading.hide{display:none}
#loading .spinner{width:48px;height:48px;border:4px solid var(--line2);border-top-color:var(--blue);
 border-radius:50%;animation:mcpspin .75s linear infinite}
#loading .msg{font-family:var(--display);font-size:19px;color:var(--ink);font-weight:600}
#loading .sub2{color:var(--muted);font-size:13px;margin-top:-6px}
#offline{position:fixed;inset:0;z-index:70;display:none;flex-direction:column;align-items:center;
 justify-content:center;gap:14px;text-align:center;padding:24px;background:rgba(248,249,252,.96);backdrop-filter:blur(5px)}
#offline.show{display:flex}
#offline .ic{font-size:42px;line-height:1}
#offline .msg{font-family:var(--display);font-size:22px;color:var(--ink);font-weight:600}
#offline .sub2{color:var(--muted);font-size:13.5px;max-width:460px;line-height:1.75}
#offline code{font-family:var(--mono);background:var(--paper2);padding:2px 7px;border-radius:6px;font-size:12px}
#offline button{margin-top:6px;background:var(--accent);color:#fff;border:none;font-family:var(--sans);
 font-size:14px;font-weight:600;border-radius:999px;padding:10px 28px;cursor:pointer;box-shadow:var(--shadow)}
#offline button:disabled{opacity:.55;cursor:default}
</style></head><body>
<div id="loading"><div class="spinner"></div>
 <div class="msg" id="loadingmsg">Auditing your context budget…</div>
 <div class="sub2" id="loadingsub">Measuring every extension that loads each turn — a few seconds.</div></div>
<div id="offline"><div class="ic">🔌</div>
 <div class="msg">Lost connection to mcptax</div>
 <div class="sub2">The local server isn’t responding — it auto-stops after a long idle. Restart it with <code>/mcptax</code> (or <code>bash open-dashboard.sh</code>), then hit Retry.</div>
 <div class="sub2" id="offnote" style="color:var(--pink);min-height:18px"></div>
 <button id="retrybtn" onclick="retryConn()">Retry</button></div>
<div class="wrap">
<div style="display:inline-flex;gap:4px;background:#fff;border:1px solid #e2e8f0;border-radius:999px;padding:4px;box-shadow:0 12px 30px rgba(79,70,229,.10);margin-bottom:24px">
 <a href="/" style="padding:8px 22px;border-radius:999px;text-decoration:none;font-weight:600;font-size:13px;background:linear-gradient(135deg,#4f46e5,#7c3aed 56%,#ec4899);color:#fff">Budget</a>
 <a href="/panorama" style="padding:8px 22px;border-radius:999px;text-decoration:none;font-weight:600;font-size:13px;color:#64748b">Panorama · all sessions</a></div>
<span class="eyebrow">Always-On Context-Token Audit</span>
<h1>Context Token Budget</h1>
<p class="sub" id="sub"></p>
<div style="background:#fff;border:1px solid #e2e8f0;border-left:4px solid #7c3aed;border-radius:14px;padding:16px 20px;margin-bottom:24px;box-shadow:0 12px 30px rgba(79,70,229,.10);font-size:13.5px;line-height:1.7">
 <div style="font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:#7c3aed;font-weight:700;margin-bottom:8px">How to read this page</div>
 Every MCP server, plugin and skill you install quietly adds its definitions to the model's context on <b>every turn</b> (one request → response) — a fixed cost you pay <b>whether or not you use it</b>. This page measures that always-on cost per item from its <b>real schema</b>, cross-checks it against <b>how often you actually called it</b> (mined from your session history), and lets you prune the dead weight — every change is <b>reversible</b>.
 <div style="margin-top:10px"><b>What to do:</b> find rows that cost many tokens but show <b>0 or very few Calls</b> — those get tagged <span class="tag t-delete">Remove</span> / <span class="tag t-consider">Review</span> and are safe to cut. <span class="tag t-keep">Keep</span> = actively used. <span class="tag t-unknown">Unknown</span> or <b>—</b> = the server was offline, so its cost couldn't be measured (start it, then hit ↻ Refresh).</div>
 <div style="margin-top:10px"><b>The sections below:</b> <b>MCP servers</b> (usually the biggest cost) · <b>Plugins</b> (bundles of servers + skills you can switch off together) · <b>Skills</b> · <b>Per-project cost</b> (what each project pays) · <b>Other consumers</b> (non-MCP things like CLAUDE.md that also sit in context every turn).</div>
</div>
<a href="/panorama" style="display:flex;align-items:center;justify-content:space-between;gap:16px;
 text-decoration:none;background:linear-gradient(135deg,#4f46e5,#7c3aed 56%,#ec4899);color:#fff;
 border-radius:16px;padding:16px 22px;margin-bottom:26px;box-shadow:0 12px 30px rgba(79,70,229,.20)">
 <span><b style="font-size:15px">📊 Token Panorama — your real spend across every session</b><br>
 <span style="opacity:.92;font-size:13px">total tokens, list-price cost, and breakdowns by project / model / month / hour / tool</span></span>
 <span style="font-size:22px;flex:none">→</span></a>
<div class="cards" id="cards"></div>
<div id="banner" style="display:none;background:#ecfdf5;border:1px solid #6ee7b7;color:#065f46;
 border-radius:12px;padding:11px 16px;margin-bottom:20px;font-size:13px">
 <span id="bannermsg"></span>
 <button class="del" id="undobtn" style="margin-left:10px" onclick="undo()">Undo</button>
 <span style="color:#047857;margin-left:8px">· run <code>/reload-plugins</code> or restart to apply</span></div>

<section>
 <div class="shead"><h2>MCP servers</h2><div class="legend">
  <span class="dot" style="background:#ec4899"></span>Remove · never called
  <span class="dot" style="background:#f59e0b"></span>Review · rarely used
  <span class="dot" style="background:#16a34a"></span>Keep · in use
  <span style="margin-left:12px">— = offline, not measured (start it &amp; Refresh)</span>
  <button class="del" id="refresh" style="margin-left:14px" onclick="load(true)">↻ Refresh</button></div></div>
 <table><thead><tr><th>Server</th><th>Installed in</th><th class="num">Tools</th>
  <th class="num">~Tokens/turn</th><th class="num">Calls</th><th>Suggestion</th><th></th></tr></thead>
  <tbody id="srv"></tbody></table>
</section>

<section>
 <div class="shead"><h2>Plugins</h2><div class="legend">disabling a plugin turns off all its MCP servers + skills at once · reversible</div></div>
 <table><thead><tr><th>Plugin</th><th class="num">~Tokens (always on)</th><th>Contributes</th><th>State</th><th></th></tr></thead>
  <tbody id="plugins"></tbody></table></section>

<section>
 <div class="shead"><h2>Skills</h2><div class="legend">each skill's name+description sit in context every turn. <b>on</b> = full · <b>name-only</b> = drop the description (still usable via /) · <b>manual-only</b> = only via / (hidden from the model) · <b>off</b> = disabled · all reversible</div></div>
 <table><thead><tr><th>Skill</th><th>Source</th><th class="num">~Tokens</th><th>State</th><th></th></tr></thead>
  <tbody id="skills"></tbody></table></section>

<section>
 <div class="shead"><h2>Per-project cost</h2></div>
 <div id="projsum" style="padding:4px 20px 18px;line-height:1.95;font-size:13.5px"></div>
</section>

<section>
 <div class="shead"><h2>Other context consumers (not MCP)</h2>
  <div class="legend">other things that sit in context every turn besides MCP servers</div></div>
 <table><thead><tr><th>Extension</th><th class="num">~Tokens (always on)</th><th>Notes</th></tr></thead>
  <tbody id="extras"></tbody></table></section>

<p class="note" id="note"></p>
</div><div id="toast"></div>
<script>
const $=id=>document.getElementById(id);
const fmt=n=>n.toLocaleString();
function toast(m){const t=$('toast');t.textContent=m;t.classList.add('show');
 setTimeout(()=>t.classList.remove('show'),2800);}
function render(d){
  const s=d.summary, over=s.total_tools>s.danger_threshold;
  $('sub').textContent=`${s.total_servers} servers · ${s.measured_count} measured from schema · ${s.unmeasured_count} offline (—) · tokenizer: ${s.token_method}`;
  $('cards').innerHTML=`
   <div class="card" title="Sum of every reachable server's tool definitions — added to the model's context on every turn"><div class="n">${fmt(s.total_tokens)}</div><div class="l">total context tax / turn (est)</div></div>
   <div class="card" title="Global servers load in every project, so this is the baseline every project pays"><div class="n">${fmt(s.global_tokens)}</div><div class="l">always-on baseline · every project</div></div>
   <div class="card ${s.deletable?'hot':''}" title="Tokens from servers that have a measured cost but were never called in your history"><div class="n">${fmt(s.deletable_tokens)}</div><div class="l">reclaimable now · ${s.deletable} never used</div></div>
   <div class="card ${over?'warn':''}" title="Total tools the model sees at once; past ~${s.danger_threshold}, tool-selection accuracy degrades"><div class="n">${s.total_tools}${over?' ⚠':''}</div><div class="l">tools the model sees · warn &gt; ${s.danger_threshold}</div></div>`;
  const order={delete:0,consider:1,unknown:2,keep:3,disabled:4};
  const CAT={delete:'Remove',consider:'Review',keep:'Keep',unknown:'Unknown',disabled:'Disabled'};
  const SCOPE={global:'Global',local:'Local',both:'Global + Local'};
  const srv=[...d.servers].sort((a,b)=>(order[a.category]-order[b.category])||((b.tokens||0)-(a.tokens||0)));
  const SRC={live:'computed live from the tool schema',cached:'computed from the tool schema (cached from when it was reachable)',unknown:'not measured — server offline; start it and ↻ Refresh'};
  const shortp=p=>p.replace(/^\/(Users|home)\/[^/]+/,'~');   // full path, home shortened
  $('srv').innerHTML=srv.map(r=>{
    const tok=r.measured?fmt(r.tokens):'<span class="scope" title="start the server and Refresh to measure its real schema">—</span>';
    const tools=r.measured?r.tools:'—';
    const projs=(r.projects||[]);
    // one row per install location; "every project" servers get that row first
    const locs=[];
    if(r.scope==='plugin') locs.push(`<i title="enabled plugin — loaded in every project">every project (plugin: ${r.plugin})</i>`);
    else if(r.is_global) locs.push('<i title="user-scope: loaded in every project">every project (global)</i>');
    projs.forEach(p=>locs.push(`<span title="${p}">${shortp(p)}</span>`));
    if(!locs.length) locs.push('<span class="scope">—</span>');
    let buttons;
    if(r.scope==='plugin') buttons=`<span class="scope" title="bundled by the ${r.plugin} plugin — toggle it in the Plugins section below">${r.disabled?'disabled via plugin':'via '+r.plugin+' plugin ↓'}</span>`;
    else if(r.is_global) buttons=`<button class="del" title="remove only the global entry; keep it local where it's used" onclick="del('${r.name}',${r.calls},'global')">Make local</button> `
        +`<button class="del" onclick="del('${r.name}',${r.calls},'all')">Delete</button>`;
    else buttons=`<button class="del" onclick="del('${r.name}',${r.calls},'all')">Remove</button>`;
    const n=locs.length;
    return locs.map((loc,i)=> i===0
      ? `<tr><td class="name" rowspan="${n}">${r.name}</td><td class="scope">${loc}</td>`
        +`<td class="num" rowspan="${n}">${tools}</td>`
        +`<td class="num" rowspan="${n}" title="${SRC[r.source]||r.source}">${tok}</td>`
        +`<td class="num" rowspan="${n}">${fmt(r.calls)}</td>`
        +`<td rowspan="${n}"><span class="tag t-${r.category}">${CAT[r.category]}</span></td>`
        +`<td rowspan="${n}" style="white-space:nowrap">${buttons}</td></tr>`
      : `<tr><td class="scope">${loc}</td></tr>`
    ).join('');
  }).join('');
  // Per-project: the global server(s) are charged on EVERY project, so totals
  // look identical. Explain the shared baseline and surface only the differences.
  const gnames=d.servers.filter(r=>r.is_global&&r.measured).map(r=>r.name);
  const baseTok=d.servers.filter(r=>r.is_global&&r.measured).reduce((a,r)=>a+r.tokens,0);
  const adds=[], offline=[], none=[];
  d.projects.forEach(p=>{
    const local=p.local_servers.filter(s=>!gnames.includes(s));
    const delta=p.fixed_tokens-baseTok;
    if(delta>0) adds.push({n:p.name,d:delta,srv:local});
    else if(p.unmeasured>0) offline.push({n:p.name,srv:local});
    else none.push(p.name);
  });
  let h=`<p>You have <b>${gnames.length} global server${gnames.length===1?'':'s'}</b> (<b>${gnames.join(', ')||'none'}</b>) costing <b>${fmt(baseTok)} tok/turn</b>, charged on <i>every</i> project — that's why almost every project shows the same baseline. Each project then adds its own <b>local</b> servers on top:</p>`;
  if(adds.length) h+=`<p>🟢 <b>Adds measurable local servers:</b><br>`+adds.sort((a,b)=>b.d-a.d).map(a=>`&nbsp;&nbsp;<b>${a.n}</b>: +${fmt(a.d)} tok (${a.srv.join(', ')}) → <b>${fmt(baseTok+a.d)}/turn</b>`).join('<br>')+`</p>`;
  if(offline.length) h+=`<p>⚪ <b>Has local servers that are offline</b> — cost unknown until you start them &amp; ↻ Refresh:<br>`+offline.map(o=>`&nbsp;&nbsp;${o.n} <span class="scope">(${o.srv.join(', ')})</span>`).join('<br>')+`</p>`;
  if(none.length) h+=`<p>▫️ <b>Baseline only</b> (no extra local servers): ${none.join(', ')}</p>`;
  $('projsum').innerHTML=h;
  // plugins (disable = turn off all its MCP + skills at once, reversible)
  $('plugins').innerHTML=((d.plugins||[]).map(p=>{
    const st=p.enabled?'<span class="tag t-keep">enabled</span>':'<span class="tag t-unknown">disabled</span>';
    const btn=p.enabled
      ? `<button class="del" title="turn off the whole ${p.name} plugin" onclick="act({kind:'plugin',name:'${p.key}',enabled:false},'Disabled ${p.name} plugin')">Disable</button>`
      : `<button class="del" onclick="act({kind:'plugin',name:'${p.key}',enabled:true},'Enabled ${p.name}')">Enable</button>`;
    const contrib=[p.mcp_tokens?`MCP ~${fmt(p.mcp_tokens)}`:'', p.skills?`${p.skills} skills ~${fmt(p.skill_tokens)}`:''].filter(Boolean).join(' · ')||'—';
    return `<tr><td class="name">${p.name}</td><td class="num">${fmt(p.tokens)}</td><td class="scope">${contrib}</td><td>${st}</td><td>${btn}</td></tr>`;
  }).join(''))||'<tr><td class="scope">no plugins enabled</td><td></td><td></td><td></td><td></td></tr>';
  // skills (name-only keeps it usable, drops the description from context)
  const SK={'name-only':'name-only','user-invocable-only':'manual-only','off':'off'};
  $('skills').innerHTML=((d.skills||[]).map(sk=>{
    const off=sk.override!=='on';
    const st=off?`<span class="tag t-unknown">${SK[sk.override]||sk.override}</span>`:'<span class="tag t-keep">on</span>';
    const k=JSON.stringify(sk.key);
    const btn=off
      ? `<button class="del" onclick='act({kind:"skill",name:${k},value:"on"},"Restored ${sk.name}")'>Restore</button>`
      : `<button class="del" title="keep usable via /, drop the description from context" onclick='act({kind:"skill",name:${k},value:"name-only"},"Trimmed ${sk.name}")'>name-only</button> `
        +`<button class="del" onclick='act({kind:"skill",name:${k},value:"off"},"Disabled ${sk.name}")'>off</button>`;
    return `<tr><td class="name">${sk.name}</td><td class="scope">${sk.kind}${sk.plugin?' · '+sk.plugin:''}</td><td class="num">${fmt(sk.tokens)}</td><td>${st}</td><td style="white-space:nowrap">${btn}</td></tr>`;
  }).join(''))||'<tr><td class="scope">no personal/plugin skills found</td><td></td><td></td><td></td><td></td></tr>';
  const ex=d.extras||[];
  $('extras').innerHTML=(ex.length?ex.map(e=>
    `<tr><td class="name">${e.name}</td><td class="num">${e.tokens?fmt(e.tokens):'—'}</td><td class="scope">${e.note||''}</td></tr>`).join('')
    +`<tr><td class="name">Built-in tools + system prompt</td><td class="num scope">n/a</td><td class="scope">Anthropic-side, not on disk — not measurable here</td></tr>`
    :`<tr><td class="scope">none found</td><td></td><td></td></tr>`);
  $('note').innerHTML=
    `Each token figure is computed from the server's <b>real tool schema</b> (every tool's name + description + input schema), counted with the <b>${s.token_method}</b> tokenizer — no count-based guessing. `+
    `Offline servers show <b>—</b> (their schema can't be read); start one and hit <b>↻ Refresh</b> and its real cost is measured and cached, staying exact even after it goes offline again. `+
    `Deleting backs up <code>~/.claude.json</code>, then writes atomically.`;
}
function showLoading(msg,sub){if(msg)$('loadingmsg').textContent=msg;if(sub)$('loadingsub').textContent=sub;$('loading').classList.remove('hide');}
function hideLoading(){$('loading').classList.add('hide');}
async function load(refresh){
  const rb=$('refresh');
  if(rb){rb.textContent='↻ Refreshing…';rb.disabled=true;}
  showLoading(refresh?'Re-auditing your context budget…':'Auditing your context budget…',
    refresh?'Reconnecting to your servers and re-measuring — a few seconds.'
           :'Measuring every extension that loads each turn — a few seconds.');
  try{
    const d=await (await fetch(refresh?'/api/data?refresh=1':'/api/data')).json();
    render(d);
  }catch(e){
    showOffline('Couldn’t reach the local server — it may have stopped.');
  }finally{
    hideLoading();
    const b=$('refresh'); if(b){b.textContent='↻ Refresh';b.disabled=false;}
  }
}
async function pingAlive(){try{return (await fetch('/api/ping',{cache:'no-store'})).ok;}catch(e){return false;}}
function showOffline(note){$('offnote').textContent=note||'';$('offline').classList.add('show');}
function hideOffline(){$('offline').classList.remove('show');}
async function retryConn(){const b=$('retrybtn');b.disabled=true;b.textContent='Checking…';
  if(await pingAlive()){location.reload();}
  else{$('offnote').textContent='Still unreachable — start it with /mcptax, then Retry.';b.disabled=false;b.textContent='Retry';}}
// heartbeat: keeps the server alive while the tab is open, and notices if it dies.
let _missed=0;
async function beat(){if(await pingAlive()){_missed=0;hideOffline();}else if(++_missed>=2){showOffline();}}
setInterval(beat,5000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)beat();});
// intercept internal nav so a dead backend shows the Retry overlay, not the browser's error page.
document.addEventListener('click',async e=>{
  if(e.metaKey||e.ctrlKey||e.shiftKey||e.altKey)return;
  const a=e.target.closest&&e.target.closest('a[href^="/"]');if(!a)return;
  e.preventDefault();const href=a.getAttribute('href');
  if(await pingAlive()){location.href=href;}else{showOffline('The server isn’t running — start it with /mcptax, then Retry.');}
});

// --- unified action + apply-banner + undo ----------------------------------
let _lastBackup=null;
function showBanner(msg,backup){
  _lastBackup=backup||null;
  $('bannermsg').textContent=msg;
  $('undobtn').style.display=backup?'':'none';
  $('banner').style.display='';
}
async function act(payload,msg){
  let r;
  try{ r=await (await fetch('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(payload)})).json(); }
  catch(e){ showOffline('Couldn’t reach the local server — it may have stopped.'); return; }
  if(r.error){toast('Failed: '+r.error);return;}
  if(r.changed===false){toast('No change');return;}
  showBanner((msg||'Done'), r.backup);
  if(r.data)render(r.data);
}
async function undo(){
  if(!_lastBackup)return;
  const r=await (await fetch('/api/undo',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({backup:_lastBackup})})).json();
  $('banner').style.display='none';
  if(r.error){toast('Undo failed: '+r.error);return;}
  toast('Reverted'); load();
}

async function del(name,calls,mode){
  let msg;
  if(mode==='global') msg=`Make "${name}" local? Removes its GLOBAL entry so it stops loading in every project (it stays in any project it's already in). A backup is made.`;
  else msg=`Delete server "${name}" from ~/.claude.json everywhere (global + all projects)? A backup is made.`;
  if(calls>0 && mode!=='global') msg=`⚠ "${name}" was called ${calls} time(s) in your history. Delete it everywhere anyway? (a backup is made)`;
  if(!confirm(msg))return;
  let r;
  try{ r=await (await fetch('/api/delete',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({name,mode})})).json(); }
  catch(e){ showOffline('Couldn’t reach the local server — it may have stopped.'); return; }
  if(r.error){toast('Failed: '+r.error);return;}
  showBanner(mode==='global'?`${name} is now local`:`Deleted ${name}`, r.backup);
  if(r.data){render(r.data);}else{load();}
}
$('sub').textContent='Loading…';
load();
</script></body></html>"""


# ---------------------------------------------------------------------------
# HTML — Panorama: real token consumption across ALL sessions
# ---------------------------------------------------------------------------
PANORAMA_PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Token Panorama · mcptax</title>
<link href="https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,400..700&family=Inter:wght@300;400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet">
<style>
:root{--paper2:#eef2ff;--ink:#1e293b;--muted:#64748b;--quiet:#94a3b8;--line:#e2e8f0;
--line2:#c7d2fe;--panel:#fff;--blue:#4f46e5;--pink:#ec4899;--gold:#f59e0b;--green:#16a34a;--violet:#7c3aed;
--shadow:0 12px 30px rgba(79,70,229,.10);--display:"Fraunces",Georgia,serif;
--sans:"Inter",-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
--mono:"JetBrains Mono","SFMono-Regular",Consolas,monospace;
--grad:linear-gradient(110deg,#0ea5e9,#4f46e5 28%,#7c3aed 52%,#ec4899 78%,#f59e0b);
--accent:linear-gradient(135deg,#4f46e5,#7c3aed 56%,#ec4899)}
*{box-sizing:border-box}
body{margin:0;color:var(--ink);font-family:var(--sans);font-size:14px;line-height:1.55;
background:linear-gradient(160deg,#eef2ff 0%,#f8f9fc 42%,#eef2ff 100%);min-height:100vh;-webkit-font-smoothing:antialiased}
.wrap{max-width:1400px;margin:0 auto;padding:42px 32px 90px}
.nav{margin-bottom:18px;font-size:13px}.nav a{color:var(--violet);text-decoration:none}.nav b{color:var(--blue)}
.eyebrow{display:inline-block;font-size:11px;font-weight:600;letter-spacing:.12em;text-transform:uppercase;
color:var(--violet);background:#fff;border:1px solid var(--line2);padding:5px 13px;border-radius:999px;box-shadow:var(--shadow)}
h1{font-family:var(--display);font-weight:600;font-size:44px;line-height:1.05;margin:20px 0 6px;
background:var(--grad);-webkit-background-clip:text;background-clip:text;color:transparent}
.sub{color:var(--muted);margin:0 0 28px;font-size:15px}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin-bottom:16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:18px;padding:20px;box-shadow:var(--shadow)}
.card .n{font-family:var(--display);font-weight:600;font-size:32px;line-height:1}
.card .l{color:var(--muted);font-size:12.5px;margin-top:9px}.card.hot .n{color:var(--pink)}
.statstrip{display:grid;grid-template-columns:repeat(4,1fr);gap:12px 22px;margin:0 0 32px;padding:16px 20px;
background:#fff;border:1px solid var(--line);border-radius:16px;box-shadow:var(--shadow)}
.statstrip div{font-size:12px;color:var(--muted)}
.statstrip b{font-family:var(--display);font-size:19px;color:var(--ink);display:block;margin-bottom:1px}
section{background:var(--panel);border:1px solid var(--line);border-radius:18px;box-shadow:var(--shadow);
padding:6px 4px;margin-bottom:24px;overflow:hidden}
.shead{padding:16px 20px 6px}.shead h2{font-size:13px;font-weight:700;letter-spacing:.08em;
text-transform:uppercase;color:var(--ink);margin:0}.shead .l{font-size:12px;color:var(--muted);margin-top:3px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:24px}@media(max-width:820px){.two{grid-template-columns:1fr}}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:9px 20px;border-top:1px solid var(--line)}
thead th{border-top:none;color:var(--quiet);font-weight:600;font-size:11px;letter-spacing:.06em;text-transform:uppercase}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;font-family:var(--mono)}
tbody tr:hover{background:#fafbff}.name{font-weight:600}.q{color:var(--quiet);font-size:12px}
.bar{height:7px;background:#eef2ff;border-radius:999px;overflow:hidden;margin-top:5px;min-width:60px}
.bar>i{display:block;height:100%;background:var(--accent);border-radius:999px}
.chart{display:flex;align-items:flex-end;gap:2px;height:130px;padding:14px 20px 6px}
.chart .col{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;height:100%}
.chart .col i{display:block;width:100%;max-width:28px;background:var(--accent);border-radius:4px 4px 0 0;min-height:2px;transition:.2s}
.chart .col i:hover{opacity:.7}.chart .col span{font-size:8.5px;color:var(--quiet);margin-top:4px;white-space:nowrap}
.note{color:var(--muted);font-size:12.5px;line-height:1.85;margin:8px 6px 0}
.note code{font-family:var(--mono);background:var(--paper2);padding:1px 6px;border-radius:6px;font-size:11px}
.pill{display:inline-block;padding:2px 11px;border-radius:999px;font-size:11px;font-weight:600;
background:rgba(79,70,229,.10);color:var(--blue);margin:0 6px 6px 0}
.pill.warn{background:rgba(236,72,153,.12);color:var(--pink)}
@media(max-width:820px){.cards,.statstrip{grid-template-columns:repeat(2,1fr)}h1{font-size:34px}}
@keyframes mcpspin{to{transform:rotate(360deg)}}
#loading{position:fixed;inset:0;z-index:60;display:flex;flex-direction:column;align-items:center;
 justify-content:center;gap:16px;background:rgba(248,249,252,.92);backdrop-filter:blur(4px)}
#loading.hide{display:none}
#loading .spinner{width:48px;height:48px;border:4px solid var(--line2);border-top-color:var(--blue);
 border-radius:50%;animation:mcpspin .75s linear infinite}
#loading .msg{font-family:var(--display);font-size:19px;color:var(--ink);font-weight:600}
#loading .sub2{color:var(--muted);font-size:13px;margin-top:-6px}
#offline{position:fixed;inset:0;z-index:70;display:none;flex-direction:column;align-items:center;
 justify-content:center;gap:14px;text-align:center;padding:24px;background:rgba(248,249,252,.96);backdrop-filter:blur(5px)}
#offline.show{display:flex}
#offline .ic{font-size:42px;line-height:1}
#offline .msg{font-family:var(--display);font-size:22px;color:var(--ink);font-weight:600}
#offline .sub2{color:var(--muted);font-size:13.5px;max-width:460px;line-height:1.75}
#offline code{font-family:var(--mono);background:var(--paper2);padding:2px 7px;border-radius:6px;font-size:12px}
#offline button{margin-top:6px;background:var(--accent);color:#fff;border:none;font-family:var(--sans);
 font-size:14px;font-weight:600;border-radius:999px;padding:10px 28px;cursor:pointer;box-shadow:var(--shadow)}
#offline button:disabled{opacity:.55;cursor:default}
</style></head><body>
<div id="loading"><div class="spinner"></div>
 <div class="msg" id="loadingmsg">Scanning every session…</div>
 <div class="sub2" id="loadingsub">Reading your full Claude Code history — a few seconds.</div></div>
<div id="offline"><div class="ic">🔌</div>
 <div class="msg">Lost connection to mcptax</div>
 <div class="sub2">The local server isn’t responding — it auto-stops after a long idle. Restart it with <code>/mcptax</code> (or <code>bash open-dashboard.sh</code>), then hit Retry.</div>
 <div class="sub2" id="offnote" style="color:var(--pink);min-height:18px"></div>
 <button id="retrybtn" onclick="retryConn()">Retry</button></div>
<div class="wrap">
<div style="display:inline-flex;gap:4px;background:#fff;border:1px solid #e2e8f0;border-radius:999px;padding:4px;box-shadow:0 12px 30px rgba(79,70,229,.10);margin-bottom:24px">
 <a href="/" style="padding:8px 22px;border-radius:999px;text-decoration:none;font-weight:600;font-size:13px;color:#64748b">Budget</a>
 <a href="/panorama" style="padding:8px 22px;border-radius:999px;text-decoration:none;font-weight:600;font-size:13px;background:linear-gradient(135deg,#4f46e5,#7c3aed 56%,#ec4899);color:#fff">Panorama · all sessions</a></div>
<span class="eyebrow">Token Panorama &middot; all sessions</span>
<h1>Where your tokens go</h1>
<p class="sub" id="sub">Loading &mdash; scanning all your sessions (a few seconds)&hellip;</p>
<div class="cards" id="cards"></div>
<div class="statstrip" id="stats"></div>

<section><div class="shead"><h2>Token &amp; cost mix</h2><div class="l">cache-read is context re-read every turn &mdash; where fixed overhead (system + tools + skills + history) is paid, repeatedly</div></div>
 <table><thead><tr><th>Type</th><th class="num">Tokens</th><th class="num">Share</th><th class="num">Cost</th><th style="width:34%"></th></tr></thead><tbody id="mix"></tbody></table></section>

<section><div class="shead"><h2>By project</h2><div class="l">top 20 by cost</div></div>
 <table><thead><tr><th>Project</th><th class="num">Cost</th><th class="num">Tokens</th><th class="num">Turns</th><th class="num">Sess</th><th style="width:150px"></th></tr></thead><tbody id="proj"></tbody></table></section>

<section><div class="shead"><h2>By model</h2></div>
 <table><thead><tr><th>Model</th><th class="num">Cost</th><th class="num">Tokens</th><th class="num">Turns</th><th class="num">cache-read share</th></tr></thead><tbody id="model"></tbody></table></section>

<section><div class="shead"><h2>Spend by month</h2></div><div class="chart" id="month"></div></section>

<div class="two">
 <section><div class="shead"><h2>By weekday</h2></div><div class="chart" id="wday"></div></section>
 <section><div class="shead"><h2>By hour of day</h2><div class="l">local time</div></div><div class="chart" id="hour"></div></section>
</div>

<section><div class="shead"><h2>Daily spend</h2><div class="l" id="dayl"></div></div><div class="chart" id="day" style="gap:1px"></div></section>

<section><div class="shead"><h2>Tools &amp; connectors</h2><div class="l">how often each kind was actually called across all sessions</div></div>
 <div style="padding:12px 20px"><div id="cats" style="margin-bottom:8px"></div></div>
 <div class="two" style="gap:0">
  <table><thead><tr><th>Built-in tool</th><th class="num">Calls</th></tr></thead><tbody id="builtin"></tbody></table>
  <div style="padding:12px 20px">
   <div class="q" style="margin-bottom:5px">MCP / connectors called (server &middot; calls &middot; distinct tools):</div><div id="mcp"></div>
   <div class="q" style="margin:12px 0 5px">Skills invoked:</div><div id="skills"></div></div>
 </div></section>

<section><div class="shead"><h2>Reliability</h2><div class="l" id="errl"></div></div>
 <table><thead><tr><th>Tool</th><th class="num">Errors</th></tr></thead><tbody id="errs"></tbody></table></section>

<section><div class="shead"><h2>Most expensive sessions</h2></div>
 <table><thead><tr><th>Started</th><th>Project</th><th class="num">Cost</th><th class="num">Turns</th><th class="num">Tokens</th></tr></thead><tbody id="sessions"></tbody></table></section>

<p class="note" id="note"></p>
</div>
<script>
const $=id=>document.getElementById(id);
const big=n=>{n=+n;if(n>=1e9)return (n/1e9).toFixed(2)+'B';if(n>=1e6)return (n/1e6).toFixed(1)+'M';if(n>=1e3)return (n/1e3).toFixed(1)+'k';return (+n).toLocaleString();};
const usd=n=>'$'+Math.round(n).toLocaleString();
const usdc=n=>'$'+(+n).toFixed(2);
function chart(el,items,val,lab){const mx=Math.max(...items.map(val),1);
 el.innerHTML=items.map(it=>{const v=val(it);const h=Math.max(2,100*v/mx);
  return `<div class="col" title="${lab(it)}: ${usd(v)}"><i style="height:${h.toFixed(1)}%"></i><span>${lab(it)}</span></div>`;}).join('');}
function render(d){
  const t=d.totals, me=d.meta, dv=d.derived, ct=d.cost_by_type;
  const tot=t.input+t.output+t.cache_write+t.cache_read;
  $('sub').textContent=`${me.sessions} sessions · ${me.messages.toLocaleString()} turns · ${me.active_days} active days · ${(me.first_ts||'').slice(0,10)} → ${(me.last_ts||'').slice(0,10)}`;
  $('cards').innerHTML=`
   <div class="card"><div class="n">${big(tot)}</div><div class="l">total tokens (all sessions)</div></div>
   <div class="card hot"><div class="n">~${usd(d.cost_total)}</div><div class="l">list-price equivalent (see note)</div></div>
   <div class="card"><div class="n">${me.sessions}</div><div class="l">sessions</div></div>
   <div class="card"><div class="n">${me.messages.toLocaleString()}</div><div class="l">assistant turns</div></div>`;
  $('stats').innerHTML=`
   <div><b>${dv.cache_hit_pct}%</b>cache hit rate</div>
   <div><b>${big(dv.avg_context_per_turn)}</b>avg context / turn</div>
   <div><b>${usd(dv.avg_cost_session)}</b>avg cost / session</div>
   <div><b>${usdc(dv.avg_cost_turn)}</b>avg cost / turn</div>
   <div><b>${dv.total_tool_calls.toLocaleString()}</b>tool calls</div>
   <div><b>${dv.tool_error_rate}%</b>tool error rate (${dv.tool_errors}/${dv.tool_results})</div>
   <div><b>${d.subagents.toLocaleString()}</b>subagents spawned</div>
   <div><b>${me.active_days}</b>active days</div>`;
  const TY=[['cache_read','cache read · context re-read each turn'],['cache_write','cache write · new cache'],['output','output · generated'],['input','input · fresh']];
  $('mix').innerHTML=TY.map(([k,lbl])=>{const v=t[k],p=100*v/tot;
   return `<tr><td class="name">${lbl}</td><td class="num">${big(v)}</td><td class="num">${p.toFixed(1)}%</td>
   <td class="num">${usd(ct[k])}</td><td><div class="bar"><i style="width:${p.toFixed(1)}%"></i></div></td></tr>`;}).join('');
  const mc=Math.max(...d.by_project.map(p=>p.cost),1);
  $('proj').innerHTML=d.by_project.map(p=>`<tr><td class="mono">${p.name}</td><td class="num">${usd(p.cost)}</td>
   <td class="num">${big(p.tokens)}</td><td class="num">${p.turns.toLocaleString()}</td><td class="num">${p.sessions}</td>
   <td><div class="bar"><i style="width:${(100*p.cost/mc).toFixed(1)}%"></i></div></td></tr>`).join('');
  $('model').innerHTML=d.by_model.map(m=>{const cr=m.tokens?100*m.cache_read/m.tokens:0;
   return `<tr><td class="name">${m.name}</td><td class="num">${usd(m.cost)}</td><td class="num">${big(m.tokens)}</td>
   <td class="num">${m.msgs.toLocaleString()}</td><td class="num">${cr.toFixed(0)}%</td></tr>`;}).join('');
  chart($('month'),d.by_month,x=>x.cost,x=>x.month.slice(2));
  chart($('wday'),d.by_weekday,x=>x.cost,x=>x.day);
  chart($('hour'),d.by_hour,x=>x.cost,x=>x.hour);
  chart($('day'),d.by_day,x=>x.cost,x=>x.day.slice(5));
  $('dayl').textContent=`${d.by_day.length} active days · hover a bar for the date & cost`;
  $('cats').innerHTML=Object.entries(d.tool_categories).sort((a,b)=>b[1]-a[1])
   .map(([k,v])=>`<span class="pill">${k}: ${v.toLocaleString()}</span>`).join('');
  $('builtin').innerHTML=Object.entries(d.builtin_tools).map(([k,v])=>
   `<tr><td class="name">${k}</td><td class="num">${v.toLocaleString()}</td></tr>`).join('');
  $('mcp').innerHTML=d.mcp_servers.map(s=>`<span class="pill">${s.name}: ${s.calls} · ${s.tools}t</span>`).join('')||'<span class="q">none</span>';
  $('skills').innerHTML=Object.entries(d.skills).map(([k,v])=>`<span class="pill">${k}: ${v}</span>`).join('')||'<span class="q">none</span>';
  $('errl').textContent=`${dv.tool_error_rate}% of ${dv.tool_results.toLocaleString()} tool results errored (${dv.tool_errors.toLocaleString()} total)`;
  $('errs').innerHTML=Object.entries(d.tool_errors).map(([k,v])=>
   `<tr><td class="name">${k.length>46?k.slice(0,44)+'…':k}</td><td class="num">${v.toLocaleString()}</td></tr>`).join('')||'<tr><td class="q">none</td><td></td></tr>';
  $('sessions').innerHTML=d.top_sessions.map(s=>`<tr><td class="q">${s.start}</td><td class="mono">${s.project}</td>
   <td class="num">${usd(s.cost)}</td><td class="num">${s.turns.toLocaleString()}</td><td class="num">${big(s.tokens)}</td></tr>`).join('');
  const vers=Object.entries(me.versions||{}).map(([k,v])=>`${k} (${v})`).join(', ');
  $('note').innerHTML=`<b>~Cost is a list-price (pay-per-token) equivalent</b> using public Opus/Sonnet/Haiku rates — on a Max/Pro subscription you did <i>not</i> pay this; it's the usage value. `+
   `Totals, all breakdowns and call counts are <b>exact</b> (summed from each turn's <code>usage</code>). `+
   `Per-tool/per-MCP token attribution isn't recorded (usage is per turn, not per tool), so those show call counts. `+
   `The <a href="/">Budget</a> view estimates each MCP server's fixed footprint. Claude Code versions seen: ${vers}.`;
}
async function pingAlive(){try{return (await fetch('/api/ping',{cache:'no-store'})).ok;}catch(e){return false;}}
function showOffline(note){$('offnote').textContent=note||'';$('offline').classList.add('show');}
function hideOffline(){$('offline').classList.remove('show');}
async function retryConn(){const b=$('retrybtn');b.disabled=true;b.textContent='Checking…';
  if(await pingAlive()){location.reload();}
  else{$('offnote').textContent='Still unreachable — start it with /mcptax, then Retry.';b.disabled=false;b.textContent='Retry';}}
// heartbeat: keeps the server alive while the tab is open, and notices if it dies.
let _missed=0;
async function beat(){if(await pingAlive()){_missed=0;hideOffline();}else if(++_missed>=2){showOffline();}}
setInterval(beat,5000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)beat();});
// intercept internal nav so a dead backend shows the Retry overlay, not the browser's error page.
document.addEventListener('click',async e=>{
  if(e.metaKey||e.ctrlKey||e.shiftKey||e.altKey)return;
  const a=e.target.closest&&e.target.closest('a[href^="/"]');if(!a)return;
  e.preventDefault();const href=a.getAttribute('href');
  if(await pingAlive()){location.href=href;}else{showOffline('The server isn’t running — start it with /mcptax, then Retry.');}
});
(async()=>{try{render(await (await fetch('/api/panorama')).json());}catch(e){showOffline('Couldn’t reach the local server — it may have stopped.');}finally{$('loading').classList.add('hide');}})();
</script></body></html>"""


# ---------------------------------------------------------------------------
# server
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        _touch()
        if self.path == "/" or self.path.startswith("/index"):
            self._send(200, PAGE, "text/html")
        elif self.path.startswith("/api/data"):
            refresh = "refresh=1" in self.path
            self._send(200, json.dumps(
                analyzer.analyze(timeout=12, refresh=refresh), ensure_ascii=False))
        elif self.path.startswith("/panorama"):
            self._send(200, PANORAMA_PAGE, "text/html")
        elif self.path.startswith("/api/panorama"):
            self._send(200, json.dumps(
                _get_panorama("refresh=1" in self.path), ensure_ascii=False))
        elif self.path == "/api/ping":
            self._send(200, '{"ok":true}')
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        if self.path not in ("/api/delete", "/api/action", "/api/undo"):
            return self._send(404, json.dumps({"error": "not found"}))
        n = int(self.headers.get("Content-Length", 0))
        try:
            p = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._send(400, json.dumps({"error": "bad json"}))

        scope = p.get("scope") or "user"          # user (global) | project
        proj = p.get("project")
        try:
            if self.path == "/api/undo":
                res = edits.restore_backup(p.get("backup"))
            elif self.path == "/api/delete":       # ~/.claude.json MCP server (legacy path)
                name = (p.get("name") or "").strip()
                mode = "global" if p.get("mode") == "global" else "all"
                res = delete_server_safely(name, config_path=CONFIG_PATH, scope=mode)
            else:                                  # /api/action — unified
                kind, name = p.get("kind"), p.get("name")
                if kind == "plugin":
                    res = edits.toggle_plugin(name, p.get("enabled", False), scope, proj)
                elif kind == "skill":
                    res = edits.set_skill_override(name, p.get("value", "on"), scope, proj)
                elif kind == "mcpjson":
                    res = edits.toggle_mcpjson(name, p.get("disabled", True), scope, proj)
                elif kind == "output_style":
                    res = edits.set_output_style(p.get("value", "Default"), scope, proj)
                elif kind == "mcp":
                    res = delete_server_safely(name, config_path=CONFIG_PATH,
                                               scope=("global" if p.get("mode") == "global" else "all"))
                else:
                    res = {"error": f"unknown kind: {kind}"}
        except Exception as e:
            res = {"error": str(e)}
        if "error" not in res:
            res["data"] = analyzer.analyze(timeout=12)   # fresh data -> instant re-render
        self._send(200, json.dumps(res, ensure_ascii=False))


def _pick_port():
    pref = int(os.environ.get("MCPTAX_PORT", "8799"))
    try:
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # match the server's bind so a
        s.bind(("127.0.0.1", pref)); s.close()                   # just-killed port in TIME_WAIT
        return pref                                              # doesn't force a random fallback
    except OSError:
        s = socket.socket(); s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]; s.close()
        return p


def main():
    port = _pick_port()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"mcptax dashboard → {url}  (auto-stops ~{int(IDLE_TIMEOUT)}s after you close the tab; Ctrl-C to stop now)")
    if os.environ.get("MCPTAX_NO_BROWSER") != "1":
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    def watchdog():
        while True:
            time.sleep(3)
            with _SEEN_LOCK:
                idle = time.time() - _LAST_SEEN
            if idle > IDLE_TIMEOUT:
                print(f"no browser heartbeat for {int(idle)}s — shutting down.")
                httpd.shutdown()
                return
    threading.Thread(target=watchdog, daemon=True).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")


if __name__ == "__main__":
    main()

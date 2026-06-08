"""panorama — an exhaustive view of token consumption across ALL Claude Code
sessions, built in a single pass over ~/.claude/projects/**/*.jsonl.

Dedup note: Claude Code logs the same assistant message many times (resumes
replay history; a single id was seen up to 150x). We therefore key every metric
on the API `message.id`, keeping the occurrence with the largest usage (the
completed one), so nothing is double-counted. Project is taken from each record's
real `cwd` (the encoded directory name is lossy and merges distinct projects).

EXACT (summed from each unique turn's `usage`): totals, cost, and every breakdown
by project / model / month / day / weekday / hour / session. APPROXIMATE:
attributing tokens to a specific tool/MCP/skill (usage is per turn, not per tool)
— those report call counts. Cost is a list-price (pay-per-token) equivalent.
"""
from __future__ import annotations

import datetime as dt
import glob
import json
import os
from collections import Counter, defaultdict

PROJECTS = os.path.expanduser("~/.claude/projects")
WEEK = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

# list price, USD per million tokens: (input, output, cache_write_5m, cache_read)
PRICING = {
    "opus":   (15.0, 75.0, 18.75, 1.50),
    "sonnet": (3.0, 15.0, 3.75, 0.30),
    "haiku":  (1.0, 5.0, 1.25, 0.10),
}


def _tier(model: str) -> str:
    m = (model or "").lower()
    for t in ("opus", "sonnet", "haiku"):
        if t in m:
            return t
    return ""


def _costs(tier, u):
    p = PRICING.get(tier)
    if not p:
        return {"input": 0.0, "output": 0.0, "cache_write": 0.0, "cache_read": 0.0}
    pi, po, pw, pr = p
    return {
        "input": (u.get("input_tokens", 0) or 0) * pi / 1e6,
        "output": (u.get("output_tokens", 0) or 0) * po / 1e6,
        "cache_write": (u.get("cache_creation_input_tokens", 0) or 0) * pw / 1e6,
        "cache_read": (u.get("cache_read_input_tokens", 0) or 0) * pr / 1e6,
    }


def _utot(u):
    return ((u.get("input_tokens", 0) or 0) + (u.get("output_tokens", 0) or 0)
            + (u.get("cache_creation_input_tokens", 0) or 0)
            + (u.get("cache_read_input_tokens", 0) or 0))


_HOME = os.path.expanduser("~")


def _proj_from_cwd(cwd):
    if not cwd:
        return "(unknown)"
    p = cwd.rstrip("/")
    if p == _HOME or p.startswith(_HOME + "/"):
        p = "~" + p[len(_HOME):]        # shorten home dir, keep the full path
    return p


def _localdt(ts):
    try:
        return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()
    except Exception:
        return None


def _scan():
    """Return (best, tres): deduped assistant turns by message.id (max usage),
    and tool_result errors deduped by tool_use_id."""
    best = {}          # message.id -> dict(tt,u,model,ts,cwd,sid,tools,version,user_ts)
    tres = {}          # tool_use_id -> is_error (bool)
    for path in glob.glob(os.path.join(PROJECTS, "**", "*.jsonl"), recursive=True):
        try:
            lines = open(path, encoding="utf-8", errors="ignore").read().splitlines()
        except Exception:
            continue
        for line in lines:
            if '"usage"' not in line and '"tool_result"' not in line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            m = d.get("message")
            if not isinstance(m, dict):
                continue
            u = m.get("usage")
            cont = m.get("content")
            if isinstance(u, dict):
                mid = m.get("id") or d.get("uuid")   # fall back to record uuid if no id
                tt = _utot(u)
                prev = best.get(mid)
                if prev is None or tt > prev["tt"]:
                    tools = []
                    if isinstance(cont, list):
                        for b in cont:
                            if isinstance(b, dict) and b.get("type") == "tool_use":
                                inp = b.get("input") or {}
                                tools.append((b.get("id"), b.get("name", ""),
                                              inp.get("command") or inp.get("skill")))
                    best[mid] = {
                        "tt": tt, "u": u, "model": m.get("model", "?"),
                        "ts": d.get("timestamp"), "cwd": d.get("cwd"),
                        "sid": d.get("sessionId"), "tools": tools,
                        "version": d.get("version"),
                    }
            if isinstance(cont, list):                # tool_result errors (user msgs)
                for b in cont:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        tid = b.get("tool_use_id")
                        if tid is not None:
                            tres[tid] = bool(b.get("is_error")) or tres.get(tid, False)
    return best, tres


def analyze() -> dict:
    best, tres = _scan()

    totals = Counter(); cost_by_type = Counter()
    by_project = defaultdict(lambda: {"tokens": 0, "cost": 0.0, "sessions": set(), "turns": 0, "models": set()})
    by_model = defaultdict(lambda: dict(tokens=0, cost=0.0, msgs=0, input=0, output=0, cache_write=0, cache_read=0))
    by_month = defaultdict(lambda: {"tokens": 0, "cost": 0.0})
    by_day = defaultdict(lambda: {"tokens": 0, "cost": 0.0})
    by_weekday = defaultdict(lambda: {"tokens": 0, "cost": 0.0})
    by_hour = defaultdict(lambda: {"tokens": 0, "cost": 0.0})
    sess = defaultdict(lambda: dict(project="", first="", last="", turns=0, tokens=0, cost=0.0, models=set()))
    toolcat = Counter(); builtin = Counter(); top_tools = Counter()
    mcp_calls = Counter(); mcp_tools = defaultdict(set); skills = Counter()
    id2name = {}; subagents = 0; web = Counter(); versions = Counter()
    first_ts = last_ts = None

    for mid, r in best.items():
        u, tier = r["u"], _tier(r["model"])
        cc = _costs(tier, u); c = sum(cc.values()); tt = r["tt"]
        ts, cwd, sid = r["ts"], r["cwd"], r["sid"] or "?"
        proj = _proj_from_cwd(cwd)
        if ts:
            first_ts = min(first_ts or ts, ts); last_ts = max(last_ts or ts, ts)
        if r["version"]:
            versions[r["version"]] += 1
        totals["input"] += u.get("input_tokens", 0) or 0
        totals["output"] += u.get("output_tokens", 0) or 0
        totals["cache_write"] += u.get("cache_creation_input_tokens", 0) or 0
        totals["cache_read"] += u.get("cache_read_input_tokens", 0) or 0
        for k, val in cc.items():
            cost_by_type[k] += val
        st = u.get("server_tool_use") or {}
        web["search"] += st.get("web_search_requests", 0) or 0
        web["fetch"] += st.get("web_fetch_requests", 0) or 0

        bp = by_project[proj]
        bp["tokens"] += tt; bp["cost"] += c; bp["turns"] += 1
        bp["sessions"].add(sid); bp["models"].add(r["model"])
        bm = by_model[r["model"]]
        bm["tokens"] += tt; bm["cost"] += c; bm["msgs"] += 1
        bm["input"] += u.get("input_tokens", 0) or 0
        bm["output"] += u.get("output_tokens", 0) or 0
        bm["cache_write"] += u.get("cache_creation_input_tokens", 0) or 0
        bm["cache_read"] += u.get("cache_read_input_tokens", 0) or 0
        if ts:
            by_month[ts[:7]]["tokens"] += tt; by_month[ts[:7]]["cost"] += c
            ld = _localdt(ts)
            if ld:
                dk = ld.strftime("%Y-%m-%d")
                by_day[dk]["tokens"] += tt; by_day[dk]["cost"] += c
                by_weekday[ld.weekday()]["tokens"] += tt; by_weekday[ld.weekday()]["cost"] += c
                by_hour[ld.hour]["tokens"] += tt; by_hour[ld.hour]["cost"] += c
        s = sess[sid]
        s["project"] = proj
        if ts:
            s["first"] = min(s["first"] or ts, ts); s["last"] = max(s["last"], ts)
        s["turns"] += 1; s["tokens"] += tt; s["cost"] += c; s["models"].add(r["model"])

        for tid, name, sk in r["tools"]:
            top_tools[name] += 1
            if tid:
                id2name[tid] = name
            if name.startswith("mcp__"):
                toolcat["MCP"] += 1
                parts = name.split("__")
                if len(parts) > 2:
                    mcp_calls[parts[1]] += 1
                    mcp_tools[parts[1]].add("__".join(parts[2:]))
            elif name == "Skill":
                toolcat["Skill"] += 1; skills[sk or "?"] += 1
            elif name in ("Task", "Agent"):
                toolcat["Subagent"] += 1; subagents += 1
            else:
                toolcat["builtin"] += 1; builtin[name] += 1

    tool_results = len(tres)
    tool_errs = sum(1 for v in tres.values() if v)
    tool_errors = Counter()
    for tid, err in tres.items():
        if err:
            tool_errors[id2name.get(tid, "?")] += 1

    sessions = [s for s in sess.values() if s["turns"]]
    n_sess = len(sessions); n_turns = sum(s["turns"] for s in sessions)
    cost_total = sum(cost_by_type.values())

    def topl(d, key, n):
        return sorted(d.items(), key=lambda kv: kv[1][key], reverse=True)[:n]

    return {
        "meta": {
            "sessions": n_sess, "messages": n_turns, "user_messages": 0,
            "first_ts": first_ts, "last_ts": last_ts, "active_days": len(by_day),
            "versions": dict(versions.most_common(8)),
        },
        "totals": dict(totals),
        "cost_total": round(cost_total, 2),
        "cost_by_type": {k: round(v, 2) for k, v in cost_by_type.items()},
        "derived": {
            "avg_cost_session": round(cost_total / n_sess, 2) if n_sess else 0,
            "avg_cost_turn": round(cost_total / n_turns, 4) if n_turns else 0,
            "avg_context_per_turn": round(totals["cache_read"] / n_turns) if n_turns else 0,
            "cache_hit_pct": round(100 * totals["cache_read"]
                                   / max(1, totals["cache_read"] + totals["cache_write"] + totals["input"]), 1),
            "total_tool_calls": sum(toolcat.values()),
            "tool_error_rate": round(100 * tool_errs / max(1, tool_results), 1),
            "tool_results": tool_results, "tool_errors": tool_errs,
        },
        "by_project": [
            {"name": k, "tokens": v["tokens"], "cost": round(v["cost"], 2),
             "sessions": len(v["sessions"]), "turns": v["turns"], "models": len(v["models"])}
            for k, v in topl(by_project, "cost", 20)
        ],
        "by_model": [
            {"name": k, "tokens": v["tokens"], "cost": round(v["cost"], 2), "msgs": v["msgs"],
             "input": v["input"], "output": v["output"],
             "cache_write": v["cache_write"], "cache_read": v["cache_read"]}
            for k, v in topl(by_model, "cost", 10)
        ],
        "by_month": [{"month": k, "tokens": v["tokens"], "cost": round(v["cost"], 2)}
                     for k, v in sorted(by_month.items()) if k and k != "?"],
        "by_day": [{"day": k, "tokens": v["tokens"], "cost": round(v["cost"], 2)}
                   for k, v in sorted(by_day.items())],
        "by_weekday": [{"day": WEEK[i], "tokens": by_weekday[i]["tokens"],
                        "cost": round(by_weekday[i]["cost"], 2)} for i in range(7)],
        "by_hour": [{"hour": h, "tokens": by_hour[h]["tokens"],
                     "cost": round(by_hour[h]["cost"], 2)} for h in range(24)],
        "tool_categories": dict(toolcat),
        "builtin_tools": dict(builtin.most_common(20)),
        "mcp_servers": [{"name": k, "calls": v, "tools": len(mcp_tools[k])}
                        for k, v in mcp_calls.most_common(25)],
        "skills": dict(skills.most_common(25)),
        "tool_errors": dict(tool_errors.most_common(15)),
        "web": dict(web), "subagents": subagents,
        "top_sessions": [
            {"id": "", "project": s["project"], "start": (s["first"] or "")[:16].replace("T", " "),
             "turns": s["turns"], "tokens": s["tokens"], "cost": round(s["cost"], 2),
             "models": len(s["models"])}
            for s in sorted(sessions, key=lambda s: s["cost"], reverse=True)[:15]
        ],
    }


if __name__ == "__main__":
    d = analyze()
    me, t, dv = d["meta"], d["totals"], d["derived"]
    tot = sum(t.values())
    print(f"\n  TOKEN PANORAMA (deduped) — {me['sessions']} sessions · {me['messages']:,} turns "
          f"· {me['active_days']} days · {(me['first_ts'] or '')[:10]}→{(me['last_ts'] or '')[:10]}")
    print("  " + "=" * 70)
    print(f"  total {tot:,} tok   list-price ~${d['cost_total']:,.0f}")
    for k in ("cache_read", "cache_write", "output", "input"):
        print(f"    {k:<12}{t[k]:>15,} ({100*t[k]/tot:.1f}%)  ${d['cost_by_type'][k]:>9,.0f}")
    print(f"  cache hit {dv['cache_hit_pct']}% · avg ctx/turn {dv['avg_context_per_turn']:,} "
          f"· ${dv['avg_cost_session']}/sess · err {dv['tool_error_rate']}% ({dv['tool_errors']}/{dv['tool_results']})")
    print("\n  BY PROJECT (top 8):")
    for p in d["by_project"][:8]:
        print(f"    {p['name'][:24]:<24} ${p['cost']:>8,.0f} {p['tokens']:>14,} {p['turns']:>5}t {p['sessions']:>3}s")
    print("\n  TOP SESSIONS:")
    for s in d["top_sessions"][:5]:
        print(f"    {s['start']}  {s['project'][:20]:<20} ${s['cost']:>7,.0f} {s['turns']:>4}t")

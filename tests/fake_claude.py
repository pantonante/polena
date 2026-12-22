"""Stands in for the claude command line in tests.

Behaves like ``claude -p --output-format stream-json``: reads context.json
from the working folder, writes a report, streams a few events and ends with
a result. The prompt names the skill (ideas or build). FAKE_CLAUDE_MODE picks
the ending: ok, budget, slow or crash. For a build, FAKE_CLAUDE_SETUP=loose
answers with a setup that loosens the owner's largest position.
"""

import json
import os
import sys
import time
from pathlib import Path


def emit(event):
    print(json.dumps(event), flush=True)


args = sys.argv[1:]
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")

if args[:2] == ["-p", "ok"]:  # Polena asking which skills are installed
    plugin = args[args.index("--plugin-dir") + 1]
    emit({"type": "system", "subtype": "init", "apiKeySource": "none",
          "skills": ["deep-research", "polena:ideas", "polena:build", "theme-factory", "macro-regime-detector", "loop"],
          "plugins": [{"name": "polena", "path": plugin}]})
    time.sleep(30)  # Polena stops it here, before any model call
    sys.exit(0)

prompt = args[1]
Path("args.json").write_text(json.dumps(args))
context = json.loads(Path("context.json").read_text())

emit({"type": "system", "subtype": "init", "model": "fake-model", "skills": ["deep-research", "polena:ideas"]})
emit({"type": "assistant", "message": {"content": [
    {"type": "text", "text": "I will start with the macro picture."},
    {"type": "tool_use", "name": "Skill", "input": {"skill": "deep-research"}},
    {"type": "tool_use", "name": "Task", "input": {"description": "Macro outlook"}},
]}})
emit({"type": "assistant", "message": {"content": [
    {"type": "tool_use", "name": "WebSearch", "input": {"query": "fed outlook"}},
]}, "parent_tool_use_id": "toolu_1"})

if mode == "crash":
    print("boom", file=sys.stderr)
    sys.exit(3)
if mode == "slow":
    time.sleep(30)

Path("reports").mkdir(exist_ok=True)
Path("reports/Polena ideas.md").write_text("# Polena ideas\n\nRegime: **inflationary**.\n\n- one\n- two\n")
if mode == "budget":
    emit({"type": "result", "subtype": "error_max_budget_usd", "is_error": True, "total_cost_usd": 0.5})
    sys.exit(1)

if prompt.startswith("/polena:ideas"):
    previous = context.get("previous") or {}
    feedback = previous.get("feedback", "")
    ideas = [
        {"title": "Global stocks", "kind": "core", "thesis": "The base.", "tickers": ["EQ1", "EQ2"],
         "risks": "Recession.", "invalidation": "Global earnings fall two quarters in a row.", "confidence": "medium",
         "sources": [{"title": "Fed", "url": "https://www.federalreserve.gov/x"}, {"url": "javascript:alert(1)"}]},
        {"title": "Quality bonds", "kind": "core", "thesis": "Ballast.", "tickers": ["bd1"],
         "risks": "Inflation.", "confidence": "medium"},
        {"title": "Gold hedge", "kind": "tilt", "thesis": "Central banks buy.", "tickers": ["GOLD", "not a ticker!"],
         "max_weight": 0.08, "risks": "Real yields.", "confidence": "low"},
    ]
    if "more tilts" in feedback:
        ideas.append({"title": "Small value", "kind": "tilt", "thesis": "Cheap.", "tickers": ["EQ5"],
                      "risks": "Rates.", "confidence": "low"})
    output = {"summary": f"Focus was: {context['focus'] or 'none'}.", "report": "reports/Polena ideas.md",
              "ideas": ideas,
              "checks": [{"id": i["id"], "state": "weakening", "evidence": "Earnings slipped.", "url": "https://example.org/e"}
                         for i in (context.get("track_record") or {}).get("ideas", []) if i["held"]]
              + [{"id": "nobody", "state": "broken", "evidence": "x"}]}
elif prompt.startswith("/polena:build"):
    Path("build.md").write_text("# Build\n\n| Trial | Change |\n|---|---|\n| 1 | start |\n")
    picks = {
        "Global stocks": [("EQ1", "equity"), ("EQ2", "equity"), ("EQ3", "equity"), ("EQ4", "equity")],
        "Quality bonds": [("BD1", "bond"), ("BD2", "bond")],
        "Gold hedge": [("GOLD", "commodity")],
    }
    vetoed = {v["ticker"] for v in context["limits"]["vetoed"]}
    etfs = [{"ticker": t, "idea": i["id"], "asset_class": c} for i in context["ideas"] for t, c in picks.get(i["title"], [])
            if t not in vetoed]
    if os.environ.get("FAKE_CLAUDE_SETUP") == "loose":  # a setup that loosens the owner's largest position
        tighter = {"max_position_weight": 0.9}
    else:
        tighter = {"max_position_weight": round(context["limits"]["max_position_weight"] - 0.05, 4)}
    output = {
        "setup": {"etfs": etfs, "objective": {"method": "risk_parity"}, "estimates": {"lookback_years": 3}, "tighter": tighter},
        "trial": 3,
        "summary": f"Built from {len(context['ideas'])} ideas; previous: {bool(context['previous'])}; note: {context['owner_note'] or 'none'}.",
        "objective_why": "Risk parity: the return estimates are weak.",
        "verdict": "adjust",
        "strengths": ["Spread across 7 ETFs.", ""],
        "etfs": [{"ticker": e["ticker"], "name": f"{e['ticker']} fund", "why": f"{e['ticker']} adds breadth."} for e in etfs]
        + [{"ticker": "NOTINSETUP", "why": "x"}],
        "holdings": [{"ticker": h["ticker"], "note": "Kept in the core."} for h in context["portfolio"]["held"]]
        + [{"ticker": "NOTHELD", "note": "x"}],
        "report": "build.md",
    }
else:
    raise SystemExit(f'unknown prompt {prompt}')

emit({"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 4.2, "duration_ms": 61000,
      "structured_output": output})

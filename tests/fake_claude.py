"""Stands in for the claude command line in tests.

Behaves like ``claude -p --output-format stream-json``: reads context.json
from the working folder, writes a report, streams a few events and ends with
a result. The prompt names the skill (ideas, ETFs or review). FAKE_CLAUDE_MODE picks
the ending: ok, budget, slow or crash.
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
          "skills": ["deep-research", "polena:ideas", "polena:etfs", "theme-factory", "macro-regime-detector", "loop"],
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
         "risks": "Recession.", "confidence": "medium",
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
              "ideas": ideas}
elif prompt.startswith("/polena:review"):
    Path("review.md").write_text(f"# Review\n\nSize: {context['portfolio_size']}.\n")
    trades = context["allocation"]["trades"]
    output = {
        "verdict": "adjust",
        "summary": f"Read {len(trades)} trades for a portfolio {context['portfolio_size']}.",
        "strengths": ["Costs are low.", ""],
        "concerns": [
            {"title": "Small", "detail": "Minor.", "severity": "low", "step": "none"},
            {"title": "One ETF carries the core", "detail": "Most of the core sits in one fund.",
             "suggestion": "Tick more core ETFs.", "severity": "high", "step": "etfs"},
            {"title": "Odd", "detail": "Unknown labels.", "severity": "extreme", "step": "elsewhere"},
        ],
        "report": "review.md",
    }
else:
    picks = {
        "Global stocks": [("EQ1", "primary"), ("EQ2", "alternative"), ("EQ3", "alternative"), ("EQ4", "alternative")],
        "Quality bonds": [("BD1", "primary"), ("BD2", "alternative")],
        "Gold hedge": [("GOLD", "primary")],
        "Small value": [("EQ5", "primary")],
    }
    classes = {"EQ": "equity", "BD": "bond", "GO": "commodity"}
    stocks = next((i["id"] for i in context["ideas"] if i["title"] == "Global stocks"), "")
    output = {
        "summary": "Cheap and broad.",
        "holdings": [
            {"ticker": h["ticker"], "idea": stocks if h["ticker"] == "EQ1" else "",
             "note": "Kept as the core." if h["ticker"] == "EQ1" else "Fits no idea."}
            for h in context["portfolio"]["held"]
        ] + [{"ticker": "NOTHELD", "idea": stocks, "note": "x"}],
        "ideas": [
            {"id": idea["id"], "note": f"Feedback seen: {idea['feedback']}" if idea["feedback"] else "",
             "etfs": [{"ticker": t, "name": f"{t} fund", "asset_class": classes[t[:2]],
                       "why": f"{t} fits {idea['title']}.", "role": role}
                      for t, role in picks.get(idea["title"], [])]}
            for idea in context["ideas"]
        ] + [{"id": "made-up", "etfs": [{"ticker": "X", "name": "x", "asset_class": "equity", "why": "", "role": "primary"}]}],
    }

emit({"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 4.2, "duration_ms": 61000,
      "structured_output": output})

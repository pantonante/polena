"""Plans, from Claude's research to recorded orders, against a stand-in claude."""

import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from robo_advisor.research.agent import ALLOWED, ETF_SKILL, ETFS_SCHEMA, IDEAS_SCHEMA, TOOLS, Progress, build_command
from robo_advisor.web.app import create_app
from robo_advisor.web.plans import build_sleeves, is_fresh, parse_ideas, read_options
from robo_advisor.web.store import DEFAULT_SETTINGS, SettingsError

from conftest import ASSET_CLASSES, FakeMarket, make_engine, make_universe

FAKE = [sys.executable, str(Path(__file__).with_name("fake_claude.py"))]


def _universe(path):
    """The plan's ETF list, with the synthetic market's metadata."""
    tickers = json.loads(Path(path).read_text())
    return make_universe({t: ASSET_CLASSES[t] for t in tickers if t in ASSET_CLASSES})


@pytest.fixture
def app(tmp_path):
    portfolio = tmp_path / "portfolio.json"
    portfolio.write_text(json.dumps({"holdings": [{"ticker": "EQ1", "shares": 10, "cost_basis_per_share": 90}], "cash": 20_000.0}))
    (tmp_path / "etfs.json").write_text(json.dumps(["EQ1"]))
    market = FakeMarket()
    client = TestClient(create_app(
        portfolio, tmp_path / "etfs.json", tmp_path / "state.json",
        engine_factory=lambda settings: make_engine(run_backtest=False),
        universe_factory=_universe,
        market_factory=lambda: market,
        claude_command=FAKE,
    ))
    return client, tmp_path, market


def _wait(client, plan_id):
    for _ in range(500):
        state = client.get(f"/api/state?plan={plan_id}").json()
        if state["agent"]["job"]["status"] != "running" and state["job"]["status"] != "running":
            return state
        time.sleep(0.02)
    raise AssertionError("did not finish")


def _plan(client):
    return client.post("/api/plans", json={}).json()["plan"]


def test_a_plan_goes_from_research_to_recorded_orders(app):
    client, tmp_path, market = app
    plan = _plan(client)
    pid = plan["id"]
    assert plan["step"] == "research" and plan["parameters"]["allocation"] == DEFAULT_SETTINGS["allocation"]

    # 1. Research: signals first, then Claude.
    assert client.post(f"/api/plans/{pid}/research", json={"focus": "rates", "budget": 7, "skills": ["macro-regime-detector"]}).status_code == 202
    state = _wait(client, pid)
    plan = state["plan"]
    run = plan["runs"]["research"]
    assert state["agent"]["job"]["error"] is None and run["status"] == "done" and run["fresh"]
    assert run["counts"]["searches"] == 1 and run["cost_usd"] == 4.2 and run["report"] == "reports/Polena ideas.md"
    assert plan["summary"] == "Focus was: rates."
    assert [(i["title"], i["kind"], i["max"]) for i in plan["ideas"]] == [
        ("Global stocks", "core", 1.0), ("Quality bonds", "core", 1.0), ("Gold hedge", "tilt", 0.08)]
    gold = plan["ideas"][2]
    assert gold["hints"] == ["GOLD"]
    assert plan["ideas"][0]["sources"] == [{"title": "Fed", "url": "https://www.federalreserve.gov/x"}]
    folder = Path(run["folder"])
    context = json.loads((folder / "context.json").read_text())
    assert context["portfolio"]["held"] == ["EQ1"] and "20000" not in json.dumps(context)
    assert context["signals"]["regime"]["regime"] and context["skills"] == ["macro-regime-detector"]
    args = json.loads((folder / "args.json").read_text())
    assert args[1].startswith("/polena:ideas") and args[args.index("--max-budget-usd") + 1] == "7.00"
    assert (tmp_path / "plans" / pid / "plan.json").is_file()
    assert "**inflationary**" in client.get(f"/api/plans/{pid}/report/research").json()["markdown"]

    # 2. Ideas: decide and give feedback, then Next asks Claude for ETFs.
    assert client.post(f"/api/plans/{pid}/step", json={"step": "parameters"}).status_code == 409
    assert client.post(f"/api/plans/{pid}/etfs").status_code == 422  # nothing selected yet
    client.post(f"/api/plans/{pid}/step", json={"step": "ideas"})
    ids = {i["title"]: i["id"] for i in plan["ideas"]}
    for title in ids:
        client.patch(f"/api/plans/{pid}/ideas/{ids[title]}", json={"status": "selected"})
    client.patch(f"/api/plans/{pid}/ideas/{ids['Gold hedge']}", json={"feedback": "Physical gold only."})
    assert client.patch(f"/api/plans/{pid}/ideas/{ids['Gold hedge']}", json={"status": "maybe"}).status_code == 422
    client.put(f"/api/plans/{pid}/feedback", json={"feedback": "Keep it cheap."})
    client.post(f"/api/plans/{pid}/etfs")
    state = _wait(client, pid)
    plan = state["plan"]
    assert plan["step"] == "etfs" and plan["runs"]["etfs"]["status"] == "done", plan["runs"]["etfs"]
    etf_context = json.loads((Path(plan["runs"]["etfs"]["folder"]) / "context.json").read_text())
    assert etf_context["feedback"] == "Keep it cheap." and len(etf_context["ideas"]) == 3
    # Holdings go with their weight, never an amount.
    [held] = etf_context["portfolio"]["held"]
    assert held["ticker"] == "EQ1" and 0 < held["weight"] < 0.2 and 0.8 < etf_context["portfolio"]["cash"] < 1
    assert "20000" not in json.dumps(etf_context)
    assert plan["etf_holdings"] == [{"ticker": "EQ1", "idea": ids["Global stocks"], "note": "Kept as the core."}]
    assert "made-up" not in plan["etfs"]
    stocks = plan["etfs"][ids["Global stocks"]]
    # Every proposal is a candidate the optimizer may use.
    assert [(e["ticker"], e["chosen"]) for e in stocks] == [("EQ1", True), ("EQ2", True), ("EQ3", True), ("EQ4", True)]
    assert stocks[0]["role"] == "primary" and stocks[0]["facts"]["twins"] == []
    assert stocks[0]["why"] == "EQ1 fits Global stocks." and stocks[0]["facts"]["expense_ratio"] is not None
    assert next(i for i in plan["ideas"] if i["title"] == "Gold hedge")["etf_note"] == "Feedback seen: Physical gold only."
    assert not plan["etfs_stale"]

    # 3. ETFs: one equity ETF capped at 25% cannot hold 80%; it needs the others.
    assert plan["build"]["problems"] == []
    client.patch(f"/api/plans/{pid}/etfs/{ids['Global stocks']}", json={"chosen": ["EQ1"]})
    plan = client.get(f"/api/state?plan={pid}").json()["plan"]
    assert any("needs more than 1 usable ETF" in p for p in plan["build"]["problems"])
    assert any("Global stocks has one usable ETF" in w for w in plan["build"]["warnings"])
    client.patch(f"/api/plans/{pid}/etfs/{ids['Global stocks']}", json={"chosen": ["EQ1", "EQ2", "EQ3", "EQ4"]})
    client.patch(f"/api/plans/{pid}/ideas/{ids['Gold hedge']}", json={"min": 0.02, "max": 0.06})
    plan = client.get(f"/api/state?plan={pid}").json()["plan"]
    assert plan["build"]["problems"] == [] and plan["build"]["classes"]["GOLD"] == "commodity"
    assert client.patch(f"/api/plans/{pid}/etfs/{ids['Gold hedge']}", json={"chosen": ["ZZZ"]}).status_code == 422
    client.post(f"/api/plans/{pid}/step", json={"step": "parameters"})

    # 4. Parameters, then optimize inside the sleeves.
    client.put(f"/api/plans/{pid}/parameters", json={"allocation": {"equity": 0.75, "bond": 0.2, "commodity": 0.05}})
    assert client.put(f"/api/plans/{pid}/parameters", json={"allocation": {"equity": 0.5}}).status_code == 422
    assert client.post(f"/api/plans/{pid}/optimize").status_code == 202
    state = _wait(client, pid)
    assert state["job"]["error"] is None, state["job"]
    plan = state["plan"]
    assert plan["step"] == "allocation"
    report = plan["allocation"]["result"]
    assert report["optimization"]["success"], report["optimization"]["message"]
    by_name = {s["name"]: s for s in report["allocation"]["sleeves"]}
    assert 0.02 - 1e-4 <= by_name["Gold hedge"]["target"] <= 0.06 + 1e-4
    assert json.loads((tmp_path / "plans" / pid / "etfs.json").read_text()) == ["EQ1", "EQ2", "EQ3", "EQ4", "BD1", "BD2", "GOLD"]
    assert json.loads((tmp_path / "etfs.json").read_text()) == ["EQ1"]  # the CLI's list is not touched
    assert state["session"]["plan"] == pid and state["settings"]["allocation"]["commodity"] == 0.05

    # 5. Orders, recorded: the plan is done and in the history.
    client.post(f"/api/plans/{pid}/step", json={"step": "orders"})
    first = state["session"]["orders"][0]["ticker"]
    client.patch(f"/api/session/orders/{first}", json={"placed": True})
    state = client.post("/api/session/record").json()
    assert state["plan"]["step"] == "done" and state["plan"]["recorded"]
    assert state["history"][-1]["plan"] == pid
    assert state["plans"][0]["step"] == "done"
    assert client.post(f"/api/plans/{pid}/research", json={}).status_code == 409


def _to_allocation(client):
    """A plan walked to an optimized allocation, every idea and ETF kept."""
    pid = _plan(client)["id"]
    client.post(f"/api/plans/{pid}/research", json={})
    plan = _wait(client, pid)["plan"]
    client.post(f"/api/plans/{pid}/step", json={"step": "ideas"})
    for idea in plan["ideas"]:
        client.patch(f"/api/plans/{pid}/ideas/{idea['id']}", json={"status": "selected"})
    client.post(f"/api/plans/{pid}/etfs")
    _wait(client, pid)
    client.post(f"/api/plans/{pid}/step", json={"step": "parameters"})
    client.put(f"/api/plans/{pid}/parameters", json={"allocation": {"equity": 0.75, "bond": 0.2, "commodity": 0.05}})
    client.post(f"/api/plans/{pid}/optimize")
    state = _wait(client, pid)
    assert state["plan"]["step"] == "allocation" and state["plan"]["allocation"]["verdict"] != "none", state["job"]
    return pid


def test_claude_assesses_the_allocation_without_seeing_amounts(app):
    client, _, _ = app
    pid = _plan(client)["id"]
    assert client.post(f"/api/plans/{pid}/review").status_code == 409  # nothing to assess yet

    pid = _to_allocation(client)
    plan = client.get(f"/api/state?plan={pid}").json()["plan"]
    assert plan["review"] is None and plan["runs"]["review"] is None and not plan["review_stale"]
    assert client.post(f"/api/plans/{pid}/review", json={"budget": 3}).status_code == 202
    state = _wait(client, pid)
    plan = state["plan"]
    run = plan["runs"]["review"]
    assert run["status"] == "done" and run["report"] == "review.md", run
    review = plan["review"]
    assert review["verdict"] == "adjust" and review["strengths"] == ["Costs are low."]
    assert review["allocation"] == plan["allocation"]["id"] and not plan["review_stale"]
    # Most severe first; labels Polena does not know are made safe.
    assert [(c["title"], c["severity"], c["step"]) for c in review["concerns"]] == [
        ("One ETF carries the core", "high", "etfs"), ("Odd", "medium", "none"), ("Small", "low", "none")]
    assert plan["step"] == "allocation"  # nothing in the plan moved

    folder = Path(run["folder"])
    args = json.loads((folder / "args.json").read_text())
    assert args[1].startswith("/polena:review") and args[args.index("--max-budget-usd") + 1] == "3.00"
    context = json.loads((folder / "context.json").read_text())
    assert context["portfolio_size"] == "under $25k"
    assert {"research", "etfs", "parameters", "allocation"} <= set(context)
    assert context["allocation"]["backtest"] is None or "strategy" in context["allocation"]["backtest"]
    assert len(context["research"]["ideas"]) == 3 and context["etfs"]["ideas"]
    text = json.dumps(context)
    for amount in ("portfolio_value", "residual_cash", "price", "shares", "min_trade_value", "20000"):
        assert amount not in text, amount
    trades = context["allocation"]["trades"]
    assert trades and all(abs(t["weight_change"]) < 1 for t in trades)
    assert "Size: under $25k" in client.get(f"/api/plans/{pid}/report/review").json()["markdown"]

    # A new allocation leaves the assessment behind, marked as about the old one.
    client.post(f"/api/plans/{pid}/optimize", json={"optimizer": "risk_parity"})
    plan = _wait(client, pid)["plan"]
    assert plan["review"]["verdict"] == "adjust" and plan["review_stale"]


def test_editing_an_earlier_step_moves_back_and_reuses_what_did_not_change(app):
    client, _, _ = app
    pid = _plan(client)["id"]
    client.post(f"/api/plans/{pid}/research", json={})
    plan = _wait(client, pid)["plan"]
    client.post(f"/api/plans/{pid}/step", json={"step": "ideas"})
    stocks = next(i for i in plan["ideas"] if i["title"] == "Global stocks")["id"]
    client.patch(f"/api/plans/{pid}/ideas/{stocks}", json={"status": "selected"})
    started = client.post(f"/api/plans/{pid}/etfs").json()
    assert started["plan"]["step"] == "etfs" and started["agent"]["job"]["kind"] == "etfs"  # the page shows the run
    plan = _wait(client, pid)["plan"]
    first_run = plan["runs"]["etfs"]["id"]
    client.patch(f"/api/plans/{pid}/etfs/{stocks}", json={"chosen": ["EQ1", "EQ2"]})

    # Back to ideas with nothing changed: Next reuses Claude's ETFs and the ticks.
    client.patch(f"/api/plans/{pid}/ideas/{stocks}", json={"status": "selected"})
    assert client.get(f"/api/state?plan={pid}").json()["plan"]["step"] == "ideas"
    plan = client.post(f"/api/plans/{pid}/etfs").json()["plan"]
    assert plan["step"] == "etfs" and plan["runs"]["etfs"]["id"] == first_run

    # New feedback makes the ETFs stale; asking again keeps the owner's ticks.
    client.patch(f"/api/plans/{pid}/ideas/{stocks}", json={"feedback": "Prefer accumulating funds."})
    assert client.get(f"/api/state?plan={pid}").json()["plan"]["etfs_stale"]
    client.post(f"/api/plans/{pid}/etfs")
    plan = _wait(client, pid)["plan"]
    assert plan["runs"]["etfs"]["id"] != first_run
    assert [e["ticker"] for e in plan["etfs"][stocks] if e["chosen"]] == ["EQ1", "EQ2"]
    assert [e["decided"] for e in plan["etfs"][stocks]] == [False, False, True, True]
    assert len(list((Path(plan["folder"])).glob("etfs-*"))) == 1  # the first round is kept

    # Revising the ideas with feedback keeps decisions on ideas that stay.
    client.put(f"/api/plans/{pid}/feedback", json={"feedback": "Give me more tilts."})
    client.post(f"/api/plans/{pid}/research", json={"revise": True})
    plan = _wait(client, pid)["plan"]
    assert plan["step"] == "ideas"
    assert "Small value" in [i["title"] for i in plan["ideas"]]
    kept = next(i for i in plan["ideas"] if i["title"] == "Global stocks")
    assert kept["id"] == stocks and kept["status"] == "selected" and kept["feedback"] == "Prefer accumulating funds."
    revise_context = json.loads((Path(plan["runs"]["research"]["folder"]) / "context.json").read_text())
    assert revise_context["previous"]["feedback"] == "Give me more tilts."


def test_new_plan_can_start_from_recent_research(app):
    client, _, market = app
    pid = _plan(client)["id"]
    client.post(f"/api/plans/{pid}/research", json={})
    _wait(client, pid)
    calls = len(market.price_calls)

    state = client.post("/api/plans", json={"reuse": True}).json()
    plan = state["plan"]
    assert plan["id"] != pid and plan["step"] == "ideas" and plan["runs"]["research"]["from_plan"] == pid
    assert all(i["status"] == "proposed" for i in plan["ideas"])
    assert client.get(f"/api/plans/{plan['id']}/report/research").status_code == 200
    assert [p["id"] for p in state["plans"]] == [plan["id"], pid]

    # Signals are cached for 15 days: a second research run does not fetch them again.
    client.post(f"/api/plans/{plan['id']}/research", json={})
    _wait(client, plan["id"])
    assert len(market.price_calls) == calls


def test_failures_are_reported_and_a_run_can_be_stopped(app, monkeypatch):
    client, _, _ = app
    pid = _plan(client)["id"]

    monkeypatch.setenv("FAKE_CLAUDE_MODE", "budget")
    client.post(f"/api/plans/{pid}/research", json={})
    state = _wait(client, pid)
    assert "spending cap" in state["agent"]["job"]["error"]
    assert state["plan"]["runs"]["research"]["status"] == "failed" and state["plan"]["ideas"] == []

    monkeypatch.setenv("FAKE_CLAUDE_MODE", "crash")
    client.post(f"/api/plans/{pid}/research", json={})
    state = _wait(client, pid)
    assert "exit code 3" in state["agent"]["job"]["error"] and "boom" in state["agent"]["job"]["error"]

    monkeypatch.setenv("FAKE_CLAUDE_MODE", "slow")
    client.post(f"/api/plans/{pid}/research", json={})
    for _ in range(200):
        if client.get("/api/state").json()["agent"]["job"].get("counts", {}).get("searches"):
            break
        time.sleep(0.02)
    assert client.post(f"/api/plans/{pid}/research", json={}).status_code == 409
    assert client.patch(f"/api/plans/{pid}/feedback", json={}).status_code == 405
    client.delete(f"/api/plans/{pid}/run")
    state = _wait(client, pid)
    assert state["plan"]["runs"]["research"]["status"] == "stopped"
    assert client.delete(f"/api/plans/{pid}/run").status_code == 409


def test_an_open_session_from_elsewhere_blocks_optimizing(app):
    client, tmp_path, _ = app
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({"session": {"created": "2026-12-05T10:00:00", "orders": []}}))
    pid = _plan(client)["id"]
    client.post(f"/api/plans/{pid}/research", json={})
    plan = _wait(client, pid)["plan"]
    client.post(f"/api/plans/{pid}/step", json={"step": "ideas"})
    for idea in plan["ideas"]:
        client.patch(f"/api/plans/{pid}/ideas/{idea['id']}", json={"status": "selected"})
    client.post(f"/api/plans/{pid}/etfs")
    plan = _wait(client, pid)["plan"]
    stocks = next(i for i in plan["ideas"] if i["title"] == "Global stocks")["id"]
    client.patch(f"/api/plans/{pid}/etfs/{stocks}", json={"chosen": ["EQ1", "EQ2", "EQ3", "EQ4"]})
    client.post(f"/api/plans/{pid}/step", json={"step": "parameters"})
    response = client.post(f"/api/plans/{pid}/optimize")
    assert response.status_code == 409 and "2026-12-05" in response.json()["detail"]


def test_unknown_plans_are_not_found(app):
    client, _, _ = app
    assert client.get("/api/state?plan=../etc").json()["plan"] is None
    assert client.post("/api/plans/../x/research", json={}).status_code == 404
    assert client.post("/api/plans/2026-01-01-000000/research", json={}).status_code == 404


def test_only_the_owners_own_ticks_survive_a_new_round():
    from robo_advisor.web.plans import parse_etfs

    plan = {"ideas": [{"id": "c", "title": "Core", "status": "selected"}], "etfs": {"c": [
        {"ticker": "VTI", "chosen": True},                     # an earlier default
        {"ticker": "VEA", "chosen": False},                    # an earlier default, under the old rule
        {"ticker": "VWO", "chosen": False, "decided": True},   # the owner unticked it
    ]}}
    answer = {"ideas": [{"id": "c", "etfs": [
        {"ticker": t, "name": t, "asset_class": "equity", "why": "", "role": "alternative"} for t in ("VTI", "VEA", "VWO", "AVUV")
    ]}]}
    etfs, _ = parse_etfs(answer, plan)
    assert [(e["ticker"], e["chosen"]) for e in etfs["c"]] == [("VTI", True), ("VEA", True), ("VWO", False), ("AVUV", True)]


def test_ideas_keep_the_owners_decisions_on_revision():
    earlier = [{"id": "a1", "title": "Gold", "status": "rejected", "feedback": "No", "min": 0.0, "max": 0.03}]
    ideas = parse_ideas({"ideas": [
        {"title": "gold", "kind": "tilt", "thesis": "", "tickers": ["GLDM"]},
        {"title": "World", "kind": "core", "thesis": "", "tickers": ["VT"], "max_weight": 0.5},
        {"title": "World", "kind": "core", "thesis": "", "tickers": ["VT"]},
    ]}, earlier)
    assert [(i["title"], i["id"], i["status"], i["max"]) for i in ideas] == [
        ("gold", "a1", "rejected", 0.03), ("World", ideas[1]["id"], "proposed", 1.0)]


def test_sleeves_explain_what_blocks_the_optimization():
    plan = {"ideas": [
        {"id": "c", "title": "Core", "kind": "core", "status": "selected", "min": 0.9, "max": 1.0},
        {"id": "t", "title": "Tilt", "kind": "tilt", "status": "selected", "min": 0.2, "max": 0.3},
        {"id": "n", "title": "Nothing ticked", "kind": "tilt", "status": "selected", "min": 0.0, "max": 0.05},
    ], "etfs": {
        "c": [{"ticker": "VT", "asset_class": "equity", "chosen": True, "facts": {"history_days": 100}}],
        "t": [{"ticker": "GLDM", "asset_class": "commodity", "chosen": True, "facts": None}],
        "n": [{"ticker": "X", "asset_class": "equity", "chosen": False, "facts": None}],
    }}
    built = build_sleeves(plan, {**DEFAULT_SETTINGS, "allocation": {"equity": 0.8, "bond": 0.2}})
    text = " ".join(built["problems"])
    assert "Core needs at least 90%" in text and "add up to 110%" in text
    assert "no ticked ETF is bond" in text
    assert any("Nothing ticked has no ETF ticked" in w for w in built["warnings"])
    assert any("VT has 100 days" in w for w in built["warnings"])

    # An idea's ceiling can leave its asset class short of the target.
    plan["ideas"] = [{**plan["ideas"][0], "min": 0.0, "max": 0.06}]
    plan["etfs"]["c"] = [{"ticker": t, "asset_class": "equity", "chosen": True, "facts": None} for t in ("VT", "VTI", "VXUS", "IEFA")]
    built = build_sleeves(plan, {**DEFAULT_SETTINGS, "allocation": {"equity": 1.0}})
    assert built["problems"] == ["Equity needs at least 95%, but the ideas holding it allow 6% (Core at most 6%). Raise their limits in the ETFs step."]


def test_near_duplicate_etfs_count_once():
    import numpy as np
    import pandas as pd

    from robo_advisor.web.plans import twin_pairs, usable

    rng = np.random.default_rng(1)
    base = rng.normal(0, 0.01, 400)
    returns = pd.DataFrame({
        "VT": base, "VTI": base + rng.normal(0, 0.001, 400), "VWO": rng.normal(0, 0.01, 400),
    })
    prices = 100 * (1 + returns).cumprod()
    plan = {"etfs": {"c": [{"ticker": t} for t in ("VT", "VTI", "VWO")]}}
    pairs = twin_pairs(plan, prices)
    assert [t["ticker"] for t in pairs[("c", "VT")]] == ["VTI"] and ("c", "VWO") not in pairs
    chosen = [{"ticker": t, "facts": {"twins": pairs.get(("c", t), [])}} for t in ("VT", "VTI", "VWO")]
    kept, merged = usable(chosen, 0.95)
    assert kept == ["VT", "VWO"] and merged[0][:2] == ("VT", "VTI")
    assert usable(chosen, 0.999)[0] == ["VT", "VTI", "VWO"]


def test_proposals_that_copy_a_holding_are_found():
    import numpy as np
    import pandas as pd

    from robo_advisor.web.plans import held_twins

    rng = np.random.default_rng(2)
    gold = rng.normal(0, 0.01, 400)
    returns = pd.DataFrame({
        "GLD": gold, "GLDM": gold + rng.normal(0, 0.0005, 400), "VTI": rng.normal(0, 0.01, 400),
    })
    prices = 100 * (1 + returns).cumprod()
    plan = {"etfs": {"g": [{"ticker": "GLDM"}], "c": [{"ticker": "VTI"}]}}
    found = held_twins(plan, prices, ["GLD", "VTI"])
    # GLDM copies GLD, held outside the proposals; VTI is proposed, so it is no outside copy.
    assert list(found) == ["GLDM"] and found["GLDM"][0]["ticker"] == "GLD" and found["GLDM"][0]["correlation"] > 0.99
    # Held too, GLDM is still flagged: GLD is the same gold outside the plan.
    assert list(held_twins(plan, prices, ["GLD", "GLDM"])) == ["GLDM"]
    # Once GLD is proposed as well, the idea's own twin check covers it.
    plan["etfs"]["g"].append({"ticker": "GLD"})
    assert held_twins(plan, prices, ["GLD", "GLDM"]) == {}


def test_command_limits_claude_to_research_tools():
    command = build_command(["claude"], 12.5, "opus")
    assert command[command.index("--max-budget-usd") + 1] == "12.50"
    assert command[command.index("--model") + 1] == "opus"
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert json.loads(command[command.index("--json-schema") + 1]) == IDEAS_SCHEMA
    assert command[command.index("-p") + 1].startswith("/polena:ideas")
    etfs = build_command(["claude"], 3, skill=ETF_SKILL)
    assert etfs[etfs.index("-p") + 1].startswith("/polena:etfs")
    assert json.loads(etfs[etfs.index("--json-schema") + 1]) == ETFS_SCHEMA
    assert "Bash" not in TOOLS and not any(rule.startswith("Bash") for rule in ALLOWED)
    assert "Write(./**)" in ALLOWED and "Write" not in ALLOWED
    assert "--model" not in build_command(["claude"], 5)


def test_progress_counts_researchers_searches_and_skills():
    progress = Progress()
    progress.read({"type": "system", "subtype": "init", "skills": ["deep-research"], "model": "m"})
    progress.read({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Task", "input": {"description": "Rates"}},
        {"type": "tool_use", "name": "WebSearch", "input": {"query": "cpi"}},
        {"type": "tool_use", "name": "WebFetch", "input": {"url": "https://www.bls.gov/cpi"}},
        {"type": "tool_use", "name": "Read", "input": {"file_path": "context.json"}},
        {"type": "text", "text": "thinking"},
    ]}})
    snap = progress.snapshot()
    assert snap["counts"] == {"researchers": 1, "searches": 1, "pages": 1, "skills": 0}
    assert [(a["kind"], a["text"]) for a in snap["activity"]] == [
        ("tool", "Claude Code started"), ("tool", "Researcher: Rates"), ("tool", "Searching: cpi"),
        ("tool", "Reading www.bls.gov"), ("text", "thinking")]
    progress.read({"type": "assistant", "parent_tool_use_id": "t1", "message": {"content": [{"type": "text", "text": "sub"}]}})
    assert progress.snapshot()["activity"][-1]["text"] == "thinking"  # researchers' own text stays out


def test_options_are_checked():
    assert read_options({}, {})["budget"] == 10.0
    assert read_options({"skills": " a, ,b "}, {})["skills"] == ["a", "b"]
    assert read_options({"skills": ["x:y", "x:y", "z"]}, {})["skills"] == ["x:y", "z"]
    with pytest.raises(SettingsError, match="not a skill name"):
        read_options({"skills": ["rm -rf /"]}, {})
    with pytest.raises(SettingsError, match="at most 10"):
        read_options({"skills": [f"s{i}" for i in range(11)]}, {})
    with pytest.raises(SettingsError, match="spending cap"):
        read_options({"budget": 500}, {})
    with pytest.raises(SettingsError, match="Unknown model"):
        read_options({"model": "gpt"}, {})


def test_missing_claude_is_explained(tmp_path):
    client = TestClient(create_app(
        tmp_path / "p.json", tmp_path / "e.json", tmp_path / "s.json",
        market_factory=FakeMarket, claude_command=["no-such-claude-xyz"],
    ))
    assert client.get("/api/state").json()["agent"]["available"] is False
    pid = client.post("/api/plans", json={}).json()["plan"]["id"]
    response = client.post(f"/api/plans/{pid}/research", json={})
    assert response.status_code == 422 and "no-such-claude-xyz was not found" in response.json()["detail"]


def test_installed_skills_are_listed_without_a_model_call(app, tmp_path, monkeypatch):
    client, _, _ = app
    home = tmp_path / "home"
    for name, description in [
        ("macro-regime-detector", "Detects macro regime shifts from cross-asset ratios."),
        ("theme-factory", "Styles slides and documents with a colour theme."),
        ("deep-research", "Research a topic across many sources."),
    ]:
        folder = home / ".claude" / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: >\n  {description}\n---\n# x\n")
    monkeypatch.setattr(Path, "home", lambda: home)

    started = time.monotonic()
    catalog = client.post("/api/research/skills").json()["agent"]["catalog"]
    assert time.monotonic() - started < 10
    by_name = {s["name"]: s for s in catalog["skills"]}
    assert "polena:ideas" not in by_name and "polena:etfs" not in by_name
    assert by_name["deep-research"]["always"] and not by_name["deep-research"]["suggested"]
    assert by_name["macro-regime-detector"]["suggested"]
    assert not by_name["theme-factory"]["suggested"]
    assert [s["name"] for s in catalog["skills"]][:2] == ["deep-research", "macro-regime-detector"]
    stamp = catalog["fetched_at"]
    assert client.post("/api/research/skills").json()["agent"]["catalog"]["fetched_at"] == stamp


def test_freshness_window():
    from datetime import datetime
    now = datetime(2026, 12, 5, 12, 0)
    assert is_fresh("2026-11-21T12:00:01", now)
    assert not is_fresh("2026-11-20T12:00:00", now)
    assert not is_fresh(None, now)

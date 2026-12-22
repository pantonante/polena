"""Plans, from Claude's research to recorded orders, against a stand-in claude."""

import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from robo_advisor.research.agent import (
    ALLOWED,
    BUILD_SCHEMA,
    BUILD_SKILL,
    IDEAS_SCHEMA,
    TOOLS,
    Progress,
    build_command,
)
from robo_advisor.web.app import create_app
from robo_advisor.web.plans import is_fresh, migrate, parse_ideas, read_options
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

    # 2. Ideas: decide and give feedback, then on to the limits.
    assert client.post(f"/api/plans/{pid}/step", json={"step": "limits"}).status_code == 409  # still at research
    client.post(f"/api/plans/{pid}/step", json={"step": "ideas"})
    assert client.post(f"/api/plans/{pid}/step", json={"step": "limits"}).status_code == 422  # nothing selected yet
    ids = {i["title"]: i["id"] for i in plan["ideas"]}
    for title in ids:
        client.patch(f"/api/plans/{pid}/ideas/{ids[title]}", json={"status": "selected"})
    client.patch(f"/api/plans/{pid}/ideas/{ids['Gold hedge']}", json={"feedback": "Physical gold only."})
    assert client.patch(f"/api/plans/{pid}/ideas/{ids['Gold hedge']}", json={"status": "maybe"}).status_code == 422
    client.put(f"/api/plans/{pid}/feedback", json={"feedback": "Keep it cheap."})
    assert client.post(f"/api/plans/{pid}/build", json={}).status_code == 409  # the limits come first
    assert client.post(f"/api/plans/{pid}/step", json={"step": "limits"}).json()["plan"]["step"] == "limits"

    # 3. Limits are the owner's; Claude's own choices are not set here.
    plan = client.put(f"/api/plans/{pid}/limits", json={
        "allocation": {"equity": 0.75, "bond": 0.2, "commodity": 0.05}, "optimizer": "min_cvar",
    }).json()["plan"]
    assert plan["parameters"]["allocation"]["commodity"] == 0.05 and plan["parameters"]["optimizer"] == "mean_variance"
    assert client.put(f"/api/plans/{pid}/limits", json={"allocation": {"equity": 0.5}}).status_code == 422
    plan = client.patch(f"/api/plans/{pid}/ideas/{ids['Gold hedge']}", json={"min": 0.02, "max": 0.06}).json()["plan"]
    assert plan["step"] == "limits" and plan["check"]["problems"] == []

    # 4. Claude builds the allocation; Polena runs its setup with the backtest.
    started = client.post(f"/api/plans/{pid}/build", json={"budget": 4, "note": "Keep it simple."}).json()
    assert started["plan"]["step"] == "allocation" and started["agent"]["job"]["kind"] == "build"
    state = _wait(client, pid)
    assert state["agent"]["job"]["error"] is None and state["job"]["error"] is None, (state["agent"]["job"], state["job"])
    plan = state["plan"]
    run = plan["runs"]["build"]
    assert run["status"] == "done" and run["report"] == "build.md", run
    folder = Path(run["folder"])
    args = json.loads((folder / "args.json").read_text())
    assert args[1].startswith("/polena:build") and args[args.index("--max-budget-usd") + 1] == "4.00"
    servers = json.loads(args[args.index("--mcp-config") + 1])["mcpServers"]
    assert servers["polena"]["type"] == "http" and "/mcp/" in servers["polena"]["url"]
    assert "mcp__polena" in args and "--strict-mcp-config" in args

    context = json.loads((folder / "context.json").read_text())
    assert context["owner_note"] == "Keep it simple." and context["research"]["feedback"] == "Keep it cheap."
    gold = next(i for i in context["ideas"] if i["title"] == "Gold hedge")
    assert (gold["min"], gold["max"], gold["feedback"]) == (0.02, 0.06, "Physical gold only.")
    assert context["limits"]["allocation"]["commodity"] == 0.05 and context["previous"] is None
    # Holdings go with their weight and the size as a band, never an amount.
    [held] = context["portfolio"]["held"]
    assert held["ticker"] == "EQ1" and 0 < held["weight"] < 0.2 and context["portfolio"]["size"] == "under $25k"
    assert 0 < context["costs"]["smallest_order"] < 0.01
    text = json.dumps(context)
    assert "20000" not in text and '"value"' not in text

    build = plan["build"]
    assert build["status"] == "done" and build["verdict"] == "adjust" and build["strengths"] == ["Spread across 7 ETFs."]
    assert build["setup"]["objective"]["method"] == "risk_parity" and build["setup"]["tighter"] == {"max_position_weight": 0.2}
    assert [e["ticker"] for e in build["etfs"]] == ["EQ1", "EQ2", "EQ3", "EQ4", "BD1", "BD2", "GOLD"]
    assert build["etfs"][0]["why"] == "EQ1 adds breadth." and build["etfs"][0]["idea"] == ids["Global stocks"]
    assert build["holdings"] == [{"ticker": "EQ1", "note": "Kept in the core."}]
    assert plan["facts"]["GOLD"]["expense_ratio"] is not None  # Polena checks every fund Claude picked
    assert not plan["build_stale"]

    report = plan["allocation"]["result"]
    assert plan["allocation"]["optimizer"] == "risk_parity"
    assert report["optimization"]["success"], report["optimization"]["message"]
    by_name = {s["name"]: s for s in report["allocation"]["sleeves"]}
    assert 0.02 - 1e-4 <= by_name["Gold hedge"]["target"] <= 0.06 + 1e-4
    assert max(w for t, w in report["weights"]["target"].items() if t != "_CASH") <= 0.2 + 1e-4  # Claude's tighter cap
    assert json.loads((tmp_path / "plans" / pid / "etfs.json").read_text()) == ["EQ1", "EQ2", "EQ3", "EQ4", "BD1", "BD2", "GOLD"]
    assert json.loads((tmp_path / "etfs.json").read_text()) == ["EQ1"]  # the CLI's list is not touched
    assert state["session"]["plan"] == pid and state["settings"]["allocation"]["commodity"] == 0.05
    assert "| Trial |" in client.get(f"/api/plans/{pid}/report/build").json()["markdown"]

    # A changed limit leaves the plan where it is and marks the build as out of date.
    plan = client.patch(f"/api/plans/{pid}/ideas/{ids['Gold hedge']}", json={"max": 0.07}).json()["plan"]
    assert plan["step"] == "allocation" and plan["build_stale"]

    # 5. Orders, recorded: the plan is done and in the history.
    client.post(f"/api/plans/{pid}/step", json={"step": "orders"})
    first = state["session"]["orders"][0]["ticker"]
    client.patch(f"/api/session/orders/{first}", json={"placed": True})
    state = client.post("/api/session/record").json()
    assert state["plan"]["step"] == "done" and state["plan"]["recorded"]
    assert state["history"][-1]["plan"] == pid
    assert state["plans"][0]["step"] == "done"
    assert client.post(f"/api/plans/{pid}/research", json={}).status_code == 409
    assert client.post(f"/api/plans/{pid}/build", json={}).status_code == 409


def test_part_of_the_orders_can_be_recorded_and_a_recorded_plan_reopened(app):
    client, tmp_path, market = app
    pid = _to_allocation(client)
    client.post(f"/api/plans/{pid}/step", json={"step": "orders"})
    orders = client.get(f"/api/state?plan={pid}").json()["session"]["orders"]
    assert len(orders) >= 3
    assert client.post("/api/session/record", json={"keep_rest": True}).status_code == 422  # nothing ticked

    # Place one, keep the rest open: holdings change, the plan stays at its orders.
    client.patch(f"/api/session/orders/{orders[0]['ticker']}", json={"placed": True})
    state = client.post("/api/session/record", json={"keep_rest": True}).json()
    entry = state["history"][-1]
    assert [o["ticker"] for o in entry["placed"]] == [orders[0]["ticker"]]
    assert entry["skipped"] == [] and entry["still_open"] == [o["ticker"] for o in orders[1:]]
    assert [o["ticker"] for o in state["session"]["orders"]] == entry["still_open"]
    assert state["session"]["recorded_part"] == entry["date"]
    assert state["plan"]["step"] == "orders"
    held = {h["ticker"] for h in json.loads((tmp_path / "portfolio.json").read_text())["holdings"]}
    assert orders[0]["ticker"] in held

    # Close it with one more placed: the plan is done.
    client.patch(f"/api/session/orders/{orders[1]['ticker']}", json={"placed": True})
    state = client.post("/api/session/record", json={}).json()
    assert state["session"] is None and state["plan"]["step"] == "done"
    assert state["history"][-1]["skipped"] == [o["ticker"] for o in orders[2:]]
    assert client.post(f"/api/plans/{pid}/build/run").status_code == 409

    # Reopened, Claude's setup runs on the holdings as they are now.
    assert client.post(f"/api/plans/{pid}/reopen").status_code == 202
    state = _wait(client, pid)
    plan = state["plan"]
    assert plan["step"] == "allocation" and plan["recorded"] is None and len(plan["recorded_parts"]) == 1
    assert state["session"]["plan"] == pid
    current = state["session"]["result"]["weights"]["current"]
    assert current[orders[0]["ticker"]] > 0 and current[orders[1]["ticker"]] > 0  # starts from what was bought
    assert len(state["history"]) == 2  # what was recorded stays recorded
    assert client.post(f"/api/plans/{pid}/reopen").status_code == 409  # already open


def _to_limits(client):
    """A plan with every idea selected, at the limits step."""
    pid = _plan(client)["id"]
    client.post(f"/api/plans/{pid}/research", json={})
    plan = _wait(client, pid)["plan"]
    client.post(f"/api/plans/{pid}/step", json={"step": "ideas"})
    for idea in plan["ideas"]:
        client.patch(f"/api/plans/{pid}/ideas/{idea['id']}", json={"status": "selected"})
    client.post(f"/api/plans/{pid}/step", json={"step": "limits"})
    client.put(f"/api/plans/{pid}/limits", json={"allocation": {"equity": 0.75, "bond": 0.2, "commodity": 0.05}})
    return pid


def _to_allocation(client):
    """A plan Claude has built an allocation for."""
    pid = _to_limits(client)
    client.post(f"/api/plans/{pid}/build", json={})
    state = _wait(client, pid)
    assert state["plan"]["allocation"]["verdict"] != "none", (state["agent"]["job"], state["job"])
    return pid


def test_a_new_build_continues_from_the_last_and_keeps_the_owners_vetoes(app, monkeypatch):
    client, _, _ = app
    pid = _to_allocation(client)
    first = client.get(f"/api/state?plan={pid}").json()["plan"]["build"]

    plan = client.post(f"/api/plans/{pid}/vetoes", json={"ticker": "bd2", "note": "Too small a fund."}).json()["plan"]
    assert plan["vetoed"] == {"BD2": "Too small a fund."} and plan["build_stale"]
    assert client.post(f"/api/plans/{pid}/vetoes", json={"ticker": ""}).status_code == 422

    client.post(f"/api/plans/{pid}/build", json={})
    state = _wait(client, pid)
    plan = state["plan"]
    assert plan["runs"]["build"]["status"] == "done", plan["runs"]["build"]
    context = json.loads((Path(plan["runs"]["build"]["folder"]) / "context.json").read_text())
    assert context["previous"]["setup"] == first["setup"] and context["previous"]["verdict"] == "adjust"
    assert context["limits"]["vetoed"] == [{"ticker": "BD2", "note": "Too small a fund."}]
    assert "BD2" not in [e["ticker"] for e in plan["build"]["etfs"]] and not plan["build_stale"]
    assert plan["build_previous"]["run"] == first["run"]
    assert len(list(Path(plan["folder"]).glob("build-*"))) == 1  # the first round is kept

    # A setup that loosens a limit is refused, however it arrives; the last good build stays.
    monkeypatch.setenv("FAKE_CLAUDE_SETUP", "loose")
    client.post(f"/api/plans/{pid}/build", json={})
    state = _wait(client, pid)
    error = state["agent"]["job"]["error"]
    assert "does not keep your limits" in error and "loosens" in error
    plan = state["plan"]
    assert plan["build"]["status"] == "failed" and plan["build_previous"]["setup"]
    assert plan["allocation"] is not None  # the earlier allocation is still there

    # Claude's last good setup can be run again without Claude.
    plan = client.delete(f"/api/plans/{pid}/vetoes/BD2").json()["plan"]
    assert plan["vetoed"] == {}
    assert client.post(f"/api/plans/{pid}/build/run").status_code == 202
    state = _wait(client, pid)
    assert state["job"]["error"] is None and state["plan"]["allocation"]["verdict"] != "none"
    assert "BD2" not in state["plan"]["allocation"]["result"]["weights"]["target"]


def _mcp(client, token, method, params=None, id=1):
    body = {"jsonrpc": "2.0", "method": method, **({"id": id} if id is not None else {}), "params": params or {}}
    return client.post(f"/mcp/{token}", json=body)


def _call(client, token, name, arguments):
    answer = _mcp(client, token, "tools/call", {"name": name, "arguments": arguments}).json()["result"]
    return answer["isError"], answer["content"][0]["text"]


def test_claude_tries_setups_raises_concerns_and_asks_for_changes_while_it_works(app, monkeypatch):
    client, _, _ = app
    pid = _to_limits(client)
    ideas = {i["title"]: i["id"] for i in client.get(f"/api/state?plan={pid}").json()["plan"]["ideas"]}
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "slow")
    plan = client.post(f"/api/plans/{pid}/build", json={}).json()["plan"]
    folder = Path(plan["folder"]) / "build"
    for _ in range(500):
        if (folder / "args.json").exists():
            break
        time.sleep(0.02)
    args = json.loads((folder / "args.json").read_text())
    url = json.loads(args[args.index("--mcp-config") + 1])["mcpServers"]["polena"]["url"]
    token = url.rsplit("/", 1)[1]

    assert client.post("/mcp/not-the-token", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 404
    assert client.get(f"/mcp/{token}").status_code == 405
    init = _mcp(client, token, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}).json()["result"]
    assert init["protocolVersion"] == "2025-06-18" and "tools" in init["capabilities"]
    assert _mcp(client, token, "notifications/initialized", id=None).status_code == 202
    tools = _mcp(client, token, "tools/list").json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["fund_facts", "optimize", "raise_concern", "request_change"]
    assert _mcp(client, token, "nope").json()["error"]["code"] == -32601

    stocks, bonds, gold = ideas["Global stocks"], ideas["Quality bonds"], ideas["Gold hedge"]
    etfs = [{"ticker": t, "idea": stocks, "asset_class": "equity"} for t in ("EQ1", "EQ2", "EQ3", "EQ4")] + [
        {"ticker": "BD1", "idea": bonds, "asset_class": "bond"}, {"ticker": "BD2", "idea": bonds, "asset_class": "bond"},
        {"ticker": "GOLD", "idea": gold, "asset_class": "commodity"}]

    # The owner's limits cannot be loosened, only tightened.
    failed, text = _call(client, token, "optimize", {"etfs": etfs, "objective": {"method": "mean_variance"},
                                                     "tighter": {"max_position_weight": 0.5}})
    assert failed and "loosens the owner's limit" in text and "request_change" in text
    failed, text = _call(client, token, "optimize", {"etfs": etfs + [{"ticker": "X", "idea": "nope", "asset_class": "equity"}],
                                                     "objective": {"method": "mean_variance"}})
    assert failed and "not the id of a selected idea" in text

    failed, text = _call(client, token, "optimize", {
        "etfs": etfs, "objective": {"method": "mean_variance", "mvo_mode": "max_sharpe"},
        "estimates": {"return_estimator": "shrunk"}, "tighter": {"ideas": {gold: {"max": 0.04}}},
        "note": "max Sharpe, gold at most 4%",
    })
    assert not failed, text
    result = json.loads(text)
    assert result["trial"] == 3 and result["solved"], result
    assert {w["ticker"] for w in result["weights"]} >= {"EQ1"} and "risk_share" in result["weights"][0]
    shares = [w["risk_share"] for w in result["weights"] if w["risk_share"] is not None]
    assert abs(sum(shares) - 1) < 0.02
    gold_row = next(i for i in result["ideas"] if i["id"] == gold)
    assert gold_row["max"] == 0.04 and gold_row["target"] <= 0.04 + 1e-4
    assert {c["asset_class"] for c in result["asset_classes"]} >= {"equity", "bond", "commodity"}
    assert result["concentration"]["positions"] >= 1 and "turnover" in result["trading"]
    assert "backtest" not in result and "portfolio_value" not in text and "20000" not in text

    failed, text = _call(client, token, "fund_facts", {"tickers": ["EQ1", "eq2"]})
    assert not failed and set(json.loads(text)["facts"]) == {"EQ1", "EQ2"}

    # Concerns and requests show on the page while Claude works.
    failed, text = _call(client, token, "raise_concern", {"title": "Bonds are thin", "detail": "Two bond ETFs.",
                                                          "severity": "high", "trial": 3})
    assert not failed
    failed, text = _call(client, token, "request_change", {"kind": "idea_bounds", "idea": gold, "min": 0.0, "max": 0.1,
                                                           "reason": "Gold binds at 6% in trial 3.", "expected": "More ballast."})
    assert not failed
    failed, text = _call(client, token, "request_change", {"kind": "new_idea", "title": "Short Treasuries",
                                                           "thesis": "Ballast.", "idea_kind": "core", "max": 0.2,
                                                           "reason": "Bond risk sits in one ETF.", "expected": "Spread."})
    assert not failed
    failed, text = _call(client, token, "request_change", {"kind": "asset_classes", "allocation": {"equity": 0.5},
                                                           "reason": "x", "expected": "y"})
    assert failed and "100%" in text
    plan = client.get(f"/api/state?plan={pid}").json()["plan"]
    build = plan["build"]
    assert [t["n"] for t in build["trials"]] == [1, 2, 3] and build["trials"][2]["solved"]
    assert build["trials"][0]["error"] and build["trials"][2]["note"] == "max Sharpe, gold at most 4%"
    assert [c["title"] for c in build["concerns"]] == ["Bonds are thin"]
    assert [(r["kind"], r["decision"]) for r in build["requests"]] == [("idea_bounds", "open"), ("new_idea", "open")]
    assert (folder / "trials" / "3.json").is_file()

    # The owner cannot change the plan under Claude; stopping keeps what it found.
    assert client.patch(f"/api/plans/{pid}/ideas/{gold}", json={"max": 0.1}).status_code == 409
    client.delete(f"/api/plans/{pid}/run")
    plan = _wait(client, pid)["plan"]
    assert plan["build"]["status"] == "stopped" and plan["build"]["concerns"]
    assert _mcp(client, token, "ping").status_code == 404  # the tools end with the run

    # Accepting a request makes the change; rejecting does not.
    bounds, new_idea = plan["build"]["requests"]
    plan = client.patch(f"/api/plans/{pid}/requests/{bounds['id']}", json={"decision": "accepted"}).json()["plan"]
    assert next(i for i in plan["ideas"] if i["id"] == gold)["max"] == 0.1
    assert client.patch(f"/api/plans/{pid}/requests/{bounds['id']}", json={"decision": "rejected"}).status_code == 422
    plan = client.patch(f"/api/plans/{pid}/requests/{new_idea['id']}", json={"decision": "accepted"}).json()["plan"]
    added = next(i for i in plan["ideas"] if i["title"] == "Short Treasuries")
    assert added["status"] == "selected" and added["kind"] == "core" and added["max"] == 0.2 and added["from_build"]
    assert client.patch(f"/api/plans/{pid}/requests/nope", json={"decision": "accepted"}).status_code == 404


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


def test_an_open_session_from_elsewhere_blocks_building(app):
    client, tmp_path, _ = app
    pid = _to_limits(client)
    (tmp_path / "state.json").write_text(json.dumps({"session": {"created": "2026-12-05T10:00:00", "orders": []}}))
    response = client.post(f"/api/plans/{pid}/build", json={})
    assert response.status_code == 409 and "2026-12-05" in response.json()["detail"]


def test_limits_that_cannot_work_block_a_build_before_claude_runs(app):
    client, _, _ = app
    pid = _to_limits(client)
    ideas = client.get(f"/api/state?plan={pid}").json()["plan"]["ideas"]
    for idea in ideas:
        client.patch(f"/api/plans/{pid}/ideas/{idea['id']}", json={"min": 0.4, "max": 1.0})
    plan = client.get(f"/api/state?plan={pid}").json()["plan"]
    assert plan["check"]["problems"] == ["The ideas' minimums add up to 120%, more than the whole portfolio."]
    response = client.post(f"/api/plans/{pid}/build", json={})
    assert response.status_code == 422 and "120%" in response.json()["detail"]


def test_plans_from_earlier_versions_open_at_the_limits():
    old = {"id": "x", "step": "parameters", "runs": {"research": None, "etfs": None, "review": None}, "ideas": []}
    plan = migrate(old)
    assert plan["step"] == "limits" and plan["runs"]["build"] is None and plan["vetoed"] == {} and plan["build"] is None


def test_unknown_plans_are_not_found(app):
    client, _, _ = app
    assert client.get("/api/state?plan=../etc").json()["plan"] is None
    assert client.post("/api/plans/../x/research", json={}).status_code == 404
    assert client.post("/api/plans/2026-01-01-000000/research", json={}).status_code == 404


def test_ideas_keep_the_owners_decisions_on_revision():
    earlier = [{"id": "a1", "title": "Gold", "status": "rejected", "feedback": "No", "min": 0.0, "max": 0.03}]
    ideas = parse_ideas({"ideas": [
        {"title": "gold", "kind": "tilt", "thesis": "", "tickers": ["GLDM"]},
        {"title": "World", "kind": "core", "thesis": "", "tickers": ["VT"], "max_weight": 0.5},
        {"title": "World", "kind": "core", "thesis": "", "tickers": ["VT"]},
    ]}, earlier)
    assert [(i["title"], i["id"], i["status"], i["max"]) for i in ideas] == [
        ("gold", "a1", "rejected", 0.03), ("World", ideas[1]["id"], "proposed", 1.0)]


def test_command_limits_claude_to_research_tools():
    command = build_command(["claude"], 12.5, "opus")
    assert command[command.index("--max-budget-usd") + 1] == "12.50"
    assert command[command.index("--model") + 1] == "opus"
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert json.loads(command[command.index("--json-schema") + 1]) == IDEAS_SCHEMA
    assert command[command.index("-p") + 1].startswith("/polena:ideas")
    assert "--mcp-config" not in command and "mcp__polena" not in command
    build = build_command(["claude"], 3, skill=BUILD_SKILL, mcp_url="http://127.0.0.1:8377/mcp/abc")
    assert build[build.index("-p") + 1].startswith("/polena:build")
    assert json.loads(build[build.index("--json-schema") + 1]) == BUILD_SCHEMA
    config = json.loads(build[build.index("--mcp-config") + 1])
    assert config == {"mcpServers": {"polena": {"type": "http", "url": "http://127.0.0.1:8377/mcp/abc"}}}
    assert "mcp__polena" in build and "--strict-mcp-config" in build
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
    assert snap["counts"] == {"researchers": 1, "searches": 1, "pages": 1, "skills": 0, "trials": 0}
    assert [(a["kind"], a["text"]) for a in snap["activity"]] == [
        ("tool", "Claude Code started with m"), ("tool", "Researcher: Rates"), ("tool", "Searching: cpi"),
        ("tool", "Reading www.bls.gov"), ("tool", "Reading context.json"), ("text", "thinking")]
    progress.read({"type": "assistant", "parent_tool_use_id": "t1", "message": {"content": [{"type": "text", "text": "sub"}]}})
    assert progress.snapshot()["activity"][-1]["text"] == "thinking"  # researchers' own text stays out
    progress.read({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "mcp__polena__optimize", "input": {"note": "risk parity, 7 ETFs"}},
        {"type": "tool_use", "name": "mcp__polena__raise_concern", "input": {"title": "Bonds are thin"}},
    ]}})
    snap = progress.snapshot()
    assert snap["counts"]["trials"] == 1
    assert [a["text"] for a in snap["activity"][-2:]] == ["Trial: risk parity, 7 ETFs", "Concern: Bonds are thin"]


def test_progress_follows_thinking_and_reads_trial_results():
    progress = Progress()
    stream = lambda inner: progress.read({"type": "stream_event", "event": inner})
    stream({"type": "content_block_start", "content_block": {"type": "thinking"}})
    stream({"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "Equity binds; "}})
    stream({"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "try risk parity."}})
    progress.read({"type": "system", "subtype": "thinking_tokens", "estimated_tokens_delta": 250})
    snap = progress.snapshot()
    assert snap["now"] == "Thinking: Equity binds; try risk parity." and snap["thinking"] == "Equity binds; try risk parity."
    assert snap["thought_tokens"] == 250
    progress.read({"type": "assistant", "message": {"content": [
        {"type": "thinking", "thinking": "Equity binds; try risk parity."},
        {"type": "tool_use", "id": "t1", "name": "mcp__polena__optimize", "input": {"note": "risk parity"}},
    ]}})
    trial = {"trial": 1, "solved": True, "expected": {"sharpe": 0.4, "volatility": 0.1},
             "concentration": {"largest": 0.2, "effective_positions": 5.5}, "ideas": [{"title": "Gold", "binds": "at its maximum"}]}
    progress.read({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": json.dumps(trial)}]}]}})
    snap = progress.snapshot()
    assert [(a["kind"], a["text"]) for a in snap["activity"]] == [
        ("thinking", "Equity binds; try risk parity."),
        ("tool", "Trial: risk parity"),
        ("result", "Trial 1: Sharpe 0.40, volatility 10.0%, largest 20.0%, 5.5 effective positions; at its limit: Gold"),
    ]
    assert snap["thinking"] == "" and snap["now"] == "Reading the result"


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
    assert "polena:ideas" not in by_name and "polena:build" not in by_name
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


def test_recorded_plans_are_followed_and_read_by_the_next_research(app):
    client, tmp_path, market = app
    pid = _to_allocation(client)
    state = client.get(f"/api/state?plan={pid}").json()
    assert not state["track"]["stale"] and state["track"]["plans"] == []
    # Apex sits in EQ1 and EQ2; the page shows it once, added up.
    apex = state["plan"]["allocation"]["companies"]["target"]["companies"][0]
    assert apex["name"] == "Apex Inc" and set(apex["through"]) == {"EQ1", "EQ2"}

    client.post(f"/api/plans/{pid}/step", json={"step": "orders"})
    for order in state["session"]["orders"]:
        client.patch(f"/api/session/orders/{order['ticker']}", json={"placed": True})
    state = client.post("/api/session/record", json={}).json()
    track = state["track"]
    assert track["stale"] and track["latest"] == pid
    core = track["plans"][0]["ideas"][0]
    assert core["title"] == "Global stocks" and core["taken"] and core["invalidation"].startswith("Global earnings")
    point = json.loads((tmp_path / "polena_track.json").read_text())["points"][0]
    assert point["before"]["shares"] == {"EQ1": 10} and len(point["after"]["shares"]) > 3
    assert not client.post("/api/track/refresh").json()["track"]["stale"]

    # The next research is told, and its checks land on the ideas that are held.
    second = _plan(client)["id"]
    client.post(f"/api/plans/{second}/research", json={})
    state = _wait(client, second)
    context = json.loads((Path(state["plan"]["runs"]["research"]["folder"]) / "context.json").read_text())
    assert [i["title"] for i in context["track_record"]["ideas"] if i["held"]][0] == "Global stocks"
    ideas = state["track"]["plans"][0]["ideas"]
    assert ideas[0]["checks"][-1]["state"] == "weakening"

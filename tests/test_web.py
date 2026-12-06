"""Tests for the web app's state, schedule and API."""

import json
import time
from datetime import date

import pytest
from fastapi.testclient import TestClient

from robo_advisor.models.portfolio import Holding, Portfolio
from robo_advisor.web.app import (
    build_constraints,
    build_engine,
    create_app,
    optimizer_params,
    to_json_safe,
)
from robo_advisor.web.store import (
    DEFAULT_SETTINGS,
    SettingsError,
    add_months,
    apply_fills,
    schedule,
    validate_settings,
)

from conftest import PRICES, make_engine, make_universe


def test_schedule_counts_from_the_last_session():
    history = [{"date": "2026-09-05"}]

    assert schedule([], 3, date(2026, 12, 5))["status"] == "never"
    on_time = schedule(history, 3, date(2026, 10, 1))
    assert on_time["next_due"] == "2026-12-05"
    assert on_time["days_until"] == 65
    assert on_time["status"] == "on_schedule"
    assert schedule(history, 3, date(2026, 11, 28))["status"] == "due_soon"
    assert schedule(history, 3, date(2026, 12, 5))["status"] == "due"
    assert schedule(history, 3, date(2027, 1, 30))["status"] == "overdue"


def test_add_months_handles_short_months_and_year_end():
    assert add_months(date(2026, 11, 30), 3) == date(2027, 2, 28)
    assert add_months(date(2026, 12, 5), 3) == date(2027, 3, 5)


def test_fills_update_shares_basis_and_cash():
    portfolio = Portfolio(holdings=[Holding("EQ1", 10, 80.0)], cash=5_000.0)
    orders = [
        {"ticker": "EQ1", "action": "BUY", "placed": True, "fill_shares": 10, "fill_price": 100.0, "cost": 1.0},
        {"ticker": "BD1", "action": "BUY", "placed": True, "fill_shares": 20, "fill_price": 70.0, "cost": 0.5},
        {"ticker": "EQ2", "action": "BUY", "placed": False, "fill_shares": 4, "fill_price": 250.0, "cost": 0.5},
    ]

    after = apply_fills(portfolio, orders)

    eq1 = after.get_holding("EQ1")
    assert eq1.shares == 20
    assert eq1.cost_basis_per_share == pytest.approx(90.0)
    assert after.get_holding("BD1").shares == 20
    assert after.get_holding("EQ2") is None
    assert after.cash == pytest.approx(5_000 - 1_000 - 1.0 - 1_400 - 0.5)


def test_selling_everything_removes_the_holding_and_overselling_is_refused():
    portfolio = Portfolio(holdings=[Holding("EQ1", 10, 80.0)], cash=0.0)
    sell_all = [{"ticker": "EQ1", "action": "SELL", "placed": True, "fill_shares": 10, "fill_price": 100.0, "cost": 0.0}]

    after = apply_fills(portfolio, sell_all)

    assert after.holdings == []
    assert after.cash == pytest.approx(1_000.0)
    with pytest.raises(ValueError, match="only 10 are held"):
        apply_fills(portfolio, [{**sell_all[0], "fill_shares": 11}])


def test_settings_validation_explains_what_is_wrong():
    assert validate_settings({})["allocation"] == DEFAULT_SETTINGS["allocation"]
    assert validate_settings({"allocation": {"Equity": 0.6, "Bond": 0.4}})["allocation"] == {
        "equity": 0.6,
        "bond": 0.4,
    }
    with pytest.raises(SettingsError, match="adds up to 90.0%"):
        validate_settings({"allocation": {"equity": 0.7, "bond": 0.2}})
    with pytest.raises(SettingsError, match="Cadence months"):
        validate_settings({"cadence_months": 0})
    with pytest.raises(SettingsError, match="Unknown strategy"):
        validate_settings({"optimizer": "magic"})


def test_non_finite_numbers_become_null():
    assert to_json_safe({"a": float("inf"), "b": [float("nan"), 1.5]}) == {"a": None, "b": [None, 1.5]}


@pytest.fixture
def client(tmp_path):
    portfolio_path = tmp_path / "portfolio.json"
    etfs_path = tmp_path / "etfs.json"
    portfolio_path.write_text(json.dumps({"holdings": [], "cash": 20_000.0}))
    etfs_path.write_text('["EQ1", "EQ2", "BD1"]')
    app = create_app(
        portfolio_path,
        etfs_path,
        tmp_path / "state.json",
        engine_factory=lambda settings: make_engine(run_backtest=False),
        universe_factory=lambda path: make_universe(),
    )
    return TestClient(app), portfolio_path


def _wait_for_analysis(client: TestClient) -> dict:
    for _ in range(200):
        state = client.get("/api/state").json()
        if state["job"]["status"] != "running":
            return state
        time.sleep(0.05)
    raise AssertionError("analysis did not finish")


def test_a_full_session_updates_holdings_and_history(client):
    client, portfolio_path = client

    state = client.get("/api/state").json()
    assert state["schedule"]["status"] == "never"
    assert state["session"] is None

    assert client.post("/api/analysis").status_code == 202
    state = _wait_for_analysis(client)
    session = state["session"]
    assert state["job"]["error"] is None
    assert session["verdict"] == "rebalance"
    assert len(session["orders"]) >= 3
    assert all(o["action"] == "BUY" and not o["placed"] for o in session["orders"])

    first, second = session["orders"][0], session["orders"][1]
    client.patch(f"/api/session/orders/{first['ticker']}", json={"placed": True})
    client.patch(
        f"/api/session/orders/{second['ticker']}",
        json={"placed": True, "fill_shares": 2, "fill_price": PRICES[second["ticker"]] + 1},
    )

    state = client.post("/api/session/record").json()

    assert state["session"] is None
    entry = state["history"][-1]
    assert [p["ticker"] for p in entry["placed"]] == [first["ticker"], second["ticker"]]
    assert len(entry["skipped"]) == len(session["orders"]) - 2
    assert state["schedule"]["status"] == "on_schedule"

    saved = json.loads(portfolio_path.read_text())
    held = {h["ticker"]: h for h in saved["holdings"]}
    assert held[first["ticker"]]["shares"] == first["shares"]
    assert held[second["ticker"]]["shares"] == 2
    assert held[second["ticker"]]["cost_basis_per_share"] == PRICES[second["ticker"]] + 1
    spent = first["shares"] * first["price"] + 2 * (PRICES[second["ticker"]] + 1)
    assert saved["cash"] == pytest.approx(20_000 - spent - first["cost"] - second["cost"], abs=0.01)


def test_settings_cash_and_discard(client):
    client, portfolio_path = client

    bad = client.put("/api/settings", json={"allocation": {"equity": 0.5}})
    assert bad.status_code == 422
    assert "100%" in bad.json()["detail"]

    good = client.put("/api/settings", json={"allocation": {"equity": 0.6, "bond": 0.4}, "cadence_months": 6})
    assert good.json()["settings"]["cadence_months"] == 6

    assert client.put("/api/portfolio/cash", json={"cash": 25_000}).json()["portfolio"]["cash"] == 25_000
    assert client.put("/api/portfolio/cash", json={"cash": -1}).status_code == 422

    client.post("/api/analysis")
    _wait_for_analysis(client)
    assert client.put("/api/portfolio/cash", json={"cash": 1}).status_code == 409
    assert client.delete("/api/session").json()["session"] is None
    assert json.loads(portfolio_path.read_text())["cash"] == 25_000


def test_etf_list_is_saved_one_ticker_per_entry(client):
    client, portfolio_path = client
    etfs_path = portfolio_path.parent / "etfs.json"

    saved = client.put("/api/settings", json={"etfs": [" vti ", "bnd", "", "VTI"], "required_tickers": ["bnd"]})

    assert saved.json()["etfs"] == ["VTI", "BND"]
    assert json.loads(etfs_path.read_text()) == ["VTI", "BND"]
    assert saved.json()["settings"]["required_tickers"] == ["BND"]

    empty = client.put("/api/settings", json={"etfs": []})
    assert empty.status_code == 422
    assert "at least one ETF" in empty.json()["detail"]
    not_listed = client.put("/api/settings", json={"etfs": ["VTI"], "required_tickers": ["GLD"]})
    assert "not in the ETF list" in not_listed.json()["detail"]
    assert "does not look like a ticker" in client.put("/api/settings", json={"etfs": ["V T I"]}).json()["detail"]
    assert json.loads(etfs_path.read_text()) == ["VTI", "BND"]


def test_every_optimization_setting_reaches_the_engine():
    settings = validate_settings(
        {
            "optimizer": "min_cvar",
            "return_estimator": "historical",
            "shrink_covariance": False,
            "prior_sharpe": 0.4,
            "max_correlation": 0.9,
            "commission_per_trade": 1.0,
            "cost_horizon_years": 2,
            "sell_outside_universe": True,
            "run_backtest": False,
            "backtest_rebalance_days": 21,
            "cvar_min_tail_obs": 30,
            "min_positions": 3,
            "max_positions": 6,
            "excluded_tickers": ["gld"],
        }
    )

    engine = build_engine(settings)
    constraints = build_constraints(settings)

    assert engine.estimator_params["return_estimator"] == "historical"
    assert engine.estimator_params["shrink_covariance"] is False
    assert engine.estimator_params["prior_sharpe"] == 0.4
    assert engine.max_correlation == 0.9
    assert engine.run_backtest is False
    assert engine.sell_outside_universe is True
    assert (constraints.min_positions, constraints.max_positions) == (3, 6)
    assert constraints.excluded_tickers == {"GLD"}
    assert optimizer_params(settings)["min_tail_observations"] == 30
    with pytest.raises(SettingsError, match="Most positions"):
        validate_settings({"min_positions": 5, "max_positions": 2})
    with pytest.raises(SettingsError, match="both Must hold and Never hold"):
        validate_settings({"required_tickers": ["VTI"], "excluded_tickers": ["vti"]})


def test_engine_failure_is_reported_not_raised(tmp_path):
    def broken(settings):
        raise RuntimeError("Yahoo Finance is unreachable")

    (tmp_path / "etfs.json").write_text('["VTI"]')
    client = TestClient(
        create_app(tmp_path / "p.json", tmp_path / "etfs.json", tmp_path / "s.json", engine_factory=broken)
    )

    client.post("/api/analysis")
    state = _wait_for_analysis(client)

    assert state["job"]["status"] == "failed"
    assert state["job"]["error"] == "Yahoo Finance is unreachable"
    assert state["session"] is None


def test_index_and_assets_are_served(client):
    client, _ = client

    assert client.get("/static/fonts/archivo-latin.woff2").status_code == 200


def test_page_and_assets_are_never_served_stale(tmp_path):
    from robo_advisor.web.app import create_app

    client = TestClient(create_app(tmp_path / "p.json", tmp_path / "e.json", tmp_path / "s.json"))
    page = client.get("/")
    assert page.headers["cache-control"] == "no-cache"
    assert "/static/app.js?v=" in page.text and "/static/app.css?v=" in page.text
    assert client.get("/static/app.js").headers["cache-control"] == "no-cache"

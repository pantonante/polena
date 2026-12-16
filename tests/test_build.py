"""Claude's setups against the owner's limits, its requests, and the tools' plumbing."""

import numpy as np
import pandas as pd
import pytest

from robo_advisor.web.build import (
    CHOICE_KEYS,
    LIMIT_KEYS,
    MemoFetcher,
    SetupError,
    apply_request,
    check_request,
    check_setup,
    limit_problems,
    limits_key,
    risk_shares,
)
from robo_advisor.web.store import DEFAULT_SETTINGS


def _plan(**parameters):
    return {
        "ideas": [
            {"id": "core", "title": "Global stocks", "kind": "core", "status": "selected", "min": 0.5, "max": 1.0, "feedback": ""},
            {"id": "gold", "title": "Gold", "kind": "tilt", "status": "selected", "min": 0.0, "max": 0.05, "feedback": ""},
            {"id": "old", "title": "Rejected", "kind": "tilt", "status": "rejected", "min": 0.0, "max": 0.05, "feedback": ""},
        ],
        "parameters": {**{k: v for k, v in DEFAULT_SETTINGS.items() if k != "sleeves"},
                       "allocation": {"equity": 0.95, "commodity": 0.05}, **parameters},
        "vetoed": {},
        "feedback": "",
    }


SETUP = {
    "etfs": [
        {"ticker": "vti", "idea": "core", "asset_class": "equity"},
        {"ticker": "VXUS", "idea": "core", "asset_class": "equity"},
        {"ticker": "GLDM", "idea": "gold", "asset_class": "commodity"},
    ],
    "objective": {"method": "mean_variance", "mvo_mode": "risk_aversion", "risk_aversion": 3},
    "estimates": {"lookback_years": 5},
}


def test_every_setting_is_either_the_owners_or_claudes():
    assert set(LIMIT_KEYS) | set(CHOICE_KEYS) == set(DEFAULT_SETTINGS) - {"sleeves"}
    assert not set(LIMIT_KEYS) & set(CHOICE_KEYS)


def test_a_setup_becomes_engine_settings_with_one_sleeve_per_idea():
    setup = check_setup(SETUP, _plan())
    assert setup.tickers == ["VTI", "VXUS", "GLDM"] and setup.classes["GLDM"] == "commodity"
    assert [(s["name"], s["tickers"], s["min"], s["max"]) for s in setup.sleeves] == [
        ("Global stocks", ["VTI", "VXUS"], 0.5, 1.0), ("Gold", ["GLDM"], 0.0, 0.05)]
    assert setup.settings["optimizer"] == "mean_variance" and setup.settings["risk_aversion"] == 3
    assert setup.settings["lookback_years"] == 5 and setup.settings["run_backtest"] is False
    assert setup.settings["allocation"] == {"equity": 0.95, "commodity": 0.05}  # the owner's, untouched
    assert setup.normalized["objective"]["method"] == "mean_variance" and setup.normalized["tighter"] == {}


def test_claude_decides_whether_holdings_in_no_idea_are_sold():
    owner_had_it_on = _plan(sell_outside_universe=True)
    assert check_setup(SETUP, owner_had_it_on).settings["sell_outside_universe"] is False
    sells = check_setup({**SETUP, "sell_outside_ideas": True}, _plan())
    assert sells.settings["sell_outside_universe"] is True and sells.normalized["sell_outside_ideas"] is True
    assert check_setup(SETUP, _plan(), backtest=True).settings["run_backtest"] is True
    assert check_setup(SETUP, _plan(run_backtest=False), backtest=True).settings["run_backtest"] is False


def test_limits_may_be_tightened_but_never_loosened():
    tight = check_setup({**SETUP, "tighter": {"max_position_weight": 0.2, "min_positions": 3,
                                              "ideas": {"gold": {"max": 0.03}}}}, _plan(max_position_weight=0.25))
    assert tight.settings["max_position_weight"] == 0.2 and tight.settings["min_positions"] == 3
    assert tight.sleeves[1]["max"] == 0.03 and tight.normalized["tighter"]["ideas"] == {"gold": {"min": 0.0, "max": 0.03}}

    for tighter, words in [
        ({"max_position_weight": 0.3}, "max_position_weight 0.3 loosens"),
        ({"min_positions": 0}, "min_positions 0 loosens"),
        ({"ideas": {"gold": {"max": 0.08}}}, "The maximum of Gold"),
        ({"ideas": {"core": {"min": 0.4}}}, "The minimum of Global stocks"),
        ({"ideas": {"gold": {"min": 0.04, "max": 0.03}}}, "tighter minimum is above"),
    ]:
        with pytest.raises(SetupError, match=words) as error:
            check_setup({**SETUP, "tighter": tighter}, _plan(max_position_weight=0.25))
        assert any("request_change" in p for p in error.value.problems) or "above" in words

    with pytest.raises(SetupError, match="max_positions 9 loosens"):
        check_setup({**SETUP, "tighter": {"max_positions": 9}}, _plan(max_positions=8))
    assert check_setup({**SETUP, "tighter": {"max_positions": 9}}, _plan()).settings["max_positions"] == 9


def test_setups_that_ignore_the_owner_are_refused_with_every_reason():
    plan = _plan(excluded_tickers=["VXUS"], required_tickers=["BND"])
    plan["vetoed"] = {"GLDM": "I hold gold elsewhere."}
    bad = {**SETUP, "etfs": SETUP["etfs"] + [
        {"ticker": "X", "idea": "old", "asset_class": "equity"},
        {"ticker": "Y", "idea": "core", "asset_class": "crypto"},
        {"ticker": "VTI", "idea": "gold", "asset_class": "commodity"},
        {"ticker": "not a ticker", "idea": "core", "asset_class": "equity"},
    ], "objective": {"method": "best"}}
    with pytest.raises(SetupError) as error:
        check_setup(bad, plan)
    text = " ".join(error.value.problems)
    for words in ("VXUS is on the owner's never-hold list", "vetoed GLDM (I hold gold elsewhere.)",
                  "'old' is not the id of a selected idea", "asset_class must be one of",
                  "VTI is given two asset classes", "does not look like a ticker",
                  "must hold BND", "objective.method must be one of"):
        assert words in text, words


def test_an_idea_with_a_floor_needs_an_etf():
    plan = _plan()
    plan["ideas"][1]["min"] = 0.02
    only_core = {**SETUP, "etfs": SETUP["etfs"][:2]}
    with pytest.raises(SetupError, match="Gold .id gold. needs at least 2.0% but has no ETF"):
        check_setup(only_core, plan)
    plan["ideas"][1]["min"] = 0.0
    assert check_setup(only_core, plan).notes == ["Gold has no ETF, so it gets nothing."]


def test_owner_limits_that_cannot_work_are_caught_before_claude_runs():
    plan = _plan(max_positions=3, max_position_weight=0.25)
    plan["ideas"][0]["max"] = 0.5
    checked = limit_problems(plan)
    assert checked["problems"] == ["At most 3 positions of at most 25% each hold 75%, less than the whole portfolio."]
    assert "maximums add up to 55%" in checked["warnings"][0]
    plan["ideas"][0]["status"] = plan["ideas"][1]["status"] = "rejected"
    assert limit_problems(plan)["problems"] == ["No idea is selected. Select at least one in the Ideas step."]


def test_the_build_is_out_of_date_when_a_limit_or_a_veto_changes():
    plan = _plan()
    key = limits_key(plan)
    plan["parameters"]["optimizer"] = "risk_parity"  # Claude's, not the owner's
    assert limits_key(plan) == key
    plan["ideas"][1]["max"] = 0.06
    assert limits_key(plan) != key
    key = limits_key(plan)
    plan["vetoed"]["VTI"] = ""
    assert limits_key(plan) != key


def test_requests_are_checked_and_applied_in_one_step():
    plan = _plan()
    bounds = check_request({"kind": "idea_bounds", "idea": "gold", "max": 0.1, "reason": "Binds.", "expected": "x"}, plan)
    assert bounds["change"] == {"idea": "gold", "title": "Gold", "min": 0.0, "max": 0.1, "was": [0.0, 0.05]}
    classes = check_request({"kind": "asset_classes", "allocation": {"equity": 0.8, "bond": 0.2}, "reason": "r"}, plan)
    positions = check_request({"kind": "limits", "limits": {"max_position_weight": 0.3, "cost_horizon_years": 2}, "reason": "r"}, plan)
    assert positions["kind"] == "limits" and positions["change"]["was"]["max_position_weight"] == plan["parameters"]["max_position_weight"]
    older = check_request({"kind": "positions", "min_positions": 4, "reason": "r"}, plan)
    assert older["kind"] == "limits" and older["change"]["min_positions"] == 4
    new = check_request({"kind": "new_idea", "title": "Short Treasuries", "max": 0.2, "reason": "r"}, plan)
    drop = check_request({"kind": "drop_idea", "idea": "gold", "reason": "r"}, plan)
    other = check_request({"kind": "other", "reason": "Consider a taxable account."}, plan)
    for request in (bounds, classes, positions, older, new, drop, other):
        apply_request(plan, request)
    gold = next(i for i in plan["ideas"] if i["id"] == "gold")
    assert gold["max"] == 0.1 and gold["status"] == "rejected"
    assert plan["parameters"]["allocation"] == {"equity": 0.8, "bond": 0.2}
    assert plan["parameters"]["max_position_weight"] == 0.3 and plan["parameters"]["cost_horizon_years"] == 2
    assert plan["parameters"]["min_positions"] == 4
    added = plan["ideas"][-1]
    assert (added["title"], added["status"], added["kind"], added["max"]) == ("Short Treasuries", "selected", "tilt", 0.2)

    for raw, words in [
        ({"kind": "idea_bounds", "idea": "nope", "reason": "r"}, "not the id of a selected idea"),
        ({"kind": "idea_bounds", "idea": "core", "min": 0.6, "max": 0.4, "reason": "r"}, "min not above max"),
        ({"kind": "asset_classes", "allocation": {"equity": 0.5}, "reason": "r"}, "100%"),
        ({"kind": "limits", "reason": "r"}, "Give limits"),
        ({"kind": "limits", "limits": {"sell_outside_universe": True}, "reason": "r"}, "cannot be requested"),
        ({"kind": "limits", "limits": {"tax_rate": 0.0}, "reason": "r"}, "already the owner's limits"),
        ({"kind": "new_idea", "title": "Global stocks", "reason": "r"}, "already an idea"),
        ({"kind": "idea_bounds", "idea": "core"}, "Give the reason"),
        ({"kind": "more", "reason": "r"}, "kind must be one of"),
    ]:
        with pytest.raises(SetupError, match=words):
            check_request(raw, _plan())


def test_risk_shares_add_up_and_follow_volatility():
    rng = np.random.default_rng(3)
    returns = pd.DataFrame({"CALM": rng.normal(0, 0.002, 500), "WILD": rng.normal(0, 0.02, 500)})
    shares = risk_shares(returns, {"CALM": 0.5, "WILD": 0.5, "GONE": 0.0})
    assert set(shares) == {"CALM", "WILD"} and abs(sum(shares.values()) - 1) < 1e-3 and shares["WILD"] > 0.9
    assert risk_shares(returns.head(5), {"CALM": 1.0}) == {}


def test_trials_fetch_each_ticker_once():
    class Counting:
        benchmark_ticker = "SPY"
        lookback_years = 3

        def __init__(self):
            self.calls = []

        def get_returns(self, tickers, include_benchmark=True):
            self.calls.append(list(tickers))
            index = pd.bdate_range("2024-01-01", periods=10)
            return pd.DataFrame({t: np.arange(10.0) for t in tickers}, index=index)

        def get_current_prices(self, tickers):
            self.calls.append(["prices", *tickers])
            return {t: 10.0 for t in tickers}

    inner, memo = Counting(), {}
    first = MemoFetcher(inner, memo).get_returns(["A", "B"])
    second = MemoFetcher(inner, memo).get_returns(["B", "C"], include_benchmark=False)
    assert list(first.columns) == ["A", "B", "SPY"] and list(second.columns) == ["B", "C"]
    assert inner.calls == [["A", "B", "SPY"], ["C"]]
    MemoFetcher(inner, memo).get_current_prices(["A"])
    MemoFetcher(inner, memo).get_current_prices(["A", "B"])
    assert inner.calls[2:] == [["prices", "A"], ["prices", "B"]]

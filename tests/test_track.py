"""What came of past plans."""

from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from robo_advisor.models.portfolio import Holding, Portfolio
from robo_advisor.web import track as records
from robo_advisor.web.app import known_class


def _plan(status="selected", **more):
    return {
        "id": "p1",
        "ideas": [
            {"id": "a", "title": "Stocks", "kind": "core", "status": status, "hints": ["EQ"], "invalidation": "Earnings fall."},
            {"id": "b", "title": "Gold", "kind": "tilt", "status": "rejected", "hints": ["GOLD"]},
        ],
        "parameters": {"allocation": {"equity": 0.5, "bond": 0.5}, "spread_bps": 0},
        "build": {"setup": {"x": 1}, "etfs": [{"ticker": "EQ", "asset_class": "equity"}, {"ticker": "BD", "asset_class": "bond"}],
                  "sleeves": [{"id": "a", "tickers": ["EQ"]}]},
        "allocation": {"result": {"optimization": {"success": True}, "weights": {"target": {"EQ": 0.8, "BD": 0.2, "_CASH": 0.0}}}},
        **more,
    }


def _opened(day="2026-01-05", **more):
    return records.open_plan(_plan(**more), day, lambda t: {"GOLD": "commodity"}.get(t))


def _prices(days=400, start="2026-01-01", **growth):
    index = pd.bdate_range(start, periods=days)
    names = {"EQ": 0.001, "BD": 0.0002, "GOLD": 0.0, "VT": 0.0005, "BND": 0.0002, "DBC": -0.001, **growth}
    return pd.DataFrame({t: 100 * (1 + g) ** np.arange(days) for t, g in names.items()}, index=index)


def test_a_plan_is_opened_with_its_ideas_and_alternatives():
    plan = _opened()
    stocks, gold = plan["ideas"]
    assert stocks["taken"] and stocks["weight"] == 0.8 and stocks["basket"] == {"EQ": 1.0} and stocks["yardstick"] == {"VT": 1.0}
    assert not gold["taken"] and gold["basket"] == {"GOLD": 1.0} and gold["yardstick"] == {"DBC": 1.0}
    assert plan["naive"] == {"EQ": 0.5, "BD": 0.5} and plan["target"] == {"EQ": 0.8, "BD": 0.2}
    unsolved = _plan(allocation={"result": {"optimization": {"success": False}}})
    assert records.open_plan(unsolved, "2026-01-05", lambda t: None) is None


def test_a_yardstick_is_found_once_the_class_is_known():
    plan = records.open_plan(_plan(), "2026-01-05", lambda t: None)
    track = {"plans": {"p1": plan}, "points": [], "result": None}
    assert records.without_yardstick(track) == ["GOLD"]
    records.fill_yardsticks(track, lambda t: "commodity")
    assert plan["ideas"][1]["yardstick"] == {"DBC": 1.0} and plan["ideas"][0]["yardstick"] == {"VT": 1.0}


def test_reviews_are_written_once_on_closes_up_to_their_date():
    track = {"plans": {"p1": _opened()}, "points": [], "result": None}
    prices = _prices()
    idea = track["plans"]["p1"]["ideas"][0]
    records.compute(track, prices.loc[:"2026-04-05"], 0.0, datetime(2026, 4, 5))
    assert idea["reviews"] == {} and idea["to_date"]["excess"] > 0  # due today: tomorrow, on a final close
    records.compute(track, prices.loc[:"2026-04-06"], 0.0, datetime(2026, 4, 6))
    review = dict(idea["reviews"]["3"])
    assert review["as_of"] == "2026-04-03"  # the 5th is a Sunday
    held = len(pd.bdate_range("2026-01-05", "2026-04-03")) - 1
    assert review["return"] == pytest.approx(1.001**held - 1, abs=1e-4)
    records.compute(track, _prices(EQ=0.01), 0.0, datetime(2026, 7, 20))
    assert idea["reviews"]["3"] == review and set(idea["reviews"]) == {"3", "6"}


def test_a_review_waits_for_prices_that_reach_it():
    track = {"plans": {"p1": _opened()}, "points": [], "result": None}
    records.compute(track, _prices().loc[:"2026-02-10"], 0.0, datetime(2026, 5, 1))
    assert track["plans"]["p1"]["ideas"][0]["reviews"] == {}


def test_following_a_portfolio_drifts_trades_and_pays():
    index = pd.bdate_range("2026-01-05", periods=3)
    prices = pd.DataFrame({"A": [10.0, 20.0, 20.0], "B": [10.0, 10.0, 20.0]}, index=index)
    assert list(records.follow(prices, "2026-01-05", {"A": 0.5}, [])) == [1.0, 1.5, 1.5]
    # Sells A for B at the second close: 1.0 in A and 0.5 in cash become 1.5 in B, 2.5 traded.
    path = records.follow(prices, "2026-01-05", {"A": 0.5}, [("2026-01-06", {"B": 1.0}, 0.01)])
    assert path.iloc[1] == pytest.approx(1.5 - 0.025) and path.iloc[2] == pytest.approx(2 * 1.475)


def test_the_portfolios_differ_by_the_decisions():
    track = {"plans": {"p1": _opened()}, "points": [], "result": None}
    before = Portfolio(holdings=[Holding("BD", 10, 100)], cash=0)
    after = Portfolio(holdings=[Holding("EQ", 5, 100), Holding("BD", 5, 100)], cash=0)
    records.add_point(track, "2026-01-05", "p1", before, after)
    records.compute(track, _prices(days=200), 0.0, datetime(2026, 10, 7))
    paths = {r["key"]: r["return"] for r in track["result"]["paths"]}
    assert set(paths) == {"actual", "target", "naive", "nothing"}  # no first build that differs
    assert paths["target"] > paths["actual"] > paths["nothing"] > 0
    assert paths["naive"] == pytest.approx(paths["actual"], abs=2e-3)
    track["plans"]["p1"]["first"] = {"EQ": 1.0}
    records.compute(track, _prices(days=200), 0.0, datetime(2026, 10, 7))
    assert {r["key"]: r["return"] for r in track["result"]["paths"]}["first"] > paths["target"]


def test_a_portfolio_without_prices_is_left_out_not_counted_as_worthless():
    track = {"plans": {"p1": _opened()}, "points": [], "result": None}
    holdings = Portfolio(holdings=[Holding("EQ", 5, 100)], cash=0)
    records.add_point(track, "2026-01-05", "p1", holdings, holdings)
    records.compute(track, _prices(days=60).drop(columns="BD"), 0.0, datetime(2026, 3, 25))
    assert [r["key"] for r in track["result"]["paths"]] == ["actual", "nothing"] and track["result"]["missing"] == ["BD"]


def test_earlier_sessions_are_rebuilt_from_the_orders():
    history = [
        {"date": "2026-01-05", "plan": "p1", "cash_after": 100.0, "placed": [{"ticker": "EQ", "action": "BUY", "shares": 4, "price": 100.0}]},
        {"date": "2026-02-05", "plan": "p2", "cash_after": 300.0, "placed": [{"ticker": "BD", "action": "SELL", "shares": 2, "price": 100.0}]},
    ]
    now = Portfolio(holdings=[Holding("EQ", 4, 100), Holding("BD", 1, 100)], cash=300)
    points = records.rebuild_points(history, now)
    assert points[0]["before"] == {"shares": {"BD": 3}, "cash": 500.0}
    assert points[0]["after"] == {"shares": {"EQ": 4, "BD": 3}, "cash": 100.0}
    assert points[1]["after"] == {"shares": {"EQ": 4, "BD": 1}, "cash": 300.0}
    assert records.rebuild_points(history, Portfolio(holdings=[Holding("EQ", 1, 100)], cash=300)) == []


def test_claude_sees_returns_not_amounts_and_its_checks_are_kept():
    track = {"plans": {"p1": _opened()}, "points": [], "result": None}
    after = Portfolio(holdings=[Holding("EQ", 12345, 100)], cash=67890)
    records.add_point(track, "2026-01-05", "p1", after, after)
    records.compute(track, _prices(days=60), 0.0, datetime(2026, 3, 25))
    told = records.for_claude(track)
    assert "12345" not in str(told) and "67890" not in str(told)
    assert [(i["title"], i["held"]) for i in told["ideas"]] == [("Stocks", True), ("Gold", False)]
    raw = [{"id": "p1/a", "state": "broken", "evidence": "Fell.", "url": "javascript:x"}, {"id": "p1/a", "state": "sell"}, {"id": "?"}, 3]
    assert records.apply_checks(track, raw, "2026-03-25") == 1
    assert track["plans"]["p1"]["ideas"][0]["checks"] == [{"at": "2026-03-25", "state": "broken", "evidence": "Fell.", "url": ""}]


def test_months_are_calendar_months():
    assert records.add_months(date(2026, 11, 30), 3) == date(2027, 2, 28)


def test_an_unknown_category_is_not_taken_for_stocks():
    assert [known_class(c) for c in ("Short Government", "Ultrashort Bond", "India Equity", "Something New", None)] == [
        "bond", "bond", "equity", None, None]

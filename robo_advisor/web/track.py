"""What came of past plans: how each idea did, and what the decisions were worth.

When a plan is first recorded it is opened here, once: its ideas with the
ETFs behind them, the optimizer's weights and the naive mix of the same
ETFs. Every recording also leaves a point: the holdings before and after.

From those and daily prices follow:

- Ideas. The return of each idea's ETFs since the plan was recorded, against
  a broad fund of the same asset class, now and once at 3, 6 and 12 months.
  A review is written once and never changed. Ideas the owner turned down are
  followed too.
- Portfolios. The owner's own, beside what it would have been with every
  order of the build placed, with Claude's first build before the owner's
  changes, with the naive mix, and with no trade at all. All start from the
  same holdings on the same day and trade at the closing price for the same
  spread. Taxes, and money added or withdrawn, are left out.

Only dates and weights are kept, never entry prices: adjusted prices change
with every dividend, so a return is always taken from one price series.

None of this reaches the optimizer: a few months of returns are mostly noise
and must not steer the weights. The next research reads it as evidence. The
fixed review dates and the falsifiable thesis follow HKUDS/Vibe-Trading (MIT).
"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

from robo_advisor.backtest import naive_weights
from robo_advisor.models.constraints import AllocationConstraints
from robo_advisor.web.store import add_months, write_atomic

HORIZONS = (3, 6, 12)  # months; ideas are made for the next twelve
# What an idea is measured against: the plain way to own its asset class.
YARDSTICKS = {"equity": "VT", "bond": "BND", "real_estate": "VNQ", "commodity": "DBC", "cash": "BIL"}
STATES = ("holding", "weakening", "broken", "unknown")
MIN_VOLATILITY_DAYS = 60
HELD = 5e-4
PATHS = {
    "actual": "Your portfolio",
    "target": "The build, every order placed",
    "first": "Claude's first build, before your changes",
    "naive": "Naive mix of the same ETFs",
    "nothing": "No trades since the start",
}


def load(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text()) if path.exists() else {}
    return {"plans": {}, "points": [], "result": None, **data}


def save(path: Path, track: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, json.dumps(track, indent=2))


# ---------- Opening plans and leaving points ----------


def holdings_of(portfolio: Any) -> dict[str, Any]:
    return {"shares": {h.ticker: h.shares for h in portfolio.holdings}, "cash": portfolio.cash}


def add_point(track: dict[str, Any], day: str, plan_id: str | None, before: Any, after: Any) -> None:
    """Note the holdings around one recording."""
    track["points"].append({"date": day, "plan": plan_id, "before": holdings_of(before), "after": holdings_of(after)})


def rebuild_points(history: list[dict[str, Any]], portfolio: Any) -> list[dict[str, Any]]:
    """Points for sessions recorded before Polena kept them, by undoing the orders from today's holdings.

    Empty when the holdings do not add up, as after a change made by hand.
    """
    state = holdings_of(portfolio)
    points = []
    for entry in reversed(history):
        after = {"shares": dict(state["shares"]), "cash": entry["cash_after"]}
        shares, cash = dict(state["shares"]), entry["cash_after"]
        for order in entry["placed"]:
            sign = 1 if order["action"] == "BUY" else -1
            shares[order["ticker"]] = shares.get(order["ticker"], 0.0) - sign * order["shares"]
            cash += sign * order["shares"] * order["price"]
        if cash < -1 or any(n < -1e-6 for n in shares.values()):
            return []
        state = {"shares": {t: n for t, n in shares.items() if n > 1e-6}, "cash": max(cash, 0.0)}
        points.append({"date": entry["date"], "plan": entry.get("plan"), "before": state, "after": after})
    return points[::-1]


def _held(weights: dict[str, float]) -> dict[str, float]:
    return {t: round(w, 6) for t, w in weights.items() if t != "_CASH" and w > HELD}


def yardstick_for(basket: dict[str, float], class_of: Callable[[str], str | None]) -> dict[str, float]:
    """The broad funds a basket is measured against; empty unless every ETF has one."""
    yardstick: dict[str, float] = {}
    for ticker, share in basket.items():
        fund = YARDSTICKS.get(class_of(ticker) or "")
        if not fund:
            return {}
        yardstick[fund] = yardstick.get(fund, 0.0) + share
    return yardstick


def without_yardstick(track: dict[str, Any]) -> list[str]:
    """ETFs of ideas that have nothing to be measured against yet."""
    return list(dict.fromkeys(
        t for p in track["plans"].values() for i in p["ideas"] if not i["yardstick"] for t in i["basket"]
    ))


def fill_yardsticks(track: dict[str, Any], class_of: Callable[[str], str | None]) -> None:
    """Find the missing yardsticks, once the ETFs' classes are known."""
    for plan in track["plans"].values():
        for idea in plan["ideas"]:
            idea["yardstick"] = idea["yardstick"] or yardstick_for(idea["basket"], class_of)


def open_plan(plan: dict[str, Any], day: str, class_of: Callable[[str], str | None]) -> dict[str, Any] | None:
    """What is kept of a plan when it is first recorded; None without a solved allocation."""
    result = (plan.get("allocation") or {}).get("result") or {}
    if not (result.get("optimization") or {}).get("success"):
        return None
    target = _held(result["weights"]["target"])
    build = next((b for b in (plan.get("build"), plan.get("build_previous")) if b and b.get("setup")), None) or {}
    classes = {e["ticker"]: e["asset_class"] for e in build.get("etfs", [])}
    sleeves = {s["id"]: s["tickers"] for s in build.get("sleeves", [])}
    ideas = []
    for idea in plan["ideas"]:
        chosen = {t: target[t] for t in sleeves.get(idea["id"], []) if t in target} if idea["status"] == "selected" else {}
        weight = sum(chosen.values())
        basket = {t: w / weight for t, w in chosen.items()} if chosen else {t: 1 / len(idea["hints"]) for t in idea["hints"]}
        if not basket:
            continue
        ideas.append({
            "id": f"{plan['id']}/{idea['id']}",
            "title": idea["title"], "kind": idea["kind"], "thesis": idea.get("thesis", ""),
            "invalidation": idea.get("invalidation", ""), "confidence": idea.get("confidence"),
            "taken": bool(chosen), "weight": round(weight, 4), "basket": basket,
            "yardstick": yardstick_for(basket, lambda t: classes.get(t) or class_of(t)),
            "reviews": {}, "checks": [],
        })
    tickers = list(classes) or list(target)
    constraints = AllocationConstraints(asset_class_targets=dict(plan["parameters"]["allocation"]))
    naive = naive_weights(tickers, constraints, classes)
    return {
        "opened": day,
        "ideas": ideas,
        "target": target,
        "first": _held(plan.get("first_target") or {}) or None,
        "naive": _held(dict(zip(tickers, (float(w) for w in naive)))),
        "cost_rate": plan["parameters"]["spread_bps"] / 10_000,
    }


def sync(
    track: dict[str, Any], history: list[dict[str, Any]], portfolio: Any,
    load_plan: Callable[[str], dict[str, Any] | None], class_of: Callable[[str], str | None],
) -> bool:
    """Bring in whatever was recorded and is not here yet; what is here is never changed."""
    changed = False
    if history and not track["points"]:
        track["points"] = rebuild_points(history, portfolio)
        changed = bool(track["points"])
    for entry in history:
        plan_id = entry.get("plan")
        if not plan_id or plan_id in track["plans"]:
            continue
        plan = load_plan(plan_id)
        opened = open_plan(plan, entry["date"], class_of) if plan else None
        if opened:
            track["plans"][plan_id] = opened
            changed = True
    return changed


# ---------- Returns ----------


def _row(prices: pd.DataFrame, day: str) -> int:
    """The last trading day up to ``day``; -1 when prices start later."""
    return int(prices.index.searchsorted(pd.Timestamp(day), side="right")) - 1


def basket_return(prices: pd.DataFrame, basket: dict[str, float], start: str, end: str) -> float | None:
    """Return of a basket bought at the close of ``start`` and left alone until ``end``."""
    first, last = _row(prices, start), _row(prices, end)
    if not basket or first < 0 or last <= first or any(t not in prices.columns for t in basket):
        return None
    growth = prices.iloc[last][list(basket)] / prices.iloc[first][list(basket)]
    total = float(sum(w * growth[t] for t, w in basket.items()))
    return total - 1 if np.isfinite(total) else None


def measure(prices: pd.DataFrame, idea: dict[str, Any], opened: str, end: str) -> dict[str, Any] | None:
    mine = basket_return(prices, idea["basket"], opened, end)
    if mine is None:
        return None
    plain = basket_return(prices, idea["yardstick"], opened, end)
    return {
        "as_of": f"{prices.index[_row(prices, end)]:%Y-%m-%d}",
        "return": round(mine, 4),
        "yardstick": None if plain is None else round(plain, 4),
        "excess": None if plain is None else round(mine - plain, 4),
    }


def weights_at(prices: pd.DataFrame, holdings: dict[str, Any], day: str) -> dict[str, float] | None:
    """Holdings as weights at the close of a day; None when a price is missing."""
    row = _row(prices, day)
    if row < 0 or any(t not in prices.columns for t in holdings["shares"]):
        return None
    values = {t: n * float(prices.iloc[row][t]) for t, n in holdings["shares"].items()}
    total = sum(values.values()) + holdings["cash"]
    if not np.isfinite(total) or total <= 0:
        return None
    return {t: v / total for t, v in values.items()}


def follow(
    prices: pd.DataFrame, start: str, before: dict[str, float], trades: list[tuple[str, dict[str, float], float]],
    daily_cash: float = 0.0,
) -> pd.Series:
    """The value of a portfolio from ``start``, beginning at 1.

    Args:
        prices: Daily closes without gaps.
        start: Its first day.
        before: Weights held at that day's close; the rest is cash.
        trades: (day, new weights, cost per unit traded), in order. Each is
            made at the day's close.
        daily_cash: Daily return on cash.
    """
    first = _row(prices, start)
    values = pd.Series(before, dtype=float).reindex(prices.columns).fillna(0.0)
    cash = 1.0 - float(values.sum())
    pending = [(max(_row(prices, day), first), weights, cost) for day, weights, cost in trades]
    path = []
    for row in range(first, len(prices)):
        if row > first:
            values = values * (prices.iloc[row] / prices.iloc[row - 1])
            cash *= 1 + daily_cash
        while pending and pending[0][0] == row:
            _, weights, cost = pending.pop(0)
            total = float(values.sum()) + cash
            wanted = pd.Series(weights, dtype=float).reindex(prices.columns).fillna(0.0) * total
            fee = float((wanted - values).abs().sum()) * cost
            values = wanted * (1 - fee / total)
            cash = total - fee - float(values.sum())
        path.append(float(values.sum()) + cash)
    return pd.Series(path, index=prices.index[first:])


def tickers_needed(track: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for plan in track["plans"].values():
        names += [*plan["target"], *(plan["first"] or {}), *plan["naive"]]
        for idea in plan["ideas"]:
            names += [*idea["basket"], *idea["yardstick"]]
    for point in track["points"]:
        names += [*point["before"]["shares"], *point["after"]["shares"]]
    return list(dict.fromkeys(names))


def first_day(track: dict[str, Any]) -> str | None:
    days = [p["date"] for p in track["points"]] + [p["opened"] for p in track["plans"].values()]
    return min(days) if days else None


def compute(track: dict[str, Any], prices: pd.DataFrame, risk_free_rate: float, now: datetime) -> None:
    """Bring the returns up to date and write the reviews that are due; changes ``track``."""
    prices = prices.sort_index()
    if prices.index.tz is not None:
        prices.index = prices.index.tz_localize(None)
    prices = prices.ffill()
    today = now.date()
    end = today.isoformat()
    missing = [t for t in tickers_needed(track) if t not in prices.columns or prices[t].isna().all()]

    for plan in track["plans"].values():
        opened = date.fromisoformat(plan["opened"])
        for idea in plan["ideas"]:
            idea["to_date"] = measure(prices, idea, plan["opened"], end)
            for months in HORIZONS:
                due = add_months(opened, months)
                # Only past days, whose closes are final; and never on prices that stop short.
                if str(months) in idea["reviews"] or due >= today or prices.index[-1].date() < due - timedelta(days=7):
                    continue
                found = measure(prices, idea, plan["opened"], due.isoformat())
                if found:
                    idea["reviews"][str(months)] = found

    # Shares become weights once, while splits cannot have changed their meaning yet.
    for point in track["points"]:
        for side in ("before", "after"):
            if not point[side].get("weights"):
                point[side]["weights"] = weights_at(prices, point[side], point["date"])

    rows = []
    points = track["points"]
    usable = prices.drop(columns=[t for t in missing if t in prices.columns])
    ready = points and all(p[side]["weights"] is not None for p in points for side in ("before", "after"))
    if ready:
        start = points[0]["date"]
        row = _row(usable, start)
        usable = usable.dropna(axis=1, how="any") if row < 0 else usable.loc[:, usable.iloc[row:].notna().all()]
        plans = sorted(track["plans"].values(), key=lambda p: p["opened"])
        rate = plans[-1]["cost_rate"] if plans else 0.0005
        costs = {plan_id: p["cost_rate"] for plan_id, p in track["plans"].items()}
        trades = {
            "actual": [(p["date"], p["after"]["weights"], costs.get(p["plan"], rate)) for p in points],
            "target": [(p["opened"], p["target"], p["cost_rate"]) for p in plans],
            "first": [(p["opened"], p["first"] or p["target"], p["cost_rate"]) for p in plans],
            "naive": [(p["opened"], p["naive"], p["cost_rate"]) for p in plans],
            "nothing": [],
        }
        if not any(p["first"] and p["first"] != p["target"] for p in plans):
            del trades["first"]
        if not plans:
            del trades["target"], trades["naive"]
        daily_cash = (1 + risk_free_rate) ** (1 / 252) - 1
        for key, steps in trades.items():
            used = {t for _, weights, _ in steps for t in weights} | set(points[0]["before"]["weights"])
            if row < 0 or not used <= set(usable.columns):
                continue  # a fund without prices would be counted as worthless
            path = follow(usable, start, points[0]["before"]["weights"], steps, daily_cash)
            daily = path.pct_change().dropna()
            rows.append({
                "key": key,
                "label": PATHS[key],
                "return": round(float(path.iloc[-1]) - 1, 4),
                "drawdown": round(float((path / path.cummax() - 1).min()), 4),
                "volatility": round(float(daily.std() * np.sqrt(252)), 4) if len(daily) >= MIN_VOLATILITY_DAYS else None,
            })
    track["result"] = {
        "computed_at": now.isoformat(timespec="seconds"),
        "as_of": f"{prices.index[-1]:%Y-%m-%d}",
        "since": points[0]["date"] if points else None,
        "paths": rows,
        "missing": missing,
    }


# ---------- What Claude and the page are told ----------


def is_stale(track: dict[str, Any], now: datetime) -> bool:
    """Whether there is something to measure that was not measured today."""
    if first_day(track) is None:
        return False
    result = track["result"]
    # An idea is missing its return when its plan was recorded after the last update.
    unmeasured = any("to_date" not in i for p in track["plans"].values() for i in p["ideas"]) or any(
        "weights" not in p["after"] for p in track["points"]
    )
    return result is None or result["computed_at"][:10] != now.date().isoformat() or unmeasured


def latest_plan(track: dict[str, Any]) -> str | None:
    return max(track["plans"], key=lambda k: (track["plans"][k]["opened"], k), default=None)


def for_page(track: dict[str, Any], now: datetime, history: list[dict[str, Any]]) -> dict[str, Any]:
    """The track record without holdings, newest plan first."""
    new = any(e.get("plan") and e["plan"] not in track["plans"] for e in history) or bool(history and not track["points"])
    return {
        "stale": new or is_stale(track, now),
        "result": track["result"],
        "latest": latest_plan(track),
        "horizons": list(HORIZONS),
        "plans": [
            {"id": k, "opened": p["opened"], "ideas": p["ideas"]}
            for k, p in sorted(track["plans"].items(), key=lambda item: (item[1]["opened"], item[0]), reverse=True)
        ],
    }


def for_claude(track: dict[str, Any]) -> dict[str, Any] | None:
    """Past ideas and portfolios for the next research: shares and returns, never amounts."""
    if not track["plans"]:
        return None
    latest = latest_plan(track)
    ideas = []
    for plan_id, plan in sorted(track["plans"].items(), key=lambda item: item[1]["opened"], reverse=True):
        for idea in plan["ideas"]:
            ideas.append({
                "id": idea["id"], "opened": plan["opened"],
                "held": plan_id == latest and idea["taken"],
                **{k: idea[k] for k in ("title", "kind", "taken", "weight", "confidence", "thesis", "invalidation", "reviews")},
                "etfs": list(idea["basket"]), "to_date": idea.get("to_date"), "last_check": (idea["checks"] or [None])[-1],
            })
    result = track["result"] or {}
    return {
        "as_of": result.get("as_of"),
        "ideas": ideas[:40],
        "portfolios": {
            "since": result.get("since"),
            "returns": [{k: r[k] for k in ("label", "return", "drawdown")} for r in result.get("paths", [])],
        },
    }


def apply_checks(track: dict[str, Any], raw: Any, day: str) -> int:
    """Keep Claude's findings on whether past ideas still hold; returns how many matched an idea."""
    ideas = {i["id"]: i for p in track["plans"].values() for i in p["ideas"]}
    kept = 0
    for item in raw if isinstance(raw, list) else []:
        idea = ideas.get(str(item.get("id"))) if isinstance(item, dict) else None
        if idea is None or item.get("state") not in STATES:
            continue
        url = str(item.get("url") or "").strip()
        idea["checks"].append({
            "at": day, "state": item["state"], "evidence": str(item.get("evidence") or "").strip()[:600],
            "url": url if url.startswith(("https://", "http://")) and len(url) <= 500 else "",
        })
        kept += 1
    return kept

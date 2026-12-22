"""Claude builds the allocation inside the owner's limits.

The owner decides the ideas and the limits: the target allocation and its
tolerance, the lowest and highest weight of each idea, the largest position
and the number of positions, costs, tax and the rebalancing triggers
(``LIMIT_KEYS``). Claude decides the rest (``CHOICE_KEYS``): which ETFs
express each idea, the objective and its settings, and the estimates. It may
tighten a limit for a trial, never loosen one; to loosen one it asks the
owner.

While a build runs, Polena serves Claude four tools over MCP (streamable
HTTP, plain JSON responses) at ``/mcp/<token>``:

- ``fund_facts``: fees, size, trading, history and how alike candidate ETFs
  move, before trying them.
- ``optimize``: one trial of a setup on Polena's engine, summarized for
  Claude: weights, ideas, asset classes, concentration and risk shares, the
  limits that bind, costs, and the backtest when asked for.
- ``raise_concern``: a concern the owner sees on the page at once, while
  Claude keeps working.
- ``request_change``: a change to the owner's limits Claude cannot make
  itself, with its reason. The owner accepts or rejects it after the run.

Claude answers with the setup it settles on. Polena checks it against the
limits again and runs it once more, with the backtest, as the plan's
allocation.
"""

import json
import math
import secrets
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

from robo_advisor.analytics.luck import luck
from robo_advisor.research import MarketData, score_candidates
from robo_advisor.research.agent import ASSET_CLASSES, KINDS, METHODS, SETUP_SCHEMA, SEVERITIES
from robo_advisor.research.lookthrough import largest_companies, shared
from robo_advisor.web.store import DEFAULT_SETTINGS, SettingsError, clean_tickers, validate_settings

# The owner's: Claude may tighten some of these for a trial, never loosen them.
LIMIT_KEYS = (
    "allocation",
    "allocation_tolerance",
    "max_position_weight",
    "min_positions",
    "max_positions",
    "excluded_tickers",
    "required_tickers",
    "spread_bps",
    "commission_per_trade",
    "min_trade_value",
    "tax_rate",
    "cost_horizon_years",
    "rebalance_threshold",
    "cash_threshold",
    "cadence_months",
    "risk_free_rate",
    "min_history_days",
    "run_backtest",
    "backtest_train_days",
    "backtest_rebalance_days",
)
# Claude's: the objective, its settings and the estimates.
CHOICE_KEYS = (
    "optimizer",
    "mvo_mode",
    "risk_aversion",
    "target_volatility",
    "cvar_confidence",
    "min_expected_return",
    "cvar_min_tail_obs",
    "return_estimator",
    "shrink_covariance",
    "prior_sharpe",
    "prior_years",
    "lookback_years",
    "max_correlation",
    "min_position_weight",
    "sell_outside_universe",
)
OBJECTIVE_KEYS = ("mvo_mode", "risk_aversion", "target_volatility", "cvar_confidence", "min_expected_return", "cvar_min_tail_obs")
ESTIMATE_KEYS = ("lookback_years", "return_estimator", "shrink_covariance", "prior_sharpe", "prior_years", "max_correlation")

MAX_TRIALS = 40
MAX_BACKTESTS = 8
REQUEST_KINDS = ("idea_bounds", "asset_classes", "limits", "new_idea", "drop_idea", "other")
# Owner limits a "limits" request may change; the target mix goes through "asset_classes".
REQUESTABLE = tuple(k for k in LIMIT_KEYS if k not in ("allocation", "allocation_tolerance"))
DECISIONS = ("open", "accepted", "rejected")
EPS = 1e-9


class SetupError(ValueError):
    """A setup Polena will not run, with every reason."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__(" ".join(problems))
        self.problems = problems


def selected(plan: dict[str, Any]) -> list[dict[str, Any]]:
    return [i for i in plan["ideas"] if i["status"] == "selected"]


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _unique(name: str, taken: set[str]) -> str:
    candidate, n = name, 2
    while candidate in taken:
        candidate = f"{name} ({n})"
        n += 1
    taken.add(candidate)
    return candidate


# ---------- The owner's limits ----------


def limits_key(plan: dict[str, Any]) -> str:
    """What a build depends on from the owner; a build made under another key is out of date."""
    return json.dumps(
        {
            "limits": {k: plan["parameters"][k] for k in LIMIT_KEYS},
            "ideas": [[i["id"], i["min"], i["max"], i.get("feedback", "")] for i in selected(plan)],
            "vetoed": sorted(plan.get("vetoed", {})),
            "feedback": plan.get("feedback", ""),
        },
        sort_keys=True,
    )


def limit_problems(plan: dict[str, Any]) -> dict[str, list[str]]:
    """What is wrong with the owner's limits before Claude spends anything on them.

    Returns:
        ``problems`` that block a build and ``warnings`` that do not.
    """
    problems, warnings = [], []
    ideas = selected(plan)
    if not ideas:
        problems.append("No idea is selected. Select at least one in the Ideas step.")
        return {"problems": problems, "warnings": warnings}
    floors = sum(i["min"] for i in ideas)
    if floors > 1 + EPS:
        problems.append(f"The ideas' minimums add up to {floors:.0%}, more than the whole portfolio.")
    ceilings = sum(i["max"] for i in ideas)
    if ceilings < 1 - EPS:
        warnings.append(
            f"The ideas' maximums add up to {ceilings:.0%}. The other {1 - ceilings:.0%} can only stay in holdings "
            "outside the ideas; if there is not that much of them, no allocation fits. Raise a maximum."
        )
    p = plan["parameters"]
    cap = p["max_position_weight"]
    if p["max_positions"] is not None and p["max_positions"] * cap < 1 - EPS:
        problems.append(
            f"At most {p['max_positions']} positions of at most {cap:.0%} each hold {p['max_positions'] * cap:.0%}, "
            "less than the whole portfolio."
        )
    if p["max_positions"] is not None and p["max_positions"] < p["min_positions"]:
        problems.append("The most positions is below the fewest positions.")
    for idea in ideas:
        if idea["min"] > idea["max"] + EPS:
            problems.append(f"{idea['title']}: the minimum is above the maximum.")
    vetoed = plan.get("vetoed", {})
    clash = [t for t in p["required_tickers"] if t in vetoed]
    if clash:
        problems.append(f"You vetoed {', '.join(clash)}, which Must hold lists.")
    return {"problems": problems, "warnings": warnings}


# ---------- A setup ----------


@dataclass
class Setup:
    """A checked setup, ready for the engine."""

    settings: dict[str, Any]
    classes: dict[str, str]
    tickers: list[str]
    sleeves: list[dict[str, Any]]
    etfs: list[dict[str, str]]
    normalized: dict[str, Any]
    notes: list[str] = field(default_factory=list)


def check_setup(raw: Any, plan: dict[str, Any], backtest: bool = False) -> Setup:
    """Check a setup from Claude against the owner's limits.

    Args:
        raw: The setup as Claude sent it (``SETUP_SCHEMA``).
        plan: The plan; its selected ideas and parameters are the limits.
        backtest: Run the walk-forward backtest (if the owner has it on).

    Raises:
        SetupError: With every problem, each saying what to do instead.
    """
    if not isinstance(raw, dict):
        raise SetupError(["The setup must be an object with etfs and objective."])
    problems: list[str] = []
    notes: list[str] = []
    ideas = {i["id"]: i for i in selected(plan)}
    p = plan["parameters"]
    vetoed = plan.get("vetoed", {})
    never = set(p["excluded_tickers"])

    classes: dict[str, str] = {}
    by_idea: dict[str, list[str]] = {}
    etfs: list[dict[str, str]] = []
    for item in raw.get("etfs") or []:
        if not isinstance(item, dict):
            problems.append("Each ETF must be an object with ticker, idea and asset_class.")
            continue
        try:
            found = clean_tickers([item.get("ticker")], "Ticker")
        except SettingsError as error:
            problems.append(str(error))
            continue
        if not found:
            problems.append("An ETF has no ticker.")
            continue
        ticker = found[0]
        idea_id = str(item.get("idea", ""))
        asset_class = item.get("asset_class")
        if idea_id not in ideas:
            problems.append(f"{ticker}: '{idea_id}' is not the id of a selected idea.")
            continue
        if asset_class not in ASSET_CLASSES:
            problems.append(f"{ticker}: asset_class must be one of {', '.join(ASSET_CLASSES)}.")
            continue
        if ticker in never:
            problems.append(f"{ticker} is on the owner's never-hold list.")
            continue
        if ticker in vetoed:
            why = f" ({vetoed[ticker]})" if vetoed[ticker] else ""
            problems.append(f"The owner vetoed {ticker}{why}. Leave it out.")
            continue
        if classes.get(ticker, asset_class) != asset_class:
            problems.append(f"{ticker} is given two asset classes; give it one.")
            continue
        classes[ticker] = asset_class
        if ticker not in by_idea.setdefault(idea_id, []):
            by_idea[idea_id].append(ticker)
            etfs.append({"ticker": ticker, "idea": idea_id, "asset_class": asset_class})
    if not etfs and not problems:
        problems.append("Give at least one ETF.")
    if len(classes) > 40:
        problems.append(f"{len(classes)} ETFs is too many; use at most 40.")
    missing = [t for t in p["required_tickers"] if t not in classes]
    if missing:
        problems.append(f"The owner must hold {', '.join(missing)}; put it under an idea.")

    objective = raw.get("objective") if isinstance(raw.get("objective"), dict) else {}
    estimates = raw.get("estimates") if isinstance(raw.get("estimates"), dict) else {}
    tighter = raw.get("tighter") if isinstance(raw.get("tighter"), dict) else {}
    choices: dict[str, Any] = {}
    if objective.get("method") not in METHODS:
        problems.append(f"objective.method must be one of {', '.join(METHODS)}.")
    else:
        choices["optimizer"] = objective["method"]
    choices.update({k: objective[k] for k in OBJECTIVE_KEYS if k in objective})
    choices.update({k: estimates[k] for k in ESTIMATE_KEYS if k in estimates})
    choices["sell_outside_universe"] = raw.get("sell_outside_ideas") is True

    def loosens(what: str, owner: Any, asked: Any) -> None:
        problems.append(
            f"{what} {asked} loosens the owner's limit ({owner}). Keep it, tighten it, or call request_change."
        )

    if "max_position_weight" in tighter:
        value = _num(tighter["max_position_weight"])
        if value is None or value > p["max_position_weight"] + EPS:
            loosens("tighter.max_position_weight", p["max_position_weight"], tighter["max_position_weight"])
        else:
            choices["max_position_weight"] = value
    if "min_positions" in tighter:
        value = tighter["min_positions"]
        if not isinstance(value, int) or value < p["min_positions"]:
            loosens("tighter.min_positions", p["min_positions"], value)
        else:
            choices["min_positions"] = value
    if "max_positions" in tighter:
        value = tighter["max_positions"]
        if not isinstance(value, int) or (p["max_positions"] is not None and value > p["max_positions"]):
            loosens("tighter.max_positions", p["max_positions"], value)
        else:
            choices["max_positions"] = value
    if "min_position_weight" in tighter:
        choices["min_position_weight"] = tighter["min_position_weight"]

    bounds = {i: (idea["min"], idea["max"]) for i, idea in ideas.items()}
    for idea_id, narrower in (tighter.get("ideas") or {}).items():
        if idea_id not in ideas or not isinstance(narrower, dict):
            problems.append(f"tighter.ideas: '{idea_id}' is not the id of a selected idea.")
            continue
        low, high = bounds[idea_id]
        title = ideas[idea_id]["title"]
        new_low = _num(narrower.get("min", low))
        new_high = _num(narrower.get("max", high))
        if new_low is None or new_low < low - EPS:
            loosens(f"The minimum of {title},", f"{low:.1%}", narrower.get("min"))
        elif new_high is None or new_high > high + EPS:
            loosens(f"The maximum of {title},", f"{high:.1%}", narrower.get("max"))
        elif new_low > new_high + EPS:
            problems.append(f"{title}: the tighter minimum is above the tighter maximum.")
        else:
            bounds[idea_id] = (new_low, new_high)
    for idea_id, idea in ideas.items():
        if idea_id not in by_idea:
            if bounds[idea_id][0] > EPS:
                problems.append(
                    f"{idea['title']} (id {idea_id}) needs at least {bounds[idea_id][0]:.1%} but has no ETF."
                )
            else:
                notes.append(f"{idea['title']} has no ETF, so it gets nothing.")

    if problems:
        raise SetupError(problems)
    try:
        settings = validate_settings({**p, **choices, "sleeves": []})
    except SettingsError as error:
        raise SetupError([str(error)]) from error
    if settings["min_position_weight"] > settings["max_position_weight"]:
        raise SetupError(["tighter.min_position_weight is above the largest position."])
    settings["run_backtest"] = bool(backtest and p["run_backtest"])

    taken: set[str] = set()
    sleeves = [
        {"name": _unique(ideas[i]["title"], taken), "id": i, "tickers": tickers, "min": bounds[i][0], "max": bounds[i][1]}
        for i, tickers in by_idea.items()
    ]
    normalized = {
        "etfs": etfs,
        "objective": {"method": settings["optimizer"], **{k: settings[k] for k in OBJECTIVE_KEYS}},
        "estimates": {k: settings[k] for k in ESTIMATE_KEYS},
        "sell_outside_ideas": settings["sell_outside_universe"],
        "tighter": {
            **{k: settings[k] for k in ("max_position_weight", "min_positions", "max_positions") if settings[k] != p[k]},
            **({"min_position_weight": settings["min_position_weight"]} if settings["min_position_weight"] else {}),
            "ideas": {i: {"min": b[0], "max": b[1]} for i, b in bounds.items() if b != (ideas[i]["min"], ideas[i]["max"])},
        },
    }
    if not normalized["tighter"]["ideas"]:
        del normalized["tighter"]["ideas"]
    return Setup(settings, classes, list(classes), sleeves, etfs, normalized, notes)


# ---------- What a trial tells Claude ----------


def risk_shares(returns: pd.DataFrame, weights: dict[str, float]) -> dict[str, float]:
    """Each holding's share of the portfolio's variance, from daily returns."""
    tickers = [t for t, w in weights.items() if w > 1e-6 and t in returns.columns]
    if len(tickers) < 1:
        return {}
    window = returns[tickers].dropna()
    if len(window) < 20:
        return {}
    w = np.array([weights[t] for t in tickers])
    cov = window.cov().to_numpy()
    total = float(w @ cov @ w)
    if not math.isfinite(total) or total <= 0:
        return {}
    contribution = w * (cov @ w) / total
    return {t: round(float(c), 4) for t, c in zip(tickers, contribution)}


def _r(value: Any, digits: int = 4) -> Any:
    return round(value, digits) if isinstance(value, float) and math.isfinite(value) else value


def setups_tried(plan: dict[str, Any], current: dict[str, Any] | None = None) -> int:
    """Different setups that gave a portfolio, over the plan's last two builds.

    Args:
        plan: The plan.
        current: A setup being tried that is not in the plan's trials yet.
    """
    tried = [
        t["setup"] for build in (plan.get("build_previous"), plan.get("build")) if build
        for t in build.get("trials", []) if t.get("solved") and t.get("setup")
    ]
    return len({json.dumps(s, sort_keys=True) for s in [*tried, *([current] if current else [])]})


def summarize_trial(
    report: dict[str, Any],
    setup: Setup,
    plan: dict[str, Any],
    warnings: list[str],
    shares: dict[str, float],
    funds: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """What Claude reads after a trial: shares of the portfolio, never dollar amounts.

    ``funds`` is what the ETFs hold inside, for the largest companies.
    """
    p = plan["parameters"]
    summary = report["summary"]
    value = summary.get("portfolio_value") or 0
    share = (lambda amount: _r(amount / value) if value and amount is not None else None)
    optimization = report["optimization"]
    out: dict[str, Any] = {
        "solved": optimization["success"],
        "message": optimization["message"],
        "warnings": warnings,
        "notes": setup.notes,
        "excluded": report["data"]["excluded_tickers"],
        "estimation": {k: report["data"].get(k) for k in ("estimation_start", "estimation_end", "estimation_days")},
    }
    if not optimization["success"]:
        return out

    target = report["weights"]["target"]
    current = report["weights"]["current"]
    ideas_of: dict[str, list[str]] = {}
    for sleeve in setup.sleeves:
        for t in sleeve["tickers"]:
            ideas_of.setdefault(t, []).append(sleeve["id"])
    cap = setup.settings["max_position_weight"]
    weights = sorted(
        (
            {
                "ticker": t,
                "ideas": ideas_of.get(t, []),
                "asset_class": setup.classes.get(t) or "outside the setup",
                "now": _r(current.get(t, 0.0)),
                "target": _r(target.get(t, 0.0)),
                "risk_share": shares.get(t),
                **({"at_cap": True} if target.get(t, 0.0) >= cap - 1e-3 else {}),
            }
            for t in dict.fromkeys([*target, *current])
            if t != "_CASH" and (target.get(t, 0.0) > 5e-4 or current.get(t, 0.0) > 5e-4)
        ),
        key=lambda row: -row["target"],
    )
    held = [w["target"] for w in weights if w["target"] > 0]
    ordered = sorted(held, reverse=True)
    hhi = sum(w * w for w in held)

    ideas = []
    for sleeve in report["allocation"]["sleeves"]:
        mine = next((s for s in setup.sleeves if s["name"] == sleeve["name"]), None)
        risk = sum(shares.get(t, 0.0) for t in sleeve["tickers"])
        edge = "at its minimum" if sleeve["target"] <= sleeve["min"] + 1e-3 and sleeve["min"] > 0 else (
            "at its maximum" if sleeve["target"] >= sleeve["max"] - 1e-3 else ""
        )
        ideas.append({
            "id": mine["id"] if mine else None,
            "title": sleeve["name"],
            "min": sleeve["min"],
            "max": sleeve["max"],
            "now": _r(sleeve["current"]),
            "target": _r(sleeve["target"]),
            "risk_share": _r(risk),
            **({"binds": edge} if edge else {}),
        })

    classes = []
    tol = p["allocation_tolerance"]
    by_class = report["allocation"]["target_by_class"]
    for name in dict.fromkeys([*p["allocation"], *by_class]):
        goal = p["allocation"].get(name, 0.0)
        got = by_class.get(name, 0.0)
        risk = sum(s for t, s in shares.items() if setup.classes.get(t) == name)
        classes.append({
            "asset_class": name,
            "band": [_r(max(0.0, goal - tol)), _r(goal + tol)],
            "now": _r(report["allocation"]["current_by_class"].get(name, 0.0)),
            "target": _r(got),
            "risk_share": _r(risk),
            **({"binds": "at the edge of its band"} if goal and abs(abs(got - goal) - tol) < 2e-3 else {}),
        })

    metrics = report["metrics"]
    keep = ("annualized_return", "annualized_volatility", "sharpe_ratio", "max_drawdown", "cvar_95", "beta")
    trades = report["trades"]
    out.update({
        "verdict": "rebalance" if summary["should_rebalance"] else "hold",
        "reasons": summary["rebalance_reasons"],
        "expected": {
            "return": _r(optimization["expected_return"]),
            "volatility": _r(optimization["expected_volatility"]),
            "sharpe": _r(optimization["sharpe_ratio"]),
            "note": "The optimizer's own in-sample estimate.",
        },
        "weights": weights,
        "cash": _r(target.get("_CASH", 0.0)),
        "ideas": ideas,
        "asset_classes": classes,
        "concentration": {
            "positions": len(held),
            "largest": _r(ordered[0]) if ordered else 0.0,
            "top_three": _r(sum(ordered[:3])),
            "effective_positions": _r(1 / hhi, 1) if hhi else None,
            "largest_risk_share": max(shares.values()) if shares else None,
        },
        "largest_companies": largest_companies({t: w for t, w in target.items() if t != "_CASH"}, funds or {}, 5),
        "metrics": {
            "current": {k: _r(metrics["current"].get(k)) for k in keep},
            "proposed": {k: _r(metrics["projected"].get(k)) for k in keep},
        },
        "trading": {
            "orders": len(trades),
            "turnover": share(sum(abs(t["value"]) for t in trades)),
            "cost": share(summary.get("total_transaction_cost")),
            "tax": share(summary.get("estimated_tax")),
            "cash_left": share(summary.get("residual_cash")),
            "fee_now": _r(summary.get("current_expense_ratio")),
            "fee_after": _r(summary.get("projected_expense_ratio")),
        },
    })
    backtest = report.get("backtest")
    if backtest:
        out["backtest"] = {
            "ran": backtest.get("ran"),
            "message": backtest.get("message"),
            "period": [backtest.get("start"), backtest.get("end")],
            "average_turnover": _r(backtest.get("average_turnover")),
            **{
                name: {k: _r((backtest.get(name) or {}).get(k)) for k in keep[:5]}
                for name in ("strategy", "naive_mix", "benchmark")
            },
        }
        found = backtest.get("edge")
        if found:
            out["backtest"]["lead_over_naive"] = {
                "sharpe_range_95": [_r(found["sharpe_low"], 2), _r(found["sharpe_high"], 2)],
                "chance_ahead": _r(found["chance_ahead"], 2),
                **{k: _r(v, 2) for k, v in (luck(found, setups_tried(plan, setup.normalized)) or {}).items()},
            }
    return out


def trial_row(n: int, note: str, setup: Setup, result: dict[str, Any] | None, error: str | None) -> dict[str, Any]:
    """One line of the trial list on the page."""
    row: dict[str, Any] = {
        "n": n,
        "at": datetime.now().isoformat(timespec="seconds"),
        "note": note,
        "method": setup.settings["optimizer"] if setup else None,
        "mode": setup.settings["mvo_mode"] if setup else None,
        "etfs": len(setup.tickers) if setup else 0,
        "solved": bool(result and result.get("solved")),
        "error": error,
    }
    if result and result.get("solved"):
        row.update(
            expected_return=result["expected"]["return"],
            volatility=result["expected"]["volatility"],
            sharpe=result["expected"]["sharpe"],
            largest=result["concentration"]["largest"],
            effective=result["concentration"]["effective_positions"],
            positions=result["concentration"]["positions"],
            turnover=result["trading"]["turnover"],
            backtest=bool(result.get("backtest")),
        )
    elif result:
        row["error"] = result.get("message")
    return row


# ---------- Concerns and requests ----------


def check_concern(raw: dict[str, Any]) -> dict[str, Any]:
    title = " ".join(str(raw.get("title") or "").split())[:120]
    if not title:
        raise SetupError(["A concern needs a title."])
    return {
        "id": uuid.uuid4().hex[:8],
        "at": datetime.now().isoformat(timespec="seconds"),
        "title": title,
        "detail": str(raw.get("detail") or "").strip()[:1000],
        "severity": raw.get("severity") if raw.get("severity") in SEVERITIES else "medium",
        "trial": raw.get("trial") if isinstance(raw.get("trial"), int) else None,
    }


def check_request(raw: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    """A change Claude asks the owner for, checked so the owner can apply it in one click."""
    kind = raw.get("kind")
    reason = str(raw.get("reason") or "").strip()[:800]
    if kind not in (*REQUEST_KINDS, "positions"):  # positions: the older name of limits
        raise SetupError([f"kind must be one of {', '.join(REQUEST_KINDS)}."])
    if not reason:
        raise SetupError(["Give the reason, with the figures from your trials."])
    ideas = {i["id"]: i for i in selected(plan)}
    p = plan["parameters"]
    change: dict[str, Any] = {}
    if kind in ("idea_bounds", "drop_idea"):
        idea_id = str(raw.get("idea", ""))
        if idea_id not in ideas:
            raise SetupError([f"'{idea_id}' is not the id of a selected idea."])
        change["idea"] = idea_id
        change["title"] = ideas[idea_id]["title"]
    if kind == "idea_bounds":
        low = _num(raw.get("min", ideas[change["idea"]]["min"]))
        high = _num(raw.get("max", ideas[change["idea"]]["max"]))
        if low is None or high is None or not 0 <= low <= high <= 1:
            raise SetupError(["min and max must be shares from 0 to 1, min not above max."])
        change.update(min=low, max=high, was=[ideas[change["idea"]]["min"], ideas[change["idea"]]["max"]])
    elif kind == "asset_classes":
        allocation = raw.get("allocation") or p["allocation"]
        tolerance = raw.get("tolerance", p["allocation_tolerance"])
        try:
            checked = validate_settings({**p, "allocation": allocation, "allocation_tolerance": tolerance, "sleeves": []})
        except SettingsError as error:
            raise SetupError([str(error)]) from error
        change.update(
            allocation=checked["allocation"], tolerance=checked["allocation_tolerance"],
            was={"allocation": p["allocation"], "tolerance": p["allocation_tolerance"]},
        )
    elif kind in ("limits", "positions"):
        kind = "limits"
        asked = raw.get("limits") if isinstance(raw.get("limits"), dict) else {}
        asked = {**{k: raw[k] for k in ("max_position_weight", "min_positions", "max_positions") if k in raw}, **asked}
        unknown = [k for k in asked if k not in REQUESTABLE]
        if unknown:
            raise SetupError([f"{', '.join(unknown)} cannot be requested here. limits takes: {', '.join(REQUESTABLE)}."])
        if not asked:
            raise SetupError([f"Give limits, by key, with the new values. Keys: {', '.join(REQUESTABLE)}."])
        try:
            checked = validate_settings({**p, **asked, "sleeves": []})
        except SettingsError as error:
            raise SetupError([str(error)]) from error
        changed = {k: checked[k] for k in asked if checked[k] != p[k]}
        if not changed:
            raise SetupError(["Those are already the owner's limits."])
        change.update(changed)
        change["was"] = {k: p[k] for k in changed}
    elif kind == "new_idea":
        title = " ".join(str(raw.get("title") or "").split())[:80]
        if not title:
            raise SetupError(["A new idea needs a title."])
        if title.casefold() in {i["title"].casefold() for i in plan["ideas"]}:
            raise SetupError([f"There is already an idea called {title}; ask for its bounds instead."])
        low, high = _num(raw.get("min", 0.0)), _num(raw.get("max", 0.05))
        if low is None or high is None or not 0 <= low <= high <= 1:
            raise SetupError(["min and max must be shares from 0 to 1, min not above max."])
        change.update(
            title=title,
            thesis=str(raw.get("thesis") or "").strip()[:1200],
            kind=raw.get("idea_kind") if raw.get("idea_kind") in KINDS else "tilt",
            min=low,
            max=high,
        )
    return {
        "id": uuid.uuid4().hex[:8],
        "at": datetime.now().isoformat(timespec="seconds"),
        "kind": kind,
        "reason": reason,
        "expected": str(raw.get("expected") or "").strip()[:400],
        "trial": raw.get("trial") if isinstance(raw.get("trial"), int) else None,
        "change": change,
        "decision": "open",
    }


def apply_request(plan: dict[str, Any], request: dict[str, Any]) -> None:
    """Make the change the owner accepted."""
    change = request["change"]
    kind = request["kind"]
    if kind in ("idea_bounds", "drop_idea"):
        idea = next((i for i in plan["ideas"] if i["id"] == change["idea"]), None)
        if idea is None:
            raise SettingsError("That idea no longer exists.")
        if kind == "idea_bounds":
            idea["min"], idea["max"] = change["min"], change["max"]
        else:
            idea["status"] = "rejected"
    elif kind == "asset_classes":
        plan["parameters"]["allocation"] = change["allocation"]
        plan["parameters"]["allocation_tolerance"] = change["tolerance"]
    elif kind in ("limits", "positions"):
        for key, value in change.items():
            if key != "was":
                plan["parameters"][key] = value
        checked = validate_settings({**plan["parameters"], "sleeves": []})
        plan["parameters"] = {k: v for k, v in checked.items() if k != "sleeves"}
    elif kind == "new_idea":
        if change["title"].casefold() in {i["title"].casefold() for i in plan["ideas"]}:
            raise SettingsError(f"There is already an idea called {change['title']}.")
        plan["ideas"].append({
            "id": uuid.uuid4().hex[:10],
            "title": change["title"],
            "kind": change["kind"],
            "thesis": change["thesis"],
            "hints": [],
            "risks": "",
            "invalidation": "",
            "confidence": None,
            "sources": [],
            "status": "selected",
            "feedback": "",
            "min": change["min"],
            "max": change["max"],
            "from_build": True,
        })


# ---------- Market data shared by a build's trials ----------


class MemoFetcher:
    """Wraps the engine's fetcher so a build's trials fetch each ticker once."""

    def __init__(self, inner: Any, memo: dict[Any, Any]) -> None:
        self.inner = inner
        self.memo = memo
        self.benchmark_ticker = inner.benchmark_ticker

    def get_current_prices(self, tickers: list[str]) -> dict[str, float]:
        prices = self.memo.setdefault("prices", {})
        missing = [t for t in tickers if t not in prices]
        if missing:
            prices.update(self.inner.get_current_prices(missing))
        return {t: prices.get(t, 0.0) for t in tickers}

    def get_returns(self, tickers: list[str], include_benchmark: bool = True) -> pd.DataFrame:
        columns = self.memo.setdefault(("returns", getattr(self.inner, "lookback_years", None)), {})
        wanted = list(dict.fromkeys([*tickers, *([self.benchmark_ticker] if include_benchmark else [])]))
        missing = [t for t in wanted if t not in columns]
        if missing:
            frame = self.inner.get_returns(missing, include_benchmark=False)
            for t in missing:
                columns[t] = frame[t] if t in frame.columns else pd.Series(dtype=float)
        frame = pd.concat({t: columns[t] for t in wanted}, axis=1)
        return frame.dropna(how="all")


# ---------- The tools ----------

FACTS_KEYS = (
    "name", "expense_ratio", "total_assets", "dollar_volume", "history_days",
    "history_years", "volatility", "return_1y", "correlation_core", "score", "flags",
)

TOOLS: list[dict[str, Any]] = [
    {
        "name": "fund_facts",
        "description": (
            "Polena's facts on candidate ETFs: fee, fund size, dollars traded a day, years of history, "
            "volatility, one-year return, a score (cost 35%, size 25%, trading 20%, history 20%), flags, "
            "every pair among them and the owner's holdings whose daily returns correlate above 0.85, and "
            "every pair that owns the same companies (shared_companies: overlap is the part of both funds in "
            "the same companies; at_least means only the largest holdings are known). "
            "Use it before trying ETFs you are unsure of."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["tickers"],
            "properties": {"tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 30}},
        },
    },
    {
        "name": "optimize",
        "description": (
            "Run Polena's optimizer on one setup and get the result back: weights per ETF, per idea and per "
            "asset class with each one's share of the risk, concentration, the companies the portfolio owns most "
            "of through all its funds, the limits that bind, the "
            "in-sample estimates and metrics, trades and their cost as shares of the portfolio, and the "
            "walk-forward backtest when backtest is true (slower; at most "
            f"{MAX_BACKTESTS} per build). A setup that breaks or loosens an owner's limit is refused with "
            f"the reason. At most {MAX_TRIALS} trials per build."
        ),
        "inputSchema": {
            **SETUP_SCHEMA,
            "properties": {
                **SETUP_SCHEMA["properties"],
                "note": {"type": "string", "maxLength": 200, "description": "What this trial tests, in a few words."},
                "backtest": {"type": "boolean"},
            },
        },
    },
    {
        "name": "raise_concern",
        "description": (
            "Tell the owner about a problem now, while you keep working: it appears on the page at once. "
            "Use it as soon as you see something the owner should know (limits that fight each other, an "
            "idea no ETF expresses well, estimates resting on little data, an allocation concentrated in one "
            "risk). Do not wait for the end."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["title", "detail", "severity"],
            "properties": {
                "title": {"type": "string", "maxLength": 120},
                "detail": {"type": "string", "maxLength": 1000, "description": "The evidence, with figures."},
                "severity": {"enum": list(SEVERITIES)},
                "trial": {"type": "integer", "description": "The trial that shows it, if any."},
            },
        },
    },
    {
        "name": "request_change",
        "description": (
            "Ask the owner to change one of their limits, which you cannot do yourself. The owner applies "
            "it with one click, so prefer a concrete kind to other. kind idea_bounds: give idea, min, max. "
            "asset_classes: allocation (every class, adding up to 1) and/or tolerance. limits: an object of "
            "the owner's other limits by key with the new value, any of " + ", ".join(REQUESTABLE) + ". "
            "new_idea: title, thesis, idea_kind, min, max (the owner adds it as selected; propose its ETFs "
            "in the next build). drop_idea: idea. other: only what none of these can express, in reason "
            "(it is not applied). Shares are fractions (0.05 is 5%). Give the "
            "evidence from your trials in reason and what you expect to change in expected. The owner "
            "decides after the run."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["kind", "reason", "expected"],
            "properties": {
                "kind": {"enum": list(REQUEST_KINDS)},
                "reason": {"type": "string", "maxLength": 800},
                "expected": {"type": "string", "maxLength": 400},
                "trial": {"type": "integer"},
                "idea": {"type": "string"},
                "min": {"type": "number", "minimum": 0, "maximum": 1},
                "max": {"type": "number", "minimum": 0, "maximum": 1},
                "allocation": {"type": "object", "additionalProperties": {"type": "number"}},
                "tolerance": {"type": "number", "minimum": 0, "maximum": 0.5},
                "limits": {"type": "object", "description": "For kind limits: new values by key."},
                "title": {"type": "string", "maxLength": 80},
                "thesis": {"type": "string", "maxLength": 1200},
                "idea_kind": {"enum": list(KINDS)},
            },
        },
    },
]

Evaluate = Callable[[dict[str, Any], dict[str, str], Path, dict[Any, Any]], dict[str, Any]]


class BuildRun:
    """The tools of one build, bound to its plan while Claude works.

    Args:
        plan_id: The plan being built.
        folder: The run's folder; each trial's setup and result go to
            ``trials/<n>.json`` in it.
        load: Reads the plan.
        update: Changes the plan under the app's lock and saves it.
        evaluate: Runs the engine on settings (with sleeves) and asset
            classes; returns ``report``, ``warnings`` and ``risk_shares``.
        market: Market data for fund facts.
        facts_cache: Reads and stores fund details shared between plans.
        held: The tickers the owner holds.
        inside: Gives what funds hold inside, by ticker.
    """

    def __init__(
        self,
        plan_id: str,
        folder: Path,
        load: Callable[[], dict[str, Any]],
        update: Callable[[Callable[[dict[str, Any]], None]], None],
        evaluate: Evaluate,
        market: Callable[[], MarketData],
        facts_cache: Callable[[list[str], MarketData], dict[str, dict[str, Any]]],
        held: list[str],
        inside: Callable[[list[str]], dict[str, dict[str, Any]]] = lambda tickers: {},
    ) -> None:
        self.plan_id = plan_id
        self.token = secrets.token_hex(16)
        self.folder = folder
        self.load = load
        self.update = update
        self.evaluate = evaluate
        self.market = market
        self.facts_cache = facts_cache
        self.held = held
        self.inside = inside
        self.funds: dict[str, dict[str, Any] | None] = {}  # what funds hold; None when it could not be read
        self.memo: dict[Any, Any] = {}
        self.trials = 0
        self.backtests = 0
        self.lock = threading.Lock()  # one trial at a time

    def call(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        """Run a tool; returns its text and whether it failed."""
        try:
            handler = {
                "fund_facts": self.fund_facts,
                "optimize": self.optimize,
                "raise_concern": self.raise_concern,
                "request_change": self.request_change,
            }[name]
        except KeyError:
            return f"There is no tool called {name}.", True
        try:
            return json.dumps(handler(args or {}), indent=1, default=str), False
        except SetupError as error:
            return "Refused: " + " ".join(f"- {p}" for p in error.problems), True
        except Exception as error:  # Claude needs the reason to try something else
            return f"Failed: {error or type(error).__name__}", True

    def _funds(self, tickers: list[str]) -> dict[str, dict[str, Any]]:
        """What funds hold inside, asked for once a build; a trial never fails for lack of it."""
        missing = [t for t in dict.fromkeys(tickers) if t not in self.funds]
        if missing:
            try:
                found = self.inside(missing)
            except Exception:
                found = {}
            self.funds.update({t: found.get(t) for t in missing})
        return {t: self.funds[t] for t in tickers if self.funds[t]}

    def fund_facts(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            tickers = clean_tickers(args.get("tickers"), "tickers")[:30]
        except SettingsError as error:
            raise SetupError([str(error)]) from error
        if not tickers:
            raise SetupError(["Give at least one ticker."])
        market = self.market()
        plan = self.load()
        info = self.facts_cache(tickers, market)
        prices = market.prices(list(dict.fromkeys([*tickers, *self.held, "SPY"])), 5)
        rows = score_candidates(tickers, prices, info, ["SPY"], plan["parameters"]["min_history_days"])
        facts = {r["ticker"]: {k: r.get(k) for k in FACTS_KEYS} for r in rows}
        returns = prices.pct_change(fill_method=None).tail(756)
        pairs = []
        pool = [t for t in dict.fromkeys([*tickers, *self.held]) if t in returns.columns]
        for i, a in enumerate(pool):
            for b in pool[i + 1:]:
                if a not in tickers and b not in tickers:
                    continue
                pair = returns[[a, b]].dropna()
                if len(pair) < 60:
                    continue
                value = float(pair[a].corr(pair[b]))
                if math.isfinite(value) and value > 0.85:
                    pairs.append({"pair": [a, b], "correlation": round(value, 3),
                                  **({"held": [t for t in (a, b) if t in self.held]} if {a, b} & set(self.held) else {})})

        def keep(plan: dict[str, Any]) -> None:
            plan.setdefault("facts", {}).update(facts)

        self.update(keep)
        return {"facts": facts, "alike": sorted(pairs, key=lambda p: -p["correlation"]),
                "shared_companies": shared(self._funds(pool), tickers)[:20],
                "note": "correlation_core is against SPY."}

    def optimize(self, args: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            if self.trials >= MAX_TRIALS:
                raise SetupError([f"This build has used its {MAX_TRIALS} trials. Settle on the best one and answer."])
            backtest = bool(args.get("backtest"))
            if backtest and self.backtests >= MAX_BACKTESTS:
                raise SetupError([f"This build has used its {MAX_BACKTESTS} backtests. Try without backtest."])
            note = " ".join(str(args.get("note") or "").split())[:200]
            plan = self.load()
            setup = None
            try:
                setup = check_setup(args, plan, backtest=backtest)
            except SetupError as error:
                self._record(trial_row(self.trials + 1, note, None, None, " ".join(error.problems)), None)
                self.trials += 1
                raise
            self.trials += 1
            self.backtests += backtest and setup.settings["run_backtest"]
            n = self.trials
            settings = {**setup.settings, "sleeves": [{k: s[k] for k in ("name", "tickers", "min", "max")} for s in setup.sleeves]}
            try:
                outcome = self.evaluate(settings, setup.classes, self.folder / "trials" / f"{n}-etfs.json", self.memo)
            except Exception as error:
                self._record(trial_row(n, note, setup, None, str(error) or type(error).__name__), setup)
                raise
            result = summarize_trial(
                outcome["report"], setup, plan, outcome["warnings"], outcome["risk_shares"],
                self._funds([*setup.tickers, *self.held]),
            )
            result = {"trial": n, **result}
            folder = self.folder / "trials"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{n}.json").write_text(json.dumps({"setup": setup.normalized, "note": note, "result": result}, indent=1, default=str))
            self._record(trial_row(n, note, setup, result, None), setup)
            return result

    def _record(self, row: dict[str, Any], setup: Setup | None) -> None:
        def add(plan: dict[str, Any]) -> None:
            build = plan.get("build") or {}
            build.setdefault("trials", []).append({**row, "setup": setup.normalized if setup else None})
            plan["build"] = build

        self.update(add)

    def raise_concern(self, args: dict[str, Any]) -> dict[str, Any]:
        concern = check_concern(args)

        def add(plan: dict[str, Any]) -> None:
            plan["build"].setdefault("concerns", []).append(concern)

        self.update(add)
        return {"shown": True, "id": concern["id"]}

    def request_change(self, args: dict[str, Any]) -> dict[str, Any]:
        request = check_request(args, self.load())

        def add(plan: dict[str, Any]) -> None:
            plan["build"].setdefault("requests", []).append(request)

        self.update(add)
        return {"recorded": True, "id": request["id"],
                "note": "The owner decides after the run. Finish within the current limits."}


# ---------- MCP over HTTP ----------

PROTOCOL = "2025-06-18"
INSTRUCTIONS = (
    "Polena's optimizer and the owner's page. Try setups with optimize, check funds with fund_facts, "
    "tell the owner about problems with raise_concern as soon as you see them, and ask for limit "
    "changes with request_change."
)


def handle_rpc(run: BuildRun, message: Any) -> dict[str, Any] | None:
    """Answer one JSON-RPC message; None for a notification."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    if "id" not in message:
        return None
    method = message.get("method")
    params = message.get("params") or {}
    if method == "initialize":
        asked = str(params.get("protocolVersion") or "")
        result: dict[str, Any] = {
            "protocolVersion": asked if len(asked) == 10 and asked[:2] == "20" else PROTOCOL,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "polena", "version": "0.1.0"},
            "instructions": INSTRUCTIONS,
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        text, failed = run.call(str(params.get("name", "")), params.get("arguments") or {})
        result = {"content": [{"type": "text", "text": text}], "isError": failed}
    else:
        return {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": f"Unknown method {method}"}}
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


# ---------- What Claude is told ----------


def build_context(
    plan: dict[str, Any],
    previous: dict[str, Any] | None,
    holdings: dict[str, Any],
    signals_brief: dict[str, Any],
    note: str,
) -> dict[str, Any]:
    """The build skill's context. Amounts go as shares of the portfolio, its size as a band.

    Args:
        plan: The plan, with the owner's ideas and limits.
        previous: The last build of this plan, which this one continues.
        holdings: From ``holdings_brief``; its ``value`` is used for
            shares and never passed on.
        signals_brief: Polena's signals as Claude is told them.
        note: The owner's note for this build.
    """
    p = plan["parameters"]
    value = holdings.get("value")
    share = (lambda amount: round(amount / value, 6) if value else None)
    vetoed = plan.get("vetoed", {})
    context: dict[str, Any] = {
        "as_of": datetime.now().date().isoformat(),
        "horizon": "the next twelve months",
        "owner_note": note,
        "research": {
            "summary": plan["summary"],
            "feedback": plan["feedback"],
            "regime": (signals_brief.get("regime") or {}).get("summary") if signals_brief.get("regime") else None,
        },
        "ideas": [
            {k: i.get(k) for k in ("id", "title", "kind", "thesis", "risks", "invalidation", "hints", "confidence", "feedback", "min", "max")}
            for i in selected(plan)
        ],
        "limits": {
            "allocation": p["allocation"],
            "allocation_tolerance": p["allocation_tolerance"],
            "max_position_weight": p["max_position_weight"],
            "min_positions": p["min_positions"],
            "max_positions": p["max_positions"],
            "must_hold": p["required_tickers"],
            "never_hold": p["excluded_tickers"],
            "vetoed": [{"ticker": t, "note": n} for t, n in vetoed.items()],
            "min_history_days": p["min_history_days"],
        },
        "costs": {
            "spread_bps": p["spread_bps"],
            "commission_per_order": share(p["commission_per_trade"]),
            "smallest_order": share(p["min_trade_value"]),
            "tax_rate": p["tax_rate"],
            "cost_horizon_years": p["cost_horizon_years"],
            "risk_free_rate": p["risk_free_rate"],
            "rebalance_threshold": p["rebalance_threshold"],
            "cash_threshold": p["cash_threshold"],
        },
        "portfolio": {"size": holdings.get("size", "unknown"), "held": holdings["held"], "cash": holdings["cash"]},
        "defaults": {k: DEFAULT_SETTINGS[k] for k in CHOICE_KEYS},
        "budget": {"trials": MAX_TRIALS, "backtests": MAX_BACKTESTS},
        "previous": None,
    }
    if previous and previous.get("setup"):
        context["previous"] = {
            "setup": previous["setup"],
            "summary": previous.get("summary", ""),
            "verdict": previous.get("verdict"),
            "concerns": [{k: c[k] for k in ("title", "detail", "severity")} for c in previous.get("concerns", [])],
            "requests": [
                {"kind": r["kind"], "reason": r["reason"], "change": r["change"], "decision": r["decision"]}
                for r in previous.get("requests", [])
            ],
            "trials": [
                {k: t.get(k) for k in ("n", "note", "method", "solved", "sharpe", "volatility", "largest", "effective", "error")}
                for t in previous.get("trials", [])
            ][-15:],
        }
    return context


def parse_build(output: dict[str, Any], setup: Setup, held: list[str]) -> dict[str, Any]:
    """Claude's account of its setup, checked and trimmed."""
    reasons: dict[str, dict[str, str]] = {}
    for raw in output.get("etfs") or []:
        if not isinstance(raw, dict):
            continue
        ticker = str(raw.get("ticker") or "").strip().upper()
        if ticker in setup.classes and ticker not in reasons:
            reasons[ticker] = {
                "name": str(raw.get("name") or "").strip()[:120],
                "why": str(raw.get("why") or "").strip()[:800],
            }
    notes = {}
    for raw in output.get("holdings") or []:
        if isinstance(raw, dict):
            ticker = str(raw.get("ticker") or "").strip().upper()
            if ticker in held and ticker not in notes:
                notes[ticker] = str(raw.get("note") or "").strip()[:400]
    verdict = output.get("verdict")
    return {
        "setup": setup.normalized,
        "sleeves": setup.sleeves,
        "trial": output.get("trial") if isinstance(output.get("trial"), int) else None,
        "summary": str(output.get("summary") or "").strip()[:1500],
        "objective_why": str(output.get("objective_why") or "").strip()[:800],
        "verdict": verdict if verdict in ("sound", "adjust", "rethink") else "adjust",
        "strengths": [str(t).strip()[:400] for t in (output.get("strengths") or [])[:6] if str(t).strip()],
        "etfs": [
            {**e, **reasons.get(e["ticker"], {"name": "", "why": ""})} for e in setup.etfs
        ],
        "holdings": [{"ticker": t, "note": notes[t]} for t in held if t in notes],
    }

"""Persistent state for the web app: settings, the open session, and history.

Polena is used a few times a year, so the app has to remember what the owner
will not: when the last rebalance was, what was traded, and when the next one
is due. Everything lives in one JSON file next to the portfolio.
"""

import calendar
import json
import math
import os
import re
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any

from robo_advisor.models.portfolio import Holding, Portfolio

DEFAULT_SETTINGS: dict[str, Any] = {
    "allocation": {"equity": 0.8, "bond": 0.2},
    "allocation_tolerance": 0.05,
    "cadence_months": 3,
    "optimizer": "mean_variance",
    "mvo_mode": "max_sharpe",
    "risk_aversion": 1.0,
    "target_volatility": None,
    "cvar_confidence": 0.95,
    "min_expected_return": 0.0,
    "rebalance_threshold": 0.05,
    "cash_threshold": 0.02,
    "max_position_weight": 0.25,
    "min_position_weight": 0.0,
    "lookback_years": 3,
    "min_history_days": 252,
    "risk_free_rate": 0.05,
    "tax_rate": 0.0,
    "spread_bps": 5.0,
    "min_trade_value": 100.0,
    "commission_per_trade": 0.0,
    "cost_horizon_years": 1.0,
    "sell_outside_universe": False,
    "return_estimator": "shrunk",
    "shrink_covariance": True,
    "prior_sharpe": 0.3,
    "prior_years": 10.0,
    "max_correlation": 0.95,
    "cvar_min_tail_obs": 20,
    "min_positions": 1,
    "max_positions": None,
    "required_tickers": [],
    "excluded_tickers": [],
    "sleeves": [],
    "run_backtest": True,
    "backtest_train_days": 252,
    "backtest_rebalance_days": 63,
}

OPTIMIZERS = ("mean_variance", "risk_parity", "min_cvar")


TICKER_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9.\-=^]{0,14}$")


class SettingsError(ValueError):
    """Raised when submitted settings are not usable."""


def write_atomic(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` in one step.

    The page reads these files while background jobs write them; writing a
    temporary file and renaming it means a reader never sees half a file.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temporary.write_text(text)
    os.replace(temporary, path)

def clean_tickers(raw: Any, what: str) -> list[str]:
    """Normalize a list of tickers: upper case, no blanks, no repeats.

    Args:
        raw: A list of strings as submitted.
        what: Name of the list, used in error messages.

    Returns:
        Tickers in the order given.

    Raises:
        SettingsError: If the value is not a list or a ticker is malformed.
    """
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple, set)):
        raise SettingsError(f"{what} must be a list of tickers.")
    cleaned: list[str] = []
    for item in raw:
        ticker = str(item).strip().upper()
        if not ticker:
            continue
        if not TICKER_PATTERN.match(ticker):
            raise SettingsError(f"{what}: '{ticker}' does not look like a ticker.")
        if ticker not in cleaned:
            cleaned.append(ticker)
    return cleaned


def validate_settings(raw: dict[str, Any]) -> dict[str, Any]:
    """Merge submitted settings over the defaults and check them.

    Args:
        raw: Settings as submitted; unknown keys are ignored.

    Returns:
        A complete, validated settings dictionary.

    Raises:
        SettingsError: With a message the owner can act on.
    """
    settings = {**DEFAULT_SETTINGS, **{k: v for k, v in raw.items() if k in DEFAULT_SETTINGS}}

    allocation = settings["allocation"]
    if not isinstance(allocation, dict) or not allocation:
        raise SettingsError("Add at least one asset class to the target allocation.")
    cleaned: dict[str, float] = {}
    for name, weight in allocation.items():
        name = str(name).strip().lower().replace(" ", "_")
        if not name:
            raise SettingsError("Every asset class in the allocation needs a name.")
        try:
            weight = float(weight)
        except (TypeError, ValueError) as error:
            raise SettingsError(f"The target for {name} is not a number.") from error
        if weight <= 0:
            raise SettingsError(f"The target for {name} must be above 0%.")
        cleaned[name] = weight
    total = sum(cleaned.values())
    if abs(total - 1.0) > 0.001:
        raise SettingsError(
            f"The target allocation adds up to {total:.1%}; it must add up to 100%."
        )
    settings["allocation"] = cleaned

    if settings["optimizer"] not in OPTIMIZERS:
        raise SettingsError(f"Unknown strategy: {settings['optimizer']}.")
    if settings["mvo_mode"] not in ("max_sharpe", "risk_aversion"):
        raise SettingsError(f"Unknown mean-variance mode: {settings['mvo_mode']}.")

    if settings["return_estimator"] not in ("shrunk", "historical"):
        raise SettingsError(f"Unknown return estimate: {settings['return_estimator']}.")

    for key in ("target_volatility", "max_positions"):
        if settings[key] in ("", None):
            settings[key] = None
    for key in ("shrink_covariance", "sell_outside_universe", "run_backtest"):
        settings[key] = bool(settings[key])

    settings["required_tickers"] = clean_tickers(settings["required_tickers"], "Must hold")
    settings["excluded_tickers"] = clean_tickers(settings["excluded_tickers"], "Never hold")
    both = set(settings["required_tickers"]) & set(settings["excluded_tickers"])
    if both:
        raise SettingsError(
            f"{', '.join(sorted(both))} cannot be in both Must hold and Never hold."
        )

    settings["sleeves"] = validate_sleeves(settings["sleeves"])

    numeric = {
        "allocation_tolerance": (0.0, 0.5),
        "cadence_months": (1, 24),
        "risk_aversion": (0.01, 100.0),
        "cvar_confidence": (0.5, 0.999),
        "min_expected_return": (0.0, 1.0),
        "rebalance_threshold": (0.0, 1.0),
        "cash_threshold": (0.0, 1.0),
        "max_position_weight": (0.01, 1.0),
        "min_position_weight": (0.0, 1.0),
        "lookback_years": (1, 20),
        "min_history_days": (20, 5000),
        "risk_free_rate": (0.0, 0.5),
        "tax_rate": (0.0, 0.9),
        "spread_bps": (0.0, 500.0),
        "min_trade_value": (0.0, 1e9),
        "commission_per_trade": (0.0, 1e4),
        "cost_horizon_years": (0.05, 50.0),
        "prior_sharpe": (0.0, 3.0),
        "prior_years": (0.0, 200.0),
        "max_correlation": (0.1, 1.0),
        "cvar_min_tail_obs": (1, 1000),
        "min_positions": (1, 200),
        "backtest_train_days": (20, 5000),
        "backtest_rebalance_days": (1, 1000),
    }
    if settings["target_volatility"] is not None:
        numeric["target_volatility"] = (0.001, 1.0)
    if settings["max_positions"] is not None:
        numeric["max_positions"] = (1, 200)
    for key, (low, high) in numeric.items():
        label = key.replace("_", " ")
        try:
            value = float(settings[key])
        except (TypeError, ValueError) as error:
            raise SettingsError(f"{label.capitalize()} is not a number.") from error
        if not math.isfinite(value) or not low <= value <= high:
            raise SettingsError(
                f"{label.capitalize()} must be between {low:g} and {high:g}."
            )
        settings[key] = value
    whole = (
        "cadence_months",
        "lookback_years",
        "min_history_days",
        "cvar_min_tail_obs",
        "min_positions",
        "backtest_train_days",
        "backtest_rebalance_days",
    )
    for key in whole:
        settings[key] = int(round(settings[key]))
    if settings["max_positions"] is not None:
        settings["max_positions"] = int(round(settings["max_positions"]))
        if settings["max_positions"] < settings["min_positions"]:
            raise SettingsError("Most positions cannot be below fewest positions.")
    if settings["min_position_weight"] > settings["max_position_weight"]:
        raise SettingsError("Smallest position cannot exceed largest position.")

    return settings


def validate_sleeves(raw: Any) -> list[dict[str, Any]]:
    """Check sleeves: groups of ETFs with bounds on their combined weight.

    Args:
        raw: A list of {"name", "tickers", "min", "max"}.

    Returns:
        The sleeves with clean names, tickers and bounds.

    Raises:
        SettingsError: With a message the owner can act on.
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise SettingsError("Sleeves must be a list.")
    sleeves: list[dict[str, Any]] = []
    names: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise SettingsError("Every sleeve needs a name, ETFs and bounds.")
        name = " ".join(str(item.get("name", "")).split())
        if not name:
            raise SettingsError("Every sleeve needs a name.")
        if name in names:
            raise SettingsError(f"Two sleeves are called {name}.")
        names.add(name)
        tickers = clean_tickers(item.get("tickers"), f"Sleeve {name}")
        if not tickers:
            raise SettingsError(f"Sleeve {name} has no ETFs.")
        bounds = []
        for key, default in (("min", 0.0), ("max", 1.0)):
            value = item.get(key, default)
            try:
                value = float(default if value is None else value)
            except (TypeError, ValueError) as error:
                raise SettingsError(f"The {key}imum of sleeve {name} is not a number.") from error
            if not math.isfinite(value) or not 0.0 <= value <= 1.0:
                raise SettingsError(f"The {key}imum of sleeve {name} must be between 0% and 100%.")
            bounds.append(value)
        if bounds[0] > bounds[1]:
            raise SettingsError(f"Sleeve {name} has a minimum above its maximum.")
        sleeves.append({"name": name, "tickers": tickers, "min": bounds[0], "max": bounds[1]})
    return sleeves


def add_months(start: date, months: int) -> date:
    """Return the date ``months`` calendar months after ``start``."""
    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def schedule(history: list[dict[str, Any]], cadence_months: int, today: date) -> dict[str, Any]:
    """Work out where the owner is between rebalancing sessions.

    Args:
        history: Recorded sessions, oldest first.
        cadence_months: Months between sessions.
        today: The current date.

    Returns:
        Dictionary with the last session date, the next due date, the days
        until it (negative when overdue) and a status of 'never',
        'on_schedule', 'due_soon', 'due' or 'overdue'.
    """
    if not history:
        return {
            "last": None,
            "next_due": today.isoformat(),
            "days_until": 0,
            "status": "never",
            "cadence_months": cadence_months,
        }

    last = date.fromisoformat(history[-1]["date"])
    next_due = add_months(last, cadence_months)
    days_until = (next_due - today).days
    if days_until < -14:
        status = "overdue"
    elif days_until <= 0:
        status = "due"
    elif days_until <= 14:
        status = "due_soon"
    else:
        status = "on_schedule"
    return {
        "last": last.isoformat(),
        "next_due": next_due.isoformat(),
        "days_until": days_until,
        "status": status,
        "cadence_months": cadence_months,
    }


def apply_fills(portfolio: Portfolio, orders: list[dict[str, Any]]) -> Portfolio:
    """Return the portfolio after the orders marked as placed.

    Buys add shares at the fill price and move the average cost basis; sells
    remove shares and keep the basis of what is left. Each order's estimated
    transaction cost is paid from cash.

    Args:
        portfolio: Portfolio before the session.
        orders: Session orders; only those with ``placed`` true are applied.

    Returns:
        A new Portfolio.

    Raises:
        ValueError: If a fill sells more shares than are held.
    """
    holdings = {h.ticker: Holding(h.ticker, h.shares, h.cost_basis_per_share) for h in portfolio.holdings}
    cash = portfolio.cash

    for order in orders:
        if not order.get("placed"):
            continue
        ticker = order["ticker"]
        shares = float(order["fill_shares"])
        price = float(order["fill_price"])
        cost = float(order.get("cost", 0.0))
        if shares <= 0 or price <= 0:
            raise ValueError(f"{ticker}: filled shares and price must be above zero.")

        if order["action"] == "BUY":
            current = holdings.get(ticker, Holding(ticker, 0.0, 0.0))
            total_shares = current.shares + shares
            basis = (current.cost_basis_total + shares * price) / total_shares
            holdings[ticker] = Holding(ticker, total_shares, basis)
            cash -= shares * price + cost
        else:
            current = holdings.get(ticker)
            if current is None or shares > current.shares + 1e-9:
                held = current.shares if current else 0
                raise ValueError(
                    f"{ticker}: cannot record a sale of {shares:g} shares, "
                    f"only {held:g} are held."
                )
            remaining = current.shares - shares
            if remaining <= 1e-9:
                del holdings[ticker]
            else:
                holdings[ticker] = Holding(ticker, remaining, current.cost_basis_per_share)
            cash += shares * price - cost

    return Portfolio(holdings=list(holdings.values()), cash=round(cash, 2))


class Store:
    """Reads and writes the app's files.

    Attributes:
        portfolio_path: Holdings file, shared with the command line tool.
        etfs_path: ETF universe file.
        state_path: Settings, open session and history.
    """

    def __init__(self, portfolio_path: Path, etfs_path: Path, state_path: Path) -> None:
        self.portfolio_path = Path(portfolio_path)
        self.etfs_path = Path(etfs_path)
        self.state_path = Path(state_path)

    def load_state(self) -> dict[str, Any]:
        """Load the state file, filling in anything missing."""
        state: dict[str, Any] = {}
        if self.state_path.exists():
            state = json.loads(self.state_path.read_text())
        state["settings"] = {**DEFAULT_SETTINGS, **state.get("settings", {})}
        state.setdefault("history", [])
        state.setdefault("session", None)
        return state

    def save_state(self, state: dict[str, Any]) -> None:
        """Write the state file."""
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(self.state_path, json.dumps(state, indent=2))

    def load_etfs(self) -> list[str]:
        """Load the tickers the optimizer may choose from; missing file is empty."""
        if not self.etfs_path.exists():
            return []
        data = json.loads(self.etfs_path.read_text())
        tickers = data if isinstance(data, list) else data.get("etfs", [])
        return [str(t).strip().upper() for t in tickers if str(t).strip()]

    def save_etfs(self, tickers: list[str]) -> None:
        """Write the ETF list in the format the command line tool reads."""
        self.etfs_path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(self.etfs_path, json.dumps(tickers, indent=2) + "\n")

    def load_portfolio(self) -> Portfolio:
        """Load the holdings file; a missing file is an empty portfolio."""
        if not self.portfolio_path.exists():
            return Portfolio()
        return Portfolio.from_json(self.portfolio_path)

    def save_portfolio(self, portfolio: Portfolio) -> None:
        """Write the holdings file."""
        self.portfolio_path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(self.portfolio_path, json.dumps(portfolio.to_dict(), indent=2) + "\n")

    def record_session(
        self, state: dict[str, Any], today: date | None = None, keep_rest: bool = False
    ) -> dict[str, Any]:
        """Record the placed orders: update holdings and add them to the history.

        Args:
            state: Current state with an open session.
            today: Date to record; defaults to the current date.
            keep_rest: Keep the session open with the orders not yet placed,
                to place and record later (sell first, buy once it settles).
                Otherwise the session closes and they are recorded as skipped.

        Returns:
            The history entry that was added.

        Raises:
            ValueError: If there is no open session or a fill is invalid.
        """
        session = state.get("session")
        if session is None:
            raise ValueError("There is no open session to record.")

        orders = session["orders"]
        rest = [o for o in orders if not o.get("placed")]
        if keep_rest and not rest:
            keep_rest = False
        if keep_rest and len(rest) == len(orders):
            raise ValueError("Tick the orders you placed first; nothing would be recorded.")
        before = self.load_portfolio()
        after = apply_fills(before, orders)

        summary = session["result"]["summary"]
        placed = [o for o in orders if o.get("placed")]
        entry = {
            "date": (today or datetime.now().date()).isoformat(),
            "plan": session.get("plan"),
            "optimizer": session["optimizer"],
            "verdict": session["verdict"],
            "portfolio_value": summary["portfolio_value"],
            "drift": summary["drift"],
            "reasons": summary.get("rebalance_reasons", []),
            "placed": [
                {
                    "ticker": o["ticker"],
                    "action": o["action"],
                    "shares": o["fill_shares"],
                    "price": o["fill_price"],
                }
                for o in placed
            ],
            "skipped": [] if keep_rest else [o["ticker"] for o in rest],
            "still_open": [o["ticker"] for o in rest] if keep_rest else [],
            "traded_value": sum(o["fill_shares"] * o["fill_price"] for o in placed),
            "cash_after": after.cash,
        }

        self.save_portfolio(after)
        state["history"].append(entry)
        state["session"] = {**session, "orders": rest, "recorded_part": entry["date"]} if keep_rest else None
        self.save_state(state)
        return entry

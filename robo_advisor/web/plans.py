"""Plans: the steps from research to orders, saved so any of them can resume.

A plan walks through six steps, each ended by the owner:

- research: Claude researches the trends and proposes core and tilt ideas.
- ideas: the owner selects ideas and writes feedback on them.
- etfs: Claude proposes ETFs for each selected idea, each with its reason,
  Polena adds fund facts, and the owner ticks ETFs and bounds each idea.
- parameters: the owner sets the allocation and the optimizer settings.
- allocation: the engine optimizes inside those limits.
- orders: the buy and sell list, ticked off at the broker and recorded.

Once there is an allocation, the owner can ask Claude to assess it against
everything behind it; the assessment is kept with the allocation it read.

Each plan has its own folder, ``plans/<id>/``: ``plan.json`` holds every
choice and result, and ``research/`` and ``etfs/`` hold what Claude read,
wrote and streamed, and ``review/`` the assessment of the allocation. Market data and the skill list are shared between plans
in ``cache.json`` and reused for ``CACHE_DAYS``.

Changing an earlier step moves the plan back to it. Later results stay on
disk and are reused when their inputs have not changed.
"""

import json
import math
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import pandas as pd
from fastapi import FastAPI, HTTPException

from robo_advisor.research import REGIME_TICKERS, THEMES, MarketData, detect_regime, scan_themes, score_candidates
from robo_advisor.research.agent import (
    ASSET_CLASSES,
    CONFIDENCE,
    DEFAULT_BUDGET_USD,
    ETF_SKILL,
    KINDS,
    MAX_BUDGET_USD,
    MODELS,
    REVIEW_SKILL,
    REVIEW_STEPS,
    SEVERITIES,
    SKILL,
    VERDICTS,
    Progress,
    ResearchFailed,
    build_command,
    find_report,
    list_skills,
    run_claude,
)
from robo_advisor.research.themes import all_tickers
from robo_advisor.web.store import SettingsError, Store, clean_tickers, validate_settings, write_atomic

CACHE_DAYS = 15
STEPS = ("research", "ideas", "etfs", "parameters", "allocation", "orders")
STATUSES = ("proposed", "selected", "rejected")
HORIZON = "the next twelve months"
DEFAULT_TILT_MAX = 0.05
MAX_TEXT = 2000
MAX_SKILLS = 10
SKILL_NAME = re.compile(r"^[A-Za-z0-9][\w.:-]{0,80}$")
PLAN_ID = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}(-\d+)?$")


# ---------- Time ----------


def now_stamp(now: datetime | None = None) -> str:
    """Current local time as an ISO string, to the second."""
    return (now or datetime.now()).isoformat(timespec="seconds")


def is_fresh(stamp: str | None, now: datetime | None = None, days: int = CACHE_DAYS) -> bool:
    """Whether something computed at ``stamp`` may still be reused."""
    if not stamp:
        return False
    return (now or datetime.now()) - datetime.fromisoformat(stamp) < timedelta(days=days)


def fresh_until(stamp: str | None, days: int = CACHE_DAYS) -> str | None:
    """When something computed at ``stamp`` stops being reused."""
    if not stamp:
        return None
    return (datetime.fromisoformat(stamp) + timedelta(days=days)).isoformat(timespec="seconds")


def step_index(step: str) -> int:
    """Position of a step; a finished plan is past the last one."""
    return len(STEPS) if step == "done" else STEPS.index(step)


# ---------- Files ----------


class Cache:
    """Market data, fund details, the skill list and run options shared by plans."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.path.exists():
            data = json.loads(self.path.read_text())
        data.setdefault("signals", {"regime": None, "themes": None})
        data.setdefault("etf_info", {})
        data.setdefault("skills_catalog", None)
        data.setdefault("agent_options", {})
        return data

    def save(self, data: dict[str, Any]) -> None:
        write_atomic(self.path, json.dumps(data, indent=2))


class PlanStore:
    """One folder per plan under ``root``."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def folder(self, plan_id: str) -> Path:
        if not PLAN_ID.match(plan_id):
            raise HTTPException(status_code=404, detail="There is no such plan.")
        return self.root / plan_id

    def new_id(self) -> str:
        base = datetime.now().strftime("%Y-%m-%d-%H%M%S")
        plan_id, n = base, 2
        while (self.root / plan_id).exists():
            plan_id = f"{base}-{n}"
            n += 1
        return plan_id

    def exists(self, plan_id: str) -> bool:
        return PLAN_ID.match(plan_id) is not None and (self.root / plan_id / "plan.json").is_file()

    def load(self, plan_id: str) -> dict[str, Any]:
        path = self.folder(plan_id) / "plan.json"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="There is no such plan.")
        return json.loads(path.read_text())

    def save(self, plan: dict[str, Any]) -> None:
        plan["updated"] = now_stamp()
        write_atomic(self.folder(plan["id"]) / "plan.json", json.dumps(plan, indent=2))

    def all(self) -> list[dict[str, Any]]:
        """Every plan, newest first."""
        if not self.root.is_dir():
            return []
        plans = []
        for path in sorted(self.root.glob("*/plan.json"), reverse=True):
            try:
                plans.append(json.loads(path.read_text()))
            except (OSError, json.JSONDecodeError):
                continue
        return plans


def new_plan(plan_id: str, settings: dict[str, Any]) -> dict[str, Any]:
    """An empty plan whose parameters start from the current settings."""
    stamp = now_stamp()
    return {
        "id": plan_id,
        "created": stamp,
        "updated": stamp,
        "step": "research",
        "runs": {"research": None, "etfs": None, "review": None},
        "summary": "",
        "ideas": [],
        "feedback": "",
        "etf_summary": "",
        "etfs": {},
        "etf_holdings": [],
        "etf_inputs": None,
        "parameters": {k: v for k, v in settings.items() if k != "sleeves"},
        "allocation": None,
        "review": None,
        "recorded": None,
    }


def summarize(plan: dict[str, Any]) -> dict[str, Any]:
    """What the list of plans shows."""
    selected = [i for i in plan["ideas"] if i["status"] == "selected"]
    return {
        "id": plan["id"],
        "created": plan["created"],
        "updated": plan["updated"],
        "step": plan["step"],
        "recorded": plan["recorded"],
        "ideas": len(plan["ideas"]),
        "selected": [i["title"] for i in selected],
        "verdict": (plan.get("allocation") or {}).get("verdict"),
    }


# ---------- Ideas ----------


def _text(raw: Any, limit: int) -> str:
    return str(raw or "").strip()[:limit]


def _sources(raw: Any) -> list[dict[str, str]]:
    sources = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url", "")).strip()
        if url.startswith(("https://", "http://")) and len(url) <= 500:
            title = " ".join(str(item.get("title") or url).split())[:300]
            sources.append({"title": title, "url": url})
    return sources[:8]


def _tickers(raw: Any) -> list[str]:
    """Tickers that look valid; the rest are dropped, not refused."""
    kept = []
    for item in raw or []:
        try:
            kept += clean_tickers([item], "Ticker")
        except SettingsError:
            continue
    return list(dict.fromkeys(kept))


def parse_ideas(output: dict[str, Any], previous: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ideas from Claude's answer.

    An idea with the same title as one of ``previous`` keeps the owner's
    decision, note and bounds; Claude revising a list does not undo them.
    """
    earlier = {i["title"].casefold(): i for i in previous}
    ideas = []
    for item in output.get("ideas") or []:
        title = " ".join(str(item.get("title", "")).split())[:80]
        if not title or title.casefold() in {i["title"].casefold() for i in ideas}:
            continue
        kind = item.get("kind") if item.get("kind") in KINDS else "tilt"
        suggested = item.get("max_weight")
        if kind == "core":
            maximum = 1.0
        elif isinstance(suggested, (int, float)) and 0 < suggested <= 1:
            maximum = float(suggested)
        else:
            maximum = DEFAULT_TILT_MAX
        idea = {
            "id": uuid.uuid4().hex[:10],
            "title": title,
            "kind": kind,
            "thesis": _text(item.get("thesis"), 1200),
            "hints": _tickers(item.get("tickers")),
            "risks": _text(item.get("risks"), 1200),
            "confidence": item.get("confidence") if item.get("confidence") in CONFIDENCE else None,
            "sources": _sources(item.get("sources")),
            "status": "proposed",
            "feedback": "",
            "min": 0.0,
            "max": maximum,
        }
        before = earlier.get(title.casefold())
        if before:
            idea.update({k: before[k] for k in ("id", "status", "feedback", "min", "max") if k in before})
        ideas.append(idea)
    return ideas


def selected(plan: dict[str, Any]) -> list[dict[str, Any]]:
    return [i for i in plan["ideas"] if i["status"] == "selected"]


def etf_inputs(plan: dict[str, Any]) -> str:
    """What the ETF step depends on; when it is unchanged the ETFs are reused."""
    return json.dumps(
        {"ideas": [[i["id"], i["title"], i["feedback"]] for i in selected(plan)], "feedback": plan["feedback"]}
    )


def parse_etfs(output: dict[str, Any], plan: dict[str, Any]) -> tuple[dict[str, list[dict]], dict[str, str]]:
    """ETFs per idea from Claude's answer, and Claude's note per idea.

    Every proposed ETF starts ticked: it is a candidate the optimizer may
    hold, and it decides how much of each. An ETF the owner ticked or
    unticked in an earlier round keeps that choice; an earlier default does not.
    """
    ids = {i["id"] for i in selected(plan)}
    earlier = {
        (idea_id, e["ticker"]): e["chosen"]
        for idea_id, etfs in plan["etfs"].items()
        for e in etfs
        if e.get("decided")
    }
    proposals: dict[str, list[dict]] = {}
    notes: dict[str, str] = {}
    for item in output.get("ideas") or []:
        idea_id = str(item.get("id", ""))
        if idea_id not in ids:
            continue
        etfs = []
        for raw in item.get("etfs") or []:
            tickers = _tickers([raw.get("ticker")])
            if not tickers or tickers[0] in {e["ticker"] for e in etfs}:
                continue
            ticker = tickers[0]
            role = raw.get("role") if raw.get("role") in ("primary", "alternative") else "alternative"
            etfs.append({
                "ticker": ticker,
                "name": _text(raw.get("name"), 120),
                "asset_class": raw.get("asset_class") if raw.get("asset_class") in ASSET_CLASSES else None,
                "why": _text(raw.get("why"), 800),
                "role": role,
                "chosen": earlier.get((idea_id, ticker), True),
                "decided": (idea_id, ticker) in earlier,
                "facts": None,
            })
        proposals[idea_id] = etfs
        if item.get("note"):
            notes[idea_id] = _text(item["note"], 800)
    return proposals, notes


def parse_holdings(output: dict[str, Any], plan: dict[str, Any], held: list[str]) -> list[dict[str, str]]:
    """Claude's word on each holding: the idea it was proposed in ("" for none) and why."""
    ids = {i["id"] for i in selected(plan)}
    placed: dict[str, dict[str, str]] = {}
    for raw in output.get("holdings") or []:
        if not isinstance(raw, dict):
            continue
        tickers = _tickers([raw.get("ticker")])
        if not tickers or tickers[0] not in held or tickers[0] in placed:
            continue
        idea = str(raw.get("idea") or "")
        placed[tickers[0]] = {"ticker": tickers[0], "idea": idea if idea in ids else "", "note": _text(raw.get("note"), 400)}
    return [placed[t] for t in held if t in placed]


def holdings_brief(portfolio: Any, market: MarketData) -> dict[str, Any]:
    """The tickers held with their weights, for Claude: fractions only, never amounts."""
    tickers = [h.ticker for h in portfolio.holdings]
    try:
        prices = market.prices(tickers, 1) if tickers else pd.DataFrame()
        values = {h.ticker: h.shares * float(prices[h.ticker].dropna().iloc[-1]) for h in portfolio.holdings}
        total = sum(values.values()) + portfolio.cash
        if total <= 0:
            raise ValueError("empty portfolio")
    except Exception:  # weights help Claude, they are not required
        return {"held": [{"ticker": t, "weight": None} for t in tickers], "cash": None}
    held = sorted(values.items(), key=lambda item: -item[1])
    return {"held": [{"ticker": t, "weight": round(v / total, 4)} for t, v in held], "cash": round(portfolio.cash / total, 4)}


# ---------- From choices to sleeves ----------

TWIN_FLOOR = 0.9  # pairs this correlated are kept, so a later cut-off can use them


def twin_pairs(plan: dict[str, Any], prices: pd.DataFrame) -> dict[tuple[str, str], list[dict]]:
    """For each ETF of an idea, the other ETFs of that idea that move almost alike.

    Uses up to three years of daily returns. Returns {(idea id, ticker):
    [{"ticker", "correlation"}]}, highest correlation first.
    """
    returns = prices.pct_change(fill_method=None).tail(756)
    found: dict[tuple[str, str], list[dict]] = {}
    for idea_id, etfs in plan["etfs"].items():
        tickers = [e["ticker"] for e in etfs if e["ticker"] in returns.columns]
        for i, a in enumerate(tickers):
            for b in tickers[i + 1:]:
                pair = returns[[a, b]].dropna()
                if len(pair) < 60:
                    continue
                value = float(pair[a].corr(pair[b]))
                if math.isfinite(value) and value >= TWIN_FLOOR:
                    found.setdefault((idea_id, a), []).append({"ticker": b, "correlation": round(value, 3)})
                    found.setdefault((idea_id, b), []).append({"ticker": a, "correlation": round(value, 3)})
    for twins in found.values():
        twins.sort(key=lambda t: -t["correlation"])
    return found


def held_twins(plan: dict[str, Any], prices: pd.DataFrame, held: list[str]) -> dict[str, list[dict]]:
    """For each proposed ETF, the holdings outside the proposals that move almost alike.

    Returns {ticker: [{"ticker", "correlation"}]}, highest correlation first.
    """
    returns = prices.pct_change(fill_method=None).tail(756)
    proposed = dict.fromkeys(e["ticker"] for etfs in plan["etfs"].values() for e in etfs)
    outside = [t for t in held if t not in proposed and t in returns.columns]
    found: dict[str, list[dict]] = {}
    for ticker in proposed:
        if ticker not in returns.columns:
            continue
        for owned in outside:
            pair = returns[[ticker, owned]].dropna()
            if len(pair) < 60:
                continue
            value = float(pair[ticker].corr(pair[owned]))
            if math.isfinite(value) and value >= TWIN_FLOOR:
                found.setdefault(ticker, []).append({"ticker": owned, "correlation": round(value, 3)})
    for twins in found.values():
        twins.sort(key=lambda t: -t["correlation"])
    return found


def usable(chosen: list[dict[str, Any]], cut_off: float) -> tuple[list[str], list[tuple[str, str, float]]]:
    """The ticked ETFs left once near-duplicates count as one, and the pairs that collapsed.

    The optimizer keeps one ETF of each near-duplicate pair; which one depends
    on holdings and costs, so this only counts them.
    """
    kept: list[str] = []
    merged: list[tuple[str, str, float]] = []
    for etf in chosen:
        twins = {t["ticker"]: t["correlation"] for t in (etf.get("facts") or {}).get("twins", [])}
        twin = next((k for k in kept if twins.get(k, 0) > cut_off), None)
        if twin:
            merged.append((twin, etf["ticker"], twins[twin]))
        else:
            kept.append(etf["ticker"])
    return kept, merged


def _unique(name: str, taken: set[str]) -> str:
    candidate, n = name, 2
    while candidate in taken:
        candidate = f"{name} ({n})"
        n += 1
    taken.add(candidate)
    return candidate


def build_sleeves(plan: dict[str, Any], parameters: dict[str, Any]) -> dict[str, Any]:
    """The sleeves, ETF list and asset classes the plan's choices imply.

    Returns:
        Dictionary with ``sleeves`` (one per selected idea with ETFs ticked),
        ``tickers``, ``classes`` (asset class per ETF, from Claude),
        ``problems`` that block the optimization and ``warnings`` that do not.
    """
    cap = parameters["max_position_weight"]
    cut_off = parameters["max_correlation"]
    sleeves, problems, warnings = [], [], []
    taken: set[str] = set()
    classes: dict[str, str] = {}
    effective: dict[str, list[str]] = {}
    for idea in selected(plan):
        chosen = [e for e in plan["etfs"].get(idea["id"], []) if e["chosen"]]
        if not chosen:
            warnings.append(f"{idea['title']} has no ETF ticked, so it is left out.")
            continue
        for etf in chosen:
            if etf["asset_class"]:
                classes.setdefault(etf["ticker"], etf["asset_class"])
            facts = etf.get("facts") or {}
            days = facts.get("history_days")
            if days is not None and 0 < days < parameters["min_history_days"]:
                warnings.append(
                    f"{etf['ticker']} has {days} days of history, fewer than the "
                    f"{parameters['min_history_days']} the optimizer needs, so it will be left out."
                )
        name = _unique(idea["title"], taken)
        sleeve = {"name": name, "tickers": [e["ticker"] for e in chosen], "min": idea["min"], "max": idea["max"]}
        sleeves.append(sleeve)
        kept, merged = usable(chosen, cut_off)
        effective[name] = kept
        for first, second, value in merged:
            warnings.append(
                f"In {name}, {second} moves almost exactly like {first} ({value:.2f}), "
                "so the optimizer keeps only one of the two."
            )
        if idea["kind"] == "core" and len(kept) == 1:
            warnings.append(
                f"{name} has one usable ETF, so the optimizer can only size it, not spread risk inside it. "
                "Tick ETFs with different exposures."
            )
        reach = len(kept) * cap
        if sleeve["min"] > reach + 1e-9:
            problems.append(
                f"{name} needs at least {sleeve['min']:.0%} but its {len(kept)} usable ETF(s), "
                f"each capped at {cap:.0%}, can hold {reach:.0%}. Tick more ETFs, lower its minimum "
                "or raise the largest position."
            )
    if not sleeves:
        problems.append("No ETF is ticked yet. Tick at least one ETF in the ETFs step.")
    floors = sum(s["min"] for s in sleeves)
    if floors > 1 + 1e-9:
        problems.append(f"The ideas' minimums add up to {floors:.0%}, more than the whole portfolio.")
    tickers = list(dict.fromkeys(t for s in sleeves for t in s["tickers"]))

    by_class: dict[str, list[str]] = {}
    for ticker in dict.fromkeys(t for kept in effective.values() for t in kept):
        by_class.setdefault(classes.get(ticker, "unknown"), []).append(ticker)
    for name, target in parameters["allocation"].items():
        if target <= 0:
            continue
        held = by_class.get(name, [])
        if not held:
            problems.append(
                f"The target puts {target:.0%} in {name.replace('_', ' ')}, but no ticked ETF is "
                f"{name.replace('_', ' ')}. Tick one, or change the target allocation."
            )
        elif len(held) * cap < target - parameters["allocation_tolerance"] - 1e-9:
            problems.append(
                f"{target:.0%} in {name.replace('_', ' ')} needs more than {len(held)} usable ETF(s) capped at "
                f"{cap:.0%} each. Tick more {name.replace('_', ' ')} ETFs with different exposures, "
                "or raise the largest position."
            )
        else:
            # Each idea's ceiling limits what its ETFs of this class can hold together.
            parts = [
                (s, min(s["max"], cap * sum(1 for t in effective[s["name"]] if classes.get(t) == name)))
                for s in sleeves
                if any(classes.get(t) == name for t in effective[s["name"]])
            ]
            room = sum(r for _, r in parts)
            low = target - parameters["allocation_tolerance"]
            if room < low - 1e-9:
                limits = ", ".join(f"{s['name']} at most {s['max']:.0%}" for s, _ in parts)
                problems.append(
                    f"{name.replace('_', ' ').capitalize()} needs at least {low:.0%}, but the ideas holding "
                    f"it allow {room:.0%} ({limits}). Raise their limits in the ETFs step."
                )
    missing = [t for t in parameters["required_tickers"] if t not in tickers]
    if missing:
        warnings.append(f"Must hold lists {', '.join(missing)}, which no idea includes; it is ignored.")
    return {"sleeves": sleeves, "tickers": tickers, "classes": classes, "problems": problems, "warnings": warnings}


# ---------- What Claude is told ----------


def read_options(raw: dict[str, Any], saved: dict[str, Any]) -> dict[str, Any]:
    """Check the options for a Claude run; anything not sent keeps its saved value.

    Raises:
        SettingsError: With a message the owner can act on.
    """
    options = {"model": "", "budget": DEFAULT_BUDGET_USD, "focus": "", "skills": [], **saved}
    for key in ("model", "budget", "focus", "skills"):
        if key in raw:
            options[key] = raw[key]
    if options["model"] not in MODELS:
        raise SettingsError(f"Unknown model: {options['model']}.")
    try:
        options["budget"] = float(options["budget"])
    except (TypeError, ValueError) as error:
        raise SettingsError("The spending cap is not a number.") from error
    if not 0.5 <= options["budget"] <= MAX_BUDGET_USD:
        raise SettingsError(f"The spending cap must be between $0.50 and ${MAX_BUDGET_USD:.0f}.")
    options["focus"] = _text(options["focus"], 1000)
    skills = options["skills"] or []
    if isinstance(skills, str):
        skills = skills.split(",")
    if not isinstance(skills, list):
        raise SettingsError("Skills must be a list of names.")
    names = list(dict.fromkeys(str(s).strip() for s in skills if str(s).strip()))
    bad = [n for n in names if not SKILL_NAME.match(n)]
    if bad:
        raise SettingsError(f"{bad[0]} is not a skill name.")
    if len(names) > MAX_SKILLS:
        raise SettingsError(f"Pick at most {MAX_SKILLS} skills.")
    options["skills"] = names
    return options


def signals_brief(signals: dict[str, Any]) -> dict[str, Any]:
    """Polena's regime and theme scan, as Claude is told them."""
    regime = (signals.get("regime") or {}).get("result")
    themes = (signals.get("themes") or {}).get("rows") or []
    return {
        "regime": regime and {
            k: regime.get(k)
            for k in ("regime", "summary", "posture", "themes", "components", "stock_bond_correlation", "as_of")
        },
        "themes": [
            {k: row.get(k) for k in ("key", "name", "proxy", "asset_class", "returns", "stage", "distance_200")}
            for row in themes
        ],
    }


def research_context(
    plan: dict[str, Any], signals: dict[str, Any], held: list[str], options: dict[str, Any], revise: bool
) -> dict[str, Any]:
    """What the ideas skill is told. Holdings go as tickers only, without amounts."""
    context = {
        "as_of": datetime.now().date().isoformat(),
        "horizon": HORIZON,
        "focus": options["focus"],
        "portfolio": {"target_allocation": plan["parameters"]["allocation"], "held": held},
        "signals": signals_brief(signals),
        "themes_catalog": [
            {"key": t.key, "name": t.name, "asset_class": t.asset_class, "etfs": list(t.etfs)} for t in THEMES
        ],
        "skills": options["skills"],
        "previous": None,
    }
    if revise:
        context["previous"] = {
            "summary": plan["summary"],
            "feedback": plan["feedback"],
            "ideas": [
                {k: i[k] for k in ("title", "kind", "status", "feedback", "thesis", "hints")} for i in plan["ideas"]
            ],
        }
    return context


def etf_context(plan: dict[str, Any], holdings: dict[str, Any]) -> dict[str, Any]:
    """What the ETF skill is told; ``holdings`` comes from ``holdings_brief``."""
    parameters = plan["parameters"]
    return {
        "as_of": datetime.now().date().isoformat(),
        "research_summary": plan["summary"],
        "ideas": [
            {k: i[k] for k in ("id", "title", "kind", "thesis", "risks", "hints", "feedback")} for i in selected(plan)
        ],
        "feedback": plan["feedback"],
        "portfolio": {
            "target_allocation": parameters["allocation"],
            "held": holdings["held"],
            "cash": holdings["cash"],
            "max_position_weight": parameters["max_position_weight"],
        },
        "previous": {
            idea_id: [{"ticker": e["ticker"], "chosen": e["chosen"]} for e in etfs]
            for idea_id, etfs in plan["etfs"].items()
        } or None,
    }


# ---------- Review ----------


def allocation_key(allocation: dict[str, Any] | None) -> str | None:
    """What tells one allocation from the next; older ones have only their time."""
    return allocation and (allocation.get("id") or allocation["created"])


def size_band(value: float | None) -> str:
    """The portfolio's size as a band: Claude is never told the amount."""
    if not value:
        return "unknown"
    for limit, label in ((25_000, "under $25k"), (100_000, "$25k to $100k"), (500_000, "$100k to $500k")):
        if value < limit:
            return label
    return "$500k or more"


def review_context(plan: dict[str, Any], signals: dict[str, Any]) -> dict[str, Any]:
    """What the review skill is told: the whole plan, with amounts turned into fractions of the portfolio."""
    allocation = plan["allocation"]
    result = allocation["result"]
    summary = result["summary"]
    value = summary.get("portfolio_value") or 0

    def share(amount: float | None) -> float | None:
        return amount / value if value and amount is not None else None

    ideas = selected(plan)
    return {
        "as_of": datetime.now().date().isoformat(),
        "allocation_made": allocation["created"],
        "allocation_id": allocation_key(allocation),
        "portfolio_size": size_band(value),
        "research": {
            "summary": plan["summary"],
            "feedback": plan["feedback"],
            "signals": signals_brief(signals),
            "ideas": [
                {k: i.get(k) for k in ("id", "title", "kind", "thesis", "risks", "confidence", "feedback", "min", "max")}
                for i in ideas
            ],
        },
        "etfs": {
            "summary": plan["etf_summary"],
            "ideas": {
                i["id"]: {
                    "note": i.get("etf_note", ""),
                    "etfs": [
                        {
                            **{k: e.get(k) for k in ("ticker", "name", "asset_class", "role", "why", "chosen")},
                            "facts": e.get("facts") and {
                                k: e["facts"].get(k) for k in (
                                    "expense_ratio", "history_years", "volatility", "return_1y",
                                    "correlation_core", "flags", "twins",
                                )
                            },
                        }
                        for e in plan["etfs"].get(i["id"], [])
                    ],
                }
                for i in ideas
            },
        },
        "parameters": {k: v for k, v in plan["parameters"].items() if k not in ("min_trade_value", "commission_per_trade")},
        "allocation": {
            "optimizer": allocation["optimizer"],
            "verdict": allocation["verdict"],
            "summary": {
                **{k: summary.get(k) for k in (
                    "drift", "rebalance_threshold", "idle_cash_weight", "cash_threshold", "should_rebalance",
                    "rebalance_reasons", "current_expense_ratio", "projected_expense_ratio",
                )},
                "transaction_cost": share(summary.get("total_transaction_cost")),
                "cash_left": share(summary.get("residual_cash")),
                "realized_gains": share(summary.get("realized_gains")),
                "estimated_tax": share(summary.get("estimated_tax")),
            },
            "optimization": result["optimization"],
            "by_class": {
                "current": result["allocation"]["current_by_class"],
                "target": result["allocation"]["target_by_class"],
            },
            "sleeves": result["allocation"]["sleeves"],
            "weights": result["weights"],
            "names": {t: e.get("name") for t, e in (result.get("etfs") or {}).items()},
            "trades": [
                {"ticker": t["ticker"], "action": t["action"],
                 "weight_change": share(t["value"] if t["action"] == "BUY" else -t["value"])}
                for t in result["trades"]
            ],
            "metrics": result["metrics"],
            "backtest": result.get("backtest"),
            "data": result.get("data"),
            "warnings": allocation.get("warnings", []),
        },
    }


def parse_review(output: dict[str, Any], allocation_id: str) -> dict[str, Any]:
    """Claude's assessment, checked and trimmed."""
    concerns = []
    for raw in output.get("concerns") or []:
        if not isinstance(raw, dict) or not _text(raw.get("title"), 120):
            continue
        concerns.append({
            "title": _text(raw.get("title"), 120),
            "detail": _text(raw.get("detail"), 1000),
            "suggestion": _text(raw.get("suggestion"), 600),
            "severity": raw.get("severity") if raw.get("severity") in SEVERITIES else "medium",
            "step": raw.get("step") if raw.get("step") in REVIEW_STEPS else "none",
        })
    order = {s: n for n, s in enumerate(reversed(SEVERITIES))}
    concerns.sort(key=lambda c: order[c["severity"]])  # stable: Claude's order within a severity
    verdict = output.get("verdict")
    return {
        "allocation": allocation_id,
        "made": now_stamp(),
        "verdict": verdict if verdict in VERDICTS else "adjust",
        "summary": _text(output.get("summary"), 1500),
        "strengths": [_text(t, 400) for t in (output.get("strengths") or [])[:6] if _text(t, 400)],
        "concerns": concerns[:8],
    }


# ---------- Routes ----------


def add_plan_routes(
    app: FastAPI,
    store: Store,
    plans: PlanStore,
    cache: Cache,
    lock: threading.Lock,
    market_factory: Callable[[], MarketData],
    claude: list[str],
    start_optimization: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], None],
    snapshot: Callable[[str | None], dict[str, Any]],
) -> tuple[Callable[[str | None], dict[str, Any] | None], Callable[[], dict[str, Any]]]:
    """Register the plan API on ``app``.

    Args:
        app: The FastAPI app.
        store: Settings, portfolio and the open session.
        plans: Plan folders.
        cache: Market data and options shared between plans.
        lock: Lock shared with the rest of the app for file writes.
        market_factory: Market data source; replaceable in tests.
        claude: The Claude Code command, e.g. ``["claude"]``.
        start_optimization: Starts the engine for a plan with its settings
            and sleeves; called with the lock held.
        snapshot: The app's full state for a plan, for responses.

    Returns:
        Functions giving the state of one plan and of the Claude runner.
    """
    job: dict[str, Any] = {"status": "idle", "plan": None, "kind": None, "started": None, "stage": "", "error": None}
    live: dict[str, Any] = {"progress": None, "stop": None, "process": None}

    def held_tickers() -> list[str]:
        return [h.ticker for h in store.load_portfolio().holdings]

    def plan_state(plan_id: str | None) -> dict[str, Any] | None:
        if not plan_id or not plans.exists(plan_id):
            return None
        plan = plans.load(plan_id)
        runs = {"review": None}
        for kind, run in plan["runs"].items():
            runs[kind] = run and {**run, "fresh": run["status"] == "done" and is_fresh(run["finished"]),
                                  "fresh_until": fresh_until(run["finished"])}
        return {
            **plan,
            "runs": runs,
            "folder": str(plans.folder(plan_id)),
            "build": build_sleeves(plan, plan["parameters"]),
            "etfs_stale": bool(plan["runs"]["etfs"]) and plan["etf_inputs"] != etf_inputs(plan),
            "signals": cache.load()["signals"],
            "review": plan.get("review"),
            "etf_holdings": plan.get("etf_holdings", []),
            "review_stale": bool(plan.get("review")) and plan["review"]["allocation"] != allocation_key(plan["allocation"]),
        }

    def agent_state() -> dict[str, Any]:
        data = cache.load()
        progress = live["progress"]
        running = job["status"] == "running"
        return {
            "available": shutil.which(claude[0]) is not None,
            "command": " ".join(claude),
            "options": read_options({}, data["agent_options"]),
            "models": list(MODELS),
            "catalog": data["skills_catalog"],
            "cache_days": CACHE_DAYS,
            "job": {
                **job,
                **(progress.snapshot() if progress and running else {}),
                "elapsed": time.time() - job["started"] if job["started"] and running else None,
            },
        }

    def edit(plan_id: str, change: Callable[[dict[str, Any]], None], back_to: str | None = None) -> dict[str, Any]:
        """Change a plan under the lock; an edit to an earlier step moves the plan back to it."""
        with lock:
            if job["status"] == "running" and job["plan"] == plan_id:
                raise HTTPException(status_code=409, detail="Claude is working on this plan. Wait for it or stop it.")
            plan = plans.load(plan_id)
            try:
                change(plan)
            except SettingsError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            if back_to and plan["step"] != "done" and step_index(plan["step"]) > step_index(back_to):
                plan["step"] = back_to
            plans.save(plan)
        return snapshot(plan_id)

    # ----- Claude runs -----

    def signals_for(market: MarketData) -> dict[str, Any]:
        """Polena's regime and theme scan, reused for CACHE_DAYS."""
        data = cache.load()
        regime, themes = data["signals"]["regime"], data["signals"]["themes"]
        now = datetime.now()
        if not regime or not is_fresh(regime["computed_at"], now):
            job["stage"] = "Reading the macro regime from nine ETFs"
            prices = market.prices(REGIME_TICKERS, 3)
            if prices.empty:
                raise RuntimeError("No prices came back for the regime ETFs. Check the connection.")
            regime = {"computed_at": now_stamp(now), "result": detect_regime(prices)}
        if not themes or not is_fresh(themes["computed_at"], now):
            job["stage"] = f"Scanning {len(THEMES)} themes"
            prices = market.prices(all_tickers(), 2)
            if prices.empty:
                raise RuntimeError("No prices came back for the theme ETFs. Check the connection.")
            themes = {"computed_at": now_stamp(now), "rows": scan_themes(prices)}
        with lock:
            data = cache.load()
            data["signals"] = {"regime": regime, "themes": themes}
            cache.save(data)
        return data["signals"]

    def add_facts(plan_id: str, market: MarketData) -> str | None:
        """Fund facts for every proposed ETF, from the market; a note if they failed."""
        plan = plans.load(plan_id)
        tickers = list(dict.fromkeys(e["ticker"] for etfs in plan["etfs"].values() for e in etfs))
        if not tickers:
            return None
        cores = [i["id"] for i in selected(plan) if i["kind"] == "core"]
        core = [e["ticker"] for i in cores for e in plan["etfs"].get(i, []) if e["role"] == "primary"] or ["SPY"]
        try:
            data = cache.load()
            now = datetime.now()
            info = {}
            job["stage"] = f"Checking fund details for {len(tickers)} ETFs"
            for ticker in tickers:
                cached = data["etf_info"].get(ticker)
                if cached and is_fresh(cached.get("fetched_at"), now):
                    info[ticker] = cached
                else:
                    info[ticker] = data["etf_info"][ticker] = {**market.info(ticker), "fetched_at": now_stamp(now)}
            job["stage"] = "Fetching five years of prices"
            held = held_tickers()
            prices = market.prices(list(dict.fromkeys(tickers + core + ["SPY"] + held)), 5)
            rows = score_candidates(tickers, prices, info, core, plan["parameters"]["min_history_days"])
            pairs = twin_pairs(plan, prices)
            owned = held_twins(plan, prices, held)
        except Exception as error:  # facts are a help, not a requirement
            return f"Fund facts could not be fetched: {error}"
        by_ticker = {r["ticker"]: r for r in rows}
        with lock:
            fresh = cache.load()
            fresh["etf_info"].update(data["etf_info"])
            cache.save(fresh)
            plan = plans.load(plan_id)
            for etfs in plan["etfs"].values():
                for etf in etfs:
                    row = by_ticker.get(etf["ticker"])
                    if row:
                        etf["facts"] = {k: row[k] for k in (
                            "name", "expense_ratio", "total_assets", "dollar_volume", "history_days",
                            "history_years", "volatility", "return_1y", "correlation_core", "score", "flags",
                        )}
                        etf["name"] = etf["name"] or row.get("name") or ""
            for idea_id, etfs in plan["etfs"].items():
                for etf in etfs:
                    if etf.get("facts") is not None:
                        etf["facts"]["twins"] = pairs.get((idea_id, etf["ticker"]), [])
                        etf["facts"]["held_twins"] = owned.get(etf["ticker"], [])
            plans.save(plan)
        return None

    def work(plan_id: str, kind: str, options: dict[str, Any], folder: Path) -> None:
        progress: Progress = live["progress"]
        skill = {"research": SKILL, "etfs": ETF_SKILL, "review": REVIEW_SKILL}[kind]
        record: dict[str, Any] = {"id": uuid.uuid4().hex[:10], "started": now_stamp(), "finished": None, "status": "failed",
                                  "options": options, "folder": str(folder)}
        result: dict[str, Any] = {}
        note = None
        revise = False
        try:
            market = market_factory()
            if kind == "research":
                signals = signals_for(market)
                with lock:
                    plan = plans.load(plan_id)
                    revise = bool(plan["ideas"]) and options.get("revise", False)
                    context = research_context(plan, signals, held_tickers(), options, revise)
            elif kind == "etfs":
                job["stage"] = "Reading your holdings"
                holdings = holdings_brief(store.load_portfolio(), market)
                with lock:
                    plan = plans.load(plan_id)
                    context = etf_context(plan, holdings)
            else:
                with lock:
                    plan = plans.load(plan_id)
                    if not plan["allocation"]:
                        raise RuntimeError("The allocation was discarded before Claude could read it.")
                    context = review_context(plan, cache.load()["signals"])
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "context.json").write_text(json.dumps(context, indent=2))
            job["stage"] = "Claude is working"
            result = run_claude(
                build_command(claude, options["budget"], options["model"], skill), folder, progress,
                live["stop"], on_start=lambda process: live.update(process=process),
            )
            output = result["structured_output"]
            with lock:
                plan = plans.load(plan_id)
                if kind == "research":
                    plan["ideas"] = parse_ideas(output, plan["ideas"] if revise else [])
                    plan["summary"] = _text(output.get("summary"), 4000)
                elif kind == "review":
                    plan["review"] = parse_review(output, context["allocation_id"])
                else:
                    plan["etfs"], notes = parse_etfs(output, plan)
                    plan["etf_holdings"] = parse_holdings(output, plan, held_tickers())
                    for idea in plan["ideas"]:
                        idea["etf_note"] = notes.get(idea["id"], "")
                    plan["etf_summary"] = _text(output.get("summary"), 3000)
                    plan["etf_inputs"] = etf_inputs(plan)
                plans.save(plan)
            if kind == "etfs":
                note = add_facts(plan_id, market)
            record.update(status="done", note=note)
        except ResearchFailed as error:
            result = error.result
            record.update(status="stopped" if live["stop"].is_set() else "failed", error=str(error))
        except Exception as error:  # the owner needs the reason, whatever it is
            record.update(error=str(error) or type(error).__name__)
        report = find_report(folder, (result.get("structured_output") or {}).get("report")) if folder.exists() else None
        record.update(
            finished=now_stamp(),
            cost_usd=result.get("total_cost_usd"),
            duration_s=(result.get("duration_ms") or 0) / 1000 or None,
            report=str(report.relative_to(folder.resolve())) if report else None,
            **progress.snapshot(),
        )
        with lock:
            plan = plans.load(plan_id)
            plan["runs"][kind] = record
            if kind == "etfs" and record["status"] == "done" and plan["step"] == "ideas":
                plan["step"] = "etfs"
            plans.save(plan)
        # Only now: a page polling the job must find the result saved.
        live.update(process=None)
        done = record["status"] == "done"
        job.update(status="idle" if done else "failed", error=None if done else record.get("error"), stage="")

    def start(plan_id: str, kind: str, options: dict[str, Any]) -> None:
        """Start a Claude run; called with the lock held."""
        if job["status"] == "running":
            raise HTTPException(status_code=409, detail="Claude is already working. Wait for it or stop it.")
        if shutil.which(claude[0]) is None:
            raise HTTPException(
                status_code=422,
                detail=f"{claude[0]} was not found. Install Claude Code, or start Polena with --claude and its path.",
            )
        folder = plans.folder(plan_id) / kind
        if folder.exists():  # keep the previous round next to the new one
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            archive, n = folder.with_name(f"{kind}-{stamp}"), 2
            while archive.exists():
                archive, n = folder.with_name(f"{kind}-{stamp}-{n}"), n + 1
            folder.rename(archive)
        live.update(progress=Progress(), stop=threading.Event(), process=None)
        job.update(status="running", plan=plan_id, kind=kind, started=time.time(), stage="Starting", error=None)
        threading.Thread(target=work, args=(plan_id, kind, options, folder), daemon=True).start()

    # ----- Endpoints -----

    @app.post("/api/plans")
    def create_plan(raw: dict[str, Any] | None = None) -> dict[str, Any]:
        """A new plan; with ``reuse`` it starts from the latest research of the last 15 days."""
        raw = raw or {}
        with lock:
            plan = new_plan(plans.new_id(), store.load_state()["settings"])
            if raw.get("reuse"):
                source = next(
                    (p for p in plans.all() if p["runs"]["research"] and p["runs"]["research"]["status"] == "done"
                     and is_fresh(p["runs"]["research"]["finished"])),
                    None,
                )
                if source is None:
                    raise HTTPException(status_code=404, detail=f"No research from the last {CACHE_DAYS} days to start from.")
                plan["runs"]["research"] = {**source["runs"]["research"], "from_plan": source["id"]}
                plan["summary"] = source["summary"]
                plan["ideas"] = [
                    {**i, "status": "proposed", "feedback": ""} for i in source["ideas"]
                ]
                plan["step"] = "ideas"
            plans.folder(plan["id"]).mkdir(parents=True, exist_ok=True)
            plans.save(plan)
        return snapshot(plan["id"])

    @app.post("/api/plans/{plan_id}/research", status_code=202)
    def post_research(plan_id: str, raw: dict[str, Any] | None = None) -> dict[str, Any]:
        raw = raw or {}
        with lock:
            plan = plans.load(plan_id)
            if plan["step"] == "done":
                raise HTTPException(status_code=409, detail="This plan was recorded. Start a new plan.")
            data = cache.load()
            try:
                options = read_options(raw, data["agent_options"])
            except SettingsError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            data["agent_options"] = options
            cache.save(data)
            start(plan_id, "research", {**options, "revise": bool(raw.get("revise"))})
            plan["step"] = "ideas" if raw.get("revise") else "research"
            plans.save(plan)
        return snapshot(plan_id)

    @app.post("/api/plans/{plan_id}/etfs", status_code=202)
    def post_etfs(plan_id: str, raw: dict[str, Any] | None = None) -> dict[str, Any]:
        """Next from the ideas: ask Claude for ETFs unless nothing changed since it last answered."""
        raw = raw or {}
        with lock:
            plan = plans.load(plan_id)
            if not selected(plan):
                raise HTTPException(status_code=422, detail="Select at least one idea first.")
            run = plan["runs"]["etfs"]
            unchanged = run and run["status"] == "done" and plan["etf_inputs"] == etf_inputs(plan)
            if unchanged and not raw.get("refresh"):
                if step_index(plan["step"]) < step_index("etfs"):
                    plan["step"] = "etfs"
                    plans.save(plan)
                return snapshot(plan_id)
            try:
                options = read_options({k: raw[k] for k in ("model", "budget") if k in raw}, cache.load()["agent_options"])
            except SettingsError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            start(plan_id, "etfs", {**options, "skills": [], "focus": ""})
            # The ETFs step shows the run while it works.
            if step_index(plan["step"]) < step_index("etfs"):
                plan["step"] = "etfs"
                plans.save(plan)
        return snapshot(plan_id)

    @app.post("/api/plans/{plan_id}/review", status_code=202)
    def post_review(plan_id: str, raw: dict[str, Any] | None = None) -> dict[str, Any]:
        """Ask Claude to assess the plan's allocation; nothing in the plan changes."""
        raw = raw or {}
        with lock:
            plan = plans.load(plan_id)
            if not plan["allocation"] or plan["allocation"]["verdict"] == "none":
                raise HTTPException(status_code=409, detail="There is no allocation to assess. Optimize first.")
            try:
                options = read_options({k: raw[k] for k in ("model", "budget") if k in raw}, cache.load()["agent_options"])
            except SettingsError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            start(plan_id, "review", {**options, "skills": [], "focus": ""})
        return snapshot(plan_id)

    @app.delete("/api/plans/{plan_id}/run")
    def stop_run(plan_id: str) -> dict[str, Any]:
        if job["status"] != "running" or job["plan"] != plan_id:
            raise HTTPException(status_code=409, detail="Claude is not working on this plan.")
        live["stop"].set()
        process: subprocess.Popen | None = live["process"]
        if process and process.poll() is None:
            process.terminate()
        return snapshot(plan_id)

    @app.get("/api/plans/{plan_id}/report/{kind}")
    def get_report(plan_id: str, kind: str) -> dict[str, Any]:
        plan = plans.load(plan_id)
        run = plan["runs"].get(kind)
        if not run or not run.get("report"):
            raise HTTPException(status_code=404, detail="That report is not there.")
        folder = Path(run["folder"]).resolve()
        path = (folder / run["report"]).resolve()
        if not path.is_relative_to(folder) or not path.is_file():
            raise HTTPException(status_code=404, detail="The report file was moved or deleted.")
        return {"title": path.stem, "path": str(path), "markdown": path.read_text()}

    @app.post("/api/plans/{plan_id}/step")
    def post_step(plan_id: str, raw: dict[str, Any]) -> dict[str, Any]:
        """Move forward one step where nothing has to run: research to ideas, ETFs to parameters, allocation to orders."""
        target = raw.get("step")
        with lock:
            plan = plans.load(plan_id)
            moves = {"ideas": "research", "parameters": "etfs", "orders": "allocation"}
            if target not in moves or plan["step"] != moves[target]:
                raise HTTPException(status_code=409, detail="That step is not next.")
            if target == "ideas" and not plan["ideas"]:
                raise HTTPException(status_code=422, detail="There are no ideas yet. Run the research first.")
            if target == "parameters" and not build_sleeves(plan, plan["parameters"])["sleeves"]:
                raise HTTPException(status_code=422, detail="Tick at least one ETF first.")
            if target == "orders":
                session = store.load_state()["session"]
                if not session or session.get("plan") != plan_id:
                    raise HTTPException(status_code=422, detail="Optimize first; there is no order list for this plan.")
            plan["step"] = target
            plans.save(plan)
        return snapshot(plan_id)

    @app.patch("/api/plans/{plan_id}/ideas/{idea_id}")
    def patch_idea(plan_id: str, idea_id: str, raw: dict[str, Any]) -> dict[str, Any]:
        def change(plan: dict[str, Any]) -> None:
            idea = next((i for i in plan["ideas"] if i["id"] == idea_id), None)
            if idea is None:
                raise HTTPException(status_code=404, detail="That idea no longer exists.")
            if "status" in raw:
                if raw["status"] not in STATUSES:
                    raise SettingsError(f"Unknown decision: {raw['status']}.")
                idea["status"] = raw["status"]
            if "feedback" in raw:
                idea["feedback"] = _text(raw["feedback"], MAX_TEXT)
            for key in ("min", "max"):
                if key in raw:
                    try:
                        value = float(raw[key])
                    except (TypeError, ValueError) as error:
                        raise SettingsError(f"The {'minimum' if key == 'min' else 'maximum'} is not a number.") from error
                    if not 0 <= value <= 1:
                        raise SettingsError("Limits must be between 0% and 100%.")
                    idea[key] = value
            if idea["min"] > idea["max"]:
                raise SettingsError("The minimum cannot be above the maximum.")

        back = "etfs" if set(raw) <= {"min", "max"} else "ideas"
        return edit(plan_id, change, back)

    @app.put("/api/plans/{plan_id}/feedback")
    def put_feedback(plan_id: str, raw: dict[str, Any]) -> dict[str, Any]:
        def change(plan: dict[str, Any]) -> None:
            plan["feedback"] = _text(raw.get("feedback"), MAX_TEXT)

        return edit(plan_id, change, "ideas")

    @app.patch("/api/plans/{plan_id}/etfs/{idea_id}")
    def patch_etfs(plan_id: str, idea_id: str, raw: dict[str, Any]) -> dict[str, Any]:
        def change(plan: dict[str, Any]) -> None:
            etfs = plan["etfs"].get(idea_id)
            if etfs is None:
                raise HTTPException(status_code=404, detail="There are no ETFs for that idea.")
            chosen = set(clean_tickers(raw.get("chosen"), "Chosen ETFs"))
            unknown = chosen - {e["ticker"] for e in etfs}
            if unknown:
                raise SettingsError(f"{', '.join(sorted(unknown))} was not proposed for this idea.")
            for etf in etfs:
                ticked = etf["ticker"] in chosen
                if ticked != etf["chosen"]:
                    etf["decided"] = True  # the owner's own choice, kept when Claude is asked again
                etf["chosen"] = ticked

        return edit(plan_id, change, "etfs")

    @app.put("/api/plans/{plan_id}/parameters")
    def put_parameters(plan_id: str, raw: dict[str, Any]) -> dict[str, Any]:
        def change(plan: dict[str, Any]) -> None:
            plan["parameters"] = {
                k: v for k, v in validate_settings({**plan["parameters"], **raw, "sleeves": []}).items() if k != "sleeves"
            }

        return edit(plan_id, change, "parameters")

    @app.post("/api/plans/{plan_id}/optimize", status_code=202)
    def post_optimize(plan_id: str, raw: dict[str, Any] | None = None) -> dict[str, Any]:
        """Save the parameters and run the engine inside the plan's sleeves."""
        with lock:
            plan = plans.load(plan_id)
            if step_index(plan["step"]) < step_index("parameters"):
                raise HTTPException(status_code=409, detail="Finish the ETFs step first.")
            if plan["step"] == "done":
                raise HTTPException(status_code=409, detail="This plan was recorded. Start a new plan.")
            try:
                parameters = {
                    k: v for k, v in validate_settings({**plan["parameters"], **(raw or {}), "sleeves": []}).items()
                    if k != "sleeves"
                }
            except SettingsError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            built = build_sleeves(plan, parameters)
            if built["problems"]:
                raise HTTPException(status_code=422, detail=" ".join(built["problems"]))
            session = store.load_state()["session"]
            if session and session.get("plan") != plan_id:
                raise HTTPException(
                    status_code=409,
                    detail=f"A session from {session['created'][:10]} is still open. Record or discard it first.",
                )
            plan["parameters"] = parameters
            plan["step"] = "allocation"
            plan["allocation"] = None
            plans.save(plan)
            (plans.folder(plan_id) / "etfs.json").write_text(json.dumps(built["tickers"], indent=2) + "\n")
            start_optimization(plan, parameters, built)
        return snapshot(plan_id)

    @app.post("/api/research/skills")
    def post_skills(refresh: bool = False) -> dict[str, Any]:
        """The installed skills, read from Claude Code at no cost and kept for a day."""
        cached = cache.load()["skills_catalog"]
        if cached and not refresh and is_fresh(cached["fetched_at"], days=1):
            return snapshot(None)
        if shutil.which(claude[0]) is None:
            raise HTTPException(status_code=422, detail=f"{claude[0]} was not found.")
        try:
            catalog = list_skills(claude)
        except ResearchFailed as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        with lock:
            data = cache.load()
            data["skills_catalog"] = {"fetched_at": now_stamp(), **catalog}
            cache.save(data)
        return snapshot(None)

    return plan_state, agent_state

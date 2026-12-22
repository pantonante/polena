"""Plans: the steps from research to orders, saved so any of them can resume.

A plan walks through five steps, each ended by the owner:

- research: Claude researches the trends and proposes core and tilt ideas.
- ideas: the owner selects ideas and writes feedback on them.
- limits: the owner sets the limits Claude must keep: the target
  allocation, each idea's lowest and highest weight, the largest position,
  costs, tax and the rebalancing triggers.
- allocation: Claude builds the allocation inside those limits. It picks
  ETFs for each idea and the objective, runs the optimizer trial after
  trial through Polena's tools, raises concerns as it finds them and asks
  for limit changes it cannot make (see ``robo_advisor.web.build``). Polena
  runs the setup it settles on once more, with the backtest. The owner
  accepts or rejects each request, may veto an ETF, and builds again.
- orders: the buy and sell list, ticked off at the broker and recorded.

Each plan has its own folder, ``plans/<id>/``: ``plan.json`` holds every
choice and result, ``research/`` what Claude read, wrote and streamed for
the ideas, and ``build/`` the same for the allocation with every trial in
``build/trials/``. Market data and the skill list are shared between plans
in ``cache.json`` and reused for ``CACHE_DAYS``.

Changing the ideas moves the plan back to them. Changing a limit leaves the
plan where it is and marks its allocation as built under other limits.
"""

import json
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import pandas as pd
from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import JSONResponse, Response

from robo_advisor.research import REGIME_TICKERS, THEMES, MarketData, detect_regime, scan_themes
from robo_advisor.research.agent import (
    BUILD_SKILL,
    CONFIDENCE,
    DEFAULT_BUDGET_USD,
    KINDS,
    MAX_BUDGET_USD,
    MODELS,
    SKILL,
    Progress,
    ResearchFailed,
    build_command,
    find_report,
    list_skills,
    run_claude,
)
from robo_advisor.research.themes import all_tickers
from robo_advisor.research.lookthrough import Inside
from robo_advisor.web import track as records
from robo_advisor.web.build import (
    DECISIONS,
    LIMIT_KEYS,
    BuildRun,
    SetupError,
    apply_request,
    build_context,
    check_setup,
    handle_rpc,
    limit_problems,
    limits_key,
    parse_build,
    selected,
)
from robo_advisor.web.store import SettingsError, Store, clean_tickers, validate_settings, write_atomic

CACHE_DAYS = 15
STEPS = ("research", "ideas", "limits", "allocation", "orders")
# Steps of earlier versions, and where such a plan now stands.
OLD_STEPS = {"etfs": "limits", "parameters": "limits"}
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
        return migrate(json.loads(path.read_text()))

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
                plans.append(migrate(json.loads(path.read_text())))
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
        "runs": {"research": None, "build": None},
        "summary": "",
        "ideas": [],
        "feedback": "",
        "parameters": {k: v for k, v in settings.items() if k != "sleeves"},
        "vetoed": {},
        "facts": {},
        "build": None,
        "build_previous": None,
        "allocation": None,
        "recorded": None,
    }


def migrate(plan: dict[str, Any]) -> dict[str, Any]:
    """A plan saved by an earlier version, in today's shape."""
    plan["step"] = OLD_STEPS.get(plan["step"], plan["step"])
    plan["runs"].setdefault("build", None)
    for key, empty in (("vetoed", {}), ("facts", {}), ("build", None), ("build_previous", None)):
        plan.setdefault(key, empty)
    return plan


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
            "invalidation": _text(item.get("invalidation"), 400),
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


def holdings_brief(portfolio: Any, market: MarketData) -> dict[str, Any]:
    """The tickers held with their weights, for Claude: fractions only.

    ``value`` is the portfolio's value, for turning amounts into shares; it
    is never passed to Claude, which gets ``size``, a band.
    """
    tickers = [h.ticker for h in portfolio.holdings]
    try:
        prices = market.prices(tickers, 1) if tickers else pd.DataFrame()
        values = {h.ticker: h.shares * float(prices[h.ticker].dropna().iloc[-1]) for h in portfolio.holdings}
        total = sum(values.values()) + portfolio.cash
        if total <= 0:
            raise ValueError("empty portfolio")
    except Exception:  # weights help Claude, they are not required
        return {"held": [{"ticker": t, "weight": None} for t in tickers], "cash": None, "size": "unknown", "value": None}
    held = sorted(values.items(), key=lambda item: -item[1])
    return {
        "held": [{"ticker": t, "weight": round(v / total, 4)} for t, v in held],
        "cash": round(portfolio.cash / total, 4),
        "size": size_band(total),
        "value": total,
    }


def size_band(value: float | None) -> str:
    """The portfolio's size as a band: Claude is never told the amount."""
    if not value:
        return "unknown"
    for limit, label in ((25_000, "under $25k"), (100_000, "$25k to $100k"), (500_000, "$100k to $500k")):
        if value < limit:
            return label
    return "$500k or more"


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
    plan: dict[str, Any], signals: dict[str, Any], held: list[str], options: dict[str, Any], revise: bool,
    track_record: dict[str, Any] | None = None,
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
        "track_record": track_record,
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


# ---------- Routes ----------


def add_plan_routes(
    app: FastAPI,
    store: Store,
    plans: PlanStore,
    cache: Cache,
    lock: threading.Lock,
    market_factory: Callable[[], MarketData],
    claude: list[str],
    start_optimization: Callable[[dict[str, Any], dict[str, Any], dict[str, str], dict[Any, Any] | None], None],
    evaluate: Callable[[dict[str, Any], dict[str, str], Path, dict[Any, Any]], dict[str, Any]],
    snapshot: Callable[[str | None], dict[str, Any]],
    base_url: str,
    inside: Inside,
    track_path: Path,
    refresh_track: Callable[[], None],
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
        start_optimization: Starts the engine on a plan's final setup, with
            its settings (sleeves included), asset classes and the build's
            market data; called with the lock held.
        evaluate: Runs the engine once for a trial and returns its report,
            warnings and risk shares, without touching the session.
        snapshot: The app's full state for a plan, for responses.
        base_url: Where this app listens, for Claude to reach its tools.
        inside: What ETFs hold inside.
        track_path: The track record of past plans.
        refresh_track: Brings the track record up to date.

    Returns:
        Functions giving the state of one plan and of the Claude runner.
    """
    job: dict[str, Any] = {"status": "idle", "plan": None, "kind": None, "started": None, "stage": "", "error": None}
    live: dict[str, Any] = {"progress": None, "stop": None, "process": None, "build": None}

    def held_tickers() -> list[str]:
        return [h.ticker for h in store.load_portfolio().holdings]

    def plan_state(plan_id: str | None) -> dict[str, Any] | None:
        if not plan_id or not plans.exists(plan_id):
            return None
        plan = plans.load(plan_id)
        runs = {}
        for kind, run in plan["runs"].items():
            runs[kind] = run and {**run, "fresh": run["status"] == "done" and is_fresh(run["finished"]),
                                  "fresh_until": fresh_until(run["finished"])}
        build = plan["build"]
        return {
            **plan,
            "runs": runs,
            "folder": str(plans.folder(plan_id)),
            "check": limit_problems(plan),
            "build_stale": bool(build and build.get("status") == "done") and build.get("limits_key") != limits_key(plan),
            "signals": cache.load()["signals"],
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
            if plan["step"] == "done":
                raise HTTPException(status_code=409, detail="This plan was recorded. Start a new plan.")
            try:
                change(plan)
            except SettingsError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            if back_to and step_index(plan["step"]) > step_index(back_to):
                plan["step"] = back_to
            plans.save(plan)
        return snapshot(plan_id)

    # ----- Market data for Claude's runs -----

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

    def fund_info(tickers: list[str], market: MarketData) -> dict[str, dict[str, Any]]:
        """Fund details from the market, reused for CACHE_DAYS."""
        data = cache.load()
        now = datetime.now()
        info = {}
        for ticker in tickers:
            cached = data["etf_info"].get(ticker)
            if cached and is_fresh(cached.get("fetched_at"), now):
                info[ticker] = cached
            else:
                info[ticker] = {**market.info(ticker), "fetched_at": now_stamp(now)}
        with lock:
            fresh = cache.load()
            fresh["etf_info"].update(info)
            cache.save(fresh)
        return info

    # ----- Claude runs -----

    def new_build_run(plan_id: str, folder: Path) -> BuildRun:
        def load() -> dict[str, Any]:
            with lock:
                return plans.load(plan_id)

        def update(change: Callable[[dict[str, Any]], None]) -> None:
            with lock:
                plan = plans.load(plan_id)
                change(plan)
                plans.save(plan)

        return BuildRun(plan_id, folder, load, update, evaluate, market_factory, fund_info, held_tickers(), inside.get)

    def finish_build(plan_id: str, output: dict[str, Any], run: BuildRun) -> None:
        """Check Claude's setup against the limits, keep its account, and run it as the allocation."""
        with lock:
            plan = plans.load(plan_id)
            try:
                setup = check_setup(output.get("setup"), plan, backtest=True)
            except SetupError as error:
                raise RuntimeError("Claude's final setup does not keep your limits: " + " ".join(error.problems)) from error
        job["stage"] = "Checking fund facts"
        missing = [t for t in setup.tickers if t not in plan["facts"]]
        if missing:
            run.fund_facts({"tickers": missing})  # its failure is only a missing fact
        with lock:
            plan = plans.load(plan_id)
            plan["build"].update(parse_build(output, setup, held_tickers()), status="done", finished=now_stamp())
            plans.save(plan)
            run_final(plan, setup.settings, setup, run.memo)

    def run_final(plan: dict[str, Any], settings: dict[str, Any], setup: Any, memo: dict[Any, Any] | None) -> None:
        """Start the engine on the final setup; called with the lock held."""
        session = store.load_state()["session"]
        if session and session.get("plan") != plan["id"]:
            raise RuntimeError(f"A session from {session['created'][:10]} is still open. Record or discard it, then run the setup.")
        (plans.folder(plan["id"]) / "etfs.json").write_text(json.dumps(setup.tickers, indent=2) + "\n")
        plan["allocation"] = None
        plan["step"] = "allocation"
        plans.save(plan)
        sleeves = [{k: s[k] for k in ("name", "tickers", "min", "max")} for s in setup.sleeves]
        start_optimization(plan, {**settings, "sleeves": sleeves}, setup.classes, memo)

    def work(plan_id: str, kind: str, options: dict[str, Any], folder: Path) -> None:
        progress: Progress = live["progress"]
        record: dict[str, Any] = {"id": uuid.uuid4().hex[:10], "started": now_stamp(), "finished": None, "status": "failed",
                                  "options": options, "folder": str(folder)}
        result: dict[str, Any] = {}
        note = None
        revise = False
        mcp_url = None
        try:
            market = market_factory()
            if kind == "research":
                signals = signals_for(market)
                job["stage"] = "Measuring how past ideas did"
                try:
                    refresh_track()
                except Exception:  # the last measurement will do
                    pass
                with lock:
                    plan = plans.load(plan_id)
                    revise = bool(plan["ideas"]) and options.get("revise", False)
                    past = records.for_claude(records.load(track_path))
                    context = research_context(plan, signals, held_tickers(), options, revise, past)
            else:
                job["stage"] = "Reading your holdings"
                holdings = holdings_brief(store.load_portfolio(), market)
                with lock:
                    plan = plans.load(plan_id)
                    context = build_context(
                        plan, plan["build_previous"], holdings, signals_brief(cache.load()["signals"]), options.get("note", "")
                    )
                mcp_url = f"{base_url}/mcp/{live['build'].token}"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "context.json").write_text(json.dumps(context, indent=2))
            job["stage"] = "Claude is working"
            skill = SKILL if kind == "research" else BUILD_SKILL
            result = run_claude(
                build_command(claude, options["budget"], options["model"], skill, mcp_url), folder, progress,
                live["stop"], on_start=lambda process: live.update(process=process),
            )
            output = result["structured_output"]
            if kind == "research":
                with lock:
                    plan = plans.load(plan_id)
                    plan["ideas"] = parse_ideas(output, plan["ideas"] if revise else [])
                    plan["summary"] = _text(output.get("summary"), 4000)
                    plans.save(plan)
                    past = records.load(track_path)
                    if records.apply_checks(past, output.get("checks"), datetime.now().date().isoformat()):
                        records.save(track_path, past)
            else:
                job["stage"] = "Running Claude's setup with the backtest"
                finish_build(plan_id, output, live["build"])
            record.update(status="done", note=note)
        except ResearchFailed as error:
            result = error.result
            record.update(status="stopped" if live["stop"].is_set() else "failed", error=str(error))
        except Exception as error:  # the owner needs the reason, whatever it is
            record.update(error=str(error) or (error.detail if isinstance(error, HTTPException) else type(error).__name__))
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
            if kind == "build" and plan["build"] and plan["build"].get("status") == "running":
                plan["build"]["status"] = record["status"]
            plans.save(plan)
        # Only now: a page polling the job must find the result saved.
        live.update(process=None, build=None)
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
        live.update(progress=Progress(), stop=threading.Event(), process=None,
                    build=new_build_run(plan_id, folder) if kind == "build" else None)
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
                    {**i, "status": "proposed", "feedback": ""} for i in source["ideas"] if not i.get("from_build")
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

    @app.post("/api/plans/{plan_id}/build", status_code=202)
    def post_build(plan_id: str, raw: dict[str, Any] | None = None) -> dict[str, Any]:
        """Ask Claude to build the allocation inside the plan's limits, continuing from its last build."""
        raw = raw or {}
        with lock:
            plan = plans.load(plan_id)
            if plan["step"] == "done":
                raise HTTPException(status_code=409, detail="This plan was recorded. Start a new plan.")
            if step_index(plan["step"]) < step_index("limits"):
                raise HTTPException(status_code=409, detail="Set the limits first.")
            problems = limit_problems(plan)["problems"]
            if problems:
                raise HTTPException(status_code=422, detail=" ".join(problems))
            session = store.load_state()["session"]
            if session and session.get("plan") != plan_id:
                raise HTTPException(
                    status_code=409,
                    detail=f"A session from {session['created'][:10]} is still open. Record or discard it first.",
                )
            try:
                options = read_options({k: raw[k] for k in ("model", "budget") if k in raw}, cache.load()["agent_options"])
            except SettingsError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            start(plan_id, "build", {**options, "skills": [], "focus": "", "note": _text(raw.get("note"), MAX_TEXT)})
            if plan["build"] and plan["build"].get("setup"):
                plan["build_previous"] = plan["build"]
            plan["build"] = {
                "run": plan_id + "/" + now_stamp(), "status": "running", "started": now_stamp(),
                "limits_key": limits_key(plan), "trials": [], "concerns": [], "requests": [],
            }
            plan["step"] = "allocation"
            plans.save(plan)
        return snapshot(plan_id)

    def rerun(plan: dict[str, Any]) -> None:
        """Run Claude's last good setup again on the current holdings; called with the lock held."""
        # A build that failed has no setup; the one before it still stands.
        build = next((b for b in (plan["build"], plan["build_previous"]) if b and b.get("setup")), None)
        if build is None:
            raise HTTPException(status_code=409, detail="Claude has not built an allocation for this plan yet.")
        try:
            setup = check_setup(build["setup"], plan, backtest=True)
            run_final(plan, setup.settings, setup, None)
        except SetupError as error:
            raise HTTPException(
                status_code=422,
                detail="Claude's setup no longer keeps your limits: " + " ".join(error.problems) + " Build again.",
            ) from error
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/plans/{plan_id}/build/run", status_code=202)
    def post_final(plan_id: str) -> dict[str, Any]:
        """Run Claude's last good setup again, for example after the engine failed or a session was discarded."""
        with lock:
            if job["status"] == "running" and job["plan"] == plan_id:
                raise HTTPException(status_code=409, detail="Claude is working on this plan. Wait for it or stop it.")
            plan = plans.load(plan_id)
            if plan["step"] == "done":
                raise HTTPException(status_code=409, detail="This plan was recorded. Reopen it first.")
            rerun(plan)
        return snapshot(plan_id)

    @app.post("/api/plans/{plan_id}/reopen", status_code=202)
    def reopen(plan_id: str) -> dict[str, Any]:
        """Open a recorded plan again, to finish trading it.

        What was recorded stays recorded: the holdings already include it. Claude's
        setup runs again on the holdings as they are now, so the new orders are only
        what is left to do, at today's prices.
        """
        with lock:
            if job["status"] == "running" and job["plan"] == plan_id:
                raise HTTPException(status_code=409, detail="Claude is working on this plan. Wait for it or stop it.")
            plan = plans.load(plan_id)
            if plan["step"] != "done":
                raise HTTPException(status_code=409, detail="This plan is still open.")
            session = store.load_state()["session"]
            if session:
                raise HTTPException(status_code=409, detail="Another order list is open. Record or discard it first.")
            plan["recorded_parts"] = [*plan.get("recorded_parts", []), plan.get("recorded")]
            plan["recorded"] = None
            plan["step"] = "allocation"
            plan["allocation"] = None  # it was of the holdings before the trades
            plans.save(plan)
            try:
                rerun(plan)
            except HTTPException:
                pass  # the plan is open either way; the Allocation step offers to run the setup
        return snapshot(plan_id)

    @app.post("/mcp/{token}")
    def mcp(token: str, body: Any = Body(None)) -> Response:
        """Polena's tools for the build Claude is running, over MCP."""
        run: BuildRun | None = live["build"]
        if run is None or job["status"] != "running" or not secrets.compare_digest(run.token, token):
            raise HTTPException(status_code=404, detail="No build is running at this address.")
        messages = body if isinstance(body, list) else [body]
        answers = [a for a in (handle_rpc(run, m) for m in messages) if a is not None]
        if not answers:
            return Response(status_code=202)
        return JSONResponse(answers if isinstance(body, list) else answers[0])

    @app.get("/mcp/{token}")
    def mcp_stream(token: str) -> Response:
        """No server-sent stream: every answer comes with its request."""
        return Response(status_code=405, headers={"Allow": "POST"})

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
        """Move forward one step where nothing has to run: research to ideas, ideas to limits, allocation to orders."""
        target = raw.get("step")
        with lock:
            plan = plans.load(plan_id)
            moves = {"ideas": "research", "limits": "ideas", "orders": "allocation"}
            if target not in moves or plan["step"] != moves[target]:
                raise HTTPException(status_code=409, detail="That step is not next.")
            if target == "ideas" and not plan["ideas"]:
                raise HTTPException(status_code=422, detail="There are no ideas yet. Run the research first.")
            if target == "limits" and not selected(plan):
                raise HTTPException(status_code=422, detail="Select at least one idea first.")
            if target == "orders":
                session = store.load_state()["session"]
                if not session or session.get("plan") != plan_id:
                    raise HTTPException(status_code=422, detail="There is no order list for this plan yet.")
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

        # A limit leaves the plan where it is; the allocation shows it was built under others.
        back = None if set(raw) <= {"min", "max"} else "ideas"
        return edit(plan_id, change, back)

    @app.put("/api/plans/{plan_id}/feedback")
    def put_feedback(plan_id: str, raw: dict[str, Any]) -> dict[str, Any]:
        def change(plan: dict[str, Any]) -> None:
            plan["feedback"] = _text(raw.get("feedback"), MAX_TEXT)

        return edit(plan_id, change, "ideas")

    @app.put("/api/plans/{plan_id}/limits")
    def put_limits(plan_id: str, raw: dict[str, Any]) -> dict[str, Any]:
        """The owner's limits; Claude's own choices are not changed here."""
        def change(plan: dict[str, Any]) -> None:
            mine = {k: v for k, v in raw.items() if k in LIMIT_KEYS}
            checked = validate_settings({**plan["parameters"], **mine, "sleeves": []})
            plan["parameters"] = {k: v for k, v in checked.items() if k != "sleeves"}

        return edit(plan_id, change)

    @app.patch("/api/plans/{plan_id}/requests/{request_id}")
    def patch_request(plan_id: str, request_id: str, raw: dict[str, Any]) -> dict[str, Any]:
        """Accept or reject a change Claude asked for; accepting makes the change."""
        decision = raw.get("decision")

        def change(plan: dict[str, Any]) -> None:
            if decision not in DECISIONS:
                raise SettingsError(f"Unknown decision: {decision}.")
            request = next((r for r in (plan["build"] or {}).get("requests", []) if r["id"] == request_id), None)
            if request is None:
                raise HTTPException(status_code=404, detail="That request is not in the latest build.")
            if request["decision"] == "accepted" and decision != "accepted":
                raise SettingsError("It is already applied. Change the limit itself to undo it.")
            if decision == "accepted" and request["decision"] != "accepted":
                apply_request(plan, request)
            request["decision"] = decision

        return edit(plan_id, change)

    @app.post("/api/plans/{plan_id}/vetoes")
    def post_veto(plan_id: str, raw: dict[str, Any]) -> dict[str, Any]:
        """Keep an ETF out of the next build, with the owner's reason for Claude."""
        def change(plan: dict[str, Any]) -> None:
            tickers = clean_tickers([raw.get("ticker")], "Ticker")
            if not tickers:
                raise SettingsError("Which ETF?")
            if tickers[0] in plan["parameters"]["required_tickers"]:
                raise SettingsError(f"{tickers[0]} is in Must hold. Take it out of the limits first.")
            plan["vetoed"][tickers[0]] = _text(raw.get("note"), 400)

        return edit(plan_id, change)

    @app.delete("/api/plans/{plan_id}/vetoes/{ticker}")
    def delete_veto(plan_id: str, ticker: str) -> dict[str, Any]:
        def change(plan: dict[str, Any]) -> None:
            plan["vetoed"].pop(ticker.upper(), None)

        return edit(plan_id, change)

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

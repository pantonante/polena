"""HTTP API and static frontend for periodic rebalancing sessions."""

import argparse
import contextlib
import json
import math
import shlex
import threading
import uuid
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from robo_advisor.analytics.luck import luck
from robo_advisor.engine import RebalancingEngine
from robo_advisor.models.constraints import AllocationConstraints, Sleeve
from robo_advisor.models.etf_universe import CATEGORY_TO_ASSET_CLASS, ETFUniverse, _infer_asset_class_from_category
from robo_advisor.report import ReportGenerator
from robo_advisor.research import THEMES, MarketData, YahooMarketData
from robo_advisor.research.lookthrough import Inside, largest_companies
from robo_advisor.web import track as records
from robo_advisor.web.build import MemoFetcher, risk_shares, setups_tried
from robo_advisor.web.plans import Cache, PlanStore, add_plan_routes, now_stamp, summarize
from robo_advisor.web.store import (
    SettingsError,
    Store,
    clean_tickers,
    schedule,
    validate_settings,
)

STATIC_DIR = Path(__file__).parent / "static"

EngineFactory = Callable[[dict[str, Any]], RebalancingEngine]
UniverseFactory = Callable[[Path], ETFUniverse]
MarketFactory = Callable[[], MarketData]


def build_engine(settings: dict[str, Any]) -> RebalancingEngine:
    """Create an engine from the app's settings."""
    return RebalancingEngine(
        lookback_years=settings["lookback_years"],
        risk_free_rate=settings["risk_free_rate"],
        rebalance_threshold=settings["rebalance_threshold"],
        cash_threshold=settings["cash_threshold"],
        commission_per_trade=settings["commission_per_trade"],
        spread_bps=settings["spread_bps"],
        min_trade_value=settings["min_trade_value"],
        cvar_confidence=settings["cvar_confidence"],
        min_history_days=settings["min_history_days"],
        return_estimator=settings["return_estimator"],
        shrink_covariance=settings["shrink_covariance"],
        prior_sharpe=settings["prior_sharpe"],
        prior_years=settings["prior_years"],
        max_correlation=settings["max_correlation"],
        tax_rate=settings["tax_rate"],
        cost_horizon_years=settings["cost_horizon_years"],
        sell_outside_universe=settings["sell_outside_universe"],
        run_backtest=settings["run_backtest"],
        backtest_train_days=settings["backtest_train_days"],
        backtest_rebalance_days=settings["backtest_rebalance_days"],
    )


def build_constraints(settings: dict[str, Any]) -> AllocationConstraints:
    """Create allocation constraints from the app's settings."""
    return AllocationConstraints(
        asset_class_targets=dict(settings["allocation"]),
        asset_class_tolerance=settings["allocation_tolerance"],
        min_position_weight=settings["min_position_weight"],
        max_position_weight=settings["max_position_weight"],
        min_positions=settings["min_positions"],
        max_positions=settings["max_positions"],
        excluded_tickers=set(settings["excluded_tickers"]),
        required_tickers=set(settings["required_tickers"]),
        sleeves=[Sleeve.from_dict(s) for s in settings.get("sleeves", [])],
    )


def optimizer_params(settings: dict[str, Any]) -> dict[str, Any]:
    """Pick the parameters that apply to the chosen strategy."""
    if settings["optimizer"] == "mean_variance":
        return {"mode": settings["mvo_mode"], "risk_aversion": settings["risk_aversion"]}
    if settings["optimizer"] == "risk_parity":
        return {"target_volatility": settings["target_volatility"]}
    return {
        "confidence_level": settings["cvar_confidence"],
        "min_expected_return": settings["min_expected_return"],
        "min_tail_observations": settings["cvar_min_tail_obs"],
    }


def known_class(category: str | None) -> str | None:
    """Asset class of a fund category; None, not a guess, when the category does not say."""
    if not category:
        return None
    if category in CATEGORY_TO_ASSET_CLASS:
        return CATEGORY_TO_ASSET_CLASS[category]
    text = category.lower()
    if any(word in text for word in ("government", "treasury", "muni", "inflation-protected")):
        return "bond"
    inferred = _infer_asset_class_from_category(category)  # says equity whenever it does not know
    stocks = ("equity", "stock", "region", "blend", "growth", "value", "emerging markets")
    return inferred if inferred != "equity" or any(word in text for word in stocks) else None


def describe_etfs(universe: ETFUniverse) -> dict[str, dict[str, Any]]:
    """Name, asset class and fee of each ETF, for the analysis tables."""
    described: dict[str, dict[str, Any]] = {}
    for etf in universe.etfs:
        described[etf.ticker] = {
            "name": etf._name or etf.ticker,
            "asset_class": etf.asset_class,
            "expense_ratio": etf._expense_ratio,
        }
    return described


def to_json_safe(value: Any) -> Any:
    """Replace values a browser cannot parse (NaN, infinity) with null."""
    if isinstance(value, dict):
        return {k: to_json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_json_safe(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


class _StageWriter:
    """Captures the engine's progress lines as the job's current stage."""

    def __init__(self, job: dict[str, Any]) -> None:
        self.job = job

    def write(self, text: str) -> int:
        line = text.strip()
        if line:
            if line.startswith("Warning:"):
                self.job["warnings"].append(line.removeprefix("Warning:").strip())
            else:
                self.job["stage"] = line.rstrip(".")
        return len(text)

    def flush(self) -> None:
        pass


class CashUpdate(BaseModel):
    """New cash balance."""

    cash: float


class OrderUpdate(BaseModel):
    """What the owner did with one order."""

    placed: bool
    fill_shares: float | None = None
    fill_price: float | None = None


def create_app(
    portfolio_path: Path,
    etfs_path: Path,
    state_path: Path,
    engine_factory: EngineFactory = build_engine,
    universe_factory: UniverseFactory = ETFUniverse.from_json,
    plans_path: Path | None = None,
    market_factory: MarketFactory = YahooMarketData,
    claude_command: list[str] | None = None,
    base_url: str = "http://127.0.0.1:8377",
) -> FastAPI:
    """Create the web app.

    Args:
        portfolio_path: Holdings JSON file; updated when a session is recorded.
        etfs_path: ETF universe JSON file.
        state_path: File for settings, the open session and history.
        engine_factory: Builds the engine from settings; replaceable in tests.
        universe_factory: Loads the ETF universe; replaceable in tests.
        plans_path: Folder holding one folder per plan; defaults to
            ``plans/`` next to the state file. Shared market data is kept
            in ``polena_cache.json`` next to the state file.
        market_factory: Market data for the research steps; replaceable in
            tests.
        claude_command: The Claude Code command used for research runs;
            defaults to ``["claude"]``.
        base_url: Where the app listens; Claude reaches Polena's tools for
            a build there.

    Returns:
        The FastAPI application.
    """
    app = FastAPI(title="Polena", docs_url=None, redoc_url=None)
    store = Store(portfolio_path, etfs_path, state_path)
    plans = PlanStore(plans_path or Path(state_path).with_name("plans"))
    cache = Cache(Path(state_path).with_name("polena_cache.json"))
    inside = Inside(Path(state_path).with_name("polena_holdings.json"), market_factory)
    track_path = Path(state_path).with_name("polena_track.json")
    lock = threading.Lock()
    job: dict[str, Any] = {"status": "idle", "stage": "", "error": None, "warnings": [], "plan": None}

    def class_of(ticker: str) -> str | None:
        """An ETF's asset class where Claude did not give one, as for an idea that was turned down."""
        theme = next((t for t in THEMES if ticker in t.etfs), None)
        if theme:
            return theme.asset_class
        category = (cache.load()["etf_info"].get(ticker) or {}).get("category")
        return known_class(category)

    def synced_track() -> dict[str, Any]:
        """The track record with every recorded plan in it; called with the lock held."""
        track = records.load(track_path)
        load_plan = lambda plan_id: plans.load(plan_id) if plans.exists(plan_id) else None  # noqa: E731
        if records.sync(track, store.load_state()["history"], store.load_portfolio(), load_plan, class_of):
            records.save(track_path, track)
        return track

    def refresh_track() -> None:
        with lock:
            track = synced_track()
            rate = store.load_state()["settings"]["risk_free_rate"]
        start = records.first_day(track)
        now = datetime.now()
        if start is None:
            return
        market = market_factory()
        # Nobody looked up the ETFs of ideas that were turned down.
        known = cache.load()["etf_info"]
        found = {t: {**market.info(t), "fetched_at": now_stamp(now)} for t in records.without_yardstick(track) if t not in known}
        with lock:
            if found:
                data = cache.load()
                data["etf_info"].update(found)
                cache.save(data)
            track = synced_track()
            records.fill_yardsticks(track, class_of)
            records.save(track_path, track)
        years = ((now - datetime.fromisoformat(start)).days + 15) / 365
        prices = market.prices(records.tickers_needed(track), years)
        if prices.empty:
            raise RuntimeError("No prices came back. Check the connection.")
        with lock:  # read again: a session may have been recorded meanwhile
            track = synced_track()
            records.compute(track, prices, rate, now)
            records.save(track_path, track)

    def snapshot(plan_id: str | None = None) -> dict[str, Any]:
        # Jobs first: a job says it has finished only after saving its result,
        # so reading the files after the jobs never shows a finished job without it.
        agent = agent_state()
        engine_job = dict(job)
        state = store.load_state()
        portfolio = store.load_portfolio()
        etfs = store.load_etfs()
        return {
            "track": records.for_page(records.load(track_path), datetime.now(), state["history"]),
            "settings": state["settings"],
            "etfs": etfs,
            "portfolio": portfolio.to_dict(),
            "history": state["history"],
            "session": state["session"],
            "schedule": schedule(
                state["history"],
                state["settings"]["cadence_months"],
                datetime.now().date(),
            ),
            "job": engine_job,
            "files": {
                "portfolio": str(store.portfolio_path),
                "etfs": str(store.etfs_path),
                "etfs_found": bool(etfs),
            },
            "plans": [summarize(p) for p in plans.all()],
            "plan": plan_state(plan_id),
            "plans_folder": str(plans.root),
            "agent": agent,
        }

    def start_plan_optimization(
        plan: dict[str, Any], settings: dict[str, Any], classes: dict[str, str], memo: dict[Any, Any] | None
    ) -> None:
        if job["status"] == "running":
            raise RuntimeError("An optimization is already running. Run Claude's setup again when it ends.")
        job.update(status="running", stage="Starting", error=None, warnings=[], plan=plan["id"])
        threading.Thread(
            target=run_analysis,
            args=(settings, plans.folder(plan["id"]) / "etfs.json", classes, plan["id"], memo),
            daemon=True,
        ).start()

    def analyze(
        settings: dict[str, Any],
        etfs_path: Path,
        classes: dict[str, str] | None,
        memo: dict[Any, Any] | None,
        stage: dict[str, Any],
    ) -> tuple[dict[str, Any], RebalancingEngine]:
        """Run the engine once; its progress and warnings go to ``stage``.

        With ``memo``, market data and fund details are fetched once for
        every run that shares it: the trials of one build and its final run.
        """
        with contextlib.redirect_stdout(_StageWriter(stage)):
            engine = engine_factory(settings)
            universe = universe_factory(etfs_path)
            if memo is not None:
                engine.data_fetcher = MemoFetcher(engine.data_fetcher, memo)
                known = memo.setdefault("etfs", {})
                for etf in universe.etfs:
                    if etf.ticker in known:
                        etf.__dict__.update(known[etf.ticker])
                universe.fetch_all_info()
                for etf in universe.etfs:
                    known.setdefault(etf.ticker, {k: v for k, v in etf.__dict__.items() if k not in ("ticker", "asset_class")})
            for etf in universe.etfs:
                if classes and etf.ticker in classes:
                    etf.asset_class = classes[etf.ticker]
            result = engine.run(
                portfolio=store.load_portfolio(),
                etf_universe=universe,
                constraints=build_constraints(settings),
                optimizer_method=settings["optimizer"],
                optimizer_params=optimizer_params(settings),
            )
        report = to_json_safe(json.loads(ReportGenerator().generate(result, output_format="json")))
        report["etfs"] = to_json_safe(describe_etfs(universe))
        return report, engine

    def evaluate(settings: dict[str, Any], classes: dict[str, str], etfs_path: Path, memo: dict[Any, Any]) -> dict[str, Any]:
        """One trial of a build: the engine's report, its warnings and each holding's share of the risk."""
        etfs_path.parent.mkdir(parents=True, exist_ok=True)
        etfs_path.write_text(json.dumps(list(dict.fromkeys(t for s in settings["sleeves"] for t in s["tickers"]))))
        stage: dict[str, Any] = {"stage": "", "warnings": []}
        report, engine = analyze(settings, etfs_path, classes, memo, stage)
        shares: dict[str, float] = {}
        if report["optimization"]["success"]:
            weights = {t: w for t, w in report["weights"]["target"].items() if t != "_CASH"}
            try:
                returns = engine.data_fetcher.get_returns(list(weights), include_benchmark=False)
                data = report["data"]
                if data.get("estimation_start") and data.get("estimation_end"):
                    returns = returns.loc[data["estimation_start"]:data["estimation_end"]]
                shares = risk_shares(returns, weights)
            except Exception:  # risk shares help Claude; the trial stands without them
                shares = {}
        return {"report": report, "warnings": stage["warnings"], "risk_shares": shares}

    plan_state, agent_state = add_plan_routes(
        app, store, plans, cache, lock, market_factory, claude_command or ["claude"],
        start_plan_optimization, evaluate, snapshot, base_url.rstrip("/"), inside, track_path, refresh_track,
    )

    def run_analysis(
        settings: dict[str, Any],
        etfs_path: Path | None = None,
        classes: dict[str, str] | None = None,
        plan_id: str | None = None,
        memo: dict[Any, Any] | None = None,
    ) -> None:
        try:
            report, _ = analyze(settings, etfs_path or store.etfs_path, classes, memo, job)
            costs = {c["ticker"]: c["total"] for c in report["costs"]}
            if not report["optimization"]["success"]:
                verdict = "none"
            elif report["summary"]["should_rebalance"]:
                verdict = "rebalance"
            else:
                verdict = "hold"

            companies = None
            if plan_id and verdict != "none":
                job["stage"] = "Looking inside the ETFs"
                weights = {side: {t: w for t, w in report["weights"][side].items() if t != "_CASH"} for side in ("current", "target")}
                try:
                    funds = inside.get(list(dict.fromkeys([*weights["target"], *weights["current"]])))
                    companies = {side: largest_companies(w, funds) for side, w in weights.items()}
                except Exception:  # the allocation stands without it
                    companies = None

            with lock:
                state = store.load_state()
                state["session"] = {
                    "id": uuid.uuid4().hex[:10],
                    "plan": plan_id,
                    "created": datetime.now().isoformat(timespec="seconds"),
                    "optimizer": settings["optimizer"],
                    "verdict": verdict,
                    "result": report,
                    "warnings": list(job["warnings"]),
                    "orders": [
                        {
                            "ticker": t["ticker"],
                            "action": t["action"],
                            "shares": abs(t["shares"]),
                            "price": t["price"],
                            "value": t["value"],
                            "cost": costs.get(t["ticker"], 0.0),
                            "placed": False,
                            "fill_shares": abs(t["shares"]),
                            "fill_price": t["price"],
                        }
                        for t in report["trades"]
                    ],
                }
                if plan_id:
                    # The plan's parameters become the defaults for the next plan.
                    state["settings"] = {**settings, "sleeves": []}
                store.save_state(state)
                if plan_id:
                    plan = plans.load(plan_id)
                    plan["allocation"] = {k: v for k, v in state["session"].items() if k != "orders"}
                    plan["allocation"]["luck"] = luck((report.get("backtest") or {}).get("edge"), max(setups_tried(plan), 1))
                    plan["allocation"]["companies"] = companies
                    # The first build, before the owner's vetoes and changes, is followed next to the final one.
                    if verdict != "none" and "first_target" not in plan and not plan.get("recorded_parts"):
                        plan["first_target"] = report["weights"]["target"]
                    plans.save(plan)
            job.update(status="idle", stage="", error=None)
        except Exception as error:  # the owner needs the reason, whatever it is
            job.update(status="failed", stage="", error=str(error))

    @app.get("/api/state")
    def get_state(plan: str | None = None) -> dict[str, Any]:
        return snapshot(plan)

    @app.put("/api/settings")
    def put_settings(raw: dict[str, Any]) -> dict[str, Any]:
        # Sleeves are set from the Ideas steps; a settings form that does not
        # send them keeps the current ones.
        if "sleeves" not in raw:
            raw = {**raw, "sleeves": store.load_state()["settings"]["sleeves"]}
        try:
            settings = validate_settings(raw)
            etfs = clean_tickers(raw["etfs"], "ETF list") if "etfs" in raw else None
            if etfs is not None:
                if not etfs:
                    raise SettingsError("List at least one ETF to choose from, one per line.")
                missing = [t for t in settings["required_tickers"] if t not in etfs]
                if missing:
                    raise SettingsError(
                        f"Must hold lists {', '.join(missing)}, which is not in the ETF list."
                    )
            listed = etfs if etfs is not None else store.load_etfs()
            for sleeve in settings["sleeves"]:
                outside = [t for t in sleeve["tickers"] if t not in listed]
                if outside:
                    raise SettingsError(
                        f"Sleeve {sleeve['name']} holds {', '.join(outside)}, which is not "
                        "in the ETF list. Put it back, or clear the sleeves."
                    )
        except SettingsError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        with lock:
            state = store.load_state()
            state["settings"] = settings
            store.save_state(state)
            if etfs is not None:
                store.save_etfs(etfs)
        return snapshot()

    @app.put("/api/portfolio/cash")
    def put_cash(update: CashUpdate) -> dict[str, Any]:
        if not math.isfinite(update.cash) or update.cash < 0:
            raise HTTPException(status_code=422, detail="Cash must be zero or more.")
        with lock:
            if store.load_state()["session"] is not None:
                raise HTTPException(
                    status_code=409,
                    detail="Record or discard the open session before changing cash.",
                )
            portfolio = store.load_portfolio()
            portfolio.cash = round(update.cash, 2)
            store.save_portfolio(portfolio)
        return snapshot()

    @app.post("/api/analysis", status_code=202)
    def start_analysis() -> dict[str, Any]:
        with lock:
            if job["status"] == "running":
                raise HTTPException(status_code=409, detail="An analysis is already running.")
            if not store.load_etfs():
                raise HTTPException(
                    status_code=422,
                    detail="The ETF list is empty. Add tickers in the settings, one per line.",
                )
            settings = store.load_state()["settings"]
            job.update(status="running", stage="Starting", error=None, warnings=[])
        threading.Thread(target=run_analysis, args=(settings,), daemon=True).start()
        return snapshot()

    @app.patch("/api/session/orders/{ticker}")
    def patch_order(ticker: str, update: OrderUpdate) -> dict[str, Any]:
        with lock:
            state = store.load_state()
            session = state["session"]
            if session is None:
                raise HTTPException(status_code=404, detail="There is no open session.")
            for order in session["orders"]:
                if order["ticker"] == ticker:
                    break
            else:
                raise HTTPException(status_code=404, detail=f"No order for {ticker}.")
            for field in ("fill_shares", "fill_price"):
                value = getattr(update, field)
                if value is not None:
                    if not math.isfinite(value) or value <= 0:
                        raise HTTPException(
                            status_code=422,
                            detail=f"{ticker}: shares and price must be above zero.",
                        )
                    order[field] = value
            order["placed"] = update.placed
            store.save_state(state)
        return snapshot()

    @app.post("/api/session/record")
    def record_session(raw: dict[str, Any] | None = Body(None)) -> dict[str, Any]:
        keep_rest = bool((raw or {}).get("keep_rest"))
        with lock:
            state = store.load_state()
            plan_id = (state["session"] or {}).get("plan")
            before = store.load_portfolio()
            track = synced_track()  # earlier sessions first, while the holdings still match them
            try:
                entry = store.record_session(state, keep_rest=keep_rest)
            except ValueError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            records.add_point(track, entry["date"], plan_id, before, store.load_portfolio())
            records.save(track_path, track)
            synced_track()
            if state["session"] is None and plan_id and plans.exists(plan_id):
                plan = plans.load(plan_id)
                plan["step"] = "done"
                plan["recorded"] = entry["date"]
                plans.save(plan)
        return snapshot(plan_id)

    @app.post("/api/track/refresh")
    def post_track() -> dict[str, Any]:
        """Measure past ideas and portfolios with today's prices."""
        try:
            refresh_track()
        except Exception as error:
            raise HTTPException(status_code=502, detail=str(error) or type(error).__name__) from error
        return snapshot()

    @app.delete("/api/session")
    def discard_session() -> dict[str, Any]:
        with lock:
            state = store.load_state()
            plan_id = (state["session"] or {}).get("plan")
            state["session"] = None
            store.save_state(state)
            if job["status"] == "failed":
                job.update(status="idle", error=None)
            if plan_id and plans.exists(plan_id):
                plan = plans.load(plan_id)
                if plan["step"] == "orders":
                    plan["step"] = "allocation"
                    plans.save(plan)
        return snapshot(plan_id)

    @app.middleware("http")
    async def always_revalidate(request: Request, call_next: Callable) -> Any:
        # A browser must never run a cached page against a newer server.
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        html = (STATIC_DIR / "index.html").read_text()
        for name in ("app.js", "app.css"):
            version = int((STATIC_DIR / name).stat().st_mtime)
            html = html.replace(f"/static/{name}\"", f"/static/{name}?v={version}\"")
        return html

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


def main() -> None:
    """Run the web app on this machine."""
    import uvicorn

    parser = argparse.ArgumentParser(description="Polena web app for rebalancing sessions")
    parser.add_argument("--portfolio", default="data/portfolio.json", help="Holdings JSON file")
    parser.add_argument("--etfs", default="data/etfs.json", help="ETF universe JSON file")
    parser.add_argument(
        "--state",
        default="data/polena_state.json",
        help="File for settings, the open session and history",
    )
    parser.add_argument(
        "--plans",
        default=None,
        help="Folder for plans, one folder each (default: plans/ next to --state)",
    )
    parser.add_argument(
        "--claude",
        default="claude",
        help="Claude Code command for research runs (default: claude on the PATH)",
    )
    parser.add_argument("--port", type=int, default=8377)
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser tab")
    args = parser.parse_args()

    app = create_app(
        Path(args.portfolio),
        Path(args.etfs),
        Path(args.state),
        plans_path=Path(args.plans) if args.plans else None,
        claude_command=shlex.split(args.claude),
        base_url=f"http://127.0.0.1:{args.port}",
    )
    url = f"http://127.0.0.1:{args.port}"
    if not args.no_browser:
        threading.Timer(0.8, webbrowser.open, args=(url,)).start()
    print(f"Polena is running at {url} (Ctrl+C to stop)")
    # Bound to this machine only: the app reads and writes personal financial files.
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

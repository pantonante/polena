#!/usr/bin/env python3
"""Polena - A robo-advisor for portfolio rebalancing.

This CLI tool helps you rebalance your ETF portfolio using various
optimization strategies including Mean-Variance, Risk Parity, and
Minimum CVaR (Conditional Value at Risk).
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from rich.console import Console

from robo_advisor.engine import RebalancingEngine
from robo_advisor.models.constraints import AllocationConstraints, Sleeve
from robo_advisor.models.etf_universe import ETFUniverse
from robo_advisor.models.portfolio import Portfolio
from robo_advisor.report import ReportGenerator


def parse_ticker_list(value: str) -> set[str]:
    """Parse a comma-separated list of tickers."""
    return {t.strip().upper() for t in value.split(",") if t.strip()}


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Robo-advisor for portfolio rebalancing",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Basic rebalancing with Mean-Variance optimization
  python main.py --portfolio data/portfolio.json --etfs data/etfs.json \\
      --allocation "equity:0.8,bond:0.2"

  # Risk Parity optimization with target volatility
  python main.py --portfolio data/portfolio.json --etfs data/etfs.json \\
      --allocation "equity:0.6,bond:0.4" --optimizer risk_parity \\
      --target-volatility 0.12

  # Minimum CVaR optimization with return constraint
  python main.py --portfolio data/portfolio.json --etfs data/etfs.json \\
      --allocation "equity:0.7,bond:0.3" --optimizer min_cvar \\
      --cvar-confidence 0.95 --min-expected-return 0.06

  # Output as JSON to terminal
  python main.py --portfolio data/portfolio.json --etfs data/etfs.json \\
      --allocation "equity:0.8,bond:0.2" --output json
        """,
    )

    # Required arguments
    parser.add_argument(
        "--portfolio",
        type=str,
        required=True,
        help="Path to current portfolio JSON file",
    )
    parser.add_argument(
        "--etfs",
        type=str,
        required=True,
        help="Path to ETF universe JSON file",
    )
    parser.add_argument(
        "--allocation",
        type=str,
        required=True,
        help="Target asset class allocation (e.g., 'equity:0.8,bond:0.2')",
    )

    # Optimizer selection
    parser.add_argument(
        "--optimizer",
        type=str,
        choices=["mean_variance", "risk_parity", "min_cvar"],
        default="mean_variance",
        help="Optimization method (default: mean_variance)",
    )

    # General parameters
    parser.add_argument(
        "--risk-free-rate",
        type=float,
        default=0.05,
        help="Annual risk-free rate (default: 0.05)",
    )
    parser.add_argument(
        "--lookback-years",
        type=int,
        default=3,
        help="Years of historical data to use (default: 3)",
    )
    parser.add_argument(
        "--min-history-days",
        type=int,
        default=252,
        help=(
            "Minimum trading days of history an ETF needs to be optimized; "
            "younger ETFs are excluded (default: 252)"
        ),
    )

    parser.add_argument(
        "--max-correlation",
        type=float,
        default=0.95,
        help=(
            "ETFs correlated above this with a preferred ETF are treated as "
            "duplicates and excluded; 1.0 disables (default: 0.95)"
        ),
    )

    # Estimation parameters
    parser.add_argument(
        "--return-estimator",
        type=str,
        choices=["shrunk", "historical"],
        default="shrunk",
        help=(
            "Expected returns: 'shrunk' blends historical means with an "
            "equal-Sharpe prior, 'historical' uses raw means (default: shrunk)"
        ),
    )
    parser.add_argument(
        "--prior-sharpe",
        type=float,
        default=0.3,
        help="Annual Sharpe ratio assumed by the return prior (default: 0.3)",
    )
    parser.add_argument(
        "--prior-years",
        type=float,
        default=10.0,
        help=(
            "Years of data the return prior is worth; higher trusts "
            "historical means less (default: 10)"
        ),
    )
    parser.add_argument(
        "--no-covariance-shrinkage",
        action="store_true",
        help="Use the raw sample covariance instead of Ledoit-Wolf shrinkage",
    )

    # Mean-Variance parameters
    parser.add_argument(
        "--risk-aversion",
        type=float,
        default=1.0,
        help="Risk aversion coefficient for Mean-Variance (default: 1.0)",
    )
    parser.add_argument(
        "--mvo-mode",
        type=str,
        choices=["max_sharpe", "risk_aversion"],
        default="max_sharpe",
        help="Mean-Variance mode (default: max_sharpe)",
    )

    # Risk Parity parameters
    parser.add_argument(
        "--target-volatility",
        type=float,
        default=None,
        help="Target annual volatility for Risk Parity (optional)",
    )

    # CVaR parameters
    parser.add_argument(
        "--cvar-confidence",
        type=float,
        default=0.95,
        help="CVaR confidence level (default: 0.95)",
    )
    parser.add_argument(
        "--min-expected-return",
        type=float,
        default=0.0,
        help="Minimum expected annual return constraint (default: 0.0)",
    )
    parser.add_argument(
        "--cvar-min-tail-obs",
        type=int,
        default=20,
        help=(
            "Minimum days that must fall in the CVaR tail; with fewer the "
            "optimization is refused (default: 20)"
        ),
    )

    # Transaction cost parameters
    parser.add_argument(
        "--commission-per-trade",
        type=float,
        default=0.0,
        help="Fixed commission per trade in dollars (default: 0.0)",
    )
    parser.add_argument(
        "--spread-bps",
        type=float,
        default=5.0,
        help="Estimated bid-ask spread in basis points (default: 5.0)",
    )
    parser.add_argument(
        "--min-trade-value",
        type=float,
        default=100.0,
        help="Minimum trade size in dollars (default: 100.0)",
    )

    parser.add_argument(
        "--tax-rate",
        type=float,
        default=0.0,
        help=(
            "Tax rate on realized capital gains, using each holding's cost "
            "basis; 0 for a tax-advantaged account (default: 0.0)"
        ),
    )
    parser.add_argument(
        "--cost-horizon-years",
        type=float,
        default=1.0,
        help=(
            "Years over which one-off trading costs and taxes are spread when "
            "weighed against annual expected return (default: 1.0)"
        ),
    )
    parser.add_argument(
        "--sell-outside-universe",
        action="store_true",
        help=(
            "Sell holdings that are not in the ETF universe; by default they "
            "are kept or reduced, never added to, and sold only if it is "
            "worth the cost"
        ),
    )

    # Backtest parameters
    parser.add_argument(
        "--no-backtest",
        action="store_true",
        help="Skip the walk-forward out-of-sample backtest",
    )
    parser.add_argument(
        "--backtest-train-days",
        type=int,
        default=252,
        help="History required before the first backtest optimization (default: 252)",
    )
    parser.add_argument(
        "--backtest-rebalance-days",
        type=int,
        default=63,
        help="Trading days between backtest rebalances (default: 63)",
    )

    # Rebalancing threshold
    parser.add_argument(
        "--rebalance-threshold",
        type=float,
        default=0.05,
        help=(
            "Minimum drift of the invested holdings from the target "
            "allocation that triggers rebalancing (default: 0.05)"
        ),
    )
    parser.add_argument(
        "--cash-threshold",
        type=float,
        default=0.02,
        help=(
            "Minimum share of the portfolio in uninvested cash that triggers "
            "investing it (default: 0.02)"
        ),
    )

    # Constraint parameters
    parser.add_argument(
        "--allocation-tolerance",
        type=float,
        default=0.05,
        help="Allowed deviation from target allocation (default: 0.05)",
    )
    parser.add_argument(
        "--min-position-weight",
        type=float,
        default=0.0,
        help=(
            "Minimum weight of any position held; smaller positions are "
            "dropped (default: 0.0)"
        ),
    )
    parser.add_argument(
        "--max-position-weight",
        type=float,
        default=0.25,
        help="Maximum weight for any position (default: 0.25)",
    )
    parser.add_argument(
        "--min-positions",
        type=int,
        default=1,
        help="Minimum number of positions to hold (default: 1)",
    )
    parser.add_argument(
        "--max-positions",
        type=int,
        default=None,
        help="Maximum number of positions to hold (default: unlimited)",
    )
    parser.add_argument(
        "--require",
        type=parse_ticker_list,
        default=set(),
        metavar="TICKERS",
        help="Comma-separated tickers that must be held (e.g. 'VTI,BND')",
    )
    parser.add_argument(
        "--sleeves",
        type=str,
        default=None,
        metavar="FILE",
        help=(
            "JSON file of sleeves: groups of ETFs with bounds on their combined "
            'weight, e.g. [{"name": "Japan", "tickers": ["EWJ"], "min": 0.0, '
            '"max": 0.05}]. Sleeve tickers must also be in --etfs.'
        ),
    )
    parser.add_argument(
        "--exclude",
        type=parse_ticker_list,
        default=set(),
        metavar="TICKERS",
        help="Comma-separated tickers that must not be held",
    )

    # Output format (terminal only; report files are always written to output/)
    parser.add_argument(
        "--output",
        type=str,
        choices=["text", "json"],
        default="text",
        help="Terminal output format: text or json (default: text)",
    )
    parser.add_argument(
        "--report-dir",
        type=str,
        default="output",
        help="Folder for report_MM_YYYY.json and .md; a later run in the same month replaces them (default: output)",
    )

    return parser.parse_args()


def main() -> int:
    """Main entry point."""
    args = parse_args()
    console = Console()

    try:
        # Load portfolio
        portfolio_path = Path(args.portfolio)
        if not portfolio_path.exists():
            console.print(f"[red]Error: Portfolio file not found: {args.portfolio}[/red]")
            return 1
        portfolio = Portfolio.from_json(portfolio_path)

        # Load ETF universe
        etfs_path = Path(args.etfs)
        if not etfs_path.exists():
            console.print(f"[red]Error: ETF universe file not found: {args.etfs}[/red]")
            return 1
        etf_universe = ETFUniverse.from_json(etfs_path)

        sleeves: list[Sleeve] = []
        if args.sleeves:
            sleeves_path = Path(args.sleeves)
            if not sleeves_path.exists():
                console.print(f"[red]Error: Sleeves file not found: {args.sleeves}[/red]")
                return 1
            raw_sleeves = json.loads(sleeves_path.read_text())
            if isinstance(raw_sleeves, dict):
                raw_sleeves = raw_sleeves.get("sleeves", [])
            sleeves = [Sleeve.from_dict(item) for item in raw_sleeves]

        # Parse allocation constraints
        constraints = AllocationConstraints.from_allocation_string(
            args.allocation,
            tolerance=args.allocation_tolerance,
            min_weight=args.min_position_weight,
            max_weight=args.max_position_weight,
            min_positions=args.min_positions,
            max_positions=args.max_positions,
            excluded_tickers=args.exclude,
            required_tickers=args.require,
            sleeves=sleeves,
        )

        # Create engine
        engine = RebalancingEngine(
            lookback_years=args.lookback_years,
            risk_free_rate=args.risk_free_rate,
            rebalance_threshold=args.rebalance_threshold,
            cash_threshold=args.cash_threshold,
            commission_per_trade=args.commission_per_trade,
            spread_bps=args.spread_bps,
            min_trade_value=args.min_trade_value,
            cvar_confidence=args.cvar_confidence,
            min_history_days=args.min_history_days,
            return_estimator=args.return_estimator,
            shrink_covariance=not args.no_covariance_shrinkage,
            prior_sharpe=args.prior_sharpe,
            prior_years=args.prior_years,
            max_correlation=args.max_correlation,
            tax_rate=args.tax_rate,
            cost_horizon_years=args.cost_horizon_years,
            sell_outside_universe=args.sell_outside_universe,
            run_backtest=not args.no_backtest,
            backtest_train_days=args.backtest_train_days,
            backtest_rebalance_days=args.backtest_rebalance_days,
        )

        # Build optimizer parameters
        optimizer_params = {}

        if args.optimizer == "mean_variance":
            optimizer_params["risk_aversion"] = args.risk_aversion
            optimizer_params["mode"] = args.mvo_mode
        elif args.optimizer == "risk_parity":
            optimizer_params["target_volatility"] = args.target_volatility
        elif args.optimizer == "min_cvar":
            optimizer_params["confidence_level"] = args.cvar_confidence
            optimizer_params["min_expected_return"] = args.min_expected_return
            optimizer_params["min_tail_observations"] = args.cvar_min_tail_obs

        # Run rebalancing
        console.print("[cyan]Starting portfolio analysis...[/cyan]")
        result = engine.run(
            portfolio=portfolio,
            etf_universe=etf_universe,
            constraints=constraints,
            optimizer_method=args.optimizer,
            optimizer_params=optimizer_params,
        )

        # Generate report
        report_generator = ReportGenerator(console=console)
        output = report_generator.generate(result, output_format=args.output)

        if output is not None:
            # JSON output to stdout
            print(output)

        # Always write report_MM_YYYY.json and report_MM_YYYY.md
        now = datetime.now()
        report_base = f"report_{now.month:02d}_{now.year}"
        output_dir = Path(args.report_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        json_output = report_generator.generate(result, output_format="json")
        md_output = report_generator.generate(result, output_format="markdown")
        (output_dir / f"{report_base}.json").write_text(json_output)
        (output_dir / f"{report_base}.md").write_text(md_output)
        if args.output == "text":
            console.print(
                f"\n[dim]Reports saved to: {output_dir / report_base}.json, {output_dir / report_base}.md[/dim]"
            )

        return 0

    except ValueError as e:
        console.print(f"[red]Validation error: {e}[/red]")
        return 1
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        if args.output != "json":
            import traceback
            console.print(traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())

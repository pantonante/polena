"""Report generation for rebalancing results."""

import json
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from robo_advisor.engine import RebalancingResult


class ReportGenerator:
    """Generates comprehensive reports from rebalancing results.

    Supports both text (rich terminal) and JSON output formats.
    """

    def __init__(self, console: Console | None = None) -> None:
        """Initialize ReportGenerator.

        Args:
            console: Rich console for output (creates new one if None).
        """
        self.console = console or Console()

    def generate(
        self,
        result: RebalancingResult,
        output_format: str = "text",
    ) -> str | None:
        """Generate report from rebalancing result.

        Args:
            result: RebalancingResult from RebalancingEngine.
            output_format: 'text' or 'json'.

        Returns:
            JSON string if format is 'json', None for 'text' (prints to console).
        """
        if output_format == "json":
            return self._generate_json(result)
        if output_format == "markdown":
            return self._generate_markdown(result)
        self._generate_text(result)
        return None

    def _generate_json(self, result: RebalancingResult) -> str:
        """Generate JSON report.

        Args:
            result: RebalancingResult from RebalancingEngine.

        Returns:
            JSON string.
        """
        output: dict[str, Any] = {
            "summary": {
                "portfolio_value": result.portfolio_value,
                "drift": result.drift,
                "rebalance_threshold": result.rebalance_threshold,
                "idle_cash_weight": result.idle_cash_weight,
                "cash_threshold": result.cash_threshold,
                "should_rebalance": result.should_rebalance,
                "rebalance_reasons": result.rebalance_reasons,
                "total_transaction_cost": result.total_transaction_cost,
                "residual_cash": result.residual_cash,
                "realized_gains": result.realized_gains,
                "estimated_tax": result.estimated_tax,
                "current_expense_ratio": result.current_expense_ratio,
                "projected_expense_ratio": result.projected_expense_ratio,
            },
            "optimization": {
                "success": result.optimization_result.success,
                "message": result.optimization_result.message,
                "expected_return": result.optimization_result.expected_return,
                "expected_volatility": result.optimization_result.expected_volatility,
                "sharpe_ratio": result.optimization_result.sharpe_ratio,
            },
            "allocation": {
                "current_by_class": result.current_allocation_by_class,
                "target_by_class": result.target_allocation_by_class,
                "sleeves": result.sleeves,
            },
            "weights": {
                "current": result.current_weights,
                "target": result.target_weights,
            },
            "trades": [
                {
                    "ticker": t.ticker,
                    "shares": int(t.shares) if t.shares == int(t.shares) else t.shares,
                    "price": t.price,
                    "value": t.value,
                    "action": "BUY" if t.is_buy else "SELL",
                }
                for t in result.trades
            ],
            "costs": [
                {
                    "ticker": c.ticker,
                    "commission": c.commission,
                    "spread_cost": c.spread_cost,
                    "market_impact": c.market_impact,
                    "total": c.total,
                }
                for c in result.trade_costs
            ],
            "metrics": {
                "current": result.current_metrics,
                "projected": result.projected_metrics,
            },
            "backtest": self._backtest_dict(result),
            "data": {
                "estimation_start": result.estimation_start,
                "estimation_end": result.estimation_end,
                "estimation_days": result.estimation_days,
                "excluded_tickers": result.excluded_tickers,
            },
        }

        return json.dumps(output, indent=2)

    def _generate_markdown(self, result: RebalancingResult) -> str:
        """Generate markdown report.

        Args:
            result: RebalancingResult from RebalancingEngine.

        Returns:
            Markdown string.
        """
        lines: list[str] = [
            "# Portfolio Rebalancing Report",
            "",
            "## Summary",
            "",
            "| Metric | Value |",
            "|--------|-------|",
            f"| Portfolio Value | ${result.portfolio_value:,.2f} |",
            f"| Drift of Invested Holdings | {result.drift:.2%} "
            f"(threshold {result.rebalance_threshold:.2%}) |",
            f"| Uninvested Cash | {result.idle_cash_weight:.2%} "
            f"(threshold {result.cash_threshold:.2%}) |",
            "| Rebalancing Recommended | "
            + ("Yes" if result.should_rebalance else "No") + " |",
            f"| Total Transaction Cost | ${result.total_transaction_cost:,.2f} |",
            f"| Cost as % of Portfolio | "
            + (
                f"{result.total_transaction_cost / result.portfolio_value * 100:.4f}%"
                if result.portfolio_value > 0
                else "N/A"
            )
            + " |",
            f"| Cash After Trades | ${result.residual_cash:,.2f} |",
            f"| Realized Gains from Sales | ${result.realized_gains:,.2f} |",
            f"| Estimated Tax | ${result.estimated_tax:,.2f} |",
            f"| History Used | {self._history_text(result)} |",
            "",
        ]
        if result.excluded_tickers:
            lines.extend([
                "## Excluded Tickers",
                "",
                "| Ticker | Reason |",
                "|--------|--------|",
            ])
            for ticker, reason in sorted(result.excluded_tickers.items()):
                lines.append(f"| {ticker} | {reason} |")
            lines.append("")
        lines.extend(["## Optimization Result", ""])
        opt = result.optimization_result
        lines.extend([
            "| Metric | Value |",
            "|--------|-------|",
            "| Status | " + ("Success" if opt.success else "Failed") + " |",
            f"| Message | {opt.message} |",
            f"| Expected Annual Return | {opt.expected_return:.2%} |",
            f"| Expected Volatility | {opt.expected_volatility:.2%} |",
            f"| Sharpe Ratio | {opt.sharpe_ratio:.3f} |",
            "",
            "## Asset Allocation",
            "",
            "| Asset Class | Current | Target | Difference |",
            "|-------------|---------|--------|------------|",
        ])
        all_classes = set(result.current_allocation_by_class.keys()) | set(
            result.target_allocation_by_class.keys()
        )
        for ac in sorted(all_classes):
            current = result.current_allocation_by_class.get(ac, 0.0)
            target = result.target_allocation_by_class.get(ac, 0.0)
            diff = target - current
            lines.append(f"| {ac.title()} | {current:.2%} | {target:.2%} | {diff:+.2%} |")
        lines.extend([
            "",
            "## Portfolio Weights",
            "",
            "| Ticker | Current | Target | Change |",
            "|--------|---------|--------|--------|",
        ])
        all_tickers = set(result.current_weights.keys()) | set(result.target_weights.keys())
        for ticker in sorted(all_tickers):
            if ticker == "_CASH":
                continue
            current = result.current_weights.get(ticker, 0.0)
            target = result.target_weights.get(ticker, 0.0)
            if current < 0.001 and target < 0.001:
                continue
            diff = target - current
            lines.append(f"| {ticker} | {current:.2%} | {target:.2%} | {diff:+.2%} |")
        cash_current = result.current_weights.get("_CASH", 0.0)
        cash_target = self._target_cash_weight(result)
        if cash_current > 0.001 or cash_target > 0.001:
            lines.append(
                f"| Cash | {cash_current:.2%} | {cash_target:.2%} | "
                f"{cash_target - cash_current:+.2%} |"
            )
        lines.extend(["", "## Recommended Trades", ""])
        if not result.trades:
            lines.append("*No trades recommended.*")
            lines.append("")
        else:
            lines.extend([
                "| Action | Ticker | Shares | Price | Value |",
                "|--------|--------|--------|-------|-------|",
            ])
            for trade in sorted(result.trades, key=lambda t: (t.is_buy, t.ticker)):
                action = "BUY" if trade.is_buy else "SELL"
                lines.append(
                    f"| {action} | {trade.ticker} | {self._shares_text(trade.shares)} | "
                    f"${trade.price:,.2f} | ${trade.value:,.2f} |"
                )
            lines.append("")
        if result.trade_costs:
            lines.extend([
                "## Transaction Costs",
                "",
                "| Ticker | Commission | Spread | Impact | Total |",
                "|--------|------------|--------|--------|-------|",
            ])
            for cost in result.trade_costs:
                lines.append(
                    f"| {cost.ticker} | ${cost.commission:,.2f} | "
                    f"${cost.spread_cost:,.2f} | ${cost.market_impact:,.2f} | ${cost.total:,.2f} |"
                )
            lines.append(
                f"| **TOTAL** | **${sum(c.commission for c in result.trade_costs):,.2f}** | "
                f"**${sum(c.spread_cost for c in result.trade_costs):,.2f}** | "
                f"**${sum(c.market_impact for c in result.trade_costs):,.2f}** | "
                f"**${result.total_transaction_cost:,.2f}** |"
            )
            lines.extend(["", "### Expense Ratios", ""])
            current_annual = result.portfolio_value * result.current_expense_ratio
            projected_annual = result.portfolio_value * result.projected_expense_ratio
            lines.extend([
                "| Portfolio | Expense Ratio | Annual Cost |",
                "|-----------|---------------|-------------|",
                f"| Current | {result.current_expense_ratio:.4%} | ${current_annual:,.2f} |",
                f"| Projected | {result.projected_expense_ratio:.4%} | ${projected_annual:,.2f} |",
            ])
            if current_annual - projected_annual > 0:
                lines.append(f"| *Annual Savings* | | ${current_annual - projected_annual:,.2f} |")
            lines.append("")
        lines.extend(self._backtest_markdown(result))
        lines.extend([
            "## Risk Metrics Comparison (in-sample)",
            "",
            "*Measured on the same history the optimizer was fitted on, so the "
            "projected column is optimistic. See the backtest for the "
            "out-of-sample record.*",
            "",
        ])
        metrics_display = [
            ("annualized_return", "Annual Return"),
            ("annualized_volatility", "Volatility"),
            ("sharpe_ratio", "Sharpe Ratio"),
            ("sortino_ratio", "Sortino Ratio"),
            ("max_drawdown", "Max Drawdown"),
            ("cvar_95", "CVaR (95%)"),
            ("beta", "Beta"),
            ("alpha", "Alpha"),
        ]
        lines.extend(["| Metric | Current | Projected | Change |", "|--------|---------|-----------|--------|"])
        for key, label in metrics_display:
            current_val = result.current_metrics.get(key)
            projected_val = result.projected_metrics.get(key)
            if current_val is None or projected_val is None:
                continue
            diff = projected_val - current_val
            if "ratio" in key.lower() or key in ("beta", "alpha"):
                current_str = f"{current_val:.3f}"
                projected_str = f"{projected_val:.3f}"
                diff_str = f"{diff:+.3f}"
            else:
                current_str = f"{current_val:.2%}"
                projected_str = f"{projected_val:.2%}"
                diff_str = f"{diff:+.2%}"
            lines.append(f"| {label} | {current_str} | {projected_str} | {diff_str} |")
        lines.extend(["", "## Recommendation", ""])
        if not result.optimization_result.success:
            lines.extend([
                "**NO RECOMMENDATION**",
                "",
                "The optimization did not produce a portfolio, so no trades are proposed.",
                f"Reason: {result.optimization_result.message}",
            ])
        elif result.should_rebalance:
            improvement = (
                result.projected_metrics.get("sharpe_ratio", 0)
                - result.current_metrics.get("sharpe_ratio", 0)
            )
            lines.extend([
                "**REBALANCE**",
                "",
                *result.rebalance_reasons,
                f"Transaction cost: ${result.total_transaction_cost:.2f} "
                f"({result.total_transaction_cost / result.portfolio_value * 100:.3f}% of portfolio).",
                f"In-sample Sharpe change: {improvement:+.3f}",
                *self._backtest_summary(result),
            ])
        else:
            lines.extend([
                "**HOLD**",
                "",
                self._hold_reason(result),
            ])
        lines.append("")
        return "\n".join(lines)

    BACKTEST_METRICS = [
        ("annualized_return", "Annual Return", "{:.2%}"),
        ("annualized_volatility", "Volatility", "{:.2%}"),
        ("sharpe_ratio", "Sharpe Ratio", "{:.3f}"),
        ("max_drawdown", "Max Drawdown", "{:.2%}"),
        ("cvar_95", "CVaR (95%)", "{:.2%}"),
    ]

    @staticmethod
    def _backtest_dict(result: RebalancingResult) -> dict[str, Any] | None:
        """Backtest as a JSON-serializable dictionary."""
        backtest = result.backtest
        if backtest is None:
            return None
        return {
            "ran": backtest.ran,
            "message": backtest.message,
            "start": backtest.start,
            "end": backtest.end,
            "days": backtest.n_days,
            "rebalances": backtest.n_rebalances,
            "failed_rebalances": backtest.failed_rebalances,
            "train_days": backtest.train_days,
            "rebalance_days": backtest.rebalance_days,
            "average_turnover": backtest.average_turnover,
            "strategy": backtest.strategy_metrics,
            "naive_mix": backtest.baseline_metrics,
            "benchmark": backtest.benchmark_metrics,
            "edge": backtest.edge,
        }

    def _backtest_rows(self, result: RebalancingResult) -> list[tuple[str, str, str, str]]:
        """Rows of (metric, strategy, naive mix, benchmark) for the backtest."""
        backtest = result.backtest
        rows = []
        for key, label, fmt in self.BACKTEST_METRICS:
            columns = [
                fmt.format(metrics[key]) if key in metrics else "-"
                for metrics in (
                    backtest.strategy_metrics,
                    backtest.baseline_metrics,
                    backtest.benchmark_metrics,
                )
            ]
            rows.append((label, *columns))
        return rows

    @staticmethod
    def _backtest_period(result: RebalancingResult) -> str:
        """One-line description of what the backtest covered."""
        backtest = result.backtest
        text = (
            f"{backtest.n_days} out-of-sample trading days "
            f"({backtest.start} to {backtest.end}), re-optimized every "
            f"{backtest.rebalance_days} days ({backtest.n_rebalances} times), "
            f"average turnover {backtest.average_turnover:.1%} per rebalance."
        )
        if backtest.failed_rebalances:
            text += (
                f" {backtest.failed_rebalances} re-optimizations failed and "
                "kept the previous weights."
            )
        return text

    @staticmethod
    def _backtest_summary(result: RebalancingResult) -> list[str]:
        """Out-of-sample comparison for the recommendation, if available."""
        backtest = result.backtest
        if backtest is None or not backtest.ran:
            return []
        strategy = backtest.strategy_metrics.get("sharpe_ratio", 0.0)
        naive = backtest.baseline_metrics.get("sharpe_ratio", 0.0)
        verdict = "ahead of" if strategy > naive else "behind"
        lines = [
            f"Out of sample, this strategy's Sharpe ratio was {strategy:.3f}, "
            f"{verdict} {naive:.3f} for a naive mix of the same ETFs."
        ]
        edge = backtest.edge
        if edge:
            sure = edge["sharpe_low"] > 0 or edge["sharpe_high"] < 0
            lines.append(
                f"The 95% range of that difference is {edge['sharpe_low']:+.2f} to "
                f"{edge['sharpe_high']:+.2f}, "
                + ("so it is unlikely to be chance alone." if sure else "so it could be chance.")
            )
        return lines

    def _backtest_markdown(self, result: RebalancingResult) -> list[str]:
        """Backtest section of the markdown report."""
        backtest = result.backtest
        if backtest is None:
            return []
        lines = ["## Out-of-Sample Backtest", ""]
        if not backtest.ran:
            return lines + [f"*{backtest.message}*", ""]
        lines.extend([
            self._backtest_period(result),
            "",
            "| Metric | Strategy | Naive Mix | Benchmark |",
            "|--------|----------|-----------|-----------|",
        ])
        for row in self._backtest_rows(result):
            lines.append("| " + " | ".join(row) + " |")
        lines.extend(["", f"*{backtest.message}*", ""])
        return lines

    def _print_backtest(self, result: RebalancingResult) -> None:
        """Print the out-of-sample backtest."""
        backtest = result.backtest
        if backtest is None:
            return
        if not backtest.ran:
            self.console.print(f"[yellow]Backtest skipped: {backtest.message}[/yellow]")
            self.console.print()
            return

        table = Table(
            title="Out-of-Sample Backtest",
            caption=f"{self._backtest_period(result)} {backtest.message}",
            border_style="blue",
        )
        table.add_column("Metric", style="dim")
        table.add_column("Strategy", justify="right", style="bold")
        table.add_column("Naive Mix", justify="right")
        table.add_column("Benchmark", justify="right")
        for row in self._backtest_rows(result):
            table.add_row(*row)

        self.console.print(table)
        self.console.print()

    @staticmethod
    def _hold_reason(result: RebalancingResult) -> str:
        """Explain why no rebalancing is recommended."""
        if result.rebalance_reasons:
            return (
                " ".join(result.rebalance_reasons)
                + " However, no trade is large enough or worth its cost, "
                "so there is nothing to do."
            )
        return (
            f"Drift of the invested holdings ({result.drift:.1%}) is below the "
            f"{result.rebalance_threshold:.1%} threshold and uninvested cash "
            f"({result.idle_cash_weight:.1%}) is below "
            f"{result.cash_threshold:.1%}. No rebalancing needed."
        )

    @staticmethod
    def _shares_text(shares: float) -> str:
        """Format a share count, keeping the fraction when there is one."""
        shares = abs(shares)
        if shares == int(shares):
            return f"{int(shares):,}"
        return f"{shares:,.4f}"

    @staticmethod
    def _target_cash_weight(result: RebalancingResult) -> float:
        """Share of the target portfolio that is not invested."""
        invested = sum(w for t, w in result.target_weights.items() if t != "_CASH")
        return max(0.0, 1.0 - invested)

    @staticmethod
    def _history_text(result: RebalancingResult) -> str:
        """Describe the return history the estimates are based on."""
        if not result.estimation_days:
            return "N/A"
        return (
            f"{result.estimation_days} trading days "
            f"({result.estimation_start} to {result.estimation_end})"
        )

    def _generate_text(self, result: RebalancingResult) -> None:
        """Generate rich text report.

        Args:
            result: RebalancingResult from RebalancingEngine.
        """
        # Header
        self.console.print()
        self.console.print(
            Panel.fit(
                "[bold cyan]Portfolio Rebalancing Report[/bold cyan]",
                border_style="cyan",
            )
        )
        self.console.print()

        # Summary Section
        self._print_summary(result)

        # Optimization Result
        self._print_optimization_result(result)

        # Asset Allocation
        self._print_allocation(result)

        # Portfolio Weights
        self._print_weights(result)

        # Recommended Trades
        self._print_trades(result)

        # Transaction Costs
        self._print_costs(result)

        # Out-of-sample backtest
        self._print_backtest(result)

        # Risk Metrics Comparison
        self._print_metrics(result)

        # Recommendation
        self._print_recommendation(result)

    def _print_summary(self, result: RebalancingResult) -> None:
        """Print summary section."""
        table = Table(title="Summary", show_header=False, border_style="blue")
        table.add_column("Metric", style="dim")
        table.add_column("Value", style="bold")

        table.add_row("Portfolio Value", f"${result.portfolio_value:,.2f}")
        table.add_row("Drift of Invested Holdings", f"{result.drift:.2%}")
        table.add_row("Rebalance Threshold", f"{result.rebalance_threshold:.2%}")
        table.add_row("Uninvested Cash", f"{result.idle_cash_weight:.2%}")
        table.add_row("Cash Threshold", f"{result.cash_threshold:.2%}")
        table.add_row(
            "Rebalancing Recommended",
            "[green]Yes[/green]" if result.should_rebalance else "[yellow]No[/yellow]",
        )
        table.add_row(
            "Total Transaction Cost", f"${result.total_transaction_cost:,.2f}"
        )
        table.add_row(
            "Cost as % of Portfolio",
            f"{result.total_transaction_cost / result.portfolio_value * 100:.4f}%"
            if result.portfolio_value > 0
            else "N/A",
        )
        table.add_row("Cash After Trades", f"${result.residual_cash:,.2f}")
        table.add_row(
            "Realized Gains from Sales", f"${result.realized_gains:,.2f}"
        )
        table.add_row("Estimated Tax", f"${result.estimated_tax:,.2f}")
        table.add_row("History Used", self._history_text(result))

        self.console.print(table)
        self.console.print()

        if result.excluded_tickers:
            excluded = Table(title="Excluded Tickers", border_style="yellow")
            excluded.add_column("Ticker", style="cyan")
            excluded.add_column("Reason")
            for ticker, reason in sorted(result.excluded_tickers.items()):
                excluded.add_row(ticker, reason)
            self.console.print(excluded)
            self.console.print()

    def _print_optimization_result(self, result: RebalancingResult) -> None:
        """Print optimization result section."""
        opt = result.optimization_result

        status_style = "green" if opt.success else "red"
        status_text = "Success" if opt.success else "Failed"

        table = Table(title="Optimization Result", border_style="blue")
        table.add_column("Metric", style="dim")
        table.add_column("Value", style="bold")

        table.add_row("Status", f"[{status_style}]{status_text}[/{status_style}]")
        table.add_row("Message", opt.message)
        table.add_row("Expected Annual Return", f"{opt.expected_return:.2%}")
        table.add_row("Expected Volatility", f"{opt.expected_volatility:.2%}")
        table.add_row("Sharpe Ratio", f"{opt.sharpe_ratio:.3f}")

        self.console.print(table)
        self.console.print()

    def _print_allocation(self, result: RebalancingResult) -> None:
        """Print asset allocation comparison."""
        table = Table(title="Asset Allocation", border_style="blue")
        table.add_column("Asset Class", style="cyan")
        table.add_column("Current", justify="right")
        table.add_column("Target", justify="right")
        table.add_column("Difference", justify="right")

        all_classes = set(result.current_allocation_by_class.keys()) | set(
            result.target_allocation_by_class.keys()
        )

        for ac in sorted(all_classes):
            current = result.current_allocation_by_class.get(ac, 0.0)
            target = result.target_allocation_by_class.get(ac, 0.0)
            diff = target - current

            diff_style = "green" if diff >= 0 else "red"
            diff_text = f"[{diff_style}]{diff:+.2%}[/{diff_style}]"

            table.add_row(ac.title(), f"{current:.2%}", f"{target:.2%}", diff_text)

        self.console.print(table)
        self.console.print()

    def _print_weights(self, result: RebalancingResult) -> None:
        """Print portfolio weights."""
        table = Table(title="Portfolio Weights", border_style="blue")
        table.add_column("Ticker", style="cyan")
        table.add_column("Current", justify="right")
        table.add_column("Target", justify="right")
        table.add_column("Change", justify="right")

        all_tickers = set(result.current_weights.keys()) | set(
            result.target_weights.keys()
        )

        for ticker in sorted(all_tickers):
            if ticker == "_CASH":
                continue

            current = result.current_weights.get(ticker, 0.0)
            target = result.target_weights.get(ticker, 0.0)

            # Skip if both are zero
            if current < 0.001 and target < 0.001:
                continue

            diff = target - current
            diff_style = "green" if diff >= 0 else "red"
            diff_text = f"[{diff_style}]{diff:+.2%}[/{diff_style}]"

            table.add_row(ticker, f"{current:.2%}", f"{target:.2%}", diff_text)

        # Add cash row if present
        cash_current = result.current_weights.get("_CASH", 0.0)
        cash_target = self._target_cash_weight(result)
        if cash_current > 0.001 or cash_target > 0.001:
            diff = cash_target - cash_current
            diff_style = "green" if diff >= 0 else "red"
            table.add_row(
                "[dim]Cash[/dim]",
                f"{cash_current:.2%}",
                f"{cash_target:.2%}",
                f"[{diff_style}]{diff:+.2%}[/{diff_style}]",
            )

        self.console.print(table)
        self.console.print()

    def _print_trades(self, result: RebalancingResult) -> None:
        """Print recommended trades."""
        if not result.trades:
            self.console.print("[dim]No trades recommended.[/dim]")
            self.console.print()
            return

        table = Table(title="Recommended Trades", border_style="blue")
        table.add_column("Action", style="bold")
        table.add_column("Ticker", style="cyan")
        table.add_column("Shares", justify="right")
        table.add_column("Price", justify="right")
        table.add_column("Value", justify="right")

        # Sort: sells first, then buys
        sorted_trades = sorted(result.trades, key=lambda t: (t.is_buy, t.ticker))

        for trade in sorted_trades:
            action = "[green]BUY[/green]" if trade.is_buy else "[red]SELL[/red]"
            shares_text = self._shares_text(trade.shares)

            table.add_row(
                action,
                trade.ticker,
                shares_text,
                f"${trade.price:,.2f}",
                f"${trade.value:,.2f}",
            )

        self.console.print(table)
        self.console.print()

    def _print_costs(self, result: RebalancingResult) -> None:
        """Print transaction costs breakdown."""
        if not result.trade_costs:
            return

        table = Table(title="Transaction Costs", border_style="blue")
        table.add_column("Ticker", style="cyan")
        table.add_column("Commission", justify="right")
        table.add_column("Spread", justify="right")
        table.add_column("Impact", justify="right")
        table.add_column("Total", justify="right", style="bold")

        total_commission = 0.0
        total_spread = 0.0
        total_impact = 0.0

        for cost in result.trade_costs:
            table.add_row(
                cost.ticker,
                f"${cost.commission:,.2f}",
                f"${cost.spread_cost:,.2f}",
                f"${cost.market_impact:,.2f}",
                f"${cost.total:,.2f}",
            )
            total_commission += cost.commission
            total_spread += cost.spread_cost
            total_impact += cost.market_impact

        # Add totals row
        table.add_row(
            "[bold]TOTAL[/bold]",
            f"[bold]${total_commission:,.2f}[/bold]",
            f"[bold]${total_spread:,.2f}[/bold]",
            f"[bold]${total_impact:,.2f}[/bold]",
            f"[bold]${result.total_transaction_cost:,.2f}[/bold]",
        )

        self.console.print(table)
        self.console.print()

        # Expense ratio comparison
        expense_table = Table(title="Expense Ratios", border_style="blue")
        expense_table.add_column("Portfolio", style="dim")
        expense_table.add_column("Expense Ratio", justify="right")
        expense_table.add_column("Annual Cost", justify="right")

        current_annual = result.portfolio_value * result.current_expense_ratio
        projected_annual = result.portfolio_value * result.projected_expense_ratio

        expense_table.add_row(
            "Current",
            f"{result.current_expense_ratio:.4%}",
            f"${current_annual:,.2f}",
        )
        expense_table.add_row(
            "Projected",
            f"{result.projected_expense_ratio:.4%}",
            f"${projected_annual:,.2f}",
        )

        savings = current_annual - projected_annual
        if savings > 0:
            expense_table.add_row(
                "[green]Annual Savings[/green]",
                "",
                f"[green]${savings:,.2f}[/green]",
            )

        self.console.print(expense_table)
        self.console.print()

    def _print_metrics(self, result: RebalancingResult) -> None:
        """Print risk metrics comparison."""
        table = Table(
            title="Risk Metrics Comparison (in-sample)",
            caption="Same history the optimizer was fitted on; projected is optimistic",
            border_style="blue",
        )
        table.add_column("Metric", style="dim")
        table.add_column("Current", justify="right")
        table.add_column("Projected", justify="right")
        table.add_column("Change", justify="right")

        metrics_display = [
            ("annualized_return", "Annual Return", True),
            ("annualized_volatility", "Volatility", False),
            ("sharpe_ratio", "Sharpe Ratio", True),
            ("sortino_ratio", "Sortino Ratio", True),
            ("max_drawdown", "Max Drawdown", False),
            ("cvar_95", "CVaR (95%)", False),
            ("beta", "Beta", None),
            ("alpha", "Alpha", True),
        ]

        for key, label, higher_is_better in metrics_display:
            current_val = result.current_metrics.get(key)
            projected_val = result.projected_metrics.get(key)

            if current_val is None or projected_val is None:
                continue

            diff = projected_val - current_val

            # Determine if improvement
            if higher_is_better is None:
                diff_style = "dim"
            elif higher_is_better:
                diff_style = "green" if diff > 0 else "red"
            else:
                diff_style = "green" if diff < 0 else "red"

            # Format values
            if "ratio" in key.lower() or key in ("beta", "alpha"):
                current_str = f"{current_val:.3f}"
                projected_str = f"{projected_val:.3f}"
                diff_str = f"{diff:+.3f}"
            else:
                current_str = f"{current_val:.2%}"
                projected_str = f"{projected_val:.2%}"
                diff_str = f"{diff:+.2%}"

            table.add_row(
                label,
                current_str,
                projected_str,
                f"[{diff_style}]{diff_str}[/{diff_style}]",
            )

        self.console.print(table)
        self.console.print()

    def _print_recommendation(self, result: RebalancingResult) -> None:
        """Print final recommendation."""
        if not result.optimization_result.success:
            message = Text()
            message.append("Recommendation: ", style="bold")
            message.append("NO RECOMMENDATION\n\n", style="bold red")
            message.append(
                "The optimization did not produce a portfolio, "
                "so no trades are proposed.\n"
            )
            message.append(f"Reason: {result.optimization_result.message}")

            self.console.print(Panel(message, border_style="red"))
        elif result.should_rebalance:
            improvement = (
                result.projected_metrics.get("sharpe_ratio", 0)
                - result.current_metrics.get("sharpe_ratio", 0)
            )

            message = Text()
            message.append("Recommendation: ", style="bold")
            message.append("REBALANCE\n\n", style="bold green")
            for reason in result.rebalance_reasons:
                message.append(f"{reason}\n")
            message.append(
                f"Transaction cost: ${result.total_transaction_cost:.2f} "
                f"({result.total_transaction_cost / result.portfolio_value * 100:.3f}% of portfolio)\n"
            )
            message.append(f"In-sample Sharpe change: {improvement:+.3f}")
            for line in self._backtest_summary(result):
                message.append(f"\n{line}")

            self.console.print(Panel(message, border_style="green"))
        else:
            message = Text()
            message.append("Recommendation: ", style="bold")
            message.append("HOLD\n\n", style="bold yellow")
            message.append(self._hold_reason(result))

            self.console.print(Panel(message, border_style="yellow"))

        self.console.print()



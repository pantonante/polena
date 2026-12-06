"""Transaction cost modeling for portfolio rebalancing."""

from dataclasses import dataclass, field


@dataclass
class TradeOrder:
    """Represents a single trade order.

    Attributes:
        ticker: Ticker symbol.
        shares: Number of shares (positive for buy, negative for sell).
        price: Current price per share.
        value: Absolute dollar value of trade.
    """

    ticker: str
    shares: float
    price: float

    @property
    def value(self) -> float:
        """Absolute dollar value of trade."""
        return abs(self.shares * self.price)

    @property
    def is_buy(self) -> bool:
        """Whether this is a buy order."""
        return self.shares > 0

    @property
    def is_sell(self) -> bool:
        """Whether this is a sell order."""
        return self.shares < 0


@dataclass
class TradeCost:
    """Breakdown of costs for a single trade.

    Attributes:
        ticker: Ticker symbol.
        commission: Fixed commission cost.
        spread_cost: Cost due to bid-ask spread.
        market_impact: Estimated market impact cost.
        total: Total transaction cost.
    """

    ticker: str
    commission: float
    spread_cost: float
    market_impact: float

    @property
    def total(self) -> float:
        """Total transaction cost."""
        return self.commission + self.spread_cost + self.market_impact


@dataclass
class TransactionCostModel:
    """Models transaction costs for portfolio rebalancing.

    Implements a comprehensive cost model including:
    1. Fixed commission per trade
    2. Bid-ask spread (proportional to trade value)
    3. Market impact (for large orders relative to volume)

    Attributes:
        commission_per_trade: Fixed commission per trade in dollars.
        spread_bps: Bid-ask spread in basis points.
        impact_coefficient: Market impact coefficient (typically 0.1-0.5).
        min_trade_value: Minimum trade size to execute.
    """

    commission_per_trade: float = 0.0
    spread_bps: float = 5.0  # 5 basis points = 0.05%
    impact_coefficient: float = 0.1
    min_trade_value: float = 100.0
    avg_daily_volumes: dict[str, int] = field(default_factory=dict)

    def set_volumes(self, volumes: dict[str, int]) -> None:
        """Set average daily volumes for tickers.

        Args:
            volumes: Dictionary mapping ticker to average daily volume.
        """
        self.avg_daily_volumes = volumes

    def calculate_spread_cost(self, trade_value: float) -> float:
        """Calculate cost due to bid-ask spread.

        Args:
            trade_value: Absolute dollar value of trade.

        Returns:
            Spread cost in dollars.
        """
        return trade_value * (self.spread_bps / 10000)

    def calculate_market_impact(
        self,
        trade_value: float,
        ticker: str,
        price: float,
    ) -> float:
        """Calculate market impact cost.

        Uses square-root market impact model:
            Impact = coefficient * sigma * sqrt(Q / V)

        where Q is trade size and V is average daily volume.

        For simplicity, we assume sigma (volatility) is captured in coefficient.

        Args:
            trade_value: Absolute dollar value of trade.
            ticker: Ticker symbol.
            price: Current price per share.

        Returns:
            Market impact cost in dollars.
        """
        adv = self.avg_daily_volumes.get(ticker, 0)

        if adv <= 0 or price <= 0:
            # No volume data, assume minimal impact
            return 0.0

        # Convert to shares
        trade_shares = trade_value / price
        adv_value = adv * price

        # Participation rate
        participation = trade_value / adv_value if adv_value > 0 else 0

        # Square root market impact model
        if participation > 0:
            impact_pct = self.impact_coefficient * (participation ** 0.5)
            return trade_value * impact_pct
        return 0.0

    def calculate_trade_cost(self, order: TradeOrder) -> TradeCost:
        """Calculate total cost for a single trade.

        Args:
            order: Trade order to cost.

        Returns:
            TradeCost breakdown.
        """
        trade_value = order.value

        commission = self.commission_per_trade if trade_value > 0 else 0.0
        spread = self.calculate_spread_cost(trade_value)
        impact = self.calculate_market_impact(
            trade_value, order.ticker, order.price
        )

        return TradeCost(
            ticker=order.ticker,
            commission=commission,
            spread_cost=spread,
            market_impact=impact,
        )

    def calculate_total_costs(
        self, orders: list[TradeOrder]
    ) -> tuple[list[TradeCost], float]:
        """Calculate total costs for a list of trades.

        Args:
            orders: List of trade orders.

        Returns:
            Tuple of (list of TradeCost, total cost).
        """
        costs = [self.calculate_trade_cost(order) for order in orders]
        total = sum(c.total for c in costs)
        return costs, total

    def filter_small_trades(
        self, orders: list[TradeOrder]
    ) -> list[TradeOrder]:
        """Filter out trades below minimum value threshold.

        Args:
            orders: List of trade orders.

        Returns:
            Filtered list with only significant trades.
        """
        return [o for o in orders if o.value >= self.min_trade_value]

    def calculate_annual_expense_drag(
        self,
        portfolio_value: float,
        expense_ratios: dict[str, float],
        weights: dict[str, float],
    ) -> float:
        """Calculate annual expense ratio drag on portfolio.

        Args:
            portfolio_value: Total portfolio value.
            expense_ratios: Mapping of ticker to expense ratio.
            weights: Portfolio weights by ticker.

        Returns:
            Annual expense cost in dollars.
        """
        weighted_expense = sum(
            weights.get(ticker, 0) * expense_ratios.get(ticker, 0)
            for ticker in weights
        )
        return portfolio_value * weighted_expense

    def calculate_rebalancing_trades(
        self,
        current_shares: dict[str, float],
        target_weights: dict[str, float],
        portfolio_value: float,
        prices: dict[str, float],
        cash: float,
    ) -> tuple[list[TradeOrder], float]:
        """Calculate whole-share trades that the available cash can pay for.

        Rounding each ticker separately can ask for more cash than there is.
        Instead, every position is first rounded down to whole shares, and
        the cash left over is then spent one share at a time on whichever
        ticker is furthest below its target. Trades smaller than
        ``min_trade_value`` are skipped and the rest is recomputed around
        the positions that stay put. Transaction costs are paid from cash,
        which never goes negative.

        Args:
            current_shares: Shares currently held, by ticker.
            target_weights: Target portfolio weights.
            portfolio_value: Total portfolio value including cash.
            prices: Current prices by ticker.
            cash: Cash currently available.

        Returns:
            Tuple of (trade orders, cash left after the trades and their costs).
        """
        tickers = sorted(
            (set(current_shares) | {t for t, w in target_weights.items() if w > 0})
            - {"_CASH"}
        )
        # A ticker without a price cannot be traded and keeps its position.
        tradable = [t for t in tickers if prices.get(t, 0.0) > 0]
        held = {t: float(current_shares.get(t, 0.0)) for t in tradable}
        target_value = {
            t: max(0.0, target_weights.get(t, 0.0)) * portfolio_value for t in tradable
        }

        def orders_for(shares: dict[str, float]) -> list[TradeOrder]:
            return [
                TradeOrder(ticker=t, shares=shares[t] - held[t], price=prices[t])
                for t in tradable
                if abs(shares[t] - held[t]) > 1e-9
            ]

        def cash_after(shares: dict[str, float]) -> float:
            orders = orders_for(shares)
            spent = sum(o.shares * o.price for o in orders)
            return cash - spent - self.calculate_total_costs(orders)[1]

        def shortfall(shares: dict[str, float], ticker: str) -> float:
            return target_value[ticker] - shares[ticker] * prices[ticker]

        frozen: set[str] = set()
        while True:
            shares = dict(held)
            active = [t for t in tradable if t not in frozen]
            for t in active:
                # A position being closed is sold in full, fraction included.
                if target_value[t] <= 0:
                    shares[t] = 0.0
                else:
                    shares[t] = float(int(target_value[t] / prices[t] + 1e-9))

            # Spend what is left on the tickers furthest below target.
            while True:
                affordable = []
                for t in active:
                    gap = shortfall(shares, t)
                    if gap < prices[t] / 2:
                        continue
                    trial = dict(shares)
                    trial[t] += 1.0
                    if cash_after(trial) >= 0:
                        affordable.append((gap, t))
                if not affordable:
                    break
                shares[max(affordable)[1]] += 1.0

            # Positions held above target because their trade was skipped can
            # leave too little cash. Trim the buys closest to their target.
            while cash_after(shares) < 0:
                buys = [t for t in active if shares[t] - held[t] >= 1.0]
                if not buys:
                    break
                shares[min(buys, key=lambda t: shortfall(shares, t))] -= 1.0

            too_small = {
                o.ticker for o in orders_for(shares) if o.value < self.min_trade_value
            }
            if not too_small:
                break
            frozen |= too_small

        return orders_for(shares), cash_after(shares)

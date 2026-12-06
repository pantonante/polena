# Polena - Robo Advisor for Portfolio Rebalancing

A sophisticated robo-advisor CLI tool for rebalancing ETF and stock portfolios using modern portfolio optimization techniques.

## Features

- **Multiple Optimization Strategies**
  - Mean-Variance (Markowitz) optimization with max Sharpe ratio or risk aversion modes
  - Risk Parity with equal risk per asset class, split equally among the ETFs in each class
  - Minimum CVaR (Conditional Value at Risk) for tail risk optimization

- **Comprehensive Risk Metrics**
  - Sharpe ratio, Sortino ratio, Calmar ratio
  - VaR and CVaR at configurable confidence levels
  - Maximum drawdown, beta, alpha, tracking error

- **Transaction Cost Modeling**
  - Fixed commissions per trade
  - Bid-ask spread estimation
  - Market impact modeling for large orders
  - Minimum trade size filtering
  - Whole-share orders sized to the cash available, so the trade list never overspends

- **Best Practices**
  - ETF expense ratio consideration
  - Asset class allocation constraints
  - Rebalancing threshold to avoid over-trading
  - Position limits (min/max weights)

## Installation

```bash
# Clone the repository
cd polena

# Install dependencies using uv
uv sync
```

## Quick Start

```bash
# Basic rebalancing with 80% equity, 20% bonds
python main.py \
  --portfolio data/sample_portfolio.json \
  --etfs data/sample_etfs.json \
  --allocation "equity:0.8,bond:0.2"
```

## Usage

### Command Line Arguments

#### Required Arguments

| Argument | Description |
|----------|-------------|
| `--portfolio` | Path to current portfolio JSON file |
| `--etfs` | Path to ETF universe JSON file |
| `--allocation` | Target asset class allocation (e.g., `equity:0.8,bond:0.2`) |

#### Optimizer Selection

| Argument | Default | Description |
|----------|---------|-------------|
| `--optimizer` | `mean_variance` | Optimization method: `mean_variance`, `risk_parity`, or `min_cvar` |

#### Risk Parameters

| Argument | Default | Description |
|----------|---------|-------------|
| `--risk-free-rate` | 0.05 | Annual risk-free rate |
| `--lookback-years` | 3 | Years of historical data for analysis |
| `--min-history-days` | 252 | Minimum trading days of history an ETF needs to be optimized. Younger ETFs are excluded and listed in the report, so they cannot shorten the history used for the others |
| `--cvar-confidence` | 0.95 | CVaR confidence level (e.g., 0.95 for 95%) |

| `--max-correlation` | 0.95 | ETFs correlated above this with a preferred ETF are treated as duplicates and excluded (listed in the report). Preference goes to required tickers, then current holdings, then lower expense ratio and higher volume. `1.0` disables |

#### Estimation Parameters

| Argument | Default | Description |
|----------|---------|-------------|
| `--return-estimator` | `shrunk` | `shrunk` blends historical mean returns with a prior in which every asset has the same Sharpe ratio; `historical` uses the raw means |
| `--prior-sharpe` | 0.3 | Annual Sharpe ratio assumed by the return prior |
| `--prior-years` | 10 | Years of data the return prior is worth. The prior gets weight `prior_years / (prior_years + years of history)`, so higher values trust historical means less |
| `--no-covariance-shrinkage` | off | Use the raw sample covariance instead of Ledoit-Wolf correlation shrinkage |

#### Mean-Variance Parameters

| Argument | Default | Description |
|----------|---------|-------------|
| `--risk-aversion` | 1.0 | Risk aversion coefficient λ (higher = more conservative) |
| `--mvo-mode` | `max_sharpe` | Mode: `max_sharpe` or `risk_aversion` |

#### Risk Parity Parameters

| Argument | Default | Description |
|----------|---------|-------------|
| `--target-volatility` | None | Target annualized volatility. If the risk parity portfolio is more volatile, it is scaled down and the rest held as cash. Leverage is never used, so a target above the portfolio's volatility changes nothing |

#### CVaR Parameters

| Argument | Default | Description |
|----------|---------|-------------|
| `--min-expected-return` | 0.0 | Minimum expected annual return constraint |
| `--cvar-min-tail-obs` | 20 | Minimum days that must fall in the CVaR tail. At 95% confidence this needs 400 days of history; with less the optimization is refused instead of fitting a handful of bad days |

#### Transaction Cost Parameters

| Argument | Default | Description |
|----------|---------|-------------|
| `--commission-per-trade` | 0.0 | Fixed commission per trade ($) |
| `--spread-bps` | 5.0 | Estimated bid-ask spread (basis points) |
| `--min-trade-value` | 100.0 | Minimum trade size ($) |
| `--tax-rate` | 0.0 | Tax rate on realized capital gains, applied to each holding's gain over its cost basis. Use 0 for a tax-advantaged account |
| `--cost-horizon-years` | 1.0 | Years over which one-off trading costs and taxes are spread when weighed against annual expected return. Longer horizons make trading cheaper relative to its benefit |
| `--sell-outside-universe` | off | Sell holdings that are not in the ETF universe. By default they remain candidates and are sold only if it is worth the cost |

Mean-Variance and Minimum CVaR start from the current portfolio: the spread on every trade and the tax on selling a holding at a gain are subtracted from the objective, so a trade happens only when its benefit exceeds its cost. Risk Parity has no return objective to weigh costs against and ignores them. A holding with too little history to optimize is left untouched.

#### Backtest Parameters

Every run includes a walk-forward backtest. The strategy is re-optimized at each rebalance date using only the data available up to that date, then held until the next one. The resulting out-of-sample returns are compared with a naive mix (each asset class at its target, split equally among its ETFs) rebalanced on the same dates at the same cost, and with the benchmark. The risk metrics elsewhere in the report are in-sample: they describe the same days the optimizer was fitted on.

| Argument | Default | Description |
|----------|---------|-------------|
| `--no-backtest` | off | Skip the backtest |
| `--backtest-train-days` | 252 | History required before the first backtest optimization. The backtest needs more history than this to have anything to test, so use `--lookback-years` of 3 or more |
| `--backtest-rebalance-days` | 63 | Trading days between backtest rebalances |

#### Constraint Parameters

| Argument | Default | Description |
|----------|---------|-------------|
| `--rebalance-threshold` | 0.05 | Minimum drift that triggers rebalancing. Drift is the largest gap between the asset class mix of the invested holdings (cash excluded) and the target mix |
| `--cash-threshold` | 0.02 | Minimum share of the portfolio in uninvested cash that triggers investing it, independently of drift |
| `--allocation-tolerance` | 0.05 | Allowed deviation from target allocation |
| `--min-position-weight` | 0.0 | Minimum weight of any position held. Positions that would be smaller are dropped and the rest re-optimized |
| `--max-position-weight` | 0.25 | Maximum weight for any position. Needs enough ETFs per asset class to reach each target (e.g. at least 4 equity ETFs for 80% equity) |
| `--min-positions` | 1 | Minimum number of positions to hold |
| `--max-positions` | unlimited | Maximum number of positions. The smallest are dropped until the limit is met |
| `--require` | none | Comma-separated tickers that must be held |
| `--exclude` | none | Comma-separated tickers that must not be held |

#### Output

Reports are always written to the `output/` folder (created if missing) as `report_MM_YYYY.json` and `report_MM_YYYY.md` (e.g. `output/report_01_2025.json`, `output/report_01_2025.md`).

| Argument | Default | Description |
|----------|---------|-------------|
| `--output` | `text` | Terminal output format: `text` or `json` |

## Examples

### Mean-Variance Optimization (Max Sharpe)

```bash
python main.py \
  --portfolio data/sample_portfolio.json \
  --etfs data/sample_etfs.json \
  --allocation "equity:0.7,bond:0.3" \
  --optimizer mean_variance \
  --mvo-mode max_sharpe \
  --lookback-years 5
```

### Mean-Variance with Risk Aversion

```bash
python main.py \
  --portfolio data/sample_portfolio.json \
  --etfs data/sample_etfs.json \
  --allocation "equity:0.6,bond:0.4" \
  --optimizer mean_variance \
  --mvo-mode risk_aversion \
  --risk-aversion 2.5
```

### Risk Parity

```bash
python main.py \
  --portfolio data/sample_portfolio.json \
  --etfs data/sample_etfs.json \
  --allocation "equity:0.6,bond:0.4" \
  --optimizer risk_parity \
  --target-volatility 0.12
```

### Minimum CVaR

```bash
python main.py \
  --portfolio data/sample_portfolio.json \
  --etfs data/sample_etfs.json \
  --allocation "equity:0.7,bond:0.3" \
  --optimizer min_cvar \
  --cvar-confidence 0.95 \
  --min-expected-return 0.06
```

### With Transaction Costs

```bash
python main.py \
  --portfolio data/sample_portfolio.json \
  --etfs data/sample_etfs.json \
  --allocation "equity:0.8,bond:0.2" \
  --commission-per-trade 4.95 \
  --spread-bps 10 \
  --min-trade-value 500
```

### JSON Output to Terminal

```bash
# Print JSON to terminal (report files are still written to output/)
python main.py \
  --portfolio data/sample_portfolio.json \
  --etfs data/sample_etfs.json \
  --allocation "equity:0.8,bond:0.2" \
  --output json
```

## Data Formats

### Portfolio JSON

```json
{
  "holdings": [
    {"ticker": "VTI", "shares": 100, "cost_basis_per_share": 200.0},
    {"ticker": "BND", "shares": 50, "cost_basis_per_share": 80.0}
  ],
  "cash": 5000.0
}
```

### ETF Universe JSON

```json
{
  "etfs": [
    {
      "ticker": "VTI",
      "name": "Vanguard Total Stock Market ETF",
      "asset_class": "equity",
      "expense_ratio": 0.0003,
      "avg_daily_volume": 5000000
    },
    {
      "ticker": "BND",
      "name": "Vanguard Total Bond Market ETF",
      "asset_class": "bond",
      "expense_ratio": 0.0003,
      "avg_daily_volume": 8000000
    }
  ]
}
```

### Asset Classes

The following asset classes are supported:
- `equity` - Stocks and equity ETFs
- `bond` - Fixed income ETFs
- `real_estate` - REIT ETFs
- `commodity` - Commodity ETFs

## Architecture

```
robo_advisor/
├── models/           # Data models (Portfolio, ETFUniverse, Constraints)
├── data/             # Data fetching (yfinance) and estimation window selection
├── analytics/        # Risk metrics, returns, shrinkage estimators, duplicate detection
├── optimization/     # Portfolio optimizers (convex programs solved with cvxpy)
├── costs/            # Transaction cost modeling and whole-share trade sizing
├── backtest.py       # Walk-forward out-of-sample backtest
├── engine.py         # Orchestration engine
└── report.py         # Report generation
```

## Optimization Strategy Guide

This section provides detailed guidance on each supported optimization strategy to help decision makers choose the right approach for their investment goals.

---

### 1. Mean-Variance (Markowitz) Optimization

#### Description

Mean-Variance Optimization (MVO) is the foundational modern portfolio theory approach developed by Harry Markowitz in 1952. It constructs portfolios by finding the optimal trade-off between expected return and risk (measured by volatility/standard deviation).

The optimizer supports two modes:
- **Max Sharpe Ratio**: Finds the portfolio with the highest risk-adjusted return (return per unit of risk)
- **Risk Aversion**: Maximizes a utility function `U = E[R] - (λ/2) × σ²` where λ controls how much you penalize risk

#### How It Works

1. Estimates expected returns from historical data
2. Calculates the covariance matrix to capture asset correlations
3. Finds weights that either maximize Sharpe ratio or maximize utility given your risk aversion

#### Pros

| Advantage | Explanation |
|-----------|-------------|
| **Theoretically sound** | Nobel Prize-winning framework with strong mathematical foundation |
| **Intuitive risk-return tradeoff** | Directly balances the two things investors care about most |
| **Customizable risk tolerance** | Risk aversion parameter allows precise control over aggressiveness |
| **Well-understood** | Decades of academic research and industry adoption |
| **Efficient frontier** | Guarantees you're on the efficient frontier (no free lunch left on the table) |

#### Cons

| Disadvantage | Explanation |
|--------------|-------------|
| **Sensitive to inputs** | Small changes in expected returns can cause large weight changes |
| **Estimation error** | Historical returns may not predict future returns well |
| **Concentrated portfolios** | Can produce extreme weights if unconstrained |
| **Ignores higher moments** | Only considers mean and variance, not skewness or tail risks |
| **Garbage in, garbage out** | Results are only as good as your return/covariance estimates |

#### When to Use

- **Best for**: Investors with clear return expectations and willingness to accept volatility as the primary risk measure
- **Investment horizon**: Medium to long-term (3+ years)
- **Market conditions**: Works best in normal market conditions with stable correlations
- **Investor profile**: Sophisticated investors who understand and accept estimation uncertainty

#### Key Parameters

| Parameter | Recommendation |
|-----------|---------------|
| `--mvo-mode max_sharpe` | Use when you want the best risk-adjusted returns and don't have a specific risk budget |
| `--mvo-mode risk_aversion` | Use when you have a specific risk tolerance to express |
| `--risk-aversion` | Low (0.5-1): Aggressive. Medium (1-3): Balanced. High (3-5+): Conservative |
| `--lookback-years` | 3-5 years typically; longer for stability, shorter for relevance |

#### Example Use Cases

- Retirement portfolios with target return objectives
- Institutional investors with defined risk budgets
- Tactical allocation adjustments based on market views

---

### 2. Risk Parity

#### Description

Risk Parity allocates portfolio weights so that risk, rather than dollars, is spread evenly. Risk is budgeted in two levels: asset classes share portfolio risk equally, and within a class each ETF contributes the same share of that class's risk. Listing five technology funds therefore does not give technology five times the risk budget.

The risk contribution of asset i is: `RC_i = w_i × (Σw)_i / σ_portfolio`

Risk parity seeks: `RC_equity = RC_bonds = RC_commodities = ...`

The `--allocation` band and position caps still apply as hard constraints. With a band such as 80% equity ± 5%, equal risk across classes is not reachable, and the result sits at the edge of the band closest to it.

#### How It Works

1. Calculates the covariance matrix of asset returns
2. For any weight allocation, computes each asset's marginal risk contribution
3. Solves the convex risk budgeting problem (minimize `½ y'Σy − Σ bᵢ log yᵢ`), which has a unique solution
4. Optionally scales down to a target volatility by holding cash

#### Pros

| Advantage | Explanation |
|-----------|-------------|
| **No return forecasting needed** | Only uses covariance estimates, avoiding the hardest estimation problem |
| **Diversification by risk** | Guarantees no single asset dominates portfolio risk |
| **Robust to estimation error** | Less sensitive to input changes than mean-variance |
| **Balanced drawdowns** | Losses tend to be more evenly distributed across assets |
| **Intuitive philosophy** | "Equal risk, not equal dollars" is easy to explain |
| **Strong historical performance** | Has delivered good risk-adjusted returns across market cycles |

#### Cons

| Disadvantage | Explanation |
|--------------|-------------|
| **Ignores expected returns** | May underweight assets with high expected returns |
| **Overweights low-vol assets** | Typically leads to heavy bond allocations |
| **May require leverage** | To achieve competitive returns, leverage is often needed |
| **Correlation assumptions** | Assumes correlations remain stable (they don't in crises) |
| **Not optimal in theory** | Doesn't target the efficient frontier explicitly |
| **Lower expected returns** | Often sacrifices return for balanced risk exposure |

#### When to Use

- **Best for**: Investors prioritizing diversification and drawdown control over return maximization
- **Investment horizon**: Long-term (5+ years), where compounding and avoiding large drawdowns matter
- **Market conditions**: Particularly valuable when you have low conviction in return forecasts
- **Investor profile**: Risk-conscious investors, endowments, and those who've experienced painful concentrated losses

#### Key Parameters

| Parameter | Recommendation |
|-----------|---------------|
| `--target-volatility` | Set to your risk budget (e.g., 0.10 for 10% annual vol). Leave unset for natural risk parity weights |
| `--lookback-years` | 3-5 years; covariance estimates are more stable than return estimates |

#### Example Use Cases

- "All-Weather" style portfolios designed to perform across economic regimes
- Foundation/endowment portfolios prioritizing preservation
- Investors scarred by 2008 or other crashes who want balanced exposure
- Base strategic allocation when you lack strong market views

---

### 3. Minimum CVaR (Conditional Value at Risk)

#### Description

Minimum CVaR optimization focuses on tail risk—the expected loss during the worst market scenarios. CVaR (also called Expected Shortfall) answers: "When things go badly, how bad do they get?"

At the 95% confidence level, CVaR measures the average loss in the worst 5% of outcomes.

Uses the Rockafellar-Uryasev formulation: `CVaR_α = min{ζ + (1/(1-α)) × E[max(-r - ζ, 0)]}`

#### How It Works

1. Uses historical return scenarios (each day is treated as a possible future outcome)
2. Identifies the worst (1-α)% of portfolio returns under different weight allocations
3. Minimizes the average loss in those worst-case scenarios
4. Optionally constrains for a minimum expected return

#### Pros

| Advantage | Explanation |
|-----------|-------------|
| **Focuses on tail risk** | Directly addresses what investors fear most—large losses |
| **Coherent risk measure** | Mathematically well-behaved (subadditive), unlike VaR |
| **Scenario-based** | Uses actual historical return distributions, not just summary statistics |
| **Captures fat tails** | Accounts for the non-normal returns seen in real markets |
| **Regulatory alignment** | CVaR/ES is becoming the standard in banking regulations (Basel III) |
| **Downside focus** | Penalizes downside without penalizing upside volatility |

#### Cons

| Disadvantage | Explanation |
|--------------|-------------|
| **Data hungry** | Needs many historical observations to estimate tail behavior |
| **Computationally intensive** | Requires convex optimization (more complex than quadratic) |
| **Backward-looking** | Future tail events may differ from historical ones |
| **May be overly conservative** | Can sacrifice significant upside to avoid rare events |
| **Confidence level choice** | Results sensitive to α (95% vs 99% can give different portfolios) |
| **Black swan problem** | Can't protect against events not in the historical sample |

#### When to Use

- **Best for**: Investors with hard constraints on losses (can't afford to lose more than X%)
- **Investment horizon**: Any horizon where avoiding catastrophic loss matters
- **Market conditions**: Especially valuable in volatile or uncertain regimes
- **Investor profile**: 
  - Retirees who can't recover from large losses
  - Institutions with liability constraints
  - Anyone who prioritizes "not losing" over "maximizing gains"

#### Key Parameters

| Parameter | Recommendation |
|-----------|---------------|
| `--cvar-confidence` | 0.95 (5% tail) is standard; 0.99 for extreme conservatism |
| `--min-expected-return` | Set a floor if you need minimum growth (e.g., 0.04 for 4% annual) |
| `--lookback-years` | 5+ years recommended to capture diverse market conditions including downturns |

#### Example Use Cases

- Retirement portfolios where sequence-of-returns risk is critical
- Liability-driven investing (pension funds, insurance)
- Capital preservation mandates with maximum drawdown constraints
- Portfolios during periods of elevated market stress

---

### Strategy Comparison Summary

| Criterion | Mean-Variance | Risk Parity | Min CVaR |
|-----------|--------------|-------------|----------|
| **Primary objective** | Max risk-adjusted return | Equal risk contribution | Minimize tail risk |
| **Return forecasts needed** | Yes | No | Optional |
| **Complexity** | Medium | Low | High |
| **Typical equity allocation** | Variable (can be high) | Lower (balanced) | Variable (often lower) |
| **Best in normal markets** | ★★★★★ | ★★★★☆ | ★★★☆☆ |
| **Best in crisis** | ★★☆☆☆ | ★★★★☆ | ★★★★★ |
| **Estimation sensitivity** | High | Low | Medium |
| **Computational cost** | Low | Low | Medium |
| **Industry adoption** | Very High | High | Growing |

### Decision Framework

**Choose Mean-Variance when:**
- You have conviction in your return forecasts
- You want to target the theoretically optimal portfolio
- You can tolerate estimation-driven weight swings
- You're comfortable with volatility as your risk measure

**Choose Risk Parity when:**
- You lack strong return forecasts
- You want stable, balanced exposure across asset classes
- Long-term compounding matters more than short-term performance
- You've been burned by concentrated bets before

**Choose Min CVaR when:**
- You have hard loss constraints ("can't lose more than 15%")
- Tail risk and black swans keep you up at night
- You're in or near retirement (sequence risk matters)
- You're willing to sacrifice some upside for downside protection

---

## Technical Details

### Transaction Cost Model

- **Commission**: Fixed cost per trade
- **Spread**: Proportional to trade value (in basis points)
- **Market Impact**: Square-root model based on participation rate

## License

MIT




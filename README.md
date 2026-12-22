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

With [just](https://github.com/casey/just):

```bash
just web            # the web app, on data/portfolio.json and data/etfs.json
just sample         # the CLI on the sample portfolio
just rebalance      # the CLI on your data (mean-variance); also risk-parity, min-cvar
just compare        # all three strategies, one after the other
just allocation="equity:0.6,bond:0.4" risk-parity --target-volatility 0.12
just test
```

`just --list` shows every recipe. Extra flags after a recipe go to the command.

Without it:

```bash
# Basic rebalancing with 80% equity, 20% bonds
python main.py \
  --portfolio data/sample_portfolio.json \
  --etfs data/sample_etfs.json \
  --allocation "equity:0.8,bond:0.2"
```

## Web App

For periodic rebalancing there is a local web app. Each rebalance is a
**plan** that goes from market research to an order list, one step at a time,
with Claude Code doing the research and you deciding at every step.

```bash
just web      # or: uv run polena-web --portfolio data/portfolio.json
```

It opens at http://127.0.0.1:8377 and is reachable from this machine only.
The band at the top shows when the next rebalance is due; **History** lists
every recorded plan with the orders that were placed.

### A plan, step by step

Each step ends with a *Next* button. Every choice is saved as you make it, so
you can close the page and resume the plan later from **Plans**.

1. **Research.** Claude Code runs the deep-research skill (and any other
   installed skills you add) on the macro picture and market trends, starting
   from Polena's own signals. It writes a report and proposes one or two
   **core** ideas (the broad base, covering the target asset classes) and up
   to six **tilts** (smaller positions on a trend), each with a thesis, risks,
   a confidence and sources. Takes 10 to 30 minutes.
2. **Ideas.** Mark each idea selected, undecided or rejected and leave a note
   for Claude on any idea or on the whole list. *Revise the ideas with my
   notes* sends them back to Claude, which keeps your decisions on the ideas
   that stay.
3. **Limits.** What the portfolio may not do, all yours: holdings and cash,
   the target allocation and its tolerance, each selected idea's minimum and
   maximum weight (for example at most 5% for a tilt), the largest position,
   the fewest and most positions, tickers to hold or never hold, trading
   costs and tax, the rebalance schedule and triggers, and the history and
   backtest settings. Limits that cannot work (minimums adding up to more
   than the portfolio, too few positions for the cap) are listed and block
   the build. *Save and ask Claude to build* starts the next step.
4. **Allocation.** Claude builds the allocation inside your limits. It picks
   US-listed ETFs for each idea (starting from what you hold), chooses the
   objective (mean-variance, risk parity or minimum CVaR) and the estimates,
   decides whether holdings that fit no idea are sold outright,
   and calls Polena's optimizer as a tool, trial after trial: each trial
   returns the weights, each position's share of the risk, which limits bind,
   concentration, costs and, when asked, the backtest. Claude may tighten a
   limit for a trial; Polena refuses a setup that loosens one. A problem it
   sees is raised as a **concern** on the page at once, while it keeps
   working. When your limits stand in the way (all the risk in one idea,
   a cap that binds everywhere), it finishes with the best allocation inside
   them and adds **requests**, each with the trial that shows why: change an
   idea's bounds, the target mix or any other of your limits, add or drop an idea.
   Accept or reject each; an accepted one changes your limits, and *Build
   again* continues from where Claude stopped. Polena then runs the setup
   Claude settled on, with the backtest, and shows Claude's verdict (sound,
   worth adjusting, rethink), the allocation with its risk, return and
   backtest, the ETFs with Claude's reasons and fund facts, what happens to
   each holding, and every trial. *Veto* keeps an ETF out of the next build,
   with your reason for Claude. Changing your limits afterwards marks the
   build as out of date.
5. **Orders.** Buy and sell: tick each order once it is filled, correcting
   shares or price if they differed, then record. Recording rewrites the
   portfolio file with the new holdings, cost basis and cash. With some
   orders still unticked you choose: keep them open to place and record later
   (sell first, buy once the sales settle), or close the plan and drop them.
   A closed plan can be reopened from its page or from **History**: what was
   recorded stays recorded, and Claude's setup runs again on the holdings as
   they are now, so the new orders are what is left to do, at today's prices.

Editing an earlier step moves the plan back to it: later results stay visible
but must be redone (for example, a changed note on an idea marks the build as
out of date). *New plan from the latest research* starts a plan from the
research of the last 15 days without running Claude again.

### Where things are saved

```
data/
├── polena_state.json     # last parameters, open order list, history (--state)
├── polena_cache.json     # signals, fund facts, skill list: reused for 15 days
├── polena_holdings.json  # what each ETF holds inside: reused for 15 days
├── polena_track.json     # the track record: past ideas, reviews, holdings at each session
└── plans/<date-time>/    # one folder per plan (--plans)
    ├── plan.json         # every step's choices and results
    ├── etfs.json         # the ETF list of the final allocation
    ├── research/         # Claude's research run: context.json, report, notes, events.jsonl
    └── build/            # Claude's build: context.json, build.md, events.jsonl
        └── trials/       # every setup Claude tried (<n>.json) and its ETFs (<n>-etfs.json)
```

The `--etfs` file is not used by the plans; the command line keeps using it.

### Track record

Once a plan is recorded, **Track record** follows it. The optimizer never uses
any of this: a few months of returns are mostly noise and must not steer the
weights. The next research reads it.

- **Ideas.** The return of each idea's ETFs since the plan was recorded, against
  a broad fund of the same asset class (VT, BND, VNQ, DBC or BIL), now and at 3,
  6 and 12 months. A review is written once and never changed. Ideas you turned
  down are followed too. Each new idea names the fact that would prove it wrong,
  and the next research checks that fact for the ideas you hold.
- **Portfolios.** Yours, next to the build with every order placed, Claude's
  first build before your changes (when it differs), the naive mix of the same
  ETFs, and no trades at all. All start from the same holdings. The spread is
  counted; taxes and money you add or withdraw are not.

Plans recorded before this existed are added from their folders and the history.

### Could the backtest be luck?

The backtest gives a 95% range for the strategy's lead over the naive mix, from
resampling blocks of 21 days, and the chance that the lead is more than the best
of as many lucky setups as Claude tried (the deflated Sharpe ratio, applied to
the daily lead). It counts the different setups of the plan's last two builds
and treats them as independent, which leans towards caution. Claude is told not
to pick a setup by its backtest when the range includes zero. The optimizer
still sets the weights.

### What the ETFs hold inside

Claude sees which candidate ETFs own the same companies, and the Allocation step
lists the largest companies across all funds. By default this comes from Yahoo,
which lists only the ten largest holdings of each fund, so figures are "at
least". For whole portfolios from the funds' SEC filings (about two months old),
start Polena with a contact, which the SEC requires and receives with each
request:

```bash
POLENA_SEC_CONTACT="Your Name you@example.com" just web
```

### Claude Code under the hood

Polena calls the `claude` command line (Claude Code, signed in) headless, with
two skills bundled in `robo_advisor/research/claude_plugin/`: `polena:ideas`
for the research and `polena:build` for the allocation. Each run reads a
context file Polena writes in the run's folder: the signals, the target
allocation, the tickers you hold, and your ideas, decisions and notes. The
build also reads your limits and, when it continues, the last build with its
trials and your answers to its requests. Holdings, trades and costs go as
fractions of the portfolio, its size only as a band ("under $25k"), never in
dollars. Each answer is checked against a JSON schema.

During a build Polena serves four tools to Claude over MCP, at a URL with a
one-time token on 127.0.0.1 that lives as long as the run: `fund_facts`,
`optimize` (at most 40 trials and 8 backtests a build), `raise_concern` and
`request_change`. Polena checks every setup against your limits before it
runs; the final setup is checked again and run once more with the backtest.

- Claude may search the web, start research subagents and write inside the
  run's folder. It cannot run commands or write anywhere else; anything else
  is refused, because nobody is there to approve it.
- The page shows what the researchers are doing while they work, and *Stop*
  ends the run. One Claude run at a time.
- Each run stops at the spending cap you set (default $10, as Claude Code
  counts usage; on a subscription it counts against your usage limits).
- "Also use these skills" searches the skills installed in Claude Code; those
  about markets (for example from
  [claude-trading-skills](https://github.com/tradermonty/claude-trading-skills))
  are suggested.
- Use `--claude` to point Polena at another `claude` binary.

Polena's own signals: a macro regime read from six ETF ratios (equal-weight
against cap-weight, long against short Treasuries, high-yield against
investment-grade, small against large caps, stocks against bonds,
discretionary against staples), and a scan of 35 themes, each measured by one
ETF over one, three and six months. Both describe the past year and are not
forecasts; the regime method is adapted from the macro-regime-detector skill
in claude-trading-skills.

A **sleeve** is a group of ETFs with a minimum and a maximum on their combined
weight. Sleeves sit across asset classes, may overlap, and are enforced by
every optimizer alongside the asset class targets. Two correlated ETFs in
different sleeves are both kept. Within one sleeve, a near-duplicate is still
dropped. A holding outside the universe that moves almost exactly like an ETF
of a sleeve (above the duplicate cut-off, for example GLD next to GLDM) is the
same position in another fund: it counts toward that sleeve's limits, and the
run's warnings say so.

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
| `--sell-outside-universe` | off | Sell holdings that are not in the ETF universe. By default they are kept or reduced, never added to, and sold only if it is worth the cost |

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
| `--report-dir` | output | Folder for `report_MM_YYYY.json` and `.md`; a later run in the same month replaces them |
| `--sleeves` | none | JSON file of sleeves, e.g. `[{"name": "Japan", "tickers": ["EWJ"], "min": 0, "max": 0.05}]`. Each bounds the combined weight of its ETFs; the tickers must also be in `--etfs` |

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
├── research/         # Signals, ETF scoring and the Claude Code runner and skills
├── web/              # Local web app: plans from research to orders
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




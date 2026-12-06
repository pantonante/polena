# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

delegated: the owner chose "a small local server wrapping the existing Python engine plus a browser UI" and left the specifics open. Chosen: FastAPI serving a JSON API over `robo_advisor`, and a frontend in plain HTML, CSS and JavaScript with no build step. Reason: the engine is Python, the app runs only on the owner's machine, and a single user does not justify a frontend toolchain.

## Users

One person: the owner of the portfolio, who is also the author of the tool. They are technically fluent and understand portfolio theory. They sit down a few times a year (quarterly or less often) to review and rebalance a personal ETF portfolio of roughly tens of thousands of dollars, then place the orders by hand at their broker.

## Product Purpose

Polena tells the owner what to trade, and why, when it is time to rebalance. It takes current holdings, a list of candidate ETFs and a target asset class allocation, and produces a whole-share trade list that the available cash can pay for. Success is a rebalancing session the owner can finish in one sitting and trust: they see whether trading is warranted, what the orders are, what they cost, and how reliable the numbers behind them are.

## Positioning

A personal tool that is honest about its own estimates. It shrinks return and risk estimates, refuses to optimize on too little data, weighs trading costs and taxes against the benefit, and reports an out-of-sample backtest next to in-sample figures. It runs locally on the owner's files; nothing is sent to a broker.

## Operating Context

- Sessions are infrequent, so the owner arrives without remembering the last one. The app must carry the memory: when the last rebalance was, what was traded, what has changed since.
- A session has a fixed shape: check whether a rebalance is due, run the analysis, review the proposed trades, place them at the broker by hand, then record what was actually placed.
- Trades are executed outside the app, one at a time, in a broker's interface. The owner moves between the two.
- Market data comes from Yahoo Finance at run time; an analysis takes tens of seconds.
- Inputs live in JSON files in the repository (`data/portfolio.json`, an ETF list). Reports are written to `output/`.

## Capabilities and Constraints

- Three strategies: mean-variance (max Sharpe or risk aversion), risk parity by asset class, and minimum CVaR.
- Rebalancing is triggered by drift of the invested holdings from the target mix, or by uninvested cash above a threshold. The engine can also conclude that nothing is worth trading.
- The engine can fail to produce a portfolio (for example too little history for CVaR). That is a normal outcome with a stated reason, not an error.
- ETFs can be excluded from the optimization (too little history, near-duplicate of another), each with a reason the owner should see.
- Every run includes a walk-forward backtest when there is enough history; it can also be skipped with a reason.
- Trade lists are whole shares, never overspend cash, and skip trades below a minimum size.
- After placing trades the owner ticks them off in the app; Polena then updates the holdings file and keeps a history of past rebalances.
- Terminology already in use: drift, target allocation, allocation tolerance, uninvested cash, excluded tickers, naive mix, in-sample, out-of-sample.
- Undecided: whether the app should remind the owner when a rebalance is due outside of opening it.

## Evidence on Hand

- The engine and its report structure (`robo_advisor/engine.py`, `robo_advisor/report.py`).
- Real inputs in `data/jan_26/` and past reports in `output/` (both gitignored, personal financial data; never publish).
- Sample inputs in `data/sample_portfolio.json` and `data/sample_etfs.json`.
- No brand assets, logo or prior interface exist.

## Product Principles

1. Lead with the decision. The first thing the owner learns is whether to trade, and why.
2. Show the reasons, including the inconvenient ones: what was excluded, what failed, how thin the evidence is.
3. The trade list is the product. Everything else supports acting on it correctly.
4. Remember for the owner. A tool used four times a year cannot rely on the user's memory of the last session.
5. Never imply precision the estimates do not have.

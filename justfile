# Polena. `uv run` installs the dependencies on first use.
#
# The CLI recipes read your files in data/. Override any of these per run:
#   just allocation="equity:0.6,bond:0.4" risk-parity
portfolio := "data/portfolio.json"
etfs := "data/etfs.json"
allocation := "equity:0.8,bond:0.2"

_cli := "uv run polena --portfolio " + portfolio + " --etfs " + etfs + " --allocation " + quote(allocation)

# Open the web app (pass e.g. --port 8400 or --no-browser)
web *args:
    uv run polena-web {{args}}

# Rebalance with mean-variance at max Sharpe; saves output/report_MM_YYYY.*, replacing this month's
rebalance *args:
    {{_cli}} {{args}}

# Mean-variance (pass e.g. --mvo-mode risk_aversion --risk-aversion 3)
mean-variance *args:
    {{_cli}} --optimizer mean_variance {{args}}

# Risk parity (pass e.g. --target-volatility 0.12)
risk-parity *args:
    {{_cli}} --optimizer risk_parity {{args}}

# Minimum CVaR (pass e.g. --min-expected-return 0.06)
min-cvar *args:
    {{_cli}} --optimizer min_cvar {{args}}

# All three strategies, without backtests; reports go to output/compare/<strategy>
compare *args:
    just mean-variance --no-backtest --report-dir output/compare/mean_variance {{args}}
    just risk-parity --no-backtest --report-dir output/compare/risk_parity {{args}}
    just min-cvar --no-backtest --report-dir output/compare/min_cvar {{args}}

# Try it on the sample portfolio and ETFs; reports go to output/sample
sample *args:
    just portfolio=data/sample_portfolio.json etfs=data/sample_etfs.json rebalance --report-dir output/sample {{args}}

# Any other polena command line, as is (e.g. just cli --help)
cli *args:
    uv run polena {{args}}

# Run the tests
test *args:
    uv run pytest -q {{args}}

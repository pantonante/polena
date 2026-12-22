"""Market data for the research steps, from Yahoo Finance.

The research steps take a ``MarketData`` object so tests can supply a
synthetic market and never touch the network.
"""

import contextlib
import io
from datetime import datetime, timedelta
from typing import Protocol

import pandas as pd
import yfinance as yf

from robo_advisor.models.etf_universe import ETF


class MarketData(Protocol):
    """What the research steps need from a data source."""

    def prices(self, tickers: list[str], years: float) -> pd.DataFrame:
        """Daily adjusted closes, tickers as columns, NaN before inception."""

    def info(self, ticker: str) -> dict:
        """Name, category, expense_ratio, total_assets and avg_volume."""

    def holdings(self, ticker: str) -> list[tuple[str, float]]:
        """The companies a fund holds most of, as (name, weight); empty for bonds and metals."""


class YahooMarketData:
    """MarketData from Yahoo Finance."""

    def prices(self, tickers: list[str], years: float) -> pd.DataFrame:
        tickers = list(dict.fromkeys(tickers))
        if not tickers:
            return pd.DataFrame()
        end = datetime.now()
        start = end - timedelta(days=int(years * 365))
        data = yf.download(
            tickers,
            start=start.strftime("%Y-%m-%d"),
            end=(end + timedelta(days=1)).strftime("%Y-%m-%d"),
            progress=False,
            auto_adjust=True,
        )
        if data is None or data.empty:
            return pd.DataFrame(columns=tickers)
        closes = data["Close"]
        if isinstance(closes, pd.Series):
            closes = closes.to_frame(name=tickers[0])
        return closes.reindex(columns=tickers).dropna(how="all")

    def info(self, ticker: str) -> dict:
        etf = ETF(ticker=ticker)
        # fetch_info reports failures on stdout; the caller decides what to say.
        with contextlib.redirect_stdout(io.StringIO()):
            etf.fetch_info()
        return {
            "name": etf._name,
            "category": etf._category,
            "expense_ratio": etf._expense_ratio,
            "total_assets": etf._total_assets,
            "avg_volume": etf._avg_daily_volume or None,
        }

    def holdings(self, ticker: str) -> list[tuple[str, float]]:
        fund = yf.Ticker(ticker).funds_data
        if (fund.asset_classes or {}).get("stockPosition", 0) < 0.5:
            return []
        top = fund.top_holdings
        return [(str(name), float(weight)) for name, weight in zip(top["Name"], top["Holding Percent"])]

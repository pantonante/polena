"""Investment themes and a momentum scan across them.

Each theme is an idea a portfolio could lean towards ("Japan", "short
Treasuries", "semiconductors") with a handful of US-listed ETFs that express
it. The first ETF of a theme is its proxy: the scan measures the theme by it.

The scan describes the last six months. It is not a forecast, and a theme
that scores well has, by construction, already moved: evidence on thematic
funds (Ben-David et al., 2023) is that buying after a run-up has lost money
on average. Its job is to put ideas in front of the owner, and to flag the
ones that look crowded, not to pick them.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class Theme:
    """An idea with the ETFs that express it.

    Attributes:
        key: Stable identifier.
        name: Name shown to the owner.
        asset_class: Asset class of its ETFs.
        description: One sentence on what it is.
        etfs: Candidate ETFs, the proxy first.
    """

    key: str
    name: str
    asset_class: str
    description: str
    etfs: tuple[str, ...]

    @property
    def proxy(self) -> str:
        """The ETF the theme is measured by."""
        return self.etfs[0]


THEMES: tuple[Theme, ...] = (
    Theme("global_core", "Global stocks", "equity", "The whole world stock market by size.", ("VT", "ACWI")),
    Theme("us_core", "US total market", "equity", "All US stocks by size; mega caps dominate it.", ("VTI", "ITOT", "SCHB", "VOO")),
    Theme("intl_developed", "Developed markets outside the US", "equity", "Europe, Japan, Canada, Australia.", ("VEA", "IEFA", "SCHF")),
    Theme("equal_weight", "Equal-weight US stocks", "equity", "Every S&P 500 company at the same weight: a bet on market breadth.", ("RSP", "EQAL")),
    Theme("small_caps", "US small caps", "equity", "Smaller companies; sensitive to rates and the domestic economy.", ("IWM", "VB", "IJR", "AVUV")),
    Theme("semis", "Semiconductors", "equity", "Chip makers and equipment; the core of the AI build-out.", ("SMH", "SOXX")),
    Theme("software", "Software", "equity", "Application and infrastructure software.", ("IGV", "XSW")),
    Theme("cybersecurity", "Cybersecurity", "equity", "Security software and services.", ("CIBR", "BUG", "HACK")),
    Theme("utilities_grid", "Utilities and the power grid", "equity", "Power generation and grid build-out for data centres.", ("XLU", "GRID", "VPU")),
    Theme("nuclear", "Uranium and nuclear", "equity", "Uranium miners and nuclear power.", ("URA", "URNM", "NLR")),
    Theme("defense", "Aerospace and defense", "equity", "Defense contractors and aerospace.", ("ITA", "XAR", "PPA")),
    Theme("industrials", "Industrials", "equity", "Machinery, electrical equipment, transport.", ("XLI", "VIS")),
    Theme("health_care", "Health care", "equity", "Pharma, devices, insurers; defensive earnings.", ("XLV", "VHT")),
    Theme("biotech", "Biotech", "equity", "Drug developers; volatile and deal-driven.", ("XBI", "IBB")),
    Theme("financials", "Financials", "equity", "Banks, insurers, brokers.", ("XLF", "VFH")),
    Theme("energy", "Energy", "equity", "Oil and gas producers and services.", ("XLE", "VDE")),
    Theme("staples", "Consumer staples", "equity", "Food, household goods; defensive.", ("XLP", "VDC")),
    Theme("japan", "Japan", "equity", "Japanese stocks; corporate reform story.", ("EWJ", "BBJP", "DXJ")),
    Theme("europe", "Europe", "equity", "European stocks.", ("VGK", "IEUR", "EZU")),
    Theme("emerging", "Emerging markets", "equity", "Emerging market stocks, heavy in Taiwan, China, India, Korea.", ("VWO", "IEMG")),
    Theme("korea_taiwan", "Korea and Taiwan", "equity", "AI hardware supply chain outside the US.", ("EWT", "EWY")),
    Theme("india", "India", "equity", "Indian stocks.", ("INDA", "EPI")),
    Theme("china", "China", "equity", "Chinese stocks.", ("MCHI", "FXI")),
    Theme("t_bills", "Treasury bills", "bond", "Cash-like Treasuries; earn the policy rate.", ("SGOV", "BIL")),
    Theme("tips", "Inflation-protected Treasuries", "bond", "TIPS; principal rises with inflation.", ("SCHP", "TIP", "VTIP")),
    Theme("intermediate_treasuries", "Intermediate Treasuries", "bond", "Treasuries of about 3 to 10 years.", ("IEF", "VGIT", "SCHR")),
    Theme("long_treasuries", "Long Treasuries", "bond", "Treasuries of 20 years and more; the most rate-sensitive.", ("TLT", "VGLT")),
    Theme("aggregate_bonds", "US aggregate bonds", "bond", "Investment-grade US bonds of all kinds.", ("BND", "AGG")),
    Theme("high_yield", "High-yield bonds", "bond", "Below-investment-grade corporate bonds.", ("HYG", "USHY")),
    Theme("gold", "Gold", "commodity", "Physical gold.", ("GLDM", "IAUM", "IAU", "GLD")),
    Theme("commodities", "Broad commodities", "commodity", "Energy, metals and agriculture futures.", ("PDBC", "DBC")),
    Theme("copper", "Copper", "commodity", "Copper futures and miners; electrification demand.", ("CPER", "COPX")),
    Theme("reits", "Real estate", "real_estate", "Listed real estate investment trusts.", ("VNQ", "XLRE")),
    Theme("infrastructure", "Infrastructure", "equity", "Builders and owners of roads, utilities, pipelines.", ("PAVE", "IGF")),
    Theme("bitcoin", "Bitcoin", "alternative", "Spot bitcoin; very volatile.", ("IBIT", "FBTC")),
)

THEMES_BY_KEY = {theme.key: theme for theme in THEMES}

# Days in each look-back window and its weight in the blended momentum.
WINDOWS = {"1w": 5, "1m": 21, "3m": 63, "6m": 126}
WINDOW_WEIGHTS = {"1w": 0.10, "1m": 0.25, "3m": 0.35, "6m": 0.30}

# A price this many annual volatilities above its 200-day average is
# stretched for its own kind of asset.
EXTENDED = 0.75
# Volatility floor for comparing trends. Without it a Treasury bill fund,
# which rises a little every day, would look like the strongest trend there is.
VOLATILITY_FLOOR = 0.05


def all_tickers() -> list[str]:
    """Every proxy ETF, which is what a scan needs."""
    return [theme.proxy for theme in THEMES]


def _window_return(prices: pd.Series, days: int) -> float | None:
    if len(prices) <= days:
        return None
    return float(prices.iloc[-1] / prices.iloc[-1 - days] - 1.0)


def describe_trend(prices: pd.Series) -> dict:
    """Momentum and trend measures for one price series.

    Args:
        prices: Daily closes, oldest first, without gaps.

    Returns:
        Dictionary with returns over each window, the blended momentum, a
        risk-adjusted strength, the distance from the 200-day average and
        from the 52-week high, and a plain-language stage.
    """
    prices = prices.dropna()
    returns = {name: _window_return(prices, days) for name, days in WINDOWS.items()}
    daily = prices.pct_change().dropna()
    volatility = float(daily.tail(252).std() * np.sqrt(252)) if len(daily) > 20 else None

    available = {k: v for k, v in returns.items() if v is not None}
    momentum = (
        sum(WINDOW_WEIGHTS[k] * v for k, v in available.items())
        / sum(WINDOW_WEIGHTS[k] for k in available)
        if available
        else None
    )
    # Momentum in units of three-month volatility, so a 3% move in a bond
    # fund and a 15% move in a chip fund can be compared.
    scale = max(volatility or 0.0, VOLATILITY_FLOOR)
    strength = momentum / (scale * np.sqrt(63 / 252)) if momentum is not None else None

    above_200 = distance_200 = None
    if len(prices) >= 200:
        average = float(prices.tail(200).mean())
        distance_200 = float(prices.iloc[-1] / average - 1.0)
        above_200 = distance_200 > 0
    from_high = float(prices.iloc[-1] / prices.tail(252).max() - 1.0) if len(prices) else None
    extended = distance_200 is not None and distance_200 / scale > EXTENDED

    return {
        "returns": returns,
        "momentum": momentum,
        "strength": strength,
        "volatility": volatility,
        "distance_200": distance_200,
        "from_high": from_high,
        "extended": bool(extended),
        "stage": _stage(returns, above_200, extended),
        "days": int(len(prices)),
    }


def _stage(returns: dict, above_200: bool | None, extended: bool) -> str:
    """Name where a trend stands, from what has already happened."""
    r1m, r3m, r6m = returns.get("1m"), returns.get("3m"), returns.get("6m")
    if r3m is None or r6m is None:
        return "Too new to tell"
    if r3m > 0 and r6m > 0 and above_200:
        return "Stretched" if extended else "Rising"
    if r6m > 0 and r3m < 0 and (r1m or 0) < 0:
        return "Fading"
    if r6m <= 0 and r3m > 0 and (r1m or 0) > 0:
        return "Turning up"
    if r3m < 0 and r6m < 0 and above_200 is False:
        return "Falling"
    return "Mixed"


def scan_themes(prices: pd.DataFrame, themes: tuple[Theme, ...] = THEMES) -> list[dict]:
    """Measure every theme by its proxy ETF and rank by strength.

    Args:
        prices: Daily closes with tickers as columns. Themes whose proxy is
            missing are reported without measures.
        themes: Themes to scan.

    Returns:
        One dictionary per theme, strongest first, missing data last.
    """
    rows = []
    for theme in themes:
        row = {
            "key": theme.key,
            "name": theme.name,
            "asset_class": theme.asset_class,
            "description": theme.description,
            "proxy": theme.proxy,
            "etfs": list(theme.etfs),
        }
        if theme.proxy in prices.columns and prices[theme.proxy].notna().sum() > 21:
            row.update(describe_trend(prices[theme.proxy]))
        else:
            row.update({"returns": {}, "momentum": None, "strength": None, "stage": "No data"})
        rows.append(row)
    rows.sort(key=lambda r: (r["strength"] is None, -(r["strength"] or 0.0)))
    return rows

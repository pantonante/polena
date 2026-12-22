"""What the ETFs hold inside: companies two funds share, and the largest in the portfolio.

Correlation says that two funds move alike; it does not say that a core fund
and a tilt own the same companies. This does, from one of two sources:

- Yahoo Finance: each fund's ten largest holdings. Always available, but only
  part of a fund, so every figure built on it is "at least".
- SEC Form N-PORT: the whole portfolio, from the fund's quarterly filing,
  about two months old. The SEC refuses programs that do not say who runs
  them, so this is used only when ``POLENA_SEC_CONTACT`` holds a contact (a
  name and an email address, sent to the SEC with each request).

Only shares of companies count; bonds and metals have no company inside. A
company is known by its name with the legal form and share class taken off,
which is what both sources have in common. The way to the right N-PORT filing
follows HKUDS/Vibe-Trading's ETF holdings tool (MIT).
"""

import csv
import io
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable

KEEP_DAYS = 15
MIN_WEIGHT = 0.0001  # one basis point of a fund; smaller positions change nothing
SEC_CONTACT = "POLENA_SEC_CONTACT"
SEC_INDEX = (
    "https://www.sec.gov/files/investment/data/other/investment-company-series-class-information/"
    "investment-company-series-class-{year}.csv"
)
SEC_SEARCH = "https://efts.sec.gov/LATEST/search-index"
SEC_FILES = "https://www.sec.gov/Archives/edgar/data"
SEC_PAUSE = 0.2  # seconds between requests; the SEC allows ten a second

_CUT = re.compile(r"\b(CLASS|CL|SERIES|SER|SPONSORED|SPON|ADR|ADS|GDR|REG|REGISTERED SHARES?|ORDINARY SHARES?|SHS)\b.*$")
_FORMS = {
    "INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COS", "COMPANY", "COMPANIES", "LTD", "LIMITED", "PLC", "SA",
    "AG", "NV", "SE", "AB", "ASA", "SPA", "KK", "HOLDING", "HOLDINGS", "GROUP", "THE", "LLC", "LP", "DE", "COM", "NEW",
}


def company_key(name: str) -> str:
    """A company's name without legal form, share class or punctuation."""
    text = re.sub(r"[.'’]", "", str(name).upper())
    text = " ".join(re.sub(r"[^A-Z0-9]+", " ", text).split())
    text = _CUT.sub("", text).strip() or text
    words = text.split()
    while len(words) > 1 and (words[-1] in _FORMS or (len(words) > 2 and words[-1] in {"A", "B", "C"})):
        words.pop()
    if len(words) > 1 and words[0] == "THE":
        words = words[1:]
    return " ".join(words)


def tidy(rows: Iterable[tuple[str, float]]) -> dict[str, dict[str, Any]]:
    """Holdings by company; share classes of one company are added up."""
    companies: dict[str, dict[str, Any]] = {}
    for name, weight in rows:
        key = company_key(name)
        if not key or not weight or weight <= 0:
            continue
        companies.setdefault(key, {"name": " ".join(str(name).split())[:80], "weight": 0.0})["weight"] += float(weight)
    return {
        k: {"name": c["name"], "weight": round(c["weight"], 6)}
        for k, c in sorted(companies.items(), key=lambda item: -item[1]["weight"])
        if c["weight"] >= MIN_WEIGHT
    }


# ---------- SEC Form N-PORT ----------


def _local(tag: str) -> str:
    return tag.rpartition("}")[2]


def _find(parent: Any, name: str) -> Any:
    return next((c for c in parent if _local(c.tag) == name), None) if parent is not None else None


def _text(parent: Any, name: str) -> str:
    node = _find(parent, name)
    return (node.text or "").strip() if node is not None else ""


def parse_nport(xml: str) -> dict[str, Any]:
    """The report date and the company shares in one N-PORT document."""
    form = _find(ET.fromstring(xml), "formData")
    securities = _find(form, "invstOrSecs")
    rows = []
    for item in securities if securities is not None else []:
        # EC and EP: common and preferred shares. pctVal is already in percent.
        if _text(item, "assetCat") in ("EC", "EP") and _text(item, "payoffProfile") != "Short":
            try:
                rows.append((_text(item, "name"), float(_text(item, "pctVal")) / 100))
            except ValueError:
                continue
    # repPdDate is the date of the holdings; repPdEnd is the end of the fund's fiscal year.
    return {"source": "SEC", "as_of": _text(_find(form, "genInfo"), "repPdDate") or None, "partial": False, "companies": tidy(rows)}


def parse_series(body: str) -> dict[str, str]:
    """Ticker to SEC series id, from the SEC's yearly list of funds."""
    series = {}
    for raw in csv.DictReader(io.StringIO(body.lstrip("\ufeff"))):
        row = {(k or "").strip(): v.strip() for k, v in raw.items() if isinstance(v, str)}
        if row.get("Class Ticker") and row.get("Series ID"):
            series[row["Class Ticker"].upper()] = row["Series ID"]
    return series


def latest_filing(found: dict[str, Any]) -> tuple[str, str] | None:
    """CIK and accession number of the newest period; a later filing corrects an earlier one."""
    filings = []
    for hit in (found.get("hits") or {}).get("hits") or []:
        source = hit.get("_source") or {}
        accession = str(hit.get("_id") or "").split(":")[0]
        if accession and source.get("period_ending") and source.get("ciks"):
            filings.append((source["period_ending"], source.get("file_date") or "", source["ciks"][0], accession))
    if not filings:
        return None
    _, _, cik, accession = max(filings)
    return cik, accession


class SecHoldings:
    """Whole portfolios from the SEC, for a declared contact."""

    def __init__(self, contact: str) -> None:
        self.contact = contact
        self.series: dict[str, str] | None = None
        self.last = 0.0

    def _get(self, url: str, params: dict[str, str] | None = None) -> str:
        time.sleep(max(0.0, self.last + SEC_PAUSE - time.monotonic()))
        self.last = time.monotonic()
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(url, headers={"User-Agent": f"Polena {self.contact}"})
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read().decode("utf-8", "replace")

    def __call__(self, ticker: str) -> dict[str, Any] | None:
        if self.series is None:
            year = datetime.now().year
            try:
                self.series = parse_series(self._get(SEC_INDEX.format(year=year)))
            except OSError:  # early in January the new list is not there yet
                self.series = parse_series(self._get(SEC_INDEX.format(year=year - 1)))
        series = self.series.get(ticker)
        if not series:
            return None  # gold trusts and the like do not file
        filing = latest_filing(json.loads(self._get(SEC_SEARCH, {"q": f'"{series}"', "forms": "NPORT-P"})))
        if filing is None:
            return None
        cik, accession = filing
        return parse_nport(self._get(f"{SEC_FILES}/{int(cik)}/{accession.replace('-', '')}/primary_doc.xml"))


# ---------- Reading and keeping them ----------


class Inside:
    """Each fund's holdings, kept in one file and read again after ``KEEP_DAYS``.

    Args:
        path: The file.
        market: Gives the market data source, whose ``holdings`` is Yahoo's.
        sec: Whole portfolios; defaults to the SEC when a contact is set.
    """

    def __init__(self, path: Path, market: Callable[[], Any], sec: Callable[[str], dict[str, Any] | None] | None = None) -> None:
        self.path = Path(path)
        self.market = market
        contact = os.environ.get(SEC_CONTACT, "").strip()
        self.sec = sec or (SecHoldings(contact) if contact else None)
        self.lock = threading.Lock()

    def _read(self, ticker: str, market: Any) -> dict[str, Any] | None:
        if self.sec:
            try:
                found = self.sec(ticker)
                if found:
                    return found
            except Exception:  # Yahoo's ten largest are better than nothing
                pass
        try:
            rows = market.holdings(ticker)
        except Exception:
            return None
        return {"source": "Yahoo", "as_of": None, "partial": True, "companies": tidy(rows)}

    def get(self, tickers: list[str]) -> dict[str, dict[str, Any]]:
        """Holdings by ticker; a fund that could not be read is left out and tried again next time."""
        with self.lock:
            try:
                kept = json.loads(self.path.read_text())
            except (OSError, json.JSONDecodeError):
                kept = {}
            oldest = (datetime.now() - timedelta(days=KEEP_DAYS)).isoformat(timespec="seconds")
            stale = [
                t for t in dict.fromkeys(tickers)
                if t not in kept or kept[t]["fetched_at"] < oldest or (self.sec and kept[t]["source"] != "SEC" and not kept[t].get("sec_tried"))
            ]
            if stale:
                market = self.market()
                for ticker in stale:
                    found = self._read(ticker, market)
                    if found:
                        kept[ticker] = {**found, "fetched_at": datetime.now().isoformat(timespec="seconds"), "sec_tried": bool(self.sec)}
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(kept))
            return {t: kept[t] for t in tickers if t in kept}


# ---------- What they say ----------


def shared(funds: dict[str, dict[str, Any]], focus: Iterable[str], floor: float = 0.05) -> list[dict[str, Any]]:
    """Pairs of funds that own the same companies, most alike first.

    ``overlap`` is the part of both funds in the same companies at the same
    weight: 1 for two copies of one index. Pairs below ``floor`` are left out,
    as are pairs without a ticker of ``focus``.
    """
    focus = set(focus)
    names = [t for t in funds if funds[t]["companies"]]
    pairs = []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if a not in focus and b not in focus:
                continue
            mine, other = funds[a]["companies"], funds[b]["companies"]
            both = sorted(((min(mine[k]["weight"], other[k]["weight"]), mine[k]["name"]) for k in mine.keys() & other.keys()), reverse=True)
            overlap = sum(w for w, _ in both)
            if overlap >= floor:
                pairs.append({
                    "pair": [a, b], "overlap": round(overlap, 3), "at_least": funds[a]["partial"] or funds[b]["partial"],
                    "largest": [name for _, name in both[:3]],
                })
    return sorted(pairs, key=lambda p: -p["overlap"])


def largest_companies(weights: dict[str, float], funds: dict[str, dict[str, Any]], count: int = 10) -> dict[str, Any] | None:
    """The companies the portfolio owns most of, across all its funds.

    Args:
        weights: The portfolio's weight in each ETF.
        funds: From ``Inside.get``.
        count: How many companies.

    Returns:
        ``companies`` (name, weight in the portfolio, and through which ETFs),
        ``seen`` (the share of the portfolio whose companies are known) and
        ``at_least`` when a fund's list is only its largest holdings. None
        when no company is known.
    """
    totals: dict[str, dict[str, Any]] = {}
    seen = 0.0
    partial = False
    dates = []
    for ticker, weight in weights.items():
        fund = funds.get(ticker)
        if weight <= 5e-4 or not fund or not fund["companies"]:
            continue
        partial |= fund["partial"]
        if fund["as_of"]:
            dates.append(fund["as_of"])
        for key, company in fund["companies"].items():
            part = weight * company["weight"]
            seen += part
            row = totals.setdefault(key, {"name": company["name"], "weight": 0.0, "through": {}})
            row["weight"] += part
            row["through"][ticker] = round(part, 4)
    if not totals:
        return None
    top = sorted(totals.values(), key=lambda c: -c["weight"])[:count]
    return {
        "companies": [
            {**c, "weight": round(c["weight"], 4), "through": dict(sorted(c["through"].items(), key=lambda i: -i[1]))} for c in top
        ],
        "seen": round(min(seen, 1.0), 4),
        "at_least": partial,
        "as_of": min(dates) if dates else None,
    }

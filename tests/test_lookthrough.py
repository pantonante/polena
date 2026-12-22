"""What ETFs hold inside, from both sources, offline."""

import json

from robo_advisor.research.lookthrough import (
    Inside,
    company_key,
    largest_companies,
    latest_filing,
    parse_nport,
    parse_series,
    shared,
    tidy,
)

NPORT = """<?xml version="1.0"?>
<edgarSubmission xmlns="http://www.sec.gov/edgar/nport"><formData>
 <genInfo><repPdEnd>2026-12-31</repPdEnd><repPdDate>2026-09-30</repPdDate></genInfo>
 <invstOrSecs>
  <invstOrSec><name>Alphabet Inc</name><title>Alphabet Inc Class A</title><pctVal>4.0</pctVal><payoffProfile>Long</payoffProfile><assetCat>EC</assetCat></invstOrSec>
  <invstOrSec><name>ALPHABET INC CLASS C</name><pctVal>3.0</pctVal><payoffProfile>Long</payoffProfile><assetCat>EC</assetCat></invstOrSec>
  <invstOrSec><name>US Treasury</name><pctVal>20</pctVal><payoffProfile>Long</payoffProfile><assetCat>DBT</assetCat></invstOrSec>
  <invstOrSec><name>Broken Co</name><pctVal>N/A</pctVal><assetCat>EC</assetCat></invstOrSec>
 </invstOrSecs></formData></edgarSubmission>"""


def test_the_two_sources_name_a_company_the_same():
    same = [
        ("Apple Inc", "APPLE INC."), ("Alphabet Inc Class A", "Alphabet Inc. Class C"),
        ("Taiwan Semiconductor Manufacturing Co Ltd ADR", "Taiwan Semiconductor Manufacturing Co., Ltd."),
        ("Berkshire Hathaway Inc Class B", "BERKSHIRE HATHAWAY INC"), ("The Coca-Cola Co", "COCA-COLA CO/THE"),
        ("NVIDIA Corp", "NVIDIA Corporation"),
    ]
    for a, b in same:
        assert company_key(a) == company_key(b), (a, b)
    assert company_key("American Express Co") != company_key("American Tower Corp")


def test_nport_gives_company_shares_as_of_the_report_date():
    found = parse_nport(NPORT)
    assert found["as_of"] == "2026-09-30" and not found["partial"]
    assert found["companies"] == {"ALPHABET": {"name": "Alphabet Inc", "weight": 0.07}}


def test_the_newest_period_wins_over_the_newest_filing():
    body = "\ufeffCIK Number,Series ID,Class Ticker\n1,S1,vti\n2,,X\n"
    assert parse_series(body) == {"VTI": "S1"}
    hit = lambda acc, period, filed: {"_id": f"{acc}:primary_doc.xml", "_source": {"period_ending": period, "file_date": filed, "ciks": ["7"]}}  # noqa: E731
    hits = [hit("a-1", "2026-09-30", "2026-11-28"), hit("a-2", "2026-06-30", "2026-12-10"), hit("a-3", "2026-09-30", "2026-12-01")]
    assert latest_filing({"hits": {"hits": hits}}) == ("7", "a-3")
    assert latest_filing({}) is None


def _fund(rows, partial=True):
    return {"source": "Yahoo", "as_of": None, "partial": partial, "companies": tidy(rows)}


def test_overlap_and_the_largest_companies_add_up_across_funds():
    funds = {
        "CORE": _fund([("Apex Inc", 0.10), ("Birch Corp", 0.05)]),
        "TILT": _fund([("Apex Inc.", 0.30), ("Cedar Ltd", 0.20)], partial=False),
        "BOND": _fund([]),
    }
    [pair] = shared(funds, ["TILT"])
    assert pair["pair"] == ["CORE", "TILT"] and pair["overlap"] == 0.1 and pair["at_least"] and pair["largest"] == ["Apex Inc"]
    assert shared(funds, ["BOND"]) == []

    found = largest_companies({"CORE": 0.6, "TILT": 0.1, "BOND": 0.3}, funds)
    assert found["companies"][0] == {"name": "Apex Inc", "weight": 0.09, "through": {"CORE": 0.06, "TILT": 0.03}}
    assert found["at_least"] and found["seen"] == 0.14
    assert largest_companies({"BOND": 1.0}, funds) is None


class _Market:
    def __init__(self):
        self.calls = []

    def holdings(self, ticker):
        self.calls.append(ticker)
        if ticker == "DOWN":
            raise OSError("no answer")
        return [("Apex Inc", 0.1)] if ticker != "BOND" else []


def test_holdings_are_kept_and_failures_tried_again(tmp_path, monkeypatch):
    monkeypatch.delenv("POLENA_SEC_CONTACT", raising=False)
    market = _Market()
    inside = Inside(tmp_path / "h.json", lambda: market)
    assert inside.sec is None  # nobody is named to the SEC unless the owner sets it
    assert set(inside.get(["A", "BOND", "DOWN"])) == {"A", "BOND"}
    inside.get(["A", "BOND", "DOWN"])
    assert market.calls == ["A", "BOND", "DOWN", "DOWN"]
    assert json.loads((tmp_path / "h.json").read_text())["A"]["source"] == "Yahoo"


def test_the_sec_is_preferred_and_yahoo_stands_in(tmp_path):
    def sec(ticker):
        if ticker == "A":
            return parse_nport(NPORT)
        if ticker == "B":
            raise OSError("403")
        return None

    found = Inside(tmp_path / "h.json", _Market, sec=sec).get(["A", "B", "GOLD"])
    assert [found[t]["source"] for t in ("A", "B", "GOLD")] == ["SEC", "Yahoo", "Yahoo"]

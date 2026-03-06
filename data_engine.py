"""
RxSignal Data Engine — All API clients, data fetching, and processing.
Connects to: openFDA, SEC EDGAR, yfinance, pytrends, CMS Part D.
GoodRx pricing is mocked (no free public API exists).
"""
import json
import os
import time
import random
import logging
from datetime import datetime, timedelta, date
from typing import Optional
import requests
import pandas as pd

logger = logging.getLogger("rxsignal.data_engine")

BASE_DIR = os.path.dirname(__file__)
DRUG_MAP_PATH = os.path.join(BASE_DIR, "drug_company_map.json")


def load_drug_map():
    with open(DRUG_MAP_PATH) as f:
        return json.load(f)


def save_drug_map(data):
    with open(DRUG_MAP_PATH, "w") as f:
        json.dump(data, f, indent=2)


# ─── openFDA: Adverse Event Reports ─────────────────────────────────────────

class OpenFDAClient:
    """Pull adverse event report counts as a utilization proxy."""
    BASE = "https://api.fda.gov/drug"

    def get_adverse_events(self, generic_name: str, days: int = 90) -> dict:
        """Get AER counts for a drug over recent period."""
        end = datetime.utcnow()
        start = end - timedelta(days=days)
        date_range = f"[{start.strftime('%Y%m%d')}+TO+{end.strftime('%Y%m%d')}]"

        try:
            url = f"{self.BASE}/event.json"
            search_str = f'patient.drug.openfda.generic_name:"{generic_name}"'
            params = {
                "search": search_str,
                "count": "receivedate"
            }
            resp = requests.get(url, params=params, timeout=30)
            if resp.status_code == 200:
                data = resp.json()
                results = data.get("results", [])
                total = sum(r.get("count", 0) for r in results)
                weekly = {}
                for r in results:
                    d = r.get("time", "")
                    if len(d) == 8:
                        wk = datetime.strptime(d, "%Y%m%d").strftime("%Y-W%U")
                        weekly[wk] = weekly.get(wk, 0) + r["count"]
                return {"total": total, "weekly": weekly, "status": "ok"}
            elif resp.status_code == 404:
                return {"total": 0, "weekly": {}, "status": "no_data"}
            else:
                return {"total": 0, "weekly": {}, "status": f"error_{resp.status_code}"}
        except Exception as e:
            logger.error(f"openFDA error for {generic_name}: {e}")
            return {"total": 0, "weekly": {}, "status": f"error: {e}"}

    def get_drug_shortages(self, generic_name: str) -> bool:
        """Check FDA drug shortage database."""
        try:
            url = f"{self.BASE}/drugsfda.json"
            params = {"search": f'openfda.generic_name:"{generic_name}"', "limit": 1}
            resp = requests.get(url, params=params, timeout=15)
            # Shortages endpoint is limited; return False as default
            return False
        except:
            return False

    def get_drug_labels(self, generic_name: str) -> dict:
        """Get approved indications from drug labels."""
        try:
            url = f"{self.BASE}/label.json"
            params = {
                "search": f'openfda.generic_name:"{generic_name}"',
                "limit": 1
            }
            resp = requests.get(url, params=params, timeout=15)
            if resp.status_code == 200:
                results = resp.json().get("results", [])
                if results:
                    label = results[0]
                    return {
                        "indications": label.get("indications_and_usage", [""])[0][:500],
                        "brand_name": label.get("openfda", {}).get("brand_name", [""])[0],
                        "manufacturer": label.get("openfda", {}).get("manufacturer_name", [""])[0],
                    }
            return {}
        except:
            return {}


# ─── SEC EDGAR: Company Financials ──────────────────────────────────────────

class SECEdgarClient:
    """Pull quarterly revenue and EPS from SEC EDGAR XBRL API."""
    BASE = "https://data.sec.gov/api/xbrl/companyfacts"
    HEADERS = {"User-Agent": "RxSignal david.brodsky@gmail.com"}

    # CIK lookup for common pharma tickers
    TICKER_CIK = {
        "NVO": "0001324404", "LLY": "0000059478", "MRK": "0000310158",
        "BMY": "0000014272", "PFE": "0000078003", "ABBV": "0001551152",
        "JNJ": "0000200406", "AZN": "0000901832", "REGN": "0000872589",
        "NVS": "0001114448", "RHHBY": "0000804055", "UTHR": "0000896159",
        "OGN": "0001856725", "AMGN": "0000318154", "GILD": "0000882095",
        "BIIB": "0000875045", "VRTX": "0000875320", "MRNA": "0001682852",
        "HIMS": "0001773751", "GH": "0001654151",
    }

    def _get_cik(self, ticker: str) -> Optional[str]:
        t = ticker.upper()
        if t in self.TICKER_CIK:
            return self.TICKER_CIK[t]
        # Try to look up via SEC
        try:
            resp = requests.get(
                "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany"
                f"&company=&CIK={t}&type=10-K&dateb=&owner=include&count=1&search_text=&action=getcompany",
                headers=self.HEADERS, timeout=15
            )
            return None  # Simplified; manual CIK mapping is more reliable
        except:
            return None

    def get_revenue_history(self, ticker: str) -> list:
        """Get quarterly revenue from EDGAR XBRL."""
        cik = self._get_cik(ticker)
        if not cik:
            return []

        try:
            url = f"{self.BASE}/CIK{cik}.json"
            resp = requests.get(url, headers=self.HEADERS, timeout=30)
            if resp.status_code != 200:
                return []

            data = resp.json()
            facts = data.get("facts", {})

            # Try US-GAAP revenue concepts
            gaap = facts.get("us-gaap", {})
            rev_concepts = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                           "SalesRevenueNet", "RevenueFromContractWithCustomerIncludingAssessedTax"]

            for concept in rev_concepts:
                if concept in gaap:
                    units = gaap[concept].get("units", {})
                    usd = units.get("USD", [])
                    # Filter for quarterly (10-Q) filings
                    quarterly = [
                        {
                            "quarter": self._period_to_quarter(e.get("end", "")),
                            "revenue": e.get("val", 0),
                            "end_date": e.get("end", ""),
                            "filed": e.get("filed", ""),
                            "form": e.get("form", ""),
                            "fp": e.get("fp", "")
                        }
                        for e in usd
                        if e.get("form") in ("10-Q", "10-K")
                        and e.get("fp") in ("Q1", "Q2", "Q3", "Q4", "FY")
                    ]
                    if quarterly:
                        return sorted(quarterly, key=lambda x: x["end_date"])[-20:]
            return []
        except Exception as e:
            logger.error(f"SEC EDGAR error for {ticker}: {e}")
            return []

    def _period_to_quarter(self, end_date: str) -> str:
        if not end_date:
            return ""
        try:
            d = datetime.strptime(end_date, "%Y-%m-%d")
            q = (d.month - 1) // 3 + 1
            return f"{d.year}Q{q}"
        except:
            return end_date


# ─── yfinance: Stock Data & Earnings ────────────────────────────────────────

class YFinanceClient:
    """Pull stock prices and earnings data."""

    def get_earnings_history(self, ticker: str) -> list:
        """Get historical earnings from quarterly income statement."""
        try:
            import yfinance as yf
            stock = yf.Ticker(ticker)
            inc = stock.quarterly_income_stmt
            if inc is not None and not inc.empty:
                results = []
                # Find revenue row
                rev_row = None
                for label in ['Total Revenue', 'Revenue', 'Operating Revenue']:
                    if label in inc.index:
                        rev_row = label
                        break
                # Find net income row
                ni_row = None
                for label in ['Net Income', 'Net Income Common Stockholders']:
                    if label in inc.index:
                        ni_row = label
                        break

                for col in inc.columns:
                    q = col.strftime("%Y") + "Q" + str((col.month - 1) // 3 + 1)
                    rev = float(inc.loc[rev_row, col]) if rev_row and not pd.isna(inc.loc[rev_row, col]) else None
                    ni = float(inc.loc[ni_row, col]) if ni_row and not pd.isna(inc.loc[ni_row, col]) else None
                    results.append({
                        "quarter": q,
                        "revenue": rev,
                        "earnings": ni,
                        "date": col.strftime("%Y-%m-%d"),
                    })
                return sorted(results, key=lambda x: x["date"])
            return []
        except Exception as e:
            logger.error(f"yfinance earnings error for {ticker}: {e}")
            return []

    def get_stock_history(self, ticker: str, period: str = "2y") -> list:
        """Get historical stock prices."""
        try:
            import yfinance as yf
            stock = yf.Ticker(ticker)
            hist = stock.history(period=period)
            if hist is not None and not hist.empty:
                results = []
                for idx, row in hist.iterrows():
                    results.append({
                        "date": idx.strftime("%Y-%m-%d"),
                        "close": round(row["Close"], 2),
                        "volume": int(row["Volume"]),
                    })
                return results
            return []
        except Exception as e:
            logger.error(f"yfinance price error for {ticker}: {e}")
            return []

    def get_company_info(self, ticker: str) -> dict:
        """Get basic company info."""
        try:
            import yfinance as yf
            stock = yf.Ticker(ticker)
            info = stock.info
            return {
                "name": info.get("longName", ticker),
                "sector": info.get("sector", ""),
                "industry": info.get("industry", ""),
                "market_cap": info.get("marketCap", 0),
                "revenue_ttm": info.get("totalRevenue", 0),
                "employees": info.get("fullTimeEmployees", 0),
            }
        except:
            return {"name": ticker}


# ─── Google Trends ──────────────────────────────────────────────────────────

class GoogleTrendsClient:
    """Pull search interest data as a leading indicator."""

    def get_interest(self, keywords: list, timeframe: str = "today 12-m") -> dict:
        """Get Google Trends interest over time."""
        try:
            from pytrends.request import TrendReq
            pytrends = TrendReq(hl='en-US', tz=300)
            # Batch max 5 keywords
            batches = [keywords[i:i+5] for i in range(0, len(keywords), 5)]
            all_data = {}

            for batch in batches:
                pytrends.build_payload(batch, cat=0, timeframe=timeframe, geo='US')
                interest = pytrends.interest_over_time()
                if interest is not None and not interest.empty:
                    for kw in batch:
                        if kw in interest.columns:
                            series = interest[kw]
                            all_data[kw] = {
                                "current": int(series.iloc[-1]) if len(series) > 0 else 0,
                                "avg_12m": round(float(series.mean()), 1),
                                "trend": self._calc_trend(series),
                                "weekly": {
                                    idx.strftime("%Y-%m-%d"): int(v)
                                    for idx, v in series.items()
                                }
                            }
                time.sleep(1)  # Rate limiting
            return all_data
        except Exception as e:
            logger.error(f"Google Trends error: {e}")
            return {}

    def _calc_trend(self, series) -> str:
        if len(series) < 8:
            return "insufficient_data"
        recent = series.iloc[-4:].mean()
        prior = series.iloc[-8:-4].mean()
        if prior == 0:
            return "new"
        pct = (recent - prior) / prior * 100
        if pct > 15:
            return "accelerating"
        elif pct > 5:
            return "growing"
        elif pct > -5:
            return "stable"
        elif pct > -15:
            return "declining"
        else:
            return "contracting"


# ─── CMS Medicare Part D ────────────────────────────────────────────────────

class CMSClient:
    """Pull Medicare Part D prescriber data (annual, lagged)."""
    BASE = "https://data.cms.gov/data-api/v1/dataset"

    # Dataset IDs for Part D Prescribers by Drug
    DATASETS = {
        "2022": "e8142436-d045-4e91-8242-31e8a73e3912",
        "2021": "4f45fe20-5e43-472f-9a31-5076b7e4077b",
    }

    def get_drug_claims(self, generic_name: str, year: str = "2022") -> dict:
        """Get Part D claim counts and costs for a drug."""
        dataset_id = self.DATASETS.get(year)
        if not dataset_id:
            return {}

        try:
            url = f"{self.BASE}/{dataset_id}/data"
            params = {
                "filter[Gnrc_Name]": generic_name.upper(),
                "size": 5000,
                "offset": 0
            }
            resp = requests.get(url, params=params, timeout=60)
            if resp.status_code == 200:
                records = resp.json()
                if not records:
                    return {"total_claims": 0, "total_cost": 0, "prescriber_count": 0}

                total_claims = sum(int(r.get("Tot_Clms", 0)) for r in records)
                total_cost = sum(float(r.get("Tot_Drug_Cst", 0)) for r in records)
                prescriber_count = len(records)

                return {
                    "total_claims": total_claims,
                    "total_cost": round(total_cost, 2),
                    "prescriber_count": prescriber_count,
                    "year": year,
                    "avg_cost_per_claim": round(total_cost / max(total_claims, 1), 2)
                }
            return {}
        except Exception as e:
            logger.error(f"CMS error for {generic_name}: {e}")
            return {}


# ─── GoodRx Mock (no free public API) ──────────────────────────────────────

class GoodRxMockClient:
    """
    Generate realistic mock pricing data.
    Note: GoodRx does not offer a free public API.
    This generates plausible data for dashboard demonstration.
    Replace with real data source when available.
    """

    # Approximate cash price ranges for seed drugs
    PRICE_RANGES = {
        "ozempic": (800, 1000), "wegovy": (1300, 1700),
        "mounjaro": (900, 1100), "zepbound": (1000, 1300),
        "trulicity": (700, 900), "victoza": (600, 800),
        "keytruda": (9000, 11000), "opdivo": (7000, 9000),
        "tecentriq": (8000, 10000), "lynparza": (6000, 8000),
        "ibrance": (5000, 7000), "skyrizi": (5000, 7000),
        "rinvoq": (4500, 6000), "humira": (3000, 7000),
        "hadlima": (1500, 3000), "opsumit": (6000, 8000),
        "uptravi": (7000, 9000), "tyvaso": (8000, 10000),
        "remodulin": (9000, 12000), "leqvio": (3000, 5000),
        "atorvastatin": (3, 15), "metformin": (3, 10),
        "lisinopril": (3, 12), "amlodipine": (3, 10),
        "metoprolol": (3, 12), "tivdak": (8000, 11000),
        "eliquis": (400, 600), "jardiance": (400, 600),
        "dupixent": (3000, 4000), "stelara": (12000, 16000),
    }

    def get_prices(self, drug_key: str, days_back: int = 365) -> list:
        """Generate mock price history for a drug."""
        prange = self.PRICE_RANGES.get(drug_key, (50, 200))
        base = (prange[0] + prange[1]) / 2
        spread = (prange[1] - prange[0]) / 2

        results = []
        today = date.today()
        # Seed random for consistency
        random.seed(hash(drug_key) + 42)

        trend = random.uniform(-0.0003, 0.0003)  # daily drift

        price = base + random.uniform(-spread * 0.3, spread * 0.3)
        for i in range(days_back, -1, -1):
            d = today - timedelta(days=i)
            # Random walk with mean reversion
            noise = random.gauss(0, spread * 0.01)
            reversion = (base - price) * 0.005
            price = max(prange[0] * 0.8, price + noise + reversion + trend * base)

            if i % 7 == 0:  # Weekly data points
                results.append({
                    "date": d.isoformat(),
                    "price_cash": round(price, 2),
                    "price_fair": round(price * random.uniform(0.6, 0.85), 2),
                    "price_lowest": round(price * random.uniform(0.4, 0.7), 2),
                })
        return results


# ─── Master Data Engine ─────────────────────────────────────────────────────

class RxSignalEngine:
    """Orchestrates all data collection and processing."""

    def __init__(self):
        self.drug_map = load_drug_map()
        self.fda = OpenFDAClient()
        self.sec = SECEdgarClient()
        self.yf = YFinanceClient()
        self.trends = GoogleTrendsClient()
        self.cms = CMSClient()
        self.goodrx = GoodRxMockClient()

    def refresh_all(self, progress_callback=None):
        """Run full data refresh cycle."""
        from database import upsert_drug_price, upsert_utilization, upsert_earnings, log_refresh

        results = {"pricing": 0, "fda": 0, "earnings": 0, "trends": 0}

        # 1. Mock pricing data
        if progress_callback:
            progress_callback("Generating pricing data...")
        for drug_key, info in self.drug_map.items():
            prices = self.goodrx.get_prices(drug_key, days_back=365)
            for p in prices:
                upsert_drug_price(
                    p["date"], drug_key, info.get("brand_name", drug_key),
                    info.get("generic_name", ""), "avg",
                    p["price_cash"], p["price_fair"], p["price_lowest"],
                    info.get("channel", "brand"), "goodrx_mock"
                )
                results["pricing"] += 1
        log_refresh("goodrx_mock", "ok", results["pricing"], "Mock pricing generated")

        # 2. openFDA adverse events
        if progress_callback:
            progress_callback("Pulling FDA adverse events...")
        for drug_key, info in self.drug_map.items():
            gname = info.get("generic_name", "")
            if not gname:
                continue
            aer = self.fda.get_adverse_events(gname, days=180)
            if aer["status"] == "ok" and aer["total"] > 0:
                today_str = date.today().isoformat()
                upsert_utilization(today_str, drug_key, aer_count=aer["total"])
                results["fda"] += 1
            time.sleep(0.3)  # Rate limit
        log_refresh("openfda", "ok", results["fda"], "AER data pulled")

        # 3. Earnings data via yfinance
        if progress_callback:
            progress_callback("Pulling earnings data...")
        tickers_done = set()
        for drug_key, info in self.drug_map.items():
            ticker = info.get("ticker")
            if not ticker or ticker in tickers_done:
                continue
            tickers_done.add(ticker)

            earnings = self.yf.get_earnings_history(ticker)
            for e in earnings:
                upsert_earnings(ticker, e["quarter"], rev_actual=e.get("revenue"),
                              eps_actual=e.get("earnings"))
                results["earnings"] += 1

            # Also try SEC EDGAR for more granular data
            sec_rev = self.sec.get_revenue_history(ticker)
            for s in sec_rev:
                if s.get("quarter") and s.get("revenue"):
                    upsert_earnings(ticker, s["quarter"], rev_actual=s["revenue"],
                                  report_date=s.get("filed"))
            time.sleep(0.5)
        log_refresh("yfinance+edgar", "ok", results["earnings"], "Earnings data pulled")

        return results

    def refresh_trends(self, progress_callback=None):
        """Separate trends refresh (can be flaky)."""
        from database import upsert_utilization

        if progress_callback:
            progress_callback("Pulling Google Trends...")

        count = 0
        # Batch drug names
        drug_names = []
        drug_key_map = {}
        for drug_key, info in self.drug_map.items():
            name = info.get("brand_name", drug_key).split("(")[0].strip()
            drug_names.append(name.lower())
            drug_key_map[name.lower()] = drug_key

        # Process in batches of 5
        for i in range(0, len(drug_names), 5):
            batch = drug_names[i:i+5]
            try:
                trends_data = self.trends.get_interest(batch, timeframe="today 3-m")
                today_str = date.today().isoformat()
                for kw, td in trends_data.items():
                    dk = drug_key_map.get(kw.lower())
                    if dk:
                        upsert_utilization(today_str, dk, gtrends=td.get("current", 0))
                        count += 1
            except Exception as e:
                logger.warning(f"Trends batch error: {e}")
            time.sleep(2)

        from database import log_refresh
        log_refresh("google_trends", "ok", count, "Trends data pulled")
        return count

    def get_ticker_analysis(self, ticker: str) -> dict:
        """Full analysis for a given ticker."""
        ticker = ticker.upper()

        # Find all drugs mapped to this ticker
        matched_drugs = {}
        for drug_key, info in self.drug_map.items():
            t = info.get("ticker")
            if isinstance(t, list):
                if ticker in [x.upper() for x in t]:
                    matched_drugs[drug_key] = info
            elif t and t.upper() == ticker:
                matched_drugs[drug_key] = info

        # Get company info
        company_info = self.yf.get_company_info(ticker)

        # Get earnings
        earnings = self.yf.get_earnings_history(ticker)

        # Get stock price
        stock = self.yf.get_stock_history(ticker, period="1y")

        return {
            "ticker": ticker,
            "company": company_info,
            "matched_drugs": matched_drugs,
            "earnings": earnings,
            "stock_prices": stock[-90:] if stock else [],  # last 90 days
        }

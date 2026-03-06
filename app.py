"""
RxSignal — Drug Pricing & Utilization Intelligence Dashboard
FastAPI Application
"""
import os
import sys
import json
import logging
import threading
from datetime import datetime, date
from typing import Optional

from fastapi import FastAPI, Query, HTTPException, BackgroundTasks
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from fastapi.middleware.cors import CORSMiddleware

# Setup path
sys.path.insert(0, os.path.dirname(__file__))

from database import init_db, get_conn, log_refresh
from data_engine import RxSignalEngine, load_drug_map, save_drug_map
from scoring import calculate_all_scores, get_top_scores, get_score_badge

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("rxsignal")

# ─── App Setup ──────────────────────────────────────────────────────────────

app = FastAPI(
    title="RxSignal",
    description="Drug Pricing & Utilization Intelligence Dashboard",
    version="1.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# Initialize DB on startup
@app.on_event("startup")
async def startup():
    init_db()
    logger.info("RxSignal database initialized")


# ─── Dashboard Route ────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def dashboard():
    """Serve the main dashboard."""
    html_path = os.path.join(STATIC_DIR, "dashboard.html")
    if os.path.exists(html_path):
        with open(html_path) as f:
            return HTMLResponse(content=f.read())
    return HTMLResponse("<h1>RxSignal</h1><p>Dashboard not found. Run setup first.</p>")


# ─── API Routes ─────────────────────────────────────────────────────────────

@app.get("/api/status")
async def api_status():
    """System status and last refresh info."""
    conn = get_conn()
    last_refresh = conn.execute(
        "SELECT * FROM refresh_log ORDER BY timestamp DESC LIMIT 5"
    ).fetchall()
    drug_count = conn.execute("SELECT COUNT(DISTINCT drug_key) FROM drug_prices").fetchone()[0]
    ticker_count = conn.execute("SELECT COUNT(DISTINCT ticker) FROM company_earnings").fetchone()[0]
    price_count = conn.execute("SELECT COUNT(*) FROM drug_prices").fetchone()[0]
    conn.close()

    return {
        "status": "running",
        "version": "1.0.0",
        "database": {
            "drugs_tracked": drug_count,
            "tickers_tracked": ticker_count,
            "price_records": price_count,
        },
        "last_refreshes": [dict(r) for r in last_refresh],
        "timestamp": datetime.utcnow().isoformat()
    }


@app.get("/api/top-drugs")
async def top_drugs(limit: int = Query(10, ge=1, le=50)):
    """Top N most predictive drugs by composite score."""
    conn = get_conn()
    scores = get_top_scores(conn, limit)
    conn.close()

    # Enrich with badges
    for s in scores:
        badge = get_score_badge(s.get("composite_score", 0))
        s["badge"] = badge
        # Parse flags from JSON string
        if isinstance(s.get("flags"), str):
            try:
                s["flags"] = json.loads(s["flags"])
            except:
                s["flags"] = []

    return {"drugs": scores, "updated": datetime.utcnow().isoformat()}


@app.get("/api/drug/{drug_key}")
async def drug_detail(drug_key: str):
    """Detailed data for a specific drug."""
    drug_map = load_drug_map()
    if drug_key not in drug_map:
        raise HTTPException(404, f"Drug '{drug_key}' not found in mapping")

    info = drug_map[drug_key]
    conn = get_conn()

    # Price history
    prices = conn.execute(
        "SELECT date, price_cash, price_fair, price_lowest FROM drug_prices WHERE drug_key=? ORDER BY date",
        (drug_key,)
    ).fetchall()

    # Utilization
    util = conn.execute(
        "SELECT * FROM drug_utilization WHERE drug_key=? ORDER BY date DESC LIMIT 30",
        (drug_key,)
    ).fetchall()

    # Latest score
    score = conn.execute(
        "SELECT * FROM predictiveness_scores WHERE drug_key=? ORDER BY calc_date DESC LIMIT 1",
        (drug_key,)
    ).fetchone()

    conn.close()

    return {
        "drug_key": drug_key,
        "info": info,
        "prices": [dict(p) for p in prices],
        "utilization": [dict(u) for u in util],
        "score": dict(score) if score else None,
        "badge": get_score_badge(score["composite_score"]) if score else None,
    }


@app.get("/api/drug/{drug_key}/prices")
async def drug_prices(drug_key: str, days: int = Query(365, ge=7, le=730)):
    """Price history for charting."""
    conn = get_conn()
    cutoff = (datetime.utcnow() - __import__("datetime").timedelta(days=days)).strftime("%Y-%m-%d")
    prices = conn.execute(
        "SELECT date, price_cash, price_fair, price_lowest FROM drug_prices WHERE drug_key=? AND date>=? ORDER BY date",
        (drug_key, cutoff)
    ).fetchall()
    conn.close()
    return {"drug_key": drug_key, "prices": [dict(p) for p in prices]}


@app.get("/api/ticker/{ticker}")
async def ticker_analysis(ticker: str):
    """Full analysis for a ticker — finds all mapped drugs and scores."""
    ticker = ticker.upper()
    drug_map = load_drug_map()

    # Find matched drugs
    matched = {}
    for dk, info in drug_map.items():
        t = info.get("ticker")
        if isinstance(t, list):
            if ticker in [x.upper() for x in t]:
                matched[dk] = info
        elif t and t.upper() == ticker:
            matched[dk] = info

    if not matched:
        raise HTTPException(404, f"No drugs mapped to ticker '{ticker}'")

    conn = get_conn()

    # Get earnings
    earnings = conn.execute(
        "SELECT * FROM company_earnings WHERE ticker=? ORDER BY quarter",
        (ticker,)
    ).fetchall()

    # Get scores for matched drugs
    drug_scores = []
    for dk in matched:
        score = conn.execute(
            "SELECT * FROM predictiveness_scores WHERE drug_key=? AND ticker=? ORDER BY calc_date DESC LIMIT 1",
            (dk, ticker)
        ).fetchone()
        if score:
            s = dict(score)
            s["badge"] = get_score_badge(s.get("composite_score", 0))
            if isinstance(s.get("flags"), str):
                try:
                    s["flags"] = json.loads(s["flags"])
                except:
                    s["flags"] = []
            drug_scores.append(s)

    # Get price data for each drug
    drug_prices_data = {}
    for dk in matched:
        prices = conn.execute(
            "SELECT date, price_cash FROM drug_prices WHERE drug_key=? ORDER BY date",
            (dk,)
        ).fetchall()
        drug_prices_data[dk] = [dict(p) for p in prices]

    conn.close()

    # Company info via yfinance
    engine = RxSignalEngine()
    company_info = engine.yf.get_company_info(ticker)

    # Calculate overall ticker score
    overall_score = 0
    if drug_scores:
        # Weighted by revenue concentration
        total_weight = sum(s.get("revenue_concentration", 0.05) for s in drug_scores)
        if total_weight > 0:
            overall_score = sum(
                s.get("composite_score", 0) * s.get("revenue_concentration", 0.05)
                for s in drug_scores
            ) / total_weight

    return {
        "ticker": ticker,
        "company": company_info,
        "matched_drugs": matched,
        "drug_scores": drug_scores,
        "drug_prices": drug_prices_data,
        "earnings": [dict(e) for e in earnings],
        "overall_score": round(overall_score, 1),
        "overall_badge": get_score_badge(overall_score),
    }


@app.get("/api/drugs")
async def list_drugs():
    """List all tracked drugs with latest scores."""
    drug_map = load_drug_map()
    conn = get_conn()

    result = []
    for dk, info in drug_map.items():
        score = conn.execute(
            "SELECT composite_score, correlation_r2, flags FROM predictiveness_scores WHERE drug_key=? ORDER BY calc_date DESC LIMIT 1",
            (dk,)
        ).fetchone()

        latest_price = conn.execute(
            "SELECT price_cash, date FROM drug_prices WHERE drug_key=? ORDER BY date DESC LIMIT 1",
            (dk,)
        ).fetchone()

        entry = {
            "drug_key": dk,
            **info,
            "composite_score": score["composite_score"] if score else 0,
            "r2": score["correlation_r2"] if score else 0,
            "latest_price": latest_price["price_cash"] if latest_price else None,
            "price_date": latest_price["date"] if latest_price else None,
        }
        if score:
            entry["badge"] = get_score_badge(score["composite_score"])
        result.append(entry)

    conn.close()
    return {"drugs": sorted(result, key=lambda x: x.get("composite_score", 0), reverse=True)}


@app.get("/api/tickers")
async def list_tickers():
    """List all unique tickers from drug map."""
    drug_map = load_drug_map()
    tickers = set()
    for info in drug_map.values():
        t = info.get("ticker")
        if isinstance(t, list):
            tickers.update(t)
        elif t:
            tickers.add(t)
    tickers.discard(None)
    return {"tickers": sorted(tickers)}


# ─── Drug Map Management ────────────────────────────────────────────────────

@app.post("/api/drugs/add")
async def add_drug(drug: dict):
    """Add a new drug to the mapping."""
    drug_map = load_drug_map()
    key = drug.get("drug_key", "").lower().strip()
    if not key:
        raise HTTPException(400, "drug_key is required")

    drug_map[key] = {
        "generic_name": drug.get("generic_name", ""),
        "brand_name": drug.get("brand_name", key),
        "company": drug.get("company", ""),
        "ticker": drug.get("ticker"),
        "revenue_contribution_pct": drug.get("revenue_contribution_pct", 0),
        "channel": drug.get("channel", "brand"),
        "therapy_area": drug.get("therapy_area", ""),
    }
    save_drug_map(drug_map)
    return {"status": "added", "drug_key": key}


# ─── Data Refresh ────────────────────────────────────────────────────────────

refresh_status = {"running": False, "last_run": None, "message": ""}

@app.post("/api/refresh")
async def trigger_refresh(background_tasks: BackgroundTasks):
    """Trigger a full data refresh."""
    if refresh_status["running"]:
        return {"status": "already_running", "message": refresh_status["message"]}

    background_tasks.add_task(_run_refresh)
    return {"status": "started", "message": "Data refresh initiated"}


@app.get("/api/refresh/status")
async def get_refresh_status():
    return refresh_status


def _run_refresh():
    global refresh_status
    refresh_status = {"running": True, "last_run": None, "message": "Starting..."}
    try:
        engine = RxSignalEngine()

        def progress(msg):
            refresh_status["message"] = msg
            logger.info(f"Refresh: {msg}")

        # Run main data pull
        results = engine.refresh_all(progress_callback=progress)

        # Calculate scores
        progress("Calculating predictiveness scores...")
        conn = get_conn()
        scores = calculate_all_scores(conn)

        refresh_status = {
            "running": False,
            "last_run": datetime.utcnow().isoformat(),
            "message": f"Complete: {results['pricing']} prices, {results['fda']} FDA, {results['earnings']} earnings, {len(scores)} scores"
        }
    except Exception as e:
        logger.error(f"Refresh error: {e}")
        refresh_status = {
            "running": False,
            "last_run": datetime.utcnow().isoformat(),
            "message": f"Error: {str(e)}"
        }


@app.post("/api/refresh/trends")
async def trigger_trends_refresh(background_tasks: BackgroundTasks):
    """Trigger Google Trends refresh separately (can be slow/flaky)."""
    background_tasks.add_task(_run_trends_refresh)
    return {"status": "started"}


def _run_trends_refresh():
    try:
        engine = RxSignalEngine()
        count = engine.refresh_trends()
        logger.info(f"Trends refresh complete: {count} drugs updated")
    except Exception as e:
        logger.error(f"Trends refresh error: {e}")


# ─── Morning Brief ──────────────────────────────────────────────────────────

@app.get("/api/morning-brief")
async def morning_brief():
    """Generate the daily morning brief."""
    conn = get_conn()

    # Get recent price moves
    price_moves = conn.execute("""
        SELECT dp1.drug_key, dp1.price_cash as latest,
               AVG(dp2.price_cash) as avg_30d,
               (dp1.price_cash - AVG(dp2.price_cash)) / AVG(dp2.price_cash) * 100 as pct_change
        FROM drug_prices dp1
        JOIN drug_prices dp2 ON dp1.drug_key = dp2.drug_key
            AND dp2.date >= date(dp1.date, '-30 days')
        WHERE dp1.date = (SELECT MAX(date) FROM drug_prices)
        GROUP BY dp1.drug_key
        HAVING ABS(pct_change) > 2
        ORDER BY ABS(pct_change) DESC
        LIMIT 10
    """).fetchall()

    # Get top scoring drugs
    top = get_top_scores(conn, 5)

    conn.close()

    drug_map = load_drug_map()
    today = date.today().strftime("%Y-%m-%d")

    brief_lines = [f"RXSIGNAL DAILY BRIEF — {today}", ""]

    brief_lines.append("PRICING MOVES (>2% vs. 30-day avg):")
    if price_moves:
        for pm in price_moves:
            info = drug_map.get(pm["drug_key"], {})
            ticker = info.get("ticker", "N/A")
            direction = "+" if pm["pct_change"] > 0 else ""
            brief_lines.append(
                f"  {pm['drug_key'].title()}: ${pm['latest']:.2f} ({direction}{pm['pct_change']:.1f}%) — {ticker} watch"
            )
    else:
        brief_lines.append("  No significant moves today")

    brief_lines.extend(["", "TOP SIGNALS:"])
    for t in top:
        brief_lines.append(
            f"  {t.get('drug_key', '').title()} → {t.get('ticker', 'N/A')} "
            f"(R²={t.get('correlation_r2', 0):.2f}, Score={t.get('composite_score', 0):.0f})"
        )

    brief_text = "\n".join(brief_lines)
    return {"date": today, "brief": brief_text}


# ─── Refresh Log ─────────────────────────────────────────────────────────────

@app.get("/api/logs")
async def refresh_logs(limit: int = Query(20, ge=1, le=100)):
    conn = get_conn()
    logs = conn.execute(
        "SELECT * FROM refresh_log ORDER BY timestamp DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return {"logs": [dict(l) for l in logs]}


# ─── Run ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)

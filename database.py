"""RxSignal Database Module — SQLite schema and helpers."""
import sqlite3
import os
from datetime import datetime, date

DB_PATH = os.path.join(os.path.dirname(__file__), "rxsignal.db")


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    conn = get_conn()
    c = conn.cursor()

    c.executescript("""
    CREATE TABLE IF NOT EXISTS drug_prices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date TEXT NOT NULL,
        drug_key TEXT NOT NULL,
        drug_name TEXT,
        generic_name TEXT,
        pharmacy TEXT DEFAULT 'avg',
        price_cash REAL,
        price_fair REAL,
        price_lowest REAL,
        manufacturer_type TEXT,
        source TEXT DEFAULT 'goodrx_mock',
        UNIQUE(date, drug_key, pharmacy)
    );

    CREATE TABLE IF NOT EXISTS drug_utilization (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date TEXT NOT NULL,
        drug_key TEXT NOT NULL,
        adverse_event_count INTEGER DEFAULT 0,
        google_trends_score INTEGER DEFAULT 0,
        cms_claim_count INTEGER DEFAULT 0,
        cms_total_cost REAL DEFAULT 0,
        shortage_flag INTEGER DEFAULT 0,
        UNIQUE(date, drug_key)
    );

    CREATE TABLE IF NOT EXISTS company_earnings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticker TEXT NOT NULL,
        quarter TEXT NOT NULL,
        revenue_actual REAL,
        revenue_estimate REAL,
        eps_actual REAL,
        eps_estimate REAL,
        report_date TEXT,
        UNIQUE(ticker, quarter)
    );

    CREATE TABLE IF NOT EXISTS stock_prices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticker TEXT NOT NULL,
        date TEXT NOT NULL,
        close_price REAL,
        volume INTEGER,
        UNIQUE(ticker, date)
    );

    CREATE TABLE IF NOT EXISTS predictiveness_scores (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        calc_date TEXT NOT NULL,
        drug_key TEXT NOT NULL,
        ticker TEXT,
        correlation_r2 REAL DEFAULT 0,
        lag_weeks INTEGER DEFAULT 0,
        data_quality_score REAL DEFAULT 0,
        revenue_concentration REAL DEFAULT 0,
        composite_score REAL DEFAULT 0,
        sample_quarters INTEGER DEFAULT 0,
        flags TEXT DEFAULT '[]',
        UNIQUE(calc_date, drug_key, ticker)
    );

    CREATE TABLE IF NOT EXISTS refresh_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT NOT NULL,
        source TEXT NOT NULL,
        status TEXT NOT NULL,
        records_added INTEGER DEFAULT 0,
        message TEXT
    );

    CREATE INDEX IF NOT EXISTS idx_drug_prices_date ON drug_prices(date);
    CREATE INDEX IF NOT EXISTS idx_drug_prices_key ON drug_prices(drug_key);
    CREATE INDEX IF NOT EXISTS idx_util_date ON drug_utilization(date);
    CREATE INDEX IF NOT EXISTS idx_util_key ON drug_utilization(drug_key);
    CREATE INDEX IF NOT EXISTS idx_earnings_ticker ON company_earnings(ticker);
    CREATE INDEX IF NOT EXISTS idx_scores_drug ON predictiveness_scores(drug_key);
    CREATE INDEX IF NOT EXISTS idx_scores_ticker ON predictiveness_scores(ticker);
    """)

    conn.commit()
    conn.close()
    return True


def log_refresh(source, status, records=0, message=""):
    conn = get_conn()
    conn.execute(
        "INSERT INTO refresh_log (timestamp, source, status, records_added, message) VALUES (?,?,?,?,?)",
        (datetime.utcnow().isoformat(), source, status, records, message)
    )
    conn.commit()
    conn.close()


def upsert_drug_price(date_str, drug_key, drug_name, generic_name, pharmacy,
                       price_cash, price_fair, price_lowest, mfr_type, source="goodrx_mock"):
    conn = get_conn()
    conn.execute("""
        INSERT INTO drug_prices (date, drug_key, drug_name, generic_name, pharmacy,
                                  price_cash, price_fair, price_lowest, manufacturer_type, source)
        VALUES (?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(date, drug_key, pharmacy) DO UPDATE SET
            price_cash=excluded.price_cash,
            price_fair=excluded.price_fair,
            price_lowest=excluded.price_lowest
    """, (date_str, drug_key, drug_name, generic_name, pharmacy,
          price_cash, price_fair, price_lowest, mfr_type, source))
    conn.commit()
    conn.close()


def upsert_utilization(date_str, drug_key, aer_count=0, gtrends=0,
                        cms_claims=0, cms_cost=0, shortage=False):
    conn = get_conn()
    conn.execute("""
        INSERT INTO drug_utilization (date, drug_key, adverse_event_count, google_trends_score,
                                       cms_claim_count, cms_total_cost, shortage_flag)
        VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(date, drug_key) DO UPDATE SET
            adverse_event_count=CASE WHEN excluded.adverse_event_count>0 THEN excluded.adverse_event_count ELSE drug_utilization.adverse_event_count END,
            google_trends_score=CASE WHEN excluded.google_trends_score>0 THEN excluded.google_trends_score ELSE drug_utilization.google_trends_score END,
            cms_claim_count=CASE WHEN excluded.cms_claim_count>0 THEN excluded.cms_claim_count ELSE drug_utilization.cms_claim_count END,
            cms_total_cost=CASE WHEN excluded.cms_total_cost>0 THEN excluded.cms_total_cost ELSE drug_utilization.cms_total_cost END,
            shortage_flag=CASE WHEN excluded.shortage_flag=1 THEN 1 ELSE drug_utilization.shortage_flag END
    """, (date_str, drug_key, aer_count, gtrends, cms_claims, cms_cost, int(shortage)))
    conn.commit()
    conn.close()


def upsert_earnings(ticker, quarter, rev_actual=None, rev_est=None,
                     eps_actual=None, eps_est=None, report_date=None):
    conn = get_conn()
    conn.execute("""
        INSERT INTO company_earnings (ticker, quarter, revenue_actual, revenue_estimate,
                                       eps_actual, eps_estimate, report_date)
        VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(ticker, quarter) DO UPDATE SET
            revenue_actual=COALESCE(excluded.revenue_actual, company_earnings.revenue_actual),
            revenue_estimate=COALESCE(excluded.revenue_estimate, company_earnings.revenue_estimate),
            eps_actual=COALESCE(excluded.eps_actual, company_earnings.eps_actual),
            eps_estimate=COALESCE(excluded.eps_estimate, company_earnings.eps_estimate),
            report_date=COALESCE(excluded.report_date, company_earnings.report_date)
    """, (ticker, quarter, rev_actual, rev_est, eps_actual, eps_est, report_date))
    conn.commit()
    conn.close()


if __name__ == "__main__":
    init_db()
    print(f"Database initialized at {DB_PATH}")

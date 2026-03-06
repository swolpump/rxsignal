# RxSignal — Drug Pricing & Utilization Intelligence Dashboard

## Quick Start (Local)
```bash
cd rxsignal
pip install -r requirements.txt
python database.py          # Initialize DB
python -c "
from data_engine import RxSignalEngine
from scoring import calculate_all_scores
from database import get_conn
engine = RxSignalEngine()
engine.refresh_all(progress_callback=print)
calculate_all_scores(get_conn())
"                            # Seed initial data
uvicorn app:app --host 0.0.0.0 --port 8080
```
Then open http://localhost:8080

## Deploy to Cloud (Render / Railway / Fly.io)

### Option 1: Render.com (Free Tier)
1. Push this folder to a GitHub repo
2. Go to render.com → New Web Service → Connect repo
3. Build command: `pip install -r requirements.txt && python database.py`
4. Start command: `uvicorn app:app --host 0.0.0.0 --port $PORT`

### Option 2: Railway.app
1. Push to GitHub
2. railway.app → New Project → Deploy from GitHub
3. Railway auto-detects Python, uses Dockerfile

### Option 3: Docker (any host)
```bash
docker build -t rxsignal .
docker run -p 8080:8080 rxsignal
```

## Data Sources
| Source | Type | Status |
|--------|------|--------|
| GoodRx | Pricing | Mock (no free API) |
| openFDA | Adverse Events | Live |
| SEC EDGAR | Company Financials | Live |
| yfinance | Stock + Earnings | Live |
| Google Trends | Search Interest | Live (rate-limited) |
| CMS Part D | Medicare Claims | Annual (lagged) |

## API Endpoints
- `GET /` — Dashboard
- `GET /api/status` — System status
- `GET /api/top-drugs?limit=10` — Leaderboard
- `GET /api/drugs` — All tracked drugs
- `GET /api/drug/{key}` — Drug detail
- `GET /api/ticker/{ticker}` — Ticker analysis
- `GET /api/morning-brief` — Daily brief
- `POST /api/refresh` — Trigger data refresh
- `POST /api/drugs/add` — Add new drug

## Scoring Methodology
Composite Score (0-100) = 40% R² correlation + 20% data quality + 20% revenue concentration + 10% signal lead time + 10% sample size

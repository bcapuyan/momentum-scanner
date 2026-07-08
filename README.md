# Momentum Scanner (Ross-Cameron style)

A Python + web-dashboard stock scanner that reproduces the stock-selection criteria
described in the transcripts: low-priced, low-float small caps that are the day's
biggest percentage gainers on unusually high relative volume, with a news catalyst.

## The 5 pillars (filters)
1. **Price** – default $2–$20
2. **% Gain** – default ≥ 10% vs prior close (raise to 50+ for only the hottest)
3. **Relative Volume** – default ≥ 5× the 10-day average
4. **Float** – default ≤ 20M shares
5. **News catalyst** – shown as a per-ticker news link to confirm by eye

## Run it
```bash
pip install -r requirements.txt
python app.py
# open http://127.0.0.1:5000
```

## How it works
- **Universe:** pulls the current top % gainers from Finviz (free), or paste your own
  tickers ("My tickers" mode).
- **Enrichment:** yfinance supplies price, % change, volume, 10-day avg volume, float,
  and 1-minute bars used to compute VWAP for the filtered hits.
- **Filtering:** the 5 pillars are applied in Python (fully under your control via the
  sliders in the UI). Results are ranked by % gain and tagged with a pillars score (x/5).
- **Front end:** a dark, sortable dashboard with live filter controls, auto-refresh,
  color-coded % change / relative volume, an above/below-VWAP flag, and chart + news links.

## Notes & limits
- **Free data is delayed** (Finviz/yfinance are ~15 min delayed and rate-limited). For
  real-time HOD scanning you'd swap in a paid feed (Polygon, Finnhub, Alpaca) — the
  `enrich_one` / `fetch_universe` functions are the only places to change.
- If no data source is reachable, the app automatically serves **DEMO** sample data so
  the interface still works (the badge turns amber and says DEMO).
- Float and news are the two pillars Ross confirms by judgment; float is filtered when
  yfinance returns it, and news is a click-through link.
- Educational tool, **not trading advice**. Trading is risky.

## Swapping in a real-time feed
Replace the body of `fetch_universe()` (returns a list of tickers) and `enrich_one()`
(returns price / prev_close / volume / avg_vol) with calls to your data provider.
Everything else — filtering, scoring, UI — stays the same.

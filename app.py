"""
Ross-Cameron-style momentum stock scanner.
Backend: Flask. Data: Finviz top-gainers (universe) + yfinance (enrichment).
Falls back to bundled DEMO data when no network / data source is available,
so the UI always works.

Run:  pip install -r requirements.txt  &&  python app.py
Then open http://127.0.0.1:5000
"""
from flask import Flask, request, jsonify, Response
import concurrent.futures as cf
import time

app = Flask(__name__)

# ---------------------------------------------------------------- DEMO DATA
# Used when live sources are unreachable, so the front end is always testable.
DEMO = [
    # ticker, price, prev_close, volume, avg_vol, float_shares, has_news
    ("NPT",  8.55,  1.90, 119_000_000, 4_000_000,  3_100_000, True),
    ("DSY",  9.10,  1.05,  60_000_000, 2_800_000,  4_200_000, True),
    ("UPC",  6.40,  4.10,  35_000_000,   900_000,   800_000, True),
    ("SVRE", 8.00,  2.50,  40_000_000, 1_500_000,  2_400_000, True),
    ("CLRO", 5.40,  3.10,  28_000_000, 1_100_000,  2_000_000, True),
    ("SILO", 9.03,  6.10,  22_000_000, 1_800_000,  3_500_000, True),
    ("PLSM",19.50,  4.00,  40_000_000, 2_500_000,  3_500_000, True),
    ("BIGX",52.00, 40.00,   6_000_000, 5_000_000, 55_000_000, True),   # too expensive / high float
    ("CHEP", 1.20,  0.70, 200_000_000,10_000_000, 30_000_000, True),   # too cheap
    ("SLOW", 7.10,  6.90,     300_000,   250_000,  4_000_000, False),  # no move / low vol
]

def demo_rows():
    out = []
    for t, price, prev, vol, avg, flt, news in DEMO:
        out.append(dict(ticker=t, price=price, prev_close=prev, volume=vol,
                        avg_vol=avg, float_shares=flt, has_news=news,
                        pct_change=(price - prev) / prev * 100.0,
                        rel_vol=(vol / avg) if avg else 0.0,
                        above_vwap=price > prev))  # rough proxy for demo
    return out

# ---------------------------------------------------------------- LIVE DATA
def fetch_universe(limit=60):
    """Top % gainers from Finviz (free). Returns list of tickers."""
    try:
        from finvizfinance.screener.overview import Overview
        ov = Overview()
        ov.set_filter(signal="Top Gainers")
        df = ov.screener_view(order="Change", verbose=0)
        return list(df["Ticker"].head(limit))
    except Exception:
        return []

def enrich_one(t):
    import yfinance as yf
    try:
        fi = yf.Ticker(t).fast_info
        price = float(fi["last_price"])
        prev = float(fi["previous_close"])
        vol = float(fi["last_volume"])
        avg = float(fi.get("ten_day_average_volume") or fi.get("three_month_average_volume") or 0)
        if not (price and prev and avg):
            return None
        return dict(ticker=t, price=price, prev_close=prev, volume=vol, avg_vol=avg,
                    pct_change=(price - prev) / prev * 100.0,
                    rel_vol=vol / avg if avg else 0.0,
                    float_shares=None, has_news=None, above_vwap=None)
    except Exception:
        return None

def add_float(row):
    """Slow .info call — only run on filtered survivors."""
    import yfinance as yf
    try:
        info = yf.Ticker(row["ticker"]).info
        row["float_shares"] = info.get("floatShares") or info.get("sharesOutstanding")
    except Exception:
        row["float_shares"] = None
    return row

def add_vwap(row):
    import yfinance as yf
    try:
        h = yf.Ticker(row["ticker"]).history(period="1d", interval="1m")
        if len(h):
            tp = (h["High"] + h["Low"] + h["Close"]) / 3.0
            vwap = (tp * h["Volume"]).cumsum() / h["Volume"].cumsum()
            row["above_vwap"] = bool(row["price"] > float(vwap.iloc[-1]))
    except Exception:
        pass
    return row

# ---------------------------------------------------------------- FILTERING
def run_scan(f):
    tickers = f.get("tickers") or []
    source = "LIVE"
    if tickers:
        rows = [r for r in (enrich_one(t) for t in tickers) if r]
    else:
        uni = fetch_universe(f.get("universe_limit", 60))
        rows = []
        if uni:
            with cf.ThreadPoolExecutor(max_workers=12) as ex:
                rows = [r for r in ex.map(enrich_one, uni) if r]
    if not rows:                       # nothing came back -> demo
        rows, source = demo_rows(), "DEMO"

    # pillar filters (price / %gain / rel vol / volume) first
    keep = []
    for r in rows:
        if not (f["min_price"] <= r["price"] <= f["max_price"]):
            continue
        if r["pct_change"] < f["min_change"]:
            continue
        if r["rel_vol"] < f["min_relvol"]:
            continue
        if r["volume"] < f["min_volume"]:
            continue
        keep.append(r)

    # enrich survivors with float + vwap (skip for demo, already present)
    if source == "LIVE" and keep:
        with cf.ThreadPoolExecutor(max_workers=8) as ex:
            keep = list(ex.map(add_float, keep))
            keep = list(ex.map(add_vwap, keep))

    # float filter (only if we have the data)
    out = []
    for r in keep:
        fs = r.get("float_shares")
        if fs is not None and f["max_float"] and fs > f["max_float"]:
            continue
        r["pillars"] = pillar_count(r, f)
        out.append(r)

    out.sort(key=lambda r: r["pct_change"], reverse=True)
    return out, source

def pillar_count(r, f):
    n = 0
    if f["min_price"] <= r["price"] <= f["max_price"]:
        n += 1
    if r["pct_change"] >= f["min_change"]:
        n += 1
    if r["rel_vol"] >= f["min_relvol"]:
        n += 1
    fs = r.get("float_shares")
    if fs is not None and (not f["max_float"] or fs <= f["max_float"]):
        n += 1
    if r.get("has_news"):
        n += 1
    return n

# ---------------------------------------------------------------- ROUTES
@app.route("/api/scan", methods=["POST"])
def api_scan():
    b = request.get_json(force=True) or {}
    f = dict(
        min_price=float(b.get("min_price", 2)),
        max_price=float(b.get("max_price", 20)),
        min_change=float(b.get("min_change", 10)),
        min_relvol=float(b.get("min_relvol", 5)),
        max_float=float(b.get("max_float", 20_000_000)) or 0,
        min_volume=float(b.get("min_volume", 500_000)),
        tickers=[t.strip().upper() for t in (b.get("tickers") or []) if t.strip()],
        universe_limit=int(b.get("universe_limit", 60)),
    )
    t0 = time.time()
    rows, source = run_scan(f)
    return jsonify(dict(rows=rows, source=source, count=len(rows),
                        elapsed=round(time.time() - t0, 1)))

@app.route("/")
def index():
    return Response(HTML, mimetype="text/html")

HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Momentum Scanner</title>
<style>
:root{--bg:#0d1117;--panel:#161b22;--line:#273040;--txt:#e6edf3;--mut:#8b949e;--grn:#2ea043;--red:#f85149;--acc:#58a6ff;--amber:#d29922;}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.4 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif}
header{display:flex;align-items:center;gap:14px;padding:12px 18px;background:var(--panel);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5}
header h1{font-size:16px;margin:0;font-weight:700;letter-spacing:.3px}
header .badge{font-size:11px;color:#0d1117;background:var(--grn);padding:2px 8px;border-radius:10px;font-weight:700}
header .status{margin-left:auto;color:var(--mut);font-size:12px;text-align:right}
.filters{display:flex;flex-wrap:wrap;gap:14px;align-items:flex-end;padding:14px 18px;background:var(--panel);border-bottom:1px solid var(--line)}
.fld{display:flex;flex-direction:column;gap:4px}
.fld label{font-size:11px;color:var(--mut);text-transform:uppercase;letter-spacing:.4px}
.fld input,.fld select{background:#0d1117;border:1px solid var(--line);color:var(--txt);border-radius:6px;padding:7px 9px;width:110px;font:13px monospace}
textarea{background:#0d1117;border:1px solid var(--line);color:var(--txt);border-radius:6px;padding:7px 9px;width:220px;height:38px;font:12px monospace;resize:vertical}
button{background:var(--acc);border:none;color:#04101f;font-weight:700;padding:9px 18px;border-radius:6px;cursor:pointer;font-size:14px}
button:hover{filter:brightness(1.1)}
.chk{display:flex;align-items:center;gap:6px;color:var(--mut);font-size:12px}
main{padding:0 18px 40px}
table{width:100%;border-collapse:collapse;margin-top:10px;font-variant-numeric:tabular-nums}
th,td{padding:9px 10px;text-align:right;border-bottom:1px solid var(--line);white-space:nowrap}
th{position:sticky;top:0;color:var(--mut);font-size:11px;text-transform:uppercase;letter-spacing:.4px;cursor:pointer;user-select:none;background:var(--bg)}
th:first-child,td:first-child{text-align:left}
tbody tr:hover{background:#1b2230}
.tk{font-weight:700;font-size:15px;color:var(--acc);text-decoration:none}
.tk:hover{text-decoration:underline}
.pos{color:var(--grn);font-weight:700}.neg{color:var(--red);font-weight:700}
.hot{color:var(--amber);font-weight:700}
.pill{display:inline-block;min-width:34px;text-align:center;padding:2px 6px;border-radius:10px;font-size:12px;font-weight:700}
.p5{background:rgba(46,160,67,.18);color:var(--grn)}.p4{background:rgba(210,153,34,.18);color:var(--amber)}.plow{background:rgba(139,148,158,.15);color:var(--mut)}
.yes{color:var(--grn);font-weight:700}.no{color:var(--mut)}
.na{color:var(--mut)}
.links a{color:var(--mut);text-decoration:none;margin-left:8px;font-size:12px}
.links a:hover{color:var(--acc)}
.empty{color:var(--mut);text-align:center;padding:40px}
.spin{display:inline-block;width:14px;height:14px;border:2px solid var(--line);border-top-color:var(--acc);border-radius:50%;animation:s 0.7s linear infinite;vertical-align:-2px}
@keyframes s{to{transform:rotate(360deg)}}
.demo{background:var(--amber)!important}
</style></head>
<body>
<header>
  <h1>⚡ Momentum Scanner</h1><span class="badge" id="srcBadge">READY</span>
  <div class="status" id="status">Ross-style 5-pillar filter &middot; not trading advice</div>
</header>

<div class="filters">
  <div class="fld"><label>Min Price $</label><input id="min_price" type="number" step="0.5" value="2"></div>
  <div class="fld"><label>Max Price $</label><input id="max_price" type="number" step="0.5" value="20"></div>
  <div class="fld"><label>Min % Gain</label><input id="min_change" type="number" step="5" value="10"></div>
  <div class="fld"><label>Min Rel Vol</label><input id="min_relvol" type="number" step="1" value="5"></div>
  <div class="fld"><label>Max Float (M)</label><input id="max_float" type="number" step="1" value="20"></div>
  <div class="fld"><label>Min Volume</label><input id="min_volume" type="number" step="100000" value="500000"></div>
  <div class="fld"><label>Universe</label>
    <select id="universe"><option value="gainers">Finviz Top Gainers</option><option value="custom">My tickers</option></select>
  </div>
  <div class="fld" id="tkWrap" style="display:none"><label>Tickers (space/comma)</label><textarea id="tickers" placeholder="AAPL TSLA NPT ..."></textarea></div>
  <button id="scanBtn">Scan</button>
  <label class="chk"><input type="checkbox" id="auto"> auto-refresh 30s</label>
</div>

<main>
  <table id="tbl">
    <thead><tr>
      <th data-k="ticker">Ticker</th>
      <th data-k="price">Price</th>
      <th data-k="pct_change">% Chg</th>
      <th data-k="rel_vol">Rel Vol</th>
      <th data-k="float_shares">Float</th>
      <th data-k="volume">Volume</th>
      <th data-k="above_vwap">VWAP</th>
      <th data-k="pillars">Pillars</th>
      <th>Links</th>
    </tr></thead>
    <tbody id="rows"><tr><td class="empty" colspan="9">Hit <b>Scan</b> to load candidates.</td></tr></tbody>
  </table>
</main>

<script>
const $=id=>document.getElementById(id);
let last=[], sortK="pct_change", sortDir=-1, timer=null;

$("universe").onchange=e=>{ $("tkWrap").style.display = e.target.value==="custom" ? "flex":"none"; };
$("scanBtn").onclick=scan;
$("auto").onchange=e=>{ clearInterval(timer); if(e.target.checked){ timer=setInterval(scan,30000); scan(); } };
document.querySelectorAll("th[data-k]").forEach(th=>th.onclick=()=>{
  const k=th.dataset.k; sortDir = (k===sortK)? -sortDir : -1; sortK=k; render();
});

function fmtNum(n){ if(n==null) return '<span class="na">n/a</span>';
  if(n>=1e9) return (n/1e9).toFixed(2)+'B'; if(n>=1e6) return (n/1e6).toFixed(1)+'M';
  if(n>=1e3) return (n/1e3).toFixed(0)+'K'; return (+n).toFixed(0); }

async function scan(){
  const uni=$("universe").value;
  const body={
    min_price:+$("min_price").value, max_price:+$("max_price").value,
    min_change:+$("min_change").value, min_relvol:+$("min_relvol").value,
    max_float:(+$("max_float").value)*1e6, min_volume:+$("min_volume").value,
    tickers: uni==="custom" ? $("tickers").value.split(/[\s,]+/) : []
  };
  $("srcBadge").textContent="SCANNING"; $("srcBadge").classList.remove("demo");
  $("status").innerHTML='<span class="spin"></span> querying data source...';
  try{
    const r=await fetch("/api/scan",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const d=await r.json(); last=d.rows;
    $("srcBadge").textContent=d.source; $("srcBadge").classList.toggle("demo", d.source==="DEMO");
    $("status").innerHTML=`${d.count} matches &middot; ${d.elapsed}s &middot; ${d.source==="DEMO"?"offline sample data":"live"} &middot; ${new Date().toLocaleTimeString()}`;
    render();
  }catch(e){ $("status").textContent="error: "+e; $("srcBadge").textContent="ERROR"; }
}

function render(){
  const rows=[...last].sort((a,b)=>{
    let x=a[sortK], y=b[sortK]; if(x==null)x=-Infinity; if(y==null)y=-Infinity;
    if(typeof x==="string") return sortDir*x.localeCompare(y);
    return sortDir*(x-y);
  });
  const tb=$("rows"); tb.innerHTML="";
  if(!rows.length){ tb.innerHTML='<tr><td class="empty" colspan="9">No stocks match these filters right now.</td></tr>'; return; }
  for(const r of rows){
    const pc=r.pct_change, pcl=pc>=0?"pos":"neg";
    const rvCls=r.rel_vol>=10?"hot":"pos";
    const pcls=r.pillars>=5?"p5":r.pillars>=4?"p4":"plow";
    const vw = r.above_vwap==null?'<span class="na">n/a</span>':(r.above_vwap?'<span class="yes">above</span>':'<span class="no">below</span>');
    const tr=document.createElement("tr");
    tr.innerHTML=`
      <td><a class="tk" href="https://finviz.com/quote.ashx?t=${r.ticker}" target="_blank">${r.ticker}</a></td>
      <td>$${r.price.toFixed(2)}</td>
      <td class="${pcl}">${pc>=0?"+":""}${pc.toFixed(1)}%</td>
      <td class="${rvCls}">${r.rel_vol.toFixed(1)}x</td>
      <td>${fmtNum(r.float_shares)}</td>
      <td>${fmtNum(r.volume)}</td>
      <td>${vw}</td>
      <td><span class="pill ${pcls}">${r.pillars}/5</span></td>
      <td class="links">
        <a href="https://www.tradingview.com/chart/?symbol=${r.ticker}" target="_blank">chart</a>
        <a href="https://finviz.com/quote.ashx?t=${r.ticker}#news" target="_blank">news</a>
      </td>`;
    tb.appendChild(tr);
  }
}
</script>
</body></html>"""

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)

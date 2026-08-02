#!/usr/bin/env python3
"""A local, dependency-free scanner for the supplied Futu MACD rule set."""
from __future__ import annotations

import concurrent.futures
import html
import json
import os
import sqlite3
import smtplib
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
try:
    from zoneinfo import ZoneInfo
except ImportError:  # Python 3.8 compatibility.
    from backports.zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "scanner.db"
WEB_DIR = ROOT / "web"
HOST, PORT = "127.0.0.1", 8787
DAILY_SCAN_TIME = os.getenv("DAILY_SCAN_TIME", "08:00")  # Asia/Shanghai; set empty to disable.
DEFAULT_PARAMS = {"short": 12, "long": 26, "m": 9, "smooth": 5}
FALLBACK_SP500 = "AAPL,MSFT,AMZN,NVDA,GOOGL,GOOG,META,BRK-B,LLY,AVGO,JPM,V,UNH,XOM,MA,WMT,PG,JNJ,HD,COST,MRK,ABBV,KO,PEP,BAC,CVX,CRM,ADBE,CSCO,TMO,ACN,MCD,ABT,LIN,DHR,DIS,NKE,INTC,AMD,QCOM,ORCL,IBM,GE,CAT,BA,RTX,NEE,UPS,LOW,SPGI"
FALLBACK_NDX = "AAPL,MSFT,NVDA,AMZN,META,AVGO,GOOGL,GOOG,COST,NFLX,TMUS,CSCO,AMD,PEP,ADBE,LIN,QCOM,INTU,TXN,AMGN,AMAT,ISRG,BKNG,VRTX,ADP,REGN,MDLZ,GILD,PANW,MAR,SBUX,CTAS,KLAC,ASML,LRCX,MU,CDNS,SNPS,ORLY,MRVL,FTNT,DDOG,CRWD,ABNB"
DB_LOCK = threading.Lock()
SCAN_LOCK = threading.Lock()
SCAN_STATE = {"running": False, "started_at": None, "finished_at": None, "done": 0, "total": 0, "errors": []}
BEIJING = ZoneInfo("Asia/Shanghai")


def connection():
    DATA_DIR.mkdir(exist_ok=True)
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with connection() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS watchlist (symbol TEXT PRIMARY KEY, note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS universe (kind TEXT NOT NULL, symbol TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY(kind, symbol));
        CREATE TABLE IF NOT EXISTS prices (symbol TEXT NOT NULL, day TEXT NOT NULL, open REAL, high REAL, low REAL, close REAL NOT NULL, volume INTEGER, PRIMARY KEY(symbol, day));
        CREATE TABLE IF NOT EXISTS signals (symbol TEXT NOT NULL, day TEXT NOT NULL, score INTEGER NOT NULL, labels TEXT NOT NULL, close REAL NOT NULL, dif REAL NOT NULL, dea REAL NOT NULL, macd REAL NOT NULL, PRIMARY KEY(symbol, day));
        CREATE TABLE IF NOT EXISTS scan_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, trigger TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, total INTEGER NOT NULL DEFAULT 0, completed INTEGER NOT NULL DEFAULT 0, errors TEXT NOT NULL DEFAULT '[]', email_sent INTEGER NOT NULL DEFAULT 0, email_error TEXT);
        CREATE TABLE IF NOT EXISTS scan_hits (run_id INTEGER NOT NULL, symbol TEXT NOT NULL, day TEXT NOT NULL, score INTEGER NOT NULL, labels TEXT NOT NULL, close REAL NOT NULL, dif REAL NOT NULL, dea REAL NOT NULL, macd REAL NOT NULL, PRIMARY KEY(run_id, symbol), FOREIGN KEY(run_id) REFERENCES scan_runs(id));
        CREATE TABLE IF NOT EXISTS email_settings (id INTEGER PRIMARY KEY CHECK(id = 1), host TEXT NOT NULL, port INTEGER NOT NULL, username TEXT NOT NULL, password TEXT NOT NULL, sender TEXT NOT NULL, recipients TEXT NOT NULL, use_ssl INTEGER NOT NULL DEFAULT 1, use_tls INTEGER NOT NULL DEFAULT 0);
        """)
        for kind, symbols in (("sp500", FALLBACK_SP500), ("nasdaq100", FALLBACK_NDX)):
            exists = con.execute("SELECT 1 FROM universe WHERE kind=? LIMIT 1", (kind,)).fetchone()
            if not exists:
                con.executemany("INSERT OR IGNORE INTO universe(kind,symbol,updated_at) VALUES(?,?,?)", [(kind, x, now()) for x in symbols.split(",")])
    os.chmod(DB_PATH, 0o600)


def now(): return datetime.now(BEIJING).isoformat(timespec="seconds")
def today_beijing(): return datetime.now(BEIJING).date()
def iso_day(value): return datetime.utcfromtimestamp(value).strftime("%Y-%m-%d")


class TableParser(HTMLParser):
    def __init__(self):
        super().__init__(); self.tables=[]; self.table=None; self.row=None; self.cell=None
    def handle_starttag(self, tag, attrs):
        if tag == "table": self.table=[]
        elif tag == "tr" and self.table is not None: self.row=[]
        elif tag in ("td", "th") and self.row is not None: self.cell=[]
    def handle_data(self, data):
        if self.cell is not None: self.cell.append(data)
    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.row.append("".join(self.cell).strip()); self.cell=None
        elif tag == "tr" and self.row is not None:
            if self.row: self.table.append(self.row)
            self.row=None
        elif tag == "table" and self.table is not None:
            if self.table: self.tables.append(self.table)
            self.table=None


def request_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 MACD-Dip-Scanner/1.0"})
    with urllib.request.urlopen(request, timeout=25) as response:
        return json.loads(response.read().decode("utf-8"))


def refresh_universe(kind):
    if kind == "nasdaq100":
        payload = request_json("https://api.nasdaq.com/api/quote/list-type/nasdaq100")
        rows = payload.get("data", {}).get("data", {}).get("rows", [])
        symbols = [r.get("symbol", "").upper().replace(".", "-") for r in rows]
        symbols = [x for x in symbols if x and all(c.isalnum() or c in "-^" for c in x)]
        if len(symbols) < 70: raise RuntimeError("Could not retrieve the Nasdaq-100 constituent list")
        with connection() as con:
            con.execute("DELETE FROM universe WHERE kind=?", (kind,))
            con.executemany("INSERT INTO universe(kind,symbol,updated_at) VALUES(?,?,?)", [(kind, x, now()) for x in sorted(set(symbols))])
        return len(set(symbols))
    url = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies" if kind == "sp500" else "https://en.wikipedia.org/wiki/Nasdaq-100"
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 MACD-Dip-Scanner/1.0"})
    with urllib.request.urlopen(request, timeout=25) as response: html = response.read().decode("utf-8", "ignore")
    parser = TableParser(); parser.feed(html)
    symbols = []
    for table in parser.tables:
        header = [x.lower() for x in table[0]]
        column = next((i for i, x in enumerate(header) if x in ("symbol", "ticker", "ticker symbol")), None)
        if column is not None:
            values = [r[column].strip().upper().replace(".", "-") for r in table[1:] if len(r) > column]
            values = [x for x in values if x and all(c.isalnum() or c in "-^" for c in x)]
            if len(values) > len(symbols): symbols = values
    minimum = 400 if kind == "sp500" else 70
    if len(symbols) < minimum: raise RuntimeError(f"Could not parse a current {kind} constituent list")
    with connection() as con:
        con.execute("DELETE FROM universe WHERE kind=?", (kind,))
        con.executemany("INSERT INTO universe(kind,symbol,updated_at) VALUES(?,?,?)", [(kind, x, now()) for x in sorted(set(symbols))])
    return len(set(symbols))


def daily_scheduler():
    """Run once per Beijing weekday after the configured time, without blocking HTTP."""
    last_run = None
    while True:
        current = datetime.now(BEIJING)
        if DAILY_SCAN_TIME and current.weekday() < 5 and current.strftime("%H:%M") >= DAILY_SCAN_TIME and last_run != current.date():
            if not SCAN_STATE["running"]:
                threading.Thread(target=scan, kwargs={"scope": "all", "trigger": "scheduled", "email_on_hits": True}, daemon=True).start()
                last_run = current.date()
        time.sleep(30)


def fetch_prices(symbol, start="2018-01-01", end=None):
    end = end or (today_beijing() + timedelta(days=1)).isoformat()
    start_ts = int(datetime.fromisoformat(start).timestamp())
    end_ts = int(datetime.fromisoformat(end).timestamp())
    quote = urllib.parse.quote(symbol)
    payload = request_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{quote}?period1={start_ts}&period2={end_ts}&interval=1d&events=history&includeAdjustedClose=true")
    result = payload["chart"]["result"][0]; timestamps = result.get("timestamp", [])
    quote_data = result["indicators"]["quote"][0]
    rows = []
    for i, ts in enumerate(timestamps):
        close = quote_data["close"][i]
        if close is not None:
            rows.append({"day": iso_day(ts), "open": quote_data["open"][i], "high": quote_data["high"][i], "low": quote_data["low"][i], "close": close, "volume": quote_data["volume"][i] or 0})
    if not rows: raise RuntimeError("No daily prices returned")
    with connection() as con:
        con.executemany("INSERT OR REPLACE INTO prices(symbol,day,open,high,low,close,volume) VALUES(:symbol,:day,:open,:high,:low,:close,:volume)", [{**r, "symbol": symbol} for r in rows])
    return rows


def ema(values, period):
    alpha = 2 / (period + 1); result=[]; current=None
    for value in values:
        current = value if current is None else alpha * value + (1 - alpha) * current
        result.append(current)
    return result


def cross(a, b, i): return i > 0 and a[i - 1] <= b[i - 1] and a[i] > b[i]


def calculate_signals(rows, params=DEFAULT_PARAMS):
    closes = [r["close"] for r in rows]
    dif = [a - b for a, b in zip(ema(closes, params["short"]), ema(closes, params["long"]))]
    dea = ema(dif, params["m"]); macd = [(a - b) * 2 for a, b in zip(dif, dea)]; smooth = ema(macd, params["smooth"])
    golden_indices=[]; output=[]
    for i, row in enumerate(rows):
        golden = cross(dif, dea, i)
        below_golden = golden and max(dif[i], dea[i]) <= 0
        macd_zero = cross(macd, [0] * len(macd), i)
        labels=[]
        if below_golden: labels.append("零轴下金叉")
        if cross(dea, dif, i) and min(dif[i], 0) >= 0: labels.append("零轴上死叉")
        if cross(dea, dif, i) and max(dif[i], dea[i]) <= 0: labels.append("零轴下死叉")
        # Match formula: golden crosses since last DEA >= 0, and its 2nd occurrence is unique in the latest 30 bars.
        if golden: golden_indices.append(i)
        last_nonnegative = max((j for j in range(i, -1, -1) if dea[j] >= 0), default=-1)
        count_since = sum(1 for j in golden_indices if j > last_nonnegative)
        second_golden = golden and dea[i] < 0 and count_since == 2
        if second_golden: labels.append("零轴下第二次金叉")
        prev_golden = next((j for j in reversed(golden_indices[:-1]) if j < i), None) if golden else None
        bottom_div = golden and prev_golden is not None and closes[prev_golden] > closes[i] and macd[i] > macd[prev_golden] and cross(macd, smooth, i)
        if bottom_div: labels.append("金叉底背")
        prev_death = next((j for j in range(i - 1, -1, -1) if cross(smooth, macd, j)), None)
        top_div = cross(smooth, macd, i) and prev_death is not None and closes[prev_death] < closes[i] and macd[prev_death] > macd[i]
        if top_div: labels.append("死叉顶背")
        if macd_zero: labels.append("乾坤线上零轴")
        score = 0
        if below_golden: score = max(score, 50)
        if bottom_div: score = max(score, 65)
        if second_golden: score = max(score, 75)
        if macd_zero: score = max(score, 80)
        if second_golden and bottom_div: score = 85
        # Confirmation can occur after a prior low-level entry signal, not necessarily on the same bar.
        recent = output[max(0, i - 30):i]
        if macd_zero and any("零轴下第二次金叉" in x["labels"] and "金叉底背" in x["labels"] for x in recent): score = 90
        output.append({**row, "dif": dif[i], "dea": dea[i], "macd": macd[i], "smooth": smooth[i], "labels": labels, "score": score})
    return output


def symbols_for(scope):
    with connection() as con:
        if scope == "watchlist": rows = con.execute("SELECT symbol FROM watchlist").fetchall()
        elif scope in ("sp500", "nasdaq100"): rows = con.execute("SELECT symbol FROM universe WHERE kind=?", (scope,)).fetchall()
        else: rows = con.execute("SELECT symbol FROM universe UNION SELECT symbol FROM watchlist").fetchall()
    return sorted({r["symbol"] for r in rows})


def email_settings():
    with connection() as con:
        row = con.execute("SELECT * FROM email_settings WHERE id=1").fetchone()
    return dict(row) if row else None


def send_hit_email(run_id, hits):
    settings = email_settings()
    if not settings:
        raise RuntimeError("Email settings are not configured")
    report_day = hits[0]["day"] if hits else date.today().isoformat()
    lines = "".join(f"<tr><td>{html.escape(x['symbol'])}</td><td>{x['score']}</td><td>{html.escape(' / '.join(x['labels']))}</td><td>{x['close']:.2f}</td></tr>" for x in hits)
    message = EmailMessage()
    message["Subject"] = f"MACD 抄底扫描：{len(hits)} 个命中（{report_day}）"
    message["From"] = settings["sender"]
    message["To"] = ", ".join(json.loads(settings["recipients"]))
    message.set_content("本次扫描有命中，请在本地 MACD 抄底扫描器中查看详情。")
    message.add_alternative(f"<html><body><h2>MACD 抄底扫描结果</h2><p>交易日：{report_day}，命中 {len(hits)} 个。</p><table border='1' cellpadding='7' cellspacing='0'><tr><th>代码</th><th>评分</th><th>触发条件</th><th>收盘价</th></tr>{lines}</table></body></html>", subtype="html")
    if settings["use_ssl"]:
        client = smtplib.SMTP_SSL(settings["host"], settings["port"], timeout=30)
    else:
        client = smtplib.SMTP(settings["host"], settings["port"], timeout=30)
        if settings["use_tls"]: client.starttls()
    with client:
        client.login(settings["username"], settings["password"])
        client.send_message(message)


def scan(scope="all", trigger="manual", email_on_hits=False):
    if not SCAN_LOCK.acquire(blocking=False): raise RuntimeError("A scan is already running")
    symbols = symbols_for(scope)
    SCAN_STATE.update(running=True, started_at=now(), finished_at=None, done=0, total=len(symbols), errors=[])
    with connection() as con:
        cursor = con.execute("INSERT INTO scan_runs(scope,trigger,started_at,total) VALUES(?,?,?,?)", (scope, trigger, SCAN_STATE["started_at"], len(symbols)))
        run_id = cursor.lastrowid
    hits = []
    hits_lock = threading.Lock()
    def one(symbol):
        try:
            results = calculate_signals(fetch_prices(symbol, (today_beijing() - timedelta(days=450)).isoformat()))
            hit = results[-1]
            if hit["score"]:
                with connection() as con:
                    con.execute("INSERT OR REPLACE INTO signals(symbol,day,score,labels,close,dif,dea,macd) VALUES(?,?,?,?,?,?,?,?)", (symbol, hit["day"], hit["score"], json.dumps(hit["labels"], ensure_ascii=False), hit["close"], hit["dif"], hit["dea"], hit["macd"]))
                    con.execute("INSERT INTO scan_hits(run_id,symbol,day,score,labels,close,dif,dea,macd) VALUES(?,?,?,?,?,?,?,?,?)", (run_id, symbol, hit["day"], hit["score"], json.dumps(hit["labels"], ensure_ascii=False), hit["close"], hit["dif"], hit["dea"], hit["macd"]))
                with hits_lock: hits.append({**hit, "symbol": symbol})
        except Exception as exc:
            SCAN_STATE["errors"].append(f"{symbol}: {exc}")
        finally: SCAN_STATE["done"] += 1
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor: list(executor.map(one, symbols))
    finally:
        email_sent, email_error = 0, None
        if email_on_hits and hits:
            try:
                send_hit_email(run_id, sorted(hits, key=lambda x: (-x["score"], x["symbol"]))); email_sent = 1
            except Exception as exc:
                email_error = str(exc)
        finished_at = now()
        with connection() as con:
            con.execute("UPDATE scan_runs SET finished_at=?,completed=?,errors=?,email_sent=?,email_error=? WHERE id=?", (finished_at, SCAN_STATE["done"], json.dumps(SCAN_STATE["errors"], ensure_ascii=False), email_sent, email_error, run_id))
        SCAN_STATE.update(running=False, finished_at=finished_at); SCAN_LOCK.release()


def json_response(handler, data, status=200):
    body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
    handler.send_response(status); handler.send_header("Content-Type", "application/json; charset=utf-8"); handler.send_header("Content-Length", str(len(body))); handler.end_headers(); handler.wfile.write(body)


class App(SimpleHTTPRequestHandler):
    def translate_path(self, path):
        parsed = urllib.parse.urlparse(path).path
        return str(WEB_DIR / ("index.html" if parsed == "/" else parsed.lstrip("/")))
    def log_message(self, fmt, *args): print(f"[{now()}] {fmt % args}")
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path); query = urllib.parse.parse_qs(parsed.query)
        try:
            if parsed.path == "/api/dashboard":
                with connection() as con:
                    run = con.execute("SELECT * FROM scan_runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
                    rows = con.execute("SELECT * FROM scan_hits WHERE run_id=? ORDER BY score DESC, symbol", (run["id"],)).fetchall() if run else []
                latest = run["finished_at"][:10] if run else None
                run_data = dict(run) if run else None
                if run_data: run_data["errors"] = json.loads(run_data["errors"])
                return json_response(self, {"scan": SCAN_STATE, "day": latest, "run": run_data, "hits": [{**dict(x), "labels": json.loads(x["labels"])} for x in rows]})
            if parsed.path == "/api/watchlist":
                with connection() as con: rows = con.execute("SELECT * FROM watchlist ORDER BY symbol").fetchall()
                return json_response(self, [dict(x) for x in rows])
            if parsed.path == "/api/universe":
                with connection() as con: rows = con.execute("SELECT kind, COUNT(*) AS count, MAX(updated_at) AS updated_at FROM universe GROUP BY kind").fetchall()
                return json_response(self, [dict(x) for x in rows])
            if parsed.path == "/api/history":
                symbol = query.get("symbol", [""])[0].upper(); start=query.get("start", ["2024-01-01"])[0]; end=query.get("end", [today_beijing().isoformat()])[0]
                rows = fetch_prices(symbol, (datetime.fromisoformat(start) - timedelta(days=150)).date().isoformat(), (datetime.fromisoformat(end) + timedelta(days=1)).date().isoformat())
                values = [x for x in calculate_signals(rows) if start <= x["day"] <= end]
                return json_response(self, {"symbol": symbol, "rows": values})
            if parsed.path == "/api/backtest":
                symbol=query.get("symbol", [""])[0].upper(); start=query.get("start", ["2020-01-01"])[0]; end=query.get("end", [today_beijing().isoformat()])[0]; hold=int(query.get("hold", ["20"])[0])
                rows=calculate_signals(fetch_prices(symbol, (datetime.fromisoformat(start)-timedelta(days=180)).date().isoformat(), (datetime.fromisoformat(end)+timedelta(days=hold+2)).date().isoformat()))
                trades=[]
                for i, row in enumerate(rows):
                    if row["score"] >= 50 and start <= row["day"] <= end and i+hold < len(rows):
                        exit_row=rows[i+hold]; trades.append({"entry_day": row["day"], "entry": row["close"], "exit_day": exit_row["day"], "exit": exit_row["close"], "return_pct": round((exit_row["close"]/row["close"]-1)*100, 2), "score": row["score"], "labels": row["labels"]})
                returns=[x["return_pct"] for x in trades]
                return json_response(self, {"symbol":symbol,"hold":hold,"trades":trades,"summary":{"trades":len(trades),"win_rate":round(100*sum(x>0 for x in returns)/len(returns),1) if returns else 0,"average_return":round(sum(returns)/len(returns),2) if returns else 0,"best":max(returns,default=0),"worst":min(returns,default=0)}})
            return super().do_GET()
        except Exception as exc: return json_response(self, {"error": str(exc)}, 400)
    def do_POST(self):
        parsed=urllib.parse.urlparse(self.path)
        try:
            length=int(self.headers.get("Content-Length", 0)); body=json.loads(self.rfile.read(length) or b"{}")
            if parsed.path == "/api/watchlist":
                symbol=body.get("symbol", "").upper().strip(); note=body.get("note", "").strip()
                if not symbol or not all(c.isalnum() or c in "-^." for c in symbol): raise ValueError("Enter a valid US ticker")
                with connection() as con: con.execute("INSERT OR REPLACE INTO watchlist(symbol,note,created_at) VALUES(?,?,?)", (symbol,note,now()))
                return json_response(self, {"ok": True})
            if parsed.path == "/api/scan":
                threading.Thread(target=scan, kwargs={"scope": body.get("scope", "all")}, daemon=True).start(); return json_response(self, {"ok": True})
            if parsed.path == "/api/universe/refresh":
                counts={kind:refresh_universe(kind) for kind in ("sp500","nasdaq100")}; return json_response(self, {"ok":True,"counts":counts})
            raise ValueError("Unknown endpoint")
        except Exception as exc: return json_response(self, {"error": str(exc)}, 400)
    def do_DELETE(self):
        parsed=urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/api/watchlist/"):
            symbol=parsed.path.rsplit("/",1)[-1].upper()
            with connection() as con: con.execute("DELETE FROM watchlist WHERE symbol=?", (symbol,))
            return json_response(self, {"ok":True})
        return json_response(self, {"error":"Unknown endpoint"},404)


if __name__ == "__main__":
    init_db()
    if DAILY_SCAN_TIME:
        threading.Thread(target=daily_scheduler, daemon=True).start()
    print(f"MACD Dip Scanner running at http://{HOST}:{PORT}")
    ThreadingHTTPServer((HOST, PORT), App).serve_forever()

# -*- coding: utf-8 -*-
"""
台股篩選器 (Taiwan Stock Screener) - Python WebUI
資料來源：
  * 股價 / 財務指標：Yahoo Finance (yfinance)
  * 中文股名：台灣證券交易所 OpenAPI、證券櫃檯買賣中心 OpenAPI
啟動：python app.py  →  瀏覽器開啟 http://127.0.0.1:5000
"""
import json
import math
import os
import threading
import time
import webbrowser

import numpy as np
import pandas as pd
import requests
import yfinance as yf
from flask import Flask, jsonify, request, send_from_directory

import pe_band

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WATCHLIST_FILE = os.path.join(BASE_DIR, "watchlist.json")
NAMES_CACHE_FILE = os.path.join(BASE_DIR, "names_cache.json")
CACHE_TTL = 15 * 60  # 秒；資料快取 15 分鐘

# 預設 20 支熱門股票 (代號, 名稱, 市場 TW=上市 / TWO=上櫃)
DEFAULT_WATCHLIST = [
    {"code": "2330", "name": "台積電", "market": "TW"},
    {"code": "2317", "name": "鴻海", "market": "TW"},
    {"code": "2454", "name": "聯發科", "market": "TW"},
    {"code": "2308", "name": "台達電", "market": "TW"},
    {"code": "2382", "name": "廣達", "market": "TW"},
    {"code": "3711", "name": "日月光投控", "market": "TW"},
    {"code": "2412", "name": "中華電", "market": "TW"},
    {"code": "2881", "name": "富邦金", "market": "TW"},
    {"code": "2882", "name": "國泰金", "market": "TW"},
    {"code": "2891", "name": "中信金", "market": "TW"},
    {"code": "2886", "name": "兆豐金", "market": "TW"},
    {"code": "2884", "name": "玉山金", "market": "TW"},
    {"code": "2303", "name": "聯電", "market": "TW"},
    {"code": "2357", "name": "華碩", "market": "TW"},
    {"code": "3231", "name": "緯創", "market": "TW"},
    {"code": "6669", "name": "緯穎", "market": "TW"},
    {"code": "2603", "name": "長榮", "market": "TW"},
    {"code": "2002", "name": "中鋼", "market": "TW"},
    {"code": "1301", "name": "台塑", "market": "TW"},
    {"code": "0050", "name": "元大台灣50", "market": "TW"},
]

app = Flask(__name__, static_folder=os.path.join(BASE_DIR, "static"))
APP_VERSION = "1.3.0"   # 與 static/index.html 的 APP_VERSION 一致；不一致代表伺服器沒重新啟動


@app.get("/api/version")
def api_version():
    return jsonify({"version": APP_VERSION})


@app.errorhandler(404)
def not_found(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": f"找不到 API：{request.path}（若剛更新程式，請關閉黑色視窗後重新執行 start.bat）"}), 404
    return e


@app.errorhandler(Exception)
def any_error(e):
    import traceback
    traceback.print_exc()
    if request.path.startswith("/api/"):
        return jsonify({"error": f"伺服器錯誤：{type(e).__name__}: {e}"}), 500
    raise e
_lock = threading.Lock()
_cache = {}          # symbol -> {"ts":..., "hist": DataFrame, "info": dict}
_names = None        # code -> (name, market)


# ----------------------------------------------------------------------------
# 工具
# ----------------------------------------------------------------------------
def clean(obj):
    """把 NaN / inf / numpy 型別轉成 JSON 可用的值"""
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        v = float(obj)
        return None if (math.isnan(v) or math.isinf(v)) else v
    return obj


def num(v):
    try:
        v = float(v)
        return None if (math.isnan(v) or math.isinf(v)) else v
    except (TypeError, ValueError):
        return None


def load_watchlist():
    if os.path.exists(WATCHLIST_FILE):
        try:
            with open(WATCHLIST_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
        except Exception:
            pass
    save_watchlist(DEFAULT_WATCHLIST)
    return list(DEFAULT_WATCHLIST)


def save_watchlist(items):
    with open(WATCHLIST_FILE, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


def load_names():
    """從證交所 / 櫃買中心 OpenAPI 取得全部股票中文名稱（每日快取）"""
    global _names
    if _names is not None:
        return _names
    if os.path.exists(NAMES_CACHE_FILE):
        try:
            if time.time() - os.path.getmtime(NAMES_CACHE_FILE) < 86400:
                with open(NAMES_CACHE_FILE, "r", encoding="utf-8") as f:
                    _names = json.load(f)
                    return _names
        except Exception:
            pass
    names = {}
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        r = requests.get("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
                         headers=headers, timeout=15)
        for row in r.json():
            names[row["Code"].strip()] = [row["Name"].strip(), "TW"]
    except Exception as e:
        print("[警告] 無法取得上市股票名稱：", e)
    try:
        r = requests.get("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
                         headers=headers, timeout=15)
        for row in r.json():
            code = str(row.get("SecuritiesCompanyCode", "")).strip()
            if code and code not in names:
                names[code] = [str(row.get("CompanyName", "")).strip(), "TWO"]
    except Exception as e:
        print("[警告] 無法取得上櫃股票名稱：", e)
    if names:
        with open(NAMES_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(names, f, ensure_ascii=False)
    _names = names
    return _names


def symbol_of(item):
    return f"{item['code']}.{item.get('market', 'TW')}"


# ----------------------------------------------------------------------------
# 取得資料（Yahoo Finance）
# ----------------------------------------------------------------------------
# yfinance 不是 thread-safe：多執行緒同時呼叫會把不同股票的資料混在一起
# （例如點台積電卻看到長榮的價格）。所有 yfinance 呼叫一律經過這把鎖。
_yf_lock = threading.Lock()
INFO_TTL = 6 * 3600   # 財務資訊變動慢，快取 6 小時
_info_cache = {}      # symbol -> {"ts":..., "info": dict}
_quote_cache = {}     # symbol -> {"ts":..., "q": dict}


def _split_download(df, symbols):
    """把 yf.download 的結果依股票代號拆開，確保每檔資料對應正確"""
    out = {}
    if df is None or df.empty:
        return out
    if isinstance(df.columns, pd.MultiIndex):
        lv0 = set(df.columns.get_level_values(0))
        lv1 = set(df.columns.get_level_values(1))
        for s in symbols:
            if s in lv0:
                out[s] = df[s].copy()
            elif s in lv1:
                out[s] = df.xs(s, axis=1, level=1).copy()
    elif len(symbols) == 1:
        out[symbols[0]] = df.copy()
    for s in list(out):
        h = out[s].dropna(subset=["Close"])
        if h.empty:
            del out[s]
            continue
        h.index = pd.to_datetime(h.index)
        if h.index.tz is not None:
            h.index = h.index.tz_localize(None)
        if "Dividends" not in h.columns:
            h["Dividends"] = 0.0
        h["Dividends"] = h["Dividends"].fillna(0.0)
        out[s] = h
    return out


def _download_hist(symbols):
    with _yf_lock:
        df = yf.download(symbols, period="10y", interval="1d", auto_adjust=False,
                         actions=True, group_by="ticker", threads=True, progress=False)
    return _split_download(df, symbols)


def _get_info(symbol, force=False):
    c = _info_cache.get(symbol)
    if c and not force and time.time() - c["ts"] < INFO_TTL:
        return c["info"]
    info = {}
    try:
        with _yf_lock:
            info = yf.Ticker(symbol).info or {}
        # 驗證回傳資料確實屬於這檔股票
        if str(info.get("symbol", symbol)).upper() != symbol.upper():
            print(f"[警告] {symbol} 財務資訊代號不符（{info.get('symbol')}），已捨棄")
            info = {}
    except Exception as e:
        print(f"[警告] {symbol} 財務資訊取得失敗：{e}")
    _info_cache[symbol] = {"ts": time.time(), "info": info}
    return info


def fetch_many(symbols, force=False):
    """批次取得多檔股價（一次下載、依代號拆分）＋逐檔取得財務資訊"""
    now = time.time()
    need = [s for s in symbols
            if force or s not in _cache or now - _cache[s]["ts"] >= CACHE_TTL]
    if need:
        hists = _download_hist(need)
        for s, h in hists.items():
            with _lock:
                _cache[s] = {"ts": time.time(), "hist": h}
    result = {}
    for s in symbols:
        if s in _cache:
            result[s] = {"hist": _cache[s]["hist"], "info": _get_info(s, force)}
    return result


def fetch(symbol, force=False):
    r = fetch_many([symbol], force)
    if symbol not in r:
        raise ValueError(f"{symbol} 查無股價資料")
    return r[symbol]


# ----------------------------------------------------------------------------
# 即時報價（證交所 MIS，盤中約 5 秒更新；每筆資料自帶股票代號，可交叉驗證）
# ----------------------------------------------------------------------------
def _f(v):
    try:
        v = float(str(v).split("_")[0])
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def fetch_quotes(items, force=False):
    now = time.time()
    out, need = {}, []
    for it in items:
        s = symbol_of(it)
        c = _quote_cache.get(s)
        if c and not force and now - c["ts"] < 20:
            out[s] = c["q"]
        else:
            need.append(it)
    for i in range(0, len(need), 40):
        chunk = need[i:i + 40]
        ex = "|".join(f"{'otc' if it.get('market') == 'TWO' else 'tse'}_{it['code']}.tw" for it in chunk)
        try:
            r = requests.get("https://mis.twse.com.tw/stock/api/getStockInfo.jsp",
                             params={"ex_ch": ex, "json": "1", "delay": "0",
                                     "_": int(now * 1000)},
                             headers={"User-Agent": "Mozilla/5.0",
                                      "Referer": "https://mis.twse.com.tw/stock/index.jsp"},
                             timeout=10)
            for m in r.json().get("msgArray", []):
                code = str(m.get("c", "")).strip()
                market = "TWO" if m.get("ex") == "otc" else "TW"
                price = _f(m.get("z")) or _f(m.get("pz"))
                if price is None:  # 盤中這一刻無成交 → 用最佳買賣價中間值
                    b, a = _f(m.get("b")), _f(m.get("a"))
                    price = (b + a) / 2 if b and a else (b or a)
                if not code or price is None or not m.get("d"):
                    continue
                q = {"code": code, "price": price, "prev": _f(m.get("y")),
                     "open": _f(m.get("o")), "high": _f(m.get("h")), "low": _f(m.get("l")),
                     "volume": (_f(m.get("v")) or 0) * 1000,
                     "date": pd.Timestamp(m["d"]), "time": m.get("t", "")}
                s = f"{code}.{market}"
                _quote_cache[s] = {"ts": now, "q": q}
                out[s] = q
        except Exception as e:
            print("[警告] 即時報價取得失敗（改用 Yahoo 收盤資料）：", e)
    return out


def apply_quote(hist, q):
    """把即時報價套到日 K 最後一根（或新增今天這根）"""
    if not q:
        return hist
    last = hist.index[-1].normalize()
    d = q["date"].normalize()
    if d < last:
        return hist
    h = hist.copy()
    p = q["price"]
    if d == last:
        i = h.index[-1]
        h.loc[i, "Close"] = p
        h.loc[i, "High"] = max(h.loc[i, "High"], q["high"] or p, p)
        h.loc[i, "Low"] = min(h.loc[i, "Low"], q["low"] or p, p)
        if q["volume"]:
            h.loc[i, "Volume"] = q["volume"]
    else:
        row = {c: np.nan for c in h.columns}
        row.update({"Open": q["open"] or p, "High": max(q["high"] or p, p),
                    "Low": min(q["low"] or p, p), "Close": p,
                    "Volume": q["volume"], "Dividends": 0.0})
        if "Adj Close" in h.columns:
            row["Adj Close"] = p
        if "Stock Splits" in h.columns:
            row["Stock Splits"] = 0.0
        h.loc[d] = row
    return h


# ----------------------------------------------------------------------------
# 樂活五線譜
# ----------------------------------------------------------------------------
def lohas(hist, years=3.5):
    """
    以收盤價對時間做線性迴歸得到趨勢線 TL，
    SD = 實際股價與 TL 之殘差標準差，五線 = TL±2SD、TL±1SD、TL
    """
    start = hist.index[-1] - pd.Timedelta(days=int(years * 365.25))
    h = hist[hist.index >= start]
    y = h["Close"].values.astype(float)
    n = len(y)
    if n < 60:
        return None
    x = np.arange(n, dtype=float)
    slope, intercept = np.polyfit(x, y, 1)
    tl = slope * x + intercept
    sd = float(np.std(y - tl, ddof=1))
    price = float(y[-1])
    z = (price - tl[-1]) / sd if sd > 0 else 0.0
    # 趨勢線年化變化率（以趨勢線起點與終點計算）
    trend_growth = None
    if tl[0] > 0:
        trend_growth = (tl[-1] / tl[0]) ** (1 / max(n / 245.0, 0.1)) - 1
    return {
        "years": years,
        "dates": [d.strftime("%Y-%m-%d") for d in h.index],
        "close": y.round(2).tolist(),
        "tl": tl.round(2).tolist(),
        "up1": (tl + sd).round(2).tolist(),
        "up2": (tl + 2 * sd).round(2).tolist(),
        "dn1": (tl - sd).round(2).tolist(),
        "dn2": (tl - 2 * sd).round(2).tolist(),
        "sd": sd,
        "slope_per_day": float(slope),
        "trend_growth": trend_growth,
        "z": float(z),
        "zone": lohas_zone(z),
        "current": {
            "price": price,
            "up2": float(tl[-1] + 2 * sd), "up1": float(tl[-1] + sd), "tl": float(tl[-1]),
            "dn1": float(tl[-1] - sd), "dn2": float(tl[-1] - 2 * sd),
        },
    }


def lohas_zone(z):
    if z >= 2:
        return "極樂觀區（過熱）"
    if z >= 1:
        return "樂觀區（偏貴）"
    if z >= 0:
        return "趨勢線之上"
    if z >= -1:
        return "趨勢線之下"
    if z >= -2:
        return "悲觀區（偏便宜）"
    return "極悲觀區（超跌）"


# ----------------------------------------------------------------------------
# 技術指標
# ----------------------------------------------------------------------------
def rsi(close, period=14):
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def technicals(hist):
    close = hist["Close"]
    t = {}
    for p in (5, 20, 60, 120, 240):
        t[f"ma{p}"] = num(close.rolling(p).mean().iloc[-1]) if len(close) >= p else None
    t["rsi14"] = num(rsi(close).iloc[-1])
    t["ret_1m"] = num(close.iloc[-1] / close.iloc[-22] - 1) if len(close) > 22 else None
    t["ret_3m"] = num(close.iloc[-1] / close.iloc[-64] - 1) if len(close) > 64 else None
    t["ret_1y"] = num(close.iloc[-1] / close.iloc[-246] - 1) if len(close) > 246 else None
    last_year = hist[hist.index >= hist.index[-1] - pd.Timedelta(days=365)]
    t["high_52w"] = num(last_year["High"].max())
    t["low_52w"] = num(last_year["Low"].min())
    # 近 12 個月現金股利殖利率（用股利資料自行計算，避免 API 單位不一致）
    div = 0.0
    if "Dividends" in hist.columns:
        div = float(last_year["Dividends"].sum())
    price = float(close.iloc[-1])
    t["div_12m"] = div
    t["div_yield"] = div / price if price > 0 else None
    return t


# ----------------------------------------------------------------------------
# 評級
# ----------------------------------------------------------------------------
def score_stock(hist, info):
    tech = technicals(hist)
    lo = lohas(hist, 3.5)
    price = float(hist["Close"].iloc[-1])
    reasons = []
    br = {}

    # 1) 樂活五線譜位置 (25 分)：越接近悲觀線越有價值
    s = 12.5
    if lo:
        z = lo["z"]
        s = float(np.clip((2 - z) / 4, 0, 1) * 25)
        if z <= -1:
            reasons.append(f"股價位於五線譜{lo['zone']}，相對歷史趨勢偏便宜")
        elif z >= 1:
            reasons.append(f"股價位於五線譜{lo['zone']}，追價風險較高")
    br["樂活五線譜"] = (s, 25)

    # 2) 趨勢與技術面 (30 分)
    s = 0.0
    ma20, ma60, ma120, ma240 = tech["ma20"], tech["ma60"], tech["ma120"], tech["ma240"]
    if ma20 and price > ma20:
        s += 5
    if ma20 and ma60 and ma20 > ma60:
        s += 5
    if ma60 and ma120 and ma60 > ma120:
        s += 4
    if ma240 and price > ma240:
        s += 4
        reasons.append("股價站上年線，長線趨勢偏多")
    elif ma240:
        reasons.append("股價跌破年線，長線趨勢轉弱")
    r = tech["rsi14"]
    if r is not None:
        if 45 <= r <= 70:
            s += 5
        elif 35 <= r < 45 or 70 < r <= 78:
            s += 3
        elif r < 35:
            s += 2
            reasons.append(f"RSI {r:.0f} 進入超賣區")
        else:
            s += 0
            reasons.append(f"RSI {r:.0f} 過熱")
    if lo and lo["trend_growth"] is not None:
        g = lo["trend_growth"]
        s += float(np.clip(g / 0.20, 0, 1) * 7)  # 趨勢線年化成長 20% 以上得滿分
        if g > 0.15:
            reasons.append(f"3.5 年趨勢線年化成長約 {g*100:.0f}%")
        elif g < 0:
            reasons.append("3.5 年趨勢線向下")
    br["趨勢技術面"] = (s, 30)

    # 3) 評價面 (25 分)
    s = 0.0
    pe = num(info.get("trailingPE"))
    if pe is None or pe <= 0:
        s += 4
    elif pe <= 10:
        s += 10
    elif pe <= 15:
        s += 8
    elif pe <= 20:
        s += 6
    elif pe <= 30:
        s += 3
    else:
        s += 1
    pb = num(info.get("priceToBook"))
    if pb is None or pb <= 0:
        s += 2.5
    elif pb < 1:
        s += 5
    elif pb < 2:
        s += 4
    elif pb < 4:
        s += 3
    elif pb < 8:
        s += 1.5
    else:
        s += 0.5
    dy = tech["div_yield"] or 0
    if dy >= 0.06:
        s += 10
    elif dy >= 0.04:
        s += 8
    elif dy >= 0.025:
        s += 5
    elif dy > 0:
        s += 2
    if dy >= 0.05:
        reasons.append(f"近 12 月殖利率 {dy*100:.1f}%，現金流佳")
    if pe and 0 < pe <= 12:
        reasons.append(f"本益比 {pe:.1f} 倍，評價偏低")
    elif pe and pe > 35:
        reasons.append(f"本益比 {pe:.1f} 倍，評價偏高")
    br["評價面"] = (s, 25)

    # 4) 獲利品質 (20 分)
    s = 0.0
    roe = num(info.get("returnOnEquity"))
    if roe is None:
        s += 4
    elif roe >= 0.20:
        s += 10
        reasons.append(f"ROE {roe*100:.0f}%，獲利能力優異")
    elif roe >= 0.15:
        s += 8
    elif roe >= 0.10:
        s += 6
    elif roe >= 0.05:
        s += 3
    else:
        s += 1
    rg = num(info.get("revenueGrowth"))
    if rg is None:
        s += 2
    elif rg >= 0.20:
        s += 6
        reasons.append(f"營收年增 {rg*100:.0f}%，成長動能強")
    elif rg >= 0.10:
        s += 5
    elif rg >= 0:
        s += 3
    else:
        s += 1
        reasons.append(f"營收年減 {abs(rg)*100:.0f}%")
    pm = num(info.get("profitMargins"))
    if pm is None:
        s += 1.5
    elif pm >= 0.20:
        s += 4
    elif pm >= 0.10:
        s += 3
    elif pm >= 0:
        s += 2
    br["獲利品質"] = (s, 20)

    total = sum(v[0] for v in br.values())
    if total >= 75:
        grade, advice = "A+", "強力關注，可積極佈局"
    elif total >= 65:
        grade, advice = "A", "值得投資，可分批買進"
    elif total >= 55:
        grade, advice = "B+", "中性偏多，逢回布局"
    elif total >= 45:
        grade, advice = "B", "持有觀望"
    elif total >= 35:
        grade, advice = "C", "保守看待，暫不加碼"
    else:
        grade, advice = "D", "風險偏高，建議避開"

    return {
        "score": round(total, 1),
        "grade": grade,
        "advice": advice,
        "breakdown": [{"name": k, "score": round(v[0], 1), "max": v[1]} for k, v in br.items()],
        "reasons": reasons[:6],
        "tech": tech,
        "lohas_z": lo["z"] if lo else None,
        "lohas_zone": lo["zone"] if lo else None,
        "pe": pe, "pb": pb, "roe": roe, "revenue_growth": rg, "profit_margin": pm,
    }


def summarize(item, data, quote=None):
    """data = fetch() 的結果；quote = 同一檔的即時報價（代號已驗證）"""
    sym = symbol_of(item)
    if quote and quote.get("code") != item["code"]:
        quote = None  # 代號不符就不用
    hist = apply_quote(data["hist"], quote)
    info = data["info"]
    close = hist["Close"]
    price = float(close.iloc[-1])
    prev = float(close.iloc[-2]) if len(close) > 1 else price
    if quote and quote.get("prev") and quote["date"].normalize() == hist.index[-1].normalize():
        prev = quote["prev"]
    sc = score_stock(hist, info)
    return {
        "code": item["code"], "name": item["name"], "market": item.get("market", "TW"),
        "symbol": sym, "price": price, "change": price - prev,
        "change_pct": (price / prev - 1) if prev else 0,
        "date": hist.index[-1].strftime("%Y-%m-%d"),
        "quote_time": (f"{quote['date'].strftime('%Y-%m-%d')} {quote['time']}" if quote else None),
        "price_source": "證交所即時報價" if quote else "Yahoo Finance 收盤",
        "volume": num(hist["Volume"].iloc[-1]),
        **sc,
    }, hist


# ----------------------------------------------------------------------------
# 路由
# ----------------------------------------------------------------------------
@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/watchlist")
def api_watchlist():
    return jsonify(load_watchlist())


@app.post("/api/watchlist")
def api_add():
    code = str((request.get_json(silent=True) or {}).get("code", "")).strip().upper()
    code = code.replace(".TWO", "").replace(".TW", "")
    if not code or not code.isalnum():
        return jsonify({"error": "請輸入正確的股票代號"}), 400
    wl = load_watchlist()
    existing = next((i for i in wl if i["code"] == code), None)
    if existing:
        # 已在清單中：直接回傳，前端會跳到這檔並更新報價
        return jsonify({**existing, "exists": True})
    names = load_names()
    candidates = []
    if code in names:
        candidates = [(names[code][0], names[code][1])]
    else:
        candidates = [(None, "TW"), (None, "TWO")]
    for name, market in candidates:
        try:
            c = fetch(f"{code}.{market}")
            if not name:
                name = c["info"].get("shortName") or c["info"].get("longName") or code
            item = {"code": code, "name": name, "market": market}
            wl.append(item)
            save_watchlist(wl)
            return jsonify(item)
        except Exception:
            continue
    return jsonify({"error": f"找不到股票代號 {code} 的資料"}), 404


@app.delete("/api/watchlist/<code>")
def api_delete(code):
    wl = [i for i in load_watchlist() if i["code"] != code]
    save_watchlist(wl)
    return jsonify({"ok": True})


@app.post("/api/watchlist/reset")
def api_reset():
    save_watchlist(DEFAULT_WATCHLIST)
    return jsonify(DEFAULT_WATCHLIST)


@app.get("/api/screen")
def api_screen():
    force = request.args.get("refresh") == "1"
    wl = load_watchlist()
    results, errors = [], []

    try:
        data = fetch_many([symbol_of(i) for i in wl], force)
    except Exception as e:
        return jsonify({"error": f"股價資料取得失敗：{e}"}), 502
    quotes = fetch_quotes(wl, force)
    for item in wl:
        sym = symbol_of(item)
        if sym not in data:
            errors.append({"code": item["code"], "name": item["name"], "error": "查無股價資料"})
            continue
        try:
            results.append(summarize(item, data[sym], quotes.get(sym))[0])
        except Exception as e:
            errors.append({"code": item["code"], "name": item["name"], "error": str(e)})
    results.sort(key=lambda x: x["score"], reverse=True)
    for i, r in enumerate(results, 1):
        r["rank"] = i
    return jsonify(clean({"results": results, "errors": errors,
                          "updated": time.strftime("%Y-%m-%d %H:%M:%S")}))


@app.get("/api/stock/<code>")
def api_stock(code):
    wl = load_watchlist()
    item = next((i for i in wl if i["code"] == code), None)
    if not item:
        names = load_names()
        nm = names.get(code, [code, "TW"])
        item = {"code": code, "name": nm[0], "market": nm[1]}
    sym = symbol_of(item)
    try:
        c = fetch(sym)
        q = fetch_quotes([item]).get(sym)
        summary, hist = summarize(item, c, q)
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    info = c["info"]
    try:
        years = min(max(float(request.args.get("lohas", 3.5)), 0.5), 10.0)
    except ValueError:
        years = 3.5
    h = hist.tail(1250)  # 約 5 年日 K
    ohlc = {
        "dates": [d.strftime("%Y-%m-%d") for d in h.index],
        "open": h["Open"].round(2).tolist(), "high": h["High"].round(2).tolist(),
        "low": h["Low"].round(2).tolist(), "close": h["Close"].round(2).tolist(),
        "volume": h["Volume"].fillna(0).astype("int64").tolist(),
    }
    profile = {
        "sector": info.get("sector"), "industry": info.get("industry"),
        "market_cap": num(info.get("marketCap")), "beta": num(info.get("beta")),
        "forward_pe": num(info.get("forwardPE")), "eps": num(info.get("trailingEps")),
        "gross_margin": num(info.get("grossMargins")),
        "operating_margin": num(info.get("operatingMargins")),
        "debt_to_equity": num(info.get("debtToEquity")),
        "website": info.get("website"),
    }
    return jsonify(clean({"code": code, "summary": summary, "ohlc": ohlc,
                          "lohas": lohas(hist, years), "profile": profile}))


@app.get("/api/pe/<code>")
def api_pe(code):
    """本益比位階圖資料"""
    wl = load_watchlist()
    item = next((i for i in wl if i["code"] == code), None)
    if not item:
        nm = load_names().get(code, [code, "TW"])
        item = {"code": code, "name": nm[0], "market": nm[1]}
    sym = symbol_of(item)
    try:
        years = min(max(float(request.args.get("years", 10)), 1.0), 10.0)
    except ValueError:
        years = 10.0
    excl = request.args.get("outliers", "1") == "1"
    try:
        c = fetch(sym)
        q = fetch_quotes([item]).get(sym)
        summary, hist = summarize(item, c, q)
        res = pe_band.analyze(code, sym, hist, c["info"], summary["price"],
                              yf, _yf_lock, years=years, exclude_outliers=excl)
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    res["code"] = code
    res["name"] = item["name"]
    return jsonify(clean(res))


@app.post("/api/forward_eps/<code>")
def api_forward_eps(code):
    """儲存（或清除）自訂預估 EPS"""
    v = (request.get_json(silent=True) or {}).get("eps")
    if v in (None, ""):
        pe_band.save_manual(code, None)
        return jsonify({"ok": True, "cleared": True})
    try:
        v = float(v)
        if v <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"error": "預估 EPS 必須是大於 0 的數字"}), 400
    pe_band.save_manual(code, v)
    return jsonify({"ok": True, "eps": v})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    url = f"http://127.0.0.1:{port}"
    print(f"台股篩選器啟動中… 請開啟 {url}")
    if os.environ.get("NO_BROWSER") != "1":
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)

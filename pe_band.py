# -*- coding: utf-8 -*-
"""
本益比位階法（標準差）
  1. 歷史本益比：證交所每日本益比（近四季 EPS），透過 FinMind API 取得，取每週最後一筆
     → 若取不到，改用 FinMind 季 EPS 自行計算「股價 ÷ 近四季 EPS」
  2. 計算期間內本益比的平均值與標準差，畫出 平均、±1SD、±2SD 五條水平線
  3. 以法人預估「未來 EPS」算出預估本益比（Forward PE），判斷目前位階
  4. 各位階本益比 × 預估 EPS = 對應股價（便宜價 / 合理價 / 昂貴價）
"""
import json
import os
import threading
import time
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FWD_FILE = os.path.join(BASE_DIR, "forward_eps.json")
CACHE_DIR = os.path.join(BASE_DIR, "pe_cache")
FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"
FINMIND_TOKEN = os.environ.get("FINMIND_TOKEN", "")  # 選填：免費註冊可提高次數上限

_fwd_lock = threading.Lock()
_yahoo_est_cache = {}


# ----------------------------------------------------------------------------
# 預估 EPS
# ----------------------------------------------------------------------------
def load_fwd():
    try:
        with open(FWD_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        d = {}
    d.setdefault("target_year", datetime.now().year + 1)
    d.setdefault("stocks", {})
    d.setdefault("manual", {})
    return d


def save_manual(code, eps):
    with _fwd_lock:
        d = load_fwd()
        if eps is None:
            d["manual"].pop(code, None)
        else:
            d["manual"][code] = {"eps": float(eps), "date": datetime.now().strftime("%Y-%m-%d")}
        with open(FWD_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)


def yahoo_estimate(symbol, yf, yf_lock):
    """Yahoo Finance 分析師共識（下一會計年度平均預估 EPS）"""
    c = _yahoo_est_cache.get(symbol)
    if c and time.time() - c["ts"] < 6 * 3600:
        return c["v"]
    v = None
    try:
        with yf_lock:
            tk = yf.Ticker(symbol)
            est = tk.earnings_estimate
        if est is not None and not est.empty and "+1y" in est.index:
            avg = float(est.loc["+1y", "avg"])
            n = est.loc["+1y"].get("numberOfAnalysts")
            if avg > 0:
                v = {"eps": avg, "analysts": int(n) if n == n and n is not None else None}
    except Exception as e:
        print(f"[警告] {symbol} Yahoo 預估 EPS 取得失敗：{e}")
    _yahoo_est_cache[symbol] = {"ts": time.time(), "v": v}
    return v


def forward_eps(code, symbol, info, yf, yf_lock):
    """
    取得預估 EPS，優先順序：
      自訂輸入 > 法人報告（forward_eps.json，多家取平均）> Yahoo 分析師共識 > Yahoo forwardEps > 近四季 EPS
    """
    d = load_fwd()
    year = d["target_year"]
    researched = d["stocks"].get(code, {}).get("sources", [])
    researched = [s for s in researched if s.get("eps") is not None]
    today = datetime.now()
    for s in researched:
        s["stale"] = bool(s.get("date")) and \
            (today - datetime.strptime(s["date"], "%Y-%m-%d")).days > 180
    out = {"year": year, "sources": researched, "eps": None, "method": None,
           "manual": d["manual"].get(code)}

    if out["manual"]:
        out.update(eps=out["manual"]["eps"], method="自訂輸入")
        return out
    if researched:
        out.update(eps=float(np.mean([s["eps"] for s in researched])),
                   method=f"{len(researched)} 家法人 {year} 年預估平均")
        return out
    ye = yahoo_estimate(symbol, yf, yf_lock)
    if ye:
        n = f"{ye['analysts']} 位" if ye.get("analysts") else ""
        out.update(eps=ye["eps"], method=f"Yahoo Finance {n}分析師共識（下一年度）")
        return out
    fe = info.get("forwardEps")
    if fe and fe > 0:
        out.update(eps=float(fe), method="Yahoo Finance forwardEps")
        return out
    te = info.get("trailingEps")
    if te and te > 0:
        out.update(eps=float(te), method="近四季 EPS（非預估，僅供參考）")
    return out


# ----------------------------------------------------------------------------
# 歷史本益比
# ----------------------------------------------------------------------------
def _finmind(dataset, code, start):
    params = {"dataset": dataset, "data_id": code, "start_date": start}
    headers = {"User-Agent": "Mozilla/5.0"}
    if FINMIND_TOKEN:
        headers["Authorization"] = f"Bearer {FINMIND_TOKEN}"
    r = requests.get(FINMIND_URL, params=params, headers=headers, timeout=20)
    j = r.json()
    if j.get("status") != 200:
        raise RuntimeError(j.get("msg", "FinMind 回應錯誤"))
    return pd.DataFrame(j.get("data", []))


def _cache_path(code):
    os.makedirs(CACHE_DIR, exist_ok=True)
    return os.path.join(CACHE_DIR, f"{code}.json")


def _eps_available_date(q_end):
    """季報公告期限：Q1→5/15、Q2→8/14、Q3→11/14、Q4→隔年 3/31"""
    y, m = q_end.year, q_end.month
    if m == 3:
        return pd.Timestamp(y, 5, 15)
    if m == 6:
        return pd.Timestamp(y, 8, 14)
    if m == 9:
        return pd.Timestamp(y, 11, 14)
    return pd.Timestamp(y + 1, 3, 31)


def pe_from_eps(code, hist, start):
    """備援：用季 EPS 自行計算 股價 ÷ 近四季 EPS"""
    fs = _finmind("TaiwanStockFinancialStatements", code,
                  (pd.Timestamp(start) - pd.DateOffset(years=2)).strftime("%Y-%m-%d"))
    if fs.empty:
        return None
    eps = fs[fs["type"] == "EPS"][["date", "value"]].copy()
    eps["date"] = pd.to_datetime(eps["date"])
    eps = eps.sort_values("date").drop_duplicates("date")
    eps["ttm"] = eps["value"].rolling(4).sum()
    eps["avail"] = eps["date"].apply(_eps_available_date)
    eps = eps.dropna(subset=["ttm"])[["avail", "ttm"]].sort_values("avail")
    px = hist[["Close"]].copy()
    px = px[px.index >= pd.Timestamp(start)].reset_index()
    px.columns = ["date", "close"]
    m = pd.merge_asof(px.sort_values("date"), eps, left_on="date", right_on="avail")
    m = m.dropna(subset=["ttm"])
    m["pe"] = np.where(m["ttm"] > 0, m["close"] / m["ttm"], np.nan)
    return m.set_index("date")["pe"]


def pe_history(code, hist):
    """回傳每日本益比 Series（index=日期）。每日快取到 pe_cache/。"""
    path = _cache_path(code)
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < 12 * 3600:
        with open(path, "r", encoding="utf-8") as f:
            c = json.load(f)
        s = pd.Series(c["pe"], index=pd.to_datetime(c["dates"]), dtype=float)
        return s, c["source"]
    start = (datetime.now() - timedelta(days=int(10.5 * 365))).strftime("%Y-%m-%d")
    s, source = None, None
    try:
        df = _finmind("TaiwanStockPER", code, start)
        if not df.empty and "PER" in df.columns:
            df["date"] = pd.to_datetime(df["date"])
            s = df.set_index("date")["PER"].astype(float).replace(0, np.nan)
            source = "證交所每日本益比（FinMind）"
    except Exception as e:
        print(f"[警告] {code} 本益比資料取得失敗：{e}")
    if s is None or s.dropna().empty:
        try:
            s = pe_from_eps(code, hist, start)
            source = "股價 ÷ 近四季 EPS（FinMind 季報）"
        except Exception as e:
            print(f"[警告] {code} 季 EPS 取得失敗：{e}")
            s = None
    if s is None or s.dropna().empty:
        return None, None
    s = s.sort_index()
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"source": source, "dates": [d.strftime("%Y-%m-%d") for d in s.index],
                   "pe": [None if pd.isna(v) else round(float(v), 2) for v in s.values]}, f)
    return s, source


# ----------------------------------------------------------------------------
# 位階計算
# ----------------------------------------------------------------------------
BANDS = [
    ("+2SD", 2.0, "極昂貴"),
    ("+1SD", 1.0, "昂貴"),
    ("+0.5SD", 0.5, "合理上緣"),
    ("平均", 0.0, "合理"),
    ("-0.5SD", -0.5, "合理下緣"),
    ("-1SD", -1.0, "便宜"),
    ("-2SD", -2.0, "極便宜"),
]


def pe_zone(z):
    if z >= 2:
        return "極昂貴（≥ +2SD）"
    if z >= 1:
        return "昂貴（+1SD ～ +2SD）"
    if z > 0.5:
        return "偏貴（+0.5SD ～ +1SD）"
    if z >= -0.5:
        return "合理（平均 ±0.5SD）"
    if z > -1:
        return "偏便宜（-1SD ～ -0.5SD）"
    if z > -2:
        return "便宜（-2SD ～ -1SD）"
    return "極便宜（≤ -2SD）"


def analyze(code, symbol, hist, info, price, yf, yf_lock, years=10, exclude_outliers=True):
    if code.startswith("00") or str(info.get("quoteType", "")).upper() == "ETF":
        return {"error": "ETF 沒有本益比，不適用本益比位階法",
                "forward": {"eps": None, "sources": [], "method": None, "year": None, "manual": None}}
    daily, source = pe_history(code, hist)
    fwd = forward_eps(code, symbol, info, yf, yf_lock)
    if daily is None:
        return {"error": "查無歷史本益比資料（ETF 或虧損公司沒有本益比）", "forward": fwd}
    start = daily.index[-1] - pd.DateOffset(months=int(years * 12))
    s = daily[daily.index >= start].dropna()
    s = s[s > 0]
    weekly = s.resample("W-FRI").last().dropna()
    if len(weekly) < 20:
        return {"error": "歷史本益比資料不足", "forward": fwd}

    vals = weekly.values
    used = vals
    removed = 0
    if exclude_outliers:
        # 參考文章作法：排除極端值後再計算（此處以平均 ±3SD 以外視為極端值）
        m0, s0 = vals.mean(), vals.std(ddof=1)
        mask = np.abs(vals - m0) <= 3 * s0
        used = vals[mask]
        removed = int((~mask).sum())
    mean = float(np.mean(used))
    sd = float(np.std(used, ddof=1))     # 同 Excel STDEV
    lines = {k: mean + n * sd for k, n, _ in BANDS}

    eps = fwd["eps"]
    fpe = (price / eps) if eps and eps > 0 else None
    z = (fpe - mean) / sd if fpe and sd > 0 else None
    bands = []
    for k, n, label in BANDS:
        pe = mean + n * sd
        p = pe * eps if eps and eps > 0 and pe > 0 else None
        bands.append({"key": k, "label": label, "pe": pe, "price": p,
                      "diff": (p / price - 1) if p else None})
    trailing = float(s.iloc[-1]) if len(s) else None
    return {
        "source": source, "years": years, "exclude_outliers": exclude_outliers,
        "removed": removed, "n": int(len(used)),
        "dates": [d.strftime("%Y-%m-%d") for d in weekly.index],
        "pe": [round(float(v), 2) for v in weekly.values],
        "mean": mean, "sd": sd, "lines": lines, "bands": bands,
        "trailing_pe": trailing, "price": price,
        "forward": fwd, "forward_pe": fpe, "z": z,
        "zone": pe_zone(z) if z is not None else None,
        "in_buy_zone": (z is not None and -1 <= z <= 0.5),
    }

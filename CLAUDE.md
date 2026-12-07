# 台股篩選器 — 專案規則

## 發佈流程（每次改版完成都要做）
1. 更新使用者電腦上的資料夾：`C:\Terry_AI_Agent\Claude應用\Stocktrading`
2. 同步推送到 GitHub：https://github.com/meching223-ai/stocktrading （分支 `main`）
   - commit 訊息用繁體中文，說明這次改了什麼
   - 不要上傳 `.venv/`、`pe_cache/`、`names_cache.json`、`watchlist.json`（已列在 `.gitignore`）
3. 若修改了 `app.py`，同步調高 `app.py` 與 `static/index.html` 裡的 `APP_VERSION`，
   並提醒使用者關閉黑色視窗、重新執行 `start.bat`

## 專案結構
- `app.py`：Flask 後端（觀察清單、評分、K 線、樂活五線譜、即時報價）
- `pe_band.py`：本益比位階圖（標準差法）
- `forward_eps.json`：法人預估 EPS（可手動更新，網頁自訂值存在 `manual`）
- `static/index.html`：前端單頁
- `start.bat`：Windows 啟動檔（會先關閉佔用 5000 埠的舊程式）

## 注意事項
- yfinance 不是 thread-safe，所有呼叫須經過 `_yf_lock`
- 台股顏色慣例：紅漲綠跌
- 與使用者溝通使用繁體中文

# 美股 OHLCV 資料庫規劃

> **Goal:** 建立一套只存美股日線 OHLCV 的本地資料庫，支援全量回補、每日增量更新、批次驗證與研究查詢。

## 1. 範圍

### In Scope

- 美國上市股票與 ETF（NASDAQ + NYSE，來源：NASDAQ FTP）
- 日線資料（EOD）
- 歷史區間：`2000-01-01` 至今，或供應商可提供的最早日期
- 業務欄位僅保留 `open / high / low / close / volume`
- 必要主鍵與技術欄位：`symbol`、`date`
- 本地批次下載、增量更新、查詢與匯出
- Benchmark 指數：QQQ、^GSPC（供後續 market regime 計算）
- 查詢時過濾：價格、流動性（ADV5）、商品類型（ETF/ADR/Warrant 等）

### Out of Scope

- 分鐘線、Tick、即時報價
- 財報、估值、新聞、公司基本面
- Options、Futures、Forex、Crypto
- `adj_close`、dividends、splits 獨立資料表（`auto_adjust=True`，`close` 已是 adjusted price）
- 技術指標欄位（MA、RSI、ATR 等）
- 回測引擎與投資組合管理

## 2. 設計原則

1. **只存 OHLCV**：資料層不預先計算任何衍生指標。
2. **Parquet 優先**：日線 OHLCV 是典型 scan-heavy workload，主儲存採 Parquet，比 OLTP 資料庫更合適。
3. **每檔股票一個主檔**：`data/ohlcv/<SYMBOL>.parquet` 為 source of truth。
4. **查詢層與儲存層分離**：儲存層用 Parquet，查詢層由 `filters.py`（Polars）負責。需要 SQL 時可加 DuckDB。
5. **全量下載，查詢時過濾**：下載階段不做價格、流動性、產業等篩選。查詢時透過 `filters.py` 提供 canonical filter functions。
6. **原子寫入**：所有檔案更新都經過 `tmp` 檔與 `os.replace()`，tmp 必須與 target 同一 filesystem。啟動時清理 `data/tmp/` 中殘留的 orphan 檔案。
7. **可重建**：衍生資料集都必須能從 per-symbol parquet 重新生成。

## 3. 核心架構決策

| 項目 | 決策 |
|---|---|
| 主儲存 | Parquet data lake |
| 主查詢工具 | Polars（`filters.py`）；需要 SQL 時可加 DuckDB |
| 基本粒度 | 每 symbol 一個 parquet 檔 |
| 衍生資料 | 建一份 `consolidated.parquet` 供截面掃描 |
| 價格語義 | `auto_adjust=True`；`close` 已是 adjusted price，不另存 `adj_close` |
| 壓縮 | `zstd` level 3 |
| 日期型別 | `Date` |
| 價格型別 | `Float64` |
| 成交量型別 | `Int64` |
| Consolidated symbol 型別 | `Utf8`（Phase 1；Phase 2 可視需要切 Categorical + StringCache） |
| 更新策略 | 首次全量回補 + 每日增量 + 每月刷新 |
| 失敗恢復 | 每 symbol 記錄 state，可從中斷點續跑 |
| 寫入安全 | `tmp` + `os.replace()`（同 filesystem atomic rename） |
| Parquet statistics | 所有寫入必須 `statistics=True`（啟用 predicate pushdown） |
| Row group size | Per-symbol: full file（單一 row group）；Consolidated: 100,000 rows |
| 並行模型 | `ThreadPoolExecutor`（yfinance I/O-bound，釋放 GIL），8 workers |
| 批次策略 | batch_size=50, inter-batch sleep 1.5s（Yahoo ~2000-3000 req/hr 限速） |
| Config 不可變性 | 所有設定用 `frozen=True` dataclass |

## 4. 資料模型

### 4.1 主資料表：Per-Symbol OHLCV

**Path**

```text
data/ohlcv/AAPL.parquet
data/ohlcv/MSFT.parquet
data/ohlcv/SPY.parquet
```

**Schema**

| column | type | note |
|---|---|---|
| `date` | `Date` | 交易日 |
| `open` | `Float64` | 開盤價（adjusted） |
| `high` | `Float64` | 最高價（adjusted） |
| `low` | `Float64` | 最低價（adjusted） |
| `close` | `Float64` | 收盤價（adjusted） |
| `volume` | `Int64` | 成交量 |

說明：

- `symbol` 不放在 per-symbol 主檔內，直接由檔名推導。合併時由 consolidator 加入：`pl.scan_parquet(path).with_columns(pl.lit(path.stem).alias("symbol"))`。
- 這是唯一 source of truth。
- 除了 `date + OHLCV`，不再加入其他業務欄位。
- 若供應商後續修正歷史價格，透過 refresh 覆寫既有檔案，不另外維護 corporate action table。
- 所有寫入前按 `date` 升冪排序。寫入參數：`statistics=True`（啟用 predicate pushdown）。

### 4.2 衍生資料表：Cross-Section Snapshot

**Path**

```text
data/consolidated/consolidated.parquet
```

**Schema**

| column | type | note |
|---|---|---|
| `date` | `Date` | 交易日 |
| `symbol` | `Utf8` | 股票代碼（Phase 1 用 Utf8；Phase 2 可切 Categorical + StringCache） |
| `open` | `Float64` | 開盤價 |
| `high` | `Float64` | 最高價 |
| `low` | `Float64` | 最低價 |
| `close` | `Float64` | 收盤價 |
| `volume` | `Int64` | 成交量 |

說明：

- 這份表只為了快取跨股票掃描，不是權威資料來源。
- 可以隨時由 `data/ohlcv/*.parquet` 重建。
- 排序鍵：`(date, symbol)`。
- 寫入參數：`statistics=True`, `row_group_size=100_000`。

### 4.3 Benchmark 資料

**Path**

```text
data/benchmarks/QQQ.parquet
data/benchmarks/GSPC.parquet
```

Schema 與 §4.1 相同。`^GSPC` 檔名轉為 `GSPC`（移除 `^`）。
Benchmark 不在 NASDAQ 清單中，由 `config.py` 的 `BENCHMARK_SYMBOLS` 獨立管理。

### 4.4 作業用 Metadata

#### Universe (`data/universe/universe.parquet`)

| column | type | note |
|---|---|---|
| `symbol` | `Utf8` | NASDAQ 原始 symbol |
| `yf_symbol` | `Utf8` | Yahoo Finance symbol（`BRK/B` → `BRK-B`） |
| `name` | `Utf8` | 證券名稱 |
| `exchange` | `Utf8` | 交易所代碼（`Q`=NASDAQ, `N`=NYSE, `A`=AMEX） |
| `security_type` | `Utf8` | 分類：`stock`, `etf`, `adr`, `warrant`, `right`, `unit`, `preferred`, `other` |
| `is_test` | `Boolean` | NASDAQ test ticker（下載時排除） |

分類邏輯：先比對 Security Name 關鍵字（ETF/ADR/Warrant/Preferred/Unit/Rights/Note/Bond），再用 symbol suffix 啟發式（W=warrant, R=right, U=unit，僅 len>4 時適用）。

#### Download State (`data/state/download_state.json`)

Per-symbol JSON，crash-resume 依賴此檔：

```json
{
  "AAPL": {
    "status": "ok | failed | no_data | truncated",
    "last_date": "2026-03-15",
    "rows": 6200,
    "error": null
  }
}
```

寫入時必須用 atomic write（tmp + replace）。

#### Quality Reports (`data/quality/*.json`)

每次 validate 產出一份報告，schema 見 §7。

### 4.5 查詢時過濾設定 (`FilterConfig`)

```python
@dataclass(frozen=True)
class FilterConfig:
    min_price: float = 15.0
    min_adv5_dollar: float = 10_000_000.0
    adv5_window: int = 5
    exclude_security_types: tuple[str, ...] = (
        "etf", "adr", "warrant", "right",
        "unit", "preferred", "note", "bond",
    )
```

這些閾值不影響下載，僅在 `filters.py` 查詢時使用。

**ADV5 sort-order 約束**：計算 ADV5 時必須先按 `(symbol, date)` 排序。`rolling_mean(window_size=5).over("symbol")` 依賴 partition 內的排序順序，未排序會靜默產出錯誤值。

**資料依賴**：`filters.py` 的 security_type / exchange 過濾需要 join `universe.parquet`。`apply_all_filters(ohlcv_df, universe_df, config)` 接受兩個 DataFrame：OHLCV 資料和 universe metadata。Price / ADV5 過濾僅需 OHLCV 資料。

## 5. 目錄規劃

```text
USS/
├── docs/
│   └── plans/
│       └── 2026-03-16-uss-data-warehouse.md
├── uss/
│   ├── __main__.py          # CLI entry point (python -m uss)
│   ├── config.py            # 所有路徑、閾值、參數的唯一來源
│   ├── universe.py          # NASDAQ FTP 下載 + 解析 + security type 分類
│   ├── downloader.py        # yfinance 下載引擎 + ThreadPool + retry
│   ├── storage.py           # Parquet I/O + atomic write + schema 驗證
│   ├── consolidator.py      # 合併 per-symbol → consolidated snapshot
│   ├── filters.py           # 查詢時過濾（price, ADV5, security_type, exchange）
│   └── integrity.py         # 資料品質檢查 + 報告
├── tests/
├── data/
│   ├── ohlcv/               # per-symbol parquet (source of truth)
│   ├── consolidated/        # cross-section snapshot (衍生)
│   ├── benchmarks/          # QQQ, GSPC (config 管理)
│   ├── universe/            # universe.parquet
│   ├── state/               # download_state.json
│   ├── quality/             # validation reports
│   └── tmp/                 # atomic write staging
└── logs/
```

## 6. 資料流程

### Step 1: Universe 建立

- 來源：NASDAQ FTP (`ftp.nasdaqtrader.com/SymbolDirectory/nasdaqtraded.txt`)。
- 解析 pipe-delimited 格式，擷取 symbol / name / exchange / ETF flag。
- Security type 分類：名稱關鍵字比對 + symbol suffix 啟發式。
- 排除 test tickers（`Test Issue == "Y"`）。
- 寫入 `data/universe/universe.parquet`。
- FTP 檔案本地快取 24 小時。

### Step 2: 首次全量回補 (`bootstrap`)

- 針對每個 symbol 下載完整歷史日線（`auto_adjust=True`）。
- 使用 `yf_symbol`（非 NASDAQ 原始 `symbol`）呼叫 yfinance API；使用 sanitized symbol 作為檔名（`^GSPC` → `GSPC`, `BRK/B` → `BRK-B`）。
- 並行：`ThreadPoolExecutor`, 8 workers, batch_size=50, inter-batch sleep 1.5s。
- 寫成 `data/ohlcv/<SYMBOL>.parquet`。
- 每支股票獨立成功或失敗，不因單一 symbol 中斷整批工作。
- 每個 batch 完成後持久化 `download_state.json`（crash-resumable）。
- 失敗 symbol 使用 single-ticker fallback retry（最多 3 次，間隔 5s exponential backoff）。

### Step 3: 每日增量更新 (`update`)

- 讀取每支 symbol 既有 parquet 的 `max(date)`（lazy scan, projection pushdown, 僅讀 date column）。
- 從 `max_date + timedelta(days=1)` 下載至今日（用 calendar day，yfinance 自行處理非交易日）。
- `pl.concat([existing, new_data]).unique("date", keep="last").sort("date")` 合併。
- 完成後重建 consolidated。

### Step 4: 每月刷新 (`refresh`)

- 重新抓取全部歷史資料（吸收供應商補正、拆股回補）。
- 沿用既有 `download_state.json`：每支 symbol 成功重新下載後更新其 state；失敗的 symbol 保留 refresh 前的 state（不清除已有資料）。
- 完成後重建 consolidated。

### Step 5: Consolidation

- 將所有 per-symbol parquet 合併成單一 `consolidated.parquet`。
- 合併方式：`pl.scan_parquet(path).with_columns(pl.lit(stem).alias("symbol"))` per file，然後 `pl.concat(lazy_frames).sort(["date", "symbol"]).collect()`。
- 排序鍵固定為 `(date, symbol)`。
- 寫入參數：`statistics=True`, `row_group_size=100_000`, `compression="zstd"`, `compression_level=3`。
- 若 total rows > 50M（先由 per-symbol row count 累加估算），改用 `sink_parquet()` 避免 OOM。
- 這一步是衍生建物，不改動 source of truth。

### Step 6: Benchmark 下載

- 下載 `config.py` 中定義的 benchmark symbols（QQQ, ^GSPC）。
- 存入 `data/benchmarks/`，schema 同 §4.1。
- `^GSPC` → 檔名 `GSPC.parquet`（`^` 移除）；`BRK/B` → `BRK-B`（`/` 轉 `-`）。

### Step 7: Validation

- 對每支 symbol 執行 §7 品質規則檢查。
- 屬於 on-demand 操作（`python -m uss validate`），不是每次寫入都自動執行。
- 每次寫入時僅做 inline schema check（欄位名 + 型別），完整品質檢查由 validate 指令觸發。
- 問題寫入 `data/quality/`，不直接靜默修復。

## 7. 品質規則

每次 validate 至少檢查以下規則：

1. `date` 不可重複。
2. `date` 必須遞增排序。
3. `open/high/low/close` 不可為負值。
4. `high >= max(open, close, low)`。
5. `low <= min(open, close, high)`。
6. `volume >= 0`。
7. 空資料、單列資料、欄位缺失都必須有明確錯誤訊息。
8. 合併更新時必須以 `date` 去重，避免 append 造成重複列。
9. **Silent throttle detection**：下載後若 `row_count < expected_trading_days × 0.85`（`expected = (end - start).days × 252/365`），標記 status 為 `truncated` 並排入重試，不標記為 `ok`。歷史不足 90 天的 symbol 跳過此檢查（短期 heuristic 不可靠）。
10. 極端日報酬檢測：單日 return > 900% 或 < -90% → flag 為品質異常（通常是供應商 split adjustment 錯誤）。

## 8. 實作切分

### Phase 1: Scaffold

- `pyproject.toml`（`yfinance>=1.0,<2`, `polars>=1.0`, `pytest>=8.0`）
- `uss/config.py`（paths, `DownloadConfig`, `FilterConfig`, `QualityConfig`，全部 `frozen=True`）
- `uss/__main__.py`
- `.gitignore`
- `CLAUDE.md`
- `tests/conftest.py`

### Phase 2: Universe

- `uss/universe.py`
- NASDAQ FTP 下載與解析
- Security type 分類
- universe.parquet 輸出

### Phase 3: Download + Storage

- `uss/downloader.py`（ThreadPool, retry, batch+single fallback, state tracking）
- `uss/storage.py`（atomic write, schema validation, merge_incremental）
- 全量回補
- 增量更新

### Phase 4: Validation + Consolidation + Filters

- `uss/integrity.py`（品質規則 1-10）
- `uss/consolidator.py`（合併 + 寫入參數）
- `uss/filters.py`（price filter, ADV5 filter, security_type filter, exchange filter, apply_all_filters）
- 品質報告
- consolidated parquet

### Phase 5: CLI + Smoke Test

- CLI 所有 commands（見 §9）
- 3-symbol integration smoke test

## 9. CLI 設計

```bash
python -m uss init                        # 建立目錄結構，驗證依賴
python -m uss universe [--refresh]        # 下載/更新 NASDAQ 上市清單
python -m uss bootstrap [--start 2000-01-01] [--force]  # 全量回補
python -m uss update                      # 每日增量更新 + 重建 consolidated
python -m uss refresh                     # 每月全量刷新（split/dividend 修正）
python -m uss benchmarks [--force]        # 下載 QQQ + ^GSPC
python -m uss consolidate                 # 重建 consolidated snapshot
python -m uss validate                    # 品質檢查
python -m uss retry [--status failed,truncated]  # 重試失敗/截斷的 symbol
python -m uss status                      # 資料倉儲狀態摘要
```

**Exit codes**：`0` = 全部成功；`1` = 部分失敗（partial failure）；`2` = 致命錯誤（network unreachable, universe missing 等）。
部分失敗時印出摘要行：`bootstrap complete: 4923 ok, 77 failed, 12 truncated. Run 'uss retry' to repair.`

`status` 輸出：
- Universe: N symbols (fetched YYYY-MM-DD)
- Download: N ok / N failed / N no_data / N truncated
- OHLCV files: N files, NNN MB
- Consolidated: NNN MB (built YYYY-MM-DD)
- Freshest date: YYYY-MM-DD
- Failed/truncated symbols list (top 20)

## 10. 驗收標準

- [ ] 可以成功初始化目錄與設定檔
- [ ] 可以建立 universe 並產出含 `security_type` 的 symbol 清單
- [ ] 可以下載單一股票（如 `AAPL`）的完整日線 OHLCV
- [ ] 可以批次下載全部 universe
- [ ] 每次更新後 per-symbol parquet 仍維持 `date + OHLCV` schema
- [ ] 增量更新不產生重複 `date`
- [ ] 可以建出 `consolidated.parquet`，排序為 `(date, symbol)`
- [ ] `consolidated.parquet` 的總列數等於各 symbol rows 加總
- [ ] `validate` 能輸出問題報告
- [ ] 中途中斷後可以依 state 續跑
- [ ] Benchmark (QQQ, GSPC) 可獨立下載
- [ ] `filters.py` 可正確過濾 price < 15 / ADV5 < 10M / ETF+ADR+Warrant
- [ ] Silent throttle detection 能攔截截斷資料

## 11. 風險與對策

| 風險 | 對策 |
|---|---|
| 供應商限流或不穩定 | ThreadPool 8 workers + batch 50 + sleep 1.5s + retry 3x + per-symbol state |
| Yahoo silent throttle（HTTP 200 但截斷資料） | 品質規則 §7.9：row_count < expected × 0.85 → truncated，排入重試 |
| 舊資料被供應商補正 | 每月 refresh，不把首次下載視為永久真值 |
| universe 髒資料過多 | universe 與主資料分開管理，允許 denylist |
| 單檔寫入失敗污染資料 | atomic write（tmp + os.replace），同 filesystem |
| 全市場掃描太慢 | consolidated 快取 + `statistics=True` predicate pushdown |
| Consolidated OOM | total rows > 50M → 切換 `sink_parquet()`（§6 Step 5） |

## 12. 建議的 Phase 1 技術選型

- Python 3.12
- Polars
- Parquet
- `zstd`
- `yfinance`（`>=1.0,<2`）
- pytest

如果後續要升級：

- 想加 SQL 查詢：`import duckdb; duckdb.sql("SELECT * FROM read_parquet('data/ohlcv/*.parquet') WHERE date > '2024-01-01'")`
- 想加多資料源：抽象成 `Provider` 介面
- 想加雲端同步：再補 object storage 與 manifest
- 想提升 consolidated 壓縮率：symbol 從 `Utf8` 切換為 `Categorical`（需加 `pl.StringCache()` 管理）

## 13. 結論

這個資料庫的核心不是「把很多欄位塞進資料表」，而是把美股日線 OHLCV 做成一套可重建、可驗證、可增量更新的研究底座。Phase 1 應先把 `per-symbol parquet + consolidated snapshot + validation + stateful update + query filters` 做穩，再考慮擴充資料源或功能。

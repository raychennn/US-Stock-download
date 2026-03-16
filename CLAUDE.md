# USS — US Stocks Data Warehouse

## 專案概述
Polars + Parquet 美股歷史 OHLCV 資料倉儲，資料源為 Yahoo Finance。

## 關鍵規則
1. **全下載，查詢時過濾**：下載階段不篩除任何 symbol，過濾邏輯僅在 `filters.py`。
2. **Single source of truth**：所有閾值、路徑在 `config.py`，不得在其他模組硬編碼。
3. **Atomic writes**：所有 parquet 寫入經由 `storage.py` 的 `atomic_write_parquet()`。
4. **Immutable config**：`frozen=True` dataclass，不得 mutate。
5. **Schema 一致性**：OHLCV schema 定義在 `config.py:OHLCV_COLUMNS`，所有寫入前驗證。
6. **statistics=True**：所有 parquet 寫入必須啟用 statistics（predicate pushdown）。

## CLI
```bash
python -m uss init | universe | bootstrap | update | refresh | benchmarks | consolidate | validate | retry | status
```

## 測試
```bash
pytest tests/ -v --tb=short
```

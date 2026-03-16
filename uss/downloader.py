"""USS 下載引擎 — yfinance + ThreadPool + retry + state tracking

設計原則：
- download_single 永不拋例外：所有錯誤封裝於回傳 tuple 的第二元素。
- State 以 JSON 持久化，支援崩潰後繼續（crash-resumable）。
- ThreadPoolExecutor（非 ProcessPoolExecutor）：yfinance 為 I/O-bound，Thread 最省記憶體。
- symbol_to_filename 統一處理檔案命名，yf_symbol 用於 API 呼叫。
"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import yfinance as yf

import uss.config as config
from uss.config import BENCHMARK_SYMBOLS, DownloadConfig, QualityConfig
from uss.storage import (
    get_last_date,
    list_symbols,
    merge_incremental,
    symbol_to_filename,
    write_symbol,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 空 DataFrame 的 canonical schema（供 pandas_to_polars 失敗時回傳）
# ---------------------------------------------------------------------------

_EMPTY_SCHEMA: dict[str, pl.DataType] = {
    "date": pl.Date,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Int64,
}


def _make_empty_df() -> pl.DataFrame:
    """建立符合 canonical schema 的空 DataFrame。"""
    return pl.DataFrame(schema=_EMPTY_SCHEMA)


# ---------------------------------------------------------------------------
# pandas_to_polars
# ---------------------------------------------------------------------------


def pandas_to_polars(df_pd: Any, symbol: str) -> pl.DataFrame:
    """將 yfinance pandas DataFrame 轉換為符合 canonical schema 的 Polars DataFrame。

    轉換步驟：
    1. 輸入為 None 或空時，回傳空 DataFrame（含正確 schema）。
    2. 重設 index，使 Date 成為普通欄位。
    3. 欄位名稱全部轉小寫。
    4. 依欄位轉型：date→Date, OHLC→Float64, volume→Int64。
    5. 移除 close 為 null 的列。
    6. 依 date 升冪排序。

    Args:
        df_pd: yfinance Ticker.history() 回傳的 pandas DataFrame，或 None。
        symbol: ticker symbol（僅用於日誌）。

    Returns:
        符合 canonical OHLCV schema 的 Polars DataFrame。
        若輸入無效或轉換失敗，回傳空 DataFrame。
    """
    # 空值防護
    if df_pd is None or len(df_pd) == 0:
        logger.debug("pandas_to_polars：%s 輸入為空，回傳空 DataFrame", symbol)
        return _make_empty_df()

    try:
        # 重設 index：將 DatetimeIndex（Date index）轉為普通欄位
        df_reset = df_pd.reset_index()

        # 欄位名稱轉小寫（yfinance 回傳 Open/High/Low/Close/Volume/Date）
        df_reset.columns = [c.lower() for c in df_reset.columns]

        # 只保留 canonical 欄位
        cols_needed = list(_EMPTY_SCHEMA.keys())
        available = [c for c in cols_needed if c in df_reset.columns]
        if not available or "close" not in available:
            logger.warning(
                "pandas_to_polars：%s 缺少必要欄位（available=%s）", symbol, list(df_reset.columns)
            )
            return _make_empty_df()

        df_sub = df_reset[available]

        # 轉換為 Polars
        df_pl = pl.from_pandas(df_sub)

        # 型別轉換
        # date 欄位：yfinance 可能回傳 Datetime 或 Date，統一轉 Date
        if "date" in df_pl.columns:
            dtype = df_pl["date"].dtype
            if dtype == pl.Datetime or str(dtype).startswith("Datetime"):
                df_pl = df_pl.with_columns(pl.col("date").dt.date().alias("date"))
            elif dtype != pl.Date:
                df_pl = df_pl.with_columns(pl.col("date").cast(pl.Date))

        # OHLC → Float64
        for col in ("open", "high", "low", "close"):
            if col in df_pl.columns:
                df_pl = df_pl.with_columns(pl.col(col).cast(pl.Float64))

        # volume → Int64（先轉 Float64 再轉 Int64，避免 NaN 無法直接轉整數）
        if "volume" in df_pl.columns:
            df_pl = df_pl.with_columns(
                pl.col("volume").cast(pl.Float64).cast(pl.Int64)
            )

        # 移除 close 為 null 的列
        df_pl = df_pl.drop_nulls(subset=["close"])

        # 只保留 canonical 欄位，補齊缺少的欄位
        for col_name, dtype in _EMPTY_SCHEMA.items():
            if col_name not in df_pl.columns:
                df_pl = df_pl.with_columns(pl.lit(None).cast(dtype).alias(col_name))

        df_pl = df_pl.select(list(_EMPTY_SCHEMA.keys()))

        # 依 date 升冪排序
        df_pl = df_pl.sort("date")

        logger.debug("pandas_to_polars：%s 轉換完成，%d 筆", symbol, len(df_pl))
        return df_pl

    except Exception as exc:
        logger.error(
            "pandas_to_polars：%s 轉換失敗，回傳空 DataFrame（原因：%s）",
            symbol,
            exc,
            exc_info=True,
        )
        return _make_empty_df()


# ---------------------------------------------------------------------------
# State I/O
# ---------------------------------------------------------------------------


def _resolve_state_path(state_path: Path | None) -> Path:
    """解析 state 檔案路徑，None 時使用 config 預設。"""
    if state_path is not None:
        return state_path
    return config.STATE_DIR / "download_state.json"


def load_state(state_path: Path | None = None) -> dict[str, Any]:
    """載入 download_state.json。

    Args:
        state_path: 狀態檔案路徑；None 時使用 config.STATE_DIR / "download_state.json"。

    Returns:
        狀態 dict；若檔案不存在，回傳空 dict {}。
    """
    path = _resolve_state_path(state_path)
    if not path.exists():
        logger.debug("load_state：狀態檔不存在（%s），回傳空 dict", path)
        return {}

    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        logger.debug("load_state：已載入 %d 筆狀態（%s）", len(data), path)
        return data  # type: ignore[return-value]
    except Exception as exc:
        logger.error(
            "load_state：讀取狀態檔失敗（%s）：%s", path, exc, exc_info=True
        )
        return {}


def save_state(state: dict[str, Any], state_path: Path | None = None) -> None:
    """以原子寫入（tmp → replace）儲存 state 至 JSON。

    原子語意：先寫入 UUID 暫存檔，再 os.replace() 到目標路徑，
    避免崩潰時造成部分寫入的損壞 JSON。

    Args:
        state: 要儲存的狀態 dict。
        state_path: 目標路徑；None 時使用 config.STATE_DIR / "download_state.json"。
    """
    path = _resolve_state_path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    # 暫存檔與目標同目錄，確保 os.replace() 可以跨目錄 rename（同 filesystem）
    tmp_path = path.parent / f"_{uuid.uuid4().hex}.tmp.json"

    try:
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, path)
        logger.debug("save_state：已儲存 %d 筆狀態（%s）", len(state), path)
    except Exception as exc:
        logger.error(
            "save_state：儲存失敗（%s）：%s", path, exc, exc_info=True
        )
        # 清理暫存檔
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError as cleanup_err:
                logger.warning("save_state：清理暫存檔失敗（%s）：%s", tmp_path, cleanup_err)
        raise


# ---------------------------------------------------------------------------
# download_single
# ---------------------------------------------------------------------------


def download_single(
    symbol: str,
    start: str,
    end: str,
    cfg: DownloadConfig,
) -> tuple[pl.DataFrame, str | None]:
    """以 yfinance Ticker.history() 下載單一 symbol 資料。

    重試策略：
    - 最多重試 cfg.max_retries 次。
    - 指數退避：等待 cfg.retry_delay_sec * (2 ** attempt) 秒。
    - 所有例外均被捕捉，不對外拋出。

    Args:
        symbol: yfinance ticker symbol（用於 API 呼叫）。
        start: 開始日期（ISO 格式，例如 "2000-01-01"）。
        end: 結束日期（ISO 格式，例如 "2025-03-16"）。
        cfg: DownloadConfig 下載設定。

    Returns:
        (df, error)：
        - 成功時：(非空 DataFrame, None)
        - 失敗時：(空 DataFrame, 錯誤訊息字串)
    """
    last_error: str | None = None

    for attempt in range(cfg.max_retries):
        try:
            ticker = yf.Ticker(symbol)
            df_pd = ticker.history(
                start=start,
                end=end,
                auto_adjust=True,
                timeout=cfg.request_timeout_sec,
            )
            df_pl = pandas_to_polars(df_pd, symbol)

            if len(df_pl) == 0:
                logger.warning(
                    "download_single：%s 第 %d 次下載回傳空資料（start=%s, end=%s）",
                    symbol,
                    attempt + 1,
                    start,
                    end,
                )
                last_error = "no_data"
                # 空資料不值得 retry（非網路錯誤），直接回傳
                return df_pl, last_error

            logger.info(
                "download_single：%s 下載成功（%d 筆，attempt=%d）",
                symbol,
                len(df_pl),
                attempt + 1,
            )
            return df_pl, None

        except Exception as exc:
            last_error = str(exc)
            logger.warning(
                "download_single：%s 第 %d/%d 次失敗：%s",
                symbol,
                attempt + 1,
                cfg.max_retries,
                exc,
                exc_info=False,
            )
            if attempt < cfg.max_retries - 1:
                wait_sec = cfg.retry_delay_sec * (2**attempt)
                logger.debug("download_single：%s 等待 %.1f 秒後重試", symbol, wait_sec)
                time.sleep(wait_sec)

    logger.error(
        "download_single：%s 已達最大重試次數（%d），最後錯誤：%s",
        symbol,
        cfg.max_retries,
        last_error,
        exc_info=True,
    )
    return _make_empty_df(), last_error


# ---------------------------------------------------------------------------
# _check_silent_throttle
# ---------------------------------------------------------------------------


def _check_silent_throttle(
    df: pl.DataFrame,
    start: str,
    end: str,
    cfg: DownloadConfig,  # noqa: ARG001 — 保留供未來使用
) -> bool:
    """偵測 yfinance 是否靜默限流（回傳異常少的資料）。

    判斷邏輯：
    - 若歷史長度 < QualityConfig.min_history_days_for_throttle_check（90天），跳過檢查。
    - 預期交易日數 = (end - start).days * 252/365
    - 實際列數 < 預期 * 0.85 → 視為截斷，回傳 True。

    Args:
        df: 已下載的 DataFrame。
        start: 下載起始日期（ISO 格式）。
        end: 下載結束日期（ISO 格式）。
        cfg: DownloadConfig（保留參數，未來可能使用）。

    Returns:
        True 若偵測到截斷，False 若正常或歷史太短跳過檢查。
    """
    quality = QualityConfig()

    if df.is_empty():
        return False

    # 用資料的實際最早日期（非請求的 start date）計算 expected rows
    # 避免 2010 年上市的股票被 2000-01-01 的 expected 誤判為截斷
    actual_first_date = df["date"].min()
    end_dt = date.fromisoformat(end)

    if isinstance(actual_first_date, date):
        effective_start = actual_first_date
    else:
        effective_start = date.fromisoformat(start)

    total_calendar_days = (end_dt - effective_start).days

    # 歷史太短（< 90 天）：跳過檢查，不視為截斷
    if total_calendar_days < quality.min_history_days_for_throttle_check:
        logger.debug(
            "_check_silent_throttle：歷史 %d 天 < 最低門檻 %d 天，跳過檢查",
            total_calendar_days,
            quality.min_history_days_for_throttle_check,
        )
        return False

    expected_trading_days = total_calendar_days * 252 / 365
    actual_rows = len(df)
    threshold = expected_trading_days * 0.85

    if actual_rows < threshold:
        logger.warning(
            "_check_silent_throttle：偵測到截斷（actual=%d, expected≈%.0f, threshold=%.0f）",
            actual_rows,
            expected_trading_days,
            threshold,
        )
        return True

    logger.debug(
        "_check_silent_throttle：正常（actual=%d, expected≈%.0f）",
        actual_rows,
        expected_trading_days,
    )
    return False


# ---------------------------------------------------------------------------
# run（主要批次下載）
# ---------------------------------------------------------------------------


def run(
    symbols: list[str],
    *,
    start: str | None = None,
    end: str | None = None,
    force: bool = False,
    ohlcv_dir: Path | None = None,
    state_path: Path | None = None,
    tmp_dir: Path | None = None,
) -> dict[str, Any]:
    """批次下載 symbol 清單的 OHLCV 資料。

    流程：
    1. 載入既有 state；force=False 時跳過已標記 "ok" 的 symbol。
    2. 以 ThreadPoolExecutor（8 workers）並行下載。
    3. 每批次（50個）完成後等待 1.5 秒，並儲存 state（crash-resumable）。
    4. 失敗的 symbol 以單一 Ticker 回退重試一次。
    5. 各 symbol 最終狀態：ok / failed / no_data / truncated。

    Args:
        symbols: 要下載的 ticker symbol 清單。
        start: 起始日期（ISO）；None 時使用 config.DownloadConfig.history_start。
        end: 結束日期（ISO）；None 時使用今天。
        force: True 時強制重新下載所有 symbol，忽略既有 state。
        ohlcv_dir: OHLCV parquet 目錄；None 時使用 config.OHLCV_DIR。
        state_path: 狀態 JSON 路徑；None 時使用 config.STATE_DIR / "download_state.json"。
        tmp_dir: 原子寫入暫存目錄；None 時使用 config.TMP_DIR。

    Returns:
        最終 state dict（{symbol: {"status": ..., "updated_at": ...}}）。
    """
    cfg = DownloadConfig()
    resolved_start = start if start is not None else cfg.history_start
    resolved_end = end if end is not None else date.today().isoformat()
    resolved_ohlcv_dir = ohlcv_dir if ohlcv_dir is not None else config.OHLCV_DIR
    resolved_tmp_dir = tmp_dir if tmp_dir is not None else config.TMP_DIR

    # 確保目錄存在
    resolved_ohlcv_dir.mkdir(parents=True, exist_ok=True)
    resolved_tmp_dir.mkdir(parents=True, exist_ok=True)

    state = load_state(state_path)

    # 過濾出需要下載的 symbol（force=True 時全部重下）
    to_download = [
        s for s in symbols
        if force or state.get(s, {}).get("status") != "ok"  # type: ignore[union-attr]
    ]

    logger.info(
        "run：共 %d 個 symbol，需下載 %d 個（force=%s）",
        len(symbols),
        len(to_download),
        force,
    )

    # 分批處理
    batches = [
        to_download[i : i + cfg.batch_size]
        for i in range(0, len(to_download), cfg.batch_size)
    ]

    for batch_idx, batch in enumerate(batches):
        logger.info(
            "run：批次 %d/%d（%d 個 symbol）",
            batch_idx + 1,
            len(batches),
            len(batch),
        )

        # 第一輪：ThreadPoolExecutor 並行下載
        failed_symbols: list[str] = []

        with ThreadPoolExecutor(max_workers=cfg.max_workers) as executor:
            future_to_symbol = {
                executor.submit(
                    download_single, sym, resolved_start, resolved_end, cfg
                ): sym
                for sym in batch
            }

            for future in as_completed(future_to_symbol):
                sym = future_to_symbol[future]
                try:
                    df, error = future.result()
                except Exception as exc:
                    # download_single 設計上不應拋出，但防禦性處理
                    logger.error(
                        "run：%s future.result() 拋出例外：%s", sym, exc, exc_info=True
                    )
                    error = str(exc)
                    df = _make_empty_df()

                if error == "no_data":
                    state[sym] = {"status": "no_data", "updated_at": _now_iso()}
                    logger.info("run：%s 無資料", sym)
                    continue

                if error is not None:
                    failed_symbols.append(sym)
                    state[sym] = {
                        "status": "failed",
                        "error": error,
                        "updated_at": _now_iso(),
                    }
                    continue

                # 偵測截斷
                truncated = _check_silent_throttle(df, resolved_start, resolved_end, cfg)
                if truncated:
                    state[sym] = {"status": "truncated", "rows": len(df), "updated_at": _now_iso()}
                    logger.warning(
                        "run：%s 資料截斷（%d 筆），保留既有 parquet 不覆寫", sym, len(df)
                    )
                    continue  # 跳過寫入，保留既有磁碟檔案

                # 正常寫入
                try:
                    write_symbol(
                        sym,
                        df,
                        ohlcv_dir=resolved_ohlcv_dir,
                        tmp_dir=resolved_tmp_dir,
                    )
                    state[sym] = {"status": "ok", "rows": len(df), "last_date": str(df["date"].max()), "updated_at": _now_iso()}
                    logger.info("run：%s 成功（%d 筆）", sym, len(df))
                except Exception as write_exc:
                    logger.error(
                        "run：%s 寫入失敗：%s", sym, write_exc, exc_info=True
                    )
                    state[sym] = {
                        "status": "failed",
                        "error": str(write_exc),
                        "updated_at": _now_iso(),
                    }

        # 第二輪：單一 Ticker 回退重試失敗的 symbol
        for sym in failed_symbols:
            logger.info("run：%s 進行單一 Ticker 回退重試", sym)
            df, error = download_single(sym, resolved_start, resolved_end, cfg)
            if error is None and len(df) > 0:
                # 回退重試同樣偵測截斷，避免覆寫既有完整資料
                if _check_silent_throttle(df, resolved_start, resolved_end, cfg):
                    state[sym] = {"status": "truncated", "rows": len(df), "updated_at": _now_iso()}
                    logger.warning(
                        "run：%s 回退重試資料截斷（%d 筆），保留既有 parquet 不覆寫", sym, len(df)
                    )
                    continue
                try:
                    write_symbol(
                        sym,
                        df,
                        ohlcv_dir=resolved_ohlcv_dir,
                        tmp_dir=resolved_tmp_dir,
                    )
                    state[sym] = {
                        "status": "ok",
                        "rows": len(df),
                        "last_date": str(df["date"].max()),
                        "updated_at": _now_iso(),
                        "fallback": True,
                    }
                    logger.info("run：%s 回退重試成功（%d 筆）", sym, len(df))
                except Exception as write_exc:
                    logger.error(
                        "run：%s 回退重試寫入失敗：%s", sym, write_exc, exc_info=True
                    )
                    state[sym] = {
                        "status": "failed",
                        "error": str(write_exc),
                        "updated_at": _now_iso(),
                    }
            else:
                state[sym] = {
                    "status": "failed",
                    "error": error or "empty_after_retry",
                    "updated_at": _now_iso(),
                }
                logger.error("run：%s 回退重試仍失敗：%s", sym, error)

        # 批次完成後儲存 state（crash-resumable）
        save_state(state, state_path)

        # 批次間等待（最後一批不等待）
        if batch_idx < len(batches) - 1:
            logger.debug("run：批次間等待 %.1f 秒", cfg.batch_delay_sec)
            time.sleep(cfg.batch_delay_sec)

    logger.info(
        "run：完成。ok=%d, failed=%d, no_data=%d, truncated=%d",
        sum(1 for v in state.values() if isinstance(v, dict) and v.get("status") == "ok"),
        sum(1 for v in state.values() if isinstance(v, dict) and v.get("status") == "failed"),
        sum(1 for v in state.values() if isinstance(v, dict) and v.get("status") == "no_data"),
        sum(1 for v in state.values() if isinstance(v, dict) and v.get("status") == "truncated"),
    )

    return state


# ---------------------------------------------------------------------------
# incremental_update
# ---------------------------------------------------------------------------


def incremental_update(
    symbols: list[str],
    *,
    ohlcv_dir: Path | None = None,
    state_path: Path | None = None,
    tmp_dir: Path | None = None,
) -> dict[str, Any]:
    """僅追加新交易日，不重新下載既有資料。

    流程：
    1. 讀取各 symbol 的 max(date)（透過 lazy scan projection pushdown）。
    2. 以 max_date + 1 天作為起始日，今天為結束日。
    3. 下載新資料後，呼叫 merge_incremental 合併。

    Args:
        symbols: 要更新的 ticker symbol 清單。
        ohlcv_dir: OHLCV parquet 目錄；None 時使用 config.OHLCV_DIR。
        state_path: 狀態 JSON 路徑；None 時使用預設。
        tmp_dir: 原子寫入暫存目錄；None 時使用 config.TMP_DIR。

    Returns:
        更新後的 state dict。
    """
    cfg = DownloadConfig()
    resolved_ohlcv_dir = ohlcv_dir if ohlcv_dir is not None else config.OHLCV_DIR
    resolved_tmp_dir = tmp_dir if tmp_dir is not None else config.TMP_DIR
    today = date.today().isoformat()

    state = load_state(state_path)

    for sym in symbols:
        last = get_last_date(sym, ohlcv_dir=resolved_ohlcv_dir)

        if last is None:
            # 首次下載
            inc_start = cfg.history_start
            logger.info("incremental_update：%s 無既有資料，全量下載（start=%s）", sym, inc_start)
        else:
            inc_start = (last + timedelta(days=1)).isoformat()
            logger.info(
                "incremental_update：%s 既有最新日 %s，下載 %s 起的資料",
                sym,
                last,
                inc_start,
            )

        if inc_start > today:
            logger.info("incremental_update：%s 已是最新，無需更新", sym)
            continue

        df, error = download_single(sym, inc_start, today, cfg)

        if error is not None:
            state[sym] = {
                "status": "failed",
                "error": error,
                "updated_at": _now_iso(),
            }
            logger.error("incremental_update：%s 下載失敗：%s", sym, error)
            continue

        if len(df) == 0:
            logger.info("incremental_update：%s 無新資料", sym)
            continue

        try:
            merge_incremental(
                sym,
                df,
                ohlcv_dir=resolved_ohlcv_dir,
                tmp_dir=resolved_tmp_dir,
            )
            state[sym] = {
                "status": "ok",
                "rows_added": len(df),
                "last_date": str(get_last_date(sym, ohlcv_dir=resolved_ohlcv_dir) or df["date"].max()),
                "updated_at": _now_iso(),
            }
        except Exception as exc:
            logger.error(
                "incremental_update：%s merge_incremental 失敗：%s", sym, exc, exc_info=True
            )
            state[sym] = {
                "status": "failed",
                "error": str(exc),
                "updated_at": _now_iso(),
            }

    save_state(state, state_path)
    return state


# ---------------------------------------------------------------------------
# download_benchmarks
# ---------------------------------------------------------------------------


def download_benchmarks(
    *,
    benchmark_dir: Path | None = None,
    tmp_dir: Path | None = None,
    force: bool = False,
) -> dict[str, bool]:
    """下載 config.BENCHMARK_SYMBOLS 中定義的 benchmark 指數資料。

    Args:
        benchmark_dir: 儲存目錄；None 時使用 config.BENCHMARK_DIR。
        tmp_dir: 原子寫入暫存目錄；None 時使用 config.TMP_DIR。
        force: True 時強制重新下載，忽略既有檔案。

    Returns:
        {name: success} dict（name 為 BENCHMARK_SYMBOLS 的 key）。
    """
    cfg = DownloadConfig()
    resolved_benchmark_dir = benchmark_dir if benchmark_dir is not None else config.BENCHMARK_DIR
    resolved_tmp_dir = tmp_dir if tmp_dir is not None else config.TMP_DIR
    today = date.today().isoformat()

    resolved_benchmark_dir.mkdir(parents=True, exist_ok=True)
    resolved_tmp_dir.mkdir(parents=True, exist_ok=True)

    results: dict[str, bool] = {}

    for name, yf_symbol in BENCHMARK_SYMBOLS.items():
        filename = symbol_to_filename(name)
        target = resolved_benchmark_dir / f"{filename}.parquet"

        if not force and target.exists():
            logger.info("download_benchmarks：%s 已存在，跳過（force=False）", name)
            results[name] = True
            continue

        logger.info(
            "download_benchmarks：下載 %s（yf_symbol=%s）", name, yf_symbol
        )
        df, error = download_single(yf_symbol, cfg.history_start, today, cfg)

        if error is not None or len(df) == 0:
            logger.error(
                "download_benchmarks：%s 下載失敗（error=%s, rows=%d）",
                name,
                error,
                len(df),
            )
            results[name] = False
            continue

        try:
            write_symbol(
                name,
                df,
                ohlcv_dir=resolved_benchmark_dir,
                tmp_dir=resolved_tmp_dir,
            )
            results[name] = True
            logger.info("download_benchmarks：%s 完成（%d 筆）", name, len(df))
        except Exception as exc:
            logger.error(
                "download_benchmarks：%s 寫入失敗：%s", name, exc, exc_info=True
            )
            results[name] = False

    return results


# ---------------------------------------------------------------------------
# 內部工具函式
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    """回傳當前 UTC 時間的 ISO 格式字串（供 state 記錄用）。"""
    return datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# backfill_state_last_dates
# ---------------------------------------------------------------------------


def backfill_state_last_dates(
    state: dict[str, Any],
    ohlcv_dir: Path | None = None,
) -> int:
    """State 中缺少 last_date 的 ok 條目回填最新交易日期。

    舊版 state 只有 status 欄位，沒有 last_date。此函式掃描磁碟上的 parquet
    檔案，補齊缺少 last_date 的 ok 條目，使 cmd_status 能正確顯示最新日期。

    Args:
        state: 從 load_state() 取得的 state dict（原地修改）。
        ohlcv_dir: OHLCV parquet 目錄；None 時使用 config.OHLCV_DIR。

    Returns:
        已回填的條目數量。
    """
    resolved = ohlcv_dir if ohlcv_dir is not None else config.OHLCV_DIR
    updated = 0
    for sym, info in state.items():
        if isinstance(info, dict) and info.get("status") == "ok" and not info.get("last_date"):
            ld = get_last_date(sym, ohlcv_dir=resolved)
            if ld is not None:
                info["last_date"] = str(ld)
                updated += 1
    if updated:
        logger.info("backfill_state_last_dates：已回填 %d 筆 last_date", updated)
    return updated

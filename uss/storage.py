"""USS Parquet I/O 與原子寫入層。

所有 OHLCV parquet 的讀寫操作都透過此模組進行，確保：
1. 原子寫入語意：tmp → verify readable → os.replace()，target 永遠不處於中間狀態。
2. 單一 row group：每個 symbol 的 parquet 只有一個 row group，最佳化 predicate pushdown。
3. 增量合併：concat([existing, new_data]).unique("date", keep="last") — 新資料覆蓋重複日期。

規則：
- 所有路徑參數皆有預設值（來自 config），支援測試覆寫。
- 禁止裸 except；例外必須附帶上下文資訊後重新拋出。
- 不得在模組層級直接使用 config 中的可變路徑——透過函數參數傳入，支援 monkeypatch。
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import date
from pathlib import Path

import polars as pl

import uss.config as config

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# symbol_to_filename
# ---------------------------------------------------------------------------


def symbol_to_filename(symbol: str) -> str:
    """將 symbol 字串轉換成合法的檔案系統名稱。

    轉換規則：
    - '^' 移除（指數 symbol，例如 ^GSPC → GSPC）
    - '/' 替換為 '-'（雙類股，例如 BRK/B → BRK-B）
    - 防禦性檢查：拒絕 path traversal 字元（'..', '\\0', '\\'）

    Args:
        symbol: 原始 ticker symbol（例如 "^GSPC"、"BRK/B"、"AAPL"）。

    Returns:
        合法的檔案系統名稱字串。

    Raises:
        ValueError: symbol 含有不安全字元（path traversal 風險）。
    """
    if not symbol or "\0" in symbol or "\\" in symbol:
        raise ValueError(f"不安全的 symbol：{symbol!r}")
    result = symbol.replace("^", "").replace("/", "-")
    if ".." in result or not result:
        raise ValueError(f"不安全的 symbol（path traversal 風險）：{symbol!r}")
    return result


# ---------------------------------------------------------------------------
# atomic_write_parquet（內部核心，公開供測試）
# ---------------------------------------------------------------------------


def atomic_write_parquet(
    df: pl.DataFrame,
    target_path: Path,
    tmp_dir: Path,
    *,
    validate_schema: bool = False,
    **write_kwargs: object,
) -> None:
    """以原子語意將 DataFrame 寫入 parquet。

    流程：
    1. 在 tmp_dir 建立唯一暫存檔。
    2. 寫入資料至暫存檔。
    3. 驗證暫存檔可被讀取（確保寫入完整）。
    4. os.replace() 將暫存檔移至 target_path（POSIX 原子 rename）。

    失敗時：
    - 清理暫存檔（try/finally 保證）。
    - target_path 保持不變。
    - 重新拋出原始例外。

    Args:
        df: 待寫入的 DataFrame。
        target_path: 最終目標路徑。
        tmp_dir: 暫存目錄，必須與 target_path 在同一 filesystem。
        validate_schema: 若 True，寫入前驗證欄位名稱符合 OHLCV_COLUMNS。
        **write_kwargs: 傳遞給 df.write_parquet() 的額外參數。

    Raises:
        ValueError: validate_schema=True 且 schema 不符時。
        OSError: 檔案系統操作失敗時。
        Exception: write_parquet 拋出的任何例外。
    """
    if validate_schema:
        expected_cols = set(config.OHLCV_COLUMNS.keys())
        actual_cols = set(df.columns)
        if actual_cols != expected_cols:
            raise ValueError(
                f"Schema 不符 OHLCV_COLUMNS。"
                f"預期：{sorted(expected_cols)}，實際：{sorted(actual_cols)}"
            )
        # 同時驗證每個欄位的 dtype
        for col_name, expected_dtype in config.OHLCV_COLUMNS.items():
            actual_dtype = df.schema[col_name]
            if actual_dtype != expected_dtype:
                raise ValueError(
                    f"欄位 '{col_name}' 型別不符。"
                    f"預期：{expected_dtype}，實際：{actual_dtype}"
                )

    # 確保目標目錄存在
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    # 使用 UUID 避免同一目錄中多進程衝突
    tmp_path = tmp_dir / f"_{uuid.uuid4().hex}.tmp.parquet"

    try:
        # 步驟 1：寫入暫存檔
        df.write_parquet(tmp_path, **write_kwargs)

        # 步驟 2：驗證可讀（確保暫存檔完整，而非空檔或截斷）
        pl.read_parquet(tmp_path, n_rows=0)

        # 步驟 3：原子 rename（POSIX 保證：os.replace 是原子的）
        os.replace(tmp_path, target_path)

        logger.debug("原子寫入完成：%s → %s", tmp_path, target_path)

    except Exception:
        # 確保暫存檔不殘留，target 保持原狀
        if tmp_path.exists():
            try:
                tmp_path.unlink()
                logger.debug("已清理失敗的暫存檔：%s", tmp_path)
            except OSError as cleanup_err:
                logger.warning("清理暫存檔失敗：%s，原因：%s", tmp_path, cleanup_err)
        raise


# ---------------------------------------------------------------------------
# write_symbol
# ---------------------------------------------------------------------------


def write_symbol(
    symbol: str,
    df: pl.DataFrame,
    *,
    ohlcv_dir: Path | None = None,
    tmp_dir: Path | None = None,
) -> Path:
    """排序後以 zstd 壓縮寫入 symbol 的 OHLCV parquet。

    寫入規格：
    - 依 date 升冪排序（確保讀回順序一致）。
    - compression="zstd"，compression_level=3。
    - statistics=True（啟用 Polars predicate pushdown）。
    - row_group_size=len(df)（單一 row group，最佳化 symbol 層級掃描）。

    Args:
        symbol: ticker symbol（例如 "AAPL"、"^GSPC"）。
        df: 符合 OHLCV schema 的 DataFrame。
        ohlcv_dir: symbol parquet 存放目錄；None 時使用 config.OHLCV_DIR。
        tmp_dir: 原子寫入暫存目錄；None 時使用 config.TMP_DIR。

    Returns:
        實際寫入的 Path。
    """
    resolved_ohlcv_dir = ohlcv_dir if ohlcv_dir is not None else config.OHLCV_DIR
    resolved_tmp_dir = tmp_dir if tmp_dir is not None else config.TMP_DIR

    filename = symbol_to_filename(symbol)
    target_path = resolved_ohlcv_dir / f"{filename}.parquet"

    # 依日期排序後寫入
    sorted_df = df.sort("date")

    atomic_write_parquet(
        sorted_df,
        target_path,
        resolved_tmp_dir,
        validate_schema=True,  # 寫入前強制驗證欄位名稱與 dtype
        compression=config.PARQUET_COMPRESSION,
        compression_level=config.PARQUET_COMPRESSION_LEVEL,
        statistics=True,
        row_group_size=len(sorted_df),
    )

    logger.info("已寫入 %s（%d 筆）→ %s", symbol, len(sorted_df), target_path)
    return target_path


# ---------------------------------------------------------------------------
# read_symbol
# ---------------------------------------------------------------------------


def read_symbol(
    symbol: str,
    *,
    ohlcv_dir: Path | None = None,
) -> pl.DataFrame | None:
    """讀取 symbol 的 OHLCV parquet。

    Args:
        symbol: ticker symbol。
        ohlcv_dir: symbol parquet 存放目錄；None 時使用 config.OHLCV_DIR。

    Returns:
        讀取的 DataFrame，若檔案不存在則回傳 None。
    """
    resolved_ohlcv_dir = ohlcv_dir if ohlcv_dir is not None else config.OHLCV_DIR
    filename = symbol_to_filename(symbol)
    path = resolved_ohlcv_dir / f"{filename}.parquet"

    if not path.exists():
        return None

    try:
        return pl.read_parquet(path)
    except Exception as exc:
        logger.error("讀取 %s 失敗（路徑：%s）：%s", symbol, path, exc)
        raise


# ---------------------------------------------------------------------------
# get_last_date
# ---------------------------------------------------------------------------


def get_last_date(
    symbol: str,
    *,
    ohlcv_dir: Path | None = None,
) -> date | None:
    """透過 lazy scan 讀取 symbol 的最新交易日期（projection pushdown，僅讀 date 欄）。

    Args:
        symbol: ticker symbol。
        ohlcv_dir: symbol parquet 存放目錄；None 時使用 config.OHLCV_DIR。

    Returns:
        最大的 date 值（datetime.date），若檔案不存在則回傳 None。
    """
    resolved_ohlcv_dir = ohlcv_dir if ohlcv_dir is not None else config.OHLCV_DIR
    filename = symbol_to_filename(symbol)
    path = resolved_ohlcv_dir / f"{filename}.parquet"

    if not path.exists():
        return None

    try:
        # 利用 projection pushdown — 只讀 date 欄位的最大值
        result = (
            pl.scan_parquet(path)
            .select(pl.col("date").max())
            .collect()
        )
        value = result["date"][0]
        if value is None:
            return None
        # Polars Date 欄位讀回為 datetime.date（非 datetime.datetime）
        return value  # type: ignore[return-value]
    except Exception as exc:
        logger.error("讀取最新日期失敗（symbol=%s，路徑=%s）：%s", symbol, path, exc)
        raise


# ---------------------------------------------------------------------------
# list_symbols
# ---------------------------------------------------------------------------


def list_symbols(
    *,
    ohlcv_dir: Path | None = None,
) -> list[str]:
    """列舉 ohlcv 目錄中所有已下載的 symbol（從 .parquet 檔名推導）。

    Args:
        ohlcv_dir: symbol parquet 存放目錄；None 時使用 config.OHLCV_DIR。

    Returns:
        symbol 名稱 list（檔名去除 .parquet 後綴）。排序不保證。
    """
    resolved_ohlcv_dir = ohlcv_dir if ohlcv_dir is not None else config.OHLCV_DIR

    if not resolved_ohlcv_dir.exists():
        return []

    return [p.stem for p in resolved_ohlcv_dir.iterdir() if p.suffix == ".parquet"]


# ---------------------------------------------------------------------------
# merge_incremental
# ---------------------------------------------------------------------------


def merge_incremental(
    symbol: str,
    new_df: pl.DataFrame,
    *,
    ohlcv_dir: Path | None = None,
    tmp_dir: Path | None = None,
) -> pl.DataFrame:
    """將新資料增量合併至既有 parquet，重複日期以新資料覆蓋。

    合併語意：
    - concat([existing, new_data])：既有資料在前，新資料在後。
    - .unique("date", keep="last")：keep="last" 保留最後出現的列，即 new_data 的值。
    - .sort("date")：升冪排序後寫回磁碟。

    CRITICAL：concat 順序 [existing, new_data] 必須固定，
    否則 keep="last" 將保留舊資料而非新資料。

    Args:
        symbol: ticker symbol。
        new_df: 待合併的新 DataFrame。
        ohlcv_dir: symbol parquet 存放目錄；None 時使用 config.OHLCV_DIR。
        tmp_dir: 原子寫入暫存目錄；None 時使用 config.TMP_DIR。

    Returns:
        合併後的完整 DataFrame（已排序）。
    """
    existing = read_symbol(symbol, ohlcv_dir=ohlcv_dir)

    # 先對 new_df 去重（yfinance 可能回傳同日期多筆）
    new_df_clean = new_df.sort("date").unique("date", keep="last")

    if existing is not None:
        # [existing, new_data] — 新資料在後，keep="last" 才能讓新資料勝出
        merged = (
            pl.concat([existing, new_df_clean])
            .unique("date", keep="last")
            .sort("date")
        )
    else:
        # 首次寫入，直接排序
        merged = new_df_clean.sort("date")

    # 寫回磁碟
    write_symbol(symbol, merged, ohlcv_dir=ohlcv_dir, tmp_dir=tmp_dir)

    logger.info(
        "增量合併完成：%s，合併後 %d 筆（新增 %d 筆）",
        symbol,
        len(merged),
        len(new_df),
    )
    return merged

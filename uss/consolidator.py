"""USS 合併模組 — per-symbol parquet → 截面 snapshot。

功能：
- 掃描 ohlcv_dir 中所有 .parquet 檔案。
- 每個 symbol 附加 "symbol" 欄位（來自檔名 stem）。
- 依 (date, symbol) 排序，產生適合截面掃描的合併 snapshot。
- 超過 CONSOLIDATED_SINK_THRESHOLD 列使用 sink_parquet()（streaming 模式），否則 collect() + atomic_write_parquet()。

寫入規格（從 config.py 讀取，統一套用）：
    statistics=True, row_group_size=CONSOLIDATED_ROW_GROUP_SIZE, compression="zstd", compression_level=PARQUET_COMPRESSION_LEVEL
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

import polars as pl

import uss.config as config
from uss.storage import atomic_write_parquet

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 常數
# ---------------------------------------------------------------------------

# 閾值從 config 讀取（single source of truth）
_SINK_THRESHOLD: int = config.CONSOLIDATED_SINK_THRESHOLD
"""超過此列數時切換至 sink_parquet()（streaming 模式）。閾值定義於 config.CONSOLIDATED_SINK_THRESHOLD。"""

_WRITE_KWARGS: dict[str, object] = {
    "statistics": True,
    "row_group_size": config.CONSOLIDATED_ROW_GROUP_SIZE,
    "compression": config.PARQUET_COMPRESSION,
    "compression_level": config.PARQUET_COMPRESSION_LEVEL,
}
"""合併 snapshot 的統一寫入參數。"""

# 合併後 schema 欄位順序（截面存取的標準順序）
_CONSOLIDATED_COLUMNS: list[str] = [
    "date",
    "symbol",
    "open",
    "high",
    "low",
    "close",
    "volume",
]

# 空 DataFrame 的 schema（ohlcv_dir 沒有任何 parquet 時回傳）
_EMPTY_SCHEMA: dict[str, pl.DataType] = {
    "date": pl.Date,
    "symbol": pl.Utf8,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Int64,
}


# ---------------------------------------------------------------------------
# build_consolidated
# ---------------------------------------------------------------------------


def build_consolidated(
    *,
    ohlcv_dir: Path | None = None,
    output_path: Path | None = None,
    tmp_dir: Path | None = None,
    state_path: Path | None = None,  # 預留給未來增量狀態追蹤，目前未使用
) -> pl.DataFrame:
    """將 ohlcv_dir 內所有 per-symbol parquet 合併成單一截面 snapshot。

    流程：
    1. Glob 所有 .parquet 檔案。
    2. 每個檔案以 pl.scan_parquet() 建立 LazyFrame，附加 symbol 欄（檔名 stem）。
    3. pl.concat(lazy_frames).sort(["date", "symbol"])。
    4. 若預估總列數 > 50M：使用 sink_parquet()，然後讀回回傳。
    5. 否則：collect() + atomic_write_parquet()。

    Args:
        ohlcv_dir: per-symbol parquet 目錄；None 時使用 config.OHLCV_DIR。
        output_path: 合併 snapshot 輸出路徑；None 時使用
            config.CONSOLIDATED_DIR / "consolidated.parquet"。
        tmp_dir: atomic_write_parquet 的暫存目錄；None 時使用 config.TMP_DIR。
        state_path: 預留參數（增量狀態 JSON 路徑），目前未使用。

    Returns:
        合併後的 DataFrame（若使用 sink_parquet 則從磁碟讀回）。
        若 ohlcv_dir 中無任何 parquet 檔案，回傳空 DataFrame（含正確 schema）。

    Raises:
        OSError: 目錄或檔案系統操作失敗時。
    """
    resolved_ohlcv_dir = ohlcv_dir if ohlcv_dir is not None else config.OHLCV_DIR
    resolved_output_path = (
        output_path
        if output_path is not None
        else config.CONSOLIDATED_DIR / "consolidated.parquet"
    )
    resolved_tmp_dir = tmp_dir if tmp_dir is not None else config.TMP_DIR

    # 步驟 1：收集所有 .parquet 檔案路徑
    parquet_files = sorted(resolved_ohlcv_dir.glob("*.parquet"))

    if not parquet_files:
        logger.info("ohlcv_dir 中無任何 parquet 檔案。路徑：%s", resolved_ohlcv_dir)
        # 若已存在舊的 consolidated snapshot，必須刪除避免下游讀到過時資料
        if resolved_output_path.exists():
            resolved_output_path.unlink()
            logger.warning("已刪除過時的 consolidated snapshot：%s", resolved_output_path)
        return pl.DataFrame(schema=_EMPTY_SCHEMA)

    logger.info("發現 %d 個 symbol parquet，開始合併。", len(parquet_files))

    # 步驟 2：每個檔案建立帶有 symbol 欄的 LazyFrame
    lazy_frames: list[pl.LazyFrame] = [
        pl.scan_parquet(path).with_columns(pl.lit(path.stem).alias("symbol"))
        for path in parquet_files
    ]

    # 步驟 3：concat + 排序，選取標準欄位順序
    combined: pl.LazyFrame = (
        pl.concat(lazy_frames)
        .select(_CONSOLIDATED_COLUMNS)
        .sort(["date", "symbol"])
    )

    # 步驟 4：依列數決定寫入策略
    # 先計算估計列數（scan 計數，成本低）
    estimated_rows: int = combined.select(pl.len()).collect().item()

    if estimated_rows > _SINK_THRESHOLD:
        # 大資料集：使用 streaming sink_parquet，避免 OOM
        # 寫入 tmp 再 atomic rename，確保中斷不會留下 corrupt file
        import uuid
        logger.info("列數 %d > %d（閾值），使用 sink_parquet()。", estimated_rows, _SINK_THRESHOLD)
        resolved_output_path.parent.mkdir(parents=True, exist_ok=True)
        resolved_tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_sink = resolved_tmp_dir / f"_{uuid.uuid4().hex}.consolidated.tmp.parquet"
        try:
            combined.sink_parquet(
                tmp_sink,
                **_WRITE_KWARGS,  # type: ignore[arg-type]
            )
            os.replace(tmp_sink, resolved_output_path)
        except Exception:
            if tmp_sink.exists():
                tmp_sink.unlink(missing_ok=True)
            raise
        result = pl.read_parquet(resolved_output_path)
    else:
        # 一般規模：collect() + atomic_write_parquet（tmp → os.replace）
        logger.info("列數 %d，使用 collect() + atomic_write_parquet()。", estimated_rows)
        result = combined.collect()
        atomic_write_parquet(
            result,
            resolved_output_path,
            resolved_tmp_dir,
            **_WRITE_KWARGS,
        )

    logger.info(
        "合併完成：%d 個 symbol，%d 列 → %s",
        len(parquet_files),
        len(result),
        resolved_output_path,
    )
    return result


# ---------------------------------------------------------------------------
# load_consolidated
# ---------------------------------------------------------------------------


def load_consolidated(path: Path | None = None) -> pl.LazyFrame:
    """回傳 consolidated.parquet 的 LazyFrame（惰性，支援 predicate pushdown）。

    Args:
        path: consolidated snapshot 路徑；None 時使用
            config.CONSOLIDATED_DIR / "consolidated.parquet"。

    Returns:
        pl.LazyFrame — 供下游篩選、選欄後再 collect()。

    Raises:
        FileNotFoundError: 若 snapshot 檔案不存在。
    """
    resolved_path = (
        path
        if path is not None
        else config.CONSOLIDATED_DIR / "consolidated.parquet"
    )

    if not resolved_path.exists():
        raise FileNotFoundError(
            f"consolidated snapshot 不存在，請先執行 build_consolidated()。路徑：{resolved_path}"
        )

    logger.debug("載入 consolidated snapshot（lazy）：%s", resolved_path)
    return pl.scan_parquet(resolved_path)

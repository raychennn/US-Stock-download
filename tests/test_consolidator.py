"""consolidator.py 測試套件。

覆蓋範圍：
- build_consolidated：多 symbol 合併、欄位順序、symbol 欄、statistics 啟用、列數加總、空目錄。
- load_consolidated：回傳 LazyFrame、檔案不存在時拋出 FileNotFoundError。
"""
from __future__ import annotations

import datetime
from pathlib import Path

import polars as pl
import pytest

from uss.consolidator import build_consolidated, load_consolidated
from uss.storage import write_symbol


# ---------------------------------------------------------------------------
# 輔助函數
# ---------------------------------------------------------------------------


def _make_symbol_df(sample_ohlcv: pl.DataFrame, price_offset: float = 0.0) -> pl.DataFrame:
    """從 sample_ohlcv 衍生出略微不同的資料（便於區別多 symbol 內容）。"""
    if price_offset == 0.0:
        return sample_ohlcv
    return sample_ohlcv.with_columns(
        (pl.col("open") + price_offset).alias("open"),
        (pl.col("close") + price_offset).alias("close"),
    )


# ---------------------------------------------------------------------------
# TestBuildConsolidated
# ---------------------------------------------------------------------------


class TestBuildConsolidated:
    """build_consolidated() 的功能測試。"""

    def test_consolidates_multiple_symbols(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """三個 symbol 各 5 筆，合併後應得 15 列。"""
        ohlcv_dir = tmp_data_dir / "ohlcv"
        consolidated_dir = tmp_data_dir / "consolidated"
        tmp_dir = tmp_data_dir / "tmp"
        output_path = consolidated_dir / "consolidated.parquet"

        for sym in ("AAPL", "MSFT", "GOOG"):
            write_symbol(
                sym,
                _make_symbol_df(sample_ohlcv, price_offset={"AAPL": 0.0, "MSFT": 10.0, "GOOG": 20.0}[sym]),
                ohlcv_dir=ohlcv_dir,
                tmp_dir=tmp_dir,
            )

        result = build_consolidated(
            ohlcv_dir=ohlcv_dir,
            output_path=output_path,
            tmp_dir=tmp_dir,
        )

        assert len(result) == 15  # 3 symbols × 5 rows
        assert result["symbol"].n_unique() == 3

    def test_sorted_by_date_then_symbol(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """合併後的 date 欄必須嚴格遞增（允許重複日期跨 symbol）；
        同一 date 下 symbol 依字母排序。"""
        ohlcv_dir = tmp_data_dir / "ohlcv"
        consolidated_dir = tmp_data_dir / "consolidated"
        tmp_dir = tmp_data_dir / "tmp"
        output_path = consolidated_dir / "consolidated.parquet"

        write_symbol("AAPL", sample_ohlcv, ohlcv_dir=ohlcv_dir, tmp_dir=tmp_dir)
        write_symbol("MSFT", sample_ohlcv, ohlcv_dir=ohlcv_dir, tmp_dir=tmp_dir)

        result = build_consolidated(
            ohlcv_dir=ohlcv_dir,
            output_path=output_path,
            tmp_dir=tmp_dir,
        )

        dates = result["date"].to_list()
        # date 欄整體必須非遞減
        assert dates == sorted(dates), "date 欄非遞增排序"

        # 同一 date 下 symbol 必須字母序（AAPL < MSFT）
        same_date_rows = result.filter(pl.col("date") == datetime.date(2024, 1, 2))
        assert same_date_rows["symbol"].to_list() == ["AAPL", "MSFT"]

    def test_symbol_column_added(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """合併結果必須包含 'symbol' 欄位，且其值對應 parquet 的檔名 stem。"""
        ohlcv_dir = tmp_data_dir / "ohlcv"
        consolidated_dir = tmp_data_dir / "consolidated"
        tmp_dir = tmp_data_dir / "tmp"
        output_path = consolidated_dir / "consolidated.parquet"

        write_symbol("NVDA", sample_ohlcv, ohlcv_dir=ohlcv_dir, tmp_dir=tmp_dir)

        result = build_consolidated(
            ohlcv_dir=ohlcv_dir,
            output_path=output_path,
            tmp_dir=tmp_dir,
        )

        assert "symbol" in result.columns
        assert result["symbol"].unique().to_list() == ["NVDA"]

    def test_statistics_enabled(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """寫入時 statistics=True，predicate pushdown 應可正確篩選特定日期。"""
        ohlcv_dir = tmp_data_dir / "ohlcv"
        consolidated_dir = tmp_data_dir / "consolidated"
        tmp_dir = tmp_data_dir / "tmp"
        output_path = consolidated_dir / "consolidated.parquet"

        write_symbol("AAPL", sample_ohlcv, ohlcv_dir=ohlcv_dir, tmp_dir=tmp_dir)

        build_consolidated(
            ohlcv_dir=ohlcv_dir,
            output_path=output_path,
            tmp_dir=tmp_dir,
        )

        # 利用 predicate pushdown 篩選，確認 statistics 使功能可用
        target_date = datetime.date(2024, 1, 3)
        filtered = (
            pl.scan_parquet(output_path)
            .filter(pl.col("date") == target_date)
            .collect()
        )
        assert len(filtered) == 1
        assert filtered["date"][0] == target_date

    def test_total_rows_equals_sum(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """3 個 symbol × 5 列 = 15 列（精確驗證列數加總）。"""
        ohlcv_dir = tmp_data_dir / "ohlcv"
        consolidated_dir = tmp_data_dir / "consolidated"
        tmp_dir = tmp_data_dir / "tmp"
        output_path = consolidated_dir / "consolidated.parquet"

        symbols = ["AMD", "TSM", "INTC"]
        for sym in symbols:
            write_symbol(sym, sample_ohlcv, ohlcv_dir=ohlcv_dir, tmp_dir=tmp_dir)

        result = build_consolidated(
            ohlcv_dir=ohlcv_dir,
            output_path=output_path,
            tmp_dir=tmp_dir,
        )

        expected_rows = len(symbols) * len(sample_ohlcv)  # 3 × 5 = 15
        assert len(result) == expected_rows

    def test_empty_dir_returns_empty(self, tmp_data_dir: Path) -> None:
        """ohlcv_dir 中無任何 parquet 時，應回傳帶有正確 schema 的空 DataFrame。"""
        ohlcv_dir = tmp_data_dir / "ohlcv"
        consolidated_dir = tmp_data_dir / "consolidated"
        tmp_dir = tmp_data_dir / "tmp"
        output_path = consolidated_dir / "consolidated.parquet"

        result = build_consolidated(
            ohlcv_dir=ohlcv_dir,
            output_path=output_path,
            tmp_dir=tmp_dir,
        )

        assert isinstance(result, pl.DataFrame)
        assert len(result) == 0
        # 驗證 schema 欄位完整
        expected_cols = {"date", "symbol", "open", "high", "low", "close", "volume"}
        assert expected_cols.issubset(set(result.columns))

    def test_empty_dir_removes_stale_snapshot(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """ohlcv_dir 變空時，既有 consolidated snapshot 必須被刪除（Bug 2 regression）。"""
        ohlcv_dir = tmp_data_dir / "ohlcv"
        tmp_dir = tmp_data_dir / "tmp"
        out_path = tmp_data_dir / "consolidated" / "consolidated.parquet"

        # 步驟 1：有資料時建立 consolidated snapshot
        write_symbol("AAPL", sample_ohlcv, ohlcv_dir=ohlcv_dir, tmp_dir=tmp_dir)
        build_consolidated(ohlcv_dir=ohlcv_dir, output_path=out_path, tmp_dir=tmp_dir)
        assert out_path.exists(), "前置條件：consolidated snapshot 應存在"

        # 步驟 2：清空 ohlcv 目錄
        for f in ohlcv_dir.glob("*.parquet"):
            f.unlink()

        # 步驟 3：重建 — 過時 snapshot 必須被刪除
        build_consolidated(ohlcv_dir=ohlcv_dir, output_path=out_path, tmp_dir=tmp_dir)
        assert not out_path.exists(), "過時的 consolidated.parquet 未被刪除"


# ---------------------------------------------------------------------------
# TestLoadConsolidated
# ---------------------------------------------------------------------------


class TestLoadConsolidated:
    """load_consolidated() 的功能測試。"""

    def test_returns_lazy_frame(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """build_consolidated() 後呼叫 load_consolidated()，應回傳 pl.LazyFrame。"""
        ohlcv_dir = tmp_data_dir / "ohlcv"
        consolidated_dir = tmp_data_dir / "consolidated"
        tmp_dir = tmp_data_dir / "tmp"
        output_path = consolidated_dir / "consolidated.parquet"

        write_symbol("AAPL", sample_ohlcv, ohlcv_dir=ohlcv_dir, tmp_dir=tmp_dir)
        build_consolidated(
            ohlcv_dir=ohlcv_dir,
            output_path=output_path,
            tmp_dir=tmp_dir,
        )

        lazy = load_consolidated(path=output_path)

        assert isinstance(lazy, pl.LazyFrame)
        # 確認 collect 可正常執行
        df = lazy.collect()
        assert len(df) == len(sample_ohlcv)

    def test_raises_on_missing(self, tmp_data_dir: Path) -> None:
        """若 consolidated snapshot 不存在，應拋出 FileNotFoundError。"""
        missing_path = tmp_data_dir / "consolidated" / "does_not_exist.parquet"

        with pytest.raises(FileNotFoundError, match="consolidated snapshot 不存在"):
            load_consolidated(path=missing_path)

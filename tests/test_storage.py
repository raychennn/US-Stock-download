"""uss.storage 模組測試套件

測試策略：
- 所有測試透過 tmp_data_dir fixture 使用隔離的臨時目錄，不碰真實資料。
- 所有可注入路徑的函數都透過 ohlcv_dir / tmp_dir 參數覆寫，確保冪等。
- 先寫測試（TDD）：RED → GREEN → IMPROVE。
"""
from __future__ import annotations

import datetime
import os
from datetime import date
from pathlib import Path

import polars as pl
import pytest

from uss.storage import (
    atomic_write_parquet,
    get_last_date,
    list_symbols,
    merge_incremental,
    read_symbol,
    symbol_to_filename,
    write_symbol,
)


# ---------------------------------------------------------------------------
# TestSymbolToFilename
# ---------------------------------------------------------------------------


class TestSymbolToFilename:
    """symbol_to_filename：symbol 字串轉換成合法檔名。"""

    def test_normal_unchanged(self) -> None:
        """一般 symbol 不應被修改。"""
        assert symbol_to_filename("AAPL") == "AAPL"

    def test_caret_removed(self) -> None:
        """'^' 前綴（指數 symbol）應被移除。"""
        assert symbol_to_filename("^GSPC") == "GSPC"

    def test_slash_to_dash(self) -> None:
        """'/' 應替換為 '-'（BRK/B → BRK-B）。"""
        assert symbol_to_filename("BRK/B") == "BRK-B"

    def test_combined_transforms(self) -> None:
        """多個需要轉換的字元應全部處理。"""
        # 理論上不太可能同時出現，但確保各轉換不互相干擾
        assert symbol_to_filename("^BRK/B") == "BRK-B"

    def test_msft_unchanged(self) -> None:
        """MSFT 等標準 symbol 應原封不動。"""
        assert symbol_to_filename("MSFT") == "MSFT"


# ---------------------------------------------------------------------------
# TestAtomicWrite
# ---------------------------------------------------------------------------


class TestAtomicWrite:
    """atomic_write_parquet：確保原子寫入語意。"""

    def test_writes_file_successfully(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """正常情況下，目標檔案應成功建立。"""
        target = tmp_data_dir / "ohlcv" / "AAPL.parquet"
        tmp_dir = tmp_data_dir / "tmp"
        atomic_write_parquet(sample_ohlcv, target, tmp_dir)
        assert target.exists()

    def test_no_orphan_tmp_on_success(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """寫入成功後，tmp 目錄不應殘留暫存檔。"""
        target = tmp_data_dir / "ohlcv" / "AAPL.parquet"
        tmp_dir = tmp_data_dir / "tmp"
        atomic_write_parquet(sample_ohlcv, target, tmp_dir)
        # tmp 目錄應為空
        remaining = list(tmp_dir.iterdir())
        assert remaining == [], f"tmp 目錄殘留檔案：{remaining}"

    def test_target_unchanged_on_write_failure(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """寫入失敗時，原目標檔案內容應保持不變。"""
        target = tmp_data_dir / "ohlcv" / "AAPL.parquet"
        tmp_dir = tmp_data_dir / "tmp"

        # 先寫入一個合法檔案
        atomic_write_parquet(sample_ohlcv, target, tmp_dir)
        original_mtime = target.stat().st_mtime
        original_size = target.stat().st_size

        # 嘗試以無效 DataFrame（空 schema 不符）觸發失敗，確認原檔未被更動
        # 用 monkeypatch 模擬寫入中途拋例外
        bad_df = pl.DataFrame({"wrong_column": [1, 2, 3]})

        import unittest.mock as mock

        original_write = pl.DataFrame.write_parquet

        def failing_write(*args: object, **kwargs: object) -> None:
            raise OSError("模擬寫入失敗")

        with mock.patch.object(pl.DataFrame, "write_parquet", failing_write):
            with pytest.raises(OSError):
                atomic_write_parquet(bad_df, target, tmp_dir)

        # 目標檔案應未被更動
        assert target.stat().st_mtime == original_mtime
        assert target.stat().st_size == original_size

        # tmp 目錄應已清理
        remaining = list(tmp_dir.iterdir())
        assert remaining == [], f"tmp 目錄殘留檔案：{remaining}"

    def test_file_is_readable_after_write(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """寫入的 parquet 檔案應可被 Polars 讀取。"""
        target = tmp_data_dir / "ohlcv" / "AAPL.parquet"
        tmp_dir = tmp_data_dir / "tmp"
        atomic_write_parquet(sample_ohlcv, target, tmp_dir)
        result = pl.read_parquet(target)
        assert len(result) == len(sample_ohlcv)


# ---------------------------------------------------------------------------
# TestWriteSymbol / read_symbol
# ---------------------------------------------------------------------------


class TestWriteSymbol:
    """write_symbol 與 read_symbol：symbol 層級的讀寫往返測試。"""

    def test_write_and_read_roundtrip(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """寫入後讀回，資料列數應一致。"""
        write_symbol(
            "AAPL",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        result = read_symbol("AAPL", ohlcv_dir=tmp_data_dir / "ohlcv")
        assert result is not None
        assert len(result) == len(sample_ohlcv)

    def test_read_nonexistent_returns_none(self, tmp_data_dir: Path) -> None:
        """不存在的 symbol 應回傳 None，不拋例外。"""
        result = read_symbol("NONEXISTENT", ohlcv_dir=tmp_data_dir / "ohlcv")
        assert result is None

    def test_file_is_sorted_by_date(self, tmp_data_dir: Path) -> None:
        """即使輸入為亂序，寫入後讀回應依日期升冪排序。"""
        # 建立亂序資料
        unsorted_df = pl.DataFrame(
            {
                "date": [
                    datetime.date(2024, 1, 5),
                    datetime.date(2024, 1, 2),
                    datetime.date(2024, 1, 8),
                    datetime.date(2024, 1, 3),
                    datetime.date(2024, 1, 4),
                ],
                "open": [181.5, 185.0, 183.0, 184.5, 182.0],
                "high": [183.0, 187.0, 185.5, 186.0, 184.0],
                "low": [180.0, 184.0, 182.0, 183.0, 181.0],
                "close": [182.5, 186.5, 185.0, 185.5, 183.5],
                "volume": [47_000_000, 55_000_000, 51_000_000, 52_000_000, 48_000_000],
            },
            schema={
                "date": pl.Date,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "volume": pl.Int64,
            },
        )
        write_symbol(
            "TSLA",
            unsorted_df,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        result = read_symbol("TSLA", ohlcv_dir=tmp_data_dir / "ohlcv")
        assert result is not None
        dates = result["date"].to_list()
        assert dates == sorted(dates), "讀回的日期應為升冪排序"

    def test_statistics_enabled(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """寫入時 statistics=True，lazy scan 應可利用統計資訊進行 predicate pushdown。"""
        write_symbol(
            "AAPL",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        path = tmp_data_dir / "ohlcv" / "AAPL.parquet"
        # 用 lazy scan + filter 測試 predicate pushdown 不拋例外
        result = (
            pl.scan_parquet(path)
            .filter(pl.col("date") >= datetime.date(2024, 1, 3))
            .collect()
        )
        # 2024-01-03 之後應有 4 筆
        assert len(result) == 4

    def test_write_returns_path(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """write_symbol 應回傳實際寫入的 Path。"""
        path = write_symbol(
            "AAPL",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        assert isinstance(path, Path)
        assert path.exists()

    def test_caret_symbol_filename(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """'^GSPC' 應被存為 'GSPC.parquet'（caret 移除）。"""
        write_symbol(
            "^GSPC",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        assert (tmp_data_dir / "ohlcv" / "GSPC.parquet").exists()


# ---------------------------------------------------------------------------
# TestListSymbols
# ---------------------------------------------------------------------------


class TestListSymbols:
    """list_symbols：從 parquet 檔名列舉所有已下載 symbol。"""

    def test_lists_from_parquet_files(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """寫入 3 個 symbol 後，list_symbols 應回傳所有 3 個。"""
        for sym in ["AAPL", "MSFT", "TSLA"]:
            write_symbol(
                sym,
                sample_ohlcv,
                ohlcv_dir=tmp_data_dir / "ohlcv",
                tmp_dir=tmp_data_dir / "tmp",
            )
        symbols = list_symbols(ohlcv_dir=tmp_data_dir / "ohlcv")
        assert sorted(symbols) == ["AAPL", "MSFT", "TSLA"]

    def test_empty_dir_returns_empty_list(self, tmp_data_dir: Path) -> None:
        """空目錄應回傳空 list，不拋例外。"""
        symbols = list_symbols(ohlcv_dir=tmp_data_dir / "ohlcv")
        assert symbols == []

    def test_ignores_non_parquet_files(self, tmp_data_dir: Path) -> None:
        """目錄中的非 .parquet 檔案不應列入結果。"""
        # 建立一個非 parquet 檔
        (tmp_data_dir / "ohlcv" / "README.txt").write_text("ignore me")
        symbols = list_symbols(ohlcv_dir=tmp_data_dir / "ohlcv")
        assert symbols == []


# ---------------------------------------------------------------------------
# TestGetLastDate
# ---------------------------------------------------------------------------


class TestGetLastDate:
    """get_last_date：透過 lazy scan 讀取 symbol 的最新日期。"""

    def test_returns_max_date(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """應回傳 DataFrame 中最大的 date 值。"""
        write_symbol(
            "AAPL",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        last = get_last_date("AAPL", ohlcv_dir=tmp_data_dir / "ohlcv")
        assert last == datetime.date(2024, 1, 8)

    def test_returns_none_for_missing(self, tmp_data_dir: Path) -> None:
        """不存在的 symbol 應回傳 None。"""
        last = get_last_date("NONEXISTENT", ohlcv_dir=tmp_data_dir / "ohlcv")
        assert last is None

    def test_returns_date_type(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """回傳值應為 datetime.date，而非 datetime.datetime 或字串。"""
        write_symbol(
            "AAPL",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        last = get_last_date("AAPL", ohlcv_dir=tmp_data_dir / "ohlcv")
        assert isinstance(last, datetime.date)
        assert not isinstance(last, datetime.datetime)


# ---------------------------------------------------------------------------
# TestMergeIncremental
# ---------------------------------------------------------------------------


class TestMergeIncremental:
    """merge_incremental：增量合併，新資料覆蓋重複日期。"""

    def test_appends_new_rows(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """新增不重疊的新日期，合併後筆數應為兩者之和。"""
        # 先寫入 5 筆（2024-01-02 ~ 2024-01-08）
        write_symbol(
            "AAPL",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        # 新增 3 筆新資料（2024-01-09 ~ 2024-01-11）
        new_df = pl.DataFrame(
            {
                "date": [
                    datetime.date(2024, 1, 9),
                    datetime.date(2024, 1, 10),
                    datetime.date(2024, 1, 11),
                ],
                "open": [186.0, 187.0, 188.0],
                "high": [188.0, 189.0, 190.0],
                "low": [185.0, 186.0, 187.0],
                "close": [187.5, 188.5, 189.5],
                "volume": [53_000_000, 54_000_000, 55_000_000],
            },
            schema={
                "date": pl.Date,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "volume": pl.Int64,
            },
        )
        merged = merge_incremental(
            "AAPL",
            new_df,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        assert len(merged) == 8  # 5 筆既有 + 3 筆新增

    def test_deduplicates_overlapping_dates(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """重疊日期以新資料覆蓋：new_data 的值應勝出。"""
        # 先寫入原始資料（close=186.5 on 2024-01-02）
        write_symbol(
            "AAPL",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        # 新資料覆蓋 2024-01-02（close 改為 999.0）並新增 2024-01-09
        overlap_df = pl.DataFrame(
            {
                "date": [
                    datetime.date(2024, 1, 2),   # 重疊，新值應獲勝
                    datetime.date(2024, 1, 9),   # 新日期
                ],
                "open": [200.0, 190.0],
                "high": [210.0, 195.0],
                "low": [195.0, 188.0],
                "close": [999.0, 192.0],
                "volume": [60_000_000, 56_000_000],
            },
            schema={
                "date": pl.Date,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "volume": pl.Int64,
            },
        )
        merged = merge_incremental(
            "AAPL",
            overlap_df,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        # 應為 5 + 2 - 1（重疊去重）= 6 筆
        assert len(merged) == 6

        # 2024-01-02 的 close 應為新值 999.0
        row = merged.filter(pl.col("date") == datetime.date(2024, 1, 2))
        assert row["close"][0] == pytest.approx(999.0)

    def test_result_sorted_by_date(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """合併結果應依日期升冪排序。"""
        write_symbol(
            "AAPL",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        new_df = pl.DataFrame(
            {
                "date": [datetime.date(2024, 1, 9)],
                "open": [186.0],
                "high": [188.0],
                "low": [185.0],
                "close": [187.5],
                "volume": [53_000_000],
            },
            schema={
                "date": pl.Date,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "volume": pl.Int64,
            },
        )
        merged = merge_incremental(
            "AAPL",
            new_df,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        dates = merged["date"].to_list()
        assert dates == sorted(dates), "合併結果應為升冪排序"

    def test_merge_writes_back_to_disk(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """merge_incremental 完成後，磁碟上的檔案應已更新。"""
        write_symbol(
            "AAPL",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        new_df = pl.DataFrame(
            {
                "date": [datetime.date(2024, 1, 9)],
                "open": [186.0],
                "high": [188.0],
                "low": [185.0],
                "close": [187.5],
                "volume": [53_000_000],
            },
            schema={
                "date": pl.Date,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "volume": pl.Int64,
            },
        )
        merge_incremental(
            "AAPL",
            new_df,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        # 磁碟上讀回應有 6 筆
        on_disk = read_symbol("AAPL", ohlcv_dir=tmp_data_dir / "ohlcv")
        assert on_disk is not None
        assert len(on_disk) == 6

    def test_merge_no_existing_file(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """若不存在既有檔案，merge_incremental 應直接寫入新資料。"""
        merged = merge_incremental(
            "NEWSTOCK",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        assert len(merged) == len(sample_ohlcv)
        # 確認已寫回磁碟
        on_disk = read_symbol("NEWSTOCK", ohlcv_dir=tmp_data_dir / "ohlcv")
        assert on_disk is not None
        assert len(on_disk) == len(sample_ohlcv)


# ---------------------------------------------------------------------------
# TestSchemaValidation  (Bug 3 regression)
# ---------------------------------------------------------------------------


class TestSchemaValidation:
    """write_symbol 的 Schema 驗證（欄位名稱 + dtype）— Bug 3 regression。"""

    def test_write_symbol_rejects_wrong_columns(self, tmp_data_dir: Path) -> None:
        """欄位名稱不符 OHLCV_COLUMNS 時，write_symbol 必須拋出 ValueError。"""
        bad_df = pl.DataFrame({"date": [date(2024, 1, 2)], "wrong_col": [1.0]})
        with pytest.raises(ValueError, match="Schema 不符"):
            write_symbol(
                "BAD",
                bad_df,
                ohlcv_dir=tmp_data_dir / "ohlcv",
                tmp_dir=tmp_data_dir / "tmp",
            )

    def test_write_symbol_rejects_wrong_dtype(self, tmp_data_dir: Path) -> None:
        """dtype 不符 OHLCV_COLUMNS 時，write_symbol 必須拋出 ValueError。"""
        # date 欄位為 String，不是 Date
        bad_df = pl.DataFrame(
            {
                "date": ["2024-01-02"],  # String，應為 Date
                "open": [1.0],
                "high": [2.0],
                "low": [0.5],
                "close": [1.5],
                "volume": [100],
            },
            schema={
                "date": pl.Utf8,       # 故意錯誤
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "volume": pl.Int64,
            },
        )
        with pytest.raises(ValueError, match="型別不符"):
            write_symbol(
                "BAD",
                bad_df,
                ohlcv_dir=tmp_data_dir / "ohlcv",
                tmp_dir=tmp_data_dir / "tmp",
            )

    def test_write_symbol_accepts_correct_schema(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """schema 正確時，write_symbol 必須成功寫入且讀回資料一致。"""
        write_symbol(
            "GOOD",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        result = read_symbol("GOOD", ohlcv_dir=tmp_data_dir / "ohlcv")
        assert result is not None
        assert len(result) == 5

    def test_atomic_write_validates_schema_when_flag_set(
        self, tmp_data_dir: Path
    ) -> None:
        """atomic_write_parquet validate_schema=True 時，欄位錯誤應拋 ValueError 且不寫入目標。"""
        from uss.storage import atomic_write_parquet

        target = tmp_data_dir / "ohlcv" / "BAD.parquet"
        bad_df = pl.DataFrame({"x": [1, 2, 3]})
        with pytest.raises(ValueError, match="Schema 不符"):
            atomic_write_parquet(
                bad_df,
                target,
                tmp_data_dir / "tmp",
                validate_schema=True,
            )
        # 驗證：目標檔案不應存在（寫入前就被 schema 檢查攔截）
        assert not target.exists()

    def test_atomic_write_dtype_error_does_not_write(
        self, tmp_data_dir: Path
    ) -> None:
        """dtype 不符時，atomic_write_parquet 同樣應攔截且不寫入目標。"""
        from uss.storage import atomic_write_parquet

        target = tmp_data_dir / "ohlcv" / "DTYPE_BAD.parquet"
        bad_df = pl.DataFrame(
            {
                "date": ["2024-01-02"],
                "open": [1.0],
                "high": [2.0],
                "low": [0.5],
                "close": [1.5],
                "volume": [100],
            },
            schema={
                "date": pl.Utf8,  # 故意錯誤
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "volume": pl.Int64,
            },
        )
        with pytest.raises(ValueError, match="型別不符"):
            atomic_write_parquet(
                bad_df,
                target,
                tmp_data_dir / "tmp",
                validate_schema=True,
            )
        assert not target.exists()

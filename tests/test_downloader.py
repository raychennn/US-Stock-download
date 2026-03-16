"""uss.downloader 模組測試套件

測試策略：
- 所有測試透過 mock 阻止真實 HTTP 請求（純單元測試）。
- 路徑注入：所有函數的路徑參數均透過 tmp_data_dir 覆寫，確保隔離。
- 先寫測試（TDD）：RED → GREEN → IMPROVE。
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
import polars as pl
import pytest

from uss.downloader import (
    _check_silent_throttle,
    _make_empty_df,
    backfill_state_last_dates,
    download_benchmarks,
    download_single,
    incremental_update,
    load_state,
    pandas_to_polars,
    run,
    save_state,
)
from uss.storage import symbol_to_filename, write_symbol


# ---------------------------------------------------------------------------
# 輔助函式
# ---------------------------------------------------------------------------


def _make_yf_pandas_df(
    dates: list[datetime.date] | None = None,
    close_vals: list[float] | None = None,
    *,
    include_null_close: bool = False,
) -> pd.DataFrame:
    """建立模擬 yfinance Ticker.history() 回傳的 pandas DataFrame。

    yfinance 回傳的 DataFrame 以 DatetimeIndex 作為 index，
    欄位名稱為 Open/High/Low/Close/Volume（大寫）。
    """
    if dates is None:
        dates = [
            datetime.date(2024, 1, 2),
            datetime.date(2024, 1, 3),
            datetime.date(2024, 1, 4),
        ]
    if close_vals is None:
        close_vals = [100.0, 101.0, 102.0]

    n = len(dates)
    # 模擬 yfinance 的 DatetimeIndex
    index = pd.DatetimeIndex(
        [pd.Timestamp(d) for d in dates], name="Date"
    )
    data: dict[str, list] = {
        "Open": [c - 1.0 for c in close_vals],
        "High": [c + 1.0 for c in close_vals],
        "Low": [c - 2.0 for c in close_vals],
        "Close": close_vals,
        "Volume": [1_000_000 * (i + 1) for i in range(n)],
    }

    if include_null_close:
        data["Close"] = [close_vals[0], None, close_vals[-1] if len(close_vals) > 2 else close_vals[0]]  # type: ignore[assignment]

    return pd.DataFrame(data, index=index)


def _make_large_yf_df(n_rows: int) -> pd.DataFrame:
    """建立指定列數的大型模擬 pandas DataFrame（用於節流檢測測試）。"""
    start = datetime.date(2000, 1, 3)
    dates = [start + datetime.timedelta(days=i * 365 // 252) for i in range(n_rows)]
    close_vals = [100.0 + i * 0.01 for i in range(n_rows)]
    return _make_yf_pandas_df(dates, close_vals)


# ---------------------------------------------------------------------------
# TestPandasToPolars
# ---------------------------------------------------------------------------


class TestPandasToPolars:
    """pandas_to_polars：yfinance pandas DataFrame → canonical Polars schema。"""

    def test_converts_single_symbol(self) -> None:
        """正常 DataFrame 應轉換成 canonical schema。"""
        df_pd = _make_yf_pandas_df()
        result = pandas_to_polars(df_pd, "AAPL")

        assert isinstance(result, pl.DataFrame)
        assert result.schema["date"] == pl.Date
        assert result.schema["open"] == pl.Float64
        assert result.schema["high"] == pl.Float64
        assert result.schema["low"] == pl.Float64
        assert result.schema["close"] == pl.Float64
        assert result.schema["volume"] == pl.Int64
        assert len(result) == 3

    def test_column_names_are_lowercase(self) -> None:
        """欄位名稱應全部小寫（yfinance 原始為 Open/High/Low/Close/Volume）。"""
        df_pd = _make_yf_pandas_df()
        result = pandas_to_polars(df_pd, "MSFT")
        assert set(result.columns) == {"date", "open", "high", "low", "close", "volume"}

    def test_returns_empty_for_none(self) -> None:
        """輸入 None 應回傳空 DataFrame（含正確 schema）。"""
        result = pandas_to_polars(None, "AAPL")
        assert isinstance(result, pl.DataFrame)
        assert len(result) == 0
        assert result.schema["date"] == pl.Date
        assert result.schema["close"] == pl.Float64

    def test_returns_empty_for_empty_df(self) -> None:
        """輸入空 DataFrame 應回傳空 DataFrame（含正確 schema）。"""
        empty_pd = pd.DataFrame()
        result = pandas_to_polars(empty_pd, "AAPL")
        assert isinstance(result, pl.DataFrame)
        assert len(result) == 0

    def test_drops_null_close(self) -> None:
        """close 為 null 的列應被移除。"""
        dates = [
            datetime.date(2024, 1, 2),
            datetime.date(2024, 1, 3),
            datetime.date(2024, 1, 4),
        ]
        index = pd.DatetimeIndex([pd.Timestamp(d) for d in dates], name="Date")
        df_pd = pd.DataFrame(
            {
                "Open": [99.0, 100.0, 101.0],
                "High": [102.0, 103.0, 104.0],
                "Low": [97.0, 98.0, 99.0],
                "Close": [100.0, None, 102.0],
                "Volume": [1_000_000, 2_000_000, 3_000_000],
            },
            index=index,
        )
        result = pandas_to_polars(df_pd, "TEST")
        # 2024-01-03（close=None）應被移除
        assert len(result) == 2
        assert all(result["close"].is_not_null())

    def test_sorts_by_date(self) -> None:
        """輸出 DataFrame 應依 date 升冪排序。"""
        # 故意使用逆序日期
        dates = [
            datetime.date(2024, 1, 4),
            datetime.date(2024, 1, 2),
            datetime.date(2024, 1, 3),
        ]
        df_pd = _make_yf_pandas_df(dates, [103.0, 101.0, 102.0])
        result = pandas_to_polars(df_pd, "TSLA")

        result_dates = result["date"].to_list()
        assert result_dates == sorted(result_dates)

    def test_date_column_is_date_type(self) -> None:
        """date 欄位應為 pl.Date，而非 pl.Datetime。"""
        df_pd = _make_yf_pandas_df()
        result = pandas_to_polars(df_pd, "AAPL")
        assert result.schema["date"] == pl.Date

    def test_volume_is_int64(self) -> None:
        """volume 欄位應為 Int64。"""
        df_pd = _make_yf_pandas_df()
        result = pandas_to_polars(df_pd, "AAPL")
        assert result.schema["volume"] == pl.Int64


# ---------------------------------------------------------------------------
# TestState
# ---------------------------------------------------------------------------


class TestState:
    """load_state / save_state：狀態 JSON 的原子讀寫。"""

    def test_save_and_load_roundtrip(self, tmp_data_dir: Path) -> None:
        """儲存後載入，資料應完全一致。"""
        state_path = tmp_data_dir / "state" / "download_state.json"
        original = {
            "AAPL": {"status": "ok", "rows": 100, "updated_at": "2024-01-01T00:00:00Z"},
            "MSFT": {"status": "failed", "error": "timeout"},
        }
        save_state(original, state_path)
        loaded = load_state(state_path)
        assert loaded == original

    def test_load_missing_returns_empty(self, tmp_data_dir: Path) -> None:
        """狀態檔不存在時應回傳空 dict，不拋例外。"""
        state_path = tmp_data_dir / "state" / "nonexistent_state.json"
        result = load_state(state_path)
        assert result == {}

    def test_save_is_atomic(self, tmp_data_dir: Path) -> None:
        """save_state 不應殘留暫存檔（原子寫入語意）。"""
        state_path = tmp_data_dir / "state" / "download_state.json"
        state_dir = state_path.parent
        state_dir.mkdir(parents=True, exist_ok=True)

        save_state({"AAPL": {"status": "ok"}}, state_path)

        # 目錄中只應有目標檔案，無 .tmp.json 暫存檔
        files = list(state_dir.iterdir())
        tmp_files = [f for f in files if ".tmp." in f.name]
        assert tmp_files == [], f"殘留暫存檔：{tmp_files}"
        assert state_path.exists()

    def test_save_creates_parent_dir(self, tmp_data_dir: Path) -> None:
        """save_state 應自動建立父目錄（若不存在）。"""
        state_path = tmp_data_dir / "new_subdir" / "state.json"
        assert not state_path.parent.exists()
        save_state({"TEST": {"status": "ok"}}, state_path)
        assert state_path.exists()

    def test_save_overwrites_existing(self, tmp_data_dir: Path) -> None:
        """重複 save_state 應覆蓋舊資料。"""
        state_path = tmp_data_dir / "state" / "download_state.json"
        save_state({"AAPL": {"status": "ok"}}, state_path)
        save_state({"AAPL": {"status": "failed"}}, state_path)
        loaded = load_state(state_path)
        assert loaded["AAPL"]["status"] == "failed"


# ---------------------------------------------------------------------------
# TestSymbolSanitization
# ---------------------------------------------------------------------------


class TestSymbolSanitization:
    """確認 downloader 使用 storage.symbol_to_filename 決定檔案命名。"""

    def test_caret_symbol_filename(self) -> None:
        """'^GSPC' 應透過 symbol_to_filename 產生 'GSPC'（去除 caret）。"""
        assert symbol_to_filename("^GSPC") == "GSPC"

    def test_slash_symbol_filename(self) -> None:
        """'BRK/B' 應透過 symbol_to_filename 產生 'BRK-B'（斜線替換）。"""
        assert symbol_to_filename("BRK/B") == "BRK-B"

    @patch("uss.downloader.download_single")
    def test_download_single_uses_yf_symbol_not_filename(
        self, mock_dl: MagicMock, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """download_benchmarks 應以 yf_symbol（如 '^GSPC'）呼叫 download_single。"""
        mock_dl.return_value = (sample_ohlcv, None)

        download_benchmarks(
            benchmark_dir=tmp_data_dir / "benchmarks",
            tmp_dir=tmp_data_dir / "tmp",
            force=True,
        )

        # BENCHMARK_SYMBOLS = {"QQQ": "QQQ", "GSPC": "^GSPC"}
        # download_single 第一個參數應是 yf_symbol
        call_symbols = [call.args[0] for call in mock_dl.call_args_list]
        assert "^GSPC" in call_symbols, f"預期呼叫 '^GSPC'，實際：{call_symbols}"
        assert "QQQ" in call_symbols

    @patch("uss.downloader.download_single")
    def test_benchmark_files_use_name_key(
        self, mock_dl: MagicMock, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """benchmark 檔案命名應使用 BENCHMARK_SYMBOLS 的 key（'GSPC'），非 yf_symbol（'^GSPC'）。"""
        mock_dl.return_value = (sample_ohlcv, None)

        download_benchmarks(
            benchmark_dir=tmp_data_dir / "benchmarks",
            tmp_dir=tmp_data_dir / "tmp",
            force=True,
        )

        # 檔案應以 key 命名，不含 caret
        assert (tmp_data_dir / "benchmarks" / "GSPC.parquet").exists()
        assert (tmp_data_dir / "benchmarks" / "QQQ.parquet").exists()


# ---------------------------------------------------------------------------
# TestSilentThrottle
# ---------------------------------------------------------------------------


class TestSilentThrottle:
    """_check_silent_throttle：偵測 yfinance 靜默限流（回傳異常少的資料）。"""

    def test_detects_truncated_data(self) -> None:
        """25 年應有 ~6300 列，只有 90 列應視為截斷。"""
        # 25 年日曆天 = 25 * 365 ≈ 9125 天
        # 預期交易日 ≈ 9125 * 252/365 ≈ 6300
        # 閾值 = 6300 * 0.85 ≈ 5355
        # 實際 90 列 << 5355 → 截斷
        cfg_dl = __import__("uss.config", fromlist=["DownloadConfig"]).DownloadConfig()
        df_small = pl.DataFrame(
            {
                "date": [datetime.date(2000, 1, 3) + datetime.timedelta(days=i) for i in range(90)],
                "close": [100.0] * 90,
            },
            schema={"date": pl.Date, "close": pl.Float64},
        )
        result = _check_silent_throttle(
            df_small, "2000-01-01", "2025-01-01", cfg_dl
        )
        assert result is True

    def test_passes_full_data(self) -> None:
        """~6000 列對應 25 年期間應通過（不視為截斷）。"""
        cfg_dl = __import__("uss.config", fromlist=["DownloadConfig"]).DownloadConfig()
        # 6000 列 > 6300 * 0.85 ≈ 5355 → 正常
        n = 6000
        df_full = pl.DataFrame(
            {
                "date": [datetime.date(2000, 1, 3) + datetime.timedelta(days=i) for i in range(n)],
                "close": [100.0 + i * 0.01 for i in range(n)],
            },
            schema={"date": pl.Date, "close": pl.Float64},
        )
        result = _check_silent_throttle(
            df_full, "2000-01-01", "2025-01-01", cfg_dl
        )
        assert result is False

    def test_skips_short_history(self) -> None:
        """歷史 < 90 天應跳過檢查，回傳 False（不誤判）。"""
        cfg_dl = __import__("uss.config", fromlist=["DownloadConfig"]).DownloadConfig()
        # 只有 30 個日曆天 < 90 天閾值 → 跳過
        df = pl.DataFrame(
            {
                "date": [datetime.date(2024, 1, 2)],
                "close": [100.0],
            },
            schema={"date": pl.Date, "close": pl.Float64},
        )
        result = _check_silent_throttle(
            df, "2024-01-01", "2024-01-31", cfg_dl
        )
        assert result is False

    def test_exactly_at_threshold_not_truncated(self) -> None:
        """恰好等於 0.85 閾值時不應視為截斷（用 >= 判斷）。"""
        cfg_dl = __import__("uss.config", fromlist=["DownloadConfig"]).DownloadConfig()
        # 1 年 = 365 天，預期 = 365 * 252/365 = 252，閾值 = 252 * 0.85 ≈ 214.2
        # 給 215 列 → 通過
        n = 215
        df = pl.DataFrame(
            {
                "date": [datetime.date(2023, 1, 3) + datetime.timedelta(days=i) for i in range(n)],
                "close": [100.0] * n,
            },
            schema={"date": pl.Date, "close": pl.Float64},
        )
        result = _check_silent_throttle(
            df, "2023-01-01", "2024-01-01", cfg_dl
        )
        assert result is False


# ---------------------------------------------------------------------------
# TestDownloadSingle
# ---------------------------------------------------------------------------


class TestDownloadSingle:
    """download_single：單一 symbol 下載（含重試）。"""

    @patch("uss.downloader.yf.Ticker")
    def test_returns_df_on_success(self, mock_ticker_cls: MagicMock) -> None:
        """成功下載應回傳 (非空 DataFrame, None)。"""
        mock_ticker = MagicMock()
        mock_ticker.history.return_value = _make_yf_pandas_df()
        mock_ticker_cls.return_value = mock_ticker

        from uss.config import DownloadConfig

        df, error = download_single("AAPL", "2024-01-01", "2024-01-10", DownloadConfig())
        assert error is None
        assert len(df) > 0

    @patch("uss.downloader.yf.Ticker")
    def test_returns_error_on_exception(self, mock_ticker_cls: MagicMock) -> None:
        """下載拋例外應回傳 (空 DataFrame, 錯誤訊息)，不對外拋出。"""
        mock_ticker = MagicMock()
        mock_ticker.history.side_effect = ConnectionError("network error")
        mock_ticker_cls.return_value = mock_ticker

        from uss.config import DownloadConfig

        cfg = DownloadConfig(max_retries=1, retry_delay_sec=0.0)
        df, error = download_single("AAPL", "2024-01-01", "2024-01-10", cfg)

        assert error is not None
        assert "network error" in error
        assert len(df) == 0

    @patch("uss.downloader.time.sleep")
    @patch("uss.downloader.yf.Ticker")
    def test_retries_on_failure(
        self, mock_ticker_cls: MagicMock, mock_sleep: MagicMock
    ) -> None:
        """失敗時應重試 max_retries 次（指數退避）。"""
        mock_ticker = MagicMock()
        # 前兩次失敗，第三次成功
        mock_ticker.history.side_effect = [
            ConnectionError("fail 1"),
            ConnectionError("fail 2"),
            _make_yf_pandas_df(),
        ]
        mock_ticker_cls.return_value = mock_ticker

        from uss.config import DownloadConfig

        cfg = DownloadConfig(max_retries=3, retry_delay_sec=0.01)
        df, error = download_single("AAPL", "2024-01-01", "2024-01-10", cfg)

        assert error is None
        assert len(df) > 0
        # 應呼叫 sleep 兩次（第 1 次失敗後、第 2 次失敗後）
        assert mock_sleep.call_count == 2

    @patch("uss.downloader.yf.Ticker")
    def test_returns_no_data_for_empty_response(
        self, mock_ticker_cls: MagicMock
    ) -> None:
        """yfinance 回傳空 DataFrame 應回傳 (空 DataFrame, 'no_data')。"""
        mock_ticker = MagicMock()
        mock_ticker.history.return_value = pd.DataFrame()
        mock_ticker_cls.return_value = mock_ticker

        from uss.config import DownloadConfig

        df, error = download_single("DELISTED", "2024-01-01", "2024-01-10", DownloadConfig())
        assert error == "no_data"
        assert len(df) == 0

    @patch("uss.downloader.yf.Ticker")
    def test_never_raises(self, mock_ticker_cls: MagicMock) -> None:
        """download_single 在任何情況下都不應對外拋出例外。"""
        mock_ticker = MagicMock()
        mock_ticker.history.side_effect = RuntimeError("unexpected crash")
        mock_ticker_cls.return_value = mock_ticker

        from uss.config import DownloadConfig

        cfg = DownloadConfig(max_retries=1, retry_delay_sec=0.0)
        # 不應拋出
        df, error = download_single("CRASH", "2024-01-01", "2024-01-10", cfg)
        assert isinstance(df, pl.DataFrame)
        assert isinstance(error, str)


# ---------------------------------------------------------------------------
# TestDownloadBenchmarks
# ---------------------------------------------------------------------------


class TestDownloadBenchmarks:
    """download_benchmarks：下載 BENCHMARK_SYMBOLS。"""

    @patch("uss.downloader.download_single")
    def test_downloads_all_benchmarks(
        self,
        mock_dl: MagicMock,
        tmp_data_dir: Path,
        sample_ohlcv: pl.DataFrame,
    ) -> None:
        """應下載 BENCHMARK_SYMBOLS 中所有指數，並寫入檔案。"""
        mock_dl.return_value = (sample_ohlcv, None)

        results = download_benchmarks(
            benchmark_dir=tmp_data_dir / "benchmarks",
            tmp_dir=tmp_data_dir / "tmp",
            force=True,
        )

        # 應回傳 {name: True} for all benchmarks
        from uss.config import BENCHMARK_SYMBOLS

        assert set(results.keys()) == set(BENCHMARK_SYMBOLS.keys())
        assert all(results.values()), f"部分 benchmark 失敗：{results}"

        # 確認實際寫入檔案
        for name in BENCHMARK_SYMBOLS:
            filename = symbol_to_filename(name)
            assert (tmp_data_dir / "benchmarks" / f"{filename}.parquet").exists()

    @patch("uss.downloader.download_single")
    def test_skips_existing_without_force(
        self,
        mock_dl: MagicMock,
        tmp_data_dir: Path,
        sample_ohlcv: pl.DataFrame,
    ) -> None:
        """force=False 且檔案已存在時，應跳過下載（不呼叫 download_single）。"""
        from uss.config import BENCHMARK_SYMBOLS

        bm_dir = tmp_data_dir / "benchmarks"
        bm_dir.mkdir(parents=True, exist_ok=True)

        # 預先建立所有 benchmark 檔案
        for name in BENCHMARK_SYMBOLS:
            filename = symbol_to_filename(name)
            write_symbol(
                name,
                sample_ohlcv,
                ohlcv_dir=bm_dir,
                tmp_dir=tmp_data_dir / "tmp",
            )

        results = download_benchmarks(
            benchmark_dir=bm_dir,
            tmp_dir=tmp_data_dir / "tmp",
            force=False,
        )

        # download_single 不應被呼叫（直接跳過）
        mock_dl.assert_not_called()
        assert all(results.values())

    @patch("uss.downloader.download_single")
    def test_returns_false_on_failure(
        self,
        mock_dl: MagicMock,
        tmp_data_dir: Path,
    ) -> None:
        """download_single 回傳錯誤時，對應 benchmark 應為 False。"""
        mock_dl.return_value = (_make_empty_df(), "connection_error")

        results = download_benchmarks(
            benchmark_dir=tmp_data_dir / "benchmarks",
            tmp_dir=tmp_data_dir / "tmp",
            force=True,
        )

        assert all(not v for v in results.values()), f"預期全部失敗：{results}"


# ---------------------------------------------------------------------------
# TestRun
# ---------------------------------------------------------------------------


class TestRun:
    """run：批次下載主函式的整合行為測試。"""

    @patch("uss.downloader.download_single")
    def test_skips_ok_symbols_without_force(
        self,
        mock_dl: MagicMock,
        tmp_data_dir: Path,
        sample_ohlcv: pl.DataFrame,
    ) -> None:
        """既有 state 為 'ok' 的 symbol 在 force=False 時應被跳過。"""
        state_path = tmp_data_dir / "state" / "download_state.json"
        # 預設 AAPL 已 ok
        save_state({"AAPL": {"status": "ok"}}, state_path)

        mock_dl.return_value = (sample_ohlcv, None)

        run(
            ["AAPL", "MSFT"],
            force=False,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            state_path=state_path,
            tmp_dir=tmp_data_dir / "tmp",
        )

        # download_single 只應被呼叫 1 次（MSFT），AAPL 已 ok 跳過
        call_symbols = [call.args[0] for call in mock_dl.call_args_list]
        assert "AAPL" not in call_symbols
        assert "MSFT" in call_symbols

    @patch("uss.downloader.download_single")
    def test_force_redownloads_ok_symbols(
        self,
        mock_dl: MagicMock,
        tmp_data_dir: Path,
        sample_ohlcv: pl.DataFrame,
    ) -> None:
        """force=True 應重新下載所有 symbol，包括已 ok 的。"""
        state_path = tmp_data_dir / "state" / "download_state.json"
        save_state({"AAPL": {"status": "ok"}}, state_path)
        mock_dl.return_value = (sample_ohlcv, None)

        run(
            ["AAPL"],
            force=True,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            state_path=state_path,
            tmp_dir=tmp_data_dir / "tmp",
        )

        call_symbols = [call.args[0] for call in mock_dl.call_args_list]
        assert "AAPL" in call_symbols

    @patch("uss.downloader.download_single")
    def test_state_persisted_after_run(
        self,
        mock_dl: MagicMock,
        tmp_data_dir: Path,
        sample_ohlcv: pl.DataFrame,
    ) -> None:
        """run 完成後，state 應已寫入磁碟。

        注意：使用短期 start/end（< 90 天）避免觸發 silent throttle 檢查，
        因為 sample_ohlcv 只有 5 列，長期視窗會被誤判為截斷。
        """
        state_path = tmp_data_dir / "state" / "download_state.json"
        mock_dl.return_value = (sample_ohlcv, None)

        run(
            ["AAPL"],
            # 使用短期視窗（< 90 天）確保 throttle 檢查被跳過
            start="2024-01-01",
            end="2024-01-31",
            ohlcv_dir=tmp_data_dir / "ohlcv",
            state_path=state_path,
            tmp_dir=tmp_data_dir / "tmp",
        )

        assert state_path.exists()
        loaded = load_state(state_path)
        assert "AAPL" in loaded
        assert loaded["AAPL"]["status"] == "ok"

    @patch("uss.downloader.download_single")
    def test_failed_symbol_state(
        self,
        mock_dl: MagicMock,
        tmp_data_dir: Path,
    ) -> None:
        """下載失敗的 symbol 應記錄 status='failed'。"""
        state_path = tmp_data_dir / "state" / "download_state.json"
        mock_dl.return_value = (_make_empty_df(), "timeout_error")

        run(
            ["BADSTOCK"],
            ohlcv_dir=tmp_data_dir / "ohlcv",
            state_path=state_path,
            tmp_dir=tmp_data_dir / "tmp",
        )

        loaded = load_state(state_path)
        # 有 fallback retry，最終可能 failed
        assert loaded.get("BADSTOCK", {}).get("status") == "failed"

    @patch("uss.downloader.download_single")
    def test_no_data_symbol_state(
        self,
        mock_dl: MagicMock,
        tmp_data_dir: Path,
    ) -> None:
        """download_single 回傳 no_data 時，state 應為 'no_data'。"""
        state_path = tmp_data_dir / "state" / "download_state.json"
        mock_dl.return_value = (_make_empty_df(), "no_data")

        run(
            ["DELISTED"],
            ohlcv_dir=tmp_data_dir / "ohlcv",
            state_path=state_path,
            tmp_dir=tmp_data_dir / "tmp",
        )

        loaded = load_state(state_path)
        assert loaded.get("DELISTED", {}).get("status") == "no_data"


# ---------------------------------------------------------------------------
# TestIncrementalUpdate
# ---------------------------------------------------------------------------


class TestIncrementalUpdate:
    """incremental_update：只追加新交易日。"""

    @patch("uss.downloader.download_single")
    def test_downloads_from_next_day(
        self,
        mock_dl: MagicMock,
        tmp_data_dir: Path,
        sample_ohlcv: pl.DataFrame,
    ) -> None:
        """既有資料最後一日為 2024-01-08，應從 2024-01-09 起下載。"""
        ohlcv_dir = tmp_data_dir / "ohlcv"
        tmp_dir = tmp_data_dir / "tmp"

        # 先寫入 sample_ohlcv（最後一日 = 2024-01-08）
        write_symbol("AAPL", sample_ohlcv, ohlcv_dir=ohlcv_dir, tmp_dir=tmp_dir)

        # mock 回傳空資料（模擬無新資料）
        mock_dl.return_value = (_make_empty_df(), "no_data")

        incremental_update(
            ["AAPL"],
            ohlcv_dir=ohlcv_dir,
            tmp_dir=tmp_dir,
        )

        # 確認 download_single 以 2024-01-09 作為起始日呼叫
        call_start = mock_dl.call_args.args[1]
        assert call_start == "2024-01-09"

    @patch("uss.downloader.download_single")
    def test_merges_new_data(
        self,
        mock_dl: MagicMock,
        tmp_data_dir: Path,
        sample_ohlcv: pl.DataFrame,
    ) -> None:
        """incremental_update 下載成功後，應合併至既有資料。"""
        ohlcv_dir = tmp_data_dir / "ohlcv"
        tmp_dir = tmp_data_dir / "tmp"

        write_symbol("AAPL", sample_ohlcv, ohlcv_dir=ohlcv_dir, tmp_dir=tmp_dir)

        # 模擬下載 2 筆新資料
        new_rows = pl.DataFrame(
            {
                "date": [datetime.date(2024, 1, 9), datetime.date(2024, 1, 10)],
                "open": [186.0, 187.0],
                "high": [188.0, 189.0],
                "low": [185.0, 186.0],
                "close": [187.5, 188.5],
                "volume": [53_000_000, 54_000_000],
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
        mock_dl.return_value = (new_rows, None)

        incremental_update(
            ["AAPL"],
            ohlcv_dir=ohlcv_dir,
            tmp_dir=tmp_dir,
        )

        # 讀回磁碟，應有 5 + 2 = 7 筆
        from uss.storage import read_symbol

        on_disk = read_symbol("AAPL", ohlcv_dir=ohlcv_dir)
        assert on_disk is not None
        assert len(on_disk) == 7

    @patch("uss.downloader.download_single")
    def test_full_download_when_no_existing(
        self,
        mock_dl: MagicMock,
        tmp_data_dir: Path,
        sample_ohlcv: pl.DataFrame,
    ) -> None:
        """無既有資料時，應從 history_start 全量下載。"""
        from uss.config import DownloadConfig

        mock_dl.return_value = (sample_ohlcv, None)

        incremental_update(
            ["NEWSTOCK"],
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )

        call_start = mock_dl.call_args.args[1]
        expected_start = DownloadConfig().history_start
        assert call_start == expected_start


# ---------------------------------------------------------------------------
# TestTruncatedNoOverwrite  (Bug 1 regression)
# ---------------------------------------------------------------------------


class TestTruncatedNoOverwrite:
    """截斷資料不得覆寫既有完整 parquet（Bug 1 regression）。"""

    @patch("uss.downloader.download_single")
    @patch("uss.downloader._check_silent_throttle")
    def test_truncated_preserves_existing_file(
        self,
        mock_throttle: MagicMock,
        mock_dl: MagicMock,
        tmp_data_dir: Path,
        sample_ohlcv: pl.DataFrame,
    ) -> None:
        """截斷時既有 5 列 parquet 必須保持不變，不被 1 列截斷資料覆寫。"""
        from uss.storage import read_symbol, write_symbol

        # 預先寫入 5 列完整資料
        write_symbol(
            "TEST",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        original = read_symbol("TEST", ohlcv_dir=tmp_data_dir / "ohlcv")
        assert original is not None and len(original) == 5

        # mock：download 回傳 1 列截斷資料，throttle 偵測回傳 True
        truncated_df = sample_ohlcv.head(1)
        mock_dl.return_value = (truncated_df, None)
        mock_throttle.return_value = True

        run(
            ["TEST"],
            start="2000-01-01",
            end="2025-01-01",
            ohlcv_dir=tmp_data_dir / "ohlcv",
            state_path=tmp_data_dir / "state" / "download_state.json",
            tmp_dir=tmp_data_dir / "tmp",
            force=True,
        )

        # 既有 5 列檔案必須被保留
        after = read_symbol("TEST", ohlcv_dir=tmp_data_dir / "ohlcv")
        assert after is not None
        assert len(after) == 5, (
            f"截斷資料覆寫了既有檔案！預期 5 列，實際 {len(after)} 列"
        )

    @patch("uss.downloader.download_single")
    @patch("uss.downloader._check_silent_throttle")
    def test_truncated_state_recorded(
        self,
        mock_throttle: MagicMock,
        mock_dl: MagicMock,
        tmp_data_dir: Path,
        sample_ohlcv: pl.DataFrame,
    ) -> None:
        """截斷時 state 應記錄 status='truncated'，而非 'ok'。"""
        truncated_df = sample_ohlcv.head(1)
        mock_dl.return_value = (truncated_df, None)
        mock_throttle.return_value = True

        state_path = tmp_data_dir / "state" / "download_state.json"
        run(
            ["TRUNC"],
            start="2000-01-01",
            end="2025-01-01",
            ohlcv_dir=tmp_data_dir / "ohlcv",
            state_path=state_path,
            tmp_dir=tmp_data_dir / "tmp",
            force=True,
        )

        loaded = load_state(state_path)
        assert loaded.get("TRUNC", {}).get("status") == "truncated"

    @patch("uss.downloader.download_single")
    @patch("uss.downloader._check_silent_throttle")
    def test_fallback_retry_truncated_preserves_file(
        self,
        mock_throttle: MagicMock,
        mock_dl: MagicMock,
        tmp_data_dir: Path,
        sample_ohlcv: pl.DataFrame,
    ) -> None:
        """回退重試路徑截斷時，既有檔案同樣不得被覆寫。"""
        from uss.storage import read_symbol, write_symbol

        # 寫入 5 列完整資料
        write_symbol(
            "RETRY",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )

        truncated_df = sample_ohlcv.head(1)
        # 第一次呼叫（thread pool）回傳 error 觸發 fallback，
        # 第二次呼叫（fallback retry）回傳截斷資料
        mock_dl.side_effect = [
            (truncated_df, "timeout"),   # 第一次：error → 加入 failed_symbols
            (truncated_df, None),        # 第二次（fallback）：成功但截斷
        ]
        mock_throttle.return_value = True

        state_path = tmp_data_dir / "state" / "download_state.json"
        run(
            ["RETRY"],
            start="2000-01-01",
            end="2025-01-01",
            ohlcv_dir=tmp_data_dir / "ohlcv",
            state_path=state_path,
            tmp_dir=tmp_data_dir / "tmp",
            force=True,
        )

        after = read_symbol("RETRY", ohlcv_dir=tmp_data_dir / "ohlcv")
        assert after is not None
        assert len(after) == 5, (
            f"回退重試截斷覆寫了既有檔案！預期 5 列，實際 {len(after)} 列"
        )


# ---------------------------------------------------------------------------
# TestBackfillStateLastDates  (Bug 4 regression)
# ---------------------------------------------------------------------------


class TestBackfillStateLastDates:
    """backfill_state_last_dates：回填缺少 last_date 的舊版 ok 條目。"""

    def test_backfills_ok_entries_without_last_date(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """ok 但缺少 last_date 的條目應從磁碟讀取並回填。"""
        from uss.storage import write_symbol

        write_symbol(
            "AAPL",
            sample_ohlcv,
            ohlcv_dir=tmp_data_dir / "ohlcv",
            tmp_dir=tmp_data_dir / "tmp",
        )
        # 模擬舊版 state（沒有 last_date）
        state: dict = {"AAPL": {"status": "ok", "rows": 5}}

        updated = backfill_state_last_dates(state, ohlcv_dir=tmp_data_dir / "ohlcv")

        assert updated == 1
        assert state["AAPL"].get("last_date") == "2024-01-08"

    def test_skips_non_ok_entries(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """failed / truncated 狀態的條目不應被回填。"""
        state: dict = {
            "BAD": {"status": "failed"},
            "TRUNC": {"status": "truncated"},
        }
        updated = backfill_state_last_dates(state, ohlcv_dir=tmp_data_dir / "ohlcv")
        assert updated == 0
        assert "last_date" not in state["BAD"]
        assert "last_date" not in state["TRUNC"]

    def test_skips_entries_with_existing_last_date(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """已有 last_date 的條目不應被重複回填（避免覆寫）。"""
        state: dict = {"AAPL": {"status": "ok", "last_date": "2024-01-05"}}
        updated = backfill_state_last_dates(state, ohlcv_dir=tmp_data_dir / "ohlcv")
        assert updated == 0
        assert state["AAPL"]["last_date"] == "2024-01-05"  # 保持原值不變

    def test_skips_missing_parquet(self, tmp_data_dir: Path) -> None:
        """磁碟上不存在的 symbol 應跳過（回傳 0，不拋例外）。"""
        state: dict = {"GHOST": {"status": "ok"}}
        updated = backfill_state_last_dates(state, ohlcv_dir=tmp_data_dir / "ohlcv")
        assert updated == 0
        assert "last_date" not in state["GHOST"]

    def test_returns_count_of_updated_entries(
        self, tmp_data_dir: Path, sample_ohlcv: pl.DataFrame
    ) -> None:
        """應回傳實際更新的條目數量。"""
        from uss.storage import write_symbol

        for sym in ("AAPL", "MSFT"):
            write_symbol(
                sym,
                sample_ohlcv,
                ohlcv_dir=tmp_data_dir / "ohlcv",
                tmp_dir=tmp_data_dir / "tmp",
            )
        state: dict = {
            "AAPL": {"status": "ok"},
            "MSFT": {"status": "ok", "last_date": "already"},
            "FAIL": {"status": "failed"},
        }
        updated = backfill_state_last_dates(state, ohlcv_dir=tmp_data_dir / "ohlcv")
        # 只有 AAPL 被回填（MSFT 已有 last_date，FAIL 非 ok）
        assert updated == 1

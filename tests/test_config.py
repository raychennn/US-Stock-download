"""config.py 單元測試 — 路徑、閾值、不可變性驗證"""
from __future__ import annotations

import dataclasses
from pathlib import Path

import polars as pl
import pytest

import uss.config as cfg


class TestProjectPaths:
    """專案根目錄與資料子目錄正確性。"""

    def test_project_root_exists(self) -> None:
        """PROJECT_ROOT 必須是有效的目錄。"""
        assert cfg.PROJECT_ROOT.is_dir()

    def test_data_subdirs_under_data(self) -> None:
        """所有資料子目錄必須以 DATA_DIR 為前綴。"""
        sub_dirs = [
            cfg.OHLCV_DIR,
            cfg.CONSOLIDATED_DIR,
            cfg.BENCHMARK_DIR,
            cfg.UNIVERSE_DIR,
            cfg.STATE_DIR,
            cfg.QUALITY_DIR,
            cfg.TMP_DIR,
        ]
        data_str = str(cfg.DATA_DIR)
        for d in sub_dirs:
            assert str(d).startswith(data_str), (
                f"{d} 不在 DATA_DIR ({data_str}) 之下"
            )

    def test_logs_dir_under_project_root(self) -> None:
        """LOGS_DIR 必須在 PROJECT_ROOT 之下。"""
        assert str(cfg.LOGS_DIR).startswith(str(cfg.PROJECT_ROOT))


class TestOhlcvColumns:
    """OHLCV schema 定義正確性。"""

    def test_ohlcv_columns_has_six_fields(self) -> None:
        """OHLCV_COLUMNS 必須包含 6 個欄位。"""
        assert len(cfg.OHLCV_COLUMNS) == 6

    def test_ohlcv_columns_names(self) -> None:
        """OHLCV_COLUMNS 必須包含所有預期欄位名稱。"""
        expected = {"date", "open", "high", "low", "close", "volume"}
        assert set(cfg.OHLCV_COLUMNS.keys()) == expected

    def test_ohlcv_date_type(self) -> None:
        """date 欄位型別必須是 pl.Date。"""
        assert cfg.OHLCV_COLUMNS["date"] == pl.Date

    def test_ohlcv_price_types(self) -> None:
        """open / high / low / close 欄位型別必須是 pl.Float64。"""
        for col in ("open", "high", "low", "close"):
            assert cfg.OHLCV_COLUMNS[col] == pl.Float64, (
                f"{col} 型別應為 Float64，實際為 {cfg.OHLCV_COLUMNS[col]}"
            )

    def test_ohlcv_volume_type(self) -> None:
        """volume 欄位型別必須是 pl.Int64。"""
        assert cfg.OHLCV_COLUMNS["volume"] == pl.Int64


class TestDownloadConfig:
    """DownloadConfig frozen dataclass 驗證。"""

    def test_download_config_frozen(self) -> None:
        """DownloadConfig 不允許設定屬性（frozen=True）。"""
        dc = cfg.DownloadConfig()
        with pytest.raises((dataclasses.FrozenInstanceError, AttributeError)):
            dc.max_workers = 99  # type: ignore[misc]

    def test_download_config_defaults(self) -> None:
        """DownloadConfig 預設值驗證。"""
        dc = cfg.DownloadConfig()
        assert dc.history_start == "2000-01-01"
        assert dc.max_workers == 8
        assert dc.batch_size == 50
        assert dc.batch_delay_sec == pytest.approx(1.5)
        assert dc.max_retries == 3
        assert dc.retry_delay_sec == pytest.approx(5.0)
        assert dc.request_timeout_sec == pytest.approx(30.0)


class TestFilterConfig:
    """FilterConfig frozen dataclass 驗證。"""

    def test_filter_config_frozen(self) -> None:
        """FilterConfig 不允許設定屬性（frozen=True）。"""
        fc = cfg.FilterConfig()
        with pytest.raises((dataclasses.FrozenInstanceError, AttributeError)):
            fc.min_price = 999.0  # type: ignore[misc]

    def test_filter_config_defaults(self) -> None:
        """FilterConfig 核心預設值驗證。"""
        fc = cfg.FilterConfig()
        assert fc.min_price == pytest.approx(15.0)
        assert fc.min_adv5_dollar == pytest.approx(10_000_000.0)
        assert fc.adv5_window == 5

    def test_filter_config_exclude_security_types_is_tuple(self) -> None:
        """exclude_security_types 必須是 tuple（hashable，可用作 Polars filter）。"""
        fc = cfg.FilterConfig()
        assert isinstance(fc.exclude_security_types, tuple)

    def test_filter_config_excludes_warrants(self) -> None:
        """exclude_security_types 必須包含 'warrant'。"""
        fc = cfg.FilterConfig()
        assert "warrant" in fc.exclude_security_types


class TestQualityConfig:
    """QualityConfig frozen dataclass 驗證。"""

    def test_quality_config_frozen(self) -> None:
        """QualityConfig 不允許設定屬性（frozen=True）。"""
        qc = cfg.QualityConfig()
        with pytest.raises((dataclasses.FrozenInstanceError, AttributeError)):
            qc.max_zero_volume_streak = 999  # type: ignore[misc]

    def test_quality_config_defaults(self) -> None:
        """QualityConfig 核心預設值驗證。"""
        qc = cfg.QualityConfig()
        assert qc.max_zero_volume_streak == 10
        assert qc.max_stale_price_streak == 5
        assert qc.min_valid_close == pytest.approx(0.0001)
        assert qc.max_daily_return == pytest.approx(9.0)
        assert qc.min_daily_return == pytest.approx(-0.90)
        assert qc.max_gap_calendar_days == 7
        assert qc.min_history_days_for_throttle_check == 90


class TestParquetSettings:
    """Parquet 壓縮與 row group 設定驗證。"""

    def test_parquet_compression(self) -> None:
        assert cfg.PARQUET_COMPRESSION == "zstd"

    def test_parquet_compression_level(self) -> None:
        assert cfg.PARQUET_COMPRESSION_LEVEL == 9

    def test_consolidated_row_group_size(self) -> None:
        assert cfg.CONSOLIDATED_ROW_GROUP_SIZE == 5_000


class TestBenchmarkSymbols:
    """BENCHMARK_SYMBOLS 常數驗證。"""

    def test_benchmark_symbols_contains_qqq(self) -> None:
        assert "QQQ" in cfg.BENCHMARK_SYMBOLS

    def test_benchmark_symbols_contains_gspc(self) -> None:
        assert "GSPC" in cfg.BENCHMARK_SYMBOLS

    def test_gspc_ticker_has_caret(self) -> None:
        """^GSPC 必須含有 caret 前綴（yfinance 格式）。"""
        assert cfg.BENCHMARK_SYMBOLS["GSPC"] == "^GSPC"


class TestEnsureDirs:
    """ensure_dirs() 建立目錄結構驗證。"""

    def test_ensure_dirs_creates_all_subdirs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """monkeypatch DATA_DIR 後呼叫 ensure_dirs()，驗證所有子目錄存在。"""
        fake_data = tmp_path / "data"
        fake_logs = tmp_path / "logs"

        # 用 monkeypatch 替換 config module 內的路徑變數
        monkeypatch.setattr(cfg, "DATA_DIR", fake_data)
        monkeypatch.setattr(cfg, "OHLCV_DIR", fake_data / "ohlcv")
        monkeypatch.setattr(cfg, "CONSOLIDATED_DIR", fake_data / "consolidated")
        monkeypatch.setattr(cfg, "BENCHMARK_DIR", fake_data / "benchmarks")
        monkeypatch.setattr(cfg, "UNIVERSE_DIR", fake_data / "universe")
        monkeypatch.setattr(cfg, "STATE_DIR", fake_data / "state")
        monkeypatch.setattr(cfg, "QUALITY_DIR", fake_data / "quality")
        monkeypatch.setattr(cfg, "TMP_DIR", fake_data / "tmp")
        monkeypatch.setattr(cfg, "LOGS_DIR", fake_logs)

        cfg.ensure_dirs()

        expected_dirs = [
            fake_data / "ohlcv",
            fake_data / "consolidated",
            fake_data / "benchmarks",
            fake_data / "universe",
            fake_data / "state",
            fake_data / "quality",
            fake_data / "tmp",
            fake_logs,
        ]
        for d in expected_dirs:
            assert d.is_dir(), f"目錄未建立：{d}"

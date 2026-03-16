"""共享測試 fixtures — USS 測試套件基礎設施"""
from __future__ import annotations

import datetime
from pathlib import Path

import polars as pl
import pytest


@pytest.fixture()
def sample_ohlcv() -> pl.DataFrame:
    """5 個交易日的 AAPL OHLCV 樣本資料（明確列出日期，不使用 date_range）。"""
    dates = [
        datetime.date(2024, 1, 2),
        datetime.date(2024, 1, 3),
        datetime.date(2024, 1, 4),
        datetime.date(2024, 1, 5),
        datetime.date(2024, 1, 8),
    ]
    return pl.DataFrame(
        {
            "date": dates,
            "open": [185.0, 184.5, 182.0, 181.5, 183.0],
            "high": [187.0, 186.0, 184.0, 183.0, 185.5],
            "low": [184.0, 183.0, 181.0, 180.0, 182.0],
            "close": [186.5, 185.5, 183.5, 182.5, 185.0],
            "volume": [55_000_000, 52_000_000, 48_000_000, 47_000_000, 51_000_000],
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


@pytest.fixture()
def sample_universe() -> pl.DataFrame:
    """5 個 symbol 涵蓋不同 security_type（股票、ETF、ADR、Warrant）與交易所。

    exchange 欄位：Q = NASDAQ、N = NYSE、A = AMEX。
    """
    return pl.DataFrame(
        {
            "symbol": ["AAPL", "MSFT", "SPY", "BRK-B", "ACMRW"],
            "security_type": ["stock", "stock", "etf", "adr", "warrant"],
            "exchange": ["Q", "Q", "N", "N", "A"],
            "name": [
                "Apple Inc.",
                "Microsoft Corp.",
                "SPDR S&P 500 ETF",
                "Berkshire Hathaway Class B",
                "ACM Research Warrant",
            ],
        }
    )


@pytest.fixture()
def tmp_data_dir(tmp_path: Path) -> Path:
    """在 tmp_path 下建立完整的資料目錄結構，回傳根目錄。"""
    subdirs = [
        "ohlcv",
        "consolidated",
        "benchmarks",
        "universe",
        "state",
        "quality",
        "tmp",
    ]
    for name in subdirs:
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    return tmp_path

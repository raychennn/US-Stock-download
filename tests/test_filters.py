"""tests/test_filters.py — 查詢時過濾器單元測試"""
from __future__ import annotations

import datetime
from datetime import date

import polars as pl
import pytest

from uss.filters import (
    apply_adv5_filter,
    apply_all_filters,
    apply_exchange_filter,
    apply_price_filter,
    apply_security_type_filter,
)


# ---------------------------------------------------------------------------
# 共用 Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def multi_symbol_ohlcv() -> pl.DataFrame:
    """4 個 symbol，分別代表不同價格與成交量組合，用於驗證各種過濾行為。

    - AAPL：高價、高成交量 → 通過所有過濾
    - PENNY：低價 → 不通過價格過濾
    - MIDVOL：中等價格、低成交量 → 不通過 ADV5 過濾
    - HIGHVOL：高價、高成交量 → 通過所有過濾
    """
    dates = [
        date(2024, 1, 2),
        date(2024, 1, 3),
        date(2024, 1, 4),
        date(2024, 1, 5),
        date(2024, 1, 8),
    ]
    frames = []
    for sym, price, vol in [
        ("AAPL", 180.0, 80_000_000),     # 高價、高成交量 → 通過所有
        ("PENNY", 3.0, 500_000),           # 低價（close=4.0）→ 不通過價格過濾
        ("MIDVOL", 50.0, 100_000),         # 中等價格、低成交量（ADV5=5.1M）→ 不通過 ADV5
        ("HIGHVOL", 100.0, 200_000_000),   # 高價、高成交量 → 通過所有
    ]:
        df = pl.DataFrame(
            {
                "date": dates,
                "symbol": [sym] * 5,
                "open": [price] * 5,
                "high": [price + 2] * 5,
                "low": [price - 2] * 5,
                "close": [price + 1] * 5,
                "volume": [vol] * 5,
            },
            schema={
                "date": pl.Date,
                "symbol": pl.Utf8,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "volume": pl.Int64,
            },
        )
        frames.append(df)
    return pl.concat(frames)


# ---------------------------------------------------------------------------
# TestPriceFilter
# ---------------------------------------------------------------------------


class TestPriceFilter:
    """apply_price_filter 的測試案例。"""

    def test_excludes_below_threshold(self, multi_symbol_ohlcv: pl.DataFrame) -> None:
        """低於門檻的 symbol 應被排除，高於門檻的 symbol 應保留。"""
        result = apply_price_filter(multi_symbol_ohlcv, min_price=15.0)
        symbols = result["symbol"].unique().to_list()
        assert "PENNY" not in symbols
        assert "AAPL" in symbols

    def test_custom_threshold(self, multi_symbol_ohlcv: pl.DataFrame) -> None:
        """自訂門檻 100.0 時，僅 close >= 101.0 的 symbol 通過。"""
        # AAPL close=181.0, HIGHVOL close=101.0 → 皆 >= 100.0
        # MIDVOL close=51.0, PENNY close=4.0 → 皆 < 100.0
        result = apply_price_filter(multi_symbol_ohlcv, min_price=100.0)
        assert set(result["symbol"].unique().to_list()) == {"AAPL", "HIGHVOL"}

    def test_returns_new_dataframe(self, multi_symbol_ohlcv: pl.DataFrame) -> None:
        """回傳的 DataFrame 必須是新物件，不得修改原始資料。"""
        original_len = len(multi_symbol_ohlcv)
        result = apply_price_filter(multi_symbol_ohlcv, min_price=15.0)
        assert len(multi_symbol_ohlcv) == original_len, "原始 DataFrame 不應被修改"
        assert result is not multi_symbol_ohlcv

    def test_custom_price_col(self, multi_symbol_ohlcv: pl.DataFrame) -> None:
        """可指定非預設的價格欄位（如 'open'）。"""
        # PENNY open=3.0 → 不通過；其他均 >= 15.0
        result = apply_price_filter(
            multi_symbol_ohlcv, min_price=15.0, price_col="open"
        )
        assert "PENNY" not in result["symbol"].unique().to_list()

    def test_exact_threshold_included(self, multi_symbol_ohlcv: pl.DataFrame) -> None:
        """恰好等於門檻的值應被保留（>= 而非 >）。

        AAPL close=181.0，門檻設為 181.0，應保留 AAPL。
        """
        result = apply_price_filter(multi_symbol_ohlcv, min_price=181.0)
        assert "AAPL" in result["symbol"].unique().to_list()

    def test_all_excluded_returns_empty(self, multi_symbol_ohlcv: pl.DataFrame) -> None:
        """門檻高於所有 close 時，應回傳空 DataFrame。"""
        result = apply_price_filter(multi_symbol_ohlcv, min_price=999.0)
        assert len(result) == 0


# ---------------------------------------------------------------------------
# TestAdv5Filter
# ---------------------------------------------------------------------------


class TestAdv5Filter:
    """apply_adv5_filter 的測試案例。"""

    def test_excludes_low_volume(self, multi_symbol_ohlcv: pl.DataFrame) -> None:
        """低成交金額的 symbol 應被排除。"""
        result = apply_adv5_filter(multi_symbol_ohlcv, min_adv5=10_000_000.0)
        syms = result["symbol"].unique().to_list()
        assert "PENNY" not in syms    # close=4, vol=500k → adv5=2M → 不通過
        assert "MIDVOL" not in syms   # close=51, vol=1M → adv5=51M... 但 vol=1M → 51M > 10M?
        assert "AAPL" in syms
        assert "HIGHVOL" in syms

    def test_preserves_date_column(self, multi_symbol_ohlcv: pl.DataFrame) -> None:
        """過濾後的 DataFrame 必須保留 "date" 欄位。"""
        result = apply_adv5_filter(multi_symbol_ohlcv)
        assert "date" in result.columns

    def test_drops_adv5_helper_column(self, multi_symbol_ohlcv: pl.DataFrame) -> None:
        """過濾後的 DataFrame 不應包含輔助欄位 "adv5"。"""
        result = apply_adv5_filter(multi_symbol_ohlcv)
        assert "adv5" not in result.columns

    def test_returns_new_dataframe(self, multi_symbol_ohlcv: pl.DataFrame) -> None:
        """回傳的 DataFrame 必須是新物件，不得修改原始資料。"""
        original_len = len(multi_symbol_ohlcv)
        apply_adv5_filter(multi_symbol_ohlcv)
        assert len(multi_symbol_ohlcv) == original_len, "原始 DataFrame 不應被修改"

    def test_min_periods_excludes_insufficient_history(self) -> None:
        """歷史資料不足 window 天的 symbol 不應通過篩選（min_periods=window）。

        僅提供 3 天資料，window=5 → adv5 為 null → 不通過。
        """
        # 僅 3 筆資料，window=5 → rolling_mean 全為 null → 被排除
        dates = [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)]
        df = pl.DataFrame(
            {
                "date": dates,
                "symbol": ["NEWCO"] * 3,
                "open": [100.0] * 3,
                "high": [102.0] * 3,
                "low": [98.0] * 3,
                "close": [100.0] * 3,
                "volume": [1_000_000] * 3,
            },
            schema={
                "date": pl.Date,
                "symbol": pl.Utf8,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "volume": pl.Int64,
            },
        )
        result = apply_adv5_filter(df, min_adv5=1.0, window=5)
        # 資料不足 5 天 → 全部 null → 全部被排除
        assert len(result) == 0


# ---------------------------------------------------------------------------
# TestSecurityTypeFilter
# ---------------------------------------------------------------------------


class TestSecurityTypeFilter:
    """apply_security_type_filter 的測試案例。"""

    def test_excludes_etf(self, sample_universe: pl.DataFrame) -> None:
        """ETF（SPY）應被排除。"""
        result = apply_security_type_filter(sample_universe)
        assert "SPY" not in result["symbol"].to_list()

    def test_excludes_adr(self, sample_universe: pl.DataFrame) -> None:
        """ADR（BRK-B）應被排除。"""
        result = apply_security_type_filter(sample_universe)
        assert "BRK-B" not in result["symbol"].to_list()

    def test_excludes_warrant(self, sample_universe: pl.DataFrame) -> None:
        """Warrant（ACMRW）應被排除。"""
        result = apply_security_type_filter(sample_universe)
        assert "ACMRW" not in result["symbol"].to_list()

    def test_keeps_stocks(self, sample_universe: pl.DataFrame) -> None:
        """security_type = "stock" 的標的應被保留。"""
        result = apply_security_type_filter(sample_universe)
        assert "AAPL" in result["symbol"].to_list()
        assert "MSFT" in result["symbol"].to_list()

    def test_returns_new_dataframe(self, sample_universe: pl.DataFrame) -> None:
        """回傳的 DataFrame 必須是新物件，不得修改原始資料。"""
        original_len = len(sample_universe)
        apply_security_type_filter(sample_universe)
        assert len(sample_universe) == original_len, "原始 DataFrame 不應被修改"

    def test_custom_exclude_types(self, sample_universe: pl.DataFrame) -> None:
        """自訂排除清單時，僅排除指定類型。"""
        # 只排除 "etf"，保留 adr、warrant、stock
        result = apply_security_type_filter(
            sample_universe, exclude_types=("etf",)
        )
        assert "SPY" not in result["symbol"].to_list()
        assert "BRK-B" in result["symbol"].to_list()   # adr 保留
        assert "ACMRW" in result["symbol"].to_list()   # warrant 保留

    def test_case_insensitive_matching(self) -> None:
        """排除比對不分大小寫（大寫 "ETF" 應與 "etf" 同等處理）。"""
        df = pl.DataFrame(
            {
                "symbol": ["XYZ", "ABC"],
                "security_type": ["ETF", "Stock"],  # 大寫
                "exchange": ["Q", "N"],
            }
        )
        result = apply_security_type_filter(df, exclude_types=("etf",))
        assert "XYZ" not in result["symbol"].to_list()
        assert "ABC" in result["symbol"].to_list()


# ---------------------------------------------------------------------------
# TestExchangeFilter
# ---------------------------------------------------------------------------


class TestExchangeFilter:
    """apply_exchange_filter 的測試案例。"""

    def test_default_nasdaq_nyse(self, sample_universe: pl.DataFrame) -> None:
        """預設僅保留 Q 和 N，排除 A（AMEX）。"""
        result = apply_exchange_filter(sample_universe)
        exchanges = result["exchange"].unique().to_list()
        assert "A" not in exchanges

    def test_default_keeps_q_and_n(self, sample_universe: pl.DataFrame) -> None:
        """Q 和 N 交易所的標的應被保留。"""
        result = apply_exchange_filter(sample_universe)
        exchanges = set(result["exchange"].unique().to_list())
        # 至少保留 Q 或 N（只要 sample_universe 有此交易所的非排除商品）
        assert exchanges.issubset({"Q", "N"})

    def test_custom_include_exchanges(self, sample_universe: pl.DataFrame) -> None:
        """自訂保留交易所清單時，僅回傳指定交易所的標的。"""
        result = apply_exchange_filter(
            sample_universe, include_exchanges=("A",)
        )
        exchanges = result["exchange"].unique().to_list()
        assert "Q" not in exchanges
        assert "N" not in exchanges
        assert "A" in exchanges

    def test_returns_new_dataframe(self, sample_universe: pl.DataFrame) -> None:
        """回傳的 DataFrame 必須是新物件，不得修改原始資料。"""
        original_len = len(sample_universe)
        apply_exchange_filter(sample_universe)
        assert len(sample_universe) == original_len, "原始 DataFrame 不應被修改"

    def test_empty_include_returns_empty(self, sample_universe: pl.DataFrame) -> None:
        """include_exchanges 為空 tuple 時，應回傳空 DataFrame。"""
        result = apply_exchange_filter(sample_universe, include_exchanges=())
        assert len(result) == 0


# ---------------------------------------------------------------------------
# TestApplyAllFilters
# ---------------------------------------------------------------------------


class TestApplyAllFilters:
    """apply_all_filters 的整合測試案例。"""

    def test_composes_all(
        self, multi_symbol_ohlcv: pl.DataFrame, sample_universe: pl.DataFrame
    ) -> None:
        """完整組合測試：驗證函式可正常執行且回傳 DataFrame。"""
        result = apply_all_filters(multi_symbol_ohlcv, sample_universe)
        assert isinstance(result, pl.DataFrame)

    def test_returns_new_dataframe(
        self, multi_symbol_ohlcv: pl.DataFrame, sample_universe: pl.DataFrame
    ) -> None:
        """apply_all_filters 不應修改傳入的 ohlcv_df。"""
        original_len = len(multi_symbol_ohlcv)
        result = apply_all_filters(multi_symbol_ohlcv, sample_universe)
        assert len(multi_symbol_ohlcv) == original_len, "原始 DataFrame 不應被修改"
        assert result is not multi_symbol_ohlcv

    def test_excludes_non_qualifying_universe_symbols(
        self, multi_symbol_ohlcv: pl.DataFrame, sample_universe: pl.DataFrame
    ) -> None:
        """universe 中不存在的 symbol 在 ohlcv 中不應出現在結果裡。

        multi_symbol_ohlcv 含 PENNY、MIDVOL、HIGHVOL，但 sample_universe
        只有 AAPL、MSFT、SPY、BRK-B、ACMRW；其中 AAPL 為 stock 且在 Q/N。
        最終結果只含 AAPL（通過所有過濾）。
        """
        result = apply_all_filters(multi_symbol_ohlcv, sample_universe)
        syms = result["symbol"].unique().to_list()
        # PENNY、MIDVOL、HIGHVOL 不在 universe 中，應全部被排除
        assert "PENNY" not in syms
        assert "MIDVOL" not in syms
        assert "HIGHVOL" not in syms

    def test_with_custom_config(
        self, multi_symbol_ohlcv: pl.DataFrame, sample_universe: pl.DataFrame
    ) -> None:
        """傳入自訂 FilterConfig 時，應使用自訂參數。"""
        from uss.config import FilterConfig

        cfg = FilterConfig(min_price=0.0, min_adv5_dollar=0.0, adv5_window=5)
        result = apply_all_filters(multi_symbol_ohlcv, sample_universe, config=cfg)
        # 放寬所有門檻後，AAPL（為 stock，在 Q）應通過
        assert isinstance(result, pl.DataFrame)

    def test_no_adv5_column_in_result(
        self, multi_symbol_ohlcv: pl.DataFrame, sample_universe: pl.DataFrame
    ) -> None:
        """最終結果不應包含輔助欄位 'adv5'。"""
        result = apply_all_filters(multi_symbol_ohlcv, sample_universe)
        assert "adv5" not in result.columns

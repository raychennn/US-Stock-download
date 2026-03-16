"""uss.universe 模組測試套件。

測試策略：
- classify_security_type：純函式，逐條規則驗證（order-matters）
- to_yf_symbol：純函式，slash→dash 轉換
- parse_nasdaqtraded：以最小合成文字驗證解析邏輯（不依賴網路）
- get_download_symbols：驗證 is_test 過濾
- load：驗證 FileNotFoundError 行為

所有網路呼叫（fetch_ftp / run）透過 monkeypatch 隔離。
"""
from __future__ import annotations

import textwrap
from pathlib import Path

import polars as pl
import pytest

from uss.universe import (
    classify_security_type,
    get_download_symbols,
    load,
    parse_nasdaqtraded,
    to_yf_symbol,
)


# ---------------------------------------------------------------------------
# TestSecurityTypeClassification
# ---------------------------------------------------------------------------


class TestSecurityTypeClassification:
    """驗證 classify_security_type 的規則優先順序與大小寫不敏感性。"""

    def test_common_stock(self) -> None:
        """一般股票 — 無任何關鍵字 → stock"""
        assert classify_security_type("AAPL", "Apple Inc. Common Stock") == "stock"

    def test_etf_by_name_etf_keyword(self) -> None:
        """ETF 關鍵字 → etf"""
        assert classify_security_type("SPY", "SPDR S&P 500 ETF Trust") == "etf"

    def test_etf_by_name_exchange_traded_fund(self) -> None:
        """Exchange Traded Fund 全名 → etf"""
        assert (
            classify_security_type(
                "IVV", "iShares Core S&P 500 Exchange Traded Fund"
            )
            == "etf"
        )

    def test_etf_case_insensitive(self) -> None:
        """ETF 關鍵字大小寫不敏感"""
        assert classify_security_type("FOO", "some exchange traded fund") == "etf"

    def test_adr_by_name(self) -> None:
        """ADR 關鍵字 → adr"""
        assert classify_security_type("BABA", "Alibaba Group ADR") == "adr"

    def test_american_depositary(self) -> None:
        """American Depositary 完整詞 → adr"""
        assert (
            classify_security_type(
                "TSM", "Taiwan Semiconductor American Depositary Shares"
            )
            == "adr"
        )

    def test_warrant_by_name(self) -> None:
        """Warrant 關鍵字 → warrant"""
        assert classify_security_type("ACMRW", "ACM Research Warrant") == "warrant"

    def test_warrants_plural_by_name(self) -> None:
        """Warrants（複數）關鍵字 → warrant"""
        assert classify_security_type("XYZW", "XYZ Corp Warrants") == "warrant"

    def test_warrant_by_suffix(self) -> None:
        """symbol 末尾為 W 且長度 > 4 → warrant（名稱無關鍵字）"""
        assert classify_security_type("SPACW", "SPAC Corp Class A") == "warrant"

    def test_short_symbol_no_suffix_heuristic(self) -> None:
        """symbol 長度 <= 4 不套用後綴啟發法 → stock"""
        # "AAPL" len=4，即使末尾是 L 也不做後綴判斷
        assert classify_security_type("AAPL", "Apple Inc.") == "stock"

    def test_right_by_name_space_right_space(self) -> None:
        """' Right ' 含兩側空格 → right"""
        assert classify_security_type("XYZR", "SPAC Corp Right ") == "right"

    def test_rights_by_name(self) -> None:
        """Rights（複數）→ right"""
        assert classify_security_type("XYZR", "SPAC Corp Rights") == "right"

    def test_right_by_suffix(self) -> None:
        """symbol 末尾為 R 且長度 > 4 → right"""
        assert classify_security_type("SPACR", "SPAC Corp Class A") == "right"

    def test_unit_by_name_space_unit_space(self) -> None:
        """' Unit ' 含空格 → unit"""
        assert classify_security_type("XYZU", "SPAC Corp Unit A") == "unit"

    def test_units_by_name(self) -> None:
        """Units（複數）→ unit"""
        assert classify_security_type("XYZU", "SPAC Corp Units") == "unit"

    def test_unit_by_suffix(self) -> None:
        """symbol 末尾為 U 且長度 > 4 → unit"""
        assert classify_security_type("SPACU", "SPAC Corp Class A") == "unit"

    def test_preferred_by_name(self) -> None:
        """Preferred 關鍵字 → preferred"""
        assert (
            classify_security_type("BAC-PL", "Bank of America Preferred Series L")
            == "preferred"
        )

    def test_preferred_pfd_keyword(self) -> None:
        """Pfd 縮寫 → preferred"""
        assert classify_security_type("METPRF", "Meta Pfd Series A") == "preferred"

    def test_note_by_name(self) -> None:
        """Note 關鍵字 → note"""
        assert classify_security_type("XYZN", "XYZ Corp Note Due 2030") == "note"

    def test_bond_by_name(self) -> None:
        """Bond 關鍵字 → bond"""
        assert classify_security_type("XYZB", "XYZ Corp Senior Bond") == "bond"

    def test_etf_takes_precedence_over_suffix(self) -> None:
        """ETF 名稱規則優先於後綴啟發法（規則第一條優先）"""
        # 即使 symbol 末尾為 W，名稱有 ETF 應歸類為 etf
        assert classify_security_type("ETFW", "Leveraged ETF Warrant") == "etf"

    def test_name_rules_before_suffix_heuristic(self) -> None:
        """名稱規則永遠比後綴啟發法優先"""
        # symbol MYWARW（>4），但名稱有 Warrant → 仍由名稱規則決定（warrant）
        assert classify_security_type("MYWARW", "My Company Warrant") == "warrant"


# ---------------------------------------------------------------------------
# TestYfSymbolConversion
# ---------------------------------------------------------------------------


class TestYfSymbolConversion:
    """驗證 NASDAQ symbol → Yahoo Finance symbol 轉換。"""

    def test_normal_unchanged(self) -> None:
        """一般 symbol 不做任何轉換"""
        assert to_yf_symbol("AAPL") == "AAPL"

    def test_slash_to_dash(self) -> None:
        """BRK/B → BRK-B"""
        assert to_yf_symbol("BRK/B") == "BRK-B"

    def test_multiple_slashes(self) -> None:
        """若 symbol 含多個斜線，全部替換"""
        assert to_yf_symbol("A/B/C") == "A-B-C"

    def test_symbol_without_slash_unchanged(self) -> None:
        """無斜線的 symbol 原樣輸出"""
        assert to_yf_symbol("MSFT") == "MSFT"


# ---------------------------------------------------------------------------
# TestParseNasdaqTraded
# ---------------------------------------------------------------------------

# 最小合成 nasdaqtraded.txt 內容
# 欄位：Nasdaq Traded|Symbol|Security Name|Listing Exchange|Market Category|
#        ETF|Round Lot Size|Test Issue|Financial Status|CQS Symbol|NASDAQ Symbol|NextShares
_MINIMAL_NASDAQTRADED = textwrap.dedent("""\
    Nasdaq Traded|Symbol|Security Name|Listing Exchange|Market Category|ETF|Round Lot Size|Test Issue|Financial Status|CQS Symbol|NASDAQ Symbol|NextShares
    Y|AAPL|Apple Inc. Common Stock|Q|Q|N|100|N|N|AAPL|AAPL|N
    Y|SPY|SPDR S&P 500 ETF Trust|N|N|Y|100|N|N|SPY|SPY|N
    Y|ZVZZT|Nasdaq Test Issue|Q|Q|N|100|Y|N|ZVZZT|ZVZZT|N
    Y|BRK/B|Berkshire Hathaway Class B|N|N|N|100|N|N|BRK/B|BRK/B|N
    File Creation Time: 0316202512:00
""")

_MULTI_EXCHANGE = textwrap.dedent("""\
    Nasdaq Traded|Symbol|Security Name|Listing Exchange|Market Category|ETF|Round Lot Size|Test Issue|Financial Status|CQS Symbol|NASDAQ Symbol|NextShares
    Y|AAPL|Apple Inc.|Q|Q|N|100|N|N|AAPL|AAPL|N
    Y|IBM|IBM Common Stock|N|N|N|100|N|N|IBM|IBM|N
    Y|GS|Goldman Sachs|A|N|N|100|N|N|GS|GS|N
    File Creation Time: 0316202512:00
""")


class TestParseNasdaqTraded:
    """驗證 parse_nasdaqtraded 的解析邏輯（純文字輸入，不依賴網路）。"""

    def test_parse_minimal_file_row_count(self) -> None:
        """Footer 行被排除後，應有 4 行資料（不含 header）"""
        df = parse_nasdaqtraded(_MINIMAL_NASDAQTRADED)
        assert len(df) == 4

    def test_parse_minimal_file_columns(self) -> None:
        """輸出 DataFrame 必須含有規定的欄位"""
        df = parse_nasdaqtraded(_MINIMAL_NASDAQTRADED)
        required = {"symbol", "yf_symbol", "name", "exchange", "security_type", "is_test"}
        assert required.issubset(set(df.columns))

    def test_aapl_classified_as_stock(self) -> None:
        """AAPL Common Stock → security_type='stock'"""
        df = parse_nasdaqtraded(_MINIMAL_NASDAQTRADED)
        row = df.filter(pl.col("symbol") == "AAPL")
        assert len(row) == 1
        assert row["security_type"][0] == "stock"

    def test_spy_classified_as_etf(self) -> None:
        """SPY SPDR S&P 500 ETF Trust → security_type='etf'"""
        df = parse_nasdaqtraded(_MINIMAL_NASDAQTRADED)
        row = df.filter(pl.col("symbol") == "SPY")
        assert len(row) == 1
        assert row["security_type"][0] == "etf"

    def test_is_test_flag_set(self) -> None:
        """ZVZZT Test Issue=Y → is_test=True"""
        df = parse_nasdaqtraded(_MINIMAL_NASDAQTRADED)
        row = df.filter(pl.col("symbol") == "ZVZZT")
        assert len(row) == 1
        assert row["is_test"][0] is True

    def test_normal_symbol_is_test_false(self) -> None:
        """一般 symbol → is_test=False"""
        df = parse_nasdaqtraded(_MINIMAL_NASDAQTRADED)
        row = df.filter(pl.col("symbol") == "AAPL")
        assert row["is_test"][0] is False

    def test_slash_symbol_yf_conversion(self) -> None:
        """BRK/B → yf_symbol='BRK-B'"""
        df = parse_nasdaqtraded(_MINIMAL_NASDAQTRADED)
        row = df.filter(pl.col("symbol") == "BRK/B")
        assert len(row) == 1
        assert row["yf_symbol"][0] == "BRK-B"

    def test_all_exchanges_retained(self) -> None:
        """Q=NASDAQ、N=NYSE、A=AMEX 都應保留（不在解析層過濾）"""
        df = parse_nasdaqtraded(_MULTI_EXCHANGE)
        exchanges = set(df["exchange"].to_list())
        assert exchanges == {"Q", "N", "A"}

    def test_footer_excluded(self) -> None:
        """File Creation Time footer 行不應出現在 symbol 欄位"""
        df = parse_nasdaqtraded(_MINIMAL_NASDAQTRADED)
        symbols = df["symbol"].to_list()
        assert not any("File Creation Time" in s for s in symbols)

    def test_schema_types(self) -> None:
        """is_test 欄位型別必須為 Boolean"""
        df = parse_nasdaqtraded(_MINIMAL_NASDAQTRADED)
        assert df.schema["is_test"] == pl.Boolean


# ---------------------------------------------------------------------------
# TestGetDownloadSymbols
# ---------------------------------------------------------------------------


class TestGetDownloadSymbols:
    """驗證 get_download_symbols 正確排除 test ticker。"""

    def test_test_tickers_excluded(self) -> None:
        """is_test=True 的 ticker（ZVZZT）不得出現在下載清單"""
        df = parse_nasdaqtraded(_MINIMAL_NASDAQTRADED)
        symbols = get_download_symbols(df)
        assert "ZVZZT" not in symbols

    def test_normal_tickers_included(self) -> None:
        """is_test=False 的 ticker 應出現在下載清單（以 yf_symbol 形式）"""
        df = parse_nasdaqtraded(_MINIMAL_NASDAQTRADED)
        symbols = get_download_symbols(df)
        assert "AAPL" in symbols
        assert "SPY" in symbols

    def test_returns_yf_symbol_format(self) -> None:
        """下載清單使用 yf_symbol（BRK/B → BRK-B）"""
        df = parse_nasdaqtraded(_MINIMAL_NASDAQTRADED)
        symbols = get_download_symbols(df)
        assert "BRK-B" in symbols
        assert "BRK/B" not in symbols

    def test_returns_list_type(self) -> None:
        """回傳型別必須為 list"""
        df = parse_nasdaqtraded(_MINIMAL_NASDAQTRADED)
        result = get_download_symbols(df)
        assert isinstance(result, list)


# ---------------------------------------------------------------------------
# TestLoad
# ---------------------------------------------------------------------------


class TestLoad:
    """驗證 load() 在 parquet 不存在時正確拋出 FileNotFoundError。"""

    def test_load_raises_when_missing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """universe.parquet 不存在時，load() 應拋出 FileNotFoundError"""
        import uss.config as cfg

        monkeypatch.setattr(cfg, "UNIVERSE_DIR", tmp_path)
        with pytest.raises(FileNotFoundError):
            load()

    def test_load_returns_dataframe_when_exists(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """universe.parquet 存在時，load() 應回傳 DataFrame"""
        import uss.config as cfg

        monkeypatch.setattr(cfg, "UNIVERSE_DIR", tmp_path)

        # 先寫入一個最小 parquet
        df = parse_nasdaqtraded(_MINIMAL_NASDAQTRADED)
        df.write_parquet(tmp_path / "universe.parquet")

        result = load()
        assert isinstance(result, pl.DataFrame)
        assert len(result) == 4

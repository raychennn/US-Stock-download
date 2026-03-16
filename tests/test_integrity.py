"""USS 資料品質檢查測試 — 覆蓋 rules Q1–Q7、Q10 及報告功能。

測試策略：
- 每條規則獨立驗證：乾淨資料 → pass；注射缺陷 → 精確偵測
- validate_symbol 整合：確認多規則組合結果正確
- generate_quality_summary：驗證輸出結構完整性
"""
from __future__ import annotations

from datetime import date

import polars as pl
import pytest

from uss.integrity import (
    _check_date_sorted,
    _check_duplicate_dates,
    _check_empty_or_missing,
    _check_extreme_return,
    _check_negative_prices,
    _check_negative_volume,
    _check_ohlc_consistency,
    generate_quality_summary,
    print_quality_report,
    validate_symbol,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def clean_ohlcv() -> pl.DataFrame:
    """乾淨的 5 日 OHLCV 資料（含 symbol 欄），無任何品質問題。"""
    return pl.DataFrame(
        {
            "date": [
                date(2024, 1, 2),
                date(2024, 1, 3),
                date(2024, 1, 4),
                date(2024, 1, 5),
                date(2024, 1, 8),
            ],
            "open": [185.0, 186.0, 184.0, 185.5, 187.0],
            "high": [187.0, 188.0, 186.0, 187.5, 189.0],
            "low": [184.0, 185.0, 183.0, 184.5, 186.0],
            "close": [186.0, 187.0, 185.0, 186.5, 188.0],
            "volume": [50_000_000, 48_000_000, 55_000_000, 52_000_000, 60_000_000],
            "symbol": ["TEST"] * 5,
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )


# ---------------------------------------------------------------------------
# 乾淨資料：零問題
# ---------------------------------------------------------------------------


def test_clean_data_no_issues(clean_ohlcv: pl.DataFrame) -> None:
    """乾淨資料通過全部 10 條規則，issues DataFrame 為空。"""
    issues = validate_symbol(clean_ohlcv)
    assert issues.is_empty(), f"乾淨資料不應有任何問題，但發現：{issues}"


# ---------------------------------------------------------------------------
# Q1: 日期重複
# ---------------------------------------------------------------------------


def test_q1_duplicate_dates() -> None:
    """Q1: 含重複 date 的 DataFrame 應被偵測到。"""
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2), date(2024, 1, 2), date(2024, 1, 3)],
            "open": [100.0, 100.0, 101.0],
            "high": [102.0, 102.0, 103.0],
            "low": [99.0, 99.0, 100.0],
            "close": [101.0, 101.0, 102.0],
            "volume": [1_000_000, 1_000_000, 1_200_000],
            "symbol": ["DUPE"] * 3,
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )
    issues = _check_duplicate_dates(df)
    assert not issues.is_empty(), "應偵測到重複日期"
    assert (issues["check_id"] == "Q1_duplicate_dates").all()
    # 重複的那個日期應出現在 issues 中
    issue_dates = issues["date"].to_list()
    assert date(2024, 1, 2) in issue_dates


# ---------------------------------------------------------------------------
# Q2: 日期未遞增排序
# ---------------------------------------------------------------------------


def test_q2_unsorted_dates() -> None:
    """Q2: 日期非升冪排序應被偵測到。"""
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 3), date(2024, 1, 2), date(2024, 1, 5)],
            "open": [101.0, 100.0, 102.0],
            "high": [103.0, 102.0, 104.0],
            "low": [100.0, 99.0, 101.0],
            "close": [102.0, 101.0, 103.0],
            "volume": [1_000_000, 1_200_000, 1_100_000],
            "symbol": ["SORT"] * 3,
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )
    issues = _check_date_sorted(df)
    assert not issues.is_empty(), "應偵測到日期未排序"
    assert (issues["check_id"] == "Q2_unsorted_dates").all()


def test_q2_sorted_dates_pass() -> None:
    """Q2: 正確排序的日期不應觸發任何問題。"""
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)],
            "open": [100.0, 101.0, 102.0],
            "high": [102.0, 103.0, 104.0],
            "low": [99.0, 100.0, 101.0],
            "close": [101.0, 102.0, 103.0],
            "volume": [1_000_000, 1_200_000, 1_100_000],
            "symbol": ["OK"] * 3,
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )
    issues = _check_date_sorted(df)
    assert issues.is_empty()


# ---------------------------------------------------------------------------
# Q3: 負值價格
# ---------------------------------------------------------------------------


def test_q3_negative_price() -> None:
    """Q3: 負收盤價應被偵測到。"""
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2), date(2024, 1, 3)],
            "open": [100.0, 100.0],
            "high": [102.0, 102.0],
            "low": [99.0, 99.0],
            "close": [101.0, -1.0],  # 負值
            "volume": [1_000_000, 1_200_000],
            "symbol": ["NEG"] * 2,
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )
    issues = _check_negative_prices(df)
    assert not issues.is_empty(), "應偵測到負值收盤價"
    assert (issues["check_id"] == "Q3_negative_price").all()


# ---------------------------------------------------------------------------
# Q4: high < low（high 違反約束）
# ---------------------------------------------------------------------------


def test_q4_ohlc_high_less_than_low() -> None:
    """Q4: high < low 應被標記為 Q4_high_violation。"""
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2)],
            "open": [100.0],
            "high": [98.0],   # high < low — 明顯錯誤
            "low": [102.0],
            "close": [101.0],
            "volume": [1_000_000],
            "symbol": ["BAD"],
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )
    issues = _check_ohlc_consistency(df)
    assert not issues.is_empty(), "應偵測到 high < low"
    check_ids = issues["check_id"].to_list()
    assert "Q4_high_violation" in check_ids


# ---------------------------------------------------------------------------
# Q5: close > high（low 違反約束）
# ---------------------------------------------------------------------------


def test_q5_ohlc_close_outside_range() -> None:
    """Q5: close > high 應被標記（low 未必違規，但 high 有可能）。

    此測試注入 low > close（low 應是最小值），觸發 Q5_low_violation。
    """
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2)],
            "open": [100.0],
            "high": [110.0],
            "low": [105.0],   # low > open, close — low 違反
            "close": [101.0],
            "volume": [1_000_000],
            "symbol": ["BAD5"],
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )
    issues = _check_ohlc_consistency(df)
    assert not issues.is_empty(), "應偵測到 low > close"
    check_ids = issues["check_id"].to_list()
    assert "Q5_low_violation" in check_ids


# ---------------------------------------------------------------------------
# Q6: 負成交量
# ---------------------------------------------------------------------------


def test_q6_negative_volume() -> None:
    """Q6: 負成交量應被偵測到。"""
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2), date(2024, 1, 3)],
            "open": [100.0, 101.0],
            "high": [102.0, 103.0],
            "low": [99.0, 100.0],
            "close": [101.0, 102.0],
            "volume": [-500_000, 1_200_000],  # 第一列負成交量
            "symbol": ["NEGVOL"] * 2,
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )
    issues = _check_negative_volume(df)
    assert not issues.is_empty(), "應偵測到負成交量"
    assert (issues["check_id"] == "Q6_negative_volume").all()
    assert issues["date"].to_list() == [date(2024, 1, 2)]


# ---------------------------------------------------------------------------
# Q7: 空 DataFrame
# ---------------------------------------------------------------------------


def test_q7_empty_dataframe() -> None:
    """Q7a: 完全為空的 DataFrame 應被偵測到。"""
    df = pl.DataFrame(
        {
            "date": pl.Series([], dtype=pl.Date),
            "open": pl.Series([], dtype=pl.Float64),
            "high": pl.Series([], dtype=pl.Float64),
            "low": pl.Series([], dtype=pl.Float64),
            "close": pl.Series([], dtype=pl.Float64),
            "volume": pl.Series([], dtype=pl.Int64),
            "symbol": pl.Series([], dtype=pl.Utf8),
        }
    )
    issues = _check_empty_or_missing(df)
    assert not issues.is_empty(), "空 DataFrame 應觸發 Q7"
    assert (issues["check_id"] == "Q7_empty_dataframe").all()


def test_q7_single_row_flagged() -> None:
    """Q7b: 只有 1 列的資料應被標記（警告等級）。"""
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2)],
            "open": [100.0],
            "high": [102.0],
            "low": [99.0],
            "close": [101.0],
            "volume": [1_000_000],
            "symbol": ["SINGLE"],
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )
    issues = _check_empty_or_missing(df)
    assert not issues.is_empty(), "單列資料應觸發 Q7b"
    check_ids = issues["check_id"].to_list()
    assert "Q7_single_row" in check_ids


def test_q7_missing_columns() -> None:
    """Q7c: 缺少必要欄位（如 volume）應被偵測到。"""
    # 故意省略 volume 欄
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2), date(2024, 1, 3)],
            "open": [100.0, 101.0],
            "high": [102.0, 103.0],
            "low": [99.0, 100.0],
            "close": [101.0, 102.0],
            # volume 缺失
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
        },
    )
    issues = _check_empty_or_missing(df)
    assert not issues.is_empty(), "缺少 volume 欄應觸發 Q7c"
    check_ids = issues["check_id"].to_list()
    assert "Q7_missing_columns" in check_ids


# ---------------------------------------------------------------------------
# Q10: 極端單日報酬率
# ---------------------------------------------------------------------------


def test_q10_extreme_return() -> None:
    """Q10: 單日漲幅 900%（10→100）應被偵測到。"""
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)],
            "open": [10.0, 100.0, 102.0],
            "high": [11.0, 105.0, 104.0],
            "low": [9.0, 98.0, 100.0],
            "close": [10.0, 100.0, 103.0],  # 2024-01-03 漲幅 = (100-10)/10 = 9.0 = 900%
            "volume": [1_000_000, 2_000_000, 1_500_000],
            "symbol": ["ROCKET"] * 3,
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )
    issues = _check_extreme_return(df)
    assert not issues.is_empty(), "900% 漲幅應觸發 Q10"
    assert (issues["check_id"] == "Q10_extreme_return").all()
    # 日期應為 2024-01-03（漲幅發生的那天）
    assert date(2024, 1, 3) in issues["date"].to_list()


def test_q10_extreme_drop() -> None:
    """Q10: 單日跌幅超過 -90% 應被偵測到。"""
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2), date(2024, 1, 3)],
            "open": [100.0, 5.0],
            "high": [101.0, 6.0],
            "low": [4.0, 4.0],
            "close": [100.0, 5.0],   # 跌幅 = (5-100)/100 = -0.95 < -0.90
            "volume": [1_000_000, 2_000_000],
            "symbol": ["DROP"] * 2,
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )
    issues = _check_extreme_return(df)
    assert not issues.is_empty(), "-95% 跌幅應觸發 Q10"
    assert (issues["check_id"] == "Q10_extreme_return").all()


def test_q10_borderline_return_passes() -> None:
    """Q10: 恰好在閾值邊界（899.9%）的漲幅不應觸發。"""
    # close 從 10 漲到 99.99 = 899.9% < 900% — 不觸發
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2), date(2024, 1, 3)],
            "open": [10.0, 99.0],
            "high": [11.0, 100.0],
            "low": [9.0, 98.0],
            "close": [10.0, 99.99],
            "volume": [1_000_000, 2_000_000],
            "symbol": ["BORDER"] * 2,
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )
    issues = _check_extreme_return(df)
    assert issues.is_empty(), "899.9% 不超過閾值，不應觸發 Q10"


# ---------------------------------------------------------------------------
# validate_symbol: 整合測試
# ---------------------------------------------------------------------------


def test_validate_symbol_multiple_violations() -> None:
    """validate_symbol 能同時偵測多條規則的問題。"""
    # 注入：重複日期（Q1） + 負成交量（Q6）
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2), date(2024, 1, 2), date(2024, 1, 3)],
            "open": [100.0, 100.0, 101.0],
            "high": [102.0, 102.0, 103.0],
            "low": [99.0, 99.0, 100.0],
            "close": [101.0, 101.0, 102.0],
            "volume": [1_000_000, -500_000, 1_200_000],
            "symbol": ["MULTI"] * 3,
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )
    issues = validate_symbol(df)
    check_ids = set(issues["check_id"].to_list())
    assert "Q1_duplicate_dates" in check_ids, "應偵測到 Q1"
    assert "Q6_negative_volume" in check_ids, "應偵測到 Q6"


def test_validate_symbol_no_symbol_column() -> None:
    """validate_symbol 接受不含 symbol 欄的 DataFrame，使用 UNKNOWN 作為 fallback。"""
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2)],
            "open": [100.0],
            "high": [102.0],
            "low": [99.0],
            "close": [101.0],
            "volume": [1_000_000],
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
    # 只有 1 列 — 會觸發 Q7b，但不應 crash
    issues = validate_symbol(df)
    # 無論是否有問題，symbol 欄不能缺少
    assert "symbol" in issues.columns
    # fallback symbol 應為 UNKNOWN
    if not issues.is_empty():
        assert issues["symbol"][0] == "UNKNOWN"


# ---------------------------------------------------------------------------
# generate_quality_summary：結構驗證
# ---------------------------------------------------------------------------


def test_quality_summary_structure() -> None:
    """generate_quality_summary 回傳 dict 包含所有必要頂層鍵。"""
    # 建立一個含兩種問題的 issues df
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2), date(2024, 1, 2), date(2024, 1, 3)],
            "open": [100.0, 100.0, 101.0],
            "high": [102.0, 102.0, 103.0],
            "low": [99.0, 99.0, 100.0],
            "close": [101.0, 101.0, -5.0],  # 負值 close（Q3）
            "volume": [1_000_000, 1_000_000, 1_200_000],  # 重複日期（Q1）
            "symbol": ["SUMM"] * 3,
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )
    issues = validate_symbol(df)
    summary = generate_quality_summary(issues)

    # 頂層鍵
    assert "total_issues" in summary
    assert "symbols_affected" in summary
    assert "by_check" in summary

    # 數值合理性
    assert isinstance(summary["total_issues"], int)
    assert summary["total_issues"] >= 0
    assert isinstance(summary["symbols_affected"], int)
    assert isinstance(summary["by_check"], dict)

    # 每個 check entry 應有 count 和 symbols
    for _check_id, stats in summary["by_check"].items():
        assert "count" in stats
        assert "symbols" in stats
        assert stats["count"] > 0
        assert stats["symbols"] > 0


def test_quality_summary_empty_issues() -> None:
    """乾淨資料的 issues 為空時，summary 所有計數應為 0。"""
    from uss.integrity import _empty_issues

    summary = generate_quality_summary(_empty_issues())
    assert summary["total_issues"] == 0
    assert summary["symbols_affected"] == 0
    assert summary["by_check"] == {}


def test_quality_summary_with_state() -> None:
    """提供 state dict 時，summary 應包含 coverage 鍵。"""
    from uss.integrity import _empty_issues

    state = {"universe_total": 5000, "downloaded_ok": 4800}
    summary = generate_quality_summary(_empty_issues(), state=state)
    assert "coverage" in summary
    assert summary["coverage"]["universe_total"] == 5000
    assert summary["coverage"]["downloaded_ok"] == 4800


# ---------------------------------------------------------------------------
# print_quality_report：煙霧測試（不 crash、能正確輸出）
# ---------------------------------------------------------------------------


def test_print_quality_report_no_crash(clean_ohlcv: pl.DataFrame, capsys: pytest.CaptureFixture) -> None:
    """print_quality_report 在無問題時不應 crash，且列印非空內容。"""
    issues = validate_symbol(clean_ohlcv)
    print_quality_report(issues)
    captured = capsys.readouterr()
    assert "USS" in captured.out
    assert "品質" in captured.out


def test_print_quality_report_with_issues(capsys: pytest.CaptureFixture) -> None:
    """print_quality_report 含問題時輸出包含規則代碼。"""
    df = pl.DataFrame(
        {
            "date": [date(2024, 1, 2), date(2024, 1, 2)],
            "open": [100.0, 100.0],
            "high": [102.0, 102.0],
            "low": [99.0, 99.0],
            "close": [101.0, 101.0],
            "volume": [1_000_000, 1_000_000],
            "symbol": ["RPT"] * 2,
        },
        schema={
            "date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "symbol": pl.Utf8,
        },
    )
    issues = validate_symbol(df)
    print_quality_report(issues)
    captured = capsys.readouterr()
    assert "Q1" in captured.out

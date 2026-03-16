"""USS 資料品質檢查 — 10 條規則 + 報告。

規則清單：
  Q1  日期不可重複
  Q2  日期必須遞增排序
  Q3  OHLC 不可為負值
  Q4  high >= max(open, close, low)
  Q5  low <= min(open, close, high)
  Q6  volume >= 0
  Q7  空資料、單列資料、欄位缺失
  Q10 單日 return > 900% 或 < -90%

規則 Q8（merge 去重）和 Q9（靜默節流）分別在 storage.py 與 downloader.py 中執行；
本模組的職責是「診斷」既有資料，而非在寫入時強制執行。

全部 check 函數均為 pure function（無 side effect），
回傳符合 ISSUES_SCHEMA 的 DataFrame。
"""
from __future__ import annotations

import logging
from pathlib import Path

import polars as pl

from uss.config import OHLCV_DIR, QualityConfig

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Issues DataFrame schema
# ---------------------------------------------------------------------------

ISSUES_SCHEMA: dict[str, pl.DataType] = {
    "symbol": pl.Utf8,
    "date": pl.Date,
    "check_id": pl.Utf8,
    "detail": pl.Utf8,
}
"""每條問題記錄的欄位定義。

- symbol: ticker symbol（檔名或 df 中的 symbol 欄）
- date:   問題所在的交易日（若規則無特定日期，填入 None）
- check_id: 規則代碼（如 "Q1_duplicate_dates"）
- detail:  人可讀的問題描述
"""

_EMPTY_ISSUES: pl.DataFrame = pl.DataFrame(
    {
        "symbol": pl.Series([], dtype=pl.Utf8),
        "date": pl.Series([], dtype=pl.Date),
        "check_id": pl.Series([], dtype=pl.Utf8),
        "detail": pl.Series([], dtype=pl.Utf8),
    }
)


def _empty_issues() -> pl.DataFrame:
    """回傳空的 issues DataFrame（符合 ISSUES_SCHEMA）。"""
    return _EMPTY_ISSUES.clone()


def _make_issues(
    symbol: str,
    dates: list,
    check_id: str,
    details: list[str],
) -> pl.DataFrame:
    """建立 issues DataFrame 的輔助函數（確保型別正確）。

    Args:
        symbol:   ticker symbol。
        dates:    問題日期列表（datetime.date 或 None）。
        check_id: 規則代碼。
        details:  問題描述列表。

    Returns:
        符合 ISSUES_SCHEMA 的 DataFrame。
    """
    n = len(dates)
    return pl.DataFrame(
        {
            "symbol": [symbol] * n,
            "date": pl.Series(dates, dtype=pl.Date),
            "check_id": [check_id] * n,
            "detail": details,
        }
    )


# ---------------------------------------------------------------------------
# 內部工具：從 DataFrame 取得 symbol 名稱
# ---------------------------------------------------------------------------


def _get_symbol(df: pl.DataFrame, fallback: str = "UNKNOWN") -> str:
    """從 df 的 'symbol' 欄取出第一個不為 None 的值；欄不存在時回傳 fallback。"""
    if "symbol" not in df.columns:
        return fallback
    col = df["symbol"].drop_nulls()
    if col.is_empty():
        return fallback
    return str(col[0])


# ---------------------------------------------------------------------------
# Rule Q1：日期不可重複
# ---------------------------------------------------------------------------


def _check_duplicate_dates(df: pl.DataFrame) -> pl.DataFrame:
    """Rule Q1: date 欄不可出現重複值。

    重複的 date 通常代表資料合併錯誤或來源資料問題。
    每個重複的日期都會產生一條 issue 記錄。

    Args:
        df: 單一 symbol 的 OHLCV DataFrame（可含 symbol 欄）。

    Returns:
        issues DataFrame；無問題時回傳空 DataFrame。
    """
    if "date" not in df.columns or df.is_empty():
        return _empty_issues()

    symbol = _get_symbol(df)

    # 找出出現超過一次的日期
    dup_dates = (
        df.select("date")
        .filter(pl.col("date").is_duplicated())
        .unique("date")
        .sort("date")
    )

    if dup_dates.is_empty():
        return _empty_issues()

    dates = dup_dates["date"].to_list()
    details = [f"日期重複出現（Q1）：{d}" for d in dates]
    return _make_issues(symbol, dates, "Q1_duplicate_dates", details)


# ---------------------------------------------------------------------------
# Rule Q2：日期必須遞增排序
# ---------------------------------------------------------------------------


def _check_date_sorted(df: pl.DataFrame) -> pl.DataFrame:
    """Rule Q2: date 欄必須嚴格遞增排序（每日唯一且升冪）。

    若 df 只有一列或零列，視為已排序（pass）。

    Args:
        df: 單一 symbol 的 OHLCV DataFrame。

    Returns:
        issues DataFrame；無問題時回傳空 DataFrame。
    """
    if "date" not in df.columns or len(df) < 2:
        return _empty_issues()

    symbol = _get_symbol(df)

    # diff() 計算相鄰日期差值，若存在 <= 0 的差值代表未排序
    diff_series = df["date"].diff()  # 第一個元素為 null

    # 找出差值 <= 0 的位置（跳過 null）
    # Polars 的 Date diff 回傳 Duration（毫秒），轉換為天數後比較
    # 使用 shift 比較相鄰元素以避免 duration 型別問題
    prev_dates = df["date"].shift(1)  # 前一個 date
    curr_dates = df["date"]

    # 找出 curr <= prev 的位置（index 從 1 開始，因為 index 0 沒有前一個）
    is_not_ascending = (curr_dates <= prev_dates).fill_null(False)

    bad_indices = is_not_ascending.arg_true().to_list()

    if not bad_indices:
        return _empty_issues()

    bad_dates = [df["date"][i] for i in bad_indices]
    details = [
        f"日期未遞增（Q2）：index={i}，date={df['date'][i]}，前一個 date={df['date'][i - 1]}"
        for i in bad_indices
    ]
    return _make_issues(symbol, bad_dates, "Q2_unsorted_dates", details)


# ---------------------------------------------------------------------------
# Rule Q3：OHLC 不可為負值
# ---------------------------------------------------------------------------


def _check_negative_prices(df: pl.DataFrame) -> pl.DataFrame:
    """Rule Q3: open / high / low / close 不可為負值（< 0）。

    Args:
        df: 單一 symbol 的 OHLCV DataFrame。

    Returns:
        issues DataFrame；無問題時回傳空 DataFrame。
    """
    price_cols = ["open", "high", "low", "close"]
    present_price_cols = [c for c in price_cols if c in df.columns]

    if not present_price_cols or df.is_empty():
        return _empty_issues()

    symbol = _get_symbol(df)
    all_issues: list[pl.DataFrame] = []

    for col_name in present_price_cols:
        bad = df.filter(pl.col(col_name) < 0)
        if bad.is_empty():
            continue

        dates = bad["date"].to_list() if "date" in bad.columns else [None] * len(bad)
        details = [
            f"負值（Q3）：{col_name}={bad[col_name][i]:.6f}"
            for i in range(len(bad))
        ]
        all_issues.append(_make_issues(symbol, dates, "Q3_negative_price", details))

    if not all_issues:
        return _empty_issues()

    return pl.concat(all_issues)


# ---------------------------------------------------------------------------
# Rules Q4 + Q5：OHLC 一致性
# ---------------------------------------------------------------------------


def _check_ohlc_consistency(df: pl.DataFrame) -> pl.DataFrame:
    """Rules Q4+Q5: OHLC 關係約束。

    Q4: high >= max(open, close, low)
    Q5: low  <= min(open, close, high)

    Args:
        df: 單一 symbol 的 OHLCV DataFrame。

    Returns:
        issues DataFrame；無問題時回傳空 DataFrame。
    """
    required = ["open", "high", "low", "close"]
    if not all(c in df.columns for c in required) or df.is_empty():
        return _empty_issues()

    symbol = _get_symbol(df)
    all_issues: list[pl.DataFrame] = []

    # Q4: high 必須 >= open, close, low
    q4_bad = df.filter(
        (pl.col("high") < pl.col("open"))
        | (pl.col("high") < pl.col("close"))
        | (pl.col("high") < pl.col("low"))
    )
    if not q4_bad.is_empty():
        dates = q4_bad["date"].to_list() if "date" in q4_bad.columns else [None] * len(q4_bad)
        details = [
            f"high({q4_bad['high'][i]:.4f}) < max(O={q4_bad['open'][i]:.4f},"
            f"C={q4_bad['close'][i]:.4f},L={q4_bad['low'][i]:.4f})（Q4）"
            for i in range(len(q4_bad))
        ]
        all_issues.append(_make_issues(symbol, dates, "Q4_high_violation", details))

    # Q5: low 必須 <= open, close, high
    q5_bad = df.filter(
        (pl.col("low") > pl.col("open"))
        | (pl.col("low") > pl.col("close"))
        | (pl.col("low") > pl.col("high"))
    )
    if not q5_bad.is_empty():
        dates = q5_bad["date"].to_list() if "date" in q5_bad.columns else [None] * len(q5_bad)
        details = [
            f"low({q5_bad['low'][i]:.4f}) > min(O={q5_bad['open'][i]:.4f},"
            f"C={q5_bad['close'][i]:.4f},H={q5_bad['high'][i]:.4f})（Q5）"
            for i in range(len(q5_bad))
        ]
        all_issues.append(_make_issues(symbol, dates, "Q5_low_violation", details))

    if not all_issues:
        return _empty_issues()

    return pl.concat(all_issues)


# ---------------------------------------------------------------------------
# Rule Q6：volume >= 0
# ---------------------------------------------------------------------------


def _check_negative_volume(df: pl.DataFrame) -> pl.DataFrame:
    """Rule Q6: volume 不可為負值（< 0）。

    Args:
        df: 單一 symbol 的 OHLCV DataFrame。

    Returns:
        issues DataFrame；無問題時回傳空 DataFrame。
    """
    if "volume" not in df.columns or df.is_empty():
        return _empty_issues()

    symbol = _get_symbol(df)

    # volume 為 Int64，直接比較
    bad = df.filter(pl.col("volume") < 0)
    if bad.is_empty():
        return _empty_issues()

    dates = bad["date"].to_list() if "date" in bad.columns else [None] * len(bad)
    details = [f"負成交量（Q6）：volume={bad['volume'][i]}" for i in range(len(bad))]
    return _make_issues(symbol, dates, "Q6_negative_volume", details)


# ---------------------------------------------------------------------------
# Rule Q7：空資料、單列資料、欄位缺失
# ---------------------------------------------------------------------------


def _check_empty_or_missing(df: pl.DataFrame) -> pl.DataFrame:
    """Rule Q7: 結構層級的完整性檢查。

    Q7a: DataFrame 完全為空（0 列）。
    Q7b: 只有 1 列資料（無法計算日期連續性等）。
    Q7c: OHLCV_COLUMNS 中有欄位缺失。

    Args:
        df: 單一 symbol 的 OHLCV DataFrame。

    Returns:
        issues DataFrame；無問題時回傳空 DataFrame。
    """
    from uss.config import OHLCV_COLUMNS  # 避免循環 import（此處安全）

    symbol = _get_symbol(df)
    all_issues: list[pl.DataFrame] = []

    # Q7a: 空 DataFrame
    if df.is_empty():
        all_issues.append(
            _make_issues(
                symbol,
                [None],
                "Q7_empty_dataframe",
                ["DataFrame 完全為空（0 列）（Q7a）"],
            )
        )
        # 空 df 無法做後續欄位檢查，直接回傳
        return pl.concat(all_issues)

    # Q7b: 單列資料（合法但限制後續分析能力，標記為警告）
    if len(df) == 1:
        date_val = df["date"][0] if "date" in df.columns else None
        all_issues.append(
            _make_issues(
                symbol,
                [date_val],
                "Q7_single_row",
                ["資料只有 1 列，無法計算日期連續性或報酬率（Q7b）"],
            )
        )

    # Q7c: 必要欄位缺失
    missing_cols = [c for c in OHLCV_COLUMNS if c not in df.columns]
    if missing_cols:
        all_issues.append(
            _make_issues(
                symbol,
                [None],
                "Q7_missing_columns",
                [f"缺少必要欄位（Q7c）：{missing_cols}"],
            )
        )

    if not all_issues:
        return _empty_issues()

    return pl.concat(all_issues)


# ---------------------------------------------------------------------------
# Rule Q10：單日報酬率極端值
# ---------------------------------------------------------------------------


def _check_extreme_return(
    df: pl.DataFrame,
    cfg: QualityConfig | None = None,
) -> pl.DataFrame:
    """Rule Q10: 單日 close-to-close 報酬率超出合理範圍。

    預設閾值（來自 QualityConfig）：
    - 漲幅：> 900%（9.0 倍）
    - 跌幅：< -90%（-0.90）

    Args:
        df:  單一 symbol 的 OHLCV DataFrame（必須含 close 與 date）。
        cfg: QualityConfig 實例；None 時使用預設值。

    Returns:
        issues DataFrame；無問題時回傳空 DataFrame。
    """
    if "close" not in df.columns or len(df) < 2:
        return _empty_issues()

    resolved_cfg = cfg if cfg is not None else QualityConfig()
    symbol = _get_symbol(df)

    # 計算 pct_change：(curr - prev) / prev
    pct_change = df["close"].pct_change()  # 第一個元素為 null

    max_ret = resolved_cfg.max_daily_return    # 例如 9.0（900%）
    min_ret = resolved_cfg.min_daily_return    # 例如 -0.90

    # 找出超出範圍的 index
    n = len(pct_change)
    bad_rows = []
    for i in range(1, n):  # index 0 的 pct_change 是 null
        val = pct_change[i]
        if val is None:
            continue
        if val >= max_ret or val < min_ret:
            bad_rows.append((i, val))

    if not bad_rows:
        return _empty_issues()

    dates = [df["date"][i] if "date" in df.columns else None for i, _ in bad_rows]
    details = [
        f"極端報酬率（Q10）：{v * 100:.1f}%，close={df['close'][i]:.4f}"
        for i, v in bad_rows
    ]
    return _make_issues(symbol, dates, "Q10_extreme_return", details)


# ---------------------------------------------------------------------------
# validate_symbol — 執行全部規則
# ---------------------------------------------------------------------------


def validate_symbol(
    df: pl.DataFrame,
    cfg: QualityConfig | None = None,
) -> pl.DataFrame:
    """對單一 symbol 的 DataFrame 執行全部品質規則，回傳 issues DataFrame。

    執行順序：Q7（結構）→ Q1 → Q2 → Q3 → Q4/Q5 → Q6 → Q10。
    Q7 在最前執行，因為其他規則依賴欄位存在。

    Args:
        df:  單一 symbol 的 OHLCV DataFrame（可含 symbol 欄）。
        cfg: QualityConfig 實例；None 時使用預設值。

    Returns:
        符合 ISSUES_SCHEMA 的 issues DataFrame；無問題時回傳空 DataFrame。
    """
    checks = [
        _check_empty_or_missing(df),
        _check_duplicate_dates(df),
        _check_date_sorted(df),
        _check_negative_prices(df),
        _check_ohlc_consistency(df),
        _check_negative_volume(df),
        _check_extreme_return(df, cfg),
    ]

    non_empty = [c for c in checks if not c.is_empty()]
    if not non_empty:
        return _empty_issues()

    return pl.concat(non_empty)


# ---------------------------------------------------------------------------
# validate_all — 批次驗證目錄下所有 symbol
# ---------------------------------------------------------------------------


def validate_all(
    ohlcv_dir: Path | None = None,
    cfg: QualityConfig | None = None,
) -> pl.DataFrame:
    """遍歷 ohlcv_dir 下所有 .parquet 檔案，對每個 symbol 執行 validate_symbol。

    symbol 名稱從檔名（stem）推導；若 parquet 中有 'symbol' 欄，
    以 parquet 中的值為準。

    Args:
        ohlcv_dir: parquet 檔案目錄；None 時使用 config.OHLCV_DIR。
        cfg:       QualityConfig 實例；None 時使用預設值。

    Returns:
        所有 symbol 的 issues 合併 DataFrame；無問題時回傳空 DataFrame。
    """
    resolved_dir = ohlcv_dir if ohlcv_dir is not None else OHLCV_DIR

    if not resolved_dir.exists():
        logger.warning("validate_all: 目錄不存在：%s", resolved_dir)
        return _empty_issues()

    parquet_files = sorted(resolved_dir.glob("*.parquet"))
    if not parquet_files:
        logger.info("validate_all: 目錄中無任何 .parquet 檔案：%s", resolved_dir)
        return _empty_issues()

    all_results: list[pl.DataFrame] = []

    for parquet_path in parquet_files:
        symbol = parquet_path.stem
        try:
            df = pl.read_parquet(parquet_path)
            # 若 df 沒有 symbol 欄，加入以便 check 函數識別
            if "symbol" not in df.columns:
                df = df.with_columns(pl.lit(symbol).alias("symbol"))
            issues = validate_symbol(df, cfg)
            if not issues.is_empty():
                all_results.append(issues)
        except Exception as exc:
            logger.error(
                "validate_all: 讀取或驗證失敗（symbol=%s，路徑=%s）：%s",
                symbol,
                parquet_path,
                exc,
                exc_info=True,
            )
            # 即使單一檔案失敗，繼續處理其餘檔案
            all_results.append(
                _make_issues(
                    symbol,
                    [None],
                    "Q_READ_ERROR",
                    [f"無法讀取檔案：{exc}"],
                )
            )

    if not all_results:
        return _empty_issues()

    return pl.concat(all_results)


# ---------------------------------------------------------------------------
# generate_quality_summary
# ---------------------------------------------------------------------------


def generate_quality_summary(
    issues: pl.DataFrame,
    state: dict | None = None,
) -> dict:
    """從 issues DataFrame 生成結構化摘要 dict。

    Args:
        issues: validate_symbol / validate_all 回傳的 issues DataFrame。
        state:  可選的下載狀態 dict（包含 universe_total、downloaded_ok 等資訊）。

    Returns:
        結構化摘要 dict，包含：
        - total_issues: int
        - symbols_affected: int
        - by_check: dict[check_id → {"count": int, "symbols": int}]
        - coverage: dict（若 state 不為 None）
    """
    total_issues = len(issues)
    symbols_affected = 0 if issues.is_empty() else issues["symbol"].n_unique()

    # 按 check_id 彙總
    by_check: dict[str, dict[str, int]] = {}
    if not issues.is_empty():
        agg = (
            issues.group_by("check_id")
            .agg(
                pl.len().alias("count"),
                pl.col("symbol").n_unique().alias("symbols"),
            )
            .sort("check_id")
        )
        for row in agg.iter_rows(named=True):
            by_check[row["check_id"]] = {
                "count": row["count"],
                "symbols": row["symbols"],
            }

    summary: dict = {
        "total_issues": total_issues,
        "symbols_affected": symbols_affected,
        "by_check": by_check,
    }

    # 若提供 state，加入覆蓋率統計
    if state is not None:
        coverage: dict[str, int] = {}
        if "universe_total" in state:
            coverage["universe_total"] = int(state["universe_total"])
        if "downloaded_ok" in state:
            coverage["downloaded_ok"] = int(state["downloaded_ok"])
        if "symbols_with_issues" in state:
            coverage["symbols_with_issues"] = int(state["symbols_with_issues"])
        else:
            # 從 issues 推算
            coverage["symbols_with_issues"] = symbols_affected
        summary["coverage"] = coverage

    return summary


# ---------------------------------------------------------------------------
# print_quality_report
# ---------------------------------------------------------------------------


def print_quality_report(
    issues: pl.DataFrame,
    state: dict | None = None,
) -> None:
    """將品質摘要以人可讀的格式列印至 stdout。

    Args:
        issues: validate_symbol / validate_all 回傳的 issues DataFrame。
        state:  可選的下載狀態 dict（傳入 generate_quality_summary）。
    """
    summary = generate_quality_summary(issues, state)

    print("=" * 60)
    print("USS 資料品質報告")
    print("=" * 60)
    print(f"問題總數       : {summary['total_issues']}")
    print(f"受影響 symbol  : {summary['symbols_affected']}")

    if summary.get("coverage"):
        cov = summary["coverage"]
        print()
        print("覆蓋率統計：")
        for k, v in cov.items():
            print(f"  {k}: {v}")

    by_check = summary["by_check"]
    if by_check:
        print()
        print("按規則分類：")
        for check_id, stats in sorted(by_check.items()):
            print(
                f"  {check_id:<35} count={stats['count']:>5}  "
                f"symbols={stats['symbols']:>5}"
            )
    else:
        print()
        print("無任何品質問題。")

    print("=" * 60)

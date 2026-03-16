"""USS 查詢時過濾器 — 價格、流動性、商品類型、交易所。

所有函式皆為純函式（pure function）：接收 DataFrame，回傳新的 DataFrame，
絕不就地修改（mutate）傳入的物件。
"""
from __future__ import annotations

import polars as pl

import uss.config as _cfg
from uss.config import FilterConfig

# Single source of truth: FilterConfig.exclude_security_types（config.py）
# 不在此處重複定義，避免與 config 不同步


def apply_price_filter(
    df: pl.DataFrame,
    *,
    min_price: float = 15.0,
    price_col: str = "close",
) -> pl.DataFrame:
    """過濾收盤價低於門檻的列。

    Args:
        df: 含有 OHLCV 欄位的 DataFrame。
        min_price: 最低收盤價門檻（美元），預設 15.0。
        price_col: 用於比較的價格欄位名稱，預設 "close"。

    Returns:
        僅保留 price_col >= min_price 的新 DataFrame。
    """
    return df.filter(pl.col(price_col) >= min_price)


def apply_adv5_filter(
    df: pl.DataFrame,
    *,
    min_adv5: float = 10_000_000.0,
    window: int = 5,
) -> pl.DataFrame:
    """依 5 日平均成交金額（ADV5）過濾，排除低流動性標的。

    重要排序限制：
    必須在呼叫 rolling_mean().over("symbol") 之前，先依 (symbol, date) 排序。
    未排序的資料會產生「靜默錯誤值」——Polars 不會拋出例外，但計算結果錯誤。

    min_periods=window（而非 1）：避免將歷史資料不足的新上市標的誤判為通過篩選。

    Args:
        df: 含有 "symbol"、"close"、"volume"、"date" 欄位的 OHLCV DataFrame。
        min_adv5: 最低 5 日平均成交金額（美元），預設 10,000,000。
        window: 滾動視窗天數，預設 5。

    Returns:
        僅保留 adv5 >= min_adv5 的新 DataFrame（輔助欄位 "adv5" 已移除）。
    """
    return (
        df.sort(["symbol", "date"])
        .with_columns(
            (pl.col("close") * pl.col("volume").cast(pl.Float64))
            .rolling_mean(window_size=window, min_samples=window)
            .over("symbol")
            .alias("adv5")
        )
        .filter(pl.col("adv5") >= min_adv5)
        .drop("adv5")
    )


def apply_security_type_filter(
    universe_df: pl.DataFrame,
    *,
    exclude_types: tuple[str, ...] | None = None,
) -> pl.DataFrame:
    """排除指定商品類型，回傳過濾後的 universe DataFrame。

    預設排除：etf、adr、warrant、right、unit、preferred、note、bond。
    比較時忽略大小寫（統一轉小寫後比對），避免大小寫不一致造成漏篩。

    Args:
        universe_df: 含有 "security_type" 欄位的 universe DataFrame。
        exclude_types: 要排除的商品類型 tuple；None 表示使用預設清單。

    Returns:
        排除指定商品類型後的新 DataFrame。
    """
    types_to_exclude = exclude_types if exclude_types is not None else FilterConfig().exclude_security_types
    # 轉小寫後比對，確保不因資料大小寫差異而漏篩
    return universe_df.filter(
        ~pl.col("security_type").str.to_lowercase().is_in(list(types_to_exclude))
    )


def apply_exchange_filter(
    universe_df: pl.DataFrame,
    *,
    include_exchanges: tuple[str, ...] = _cfg.DEFAULT_EXCHANGES,
) -> pl.DataFrame:
    """僅保留指定交易所的標的。

    預設保留 Q（NASDAQ）與 N（NYSE），排除 A（AMEX）等其他交易所。

    Args:
        universe_df: 含有 "exchange" 欄位的 universe DataFrame。
        include_exchanges: 要保留的交易所代碼 tuple，預設 ("Q", "N")。

    Returns:
        僅包含指定交易所標的的新 DataFrame。
    """
    return universe_df.filter(pl.col("exchange").is_in(list(include_exchanges)))


def apply_all_filters(
    ohlcv_df: pl.DataFrame,
    universe_df: pl.DataFrame,
    *,
    config: FilterConfig | None = None,
) -> pl.DataFrame:
    """組合所有過濾器，回傳完整過濾後的 OHLCV DataFrame。

    資料依賴關係：
    - 價格、ADV5 過濾器作用於 ohlcv_df
    - 商品類型、交易所過濾器作用於 universe_df
    - 最後以符合條件的 symbol 清單聯結 ohlcv_df

    執行步驟：
    1. 套用商品類型過濾 → 取得符合條件的 symbol 集合
    2. 套用交易所過濾 → 進一步縮小 symbol 集合
    3. 將 ohlcv_df 過濾為僅含符合 symbol 的資料
    4. 套用價格過濾
    5. 套用 ADV5 過濾

    Args:
        ohlcv_df: 含有 OHLCV 欄位的 DataFrame。
        universe_df: 含有 "symbol"、"security_type"、"exchange" 欄位的 universe DataFrame。
        config: 過濾參數設定；None 時使用 FilterConfig 預設值。

    Returns:
        通過所有過濾條件的新 OHLCV DataFrame。
    """
    cfg = config if config is not None else FilterConfig()

    # 步驟一：商品類型過濾
    filtered_universe = apply_security_type_filter(
        universe_df,
        exclude_types=cfg.exclude_security_types,
    )

    # 步驟二：交易所過濾（僅當 "exchange" 欄位存在時執行）
    if "exchange" in filtered_universe.columns:
        filtered_universe = apply_exchange_filter(filtered_universe)

    # 步驟三：取得符合條件的 symbol 集合，過濾 ohlcv_df
    qualifying_symbols = filtered_universe["symbol"].unique().to_list()
    filtered_ohlcv = ohlcv_df.filter(pl.col("symbol").is_in(qualifying_symbols))

    # 步驟四：價格過濾
    filtered_ohlcv = apply_price_filter(filtered_ohlcv, min_price=cfg.min_price)

    # 步驟五：ADV5 過濾
    filtered_ohlcv = apply_adv5_filter(
        filtered_ohlcv,
        min_adv5=cfg.min_adv5_dollar,
        window=cfg.adv5_window,
    )

    return filtered_ohlcv

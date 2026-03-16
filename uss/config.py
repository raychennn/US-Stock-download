"""USS 全域設定 — 所有路徑、閾值、參數的唯一來源。

規則：
- 所有路徑與閾值必須從此模組匯入，禁止在其他模組硬編碼。
- dataclass 一律使用 frozen=True，確保設定不可變。
- 路徑變數（DATA_DIR 等）宣告為 Path（非 Final），以支援測試中的 monkeypatch。
"""
from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Final

import polars as pl

# ---------------------------------------------------------------------------
# 專案根目錄與資料目錄
# ---------------------------------------------------------------------------

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
"""USS 專案根目錄（包含 pyproject.toml 的目錄）。"""

DATA_DIR: Path = PROJECT_ROOT / "data"
"""所有資料檔的根目錄，整個目錄已加入 .gitignore。"""

OHLCV_DIR: Path = DATA_DIR / "ohlcv"
"""每個 symbol 的日線 OHLCV parquet 檔存放目錄。"""

CONSOLIDATED_DIR: Path = DATA_DIR / "consolidated"
"""截面掃描用的合併 snapshot 目錄。"""

BENCHMARK_DIR: Path = DATA_DIR / "benchmarks"
"""QQQ、^GSPC 等 benchmark 指數資料目錄。"""

UNIVERSE_DIR: Path = DATA_DIR / "universe"
"""NASDAQ FTP 下載的上市清單快取目錄。"""

STATE_DIR: Path = DATA_DIR / "state"
"""每個 symbol 的下載狀態記錄（JSON）目錄。"""

QUALITY_DIR: Path = DATA_DIR / "quality"
"""品質檢查報告輸出目錄。"""

TMP_DIR: Path = DATA_DIR / "tmp"
"""原子寫入暫存目錄，與 target 同一 filesystem 以支援 os.replace()。"""

LOGS_DIR: Path = PROJECT_ROOT / "logs"
"""結構化日誌輸出目錄。"""

# ---------------------------------------------------------------------------
# OHLCV Schema
# ---------------------------------------------------------------------------

OHLCV_COLUMNS: Final[dict[str, pl.DataType]] = {
    "date": pl.Date,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Int64,
}
"""OHLCV parquet 的 canonical schema。所有寫入前必須驗證欄位名稱與型別。

- date：交易日（Date，非 Datetime）
- open / high / low / close：調整後價格（auto_adjust=True），Float64
- volume：成交量，Int64
"""

# ---------------------------------------------------------------------------
# Parquet 儲存設定
# ---------------------------------------------------------------------------

PARQUET_COMPRESSION: Final[str] = "zstd"
"""Parquet 壓縮演算法，兼顧壓縮率與速度。"""

PARQUET_COMPRESSION_LEVEL: Final[int] = 9
"""zstd 壓縮等級（1–22）；level 9 壓縮率更佳（省 ~30% 空間），讀取速度幾乎不變。"""

CONSOLIDATED_ROW_GROUP_SIZE: Final[int] = 5_000
"""合併 snapshot 的 row group 大小。5000 rows ≈ 1 交易日 × ~5000 symbols，
使 single-date predicate pushdown 精確到 1-2 row groups。"""

# ---------------------------------------------------------------------------
# NASDAQ FTP 設定
# ---------------------------------------------------------------------------

NASDAQ_FTP_HOST: Final[str] = "ftp.nasdaqtrader.com"
"""NASDAQ Trader FTP 主機，提供上市清單檔案。"""

NASDAQ_FTP_PATH: Final[str] = "/SymbolDirectory/nasdaqtraded.txt"
"""NASDAQ 跨交易所上市清單文字檔路徑（含 NASDAQ + NYSE + AMEX）。"""

# ---------------------------------------------------------------------------
# Benchmark Symbols
# ---------------------------------------------------------------------------

BENCHMARK_SYMBOLS: Final[dict[str, str]] = {
    "QQQ": "QQQ",
    "GSPC": "^GSPC",
}
"""Benchmark 指數對應表：key 為本地檔名，value 為 yfinance ticker。"""

# ---------------------------------------------------------------------------
# 下載設定
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class DownloadConfig:
    """Yahoo Finance 批次下載參數。

    frozen=True 確保設定在執行期間不可變。
    """

    history_start: str = "2000-01-01"
    """歷史回補起始日期（ISO 格式），yfinance `start` 參數。"""

    max_workers: int = 8
    """ThreadPoolExecutor worker 數量（yfinance 為 I/O-bound，ThreadPool 合適）。"""

    batch_size: int = 50
    """每批次下載的 symbol 數量。"""

    batch_delay_sec: float = 1.5
    """批次間等待秒數，避免觸發 Yahoo Finance 速率限制（~2000–3000 req/hr）。"""

    max_retries: int = 3
    """單一 symbol 下載失敗的最大重試次數。"""

    retry_delay_sec: float = 5.0
    """重試等待秒數（指數退避的基礎值）。"""

    request_timeout_sec: float = 30.0
    """單次 HTTP 請求逾時秒數。"""


# ---------------------------------------------------------------------------
# 過濾設定
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class FilterConfig:
    """查詢時過濾參數（filters.py 使用）。

    下載階段不套用任何過濾；此設定僅供查詢層使用。
    frozen=True 確保設定不可變。
    """

    min_price: float = 15.0
    """最低收盤價門檻（美元），排除 penny stock。"""

    min_adv5_dollar: float = 10_000_000.0
    """最低 5 日平均成交金額（美元），排除低流動性標的。"""

    adv5_window: int = 5
    """ADV 計算的滾動視窗天數。"""

    exclude_security_types: tuple[str, ...] = (
        "etf",
        "adr",
        "warrant",
        "right",
        "unit",
        "preferred",
        "note",
        "bond",
    )
    """排除的商品類型（tuple 確保 hashable 且不可變）。

    - warrant：認股權證，流動性差且行為異常
    - right：認購權利
    - unit：組合型商品
    - preferred：特別股
    - note / bond：債券
    - fund：封閉式基金（非 ETF）
    """


# ---------------------------------------------------------------------------
# 品質設定
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class QualityConfig:
    """資料品質檢查閾值。

    frozen=True 確保設定不可變。
    """

    max_zero_volume_streak: int = 10
    """最大連續零成交量天數，超過視為資料問題。"""

    max_stale_price_streak: int = 5
    """最大連續相同收盤價天數，超過視為停牌或資料凍結。"""

    min_valid_close: float = 0.0001
    """最小有效收盤價（美元），低於此值視為資料錯誤。"""

    max_daily_return: float = 9.0
    """單日最大漲幅（倍數），超過視為資料異常（+900%）。"""

    min_daily_return: float = -0.90
    """單日最大跌幅（比例），超過視為資料異常（-90%）。"""

    max_gap_calendar_days: int = 7
    """兩個連續交易日之間允許的最大日曆天數差，超過視為資料缺口。"""

    min_history_days_for_throttle_check: int = 90
    """觸發頻率節流檢查所需的最小歷史天數。"""


# ---------------------------------------------------------------------------
# 目錄初始化
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Universe 設定
# ---------------------------------------------------------------------------

UNIVERSE_CACHE_TTL_SEC: Final[float] = 86_400.0
"""universe FTP 快取有效期（秒）。24 小時 = 86400 秒。"""

SYMBOL_MIN_LEN_FOR_SUFFIX: Final[int] = 4
"""security type 後綴啟發式的最低 symbol 長度門檻。"""

# ---------------------------------------------------------------------------
# Consolidated 設定（補充）
# ---------------------------------------------------------------------------

CONSOLIDATED_SINK_THRESHOLD: Final[int] = 50_000_000
"""超過此列數改用 sink_parquet()（避免 OOM）。"""

# ---------------------------------------------------------------------------
# CLI 設定
# ---------------------------------------------------------------------------

DEFAULT_EXCHANGES: Final[tuple[str, ...]] = ("Q", "N")
"""預設保留的交易所代碼。Q=NASDAQ, N=NYSE。"""

STATUS_DISPLAY_LIMIT: Final[int] = 20
"""status 指令顯示 failed/truncated symbol 的最大數量。"""

DEFAULT_RETRY_STATUSES: Final[str] = "failed,truncated"
"""retry 指令預設重試的 status 類型（逗號分隔）。"""


def ensure_dirs() -> None:
    """建立所有必要的資料目錄（冪等，已存在不報錯）。

    在 CLI init 指令與測試 setup 中呼叫。
    所有目錄路徑從此 module 的全域變數讀取，支援 monkeypatch。
    """
    dirs_to_create = [
        DATA_DIR,
        OHLCV_DIR,
        CONSOLIDATED_DIR,
        BENCHMARK_DIR,
        UNIVERSE_DIR,
        STATE_DIR,
        QUALITY_DIR,
        TMP_DIR,
        LOGS_DIR,
    ]
    for d in dirs_to_create:
        d.mkdir(parents=True, exist_ok=True)

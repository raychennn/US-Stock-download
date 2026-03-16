"""USS Universe Discovery — Stage 1

NASDAQ FTP 解析器 + 商品類型分類器。

職責：
1. 從 NASDAQ FTP 下載 nasdaqtraded.txt（所有交易所）
2. 解析 pipe-delimited 格式
3. 分類 security_type（股票 / ETF / ADR / 認股權證 / …）
4. 寫出 universe.parquet 至 UNIVERSE_DIR

單一真相規則：所有路徑常數從 uss.config 匯入，禁止硬編碼。
"""
from __future__ import annotations

import ftplib
import logging
import time
from pathlib import Path

import polars as pl

import uss.config as cfg

logger = logging.getLogger(__name__)

# FTP 目標檔名：從 config.NASDAQ_FTP_PATH 推導（single source of truth）
_NASDAQTRADED_FILENAME: str = Path(cfg.NASDAQ_FTP_PATH).name

# ---------------------------------------------------------------------------
# Security type 分類規則（name 關鍵字，順序即優先順序）
# ---------------------------------------------------------------------------

# 每個項目：(keywords_list, return_type)
# 比對方式：任一關鍵字出現在 name.lower() 中即命中
_NAME_RULES: list[tuple[list[str], str]] = [
    (["etf", "exchange traded fund"], "etf"),
    (["adr", "american depositary"], "adr"),
    (["warrant", "warrants"], "warrant"),
    ([" right ", " rights"], "right"),
    ([" unit ", " units"], "unit"),
    (["preferred", "pfd"], "preferred"),
    (["note"], "note"),
    (["bond"], "bond"),
]

# symbol 末尾後綴對應的 security_type（僅在 len(symbol) > 4 時套用）
_SUFFIX_RULES: dict[str, str] = {
    "W": "warrant",
    "R": "right",
    "U": "unit",
}


# ---------------------------------------------------------------------------
# 純函式
# ---------------------------------------------------------------------------


def classify_security_type(symbol: str, name: str) -> str:
    """依名稱關鍵字與 symbol 後綴判斷商品類型。

    規則優先順序（first match wins）：
    1. 名稱關鍵字規則（ETF > ADR > Warrant > Right > Unit > Preferred > Note > Bond）
    2. symbol 後綴啟發法（僅在 len(symbol) > 4 時套用）
    3. 預設：stock

    Args:
        symbol: 交易代碼，如 "AAPL"、"SPACW"。
        name: 商品全名，如 "Apple Inc. Common Stock"。

    Returns:
        security_type 字串：stock | etf | adr | warrant | right | unit |
            preferred | note | bond | other
    """
    name_lower = name.lower()

    # 第一優先：名稱關鍵字規則
    for keywords, sec_type in _NAME_RULES:
        if any(kw in name_lower for kw in keywords):
            return sec_type

    # 第二優先：symbol 後綴啟發法（僅在長度 > SYMBOL_MIN_LEN_FOR_SUFFIX 時套用）
    if len(symbol) > cfg.SYMBOL_MIN_LEN_FOR_SUFFIX:
        suffix = symbol[-1].upper()
        if suffix in _SUFFIX_RULES:
            return _SUFFIX_RULES[suffix]

    return "stock"


def to_yf_symbol(symbol: str) -> str:
    """將 NASDAQ symbol 轉換為 Yahoo Finance 格式。

    NASDAQ 使用斜線分隔股份類別（BRK/B），
    Yahoo Finance 使用連字號（BRK-B）。

    Args:
        symbol: NASDAQ 原始交易代碼。

    Returns:
        Yahoo Finance 格式的交易代碼。
    """
    return symbol.replace("/", "-")


def parse_nasdaqtraded(raw: str) -> pl.DataFrame:
    """解析 nasdaqtraded.txt 的 pipe-delimited 原始內容。

    格式說明：
    - 第一行為 header（Nasdaq Traded|Symbol|…）
    - 最後一行為 metadata（File Creation Time:…），必須排除
    - 各欄以 pipe（|）分隔

    輸出 schema：
        symbol       Utf8    — 原始 NASDAQ 交易代碼
        yf_symbol    Utf8    — Yahoo Finance 格式（斜線 → 連字號）
        name         Utf8    — 商品全名
        exchange     Utf8    — 掛牌交易所代碼（Q/N/A/…）
        security_type Utf8   — 分類結果
        is_test      Boolean — 是否為測試 ticker（Test Issue=Y）

    Args:
        raw: nasdaqtraded.txt 的完整文字內容。

    Returns:
        解析後的 Polars DataFrame。
    """
    lines = raw.splitlines()

    # 移除 header 行（第一行）
    if not lines:
        return _empty_universe_df()

    data_lines = lines[1:]

    # 移除尾部 metadata 行（以 "File Creation Time" 開頭）
    data_lines = [
        ln for ln in data_lines
        if ln.strip() and not ln.startswith("File Creation Time")
    ]

    if not data_lines:
        return _empty_universe_df()

    # 以 pipe 解析每一行
    records: list[dict[str, object]] = []
    for ln in data_lines:
        parts = ln.split("|")
        if len(parts) < 9:
            # 格式異常行：記錄警告並跳過
            logger.warning("跳過格式異常行（欄位數不足）：%r", ln)
            continue

        # 欄位對應（依 NASDAQ 官方格式）：
        # 0: Nasdaq Traded
        # 1: Symbol
        # 2: Security Name
        # 3: Listing Exchange
        # 4: Market Category
        # 5: ETF
        # 6: Round Lot Size
        # 7: Test Issue
        # 8: Financial Status
        symbol_raw = parts[1].strip()
        name_raw = parts[2].strip()
        exchange_raw = parts[3].strip()
        test_issue = parts[7].strip().upper() == "Y"

        yf = to_yf_symbol(symbol_raw)
        sec_type = classify_security_type(symbol_raw, name_raw)

        records.append(
            {
                "symbol": symbol_raw,
                "yf_symbol": yf,
                "name": name_raw,
                "exchange": exchange_raw,
                "security_type": sec_type,
                "is_test": test_issue,
            }
        )

    if not records:
        return _empty_universe_df()

    return pl.DataFrame(
        records,
        schema={
            "symbol": pl.Utf8,
            "yf_symbol": pl.Utf8,
            "name": pl.Utf8,
            "exchange": pl.Utf8,
            "security_type": pl.Utf8,
            "is_test": pl.Boolean,
        },
    )


def _empty_universe_df() -> pl.DataFrame:
    """回傳空的 universe DataFrame（schema 完整）。"""
    return pl.DataFrame(
        schema={
            "symbol": pl.Utf8,
            "yf_symbol": pl.Utf8,
            "name": pl.Utf8,
            "exchange": pl.Utf8,
            "security_type": pl.Utf8,
            "is_test": pl.Boolean,
        }
    )


def get_download_symbols(universe: pl.DataFrame) -> list[str]:
    """回傳下載清單（yf_symbol），排除 test ticker。

    下載階段不做任何商品類型過濾；過濾邏輯僅在 filters.py。

    Args:
        universe: parse_nasdaqtraded() 回傳的完整 universe DataFrame。

    Returns:
        Yahoo Finance 格式的 symbol 清單。
    """
    return (
        universe
        .filter(pl.col("is_test").not_())
        .get_column("yf_symbol")
        .to_list()
    )


# ---------------------------------------------------------------------------
# I/O 函式
# ---------------------------------------------------------------------------


def fetch_ftp(force: bool = False) -> str:
    """從 NASDAQ FTP 下載 nasdaqtraded.txt，24 小時本地快取。

    快取位置：UNIVERSE_DIR / nasdaqtraded.txt
    若快取存在且未超過 24 小時，直接回傳快取內容（除非 force=True）。

    Args:
        force: 若為 True，忽略快取強制重新下載。

    Returns:
        nasdaqtraded.txt 的完整文字內容（UTF-8）。

    Raises:
        ftplib.all_errors: FTP 連線或下載失敗時。
    """
    cfg.UNIVERSE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path: Path = cfg.UNIVERSE_DIR / _NASDAQTRADED_FILENAME

    # 快取命中檢查
    if not force and cache_path.exists():
        age_sec = time.time() - cache_path.stat().st_mtime
        if age_sec < cfg.UNIVERSE_CACHE_TTL_SEC:
            logger.info("使用本地快取（%.0f 秒前）：%s", age_sec, cache_path)
            return cache_path.read_text(encoding="utf-8")

    # 從 FTP 下載
    logger.info("從 NASDAQ FTP 下載 nasdaqtraded.txt：%s", cfg.NASDAQ_FTP_HOST)
    buffer: list[bytes] = []

    try:
        with ftplib.FTP(cfg.NASDAQ_FTP_HOST, timeout=30) as ftp:
            ftp.login()  # 匿名登入
            ftp.retrbinary(f"RETR {cfg.NASDAQ_FTP_PATH}", buffer.append)
    except ftplib.all_errors as exc:
        logger.error("FTP 下載失敗：%s", exc, exc_info=True)
        raise

    raw = b"".join(buffer).decode("utf-8", errors="replace")

    # 寫入快取（原子寫入：先寫 tmp 再 replace）
    tmp_path = cfg.TMP_DIR / _NASDAQTRADED_FILENAME
    cfg.TMP_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path.write_text(raw, encoding="utf-8")
    tmp_path.replace(cache_path)

    logger.info("nasdaqtraded.txt 已快取至：%s", cache_path)
    return raw


def run(force_refresh: bool = False) -> pl.DataFrame:
    """Stage 1 完整流程：FTP 下載 → 解析 → 分類 → 寫出 universe.parquet。

    Args:
        force_refresh: 若為 True，忽略本地快取強制重新下載。

    Returns:
        universe DataFrame（同時寫入 UNIVERSE_DIR / universe.parquet）。
    """
    logger.info("Stage 1：開始更新 universe（force=%s）", force_refresh)

    raw = fetch_ftp(force=force_refresh)
    universe = parse_nasdaqtraded(raw)

    # 寫出 parquet（atomic write：先寫 tmp 再 replace）
    cfg.UNIVERSE_DIR.mkdir(parents=True, exist_ok=True)
    cfg.TMP_DIR.mkdir(parents=True, exist_ok=True)

    out_path = cfg.UNIVERSE_DIR / "universe.parquet"
    tmp_path = cfg.TMP_DIR / "universe.parquet"

    universe.write_parquet(
        tmp_path,
        compression=cfg.PARQUET_COMPRESSION,
        compression_level=cfg.PARQUET_COMPRESSION_LEVEL,
        statistics=True,
    )
    tmp_path.replace(out_path)

    logger.info(
        "universe.parquet 已寫出：%d 個 symbol（其中 %d 個為 test ticker）",
        len(universe),
        universe.filter(pl.col("is_test"))["is_test"].len(),
    )
    return universe


def load() -> pl.DataFrame:
    """讀取 universe.parquet。

    Returns:
        universe DataFrame。

    Raises:
        FileNotFoundError: universe.parquet 不存在時（尚未執行 run()）。
    """
    path = cfg.UNIVERSE_DIR / "universe.parquet"
    if not path.exists():
        raise FileNotFoundError(
            f"universe.parquet 不存在：{path}\n"
            "請先執行 `python -m uss universe` 或呼叫 universe.run()。"
        )
    return pl.read_parquet(path)

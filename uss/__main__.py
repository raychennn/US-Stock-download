"""USS CLI 入口點 — python -m uss <command>

10 個子指令：init / universe / bootstrap / update / refresh /
              benchmarks / consolidate / validate / retry / status

退出碼語意：
  0 = 完全成功
  1 = 部分失敗（例如 bootstrap 有 symbol 下載失敗）
  2 = 致命錯誤（缺少依賴、FileNotFoundError、未預期例外）
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import date as date_type
from pathlib import Path

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 日誌設定
# ---------------------------------------------------------------------------


def _setup_logging(verbose: bool = False) -> None:
    """初始化結構化日誌：DEBUG/INFO 至 stdout，同時寫入每日 log 檔。

    Args:
        verbose: 若為 True，設定 DEBUG 等級；否則 INFO。
    """
    from uss.config import LOGS_DIR  # 懶載入：CLI 啟動時才觸發

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    level = logging.DEBUG if verbose else logging.INFO
    log_filename = LOGS_DIR / f"uss_{date_type.today().strftime('%Y%m%d')}.log"

    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(log_filename, encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )


# ---------------------------------------------------------------------------
# 指令實作
# ---------------------------------------------------------------------------


def cmd_init(args: argparse.Namespace) -> int:  # noqa: ARG001
    """初始化目錄結構，驗證依賴，清理 tmp/ orphan 檔案。

    Args:
        args: 已解析的 argparse namespace（此指令無額外參數）。

    Returns:
        0 = 成功，2 = 缺少必要套件。
    """
    from uss.config import TMP_DIR, ensure_dirs  # 懶載入

    # 建立所有必要目錄（冪等）
    ensure_dirs()

    # 清理 tmp/ 中殘留的 orphan 暫存檔
    cleaned = 0
    for f in TMP_DIR.glob("*.tmp*"):
        try:
            f.unlink(missing_ok=True)
            cleaned += 1
        except OSError as exc:
            logging.getLogger("uss").warning("清理暫存檔失敗：%s：%s", f, exc)

    if cleaned:
        logging.getLogger("uss").info("已清理 %d 個 orphan 暫存檔", cleaned)

    # 驗證執行期依賴
    for pkg in ("yfinance", "polars"):
        try:
            __import__(pkg)
        except ImportError:
            print(f"缺少必要套件：{pkg}。請執行 pip install {pkg}")
            return 2

    print("USS 初始化完成。")
    return 0


def cmd_universe(args: argparse.Namespace) -> int:
    """下載或更新 NASDAQ 上市清單，寫出 universe.parquet。

    Args:
        args: 已解析的 argparse namespace（含 --refresh flag）。

    Returns:
        0 = 成功。
    """
    from uss.universe import run  # 懶載入

    df = run(force_refresh=args.refresh)
    print(f"Universe：{len(df)} 個 symbol")
    return 0


def cmd_bootstrap(args: argparse.Namespace) -> int:
    """全量回補 OHLCV 資料（首次建立或強制重建）。

    Args:
        args: 已解析的 argparse namespace（含 --start、--force）。

    Returns:
        0 = 全部成功，1 = 部分失敗（有 failed/truncated symbol）。
    """
    from uss.config import DownloadConfig  # 懶載入
    from uss.downloader import run as dl_run
    from uss.universe import get_download_symbols, load

    universe = load()
    symbols = get_download_symbols(universe)
    cfg = DownloadConfig()

    state = dl_run(
        symbols,
        start=args.start or cfg.history_start,
        force=args.force,
    )

    ok = sum(1 for v in state.values() if isinstance(v, dict) and v.get("status") == "ok")
    failed = sum(
        1 for v in state.values()
        if isinstance(v, dict) and v.get("status") in ("failed", "truncated")
    )

    if failed > 0:
        print(
            f"bootstrap 完成：{ok} ok，{failed} failed/truncated。"
            " 執行 'python -m uss retry' 修復。"
        )
        return 1

    print(f"bootstrap 完成：{ok} ok")
    return 0


def cmd_update(args: argparse.Namespace) -> int:  # noqa: ARG001
    """每日增量更新——僅追加上次之後的新資料。

    Args:
        args: 已解析的 argparse namespace（此指令無額外參數）。

    Returns:
        0 = 成功。
    """
    from uss.consolidator import build_consolidated  # 懶載入
    from uss.downloader import incremental_update
    from uss.universe import get_download_symbols, load

    universe = load()
    symbols = get_download_symbols(universe)
    state = incremental_update(symbols)
    build_consolidated()
    failed = sum(1 for v in state.values() if v.get("status") in ("failed", "truncated"))
    return 1 if failed > 0 else 0


def cmd_refresh(args: argparse.Namespace) -> int:  # noqa: ARG001
    """每月全量刷新——強制重新下載所有 symbol 的最新資料。

    沿用既有 state；成功更新則覆蓋，失敗則保留舊狀態。

    Args:
        args: 已解析的 argparse namespace（此指令無額外參數）。

    Returns:
        0 = 成功。
    """
    from uss.consolidator import build_consolidated  # 懶載入
    from uss.downloader import run as dl_run
    from uss.universe import get_download_symbols, load

    universe = load()
    symbols = get_download_symbols(universe)
    state = dl_run(symbols, force=True)  # force=True：強制重下所有 symbol
    build_consolidated()
    failed = sum(1 for v in state.values() if v.get("status") in ("failed", "truncated"))
    return 1 if failed > 0 else 0


def cmd_benchmarks(args: argparse.Namespace) -> int:
    """下載 QQQ + ^GSPC benchmark 指數資料。

    Args:
        args: 已解析的 argparse namespace（含 --force）。

    Returns:
        0 = 全部成功，1 = 有任一 benchmark 下載失敗。
    """
    from uss.downloader import download_benchmarks  # 懶載入

    results = download_benchmarks(force=args.force)
    for name, ok in results.items():
        print(f"  {name}: {'OK' if ok else 'FAILED'}")

    return 0 if all(results.values()) else 1


def cmd_consolidate(args: argparse.Namespace) -> int:  # noqa: ARG001
    """重建截面掃描用的 consolidated snapshot。

    Args:
        args: 已解析的 argparse namespace（此指令無額外參數）。

    Returns:
        0 = 成功。
    """
    from uss.consolidator import build_consolidated  # 懶載入

    df = build_consolidated()
    print(f"Consolidated：{len(df)} 列")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:  # noqa: ARG001
    """執行資料品質檢查，列印報告至 stdout。

    Args:
        args: 已解析的 argparse namespace（此指令無額外參數）。

    Returns:
        0 = 成功（品質報告已生成，即使有品質問題也視為指令執行成功）。
    """
    from uss.downloader import load_state  # 懶載入
    from uss.integrity import print_quality_report, validate_all

    from uss.integrity import generate_quality_summary  # 懶載入
    import json
    from datetime import date as date_type
    from uss.config import QUALITY_DIR

    issues = validate_all()
    state = load_state()
    print_quality_report(issues, state)

    # 持久化品質報告至 data/quality/（SDD §4.4）— atomic write
    import uuid as _uuid
    from uss.config import TMP_DIR
    QUALITY_DIR.mkdir(parents=True, exist_ok=True)
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    summary = generate_quality_summary(issues, state)
    report_path = QUALITY_DIR / f"quality_{date_type.today().strftime('%Y%m%d')}.json"
    tmp_report = TMP_DIR / f"_{_uuid.uuid4().hex}.quality.tmp.json"
    try:
        with open(tmp_report, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2, default=str)
        import os as _os
        _os.replace(tmp_report, report_path)
    except Exception:
        if tmp_report.exists():
            tmp_report.unlink(missing_ok=True)
        raise
    logger.info("品質報告已寫入：%s", report_path)
    return 0


def cmd_retry(args: argparse.Namespace) -> int:
    """重試狀態為 failed 或 truncated 的 symbol。

    Args:
        args: 已解析的 argparse namespace（含 --status）。

    Returns:
        0 = 成功（無需重試或重試完成）。
    """
    from uss.downloader import load_state, run as dl_run  # 懶載入

    state = load_state()
    target_statuses = {s.strip() for s in args.status.split(",")}
    retry_symbols = [
        s for s, v in state.items()
        if isinstance(v, dict) and v.get("status") in target_statuses
    ]

    if not retry_symbols:
        print("無需重試的 symbol。")
        return 0

    print(f"重試 {len(retry_symbols)} 個 symbol…")
    new_state = dl_run(retry_symbols, force=True)
    still_failed = sum(1 for v in new_state.values() if v.get("status") in ("failed", "truncated"))
    return 1 if still_failed > 0 else 0


def cmd_status(args: argparse.Namespace) -> int:  # noqa: ARG001
    """顯示資料倉儲狀態摘要（symbol 數、最新日期、磁碟用量等）。

    Args:
        args: 已解析的 argparse namespace（此指令無額外參數）。

    Returns:
        0 = 成功。
    """
    from datetime import datetime  # 標準庫，不需懶載入

    from uss.config import (  # 懶載入
        CONSOLIDATED_DIR,
        OHLCV_DIR,
        UNIVERSE_DIR,
    )
    from uss.downloader import backfill_state_last_dates, load_state, save_state

    # 計算固定輸出路徑（與各模組保持一致）
    universe_file = UNIVERSE_DIR / "universe.parquet"
    consolidated_file = CONSOLIDATED_DIR / "consolidated.parquet"

    # Universe 狀態
    if universe_file.exists():
        import polars as pl

        univ = pl.read_parquet(universe_file)
        mtime = datetime.fromtimestamp(universe_file.stat().st_mtime)
        print(
            f"Universe:      {len(univ)} 個 symbol"
            f"（更新時間 {mtime.strftime('%Y-%m-%d %H:%M')}）"
        )
    else:
        print("Universe:      未建立 — 執行：python -m uss universe")

    # Download state 統計
    state = load_state()
    if state:
        # 回填缺少 last_date 的舊版 ok 條目（一次性遷移，寫回磁碟）
        updated = backfill_state_last_dates(state, ohlcv_dir=OHLCV_DIR)
        if updated > 0:
            save_state(state)
            logger.info("已回填 %d 筆 last_date 並寫回 state", updated)

        ok = sum(1 for v in state.values() if isinstance(v, dict) and v.get("status") == "ok")
        failed = sum(
            1 for v in state.values()
            if isinstance(v, dict) and v.get("status") == "failed"
        )
        no_data = sum(
            1 for v in state.values()
            if isinstance(v, dict) and v.get("status") == "no_data"
        )
        truncated = sum(
            1 for v in state.values()
            if isinstance(v, dict) and v.get("status") == "truncated"
        )
        dates = [
            v["last_date"]
            for v in state.values()
            if isinstance(v, dict) and v.get("last_date")
        ]
        if not dates and OHLCV_DIR.exists():
            # 回退：掃描磁碟上末尾 10 個 symbol 取最新日期（快速啟發式）
            from uss.storage import get_last_date, list_symbols

            symbols_on_disk = sorted(list_symbols(ohlcv_dir=OHLCV_DIR))
            for sym in symbols_on_disk[-10:]:
                ld = get_last_date(sym, ohlcv_dir=OHLCV_DIR)
                if ld is not None:
                    dates.append(str(ld))
        freshest = max(dates) if dates else "N/A"
        print(f"Download:      {ok} ok / {failed} failed / {no_data} no_data / {truncated} truncated")
        print(f"最新日期:      {freshest}")

        # 列出失敗/截斷的 symbol（最多顯示 STATUS_DISPLAY_LIMIT 個）
        from uss.config import STATUS_DISPLAY_LIMIT  # 懶載入

        bad = [s for s, v in state.items() if isinstance(v, dict) and v.get("status") in ("failed", "truncated")]
        if bad:
            print(f"Failed/truncated（共 {len(bad)} 個）:")
            for s in bad[:STATUS_DISPLAY_LIMIT]:
                print(f"  {s}: {state[s].get('error', 'unknown')}")
            if len(bad) > STATUS_DISPLAY_LIMIT:
                print(f"  … 以及另外 {len(bad) - STATUS_DISPLAY_LIMIT} 個")
    else:
        print("Download:      無狀態記錄 — 執行：python -m uss bootstrap")

    # OHLCV 檔案統計
    if OHLCV_DIR.exists():
        parquets = list(OHLCV_DIR.glob("*.parquet"))
        total_mb = sum(p.stat().st_size for p in parquets) / 1024 / 1024 if parquets else 0.0
        print(f"OHLCV 檔案:    {len(parquets)} 個檔案，{total_mb:.1f} MB")
    else:
        print("OHLCV 檔案:    目錄不存在")

    # Consolidated snapshot 狀態
    if consolidated_file.exists():
        size_mb = consolidated_file.stat().st_size / 1024 / 1024
        mtime = datetime.fromtimestamp(consolidated_file.stat().st_mtime)
        print(
            f"Consolidated:  {size_mb:.1f} MB"
            f"（建立時間 {mtime.strftime('%Y-%m-%d %H:%M')}）"
        )
    else:
        print("Consolidated:  未建立 — 執行：python -m uss consolidate")

    return 0


# ---------------------------------------------------------------------------
# 指令分派表
# ---------------------------------------------------------------------------

COMMANDS: dict[str, object] = {
    "init": cmd_init,
    "universe": cmd_universe,
    "bootstrap": cmd_bootstrap,
    "update": cmd_update,
    "refresh": cmd_refresh,
    "benchmarks": cmd_benchmarks,
    "consolidate": cmd_consolidate,
    "validate": cmd_validate,
    "retry": cmd_retry,
    "status": cmd_status,
}
"""指令名稱 → callable 的對應表。每個 callable 接受 argparse.Namespace，回傳 int exit code。"""


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """建立完整的 CLI argument parser，包含所有子指令與選項。

    Returns:
        設定完整的 ArgumentParser 實例。
    """
    p = argparse.ArgumentParser(
        prog="python -m uss",
        description="USS — US Stocks OHLCV Data Warehouse",
    )
    p.add_argument(
        "-v", "--verbose", action="store_true", help="啟用 DEBUG 等級日誌"
    )
    sub = p.add_subparsers(dest="command", required=True)

    # init：初始化目錄結構，驗證依賴
    sub.add_parser("init", help="初始化目錄結構，驗證依賴，清理 tmp/ orphan 檔案")

    # universe：下載/更新 NASDAQ 上市清單
    u = sub.add_parser("universe", help="下載/更新 NASDAQ 上市清單")
    u.add_argument("--refresh", action="store_true", help="強制重新下載清單（忽略快取）")

    # bootstrap：全量回補
    b = sub.add_parser("bootstrap", help="全量回補（首次或強制重建）")
    b.add_argument("--start", default=None, help="覆蓋 history_start 日期（ISO 格式，例如 2000-01-01）")
    b.add_argument("--force", action="store_true", help="強制重新下載所有 symbol")

    # update：每日增量更新
    sub.add_parser("update", help="每日增量更新（只追加上次之後的新資料）")

    # refresh：每月全量刷新
    sub.add_parser("refresh", help="每月全量刷新（重新下載所有 symbol 最新資料）")

    # benchmarks：下載 QQQ + ^GSPC
    bm = sub.add_parser("benchmarks", help="下載 QQQ + ^GSPC benchmark 指數")
    bm.add_argument("--force", action="store_true", help="強制重新下載（忽略已存在的檔案）")

    # consolidate：重建 consolidated snapshot
    sub.add_parser("consolidate", help="重建截面掃描用的 consolidated snapshot")

    # validate：品質檢查
    sub.add_parser("validate", help="執行資料品質檢查，輸出報告至 stdout")

    # retry：重試失敗/截斷的 symbol
    r = sub.add_parser("retry", help="重試狀態為 failed 或 truncated 的 symbol")
    from uss.config import DEFAULT_RETRY_STATUSES  # 懶載入：parser 建立時觸發

    r.add_argument(
        "--status",
        default=DEFAULT_RETRY_STATUSES,
        help="要重試的狀態清單（逗號分隔，預設：failed,truncated）",
    )

    # status：資料倉儲狀態摘要
    sub.add_parser("status", help="顯示資料倉儲狀態摘要（symbol 數、最新日期等）")

    return p


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def main() -> int:
    """CLI 主函式，解析引數後分派至對應指令，回傳 exit code。

    Returns:
        0 = 成功，1 = 部分失敗，2 = 致命錯誤。
    """
    parser = build_parser()
    args = parser.parse_args()

    _setup_logging(getattr(args, "verbose", False))

    log = logging.getLogger("uss")
    cmd = COMMANDS.get(args.command)

    if cmd is None:
        parser.print_help()
        return 1

    try:
        return cmd(args)  # type: ignore[call-arg]
    except FileNotFoundError as exc:
        log.error("找不到必要檔案：%s", exc)
        return 2
    except Exception as exc:
        log.error("未預期的致命錯誤：%s", exc, exc_info=True)
        return 2


if __name__ == "__main__":
    sys.exit(main())

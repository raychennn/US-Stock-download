"""tests/test_main.py — CLI 入口點測試

涵蓋：
- parser 建立
- 指令註冊完整性
- --help 退出碼
- cmd_init：建立目錄、回傳 0
- cmd_status：無資料時正常運行並輸出 NOT FOUND 提示
- cmd_retry：無需重試的 symbol
- cmd_benchmarks：回傳碼語意（all OK → 0，有失敗 → 1）
- cmd_validate：呼叫品質模組並回傳 0
- main() 例外處理：FileNotFoundError → 2，一般例外 → 2
- 指令分派：未知指令 → 1
"""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Parser 基本測試
# ---------------------------------------------------------------------------


class TestBuildParser:
    """build_parser() 回傳正確設定的 ArgumentParser。"""

    def test_parser_builds_without_error(self) -> None:
        from uss.__main__ import build_parser

        parser = build_parser()
        assert parser is not None

    def test_prog_name(self) -> None:
        from uss.__main__ import build_parser

        parser = build_parser()
        assert parser.prog == "python -m uss"

    def test_help_exits_zero(self) -> None:
        from uss.__main__ import build_parser

        parser = build_parser()
        with pytest.raises(SystemExit) as exc_info:
            parser.parse_args(["--help"])
        assert exc_info.value.code == 0

    def test_subcommand_required(self) -> None:
        """不指定子指令時應退出（error）。"""
        from uss.__main__ import build_parser

        parser = build_parser()
        with pytest.raises(SystemExit):
            parser.parse_args([])

    def test_verbose_flag_parsed(self) -> None:
        from uss.__main__ import build_parser

        parser = build_parser()
        args = parser.parse_args(["-v", "status"])
        assert args.verbose is True

    def test_bootstrap_start_default_none(self) -> None:
        from uss.__main__ import build_parser

        parser = build_parser()
        args = parser.parse_args(["bootstrap"])
        assert args.start is None

    def test_bootstrap_start_override(self) -> None:
        from uss.__main__ import build_parser

        parser = build_parser()
        args = parser.parse_args(["bootstrap", "--start", "2010-01-01"])
        assert args.start == "2010-01-01"

    def test_bootstrap_force_default_false(self) -> None:
        from uss.__main__ import build_parser

        parser = build_parser()
        args = parser.parse_args(["bootstrap"])
        assert args.force is False

    def test_retry_status_default(self) -> None:
        from uss.__main__ import build_parser

        parser = build_parser()
        args = parser.parse_args(["retry"])
        assert args.status == "failed,truncated"

    def test_retry_status_custom(self) -> None:
        from uss.__main__ import build_parser

        parser = build_parser()
        args = parser.parse_args(["retry", "--status", "truncated"])
        assert args.status == "truncated"

    def test_benchmarks_force_default_false(self) -> None:
        from uss.__main__ import build_parser

        parser = build_parser()
        args = parser.parse_args(["benchmarks"])
        assert args.force is False

    def test_universe_refresh_default_false(self) -> None:
        from uss.__main__ import build_parser

        parser = build_parser()
        args = parser.parse_args(["universe"])
        assert args.refresh is False


# ---------------------------------------------------------------------------
# COMMANDS 表完整性
# ---------------------------------------------------------------------------


class TestCommandsDict:
    """COMMANDS dict 包含全部 10 個指令。"""

    def test_all_commands_registered(self) -> None:
        from uss.__main__ import COMMANDS

        expected = {
            "init",
            "universe",
            "bootstrap",
            "update",
            "refresh",
            "benchmarks",
            "consolidate",
            "validate",
            "retry",
            "status",
        }
        assert expected == set(COMMANDS.keys())

    def test_all_commands_callable(self) -> None:
        from uss.__main__ import COMMANDS

        for name, fn in COMMANDS.items():
            assert callable(fn), f"COMMANDS['{name}'] 不可呼叫"


# ---------------------------------------------------------------------------
# cmd_init
# ---------------------------------------------------------------------------


class TestCmdInit:
    """cmd_init 正確建立目錄並回傳 0。"""

    def test_init_creates_dirs_and_returns_zero(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """cmd_init 在沙盒路徑下應回傳 0。"""
        import uss.config as cfg
        from uss.__main__ import cmd_init

        # 將所有 config 路徑重定向至 tmp
        subdirs = (
            "DATA_DIR",
            "OHLCV_DIR",
            "CONSOLIDATED_DIR",
            "BENCHMARK_DIR",
            "UNIVERSE_DIR",
            "STATE_DIR",
            "QUALITY_DIR",
            "TMP_DIR",
            "LOGS_DIR",
        )
        for attr in subdirs:
            monkeypatch.setattr(cfg, attr, tmp_path / attr.lower())

        args = argparse.Namespace(verbose=False)
        result = cmd_init(args)
        assert result == 0

    def test_init_missing_dependency_returns_two(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """缺少必要套件時 cmd_init 回傳 2。"""
        import builtins

        import uss.config as cfg
        from uss.__main__ import cmd_init

        for attr in ("DATA_DIR", "OHLCV_DIR", "CONSOLIDATED_DIR", "BENCHMARK_DIR",
                     "UNIVERSE_DIR", "STATE_DIR", "QUALITY_DIR", "TMP_DIR", "LOGS_DIR"):
            monkeypatch.setattr(cfg, attr, tmp_path / attr.lower())

        real_import = builtins.__import__

        def _fake_import(name: str, *a: object, **kw: object) -> object:
            if name == "yfinance":
                raise ImportError("mocked missing package")
            return real_import(name, *a, **kw)

        monkeypatch.setattr(builtins, "__import__", _fake_import)
        args = argparse.Namespace(verbose=False)
        result = cmd_init(args)
        assert result == 2

    def test_init_cleans_tmp_files(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """cmd_init 應清理 tmp/ 中的 *.tmp* 檔案。"""
        import uss.config as cfg
        from uss.__main__ import cmd_init

        tmp_dir = tmp_path / "tmp"
        tmp_dir.mkdir(parents=True)
        orphan = tmp_dir / "orphan.tmp.parquet"
        orphan.write_bytes(b"stale")

        for attr in ("DATA_DIR", "OHLCV_DIR", "CONSOLIDATED_DIR", "BENCHMARK_DIR",
                     "UNIVERSE_DIR", "STATE_DIR", "QUALITY_DIR", "LOGS_DIR"):
            monkeypatch.setattr(cfg, attr, tmp_path / attr.lower())
        monkeypatch.setattr(cfg, "TMP_DIR", tmp_dir)

        args = argparse.Namespace(verbose=False)
        cmd_init(args)
        assert not orphan.exists(), "orphan 暫存檔應被清除"


# ---------------------------------------------------------------------------
# cmd_status
# ---------------------------------------------------------------------------


class TestCmdStatus:
    """cmd_status 在各種資料存在/不存在狀態下均正常運行。"""

    def test_status_no_data_returns_zero(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        """無任何資料時 cmd_status 應回傳 0，並列印 NOT FOUND 提示。"""
        import uss.config as cfg
        from uss.__main__ import cmd_status

        ohlcv_dir = tmp_path / "ohlcv"
        ohlcv_dir.mkdir()
        state_dir = tmp_path / "state"
        state_dir.mkdir()

        monkeypatch.setattr(cfg, "UNIVERSE_DIR", tmp_path / "universe")
        monkeypatch.setattr(cfg, "CONSOLIDATED_DIR", tmp_path / "consolidated")
        monkeypatch.setattr(cfg, "OHLCV_DIR", ohlcv_dir)
        monkeypatch.setattr(cfg, "STATE_DIR", state_dir)

        args = argparse.Namespace(verbose=False)
        result = cmd_status(args)
        assert result == 0

        output = capsys.readouterr().out
        # 沒有資料時應提示未建立
        assert "未建立" in output

    def test_status_with_state_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        """有 download_state.json 時應顯示統計數字。"""
        import uss.config as cfg
        from uss.__main__ import cmd_status

        state_dir = tmp_path / "state"
        state_dir.mkdir()
        state_data = {
            "AAPL": {"status": "ok", "rows": 1000, "updated_at": "2026-03-16T00:00:00Z"},
            "BADTICKER": {"status": "failed", "error": "timeout", "updated_at": "2026-03-16T00:00:00Z"},
        }
        (state_dir / "download_state.json").write_text(
            json.dumps(state_data), encoding="utf-8"
        )

        ohlcv_dir = tmp_path / "ohlcv"
        ohlcv_dir.mkdir()

        monkeypatch.setattr(cfg, "UNIVERSE_DIR", tmp_path / "universe")
        monkeypatch.setattr(cfg, "CONSOLIDATED_DIR", tmp_path / "consolidated")
        monkeypatch.setattr(cfg, "OHLCV_DIR", ohlcv_dir)
        monkeypatch.setattr(cfg, "STATE_DIR", state_dir)

        args = argparse.Namespace(verbose=False)
        result = cmd_status(args)
        assert result == 0

        output = capsys.readouterr().out
        assert "1 ok" in output or "ok" in output  # ok count 印出
        assert "1 failed" in output or "failed" in output

    def test_status_ohlcv_files_counted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        """OHLCV 目錄有 .parquet 檔時應顯示正確數量。"""
        import uss.config as cfg
        from uss.__main__ import cmd_status

        ohlcv_dir = tmp_path / "ohlcv"
        ohlcv_dir.mkdir()
        for sym in ("AAPL", "MSFT", "TSLA"):
            (ohlcv_dir / f"{sym}.parquet").write_bytes(b"fake")

        state_dir = tmp_path / "state"
        state_dir.mkdir()

        monkeypatch.setattr(cfg, "UNIVERSE_DIR", tmp_path / "universe")
        monkeypatch.setattr(cfg, "CONSOLIDATED_DIR", tmp_path / "consolidated")
        monkeypatch.setattr(cfg, "OHLCV_DIR", ohlcv_dir)
        monkeypatch.setattr(cfg, "STATE_DIR", state_dir)

        args = argparse.Namespace(verbose=False)
        cmd_status(args)
        output = capsys.readouterr().out
        assert "3" in output  # 3 個 parquet 檔


# ---------------------------------------------------------------------------
# cmd_retry
# ---------------------------------------------------------------------------


class TestCmdRetry:
    """cmd_retry 正確篩選並重試 symbol。"""

    def test_retry_no_symbols_returns_zero(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        """無需重試的 symbol 時應回傳 0 並列印提示。"""
        import uss.config as cfg
        from uss.__main__ import cmd_retry

        state_dir = tmp_path / "state"
        state_dir.mkdir()
        # State 只有 ok symbol
        state_data = {"AAPL": {"status": "ok"}}
        (state_dir / "download_state.json").write_text(
            json.dumps(state_data), encoding="utf-8"
        )
        monkeypatch.setattr(cfg, "STATE_DIR", state_dir)

        args = argparse.Namespace(status="failed,truncated", verbose=False)
        result = cmd_retry(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "無需重試" in output

    def test_retry_calls_run_for_failed_symbols(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """有 failed symbol 時應呼叫 dl_run 並回傳 0。"""
        import uss.config as cfg
        from uss.__main__ import cmd_retry

        state_dir = tmp_path / "state"
        state_dir.mkdir()
        state_data = {
            "AAPL": {"status": "ok"},
            "BADTICKER": {"status": "failed", "error": "timeout"},
        }
        (state_dir / "download_state.json").write_text(
            json.dumps(state_data), encoding="utf-8"
        )
        monkeypatch.setattr(cfg, "STATE_DIR", state_dir)

        called_with: list[list[str]] = []

        def _fake_run(symbols: list[str], **kwargs: object) -> dict:
            called_with.append(symbols)
            return {"BADTICKER": {"status": "ok"}}

        monkeypatch.setattr("uss.downloader.run", _fake_run)

        args = argparse.Namespace(status="failed,truncated", verbose=False)
        result = cmd_retry(args)
        assert result == 0
        assert called_with == [["BADTICKER"]]


# ---------------------------------------------------------------------------
# cmd_benchmarks
# ---------------------------------------------------------------------------


class TestCmdBenchmarks:
    """cmd_benchmarks 依 download_benchmarks 結果決定回傳碼。"""

    def test_benchmarks_all_ok_returns_zero(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        monkeypatch.setattr(
            "uss.downloader.download_benchmarks",
            lambda **kwargs: {"QQQ": True, "GSPC": True},
        )
        from uss.__main__ import cmd_benchmarks

        args = argparse.Namespace(force=False, verbose=False)
        result = cmd_benchmarks(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "QQQ: OK" in output

    def test_benchmarks_one_fails_returns_one(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        monkeypatch.setattr(
            "uss.downloader.download_benchmarks",
            lambda **kwargs: {"QQQ": True, "GSPC": False},
        )
        from uss.__main__ import cmd_benchmarks

        args = argparse.Namespace(force=False, verbose=False)
        result = cmd_benchmarks(args)
        assert result == 1
        output = capsys.readouterr().out
        assert "GSPC: FAILED" in output


# ---------------------------------------------------------------------------
# cmd_validate
# ---------------------------------------------------------------------------


class TestCmdValidate:
    """cmd_validate 呼叫品質模組，回傳 0。"""

    def test_validate_returns_zero(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        import polars as pl

        import uss.config as cfg
        from uss.__main__ import cmd_validate

        ohlcv_dir = tmp_path / "ohlcv"
        ohlcv_dir.mkdir()
        state_dir = tmp_path / "state"
        state_dir.mkdir()

        monkeypatch.setattr(cfg, "OHLCV_DIR", ohlcv_dir)
        monkeypatch.setattr(cfg, "STATE_DIR", state_dir)

        args = argparse.Namespace(verbose=False)
        result = cmd_validate(args)
        assert result == 0


# ---------------------------------------------------------------------------
# cmd_consolidate
# ---------------------------------------------------------------------------


class TestCmdConsolidate:
    """cmd_consolidate 呼叫 build_consolidated 並回傳 0。"""

    def test_consolidate_empty_dir_returns_zero(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        import uss.config as cfg
        from uss.__main__ import cmd_consolidate

        ohlcv_dir = tmp_path / "ohlcv"
        ohlcv_dir.mkdir()
        consolidated_dir = tmp_path / "consolidated"
        consolidated_dir.mkdir()
        tmp_dir = tmp_path / "tmp"
        tmp_dir.mkdir()

        monkeypatch.setattr(cfg, "OHLCV_DIR", ohlcv_dir)
        monkeypatch.setattr(cfg, "CONSOLIDATED_DIR", consolidated_dir)
        monkeypatch.setattr(cfg, "TMP_DIR", tmp_dir)

        args = argparse.Namespace(verbose=False)
        result = cmd_consolidate(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "0" in output  # 空目錄 → 0 列


# ---------------------------------------------------------------------------
# cmd_bootstrap（mocked）
# ---------------------------------------------------------------------------


class TestCmdBootstrap:
    """cmd_bootstrap 根據 state 決定回傳碼。"""

    def _make_universe_parquet(self, path: Path) -> None:
        """建立最小化 universe.parquet 供測試。"""
        import polars as pl

        df = pl.DataFrame(
            {
                "symbol": ["AAPL"],
                "yf_symbol": ["AAPL"],
                "name": ["Apple Inc."],
                "exchange": ["Q"],
                "security_type": ["stock"],
                "is_test": [False],
            }
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        df.write_parquet(path)

    def test_bootstrap_all_ok_returns_zero(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import uss.config as cfg
        from uss.__main__ import cmd_bootstrap

        universe_dir = tmp_path / "universe"
        self._make_universe_parquet(universe_dir / "universe.parquet")
        monkeypatch.setattr(cfg, "UNIVERSE_DIR", universe_dir)

        def _fake_run(symbols: list[str], **kwargs: object) -> dict:
            return {s: {"status": "ok"} for s in symbols}

        monkeypatch.setattr("uss.downloader.run", _fake_run)

        args = argparse.Namespace(start=None, force=False, verbose=False)
        result = cmd_bootstrap(args)
        assert result == 0

    def test_bootstrap_partial_fail_returns_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import uss.config as cfg
        from uss.__main__ import cmd_bootstrap

        universe_dir = tmp_path / "universe"
        self._make_universe_parquet(universe_dir / "universe.parquet")
        monkeypatch.setattr(cfg, "UNIVERSE_DIR", universe_dir)

        def _fake_run(symbols: list[str], **kwargs: object) -> dict:
            return {"AAPL": {"status": "failed", "error": "timeout"}}

        monkeypatch.setattr("uss.downloader.run", _fake_run)

        args = argparse.Namespace(start=None, force=False, verbose=False)
        result = cmd_bootstrap(args)
        assert result == 1


# ---------------------------------------------------------------------------
# main() 例外處理
# ---------------------------------------------------------------------------


class TestMain:
    """main() 正確處理各種例外，回傳對應的 exit code。"""

    def test_main_file_not_found_returns_two(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """指令函式拋出 FileNotFoundError 時 main() 回傳 2。"""
        from uss.__main__ import COMMANDS

        monkeypatch.setitem(
            COMMANDS, "status", lambda args: (_ for _ in ()).throw(FileNotFoundError("missing"))
        )

        # 直接呼叫 main，繞過 sys.exit
        import uss.__main__ as m

        original = m.build_parser

        def _patched_parser() -> argparse.ArgumentParser:
            p = original()
            return p

        with patch.object(m, "build_parser", _patched_parser):
            with patch("sys.argv", ["uss", "status"]):
                code = m.main()
        assert code == 2

    def test_main_general_exception_returns_two(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """指令函式拋出一般例外時 main() 回傳 2。"""
        from uss.__main__ import COMMANDS

        monkeypatch.setitem(
            COMMANDS, "status", lambda args: (_ for _ in ()).throw(RuntimeError("boom"))
        )

        import uss.__main__ as m

        with patch("sys.argv", ["uss", "status"]):
            code = m.main()
        assert code == 2

    def test_main_unknown_command_returns_one(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """COMMANDS 找不到的指令應回傳 1（parser 的 required 通常先攔截，此測試直接操控）。"""
        import uss.__main__ as m

        # 模擬 args.command 對應到不存在的 key
        fake_args = argparse.Namespace(command="nonexistent", verbose=False)
        with patch.object(m, "build_parser") as mock_parser:
            mock_parser.return_value.parse_args.return_value = fake_args
            with patch("sys.argv", ["uss", "nonexistent"]):
                code = m.main()
        assert code == 1


# ---------------------------------------------------------------------------
# _setup_logging
# ---------------------------------------------------------------------------


class TestSetupLogging:
    """_setup_logging 在正常路徑下不應拋出例外。"""

    def test_setup_logging_verbose(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import uss.config as cfg
        from uss.__main__ import _setup_logging

        monkeypatch.setattr(cfg, "LOGS_DIR", tmp_path / "logs")

        # 重置 root logger handlers 避免 basicConfig 忽略（已配置時跳過）
        root = logging.getLogger()
        old_handlers = root.handlers[:]
        root.handlers.clear()

        try:
            _setup_logging(verbose=True)
            assert logging.getLogger().level == logging.DEBUG
        finally:
            # 復原 handlers，避免污染其他測試
            root.handlers.clear()
            root.handlers.extend(old_handlers)

    def test_setup_logging_creates_log_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import uss.config as cfg
        from uss.__main__ import _setup_logging

        logs_dir = tmp_path / "logs"
        monkeypatch.setattr(cfg, "LOGS_DIR", logs_dir)

        root = logging.getLogger()
        old_handlers = root.handlers[:]
        root.handlers.clear()

        try:
            _setup_logging(verbose=False)
            log_files = list(logs_dir.glob("uss_*.log"))
            assert len(log_files) == 1, "應建立一個日期命名的 log 檔"
        finally:
            root.handlers.clear()
            root.handlers.extend(old_handlers)

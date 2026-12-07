from __future__ import annotations

import io
import json
import logging
import os
import re
import stat
import sys
from pathlib import Path

import click
import httpx
import pydicom
import pytest
from click.testing import CliRunner
from conftest import config_seam

from xnatctl.cli.common import Context, ExitCode, global_options, handle_errors
from xnatctl.cli.main import cli
from xnatctl.core.client import XNATClient
from xnatctl.core.config import Config, Profile
from xnatctl.core.exceptions import ServerUnreachableError
from xnatctl.core.fsutil import POSIX_PERMISSIONS
from xnatctl.core.logging import (
    FILE_ONLY_ATTR,
    LOG_FILE_BACKUP_COUNT,
    DetailsWithheldError,
    JsonLinesFormatter,
    _JsonLinesFileHandler,
    install_log_file,
    new_correlation_id,
    remove_log_file,
    withhold_details,
)

SECRET_URL = "https://xnat.example.org/data?token=s3cret"


def read_lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


_TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")


def _strip_timestamps(text: str) -> str:
    return _TIMESTAMP_RE.sub("<TS>", text)


def _make_record(
    msg: str,
    *,
    level: int = logging.DEBUG,
    exc_info: tuple | None = None,
    corr: str = "abc123",
    extra: dict | None = None,
) -> logging.LogRecord:
    record = logging.LogRecord("xnatctl.core.transport", level, __file__, 1, msg, (), exc_info)
    record.corr = corr
    for key, value in (extra or {}).items():
        setattr(record, key, value)
    return record


class TestJsonLinesFormatterShape:
    def test_envelope_has_the_documented_fields(self) -> None:
        record = _make_record("GET /data/projects -> 200")
        payload = json.loads(JsonLinesFormatter().format(record))

        assert payload["level"] == "DEBUG"
        assert payload["logger"] == "xnatctl.core.transport"
        assert payload["corr"] == "abc123"
        assert payload["msg"] == "GET /data/projects -> 200"
        assert "ts" in payload
        assert "exc" not in payload
        assert "event" not in payload

    def test_missing_corr_defaults_to_dash(self) -> None:
        record = logging.LogRecord("x", logging.INFO, __file__, 1, "hello", (), None)
        payload = json.loads(JsonLinesFormatter().format(record))
        assert payload["corr"] == "-"

    def test_typed_event_fields_are_carried(self) -> None:
        record = _make_record(
            "GET /data/projects -> 200 in 12ms (attempt 1/4)",
            extra={
                "event": "http_request",
                "method": "GET",
                "status": 200,
                "attempt": 1,
                "duration_ms": 12,
            },
        )
        payload = json.loads(JsonLinesFormatter().format(record))

        assert payload["event"] == "http_request"
        assert payload["method"] == "GET"
        assert payload["status"] == 200
        assert payload["attempt"] == 1
        assert payload["duration_ms"] == 12

    def test_no_event_means_no_typed_fields(self) -> None:
        record = _make_record("plain line")
        payload = json.loads(JsonLinesFormatter().format(record))
        assert "method" not in payload
        assert "status" not in payload


class TestJsonLinesFormatterTracebackRedaction:
    def test_traceback_secret_is_redacted(self) -> None:
        try:
            raise RuntimeError(f"fetch failed: {SECRET_URL}")
        except RuntimeError:
            record = _make_record("Operation failed", level=logging.ERROR, exc_info=sys.exc_info())

        payload = json.loads(JsonLinesFormatter().format(record))

        assert "s3cret" not in payload["exc"]
        assert "token=***" in payload["exc"]

    def test_traceback_without_secrets_is_left_readable(self) -> None:
        try:
            raise RuntimeError("plain failure, no urls here")
        except RuntimeError:
            record = _make_record("Operation failed", level=logging.ERROR, exc_info=sys.exc_info())

        payload = json.loads(JsonLinesFormatter().format(record))
        assert "plain failure, no urls here" in payload["exc"]

    def test_traceback_session_cookie_is_redacted(self) -> None:
        try:
            raise ValueError("bad header: Cookie: JSESSIONID=ABCDEF0123456789")
        except ValueError:
            record = _make_record("Operation failed", level=logging.ERROR, exc_info=sys.exc_info())

        payload = json.loads(JsonLinesFormatter().format(record))

        assert "ABCDEF0123456789" not in payload["exc"]
        assert "JSESSIONID=***" in payload["exc"]

    def test_a_malformed_url_in_the_traceback_does_not_break_formatting(self) -> None:
        try:
            raise ValueError("bad url http://[x?token=s3cret")
        except ValueError:
            record = _make_record("Operation failed", level=logging.ERROR, exc_info=sys.exc_info())

        payload = json.loads(JsonLinesFormatter().format(record))

        assert "s3cret" not in payload["exc"]

    def test_a_non_string_field_is_redacted_and_still_serializes(self) -> None:
        record = _make_record(
            "request",
            extra={
                "event": "http",
                "method": b"Cookie: JSESSIONID=ABCDEF0123456789",
                "status": 500,
            },
        )
        record.attempt = {(1, 2): SECRET_URL}

        payload = json.loads(JsonLinesFormatter().format(record))

        assert "ABCDEF0123456789" not in payload["method"]
        assert "s3cret" not in payload["attempt"]
        assert payload["status"] == 500

    def test_no_exc_info_means_no_exc_key(self) -> None:
        record = _make_record("Operation failed", level=logging.ERROR)
        payload = json.loads(JsonLinesFormatter().format(record))
        assert "exc" not in payload


class TestJsonLinesFormatterExtraFieldRedaction:
    def test_a_secret_bearing_event_string_is_redacted(self) -> None:
        record = _make_record("plain message", extra={"event": SECRET_URL})
        payload = json.loads(JsonLinesFormatter().format(record))

        assert "s3cret" not in payload["event"]
        assert "token=***" in payload["event"]

    def test_a_secret_bearing_typed_field_is_redacted(self) -> None:
        record = _make_record(
            "plain message",
            extra={"event": "http_request", "method": SECRET_URL},
        )
        payload = json.loads(JsonLinesFormatter().format(record))

        assert "s3cret" not in payload["method"]
        assert "token=***" in payload["method"]

    def test_non_string_typed_fields_pass_through_untouched(self) -> None:
        record = _make_record(
            "plain message",
            extra={"event": "http_request", "status": 200, "attempt": 1, "duration_ms": 12},
        )
        payload = json.loads(JsonLinesFormatter().format(record))

        assert payload["status"] == 200
        assert payload["attempt"] == 1
        assert payload["duration_ms"] == 12


@pytest.mark.usefixtures("clean_root")
class TestCliCommonLoggerNamePinned:
    def test_log_file_only_uses_the_pinned_logger_name(self, tmp_path: Path) -> None:
        from xnatctl.cli.common.errors import _log_file_only

        path = tmp_path / "diag.log"
        install_log_file(path)
        try:
            _log_file_only("test message", event="test")
        finally:
            remove_log_file(path)

        (entry,) = read_lines(path)
        assert entry["logger"] == "xnatctl.cli.common"


@pytest.mark.usefixtures("clean_root")
class TestInstallLogFile:
    def test_file_receives_debug_lines_end_to_end(self, tmp_path: Path) -> None:
        path = tmp_path / "diag.log"
        install_log_file(path)

        logging.getLogger("xnatctl.test.log_file").debug("hello %s", "world")

        (entry,) = read_lines(path)
        assert entry["msg"] == "hello world"
        assert entry["level"] == "DEBUG"

    def test_second_call_for_the_same_path_does_not_duplicate_the_handler(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "diag.log"
        install_log_file(path)
        install_log_file(path)
        install_log_file(str(path))

        logging.getLogger("xnatctl.test.log_file").debug("once")

        assert len(read_lines(path)) == 1

    def test_relative_path_spelling_resolves_to_the_same_handler(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "diag.log"
        monkeypatch.chdir(tmp_path)
        install_log_file(path)
        install_log_file("diag.log")

        logging.getLogger("xnatctl.test.log_file").debug("once")

        assert len(read_lines(path)) == 1

    @pytest.mark.skipif(
        not POSIX_PERMISSIONS, reason="POSIX permission bits are not meaningful on this platform"
    )
    def test_file_is_created_owner_only(self, tmp_path: Path) -> None:
        path = tmp_path / "diag.log"
        install_log_file(path)
        logging.getLogger("xnatctl.test.log_file").debug("hello")

        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    @pytest.mark.skipif(
        not POSIX_PERMISSIONS, reason="POSIX permission bits are not meaningful on this platform"
    )
    def test_preexisting_world_readable_file_is_tightened(self, tmp_path: Path) -> None:
        path = tmp_path / "diag.log"
        path.write_text("")
        os.chmod(path, 0o644)

        install_log_file(path)

        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    def test_rotation_triggers_at_the_cap(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import xnatctl.core.logging as logging_module

        monkeypatch.setattr(logging_module, "LOG_FILE_MAX_BYTES", 200)
        path = tmp_path / "diag.log"
        install_log_file(path)

        logger = logging.getLogger("xnatctl.test.log_file")
        for i in range(50):
            logger.debug("padding line number %d to grow the file past the cap", i)

        assert LOG_FILE_BACKUP_COUNT == 1
        backup = path.with_name(path.name + ".1")
        assert backup.exists()

        if POSIX_PERMISSIONS:
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            assert stat.S_IMODE(backup.stat().st_mode) == 0o600

    def test_root_level_drops_to_debug_while_stderr_handler_stays_at_its_tier(
        self, tmp_path: Path
    ) -> None:
        from xnatctl.core.logging import setup_logging

        setup_logging(quiet=True)
        stderr_handlers_before = [
            h for h in logging.getLogger().handlers if not isinstance(h, logging.FileHandler)
        ]
        assert all(h.level == logging.ERROR for h in stderr_handlers_before)

        install_log_file(tmp_path / "diag.log")

        assert logging.getLogger().level == logging.DEBUG
        stderr_handlers_after = [
            h for h in logging.getLogger().handlers if not isinstance(h, logging.FileHandler)
        ]
        assert all(h.level == logging.ERROR for h in stderr_handlers_after)

        setup_logging(quiet=True)
        assert logging.getLogger().level == logging.DEBUG
        assert all(h.level == logging.ERROR for h in stderr_handlers_after)

    def test_handler_encoding_is_pinned_utf8(self, tmp_path: Path) -> None:
        install_log_file(tmp_path / "diag.log")
        (handler,) = [
            h for h in logging.getLogger().handlers if isinstance(h, _JsonLinesFileHandler)
        ]
        assert handler.encoding == "utf-8"


@pytest.mark.usefixtures("clean_root")
class TestFileScopeFilter:
    def test_third_party_logger_is_excluded_from_the_file(self, tmp_path: Path) -> None:
        path = tmp_path / "diag.log"
        install_log_file(path)
        try:
            logging.getLogger("pynetdicom.assoc").debug("ASSOCIATE request received from 1.2.3.4")
            logging.getLogger("xnatctl.test.log_file").debug("xnatctl line")
        finally:
            remove_log_file(path)

        entries = read_lines(path)
        assert len(entries) == 1
        assert entries[0]["logger"] == "xnatctl.test.log_file"

    def test_xnatctl_root_logger_itself_is_admitted(self, tmp_path: Path) -> None:
        path = tmp_path / "diag.log"
        install_log_file(path)
        try:
            logging.getLogger("xnatctl").debug("bare xnatctl logger")
        finally:
            remove_log_file(path)

        entries = read_lines(path)
        assert len(entries) == 1
        assert entries[0]["logger"] == "xnatctl"

    def test_httpx_reaches_the_file_only_under_the_trace_tier(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("XNATCTL_DEBUG", raising=False)
        path = tmp_path / "diag.log"
        install_log_file(path)

        httpx_logger = logging.getLogger("httpx")
        httpcore_logger = logging.getLogger("httpcore")
        saved_levels = (httpx_logger.level, httpcore_logger.level)
        httpx_logger.setLevel(logging.DEBUG)
        httpcore_logger.setLevel(logging.DEBUG)
        try:
            httpx_logger.debug("httpx debug line, no trace")
            assert read_lines(path) == []

            monkeypatch.setenv("XNATCTL_DEBUG", "1")
            httpcore_logger.debug("httpcore debug line, trace on")
        finally:
            httpx_logger.setLevel(saved_levels[0])
            httpcore_logger.setLevel(saved_levels[1])
            remove_log_file(path)

        entries = read_lines(path)
        assert any(e["logger"] == "httpcore" for e in entries)


@pytest.mark.usefixtures("clean_root")
class TestRemoveLogFile:
    def test_detaches_and_closes_the_handler(self, tmp_path: Path) -> None:
        path = tmp_path / "diag.log"
        install_log_file(path)
        assert any(isinstance(h, _JsonLinesFileHandler) for h in logging.getLogger().handlers)

        remove_log_file(path)

        assert not any(isinstance(h, _JsonLinesFileHandler) for h in logging.getLogger().handlers)
        logging.getLogger("xnatctl.test.log_file").debug("after removal")
        assert read_lines(path) == []

    def test_without_a_path_removes_every_diagnostics_handler(self, tmp_path: Path) -> None:
        install_log_file(tmp_path / "a.log")
        install_log_file(tmp_path / "b.log")

        remove_log_file()

        assert not any(isinstance(h, _JsonLinesFileHandler) for h in logging.getLogger().handlers)

    def test_a_specific_path_leaves_others_attached(self, tmp_path: Path) -> None:
        path_a = tmp_path / "a.log"
        path_b = tmp_path / "b.log"
        install_log_file(path_a)
        install_log_file(path_b)
        try:
            remove_log_file(path_a)

            handlers = [
                h for h in logging.getLogger().handlers if isinstance(h, _JsonLinesFileHandler)
            ]
            assert len(handlers) == 1
            assert Path(handlers[0].baseFilename) == path_b.resolve()
        finally:
            remove_log_file(path_b)


class TestCorrelationId:
    def test_id_is_constant_across_records_until_regenerated(self) -> None:
        import io

        from xnatctl.core.logging import install_redaction_filter

        first = new_correlation_id()

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        logger = logging.getLogger("xnatctl.test.corr")
        logger.handlers = [handler]
        logger.propagate = False
        logger.setLevel(logging.DEBUG)
        install_redaction_filter(logger)
        handler.setFormatter(logging.Formatter("%(corr)s"))
        try:
            logger.debug("one")
            logger.debug("two")
        finally:
            logger.handlers = []

        lines = stream.getvalue().splitlines()
        assert lines == [first, first]

    def test_regenerating_changes_the_id(self) -> None:
        first = new_correlation_id()
        second = new_correlation_id()
        assert first != second

    def test_visible_from_a_threadpoolexecutor_worker(self) -> None:
        import io
        from concurrent.futures import ThreadPoolExecutor

        from xnatctl.core.logging import install_redaction_filter

        expected = new_correlation_id()

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        logger = logging.getLogger("xnatctl.test.worker_corr")
        logger.handlers = [handler]
        logger.propagate = False
        logger.setLevel(logging.DEBUG)
        install_redaction_filter(logger)
        handler.setFormatter(logging.Formatter("%(corr)s"))

        def _log_from_worker() -> None:
            logger.debug("from a worker thread")

        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_log_from_worker).result()
        finally:
            logger.handlers = []

        assert stream.getvalue().strip() == expected


@pytest.mark.usefixtures("clean_root")
class TestTransportHttpTraceReachesTheFile:
    def test_real_request_produces_a_typed_redacted_json_line(self, tmp_path: Path) -> None:
        from xnatctl.core.logging import setup_logging

        setup_logging()
        install_log_file(tmp_path / "diag.log")

        client = XNATClient(
            base_url="https://xnat.example.org",
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"ok": True})),
        )
        client.get("/data/projects", params={"token": "s3cret", "format": "json"})

        entries = [e for e in read_lines(tmp_path / "diag.log") if e.get("event") == "http_request"]
        (entry,) = entries
        assert entry["method"] == "GET"
        assert entry["status"] == 200
        assert entry["attempt"] == 1
        assert isinstance(entry["duration_ms"], int)
        assert "s3cret" not in entry["msg"]
        assert "token=***" in entry["msg"]
        assert "format=json" in entry["msg"]


class TestConfigField:
    def test_defaults_to_none(self) -> None:
        assert Config().log_file is None

    def test_save_and_load_round_trip(self, tmp_path: Path) -> None:
        path = tmp_path / "config.yaml"
        target = str(tmp_path / "diag.log")
        config = Config(
            profiles={"default": Profile(url="https://xnat.example.org", name="default")}
        )
        config.log_file = target
        config.save(path)

        assert Config.load(path).log_file == target

    def test_old_config_without_the_key_loads_with_none(self, tmp_path: Path) -> None:
        path = tmp_path / "config.yaml"
        path.write_text("version: 1\ndefault_profile: default\nprofiles: {}\n")
        assert Config.load(path).log_file is None


_PROBE_LOGGER = logging.getLogger("xnatctl.test.log_file_probe")


@cli.command("__probe_log_file__", hidden=True)
@global_options
@handle_errors
def _probe_log_file(ctx: Context) -> None:
    """Hidden probe: emits one DEBUG line carrying a secret-shaped URL."""
    del ctx
    _PROBE_LOGGER.debug("GET %s -> 200", SECRET_URL)
    click.echo("probe done")


@cli.command("__probe_log_file_fail__", hidden=True)
@global_options
@handle_errors
def _probe_log_file_fail(ctx: Context) -> None:
    """Hidden probe: raises an unexpected exception WITHOUT logging it itself.

    Deliberately does not call ``logging`` at all -- the point is proving
    ``render_cli_error``/``handle_errors`` put the failure in the diagnostics
    file on their own, not that a command can choose to.
    """
    del ctx
    raise RuntimeError(f"boom while fetching {SECRET_URL}")


@cli.command("__probe_log_file_xnat_error__", hidden=True)
@global_options
@handle_errors
def _probe_log_file_xnat_error(ctx: Context) -> None:
    """Hidden probe: raises a typed XNATCtlError, again without self-logging."""
    del ctx
    raise ServerUnreachableError(SECRET_URL)


@cli.command("__probe_log_file_system_exit__", hidden=True)
@global_options
@handle_errors
def _probe_log_file_system_exit(ctx: Context) -> None:
    """Hidden probe: an early ``SystemExit``, mirroring ``whoami``'s
    "not authenticated" -> ``ExitCode.AUTH_ERROR`` path (never routed through
    ``except Exception``, since ``SystemExit`` is a ``BaseException``).
    """
    del ctx
    click.echo("Not authenticated.", err=True)
    raise SystemExit(ExitCode.AUTH_ERROR)


@cli.command("__probe_log_file_keyboard_interrupt__", hidden=True)
@global_options
@handle_errors
def _probe_log_file_keyboard_interrupt(ctx: Context) -> None:
    """Hidden probe: simulates Ctrl+C mid-operation."""
    del ctx
    raise KeyboardInterrupt()


@cli.command("__probe_log_file_abort__", hidden=True)
@global_options
@handle_errors
def _probe_log_file_abort(ctx: Context) -> None:
    """Hidden probe: simulates a declined destructive-op confirmation."""
    del ctx
    raise click.Abort()


@cli.command("__probe_log_file_undecorated__", hidden=True)
def _probe_log_file_undecorated() -> None:
    """Hidden probe carrying NEITHER @global_options NOR @handle_errors.

    Proves the root callback's own activation (cli/main.py) -- not
    @global_options -- is what makes --log-file/XNATCTL_LOG_FILE reach the
    16 real commands that carry no @global_options at all: config init/use-
    context/current-context/add-profile/remove-profile/set-password, every
    dicom subcommand, every completion subcommand, project transfer-init,
    local extract.
    """
    _PROBE_LOGGER.debug("GET %s -> 200", SECRET_URL)
    click.echo("probe done")


@cli.command("__probe_log_file_tiers__", hidden=True)
@global_options
@handle_errors
def _probe_log_file_tiers(ctx: Context) -> None:
    """Hidden probe: logs at DEBUG and WARNING, for stderr-parity checks.

    A DEBUG line only shows on stderr under -v/XNATCTL_DEBUG; a WARNING line
    shows at every tier except --quiet (which raises the stderr floor to
    ERROR). Between the two, every verbosity tier this feature must leave
    untouched has SOME stderr content to compare.
    """
    del ctx
    _PROBE_LOGGER.debug("debug tier line")
    _PROBE_LOGGER.warning("warning tier line")
    click.echo("probe done")


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.mark.usefixtures("clean_root")
class TestCliActivation:
    def test_subcommand_flag_activates_the_file(self, tmp_path: Path, runner: CliRunner) -> None:
        path = tmp_path / "diag.log"
        with config_seam(Config()):
            result = runner.invoke(cli, ["__probe_log_file__", "--log-file", str(path)])

        assert result.exit_code == 0, result.output
        lines = read_lines(path)
        assert any("token=***" in e["msg"] for e in lines)
        assert "s3cret" not in json.dumps(lines)

    def test_root_flag_activates_the_file(self, tmp_path: Path, runner: CliRunner) -> None:
        path = tmp_path / "diag.log"
        with config_seam(Config()):
            result = runner.invoke(cli, ["--log-file", str(path), "__probe_log_file__"])

        assert result.exit_code == 0, result.output
        assert read_lines(path)

    def test_env_var_activates_the_file(
        self, tmp_path: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "diag.log"
        monkeypatch.setenv("XNATCTL_LOG_FILE", str(path))
        with config_seam(Config()):
            result = runner.invoke(cli, ["__probe_log_file__"])

        assert result.exit_code == 0, result.output
        assert read_lines(path)

    def test_config_key_activates_the_file(
        self, tmp_path: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("XNATCTL_LOG_FILE", raising=False)
        path = tmp_path / "diag.log"
        with config_seam(Config(log_file=str(path))):
            result = runner.invoke(cli, ["__probe_log_file__"])

        assert result.exit_code == 0, result.output
        assert read_lines(path)

    def test_flag_wins_over_env_and_config(
        self, tmp_path: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        flag_path = tmp_path / "flag.log"
        env_path = tmp_path / "env.log"
        config_path = tmp_path / "config.log"
        monkeypatch.setenv("XNATCTL_LOG_FILE", str(env_path))
        with config_seam(Config(log_file=str(config_path))):
            result = runner.invoke(cli, ["__probe_log_file__", "--log-file", str(flag_path)])

        assert result.exit_code == 0, result.output
        assert read_lines(flag_path)
        assert read_lines(env_path) == []
        assert not config_path.exists()

    def test_root_flag_beats_env_for_a_decorated_command(
        self, tmp_path: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        flag_path = tmp_path / "flag.log"
        env_path = tmp_path / "env.log"
        monkeypatch.setenv("XNATCTL_LOG_FILE", str(env_path))
        with config_seam(Config()):
            result = runner.invoke(cli, ["--log-file", str(flag_path), "__probe_log_file__"])

        assert result.exit_code == 0, result.output
        assert read_lines(flag_path)
        assert not env_path.exists()

    def test_env_wins_over_config(
        self, tmp_path: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        env_path = tmp_path / "env.log"
        config_path = tmp_path / "config.log"
        monkeypatch.setenv("XNATCTL_LOG_FILE", str(env_path))
        with config_seam(Config(log_file=str(config_path))):
            result = runner.invoke(cli, ["__probe_log_file__"])

        assert result.exit_code == 0, result.output
        assert read_lines(env_path)
        assert not config_path.exists()

    def test_no_source_means_no_file(
        self, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("XNATCTL_LOG_FILE", raising=False)
        with config_seam(Config()):
            result = runner.invoke(cli, ["__probe_log_file__"])

        assert result.exit_code == 0, result.output
        assert not [
            h for h in logging.getLogger().handlers if isinstance(h, _JsonLinesFileHandler)
        ], "a diagnostics file was opened with no flag, env var or config key asking for one"


@pytest.mark.usefixtures("clean_root")
class TestCliBehavior:
    def test_quiet_mode_keeps_stderr_quiet_while_file_gets_debug(
        self, tmp_path: Path, runner: CliRunner
    ) -> None:
        path = tmp_path / "diag.log"
        with config_seam(Config()):
            result = runner.invoke(cli, ["--quiet", "__probe_log_file__", "--log-file", str(path)])

        assert result.exit_code == 0, result.output
        assert "GET " not in result.output
        assert "probe done" in result.output

        lines = read_lines(path)
        assert any(e["level"] == "DEBUG" and "GET " in e["msg"] for e in lines)

    def test_appends_across_invocations_with_distinct_correlation_ids(
        self, tmp_path: Path, runner: CliRunner
    ) -> None:
        path = tmp_path / "diag.log"
        with config_seam(Config()):
            first = runner.invoke(cli, ["__probe_log_file__", "--log-file", str(path)])
            second = runner.invoke(cli, ["__probe_log_file__", "--log-file", str(path)])

        assert first.exit_code == 0, first.output
        assert second.exit_code == 0, second.output

        lines = read_lines(path)
        assert len(lines) == 2
        assert lines[0]["corr"] != lines[1]["corr"]

    def test_failing_command_still_writes_the_artifact(
        self, tmp_path: Path, runner: CliRunner
    ) -> None:
        path = tmp_path / "diag.log"
        with config_seam(Config()):
            result = runner.invoke(cli, ["__probe_log_file_fail__", "--log-file", str(path)])

        assert result.exit_code != 0
        lines = read_lines(path)
        error_entries = [e for e in lines if e["level"] == "ERROR"]
        assert error_entries
        entry = error_entries[0]
        assert entry["event"] == "command_failed"
        assert "exc" in entry
        assert "s3cret" not in json.dumps(entry)
        assert "token=***" in entry["exc"]
        assert entry["logger"] == "xnatctl.cli.common"

    def test_xnatctl_error_is_captured_without_any_self_logging(
        self, tmp_path: Path, runner: CliRunner
    ) -> None:
        path = tmp_path / "diag.log"
        with config_seam(Config()):
            result = runner.invoke(cli, ["__probe_log_file_xnat_error__", "--log-file", str(path)])

        assert result.exit_code != 0
        lines = read_lines(path)
        error_entries = [
            e for e in lines if e["level"] == "ERROR" and e.get("event") == "command_failed"
        ]
        assert error_entries
        assert "s3cret" not in json.dumps(error_entries[0])

    def test_system_exit_with_a_nonzero_code_is_captured(
        self, tmp_path: Path, runner: CliRunner
    ) -> None:
        path = tmp_path / "diag.log"
        with config_seam(Config()):
            result = runner.invoke(cli, ["__probe_log_file_system_exit__", "--log-file", str(path)])

        assert result.exit_code == ExitCode.AUTH_ERROR
        lines = read_lines(path)
        exit_entries = [e for e in lines if e.get("event") == "exit"]
        assert exit_entries
        assert exit_entries[0]["level"] == "ERROR"
        assert str(int(ExitCode.AUTH_ERROR)) in exit_entries[0]["msg"]

    def test_keyboard_interrupt_is_captured(self, tmp_path: Path, runner: CliRunner) -> None:
        path = tmp_path / "diag.log"
        with config_seam(Config()):
            result = runner.invoke(
                cli, ["__probe_log_file_keyboard_interrupt__", "--log-file", str(path)]
            )

        assert result.exit_code == ExitCode.USER_CANCELLED
        lines = read_lines(path)
        cancelled = [e for e in lines if e.get("event") == "cancelled"]
        assert cancelled
        assert cancelled[0]["level"] == "INFO"

    def test_abort_is_captured(self, tmp_path: Path, runner: CliRunner) -> None:
        path = tmp_path / "diag.log"
        with config_seam(Config()):
            result = runner.invoke(cli, ["__probe_log_file_abort__", "--log-file", str(path)])

        assert result.exit_code == ExitCode.USER_CANCELLED
        lines = read_lines(path)
        cancelled = [e for e in lines if e.get("event") == "cancelled"]
        assert cancelled
        assert cancelled[0]["level"] == "INFO"

    def test_verbose_mode_does_not_duplicate_the_traceback_on_stderr(
        self, tmp_path: Path, runner: CliRunner
    ) -> None:
        path = tmp_path / "diag.log"
        with config_seam(Config()):
            result = runner.invoke(cli, ["-v", "__probe_log_file_fail__", "--log-file", str(path)])

        assert result.exit_code != 0
        assert result.output.count("Traceback (most recent call last):") == 1
        assert read_lines(path)


@pytest.mark.usefixtures("clean_root")
class TestUndecoratedCommands:
    def test_undecorated_command_still_gets_full_capture(
        self, tmp_path: Path, runner: CliRunner
    ) -> None:
        path = tmp_path / "diag.log"
        result = runner.invoke(cli, ["--log-file", str(path), "__probe_log_file_undecorated__"])

        assert result.exit_code == 0, result.output
        assert "probe done" in result.output
        lines = read_lines(path)
        assert any("token=***" in e["msg"] for e in lines)
        assert "s3cret" not in json.dumps(lines)

    def test_a_real_undecorated_command_activates_the_file(
        self, tmp_path: Path, runner: CliRunner
    ) -> None:
        path = tmp_path / "diag.log"
        result = runner.invoke(cli, ["--log-file", str(path), "completion", "bash"])

        assert result.exit_code == 0, result.output
        assert path.exists()


@pytest.mark.usefixtures("clean_root")
class TestHandlerLifecycleAcrossInvocations:
    def test_a_then_b_only_b_is_written_to(self, tmp_path: Path, runner: CliRunner) -> None:
        path_a = tmp_path / "a.log"
        path_b = tmp_path / "b.log"
        with config_seam(Config()):
            first = runner.invoke(cli, ["__probe_log_file__", "--log-file", str(path_a)])
            second = runner.invoke(cli, ["__probe_log_file__", "--log-file", str(path_b)])

        assert first.exit_code == 0, first.output
        assert second.exit_code == 0, second.output
        assert len(read_lines(path_a)) == 1
        assert len(read_lines(path_b)) == 1

    def test_a_then_none_leaves_a_untouched_and_writes_nowhere(
        self, tmp_path: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("XNATCTL_LOG_FILE", raising=False)
        path_a = tmp_path / "a.log"
        with config_seam(Config()):
            first = runner.invoke(cli, ["__probe_log_file__", "--log-file", str(path_a)])
            second = runner.invoke(cli, ["__probe_log_file__"])

        assert first.exit_code == 0, first.output
        assert second.exit_code == 0, second.output
        assert len(read_lines(path_a)) == 1


@pytest.mark.usefixtures("clean_root")
class TestStderrParity:
    @pytest.mark.parametrize(
        "extra_args",
        [[], ["-v"], ["--quiet"]],
        ids=["default", "verbose", "quiet"],
    )
    def test_stderr_is_unchanged_with_or_without_log_file(
        self,
        tmp_path: Path,
        runner: CliRunner,
        extra_args: list[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("XNATCTL_DEBUG", raising=False)
        with config_seam(Config()):
            without = runner.invoke(cli, [*extra_args, "__probe_log_file_tiers__"])
            with_file = runner.invoke(
                cli,
                [
                    *extra_args,
                    "__probe_log_file_tiers__",
                    "--log-file",
                    str(tmp_path / "diag.log"),
                ],
            )

        assert without.exit_code == 0, without.output
        assert with_file.exit_code == 0, with_file.output
        assert _strip_timestamps(without.output) == _strip_timestamps(with_file.output)

    def test_stderr_is_unchanged_under_xnatctl_debug(
        self, tmp_path: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("XNATCTL_DEBUG", "1")
        with config_seam(Config()):
            without = runner.invoke(cli, ["__probe_log_file_tiers__"])
            with_file = runner.invoke(
                cli, ["__probe_log_file_tiers__", "--log-file", str(tmp_path / "diag.log")]
            )

        assert without.exit_code == 0, without.output
        assert with_file.exit_code == 0, with_file.output
        assert _strip_timestamps(without.output) == _strip_timestamps(with_file.output)


class _FailingStream:
    """A stream whose writes raise ``error``, such as a full disk."""

    def __init__(self, error: OSError) -> None:
        self.error = error

    def write(self, _text: str) -> None:
        raise self.error

    def flush(self) -> None:
        pass

    def tell(self) -> int:
        return 0

    def seek(self, *_args: object) -> int:
        return 0

    def close(self) -> None:
        pass


def _diagnostics_handler() -> _JsonLinesFileHandler:
    return next(h for h in logging.getLogger().handlers if isinstance(h, _JsonLinesFileHandler))


class TestDiagnosticsFileFailures:
    def test_a_failed_write_reports_one_redacted_line(
        self, tmp_path: Path, clean_root: None, capsys: pytest.CaptureFixture[str]
    ) -> None:
        install_log_file(tmp_path / "diag.jsonl")
        _diagnostics_handler().stream = _FailingStream(
            OSError(28, f"No space left on device at {SECRET_URL} JSESSIONID=ABCDEF0123456789")
        )
        try:
            raise RuntimeError(f"Cookie: JSESSIONID=FEDCBA9876543210 {SECRET_URL}")
        except RuntimeError:
            logging.getLogger("xnatctl.test").exception("boom", extra={FILE_ONLY_ATTR: True})

        assert capsys.readouterr().err == (
            "xnatctl: could not write the diagnostics file: [Errno 28] No space left on device"
            " at https://xnat.example.org/data?token=*** JSESSIONID=***\n"
        )

    @pytest.mark.parametrize("stderr_kind", ["broken-pipe", "closed", "none"])
    def test_a_failed_write_with_an_unusable_stderr_does_not_raise(
        self,
        tmp_path: Path,
        clean_root: None,
        monkeypatch: pytest.MonkeyPatch,
        stderr_kind: str,
    ) -> None:
        install_log_file(tmp_path / "diag.jsonl")
        _diagnostics_handler().stream = _FailingStream(OSError(28, "No space left on device"))
        stderr: object = _FailingStream(BrokenPipeError(32, "Broken pipe"))
        if stderr_kind == "closed":
            stderr = io.StringIO()
            stderr.close()
        elif stderr_kind == "none":
            stderr = None
        monkeypatch.setattr(sys, "stderr", stderr)

        logging.getLogger("xnatctl.test").error("boom", extra={FILE_ONLY_ATTR: True})

    def test_a_failed_write_prints_nothing_when_logging_errors_are_off(
        self,
        tmp_path: Path,
        clean_root: None,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        install_log_file(tmp_path / "diag.jsonl")
        _diagnostics_handler().stream = _FailingStream(OSError(28, "No space left on device"))
        monkeypatch.setattr(logging, "raiseExceptions", False)

        logging.getLogger("xnatctl.test").error("boom", extra={FILE_ONLY_ATTR: True})

        assert "could not write the diagnostics file" not in capsys.readouterr().err

    def test_withheld_details_keep_the_frames_and_type_but_not_the_text(self) -> None:
        patient_id = "DOE" + "^JANE"
        try:
            raise ValueError(f"PatientID {patient_id} has an invalid length")
        except ValueError as e:
            withheld = withhold_details(e)
            record = _make_record(
                "read failed",
                level=logging.ERROR,
                exc_info=(DetailsWithheldError, withheld, withheld.__traceback__),
            )

        payload = json.loads(JsonLinesFormatter().format(record))

        assert patient_id not in payload["exc"]
        assert "DetailsWithheldError: ValueError" in payload["exc"]
        assert "test_withheld_details_keep_the_frames_and_type_but_not_the_text" in payload["exc"]

    def test_dicom_validate_keeps_dicom_values_out_of_the_file(
        self, tmp_path: Path, clean_root: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        dicom_file = tmp_path / "scan.dcm"
        dicom_file.write_bytes(b"not read")
        log_file = tmp_path / "diag.jsonl"

        patient_id = "DOE" + "^JANE"

        def unreadable(*_args: object, **_kwargs: object) -> None:
            raise ValueError(f"PatientID {patient_id} has an invalid length")

        monkeypatch.setattr(pydicom, "dcmread", unreadable)

        result = CliRunner().invoke(
            cli, ["--log-file", str(log_file), "dicom", "validate", str(dicom_file)]
        )

        assert patient_id in result.output
        records = [r for r in read_lines(log_file) if r.get("msg", "").startswith("dicom validate")]
        assert len(records) == 1
        assert patient_id not in json.dumps(records)
        assert "DetailsWithheldError: ValueError" in records[0]["exc"]

    def test_dicom_anonymize_keeps_dicom_values_out_of_the_file(
        self, tmp_path: Path, clean_root: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        dicom_file = tmp_path / "scan.dcm"
        dicom_file.write_bytes(b"not read")
        log_file = tmp_path / "diag.jsonl"
        patient_id = "DOE" + "^JANE"

        def unreadable(*_args: object, **_kwargs: object) -> None:
            raise ValueError(f"PatientID {patient_id} has an invalid length")

        monkeypatch.setattr(pydicom, "dcmread", unreadable)

        result = CliRunner().invoke(
            cli,
            [
                "--log-file",
                str(log_file),
                "dicom",
                "anonymize",
                str(dicom_file),
                str(tmp_path / "out.dcm"),
            ],
        )

        assert patient_id in result.output
        records = [r for r in read_lines(log_file) if "exc" in r]
        assert records
        assert patient_id not in json.dumps(records)
        assert all("DetailsWithheldError: ValueError" in r["exc"] for r in records)

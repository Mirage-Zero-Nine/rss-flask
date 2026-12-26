import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys

import pytest

import utils.logging_config as logging_config
from utils.logging_config import DailyUTCFileHandler, _retention_days, prune_log_files


def _record(message):
    return logging.LogRecord('test', logging.INFO, __file__, 1, message, (), None)


def _write_at(path, timestamp):
    path.write_text('old\n')
    os.utime(path, (timestamp.timestamp(), timestamp.timestamp()))


def test_daily_handler_appends_and_prunes_at_rollover(tmp_path, monkeypatch):
    class Clock(datetime):
        current = datetime(2026, 12, 26, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(logging_config, 'datetime', Clock)
    stale = tmp_path / 'application-20261212.log'
    _write_at(stale, Clock.current - timedelta(days=14))
    first = DailyUTCFileHandler(tmp_path, retention_days=14)
    second = DailyUTCFileHandler(tmp_path, retention_days=14)
    try:
        first.emit(_record('first'))
        second.emit(_record('another process'))
        assert stale.exists()

        Clock.current += timedelta(days=1)
        first.emit(_record('second day'))

        assert (tmp_path / 'application-20261226.log').read_text() == 'first\nanother process\n'
        assert (tmp_path / 'application-20261227.log').read_text() == 'second day\n'
        assert not stale.exists()
    finally:
        first.close()
        second.close()


def test_default_retention_prunes_only_old_application_logs(tmp_path, monkeypatch):
    monkeypatch.delenv('RSS_LOG_RETENTION_DAYS', raising=False)
    now = datetime(2026, 12, 26, tzinfo=timezone.utc)
    old_paths = (tmp_path / 'application-20261201.log', tmp_path / 'application-20261201120000.log')
    unrelated = tmp_path / 'notes.log'
    current = tmp_path / 'application-20261226.log'
    for path in (*old_paths, unrelated, current):
        _write_at(path, now - timedelta(days=15))
    recent = tmp_path / 'application-20261224.log'
    _write_at(recent, now - timedelta(days=2))

    assert _retention_days() == 14
    prune_log_files(tmp_path, _retention_days(), now)

    assert not any(path.exists() for path in old_paths)
    assert all(path.exists() for path in (unrelated, current, recent))


def test_zero_retention_preserves_old_logs(tmp_path, monkeypatch):
    monkeypatch.setenv('RSS_LOG_RETENTION_DAYS', '0')
    now = datetime(2026, 12, 26, tzinfo=timezone.utc)
    old = tmp_path / 'application-20200101.log'
    _write_at(old, now - timedelta(days=400))

    prune_log_files(tmp_path, _retention_days(), now)

    assert old.exists()


def test_invalid_retention_is_rejected(monkeypatch):
    for value in ('not-a-number', '-1'):
        monkeypatch.setenv('RSS_LOG_RETENTION_DAYS', value)
        with pytest.raises(ValueError, match='non-negative integer'):
            _retention_days()


def test_config_warning_allows_later_file_logging(tmp_path):
    source = Path(__file__).resolve().parents[1]
    env = {**os.environ, 'RSS_LOG_DIR': str(tmp_path), 'RSS_LOG_RETENTION_DAYS': '0'}
    subprocess.run([
        sys.executable, '-B', '-c',
        'import logging\n'
        'from utils.config import load_config\n'
        'from utils.logging_config import configure_logging\n'
        'load_config()\n'
        'configure_logging()\n'
        'logging.getLogger("test").warning("file logging is active")',
    ], cwd=source, env=env, check=True, capture_output=True)

    logs = list(tmp_path.glob('application-*.log'))
    assert len(logs) == 1
    assert 'file logging is active' in logs[0].read_text()

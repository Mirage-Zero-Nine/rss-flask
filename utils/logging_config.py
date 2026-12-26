import logging
import os
import re
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path


LOG_FORMAT = '%(asctime)s %(levelname)s %(name)s: %(message)s'
LOG_FILENAME_PREFIX = 'application'
DEFAULT_LOG_RETENTION_DAYS = 14
_LOG_NAME = re.compile(r'^application-(\d{8})(?:\d{6})?\.log$')


def _retention_days():
    value = os.environ.get('RSS_LOG_RETENTION_DAYS', str(DEFAULT_LOG_RETENTION_DAYS))
    try:
        days = int(value)
    except ValueError as exc:
        raise ValueError('RSS_LOG_RETENTION_DAYS must be a non-negative integer') from exc
    if days < 0:
        raise ValueError('RSS_LOG_RETENTION_DAYS must be a non-negative integer')
    return days


def prune_log_files(log_dir: Path, retention_days: int, now: datetime) -> None:
    """Discard application logs older than the window once their UTC day has passed."""
    if retention_days == 0:
        return
    current_date = now.strftime('%Y%m%d')
    cutoff = int(now.timestamp()) - retention_days * 86400
    for path in log_dir.iterdir():
        match = _LOG_NAME.fullmatch(path.name)
        if match is None or match[1] >= current_date:
            continue
        try:
            item = path.lstat()
            if stat.S_ISREG(item.st_mode) and item.st_mtime < cutoff:
                path.unlink()
        except FileNotFoundError:
            # Worker processes can perform the same retention pass concurrently.
            continue
        except OSError as exc:
            print(f'Could not prune application log {path}: {exc}', file=sys.stderr)


class DailyUTCFileHandler(logging.FileHandler):
    """Append to the UTC day's application log without renaming shared files."""

    def __init__(self, log_dir: Path, retention_days: int):
        self.log_dir = log_dir.absolute()
        self.retention_days = retention_days
        now = datetime.now(timezone.utc)
        self._day = now.date()
        super().__init__(self.log_dir / f'{LOG_FILENAME_PREFIX}-{now:%Y%m%d}.log', encoding='utf-8', delay=True)
        prune_log_files(self.log_dir, self.retention_days, now)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            now = datetime.now(timezone.utc)
            if now.date() != self._day:
                if self.stream is not None:
                    self.stream.close()
                    self.stream = None
                self.baseFilename = str(self.log_dir / f'{LOG_FILENAME_PREFIX}-{now:%Y%m%d}.log')
                self._day = now.date()
                prune_log_files(self.log_dir, self.retention_days, now)
            super().emit(record)
        except OSError:
            self.handleError(record)


def configure_logging():
    log_dir = Path(os.environ.get('RSS_LOG_DIR', Path(__file__).resolve().parent.parent / 'logs'))
    retention_days = _retention_days()

    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.DEBUG,
        format=LOG_FORMAT,
        datefmt='%Y-%m-%d %H:%M:%S',
        handlers=[
            logging.StreamHandler(sys.stdout),
            DailyUTCFileHandler(log_dir, retention_days),
        ]
    )

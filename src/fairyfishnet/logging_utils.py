# This file is part of the pychess-variants fairyfishnet client.
# Copyright (C) 2016-2019 Niklas Fiekas <niklas.fiekas@backscattering.de>
# Copyright (C) 2019 Bajusz Tamás <gbtami@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Console and diagnostic logging helpers."""

import collections
import logging
import os
import sys
from contextlib import ExitStack, contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

from platformdirs import user_log_path

from .constants import __version__


def intro():
    return (
        r"""
.   _________         .    .
.  (..       \_    ,  |\  /|
.   \       O  \  /|  \ \/ /
.    \______    \/ |   \  /      _____ _     _     _   _      _
.       vvvv\    \ |   /  |     |  ___(_)___| |__ | \ | | ___| |_
.       \^^^^  ==   \_/   |     | |_  | / __| '_ \|  \| |/ _ \ __|
.        `\_   ===    \.  |     |  _| | \__ \ | | | |\  |  __/ |_
.        / /\_   \ /      |     |_|   |_|___/_| |_|_| \_|\___|\__| %s
.        |/   \_  \|      /
.               \________/      Distributed Fairy-Stockfish analysis for pychess-variants
""".lstrip()
        % __version__
    )


PROGRESS = 15
ENGINE = 5
LOG_MAX_BYTES = 1024 * 1024
LOG_BACKUPS = 2
LOG_RECORD_MAX_BYTES = 16 * 1024
logging.addLevelName(PROGRESS, "PROGRESS")
logging.addLevelName(ENGINE, "ENGINE")


class LogFormatter(logging.Formatter):
    def format(self, record):
        # Format message
        msg = super(LogFormatter, self).format(record)

        # Add level name
        if record.levelno in [logging.INFO, PROGRESS]:
            with_level = msg
        else:
            with_level = "%s: %s" % (record.levelname, msg)

        # Add thread name
        if record.threadName == "MainThread":
            return with_level
        else:
            return "%s: %s" % (record.threadName, with_level)


class CollapsingLogHandler(logging.StreamHandler):
    def __init__(self, stream=sys.stdout):
        super(CollapsingLogHandler, self).__init__(stream)
        self.last_level = logging.INFO
        self.last_len = 0

    def emit(self, record):
        try:
            if self.last_level == PROGRESS:
                if record.levelno == PROGRESS:
                    self.stream.write("\r")
                else:
                    self.stream.write("\n")

            msg = self.format(record)
            if record.levelno == PROGRESS:
                self.stream.write(msg.ljust(self.last_len))
                self.last_len = max(len(msg), self.last_len)
            else:
                self.last_len = 0
                self.stream.write(msg)
                self.stream.write("\n")

            self.last_level = record.levelno
            self.flush()
        except Exception:
            self.handleError(record)


class TailLogHandler(logging.Handler):
    def __init__(self, capacity, max_level, flush_level, target_handler):
        super(TailLogHandler, self).__init__()
        self.buffer = collections.deque(maxlen=capacity)
        self.max_level = max_level
        self.flush_level = flush_level
        self.target_handler = target_handler

    def emit(self, record):
        if record.levelno < self.max_level:
            self.buffer.append(record)

        if record.levelno >= self.flush_level:
            while self.buffer:
                record = self.buffer.popleft()
                self.target_handler.handle(record)


class CensorLogFilter(logging.Filter):
    def __init__(self, keyword):
        self.keyword = keyword

    def censor(self, msg):
        if not isinstance(msg, str):
            return msg

        if self.keyword:
            return msg.replace(self.keyword, "*" * len(self.keyword))
        else:
            return msg

    def filter(self, record):
        record.msg = self.censor(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(self.censor(arg) for arg in record.args)
        elif isinstance(record.args, dict):
            record.args = {key: self.censor(value) for key, value in record.args.items()}
        return True


class WorkerLogFormatter(LogFormatter):
    def __init__(self, key):
        super().__init__("%(asctime)s %(message)s")
        self.censor = CensorLogFilter(key)

    def format(self, record):
        return self.censor.censor(super().format(record))


class WorkerLogHandler(RotatingFileHandler):
    def _open(self):
        # Unbuffered binary writes make rotation count bytes on every platform.
        return open(
            self.baseFilename,
            self.mode + "b",
            buffering=0,
            opener=lambda path, flags: os.open(path, flags, 0o600),
        )

    def emit(self, record):
        try:
            message = (self.format(record) + "\n").encode("utf-8", errors="backslashreplace")
            if len(message) > LOG_RECORD_MAX_BYTES:
                # Drop any partial UTF-8 character at the truncation boundary.
                suffix = b" ... [truncated]\n"
                prefix = message[: LOG_RECORD_MAX_BYTES - len(suffix)].decode("utf-8", errors="ignore")
                message = prefix.encode("utf-8") + suffix
            if self.stream.tell() + len(message) > self.maxBytes:
                self.doRollover()
            if self.stream.write(message) != len(message):
                raise OSError("Incomplete log write")
        except OSError as err:
            self.setLevel(logging.CRITICAL + 1)
            logging.warning(
                "Could not write worker log %s (%s). Continuing with console logging.", self.baseFilename, err
            )


@contextmanager
def _lock_log_file(path):
    # Keep the separate lock file in place while rotating the log. The OS
    # releases the lock when the process closes the descriptor or exits.
    with path.with_name(path.name + ".lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


@contextmanager
def worker_file_logging(verbosity, key, filename=None):
    logger = logging.getLogger()
    destination = filename if filename is not None else "the default log directory"
    with ExitStack() as cleanup:
        try:
            if filename is None:
                directory = user_log_path("fairyfishnet", appauthor=False)
                destination = directory
                paths = (directory / "fairyfishnet.log", directory / "fairyfishnet-2.log")
            else:
                paths = (Path(filename).expanduser().absolute(),)

            paths[0].parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            for path in paths:
                try:
                    cleanup.enter_context(_lock_log_file(path))
                    break
                except OSError:
                    if path == paths[-1]:
                        raise

            handler = WorkerLogHandler(path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS)
        except (OSError, RuntimeError, ValueError) as err:
            logging.warning("Could not open worker log at %s (%s). Continuing with console logging.", destination, err)
        else:
            cleanup.callback(handler.close)
            handler.setFormatter(WorkerLogFormatter(key))
            handler.setLevel(ENGINE if verbosity >= 3 else logging.DEBUG if verbosity >= 2 else PROGRESS)
            logger.addHandler(handler)
            cleanup.callback(logger.removeHandler, handler)
            logging.info("Logging fairyfishnet %s to %s", __version__, handler.baseFilename)
        yield


def setup_logging(verbosity, stream=sys.stdout):
    logger = logging.getLogger()
    logger.setLevel(ENGINE)

    handler = logging.StreamHandler(stream)

    if verbosity >= 3:
        handler.setLevel(ENGINE)
    elif verbosity >= 2:
        handler.setLevel(logging.DEBUG)
    elif verbosity >= 1:
        handler.setLevel(PROGRESS)
    else:
        if stream.isatty():
            handler = CollapsingLogHandler(stream)
            handler.setLevel(PROGRESS)
        else:
            handler.setLevel(logging.INFO)

    if verbosity < 2:
        logging.getLogger("urllib3").setLevel(logging.WARNING)
        logging.getLogger("requests.packages.urllib3").setLevel(logging.WARNING)

    tail_target = logging.StreamHandler(stream)
    tail_target.setFormatter(LogFormatter())
    logger.addHandler(TailLogHandler(35, handler.level, logging.ERROR, tail_target))

    handler.setFormatter(LogFormatter())
    logger.addHandler(handler)

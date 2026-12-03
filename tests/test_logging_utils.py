import configparser
import logging
import subprocess
import sys

import pytest

from fairyfishnet import cli, logging_utils


def test_run_logs_to_default_path_and_redacts_tracebacks(tmp_path, monkeypatch, caplog):
    conf = configparser.ConfigParser()
    conf.read_dict({"Fishnet": {"Key": "test-key"}})

    def run_worker(args, conf):
        logging.log(logging_utils.ENGINE, "raw engine traffic")
        try:
            raise RuntimeError("test-key in exception")
        except RuntimeError:
            logging.getLogger("worker-test").exception("Worker failed")
        return 0

    monkeypatch.setattr(cli, "load_conf", lambda args: conf)
    monkeypatch.setattr(cli, "_run_worker", run_worker)
    monkeypatch.setattr(cli, "setup_logging", lambda *args: None)
    monkeypatch.setattr(logging_utils, "user_log_path", lambda name, appauthor: tmp_path)
    caplog.set_level(logging_utils.ENGINE)

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["fairyfishnet"])

    assert exc_info.value.code == 0
    log_path = tmp_path / "fairyfishnet.log"
    text = log_path.read_text(encoding="utf-8")
    assert str(log_path) in text
    assert "Traceback" in text
    assert "RuntimeError: ******** in exception" in text
    assert "test-key" not in text
    assert "raw engine traffic" not in text


@pytest.mark.parametrize("args", [["--no-log-file"], ["cpuid"]])
def test_cli_can_run_without_creating_log_files(args, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "load_conf", lambda args: None)
    monkeypatch.setattr(cli, "_run_worker", lambda args, conf: 0)
    monkeypatch.setattr(cli, "cmd_cpuid", lambda args: 0)
    monkeypatch.setattr(cli, "setup_logging", lambda *args: None)
    log_dir = tmp_path / "logs"
    monkeypatch.setattr(logging_utils, "user_log_path", lambda name, appauthor: log_dir)

    with pytest.raises(SystemExit):
        cli.main(["fairyfishnet", *args])

    assert not log_dir.exists()


def test_worker_log_rotates_by_utf8_bytes(tmp_path, monkeypatch, caplog):
    log_path = tmp_path / "worker.log"
    monkeypatch.setattr(logging_utils, "LOG_MAX_BYTES", 128)
    monkeypatch.setattr(logging_utils, "LOG_RECORD_MAX_BYTES", 72)
    caplog.set_level(logging_utils.ENGINE)

    with logging_utils.worker_file_logging(3, "", log_path):
        for index in range(10):
            logging.log(logging_utils.ENGINE, "engine record %d %s", index, "ő" * 100)

    files = sorted(tmp_path.glob("worker.log*"))
    assert [path.name for path in files] == ["worker.log", "worker.log.1", "worker.log.2", "worker.log.lock"]
    assert all(path.stat().st_size <= 128 for path in files)
    text = log_path.read_text(encoding="utf-8")
    assert "engine record 9" in text
    assert "[truncated]" in text


def test_worker_log_reuses_slot_after_process_exit(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(logging_utils, "user_log_path", lambda name, appauthor: tmp_path)
    caplog.set_level(logging.INFO)
    script = """
import logging
import os
import sys
from pathlib import Path
from fairyfishnet import logging_utils

logging_utils.user_log_path = lambda name, appauthor: Path(sys.argv[1])
with logging_utils.worker_file_logging(0, ""):
    logging.warning("Second process")
    os._exit(0)
"""
    with logging_utils.worker_file_logging(0, ""):
        subprocess.run([sys.executable, "-c", script, str(tmp_path)], check=True, timeout=15)
        with logging_utils.worker_file_logging(0, ""):
            logging.warning("Reused second slot")
            with logging_utils.worker_file_logging(0, ""):
                assert "Could not open worker log" in caplog.text

    assert "Second process" not in (tmp_path / "fairyfishnet.log").read_text(encoding="utf-8")
    second_log = (tmp_path / "fairyfishnet-2.log").read_text(encoding="utf-8")
    assert "Second process" in second_log
    assert "Reused second slot" in second_log
    assert sorted(path.name for path in tmp_path.glob("*.log")) == ["fairyfishnet-2.log", "fairyfishnet.log"]


def test_worker_log_open_failure_keeps_worker_running(tmp_path, caplog):
    blocked = tmp_path / "file"
    blocked.touch()
    with logging_utils.worker_file_logging(0, "", blocked / "worker.log"):
        logging.warning("Worker continued")

    assert "Could not open worker log" in caplog.text
    assert "Worker continued" in caplog.text


def test_worker_log_warns_once_if_rotation_fails(tmp_path, monkeypatch, caplog):
    log_path = tmp_path / "worker.log"
    monkeypatch.setattr(logging_utils, "LOG_MAX_BYTES", 512)

    def fail_rollover(handler):
        raise OSError("Rotation failed")

    monkeypatch.setattr(logging_utils.WorkerLogHandler, "doRollover", fail_rollover)
    with logging_utils.worker_file_logging(0, "", log_path):
        logging.warning("x" * 512)
        logging.warning("y" * 512)

    assert caplog.text.count("Could not write worker log") == 1
    assert log_path.stat().st_size <= 512

import hashlib
import logging
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import fairyfishnet.downloads as downloads
from fairyfishnet.errors import ConfigError
from tests.helpers import make_conf


def test_stockfish_filename_linux_modern(monkeypatch):
    monkeypatch.setattr(downloads.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(downloads, "detect_cpu_capabilities", lambda: ("AuthenticAMD", True, False))
    monkeypatch.setattr(downloads.os, "name", "posix")
    monkeypatch.setattr(downloads.sys, "platform", "linux")
    assert downloads.stockfish_filename() == "stockfish-x86_64-modern"


def test_stockfish_filename_linux_bmi2_for_intel(monkeypatch):
    monkeypatch.setattr(downloads.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(downloads, "detect_cpu_capabilities", lambda: ("GenuineIntel", True, True))
    monkeypatch.setattr(downloads.os, "name", "posix")
    monkeypatch.setattr(downloads.sys, "platform", "linux")
    assert downloads.stockfish_filename() == "stockfish-x86_64-bmi2"


def test_stockfish_filename_windows(monkeypatch):
    monkeypatch.setattr(downloads.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(downloads, "detect_cpu_capabilities", lambda: ("", False, False))
    monkeypatch.setattr(downloads.os, "name", "nt")
    assert downloads.stockfish_filename() == "stockfish-windows-amd64.exe"


def test_stockfish_filename_macos_apple_silicon_skips_cpuid(monkeypatch):
    monkeypatch.setattr(downloads.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(downloads.sys, "platform", "darwin")
    monkeypatch.setattr(
        downloads,
        "detect_cpu_capabilities",
        lambda: (_ for _ in ()).throw(AssertionError("macOS must not run CPUID")),
    )
    assert downloads.stockfish_filename() == "stockfish-osx-arm64"


def test_stockfish_filename_macos_x86_64_skips_unused_cpuid(monkeypatch):
    monkeypatch.setattr(downloads.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(downloads.sys, "platform", "darwin")
    monkeypatch.setattr(
        downloads,
        "detect_cpu_capabilities",
        lambda: (_ for _ in ()).throw(AssertionError("macOS filenames do not use CPUID features")),
    )
    assert downloads.stockfish_filename() == "stockfish-osx-x86_64"


def test_stockfish_filename_linux_arm_skips_cpuid(monkeypatch):
    monkeypatch.setattr(downloads.platform, "machine", lambda: "aarch64")
    monkeypatch.setattr(downloads.os, "name", "posix")
    monkeypatch.setattr(downloads.sys, "platform", "linux")
    monkeypatch.setattr(
        downloads,
        "detect_cpu_capabilities",
        lambda: (_ for _ in ()).throw(AssertionError("non-x86 platforms must not run CPUID")),
    )
    assert downloads.stockfish_filename() == "stockfish-aarch64"


def test_respawn_self_uses_execv_on_posix(monkeypatch):
    executable = "/opt/Fairy Fishnet/bin/python"
    arguments = ["fairyfishnet", "--conf", "/srv/Fairy Fishnet/fishnet.ini", "run"]
    expected = [executable, "-m", "fairyfishnet"] + arguments[1:]

    monkeypatch.setattr(downloads.os, "name", "posix")
    monkeypatch.setattr(downloads.sys, "executable", executable)
    monkeypatch.setattr(downloads.sys, "argv", arguments)
    monkeypatch.setattr(
        downloads.subprocess,
        "call",
        lambda *args, **kwargs: pytest.fail("POSIX respawn must not start a child process"),
    )

    def execv(path, argv):
        assert path == executable
        assert argv == expected
        raise RuntimeError("execv called")

    monkeypatch.setattr(downloads.os, "execv", execv)

    with pytest.raises(RuntimeError, match="execv called"):
        downloads._respawn_self()


def test_respawn_self_waits_on_windows_and_preserves_spaced_arguments(monkeypatch, caplog):
    executable = r"C:\Program Files\Python\python.exe"
    working_directory = r"C:\Fairy Fishnet Worker"
    arguments = [
        r"C:\Python Scripts\fairyfishnet.exe",
        "--conf",
        r"C:\Fairy Fishnet Worker\fishnet.ini",
        "--key",
        "secret-api-key",
        "run",
    ]
    expected = [executable, "-m", "fairyfishnet"] + arguments[1:]
    calls = []

    monkeypatch.setattr(downloads.os, "name", "nt")
    monkeypatch.setattr(downloads.os, "getcwd", lambda: working_directory)
    monkeypatch.setattr(downloads.os, "execv", lambda *args: pytest.fail("Windows respawn must wait for a child"))
    monkeypatch.setattr(downloads.sys, "executable", executable)
    monkeypatch.setattr(downloads.sys, "argv", arguments)

    def call(argv, **kwargs):
        calls.append((argv, kwargs))
        return 23

    monkeypatch.setattr(downloads.subprocess, "call", call)

    with caplog.at_level(logging.DEBUG), pytest.raises(SystemExit) as exc_info:
        downloads._respawn_self()

    assert exc_info.value.code == 23
    assert calls == [(expected, {"executable": executable, "cwd": working_directory})]
    assert "secret-api-key" not in caplog.text


@pytest.mark.skipif(downloads.os.name != "nt", reason="requires Windows process creation")
def test_replace_process_waits_and_preserves_spaced_arguments_on_windows(tmp_path, monkeypatch):
    working_directory = tmp_path / "working directory"
    working_directory.mkdir()
    result_file = working_directory / "result with spaces.txt"
    spaced_argument = "argument with spaces"
    child_code = (
        "import os, pathlib, sys; "
        "pathlib.Path(sys.argv[1]).write_text(os.getcwd() + '\\n' + sys.argv[2], encoding='utf-8'); "
        "raise SystemExit(17)"
    )
    argv = [downloads.sys.executable, "-c", child_code, str(result_file), spaced_argument]

    monkeypatch.chdir(working_directory)

    with pytest.raises(SystemExit) as exc_info:
        downloads._replace_process(downloads.sys.executable, argv)

    assert exc_info.value.code == 17
    child_cwd, child_argument = result_file.read_text(encoding="utf-8").splitlines()
    assert downloads.os.path.normcase(child_cwd) == downloads.os.path.normcase(str(working_directory))
    assert child_argument == spaced_argument


@pytest.mark.parametrize(
    "system,arch,asset",
    [
        ("linux", "x86_64", "minase-linux-x86_64"),
        ("linux", "aarch64", "minase-linux-aarch64"),
        ("win32", "AMD64", "minase-windows-amd64.exe"),
        ("darwin", "arm64", "minase-osx-arm64"),
        ("darwin", "x86_64", "minase-osx-x86_64"),
    ],
)
def test_minase_release_platforms(monkeypatch, system, arch, asset):
    monkeypatch.setattr(downloads.sys, "platform", system)
    monkeypatch.setattr(downloads.platform, "machine", lambda: arch)
    assert downloads.minase_filename() == asset


def test_minase_download_updates_engine_and_verifies_cached_network(tmp_path, monkeypatch):
    conf = make_conf(EngineDir=tmp_path)
    engine = "minase-osx-arm64"
    net = downloads.MINASE_NETWORK
    bodies = {engine: b"engine", net: b"network"}
    requests = []
    release_url = "https://api.github.com/repos/gbtami/minase/releases/latest"
    asset_url = "https://github.com/gbtami/minase/releases/download/fishnet-example/" + engine
    network_url = "https://github.com/gbtami/minase/releases/latest/download/" + net

    def get(url, timeout, headers=None, stream=False):
        assert timeout == downloads.HTTP_TIMEOUT
        requests.append(url)
        if url == release_url:
            if "If-Modified-Since" in headers:
                return SimpleNamespace(status_code=304)
            asset = {"name": engine, "browser_download_url": asset_url, "size": len(bodies[engine])}
            return SimpleNamespace(status_code=200, json=lambda: {"tag_name": "fishnet-example", "assets": [asset]})
        assert stream and url in (asset_url, network_url)
        body = bodies[url.rsplit("/", 1)[1]]
        return nullcontext(SimpleNamespace(status_code=200, iter_content=lambda chunk_size: [body]))

    monkeypatch.setattr(downloads.requests, "get", get)
    monkeypatch.setattr(downloads, "minase_filename", lambda: engine)
    monkeypatch.setattr(downloads, "MINASE_NETWORK_SHA256", hashlib.sha256(bodies[net]).hexdigest())
    command, network = downloads.download_minase(conf)
    assert network == net
    binary = tmp_path / command.split()[0]
    assert binary.read_bytes() == bodies[engine]
    assert downloads.os.access(binary, downloads.os.X_OK)
    assert (tmp_path / net).read_bytes() == bodies[net]
    assert downloads.download_minase(conf) == (command, network)
    assert requests == [release_url, asset_url, network_url, release_url]
    (tmp_path / net).write_bytes(b"damaged")
    downloads.download_minase(conf)
    assert (tmp_path / net).read_bytes() == bodies[net]
    assert requests[-2:] == [release_url, network_url]


def test_minase_offline_start_requires_cached_engine_and_verified_network(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        raise downloads.requests.exceptions.ConnectionError("offline")

    conf = make_conf(EngineDir=tmp_path)
    monkeypatch.setattr(downloads.requests, "get", offline)
    monkeypatch.setattr(downloads, "minase_filename", lambda: "minase-test")
    monkeypatch.setattr(downloads, "MINASE_NETWORK_SHA256", hashlib.sha256(b"network").hexdigest())
    with pytest.raises(ConfigError):
        downloads.download_minase(conf)
    (tmp_path / "minase-test").write_bytes(b"binary")
    (tmp_path / downloads.MINASE_NETWORK).write_bytes(b"network")
    assert downloads.download_minase(conf)[1] == downloads.MINASE_NETWORK


@pytest.mark.parametrize("failure", ["http", "partial", "sha256", "size"])
def test_minase_failed_install_preserves_existing_file(tmp_path, monkeypatch, failure):
    path = tmp_path / ("minase-test" if failure == "size" else downloads.MINASE_NETWORK)
    path.write_bytes(b"old")

    def chunks(chunk_size):
        yield b"bad"
        if failure == "partial":
            raise downloads.requests.exceptions.ConnectionError("interrupted")

    response = SimpleNamespace(status_code=404 if failure == "http" else 200, iter_content=chunks)
    monkeypatch.setattr(downloads.requests, "get", lambda *args, **kwargs: nullcontext(response))
    with pytest.raises(ConfigError):
        if failure == "size":
            downloads._install_minase_asset(path, "url", size=10)
        else:
            downloads._install_minase_asset(path, "url", sha256=downloads.MINASE_NETWORK_SHA256)
    assert path.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [path]


def test_unsupported_minase_platform_never_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(downloads.platform, "machine", lambda: "i686")
    monkeypatch.setattr(downloads.requests, "get", lambda *args, **kwargs: pytest.fail("unexpected download"))
    with pytest.raises(ConfigError, match="No precompiled"):
        downloads.download_minase(make_conf(EngineDir=tmp_path))

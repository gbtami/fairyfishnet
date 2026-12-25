import configparser
from contextlib import contextmanager
from io import StringIO
from types import SimpleNamespace

import fairyfishnet.engine as engine_module
import fairyfishnet.worker as worker_module
from fairyfishnet.constants import ABORT_REASON_ENGINE_CRASH, ABORT_REASON_VARIANTS_UNAVAILABLE
from fairyfishnet.errors import EngineVariantConflict, VariantsIniError
from fairyfishnet.worker import Worker


def make_worker(alice_stockfish_command=None):
    conf = configparser.ConfigParser()
    conf.add_section("Fishnet")
    conf.add_section("Stockfish")
    conf.add_section("AliceStockfish")
    conf.set("Fishnet", "Key", "testkey")
    conf.set("Fishnet", "Endpoint", "https://www.pychess.org/fishnet/")
    return Worker(
        conf,
        threads=2,
        memory=64,
        progress_reporter=None,
        alice_stockfish_command=alice_stockfish_command,
    )


def test_make_request_contains_worker_and_engine_metadata(monkeypatch):
    worker = make_worker()
    worker.stockfish_info = {"name": "Fairy-Stockfish", "options": {}}
    monkeypatch.setattr(worker_module.platform, "python_version", lambda: "3.8.20")
    request = worker.make_request()
    assert request["fishnet"]["apikey"] == "testkey"
    assert request["fishnet"]["python"] == "3.8.20"
    assert request["stockfish"]["name"] == "Fairy-Stockfish"


def test_job_name_uses_game_url_and_optional_ply():
    worker = make_worker()
    job = {"game_id": "abcdefgh", "work": {"id": "work-id"}}
    assert worker.job_name(job) == "https://www.pychess.org/abcdefgh"
    assert worker.job_name(job, 12) == "https://www.pychess.org/abcdefgh#12"


def test_job_name_falls_back_to_work_id():
    worker = make_worker()
    assert worker.job_name({"work": {"id": "work-id"}}) == "work-id"


def test_work_routes_analysis(monkeypatch):
    worker = make_worker()
    worker.job = {"work": {"type": "analysis", "id": "abc"}}
    monkeypatch.setattr(worker, "analysis", lambda job: {"analysis": []})
    assert worker.work() == ("analysis/abc", {"analysis": []})


def test_work_routes_move(monkeypatch):
    worker = make_worker()
    worker.job = {"work": {"type": "move", "id": "abc"}}
    monkeypatch.setattr(worker, "bestmove", lambda job: {"move": {}})
    assert worker.work() == ("move/abc", {"move": {}})


def test_worker_recovers_from_dead_engine_error():
    worker = object.__new__(Worker)
    worker.start_stockfish = lambda engine_kind="fairy": (_ for _ in ()).throw(EOFError())
    worker.is_alive = lambda: False
    worker.stockfish = None
    worker.job = None
    aborted = []
    worker.abort_job = lambda error=None: aborted.append(error)
    worker.run_inner()
    assert aborted == [{"reason": ABORT_REASON_ENGINE_CRASH, "kind": "EOFError"}]


def test_worker_aborts_job_when_exact_variants_payload_is_unavailable():
    worker = make_worker()
    worker.start_stockfish = lambda engine_kind="fairy": None
    worker._engine_kind_for_job = lambda job: "fairy"
    worker.work = lambda: (_ for _ in ()).throw(VariantsIniError("missing payload"))

    def zero_backoff():
        while True:
            yield 0.0

    worker.backoff = zero_backoff()
    aborted = []
    worker.abort_job = lambda error=None: aborted.append(error)

    worker.run_inner()

    assert aborted == [
        {
            "reason": ABORT_REASON_VARIANTS_UNAVAILABLE,
            "kind": "VariantsIniError",
            "message": "missing payload",
        }
    ]


def test_worker_restarts_engine_before_replacing_loaded_variant_rules(monkeypatch):
    worker = make_worker()
    monkeypatch.setattr(worker, "stockfish", "old-engine")
    monkeypatch.setattr(worker, "engine_kind", "fairy")
    calls = []

    @contextmanager
    def fake_use_engine_variants(process, conf, sha256, scope):
        calls.append((process, sha256, scope))
        if process == "old-engine":
            raise EngineVariantConflict("different rules for custom")
        yield "current-entry"

    def kill_stockfish():
        calls.append("kill")
        worker.stockfish = None

    def start_stockfish(engine_kind="fairy"):
        if worker.stockfish == "old-engine" and worker.engine_kind == engine_kind:
            return
        calls.append(("start", engine_kind))
        monkeypatch.setattr(worker, "stockfish", "new-engine")
        monkeypatch.setattr(worker, "engine_kind", engine_kind)

    monkeypatch.setattr(worker_module, "use_engine_variants", fake_use_engine_variants)
    monkeypatch.setattr(worker, "kill_stockfish", kill_stockfish)
    monkeypatch.setattr(worker, "start_stockfish", start_stockfish)
    job = {
        "variant": "custom",
        "variantsSha256": "a" * 64,
        "variantsScope": "custom",
    }

    with worker._job_engine_variants(job) as entry:
        assert entry == "current-entry"

    assert calls == [
        ("old-engine", "a" * 64, "custom"),
        "kill",
        ("start", "fairy"),
        ("new-engine", "a" * 64, "custom"),
    ]


def test_make_request_advertises_optional_alice_capability():
    worker = make_worker("./alice-stockfish")
    worker.stockfish_info = {"name": "Fairy-Stockfish", "options": {}}

    request = worker.make_request()

    assert request["fishnet"]["capabilities"] == {"variants": ["alice"]}


def test_make_request_without_alice_engine_advertises_no_optional_variants():
    worker = make_worker()
    worker.stockfish_info = {"name": "Fairy-Stockfish", "options": {}}

    request = worker.make_request()

    assert request["fishnet"]["capabilities"] == {"variants": []}


def test_alice_job_uses_dedicated_engine_without_variants_ini(monkeypatch):
    worker = make_worker("./alice-stockfish")
    starts = []
    monkeypatch.setattr(worker, "start_stockfish", lambda kind="fairy": starts.append(kind))

    def unexpected_use_engine_variants(*args, **kwargs):
        raise AssertionError("Alice jobs must not use Fairy-Stockfish VariantPath")

    monkeypatch.setattr(worker_module, "use_engine_variants", unexpected_use_engine_variants)

    with worker._job_engine_variants({"variant": "alice"}) as variants_ini:
        assert variants_ini is None

    assert starts == ["alice"]


def test_minase_search_and_analysis_keep_fishnet_coordinates(monkeypatch):
    worker = make_worker()
    worker.minase_command = "./minase --protocol usi"
    worker.stockfish = SimpleNamespace(pid=1, stdin=StringIO())
    worker.engine_kind = "chushogi"
    worker.stockfish_info = {"name": "Minase"}
    starts = []
    monkeypatch.setattr(worker, "start_stockfish", starts.append)
    replies = iter(
        [
            ("state", "rules lishogi board 12 b status ongoing"),
            ("info", "depth 2 score cp 15 nodes 23 pv 9g9f8f 11a11j+"),
            ("bestmove", "9g9f8f ponder 11a11j+"),
            ("state", "rules lishogi board 12 w status win black royal-capture"),
            ("state", "rules lishogi board 12 b status ongoing"),
            ("info", "depth 1 score mate +0 nodes 10 pv 9g9f8f"),
            ("bestmove", "9g9f8f"),
        ]
    )
    monkeypatch.setattr(engine_module, "recv_uci", lambda p, timeout=None: next(replies))
    worker.job = {
        "work": {"type": "move", "id": "chu", "level": 2},
        "variant": "chushogi",
        "position": "1r9k/12/12/12/12/3pp7/3N8/12/12/12/12/K11 w - 1",
        "moves": "",
    }
    path, result = worker.work()
    assert path == "move/chu"
    assert result["move"] == {"bestmove": "d6d7e7"}
    assert result["fishnet"]["capabilities"]["variants"] == ["chushogi"]

    worker.job["work"]["type"] = "analysis"
    worker.job["moves"] = "d6d7e7"
    path, result = worker.work()
    assert path == "analysis/chu"
    first, last = result["analysis"]
    assert last["score"] == {"mate": -1}
    assert first["score"] == {"mate": 1}
    assert first["pv"] == "d6d7e7"
    assert starts == ["chushogi", "chushogi"]
    commands = worker.stockfish.stdin.getvalue().splitlines()
    assert commands.count("usinewgame") == 3
    assert commands.count("state") == 3
    assert len([line for line in commands if line.startswith("go ")]) == 2
    assert "position sfen 1r9k/12/12/12/12/3pp7/3N8/12/12/12/12/K11 b - 1 moves 9g9f8f" in commands
    assert not any(line.startswith(("uci", "setoption", "d")) for line in commands)


def test_alice_bestmove_does_not_reset_dedicated_variant(monkeypatch):
    worker = make_worker("./alice-stockfish")
    worker.stockfish = object()
    worker.engine_kind = "alice"
    variant_calls = []
    monkeypatch.setattr(worker_module, "set_variant_options", lambda *args: variant_calls.append(args))
    monkeypatch.setattr(worker_module, "setoption", lambda *args: None)
    monkeypatch.setattr(worker_module, "send", lambda *args: None)
    monkeypatch.setattr(worker_module, "isready", lambda *args: None)
    monkeypatch.setattr(
        worker_module,
        "go",
        lambda *args, **kwargs: {"bestmove": "e2e4", "depth": 1, "nodes": 1},
    )
    monkeypatch.setattr(worker_module, "current_fen", lambda *args: "alice-fen")
    monkeypatch.setattr(worker, "make_request", lambda: {})

    job = {
        "variant": "alice",
        "position": "alice-start-fen",
        "moves": "",
        "nnue": True,
        "work": {"level": 1, "id": "alice-move"},
    }

    result = worker._bestmove(job, None)

    assert result["move"]["bestmove"] == "e2e4"
    assert variant_calls == []


def test_alice_analysis_does_not_reset_dedicated_variant(monkeypatch):
    worker = make_worker("./alice-stockfish")
    worker.stockfish = object()
    worker.engine_kind = "alice"
    variant_calls = []
    monkeypatch.setattr(worker_module, "set_variant_options", lambda *args: variant_calls.append(args))
    monkeypatch.setattr(worker_module, "setoption", lambda *args: None)
    monkeypatch.setattr(worker_module, "send", lambda *args: None)
    monkeypatch.setattr(worker_module, "isready", lambda *args: None)
    monkeypatch.setattr(
        worker_module,
        "go",
        lambda *args, **kwargs: {"score": {"cp": 0}, "depth": 1, "nodes": 1, "pv": []},
    )
    monkeypatch.setattr(worker, "make_request", lambda: {})

    job = {
        "variant": "alice",
        "position": "alice-start-fen",
        "moves": "",
        "nodes": 1,
        "work": {"id": "alice-analysis"},
    }

    result = worker._analysis(job)

    assert "analysis" in result
    assert variant_calls == []


def test_alice_analysis_reports_rule_draw_and_continues(monkeypatch):
    worker = make_worker("./alice-stockfish")
    worker.stockfish = SimpleNamespace(pid=1, stdin=StringIO())
    worker.engine_kind = "alice"
    monkeypatch.setattr(worker, "start_stockfish", lambda kind: None)
    responses = iter(
        [
            ("readyok", ""),
            ("info", "string alice_result result=1/2-1/2 reason=rule_draw"),
            ("bestmove", "(none)"),
            ("info", "depth 2 score cp 10 nodes 32 pv e2e4"),
            ("bestmove", "e2e4"),
        ]
    )
    monkeypatch.setattr(engine_module, "recv_uci", lambda p, timeout=None: next(responses))
    worker.job = {
        "work": {"type": "analysis", "id": "alice-draw"},
        "variant": "alice",
        "position": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        "moves": "e2e4",
    }

    path, result = worker.work()

    assert path == "analysis/alice-draw"
    earlier, terminal = result["analysis"]
    assert earlier["score"] == {"cp": 10}
    assert terminal["score"] == {"cp": 0}
    assert terminal["depth"] == 0
    assert terminal["bestmove"] is None
    assert worker.positions == 2
    assert worker.nodes == 32


def test_worker_recovers_from_unexplained_scoreless_analysis(monkeypatch):
    worker = make_worker("./alice-stockfish")
    worker.stockfish = SimpleNamespace(poll=lambda: None)
    worker.engine_kind = "alice"
    worker.job = {
        "work": {"type": "analysis", "id": "alice-scoreless"},
        "variant": "alice",
        "position": "alice-start-fen",
        "moves": "e2e4",
    }
    worker.backoff = iter([0.0])
    monkeypatch.setattr(worker, "start_stockfish", lambda kind: None)
    monkeypatch.setattr(worker_module, "setoption", lambda *args: None)
    monkeypatch.setattr(worker_module, "send", lambda *args: None)
    monkeypatch.setattr(worker_module, "isready", lambda *args: None)
    monkeypatch.setattr(worker_module, "go", lambda *args, **kwargs: {"bestmove": None})
    aborted = []
    killed = []
    monkeypatch.setattr(worker, "abort_job", lambda error=None: aborted.append(error))
    monkeypatch.setattr(worker, "kill_stockfish", lambda: killed.append(True))

    worker.run_inner()

    assert aborted == [
        {
            "reason": ABORT_REASON_ENGINE_CRASH,
            "kind": "OSError",
            "message": "Engine did not report an analysis score at ply 1",
        }
    ]
    assert killed == [True]

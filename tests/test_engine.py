import pytest

import fairyfishnet.engine as engine
from fairyfishnet import minase


def test_file_of_counts_multi_digit_empty_squares():
    assert engine.file_of("K", "3p2K") == 6
    assert engine.file_of("K", "8") == -1


def test_modded_variant_uses_embassy_for_e_file_kings():
    fen = "rnbqkacbnr/pppppppppp/10/10/10/10/PPPPPPPPPP/RNBQKACBNR w KQkq - 0 1"
    assert engine.modded_variant("capablanca", False, fen) == "embassy"
    assert engine.modded_variant("capahouse", False, fen) == "embassyhouse"


def test_modded_variant_keeps_original_for_chess960():
    fen = "rnbqkacbnr/pppppppppp/10/10/10/10/PPPPPPPPPP/RNBQKACBNR w KQkq - 0 1"
    assert engine.modded_variant("capablanca", True, fen) == "capablanca"


def test_modded_variant_keeps_original_without_castling_rights():
    fen = "rnbqkacbnr/pppppppppp/10/10/10/10/PPPPPPPPPP/RNBQKACBNR w - - 0 1"
    assert engine.modded_variant("capablanca", False, fen) == "capablanca"


def test_set_variant_options_maps_standard_aliases(monkeypatch):
    calls = []
    monkeypatch.setattr(engine, "setoption", lambda process, name, value: calls.append((name, value)))
    engine.set_variant_options(object(), "standard", False, False)
    assert calls == [("UCI_Chess960", False), ("UCI_Variant", "chess")]


def test_set_variant_options_uses_variant_name(monkeypatch):
    calls = []
    monkeypatch.setattr(engine, "setoption", lambda process, name, value: calls.append((name, value)))
    engine.set_variant_options(object(), "CrazyHouse", True, False)
    assert calls == [("UCI_Chess960", True), ("UCI_Variant", "crazyhouse")]


def test_current_fen_reads_debug_output_through_readyok(monkeypatch):
    process = object()
    sent = []
    responses = iter(
        [
            ("+---+---+", ""),
            ("Fen:", "8/8/8/8/8/8/8/K6k w - - 0 1"),
            ("Key:", "ABC"),
            ("readyok", ""),
        ]
    )
    monkeypatch.setattr(engine, "send", lambda p, line: sent.append((p, line)))
    monkeypatch.setattr(engine, "recv_uci", lambda p, timeout=None: next(responses))

    assert engine.current_fen(process) == "8/8/8/8/8/8/8/K6k w - - 0 1"
    assert sent == [(process, "d"), (process, "isready")]


def test_current_fen_rejects_missing_fen(monkeypatch):
    monkeypatch.setattr(engine, "send", lambda p, line: None)
    monkeypatch.setattr(engine, "recv_uci", lambda p, timeout=None: ("readyok", ""))

    try:
        engine.current_fen(object())
    except IOError as exc:
        assert "did not report a FEN" in str(exc)
    else:
        raise AssertionError("current_fen() accepted a response without Fen:")


def test_uci_detects_variant_combo_with_non_chess_default(monkeypatch):
    process = object()
    sent = []
    responses = iter(
        [
            ("id", "name Alice-Stockfish"),
            ("option", "name UCI_Variant type combo default alice var alice"),
            ("uciok", ""),
        ]
    )
    monkeypatch.setattr(engine, "send", lambda p, line: sent.append((p, line)))
    monkeypatch.setattr(engine, "recv_uci", lambda p, timeout=None: next(responses))

    info, variants = engine.uci(process)

    assert info["name"] == "Alice-Stockfish"
    assert variants == {"alice"}
    assert sent == [(process, "uci")]


def test_minase_conversion_roundtrip():
    for uci, usi in [("a1l12+", "12l1a+"), ("d6d7e7", "9g9f8f"), ("j12k11j12", "3a2b3a")]:
        assert minase.to_usi(uci) == usi
        assert minase.to_uci(usi) == uci
    assert minase.to_sfen("11k/12/12/12/12/12/12/12/12/12/12/K11 b g5 42").endswith(" w 6h 42")
    result = minase.convert_result({"bestmove": "9g9f8f", "pv": "9g9f8f 11a11j+ 3a2b3a"})
    assert result == {"bestmove": "d6d7e7", "pv": "d6d7e7 b12b3+ j12k11j12"}
    with pytest.raises(OSError):
        minase.to_usi("a1a2\nquit")
    with pytest.raises(OSError):
        minase.to_uci("13a1b")


def test_minase_usi_handshake(monkeypatch):
    responses = iter([("id", "name minase"), ("usiok", ""), ("readyok", "")])
    sent = []
    monkeypatch.setattr(engine, "recv_uci", lambda p, timeout=None: next(responses))
    monkeypatch.setattr(engine, "send", lambda p, line: sent.append(line))
    assert engine.init_minase(object(), "eval.nnue", 2, 128)["name"] == "minase"
    assert sent[0] == "usi"
    assert sent[-1] == "isready"
    assert "setoption name RuleSet value lishogi" in sent
    assert "setoption name EvalFile value eval.nnue" in sent

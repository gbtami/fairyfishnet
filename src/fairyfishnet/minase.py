"""Chu Shogi wire notation. Only Minase sees SFEN and USI coordinates."""

import re

_FILES = "abcdefghijkl"
_UCI = re.compile(r"[a-l](?:1[0-2]|[1-9])")
_USI = re.compile(r"(?:1[0-2]|[1-9])[a-l]")


def _usi_square(square):
    return str(12 - _FILES.index(square[0])) + _FILES[12 - int(square[1:])]


def _uci_square(square):
    return _FILES[12 - int(square[:-1])] + str(12 - _FILES.index(square[-1]))


def _convert(move, pattern, square):
    promotion = move.endswith("+")
    body = move.removesuffix("+")
    parts = pattern.findall(body)
    if len(parts) not in (2, 3) or "".join(parts) != body or (len(parts) == 3 and promotion):
        raise OSError("Invalid Chu Shogi move")
    return "".join(map(square, parts)) + ("+" if promotion else "")


def to_usi(move):
    return _convert(move, _UCI, _usi_square)


def to_uci(move):
    return _convert(move, _USI, _uci_square)


def to_sfen(fen):
    fields = fen.split()
    if len(fields) != 4:
        raise OSError("Expected four Chu Shogi FEN fields")
    board, side, lion, ply = fields
    if side not in ("w", "b") or not ply.isdecimal() or not re.fullmatch(r"[a-zA-Z0-9+/]+", board):
        raise OSError("Invalid Chu Shogi FEN")
    if lion != "-":
        if not _UCI.fullmatch(lion):
            raise OSError("Invalid lion capture square")
        lion = _usi_square(lion)
    # Sente is White in PyChess and Black in USI.
    turn = "b" if side == "w" else "w"
    return f"{board} {turn} {lion} {ply}"


def convert_result(info):
    best = info["bestmove"]
    if best in ("resign", "win", "none"):
        info["bestmove"] = None
    elif best:
        info["bestmove"] = to_uci(best)
    if info.get("pv"):
        info["pv"] = " ".join(map(to_uci, info["pv"].split()))
    return info

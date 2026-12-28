"""Strict parser for `.relay` executable handoff contracts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .model import (
    BOOL_FACTS,
    COMPARISON_OPS,
    INT_FACTS,
    Atom,
    BoolAtom,
    ContractError,
    ContractSpec,
    IntAtom,
    RelAtom,
)

_TOKEN_RE = re.compile(
    r"""
    (?P<COMMENT>\#[^\n]*)
    |(?P<OP>==|>=|<=|>|<)
    |(?P<INT>-?[0-9]+)
    |(?P<SIGN>[+-])
    |(?P<IDENT>[A-Za-z_][A-Za-z0-9_]*)
    |(?P<WS>[ \t\r\n]+)
    |(?P<BAD>.)
    """,
    re.VERBOSE,
)

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_KEYWORDS = frozenset({"handoff", "from", "ensures", "to", "requires", "and"})


@dataclass(frozen=True)
class _Tok:
    kind: str
    text: str
    line: int
    col: int


def _tokenize(text: str, source: str) -> list[_Tok]:
    tokens: list[_Tok] = []
    line = 1
    line_start = 0
    for m in _TOKEN_RE.finditer(text):
        kind = m.lastgroup or "BAD"
        raw = m.group()
        col = m.start() - line_start + 1
        if kind == "WS":
            newlines = raw.count("\n")
            if newlines:
                line += newlines
                line_start = m.start() + raw.rfind("\n") + 1
            continue
        if kind == "COMMENT":
            continue
        if kind == "BAD":
            raise ContractError(f"{source}:{line}:{col}: unexpected character `{raw}`.")
        tokens.append(_Tok(kind=kind, text=raw, line=line, col=col))
    return tokens


class _Parser:
    def __init__(self, tokens: list[_Tok], source: str) -> None:
        self._tokens = tokens
        self._source = source
        self._pos = 0

    def _peek(self) -> _Tok | None:
        return self._tokens[self._pos] if self._pos < len(self._tokens) else None

    def _pop(self) -> _Tok:
        tok = self._peek()
        if tok is None:
            raise ContractError(f"{self._source}: unexpected end of file.")
        self._pos += 1
        return tok

    def _expect_kw(self, kw: str) -> _Tok:
        tok = self._pop()
        if tok.kind != "IDENT" or tok.text != kw:
            raise ContractError(
                f"{self._source}:{tok.line}:{tok.col}: expected keyword `{kw}`, got `{tok.text}`."
            )
        return tok

    def _expect_name(self, label: str) -> str:
        tok = self._pop()
        if tok.kind != "IDENT" or tok.text in _KEYWORDS or not _IDENT_RE.match(tok.text):
            raise ContractError(
                f"{self._source}:{tok.line}:{tok.col}: expected {label} identifier, got `{tok.text}`."
            )
        return tok.text

    def _unknown_fact(self, tok: _Tok) -> ContractError:
        allowed = ", ".join(list(BOOL_FACTS) + sorted(INT_FACTS))
        return ContractError(
            f"{self._source}:{tok.line}:{tok.col}: unknown fact `{tok.text}`. Allowed facts: {allowed}."
        )

    def _require_int_fact(self, tok: _Tok) -> str:
        if tok.text in BOOL_FACTS:
            raise ContractError(
                f"{self._source}:{tok.line}:{tok.col}: boolean fact `{tok.text}` cannot be used in an integer comparison."
            )
        if tok.kind != "IDENT" or tok.text in _KEYWORDS:
            raise ContractError(
                f"{self._source}:{tok.line}:{tok.col}: expected integer fact name, got `{tok.text}`."
            )
        if tok.text not in INT_FACTS:
            raise self._unknown_fact(tok)
        return tok.text

    def _parse_offset(self) -> int:
        nxt = self._peek()
        if nxt is None:
            return 0
        if nxt.kind == "INT" and nxt.text.startswith("-"):
            self._pop()
            return int(nxt.text)
        if nxt.kind != "SIGN":
            return 0
        self._pop()
        val_tok = self._pop()
        if val_tok.kind != "INT" or val_tok.text.startswith("-"):
            raise ContractError(
                f"{self._source}:{val_tok.line}:{val_tok.col}: expected non-negative integer offset after `{nxt.text}`, got `{val_tok.text}`."
            )
        return int(val_tok.text) if nxt.text == "+" else -int(val_tok.text)

    def _parse_difference(self, lhs_tok: _Tok) -> RelAtom:
        rhs = self._require_int_fact(self._pop())
        op_tok = self._pop()
        expr = f"{lhs_tok.text} - {rhs}"
        if op_tok.kind != "OP":
            raise ContractError(
                f"{self._source}:{op_tok.line}:{op_tok.col}: difference `{expr}` requires comparison operator (==, >=, <=, >, <), got `{op_tok.text}`."
            )
        val_tok = self._pop()
        if val_tok.kind != "INT":
            raise ContractError(
                f"{self._source}:{val_tok.line}:{val_tok.col}: expected integer literal after `{expr} {op_tok.text}`, got `{val_tok.text}`."
            )
        return RelAtom(lhs=lhs_tok.text, op=op_tok.text, rhs=rhs, offset=int(val_tok.text), line=lhs_tok.line)

    def _parse_atom(self) -> Atom:
        tok = self._pop()
        if tok.kind != "IDENT":
            raise ContractError(
                f"{self._source}:{tok.line}:{tok.col}: expected fact name, got `{tok.text}`."
            )
        fact = tok.text
        if fact in BOOL_FACTS:
            nxt = self._peek()
            if nxt is not None and nxt.kind == "OP":
                raise ContractError(
                    f"{self._source}:{nxt.line}:{nxt.col}: boolean fact `{fact}` cannot be compared with `{nxt.text}`."
                )
            return BoolAtom(fact=fact, line=tok.line)

        if fact in INT_FACTS:
            nxt = self._peek()
            if nxt is not None and nxt.kind == "SIGN" and nxt.text == "-":
                self._pop()
                return self._parse_difference(tok)
            op_tok = self._pop()
            if op_tok.kind != "OP" or op_tok.text not in COMPARISON_OPS:
                raise ContractError(
                    f"{self._source}:{op_tok.line}:{op_tok.col}: integer fact `{fact}` requires comparison operator (==, >=, <=, >, <), got `{op_tok.text}`."
                )
            val_tok = self._pop()
            if val_tok.kind == "IDENT" and val_tok.text not in _KEYWORDS:
                rhs = self._require_int_fact(val_tok)
                return RelAtom(lhs=fact, op=op_tok.text, rhs=rhs, offset=self._parse_offset(), line=tok.line)
            if val_tok.kind != "INT":
                raise ContractError(
                    f"{self._source}:{val_tok.line}:{val_tok.col}: expected integer literal or integer fact after `{fact} {op_tok.text}`, got `{val_tok.text}`."
                )
            val = int(val_tok.text)
            if val < 0:
                raise ContractError(
                    f"{self._source}:{val_tok.line}:{val_tok.col}: negative integer literal `{val}` is not permitted for `{fact}`."
                )
            return IntAtom(fact=fact, op=op_tok.text, value=val, line=tok.line)

        raise self._unknown_fact(tok)

    def _parse_conjunction(self) -> tuple[Atom, ...]:
        atoms: list[Atom] = [self._parse_atom()]
        while True:
            nxt = self._peek()
            if nxt is not None and nxt.kind == "IDENT" and nxt.text == "and":
                self._pop()
                atoms.append(self._parse_atom())
                continue
            break
        return tuple(atoms)

    def parse(self) -> ContractSpec:
        self._expect_kw("handoff")
        name = self._expect_name("handoff")
        self._expect_kw("from")
        sender = self._expect_name("sender")
        self._expect_kw("ensures")
        ensures = self._parse_conjunction()
        self._expect_kw("to")
        receiver = self._expect_name("receiver")
        self._expect_kw("requires")
        requires = self._parse_conjunction()

        leftover = self._peek()
        if leftover is not None:
            raise ContractError(
                f"{self._source}:{leftover.line}:{leftover.col}: unexpected trailing token `{leftover.text}`."
            )
        return ContractSpec(
            name=name,
            sender=sender,
            receiver=receiver,
            ensures=ensures,
            requires=requires,
            source=self._source,
        )


def parse_contract(text: str, *, source: str = "<memory>") -> ContractSpec:
    tokens = _tokenize(text, source)
    if not tokens:
        raise ContractError(f"{source}: contract file is empty.")
    return _Parser(tokens, source).parse()


def parse_contract_file(path: Path) -> ContractSpec:
    if not path.is_file():
        raise ContractError(f"Contract file not found: {path}")
    return parse_contract(path.read_text(encoding="utf-8"), source=str(path))

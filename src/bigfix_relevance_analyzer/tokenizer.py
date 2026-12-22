"""A lexer for BigFix Relevance: text in, a lossless stream of tokens out.

This is the front end of the future relevance parser, and the layer
:mod:`bigfix_relevance_analyzer.complexity` counts against so that metrics come
from real tokens rather than regexes over raw text.

What this module deliberately does not do
-----------------------------------------
It does **not** resolve multi-word inspector names. ``names of processes`` comes
out as three ``WORD`` tokens, not one name; deciding where a name begins and
ends is the parser's job, using the tables in
:mod:`bigfix_relevance_analyzer.inspectors`.

That split matters. Relevance has no reserved words, so a word that reads as
grammar can also *be* an inspector name: ``starts`` is the plural of ``start``,
and ``date range starts`` and ``stop on idle ends`` are real names, yet all
three collide with the operators ``starts with`` and ``ends with``. Which
reading applies depends on what follows, and resolving that needs the name
table. The name table is a snapshot: it covers the platforms and versions
someone happened to dump, so a tokenizer keyed on it would lex the same text
differently as dumps are added, and would lex relevance for an unsampled
platform wrong. Worse, longest-match is not even the right answer: 1175 real
names have another real name as a prefix (``action`` and ``action flags`` among
them), so whether ``action flags of it`` is one name or two depends on operand
types -- type-directed disambiguation, squarely parser work. Keeping this layer
table-free makes it total: any input lexes, and the same input always lexes the
same way.

Guarantees
----------
**Articles are trivia.** A whole-word ``a``/``an``/``the`` lexes as
:attr:`TokenKind.ARTICLE`, which the engine ignores exactly like whitespace.

**Roundtrip.** ``"".join(t.text for t in tokenize(s)) == s`` for every input,
valid or not. Whitespace and comments are emitted as trivia tokens rather than
skipped, which is what makes a future formatter or auto-fixer possible.

**No exceptions.** Malformed input yields :attr:`TokenKind.ERROR` tokens instead
of raising. This library runs over relevance extracted from real content, which
is regularly truncated or broken; a scorer must still produce a number for it.
A parser is free to treat any ``ERROR`` token as fatal -- that is a policy
decision for the layer that has one.

Relationship to :mod:`bigfix_relevance_analyzer.dialect`
--------------------------------------------------------
``dialect._strip_non_code`` makes the same lexical judgements about string
literals and ``/* */`` comments, in one cheap regex pass. The duplication is
deliberate: dialect classification runs on every extracted site and only needs
to blank out non-code, so paying for a full token stream there would be waste.
The two must agree, though -- if ``/* */`` ever turns out to nest, or a new
escape form appears, both change together.
"""

from __future__ import annotations

import enum
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass

__all__ = [
    "GRAMMAR_WORDS",
    "PUNCTUATION",
    "Token",
    "TokenKind",
    "code_tokens",
    "normalize_phrase",
    "tokenize",
]

logger = logging.getLogger(__name__)


class TokenKind(enum.Enum):
    """What a token is, lexically -- never what it means."""

    # Members are singletons compared by identity, so this agrees with
    # equality; Enum's own hash is a Python frame on every set or dict probe (#199).
    __hash__ = object.__hash__

    WORD = "word"
    """A bare word: part of an inspector name, a grammar word, a type name."""

    NUMBER = "number"
    """A numeric literal, integer or decimal."""

    STRING = "string"
    """A double-quoted literal, quotes included."""

    PUNCT = "punct"
    """An operator or separator; see :data:`PUNCTUATION`."""

    COMMENT = "comment"
    """A ``/* */`` comment. Trivia."""

    WHITESPACE = "whitespace"
    """A run of whitespace. Trivia."""

    ARTICLE = "article"
    """A whole-word ``a``, ``an`` or ``the``, any case. Trivia: the engine skips it."""

    ERROR = "error"
    """Text no rule accepts: a stray character, or an unterminated construct."""


@dataclass(frozen=True, slots=True)
class Token:
    """One lexeme, carrying enough position to point a diagnostic at it."""

    kind: TokenKind
    text: str
    """The verbatim slice of the input, so the stream can be rejoined."""

    offset: int
    """0-based character offset of the token's first character."""

    line: int
    """1-based line of the token's first character."""

    column: int
    """1-based column of the token's first character."""

    @property
    def normalized(self) -> str:
        """Case-folded text for words; the text itself for everything else.

        Relevance is case-insensitive in its grammar but not inside string
        literals, so only :attr:`TokenKind.WORD` folds.
        """
        return self.text.lower() if self.kind is TokenKind.WORD else self.text

    def is_trivia(self) -> bool:
        """Whether this token carries no meaning: whitespace, a comment, an article."""
        return self.kind in _TRIVIA


# ---------------------------------------------------------------------------
# Lexical tables
# ---------------------------------------------------------------------------

# Longest first, so `!=` is never lexed as `!` followed by `=`.
#
# `%` is absent on purpose: the modulo operator is spelled `mod` in source and
# only reported as `%` by the engine's own introspection, so a `%` outside a
# string literal is not something relevance writes. `|` is the error-fallback
# operator. `>`, `>=` and `!=` are sugar the engine canonicalizes away, but they
# are written in real relevance and so must lex.
PUNCTUATION: tuple[str, ...] = (
    "!=",
    "<=",
    ">=",
    "(",
    ")",
    ",",
    ";",
    "|",
    "&",
    "+",
    "-",
    "*",
    "/",
    "=",
    "<",
    ">",
)

# `_scan`'s index into PUNCTUATION by first character, each group in table order
# so longest-first still holds within it. Only a lexeme that starts with the
# character under the cursor can match there, so this tries the one to three
# candidates that could rather than all sixteen, per token (#199).
_PUNCTUATION_BY_FIRST: dict[str, tuple[str, ...]] = {
    first: tuple(lexeme for lexeme in PUNCTUATION if lexeme[0] == first)
    for first in dict.fromkeys(lexeme[0] for lexeme in PUNCTUATION)
}

# Words that carry grammatical structure. This is a *heuristic* set for
# consumers that want to tell scaffolding from names -- it is not a keyword
# list, because relevance has none: every word here is also legal inside an
# inspector name, and `day of month` proves it.
GRAMMAR_WORDS: frozenset[str] = frozenset(
    {
        "and",
        "as",
        "else",
        "exist",
        "exists",
        "if",
        "it",
        "item",
        "items",
        "mod",
        "not",
        "of",
        "or",
        "then",
        "whose",
    }
)

_TRIVIA = frozenset({TokenKind.COMMENT, TokenKind.WHITESPACE, TokenKind.ARTICLE})

# The engine drops these wherever they stand, like whitespace -- confirmed in
# QnA: `"x" as a string`, `exists the current site`, `THE name of operating
# system` and even a trailing `number of (1;2) a` all evaluate, `the 1` is 1,
# and `exists (the)` fails to parse exactly as `exists ()` does. Only a whole
# word counts (`thename` is an unknown operator), and no dumped inspector name
# contains one, so lexing them as trivia never splits a real name.
_ARTICLES = frozenset({"a", "an", "the"})

# Characters that can never appear in a word: whitespace, the string delimiter,
# every punctuation character, `!` (only ever participates in `!=`), and `.`.
# `.` is not sugar for anything and does not combine with a digit run either --
# confirmed live on both engines, `1.5`, `1.`, `.5` and even `1 . 5` all draw the
# identical lexical complaint `This expression contained a character which is
# not allowed.`, regardless of position or spacing. So it is excluded from
# words too, rather than left to fall into one by the complement rule below --
# a WORD swallowing it would hide the bad character inside a token that looks
# fine instead of surfacing it as the single-character ERROR the engine's own
# message describes.
_NOT_WORD_CHARS = frozenset('"!.') | {char for lexeme in PUNCTUATION for char in lexeme}

_WHITESPACE_RE = re.compile(r"\s+")
# Integers only -- relevance has no decimal-point numeral syntax at all; see
# `_NOT_WORD_CHARS` above. A `floating point` value exists only as a cast
# result (`"1.5" as floating point`, `1/2 as floating point`), never as
# something written directly. `NumberKind.NOT_AN_INTEGER` in `nodes.py`
# documents the consequence for `NumberLiteral.kind`.
_NUMBER_RE = re.compile(r"\d+")
# The complement approach: a word is any run of characters nothing else claims,
# so underscores, dots and non-ASCII letters stay inside one token instead of
# fragmenting into errors.
_WORD_RE = re.compile(rf"[^\s{re.escape(''.join(sorted(_NOT_WORD_CHARS)))}]+")


def normalize_phrase(text: str, *, fold: bool = False) -> str:
    """``text`` lowercased, with every whitespace run collapsed to one space.

    The text-level counterpart of :attr:`Token.normalized`, for a name that
    arrives as a string rather than as tokens -- a search query, a fix's
    expected name, a classifier's input. ``fold`` uses :meth:`str.casefold`
    instead of :meth:`str.lower`; the two differ only outside ASCII.

    Public so that apps built on the analyzer compare names the same way it
    does, instead of each keeping its own copy.
    """
    collapsed = " ".join(text.split())
    return collapsed.casefold() if fold else collapsed.lower()


def _scan(text: str, at: int) -> tuple[TokenKind, int]:
    """Lex one token starting at ``at``; return its kind and end offset.

    Always advances: the final fallback consumes a single character as an
    error, so the caller's loop cannot stall.
    """
    char = text[at]

    # `isspace` and `\s` agree on every code point; the match is still checked
    # rather than assumed, for the reason given at the NUMBER branch below.
    if char.isspace() and (space := _WHITESPACE_RE.match(text, at)):
        return TokenKind.WHITESPACE, space.end()

    if text.startswith("/*", at):
        # Non-nesting, matching `dialect._NOT_CODE_RE`: the comment ends at the
        # first `*/`, and a `"` inside it opens nothing.
        end = text.find("*/", at + 2)
        return (TokenKind.COMMENT, end + 2) if end != -1 else (TokenKind.ERROR, len(text))

    if char == '"':
        # A literal cannot contain a raw quote -- one is written `%22` inside
        # the string rather than backslashed -- so pairing quotes off left to
        # right is exact, and a backslash escapes nothing.
        end = text.find('"', at + 1)
        return (TokenKind.STRING, end + 1) if end != -1 else (TokenKind.ERROR, len(text))

    # `isdecimal`, not `isdigit`: `\d` in a str pattern matches exactly the
    # decimal digits, while `isdigit` also claims superscripts, subscripts
    # and circled digits the regex then fails on (#226). Those fall through to
    # a WORD, as one already does mid-word (`x` + superscript two). The walrus
    # rather than a `type: ignore` means any future disagreement between the
    # two also falls through instead of raising.
    if char.isdecimal() and (number := _NUMBER_RE.match(text, at)):
        return TokenKind.NUMBER, number.end()

    for lexeme in _PUNCTUATION_BY_FIRST.get(char, ()):
        if text.startswith(lexeme, at):
            return TokenKind.PUNCT, at + len(lexeme)

    if word := _WORD_RE.match(text, at):
        if word.end() - at <= 3 and word.group().lower() in _ARTICLES:
            return TokenKind.ARTICLE, word.end()
        return TokenKind.WORD, word.end()

    return TokenKind.ERROR, at + 1


def _iter_tokens(text: str, *, skip_trivia: bool) -> Iterator[Token]:
    """The scan loop behind both public entry points.

    ``skip_trivia`` decides whether whitespace and comments become
    :class:`Token` objects at all, rather than being built and then filtered
    out. On real relevance 36% of the stream is trivia, and a frozen dataclass
    costs far more to construct than the scan costs to find, so dropping it
    here rather than downstream roughly halves the work
    :func:`code_tokens` does. That is the only reason this parameter exists;
    the token stream either way is exactly what it was before.

    Position bookkeeping runs over every span regardless, skipped or not --
    a comment still moves the line counter for everything after it. It reads
    the newline out of ``text`` by offset instead of slicing the span, so the
    skip path allocates nothing at all.
    """
    at = 0
    line = 1
    line_start = 0
    length = len(text)

    while at < length:
        kind, end = _scan(text, at)

        if kind is TokenKind.ERROR:
            logger.debug("unlexable input at offset %d: %r", at, text[at : min(end, at + 40)])

        if not (skip_trivia and kind in _TRIVIA):
            yield Token(
                kind=kind,
                text=text[at:end],
                offset=at,
                line=line,
                column=at - line_start + 1,
            )

        newlines = text.count("\n", at, end)
        if newlines:
            line += newlines
            line_start = text.rfind("\n", at, end) + 1
        at = end


def tokenize(text: str) -> Iterator[Token]:
    """Lex ``text``, yielding every token including whitespace and comments.

    Never raises: anything unlexable becomes a :attr:`TokenKind.ERROR` token.
    An unterminated string or comment takes the rest of the input with it, since
    none of what follows is code that would evaluate.
    """
    return _iter_tokens(text, skip_trivia=False)


def code_tokens(text: str) -> Iterator[Token]:
    """Lex ``text``, yielding only tokens that carry meaning.

    Trivia is dropped; error tokens are kept, because a consumer that ignores
    them silently would report on relevance it never actually read.
    """
    return _iter_tokens(text, skip_trivia=True)


@dataclass(frozen=True, slots=True)
class _Lexed:
    """One statement, lexed once, for the layers that all want the same stream.

    :func:`~bigfix_relevance_analyzer.analyzer.analyze` used to lex its input
    four times -- once for its own token list, once inside the parser, and
    twice inside the complexity scorer -- because each layer's public entry
    point takes ``str`` and nothing carried a stream between them. Lexing is a
    quarter of that function's time, so three of those four were pure waste.

    This is deliberately private. Making it public would put an internal
    representation in an API that is documented in the README and serialized
    over a wire, and would invite a caller to hand over tokens lexed from
    *different* text -- a silent wrong answer that costs as much to guard
    against as re-lexing costs to avoid. The private twins that accept one are
    named ``_..._lexed``; every public signature is unchanged.
    """

    text: str

    tokens: tuple[Token, ...]
    """Everything, trivia included -- what :func:`tokenize` yields."""

    code: tuple[Token, ...]
    """The non-trivia subset, the same objects -- what :func:`code_tokens` yields."""


def _lex(text: str) -> _Lexed:
    """Lex ``text`` once into both views the rest of the package asks for."""
    tokens = tuple(tokenize(text))
    return _Lexed(
        text=text,
        tokens=tokens,
        code=tuple(token for token in tokens if not token.is_trivia()),
    )

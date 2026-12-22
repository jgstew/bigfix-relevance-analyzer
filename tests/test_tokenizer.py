"""Unit and corpus tests for the relevance tokenizer.

The load-bearing property is **roundtrip**: joining every token's text must
reproduce the input exactly, for valid and invalid input alike. Everything else
here pins a specific lexical decision so it cannot drift silently.
"""

from __future__ import annotations

import pytest
from _corpus import corpus_sites

from bigfix_relevance_analyzer.tokenizer import (
    GRAMMAR_WORDS,
    Token,
    TokenKind,
    code_tokens,
    tokenize,
)

WORD = TokenKind.WORD
NUMBER = TokenKind.NUMBER
STRING = TokenKind.STRING
PUNCT = TokenKind.PUNCT
COMMENT = TokenKind.COMMENT
WHITESPACE = TokenKind.WHITESPACE
ERROR = TokenKind.ERROR


def kinds_and_texts(text: str) -> list[tuple[TokenKind, str]]:
    return [(token.kind, token.text) for token in tokenize(text)]


def code(text: str) -> list[tuple[TokenKind, str]]:
    return [(token.kind, token.text) for token in code_tokens(text)]


# ---------------------------------------------------------------------------
# The roundtrip invariant
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "exists file",
        'name of it = "abc"',
        "/* unterminated",
        '"unterminated',
        "!",
        "\n\n\t",
        # Non-ASCII is written as escapes throughout this file rather than as
        # literal characters: the `fix-files-to-ascii` pre-commit hook
        # transliterates non-ASCII source characters, which would silently
        # rewrite these into ASCII cases that no longer test anything. The
        # data avoids dictionary-adjacent words for the same reason: the
        # `typos` hook rewrites those too.
        "a\u00e9b",
        '"a\u00e9b"',
    ],
)
def test_roundtrip(text: str) -> None:
    """Joining token texts must reproduce the input, valid or not."""
    assert "".join(token.text for token in tokenize(text)) == text


def test_empty_input_yields_no_tokens() -> None:
    assert list(tokenize("")) == []


# ---------------------------------------------------------------------------
# Token kinds
# ---------------------------------------------------------------------------


def test_words_numbers_and_punctuation() -> None:
    assert code("exists file 42") == [(WORD, "exists"), (WORD, "file"), (NUMBER, "42")]


def test_whitespace_is_trivia_but_still_emitted() -> None:
    assert kinds_and_texts("w b") == [(WORD, "w"), (WHITESPACE, " "), (WORD, "b")]
    assert [token.is_trivia() for token in tokenize("w b")] == [False, True, False]


def test_underscored_words_lex_as_one_word() -> None:
    assert code("binary_string") == [(WORD, "binary_string")]


def test_non_ascii_lexes_as_a_word_not_an_error() -> None:
    """Escapes, not literals -- see the note in `test_roundtrip`."""
    assert code("a\u00e9b") == [(WORD, "a\u00e9b")]
    assert code("\u65e5\u672c") == [(WORD, "\u65e5\u672c")]
    assert code('"a\u00e9b"') == [(STRING, '"a\u00e9b"')]


def test_decimal_point_is_not_part_of_a_number() -> None:
    """Relevance has no decimal-point numeral syntax -- confirmed live on both
    engines, `1.5` draws the identical lexical complaint a stray `#` would.
    `.` lexes as its own ERROR token rather than joining either digit run."""
    assert code("1.5") == [(NUMBER, "1"), (ERROR, "."), (NUMBER, "5")]


def test_hex_looking_text_is_not_a_hex_literal() -> None:
    """Relevance has no hex literals; `0x1F` is a number then a word."""
    assert code("0x1F") == [(NUMBER, "0"), (WORD, "x1F")]


def test_trailing_dot_is_its_own_error_token() -> None:
    """A `.` with no digit after it is still not part of anything else --
    not the number to its left, and not swept into a word."""
    assert code("1.") == [(NUMBER, "1"), (ERROR, ".")]


# ---------------------------------------------------------------------------
# Strings: %xx escapes, no backslashes, no raw quotes inside
# ---------------------------------------------------------------------------


def test_string_literal_includes_its_quotes() -> None:
    assert code('"abc"') == [(STRING, '"abc"')]


def test_percent_escapes_are_inert_to_the_lexer() -> None:
    """`%22` is an escaped quote to the engine but plain text to the lexer."""
    assert code('"a%22b%0ac"') == [(STRING, '"a%22b%0ac"')]


def test_adjacent_string_literals_are_two_tokens() -> None:
    assert code('"a""b"') == [(STRING, '"a"'), (STRING, '"b"')]


def test_backslash_does_not_escape_a_quote() -> None:
    """Relevance has no backslash escapes: the literal ends at the quote."""
    assert code('"a\\" & "b"') == [(STRING, '"a\\"'), (PUNCT, "&"), (STRING, '"b"')]


def test_unterminated_string_takes_the_rest_of_the_input() -> None:
    assert code('exists "abc') == [(WORD, "exists"), (ERROR, '"abc')]


def test_string_may_span_lines() -> None:
    tokens = list(code_tokens('"a\nb" c'))
    assert tokens[0].kind is STRING
    assert tokens[1].line == 2


# ---------------------------------------------------------------------------
# Comments
# ---------------------------------------------------------------------------


def test_comment_is_trivia() -> None:
    assert kinds_and_texts("/* hi */") == [(COMMENT, "/* hi */")]
    assert code("/* hi */") == []


def test_comments_do_not_nest() -> None:
    """A comment ends at the first `*/`, matching `dialect._NOT_CODE_RE`."""
    assert kinds_and_texts("/* a /* b */ c") == [
        (COMMENT, "/* a /* b */"),
        (WHITESPACE, " "),
        (WORD, "c"),
    ]


def test_unterminated_comment_takes_the_rest_of_the_input() -> None:
    assert code("exists /* abc") == [(WORD, "exists"), (ERROR, "/* abc")]


def test_a_quote_inside_a_comment_opens_nothing() -> None:
    assert kinds_and_texts('/* " */ x') == [
        (COMMENT, '/* " */'),
        (WHITESPACE, " "),
        (WORD, "x"),
    ]


def test_a_comment_opener_inside_a_string_opens_nothing() -> None:
    assert code('"/*" x') == [(STRING, '"/*"'), (WORD, "x")]


def test_slash_alone_is_division_not_a_comment() -> None:
    assert code("4 / 2") == [(NUMBER, "4"), (PUNCT, "/"), (NUMBER, "2")]


# ---------------------------------------------------------------------------
# Punctuation and maximal munch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("operator", ["!=", "<=", ">="])
def test_two_character_operators_win_over_one(operator: str) -> None:
    assert code(f"w {operator} b") == [(WORD, "w"), (PUNCT, operator), (WORD, "b")]


@pytest.mark.parametrize("operator", ["(", ")", ",", ";", "&", "+", "-", "*", "/", "=", "<", ">"])
def test_single_character_punctuation(operator: str) -> None:
    assert code(operator) == [(PUNCT, operator)]


def test_pipe_lexes_as_punctuation() -> None:
    """`|` is the error-fallback operator and appears in real relevance."""
    assert code("w | b") == [(WORD, "w"), (PUNCT, "|"), (WORD, "b")]


def test_lone_bang_is_an_error_token() -> None:
    assert code("w ! b") == [(WORD, "w"), (ERROR, "!"), (WORD, "b")]


def test_error_token_does_not_swallow_the_rest() -> None:
    """Only unterminated strings and comments consume to end of input."""
    assert [token.kind for token in code_tokens("! !")] == [ERROR, ERROR]


# ---------------------------------------------------------------------------
# Positions
# ---------------------------------------------------------------------------


def test_offsets_line_and_column() -> None:
    tokens = list(code_tokens("ab\n  cd"))
    assert [(t.text, t.offset, t.line, t.column) for t in tokens] == [
        ("ab", 0, 1, 1),
        ("cd", 5, 2, 3),
    ]


def test_line_advances_through_a_multiline_comment() -> None:
    tokens = list(code_tokens("/* a\nb */ x"))
    assert (tokens[0].text, tokens[0].line, tokens[0].column) == ("x", 2, 6)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "a\n  b",
        "/* a\nb */ x",
        'exists file "C:\\x.txt" whose (size of it > 100)',
        '"unterminated',
        "/* unterminated",
        "x /* c */ !  y",
        "\n\n\t",
    ],
)
def test_code_tokens_is_exactly_tokenize_without_the_trivia(text: str) -> None:
    """The load-bearing invariant of the two-entry-point scan.

    ``code_tokens`` does not build trivia rather than building and discarding
    it, which means its position bookkeeping runs over spans it never emits.
    That is the part that could drift, so pin the whole token -- offset, line
    and column included -- against the filtered full stream.
    """
    assert list(code_tokens(text)) == [t for t in tokenize(text) if not t.is_trivia()]


def test_code_tokens_reports_unlexable_input_once_per_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Skipping trivia must not skip the diagnostic.

    The debug record is the only trace an ERROR token leaves for a caller that
    is about to stop at one, and it used to be emitted by ``tokenize`` with
    ``code_tokens`` inheriting it through the filter. The two share a loop now,
    so this pins that the record survived the split -- once, not twice.
    """
    with caplog.at_level("DEBUG", logger="bigfix_relevance_analyzer.tokenizer"):
        tokens = list(code_tokens("w ! b"))

    assert [t.kind for t in tokens] == [WORD, ERROR, WORD]
    unlexable = [r for r in caplog.records if "unlexable input" in r.getMessage()]
    assert len(unlexable) == 1
    assert "'!'" in unlexable[0].getMessage()


# ---------------------------------------------------------------------------
# Normalization and grammar words
# ---------------------------------------------------------------------------


def test_words_normalize_to_lowercase() -> None:
    token = next(iter(code_tokens("Exists")))
    assert (token.text, token.normalized) == ("Exists", "exists")


def test_non_words_normalize_to_their_text() -> None:
    token = next(iter(code_tokens('"ABC"')))
    assert token.normalized == '"ABC"'


def test_grammar_words_are_lowercase_and_include_the_structural_keywords() -> None:
    assert {"of", "whose", "it", "and", "or", "not", "exists"} <= GRAMMAR_WORDS
    assert all(word == word.lower() for word in GRAMMAR_WORDS)


def test_token_is_frozen() -> None:
    token = Token(kind=WORD, text="a", offset=0, line=1, column=1)
    with pytest.raises((AttributeError, TypeError)):
        token.text = "b"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# A realistic statement
# ---------------------------------------------------------------------------


def test_a_realistic_statement() -> None:
    statement = 'exists files whose (name of it starts with "bes") of folder "/tmp"'
    assert code(statement) == [
        (WORD, "exists"),
        (WORD, "files"),
        (WORD, "whose"),
        (PUNCT, "("),
        (WORD, "name"),
        (WORD, "of"),
        (WORD, "it"),
        (WORD, "starts"),
        (WORD, "with"),
        (STRING, '"bes"'),
        (PUNCT, ")"),
        (WORD, "of"),
        (WORD, "folder"),
        (STRING, '"/tmp"'),
    ]


# ---------------------------------------------------------------------------
# Corpus: every real relevance string the extractor finds must lex cleanly
# ---------------------------------------------------------------------------


def test_the_corpus_yields_relevance_to_tokenize() -> None:
    assert len(corpus_sites()) > 20


def test_corpus_roundtrips() -> None:
    for label, text in corpus_sites():
        assert "".join(token.text for token in tokenize(text)) == text, label


def test_corpus_has_no_error_tokens() -> None:
    """Known-good relevance must lex without a single error token."""
    offenders = [
        (label, token.text)
        for label, text in corpus_sites()
        for token in tokenize(text)
        if token.kind is ERROR
    ]
    assert offenders == []


def test_tokenizing_the_corpus_is_silent(capsys: pytest.CaptureFixture[str]) -> None:
    """Nothing may reach stdout/stderr: the package must be safe in a stdio server."""
    for _label, text in corpus_sites():
        list(tokenize(text))
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


@pytest.mark.parametrize("article", ["a", "an", "the", "A", "An", "THE"])
def test_article_is_trivia(article: str) -> None:
    """QnA skips a whole-word article like whitespace (#55)."""
    text = f"name of {article} operating system"
    assert "".join(token.text for token in tokenize(text)) == text
    assert (TokenKind.ARTICLE, article) in kinds_and_texts(text)
    assert code(text) == code("name of operating system")


@pytest.mark.parametrize("word", ["thename", "theme", "ant", "a_b", "abc"])
def test_article_must_be_a_whole_word(word: str) -> None:
    assert code(word) == [(WORD, word)]


# ---------------------------------------------------------------------------
# #199: punctuation is found by first character, not by trying every lexeme
# ---------------------------------------------------------------------------


def test_punctuation_candidates_are_indexed_by_first_character_in_table_order() -> None:
    """The index `_scan` reads must be :data:`PUNCTUATION` regrouped, never
    reordered: within one first character, longest-first is what keeps `!=`
    from lexing as `!` and `=`."""
    from bigfix_relevance_analyzer.tokenizer import _PUNCTUATION_BY_FIRST, PUNCTUATION

    assert set(_PUNCTUATION_BY_FIRST) == {lexeme[0] for lexeme in PUNCTUATION}
    for first, candidates in _PUNCTUATION_BY_FIRST.items():
        assert candidates == tuple(lexeme for lexeme in PUNCTUATION if lexeme[0] == first)


def _legacy_kind_and_end(text: str) -> tuple[TokenKind, int]:
    """The first token's kind and end, the way `_scan` found punctuation
    before #199: every lexeme of :data:`PUNCTUATION` tried in turn."""
    import re

    from bigfix_relevance_analyzer import tokenizer

    char = text[0]
    if char.isspace():
        return TokenKind.WHITESPACE, re.compile(r"\s+").match(text).end()  # type: ignore[union-attr]
    if text.startswith("/*"):
        end = text.find("*/", 2)
        return (TokenKind.COMMENT, end + 2) if end != -1 else (TokenKind.ERROR, len(text))
    if char == '"':
        end = text.find('"', 1)
        return (TokenKind.STRING, end + 1) if end != -1 else (TokenKind.ERROR, len(text))
    if char.isdigit():
        return TokenKind.NUMBER, re.compile(r"\d+").match(text).end()  # type: ignore[union-attr]
    for lexeme in tokenizer.PUNCTUATION:
        if text.startswith(lexeme):
            return TokenKind.PUNCT, len(lexeme)
    if word := tokenizer._WORD_RE.match(text):
        if word.end() <= 3 and word.group().lower() in {"a", "an", "the"}:
            return TokenKind.ARTICLE, word.end()
        return TokenKind.WORD, word.end()
    return TokenKind.ERROR, 1


def test_scan_agrees_with_trying_every_lexeme_on_every_short_input() -> None:
    """Exhaustive over three-character strings of every character that starts
    or continues a punctuation lexeme, plus one of each other token class."""
    import itertools

    from bigfix_relevance_analyzer.tokenizer import PUNCTUATION, _scan

    alphabet = sorted({char for lexeme in PUNCTUATION for char in lexeme} | set('!.a1 "x'))
    for length in (1, 2, 3):
        for chars in itertools.product(alphabet, repeat=length):
            text = "".join(chars)
            kind, end = _legacy_kind_and_end(text)
            assert _scan(text, 0) == (kind, end), text
            # And not only at offset 0: `_scan` reads from `at`.
            assert _scan("x" + text, 1) == (kind, end + 1), text


# ---------------------------------------------------------------------------
# #226: no code point crashes the scanner
# ---------------------------------------------------------------------------

# `str.isdigit()` is true for `No` characters (128 of them in Unicode 16) --
# superscripts, subscripts, circled digits -- that `\d` does not match. A
# NUMBER guard on `isdigit()` handed them to a regex that then failed to
# match, and `.end()` on the `None` raised. Escapes only: see the note in `test_roundtrip`.
_DIGIT_NOT_DECIMAL = "\u00b2\u00b3\u00b9\u2070\u2074\u2079\u2080\u2089\u2460\u1369\u19da"


@pytest.mark.parametrize("char", _DIGIT_NOT_DECIMAL)
@pytest.mark.parametrize("template", ["{}", "1{}", "x = {}", "1{}{}", '"a" & {}'])
def test_a_digit_that_is_not_decimal_lexes_without_raising(template: str, char: str) -> None:
    text = template.format(char, char)
    assert "".join(token.text for token in tokenize(text)) == text
    assert list(code_tokens(text))


def test_a_digit_that_is_not_decimal_is_not_a_number() -> None:
    """`1` then the superscript as a word, the way `x` + superscript already
    lexes as one word: only the code point that crashed changes."""
    assert kinds_and_texts("1\u00b2") == [(NUMBER, "1"), (WORD, "\u00b2")]
    assert kinds_and_texts("\u00b2\u00b2") == [(WORD, "\u00b2\u00b2")]
    assert kinds_and_texts("x\u00b2") == [(WORD, "x\u00b2")]
    # A decimal digit outside ASCII is untouched by #226 (still a NUMBER).
    assert kinds_and_texts("\u0663") == [(NUMBER, "\u0663")]


def test_every_code_point_scans_without_raising_at_a_token_start_and_after_a_digit() -> None:
    """The whole of Unicode, through the scanner directly (about a second):
    alone, and after a digit run so a NUMBER branch has to stop at it."""
    from bigfix_relevance_analyzer.tokenizer import _scan

    for cp in range(0x110000):
        char = chr(cp)
        assert _scan(char, 0)[1] > 0, hex(cp)
        assert _scan("1" + char, 1)[1] > 1, hex(cp)


def test_every_digit_like_code_point_roundtrips_through_tokenize() -> None:
    """The full public path, for every code point either digit predicate
    claims: alone and after a digit."""
    for cp in range(0x110000):
        char = chr(cp)
        if not (char.isdigit() or char.isdecimal() or char.isnumeric()):
            continue
        for text in (char, "1" + char, char + "1"):
            assert "".join(token.text for token in tokenize(text)) == text, hex(cp)


# ---------------------------------------------------------------------------
# normalize_phrase: the one "same name" key, public so apps share it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("written", "key"),
    [
        ("Operating\n  System", "operating system"),
        ("  name of  operating system\t", "name of operating system"),
        ("", ""),
        ("STRASSE", "strasse"),
    ],
)
def test_normalize_phrase_folds_case_and_whitespace(written: str, key: str) -> None:
    from bigfix_relevance_analyzer import normalize_phrase

    assert normalize_phrase(written) == key


def test_normalize_phrase_casefolds_only_when_asked() -> None:
    from bigfix_relevance_analyzer import normalize_phrase

    # \u00df (sharp s) is escaped: this repo keeps its files ASCII.
    assert normalize_phrase("Stra\u00dfe") == "stra\u00dfe"
    assert normalize_phrase("Stra\u00dfe", fold=True) == "strasse"


def test_normalize_phrase_is_exported_from_the_package() -> None:
    import bigfix_relevance_analyzer
    from bigfix_relevance_analyzer import tokenizer

    assert "normalize_phrase" in bigfix_relevance_analyzer.__all__
    assert bigfix_relevance_analyzer.normalize_phrase is tokenizer.normalize_phrase

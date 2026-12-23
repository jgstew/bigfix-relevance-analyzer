"""Characterization tests for the code due to move to bigfix-content-common.

jgstew/bigfix-content-common#1 and #285 plan to move these helpers into a
shared, stdlib-only library, and other projects to switch to them (#286).
Each test here calls one helper directly and pins what it does *today*, so
that these tests can be copied upstream with the code, and a move or a
switch-over that changes behavior fails a test instead of a user.

Some of what is pinned may not be what anyone wants -- ``_unescaped`` decodes
one code point per ``%xx`` escape, for one. That is deliberate: a behavior change
belongs in its own change, test first, not in the move.

- :class:`~bigfix_relevance_analyzer.extract.SourceMap` and ``SourceSpan``
- ``extract._is_bes_xml``
- ``extract._ACTIONSCRIPT_MIMETYPES``
- ``extract._iter_substitution_spans``
- ``extract._iter_elements_expat`` (and the helpers that build its spans)
- ``batchability._unescaped``
- ``tokenizer.normalize_phrase`` (public since #290)
"""

from __future__ import annotations

import dataclasses
import logging
from pathlib import Path

import pytest

from bigfix_relevance_analyzer.batchability import _unescaped
from bigfix_relevance_analyzer.extract import (
    _ACTIONSCRIPT_MIMETYPES,
    SourceMap,
    SourceSpan,
    _ExtractionProblem,
    _is_bes_xml,
    _iter_elements_expat,
    _iter_substitution_spans,
    _raw_piece,
    _reference,
    _text_spans,
    extract_relevance_from_bes_xml,
)
from bigfix_relevance_analyzer.tokenizer import normalize_phrase

# --- SourceSpan / SourceMap -------------------------------------------------


def test_a_source_span_is_a_frozen_value() -> None:
    span = SourceSpan(0, 1, 5, 9, True)
    assert span == SourceSpan(start=0, end=1, raw_start=5, raw_end=9, atomic=True)
    assert hash(span) == hash(SourceSpan(0, 1, 5, 9, True))
    with pytest.raises(dataclasses.FrozenInstanceError):
        span.start = 1  # type: ignore[misc]


def test_a_source_map_is_a_frozen_value() -> None:
    source_map = SourceMap("a", (SourceSpan(0, 1, 0, 1, False),))
    assert source_map == SourceMap(text="a", spans=(SourceSpan(0, 1, 0, 1, False),))
    with pytest.raises(dataclasses.FrozenInstanceError):
        source_map.text = "b"  # type: ignore[misc]


# `a&lt;b`: a plain run, one reference, a plain run.
ENTITY_MAP = SourceMap(
    "a<b",
    (
        SourceSpan(0, 1, 0, 1, False),
        SourceSpan(1, 2, 1, 5, True),
        SourceSpan(2, 3, 5, 6, False),
    ),
)


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (0, 3, (0, 6)),
        (0, 1, (0, 1)),
        (1, 2, (1, 5)),
        (0, 2, (0, 5)),
        (2, 3, (5, 6)),
        (1, 3, (1, 6)),
        # empty, reversed, or out of the text: no range
        (0, 0, None),
        (3, 3, None),
        (2, 1, None),
        (-1, 2, None),
        (0, 4, None),
    ],
)
def test_raw_range_across_plain_and_atomic_runs(
    start: int, end: int, expected: tuple[int, int] | None
) -> None:
    assert ENTITY_MAP.raw_range(start, end) == expected


def test_raw_range_counts_utf8_bytes_inside_a_plain_run() -> None:
    source_map = SourceMap("\u00e9\u20acx", (SourceSpan(0, 3, 0, 6, False),))
    assert source_map.raw_range(0, 1) == (0, 2)
    assert source_map.raw_range(1, 2) == (2, 5)
    assert source_map.raw_range(1, 3) == (2, 6)
    assert source_map.raw_range(0, 3) == (0, 6)


def test_raw_range_keeps_a_crlf_line_ending_whole() -> None:
    # `a\r\nb`, the CRLF folded to one `\n` by the parser
    source_map = SourceMap(
        "a\nb",
        (
            SourceSpan(0, 1, 0, 1, False),
            SourceSpan(1, 2, 1, 3, True),
            SourceSpan(2, 3, 3, 4, False),
        ),
    )
    assert source_map.raw_range(1, 2) == (1, 3)
    assert source_map.raw_range(0, 3) == (0, 4)
    assert source_map.raw_range(2, 3) == (3, 4)


def test_raw_range_never_splits_an_atomic_run() -> None:
    source_map = SourceMap("ab", (SourceSpan(0, 2, 0, 9, True),))
    assert source_map.raw_range(0, 2) == (0, 9)
    assert source_map.raw_range(0, 1) is None
    assert source_map.raw_range(1, 2) is None


def test_raw_range_is_none_across_a_gap_in_the_file() -> None:
    """`cl<![CDATA[ient]]>`: no byte range holds exactly `client`."""
    source_map = SourceMap("ab", (SourceSpan(0, 1, 0, 1, False), SourceSpan(1, 2, 10, 11, False)))
    assert source_map.raw_range(0, 2) is None
    assert source_map.raw_range(0, 1) == (0, 1)
    assert source_map.raw_range(1, 2) == (10, 11)


def test_raw_range_is_none_when_no_span_covers_the_text() -> None:
    """Not a map any extractor builds -- spans cover the whole text -- but
    the answer for one that does not is ``None``, not an error."""
    assert SourceMap("ab", ()).raw_range(0, 2) is None


# --- _is_bes_xml -----------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("x.bes", True),
        ("x.BES", True),
        ("x.bes.xml", True),
        ("x.bes.mustache", True),
        ("x.fixlet.bes", True),
        ("dir/x.bes", True),
        ("x.xml", False),
        ("x.besrpt", False),
        ("x.ojo", False),
        ("x", False),
        # a dotfile has no suffix at all
        (".bes", False),
        # only the file's own name counts, not a directory's
        ("a.bes/x.txt", False),
    ],
)
def test_is_bes_xml(name: str, expected: bool) -> None:
    assert _is_bes_xml(Path(name)) is expected


# --- _ACTIONSCRIPT_MIMETYPES -----------------------------------------------


def test_actionscript_mimetypes_are_windows_shell_only() -> None:
    assert frozenset({"application/x-fixlet-windows-shell"}) == _ACTIONSCRIPT_MIMETYPES


def _actionscript_sites(start_tag: str) -> list[str]:
    data = f"<BES><Task>{start_tag}wait {{name of operating system}}</ActionScript></Task></BES>"
    return [site.text for site in extract_relevance_from_bes_xml(data)]


@pytest.mark.parametrize(
    "start_tag",
    [
        '<ActionScript MIMEType="application/x-Fixlet-Windows-Shell">',
        '<ActionScript MIMEType="APPLICATION/X-FIXLET-WINDOWS-SHELL">',
        "<ActionScript>",
    ],
)
def test_a_windows_shell_or_untyped_actionscript_is_read(start_tag: str) -> None:
    """The MIMEType is compared case-insensitively; no MIMEType at all reads
    as ActionScript too."""
    assert _actionscript_sites(start_tag) == ["name of operating system"]


@pytest.mark.parametrize(
    "mimetype", ["application/x-sh", "application/x-Fixlet-Windows-PowerShell", ""]
)
def test_any_other_actionscript_mimetype_is_skipped(mimetype: str) -> None:
    assert _actionscript_sites(f'<ActionScript MIMEType="{mimetype}">') == []


# --- _iter_substitution_spans ----------------------------------------------


def _spans(body: str) -> tuple[list[tuple[int, int, str, bool]], list[int]]:
    unterminated: list[int] = []
    return list(_iter_substitution_spans(body, unterminated)), unterminated


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("x {a} y {b}", [(1, 3, "a", False), (1, 9, "b", False)]),
        ("{a}{b}", [(1, 1, "a", False), (1, 4, "b", False)]),
        ("}{a}", [(1, 2, "a", False)]),
        # surrounding whitespace is stripped, and the offset moves past it
        ("{  a  }", [(1, 3, "a", False)]),
        # `{{` is a literal brace and opens nothing
        ("{{a}} {b}", [(1, 7, "b", False)]),
        # `}}` inside a substitution is a literal brace, not its end
        ("{a }} b}", [(1, 1, "a }} b", False)]),
        # a `}` inside a relevance string does not close it
        ('{"}" & x}', [(1, 1, '"}" & x', False)]),
        # an empty substitution yields nothing
        ("{ }", []),
        ("{}", []),
        # line numbers are 1-based, offsets are into the whole body
        ("x\n{a}", [(2, 3, "a", False)]),
        # offsets count code points, not UTF-8 bytes or UTF-16 units; a BOM
        # is one code point like any other
        ("\u00e9 {a}", [(1, 3, "a", False)]),
        ("\U0001f600{a}", [(1, 2, "a", False)]),
        ("\ufeff{a}", [(1, 2, "a", False)]),
    ],
)
def test_substitutions(body: str, expected: list[tuple[int, int, str, bool]]) -> None:
    assert _spans(body) == (expected, [])


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("if {c}", [(1, 4, "c", True)]),
        ("IF {c}", [(1, 4, "c", True)]),
        ("elseif{c}", [(1, 7, "c", True)]),
        ("continue if {c}", [(1, 13, "c", True)]),
        ("continue  if{c}", [(1, 13, "c", True)]),
        # not an `if` keyword, only a word ending in one
        ("endif{c}", [(1, 6, "c", False)]),
        # a parenthesized condition is not the `if {...}` form
        ("if(x){c}", [(1, 6, "c", False)]),
        # only the first substitution on the line follows the keyword
        ("if {c} {d}", [(1, 4, "c", True), (1, 8, "d", False)]),
    ],
)
def test_condition_substitutions(body: str, expected: list[tuple[int, int, str, bool]]) -> None:
    assert _spans(body) == (expected, [])


@pytest.mark.parametrize("body", ["// {a}", "  // {a}", "//{a}"])
def test_a_comment_line_has_no_substitutions(body: str) -> None:
    assert _spans(body) == ([], [])


def test_heredoc_content_is_read_but_never_as_a_comment_or_condition() -> None:
    body = "createfile until EOF\n{a}\n// {b}\nif {c}\nEOF\n{d}\nif {e}"
    assert _spans(body) == (
        [
            (2, 22, "a", False),
            # `//` is file content inside a heredoc, so this one is read
            (3, 29, "b", False),
            # and `if` is file content too: not a condition
            (4, 36, "c", False),
            (6, 44, "d", False),
            (7, 51, "e", True),
        ],
        [],
    )


def test_a_heredoc_terminator_may_be_padded_with_whitespace() -> None:
    """The terminator line is compared stripped: `  EOF  ` closes the
    heredoc, so the `if {c}` after it is a condition again."""
    assert _spans("createfile until EOF\n{a}\n  EOF  \nif {c}") == (
        [(2, 22, "a", False), (4, 37, "c", True)],
        [],
    )


def test_a_brace_at_the_very_end_of_a_line_is_literal() -> None:
    assert _spans("try {\nx") == ([], [])


@pytest.mark.parametrize(
    ("body", "lines"),
    [
        # anything after the `{`, even whitespace, makes it unterminated
        ("x { a", [1]),
        ("x { ", [1]),
        # substitution is line by line: a `}` on a later line closes nothing
        ("{a\nb}", [1]),
        # `}}` is a literal brace inside a substitution, so nothing closes it
        ("{a}}", [1]),
        # one report per line, and the rest of that line is not read
        ("{a\n{b\n{c}", [1, 2]),
        ("x {a {b}", []),
    ],
)
def test_unterminated_substitutions(body: str, lines: list[int]) -> None:
    assert _spans(body)[1] == lines


def test_an_unterminated_substitution_is_skipped_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="bigfix_relevance_analyzer.extract"):
        assert list(_iter_substitution_spans("x { a\n{b}")) == [(2, 7, "b", False)]
    assert "unterminated relevance substitution opened at line 1" in caplog.text


def test_a_crlf_body_keeps_its_carriage_returns() -> None:
    """Lines are split on `\\n` alone, so each line but the last keeps its
    `\\r`. BES XML never gets here with one (the XML parser folds line
    endings), but a raw CRLF body does: a `{` before the `\\r` is not the
    line's last character, so it counts as unterminated."""
    assert _spans("try {\r\nx") == ([], [1])
    assert _spans("{a}\r\n{b}\r") == ([(1, 1, "a", False), (2, 6, "b", False)], [])
    assert _spans("createfile until END\r\n{a}\r\nEND\r\n{b}") == (
        [(2, 23, "a", False), (4, 33, "b", False)],
        [],
    )


# --- _iter_elements_expat --------------------------------------------------


def _elements(data: bytes, *, mapped: bool = True) -> list[tuple[object, ...]]:
    return [
        (
            element.path,
            element.attrib,
            element.text,
            element.line,
            None if element.source is None else element.source.spans,
        )
        for element in _iter_elements_expat(data, mapped=mapped)
    ]


def test_elements_carry_path_attributes_text_body_line_and_spans() -> None:
    data = (
        b"<BES>\n<Fixlet><Relevance>true</Relevance>\n"
        b'<Relevance\n  x="1">\n a &lt; b</Relevance><Relevance/><Title>t</Title></Fixlet></BES>'
    )
    assert _elements(data) == [
        (("BES", "Fixlet", "Relevance"), {}, "true", 2, (SourceSpan(0, 4, 25, 29, False),)),
        (
            ("BES", "Fixlet", "Relevance"),
            {"x": "1"},
            "\n a < b",
            # the body's line, not the line the multi-line start tag opens on
            4,
            (
                SourceSpan(0, 1, 61, 62, False),
                SourceSpan(1, 4, 62, 65, False),
                SourceSpan(4, 5, 65, 69, True),
                SourceSpan(5, 7, 69, 71, False),
            ),
        ),
        # an empty element has no body, so it takes the tag's line
        (("BES", "Fixlet", "Relevance"), {}, "", 5, ()),
        # `<Title>` is not an element worth looking at, so is not yielded
    ]


def test_every_relevant_tag_is_yielded() -> None:
    data = (
        b'<BES><Property Name="p">x</Property><Description><![CDATA[<p>x</p>]]></Description>'
        b'<ActionScript MIMEType="application/x-sh">{a}</ActionScript>'
        b'<SuccessCriteria Option="CustomRelevance">s</SuccessCriteria>'
        b"<Relevance>r</Relevance></BES>"
    )
    assert [(path, attrib, text) for path, attrib, text, _line, _spans in _elements(data)] == [
        (("BES", "Property"), {"Name": "p"}, "x"),
        (("BES", "Description"), {}, "<p>x</p>"),
        # every MIMEType is yielded; skipping one is the caller's choice
        (("BES", "ActionScript"), {"MIMEType": "application/x-sh"}, "{a}"),
        (("BES", "SuccessCriteria"), {"Option": "CustomRelevance"}, "s"),
        (("BES", "Relevance"), {}, "r"),
    ]


def test_cdata_is_merged_into_the_text_with_a_span_per_piece() -> None:
    assert _elements(b"<BES><Relevance>a<![CDATA[<b>]]>c</Relevance></BES>") == [
        (
            ("BES", "Relevance"),
            {},
            "a<b>c",
            1,
            (
                SourceSpan(0, 1, 16, 17, False),
                SourceSpan(1, 4, 26, 29, False),
                SourceSpan(4, 5, 32, 33, False),
            ),
        )
    ]


def test_crlf_and_lone_cr_are_folded_to_atomic_newlines() -> None:
    assert _elements(b"<BES><Relevance>a\r\nb\rc</Relevance></BES>") == [
        (
            ("BES", "Relevance"),
            {},
            "a\nb\nc",
            1,
            (
                SourceSpan(0, 1, 16, 17, False),
                SourceSpan(1, 2, 17, 19, True),
                SourceSpan(2, 3, 19, 20, False),
                SourceSpan(3, 4, 20, 21, True),
                SourceSpan(4, 5, 21, 22, False),
            ),
        )
    ]


def test_utf8_and_character_references_map_to_their_bytes() -> None:
    assert _elements(b"<BES><Relevance>\xc3\xa9x</Relevance></BES>")[0][2:] == (
        "\u00e9x",
        1,
        (SourceSpan(0, 2, 16, 19, False),),
    )
    assert _elements(b"<BES><Relevance>&#233;</Relevance></BES>")[0][2:] == (
        "\u00e9",
        1,
        (SourceSpan(0, 1, 16, 22, True),),
    )


def test_a_utf8_bom_is_counted_in_the_raw_offsets() -> None:
    assert _elements(b"\xef\xbb\xbf<BES><Relevance>x</Relevance></BES>") == [
        (("BES", "Relevance"), {}, "x", 1, (SourceSpan(0, 1, 19, 20, False),))
    ]


def test_a_document_not_in_utf8_gets_text_but_no_map() -> None:
    data = '<?xml version="1.0" encoding="ISO-8859-1"?><BES><Relevance>\u00e9</Relevance></BES>'
    assert _elements(data.encode("latin-1")) == [(("BES", "Relevance"), {}, "\u00e9", 1, None)]


def test_unmapped_elements_have_no_source() -> None:
    assert _elements(b"<BES><Relevance>x</Relevance></BES>", mapped=False) == [
        (("BES", "Relevance"), {}, "x", 1, None)
    ]


def test_a_nested_relevant_element_takes_its_own_text_from_the_outer_one() -> None:
    """The inner element is yielded first (it closes first), and the outer
    one's text is only what is outside the inner one."""
    data = b"<BES><Relevance>a<Relevance>b</Relevance>c</Relevance></BES>"
    assert [(path, text) for path, _attrib, text, _line, _spans in _elements(data)] == [
        (("BES", "Relevance", "Relevance"), "b"),
        (("BES", "Relevance"), "ac"),
    ]


@pytest.mark.parametrize(
    ("data", "line", "message"),
    [
        (b"<BES><Relevance>x</Relevance>", 1, "no element found at column 30"),
        (
            b"<BES><Relevance>x</Relevance></BES><junk",
            1,
            "junk after document element at column 36",
        ),
        # the line is expat's, and the column counts characters, not bytes:
        # the two `\u00e9` are four bytes, and bytes would give column 28
        (
            "<BES>\n<Relevance>\u00e9\u00e9</Relevance><x".encode(),
            2,
            "unclosed token at column 26",
        ),
    ],
)
def test_a_document_that_does_not_parse_yields_nothing_and_says_why(
    data: bytes, line: int, message: str
) -> None:
    problems: list[_ExtractionProblem] = []
    assert list(_iter_elements_expat(data, problems=problems)) == []
    assert problems == [
        _ExtractionProblem(
            code="xml-parse-error",
            line=line,
            message=f"the BES XML does not parse ({message}), so nothing in this file was linted",
            context="BES XML",
        )
    ]


@pytest.mark.parametrize("data", [b"<BES><Relevance>x</Relevance>", b""])
def test_a_document_that_does_not_parse_only_logs_when_problems_are_not_asked_for(
    data: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="bigfix_relevance_analyzer.extract"):
        assert list(_iter_elements_expat(data)) == []
    assert "could not parse BES XML" in caplog.text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"&lt;", "<"),
        (b"&gt;", ">"),
        (b"&amp;", "&"),
        (b"&quot;", '"'),
        (b"&apos;", "'"),
        (b"&#60;", "<"),
        (b"&#x3C;", "<"),
        (b"&#X3c;", "<"),
        # not a reference XML defines, or not a number
        (b"&nbsp;", None),
        (b"&#xZZ;", None),
        (b"&#x;", None),
        (b"&#;", None),
        # past the last code point
        (b"&#99999999;", None),
        # chr() raises OverflowError for this on Python 3.11 and 3.12, and
        # ValueError from 3.13; the answer is None either way
        (b"&#x10000000000000000;", None),
    ],
)
def test_reference(raw: bytes, expected: str | None) -> None:
    assert _reference(raw) == expected


@pytest.mark.parametrize(
    ("data", "index", "text", "expected"),
    [
        (b"abc", 0, "ab", (2, False)),
        (b"\xc3\xa9", 0, "\u00e9", (2, False)),
        (b"\r\nx", 0, "\n", (2, True)),
        (b"\rx", 0, "\n", (1, True)),
        (b"&lt;", 0, "<", (4, True)),
        (b"&#233;", 0, "\u00e9", (6, True)),
        # a negative index: expat had no position for the piece
        (b"abc", -1, "a", None),
        # a reference to something else
        (b"&lt;", 0, ">", None),
        # an `&` with no `;` within reach
        (b"&ampx", 0, "<", None),
        (b"&" + b"x" * 20 + b";", 0, "<", None),
        # the `;` is looked for in the 12 bytes from the `&`: a 12-byte
        # reference maps, a 13-byte one -- valid XML -- does not
        (b"&#000000060;", 0, "<", (12, True)),
        (b"&#0000000060;", 0, "<", None),
        # bytes that are not the text at all
        (b"xyz", 0, "a", None),
    ],
)
def test_raw_piece(data: bytes, index: int, text: str, expected: tuple[int, bool] | None) -> None:
    assert _raw_piece(data, index, text) == expected


def test_text_spans_skip_empty_pieces() -> None:
    assert _text_spans(b"ab", [(0, ""), (0, "ab")]) == (SourceSpan(0, 2, 0, 2, False),)
    assert _text_spans(b"", []) == ()


def test_text_spans_are_none_if_any_piece_is_not_its_bytes() -> None:
    assert _text_spans(b"a&lt;b", [(0, "a"), (1, "<"), (5, "b")]) == (
        SourceSpan(0, 1, 0, 1, False),
        SourceSpan(1, 2, 1, 5, True),
        SourceSpan(2, 3, 5, 6, False),
    )
    assert _text_spans(b"a&lt;b", [(0, "a"), (1, ">"), (5, "b")]) is None


# --- batchability._unescaped -----------------------------------------------


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("a%22b", 'a"b'),
        ("%41%4a%4A", "AJJ"),
        ("%0a", "\n"),
        # a `%` not followed by two hex digits stays as written
        ("%2", "%2"),
        ("%zz", "%zz"),
        ("100%", "100%"),
        # `%%41`: the first `%` is literal, the second starts an escape
        ("%%41", "%A"),
        # one character per escape, by code point: UTF-8 sequences are not
        # decoded as UTF-8 (urllib.parse.unquote would give U+00E9 and U+2019)
        ("%C3%A9", "\u00c3\u00a9"),
        ("%e2%80%99", "\u00e2\u0080\u0099"),
        ("", ""),
    ],
)
def test_unescaped(content: str, expected: str) -> None:
    assert _unescaped(content) == expected


# --- tokenizer.normalize_phrase --------------------------------------------


@pytest.mark.parametrize(
    ("text", "lowered", "folded"),
    [
        ("  Name  Of\tX\n", "name of x", "name of x"),
        ("", "", ""),
        ("   ", "", ""),
        # `lower` and `casefold` differ only outside ASCII
        ("STRASSE \u00df", "strasse \u00df", "strasse ss"),
        ("\u0130", "i\u0307", "i\u0307"),
        # every Unicode whitespace run collapses, not only ASCII
        ("a\u00a0\u2003b", "a b", "a b"),
        # a BOM is not whitespace to str.split(), so it is kept
        ("\ufeffName  Of", "\ufeffname of", "\ufeffname of"),
    ],
)
def test_normalize_phrase(text: str, lowered: str, folded: str) -> None:
    assert normalize_phrase(text) == lowered
    assert normalize_phrase(text, fold=True) == folded

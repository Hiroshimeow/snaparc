import unicodedata

from src.gui.markdown_core import has_markdown_syntax, parse_markdown


def _one(document, kind):
    matches = document.of_kind(kind)
    assert len(matches) == 1, (kind, matches)
    return matches[0]


def test_parse_all_core_formats_with_exact_source_ranges():
    fence = chr(96) * 3
    source = (
        "# Heading\n"
        "Paragraph with **bold** and *italic* and " + chr(96) + "inline()" + chr(96) + " plus "
        "[safe](https://example.com/path?q=1).\n"
        "1. ordered\n"
        "- unordered\n"
        "> quoted\n"
        "---\n"
        "| Tên | Điểm |\n"
        "| --- | ---: |\n"
        "| á | 10 |\n"
        + fence + "python\n"
        "print('xin chào')\n"
        + fence
    )

    document = parse_markdown(source)

    heading = _one(document, "h1")
    assert heading.source(source) == "# Heading"
    assert heading.marker_ranges == ((0, 2),)
    assert _one(document, "bold").source(source) == "bold"
    assert _one(document, "italic").source(source) == "italic"
    assert _one(document, "inline_code").source(source) == "inline()"
    link = _one(document, "link")
    assert link.source(source) == "safe"
    assert link.value == "https://example.com/path?q=1"
    assert len(document.of_kind("ordered_list")) == 1
    assert len(document.of_kind("unordered_list")) == 1
    assert _one(document, "blockquote").source(source) == "> quoted"
    assert _one(document, "hr").source(source) == "---"

    table = _one(document, "table")
    assert table.source(source) == (
        "| Tên | Điểm |\n"
        "| --- | ---: |\n"
        "| á | 10 |"
    )
    table_value = table.value
    assert tuple(
        source[start:end]
        for start, end in table_value.cell_ranges[0]
    ) == ("Tên", "Điểm")
    assert tuple(
        source[start:end]
        for start, end in table_value.cell_ranges[1]
    ) == ("á", "10")
    code = _one(document, "code_block")
    assert code.source(source) == (
        fence + "python\n"
        "print('xin chào')\n"
        + fence
    )


def test_safe_links_only_are_emitted_as_link_spans():
    source = (
        "[http](http://example.com) "
        "[https](https://example.com) "
        "[mail](mailto:test@example.com) "
        "[js](javascript:alert(1)) "
        "[data](data:text/html,boom) "
        "[file](file:///c:/secret)"
    )

    document = parse_markdown(source)
    links = document.of_kind("link")

    assert [item.source(source) for item in links] == ["http", "https", "mail"]
    assert [item.value.split(":", 1)[0] for item in links] == ["http", "https", "mailto"]
    assert "javascript:" not in " ".join(item.value for item in links)
    assert "data:" not in " ".join(item.value for item in links)
    assert "file:" not in " ".join(item.value for item in links)


def test_literal_or_unmatched_asterisks_do_not_count_as_markdown():
    for source in ("*", "price * tax", "hello **", "** broken", "a * b * c"):
        assert has_markdown_syntax(source) is False
        assert parse_markdown(source).format_spans == ()


def test_incomplete_fence_is_one_safe_code_block_and_suppresses_inline_markup():
    fence = chr(96) * 3
    source = fence + "python\n**not bold**\n[no](javascript:boom)"

    document = parse_markdown(source)

    block = _one(document, "code_block")
    assert block.source(source) == source
    assert document.of_kind("bold") == ()
    assert document.of_kind("link") == ()


def test_incomplete_table_never_becomes_a_table_block():
    source = "| A | B |\n| row without separator | value |"

    document = parse_markdown(source)

    assert document.of_kind("table") == ()


def test_vietnamese_combining_text_is_preserved_without_codepoint_padding():
    decomposed = "a\u0301"
    precomposed = unicodedata.normalize("NFC", decomposed)
    source = (
        "| Tên | Điểm |\n"
        "| --- | ---: |\n"
        f"| {decomposed} | 10 |\n"
        f"| {precomposed} | 11 |"
    )

    document = parse_markdown(source)
    table = _one(document, "table")

    assert table.source(source) == source
    assert decomposed in table.source(source)
    assert precomposed in table.source(source)


def test_long_stream_like_input_remains_linear_and_preserves_last_incomplete_fence():
    fence = chr(96) * 3
    rows = "\n".join(f"- item {index} with **bold {index}**" for index in range(2500))
    source = rows + "\n" + fence + "\nunfinished * literal"

    document = parse_markdown(source)

    assert len(document.of_kind("unordered_list")) == 2500
    assert len(document.of_kind("bold")) == 2500
    assert document.of_kind("code_block")[-1].source(source).endswith("unfinished * literal")

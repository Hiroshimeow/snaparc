import tkinter as tk
from unittest import mock

import pytest

from src.gui import FloatingWindow as floating_module
from src.gui.FloatingWindow import FloatingWindow
from src.gui.markdown_core import parse_markdown


@pytest.fixture
def text_window():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk desktop unavailable: {exc}")
    root.geometry("420x220")
    text = tk.Text(root, wrap=tk.WORD)
    text.pack(fill=tk.BOTH, expand=True)
    root.update_idletasks()
    try:
        yield root, text
    finally:
        root.destroy()


def _window_for_text(root, text, theme_name="dark"):
    window = FloatingWindow.__new__(FloatingWindow)
    window.win = root
    window.textbox = text
    window.theme_name = theme_name
    window.theme = floating_module.FLOAT_UI_THEMES[theme_name]
    window._markdown_revision = 1
    window._markdown_tags = (
        "bold", "italic", "h1", "h2", "h3", "inline_code", "code_block",
        "blockquote", "list", "table", "hr", "link", "hidden",
    )
    window._setup_tags()
    return window


def test_apply_document_keeps_source_selection_and_scroll(text_window):
    root, text = text_window
    fence = chr(96) * 3
    source = "\n".join(
        [f"line {index}" for index in range(80)]
        + [
            "| Tên | Điểm |",
            "| --- | ---: |",
            "| á | 10 |",
            fence + "python",
            "print('xin chào')",
            fence,
            "**bold** [safe](https://example.com)",
        ]
        + [f"tail {index}" for index in range(80)]
    )
    text.insert("1.0", source)
    window = _window_for_text(root, text)

    selection_start = "20.2"
    selection_end = "24.4"
    text.tag_add("sel", selection_start, selection_end)
    text.yview_moveto(0.55)
    root.update_idletasks()
    before_view = text.yview()[0]

    document = parse_markdown(source)
    window._apply_markdown_document(1, source, document)
    root.update_idletasks()

    assert text.get("1.0", "end-1c") == source
    assert tuple(map(str, text.tag_ranges("sel"))) == (
        text.index(selection_start),
        text.index(selection_end),
    )
    assert abs(text.yview()[0] - before_view) < 0.03

    table = document.of_kind("table")[0]
    code = document.of_kind("code_block")[0]
    assert text.get(
        f"1.0 + {table.start} chars", f"1.0 + {table.end} chars"
    ) == table.source(source)
    assert text.get(
        f"1.0 + {code.start} chars", f"1.0 + {code.end} chars"
    ) == code.source(source)


def test_stale_revision_never_applies_after_newer_snapshot(text_window):
    root, text = text_window
    current = "new **bold** text"
    text.insert("1.0", current)
    window = _window_for_text(root, text)
    window._markdown_revision = 2

    stale = "old *italic* text"
    window._apply_markdown_document(1, stale, parse_markdown(stale))
    assert text.tag_ranges("italic") == ()

    window._apply_markdown_document(2, current, parse_markdown(current))
    bold_ranges = tuple(text.tag_ranges("bold"))
    assert bold_ranges
    assert text.get(bold_ranges[0], bold_ranges[1]) == "bold"


def test_parse_snapshot_invokes_python_parser_once_and_lone_star_does_not_parse(text_window):
    root, text = text_window
    window = _window_for_text(root, text)
    text.insert("1.0", "before **bold** after")
    window._markdown_revision = 3

    real_parser = floating_module.parse_markdown
    with mock.patch.object(
        floating_module, "parse_markdown", wraps=real_parser
    ) as parser:
        window._do_parse_markdown(3, "before **bold** after")
    assert parser.call_count == 1

    text.delete("1.0", "end")
    text.insert("1.0", "price * tax")
    window._markdown_revision = 4
    with mock.patch.object(
        floating_module, "parse_markdown", wraps=real_parser
    ) as parser:
        window._do_parse_markdown(4, "price * tax")
    assert parser.call_count == 1
    assert all(
        not text.tag_ranges(tag)
        for tag in ("bold", "italic", "h1", "inline_code", "code_block", "table")
    )


def test_table_uses_native_font_measurement_for_vietnamese_combining_marks(text_window):
    root, text = text_window
    source = (
        "| Tên | Điểm |\n"
        "| --- | ---: |\n"
        "| á | 10 |\n"
        "| á | 11 |"
    )
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    document = parse_markdown(source)
    window._apply_markdown_document(1, source, document)

    table_range = tuple(text.tag_ranges("table"))
    assert table_range
    table_font_name = text.tag_cget("table", "font")
    font = floating_module.tkfont.Font(root=root, font=table_font_name)
    assert abs(font.measure("a\u0301") - font.measure("a")) <= 1
    assert font.measure("| a\u0301 |") == font.measure("| á |")
    assert text.get(table_range[0], table_range[1]) == source


def test_table_overlay_aligns_native_columns_without_changing_source_indices(text_window):
    root, text = text_window
    source = (
        "| Tên | Điểm |\n"
        "| --- | ---: |\n"
        "| Á | 10 |\n"
        "| a\u0301 | 11 |\n"
        "| Thành phố Hồ Chí Minh | 100 |"
    )
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    document = parse_markdown(source)
    table = document.of_kind("table")[0]
    root.update()

    window._apply_markdown_document(1, source, document)
    root.update_idletasks()

    overlays = getattr(text, "_md_table_windows", [])
    assert len(overlays) == 1
    frame = overlays[0]
    data_cells = [
        child for child in frame.winfo_children()
        if getattr(child, "_md_table_cell", False)
    ]
    by_column = {}
    for cell in data_cells:
        by_column.setdefault(int(cell.grid_info()["column"]), []).append(cell)

    assert sorted(by_column) == [0, 1]
    assert all(len({cell.winfo_x() for cell in cells}) == 1 for cells in by_column.values())

    start = f"1.0 + {table.start} chars"
    end = f"1.0 + {table.end} chars"
    assert text.get(start, end) == source
    text.tag_add("sel", start, end)
    assert text.get("sel.first", "sel.last") == source
    assert text.index(end) == f"{source.count(chr(10)) + 1}.{len(source.rsplit(chr(10), 1)[-1])}"


def test_table_overlay_tracks_text_viewport_without_mutating_source(text_window):
    root, text = text_window
    table_source = (
        "| Tên | Điểm |\n"
        "| --- | ---: |\n"
        "| Thành phố Hồ Chí Minh | 100 |"
    )
    source = table_source + "\n" + "\n".join(f"tail {index}" for index in range(120))
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    root.update()

    window._apply_markdown_document(1, source, parse_markdown(source))
    root.update_idletasks()
    frame = text._md_table_windows[0]
    assert frame.winfo_ismapped()

    text.yview_moveto(1.0)
    root.update_idletasks()
    window._refresh_markdown_table_overlays()
    root.update_idletasks()
    assert not frame.winfo_ismapped()

    text.yview_moveto(0.0)
    root.update_idletasks()
    window._refresh_markdown_table_overlays()
    root.update_idletasks()
    assert frame.winfo_ismapped()
    assert text.get("1.0", "end-1c") == source


def test_table_overlay_created_offscreen_then_appears_when_scrolled_into_view(text_window):
    root, text = text_window
    source = (
        "| Tên | Điểm |\n"
        "| --- | ---: |\n"
        "| Thành phố Hồ Chí Minh | 100 |\n"
        + "\n".join(f"tail {index}" for index in range(120))
    )
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    root.update()
    text.yview_moveto(1.0)
    root.update_idletasks()

    window._apply_markdown_document(1, source, parse_markdown(source))
    root.update_idletasks()

    overlays = getattr(text, "_md_table_windows", [])
    assert len(overlays) == 1
    frame = overlays[0]
    assert not frame.winfo_ismapped()

    text.yview_moveto(0.0)
    root.update_idletasks()
    window._refresh_markdown_table_overlays()
    root.update_idletasks()
    assert frame.winfo_ismapped()
    assert text.get("1.0", "end-1c") == source


def test_theme_refresh_reconfigures_markdown_palette(text_window):
    root, text = text_window
    window = _window_for_text(root, text, "dark")
    dark_link = text.tag_cget("link", "foreground")
    dark_code_bg = text.tag_cget("code_block", "background")

    for name in (
        "header", "body", "scrollbar", "info_label", "file_label", "timer_label",
        "follow_status_label", "nav_counter_label", "resizer_left", "resizer_right",
        "close_btn", "record_btn", "pause_btn", "transcribe_btn", "follow_btn",
        "pin_btn", "nav_back_btn", "nav_next_btn", "context_menu",
    ):
        setattr(window, name, mock.MagicMock())
    window.refresh_audio_stt_state = mock.MagicMock()
    window.theme_name = "light"

    window._apply_theme()

    assert text.tag_cget("link", "foreground") != dark_link
    assert text.tag_cget("code_block", "background") != dark_code_bg


def test_only_safe_links_receive_link_tag(text_window):
    root, text = text_window
    source = (
        "[safe](https://example.com) "
        "[mail](mailto:test@example.com) "
        "[bad](javascript:alert(1)) "
        "[file](file:///c:/secret)"
    )
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    window._apply_markdown_document(1, source, parse_markdown(source))

    ranges = tuple(text.tag_ranges("link"))
    tagged = [
        text.get(ranges[index], ranges[index + 1])
        for index in range(0, len(ranges), 2)
    ]
    assert tagged == ["safe", "mail"]

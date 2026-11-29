import tkinter as tk
from unittest import mock

import pytest

from src.gui import FloatingWindow as floating_module
from src.gui.FloatingWindow import FloatingWindow
from src.gui.markdown_core import parse_markdown
from src.gui.mermaid_renderer import RenderCompletion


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
        try:
            root.destroy()
        except tk.TclError:
            pass


class FakeMermaidService:
    def __init__(self):
        self.submissions = []
        self.results = {}
        self.detached = []

    def submit(self, owner, source, theme, *, token=None):
        request_id = f"request-{len(self.submissions) + 1}"
        self.submissions.append((request_id, owner, source, theme, token))
        return request_id

    def complete(self, owner, completion):
        self.results.setdefault(owner, []).append(completion)

    def poll(self, owner):
        return self.results.pop(owner, [])

    def detach(self, owner):
        self.detached.append(owner)
        self.results.pop(owner, None)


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


def test_table_overlay_click_moves_text_caret_and_edit_to_clicked_source_cell(text_window):
    root, text = text_window
    source = (
        "| Tên | Điểm |\n"
        "| --- | ---: |\n"
        "| Á | 10 |\n"
        "| a\u0301 | 11 |\n"
        "| Thành phố Hồ Chí Minh | 100 |\n"
        "outside"
    )
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    root.update()
    window._apply_markdown_document(1, source, parse_markdown(source))
    root.update()

    target = next(
        child
        for child in text._md_table_windows[0].winfo_children()
        if getattr(child, "_md_table_cell", False) and child.cget("text") == "a\u0301"
    )
    text.mark_set("insert", "6.0")
    target.event_generate("<ButtonPress-1>", x=6, y=max(1, target.winfo_height() // 2))
    root.update()

    expected_offset = source.index("a\u0301")
    assert text.index("insert") == text.index(f"1.0 + {expected_offset} chars")

    text.insert("insert", "X")
    assert text.get("4.0", "4.end") == "| Xa\u0301 | 11 |"
    assert text.get("6.0", "6.end") == "outside"


def test_source_mutations_coalesce_to_one_latest_snapshot_parse(text_window):
    root, text = text_window
    text.insert("1.0", "start")
    window = _window_for_text(root, text)
    window._setup_markdown_mutation_tracking()
    root.update()

    real_parser = floating_module.parse_markdown
    with mock.patch.object(
        floating_module, "parse_markdown", wraps=real_parser
    ) as parser:
        text.insert("end", " **one**")
        root.update()
        text.insert("end", " **two**")
        root.update()

        root.after(120, root.quit)
        root.mainloop()

    assert parser.call_count == 1
    assert parser.call_args.args[0] == "start **one** **two**"
    assert bool(text.edit_modified()) is False


def test_table_overlay_rebuilds_automatically_after_source_edit(text_window):
    root, text = text_window
    source = (
        "| Ten | Diem |\n"
        "| --- | ---: |\n"
        "| A | 10 |\n"
        "| a\u0301 | 11 |\n"
        "| Thanh pho | 100 |\n"
        "outside"
    )
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    window._setup_markdown_mutation_tracking()
    root.update()
    window._apply_markdown_document(1, source, parse_markdown(source))
    root.update()

    old_frame = text._md_table_windows[0]
    early_cell = next(
        child
        for child in old_frame.winfo_children()
        if getattr(child, "_md_table_cell", False) and child.cget("text") == "a\u0301"
    )
    early_cell.event_generate(
        "<ButtonPress-1>",
        x=6,
        y=max(1, early_cell.winfo_height() // 2),
    )
    root.update()

    text.insert("insert", "X")
    root.update()
    assert not old_frame.winfo_exists(), "stale overlay must stop being interactive immediately"

    root.after(120, root.quit)
    root.mainloop()

    current = text.get("1.0", "end-1c")
    assert "| Xa\u0301 | 11 |" in current
    overlays = text._md_table_windows
    assert len(overlays) == 1
    new_frame = overlays[0]
    changed_cell = next(
        child
        for child in new_frame.winfo_children()
        if getattr(child, "_md_table_cell", False) and child.cget("text") == "Xa\u0301"
    )
    later_cell = next(
        child
        for child in new_frame.winfo_children()
        if getattr(child, "_md_table_cell", False) and child.cget("text") == "100"
    )

    assert changed_cell._md_source_range == (
        current.index("Xa\u0301"),
        current.index("Xa\u0301") + len("Xa\u0301"),
    )
    assert later_cell._md_source_range == (
        current.index("100"),
        current.index("100") + 3,
    )

    later_cell.event_generate(
        "<ButtonPress-1>",
        x=6,
        y=max(1, later_cell.winfo_height() // 2),
    )
    root.update()
    assert text.index("insert") == text.index(
        f"1.0 + {current.index('100')} chars"
    )

    changed_cell.event_generate(
        "<ButtonPress-1>",
        x=6,
        y=max(1, changed_cell.winfo_height() // 2),
    )
    root.update()
    end_root_x = later_cell.winfo_rootx() + max(1, later_cell.winfo_width() - 6)
    end_root_y = later_cell.winfo_rooty() + max(1, later_cell.winfo_height() // 2)
    changed_cell.event_generate(
        "<B1-Motion>",
        x=max(1, end_root_x - changed_cell.winfo_rootx()),
        y=max(1, end_root_y - changed_cell.winfo_rooty()),
    )
    root.update()
    changed_cell.event_generate(
        "<ButtonRelease-1>",
        x=max(1, end_root_x - changed_cell.winfo_rootx()),
        y=max(1, end_root_y - changed_cell.winfo_rooty()),
    )
    root.update()

    expected_start = current.index("Xa\u0301")
    expected_end = current.index("100") + 3
    assert text.index("sel.first") == text.index(
        f"1.0 + {expected_start} chars"
    )
    assert text.index("sel.last") == text.index(
        f"1.0 + {expected_end} chars"
    )
    assert text.get("sel.first", "sel.last") == current[expected_start:expected_end]


def test_table_drag_hit_test_uses_own_overlay_not_global_desktop_window(text_window):
    root, text = text_window
    source = (
        "| A | B |\n"
        "| --- | ---: |\n"
        "| one | two |"
    )
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    root.update()
    window._apply_markdown_document(1, source, parse_markdown(source))
    root.update()

    frame = text._md_table_windows[0]
    target = next(
        child
        for child in frame.winfo_children()
        if getattr(child, "_md_table_cell", False) and child.cget("text") == "two"
    )
    root_x = target.winfo_rootx() + max(1, target.winfo_width() // 2)
    root_y = target.winfo_rooty() + max(1, target.winfo_height() // 2)

    with mock.patch.object(window.win, "winfo_containing", return_value=None):
        resolved = window._markdown_table_cell_from_root(root_x, root_y)

    assert resolved is target


def test_table_overlay_drag_selects_exact_markdown_source_across_cells(text_window):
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
    root.update()
    window._apply_markdown_document(1, source, parse_markdown(source))
    root.update()

    frame = text._md_table_windows[0]
    start_cell = next(
        child
        for child in frame.winfo_children()
        if getattr(child, "_md_table_cell", False) and child.cget("text") == "Á"
    )
    end_cell = next(
        child
        for child in frame.winfo_children()
        if getattr(child, "_md_table_cell", False) and child.cget("text") == "11"
    )
    start_cell.event_generate(
        "<ButtonPress-1>",
        x=6,
        y=max(1, start_cell.winfo_height() // 2),
    )
    root.update()

    end_root_x = end_cell.winfo_rootx() + max(1, end_cell.winfo_width() - 6)
    end_root_y = end_cell.winfo_rooty() + max(1, end_cell.winfo_height() // 2)
    start_cell.event_generate(
        "<B1-Motion>",
        x=max(1, end_root_x - start_cell.winfo_rootx()),
        y=max(1, end_root_y - start_cell.winfo_rooty()),
        rootx=end_root_x,
        rooty=end_root_y,
    )
    root.update()
    start_cell.event_generate(
        "<ButtonRelease-1>",
        x=max(1, end_root_x - start_cell.winfo_rootx()),
        y=max(1, end_root_y - start_cell.winfo_rooty()),
        rootx=end_root_x,
        rooty=end_root_y,
    )
    root.update()

    expected_start = source.index("Á")
    expected_end = source.index("11") + len("11")
    assert text.index("sel.first") == text.index(f"1.0 + {expected_start} chars")
    assert text.index("sel.last") == text.index(f"1.0 + {expected_end} chars")
    assert text.get("sel.first", "sel.last") == source[expected_start:expected_end]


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


def test_table_overlay_theme_refresh_recolors_every_cell_and_separator_both_ways(text_window):
    root, text = text_window
    source = (
        "| Tên | Điểm |\n"
        "| --- | ---: |\n"
        "| Á | 10 |\n"
        "| a\u0301 | 11 |"
    )
    text.insert("1.0", source)
    window = _window_for_text(root, text, "dark")
    root.update()
    window._apply_markdown_document(1, source, parse_markdown(source))
    root.update()

    frame = text._md_table_windows[0]
    labels = [
        child for child in frame.winfo_children()
        if getattr(child, "_md_table_cell", False)
    ]
    separators = [
        child for child in frame.winfo_children()
        if isinstance(child, tk.Frame) and not getattr(child, "_md_table_cell", False)
    ]
    assert labels and len(separators) == 1

    dark = floating_module.FLOAT_UI_THEMES["dark"]
    assert {label.cget("bg") for label in labels} == {"#202020"}
    assert {label.cget("fg") for label in labels} == {dark["text_fg"]}
    assert separators[0].cget("bg") == dark["text_fg"]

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
    root.update_idletasks()

    light = floating_module.FLOAT_UI_THEMES["light"]
    assert {label.cget("bg") for label in labels} == {"#F6F6F6"}
    assert {label.cget("fg") for label in labels} == {light["text_fg"]}
    assert frame.cget("bg") == "#F6F6F6"
    assert separators[0].cget("bg") == light["text_fg"]

    window.theme_name = "dark"
    window._apply_theme()
    root.update_idletasks()

    assert {label.cget("bg") for label in labels} == {"#202020"}
    assert {label.cget("fg") for label in labels} == {dark["text_fg"]}
    assert frame.cget("bg") == "#202020"
    assert separators[0].cget("bg") == dark["text_fg"]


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


def test_mermaid_fence_submits_async_and_preserves_exact_source(text_window):
    root, text = text_window
    fence = chr(96) * 3
    source = fence + "Mermaid\nflowchart TD\nA-->B\n" + fence
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    service = FakeMermaidService()
    window._mermaid_service = service
    window._mermaid_owner = "window-1"
    root.update()

    document = parse_markdown(source)
    window._apply_markdown_document(1, source, document)
    root.update()

    assert text.get("1.0", "end-1c") == source
    assert len(service.submissions) == 1
    request_id, owner, diagram, theme, token = service.submissions[0]
    assert request_id == "request-1"
    assert owner == "window-1"
    assert diagram == "flowchart TD\nA-->B"
    assert theme == "dark"
    assert token["revision"] == 1
    assert token["source"] == diagram
    assert token["theme"] == "dark"
    assert len(text._md_mermaid_windows) == 1


def test_mermaid_success_applies_png_only_for_matching_revision(text_window):
    import base64

    root, text = text_window
    fence = chr(96) * 3
    source = fence + "mermaid\nflowchart TD\nA-->B\n" + fence
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    service = FakeMermaidService()
    window._mermaid_service = service
    window._mermaid_owner = "window-1"
    root.update()
    window._apply_markdown_document(1, source, parse_markdown(source))
    root.update()

    request_id, owner, _diagram, _theme, token = service.submissions[0]
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    service.complete(
        owner,
        RenderCompletion(
            request_id=request_id,
            owner=owner,
            token=token,
            ok=True,
            png=png,
            width=1,
            height=1,
        ),
    )
    window._poll_mermaid_results()
    root.update_idletasks()

    frame = text._md_mermaid_windows[0]
    assert getattr(frame, "_mermaid_preview_visible", False) is True
    assert getattr(frame, "_mermaid_photo", None) is not None
    assert text.get("1.0", "end-1c") == source

    stale_token = dict(token)
    stale_token["revision"] = 0
    service.complete(
        owner,
        RenderCompletion(
            request_id="stale",
            owner=owner,
            token=stale_token,
            ok=True,
            png=png,
            width=1,
            height=1,
        ),
    )
    old_photo = frame._mermaid_photo
    window._poll_mermaid_results()
    assert frame._mermaid_photo is old_photo


def test_mermaid_result_with_wrong_renderer_version_is_ignored(text_window):
    import base64

    root, text = text_window
    fence = chr(96) * 3
    source = fence + "mermaid\nflowchart TD\nA-->B\n" + fence
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    service = FakeMermaidService()
    window._mermaid_service = service
    window._mermaid_owner = "window-1"
    root.update()
    window._apply_markdown_document(1, source, parse_markdown(source))
    root.update()

    request_id, owner, _diagram, _theme, token = service.submissions[0]
    wrong = dict(token)
    wrong["renderer_version"] = "0.0.0"
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    service.complete(
        owner,
        RenderCompletion(
            request_id=request_id,
            owner=owner,
            token=wrong,
            ok=True,
            png=png,
            width=1,
            height=1,
        ),
    )

    window._poll_mermaid_results()
    frame = text._md_mermaid_windows[0]
    assert getattr(frame, "_mermaid_preview_visible", False) is False
    assert getattr(frame, "_mermaid_photo", None) is None


def test_mermaid_error_keeps_source_visible_and_offers_retry(text_window):
    root, text = text_window
    fence = chr(96) * 3
    source = fence + "mermaid\nthis is not valid mermaid\n" + fence
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    service = FakeMermaidService()
    window._mermaid_service = service
    window._mermaid_owner = "window-1"
    root.update()
    window._apply_markdown_document(1, source, parse_markdown(source))
    root.update()

    request_id, owner, _diagram, _theme, token = service.submissions[0]
    service.complete(
        owner,
        RenderCompletion(
            request_id=request_id,
            owner=owner,
            token=token,
            ok=False,
            error="parse error",
        ),
    )
    window._poll_mermaid_results()
    root.update_idletasks()

    frame = text._md_mermaid_windows[0]
    assert getattr(frame, "_mermaid_preview_visible", False) is False
    assert "parse error" in getattr(frame, "_mermaid_error_text", "")
    buttons = [
        child.cget("text")
        for child in frame.winfo_children()
        if isinstance(child, tk.Button)
    ]
    assert "Retry Preview" in buttons
    assert text.get("1.0", "end-1c") == source


def test_mermaid_window_destroy_detaches_owner_and_cancels_poll(text_window):
    root, text = text_window
    fence = chr(96) * 3
    source = fence + "mermaid\nflowchart TD\nA-->B\n" + fence
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    service = FakeMermaidService()
    window._mermaid_service = service
    window._mermaid_owner = "window-destroy"
    root.update()
    window._apply_markdown_document(1, source, parse_markdown(source))
    root.update()
    assert getattr(window, "_mermaid_poll_job", None) is not None

    root.destroy()

    assert service.detached == ["window-destroy"]
    assert getattr(window, "_mermaid_poll_job", None) is None


def test_mermaid_detach_drops_owner_without_stopping_shared_service(text_window):
    root, text = text_window
    window = _window_for_text(root, text)
    service = FakeMermaidService()
    window._mermaid_service = service
    window._mermaid_owner = "window-1"

    window._detach_mermaid_renderer()

    assert service.detached == ["window-1"]


def test_mermaid_incomplete_fence_keeps_source_and_does_not_submit(text_window):
    root, text = text_window
    fence = chr(96) * 3
    source = fence + "mermaid\nflowchart TD\nA-->B"
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    service = FakeMermaidService()
    window._mermaid_service = service
    window._mermaid_owner = "window-1"
    root.update()

    window._apply_markdown_document(1, source, parse_markdown(source))
    root.update_idletasks()

    assert service.submissions == []
    assert text.get("1.0", "end-1c") == source
    frame = text._md_mermaid_windows[0]
    assert "Incomplete Mermaid fence" in getattr(frame, "_mermaid_error_text", "")


def test_mermaid_edit_drops_late_result_before_reparse(text_window):
    import base64

    root, text = text_window
    fence = chr(96) * 3
    source = fence + "mermaid\nflowchart TD\nA-->B\n" + fence
    text.insert("1.0", source)
    window = _window_for_text(root, text)
    window._setup_markdown_mutation_tracking()
    service = FakeMermaidService()
    window._mermaid_service = service
    window._mermaid_owner = "window-1"
    root.update()
    window._apply_markdown_document(1, source, parse_markdown(source))
    root.update()

    request_id, owner, _diagram, _theme, token = service.submissions[0]
    text.insert("end", "\nchanged")
    root.update()
    assert text._md_mermaid_windows == []

    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    service.complete(
        owner,
        RenderCompletion(
            request_id=request_id,
            owner=owner,
            token=token,
            ok=True,
            png=png,
            width=1,
            height=1,
        ),
    )
    window._poll_mermaid_results()
    assert text._md_mermaid_windows == []

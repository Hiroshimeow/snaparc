from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable
from urllib.parse import urlsplit


_SAFE_LINK_SCHEMES = frozenset({"http", "https", "mailto"})
_HEADING_RE = re.compile(r"^(#{1,3})[ \t]+\S")
_ORDERED_RE = re.compile(r"^[ \t]*\d+\.[ \t]+\S")
_UNORDERED_RE = re.compile(r"^[ \t]*[-+*][ \t]+\S")
_HR_RE = re.compile(r"^[ \t]*(?:-{3,}|\*{3,}|_{3,})[ \t]*$")
_FENCE_RE = re.compile(r"^[ \t]*\x60\x60\x60([^\r\n\x60]*)[ \t]*$")
_TABLE_SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")
_LINK_RE = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
_INLINE_CODE_RE = re.compile(r"(?<!\x60)\x60([^\x60\n]+)\x60(?!\x60)")
_BOLD_RE = re.compile(r"(?<!\*)\*\*(?=\S)(.+?\S)\*\*(?!\*)")
_ITALIC_RE = re.compile(r"(?<!\*)\*(?=\S)([^*\n]*?\S)\*(?!\*)")


@dataclass(frozen=True)
class MarkdownSpan:
    kind: str
    start: int
    end: int
    value: object | None = None
    marker_ranges: tuple[tuple[int, int], ...] = ()

    def source(self, text: str) -> str:
        return text[self.start:self.end]


@dataclass(frozen=True)
class MarkdownDocument:
    text: str
    format_spans: tuple[MarkdownSpan, ...]

    def of_kind(self, kind: str) -> tuple[MarkdownSpan, ...]:
        return tuple(span for span in self.format_spans if span.kind == kind)

    @property
    def has_formatting(self) -> bool:
        return bool(self.format_spans)


@dataclass(frozen=True)
class MarkdownTable:
    rows: tuple[tuple[str, ...], ...]
    alignments: tuple[str, ...]
    cell_ranges: tuple[tuple[tuple[int, int], ...], ...]


@dataclass(frozen=True)
class _Line:
    start: int
    content_end: int
    end: int
    text: str


def _lines(text: str) -> list[_Line]:
    result: list[_Line] = []
    offset = 0
    for raw in text.splitlines(keepends=True):
        content = raw.rstrip("\r\n")
        content_end = offset + len(content)
        result.append(_Line(offset, content_end, offset + len(raw), content))
        offset += len(raw)
    if offset < len(text) or not result:
        tail = text[offset:]
        result.append(_Line(offset, len(text), len(text), tail))
    return result


def _overlaps(start: int, end: int, ranges: Iterable[tuple[int, int]]) -> bool:
    return any(start < protected_end and end > protected_start
               for protected_start, protected_end in ranges)


def _table_cells_with_ranges(
    line: str,
    base_offset: int = 0,
) -> list[tuple[str, tuple[int, int]]] | None:
    left = len(line) - len(line.lstrip())
    right = len(line.rstrip())
    if left >= right or "|" not in line[left:right]:
        return None
    if line[left] == "|":
        left += 1
    if right > left and line[right - 1] == "|":
        right -= 1

    cells: list[tuple[str, tuple[int, int]]] = []
    segment_start = left
    for index in range(left, right + 1):
        if index != right and line[index] != "|":
            continue
        segment_end = index
        content_start = segment_start
        while content_start < segment_end and line[content_start].isspace():
            content_start += 1
        content_end = segment_end
        while content_end > content_start and line[content_end - 1].isspace():
            content_end -= 1
        cells.append((
            line[content_start:content_end],
            (base_offset + content_start, base_offset + content_end),
        ))
        segment_start = index + 1
    return cells if len(cells) >= 2 else None


def _table_cells(line: str) -> list[str] | None:
    cells = _table_cells_with_ranges(line)
    return [text for text, _source_range in cells] if cells else None


def _is_table_separator(line: str) -> bool:
    cells = _table_cells(line)
    return bool(cells and all(_TABLE_SEPARATOR_CELL_RE.fullmatch(cell) for cell in cells))


def _is_safe_link(target: str) -> bool:
    try:
        parts = urlsplit(target)
    except ValueError:
        return False
    return parts.scheme.casefold() in _SAFE_LINK_SCHEMES


def parse_markdown(text: str) -> MarkdownDocument:
    text = text or ""
    lines = _lines(text)
    spans: list[MarkdownSpan] = []
    protected: list[tuple[int, int]] = []

    index = 0
    while index < len(lines):
        line = lines[index]
        opening = _FENCE_RE.fullmatch(line.text)
        if not opening:
            index += 1
            continue
        close_index = index + 1
        while close_index < len(lines):
            if _FENCE_RE.fullmatch(lines[close_index].text):
                break
            close_index += 1
        if close_index < len(lines):
            end = lines[close_index].content_end
            close_line = lines[close_index]
            marker_ranges = (
                (line.start, line.content_end),
                (close_line.start, close_line.content_end),
            )
            next_index = close_index + 1
        else:
            end = len(text)
            marker_ranges = ((line.start, line.content_end),)
            next_index = len(lines)
        spans.append(MarkdownSpan(
            "code_block",
            line.start,
            end,
            value=opening.group(1).strip() or None,
            marker_ranges=marker_ranges,
        ))
        protected.append((line.start, end))
        index = next_index

    index = 0
    while index + 1 < len(lines):
        first, second = lines[index], lines[index + 1]
        if (_overlaps(first.start, first.content_end, protected)
                or _overlaps(second.start, second.content_end, protected)):
            index += 1
            continue
        if _table_cells(first.text) is None or not _is_table_separator(second.text):
            index += 1
            continue
        end_index = index + 2
        while end_index < len(lines):
            row = lines[end_index]
            if _overlaps(row.start, row.content_end, protected):
                break
            if _table_cells(row.text) is None:
                break
            end_index += 1
        last = lines[end_index - 1]
        separator_cells = _table_cells(second.text) or []
        alignments = []
        for cell in separator_cells:
            left = cell.startswith(":")
            right = cell.endswith(":")
            alignments.append("center" if left and right else "right" if right else "left")
        table_lines = [first, *(lines[row_index] for row_index in range(index + 2, end_index))]
        table_rows = []
        table_ranges = []
        for table_line in table_lines:
            cells_with_ranges = _table_cells_with_ranges(table_line.text, table_line.start) or []
            table_rows.append([cell for cell, _source_range in cells_with_ranges])
            table_ranges.append([source_range for _cell, source_range in cells_with_ranges])
        width = max([len(alignments), *(len(row) for row in table_rows)], default=0)
        normalized_rows = tuple(
            tuple([*row, *([""] * (width - len(row)))])
            for row in table_rows
        )
        normalized_ranges = tuple(
            tuple([*row, *([(table_line.content_end, table_line.content_end)]
                           * (width - len(row)))])
            for row, table_line in zip(table_ranges, table_lines)
        )
        normalized_alignments = tuple([
            *alignments,
            *(["left"] * (width - len(alignments))),
        ])
        spans.append(MarkdownSpan(
            "table",
            first.start,
            last.content_end,
            value=MarkdownTable(
                normalized_rows,
                normalized_alignments,
                normalized_ranges,
            ),
        ))
        protected.append((first.start, last.content_end))
        index = end_index

    for line in lines:
        if not line.text or _overlaps(line.start, line.content_end, protected):
            continue
        heading = _HEADING_RE.match(line.text)
        if heading:
            marker_end = line.start + len(heading.group(1)) + 1
            spans.append(MarkdownSpan(
                f"h{len(heading.group(1))}",
                line.start,
                line.content_end,
                marker_ranges=((line.start, marker_end),),
            ))
            continue
        if _ORDERED_RE.match(line.text):
            spans.append(MarkdownSpan("ordered_list", line.start, line.content_end))
            continue
        if _UNORDERED_RE.match(line.text):
            spans.append(MarkdownSpan("unordered_list", line.start, line.content_end))
            continue
        if line.text.lstrip().startswith(">"):
            spans.append(MarkdownSpan("blockquote", line.start, line.content_end))
            continue
        if _HR_RE.fullmatch(line.text):
            spans.append(MarkdownSpan("hr", line.start, line.content_end))

    inline_protected = tuple(protected)

    for match in _INLINE_CODE_RE.finditer(text):
        if not _overlaps(match.start(), match.end(), inline_protected):
            spans.append(MarkdownSpan(
                "inline_code",
                match.start(1),
                match.end(1),
                marker_ranges=((match.start(), match.start(1)),
                               (match.end(1), match.end())),
            ))

    for match in _BOLD_RE.finditer(text):
        if not _overlaps(match.start(), match.end(), inline_protected):
            spans.append(MarkdownSpan(
                "bold",
                match.start(1),
                match.end(1),
                marker_ranges=((match.start(), match.start(1)),
                               (match.end(1), match.end())),
            ))

    bold_source_ranges = tuple(
        (span.start - 2, span.end + 2)
        for span in spans if span.kind == "bold"
    )
    for match in _ITALIC_RE.finditer(text):
        if (_overlaps(match.start(), match.end(), inline_protected)
                or _overlaps(match.start(), match.end(), bold_source_ranges)):
            continue
        spans.append(MarkdownSpan(
            "italic",
            match.start(1),
            match.end(1),
            marker_ranges=((match.start(), match.start(1)),
                           (match.end(1), match.end())),
        ))

    for match in _LINK_RE.finditer(text):
        if _overlaps(match.start(), match.end(), inline_protected):
            continue
        target = match.group(2)
        if not _is_safe_link(target):
            continue
        spans.append(MarkdownSpan(
            "link",
            match.start(1),
            match.end(1),
            value=target,
            marker_ranges=((match.start(), match.start(1)),
                           (match.end(1), match.end())),
        ))

    spans.sort(key=lambda span: (span.start, span.end, span.kind))
    return MarkdownDocument(text=text, format_spans=tuple(spans))


def has_markdown_syntax(text: str) -> bool:
    return parse_markdown(text).has_formatting

"""Delimited-text (CSV/TSV) recognition and header extraction."""

from __future__ import annotations

import csv
import re
from collections import Counter
from collections.abc import Iterator
from itertools import islice

from datamining_skill.domain.models import DataFormat, StructureAnalysis, StructureInfo, TextLine

_MAX_SAMPLE_RECORDS = 200
_MIN_CONSISTENCY = 0.9
_HEADERLESS_FACTOR = 0.8
_SINGLE_ROW_FACTOR = 0.5
_MAX_COLUMN_NAME_CHARS = 64
# csv refuses fields over 128 KiB by default. The limit is a setting of the whole process, shared by
# every thread, so it is only ever raised (never put back, which would undo another thread's raise)
# and to one value that both the profiler and the quality scan are content with.
_FIELD_SIZE_LIMIT = 4 * 1024 * 1024
_SEPARATOR_LINE = re.compile(r"sep=([,;\t|])", re.IGNORECASE)


def separator_hint(line: str) -> str | None:
    """The delimiter named by the ``sep=;`` line that Excel reads and writes, or None.

    The whole line has to match; it is not stripped, because a tab can be the delimiter.
    """
    match = _SEPARATOR_LINE.fullmatch(line)
    return None if match is None else match.group(1)


def _looks_like_column_name(cell: str) -> bool:
    """Short, not starting with a digit and without an ``@``.

    That rules out numbers, dates, free-text fragments and e-mail addresses: a first row such as
    ``ada@example.com,Ada`` is data (a list without a header), and taking it for a header would
    drop its address from the result.
    """
    name = cell.strip()
    return 0 < len(name) <= _MAX_COLUMN_NAME_CHARS and not name[0].isdigit() and "@" not in name


class CsvHandler:
    """Recognises delimited tables by field-count consistency.

    Sampled lines are tokenised with ``csv`` per candidate delimiter, and the delimiter whose
    rows most consistently give the same field count (at least two) wins, so single-column
    files are rejected. The first row is a header if its cells are unique, short and do not
    start with a digit. A leading ``sep=`` line names the delimiter and belongs to neither the
    header nor the records.
    """

    data_format = DataFormat.CSV
    extensions = frozenset({".csv", ".tsv"})

    def __init__(
        self, max_fields: int = 1_024, delimiters: tuple[str, ...] = (",", ";", "\t", "|")
    ) -> None:
        self._max_fields = max_fields
        self._delimiters = delimiters

    def analyze(self, lines: Iterator[TextLine], max_records: int) -> StructureAnalysis | None:
        # bounded by the head-sample byte budget, never by file size; a line cut at the size cap
        # has lost its trailing fields, so it says nothing about the column count
        head = list(islice(lines, min(max_records, _MAX_SAMPLE_RECORDS)))
        delimiters = self._delimiters
        preamble_bytes = 0
        declared = separator_hint(head[0].text) if head else None
        if declared in delimiters:
            preamble_bytes = head.pop(0).byte_length
            delimiters = (declared,)
        sample = [line for line in head if not line.truncated]
        if not sample:
            return None

        best_candidate: tuple[float, int, str, list[tuple[list[str], int]]] | None = None
        multiline_by_delimiter: dict[str, bool] = {}
        for delimiter in delimiters:
            tokenized = self._tokenize(sample, delimiter)
            if tokenized is None or not tokenized[0]:
                continue
            rows, multiline_by_delimiter[delimiter] = tokenized
            widths = Counter(len(row) for row, _ in rows)
            width, frequency = widths.most_common(1)[0]
            if width < 2 or width > self._max_fields:
                continue
            consistency = frequency / len(rows)
            if consistency < _MIN_CONSISTENCY:
                continue
            candidate = (consistency, width, delimiter, rows)
            if best_candidate is None or candidate[:2] > best_candidate[:2]:
                best_candidate = candidate
        if best_candidate is None:
            return None

        consistency, width, delimiter, rows = best_candidate
        header_row, header_end = rows[0]
        has_header = (
            len({cell.strip() for cell in header_row}) == len(header_row)
            and all(_looks_like_column_name(cell) for cell in header_row)
        )
        if has_header:
            fields = tuple(cell.strip() for cell in header_row)
            header_bytes = preamble_bytes + header_end
            data_rows = len(rows) - 1
        else:
            fields = tuple(f"column_{index}" for index in range(1, width + 1))
            header_bytes = preamble_bytes
            data_rows = len(rows)

        # penalise weak evidence: tiny samples, and headerless tables (imitated by free text with commas)
        confidence = consistency
        if preamble_bytes:
            pass  # the file says itself that it is a table
        elif len(rows) < 2:
            confidence *= _SINGLE_ROW_FACTOR  # one line proves no table: a JSON array has commas too
        elif len(rows) < 3:
            confidence *= 0.8
        if not has_header:
            confidence *= _HEADERLESS_FACTOR
        return StructureAnalysis(
            confidence=confidence,
            structure=StructureInfo(
                fields=fields,
                sampled_records=data_rows,
                delimiter=delimiter,
                has_header=has_header,
                multiline_records=multiline_by_delimiter[delimiter],
            ),
            header_bytes=header_bytes,
        )

    @staticmethod
    def _tokenize(
        sample: list[TextLine], delimiter: str
    ) -> tuple[list[tuple[list[str], int]], bool] | None:
        """Parse the sample into non-blank rows, each with its end byte offset.

        Also reports whether any row spanned several lines (a quoted field with a line break).
        """
        consumed = 0
        fed = 0

        def feed() -> Iterator[str]:
            nonlocal consumed, fed
            for line in sample:
                consumed += line.byte_length
                fed += 1
                yield line.text

        rows: list[tuple[list[str], int]] = []
        multiline = False
        previous_fed = 0
        if csv.field_size_limit() < _FIELD_SIZE_LIMIT:
            csv.field_size_limit(_FIELD_SIZE_LIMIT)
        try:
            for row in csv.reader(feed(), delimiter=delimiter):
                if fed - previous_fed > 1:
                    multiline = True
                previous_fed = fed
                if row:
                    rows.append((row, consumed))
        except csv.Error:
            return None
        return rows, multiline

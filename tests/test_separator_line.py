"""Excel's ``sep=;`` first line names the delimiter; it is neither a header row nor a record."""

from __future__ import annotations

from pathlib import Path

import pytest

from datamining_skill import DataFormat, DataProfiler, check_quality, run_mining
from tests.conftest import WriteFile

HEADER = "name;email;city"


def table(rows: int, separator: str = ";", newline: str = "\r\n") -> str:
    lines = [f"sep={separator}", HEADER.replace(";", separator)]
    lines += [separator.join((f"Person {n}", f"p{n}@ornek.com", "Izmir")) for n in range(rows)]
    return "".join(line + newline for line in lines)


@pytest.mark.parametrize("separator", [";", ",", "\t", "|"])
@pytest.mark.parametrize("rows", [1, 3, 40])
def test_the_header_row_after_a_separator_line_is_found(
    separator: str, rows: int, profiler: DataProfiler, write_file: WriteFile
) -> None:
    profile = profiler.profile(write_file("export.csv", table(rows, separator)))

    assert profile.data_format is DataFormat.CSV
    assert profile.structure.delimiter == separator
    assert profile.structure.has_header is True
    assert profile.structure.fields == ("name", "email", "city")
    assert profile.records.count == rows


def test_mining_and_quality_checks_skip_the_separator_line(write_file: WriteFile, state_dir: Path) -> None:
    source = write_file("export.csv", table(12).encode("utf-8-sig"))

    run_mining(source, state_dir / "out.csv", workspace=state_dir)
    report = check_quality(source)

    assert (state_dir / "out.csv").read_text(encoding="utf-8").splitlines()[1:] == [
        f"p{n}@ornek.com" for n in range(12)
    ]
    plain = check_quality(write_file("plain.csv", table(12)[len("sep=;\r\n") :]))
    assert [field["name"] for field in report["fields"]] == ["name", "email", "city"]
    assert report["records"] == plain["records"]
    assert report["scope"]["complete"] is True and report["scope"]["records_examined"] == 12
    assert report["scope"]["lines_read"] == 14


def test_a_headerless_table_after_a_separator_line_keeps_its_first_row(
    profiler: DataProfiler, write_file: WriteFile, state_dir: Path
) -> None:
    source = write_file("list.csv", "sep=;\n" + "".join(f"p{n}@ornek.com;Person\n" for n in range(4)))

    profile = profiler.profile(source)
    run_mining(source, state_dir / "out.csv", workspace=state_dir)

    assert profile.structure.has_header is False and profile.data_offset == len("sep=;\n")
    assert len((state_dir / "out.csv").read_text(encoding="utf-8").splitlines()) == 5


def test_a_malformed_row_is_reported_by_its_line_in_the_file(write_file: WriteFile) -> None:
    broken = table(12) + 'only;two\r\n'

    report = check_quality(write_file("export.csv", broken))

    assert report["records"]["malformed"] == 1
    assert [example["line"] for example in report["malformed"]["examples"]] == [15]

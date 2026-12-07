#!/usr/bin/env python3
"""Collect Putnam per-problem score counts from HTML statistics pages.

This uses Kiran Kedlaya's HTML transcription archive, not PDFs or third-party
Python packages. Inspect the source page if a year cannot be parsed.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

ARCHIVE_URL = "https://kskedlaya.org/putnam-archive/"
USER_AGENT = "PutnamStatsCollector/1.0 (personal research; contact: local use)"
PROBLEM_NAMES = [f"{part}{n}" for part in ("A", "B") for n in range(1, 7)]
CSV_FIELDS = ["year", "problem", "score", "count", "source_url"]
REQUEST_TIMEOUT = 10


class StatisticsLinkParser(HTMLParser):
    """Collect HTML score-statistics links from the archive index."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href")
        if href and re.search(r"putnam\d{4}stats\.html(?:$|[?#])", href.lower()):
            self.links.append(href)


class TableParser(HTMLParser):
    """Extract rows and cells from HTML tables."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._table: list[list[str]] | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._in_pre = False
        self._pre_lines: list[str] = []
        self.pre_blocks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "pre":
            self._in_pre = True
            self._pre_lines = []
        elif tag == "table" and self._table is None:
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._in_pre:
            self._pre_lines.append(data)
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "pre" and self._in_pre:
            self.pre_blocks.append("".join(self._pre_lines))
            self._in_pre = False
        elif tag in {"td", "th"} and self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None and self._table is not None:
            self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            self.tables.append(self._table)
            self._table = None


def get_text(url: str) -> str:
    """Fetch a URL and decode the response as text."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        return response.read().decode("utf-8", errors="replace")


def statistics_links() -> list[tuple[int, str]]:
    """Return available per-year HTML statistics pages from the archive index."""
    parser = StatisticsLinkParser()
    parser.feed(get_text(ARCHIVE_URL))
    results: dict[int, str] = {}
    for href in parser.links:
        url = urljoin(ARCHIVE_URL, href)
        match = re.search(r"putnam((?:19|20)\d{2})stats\.html", url.lower())
        if match:
            results[int(match.group(1))] = url
    return sorted(results.items())


def parse_table(table: list[list[str]], year: int, url: str) -> list[dict[str, object]]:
    """Convert a recognized A1--B6 score table into long-form CSV records."""

    def normalize_problem(cell: str) -> str:
        return re.sub(r"[^A-Z0-9]", "", cell.upper())

    header_index = next(
        (
            index
            for index, row in enumerate(table)
            if all(
                problem in [normalize_problem(cell) for cell in row]
                for problem in PROBLEM_NAMES
            )
        ),
        None,
    )
    if header_index is None:
        return []

    header = [normalize_problem(cell) for cell in table[header_index]]
    positions = {problem: header.index(problem) for problem in PROBLEM_NAMES}
    records: list[dict[str, object]] = []
    _next_header_index = header_index + 1
    for row in table[_next_header_index:]:
        if not row:
            continue
        score = row[0].strip().upper()
        if not re.fullmatch(r"-?\d+|NA|BLANK", score):
            continue
        for problem, column in positions.items():
            if column < len(row):
                count_match = re.fullmatch(r"\d+", row[column].strip())
                if count_match:
                    records.append(
                        {
                            "year": year,
                            "problem": problem,
                            "score": (
                                score.lower()
                                if score in {"NA", "BLANK"}
                                else int(score)
                            ),
                            "count": int(count_match.group()),
                            "source_url": url,
                        }
                    )
    return records


def parse_preformatted(text: str, year: int, url: str) -> list[dict[str, object]]:
    """Parse old text-form distributions with one problem per row."""
    records: list[dict[str, object]] = []
    for block in text.split("\n\n"):
        lines = [line.split() for line in block.splitlines() if line.split()]
        header = next(
            (line for line in lines if line and line[0].lower() == "problem"), None
        )
        if not header:
            continue
        score_labels = header[1:]
        for line in lines:
            if not line or not re.fullmatch(r"[AB]-?\d", line[0], re.IGNORECASE):
                continue
            problem = re.sub(r"[^A-Z0-9]", "", line[0].upper())
            for score, count_text in zip(score_labels, line[1:]):
                if score.lower() == "problem" or not re.fullmatch(r"\d+", count_text):
                    continue
                if re.fullmatch(r"\d+", score) or score.lower() in {"blank", "na"}:
                    records.append(
                        {
                            "year": year,
                            "problem": problem,
                            "score": int(score) if score.isdigit() else score.lower(),
                            "count": int(count_text),
                            "source_url": url,
                        }
                    )
    return records


def parse_distribution(page_text: str, year: int, url: str) -> list[dict[str, object]]:
    """Parse per-problem score-frequency tables from a statistics HTML page."""
    parser = TableParser()
    parser.feed(page_text)
    records: list[dict[str, object]] = []
    for table in parser.tables:
        records.extend(parse_table(table, year, url))
    for block in parser.pre_blocks:
        records.extend(parse_preformatted(block, year, url))
    return records


def parse_args() -> argparse.Namespace:
    """Parse command line options."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-year", type=int, help="include this year and later")
    parser.add_argument("--end-year", type=int, help="include this year and earlier")
    parser.add_argument("--data-dir", type=Path, default=Path("putnam_data"))
    parser.add_argument(
        "--csv",
        type=Path,
        help="output CSV (default: DATA_DIR/problem_score_distributions.csv)",
    )
    return parser.parse_args()


def merge_csv(output_csv: Path, new_records: list[dict[str, object]]) -> int:
    """Merge records into an existing CSV, keyed by year/problem/score."""
    accumulated: dict[tuple[str, str, str], dict[str, str]] = {}
    if output_csv.exists():
        with output_csv.open(newline="", encoding="utf-8") as handle:
            for old_row in csv.DictReader(handle):
                key = (
                    old_row.get("year", ""),
                    old_row.get("problem", ""),
                    old_row.get("score", ""),
                )
                accumulated[key] = {
                    field: old_row.get(field, "") for field in CSV_FIELDS
                }
    for row in new_records:
        key = (str(row["year"]), str(row["problem"]), str(row["score"]))
        accumulated[key] = {field: str(row[field]) for field in CSV_FIELDS}

    output_csv.parent.mkdir(parents=True, exist_ok=True)
    with output_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(
            sorted(
                accumulated.values(),
                key=lambda row: (
                    row["year"],
                    row["problem"],
                    (
                        (0, int(row["score"]))
                        if row["score"].isdigit()
                        else (1, row["score"])
                    ),
                ),
            )
        )
    return len(accumulated)


def collect_entries(
    entries: list[tuple[int, str]],
) -> tuple[list[dict[str, object]], bool]:
    """Fetch and parse available pages; return records and interruption status."""
    all_records: list[dict[str, object]] = []
    try:
        for year, url in entries:
            try:
                records = parse_distribution(get_text(url), year, url)
                if not records:
                    print(
                        f"{year}: no matching A1--B6 distribution table found at {url}",
                        file=sys.stderr,
                    )
                else:
                    print(f"{year}: extracted {len(records)} problem-score rows")
                all_records.extend(records)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                print(f"{year}: skipped ({exc})", file=sys.stderr)
    except KeyboardInterrupt:
        print("Interrupted; keeping rows collected so far.", file=sys.stderr)
        return all_records, True
    return all_records, False


def main() -> int:
    """Collect available HTML statistics and update the long-form CSV."""
    args = parse_args()
    output_csv = args.csv or args.data_dir / "problem_score_distributions.csv"
    try:
        entries = statistics_links()
    except (urllib.error.URLError, TimeoutError) as exc:
        print(
            f"Could not load statistics archive {ARCHIVE_URL}: {exc}", file=sys.stderr
        )
        return 1
    entries = [
        (year, url)
        for year, url in entries
        if (args.start_year is None or year >= args.start_year)
        and (args.end_year is None or year <= args.end_year)
    ]
    if not entries:
        print("No HTML statistics pages matched the selected years.", file=sys.stderr)
        return 1

    all_records, interrupted = collect_entries(entries)

    if not all_records:
        print(
            "No score-distribution rows were extracted; CSV was not changed.",
            file=sys.stderr,
        )
        return 1

    row_count = merge_csv(output_csv, all_records)
    print(f"Wrote {row_count} accumulated rows to {output_csv}")
    return 130 if interrupted else 0


if __name__ == "__main__":
    raise SystemExit(main())

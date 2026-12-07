#!/usr/bin/env python3
"""Download MAA Putnam winner announcements and collect per-problem score counts.

The MAA publishes score distributions as tables in annual announcement PDFs.
This script discovers those PDFs from the MAA archive, downloads them, and
extracts tables whose columns are A1--A6 and B1--B6. Since PDF table layouts
can change, inspect the resulting CSV and the downloaded PDFs for each year.

Requires: pip install pdfplumber
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import urllib.error
import urllib.request
from html.parser import HTMLParser
from importlib import import_module
from pathlib import Path
from typing import Any, cast
from urllib.parse import urljoin

ARCHIVE_URL = "https://maa.org/maa-putnam-archive/"
USER_AGENT = "PutnamStatsCollector/1.0 (personal research; contact: local use)"
PROBLEM_NAMES = [f"{part}{n}" for part in ("A", "B") for n in range(1, 7)]
CSV_FIELDS = ["year", "problem", "score", "count", "source_url", "pdf_page"]


class PDFLinkParser(HTMLParser):
    """Collect PDF links from the archive page."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href")
        if href and href.lower().split("?")[0].endswith(".pdf"):
            self.links.append(href)


def get_text(url: str) -> str:
    """Fetch a URL and decode the response as text."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", errors="replace")


def announcement_links() -> list[tuple[int, str]]:
    """Return (year, URL) pairs for announcement PDFs on the MAA archive."""
    parser = PDFLinkParser()
    parser.feed(get_text(ARCHIVE_URL))
    results: dict[int, str] = {}
    for href in parser.links:
        url = urljoin(ARCHIVE_URL, href)
        name = url.rsplit("/", 1)[-1].lower()
        # The archive links annual announcement PDFs; exclude problems/solutions.
        if "announcement" not in name and "winners" not in name:
            continue
        years = re.findall(r"(?:19|20)\d{2}", name)
        if years:
            results[int(years[-1])] = url
    return sorted(results.items())


def download(url: str, destination: Path) -> None:
    """Download a PDF to destination, rejecting non-PDF responses."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read()
    if not data.startswith(b"%PDF"):
        raise ValueError(f"MAA response was not a PDF: {url}")
    destination.write_bytes(data)


def clean_cell(value: object) -> str:
    """Normalize whitespace from a PDF table cell."""
    return re.sub(r"\s+", " ", str(value or "")).strip()


def parse_table(
    table: list[list[str | None]], year: int, url: str, page_number: int
) -> list[dict[str, object]]:
    """Convert a recognized A1--B6 score table into long-form CSV records."""
    header_index = next(
        (
            index
            for index, row in enumerate(table)
            if row
            and "score" in clean_cell(row[0]).lower()
            and all(
                problem in [clean_cell(cell).upper() for cell in row]
                for problem in PROBLEM_NAMES
            )
        ),
        None,
    )
    if header_index is None:
        return []

    header = [clean_cell(cell).upper() for cell in table[header_index]]
    positions = {problem: header.index(problem) for problem in PROBLEM_NAMES}
    records: list[dict[str, object]] = []
    _next_header_idx = header_index + 1
    for row in table[_next_header_idx:]:
        if not row:
            continue
        score_match = re.search(r"-?\d+", clean_cell(row[0]))
        if not score_match:
            continue
        score = int(score_match.group())
        for problem, column in positions.items():
            if column < len(row):
                count_match = re.search(r"\d+", clean_cell(row[column]))
                if count_match:
                    records.append(
                        {
                            "year": year,
                            "problem": problem,
                            "score": score,
                            "count": int(count_match.group()),
                            "source_url": url,
                            "pdf_page": page_number,
                        }
                    )
    return records


def parse_distribution(pdf_path: Path, year: int, url: str) -> list[dict[str, object]]:
    """Extract score-frequency tables for the twelve Putnam problems."""
    try:
        # Load lazily because pdfplumber is an optional runtime dependency.
        # pylint: disable=import-outside-toplevel
        pdfplumber = cast(Any, import_module("pdfplumber"))
    except ImportError as exc:
        raise RuntimeError(
            "PDF extraction needs pdfplumber; install with: pip install pdfplumber"
        ) from exc

    records: list[dict[str, object]] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page_number, page in enumerate(pdf.pages, start=1):
            for table in page.extract_tables() or []:
                records.extend(parse_table(table, year, url, page_number))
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
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(
            sorted(
                accumulated.values(),
                key=lambda row: (row["year"], row["problem"], int(row["score"])),
            )
        )
    return len(accumulated)


def main() -> int:
    """Download available MAA PDFs and update the long-form CSV."""
    args = parse_args()
    output_csv = args.csv or args.data_dir / "problem_score_distributions.csv"
    try:
        entries = announcement_links()
    except (urllib.error.URLError, TimeoutError) as exc:
        print(f"Could not load MAA archive {ARCHIVE_URL}: {exc}", file=sys.stderr)
        return 1
    entries = [
        (year, url)
        for year, url in entries
        if (args.start_year is None or year >= args.start_year)
        and (args.end_year is None or year <= args.end_year)
    ]
    if not entries:
        print("No announcement PDFs matched the selected years.", file=sys.stderr)
        return 1

    all_records: list[dict[str, object]] = []
    for year, url in entries:
        pdf_path = args.data_dir / "pdfs" / f"putnam_{year}_announcement.pdf"
        try:
            if not pdf_path.exists():
                download(url, pdf_path)
            records = parse_distribution(pdf_path, year, url)
            if not records:
                print(
                    f"{year}: no matching A1--B6 distribution table found;"
                    f"check {pdf_path}",
                    file=sys.stderr,
                )
            else:
                print(f"{year}: extracted {len(records)} problem-score rows")
            all_records.extend(records)
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            ValueError,
            RuntimeError,
        ) as exc:
            print(f"{year}: skipped ({exc})", file=sys.stderr)

    row_count = merge_csv(output_csv, all_records)
    print(f"Wrote {row_count} accumulated rows to {output_csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

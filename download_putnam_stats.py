#!/usr/bin/env python3
"""Collect Putnam score statistics from HTML archive pages.

This uses Kiran Kedlaya's HTML transcription archive, not PDFs or third-party
Python packages. Inspect the source page if a year cannot be parsed.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from datetime import date
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

ARCHIVE_URL = "https://kskedlaya.org/putnam-archive/"
USER_AGENT = "PutnamStatsCollector/1.0 (personal research; contact: local use)"
PROBLEM_NAMES = [f"{part}{n}" for part in ("A", "B") for n in range(1, 7)]
PROBLEM_FIELDS = [
    "year",
    "problem",
    "score",
    "count",
    "scope",
    "sample_size",
    "source_url",
]
TOTAL_FIELDS = [
    "year",
    "score",
    "count",
    "rank",
    "participants",
    "rank_method",
    "source_url",
]
SUMMARY_FIELDS = [
    "year",
    "participants",
    "mean_score",
    "median_score",
    "min_score",
    "max_score",
    "rank_method",
    "source_url",
]
COVERAGE_FIELDS = [
    "year",
    "score_page_found",
    "fetch_status",
    "participants",
    "problem_score_rows",
    "score_rank_rows",
    "total_score_counts_complete",
    "rank_method",
    "source_url",
]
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

    # pylint: disable=too-many-instance-attributes

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._table: list[list[str]] | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._in_pre = False
        self._pre_lines: list[str] = []
        self.pre_blocks: list[str] = []
        self.text_parts: list[str] = []
        self.visible_parts: list[str] = []

    def _finish_cell(self) -> None:
        if self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
            self.visible_parts.append("\t")

    def _finish_row(self) -> None:
        self._finish_cell()
        if self._row is not None and self._table is not None:
            self._table.append(self._row)
            self._row = None
            self.visible_parts.append("\n")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"tr", "br", "p", "h1", "h2", "h3", "h4"}:
            self.visible_parts.append("\n")
        if tag == "pre":
            self._in_pre = True
            self._pre_lines = []
        elif tag == "br" and self._in_pre:
            self._pre_lines.append("\n")
        elif tag == "table" and self._table is None:
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._finish_row()
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._finish_cell()
            self._cell = []

    def handle_data(self, data: str) -> None:
        self.text_parts.append(data)
        self.visible_parts.append(data)
        if self._in_pre:
            self._pre_lines.append(data)
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"p", "h1", "h2", "h3", "h4"}:
            self.visible_parts.append("\n")
        if tag == "pre" and self._in_pre:
            self.pre_blocks.append("".join(self._pre_lines))
            self._in_pre = False
        elif tag in {"td", "th"}:
            self._finish_cell()
        elif tag == "tr":
            self._finish_row()
        elif tag == "table" and self._table is not None:
            self._finish_row()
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


def parse_table(
    table: list[list[str]], year: int, url: str, sample_size: int | None
) -> list[dict[str, object]]:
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
                            "scope": "top_contestants",
                            "sample_size": sample_size or "",
                            "source_url": url,
                        }
                    )
    return records


def split_table_line(line: str) -> list[str]:
    """Split a pipe-separated HTML row or fixed-width text row into cells."""
    if "\t" in line:
        return [cell.strip() for cell in line.strip("\n").split("\t")]
    if "|" in line:
        return [cell.strip() for cell in line.strip().strip("|").split("|")]
    return line.strip().split()


def parse_preformatted(
    text: str, year: int, url: str, sample_size: int | None
) -> list[dict[str, object]]:
    """Parse old text-form distributions in either table orientation."""
    # pylint: disable=too-many-branches,too-many-locals
    records: list[dict[str, object]] = []
    for block in text.split("\n\n"):
        lines = []
        for line in block.splitlines():
            cells = split_table_line(line)
            if cells:
                lines.append(cells)
        header = next(
            (line for line in lines if line and line[0].lower() == "problem"), None
        )
        if header:
            score_labels = header[1:]
            for row_cells in lines:
                if not row_cells or not re.fullmatch(
                    r"[AB]-?\d", row_cells[0], re.IGNORECASE
                ):
                    continue
                problem = re.sub(r"[^A-Z0-9]", "", row_cells[0].upper())
                for score, count_text in zip(score_labels, row_cells[1:]):
                    if not re.fullmatch(r"\d+", count_text):
                        continue
                    if re.fullmatch(r"\d+", score) or score.lower() in {"blank", "na"}:
                        records.append(
                            {
                                "year": year,
                                "problem": problem,
                                "score": (
                                    int(score) if score.isdigit() else score.lower()
                                ),
                                "count": int(count_text),
                                "scope": "top_contestants",
                                "sample_size": sample_size or "",
                                "source_url": url,
                            }
                        )
            continue

        def normalize_problem(cell: str) -> str:
            return re.sub(r"[^A-Z0-9]", "", cell.upper())

        header_index = next(
            (
                index
                for index, row in enumerate(lines)
                if all(
                    problem in [normalize_problem(cell) for cell in row]
                    for problem in PROBLEM_NAMES
                )
            ),
            None,
        )
        if header_index is None:
            continue
        header_cells = [normalize_problem(cell) for cell in lines[header_index]]
        problem_columns = {
            problem: header_cells.index(problem) for problem in PROBLEM_NAMES
        }
        for row in lines[header_index + 1 :]:
            if not row or not re.fullmatch(r"\d+|blank|na", row[0], re.I):
                continue
            score_value: int | str = int(row[0]) if row[0].isdigit() else row[0].lower()
            for problem, column in problem_columns.items():
                if column < len(row) and re.fullmatch(r"\d+", row[column]):
                    records.append(
                        {
                            "year": year,
                            "problem": problem,
                            "score": score_value,
                            "count": int(row[column]),
                            "scope": "top_contestants",
                            "sample_size": sample_size or "",
                            "source_url": url,
                        }
                    )
    return records


def parse_distribution(page_text: str, year: int, url: str) -> list[dict[str, object]]:
    """Parse per-problem score-frequency tables from a statistics HTML page."""
    parser = TableParser()
    parser.feed(page_text)
    plain_text = re.sub(r"\s+", " ", " ".join(parser.text_parts))
    sample_match = re.search(r"top\s+([\d,]+)\s+contestants", plain_text, re.IGNORECASE)
    sample_size = int(sample_match.group(1).replace(",", "")) if sample_match else None
    records: list[dict[str, object]] = []
    for table in parser.tables:
        records.extend(parse_table(table, year, url, sample_size))
    for block in parser.pre_blocks:
        records.extend(parse_preformatted(block, year, url, sample_size))
    records.extend(
        parse_preformatted("".join(parser.visible_parts), year, url, sample_size)
    )
    unique_records = {
        (str(row["year"]), str(row["problem"]), str(row["score"])): row
        for row in records
    }
    return list(unique_records.values())


def parse_rank_pairs(rows: list[list[str]]) -> list[tuple[str, str]]:
    """Read score/rank pairs from a table with repeated Score, Rank columns."""
    # pylint: disable=too-many-locals
    header_index = None
    pair_columns: list[tuple[int, int]] = []
    for index, row in enumerate(rows):
        columns = [cell.strip().lower() for cell in row]
        pairs = [
            (col, col + 1)
            for col in range(len(columns) - 1)
            if columns[col] == "score" and columns[col + 1] == "rank"
        ]
        if pairs:
            header_index = index
            pair_columns = pairs
            break
    if header_index is None:
        return []

    results: list[tuple[str, str]] = []
    for row in rows[header_index + 1 :]:
        if not row or max(pair_columns[0]) >= len(row):
            if results:
                break
            continue
        first_score_col, first_rank_col = pair_columns[0]
        first_score = row[first_score_col].strip().replace(",", "")
        first_rank = row[first_rank_col].strip().replace(",", "")
        if not (
            re.fullmatch(r"-?\d+(?:\.\d+)?", first_score)
            and re.fullmatch(r"\d+(?:\.\d+)?", first_rank)
        ):
            if results:
                break
            continue
        for score_col, rank_col in pair_columns:
            if max(score_col, rank_col) >= len(row):
                continue
            score = row[score_col].strip().replace(",", "")
            rank = row[rank_col].strip().replace(",", "")
            if re.fullmatch(r"-?\d+(?:\.\d+)?", score) and re.fullmatch(
                r"\d+(?:\.\d+)?", rank
            ):
                results.append((score, rank))
    return results


def parse_rank_preformatted(text: str) -> list[tuple[str, str]]:
    """Read score/rank pairs from old preformatted statistics tables."""
    # pylint: disable=too-many-locals
    lines = [split_table_line(line) for line in text.splitlines() if line.strip()]
    header_index = None
    pair_columns: list[tuple[int, int]] = []
    for index, row in enumerate(lines):
        columns = [cell.strip().lower() for cell in row]
        pairs = [
            (col, col + 1)
            for col in range(len(columns) - 1)
            if columns[col] == "score" and columns[col + 1] == "rank"
        ]
        if pairs:
            header_index = index
            pair_columns = pairs
            break
    if header_index is None:
        return []

    results: list[tuple[str, str]] = []
    for row in lines[header_index + 1 :]:
        first_score_col, first_rank_col = pair_columns[0]
        if max(first_score_col, first_rank_col) >= len(row):
            if results:
                break
            continue
        first_score = row[first_score_col].replace(",", "")
        first_rank = row[first_rank_col].replace(",", "")
        if not (
            re.fullmatch(r"-?\d+(?:\.\d+)?", first_score)
            and re.fullmatch(r"\d+(?:\.\d+)?", first_rank)
        ):
            if results:
                break
            continue
        for score_col, rank_col in pair_columns:
            if max(score_col, rank_col) >= len(row):
                continue
            score = row[score_col].replace(",", "")
            rank = row[rank_col].replace(",", "")
            if re.fullmatch(r"-?\d+(?:\.\d+)?", score) and re.fullmatch(
                r"\d+(?:\.\d+)?", rank
            ):
                results.append((score, rank))
    return results


def rank_method_for(page_text: str) -> str:
    """Classify published ranks before using them to infer score counts."""
    normalized = (
        re.sub(r"\s+", " ", page_text.lower()).replace("−", "-").replace("–", "-")
    )
    if re.search(r"rank\s+n\s+if\s+n\s*-\s*1\s+participants scored higher", normalized):
        return "competition_rank"
    if "average rank" in normalized:
        return "average_rank"
    return "unspecified"


def infer_score_counts(
    pairs: list[tuple[str, str]], participants: int | None, rank_method: str
) -> dict[str, int]:
    """Infer tied score counts from rank gaps; the lowest bin needs total N."""
    if rank_method != "competition_rank" or not pairs:
        return {}
    ordered = sorted(pairs, key=lambda item: int(float(item[1])))
    counts: dict[str, int] = {}
    for index, (score, rank_text) in enumerate(ordered):
        rank_number = float(rank_text)
        if not rank_number.is_integer():
            return {}
        rank = int(rank_number)
        if index + 1 < len(ordered):
            next_rank = int(float(ordered[index + 1][1]))
        elif participants is not None:
            next_rank = participants + 1
        else:
            continue
        count = next_rank - rank
        if count <= 0:
            return {}
        counts[score] = count
    if ordered and int(float(ordered[0][1])) != 1:
        return {}
    if participants is not None and sum(counts.values()) != participants:
        return {}
    return counts


def parse_page(
    page_text: str, year: int, url: str
) -> tuple[list[dict[str, object]], list[dict[str, object]], int | None, str]:
    """Parse problem distributions, score ranks, and year-level metadata."""
    # pylint: disable=too-many-locals
    parser = TableParser()
    parser.feed(page_text)
    plain_text = re.sub(r"\s+", " ", " ".join(parser.text_parts))
    participant_match = re.search(
        r"\bthere\s+were\s+([\d,]+)\s+participants\b", plain_text, re.I
    )
    participants = (
        int(participant_match.group(1).replace(",", "")) if participant_match else None
    )
    rank_method = rank_method_for(plain_text)

    problem_records = parse_distribution(page_text, year, url)
    score_ranks: list[tuple[str, str]] = []
    for table in parser.tables:
        score_ranks.extend(parse_rank_pairs(table))
    for block in parser.pre_blocks:
        score_ranks.extend(parse_rank_preformatted(block))
    score_ranks.extend(parse_rank_preformatted("".join(parser.visible_parts)))
    score_ranks = list(dict.fromkeys(score_ranks))
    counts = infer_score_counts(score_ranks, participants, rank_method)

    total_records: list[dict[str, object]] = [
        {
            "year": year,
            "score": int(score) if float(score).is_integer() else score,
            "count": counts.get(score, ""),
            "rank": rank,
            "participants": participants or "",
            "rank_method": rank_method,
            "source_url": url,
        }
        for score, rank in score_ranks
    ]
    for record in problem_records:
        record["sample_size"] = record["sample_size"] or ""
    return problem_records, total_records, participants, rank_method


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
    parser.add_argument("--total-scores-csv", type=Path)
    parser.add_argument("--summary-csv", type=Path)
    parser.add_argument("--coverage-csv", type=Path)
    return parser.parse_args()


def merge_csv(
    output_csv: Path,
    fields: list[str],
    key_fields: list[str],
    new_records: list[dict[str, object]],
) -> int:
    """Merge records into an existing CSV using the supplied key columns."""
    accumulated: dict[tuple[str, ...], dict[str, str]] = {}
    if output_csv.exists():
        with output_csv.open(newline="", encoding="utf-8") as handle:
            for old_row in csv.DictReader(handle):
                key = tuple(old_row.get(field, "") for field in key_fields)
                accumulated[key] = {field: old_row.get(field, "") for field in fields}
    for row in new_records:
        key = tuple(str(row[field]) for field in key_fields)
        accumulated[key] = {field: str(row.get(field, "")) for field in fields}

    output_csv.parent.mkdir(parents=True, exist_ok=True)
    with output_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(
            sorted(
                accumulated.values(),
                key=lambda row: tuple(
                    (
                        (0, float(row[field]))
                        if re.fullmatch(r"-?\d+(?:\.\d+)?", row[field])
                        else (1, row[field])
                    )
                    for field in fields
                ),
            )
        )
    return len(accumulated)


def make_summary(
    year: int,
    total_records: list[dict[str, object]],
    participants: int | None,
    rank_method: str,
    url: str,
) -> dict[str, object]:
    """Compute mean and median only when total-score counts cover everyone."""
    # pylint: disable=too-many-locals
    counts = {
        float(str(record["score"])): int(str(record["count"]))
        for record in total_records
        if record["count"] != ""
    }
    complete = participants is not None and sum(counts.values()) == participants
    mean: float | str = ""
    median: float | str = ""
    minimum: int | float | str = ""
    maximum: int | float | str = ""
    if complete and counts and participants is not None:
        minimum_value = min(counts)
        maximum_value = max(counts)
        minimum = int(minimum_value) if minimum_value.is_integer() else minimum_value
        maximum = int(maximum_value) if maximum_value.is_integer() else maximum_value
        total = sum(score * count for score, count in counts.items())
        mean = round(total / participants, 4)
        midpoints = ((participants - 1) // 2, participants // 2)
        middle_scores: list[float] = []
        cumulative = 0
        for score, count in sorted(counts.items()):
            next_cumulative = cumulative + count
            middle_scores.extend(
                [
                    score
                    for position in midpoints
                    if cumulative <= position < next_cumulative
                ]
            )
            cumulative = next_cumulative
        if len(middle_scores) == 2:
            median = (middle_scores[0] + middle_scores[1]) / 2
    return {
        "year": year,
        "participants": participants or "",
        "mean_score": mean,
        "median_score": median,
        "min_score": minimum,
        "max_score": maximum,
        "rank_method": rank_method,
        "source_url": url,
    }


def collect_entries(
    entries: list[tuple[int, str]],
) -> tuple[
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
    dict[int, dict[str, object]],
    bool,
]:
    """Fetch pages and return problem rows, total rows, summaries, coverage."""
    # pylint: disable=too-many-locals
    problem_records: list[dict[str, object]] = []
    total_records: list[dict[str, object]] = []
    summaries: list[dict[str, object]] = []
    coverage: dict[int, dict[str, object]] = {}
    try:
        for year, url in entries:
            try:
                page = get_text(url)
                problems, totals, participants, rank_method = parse_page(
                    page, year, url
                )
                problem_records.extend(problems)
                total_records.extend(totals)
                summaries.append(
                    make_summary(year, totals, participants, rank_method, url)
                )
                coverage[year] = {
                    "year": year,
                    "score_page_found": True,
                    "fetch_status": "parsed",
                    "participants": participants or "",
                    "problem_score_rows": len(problems),
                    "score_rank_rows": len(totals),
                    "total_score_counts_complete": bool(
                        participants is not None
                        and sum(
                            int(str(row["count"]))
                            for row in totals
                            if row["count"] != ""
                        )
                        == participants
                    ),
                    "rank_method": rank_method,
                    "source_url": url,
                }
                if not problems and not totals:
                    print(
                        f"{year}: no recognized statistics tables found at {url}",
                        file=sys.stderr,
                    )
                else:
                    print(
                        f"{year}: {len(problems)} top-contestant problem rows; "
                        f"{len(totals)} score-rank rows"
                    )
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                print(f"{year}: skipped ({exc})", file=sys.stderr)
                coverage[year] = {
                    "year": year,
                    "score_page_found": True,
                    "fetch_status": f"fetch_error: {exc}",
                    "participants": "",
                    "problem_score_rows": 0,
                    "score_rank_rows": 0,
                    "total_score_counts_complete": False,
                    "rank_method": "",
                    "source_url": url,
                }
    except KeyboardInterrupt:
        print("Interrupted; keeping rows collected so far.", file=sys.stderr)
        return problem_records, total_records, summaries, coverage, True
    return problem_records, total_records, summaries, coverage, False


def main() -> int:
    """Collect available HTML statistics and update the CSV data files."""
    # pylint: disable=too-many-locals
    args = parse_args()
    problem_csv = args.csv or args.data_dir / "problem_score_distributions.csv"
    total_csv = args.total_scores_csv or args.data_dir / "total_score_distributions.csv"
    summary_csv = args.summary_csv or args.data_dir / "year_summaries.csv"
    coverage_csv = args.coverage_csv or args.data_dir / "year_coverage.csv"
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

    problem_records, total_records, summaries, coverage, interrupted = collect_entries(
        entries
    )

    first_year = args.start_year if args.start_year is not None else entries[0][0]
    last_year = args.end_year if args.end_year is not None else date.today().year
    links_by_year = dict(entries)
    for year in range(first_year, last_year + 1):
        if year not in coverage:
            coverage[year] = {
                "year": year,
                "score_page_found": year in links_by_year,
                "fetch_status": (
                    "not_in_html_archive"
                    if year not in links_by_year
                    else "not_fetched"
                ),
                "participants": "",
                "problem_score_rows": 0,
                "score_rank_rows": 0,
                "total_score_counts_complete": False,
                "rank_method": "",
                "source_url": links_by_year.get(year, ""),
            }

    if problem_records:
        count = merge_csv(
            problem_csv,
            PROBLEM_FIELDS,
            ["year", "problem", "score"],
            problem_records,
        )
        print(f"Wrote {count} accumulated top-contestant problem rows to {problem_csv}")
    else:
        print("No per-problem rows extracted; existing problem CSV was left unchanged.")
    if total_records:
        count = merge_csv(total_csv, TOTAL_FIELDS, ["year", "score"], total_records)
        print(f"Wrote {count} accumulated score-rank rows to {total_csv}")
    else:
        print(
            "No score-rank rows extracted; existing total-score CSV was left unchanged."
        )
    if summaries:
        count = merge_csv(summary_csv, SUMMARY_FIELDS, ["year"], summaries)
        print(f"Wrote {count} accumulated yearly summaries to {summary_csv}")
    count = merge_csv(
        coverage_csv,
        COVERAGE_FIELDS,
        ["year"],
        list(coverage.values()),
    )
    print(f"Wrote {count} year-coverage records to {coverage_csv}")
    return 130 if interrupted else 0


if __name__ == "__main__":
    raise SystemExit(main())

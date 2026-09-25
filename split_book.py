"""Split a book PDF using its embedded table of contents."""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError
from pypdf.generic import Destination


MAX_PAGES = 25
CHAPTER = re.compile(
    r"^(?:chapter\s+)?([1-9]\d*)(?=$|[\s:.\-])(?![.:]\s*\d)",
    re.IGNORECASE,
)
SUBSECTION = re.compile(r"^(?:\d+|[A-Za-z])\.\s*\d")
APPENDIX = re.compile(r"^(?:appendix\s+)?([A-Z])(?=$|[\s:.\-])", re.IGNORECASE)


class SplitError(ValueError):
    """The input cannot be split safely."""


@dataclass(frozen=True)
class Section:
    number: int
    label: str
    title: str
    start: int


@dataclass(frozen=True)
class Part:
    filename: str
    title: str
    start: int
    stop: int

    @property
    def page_count(self) -> int:
        return self.stop - self.start


def find_source(location: Path) -> Path:
    location = location.resolve()
    if location.is_file():
        if location.suffix.lower() != ".pdf":
            raise SplitError(f"Not a PDF: {location}")
        return location
    if not location.is_dir():
        raise SplitError(f"Folder or PDF does not exist: {location}")

    def walk_error(error: OSError) -> None:
        raise error

    matches = []
    for directory, folders, files in os.walk(location, onerror=walk_error):
        folders[:] = [
            name for name in folders
            if not name.startswith(".")
            and name.casefold() not in {"venv", "__pycache__", "chapters"}
        ]
        for name in files:
            if name.lower().endswith(".pdf"):
                matches.append(Path(directory, name))

    if not matches:
        raise SplitError(f"No PDF was found under {location}")
    if len(matches) > 1:
        choices = "\n".join(f"  {path}" for path in sorted(matches))
        raise SplitError(
            "More than one PDF was found. Pass a specific book folder "
            f"or PDF path:\n{choices}"
        )
    return matches[0]


def outline_entries(
    items: Iterable[object], depth: int = 0
) -> Iterator[tuple[int, Destination]]:
    for item in items:
        if isinstance(item, list):
            yield from outline_entries(item, depth + 1)
        elif isinstance(item, Destination):
            yield depth, item
        else:
            raise SplitError("The PDF contains an unsupported bookmark entry.")


def clean_title(destination: Destination) -> str:
    return " ".join(destination.title.replace("\x00", "").split())


def back_matter_label(title: str) -> str:
    appendix = APPENDIX.match(title)
    if appendix:
        return f"Appendix-{appendix.group(1).upper()}"
    label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", title)
    label = re.sub(r"\s+", "-", label).strip(" .-")[:100].rstrip(" .-")
    if not label:
        raise SplitError("A back-matter bookmark has no usable filename.")
    return label


def read_sections(reader: PdfReader) -> list[Section]:
    entries = list(outline_entries(reader.outline))
    chapter_entries = [
        (depth, destination, match)
        for depth, destination in entries
        if (match := CHAPTER.match(clean_title(destination)))
    ]
    if not chapter_entries:
        raise SplitError(
            "No numbered chapter bookmarks were found. This script needs an "
            "embedded table of contents with entries such as '1: Title' or "
            "'Chapter 1'. A printed/scanned contents page alone is not supported."
        )
    depths = {depth for depth, _, _ in chapter_entries}
    if len(depths) != 1:
        raise SplitError(
            "Numbered chapters occur at multiple bookmark levels; "
            "their boundaries are ambiguous."
        )
    chapter_depth = depths.pop()
    level = [destination for depth, destination in entries if depth == chapter_depth]
    numbered = [
        (index, int(match.group(1)))
        for index, destination in enumerate(level)
        if (match := CHAPTER.match(clean_title(destination)))
    ]
    numbers = [number for _, number in numbered]
    if numbers != list(range(1, len(numbers) + 1)):
        raise SplitError(
            "Chapter bookmarks must be consecutive, in order, starting at 1; "
            f"found {numbers}."
        )

    sections = []
    for index, number in numbered:
        destination = level[index]
        start = reader.get_destination_page_number(destination)
        if start is None or start < 0:
            raise SplitError(f"Invalid bookmark destination: {clean_title(destination)}")
        sections.append(
            Section(number, f"Chapter-{number}", clean_title(destination), start)
        )

    # Keep back matter separate from the last chapter, but ignore flat subsections.
    for destination in level[numbered[-1][0] + 1:]:
        title = clean_title(destination)
        if SUBSECTION.match(title):
            continue
        start = reader.get_destination_page_number(destination)
        if start is None or start < 0:
            raise SplitError(f"Invalid bookmark destination: {title}")
        sections.append(
            Section(len(sections) + 1, back_matter_label(title), title, start)
        )
    return sections


def build_plan(total_pages: int, sections: Sequence[Section]) -> list[Part]:
    if total_pages <= 0:
        raise SplitError("The PDF has no pages.")
    if not sections or [s.number for s in sections] != list(range(1, len(sections) + 1)):
        raise SplitError("Sections must be consecutive, starting with Chapter 1.")

    previous = -1
    for section in sections:
        if not 0 <= section.start < total_pages or section.start <= previous:
            raise SplitError(
                f"Invalid or overlapping start page for {section.title}: "
                f"PDF page {section.start + 1}."
            )
        previous = section.start

    parts = []
    if sections[0].start:
        parts.append(Part("0. Chapter-0.pdf", "Front matter", 0, sections[0].start))
    for index, section in enumerate(sections):
        stop = sections[index + 1].start if index + 1 < len(sections) else total_pages
        if stop - section.start <= MAX_PAGES:
            parts.append(
                Part(
                    f"{section.number}. {section.label}.pdf",
                    section.title,
                    section.start,
                    stop,
                )
            )
        else:
            for part_number, start in enumerate(range(section.start, stop, MAX_PAGES), 1):
                parts.append(
                    Part(
                        f"{section.number}.{part_number}. {section.label}.{part_number}.pdf",
                        f"{section.title} (part {part_number})",
                        start,
                        min(start + MAX_PAGES, stop),
                    )
                )
    return parts


def write_parts(reader: PdfReader, parts: Sequence[Part], output: Path) -> None:
    if output.exists():
        raise SplitError(
            f"Output already exists: {output}. Nothing was overwritten. "
            "Choose a new folder with --output."
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    # Publish the output folder only after every PDF has been written and checked.
    with TemporaryDirectory(prefix=".pdf-split-", dir=output.parent) as temporary:
        staging = Path(temporary)
        for part in parts:
            target = staging / part.filename
            with PdfWriter() as writer:
                writer.append(reader, pages=(part.start, part.stop), import_outline=True)
                writer.add_metadata(
                    {
                        "/Title": part.title,
                        "/Subject": f"Source PDF pages {part.start + 1}-{part.stop}",
                    }
                )
                with target.open("xb") as stream:
                    writer.write(stream)
            with target.open("rb") as stream:
                if len(PdfReader(stream).pages) != part.page_count:
                    raise SplitError(f"Page-count verification failed for {part.filename}")
        staging.rename(output)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Split a book PDF by its chapter bookmarks. Chapter 0 contains "
            "all front matter; later files contain at most 25 pages."
        )
    )
    parser.add_argument(
        "source",
        nargs="?",
        type=Path,
        default=Path.cwd(),
        help=(
            "PDF path (any filename), or folder to search recursively for a PDF "
            "(default: current folder; generated chapters folders are skipped)"
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="new output folder (default: chapters beside the source PDF)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="show the split plan without writing files"
    )
    args = parser.parse_args(argv)

    try:
        source = find_source(args.source)
        output = (args.output or source.parent / "chapters").resolve()
        with source.open("rb") as stream:
            reader = PdfReader(stream)
            if reader.is_encrypted:
                raise SplitError("Encrypted PDFs are not supported; use an unencrypted copy.")
            sections = read_sections(reader)
            parts = build_plan(len(reader.pages), sections)
            print(f"Source: {source}")
            print(f"Output: {output}")
            print(f"{len(reader.pages)} source pages -> {len(parts)} PDF files")
            for part in parts:
                print(
                    f"  {part.filename}: PDF pages {part.start + 1}-{part.stop} "
                    f"({part.page_count} pages)"
                )
            if args.dry_run:
                print("Dry run only. No files were written.")
            else:
                write_parts(reader, parts, output)
                print(f"Created {len(parts)} PDFs. The original PDF was not modified.")
        return 0
    except (SplitError, PdfReadError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

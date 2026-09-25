import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter

from split_book import (
    Part,
    Section,
    SplitError,
    back_matter_label,
    build_plan,
    main,
    outline_entries,
    read_sections,
    resolve_source,
    write_parts,
)


def make_book(path: Path) -> None:
    with PdfWriter() as writer:
        for page_number in range(124):
            writer.add_blank_page(width=200 + page_number, height=300)
        writer.add_outline_item("Cover", 0)
        writer.add_outline_item("Table of Contents", 2)
        chapter = writer.add_outline_item("1: First chapter", 30)
        writer.add_outline_item("1.1 A subsection\x00", 31, parent=chapter)
        writer.add_outline_item("1.2 A later subsection", 60, parent=chapter)
        writer.add_outline_item("2: Second chapter", 86)
        writer.add_outline_item("A: Extra material", 111)
        writer.add_outline_item("Index", 120)
        writer.write(path)


class PlanTests(unittest.TestCase):
    def test_front_matter_is_unsplit_and_56_page_chapter_has_three_parts(self):
        parts = build_plan(
            111,
            [
                Section(1, "Chapter-1", "First chapter", 30),
                Section(2, "Chapter-2", "Second chapter", 86),
            ],
        )
        self.assertEqual(
            [(part.filename, part.page_count) for part in parts],
            [
                ("0. Chapter-0.pdf", 30),
                ("1.1. Chapter-1.1.pdf", 25),
                ("1.2. Chapter-1.2.pdf", 25),
                ("1.3. Chapter-1.3.pdf", 6),
                ("2. Chapter-2.pdf", 25),
            ],
        )
        self.assertEqual(
            [page for part in parts for page in range(part.start, part.stop)],
            list(range(111)),
        )

    def test_thresholds_and_no_empty_front_matter(self):
        for length, expected in [
            (1, [1]), (24, [24]), (25, [25]), (26, [25, 1]),
            (50, [25, 25]), (56, [25, 25, 6]),
        ]:
            with self.subTest(length=length):
                parts = build_plan(length, [Section(1, "Chapter-1", "First", 0)])
                self.assertEqual([part.page_count for part in parts], expected)
                self.assertFalse(any(part.filename.startswith("0.") for part in parts))

    def test_invalid_boundaries_are_rejected(self):
        for starts in [(5, 5), (8, 3), (0, 10), (-1, 5)]:
            with self.subTest(starts=starts), self.assertRaises(SplitError):
                build_plan(
                    10,
                    [
                        Section(1, "Chapter-1", "First", starts[0]),
                        Section(2, "Chapter-2", "Second", starts[1]),
                    ],
                )
        with self.assertRaises(SplitError):
            build_plan(0, [])
        with self.assertRaises(SplitError):
            build_plan(10, [])
        with self.assertRaises(SplitError):
            build_plan(10, [Section(2, "Chapter-2", "Second", 0)])

    def test_large_appendix_is_split_without_becoming_a_chapter(self):
        parts = build_plan(
            60,
            [
                Section(1, "Chapter-1", "First", 0),
                Section(2, "Appendix-A", "Appendix A", 4),
            ],
        )
        self.assertEqual(
            [(p.filename, p.page_count) for p in parts],
            [
                ("1. Chapter-1.pdf", 4),
                ("2.1. Appendix-A.1.pdf", 25),
                ("2.2. Appendix-A.2.pdf", 25),
                ("2.3. Appendix-A.3.pdf", 6),
            ],
        )


class OutlineTests(unittest.TestCase):
    def test_numbering_formats_and_subsections(self):
        with PdfWriter() as writer:
            for _ in range(10):
                writer.add_blank_page(width=200, height=300)
            writer.add_outline_item("Contents", 0)
            writer.add_outline_item("1 First\x00", 1)
            writer.add_outline_item("1.1 Not a chapter", 2)
            writer.add_outline_item("Chapter 2: Second", 3)
            writer.add_outline_item("3. Third", 5)
            writer.add_outline_item("3.1 Flat subsection", 6)
            writer.add_outline_item("Appendix A: Math", 7)
            writer.add_outline_item("A.1 Appendix subsection", 7)
            writer.add_outline_item("References", 8)
            writer.add_outline_item("Index", 9)
            stream = io.BytesIO()
            writer.write(stream)
        reader = PdfReader(stream)
        sections = read_sections(reader)
        self.assertEqual(
            [(s.number, s.label, s.start) for s in sections],
            [
                (1, "Chapter-1", 1), (2, "Chapter-2", 3),
                (3, "Chapter-3", 5), (4, "Appendix-A", 7),
                (5, "References", 8), (6, "Index", 9),
            ],
        )

    def test_chapters_under_a_wrapper(self):
        with PdfWriter() as writer:
            for _ in range(3):
                writer.add_blank_page(width=200, height=300)
            parent = writer.add_outline_item("Book", 0)
            writer.add_outline_item("Chapter 1", 1, parent=parent)
            writer.add_outline_item("Chapter 2", 2, parent=parent)
            stream = io.BytesIO()
            writer.write(stream)
        self.assertEqual([s.start for s in read_sections(PdfReader(stream))], [1, 2])

    def test_incomplete_numbering_and_ambiguous_levels_are_rejected(self):
        for names in [("Chapter 2",), ("Chapter 1", "Chapter 3"),
                      ("Chapter 1", "Chapter 1")]:
            with self.subTest(names=names), PdfWriter() as writer:
                for number, name in enumerate(names):
                    writer.add_blank_page(width=200, height=300)
                    writer.add_outline_item(name, number)
                stream = io.BytesIO()
                writer.write(stream)
                with self.assertRaisesRegex(SplitError, "consecutive"):
                    read_sections(PdfReader(stream))
        with PdfWriter() as writer:
            writer.add_blank_page(width=200, height=300)
            writer.add_blank_page(width=200, height=300)
            parent = writer.add_outline_item("Chapter 1", 0)
            writer.add_outline_item("Chapter 2", 1, parent=parent)
            stream = io.BytesIO()
            writer.write(stream)
        with self.assertRaisesRegex(SplitError, "multiple bookmark levels"):
            read_sections(PdfReader(stream))

    def test_no_bookmarks_fails_instead_of_guessing(self):
        with PdfWriter() as writer:
            writer.add_blank_page(width=200, height=300)
            stream = io.BytesIO()
            writer.write(stream)
        with self.assertRaisesRegex(SplitError, "No numbered chapter bookmarks"):
            read_sections(PdfReader(stream))

    def test_back_matter_filenames(self):
        self.assertEqual(back_matter_label("A: Math"), "Appendix-A")
        self.assertEqual(back_matter_label("Appendix B: R"), "Appendix-B")
        self.assertEqual(back_matter_label("References"), "References")
        self.assertEqual(back_matter_label("Notes / solutions"), "Notes---solutions")
        with self.assertRaises(SplitError):
            back_matter_label("...")


class FileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.book = self.root / "Example Book"
        self.book.mkdir()
        self.source = self.book / "Example Book.PDF"
        make_book(self.source)

    def test_resolve_source_accepts_any_pdf_name(self):
        self.assertEqual(resolve_source(self.source), self.source)
        (self.book / "Second Book.pdf").touch()
        self.assertEqual(resolve_source(self.source), self.source)

    def test_folders_are_rejected_without_searching(self):
        pdf_folder = self.root / "Folder.pdf"
        pdf_folder.mkdir()
        for folder in [self.root, self.book, pdf_folder]:
            with self.subTest(folder=folder):
                with self.assertRaisesRegex(SplitError, "not a folder"):
                    resolve_source(folder)
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(main([str(self.book)]), 1)
        self.assertIn("Expected a PDF file, not a folder", stderr.getvalue())
        self.assertEqual(stdout.getvalue(), "")
        self.assertFalse((self.book / "chapters").exists())

    def test_missing_source_and_non_pdf_are_rejected(self):
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(SplitError, "does not exist"):
            resolve_source(empty / "missing.pdf")
        text = empty / "notes.txt"
        text.touch()
        with self.assertRaisesRegex(SplitError, "Not a PDF"):
            resolve_source(text)

    def test_cli_accepts_pdf_with_spaces_and_uppercase_extension(self):
        source = self.source.rename(self.book / "My Book.PDF")
        original = source.read_bytes()
        self.assertEqual(resolve_source(source), source)
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("split_book.py")), str(source)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = self.book / "chapters"
        self.assertTrue((output / "0. Chapter-0.pdf").is_file())
        self.assertTrue((output / "1.3. Chapter-1.3.pdf").is_file())
        self.assertEqual(source.read_bytes(), original)

    def test_cli_requires_pdf_path_even_for_dry_run(self):
        for options in [[], ["--dry-run"]]:
            with self.subTest(options=options):
                result = subprocess.run(
                    [sys.executable, str(Path(__file__).with_name("split_book.py")), *options],
                    cwd=self.book,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("required: source", result.stderr)
                self.assertEqual(result.stdout, "")
        self.assertFalse((self.book / "chapters").exists())

    def test_cli_accepts_relative_pdf_path_for_dry_run(self):
        result = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("split_book.py")),
                self.source.name,
                "--dry-run",
            ],
            cwd=self.book,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0. Chapter-0.pdf", result.stdout)
        self.assertFalse((self.book / "chapters").exists())

    def test_split_preserves_every_page_in_order_and_original_bytes(self):
        original = self.source.read_bytes()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main([str(self.source)]), 0)
        output = self.book / "chapters"
        with self.source.open("rb") as stream:
            reader = PdfReader(stream)
            parts = build_plan(len(reader.pages), read_sections(reader))
        self.assertEqual(
            {path.name for path in output.iterdir()}, {part.filename for part in parts}
        )
        widths = []
        for part in parts:
            with (output / part.filename).open("rb") as stream:
                reader = PdfReader(stream)
                self.assertEqual(len(reader.pages), part.page_count)
                widths.extend(int(page.mediabox.width) for page in reader.pages)
                entries = list(outline_entries(reader.outline))
                for index, (depth, entry) in enumerate(entries):
                    destination = reader.get_destination_page_number(entry)
                    if destination is None:
                        self.assertLess(index + 1, len(entries))
                        self.assertGreater(entries[index + 1][0], depth)
                    else:
                        self.assertIn(
                            destination, range(part.page_count)
                        )
        self.assertEqual(widths, list(range(200, 324)))
        self.assertEqual(self.source.read_bytes(), original)
        self.assertTrue((output / "3. Appendix-A.pdf").exists())
        self.assertTrue((output / "4. Index.pdf").exists())

    def test_dry_run_does_not_create_output(self):
        original = self.source.read_bytes()
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main([str(self.source), "--dry-run"]), 0)
        self.assertIn("0. Chapter-0.pdf: PDF pages 1-30 (30 pages)", stdout.getvalue())
        self.assertIn("1.3. Chapter-1.3.pdf: PDF pages 81-86 (6 pages)", stdout.getvalue())
        self.assertIn("Dry run only. No files were written.", stdout.getvalue())
        self.assertEqual(list(self.book.iterdir()), [self.source])
        self.assertEqual(self.source.read_bytes(), original)

    def test_dry_run_does_not_create_custom_output_parents(self):
        output = self.root / "new-folder" / "chapters"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(
                main([str(self.source), "--dry-run", "--output", str(output)]), 0
            )
        self.assertFalse(output.parent.exists())

    def test_existing_output_is_not_overwritten(self):
        output = self.book / "chapters"
        output.mkdir()
        sentinel = output / "keep.txt"
        sentinel.write_text("untouched")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(main([str(self.source)]), 1)
        self.assertIn("Nothing was overwritten", stderr.getvalue())
        self.assertEqual(list(output.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_text(), "untouched")

    def test_custom_output(self):
        output = self.root / "custom"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main([str(self.source), "--output", str(output)]), 0)
        self.assertTrue((output / "0. Chapter-0.pdf").exists())

    def test_failure_does_not_publish_partial_output(self):
        output = self.book / "chapters"
        with self.source.open("rb") as stream:
            reader = PdfReader(stream)
            with patch.object(PdfWriter, "write", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    write_parts(reader, [Part("1. Chapter-1.pdf", "First", 30, 55)], output)
        self.assertFalse(output.exists())
        self.assertEqual(list(self.book.iterdir()), [self.source])

    def test_encrypted_pdf_is_rejected_without_output(self):
        encrypted = self.root / "encrypted.pdf"
        with PdfWriter() as writer:
            writer.add_blank_page(width=200, height=300)
            writer.encrypt("password")
            writer.write(encrypted)
        with redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(main([str(encrypted)]), 1)
        self.assertIn("Encrypted PDFs", stderr.getvalue())
        self.assertFalse((self.root / "chapters").exists())


if __name__ == "__main__":
    unittest.main()

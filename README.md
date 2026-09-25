# PDF book splitter

Splits a local book PDF using its embedded table of contents (PDF bookmarks).
Everything is processed locally; the original PDF is never modified.

## Quick start (Windows PowerShell)

Requires Python 3.10 or newer and a PDF with numbered chapter bookmarks.

### 1. Download the script

```powershell
git clone https://github.com/AshwinKAshok/pdf-book-splitter.git
cd pdf-book-splitter
```

### 2. Install the dependency (once)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 3. Split your PDF

```powershell
.\.venv\Scripts\python.exe .\split_book.py "D:\Books\My Book.pdf"
```

**The PDF can have any filename; no renaming is needed.**
Keep quotes around paths with spaces.

The results appear in a new `chapters` folder beside your PDF. Your original
file is not changed.

If `pypdf` is already installed in the Python environment you are using, the
command is simply:

```powershell
python .\split_book.py "D:\Books\My Book.pdf"
```

Use `python` explicitly rather than relying on a Windows `.py` file association.

## Optional usage

Preview the split without creating files:

```powershell
.\.venv\Scripts\python.exe .\split_book.py "D:\Books\My Book.pdf" --dry-run
```

Choose another output folder (useful when splitting multiple PDFs in the same
folder or running the script again):

```powershell
.\.venv\Scripts\python.exe .\split_book.py "D:\Books\My Book.pdf" --output "D:\Books\My Book Chapters"
```

Existing output folders are never overwritten or merged.

### Automatic folder search

You can also pass a folder, or omit the argument to search the current folder.
The script searches subfolders for PDF files with any name, including `.PDF`
extensions:

```powershell
# Search a particular folder for a PDF.
.\.venv\Scripts\python.exe .\split_book.py "D:\Books\Example Book"

# Search the current folder and its subfolders.
.\.venv\Scripts\python.exe .\split_book.py
```

Generated `chapters` folders, hidden folders, Python virtual environments, and
Python cache folders are skipped. If no PDF or more than one PDF is found, the
script stops rather than guessing. Pass a specific PDF path when a folder
contains multiple books or PDFs in custom output folders.

## Splitting rules

- `0. Chapter-0.pdf` contains all pages before Chapter 1, including the cover,
  contents, and preface. It stays in one file, even above 25 pages. If Chapter 1
  starts on the very first PDF page, there is no front matter and no empty
  Chapter 0 file is created.
- A chapter of 25 pages or fewer is saved as `1. Chapter-1.pdf`, etc.
- A longer chapter is split into consecutive parts of at most 25 pages:
  `1.1. Chapter-1.1.pdf`, `1.2. Chapter-1.2.pdf`, etc.
  A 56-page chapter produces parts of 25, 25, and 6 pages.
- Appendices, references, and the index are preserved as separate sections,
  continuing the numeric ordering after the last chapter. For example, an
  appendix after Chapter 13 becomes `14. Appendix-A.pdf`.
  These sections also follow the 25-page limit.
- All ranges are consecutive and include every source page exactly once.
  Blank pages between sections stay with the preceding section.
- Pages are copied, not rendered as images: text, equations, and illustrations
  retain their original layout. Applicable bookmarks are imported into each part.
- Links to pages within the same part are retained. Links to pages in other
  parts are removed rather than left pointing to missing pages. A chapter
  bookmark whose start is in another part can remain as a non-clickable group
  for its subsections. Some pypdf versions print `Annotation sizes differ`
  warnings while rebuilding links; these do not indicate missing book pages.
- Each output PDF is reopened to check its page count. The output folder is
  published only after all files have been created successfully.

The printed page number can differ from its PDF position. Bookmark destinations
point directly to PDF pages, so no guessed offset is needed. The preview displays
**1-based PDF page positions**, not printed page numbers.

## Supported tables of contents

Chapter bookmarks must be consecutive starting at 1 and at the same outline
level, with titles such as `1: Title`, `1 Title`, `1. Title`, or `Chapter 1`.
Nested subsections are ignored. Later same-level bookmarks become back-matter
sections; subsection entries such as `13.1` and `A.1` are ignored.

This version does **not** infer chapters from a printed/scanned contents page
when chapter bookmarks are absent, and does not perform OCR. Missing, ambiguous,
out-of-order, or overlapping chapter destinations cause an explicit error rather
than a guessed split. Encrypted PDFs are not supported.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest -v
```

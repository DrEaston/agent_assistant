"""Extract recipe text from spreadsheets (multi-tab .xlsx, .csv/.tsv), Word (.docx), and text files.

Uses Python's standard library (zipfile, xml.etree.ElementTree, csv) with strict zip-bomb
and size bounds so untrusted uploads cannot exhaust memory or disk.
"""

import csv
import io
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

DOCUMENT_EXTENSIONS = {".xlsx", ".xls", ".csv", ".tsv", ".docx", ".txt", ".md"}
DOCUMENT_MIME_TYPES = {
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "text/csv",
    "text/tab-separated-values",
    "text/plain",
    "text/markdown",
}

MAX_SHEETS = 40
MAX_ROWS = 400
MAX_COLS = 30
MAX_XML_BYTES = 10_000_000
MAX_TOTAL_XML_BYTES = 25_000_000
MAX_DOC_CHARS = 30_000
MIN_TAB_NONSPACE_CHARS = 15

_GENERIC_SHEET_RE = re.compile(r"^sheet\s*\d+$", re.I)
_CELL_COL_RE = re.compile(r"^([A-Za-z]+)")


class UnsupportedRecipeDocument(ValueError):
    """Raised when an uploaded spreadsheet or document cannot be read as recipe text."""


def is_recipe_document(filename, content_type=""):
    ext = Path(filename or "").suffix.lower()
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    return ext in DOCUMENT_EXTENSIONS or mime in DOCUMENT_MIME_TYPES


def _col_index(cell_ref):
    match = _CELL_COL_RE.match(cell_ref or "")
    if not match:
        return None
    idx = 0
    for ch in match.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _local(tag):
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _read_zip_member(zf, name, budget):
    info = zf.getinfo(name)
    if info.file_size > MAX_XML_BYTES or budget["used"] + info.file_size > MAX_TOTAL_XML_BYTES:
        raise UnsupportedRecipeDocument("This spreadsheet or document is too large to safely unpack.")
    raw = zf.read(name)
    budget["used"] += len(raw)
    if len(raw) > MAX_XML_BYTES or budget["used"] > MAX_TOTAL_XML_BYTES:
        raise UnsupportedRecipeDocument("This spreadsheet or document is too large to safely unpack.")
    return raw


def _format_number_text(value):
    text = str(value or "").strip()
    if re.fullmatch(r"-?\d+\.0+", text):
        return text.split(".", 1)[0]
    return text


def _parse_shared_strings(zf, budget):
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(_read_zip_member(zf, "xl/sharedStrings.xml", budget))
    strings = []
    for si in root:
        if _local(si.tag) != "si":
            continue
        parts = [elem.text or "" for elem in si.iter() if _local(elem.tag) == "t"]
        strings.append("".join(parts))
    return strings


def _workbook_sheets(zf, budget):
    names = set(zf.namelist())
    if "xl/workbook.xml" not in names:
        raise UnsupportedRecipeDocument("This .xlsx file is missing its workbook index.")
    wb_root = ET.fromstring(_read_zip_member(zf, "xl/workbook.xml", budget))
    rels = {}
    if "xl/_rels/workbook.xml.rels" in names:
        rels_root = ET.fromstring(_read_zip_member(zf, "xl/_rels/workbook.xml.rels", budget))
        for rel in rels_root:
            if _local(rel.tag) != "Relationship":
                continue
            rid = rel.attrib.get("Id")
            target = (rel.attrib.get("Target") or "").lstrip("/")
            if rid and target:
                if not target.startswith("xl/"):
                    target = f"xl/{target}"
                rels[rid] = target

    sheets = []
    for elem in wb_root.iter():
        if _local(elem.tag) != "sheet":
            continue
        title = (elem.attrib.get("name") or "").strip()
        rid = ""
        for k, v in elem.attrib.items():
            if _local(k) == "id":
                rid = v
                break
        target = rels.get(rid, "")
        if target in names:
            sheets.append((title or f"Sheet {len(sheets) + 1}", target))
    if not sheets:
        fallback = sorted(n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
        sheets = [(f"Sheet {i + 1}", path) for i, path in enumerate(fallback)]
    return sheets[:MAX_SHEETS]


def _extract_sheet_lines(xml_bytes, shared_strings):
    root = ET.fromstring(xml_bytes)
    lines = []
    for row in root.iter():
        if _local(row.tag) != "row":
            continue
        if len(lines) >= MAX_ROWS:
            break
        cells = {}
        fallback_col = 0
        for cell in row:
            if _local(cell.tag) != "c":
                continue
            col = _col_index(cell.attrib.get("r", ""))
            if col is None:
                col = fallback_col
            fallback_col = col + 1
            if col >= MAX_COLS:
                continue
            cell_type = cell.attrib.get("t", "")
            value = ""
            if cell_type == "inlineStr":
                value = "".join(e.text or "" for e in cell.iter() if _local(e.tag) == "t")
            elif cell_type == "e":
                continue
            else:
                v_elem = next((e for e in cell if _local(e.tag) == "v"), None)
                if v_elem is None or v_elem.text is None:
                    continue
                raw_v = v_elem.text
                if cell_type == "s":
                    try:
                        value = shared_strings[int(raw_v)]
                    except (ValueError, IndexError):
                        value = ""
                elif cell_type == "b":
                    value = "TRUE" if raw_v == "1" else "FALSE"
                elif cell_type == "str":
                    value = raw_v
                else:
                    value = _format_number_text(raw_v)
            cleaned = re.sub(r"\s+", " ", value).strip()
            if cleaned:
                cells[col] = cleaned
        if not cells:
            continue
        max_col = max(cells)
        row_values = [cells.get(c, "") for c in range(max_col + 1)]
        while row_values and not row_values[-1]:
            row_values.pop()
        non_empty = [v for v in row_values if v]
        if len(non_empty) == 1:
            lines.append(non_empty[0])
        else:
            lines.append(" | ".join(row_values))
    return lines


def _extract_xlsx(raw_bytes, stem):
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as exc:
        raise UnsupportedRecipeDocument(
            "This Excel file could not be opened (make sure it is an unencrypted .xlsx workbook)."
        ) from exc

    budget = {"used": 0}
    with zf:
        shared_strings = _parse_shared_strings(zf, budget)
        sheets = _workbook_sheets(zf, budget)
        extracted = []
        for sheet_name, path in sheets:
            try:
                lines = _extract_sheet_lines(_read_zip_member(zf, path, budget), shared_strings)
            except ET.ParseError:
                continue
            body = "\n".join(lines).strip()
            if len(re.sub(r"\s+", "", body)) < MIN_TAB_NONSPACE_CHARS:
                continue
            use_stem = len(sheets) == 1 and _GENERIC_SHEET_RE.match(sheet_name)
            label = stem if use_stem else (f"{stem} - {sheet_name}" if _GENERIC_SHEET_RE.match(sheet_name) else sheet_name)
            text = f"Spreadsheet workbook: {stem}\nWorksheet tab: {sheet_name}\n\n{body}"[:MAX_DOC_CHARS]
            extracted.append((label[:140], text, "spreadsheet"))
    if not extracted:
        raise UnsupportedRecipeDocument("No non-empty recipe tabs were found in this Excel workbook.")
    return extracted


def _extract_docx(raw_bytes, stem):
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as exc:
        raise UnsupportedRecipeDocument("This Word document could not be opened as a .docx file.") from exc

    budget = {"used": 0}
    with zf:
        if "word/document.xml" not in zf.namelist():
            raise UnsupportedRecipeDocument("This .docx file is missing document text.")
        try:
            root = ET.fromstring(_read_zip_member(zf, "word/document.xml", budget))
        except ET.ParseError as exc:
            raise UnsupportedRecipeDocument("This .docx file contains unreadable XML.") from exc

    body = next((e for e in root if _local(e.tag) == "body"), root)
    lines = []
    for child in body:
        tag = _local(child.tag)
        if tag == "p":
            para = "".join(e.text or "" for e in child.iter() if _local(e.tag) == "t").strip()
            if para:
                lines.append(para)
        elif tag == "tbl":
            for tr in child:
                if _local(tr.tag) != "tr":
                    continue
                row_cells = []
                for tc in tr:
                    if _local(tc.tag) != "tc":
                        continue
                    cell_text = " ".join(
                        "".join(e.text or "" for e in p.iter() if _local(e.tag) == "t").strip()
                        for p in tc
                        if _local(p.tag) == "p"
                    ).strip()
                    row_cells.append(re.sub(r"\s+", " ", cell_text))
                while row_cells and not row_cells[-1]:
                    row_cells.pop()
                non_empty = [c for c in row_cells if c]
                if len(non_empty) == 1:
                    lines.append(non_empty[0])
                elif non_empty:
                    lines.append(" | ".join(row_cells))
    text = "\n".join(lines).strip()[:MAX_DOC_CHARS]
    if len(re.sub(r"\s+", "", text)) < MIN_TAB_NONSPACE_CHARS:
        raise UnsupportedRecipeDocument("No readable recipe text was found in this Word document.")
    return [(stem[:140], text, "document")]


def _decode_text(raw_bytes):
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _extract_delimited(raw_bytes, stem, delimiter):
    decoded = _decode_text(raw_bytes)
    lines = []
    for row in csv.reader(io.StringIO(decoded), delimiter=delimiter):
        if len(lines) >= MAX_ROWS:
            break
        cleaned = [re.sub(r"\s+", " ", cell).strip() for cell in row[:MAX_COLS]]
        while cleaned and not cleaned[-1]:
            cleaned.pop()
        non_empty = [c for c in cleaned if c]
        if len(non_empty) == 1:
            lines.append(non_empty[0])
        elif non_empty:
            lines.append(" | ".join(cleaned))
    text = "\n".join(lines).strip()[:MAX_DOC_CHARS]
    if len(re.sub(r"\s+", "", text)) < MIN_TAB_NONSPACE_CHARS:
        raise UnsupportedRecipeDocument("This spreadsheet file did not contain readable recipe text.")
    return [(stem[:140], text, "spreadsheet")]


def _extract_plain_text(raw_bytes, stem):
    text = _decode_text(raw_bytes).strip()[:MAX_DOC_CHARS]
    if len(re.sub(r"\s+", "", text)) < MIN_TAB_NONSPACE_CHARS:
        raise UnsupportedRecipeDocument("This text file was too short to contain a recipe.")
    return [(stem[:140], text, "document")]


def extract_recipe_documents(raw_bytes, filename="", content_type=""):
    """Return [(label, extracted_text, layout), ...] for an uploaded spreadsheet or document."""
    ext = Path(filename or "").suffix.lower()
    stem = (Path(filename or "recipe").stem or "Recipe").strip()
    mime = (content_type or "").split(";", 1)[0].strip().lower()

    if ext == ".xls" or mime == "application/vnd.ms-excel":
        if ext != ".csv" and mime != "text/csv":
            raise UnsupportedRecipeDocument(
                f"{Path(filename).name} is an older .xls spreadsheet. Save it as .xlsx in Excel or Google Sheets and upload again."
            )
    if ext == ".xlsx" or mime == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
        return _extract_xlsx(raw_bytes, stem)
    if ext == ".docx" or mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        return _extract_docx(raw_bytes, stem)
    if ext == ".csv" or mime == "text/csv":
        return _extract_delimited(raw_bytes, stem, ",")
    if ext == ".tsv" or mime == "text/tab-separated-values":
        return _extract_delimited(raw_bytes, stem, "\t")
    if ext in {".txt", ".md"} or mime in {"text/plain", "text/markdown"}:
        return _extract_plain_text(raw_bytes, stem)
    raise UnsupportedRecipeDocument(f"{Path(filename or 'This file').name} is not a supported recipe document format.")

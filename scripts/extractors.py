"""Local, read-only reference document extraction helpers.

The module deliberately performs no network access and never prints extracted
content.  Optional third-party readers are imported lazily so that importing
this module remains possible even when support for a particular format is not
installed.
"""

from __future__ import annotations

import csv
import codecs
import io
import json
import os
import posixpath
import re
import stat
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree


@dataclass(slots=True)
class ExtractionResult:
    """The text and non-fatal diagnostics extracted from one local file."""

    path: Path
    text: str
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


SUPPORTED_EXTENSIONS = frozenset(
    {
        ".md",
        ".markdown",
        ".txt",
        ".text",
        ".json",
        ".jsonl",
        ".csv",
        ".tsv",
        ".html",
        ".htm",
        ".xml",
        ".pdf",
        ".docx",
        ".xlsx",
        ".xlsm",
        ".xls",
        ".pptx",
        ".hwpx",
        ".hwp",
        ".rtf",
    }
)

_MAX_FILE_BYTES = 100 * 1024 * 1024
_MAX_ARCHIVE_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
_MAX_ARCHIVE_MEMBERS = 2_000
_MAX_ARCHIVE_RATIO = 1_000
_MAX_SPREADSHEET_CELLS = 1_000_000
_MAX_SPREADSHEET_ROWS = 100_000
_MAX_SPREADSHEET_COLUMNS = 16_384

_EXCLUDED_DIRECTORY_NAMES = {
    "output",
    "outputs",
    "generated",
    "generateddocuments",
    "result",
    "results",
    "work",
    "working",
    "workspace",
    "temp",
    "tmp",
    "cache",
    "작업",
    "작업폴더",
    "작성서류",
    "생성서류",
    "생성문서",
    "출력",
    "출력물",
    "결과",
    "처리결과",
    "임시",
}

_TEMPORARY_SUFFIXES = {
    ".tmp",
    ".temp",
    ".part",
    ".bak",
    ".swp",
    ".swo",
    ".crdownload",
}


def _normalise_directory_name(name: str) -> str:
    return re.sub(r"[\s_.-]+", "", name.casefold())


_NORMALISED_EXCLUDED_DIRECTORIES = {
    _normalise_directory_name(name) for name in _EXCLUDED_DIRECTORY_NAMES
}


def _clean_text(value: str) -> str:
    value = value.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    value = "".join(
        char
        for char in value
        if char in {"\n", "\t"} or ord(char) >= 32 or char == "\ufeff"
    )
    value = value.lstrip("\ufeff")
    value = re.sub(r"[ \t]+\n", "\n", value)
    value = re.sub(r"\n[ \t]+", "\n", value)
    value = re.sub(r"\n{4,}", "\n\n\n", value)
    return value.strip()


def _single_line(value: Any) -> str:
    text = _format_scalar(value)
    return re.sub(r"\s*\n\s*", " ", text).strip()


def _format_scalar(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return str(value)


def _decode_bytes(data: bytes) -> tuple[str, list[str], str]:
    warnings: list[str] = []
    bom_candidates = (
        (b"\xef\xbb\xbf", "utf-8-sig"),
        (b"\xff\xfe\x00\x00", "utf-32"),
        (b"\x00\x00\xfe\xff", "utf-32"),
        (b"\xff\xfe", "utf-16"),
        (b"\xfe\xff", "utf-16"),
    )
    for bom, encoding in bom_candidates:
        if data.startswith(bom):
            return data.decode(encoding), warnings, encoding

    # A high NUL-byte ratio is a useful hint for BOM-less UTF-16 exports.
    sample = data[:4_096]
    if sample and sample.count(b"\x00") / len(sample) > 0.20:
        for encoding in ("utf-16-le", "utf-16-be"):
            try:
                decoded = data.decode(encoding)
                warnings.append(f"BOM 없는 {encoding} 인코딩으로 추정했습니다.")
                return decoded, warnings, encoding
            except UnicodeDecodeError:
                continue

    for encoding in ("utf-8", "cp949", "euc-kr"):
        try:
            decoded = data.decode(encoding)
            if encoding != "utf-8":
                warnings.append(f"{encoding.upper()} 인코딩을 UTF-8 텍스트로 변환했습니다.")
            return decoded, warnings, encoding
        except UnicodeDecodeError:
            continue

    try:
        import chardet  # type: ignore[import-untyped]

        detected = chardet.detect(data)
        encoding = str(detected.get("encoding") or "").strip()
        confidence = float(detected.get("confidence") or 0.0)
        if encoding and confidence >= 0.60:
            decoded = data.decode(encoding)
            warnings.append(
                f"인코딩을 {encoding}(신뢰도 {confidence:.0%})로 추정했습니다."
            )
            return decoded, warnings, encoding
    except (ImportError, LookupError, UnicodeError, ValueError):
        pass

    warnings.append("인코딩을 확정할 수 없어 손실 가능성이 있는 대체 문자로 읽었습니다.")
    return data.decode("utf-8", errors="replace"), warnings, "utf-8-replace"


def _read_decoded(path: Path) -> tuple[str, list[str], dict[str, Any]]:
    text, warnings, encoding = _decode_bytes(path.read_bytes())
    return text, warnings, {"encoding": encoding}


def _extract_plain_text(path: Path) -> tuple[str, list[str], dict[str, Any]]:
    return _read_decoded(path)


def _extract_json(path: Path) -> tuple[str, list[str], dict[str, Any]]:
    source, warnings, metadata = _read_decoded(path)
    extension = path.suffix.casefold()
    try:
        if extension == ".jsonl":
            values = [json.loads(line) for line in source.splitlines() if line.strip()]
            metadata["record_count"] = len(values)
            text = "\n".join(
                json.dumps(value, ensure_ascii=False, sort_keys=True) for value in values
            )
        else:
            value = json.loads(source)
            text = json.dumps(value, ensure_ascii=False, indent=2)
            metadata["root_type"] = type(value).__name__
        return text, warnings, metadata
    except (json.JSONDecodeError, TypeError, ValueError) as error:
        warnings.append(
            f"JSON 구문 분석에 실패해 원문 텍스트로 사용합니다({type(error).__name__})."
        )
        metadata["json_valid"] = False
        return source, warnings, metadata


def _extract_delimited(path: Path) -> tuple[str, list[str], dict[str, Any]]:
    source, warnings, metadata = _read_decoded(path)
    delimiter = "\t" if path.suffix.casefold() == ".tsv" else ","
    if path.suffix.casefold() == ".csv" and source.strip():
        try:
            delimiter = csv.Sniffer().sniff(source[:16_384], delimiters=",;\t|").delimiter
        except csv.Error:
            pass

    rows: list[list[str]] = []
    try:
        reader = csv.reader(io.StringIO(source, newline=""), delimiter=delimiter)
        for row in reader:
            rows.append([_single_line(cell) for cell in row])
    except csv.Error as error:
        warnings.append(
            f"구분자 표 분석에 실패해 원문을 사용합니다({type(error).__name__})."
        )
        return source, warnings, metadata

    metadata.update(
        {
            "delimiter": "TAB" if delimiter == "\t" else delimiter,
            "row_count": len(rows),
            "max_column_count": max((len(row) for row in rows), default=0),
        }
    )
    return "\n".join("\t".join(row) for row in rows), warnings, metadata


class _FallbackHTMLTextParser(HTMLParser):
    _BLOCK_TAGS = {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "caption",
        "div",
        "dl",
        "dt",
        "dd",
        "figcaption",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "tr",
        "ul",
    }
    _SKIP_TAGS = {"script", "style", "noscript", "template", "svg"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.casefold()
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0:
            if tag in self._BLOCK_TAGS:
                self.parts.append("\n")
            elif tag in {"td", "th"}:
                self.parts.append("\t")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.casefold()
        if tag in self._SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and tag in self._BLOCK_TAGS | {"td", "th"}:
            self.parts.append("\n" if tag in self._BLOCK_TAGS else "\t")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self.parts.append(data)


def _extract_html(path: Path) -> tuple[str, list[str], dict[str, Any]]:
    source, warnings, metadata = _read_decoded(path)
    try:
        from bs4 import BeautifulSoup  # type: ignore[import-untyped]

        soup = BeautifulSoup(source, "html.parser")
        for unwanted in soup(["script", "style", "noscript", "template", "svg"]):
            unwanted.decompose()
        text = soup.get_text("\n", strip=True)
        metadata["parser"] = "beautifulsoup"
    except ImportError:
        parser = _FallbackHTMLTextParser()
        parser.feed(source)
        parser.close()
        text = "".join(parser.parts)
        metadata["parser"] = "html.parser"
        warnings.append("BeautifulSoup이 없어 기본 HTML 텍스트 추출기를 사용했습니다.")
    return text, warnings, metadata


def _xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1]


def _reject_unsafe_xml(data: bytes) -> None:
    # Removing NUL bytes also exposes ASCII markup in UTF-16 XML so a BOM-less
    # document cannot bypass the DTD/entity guard merely through its encoding.
    lowered = data.lower().replace(b"\x00", b"")
    if b"<!doctype" in lowered or b"<!entity" in lowered:
        raise ValueError("DTD/ENTITY가 포함된 XML은 안전을 위해 처리하지 않습니다.")


def _extract_xml(path: Path) -> tuple[str, list[str], dict[str, Any]]:
    data = path.read_bytes()
    _reject_unsafe_xml(data)
    root = ElementTree.fromstring(data)
    lines: list[str] = []
    element_count = 0
    for element in root.iter():
        element_count += 1
        tag = _xml_local_name(str(element.tag))
        attributes = " ".join(
            f"{_xml_local_name(str(key))}={_single_line(value)}"
            for key, value in element.attrib.items()
        )
        direct_text = _single_line(element.text or "")
        tail_text = _single_line(element.tail or "")
        values = " ".join(
            part for part in (attributes, direct_text, tail_text) if part
        )
        if values:
            lines.append(f"{tag}: {values}")
    metadata = {"root_tag": _xml_local_name(str(root.tag)), "element_count": element_count}
    if not lines:
        return "", ["XML에서 추출할 텍스트를 찾지 못했습니다."], metadata
    return "\n".join(lines), [], metadata


def _extract_pdf(path: Path) -> tuple[str, list[str], dict[str, Any]]:
    warnings: list[str] = []
    try:
        from pypdf import PdfReader  # type: ignore[import-untyped]
    except ImportError:
        return "", ["PDF 추출에 필요한 pypdf가 설치되어 있지 않습니다."], {}

    reader = PdfReader(str(path), strict=False)
    if reader.is_encrypted:
        try:
            result = reader.decrypt("")
        except Exception as error:  # pypdf raises several backend-specific errors.
            return "", [f"암호화된 PDF를 열 수 없습니다({type(error).__name__})."], {
                "encrypted": True
            }
        if not result:
            return "", ["암호화된 PDF는 암호를 해제한 뒤 다시 시도해 주세요."], {
                "encrypted": True
            }
        warnings.append("빈 암호로 열린 PDF입니다. 추출 내용을 확인해 주세요.")

    pages: list[str] = []
    empty_pages: list[int] = []
    for page_number, page in enumerate(reader.pages, start=1):
        try:
            page_text = _clean_text(page.extract_text() or "")
        except Exception as error:  # Keep the other pages usable.
            page_text = ""
            warnings.append(
                f"PDF {page_number}쪽 텍스트 추출에 실패했습니다({type(error).__name__})."
            )
        if page_text:
            pages.append(f"[페이지 {page_number}]\n{page_text}")
        else:
            empty_pages.append(page_number)

    page_count = len(reader.pages)
    compact_character_count = sum(len(re.sub(r"\s+", "", page)) for page in pages)
    if page_count and (not pages or compact_character_count < page_count * 20):
        warnings.append(
            "PDF에서 추출된 글자가 거의 없습니다. 스캔 문서라면 OCR 처리 후 다시 시도해 주세요."
        )
    elif empty_pages:
        page_list = ", ".join(map(str, empty_pages[:20]))
        suffix = " 외" if len(empty_pages) > 20 else ""
        warnings.append(f"텍스트가 없는 PDF 페이지: {page_list}{suffix}")

    metadata = {
        "page_count": page_count,
        "pages_with_text": len(pages),
        "encrypted": bool(reader.is_encrypted),
    }
    return "\n\n".join(pages), warnings, metadata


def _iter_docx_blocks(document: Any) -> Iterable[tuple[str, Any]]:
    from docx.oxml.table import CT_Tbl  # type: ignore[import-untyped]
    from docx.oxml.text.paragraph import CT_P  # type: ignore[import-untyped]
    from docx.table import Table  # type: ignore[import-untyped]
    from docx.text.paragraph import Paragraph  # type: ignore[import-untyped]

    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            yield "paragraph", Paragraph(child, document)
        elif isinstance(child, CT_Tbl):
            yield "table", Table(child, document)


def _extract_docx(path: Path) -> tuple[str, list[str], dict[str, Any]]:
    _preflight_zip_container(path)
    try:
        from docx import Document  # type: ignore[import-untyped]
    except ImportError:
        return "", ["DOCX 추출에 필요한 python-docx가 설치되어 있지 않습니다."], {}

    document = Document(str(path))
    parts: list[str] = []
    paragraph_count = 0
    table_count = 0
    for kind, block in _iter_docx_blocks(document):
        if kind == "paragraph":
            text = _clean_text(block.text or "")
            if text:
                parts.append(text)
                paragraph_count += 1
        else:
            rows: list[str] = []
            for row in block.rows:
                cells = [_single_line(cell.text) for cell in row.cells]
                if any(cells):
                    rows.append("\t".join(cells))
            if rows:
                table_count += 1
                parts.append(f"[표 {table_count}]\n" + "\n".join(rows))

    warnings = [] if parts else ["DOCX에서 문단이나 표 텍스트를 찾지 못했습니다."]
    return "\n\n".join(parts), warnings, {
        "paragraph_count": paragraph_count,
        "table_count": table_count,
    }


def _spreadsheet_row(values: Iterable[Any]) -> str:
    rendered = [_single_line(value) for value in values]
    while rendered and not rendered[-1]:
        rendered.pop()
    return "\t".join(rendered)


def _extract_xlsx(path: Path) -> tuple[str, list[str], dict[str, Any]]:
    _preflight_xlsx_container(path)
    try:
        import openpyxl  # type: ignore[import-untyped]
    except ImportError:
        return "", ["XLSX/XLSM 추출에 필요한 openpyxl이 설치되어 있지 않습니다."], {}

    warnings: list[str] = []
    workbook = openpyxl.load_workbook(
        filename=str(path), read_only=True, data_only=False, keep_links=False
    )
    try:
        parts: list[str] = []
        sheet_metadata: list[dict[str, Any]] = []
        for worksheet in workbook.worksheets:
            try:
                reported_dimension = worksheet.calculate_dimension()
            except (TypeError, ValueError):
                reported_dimension = "unknown"

            # Read-only worksheets trust the producer's <dimension ref>. Some
            # valid exporters incorrectly write A1:A1, silently hiding later
            # rows/cells unless the cached dimensions are reset first.
            reset_dimensions = getattr(worksheet, "reset_dimensions", None)
            if callable(reset_dimensions):
                reset_dimensions()

            rows: list[str] = []
            processed_cells = 0
            processed_rows = 0
            truncated = False
            for yielded_row_number, values in enumerate(
                worksheet.iter_rows(values_only=True), start=1
            ):
                # Count yielded row positions independently. A hostile sheet
                # can put one cell at a huge row coordinate, causing openpyxl
                # to yield empty tuples for every missing row.
                if yielded_row_number > _MAX_SPREADSHEET_ROWS:
                    truncated = True
                    break
                processed_rows = yielded_row_number
                remaining_cells = _MAX_SPREADSHEET_CELLS - processed_cells
                if remaining_cells <= 0:
                    truncated = True
                    break
                if len(values) > remaining_cells:
                    values = values[:remaining_cells]
                    truncated = True
                processed_cells += len(values)
                rendered = _spreadsheet_row(values)
                if rendered:
                    rows.append(rendered)
                if truncated:
                    break
            if truncated:
                warnings.append(
                    f"시트 '{worksheet.title}'은 안전 한도 "
                    f"{_MAX_SPREADSHEET_ROWS:,}행/{_MAX_SPREADSHEET_CELLS:,}셀까지만 추출했습니다."
                )
            if rows:
                parts.append(f"[시트: {worksheet.title}]\n" + "\n".join(rows))
            sheet_metadata.append(
                {
                    "name": worksheet.title,
                    "nonempty_row_count": len(rows),
                    "hidden": worksheet.sheet_state != "visible",
                    "reported_dimension": reported_dimension,
                    "processed_row_count": processed_rows,
                    "processed_cell_count": processed_cells,
                }
            )
        if not parts:
            warnings.append("XLSX/XLSM에서 값이 있는 셀을 찾지 못했습니다.")
        return "\n\n".join(parts), warnings, {
            "sheet_count": len(workbook.worksheets),
            "sheets": sheet_metadata,
        }
    finally:
        workbook.close()


def _format_xlrd_cell(cell: Any, datemode: int, xlrd_module: Any) -> str:
    if cell.ctype in (xlrd_module.XL_CELL_EMPTY, xlrd_module.XL_CELL_BLANK):
        return ""
    if cell.ctype == xlrd_module.XL_CELL_DATE:
        try:
            return xlrd_module.xldate_as_datetime(cell.value, datemode).isoformat(
                sep=" ", timespec="seconds"
            )
        except (OverflowError, ValueError):
            return str(cell.value)
    if cell.ctype == xlrd_module.XL_CELL_BOOLEAN:
        return "TRUE" if cell.value else "FALSE"
    if cell.ctype == xlrd_module.XL_CELL_ERROR:
        return f"#ERROR({cell.value})"
    if cell.ctype == xlrd_module.XL_CELL_NUMBER and float(cell.value).is_integer():
        return str(int(cell.value))
    return _single_line(cell.value)


def _extract_xls(path: Path) -> tuple[str, list[str], dict[str, Any]]:
    try:
        import xlrd  # type: ignore[import-untyped]
    except ImportError:
        return "", ["XLS 추출에 필요한 xlrd가 설치되어 있지 않습니다."], {}

    warnings: list[str] = []
    workbook = xlrd.open_workbook(str(path), on_demand=True)
    try:
        parts: list[str] = []
        sheets: list[dict[str, Any]] = []
        for sheet_name in workbook.sheet_names():
            worksheet = workbook.sheet_by_name(sheet_name)
            row_limit = worksheet.nrows
            if worksheet.ncols and worksheet.nrows * worksheet.ncols > _MAX_SPREADSHEET_CELLS:
                row_limit = max(1, _MAX_SPREADSHEET_CELLS // worksheet.ncols)
                warnings.append(
                    f"시트 '{sheet_name}'의 사용 범위가 너무 커 앞 {row_limit}행만 추출했습니다."
                )
            rows: list[str] = []
            for row_index in range(row_limit):
                rendered = "\t".join(
                    _format_xlrd_cell(
                        worksheet.cell(row_index, column_index), workbook.datemode, xlrd
                    )
                    for column_index in range(worksheet.ncols)
                ).rstrip("\t")
                if rendered:
                    rows.append(rendered)
            if rows:
                parts.append(f"[시트: {sheet_name}]\n" + "\n".join(rows))
            sheets.append({"name": sheet_name, "nonempty_row_count": len(rows)})
        if not parts:
            warnings.append("XLS에서 값이 있는 셀을 찾지 못했습니다.")
        return "\n\n".join(parts), warnings, {
            "sheet_count": len(sheets),
            "sheets": sheets,
        }
    finally:
        workbook.release_resources()


def _pptx_shape_text(shape: Any) -> list[str]:
    values: list[str] = []
    if getattr(shape, "shape_type", None) == 6:  # MSO_SHAPE_TYPE.GROUP
        for child in shape.shapes:
            values.extend(_pptx_shape_text(child))
        return values

    if getattr(shape, "has_text_frame", False):
        for paragraph in shape.text_frame.paragraphs:
            text = _clean_text(paragraph.text or "")
            if text:
                values.append(text)
    if getattr(shape, "has_table", False):
        table_rows: list[str] = []
        for row in shape.table.rows:
            cells = [_single_line(cell.text) for cell in row.cells]
            if any(cells):
                table_rows.append("\t".join(cells))
        if table_rows:
            values.append("\n".join(table_rows))
    return values


def _extract_pptx(path: Path) -> tuple[str, list[str], dict[str, Any]]:
    _preflight_zip_container(path)
    try:
        from pptx import Presentation  # type: ignore[import-untyped]
    except ImportError:
        return "", ["PPTX 추출에 필요한 python-pptx가 설치되어 있지 않습니다."], {}

    presentation = Presentation(str(path))
    slides: list[str] = []
    slides_with_text = 0
    for slide_number, slide in enumerate(presentation.slides, start=1):
        values: list[str] = []
        for shape in slide.shapes:
            values.extend(_pptx_shape_text(shape))
        if values:
            slides_with_text += 1
            slides.append(f"[슬라이드 {slide_number}]\n" + "\n".join(values))
    warnings = [] if slides else ["PPTX에서 텍스트나 표를 찾지 못했습니다."]
    return "\n\n".join(slides), warnings, {
        "slide_count": len(presentation.slides),
        "slides_with_text": slides_with_text,
    }


def _validate_zip_archive(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    members = archive.infolist()
    if len(members) > _MAX_ARCHIVE_MEMBERS:
        raise ValueError("압축 파일 항목 수가 안전 한도를 초과했습니다.")

    total_size = 0
    for member in members:
        member_path = Path(member.filename.replace("\\", "/"))
        if member_path.is_absolute() or ".." in member_path.parts:
            raise ValueError("루트 밖을 가리키는 압축 파일 항목을 차단했습니다.")
        unix_mode = (member.external_attr >> 16) & 0o170000
        if unix_mode == stat.S_IFLNK:
            raise ValueError("압축 파일의 심볼릭 항목을 차단했습니다.")
        total_size += member.file_size
        if total_size > _MAX_ARCHIVE_UNCOMPRESSED_BYTES:
            raise ValueError("압축 해제 예상 크기가 안전 한도를 초과했습니다.")
        if member.compress_size == 0:
            ratio = member.file_size if member.file_size else 1
        else:
            ratio = member.file_size / member.compress_size
        if ratio > _MAX_ARCHIVE_RATIO:
            raise ValueError("압축률이 비정상적으로 높은 항목을 차단했습니다.")
    return members


def _preflight_zip_container(path: Path) -> None:
    """Validate an OOXML ZIP before a third-party library expands its XML."""

    with zipfile.ZipFile(path) as archive:
        _validate_zip_archive(archive)


def _xlsx_column_index(column_letters: str) -> int:
    value = 0
    for character in column_letters.upper():
        if not ("A" <= character <= "Z"):
            raise ValueError("XLSX 셀 열 좌표가 올바르지 않습니다.")
        value = value * 26 + (ord(character) - ord("A") + 1)
    return value


def _validate_xlsx_worksheet(data: bytes) -> None:
    """Bound worksheet coordinates before openpyxl can allocate sparse rows."""

    _reject_unsafe_xml(data)
    cell_count = 0
    row_element_count = 0
    for event, element in ElementTree.iterparse(
        io.BytesIO(data), events=("start", "end")
    ):
        if event == "end":
            element.clear()
            continue
        local_name = _xml_local_name(str(element.tag)).casefold()
        if local_name == "row":
            row_element_count += 1
            if row_element_count > _MAX_SPREADSHEET_ROWS:
                raise ValueError("XLSX 시트의 행 수가 안전 한도를 초과했습니다.")
            row_reference = str(element.attrib.get("r") or "").strip()
            if row_reference:
                try:
                    row_index = int(row_reference)
                except ValueError as error:
                    raise ValueError("XLSX 행 좌표가 올바르지 않습니다.") from error
                if not 1 <= row_index <= _MAX_SPREADSHEET_ROWS:
                    raise ValueError("XLSX 행 좌표가 안전 한도를 초과했습니다.")
        elif local_name == "c":
            cell_count += 1
            if cell_count > _MAX_SPREADSHEET_CELLS:
                raise ValueError("XLSX 시트의 셀 수가 안전 한도를 초과했습니다.")
            cell_reference = str(element.attrib.get("r") or "").strip()
            if not cell_reference:
                continue
            match = re.fullmatch(r"([A-Za-z]{1,3})([1-9]\d*)", cell_reference)
            if not match:
                raise ValueError("XLSX 셀 좌표가 올바르지 않습니다.")
            column_index = _xlsx_column_index(match.group(1))
            row_index = int(match.group(2))
            if column_index > _MAX_SPREADSHEET_COLUMNS:
                raise ValueError("XLSX 열 좌표가 안전 한도를 초과했습니다.")
            if row_index > _MAX_SPREADSHEET_ROWS:
                raise ValueError("XLSX 셀의 행 좌표가 안전 한도를 초과했습니다.")


def _preflight_xlsx_container(path: Path) -> None:
    with zipfile.ZipFile(path) as archive:
        members = _validate_zip_archive(archive)
        worksheet_members = [
            member
            for member in members
            if member.filename.replace("\\", "/").casefold().startswith(
                "xl/worksheets/"
            )
            and member.filename.casefold().endswith(".xml")
            and "/_rels/" not in member.filename.replace("\\", "/").casefold()
        ]
        for member in worksheet_members:
            _validate_xlsx_worksheet(archive.read(member))


def _natural_section_key(name: str) -> tuple[int, str]:
    match = re.search(r"section(\d+)\.xml$", name, flags=re.IGNORECASE)
    return (int(match.group(1)) if match else 2**31 - 1, name.casefold())


def _hwpx_spine_sections(
    archive: zipfile.ZipFile, members: list[zipfile.ZipInfo]
) -> tuple[list[str], bool]:
    """Resolve HWPX body order from the authoritative content.hpf spine."""

    name_lookup = {
        member.filename.replace("\\", "/").casefold(): member.filename
        for member in members
    }
    content_name = next(
        (
            member.filename
            for member in members
            if re.search(
                r"(?:^|/)contents/content\.hpf$",
                member.filename.replace("\\", "/"),
                flags=re.IGNORECASE,
            )
        ),
        None,
    )
    if content_name is None:
        return [], False

    content_data = archive.read(content_name)
    _reject_unsafe_xml(content_data)
    root = ElementTree.fromstring(content_data)
    content_directory = posixpath.dirname(content_name.replace("\\", "/"))

    manifest: dict[str, str] = {}
    for element in root.iter():
        if _xml_local_name(str(element.tag)).casefold() != "item":
            continue
        attributes = {
            _xml_local_name(str(key)).casefold(): value
            for key, value in element.attrib.items()
        }
        item_id = str(attributes.get("id") or "").strip()
        href = str(attributes.get("href") or "").strip()
        if not item_id or not href:
            continue
        split_href = urlsplit(href)
        if split_href.scheme or split_href.netloc:
            continue
        normalised = posixpath.normpath(
            posixpath.join(content_directory, unquote(split_href.path))
        ).lstrip("./")
        actual_name = name_lookup.get(normalised.casefold())
        if actual_name and re.search(
            r"(?:^|/)contents/section\d+\.xml$",
            actual_name.replace("\\", "/"),
            flags=re.IGNORECASE,
        ):
            manifest[item_id] = actual_name

    ordered: list[str] = []
    seen: set[str] = set()
    for element in root.iter():
        if _xml_local_name(str(element.tag)).casefold() != "itemref":
            continue
        attributes = {
            _xml_local_name(str(key)).casefold(): value
            for key, value in element.attrib.items()
        }
        item_id = str(attributes.get("idref") or "").strip()
        section_name = manifest.get(item_id)
        if section_name and section_name.casefold() not in seen:
            seen.add(section_name.casefold())
            ordered.append(section_name)
    return ordered, True


def _hwpx_paragraph_text(paragraph: ElementTree.Element) -> str:
    values: list[str] = []

    def visit(element: ElementTree.Element, inside_text: bool = False) -> None:
        local_name = _xml_local_name(str(element.tag)).casefold()
        is_text_element = local_name in {"t", "text"}
        text_context = inside_text or is_text_element
        if is_text_element and element.text:
            values.append(element.text)
        elif local_name == "tab":
            values.append("\t")
        elif local_name in {"br", "linebreak"}:
            values.append("\n")
        elif local_name == "hyphen":
            values.append("-")
        elif local_name == "nbspace":
            values.append("\u00a0")
        elif local_name == "fwspace":
            values.append("\u3000")

        for child in element:
            visit(child, text_context)
            # In HWPX, text following an inline tab/line-break is stored in the
            # child's tail inside the surrounding hp:t element.
            if child.tail and text_context:
                values.append(child.tail)

    visit(paragraph)
    return _clean_text("".join(values))


def _extract_hwpx_section(data: bytes) -> list[str]:
    _reject_unsafe_xml(data)
    root = ElementTree.fromstring(data)
    paragraphs: list[str] = []
    for paragraph in root.iter():
        if _xml_local_name(str(paragraph.tag)).casefold() != "p":
            continue
        text = _hwpx_paragraph_text(paragraph)
        if text:
            paragraphs.append(text)
    if not paragraphs:
        fallback = _clean_text(" ".join(root.itertext()))
        if fallback:
            paragraphs.append(fallback)
    return paragraphs


def _extract_hwpx(path: Path) -> tuple[str, list[str], dict[str, Any]]:
    warnings: list[str] = []
    with zipfile.ZipFile(path) as archive:
        members = _validate_zip_archive(archive)
        section_names, has_spine = _hwpx_spine_sections(archive, members)
        order_source = "spine"
        if not section_names:
            section_names = sorted(
                (
                    member.filename
                    for member in members
                    if re.search(
                        r"(?:^|/)contents/section\d+\.xml$",
                        member.filename.replace("\\", "/"),
                        flags=re.IGNORECASE,
                    )
                ),
                key=_natural_section_key,
            )
            order_source = "filename"
            if has_spine and section_names:
                warnings.append(
                    "HWPX content.hpf spine에서 유효한 본문 순서를 찾지 못해 section 파일명 순서를 사용했습니다."
                )
        if not section_names:
            return "", ["HWPX 본문 section XML을 찾지 못했습니다."], {
                "section_count": 0,
                "section_order_source": order_source,
            }

        parts: list[str] = []
        paragraph_count = 0
        for section_number, section_name in enumerate(section_names, start=1):
            paragraphs = _extract_hwpx_section(archive.read(section_name))
            paragraph_count += len(paragraphs)
            if paragraphs:
                parts.append(f"[구역 {section_number}]\n" + "\n".join(paragraphs))
        if not parts:
            warnings.append("HWPX 본문에서 텍스트를 찾지 못했습니다.")
        return "\n\n".join(parts), warnings, {
            "section_count": len(section_names),
            "paragraph_count": paragraph_count,
            "section_order_source": order_source,
        }


def _decode_hwp_preview(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    # PrvText is normally UTF-16LE without a BOM.
    if len(data) % 2:
        data = data[:-1]
    return data.decode("utf-16-le", errors="replace")


def _extract_hwp(path: Path) -> tuple[str, list[str], dict[str, Any]]:
    try:
        import olefile  # type: ignore[import-untyped]
    except ImportError:
        return "", [
            "HWP의 PrvText 확인에 필요한 olefile이 없습니다. HWPX, DOCX 또는 PDF로 변환해 주세요."
        ], {"limited": True}

    try:
        compound = olefile.OleFileIO(str(path))
    except Exception as error:
        return "", [
            f"HWP OLE 문서를 열 수 없습니다({type(error).__name__}). HWPX, DOCX 또는 PDF로 변환해 주세요."
        ], {"limited": True}

    try:
        if not compound.exists("PrvText"):
            return "", [
                "HWP에 PrvText 미리보기 스트림이 없어 추출하지 못했습니다. HWPX, DOCX 또는 PDF로 변환해 주세요."
            ], {"limited": True, "preview_stream": False}
        data = compound.openstream("PrvText").read()
        text = _decode_hwp_preview(data)
        warnings = [
            "HWP PrvText 미리보기만 제한적으로 추출했습니다. 표·개체·본문 일부가 누락될 수 있으니 HWPX/DOCX/PDF 변환본을 권장합니다."
        ]
        if not _clean_text(text):
            warnings.append("HWP PrvText 스트림이 비어 있습니다.")
        return text, warnings, {
            "limited": True,
            "preview_stream": True,
            "preview_bytes": len(data),
        }
    finally:
        compound.close()


@dataclass
class _RtfState:
    ignored: bool = False
    unicode_skip_count: int = 1
    encoding: str = "cp1252"

    def clone(self) -> "_RtfState":
        return _RtfState(self.ignored, self.unicode_skip_count, self.encoding)


_RTF_DESTINATIONS = {
    "author",
    "background",
    "category",
    "colortbl",
    "comment",
    "company",
    "creatim",
    "datastore",
    "doccomm",
    "filetbl",
    "fonttbl",
    "footer",
    "footerf",
    "footerl",
    "footerr",
    "generator",
    "header",
    "headerf",
    "headerl",
    "headerr",
    "info",
    "keywords",
    "listtable",
    "listoverridetable",
    "manager",
    "nonshppict",
    "object",
    "operator",
    "pict",
    "printim",
    "private",
    "revtim",
    "stylesheet",
    "subject",
    "title",
    "xmlnstbl",
}

_RTF_SPECIAL_WORDS = {
    "bullet": "•",
    "cell": "\t",
    "emdash": "—",
    "emspace": "\u2003",
    "endash": "–",
    "enspace": "\u2002",
    "line": "\n",
    "lquote": "‘",
    "page": "\n\n",
    "par": "\n",
    "qmspace": "\u2005",
    "quote": "’",
    "rdblquote": "”",
    "row": "\n",
    "tab": "\t",
    "ldblquote": "“",
}


def _decode_rtf_ansi(data: str, encoding: str) -> str:
    try:
        return data.encode("latin-1").decode(encoding)
    except (LookupError, UnicodeDecodeError, UnicodeEncodeError):
        try:
            return data.encode("latin-1", errors="replace").decode(
                encoding, errors="replace"
            )
        except LookupError:
            return data.encode("latin-1", errors="replace").decode(
                "cp1252", errors="replace"
            )


def _basic_rtf_to_text(source: str) -> str:
    output: list[str] = []
    stack: list[_RtfState] = []
    state = _RtfState()
    unicode_fallback_remaining = 0
    index = 0
    length = len(source)

    while index < length:
        character = source[index]
        if character == "{":
            stack.append(state.clone())
            index += 1
            continue
        if character == "}":
            if stack:
                state = stack.pop()
            index += 1
            continue
        if character != "\\":
            end = index
            while end < length and source[end] not in "{}\\":
                end += 1
            plain = _decode_rtf_ansi(source[index:end], state.encoding)
            if unicode_fallback_remaining:
                skipped = min(unicode_fallback_remaining, len(plain))
                plain = plain[skipped:]
                unicode_fallback_remaining -= skipped
            if not state.ignored:
                output.append(plain)
            index = end
            continue

        index += 1
        if index >= length:
            break
        symbol = source[index]
        if symbol in "\\{}":
            if unicode_fallback_remaining:
                unicode_fallback_remaining -= 1
            elif not state.ignored:
                output.append(symbol)
            index += 1
            continue
        if symbol == "*":
            state.ignored = True
            index += 1
            continue
        if symbol == "'" and index + 2 < length:
            raw = bytearray()
            while (
                index + 2 < length
                and source[index] == "'"
                and re.fullmatch(r"[0-9a-fA-F]{2}", source[index + 1 : index + 3])
            ):
                raw.append(int(source[index + 1 : index + 3], 16))
                index += 3
                if index + 1 < length and source[index] == "\\" and source[index + 1] == "'":
                    index += 1
                else:
                    break
            decoded = _decode_rtf_ansi(bytes(raw).decode("latin-1"), state.encoding)
            if unicode_fallback_remaining:
                skipped = min(unicode_fallback_remaining, len(decoded))
                decoded = decoded[skipped:]
                unicode_fallback_remaining -= skipped
            if not state.ignored:
                output.append(decoded)
            continue
        if not symbol.isalpha():
            special_symbol = {"~": "\u00a0", "_": "\u2011", "-": ""}.get(symbol, "")
            if unicode_fallback_remaining:
                unicode_fallback_remaining -= 1
            elif special_symbol and not state.ignored:
                output.append(special_symbol)
            index += 1
            continue

        word_start = index
        while index < length and source[index].isalpha():
            index += 1
        word = source[word_start:index].casefold()
        sign = 1
        if index < length and source[index] == "-":
            sign = -1
            index += 1
        number_start = index
        while index < length and source[index].isdigit():
            index += 1
        parameter = (
            sign * int(source[number_start:index]) if index > number_start else None
        )
        if index < length and source[index] == " ":
            index += 1

        if word in _RTF_DESTINATIONS:
            state.ignored = True
            continue
        if word == "ansicpg" and parameter:
            candidate_encoding = f"cp{parameter}"
            try:
                codecs.lookup(candidate_encoding)
                state.encoding = candidate_encoding
            except LookupError:
                state.encoding = "cp1252"
            continue
        if word == "uc" and parameter is not None:
            state.unicode_skip_count = max(0, parameter)
            continue
        if word == "u" and parameter is not None:
            if not state.ignored:
                output.append(chr(parameter % 65_536))
            unicode_fallback_remaining = state.unicode_skip_count
            continue
        if word == "bin" and parameter and parameter > 0:
            index = min(length, index + parameter)
            continue
        if word in _RTF_SPECIAL_WORDS:
            if unicode_fallback_remaining:
                unicode_fallback_remaining -= 1
            elif not state.ignored:
                output.append(_RTF_SPECIAL_WORDS[word])

    combined = "".join(output)
    try:
        combined = combined.encode("utf-16-le", errors="surrogatepass").decode(
            "utf-16-le", errors="replace"
        )
    except UnicodeError:
        pass
    return combined


def _extract_rtf(path: Path) -> tuple[str, list[str], dict[str, Any]]:
    raw = path.read_bytes()
    signature_probe = raw.lstrip(b"\xef\xbb\xbf\x00\x09\x0a\x0d\x20")[:16].lower()
    if not signature_probe.startswith(b"{\\rtf"):
        return "", [
            "RTF 시그니처를 찾지 못했습니다. 확장자만 RTF로 바꾼 파일인지 확인해 주세요."
        ], {"parser": "none", "signature_valid": False}
    source = raw.decode("latin-1", errors="replace")
    try:
        from striprtf.striprtf import rtf_to_text  # type: ignore[import-untyped]

        text = rtf_to_text(source)
        return text, [], {"parser": "striprtf"}
    except ImportError:
        text = _basic_rtf_to_text(source)
        return text, [
            "striprtf가 없어 기본 RTF 추출기를 사용했습니다. 복잡한 표·개체·서식은 누락될 수 있습니다."
        ], {"parser": "basic"}


_Extractor = Callable[[Path], tuple[str, list[str], dict[str, Any]]]

_EXTRACTORS: dict[str, _Extractor] = {
    ".md": _extract_plain_text,
    ".markdown": _extract_plain_text,
    ".txt": _extract_plain_text,
    ".text": _extract_plain_text,
    ".json": _extract_json,
    ".jsonl": _extract_json,
    ".csv": _extract_delimited,
    ".tsv": _extract_delimited,
    ".html": _extract_html,
    ".htm": _extract_html,
    ".xml": _extract_xml,
    ".pdf": _extract_pdf,
    ".docx": _extract_docx,
    ".xlsx": _extract_xlsx,
    ".xlsm": _extract_xlsx,
    ".xls": _extract_xls,
    ".pptx": _extract_pptx,
    ".hwpx": _extract_hwpx,
    ".hwp": _extract_hwp,
    ".rtf": _extract_rtf,
}


def _failure_result(path: Path, warning: str, **metadata: Any) -> ExtractionResult:
    details = {"status": "failed", **metadata, "character_count": 0}
    return ExtractionResult(path=path, text="", warnings=[warning], metadata=details)


def _is_reparse_point(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return path.is_symlink() or bool(getattr(info, "st_file_attributes", 0) & reparse_flag)


def _has_reparse_component(path: Path) -> bool:
    """Check the full lexical path, not only its final directory entry."""

    absolute_path = Path(os.path.abspath(path))
    parts = absolute_path.parts
    if not parts:
        return False
    current = Path(parts[0])
    if _is_reparse_point(current):
        return True
    for part in parts[1:]:
        current /= part
        if _is_reparse_point(current):
            return True
    return False


def _is_hidden(path: Path) -> bool:
    if path.name.startswith("."):
        return True
    try:
        info = path.lstat()
    except OSError:
        return False
    hidden_flag = getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0x0002)
    return bool(getattr(info, "st_file_attributes", 0) & hidden_flag)


def _is_temporary_name(name: str) -> bool:
    lowered = name.casefold()
    if lowered.startswith(("_", "~$", "~")):
        return True
    if lowered in {"thumbs.db", "desktop.ini", ".ds_store"}:
        return True
    return any(lowered.endswith(suffix) for suffix in _TEMPORARY_SUFFIXES)


def _is_readme(name: str) -> bool:
    lowered = name.casefold()
    return lowered == "readme" or lowered.startswith("readme.")


def _is_excluded_directory(name: str) -> bool:
    return _normalise_directory_name(name) in _NORMALISED_EXCLUDED_DIRECTORIES


def extract_file(path: str | os.PathLike[str] | Path) -> ExtractionResult:
    """Extract one supported local file without executing embedded content.

    File-level errors are returned as warnings with ``metadata['status']`` set
    to ``'failed'``.  This keeps one damaged reference from stopping the rest
    of a subject's batch.
    """

    file_path = Path(path)
    extension = file_path.suffix.casefold()
    base_metadata: dict[str, Any] = {"extension": extension}

    try:
        file_info = file_path.lstat()
    except FileNotFoundError:
        return _failure_result(file_path, "파일을 찾을 수 없습니다.", **base_metadata)
    except OSError as error:
        return _failure_result(
            file_path,
            f"파일 정보를 읽을 수 없습니다({type(error).__name__}).",
            **base_metadata,
        )

    if _has_reparse_component(file_path):
        return _failure_result(
            file_path,
            "심볼릭·연결·리파스 지점 파일은 안전을 위해 처리하지 않습니다.",
            **base_metadata,
        )
    if not stat.S_ISREG(file_info.st_mode):
        return _failure_result(file_path, "일반 파일이 아니므로 처리하지 않습니다.", **base_metadata)
    if extension not in SUPPORTED_EXTENSIONS:
        return _failure_result(
            file_path,
            f"지원하지 않는 확장자입니다: {extension or '(없음)'}",
            **base_metadata,
        )

    base_metadata["size_bytes"] = file_info.st_size
    if file_info.st_size > _MAX_FILE_BYTES:
        return _failure_result(
            file_path,
            f"파일이 {_MAX_FILE_BYTES // (1024 * 1024)}MB 안전 한도를 초과했습니다.",
            **base_metadata,
        )

    extractor = _EXTRACTORS[extension]
    try:
        text, warnings, format_metadata = extractor(file_path)
    except PermissionError:
        return _failure_result(file_path, "파일 읽기 권한이 없거나 다른 프로그램이 잠금습니다.", **base_metadata)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as error:
        return _failure_result(
            file_path,
            f"파일 구조를 읽지 못했습니다({type(error).__name__}). 손상 또는 암호화 여부를 확인해 주세요.",
            **base_metadata,
        )
    except Exception as error:  # Optional readers expose many library-specific errors.
        return _failure_result(
            file_path,
            f"추출기가 파일을 처리하지 못했습니다({type(error).__name__}).",
            **base_metadata,
        )

    cleaned = _clean_text(text)
    metadata = {
        **base_metadata,
        **format_metadata,
        "status": "warning" if warnings or not cleaned else "ok",
        "character_count": len(cleaned),
    }
    if not cleaned and not warnings:
        warnings.append("파일에서 추출할 텍스트를 찾지 못했습니다.")
    return ExtractionResult(file_path, cleaned, warnings, metadata)


def discover_reference_files(root: str | os.PathLike[str] | Path) -> list[Path]:
    """Return supported reference files below ``root`` in stable path order.

    Hidden/temporary/README files and generated-output or work directories are
    excluded.  Symlinks, junctions and other Windows reparse points are never
    followed, and every candidate's resolved path must remain below the root.
    """

    root_path = Path(root)
    try:
        root_info = root_path.lstat()
    except FileNotFoundError as error:
        raise FileNotFoundError(f"참고자료 폴더를 찾을 수 없습니다: {root_path}") from error
    if _has_reparse_component(root_path):
        raise ValueError("참고자료 루트는 심볼릭·연결·리파스 지점이면 안 됩니다.")
    if not stat.S_ISDIR(root_info.st_mode):
        raise NotADirectoryError(f"참고자료 루트가 폴더가 아닙니다: {root_path}")

    root_resolved = root_path.resolve(strict=True)
    found: list[Path] = []

    def ignore_walk_error(_error: OSError) -> None:
        # The caller receives only accessible, safe files; no source content or
        # sensitive path is emitted to stdout/stderr here.
        return None

    for current, directory_names, file_names in os.walk(
        root_resolved, topdown=True, followlinks=False, onerror=ignore_walk_error
    ):
        current_path = Path(current)
        safe_directories: list[str] = []
        for directory_name in directory_names:
            candidate = current_path / directory_name
            if (
                _is_hidden(candidate)
                or _is_temporary_name(directory_name)
                or _is_excluded_directory(directory_name)
                or _is_reparse_point(candidate)
            ):
                continue
            try:
                resolved = candidate.resolve(strict=True)
            except OSError:
                continue
            if not resolved.is_relative_to(root_resolved):
                continue
            safe_directories.append(directory_name)
        safe_directories.sort(key=str.casefold)
        directory_names[:] = safe_directories

        for file_name in sorted(file_names, key=str.casefold):
            candidate = current_path / file_name
            if (
                _is_hidden(candidate)
                or _is_temporary_name(file_name)
                or _is_readme(file_name)
                or _is_reparse_point(candidate)
                or candidate.suffix.casefold() not in SUPPORTED_EXTENSIONS
            ):
                continue
            try:
                resolved = candidate.resolve(strict=True)
                info = candidate.lstat()
            except OSError:
                continue
            if not resolved.is_relative_to(root_resolved) or not stat.S_ISREG(info.st_mode):
                continue
            found.append(resolved)

    return sorted(
        found,
        key=lambda item: item.relative_to(root_resolved).as_posix().casefold(),
    )


__all__ = [
    "ExtractionResult",
    "SUPPORTED_EXTENSIONS",
    "discover_reference_files",
    "extract_file",
]

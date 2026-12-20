"""공고 첨부 텍스트 추출.

PDF 는 기존 pdfplumber 경로를 쓰되 증명서용 5MB·10쪽 상한 대신 첨부 기준
상한(50MB·300쪽)을 적용합니다. HWPX 는 표준 라이브러리 zipfile·xml 로,
HWP 5.x 는 `hwp` 해독기로 문단과 표 셀 문단을 순서대로 뽑습니다. HTML 은
표준 라이브러리 `html.parser` 로 문단과 표 셀 텍스트를 뽑습니다. DOCX 는
`word/document.xml`, XLSX 는 `sharedStrings.xml` 과 시트 XML 을 defusedxml
로 읽습니다. ZIP 은 안의 지원 파일을 1단계만 메모리에서 풀어 형식별 추출기로
읽고 파일별 텍스트를 `[압축 안 파일명]` 머리와 함께 잇습니다. DB·Redis·디스크를
쓰지 않습니다.
"""

from __future__ import annotations

import codecs
import io
import logging
import re
import time
import zipfile
from functools import lru_cache
from html.parser import HTMLParser
from xml.etree.ElementTree import (
    Element,  # nosec B405 - 타입 표기 전용이며 실제 파싱은 defusedxml 로 합니다
)

import pdfplumber
from defusedxml import ElementTree as DefusedElementTree

from src.app.services.attachments import hwp as hwp_decoder

# 사용자 암호가 필요한 PDF 판별은 업로드 검증(`document_extraction/pdf_text.py`)과
# 같은 정의를 씁니다. pdfplumber 가 pdfminer 의 `PDFPasswordIncorrect` 를 감싸므로
# 예외 사슬을 따라가며 찾습니다.
from src.app.services.document_extraction.pdf_text import _chain_contains_password_error

logger = logging.getLogger(__name__)

PDF_MAGIC = b"%PDF-"
MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_PDF_PAGES = 300
MAX_HWPX_BYTES = 50 * 1024 * 1024
MAX_HWPX_XML_BYTES = 100 * 1024 * 1024
MAX_HWPX_SECTIONS = 50

MAX_HTML_BYTES = 50 * 1024 * 1024
MAX_DOCX_BYTES = 50 * 1024 * 1024
MAX_XLSX_BYTES = 50 * 1024 * 1024
MAX_OFFICE_XML_BYTES = 100 * 1024 * 1024
MAX_XLSX_SHEETS = 50
MAX_XLSX_ROWS = 50_000

# ZIP 은 1단계만 풉니다. 항목 수·항목별 해제 크기·전체 해제 크기·압축률
# 상한을 모두 두어 압축 폭탄이 메모리를 고갈시키지 않게 합니다.
MAX_ZIP_BYTES = 50 * 1024 * 1024
MAX_ZIP_ENTRIES = 200
MAX_ZIP_ENTRY_BYTES = 50 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES = 200 * 1024 * 1024
MAX_ZIP_COMPRESSION_RATIO = 100
ZIP_RATIO_MIN_BYTES = 1024 * 1024

# 글자가 거의 없는 쪽은 이미지 PDF 로 보고 기존 OCR 경로로 읽습니다. 02 카드 첫
# 생성 P95 20초(설계 7.7)를 지키도록 파일당 OCR 쪽 수와 시간을 함께 제한합니다.
OCR_MIN_TEXT_CHARS = 20
OCR_MAX_PAGES_PER_FILE = 10
OCR_TIME_LIMIT_SECONDS = 15.0
# 첨부 PDF 는 기본 배율 2.0(A4 쪽 1684px) 대신 긴 변 2200px 까지 키워 그립니다.
# 2.0 에서는 강조 표시된 작은 인용 블록을 통째로 놓쳤습니다(2026-12-15 대구
# 시설물경비용역 공고문 3쪽의 예규 제223호·별표 1 인용). 상한 2200px 는 A4 쪽을
# 약 2.6배로 그리는 크기이며, 쪽 이미지 메모리는 여전히 상한으로 묶입니다.
ATTACHMENT_OCR_RENDER_SCALE = 3.0
ATTACHMENT_OCR_MAX_RENDER_SIDE = 2200

PDF = "pdf"
HWPX = "hwpx"
HWP = "hwp"
ZIP = "zip"
DOCX = "docx"
XLSX = "xlsx"
HTML = "html"
UNKNOWN = "unknown"

PDF_EXTRACTOR = "pdfplumber"
OCR_EXTRACTOR = "ocr"
HWPX_EXTRACTOR = "hwpx"
HWP_EXTRACTOR = "hwp"
DOCX_EXTRACTOR = "docx"
XLSX_EXTRACTOR = "xlsx"
HTML_EXTRACTOR = "html"
ZIP_EXTRACTOR = "zip"

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_HWPX_MIMETYPE = "application/hwp+zip"
_SECTION_RE = re.compile(r"^Contents/section(\d+)\.xml$")
_SHEET_RE = re.compile(r"^xl/worksheets/sheet(\d+)\.xml$")
_UTF8_NAME_FLAG = 0x800
_ENCRYPTED_FLAG = 0x1
_DOCX_BREAK_TAGS = frozenset(("br", "cr", "tab", "lineBreak"))
_HTML_EXTENSIONS = frozenset(("html", "htm"))
_HTML_HEAD_BYTES = 8192
_HTML_META_CHARSET_RE = re.compile(rb"charset\s*=\s*[\"']?\s*([A-Za-z0-9_\-:.]+)", re.IGNORECASE)
_HTML_CHARSET_ALIASES = {
    "utf8": "utf-8",
    "euc-kr": "cp949",
    "euckr": "cp949",
    "ks_c_5601-1987": "cp949",
    "ksc5601": "cp949",
    "windows-949": "cp949",
    "x-windows-949": "cp949",
}
_HTML_WHITESPACE_RE = re.compile(r"\s+")
# 선언 charset 과 실제 바이트가 다를 때 잘못 읽은 흔적을 판정하는 기준입니다.
# 치환 문자(U+FFFD)와 C1 제어 문자는 즉시 깨진 것으로 봅니다. 그 밖에는 한글 음절이
# 아닌 비ASCII 문자 가운데 cp949 로 표현할 수 없는 문자(잘못된 디코드에서만 생기는
# 문자)를 깨짐 후보로 세어 한글 음절 대비 비율로 판단합니다. KS X 1001 기호와
# 호환용 한자(U+F900~U+FAFF)처럼 cp949 정상 문자는 깨짐 후보에 넣지 않습니다.
_HTML_ALWAYS_BROKEN_CHAR_RE = re.compile(r"[\ufffd\u0080-\u009f]")
_HTML_MOJIBAKE_MIN_COUNT = 1
_HTML_MOJIBAKE_RATIO = 0.2
_HTML_SIGNATURE_RE = re.compile(r"^(?:<!doctype\s+html|<html(?=[\s/>]|$))", re.IGNORECASE)
_HTML_BLOCK_TAGS = frozenset(
    (
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "caption",
        "dd",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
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
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "ul",
    )
)


class AttachmentExtractionError(Exception):
    """첨부 텍스트 추출 실패의 공통 상위 예외."""


class UnsupportedFormatError(AttachmentExtractionError):
    """지원하지 않는 형식. `format` 에 판별 결과가 담깁니다."""

    def __init__(self, format_name: str) -> None:
        self.format = format_name
        super().__init__(f"지원하지 않는 첨부 형식입니다: {format_name}")


class CorruptAttachmentError(AttachmentExtractionError):
    """손상·암호화 등으로 내용을 읽을 수 없는 첨부."""


class ExtractionLimitError(AttachmentExtractionError):
    """크기·쪽수·문단 수 등 추출 상한을 넘은 첨부."""


class TextUnit:
    """인용 단위 하나. PDF 는 쪽(`page`), HWPX·HWP 는 문단(`para`) 번호를 씁니다.

    HWP 표 셀 문단은 `unit_type='cell'` 이며, `table_index`(문서에서 1부터)와
    `cell_index`(표 안에서 1부터)가 붙습니다. 그 밖의 단위는 둘 다 None 입니다.
    `extractor` 는 이 단위를 만든 추출기(`pdfplumber`/`ocr`/`hwpx`/`hwp`/`html`)
    입니다.
    """

    __slots__ = ("cell_index", "extractor", "index", "table_index", "text", "unit_type")

    def __init__(
        self,
        unit_type: str,
        index: int,
        text: str,
        table_index: int | None = None,
        cell_index: int | None = None,
        extractor: str = "",
    ) -> None:
        self.unit_type = unit_type
        self.index = index
        self.text = text
        self.table_index = table_index
        self.cell_index = cell_index
        self.extractor = extractor

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, TextUnit):
            return NotImplemented
        return (
            self.unit_type == other.unit_type
            and self.index == other.index
            and self.text == other.text
            and self.table_index == other.table_index
            and self.cell_index == other.cell_index
            and self.extractor == other.extractor
        )

    def __repr__(self) -> str:
        return (
            f"TextUnit(unit_type={self.unit_type!r}, index={self.index!r}, "
            f"text={self.text!r}, table_index={self.table_index!r}, "
            f"cell_index={self.cell_index!r}, extractor={self.extractor!r})"
        )


def _extension(file_name: str) -> str:
    name = (file_name or "").replace("\\", "/").rsplit("/", 1)[-1]
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[-1].lower()


def _zip_names(data: bytes) -> list[str] | None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return archive.namelist()
    except zipfile.BadZipFile:
        return None


def _zip_mimetype(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if "mimetype" not in archive.namelist():
                return ""
            return archive.read("mimetype").decode("utf-8", "replace").strip()
    except (zipfile.BadZipFile, KeyError, OSError):
        return ""


def _html_has_signature(data: bytes) -> bool:
    """앞부분 공백·BOM 뒤의 문서 첫 머리에서 HTML 서명을 찾습니다."""
    head = data[:2048]
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = head.decode("utf-16", "ignore")
    else:
        text = head.decode("utf-8", "ignore")
    text = text.lstrip("\ufeff \t\r\n\f\v")
    return _HTML_SIGNATURE_RE.match(text) is not None


def _html_declared_charset(data: bytes) -> str | None:
    """HTML 머리의 meta charset 선언을 파이썬 코덱 이름으로 돌려줍니다."""
    match = _HTML_META_CHARSET_RE.search(data[:_HTML_HEAD_BYTES])
    if match is None:
        return None
    name = match.group(1).decode("ascii", "ignore").strip().lower()
    name = _HTML_CHARSET_ALIASES.get(name, name)
    try:
        codecs.lookup(name)
    except LookupError:
        return None
    return name


def _html_is_hangul(code: int) -> bool:
    return (
        0xAC00 <= code <= 0xD7A3
        or 0x1100 <= code <= 0x11FF
        or 0x3130 <= code <= 0x318F
        or 0xA960 <= code <= 0xA97F
        or 0xD7B0 <= code <= 0xD7FF
    )


@lru_cache(maxsize=4096)
def _html_is_cp949_char(char: str) -> bool:
    """cp949 로 표현 가능한 문자인지 판정합니다(KS 기호·한자 포함)."""
    try:
        char.encode("cp949")
    except UnicodeEncodeError:
        return False
    return True


def _html_text_profile(text: str) -> tuple[bool, int, int, int]:
    """(즉시 깨짐, 한글 수, 비ASCII 비한글 수, 깨짐 후보 수)를 돌려줍니다."""
    hard_broken = _HTML_ALWAYS_BROKEN_CHAR_RE.search(text) is not None
    hangul = 0
    other = 0
    suspicious = 0
    for char in text:
        code = ord(char)
        if code <= 0x7F:
            continue
        if _html_is_hangul(code):
            hangul += 1
            continue
        other += 1
        if not _html_is_cp949_char(char):
            suspicious += 1
    return hard_broken, hangul, other, suspicious


def _html_text_looks_broken(text: str) -> bool:
    """잘못된 인코딩으로 읽은 흔적이 있는지 판정합니다."""
    hard_broken, hangul, other, suspicious = _html_text_profile(text)
    if hard_broken:
        return True
    if other == 0 or suspicious < _HTML_MOJIBAKE_MIN_COUNT:
        return False
    return suspicious / (hangul + suspicious) >= _HTML_MOJIBAKE_RATIO


def _html_text_quality(text: str) -> tuple[bool, bool, int, int]:
    """후보 디코드 품질 키. 클수록 좋으며 동률이면 앞선 후보를 고릅니다."""
    hard_broken, hangul, other, _ = _html_text_profile(text)
    return (not hard_broken, not _html_text_looks_broken(text), hangul, -other)


def _decode_html(data: bytes) -> str:
    """meta charset, BOM, utf-8, cp949(euc-kr) 순으로 후보를 비교해 읽습니다.

    선언 charset 으로 읽은 결과에 치환 문자·C1 제어·한글 대비 깨짐 후보 비율 같은
    강한 깨짐 신호가 있으면 다른 후보와 견줘 더 나은 결과를 고릅니다. 어떤 후보도
    디코드하지 못하면 utf-8 대체 문자 디코드로 돌아갑니다.
    """
    candidates: list[str] = []
    declared = _html_declared_charset(data)
    if declared:
        candidates.append(declared)
    if data.startswith(codecs.BOM_UTF8):
        candidates.append("utf-8-sig")
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        candidates.append("utf-16")
    candidates.extend(("utf-8", "cp949"))
    seen: set[str] = set()
    best_text: str | None = None
    best_quality: tuple[bool, bool, int, int] | None = None
    for encoding in candidates:
        if encoding in seen:
            continue
        seen.add(encoding)
        try:
            text = data.decode(encoding).lstrip("\ufeff")
        except (UnicodeDecodeError, LookupError):
            continue
        quality = _html_text_quality(text)
        if best_quality is None or quality > best_quality:
            best_text = text
            best_quality = quality
    if best_text is not None:
        return best_text
    return data.decode("utf-8", "replace").lstrip("\ufeff")


def detect_format(data: bytes, file_name: str = "") -> str:
    """매직 바이트를 우선하고, 확장자는 HTML·OLE 판별의 보조로 씁니다.

    OLE 복합 문서는 `FileHeader` 스트림의 `HWP Document File` 서명으로 HWP 5.x 를
    판별합니다. 서명이 없으면 구 오피스 DOC/XLS 이므로 unknown 입니다. 다만
    OLE 컨테이너를 열 수 없는 조각은 기존처럼 `.hwp` 확장자만 HWP 로 받아
    손상 파일을 Corrupt 로 분류합니다.
    """
    if not data:
        return UNKNOWN
    if data.startswith(PDF_MAGIC):
        return PDF
    if data.startswith(_OLE_MAGIC):
        signature = hwp_decoder.has_hwp_signature(data)
        if signature is True:
            return HWP
        if signature is None and _extension(file_name) == "hwp":
            return HWP
        return UNKNOWN
    if data.startswith(b"PK\x03\x04"):
        names = _zip_names(data)
        if names is None:
            return UNKNOWN
        if _zip_mimetype(data) == _HWPX_MIMETYPE:
            return HWPX
        if any(_SECTION_RE.match(name) for name in names):
            return HWPX
        if any(name.startswith("word/") for name in names):
            return DOCX
        if any(name.startswith("xl/") for name in names):
            return XLSX
        return ZIP
    if _extension(file_name) in _HTML_EXTENSIONS or _html_has_signature(data):
        return HTML
    return UNKNOWN


def _non_space_length(text: str) -> int:
    return sum(1 for char in text if not char.isspace())


def _ocr_render_scale(width: float, height: float) -> float:
    """첨부 쪽 하나를 그릴 배율. 긴 변이 첨부 렌더 상한을 넘지 않게 줄입니다."""
    longest = max(width, height)
    if longest <= 0:
        return ATTACHMENT_OCR_RENDER_SCALE
    return min(ATTACHMENT_OCR_RENDER_SCALE, ATTACHMENT_OCR_MAX_RENDER_SIDE / longest)


def _ocr_page_texts(data: bytes, page_numbers: list[int]) -> dict[int, str]:
    """지정한 1부터 시작하는 쪽 번호만 기존 OCR 엔진으로 읽습니다.

    엔진·모델을 쓸 수 없으면 `OcrUnavailableError` 가 그대로 올라가고 호출자가
    OCR 을 건너뜁니다. 쪽 수 상한과 시간 상한은 호출자와 이 함수가 함께
    지키며, 상한을 넘은 쪽은 결과에서 빠집니다.
    """
    if not page_numbers:
        return {}
    import numpy as np
    import pypdfium2 as pdfium

    from src.app.services.document_extraction import ocr

    deadline = time.monotonic() + OCR_TIME_LIMIT_SECONDS
    engine = ocr.get_engine()
    texts: dict[int, str] = {}
    with pdfium.PdfDocument(io.BytesIO(data)) as pdf:
        for page_number in page_numbers:
            if time.monotonic() >= deadline:
                break
            page = pdf[page_number - 1]
            try:
                bitmap = page.render(scale=_ocr_render_scale(page.get_width(), page.get_height()))
                try:
                    image = np.array(bitmap.to_numpy())
                finally:
                    bitmap.close()
            finally:
                page.close()
            if image.ndim == 3 and image.shape[2] > 3:
                image = image[:, :, :3]
            result = engine(np.ascontiguousarray(image))
            lines = getattr(result, "txts", None) or ()
            texts[page_number] = "\n".join(str(line) for line in lines)
    return texts


def _fill_missing_pdf_texts(data: bytes, units: list[TextUnit]) -> None:
    """글자가 거의 없는 PDF 쪽을 OCR 결과로 채우고 추출기를 ocr 로 표시합니다."""
    missing = [unit.index for unit in units if _non_space_length(unit.text) < OCR_MIN_TEXT_CHARS]
    if not missing:
        return
    try:
        texts = _ocr_page_texts(data, missing[:OCR_MAX_PAGES_PER_FILE])
    except Exception:
        # OCR 엔진·모델이 없는 환경(개발·CI)에서는 빈 텍스트를 그대로 둡니다.
        return
    for unit in units:
        text = texts.get(unit.index, "")
        if text.strip():
            unit.text = text
            unit.extractor = OCR_EXTRACTOR


def _extract_pdf(data: bytes) -> list[TextUnit]:
    """PDF 바이트를 쪽 단위 텍스트로 바꿉니다.

    암호화된 PDF 라도 사용자 암호가 비어 있으면 pdfplumber(pdfminer)가 그대로
    열어 주므로 본문을 추출합니다. 사용자 암호를 요구해 열리지 않는 PDF 만
    `CorruptAttachmentError` 로 알립니다.
    """
    if len(data) > MAX_PDF_BYTES:
        raise ExtractionLimitError("PDF 크기가 상한을 넘습니다.")
    if not data.startswith(PDF_MAGIC):
        raise CorruptAttachmentError("PDF 형식이 아닙니다.")
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            pages = pdf.pages
            if len(pages) > MAX_PDF_PAGES:
                raise ExtractionLimitError("PDF 쪽수가 상한을 넘습니다.")
            units = [
                TextUnit("page", number, page.extract_text() or "", extractor=PDF_EXTRACTOR)
                for number, page in enumerate(pages, start=1)
            ]
        _fill_missing_pdf_texts(data, units)
        return units
    except AttachmentExtractionError:
        raise
    except Exception as exc:
        if _chain_contains_password_error(exc):
            raise CorruptAttachmentError("사용자 암호가 걸린 PDF 는 읽을 수 없습니다.") from exc
        raise CorruptAttachmentError("PDF 를 읽을 수 없습니다.") from exc


def _local_name(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _paragraph_text(paragraph: Element) -> str:
    """중첩 문단(표 셀)은 건너뛰고 자기 문단의 텍스트만 모읍니다."""
    parts: list[str] = []

    def walk(node: Element) -> None:
        for child in node:
            tag = _local_name(child.tag)
            if tag == "p":
                continue
            if tag == "t":
                parts.append(child.text or "")
            elif tag in ("lineBreak", "tab"):
                parts.append(" ")
            else:
                walk(child)

    walk(paragraph)
    return " ".join("".join(parts).split())


def _section_order(name: str) -> int:
    match = _SECTION_RE.match(name)
    return int(match.group(1)) if match is not None else 0


def _hwpx_units(data: bytes) -> list[TextUnit]:
    if len(data) > MAX_HWPX_BYTES:
        raise ExtractionLimitError("HWPX 크기가 상한을 넘습니다.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise CorruptAttachmentError("HWPX 압축을 열 수 없습니다.") from exc
    units: list[TextUnit] = []
    with archive:
        sections = sorted(
            (name for name in archive.namelist() if _SECTION_RE.match(name)),
            key=_section_order,
        )
        if not sections:
            raise CorruptAttachmentError("HWPX 본문 XML 이 없습니다.")
        if len(sections) > MAX_HWPX_SECTIONS:
            raise ExtractionLimitError("HWPX 구역 수가 상한을 넘습니다.")
        for section in sections:
            info = archive.getinfo(section)
            if info.file_size > MAX_HWPX_XML_BYTES:
                raise ExtractionLimitError("HWPX 본문 크기가 상한을 넘습니다.")
            xml_bytes = archive.read(section)
            try:
                root = DefusedElementTree.fromstring(xml_bytes)
            except Exception as exc:
                raise CorruptAttachmentError("HWPX 본문 XML 을 해석할 수 없습니다.") from exc
            for paragraph in root.iter():
                if _local_name(paragraph.tag) != "p":
                    continue
                text = _paragraph_text(paragraph)
                if not text:
                    continue
                units.append(TextUnit("para", len(units) + 1, text, extractor=HWPX_EXTRACTOR))
    return units


def _read_office_member(
    archive: zipfile.ZipFile,
    name: str,
    limit: int,
    label: str,
) -> bytes | None:
    """OOXML 구성 XML 을 상한 안에서 읽습니다. 없는 구성은 None 입니다."""
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None
    if info.flag_bits & _ENCRYPTED_FLAG:
        raise CorruptAttachmentError(f"암호화된 {label} 는 읽을 수 없습니다.")
    if info.file_size > limit:
        raise ExtractionLimitError(f"{label} XML 크기가 상한을 넘습니다.")
    try:
        with archive.open(info) as handle:
            payload = handle.read(limit + 1)
    except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
        raise CorruptAttachmentError(f"{label} XML 을 읽을 수 없습니다.") from exc
    if len(payload) > limit:
        raise ExtractionLimitError(f"{label} XML 크기가 상한을 넘습니다.")
    return payload


def _parse_xml(payload: bytes, label: str) -> Element:
    try:
        return DefusedElementTree.fromstring(payload)
    except Exception as exc:
        raise CorruptAttachmentError(f"{label} XML 을 해석할 수 없습니다.") from exc


def _docx_paragraph_text(paragraph: Element) -> str:
    """문단 하나의 텍스트를 모읍니다. 중첩 문단(텍스트 상자)은 건너뜁니다."""
    parts: list[str] = []

    def walk(node: Element) -> None:
        for child in node:
            tag = _local_name(child.tag)
            if tag == "p":
                continue
            if tag == "t":
                parts.append(child.text or "")
            elif tag in _DOCX_BREAK_TAGS:
                parts.append(" ")
            else:
                walk(child)

    walk(paragraph)
    return " ".join("".join(parts).split())


def _docx_units(data: bytes) -> list[TextUnit]:
    """`word/document.xml` 의 문단과 표 셀을 문서 순서대로 뽑습니다."""
    if len(data) > MAX_DOCX_BYTES:
        raise ExtractionLimitError("DOCX 크기가 상한을 넘습니다.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise CorruptAttachmentError("DOCX 압축을 열 수 없습니다.") from exc
    with archive:
        payload = _read_office_member(
            archive,
            "word/document.xml",
            MAX_OFFICE_XML_BYTES,
            "DOCX",
        )
    if payload is None:
        raise CorruptAttachmentError("DOCX 본문 XML 이 없습니다.")
    root = _parse_xml(payload, "DOCX")
    if _local_name(root.tag) != "document":
        raise UnsupportedFormatError(DOCX)
    body = next(
        (child for child in root if _local_name(child.tag) == "body"),
        None,
    )
    if body is None:
        raise UnsupportedFormatError(DOCX)

    units: list[TextUnit] = []
    counters = {"para": 0, "table": 0}

    def emit_blocks(
        node: Element,
        table_index: int | None = None,
        cell_index: int | None = None,
    ) -> None:
        for child in node:
            tag = _local_name(child.tag)
            if tag == "p":
                text = _docx_paragraph_text(child)
                if not text:
                    continue
                if table_index is None:
                    counters["para"] += 1
                    units.append(
                        TextUnit(
                            "para",
                            counters["para"],
                            text,
                            extractor=DOCX_EXTRACTOR,
                        )
                    )
                else:
                    units.append(
                        TextUnit(
                            "cell",
                            cell_index or 0,
                            text,
                            table_index=table_index,
                            cell_index=cell_index,
                            extractor=DOCX_EXTRACTOR,
                        )
                    )
            elif tag == "tbl":
                counters["table"] += 1
                table_no = counters["table"]
                cell_no = 0
                for row in child:
                    if _local_name(row.tag) != "tr":
                        continue
                    for cell in row:
                        if _local_name(cell.tag) != "tc":
                            continue
                        cell_no += 1
                        emit_blocks(cell, table_no, cell_no)
            elif tag in ("sdt", "sdtContent", "txbxContent", "body"):
                emit_blocks(child, table_index, cell_index)

    emit_blocks(body)
    return units


def _xlsx_shared_strings(archive: zipfile.ZipFile) -> list[str]:
    payload = _read_office_member(
        archive,
        "xl/sharedStrings.xml",
        MAX_OFFICE_XML_BYTES,
        "XLSX",
    )
    if payload is None:
        return []
    root = _parse_xml(payload, "XLSX")
    strings: list[str] = []
    for item in root:
        if _local_name(item.tag) != "si":
            continue
        parts: list[str] = []
        for child in item:
            tag = _local_name(child.tag)
            if tag == "t":
                parts.append(child.text or "")
            elif tag == "r":
                for run_child in child:
                    if _local_name(run_child.tag) == "t":
                        parts.append(run_child.text or "")
        strings.append("".join(parts))
    return strings


def _xlsx_target_path(target: str) -> str:
    path = target.lstrip("/")
    if not path.startswith("xl/"):
        path = f"xl/{path}"
    return path


def _xlsx_sheet_paths(archive: zipfile.ZipFile) -> list[str]:
    """워크북 시트 순서대로 시트 XML 경로를 돌려줍니다."""
    worksheets = sorted(
        (name for name in archive.namelist() if _SHEET_RE.match(name)),
        key=lambda name: int(_SHEET_RE.match(name).group(1)),  # type: ignore[union-attr]
    )
    if not worksheets:
        return []
    workbook = _read_office_member(
        archive,
        "xl/workbook.xml",
        MAX_OFFICE_XML_BYTES,
        "XLSX",
    )
    if workbook is None:
        return worksheets
    root = _parse_xml(workbook, "XLSX")
    targets: dict[str, str] = {}
    rels_payload = _read_office_member(
        archive,
        "xl/_rels/workbook.xml.rels",
        MAX_OFFICE_XML_BYTES,
        "XLSX",
    )
    if rels_payload is not None:
        rels = _parse_xml(rels_payload, "XLSX")
        for rel in rels:
            if _local_name(rel.tag) != "Relationship":
                continue
            rel_id = rel.get("Id")
            target = rel.get("Target")
            if rel_id and target:
                targets[rel_id] = _xlsx_target_path(target)
    ordered: list[str] = []
    for sheet in root.iter():
        if _local_name(sheet.tag) != "sheet":
            continue
        rel_id = next(
            (value for key, value in sheet.attrib.items() if _local_name(key) == "id"),
            "",
        )
        path = targets.get(rel_id)
        if path and path in archive.namelist() and path not in ordered:
            ordered.append(path)
    for path in worksheets:
        if path not in ordered:
            ordered.append(path)
    return ordered


def _xlsx_cell_text(cell: Element, shared: list[str]) -> str:
    cell_type = cell.get("t") or ""
    value = ""
    inline_parts: list[str] = []
    for child in cell:
        tag = _local_name(child.tag)
        if tag == "v":
            value = child.text or ""
        elif tag == "is":
            inline_parts = [
                node.text or "" for node in child.iter() if _local_name(node.tag) == "t"
            ]
    if cell_type == "s":
        try:
            return shared[int(value)]
        except (ValueError, IndexError):
            return ""
    if cell_type == "inlineStr":
        return "".join(inline_parts)
    if cell_type == "b":
        if value == "1":
            return "TRUE"
        if value == "0":
            return "FALSE"
    return value


def _xlsx_units(data: bytes) -> list[TextUnit]:
    """시트 순서와 행 순서대로 셀 값을 한 행씩 뽑습니다."""
    if len(data) > MAX_XLSX_BYTES:
        raise ExtractionLimitError("XLSX 크기가 상한을 넘습니다.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise CorruptAttachmentError("XLSX 압축을 열 수 없습니다.") from exc
    units: list[TextUnit] = []
    row_index = 0
    with archive:
        shared = _xlsx_shared_strings(archive)
        sheets = _xlsx_sheet_paths(archive)
        if not sheets:
            raise UnsupportedFormatError(XLSX)
        if len(sheets) > MAX_XLSX_SHEETS:
            logger.info(
                "XLSX 시트 수 상한 초과: %d > %d, 나머지 건너뜀",
                len(sheets),
                MAX_XLSX_SHEETS,
            )
            sheets = sheets[:MAX_XLSX_SHEETS]
        limit_reached = False
        for path in sheets:
            payload = _read_office_member(
                archive,
                path,
                MAX_OFFICE_XML_BYTES,
                "XLSX",
            )
            if payload is None:
                continue
            root = _parse_xml(payload, "XLSX")
            for row in root.iter():
                if _local_name(row.tag) != "row":
                    continue
                values = [
                    _xlsx_cell_text(cell, shared) for cell in row if _local_name(cell.tag) == "c"
                ]
                text = " ".join(value.strip() for value in values if value.strip())
                if not text:
                    continue
                row_index += 1
                if row_index > MAX_XLSX_ROWS:
                    logger.info("XLSX 행 수 상한 초과: %d, 나머지 건너뜀", MAX_XLSX_ROWS)
                    limit_reached = True
                    break
                units.append(
                    TextUnit(
                        "row",
                        row_index,
                        text,
                        extractor=XLSX_EXTRACTOR,
                    )
                )
            if limit_reached:
                break
    return units


def _zip_display_name(info: zipfile.ZipInfo) -> str:
    """UTF-8 플래그가 없는 CP949 한글 이름을 원래대로 되돌립니다."""
    name = info.filename
    if info.flag_bits & _UTF8_NAME_FLAG:
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    for encoding in ("utf-8", "cp949"):
        try:
            decoded = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if decoded:
            return decoded
    return name


def _zip_units(data: bytes) -> list[TextUnit]:
    """ZIP 안의 지원 파일을 1단계만 풀어 파일별 텍스트로 잇습니다.

    항목은 메모리에서만 읽고 디스크에 쓰지 않습니다. 중첩 ZIP, 암호 항목,
    상한 초과·압축률 초과 항목은 건너뛰고 사유를 로그로 남깁니다.
    """
    if len(data) > MAX_ZIP_BYTES:
        raise ExtractionLimitError("ZIP 크기가 상한을 넘습니다.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise CorruptAttachmentError("ZIP 압축을 열 수 없습니다.") from exc
    units: list[TextUnit] = []
    total_bytes = 0
    saw_supported = False
    saw_zip_like = False
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            logger.info(
                "ZIP 항목 수 상한 초과: %d > %d, 나머지 건너뜀",
                len(infos),
                MAX_ZIP_ENTRIES,
            )
            infos = infos[:MAX_ZIP_ENTRIES]
        for info in infos:
            name = _zip_display_name(info)
            if info.is_dir():
                continue
            if _extension(name) in ("pdf", "hwp", "hwpx", "docx", "xlsx"):
                saw_supported = True
            if info.flag_bits & _ENCRYPTED_FLAG:
                logger.info("ZIP 암호 항목 건너뜀: %s", name)
                continue
            if info.file_size > MAX_ZIP_ENTRY_BYTES:
                logger.info("ZIP 항목 크기 상한 초과 건너뜀: %s", name)
                continue
            if total_bytes + info.file_size > MAX_ZIP_TOTAL_BYTES:
                logger.info("ZIP 전체 해제 크기 상한 초과로 남은 항목 건너뜀: %s", name)
                break
            if info.file_size > ZIP_RATIO_MIN_BYTES and info.compress_size > 0:
                ratio = info.file_size / info.compress_size
                if ratio > MAX_ZIP_COMPRESSION_RATIO:
                    logger.info("ZIP 압축률 상한 초과 건너뜀: %s (%.0f배)", name, ratio)
                    continue
            try:
                with archive.open(info) as handle:
                    member = handle.read(MAX_ZIP_ENTRY_BYTES + 1)
            except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
                logger.info("ZIP 항목을 읽을 수 없어 건너뜀: %s (%s)", name, exc)
                continue
            if len(member) > MAX_ZIP_ENTRY_BYTES:
                logger.info("ZIP 항목 해제 크기 상한 초과 건너뜀: %s", name)
                continue
            total_bytes += len(member)
            format_name = detect_format(member, name)
            if format_name in (ZIP, UNKNOWN):
                if format_name == ZIP:
                    saw_zip_like = True
                logger.info("ZIP 안 미지원 항목 건너뜀: %s (%s)", name, format_name)
                continue
            saw_supported = True
            try:
                inner_units = extract_text(member, name)
            except AttachmentExtractionError as exc:
                logger.info("ZIP 안 항목 추출 실패: %s (%s)", name, exc)
                continue
            except Exception as exc:  # 한 항목이 ZIP 전체를 죽이지 않게 합니다
                logger.warning("ZIP 안 항목 추출 중 예상 밖 오류: %s (%s)", name, exc)
                continue
            text = "\n".join(unit.text for unit in inner_units if unit.text.strip())
            if not text:
                continue
            header = name.replace("\r", " ").replace("\n", " ")
            units.append(
                TextUnit(
                    "file",
                    len(units) + 1,
                    f"[{header}]\n{text}",
                    extractor=ZIP_EXTRACTOR,
                )
            )
    if not saw_supported and not saw_zip_like:
        raise UnsupportedFormatError(ZIP)
    return units


class _HTMLTextExtractor(HTMLParser):
    """HTML 본문을 문단과 표 셀 단위로 나눕니다."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.units: list[TextUnit] = []
        self._buffer: list[str] = []
        self._skip_depth = 0
        self._table_count = 0
        self._tables: list[dict[str, int | bool]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in ("script", "style"):
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "table":
            self._flush()
            self._table_count += 1
            self._tables.append(
                {"table_index": self._table_count, "cell_index": 0, "in_cell": False}
            )
            return
        if tag in ("td", "th"):
            self._flush()
            if self._tables:
                context = self._tables[-1]
                context["cell_index"] = int(context["cell_index"]) + 1
                context["in_cell"] = True
            return
        if tag in _HTML_BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in ("script", "style"):
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag == "table":
            self._flush()
            if self._tables:
                self._tables.pop()
            return
        if tag in ("td", "th"):
            self._flush()
            if self._tables:
                self._tables[-1]["in_cell"] = False
            return
        if tag in _HTML_BLOCK_TAGS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        self._buffer.append(data)

    def finish(self) -> list[TextUnit]:
        self._flush()
        return self.units

    def _cell_context(self) -> tuple[int, int] | None:
        if not self._tables:
            return None
        current = self._tables[-1]
        if not current["in_cell"]:
            return None
        return int(current["table_index"]), int(current["cell_index"])

    def _flush(self) -> None:
        text = _HTML_WHITESPACE_RE.sub(" ", "".join(self._buffer)).strip()
        self._buffer.clear()
        if not text:
            return
        context = self._cell_context()
        if context is None:
            self.units.append(
                TextUnit(
                    "para",
                    len(self.units) + 1,
                    text,
                    extractor=HTML_EXTRACTOR,
                )
            )
            return
        table_index, cell_index = context
        self.units.append(
            TextUnit(
                "cell",
                len(self.units) + 1,
                text,
                table_index=table_index,
                cell_index=cell_index,
                extractor=HTML_EXTRACTOR,
            )
        )


def _html_units(data: bytes) -> list[TextUnit]:
    """HTML 바이트를 문단과 표 셀 인용 단위로 뽑습니다."""
    if len(data) > MAX_HTML_BYTES:
        raise ExtractionLimitError("HTML 크기가 상한을 넘습니다.")
    parser = _HTMLTextExtractor()
    parser.feed(_decode_html(data))
    parser.close()
    return parser.finish()


def extract_text(data: bytes, file_name: str = "") -> list[TextUnit]:
    """첨부 바이트를 인용 단위 목록으로 바꿉니다.

    지원 형식은 PDF·HWPX·HWP 5.x·HTML·DOCX·XLSX·ZIP 입니다. ZIP 은 안의
    지원 파일을 1단계만 풀어 파일별 텍스트를 `[압축 안 파일명]` 머리와 함께
    잇습니다. 그 밖의 형식은 형식 이름을 담은 `UnsupportedFormatError` 를
    던집니다. 빈 문서는 빈 목록입니다.
    """
    format_name = detect_format(data, file_name)
    if format_name == PDF:
        return _extract_pdf(data)
    if format_name == HTML:
        return _html_units(data)
    if format_name == HWPX:
        return _hwpx_units(data)
    if format_name == DOCX:
        return _docx_units(data)
    if format_name == XLSX:
        return _xlsx_units(data)
    if format_name == ZIP:
        return _zip_units(data)
    if format_name == HWP:
        try:
            return hwp_decoder.extract_hwp(data)
        except CorruptAttachmentError:
            if _extension(file_name) == "hwp":
                raise
            # OLE 서명은 HWP 인데 본문이 깨졌거나 구 오피스 DOC/XLS 인 경우입니다.
            raise UnsupportedFormatError(UNKNOWN) from None
    raise UnsupportedFormatError(format_name)

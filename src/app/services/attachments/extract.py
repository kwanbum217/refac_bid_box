"""공고 첨부 텍스트 추출.

PDF 는 기존 pdfplumber 경로를 쓰되 증명서용 5MB·10쪽 상한 대신 첨부 기준
상한(50MB·300쪽)을 적용합니다. HWPX 는 표준 라이브러리 zipfile·xml 로,
HWP 5.x 는 `hwp` 해독기로 문단과 표 셀 문단을 순서대로 뽑습니다. DOCX·XLSX
는 형식만 판별하고 `UnsupportedFormatError` 로 알립니다. DB·Redis·디스크를
쓰지 않습니다.
"""

from __future__ import annotations

import io
import re
import time
import zipfile
from xml.etree.ElementTree import (
    Element,  # nosec B405 - 타입 표기 전용이며 실제 파싱은 defusedxml 로 합니다
)

import pdfplumber
from defusedxml import ElementTree as DefusedElementTree

from src.app.services.attachments import hwp as hwp_decoder

PDF_MAGIC = b"%PDF-"
MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_PDF_PAGES = 300
MAX_HWPX_BYTES = 50 * 1024 * 1024
MAX_HWPX_XML_BYTES = 100 * 1024 * 1024
MAX_HWPX_SECTIONS = 50

# 글자가 거의 없는 쪽은 이미지 PDF 로 보고 기존 OCR 경로로 읽습니다. 02 카드 첫
# 생성 P95 20초(설계 7.7)를 지키도록 파일당 OCR 쪽 수와 시간을 함께 제한합니다.
OCR_MIN_TEXT_CHARS = 20
OCR_MAX_PAGES_PER_FILE = 10
OCR_TIME_LIMIT_SECONDS = 15.0

PDF = "pdf"
HWPX = "hwpx"
HWP = "hwp"
ZIP = "zip"
DOCX = "docx"
XLSX = "xlsx"
UNKNOWN = "unknown"

PDF_EXTRACTOR = "pdfplumber"
OCR_EXTRACTOR = "ocr"
HWPX_EXTRACTOR = "hwpx"
HWP_EXTRACTOR = "hwp"

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_HWPX_MIMETYPE = "application/hwp+zip"
_SECTION_RE = re.compile(r"^Contents/section(\d+)\.xml$")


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
    `extractor` 는 이 단위를 만든 추출기(`pdfplumber`/`ocr`/`hwpx`/`hwp`)입니다.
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


def detect_format(data: bytes, file_name: str = "") -> str:
    """매직 바이트를 우선하고, 확장자는 OLE 판별의 보조로만 씁니다.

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
    return UNKNOWN


def _non_space_length(text: str) -> int:
    return sum(1 for char in text if not char.isspace())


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
                bitmap = page.render(scale=ocr._render_scale(page.get_width(), page.get_height()))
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
    if len(data) > MAX_PDF_BYTES:
        raise ExtractionLimitError("PDF 크기가 상한을 넘습니다.")
    if not data.startswith(PDF_MAGIC):
        raise CorruptAttachmentError("PDF 형식이 아닙니다.")
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if getattr(pdf.doc, "encryption", None) is not None:
                raise CorruptAttachmentError("암호화된 PDF 는 읽을 수 없습니다.")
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


def extract_text(data: bytes, file_name: str = "") -> list[TextUnit]:
    """첨부 바이트를 인용 단위 목록으로 바꿉니다.

    지원 형식은 PDF·HWPX·HWP 5.x 입니다. 그 밖의 형식은 형식 이름을 담은
    `UnsupportedFormatError` 를 던집니다. 빈 문서는 빈 목록입니다.
    """
    format_name = detect_format(data, file_name)
    if format_name == PDF:
        return _extract_pdf(data)
    if format_name == HWPX:
        return _hwpx_units(data)
    if format_name == HWP:
        try:
            return hwp_decoder.extract_hwp(data)
        except CorruptAttachmentError:
            if _extension(file_name) == "hwp":
                raise
            # OLE 서명은 HWP 인데 본문이 깨졌거나 구 오피스 DOC/XLS 인 경우입니다.
            raise UnsupportedFormatError(UNKNOWN) from None
    raise UnsupportedFormatError(format_name)

"""HWP 5.x 본문 텍스트 해독.

OLE 복합 문서에서 `FileHeader` 와 `BodyText/SectionN` 스트림만 읽어 레코드를
순회하고 `HWPTAG_PARA_TEXT` 를 UTF-16LE 로 해독합니다. 표는 컨트롤 헤더
`tbl ` 아래의 `LIST_HEADER` 를 셀 시작으로 보고, 셀 안 문단을 본문 문단과
분리해 `table_index`·`cell_index` 로 표시합니다. DB·Redis·디스크를 쓰지
않습니다.
"""

from __future__ import annotations

import io
import re
import zlib
from typing import TYPE_CHECKING, Any, NamedTuple

import olefile

if TYPE_CHECKING:
    from src.app.services.attachments.extract import TextUnit

MAX_HWP_BYTES = 50 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 200 * 1024 * 1024
MAX_RECORD_BYTES = 200 * 1024 * 1024
MAX_SECTIONS = 200

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_FILE_HEADER_SIGNATURE = b"HWP Document File"
_FILE_HEADER_STREAM = "FileHeader"
_FLAG_COMPRESSED = 0x1
_FLAG_ENCRYPTED = 0x2
_FLAG_DISTRIBUTION = 0x4

HWPTAG_BEGIN = 0x10
HWPTAG_PARA_HEADER = HWPTAG_BEGIN + 50
HWPTAG_PARA_TEXT = HWPTAG_BEGIN + 51
HWPTAG_CTRL_HEADER = HWPTAG_BEGIN + 55
HWPTAG_LIST_HEADER = HWPTAG_BEGIN + 56

# HWP 5.0 은 컨트롤 ID(4CHID)를 역순 바이트로 저장하므로 `tbl ` 은 `b" lbt"` 로
# 나타납니다. 199개 원문 실측에서 표 컨트롤 2,039건이 모두 이 순서였습니다.
_TABLE_CTRL_ID = b" lbt"
_SECTION_RE = re.compile(r"^BodyText/Section(\d+)$")

_EXPANDED_CONTROL_WIDTH = 8
_EXTENDED_CONTROL_CHARS = frozenset((1, 2, 3, 11, 12, 14, 15, 16, 17, 18, 21, 22, 23))
_INLINE_CONTROL_CHARS = frozenset((4, 5, 6, 7, 8, 9, 19, 20))


class Record(NamedTuple):
    """HWP 레코드 하나. `size` 가 0xFFF 인 확장 크기 헤더도 풀어 담습니다."""

    tag_id: int
    level: int
    data: bytes


def _corrupt(message: str) -> Exception:
    from src.app.services.attachments.extract import CorruptAttachmentError

    return CorruptAttachmentError(message)


def _limit(message: str) -> Exception:
    from src.app.services.attachments.extract import ExtractionLimitError

    return ExtractionLimitError(message)


def _unsupported(reason: str) -> Exception:
    from src.app.services.attachments.extract import UnsupportedFormatError

    return UnsupportedFormatError(reason)


def decode_para_text(data: bytes) -> str:
    """PARA_TEXT 바이트를 문자열로 해독합니다.

    확장 제어(1~3, 11~12, 14~18, 21~23)는 코드와 7 wchar 페이로드로 8 wchar 를
    차지하고, 인라인 제어(4~9, 19, 20)는 코드 + 6 wchar 페이로드 + 같은 코드로
    8 wchar 를 차지합니다. 둘 다 통째로 건너뛰되 탭(9)만 `\\t` 하나를 남깁니다.
    줄바꿈(10)은 `\\n` 으로 바꾸고 문단 끝(13)에서 멈춥니다. 그 밖의 0~31
    문자 제어는 인용을 오염시키므로 버립니다.
    """
    if len(data) % 2:
        data = data[:-1]
    text = data.decode("utf-16-le", "ignore")
    parts: list[str] = []
    index = 0
    while index < len(text):
        code = ord(text[index])
        if code in _EXTENDED_CONTROL_CHARS:
            index += _EXPANDED_CONTROL_WIDTH
            continue
        if code in _INLINE_CONTROL_CHARS:
            index += _EXPANDED_CONTROL_WIDTH
            if code == 9:
                parts.append("\t")
            continue
        index += 1
        if code == 10:
            parts.append("\n")
        elif code == 13:
            break
        elif code < 32:
            continue
        else:
            parts.append(text[index - 1])
    return "".join(parts)


def parse_records(data: bytes, *, max_bytes: int | None = None) -> list[Record]:
    """압축을 푼 본문 스트림을 레코드 목록으로 나눕니다.

    헤더는 32비트 little-endian 으로 tag 10비트, level 10비트, size 12비트를
    담고, size 가 0xFFF 이면 다음 4바이트가 실제 크기입니다.
    """
    limit = MAX_RECORD_BYTES if max_bytes is None else max_bytes
    records: list[Record] = []
    offset = 0
    total = 0
    length = len(data)
    while offset < length:
        if length - offset < 4:
            if not any(data[offset:]):
                break
            raise _corrupt("HWP 레코드 헤더가 잘렸습니다.")
        header = int.from_bytes(data[offset : offset + 4], "little")
        offset += 4
        tag_id = header & 0x3FF
        level = (header >> 10) & 0x3FF
        size = (header >> 20) & 0xFFF
        if size == 0xFFF:
            if length - offset < 4:
                raise _corrupt("HWP 확장 크기 헤더가 잘렸습니다.")
            size = int.from_bytes(data[offset : offset + 4], "little")
            offset += 4
        if size > length - offset:
            raise _corrupt("HWP 레코드 크기가 스트림을 넘습니다.")
        total += size
        if total > limit:
            raise _limit("HWP 레코드 크기 합이 상한을 넘습니다.")
        records.append(Record(tag_id, level, data[offset : offset + size]))
        offset += size
    return records


def _decompress(data: bytes, *, max_bytes: int | None = None) -> bytes:
    """압축된 본문 스트림을 원시 deflate 로 풉니다. 상한을 넘으면 예외입니다."""
    limit = MAX_DECOMPRESSED_BYTES if max_bytes is None else max_bytes
    decompressor = zlib.decompressobj(-15)
    try:
        out = decompressor.decompress(data, limit)
    except zlib.error as exc:
        raise _corrupt("HWP 압축 스트림을 풀 수 없습니다.") from exc
    if decompressor.unconsumed_tail or len(out) >= limit:
        raise _limit("HWP 압축 해제 결과가 상한을 넘습니다.")
    return out


def _read_stream(ole: Any, name: str) -> bytes | None:
    exists = getattr(ole, "exists", None)
    if callable(exists) and not exists(name):
        return None
    stream = ole.openstream(name)
    return stream.read()


def _file_flags(header: bytes) -> int:
    if len(header) < 40:
        raise _corrupt("HWP 파일 헤더가 짧습니다.")
    if not header.startswith(_FILE_HEADER_SIGNATURE):
        raise _corrupt("HWP 파일 서명이 없습니다.")
    return int.from_bytes(header[36:40], "little")


def has_hwp_signature(data: bytes) -> bool | None:
    """OLE 컨테이너의 FileHeader 가 HWP 5.x 서명인지 확인합니다.

    OLE 로 열 수 없으면 확장자 판단이 필요하므로 None, 열렸지만 FileHeader
    스트림이 없거나 서명이 다르면 False 를 돌려줍니다. 구 오피스 DOC/XLS 는
    FileHeader 서명이 없으므로 False 가 되어 HWP 로 오판하지 않습니다.
    """
    if not data or not data.startswith(_OLE_MAGIC):
        return None
    try:
        ole = olefile.OleFileIO(io.BytesIO(data))
    except Exception:
        return None
    try:
        header = _read_stream(ole, _FILE_HEADER_STREAM)
    except Exception:
        return False
    finally:
        close = getattr(ole, "close", None)
        if callable(close):
            close()
    return header is not None and header.startswith(_FILE_HEADER_SIGNATURE)


def _section_streams(ole: Any) -> list[tuple[int, str]]:
    sections: list[tuple[int, str]] = []
    for entry in ole.listdir():
        path = "/".join(part for part in entry if part)
        match = _SECTION_RE.match(path)
        if match is not None:
            sections.append((int(match.group(1)), path))
    sections.sort()
    return sections


def _records_to_units(
    records: list[Record],
    body_index: int,
    cell_index: int,
    table_index: int,
) -> tuple[list[TextUnit], int, int, int]:
    from src.app.services.attachments.extract import TextUnit

    units: list[TextUnit] = []
    tables: list[dict[str, int]] = []
    paragraphs: dict[int, tuple[int, int] | None] = {}
    for record in records:
        while tables and record.level <= tables[-1]["level"]:
            table_level = tables.pop()["level"]
            for level in [item for item in paragraphs if item > table_level]:
                paragraphs.pop(level)
        if record.tag_id == HWPTAG_CTRL_HEADER:
            if record.data[:4] == _TABLE_CTRL_ID:
                table_index += 1
                tables.append({"level": record.level, "table_index": table_index, "cell_index": 0})
            continue
        if record.tag_id == HWPTAG_LIST_HEADER:
            if tables and record.level == tables[-1]["level"] + 1:
                tables[-1]["cell_index"] += 1
            continue
        if record.tag_id == HWPTAG_PARA_HEADER:
            active = tables[-1] if tables else None
            paragraphs[record.level] = (
                (active["table_index"], active["cell_index"])
                if active is not None and active["cell_index"] > 0
                else None
            )
            continue
        if record.tag_id != HWPTAG_PARA_TEXT:
            continue
        owner_level = record.level - 1
        if owner_level not in paragraphs:
            continue
        context = paragraphs[owner_level]
        text = decode_para_text(record.data).strip()
        if not text:
            continue
        if context is None:
            units.append(TextUnit("para", body_index, text, extractor="hwp"))
            body_index += 1
        else:
            table_index, cell = context
            units.append(
                TextUnit(
                    "cell",
                    cell_index,
                    text,
                    table_index=table_index,
                    cell_index=cell,
                    extractor="hwp",
                )
            )
            cell_index += 1
    return units, body_index, cell_index, table_index


def extract_hwp(data: bytes) -> list[TextUnit]:
    """HWP 5.x 바이트를 인용 단위 목록으로 바꿉니다.

    본문 문단은 `unit_type='para'`, 표 셀 문단은 `unit_type='cell'` 이며
    셀 문단에는 `table_index`(1부터)와 `cell_index`(표 안에서 1부터)가
    붙습니다. 암호·배포용 문서는 `UnsupportedFormatError('encrypted'|
    'distribution')` 로 알립니다.
    """
    if not data:
        raise _corrupt("HWP 데이터가 비어 있습니다.")
    if len(data) > MAX_HWP_BYTES:
        raise _limit("HWP 크기가 상한을 넘습니다.")
    try:
        ole = olefile.OleFileIO(io.BytesIO(data))
    except Exception as exc:
        raise _corrupt("HWP OLE 컨테이너를 열 수 없습니다.") from exc
    try:
        header = _read_stream(ole, "FileHeader")
        if header is None:
            raise _corrupt("HWP 파일 헤더가 없습니다.")
        flags = _file_flags(header)
        if flags & _FLAG_ENCRYPTED:
            raise _unsupported("encrypted")
        if flags & _FLAG_DISTRIBUTION:
            raise _unsupported("distribution")
        sections = _section_streams(ole)
        if not sections:
            raise _corrupt("HWP 본문 스트림이 없습니다.")
        if len(sections) > MAX_SECTIONS:
            raise _limit("HWP 구역 수가 상한을 넘습니다.")
        units: list[TextUnit] = []
        body_index = 0
        cell_index = 0
        table_index = 0
        for _, path in sections:
            raw = _read_stream(ole, path)
            if raw is None:
                continue
            if flags & _FLAG_COMPRESSED:
                raw = _decompress(raw)
            records = parse_records(raw)
            section_units, body_index, cell_index, table_index = _records_to_units(
                records, body_index, cell_index, table_index
            )
            units.extend(section_units)
        return units
    finally:
        close = getattr(ole, "close", None)
        if callable(close):
            close()

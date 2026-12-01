"""HWP 5.x 본문 해독기 시험.

실제 HWP 파일을 저장소에 넣지 않습니다. 레코드 파서와 문단 해독기는 바이트를
직접 만들어 단위 시험하고, OLE 컨테이너 경로는 `olefile.OleFileIO` 를 가짜
객체로 바꿔 시험합니다. 새 심볼은 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import io
import zlib
from typing import Any

import pytest

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

PARA_HEADER = 0x10 + 50
PARA_TEXT = 0x10 + 51
CTRL_HEADER = 0x10 + 55
LIST_HEADER = 0x10 + 56
TABLE = 0x10 + 61

# HWP 5.0 은 컨트롤 ID 를 역순 바이트로 저장하므로 `tbl ` 은 `b" lbt"` 입니다.
TABLE_CTRL_ID = b" lbt"


class _FakeOle:
    def __init__(self, streams: dict[str, bytes]) -> None:
        self._streams = streams
        self.closed = False

    def listdir(self) -> list[list[str]]:
        return [name.split("/") for name in self._streams]

    def exists(self, name: str) -> bool:
        return name in self._streams

    def openstream(self, name: str) -> io.BytesIO:
        if name not in self._streams:
            raise OSError(name)
        return io.BytesIO(self._streams[name])

    def close(self) -> None:
        self.closed = True


def _record(tag_id: int, level: int, data: bytes = b"") -> bytes:
    size = len(data)
    if size >= 0xFFF:
        header = tag_id | (level << 10) | (0xFFF << 20)
        return header.to_bytes(4, "little") + size.to_bytes(4, "little") + data
    header = tag_id | (level << 10) | (size << 20)
    return header.to_bytes(4, "little") + data


def _file_header(flags: int = 0) -> bytes:
    return (
        b"HWP Document File".ljust(32, b"\x00")
        + b"\x05\x00\x00\x00"
        + flags.to_bytes(4, "little")
        + b"\x00" * 216
    )


def _deflate(raw: bytes) -> bytes:
    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
    return compressor.compress(raw) + compressor.flush()


def _streams(
    sections: list[bytes],
    *,
    flags: int = 0,
    compressed: bool = False,
) -> dict[str, bytes]:
    effective_flags = flags | (0x1 if compressed else 0)
    streams = {"FileHeader": _file_header(effective_flags)}
    for index, raw in enumerate(sections):
        streams[f"BodyText/Section{index}"] = _deflate(raw) if compressed else raw
    return streams


def _text(text: str) -> bytes:
    return text.encode("utf-16-le")


def _install_fake(monkeypatch: pytest.MonkeyPatch, streams: dict[str, bytes]) -> Any:
    from src.app.services.attachments import hwp as hwp_module

    ole = _FakeOle(streams)
    monkeypatch.setattr(hwp_module.olefile, "OleFileIO", lambda _source: ole)
    return hwp_module


def _table_body(ctrl_id: bytes = TABLE_CTRL_ID) -> bytes:
    return b"".join(
        [
            _record(PARA_HEADER, 0),
            _record(PARA_TEXT, 1, _text("제1조 목적")),
            _record(PARA_HEADER, 0),
            _record(PARA_TEXT, 1, b""),
            _record(CTRL_HEADER, 1, ctrl_id + b"\x00" * 22),
            _record(TABLE, 2, b"\x01\x00\x02\x00" + b"\x00" * 4),
            _record(LIST_HEADER, 2),
            _record(PARA_HEADER, 2),
            _record(PARA_TEXT, 3, _text("지체상금률")),
            _record(PARA_HEADER, 2),
            _record(PARA_TEXT, 3, b""),
            _record(LIST_HEADER, 2),
            _record(PARA_HEADER, 2),
            _record(PARA_TEXT, 3, _text("1/1000")),
            _record(PARA_HEADER, 0),
            _record(PARA_TEXT, 1, _text("제2조 범위")),
        ]
    )


def test_parse_records_reads_extended_size_header() -> None:
    from src.app.services.attachments.hwp import parse_records

    payload = b"\x01" * (0xFFF + 8)
    records = parse_records(_record(PARA_TEXT, 4, payload))

    assert len(records) == 1
    assert records[0].tag_id == PARA_TEXT
    assert records[0].level == 4
    assert records[0].data == payload


def test_parse_records_rejects_truncated_stream() -> None:
    from src.app.services.attachments.extract import CorruptAttachmentError
    from src.app.services.attachments.hwp import parse_records

    with pytest.raises(CorruptAttachmentError):
        parse_records(_record(PARA_TEXT, 1, b"abcd")[:-2])


def _inline_control(code: int, payload: str = "") -> str:
    """인라인 제어 8 wchar: 코드 + 6 wchar 페이로드 + 같은 코드."""
    return chr(code) + payload.ljust(6, "P")[:6] + chr(code)


def test_decode_para_text_skips_extended_controls_and_maps_breaks() -> None:
    from src.app.services.attachments.hwp import decode_para_text

    raw = "가" + chr(1) + "X" * 7 + "나"
    raw += _inline_control(9, "탭페") + "다" + "\n" + "라"
    raw += chr(24) + chr(31) + "마" + chr(13) + "무시"

    assert decode_para_text(raw.encode("utf-16-le")) == "가나\t다\n라마"


def test_decode_para_text_drops_inline_control_payload() -> None:
    from src.app.services.attachments.hwp import decode_para_text

    raw = "앞" + _inline_control(19, "LEAKPA") + "뒤"

    assert decode_para_text(raw.encode("utf-16-le")) == "앞뒤"


def test_extract_hwp_separates_body_paragraphs_and_table_cells(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hwp_module = _install_fake(monkeypatch, _streams([_table_body()], compressed=True))

    units = hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)

    assert [
        (unit.unit_type, unit.index, unit.text, unit.table_index, unit.cell_index) for unit in units
    ] == [
        ("para", 0, "제1조 목적", None, None),
        ("cell", 0, "지체상금률", 1, 1),
        ("cell", 1, "1/1000", 1, 2),
        ("para", 1, "제2조 범위", None, None),
    ]


def test_extract_hwp_ignores_non_table_control_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b"".join(
        [
            _record(PARA_HEADER, 0),
            _record(PARA_TEXT, 1, _text("본문")),
            _record(CTRL_HEADER, 1, b"dces" + b"\x00" * 22),
            _record(LIST_HEADER, 2),
            _record(PARA_HEADER, 2),
            _record(PARA_TEXT, 3, _text("구역 정의")),
        ]
    )
    hwp_module = _install_fake(monkeypatch, _streams([body]))

    units = hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)

    assert [(unit.unit_type, unit.text, unit.table_index) for unit in units] == [
        ("para", "본문", None),
        ("para", "구역 정의", None),
    ]


def test_extract_hwp_numbers_nested_tables_separately(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b"".join(
        [
            _record(PARA_HEADER, 0),
            _record(PARA_TEXT, 1, _text("본문")),
            _record(CTRL_HEADER, 1, TABLE_CTRL_ID + b"\x00" * 22),
            _record(TABLE, 2, b"\x01\x00\x01\x00" + b"\x00" * 4),
            _record(LIST_HEADER, 2),
            _record(PARA_HEADER, 2),
            _record(PARA_TEXT, 3, _text("바깥셀")),
            _record(CTRL_HEADER, 3, TABLE_CTRL_ID + b"\x00" * 22),
            _record(TABLE, 4, b"\x01\x00\x01\x00" + b"\x00" * 4),
            _record(LIST_HEADER, 4),
            _record(PARA_HEADER, 4),
            _record(PARA_TEXT, 5, _text("안쪽셀")),
            _record(PARA_HEADER, 2),
            _record(PARA_TEXT, 3, _text("계속")),
            _record(PARA_HEADER, 0),
            _record(PARA_TEXT, 1, _text("끝")),
        ]
    )
    hwp_module = _install_fake(monkeypatch, _streams([body]))

    units = hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)

    assert [
        (unit.unit_type, unit.index, unit.text, unit.table_index, unit.cell_index) for unit in units
    ] == [
        ("para", 0, "본문", None, None),
        ("cell", 0, "바깥셀", 1, 1),
        ("cell", 1, "안쪽셀", 2, 1),
        ("cell", 2, "계속", 1, 1),
        ("para", 1, "끝", None, None),
    ]


def test_extract_hwp_numbers_tables_across_sections(monkeypatch: pytest.MonkeyPatch) -> None:
    hwp_module = _install_fake(monkeypatch, _streams([_table_body(), _table_body()]))

    units = hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)

    assert [unit.table_index for unit in units if unit.unit_type == "cell"] == [1, 1, 2, 2]
    assert [unit.index for unit in units if unit.unit_type == "para"] == [0, 1, 2, 3]


def test_extract_hwp_numbers_paragraphs_across_sections(monkeypatch: pytest.MonkeyPatch) -> None:
    first = _record(PARA_HEADER, 0) + _record(PARA_TEXT, 1, _text("첫째"))
    first += _record(PARA_HEADER, 0) + _record(PARA_TEXT, 1, _text("둘째"))
    second = _record(PARA_HEADER, 0) + _record(PARA_TEXT, 1, _text("셋째"))
    hwp_module = _install_fake(monkeypatch, _streams([first, second]))

    units = hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)

    assert [(unit.unit_type, unit.index, unit.text) for unit in units] == [
        ("para", 0, "첫째"),
        ("para", 1, "둘째"),
        ("para", 2, "셋째"),
    ]


@pytest.mark.parametrize(
    ("flags", "reason"),
    [(0x2, "encrypted"), (0x4, "distribution")],
)
def test_extract_hwp_rejects_protected_documents(
    monkeypatch: pytest.MonkeyPatch, flags: int, reason: str
) -> None:
    from src.app.services.attachments.extract import UnsupportedFormatError

    hwp_module = _install_fake(monkeypatch, _streams([], flags=flags))

    with pytest.raises(UnsupportedFormatError) as excinfo:
        hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)

    assert excinfo.value.format == reason


def test_extract_hwp_enforces_decompression_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments.extract import ExtractionLimitError

    body = _record(PARA_HEADER, 0) + _record(PARA_TEXT, 1, _text("가" * 100))
    hwp_module = _install_fake(monkeypatch, _streams([body], compressed=True))
    monkeypatch.setattr(hwp_module, "MAX_DECOMPRESSED_BYTES", 64)

    with pytest.raises(ExtractionLimitError):
        hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)


def test_extract_hwp_enforces_section_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments.extract import ExtractionLimitError

    body = _record(PARA_HEADER, 0) + _record(PARA_TEXT, 1, _text("본문"))
    hwp_module = _install_fake(monkeypatch, _streams([body, body]))
    monkeypatch.setattr(hwp_module, "MAX_SECTIONS", 1)

    with pytest.raises(ExtractionLimitError):
        hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)


def test_extract_hwp_requires_body_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments.extract import CorruptAttachmentError

    hwp_module = _install_fake(monkeypatch, {"FileHeader": _file_header()})

    with pytest.raises(CorruptAttachmentError):
        hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)


def test_extract_hwp_reports_unreadable_container(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments import hwp as hwp_module
    from src.app.services.attachments.extract import CorruptAttachmentError

    def _fail(_source: Any) -> Any:
        raise OSError("not ole")

    monkeypatch.setattr(hwp_module.olefile, "OleFileIO", _fail)

    with pytest.raises(CorruptAttachmentError):
        hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)


def test_extract_text_routes_hwp_instead_of_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments.extract import extract_text

    body = _record(PARA_HEADER, 0) + _record(PARA_TEXT, 1, _text("공고 본문"))
    _install_fake(monkeypatch, _streams([body]))

    units = extract_text(OLE_MAGIC + b"\x00" * 8, "공고문.hwp")

    assert [(unit.unit_type, unit.index, unit.text) for unit in units] == [("para", 0, "공고 본문")]

"""배포용(Distribution) HWP 5.0 과 빈 사용자 암호 PDF 추출 시험.

실제 문서 바이트를 저장소에 넣지 않습니다. 배포용 HWP 는 pyhwp `hwp5/distdoc`
절차의 역연산(같은 MSVC rand 키스트림 XOR + AES-128-ECB + raw deflate)으로
합성하고, 암호 PDF 는 표준 보안 핸들러(V=1/R=2, RC4 40비트)로 합성합니다.
복호 결과가 기존 문단·표 셀 파서 경로로 들어가는지, 비밀번호로 잠긴 문서는
계속 거절되는지 함께 단언합니다.
"""

from __future__ import annotations

import hashlib
import io
import struct
import zlib
from typing import Any

import pytest

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

PARA_HEADER = 0x10 + 50
PARA_TEXT = 0x10 + 51
CTRL_HEADER = 0x10 + 55
LIST_HEADER = 0x10 + 56
DISTRIBUTE_DOC_DATA = 0x10 + 12
TABLE = 0x10 + 61

# HWP 5.0 은 컨트롤 ID 를 역순 바이트로 저장하므로 `tbl ` 은 `b" lbt"` 입니다.
TABLE_CTRL_ID = b" lbt"

# PDF 표준 보안 핸들러가 쓰는 32바이트 암호 패딩(pdfminer 와 같은 값).
PDF_PASSWORD_PADDING = b"(\xbfN^Nu\x8aAd\x00NV\xff\xfa\x01\x08..\x00\xb6\xd0h>\x80/\x0c\xa9\xfedSiz"


class _FakeOle:
    def __init__(self, streams: dict[str, bytes]) -> None:
        self._streams = streams

    def listdir(self) -> list[list[str]]:
        return [name.split("/") for name in self._streams]

    def exists(self, name: str) -> bool:
        return name in self._streams

    def openstream(self, name: str) -> io.BytesIO:
        if name not in self._streams:
            raise OSError(name)
        return io.BytesIO(self._streams[name])

    def close(self) -> None:
        return None


def _record(tag_id: int, level: int, data: bytes = b"") -> bytes:
    size = len(data)
    if size >= 0xFFF:
        header = tag_id | (level << 10) | (0xFFF << 20)
        return header.to_bytes(4, "little") + size.to_bytes(4, "little") + data
    header = tag_id | (level << 10) | (size << 20)
    return header.to_bytes(4, "little") + data


def _file_header(flags: int) -> bytes:
    return (
        b"HWP Document File".ljust(32, b"\x00")
        + b"\x05\x00\x00\x00"
        + flags.to_bytes(4, "little")
        + b"\x00" * 216
    )


def _deflate(raw: bytes) -> bytes:
    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
    return compressor.compress(raw) + compressor.flush()


def _text(value: str) -> bytes:
    return value.encode("utf-16-le")


class _MsvcRandom:
    """MSVC `rand()` LCG. pyhwp `distdoc` 키스트림과 같은 수열을 만듭니다."""

    def __init__(self, seed: int) -> None:
        self.seed = seed

    def rand(self) -> int:
        self.seed = (self.seed * 214013 + 2531011) & 0xFFFFFFFF
        return (self.seed >> 16) & 0x7FFF


def _distribute_head(seed: int, key: bytes) -> bytes:
    """256바이트 배포용 머리를 pyhwp 절차의 역연산으로 만듭니다.

    XOR 은 같은 연산이므로 인코더와 디코더가 동일합니다. AES 키는 복호 쪽이
    읽는 위치(`4 + (seed & 0xF)`)에 그대로 심습니다.
    """
    plain = bytearray(256)
    plain[0:4] = seed.to_bytes(4, "little")
    offset = 4 + (seed & 0xF)
    plain[offset : offset + 16] = key
    random = _MsvcRandom(seed)
    remaining = 0
    key_byte = 0
    for index in range(256):
        if remaining == 0:
            key_byte = random.rand() & 0xFF
            remaining = (random.rand() & 0xF) + 1
        if index >= 4:
            plain[index] ^= key_byte
        remaining -= 1
    return bytes(plain)


def _aes128_ecb_encrypt(key: bytes, payload: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    padding = bytes(-len(payload) % 16)
    # HWP 5.0 배포용 문서 형식이 AES-128-ECB 를 씁니다.
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()  # noqa: S305
    return encryptor.update(payload + padding) + encryptor.finalize()


def _distribution_section(
    records: bytes,
    *,
    compressed: bool = True,
    seed: int = 0x2A3B4C5D,
    key: bytes = b"0123456789abcdef",
    head_size: int = 256,
) -> bytes:
    """배포용 `ViewText/SectionN` 스트림을 합성합니다."""
    payload = _deflate(records) if compressed else records
    head = _distribute_head(seed, key)
    if head_size != 256:
        head = head[:head_size]
    return _record(DISTRIBUTE_DOC_DATA, 0, head) + _aes128_ecb_encrypt(key, payload)


def _table_body() -> bytes:
    return b"".join(
        [
            _record(PARA_HEADER, 0),
            _record(PARA_TEXT, 1, _text("제1조 목적")),
            _record(CTRL_HEADER, 1, TABLE_CTRL_ID + b"\x00" * 22),
            _record(TABLE, 2, b"\x01\x00\x02\x00" + b"\x00" * 4),
            _record(LIST_HEADER, 2),
            _record(PARA_HEADER, 2),
            _record(PARA_TEXT, 3, _text("지체상금률")),
            _record(LIST_HEADER, 2),
            _record(PARA_HEADER, 2),
            _record(PARA_TEXT, 3, _text("1/1000")),
            _record(PARA_HEADER, 0),
            _record(PARA_TEXT, 1, _text("제2조 범위")),
        ]
    )


def _install_fake(monkeypatch: pytest.MonkeyPatch, streams: dict[str, bytes]) -> Any:
    from src.app.services.attachments import hwp as hwp_module

    monkeypatch.setattr(hwp_module.olefile, "OleFileIO", lambda _source: _FakeOle(streams))
    return hwp_module


def _distribution_streams(
    section: bytes,
    *,
    flags: int = 0x1 | 0x4,
    with_view_text: bool = True,
) -> dict[str, bytes]:
    streams = {
        "FileHeader": _file_header(flags),
        # 실제 배포용 문서의 BodyText 는 머리 레코드만 있고 본문이 없습니다.
        "BodyText/Section0": _record(PARA_HEADER, 0),
    }
    if with_view_text:
        streams["ViewText/Section0"] = section
    return streams


def test_distribution_document_body_is_decrypted(monkeypatch: pytest.MonkeyPatch) -> None:
    hwp_module = _install_fake(
        monkeypatch, _distribution_streams(_distribution_section(_table_body()))
    )

    units = hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)

    assert [
        (unit.unit_type, unit.index, unit.text, unit.table_index, unit.cell_index) for unit in units
    ] == [
        ("para", 0, "제1조 목적", None, None),
        ("cell", 0, "지체상금률", 1, 1),
        ("cell", 1, "1/1000", 1, 2),
        ("para", 1, "제2조 범위", None, None),
    ]
    assert {unit.extractor for unit in units} == {"hwp"}


def test_distribution_document_without_compression_is_decrypted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    section = _distribution_section(_table_body(), compressed=False)
    hwp_module = _install_fake(
        monkeypatch,
        _distribution_streams(section, flags=0x4),  # 압축 플래그 없음
    )

    units = hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)

    assert [unit.text for unit in units] == ["제1조 목적", "지체상금률", "1/1000", "제2조 범위"]


def test_distribution_document_without_view_text_is_unsupported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.services.attachments.extract import UnsupportedFormatError

    hwp_module = _install_fake(monkeypatch, _distribution_streams(b"", with_view_text=False))

    with pytest.raises(UnsupportedFormatError) as excinfo:
        hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)

    assert excinfo.value.format == "distribution"


def test_distribution_head_size_is_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments.extract import CorruptAttachmentError

    section = _distribution_section(_table_body(), head_size=128)
    hwp_module = _install_fake(monkeypatch, _distribution_streams(section))

    with pytest.raises(CorruptAttachmentError):
        hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)


def test_password_protected_hwp_is_still_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments.extract import UnsupportedFormatError

    section = _distribution_section(_table_body())
    hwp_module = _install_fake(monkeypatch, _distribution_streams(section, flags=0x1 | 0x2 | 0x4))

    with pytest.raises(UnsupportedFormatError) as excinfo:
        hwp_module.extract_hwp(OLE_MAGIC + b"\x00" * 8)

    assert excinfo.value.format == "encrypted"


def _rc4(key: bytes, payload: bytes) -> bytes:
    state = list(range(256))
    index = 0
    for position in range(256):
        index = (index + state[position] + key[position % len(key)]) % 256
        state[position], state[index] = state[index], state[position]
    out = bytearray()
    left = right = 0
    for byte in payload:
        left = (left + 1) % 256
        right = (right + state[left]) % 256
        state[left], state[right] = state[right], state[left]
        out.append(byte ^ state[(state[left] + state[right]) % 256])
    return bytes(out)


def _pad_password(password: str) -> bytes:
    return (password.encode("latin-1") + PDF_PASSWORD_PADDING)[:32]


def _build_pdf(body: str, user_password: str | None = "") -> bytes:
    """1쪽 PDF 를 만듭니다.

    `user_password` 가 None 이면 암호화하지 않고, 문자열이면 표준 보안 핸들러
    (V=1/R=2, RC4 40비트)로 그 암호를 사용자 암호로 겁니다. PDF 1.4 보안
    핸들러가 MD5 와 RC4 를 규정하므로 그대로 씁니다.
    """
    content = f"BT /F1 12 Tf 72 720 Td ({body}) Tj ET".encode("latin-1")
    document_id = hashlib.md5(b"attach-decrypt-fixture").digest()  # noqa: S324
    object_count = 6
    stream = content
    encrypt_value = b""
    if user_password is not None:
        object_count = 7
        owner_value = _rc4(
            hashlib.md5(_pad_password("owner-secret")).digest()[:5],  # noqa: S324
            _pad_password(user_password),
        )
        file_key = hashlib.md5(  # noqa: S324
            _pad_password(user_password) + owner_value + struct.pack("<i", -1) + document_id
        ).digest()[:5]
        user_value = _rc4(file_key, PDF_PASSWORD_PADDING)
        object_key = hashlib.md5(  # noqa: S324
            file_key + struct.pack("<L", 4)[:3] + struct.pack("<L", 0)[:2]
        ).digest()[:10]
        stream = _rc4(object_key, content)
        encrypt_value = b"6 0 R"
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
        ),
        4: b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    }
    if user_password is not None:
        objects[6] = (
            b"<< /Filter /Standard /V 1 /R 2 /Length 40 /P -1 /O <"
            + owner_value.hex().encode()
            + b"> /U <"
            + user_value.hex().encode()
            + b"> >>"
        )
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for object_id in sorted(objects):
        offsets[object_id] = len(out)
        out += f"{object_id} 0 obj\n".encode() + objects[object_id] + b"\nendobj\n"
    xref_offset = len(out)
    out += f"xref\n0 {object_count}\n0000000000 65535 f \n".encode()
    for object_id in sorted(objects):
        out += f"{offsets[object_id]:010d} 00000 n \n".encode()
    identifier = document_id.hex().encode()
    trailer = b"trailer\n<< /Size " + str(object_count).encode() + b" /Root 1 0 R"
    if encrypt_value:
        trailer += b" /Encrypt " + encrypt_value
    trailer += b" /ID [<" + identifier + b"> <" + identifier + b">] >>\n"
    out += trailer
    out += b"startxref\n" + str(xref_offset).encode() + b"\n%%EOF\n"
    return bytes(out)


def test_empty_user_password_pdf_is_extracted() -> None:
    from src.app.services.attachments.extract import extract_text

    data = _build_pdf("Encrypted notice body text", "")

    units = extract_text(data, "붙임1.pdf")

    assert units[0].unit_type == "page"
    assert "Encrypted notice body text" in units[0].text


def test_user_password_pdf_is_rejected() -> None:
    from src.app.services.attachments.extract import CorruptAttachmentError, extract_text

    data = _build_pdf("Encrypted notice body text", "secret")

    with pytest.raises(CorruptAttachmentError) as excinfo:
        extract_text(data, "붙임1.pdf")

    assert "암호" in str(excinfo.value)


def test_plain_pdf_is_still_extracted() -> None:
    from src.app.services.attachments.extract import extract_text

    data = _build_pdf("Plain statement body", None)

    units = extract_text(data, "붙임2.pdf")

    assert "Plain statement body" in units[0].text

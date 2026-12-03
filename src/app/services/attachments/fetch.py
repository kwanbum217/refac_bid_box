"""공고 첨부파일 내려받기.

나라장터 공고 원본 `raw_data` 의 첨부 URL 만 https://www.g2b.go.kr 로 제한해
내려받고, zip 첨부는 정해진 상한 안에서 항목별로 풀어 돌려줍니다. DB·Redis·
디스크를 쓰지 않으며, 실패는 예외 또는 수집 결과의 실패 목록으로만 남깁니다.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import httpx

from src.app.services.announcement_attachments import describe_announcement_links

ALLOWED_SCHEME = "https"
ALLOWED_HOST = "www.g2b.go.kr"
MAX_ATTACHMENT_BYTES = 50 * 1024 * 1024
MAX_NOTICE_ATTACHMENTS = 10
MAX_ARCHIVE_TOTAL_BYTES = 200 * 1024 * 1024
MAX_ARCHIVE_DEPTH = 2
MAX_ARCHIVE_ENTRIES = 200
MAX_REDIRECTS = 5
DEFAULT_RETRIES = 3
DEFAULT_TIMEOUT_SECONDS = 30.0

_EXECUTABLE_MAGIC = (b"MZ", b"\x7fELF")
_EXECUTABLE_EXTENSIONS = frozenset({"exe", "dll", "bat", "cmd", "sh", "js", "msi"})
_CHUNK_BYTES = 64 * 1024
_PERCENT_ESCAPE_RE = re.compile(r"%[0-9A-Fa-f]{2}")


class AttachmentError(Exception):
    """첨부 내려받기·압축 해제 실패의 공통 상위 예외."""


class AttachmentHostError(AttachmentError):
    """허용 호스트·스킴이 아닌 URL(리다이렉트 포함)."""


class AttachmentTooLargeError(AttachmentError):
    """첨부 크기가 상한을 넘음."""


class ExecutableAttachmentError(AttachmentError):
    """실행 파일 형식으로 판별된 첨부."""


class DownloadFailedError(AttachmentError):
    """재시도 뒤에도 내려받지 못함."""


class ArchiveError(AttachmentError):
    """압축 첨부를 풀 수 없음."""


class ArchiveSlipError(ArchiveError):
    """압축 항목 경로가 상위·절대 경로를 벗어남."""


class ArchiveTooLargeError(ArchiveError):
    """압축 해제 총량이 상한을 넘음."""


class ArchiveDepthError(ArchiveError):
    """압축 중첩 깊이가 상한을 넘음."""


class ArchiveEntryLimitError(ArchiveError):
    """압축 항목 수가 상한을 넘음."""


@dataclass(frozen=True)
class ArchiveMember:
    """압축 안에서 풀린 항목 하나. `format` 은 항목별 형식 판별 결과입니다."""

    name: str
    data: bytes
    format: str = ""


@dataclass(frozen=True)
class CollectedAttachment:
    """내려받은 첨부 하나. zip 이면 `members` 에 풀린 항목이 담깁니다."""

    name: str
    url: str
    content_type: str
    data: bytes
    format: str = ""
    members: tuple[ArchiveMember, ...] = ()


@dataclass(frozen=True)
class AttachmentFailure:
    """내려받기·압축 해제에 실패한 첨부."""

    name: str
    url: str
    reason: str


@dataclass(frozen=True)
class NoticeAttachmentBatch:
    """공고 하나의 첨부 수집 결과."""

    files: tuple[CollectedAttachment, ...]
    failures: tuple[AttachmentFailure, ...]


class _RetryableError(Exception):
    """재시도 가치가 있는 응답(429·5xx)을 재시도 루프로 넘깁니다."""


def _check_url(url: str) -> None:
    """허용 스킴·호스트·사용자 정보 규칙을 확인합니다."""
    if not isinstance(url, str) or not url or url != url.strip():
        raise AttachmentHostError("허용되지 않은 첨부 URL 입니다.")
    if any(char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F for char in url):
        raise AttachmentHostError("허용되지 않은 첨부 URL 입니다.")
    try:
        parsed = urlparse(url)
        host = parsed.hostname
        has_userinfo = parsed.username is not None or parsed.password is not None
    except ValueError as exc:
        raise AttachmentHostError("허용되지 않은 첨부 URL 입니다.") from exc
    if parsed.scheme != ALLOWED_SCHEME or host != ALLOWED_HOST or has_userinfo:
        raise AttachmentHostError("허용되지 않은 첨부 URL 입니다.")


def _decode_file_name(value: str) -> str:
    """퍼센트 인코딩(%XX)이 있으면 UTF-8 로 풉니다. 실패하면 원래 값을 씁니다."""
    if _PERCENT_ESCAPE_RE.search(value) is None:
        return value
    try:
        return unquote(value, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        return value


def _file_name(response: httpx.Response, url: str) -> str:
    """Content-Disposition 우선, 없으면 URL 경로의 마지막 조각을 씁니다."""
    disposition = response.headers.get("content-disposition", "")
    name = ""
    extended = re.search(r"filename\*\s*=\s*(?:utf-8'')?\"?([^;\"]+)", disposition, re.IGNORECASE)
    if extended is not None:
        name = _decode_file_name(extended.group(1).strip())
    else:
        plain = re.search(r'filename\s*=\s*"?([^";]+)"?', disposition, re.IGNORECASE)
        if plain is not None:
            name = _decode_file_name(plain.group(1).strip())
    if not name:
        name = unquote(urlparse(url).path.rsplit("/", 1)[-1])
    name = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return name or "attachment"


def _reject_executable(data: bytes, name: str) -> None:
    """매직 바이트와 확장자로 실행 파일 형식을 거부합니다."""
    if data.startswith(_EXECUTABLE_MAGIC):
        raise ExecutableAttachmentError("실행 파일 형식의 첨부는 받지 않습니다.")
    if "." in name and name.rsplit(".", 1)[-1].lower() in _EXECUTABLE_EXTENSIONS:
        raise ExecutableAttachmentError("실행 파일 형식의 첨부는 받지 않습니다.")


def _download_once(
    url: str,
    *,
    client: httpx.Client,
    max_bytes: int,
    timeout: float,
) -> tuple[bytes, str, str]:
    """리다이렉트를 직접 따라가며 매 홉의 호스트를 검사합니다."""
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        _check_url(current)
        with client.stream("GET", current, follow_redirects=False, timeout=timeout) as response:
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise DownloadFailedError("리다이렉트 위치가 비어 있습니다.")
                current = urljoin(current, location)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                raise _RetryableError(f"HTTP {response.status_code}")
            if response.status_code >= 400:
                raise DownloadFailedError(f"첨부 응답이 실패했습니다: HTTP {response.status_code}")
            content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            declared = response.headers.get("content-length")
            if declared is not None:
                try:
                    declared_bytes = int(declared)
                except ValueError:
                    declared_bytes = 0
                if declared_bytes > max_bytes:
                    raise AttachmentTooLargeError("첨부 크기가 상한을 넘습니다.")
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes(_CHUNK_BYTES):
                total += len(chunk)
                if total > max_bytes:
                    raise AttachmentTooLargeError("첨부 크기가 상한을 넘습니다.")
                chunks.append(chunk)
            data = b"".join(chunks)
            name = _file_name(response, current)
            _reject_executable(data, name)
            return data, content_type, name
    raise DownloadFailedError("리다이렉트가 너무 많습니다.")


def download_attachment(
    url: str,
    *,
    client: httpx.Client,
    max_bytes: int = MAX_ATTACHMENT_BYTES,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    retries: int = DEFAULT_RETRIES,
) -> tuple[bytes, str, str]:
    """첨부 하나를 내려받아 (바이트, Content-Type, 파일명) 을 돌려줍니다.

    네트워크 오류·429·5xx 는 `retries` 회까지 다시 시도합니다. 허용 호스트
    밖으로의 리다이렉트, 크기 초과, 실행 파일은 재시도 없이 즉시 실패합니다.
    """
    if retries < 1:
        raise ValueError("retries 는 1 이상이어야 합니다.")
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            return _download_once(url, client=client, max_bytes=max_bytes, timeout=timeout)
        except (_RetryableError, httpx.TransportError) as exc:
            last_error = exc
            if attempt == retries:
                break
    raise DownloadFailedError(f"첨부 내려받기에 실패했습니다: {last_error}") from last_error


def _safe_member_name(name: str) -> str:
    """압축 항목 경로에서 상위·절대 경로를 거부하고 정규화합니다."""
    normalized = name.replace("\\", "/")
    if not normalized or normalized.startswith("/"):
        raise ArchiveSlipError("압축 항목 경로가 절대 경로입니다.")
    if re.match(r"^[A-Za-z]:", normalized):
        raise ArchiveSlipError("압축 항목 경로가 절대 경로입니다.")
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise ArchiveSlipError("압축 항목 경로가 상위 경로를 벗어납니다.")
    return "/".join(parts)


@dataclass
class _ArchiveBudget:
    """재귀 압축 해제 전체에서 공유하는 총량 예산."""

    remaining: int

    def spend(self, amount: int) -> None:
        self.remaining -= amount
        if self.remaining < 0:
            raise ArchiveTooLargeError("압축 해제 총량이 상한을 넘습니다.")


def _read_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo, budget: _ArchiveBudget) -> bytes:
    chunks: list[bytes] = []
    with archive.open(info) as source:
        while True:
            chunk = source.read(_CHUNK_BYTES)
            if not chunk:
                break
            budget.spend(len(chunk))
            chunks.append(chunk)
    return b"".join(chunks)


def _unpack(
    data: bytes,
    *,
    depth: int,
    budget: _ArchiveBudget,
    prefix: str,
    max_depth: int,
    max_entries: int,
) -> list[ArchiveMember]:
    from src.app.services.attachments.extract import detect_format

    if depth > max_depth:
        raise ArchiveDepthError("압축 중첩 깊이가 상한을 넘습니다.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ArchiveError("압축 파일을 열 수 없습니다.") from exc
    with archive:
        infos = archive.infolist()
        if len(infos) > max_entries:
            raise ArchiveEntryLimitError("압축 항목 수가 상한을 넘습니다.")
        members: list[ArchiveMember] = []
        for info in infos:
            name = _safe_member_name(prefix + info.filename)
            if info.is_dir():
                continue
            if info.flag_bits & 0x1:
                raise ArchiveError("암호화된 압축 항목은 풀 수 없습니다.")
            payload = _read_member(archive, info, budget)
            format_name = detect_format(payload, name)
            if format_name == "zip":
                members.extend(
                    _unpack(
                        payload,
                        depth=depth + 1,
                        budget=budget,
                        prefix=f"{name}/",
                        max_depth=max_depth,
                        max_entries=max_entries,
                    )
                )
                continue
            members.append(ArchiveMember(name=name, data=payload, format=format_name))
        return members


def unpack_archive(
    data: bytes,
    *,
    depth: int = 1,
    max_depth: int = MAX_ARCHIVE_DEPTH,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
    max_total_bytes: int = MAX_ARCHIVE_TOTAL_BYTES,
) -> list[ArchiveMember]:
    """zip 바이트를 항목 목록으로 풉니다.

    총량·중첩 깊이·항목 수 상한을 지키고, `..`·절대 경로 항목은 즉시
    거부합니다. 안쪽 zip 은 상한 안에서 재귀적으로 펼칩니다.
    """
    return _unpack(
        data,
        depth=depth,
        budget=_ArchiveBudget(remaining=max_total_bytes),
        prefix="",
        max_depth=max_depth,
        max_entries=max_entries,
    )


def collect_notice_attachments(
    raw_data: Any,
    *,
    client: httpx.Client,
    max_attachments: int = MAX_NOTICE_ATTACHMENTS,
) -> NoticeAttachmentBatch:
    """공고 원본의 첨부를 공고당 상한까지 내려받아 정리합니다.

    URL 정리는 기존 `describe_announcement_links` 를 그대로 쓰고(허용 호스트
    https://www.g2b.go.kr), 한 파일이 실패해도 나머지는 계속 받습니다.
    zip 첨부는 풀어서 `members` 에 담고, 실패는 `failures` 에 남깁니다.
    """
    from src.app.services.attachments.extract import detect_format

    links = describe_announcement_links(raw_data)["files"][:max_attachments]
    files: list[CollectedAttachment] = []
    failures: list[AttachmentFailure] = []
    for link in links:
        name = link["name"]
        url = link["url"]
        try:
            data, content_type, file_name = download_attachment(url, client=client)
            format_name = detect_format(data, file_name)
            members: tuple[ArchiveMember, ...] = ()
            if format_name == "zip":
                members = tuple(unpack_archive(data))
        except AttachmentError as exc:
            failures.append(AttachmentFailure(name=name, url=url, reason=str(exc)))
            continue
        files.append(
            CollectedAttachment(
                name=name,
                url=url,
                content_type=content_type,
                data=data,
                format=format_name,
                members=members,
            )
        )
    return NoticeAttachmentBatch(files=tuple(files), failures=tuple(failures))

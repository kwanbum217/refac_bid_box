#!/usr/bin/env python3
"""공고 첨부 추출 텍스트를 한 곳에 모으는 공유 단일 파일 저장소.

같은 공고 텍스트가 실행기마다 다른 디렉터리(``.cache/reclass_batch/texts``,
``.cache/k2/texts``, ``.cache/manual_eval/texts``)에 나뉘어 있었다. 저장소마다
내용이 조금씩 달라서 어느 경로로 판정하느냐에 따라 읽는 텍스트가 바뀌었다.
이 모듈은 주 저장소의 ``data/text_store`` 하나를 정본으로 삼는다.

배치::

    data/text_store/notices/<공고번호>_<차수>.json.gz
    data/text_store/hashes/<해시 앞 2자>/sha256_<해시>.json.gz

파일 내용은 옛 캐시와 같은 ``units`` 이며, 출처를 남기는 키를 더한다.
``source`` 는 이전해 온 원천 이름 또는 ``extract``(새로 추출), ``extractor_version``
은 새로 추출한 파일에만 남기는 추출기 코드 지문이다. 읽는 쪽은 ``units`` 외 키를
무시하므로 옛 소비자도 같은 파일을 그대로 읽는다.

경로 해석:

- ``TEXT_STORE_ROOT`` 환경변수가 있으면 그 값을 쓴다.
- 없으면 ``git rev-parse --git-common-dir`` 의 상위 디렉터리, 즉 주 저장소 루트
  아래 ``data/text_store`` 다. 워크트리에서 실행해도 같은 저장소를 본다.

옛 평면 배치(``<루트>/<공고번호>_<차수>.json.gz``)는 읽기에서만 받아 준다.
쓰기는 항상 새 배치로 한다. 그래서 ``--text-cache`` 로 옛 디렉터리를 주는 기존
사용법도 읽기는 그대로 동작하고, 옛 파일을 덮어쓰지 않는다.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import subprocess  # nosec B404 - shell 없이 고정 인자 목록으로 git 만 실행합니다.
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_TEXT_STORE_ROOT = "TEXT_STORE_ROOT"
DEFAULT_TEXT_STORE = "data/text_store"
NOTICES_DIRNAME = "notices"
HASHES_DIRNAME = "hashes"
HASH_SHARD_LENGTH = 2
CACHE_UNIT_FIELDS = 2
"""텍스트 캐시 ``units`` 항목이 가져야 하는 필드 수(``[location, content]``)."""
SOURCE_EXTRACT = "extract"
"""새로 추출해 저장한 파일의 ``source`` 값."""
EXTRACTOR_MODULE_RELATIVE = Path("src/app/services/attachments/extract.py")


def worktree_root() -> Path:
    """이 파일이 있는 작업 트리 루트."""
    return PROJECT_ROOT


def main_repo_root(start: Path | None = None) -> Path:
    """주 저장소 루트. 워크트리에서 실행해도 같은 값을 돌려준다.

    ``git rev-parse --git-common-dir`` 은 메인 저장소와 워크트리 모두에서 메인
    저장소의 ``.git`` 경로를 알려준다. git 을 쓸 수 없으면 시작 디렉터리를 쓴다.
    """
    base = Path(start) if start is not None else worktree_root()
    common = _git_common_dir(base)
    if common is None:
        return base.resolve()
    return common.parent


def _git_common_dir(base: Path) -> Path | None:
    if not base.is_dir():
        return None
    try:
        proc = subprocess.run(  # nosec B603 B607 - shell 없이 고정 인자 목록으로 실행합니다.
            ["git", "-C", str(base), "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    if not value:
        return None
    path = Path(value)
    return path.resolve() if path.is_absolute() else (base / path).resolve()


def default_text_store_root(start: Path | None = None) -> Path:
    """환경변수를 무시한 기본 저장소 경로."""
    return main_repo_root(start) / DEFAULT_TEXT_STORE


def resolve_text_store_root(
    value: str | Path | None = None,
    *,
    start: Path | None = None,
) -> Path:
    """텍스트 저장소 루트를 정한다.

    값이 비면 ``TEXT_STORE_ROOT`` 환경변수, 그것도 없으면
    ``<주 저장소 루트>/data/text_store`` 다. 상대 경로는 작업 트리가 아니라 주
    저장소 루트를 기준으로 푼다. 옛 캐시도 주 저장소 아래에 있기 때문이다.
    """
    override = os.environ.get(ENV_TEXT_STORE_ROOT, "").strip()
    if value is None or not str(value).strip():
        return _anchored(override, start) if override else default_text_store_root(start)
    return _anchored(value, start)


def _anchored(value: str | Path, start: Path | None) -> Path:
    path = Path(str(value)).expanduser()
    if path.is_absolute():
        return path
    return main_repo_root(start) / path


def notice_path(root: str | Path, bid_no: str, order: str) -> Path:
    return Path(root) / NOTICES_DIRNAME / f"{bid_no}_{order}.json.gz"


def hash_path(root: str | Path, sha: str) -> Path:
    return Path(root) / HASHES_DIRNAME / sha[:HASH_SHARD_LENGTH] / f"sha256_{sha}.json.gz"


def legacy_notice_path(root: str | Path, bid_no: str, order: str) -> Path:
    return Path(root) / f"{bid_no}_{order}.json.gz"


def legacy_hash_path(root: str | Path, sha: str) -> Path:
    return Path(root) / f"sha256_{sha}.json.gz"


def find_notice_file(root: str | Path, bid_no: str, order: str) -> Path | None:
    """새 배치를 먼저, 없으면 옛 배치를 찾는다. 둘 다 없으면 ``None``."""
    for path in (notice_path(root, bid_no, order), legacy_notice_path(root, bid_no, order)):
        if path.is_file():
            return path
    return None


def find_hash_file(root: str | Path, sha: str) -> Path | None:
    for path in (hash_path(root, sha), legacy_hash_path(root, sha)):
        if path.is_file():
            return path
    return None


def extractor_version(module_path: Path | None = None) -> str:
    """추출기 코드 지문. 추출 로직이 바뀌면 값이 바뀐다."""
    target = module_path or (PROJECT_ROOT / EXTRACTOR_MODULE_RELATIVE)
    try:
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
    except OSError:
        return "attachments-extract-unknown"
    return f"attachments-extract-sha256-{digest[:16]}"


KIND_NOTICE = "notice"
KIND_HASH = "hash"
STALE_REASON_MISSING = "missing"
"""캐시 파일에 추출기 지문이 없습니다(이전해 온 옛 파일). 재추출 대상입니다."""
STALE_REASON_DIFFERENT = "different"
"""캐시 파일에 적힌 추출기 지문이 현재 지문과 다릅니다."""
CACHE_SUFFIX = ".json.gz"
HASH_PREFIX = "sha256_"


@dataclass(frozen=True)
class StaleExtractorEntry:
    """지문이 현재 추출기와 다른 캐시 파일 한 건.

    ``kind`` 는 공고 파일(``notice``)인지 해시 파일(``hash``)인지, ``key`` 는 공고
    파일이면 ``<공고번호>_<차수>``, 해시 파일이면 sha256 입니다.
    """

    kind: str
    key: str
    path: Path
    recorded_version: str | None
    reason: str


def recorded_extractor_version(path: Path) -> str | None:
    """캐시 파일에 적힌 추출기 지문. 없거나 읽을 수 없으면 ``None``."""
    payload = read_payload(path)
    if not isinstance(payload, dict):
        return None
    value = payload.get("extractor_version")
    return value if isinstance(value, str) and value else None


def _store_cache_entries(root: Path) -> list[tuple[str, str, Path]]:
    """저장소의 공고·해시 캐시 파일을 ``(종류, 키, 경로)`` 로 모두 찾는다.

    새 샤딩 배치(``notices/``, ``hashes/<앞 2자>/``)와 옛 평면 배치를 함께 본다.
    ``_migration/`` 처럼 다른 파일이 섞인 디렉터리는 보지 않는다.
    """
    entries: list[tuple[str, str, Path]] = []
    for kind, dirname in ((KIND_NOTICE, NOTICES_DIRNAME), (KIND_HASH, HASHES_DIRNAME)):
        base = root / dirname
        if not base.is_dir():
            continue
        for path in sorted(base.rglob(f"*{CACHE_SUFFIX}")):
            name = path.name
            if kind == KIND_HASH:
                if not name.startswith(HASH_PREFIX):
                    continue
                entries.append((kind, name[len(HASH_PREFIX) : -len(CACHE_SUFFIX)], path))
            else:
                entries.append((kind, name[: -len(CACHE_SUFFIX)], path))
    if not root.is_dir():
        return entries
    for path in sorted(root.glob(f"*{CACHE_SUFFIX}")):
        name = path.name
        if name.startswith(HASH_PREFIX):
            key = name[len(HASH_PREFIX) : -len(CACHE_SUFFIX)]
            entries.append((KIND_HASH, key, path))
        else:
            entries.append((KIND_NOTICE, name[: -len(CACHE_SUFFIX)], path))
    return entries


def stale_extractor_entries(
    root: str | Path,
    *,
    version: str | None = None,
    kind: str | None = None,
    limit: int = 0,
) -> list[StaleExtractorEntry]:
    """추출기 지문이 현재와 다른 캐시를 재추출 대상으로 골라 돌려줍니다.

    추출기(``src/app/services/attachments/extract.py``)가 바뀌면 지문이 바뀌므로,
    예전 지문으로 추출한 첨부 텍스트는 다시 추출해야 합니다. 지문이 없는 파일
    (이전해 온 옛 캐시)도 현재 추출기로 뽑은 것이 아니므로 함께 넣고 ``reason``
    으로 구분합니다. 저장소 파일은 읽기만 하고 쓰거나 지우지 않습니다.

    ``version`` 을 주지 않으면 지금 추출기 지문과 대조합니다. ``kind`` 로 공고
    파일·해시 파일을 가릴 수 있고, ``limit`` 이 0 보다 크면 그 수만큼만 돌려줍니다.
    """
    expected = version or extractor_version()
    found: list[StaleExtractorEntry] = []
    for entry_kind, key, path in _store_cache_entries(Path(root)):
        if kind and entry_kind != kind:
            continue
        recorded = recorded_extractor_version(path)
        if recorded == expected:
            continue
        found.append(
            StaleExtractorEntry(
                kind=entry_kind,
                key=key,
                path=path,
                recorded_version=recorded,
                reason=STALE_REASON_DIFFERENT if recorded else STALE_REASON_MISSING,
            )
        )
        if limit and len(found) >= limit:
            break
    return found


def cache_unit_pair(value: Any) -> tuple[str, str] | None:
    """텍스트 캐시 unit 한 건이 정본 형식인지 검사해 쌍으로 돌려준다.

    캐시를 쓰는 쪽(``TextCache.save_notice``)과 읽는 쪽
    (``scripts/judge_llm_review.py``)이 이 정의 하나를 공유한다. 길이가 정확히
    ``CACHE_UNIT_FIELDS`` 가 아니거나 두 필드가 문자열이 아니거나 본문이 비면
    앞 필드만 쓰지 않고 ``None`` 을 돌려준다.
    """
    if not isinstance(value, (list, tuple)) or len(value) != CACHE_UNIT_FIELDS:
        return None
    location, content = value[0], value[1]
    if not isinstance(location, str) or not isinstance(content, str):
        return None
    if not content.strip():
        return None
    return location, content


def cache_unit_pairs(units: Any) -> list[tuple[str, str]] | None:
    """``units`` 전체가 정본 형식인지 검사해 쌍 목록으로 돌려준다.

    목록이 아니거나 비었거나 항목 하나라도 정본 형식이 아니면 ``None`` 이다.
    정상 항목만 골라 쓰지 않는다.
    """
    if not isinstance(units, list) or not units:
        return None
    pairs: list[tuple[str, str]] = []
    for item in units:
        pair = cache_unit_pair(item)
        if pair is None:
            return None
        pairs.append(pair)
    return pairs


def _require_cache_unit(value: Any) -> tuple[str, str]:
    """쓰는 쪽이 정본 형식이 아닌 unit 을 남기지 않도록 검사한다."""
    pair = cache_unit_pair(value)
    if pair is None:
        raise ValueError(
            f"텍스트 캐시 unit 은 [location, content] 두 문자열이어야 합니다: {value!r}",
        )
    return pair


def read_payload(path: Path) -> Any:
    """gzip JSON 을 읽는다. 깨졌거나 없으면 ``None``."""
    try:
        return json.loads(gzip.decompress(path.read_bytes()))
    except (OSError, ValueError, EOFError, zlib.error):
        return None


def _read_notice_units(path: Path) -> list[tuple[str, str]] | None:
    payload = read_payload(path)
    if not isinstance(payload, dict):
        return None
    return cache_unit_pairs(payload.get("units"))


def _read_hash_units(path: Path) -> list[tuple[str, int, str, int | None, int | None]] | None:
    payload = read_payload(path)
    if not isinstance(payload, dict):
        return None
    units = payload.get("units")
    if not isinstance(units, list):
        return None
    out: list[tuple[str, int, str, int | None, int | None]] = []
    for item in units:
        if not isinstance(item, (list, tuple)) or len(item) != 5:
            continue
        unit_type, index, content, table_index, cell_index = item
        out.append(
            (
                str(unit_type),
                int(index),
                str(content),
                int(table_index) if table_index is not None else None,
                int(cell_index) if cell_index is not None else None,
            )
        )
    return out


def directory_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


class TextCache:
    """공고별 추출 텍스트와 파일 해시별 추출 결과를 gzip JSON 으로 보관합니다.

    옛 캐시와 같은 평면 배치(``<루트>/<공고번호>_<차수>.json.gz``)를 쓴다.
    셋으로 나뉘어 있던 캐시를 한 곳으로 합친 공유 저장소는 이 클래스를 상속한
    :class:`TextStore` 다.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._size: int | None = None

    def _notice_path(self, bid_no: str, order: str) -> Path:
        return legacy_notice_path(self.root, bid_no, order)

    def _hash_path(self, sha: str) -> Path:
        return legacy_hash_path(self.root, sha)

    def _notice_read_paths(self, bid_no: str, order: str) -> tuple[Path, ...]:
        return (self._notice_path(bid_no, order),)

    def _hash_read_paths(self, sha: str) -> tuple[Path, ...]:
        return (self._hash_path(sha),)

    def load_notice(self, bid_no: str, order: str) -> list[tuple[str, str]] | None:
        for path in self._notice_read_paths(bid_no, order):
            if not path.is_file():
                continue
            return _read_notice_units(path)
        return None

    def save_notice(
        self,
        bid_no: str,
        order: str,
        pairs: Sequence[tuple[str, str]],
        *,
        backup: bool = False,
    ) -> None:
        canonical = [_require_cache_unit(pair) for pair in pairs]
        path = self._notice_path(bid_no, order)
        if backup and path.exists():
            backup_path = path.with_name(path.name + ".bak")
            if not backup_path.exists():
                backup_path.write_bytes(path.read_bytes())
        self._write(
            path,
            self._decorate({"units": [[loc, content] for loc, content in canonical]}),
        )

    def load_hash(self, sha: str) -> list[tuple[str, int, str, int | None, int | None]] | None:
        for path in self._hash_read_paths(sha):
            if not path.is_file():
                continue
            return _read_hash_units(path)
        return None

    def save_hash(
        self,
        sha: str,
        units: Sequence[tuple[str, int, str, int | None, int | None]],
    ) -> None:
        self._write(
            self._hash_path(sha),
            self._decorate({"units": [list(unit) for unit in units]}),
        )

    def _decorate(self, payload: dict[str, Any]) -> dict[str, Any]:
        """저장 직전 payload 에 출처 키를 더한다. 기본 캐시는 그대로 둔다."""
        return payload

    def _write(self, path: Path, payload: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        data = gzip.compress(
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        )
        path.write_bytes(data)
        if self._size is not None:
            self._size += path.stat().st_size

    def total_bytes(self) -> int:
        if self._size is None:
            self._size = directory_bytes(self.root)
        return self._size


class TextStore(TextCache):
    """주 저장소의 공유 텍스트 저장소.

    쓰기는 샤딩 배치(``notices/``, ``hashes/<해시 앞 2자>/``)로 하고, 읽기는 새
    배치를 먼저 본 뒤 없으면 같은 루트의 옛 평면 배치를 본다. 새 배치 파일이
    깨져 있으면 옛 파일로 넘어가지 않고 ``None`` 을 돌려준다. 판정 텍스트가
    조용히 다른 판으로 바뀌는 것을 막는다.
    """

    def __init__(
        self,
        root: Path,
        *,
        source: str | None = None,
        extractor_version: str | None = None,
    ) -> None:
        super().__init__(root)
        self.source = source
        self.extractor_version_value = extractor_version

    def _notice_path(self, bid_no: str, order: str) -> Path:
        return notice_path(self.root, bid_no, order)

    def _hash_path(self, sha: str) -> Path:
        return hash_path(self.root, sha)

    def _notice_read_paths(self, bid_no: str, order: str) -> tuple[Path, ...]:
        return (
            self._notice_path(bid_no, order),
            legacy_notice_path(self.root, bid_no, order),
        )

    def _hash_read_paths(self, sha: str) -> tuple[Path, ...]:
        return (self._hash_path(sha), legacy_hash_path(self.root, sha))

    def _decorate(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.source:
            payload["source"] = self.source
        if self.extractor_version_value:
            payload["extractor_version"] = self.extractor_version_value
        return payload

    def stale_extractor_entries(
        self,
        *,
        version: str | None = None,
        kind: str | None = None,
        limit: int = 0,
    ) -> list[StaleExtractorEntry]:
        """저장소가 남기는 지문과 다른 캐시 목록. 파일은 읽기만 합니다.

        이 저장소가 새로 추출할 때 남기는 지문(``extractor_version_value``)과
        비교하므로, ``version`` 을 주지 않으면 지금 이 저장소에 저장했을 때
        남을 지문이 기준입니다. 저장소 지문이 설정되지 않았으면 현재 추출기
        지문을 벗겨 봅니다.
        """
        expected = version or self.extractor_version_value or extractor_version()
        return stale_extractor_entries(self.root, version=expected, kind=kind, limit=limit)

    def _write(self, path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        super()._write(path, payload)


def build_parser() -> argparse.ArgumentParser:
    """저장소를 읽기 전용으로 조회하는 명령줄 인자를 만듭니다."""
    parser = argparse.ArgumentParser(
        prog="text_store.py",
        description="공유 텍스트 저장소를 읽기 전용으로 조회합니다.",
    )
    parser.add_argument("--root", default=None, help="저장소 루트. 기본값은 운영 기본 경로")
    parser.add_argument(
        "--stale-extractor-version",
        action="store_true",
        help="기록된 추출기 지문이 현재 지문과 다른 캐시를 재추출 대상으로 출력합니다",
    )
    parser.add_argument(
        "--extractor-version",
        default=None,
        help="대조할 추출기 지문. 기본값은 현재 추출기 지문",
    )
    parser.add_argument(
        "--kind",
        choices=(KIND_NOTICE, KIND_HASH),
        default=None,
        help="공고 파일(notice) 또는 해시 파일(hash)만 봅니다",
    )
    parser.add_argument("--limit", type=int, default=0, help="출력 상한. 0 은 전부")
    parser.add_argument(
        "--json", action="store_true", dest="as_json", help="JSON 배열로 출력합니다"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """지문이 다른 캐시 목록을 출력합니다. 저장소 파일은 건드리지 않습니다."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.stale_extractor_version:
        parser.error("--stale-extractor-version 을 지정해야 합니다")
    entries = stale_extractor_entries(
        resolve_text_store_root(args.root),
        version=args.extractor_version,
        kind=args.kind,
        limit=args.limit,
    )
    if args.as_json:
        payload = [
            {
                "kind": entry.kind,
                "key": entry.key,
                "path": str(entry.path),
                "recorded_version": entry.recorded_version,
                "reason": entry.reason,
            }
            for entry in entries
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    for entry in entries:
        print(
            "\t".join(
                (
                    entry.kind,
                    entry.key,
                    entry.reason,
                    entry.recorded_version or "-",
                    str(entry.path),
                )
            )
        )
    return 0


def open_text_store(
    root: str | Path | None = None,
    *,
    source: str | None = None,
    extractor_version: str | None = None,
) -> TextStore:
    """운영 기본 경로의 공유 저장소를 연다."""
    return TextStore(
        resolve_text_store_root(root),
        source=source,
        extractor_version=extractor_version,
    )


if __name__ == "__main__":
    raise SystemExit(main())

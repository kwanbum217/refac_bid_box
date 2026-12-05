"""판정 엔진 공통 자료형과 Protocol.

설계 정본은 `docs/design/judge_engine_modularization_20261204.md` 4.2절입니다.
골격은 입력 단위, 분할 결과, 규칙 선언, 근거, 판정, 저장, 재처리, 평가의 자료형과
순서만 소유합니다. 영역 의미는 `DomainPlugin` 구현에 남깁니다.

기존 모듈의 자료형(`attachments.extract.TextUnit`, `method_reclass_rules.TextSegment`,
`copilot.risk_scan.TextUnit`)은 그대로 두고, 어댑터가 이 자료형으로 옮깁니다.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class TextUnit:
    """추출기가 돌려주는 입력 단위. 기존 TextUnitLike 와 호환합니다."""

    unit_type: str
    index: int
    text: str
    file_name: str = ""
    table_index: int | None = None
    cell_index: int | None = None


@dataclass(frozen=True)
class Segment:
    """분할·정규화가 끝난 판정 단위. offsets 는 compact -> display 위치 지도입니다."""

    unit: TextUnit
    display: str
    compact: str
    offsets: tuple[int, ...]
    document_kind: str = "other"
    file_priority: int = 0


@dataclass(frozen=True)
class RuleSpec:
    """규칙 표 한 행. 규칙 언어가 아니라 선언적 메타데이터입니다."""

    rule_id: str
    stage: int
    scope: str
    conclusion: str
    reason: str
    priority: int = 50
    match: str | None = None
    predicate: str | None = None
    guard: str | None = None
    applies_to: tuple[str, ...] = ()
    quote_policy: str = "matched_span"
    params: Mapping[str, Any] = field(default_factory=dict)
    version: str = ""


@dataclass(frozen=True)
class Hit:
    """규칙 하나가 만든 근거 위치."""

    rule_id: str
    segment_index: int
    start: int
    end: int
    weight: int
    conclusion: str
    reason: str


@dataclass(frozen=True)
class Finding:
    """조항별 결과. 적격심사는 판정 1건을 Finding 1건으로 표현할 수 있습니다."""

    key: str
    value: Any | None
    unit: str
    baseline: Any | None
    level: str
    location: Mapping[str, Any]
    quote: str
    quote_basis: str | None
    rule_id: str


@dataclass(frozen=True)
class Verdict:
    """엔진 출력. 단일 판정과 다건 결과를 함께 담습니다."""

    verdict: str
    reason: str
    hits: tuple[Hit, ...]
    findings: tuple[Finding, ...]
    evidence: Hit | None
    version: str


class DomainPlugin(Protocol):
    """영역 고유 로직. 골격은 이 Protocol 만 호출합니다."""

    name: str
    rule_version: str

    def segment(self, units: Sequence[TextUnit]) -> Sequence[Segment]: ...

    def detect(self, segment: Segment, rule: RuleSpec) -> Sequence[tuple[int, int]]: ...

    def guard(self, segment: Segment, span: tuple[int, int], name: str) -> bool: ...

    def extract(self, segment: Segment, span: tuple[int, int]) -> Any | None: ...

    def compare(self, finding: Finding, context: Mapping[str, Any]) -> Finding: ...

    def grade_quote(
        self, segment: Segment, span: tuple[int, int], conclusion: str
    ) -> tuple[int, str]: ...

    def recover(
        self, segments: Sequence[Segment], context: Mapping[str, Any]
    ) -> Verdict | None: ...


class JudgeEngine(Protocol):
    def judge(self, units: Sequence[TextUnit], *, context: Mapping[str, Any]) -> Verdict: ...


class VerdictStore(Protocol):
    def upsert(self, rows: Sequence[Mapping[str, Any]], *, version: str) -> int: ...

    def latest(
        self, keys: Sequence[tuple[str, str]], *, version: str | None
    ) -> Mapping[tuple[str, str], Mapping[str, Any]]: ...

    def keys_by_verdict(
        self, verdict: str, *, partition: str, version: str | None
    ) -> Sequence[tuple[str, str]]: ...


class BackfillJob(Protocol):
    def targets(self) -> Sequence[tuple[str, str]]: ...

    def run_one(self, key: tuple[str, str]) -> Mapping[str, Any]: ...

    def mark_done(self, key: tuple[str, str], result: Mapping[str, Any]) -> None: ...

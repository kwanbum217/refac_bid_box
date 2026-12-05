"""다중 모델 합의 골드와 사람 검수 감사.

이 모듈은 모델 호출 자체를 하지 않습니다. 모델 호출은 ``VoteBackend`` 구현이
담당하며, 최초 구현은 호스트 CLI 워커가 배치 디렉터리에 표 파일을 쓰는
``FileExchangeBackend``입니다. 운영 서버에서는 같은 Protocol을 구현하는 API
어댑터로 교체할 수 있습니다.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

DEFAULT_STORE_ROOT = Path("data/judge_gold")
REQUEST_FILE = "request.json"
VOTE_FILE_PREFIX = "votes_"

_METHOD_RECLASS_CODES = ("qualification", "not_qualification", "undetermined")
_COPILOT_RISK_CODES = ("high", "caution", "normal", "info")
_COPILOT_RISK_ORDER = {code: index for index, code in enumerate(_COPILOT_RISK_CODES)}
_UNSAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class Candidate:
    """규칙 판정 근거에서만 만들어지는 모델 검토 후보."""

    index: int
    text: str
    location: Mapping[str, Any] = field(default_factory=dict)
    rule_ids: tuple[str, ...] = ()
    score: int = 0


def _request_key(domain: str, key: str, rule_version: str) -> str:
    identity = f"{domain}\x1f{key}\x1f{rule_version}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class GoldRequest:
    """한 공고에 대한 모델 검토 요청."""

    domain: str
    key: str
    rule_version: str
    rule_verdict: str
    allowed_codes: tuple[str, ...]
    candidates: tuple[Candidate, ...]

    @property
    def request_key(self) -> str:
        return _request_key(self.domain, self.key, self.rule_version)


@dataclass(frozen=True)
class Vote:
    """한 모델의 독립 판정표."""

    model: str
    family: str
    code: str
    candidate_index: int | None
    quote: str
    raw: str
    created_at: str
    request_key: str | None = None


@dataclass(frozen=True)
class AutoGold:
    """다중 모델 합의를 통과한 자동 골드."""

    domain: str
    key: str
    code: str
    voters: tuple[str, ...]
    quotes: tuple[str, ...]
    rule_version_at_creation: str
    created_at: str
    invalidated: bool = False
    invalidated_reason: str | None = None
    invalidated_rule_versions: tuple[str, ...] = ()


@dataclass(frozen=True)
class HumanReview:
    """사람 검수 결과. 같은 key의 최신 기록이 자동 골드보다 우선한다."""

    domain: str
    key: str
    code: str
    created_at: str


class VoteBackend(Protocol):
    """모델 호출 백엔드 교체 경계."""

    def submit(self, requests: Sequence[GoldRequest]) -> str:
        """요청을 제출하고 배치 식별자를 반환한다."""

    def collect(self, batch_id: str) -> list[Vote]:
        """배치에 제출된 표를 수집한다."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _safe_model_name(model: str) -> str:
    safe = _UNSAFE_FILENAME.sub("-", model).strip("-.")
    return safe or "unknown-model"


def _request_to_dict(request: GoldRequest) -> dict[str, Any]:
    return {
        "domain": request.domain,
        "key": request.key,
        "request_key": request.request_key,
        "rule_version": request.rule_version,
        "rule_verdict": request.rule_verdict,
        "allowed_codes": list(request.allowed_codes),
        "candidates": [
            {
                "index": candidate.index,
                "text": candidate.text,
                "location": dict(candidate.location),
                "rule_ids": list(candidate.rule_ids),
                "score": candidate.score,
            }
            for candidate in request.candidates
        ],
    }


def request_from_dict(payload: Mapping[str, Any]) -> GoldRequest:
    candidates = tuple(
        Candidate(
            index=int(item["index"]),
            text=str(item["text"]),
            location=dict(item.get("location") or {}),
            rule_ids=tuple(str(rule_id) for rule_id in item.get("rule_ids") or ()),
            score=int(item.get("score") or 0),
        )
        for item in payload.get("candidates") or ()
    )
    request = GoldRequest(
        domain=str(payload["domain"]),
        key=str(payload["key"]),
        rule_version=str(payload["rule_version"]),
        rule_verdict=str(payload["rule_verdict"]),
        allowed_codes=tuple(str(code) for code in payload.get("allowed_codes") or ()),
        candidates=candidates,
    )
    if str(payload.get("request_key") or "") != request.request_key:
        raise ValueError("요청 키가 도메인·공고 키·규칙 버전과 일치하지 않습니다.")
    return request


def _vote_to_dict(vote: Vote) -> dict[str, Any]:
    return {
        "model": vote.model,
        "family": vote.family,
        "code": vote.code,
        "candidate_index": vote.candidate_index,
        "quote": vote.quote,
        "raw": vote.raw,
        "created_at": vote.created_at,
        "request_key": vote.request_key,
    }


def vote_from_dict(payload: Mapping[str, Any]) -> Vote:
    candidate_index = payload.get("candidate_index")
    return Vote(
        model=str(payload.get("model") or ""),
        family=str(payload.get("family") or ""),
        code=str(payload.get("code") or ""),
        candidate_index=(
            int(candidate_index)
            if isinstance(candidate_index, int) and not isinstance(candidate_index, bool)
            else None
        ),
        quote=str(payload.get("quote") or ""),
        raw=str(payload.get("raw") or json.dumps(payload, ensure_ascii=False)),
        created_at=str(payload.get("created_at") or ""),
        request_key=(
            str(payload["request_key"]) if payload.get("request_key") is not None else None
        ),
    )


class FileExchangeBackend:
    """CLI 워커가 파일로 표를 내는 배치 백엔드."""

    def __init__(self, root: Path | str = DEFAULT_STORE_ROOT / "batches") -> None:
        self.root = Path(root)

    def submit(
        self,
        requests: Sequence[GoldRequest],
        *,
        batch_id: str | None = None,
    ) -> str:
        identifier = batch_id or self._new_batch_id()
        self._validate_batch_id(identifier)
        batch_dir = self.root / identifier
        batch_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": "JUDGE_CONSENSUS_REQUEST_V1",
            "version": "1.0.0",
            "response_format": {
                "file": "votes_<model>.json",
                "contents": "one vote object per request in a JSON array",
                "model": "<model name>",
                "family": "<model family>",
                "request_key": "<exact request_key from the selected request>",
                "code": "<allowed code>",
                "candidate_index": "<1..N>",
                "quote": "<exact excerpt from selected candidate>",
                "created_at": "<ISO 8601 timestamp>",
            },
            "requests": [_request_to_dict(request) for request in requests],
        }
        (batch_dir / REQUEST_FILE).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return identifier

    def collect(self, batch_id: str) -> list[Vote]:
        self._validate_batch_id(batch_id)
        batch_dir = self.root / batch_id
        votes: list[Vote] = []
        for path in sorted(batch_dir.glob(f"{VOTE_FILE_PREFIX}*.json")):
            expected_model = path.stem.removeprefix(VOTE_FILE_PREFIX)
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                votes.append(self._invalid_vote(expected_model))
                continue
            records = payload.get("votes") if isinstance(payload, dict) else payload
            if not isinstance(records, list):
                votes.append(self._invalid_vote(expected_model))
                continue
            for record in records:
                if not isinstance(record, dict):
                    votes.append(self._invalid_vote(expected_model))
                    continue
                vote = vote_from_dict(record)
                if vote.model != expected_model:
                    votes.append(self._invalid_vote(expected_model))
                    continue
                votes.append(vote)
        return votes

    @staticmethod
    def _validate_batch_id(batch_id: str) -> None:
        if (
            not batch_id
            or batch_id in {".", ".."}
            or Path(batch_id).name != batch_id
            or "/" in batch_id
            or "\\" in batch_id
        ):
            raise ValueError("배치 식별자가 올바르지 않습니다.")

    @staticmethod
    def _new_batch_id() -> str:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        return f"{stamp}-{uuid.uuid4().hex[:8]}"

    @staticmethod
    def _invalid_vote(model: str) -> Vote:
        return Vote(
            model=model,
            family="",
            code="",
            candidate_index=None,
            quote="",
            raw="",
            created_at="",
        )


def _copilot_code_is_allowed(request: GoldRequest, code: str) -> bool:
    if request.domain != "copilot_risk":
        return code in request.allowed_codes
    if code not in request.allowed_codes:
        return False
    original = request.rule_verdict
    if original not in _COPILOT_RISK_ORDER:
        return True
    return _COPILOT_RISK_ORDER[code] >= _COPILOT_RISK_ORDER[original]


def _vote_is_valid(vote: Vote, request: GoldRequest) -> bool:
    if not vote.model or not vote.family or not vote.code:
        return False
    if vote.code not in request.allowed_codes:
        return False
    if not _copilot_code_is_allowed(request, vote.code):
        return False
    candidate_index = vote.candidate_index
    if candidate_index is None or isinstance(candidate_index, bool):
        return False
    if not 1 <= candidate_index <= len(request.candidates):
        return False
    candidate = request.candidates[candidate_index - 1]
    if candidate.index != candidate_index:
        return False
    quote = vote.quote.strip()
    if len(quote) < 8:
        return False
    normalized_quote = re.sub(r"\s+", " ", quote)
    normalized_candidate = re.sub(r"\s+", " ", candidate.text).strip()
    return normalized_quote in normalized_candidate


def aggregate(
    votes: Sequence[Vote],
    request: GoldRequest | None = None,
    *,
    min_voters: int = 3,
    min_families: int = 3,
    known_request_keys: Collection[str] | None = None,
) -> AutoGold | None:
    """독립 표를 집계해 엄격한 합의를 통과한 자동 골드만 반환한다.

    무효 표가 하나라도 있으면 합의 실패로 처리한다. 같은 모델을 여러 번 세거나
    모델 계열만 여러 개로 세어 수를 채우지 않는다.
    """
    if request is None or min_voters < 1 or min_families < 1:
        return None
    if any(not vote.request_key for vote in votes):
        return None
    if known_request_keys is not None:
        valid_request_keys = set(known_request_keys)
        if request.request_key not in valid_request_keys:
            return None
        if any(vote.request_key not in valid_request_keys for vote in votes):
            return None
    applicable = [vote for vote in votes if vote.request_key == request.request_key]
    if not applicable or any(not _vote_is_valid(vote, request) for vote in applicable):
        return None
    if len({vote.model for vote in applicable}) != len(applicable):
        return None
    if any(vote.code == "undetermined" for vote in applicable):
        return None
    codes = {vote.code for vote in applicable}
    if len(codes) != 1:
        return None
    if len({vote.model for vote in applicable}) < min_voters:
        return None
    if len({vote.family for vote in applicable}) < min_families:
        return None
    code = next(iter(codes))
    return AutoGold(
        domain=request.domain,
        key=request.key,
        code=code,
        voters=tuple(vote.model for vote in applicable),
        quotes=tuple(vote.quote for vote in applicable),
        rule_version_at_creation=request.rule_version,
        created_at=max(vote.created_at for vote in applicable) or _now(),
    )


def _auto_to_dict(auto: AutoGold) -> dict[str, Any]:
    return {
        "domain": auto.domain,
        "key": auto.key,
        "code": auto.code,
        "voters": list(auto.voters),
        "quotes": list(auto.quotes),
        "rule_version_at_creation": auto.rule_version_at_creation,
        "created_at": auto.created_at,
        "invalidated": auto.invalidated,
        "invalidated_reason": auto.invalidated_reason,
        "invalidated_rule_versions": list(auto.invalidated_rule_versions),
    }


def _auto_from_dict(payload: Mapping[str, Any]) -> AutoGold:
    return AutoGold(
        domain=str(payload["domain"]),
        key=str(payload["key"]),
        code=str(payload["code"]),
        voters=tuple(str(item) for item in payload.get("voters") or ()),
        quotes=tuple(str(item) for item in payload.get("quotes") or ()),
        rule_version_at_creation=str(payload["rule_version_at_creation"]),
        created_at=str(payload["created_at"]),
        invalidated=bool(payload.get("invalidated")),
        invalidated_reason=(
            str(payload["invalidated_reason"])
            if payload.get("invalidated_reason") is not None
            else None
        ),
        invalidated_rule_versions=tuple(
            str(item) for item in payload.get("invalidated_rule_versions") or ()
        ),
    )


def _human_to_dict(review: HumanReview) -> dict[str, Any]:
    return {
        "domain": review.domain,
        "key": review.key,
        "code": review.code,
        "created_at": review.created_at,
    }


def _human_from_dict(payload: Mapping[str, Any]) -> HumanReview:
    return HumanReview(
        domain=str(payload["domain"]),
        key=str(payload["key"]),
        code=str(payload["code"]),
        created_at=str(payload["created_at"]),
    )


class GoldStore:
    """골드·사람 검수·감사 표본을 런타임 JSONL 파일로 보관한다."""

    def __init__(self, root: Path | str = DEFAULT_STORE_ROOT) -> None:
        self.root = Path(root)

    def auto_path(self, domain: str) -> Path:
        return self.root / f"auto_{domain}.jsonl"

    def human_path(self, domain: str) -> Path:
        return self.root / f"human_{domain}.jsonl"

    def audit_path(self, domain: str) -> Path:
        return self.root / f"audit_queue_{domain}.jsonl"

    def failure_path(self, domain: str) -> Path:
        return self.root / f"consensus_failures_{domain}.jsonl"

    @staticmethod
    def _read_jsonl(path: Path) -> list[dict[str, Any]]:
        if not path.is_file():
            return []
        records: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            payload = json.loads(line)
            if isinstance(payload, dict):
                records.append(payload)
        return records

    @staticmethod
    def _write_jsonl(path: Path, records: Sequence[Mapping[str, Any]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        content = "".join(
            json.dumps(dict(record), ensure_ascii=False, sort_keys=True) + "\n"
            for record in records
        )
        path.write_text(content, encoding="utf-8")

    def load_auto(self, domain: str) -> list[AutoGold]:
        return [_auto_from_dict(record) for record in self._read_jsonl(self.auto_path(domain))]

    def save_auto(self, auto: AutoGold) -> bool:
        records = self._read_jsonl(self.auto_path(auto.domain))
        if any(
            record.get("key") == auto.key
            and record.get("rule_version_at_creation") == auto.rule_version_at_creation
            for record in records
        ):
            return False
        records.append(_auto_to_dict(auto))
        self._write_jsonl(self.auto_path(auto.domain), records)
        return True

    def load_human(self, domain: str) -> list[HumanReview]:
        return [_human_from_dict(record) for record in self._read_jsonl(self.human_path(domain))]

    def save_failure(self, failure: Mapping[str, Any]) -> None:
        domain = str(failure["domain"])
        path = self.failure_path(domain)
        records = self._read_jsonl(path)
        identity = tuple(
            str(failure.get(field) or "") for field in ("domain", "key", "rule_version", "batch_id")
        )
        if any(
            tuple(
                str(record.get(field) or "")
                for field in ("domain", "key", "rule_version", "batch_id")
            )
            == identity
            for record in records
        ):
            return
        records.append(dict(failure))
        self._write_jsonl(path, records)

    def ingest_review(
        self,
        payload: Mapping[str, Any] | Sequence[Mapping[str, Any]],
        *,
        domain: str | None = None,
    ) -> list[HumanReview]:
        if isinstance(payload, Mapping):
            raw_reviews = payload.get("reviews")
            if raw_reviews is None:
                raw_reviews = [payload]
        else:
            raw_reviews = payload
        if not isinstance(raw_reviews, Sequence) or isinstance(raw_reviews, str | bytes):
            raise ValueError("사람 검수 형식을 읽을 수 없습니다.")
        reviews: list[HumanReview] = []
        for item in raw_reviews:
            if not isinstance(item, Mapping):
                raise ValueError("사람 검수 항목은 객체여야 합니다.")
            review_domain = str(item.get("domain") or domain or "")
            key = str(item["key"])
            code = str(item["code"])
            if not review_domain or not key or not code:
                raise ValueError("사람 검수에는 domain·key·code가 필요합니다.")
            review = HumanReview(
                domain=review_domain,
                key=key,
                code=code,
                created_at=str(item.get("created_at") or _now()),
            )
            reviews.append(review)
            self._append_human(review)
            self._invalidate_conflicting_auto(review)
        return reviews

    def _append_human(self, review: HumanReview) -> None:
        path = self.human_path(review.domain)
        records = self._read_jsonl(path)
        if any(
            record.get("key") == review.key
            and record.get("code") == review.code
            and record.get("created_at") == review.created_at
            for record in records
        ):
            return
        records.append(_human_to_dict(review))
        self._write_jsonl(path, records)

    def _invalidate_conflicting_auto(self, review: HumanReview) -> None:
        path = self.auto_path(review.domain)
        records = self._read_jsonl(path)
        changed = False
        for record in records:
            if record.get("key") != review.key or record.get("code") == review.code:
                continue
            if record.get("invalidated"):
                continue
            version = str(record.get("rule_version_at_creation") or "")
            record["invalidated"] = True
            record["invalidated_reason"] = (
                f"human_review_conflict: human={review.code}, auto={record.get('code')}"
            )
            versions = list(record.get("invalidated_rule_versions") or ())
            if version and version not in versions:
                versions.append(version)
            record["invalidated_rule_versions"] = versions
            changed = True
        if changed:
            self._write_jsonl(path, records)

    def sample_audit(
        self,
        domain: str,
        n: int,
        *,
        seed: int = 0,
    ) -> list[dict[str, Any]]:
        if n < 0:
            raise ValueError("감사 표본 수는 음수일 수 없습니다.")
        failures = self._read_jsonl(self.failure_path(domain))
        autos = [
            record
            for record in self._read_jsonl(self.auto_path(domain))
            if not record.get("invalidated")
        ]
        selected: list[dict[str, Any]] = []
        for failure in failures[:n]:
            selected.append({**failure, "source": "consensus_failure"})
        remaining = n - len(selected)
        if remaining > 0:
            ordered_autos = sorted(
                autos,
                key=lambda auto: hashlib.sha256(f"{seed}:{auto.get('key')}".encode()).hexdigest(),
            )
            for auto in ordered_autos[: min(remaining, len(ordered_autos))]:
                selected.append(
                    {
                        "domain": domain,
                        "key": auto.get("key"),
                        "code": auto.get("code"),
                        "rule_version": auto.get("rule_version_at_creation"),
                        "source": "auto_gold",
                    }
                )
        self._write_jsonl(self.audit_path(domain), selected)
        return selected


def export_gold(
    domain: str,
    judge_fn: Callable[[str], str | None],
    *,
    store: GoldStore | None = None,
) -> dict[str, Any]:
    """사람 골드와 유효 자동 골드를 승격 게이트 입력 형식으로 내보낸다."""
    gold_store = store or GoldStore()
    human_by_key = {review.key: review for review in gold_store.load_human(domain)}
    auto_by_key = {auto.key: auto for auto in gold_store.load_auto(domain) if not auto.invalidated}
    cases: list[dict[str, Any]] = []
    for key in sorted(human_by_key.keys() | auto_by_key.keys()):
        human = human_by_key.get(key)
        auto = auto_by_key.get(key)
        if human is not None:
            expected = human.code
            source = "human"
        elif auto is not None:
            expected = auto.code
            source = "auto"
        else:
            continue
        actual = judge_fn(key)
        if actual is None:
            continue
        cases.append(
            {
                "key": key,
                "expected": expected,
                "actual": actual,
                "source": source,
            }
        )
    return {"cases": cases}


def auto_gold_accuracy(
    domain: str,
    *,
    store: GoldStore | None = None,
) -> dict[str, Any]:
    """사람 검수와 겹친 자동 골드의 일치율과 표본 수를 계산한다."""
    gold_store = store or GoldStore()
    human_by_key = {review.key: review for review in gold_store.load_human(domain)}
    matched = 0
    total = 0
    for auto in gold_store.load_auto(domain):
        human = human_by_key.get(auto.key)
        if human is None:
            continue
        total += 1
        if human.code == auto.code:
            matched += 1
    accuracy = matched / total if total else None
    return {"matched": matched, "sample_size": total, "accuracy": accuracy}


def build_requests(
    domain: str,
    keys: Sequence[str],
    rule_version: str,
    judge_results: Mapping[str, Mapping[str, Any]],
    *,
    candidate_builder: Callable[[str, Mapping[str, Any]], Sequence[Candidate]] | None = None,
) -> list[GoldRequest]:
    """기존 규칙 판정 결과에서 후보를 만들어 모델 요청을 구성한다.

    ``candidate_builder``를 주입하면 운영 코드에서 규칙 근거를 고르는 정책을
    그대로 재사용할 수 있다. 기본 변환은 명시된 ``candidates`` 또는 Finding의
    ``quote``·``location``만 사용하므로 문서 원문 전체를 모델에 전달하지 않는다.
    """
    requests: list[GoldRequest] = []
    for key in keys:
        result = judge_results.get(key)
        if result is None:
            continue
        rule_verdict = str(result.get("verdict") or result.get("level") or "")
        if candidate_builder is not None:
            candidates = tuple(candidate_builder(key, result))
        else:
            candidates = tuple(_candidates_from_result(result))
        if not candidates:
            continue
        requests.append(
            GoldRequest(
                domain=domain,
                key=key,
                rule_version=rule_version,
                rule_verdict=rule_verdict,
                allowed_codes=allowed_codes_for(domain, rule_verdict),
                candidates=candidates,
            )
        )
    return requests


def _candidates_from_result(result: Mapping[str, Any]) -> list[Candidate]:
    explicit = result.get("candidates")
    if isinstance(explicit, Sequence) and not isinstance(explicit, str | bytes):
        candidates: list[Candidate] = []
        for index, item in enumerate(explicit, start=1):
            if not isinstance(item, Mapping):
                continue
            text = str(item.get("text") or "")
            if not text:
                continue
            candidates.append(
                Candidate(
                    index=int(item.get("index") or index),
                    text=text,
                    location=dict(item.get("location") or {}),
                    rule_ids=tuple(str(rule_id) for rule_id in item.get("rule_ids") or ()),
                    score=int(item.get("score") or 0),
                )
            )
        if candidates:
            return candidates
    findings = result.get("findings")
    if not isinstance(findings, Sequence) or isinstance(findings, str | bytes):
        return []
    candidates = []
    for index, finding in enumerate(findings, start=1):
        if not isinstance(finding, Mapping):
            continue
        quote = str(finding.get("quote") or "")
        if not quote:
            continue
        rule_id = finding.get("rule_id")
        candidates.append(
            Candidate(
                index=index,
                text=quote,
                location=dict(finding.get("location") or {}),
                rule_ids=(str(rule_id),) if rule_id else (),
                score=0,
            )
        )
    return candidates


def sample_audit(
    n: int,
    seed: int,
    *,
    domain: str = "method_reclass",
    store: GoldStore | None = None,
) -> list[dict[str, Any]]:
    """합의 실패를 먼저 넣고 자동 골드에서 나머지 표본을 무작위 선택한다."""
    gold_store = store or GoldStore()
    return gold_store.sample_audit(domain, n, seed=seed)


def ingest_review(
    path: Path | str,
    *,
    domain: str | None = None,
    store: GoldStore | None = None,
) -> list[HumanReview]:
    """사람 검수 JSON 파일을 읽어 사람 골드와 자동 골드 무효화를 반영한다."""
    review_path = Path(path)
    payload = json.loads(review_path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping | list):
        raise ValueError("사람 검수 형식을 읽을 수 없습니다.")
    gold_store = store or GoldStore()
    return gold_store.ingest_review(payload, domain=domain)


def allowed_codes_for(domain: str, rule_verdict: str) -> tuple[str, ...]:
    """설계 8.2의 영역별 허용 코드를 반환한다."""
    if domain == "method_reclass":
        return _METHOD_RECLASS_CODES
    if domain == "copilot_risk":
        if rule_verdict == "caution":
            return ("caution", "normal", "info")
        return _COPILOT_RISK_CODES
    return ()

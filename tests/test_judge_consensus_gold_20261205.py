"""다중 모델 합의 골드 시험(2026-12-05).

합성 후보·표만 사용하며 운영 DB·네트워크·실제 모델은 호출하지 않습니다.
새 심볼 import 는 기준 코드에서 수집 오류가 나지 않도록 시험 함수 안에서 합니다.
"""

from __future__ import annotations

import json
from pathlib import Path


def _request(*, domain: str = "method_reclass", rule_verdict: str = "undetermined"):
    from src.app.services.judge.consensus_gold import Candidate, GoldRequest

    return GoldRequest(
        domain=domain,
        key="R25BK0001",
        rule_version="r14-20261204",
        rule_verdict=rule_verdict,
        allowed_codes=(
            ("qualification", "not_qualification", "undetermined")
            if domain == "method_reclass"
            else ("high", "caution", "normal", "info")
        ),
        candidates=(
            Candidate(
                index=1,
                text="납품 기한은 계약签订 후 30일 이내로 한다.",
                location={"file_name": "공고.pdf", "paragraph": 4},
                rule_ids=("R14-1",),
                score=90,
            ),
        ),
    )


def _vote(
    model: str,
    family: str,
    code: str = "qualification",
    *,
    quote: str = "계약签订 후 30일 이내",
    candidate_index: int = 1,
):
    from src.app.services.judge.consensus_gold import Vote

    return Vote(
        model=model,
        family=family,
        code=code,
        candidate_index=candidate_index,
        quote=quote,
        raw=json.dumps({"code": code}, ensure_ascii=False),
        created_at="2026-12-05T00:00:00+00:00",
    )


def test_consensus_gold_module_exists() -> None:
    module_path = Path("src/app/services/judge/consensus_gold.py")
    assert module_path.is_file()


def test_three_families_with_same_code_are_accepted() -> None:
    from src.app.services.judge.consensus_gold import aggregate

    request = _request()
    votes = (
        _vote("claude", "anthropic"),
        _vote("gemini", "google"),
        _vote("gpt", "openai"),
    )

    gold = aggregate(votes, request)

    assert gold is not None
    assert gold.code == "qualification"
    assert gold.voters == ("claude", "gemini", "gpt")
    assert len(gold.quotes) == 3


def test_three_votes_from_one_family_are_rejected() -> None:
    from src.app.services.judge.consensus_gold import aggregate

    request = _request()
    votes = (
        _vote("claude-1", "anthropic"),
        _vote("claude-2", "anthropic"),
        _vote("claude-3", "anthropic"),
    )

    assert aggregate(votes, request) is None


def test_one_disagreeing_vote_rejects_consensus() -> None:
    from src.app.services.judge.consensus_gold import aggregate

    request = _request()
    votes = (
        _vote("claude", "anthropic"),
        _vote("gemini", "google"),
        _vote("gpt", "openai", "not_qualification"),
    )

    assert aggregate(votes, request) is None


def test_quote_outside_candidate_rejects_consensus() -> None:
    from src.app.services.judge.consensus_gold import aggregate

    request = _request()
    votes = (
        _vote("claude", "anthropic"),
        _vote("gemini", "google"),
        _vote("gpt", "openai", quote="문서에 없는 근거"),
    )

    assert aggregate(votes, request) is None


def test_undetermined_consensus_is_not_gold() -> None:
    from src.app.services.judge.consensus_gold import aggregate

    request = _request()
    votes = (
        _vote("claude", "anthropic", "undetermined"),
        _vote("gemini", "google", "undetermined"),
        _vote("gpt", "openai", "undetermined"),
    )

    assert aggregate(votes, request) is None


def test_copilot_risk_cannot_escalate_original_level() -> None:
    from src.app.services.judge.consensus_gold import aggregate

    request = _request(domain="copilot_risk", rule_verdict="caution")
    votes = (
        _vote("claude", "anthropic", "high"),
        _vote("gemini", "google", "high"),
        _vote("gpt", "openai", "high"),
    )

    assert aggregate(votes, request) is None


def test_human_gold_is_prioritized_and_invalidates_conflicting_auto_gold(
    tmp_path: Path,
) -> None:
    from src.app.services.judge.consensus_gold import AutoGold, GoldStore, export_gold

    store = GoldStore(tmp_path)
    auto = AutoGold(
        domain="method_reclass",
        key="R25BK0001",
        code="qualification",
        voters=("claude", "gemini", "gpt"),
        quotes=("근거 1", "근거 2", "근거 3"),
        rule_version_at_creation="r14-20261204",
        created_at="2026-12-05T00:00:00+00:00",
    )
    store.save_auto(auto)
    store.ingest_review(
        {
            "reviews": [
                {
                    "domain": "method_reclass",
                    "key": "R25BK0001",
                    "code": "not_qualification",
                }
            ]
        }
    )

    payload = export_gold(
        "method_reclass",
        lambda key: "qualification",
        store=store,
    )

    assert payload["cases"] == [
        {
            "key": "R25BK0001",
            "expected": "not_qualification",
            "actual": "qualification",
            "source": "human",
        }
    ]
    stored_auto = store.load_auto("method_reclass")[0]
    assert stored_auto.invalidated is True
    assert stored_auto.invalidated_reason
    assert stored_auto.invalidated_rule_versions == ("r14-20261204",)


def test_audit_sample_prioritizes_consensus_failures(tmp_path: Path) -> None:
    from src.app.services.judge.consensus_gold import AutoGold, GoldStore, sample_audit

    store = GoldStore(tmp_path)
    store.save_failure(
        {
            "domain": "method_reclass",
            "key": "R25BK0002",
            "rule_version": "r14-20261204",
            "reason": "code_disagreement",
        }
    )
    store.save_auto(
        AutoGold(
            domain="method_reclass",
            key="R25BK0001",
            code="qualification",
            voters=("claude", "gemini", "gpt"),
            quotes=("근거 1", "근거 2", "근거 3"),
            rule_version_at_creation="r14-20261204",
            created_at="2026-12-05T00:00:00+00:00",
        )
    )

    samples = sample_audit(2, 7, domain="method_reclass", store=store)

    assert samples[0]["key"] == "R25BK0002"
    assert samples[0]["source"] == "consensus_failure"
    assert {item["source"] for item in samples} == {"consensus_failure", "auto_gold"}


def test_export_gold_is_readable_by_promotion_gate(tmp_path: Path) -> None:
    from src.app.services.judge.consensus_gold import AutoGold, GoldStore, export_gold
    from src.app.services.judge.evaluate import gold_regressions

    store = GoldStore(tmp_path)
    store.save_auto(
        AutoGold(
            domain="method_reclass",
            key="R25BK0001",
            code="qualification",
            voters=("claude", "gemini", "gpt"),
            quotes=("근거 1", "근거 2", "근거 3"),
            rule_version_at_creation="r14-20261204",
            created_at="2026-12-05T00:00:00+00:00",
        )
    )
    path = tmp_path / "export.json"
    path.write_text(
        json.dumps(
            export_gold(
                "method_reclass",
                lambda key: "qualification",
                store=store,
            ),
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    count, keys = gold_regressions(path)

    assert count == 0
    assert keys == ()


def test_auto_gold_save_is_idempotent(tmp_path: Path) -> None:
    from src.app.services.judge.consensus_gold import AutoGold, GoldStore

    store = GoldStore(tmp_path)
    auto = AutoGold(
        domain="method_reclass",
        key="R25BK0001",
        code="qualification",
        voters=("claude", "gemini", "gpt"),
        quotes=("근거 1", "근거 2", "근거 3"),
        rule_version_at_creation="r14-20261204",
        created_at="2026-12-05T00:00:00+00:00",
    )

    store.save_auto(auto)
    store.save_auto(auto)

    assert len(store.load_auto("method_reclass")) == 1


def test_file_exchange_backend_reads_model_vote_files(tmp_path: Path) -> None:
    from src.app.services.judge.consensus_gold import FileExchangeBackend

    backend = FileExchangeBackend(tmp_path)
    batch_id = backend.submit([_request()])
    votes_path = tmp_path / batch_id / "votes_claude.json"
    votes_path.write_text(
        json.dumps(
            [
                {
                    "model": "claude",
                    "family": "anthropic",
                    "code": "qualification",
                    "candidate_index": 1,
                    "quote": "계약签订 후 30일 이내",
                    "raw": "{}",
                    "created_at": "2026-12-05T00:00:00+00:00",
                    "request_key": "R25BK0001",
                }
            ]
        ),
        encoding="utf-8",
    )

    votes = backend.collect(batch_id)

    assert len(votes) == 1
    assert votes[0].family == "anthropic"
    assert votes[0].request_key == "R25BK0001"

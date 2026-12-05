#!/usr/bin/env python3
"""다중 모델 합의 골드 배치·수집·감사 CLI.

모델 호출은 하지 않습니다. prepare는 규칙 판정 결과에서 후보를 골라 요청
파일만 만들고, collect는 호스트 CLI 워커가 남긴 표 파일을 읽어 합의합니다.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from src.app.services.judge.consensus_gold import (
    FileExchangeBackend,
    GoldStore,
    aggregate,
    build_requests,
    export_gold,
    ingest_review,
    request_from_dict,
    sample_audit,
)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_keys(path: Path) -> list[str]:
    payload = _read_json(path)
    if isinstance(payload, list):
        return [str(item) for item in payload]
    if isinstance(payload, dict):
        if "keys" in payload:
            return [str(item) for item in payload["keys"]]
        return [str(item) for item in payload]
    raise ValueError(f"대상 공고 키 파일 형식을 읽을 수 없습니다: {path}")


def _read_judge_results(path: Path) -> dict[str, dict[str, Any]]:
    payload = _read_json(path)
    if isinstance(payload, dict) and isinstance(payload.get("results"), dict):
        payload = payload["results"]
    if not isinstance(payload, dict):
        raise ValueError(f"규칙 판정 결과 형식을 읽을 수 없습니다: {path}")
    results: dict[str, dict[str, Any]] = {}
    for key, value in payload.items():
        if isinstance(value, dict):
            results[str(key)] = value
    return results


def _prepare(args: argparse.Namespace) -> dict[str, Any]:
    keys = _read_keys(args.keys)
    results = _read_judge_results(args.judge_results)
    requests = build_requests(args.domain, keys, args.rule_version, results)
    if not requests:
        raise ValueError("규칙 판정 근거에서 만들 수 있는 후보가 없습니다.")
    batch_dir = args.batch_dir.resolve()
    backend = FileExchangeBackend(batch_dir.parent)
    backend.submit(requests, batch_id=batch_dir.name)
    return {
        "batch_dir": str(batch_dir),
        "request_count": len(requests),
        "keys": [request.key for request in requests],
    }


def _load_requests(batch_dir: Path) -> list[Any]:
    payload = _read_json(batch_dir / "request.json")
    raw_requests = payload.get("requests") if isinstance(payload, dict) else payload
    if not isinstance(raw_requests, list):
        raise ValueError("요청 파일 형식을 읽을 수 없습니다.")
    return [request_from_dict(item) for item in raw_requests]


def _collect(args: argparse.Namespace) -> dict[str, Any]:
    batch_dir = args.batch_dir.resolve()
    requests = _load_requests(batch_dir)
    backend = FileExchangeBackend(batch_dir.parent)
    votes = backend.collect(batch_dir.name)
    store = GoldStore(args.store_root)
    known_request_keys = {request.request_key for request in requests}
    accepted = 0
    failed = 0
    for request in requests:
        gold = aggregate(
            votes,
            request,
            known_request_keys=known_request_keys,
        )
        if gold is None:
            failed += 1
            store.save_failure(
                {
                    "domain": request.domain,
                    "key": request.key,
                    "rule_version": request.rule_version,
                    "batch_id": batch_dir.name,
                    "reason": "consensus_not_formed",
                }
            )
            continue
        if store.save_auto(gold):
            accepted += 1
    return {
        "batch_dir": str(batch_dir),
        "request_count": len(requests),
        "vote_count": len(votes),
        "accepted": accepted,
        "failed": failed,
    }


def _audit_sample(args: argparse.Namespace) -> dict[str, Any]:
    store = GoldStore(args.store_root)
    samples = sample_audit(args.n, args.seed, domain=args.domain, store=store)
    return {
        "domain": args.domain,
        "sample_count": len(samples),
        "queue": str(store.audit_path(args.domain)),
    }


def _ingest_review(args: argparse.Namespace) -> dict[str, Any]:
    store = GoldStore(args.store_root)
    reviews = ingest_review(args.path, domain=args.domain, store=store)
    return {"review_count": len(reviews)}


def _export(args: argparse.Namespace) -> dict[str, Any]:
    results = _read_judge_results(args.judge_results)
    store = GoldStore(args.store_root)
    payload = export_gold(
        args.domain,
        lambda key: str(results[key]["actual"]) if "actual" in results.get(key, {}) else None,
        store=store,
    )
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return {"case_count": len(payload["cases"]), "output": str(args.output or "")}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser("prepare", help="규칙 근거 후보로 요청 배치 생성")
    prepare.add_argument("--batch-dir", type=Path, required=True)
    prepare.add_argument("--keys", type=Path, required=True)
    prepare.add_argument("--judge-results", type=Path, required=True)
    prepare.add_argument("--domain", choices=("method_reclass", "copilot_risk"), required=True)
    prepare.add_argument("--rule-version", required=True)
    prepare.set_defaults(handler=_prepare)

    collect = subparsers.add_parser("collect", help="표 파일을 수집해 합의·저장")
    collect.add_argument("--batch-dir", type=Path, required=True)
    collect.add_argument("--store-root", type=Path, default=Path("data/judge_gold"))
    collect.set_defaults(handler=_collect)

    audit = subparsers.add_parser("audit-sample", help="합의 실패 우선 감사 표본 생성")
    audit.add_argument("--domain", choices=("method_reclass", "copilot_risk"), required=True)
    audit.add_argument("--n", type=int, required=True)
    audit.add_argument("--seed", type=int, default=0)
    audit.add_argument("--store-root", type=Path, default=Path("data/judge_gold"))
    audit.set_defaults(handler=_audit_sample)

    ingest = subparsers.add_parser("ingest-review", help="사람 검수 결과 반영")
    ingest.add_argument("--path", type=Path, required=True)
    ingest.add_argument("--domain", choices=("method_reclass", "copilot_risk"))
    ingest.add_argument("--store-root", type=Path, default=Path("data/judge_gold"))
    ingest.set_defaults(handler=_ingest_review)

    export = subparsers.add_parser("export", help="승격 게이트용 골드 JSON 내보내기")
    export.add_argument("--domain", choices=("method_reclass", "copilot_risk"), required=True)
    export.add_argument("--judge-results", type=Path, required=True)
    export.add_argument("--output", type=Path)
    export.add_argument("--store-root", type=Path, default=Path("data/judge_gold"))
    export.set_defaults(handler=_export)
    return parser


def main() -> int:
    args = _parser().parse_args()
    result = args.handler(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

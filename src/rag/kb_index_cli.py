"""src/rag/kb_index_cli.py

일일 갱신의 KB 색인을 별도 프로세스에서 실행하는 진입점.

색인은 벡터 인덱스 메모리를 잡는 작업이므로 worker 프로세스에서 직접 부르지
않습니다. 이 프로세스가 끝나면 운영체제가 색인 메모리를 전부 회수합니다.
결과는 표준출력의 JSON 한 줄로 돌려주고, 실패하면 0 이 아닌 코드로 끝납니다.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from datetime import datetime
from typing import Any


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m src.rag.kb_index_cli")
    parser.add_argument("--execution-id", default="")
    parser.add_argument("--collected-since", default="")
    return parser.parse_args(argv)


def _parse_collected_since(raw: str) -> datetime | None:
    text = raw.strip()
    if not text:
        return None
    return datetime.fromisoformat(text)


def _run_rebuild(execution_id: str, collected_since: datetime | None) -> dict[str, Any]:
    from src.app.core.db import SessionLocal
    from src.app.services.kb_builder import rebuild_knowledge_base

    db = SessionLocal()
    try:
        return rebuild_knowledge_base(
            db, pipeline_run_id=execution_id, collected_since=collected_since
        )
    except Exception as exc:
        with contextlib.suppress(Exception):
            db.rollback()
        return {"status": "failed", "summary": str(exc), "metrics": {}}
    finally:
        with contextlib.suppress(Exception):
            db.close()


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        collected_since = _parse_collected_since(args.collected_since)
        outcome = _run_rebuild(args.execution_id, collected_since)
    except Exception as exc:
        outcome = {"status": "failed", "summary": str(exc), "metrics": {}}

    payload = dict(outcome) if isinstance(outcome, dict) else {}
    payload.setdefault("status", "failed")
    payload.setdefault("summary", "")
    payload.setdefault("metrics", {})
    print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
    return 0 if payload.get("status") in {"success", "partial_success"} else 1


if __name__ == "__main__":
    sys.exit(main())

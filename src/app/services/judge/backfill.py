"""재처리 작업 계약의 실행 골격.

설계 정본 6.2절에 따라 `BackfillJob` 의 `targets`·`run_one`·`mark_done` 인터페이스만
정의하고, 완료 표시의 영속 방식은 넣지 않습니다. 완료 표시 영속화는 새 테이블·컬럼을
요구할 수 있어 스키마 변경 승인 뒤로 미룹니다.
"""

from __future__ import annotations

from .types import BackfillJob


class BackfillRunner:
    """`BackfillJob` 대상 목록을 순서대로 실행하는 골격.

    완료 표시는 `job.mark_done` 에 위임합니다. 이 클래스는 대상 순회와 실행 순서만
    소유하며 어떤 저장소에도 쓰지 않습니다.
    """

    def __init__(self, job: BackfillJob) -> None:
        self._job = job

    def run(self) -> int:
        done = 0
        for key in self._job.targets():
            result = self._job.run_one(key)
            self._job.mark_done(key, result)
            done += 1
        return done


__all__ = ["BackfillRunner"]

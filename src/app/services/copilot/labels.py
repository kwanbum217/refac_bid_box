"""코파일럿 카드 항목 상태 라벨.

웹 탭(`copilot-strategy.js`), 인쇄용 리포트 템플릿, 서버 PDF 가 같은 문구를
쓰도록 파이썬 상수 한 곳에 둡니다. 상태 코드는 카드 공통 스키마(4.2)의
`status` 값과 같습니다.
"""

from __future__ import annotations

STATUS_LABELS: dict[str, str] = {
    "ok": "충족",
    "warn": "주의",
    "fail": "불충족",
    "unknown": "확인 필요",
    "pending": "준비 중",
    "collecting": "원문 수집 중",
    "unavailable": "원문 없음",
}

__all__ = ["STATUS_LABELS"]

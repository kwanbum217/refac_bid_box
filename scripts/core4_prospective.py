#!/usr/bin/env python3
"""4개 업종 학습 범위 비교 실험의 얇은 명령줄 진입점.

실제 명령줄 처리는 `python -m src.ml.core4_prospective` 와 같은 모듈
(`src/ml/core4_prospective.py`)에 있다. 이 파일은 저장소 루트에서 직접 실행할 때
모듈 경로를 보장하는 역할만 한다.
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.ml.core4_prospective import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())

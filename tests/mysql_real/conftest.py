"""mysql_real 표지 시험의 공용 픽스처.

전용 스키마(`test_mysql_real_*`) 생성과 DROP 은 `tests/conftest.py` 의
`mysql_real_schema_engine` 이 담당합니다. 여기서는 그 엔진에 묶인 세션을
제공합니다.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session


@pytest.fixture
def mysql_real_session(mysql_real_schema_engine: Engine) -> Iterator[Session]:
    with Session(mysql_real_schema_engine) as session:
        yield session

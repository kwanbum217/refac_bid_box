"""실제 HWP 5.x 원문의 표 셀 분류 시험.

원문(`data/sources/qualification/files/` 아래)은 저장소에 커밋되지 않으므로
`data_assets` 마커를 붙이고, 파일이 없으면 건너뜁니다. Capsule 이 지목한
`[별표 5] 용역 분야별 평가방법.hwp` 사본 2개는 표 컨트롤이 0건이라 표 셀이
없습니다(실측). `현  행` 셀이 실제로 있는 첫 원문은 부산 신구대비표입니다.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.data_assets

FILES_DIR = Path("data/sources/qualification/files")
TARGETS = ("*busan_general_compare.hwp",)


def _target() -> Path:
    for pattern in TARGETS:
        matches = sorted(FILES_DIR.glob(f"**/{pattern}"))
        if matches:
            return matches[0]
    pytest.skip("실제 HWP 원문이 없습니다.")


def test_real_hwp_table_cells_are_classified() -> None:
    from src.app.services.attachments.extract import extract_text

    path = _target()
    units = extract_text(path.read_bytes(), path.name)

    cells = [unit for unit in units if unit.unit_type == "cell"]
    assert units
    assert cells
    assert any(unit.text.strip() == "현  행" for unit in cells)
    assert any(unit.text.strip() == "개  정" for unit in cells)
    assert any(unit.text.strip() == "비고" for unit in cells)
    assert [unit.cell_index for unit in cells[:3]] == [1, 2, 3]
    assert all(unit.table_index is not None and unit.cell_index is not None for unit in cells)

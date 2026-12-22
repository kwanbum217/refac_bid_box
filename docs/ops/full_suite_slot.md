# 전량 시험 슬롯 잠금

> 작성일: 2026-12-22
> 적용: `tests/conftest.py`, `scripts/full_suite_slot.py`
> 시험: `tests/test_full_suite_slot_20261222.py`

## 배경

여러 워크트리·세션이 전량 pytest 를 동시에 돌리면 이 Mac 의 메모리와 스왑이 고갈돼
운영 DB 헬스까지 흔들렸습니다. 같은 git 공통 디렉터리를 쓰는 모든 워크트리를 통틀어
전량 시험은 한 번에 하나만 실행하고 나머지는 차례를 기다리게 합니다.

## 동작

- 잠금은 운영체제 파일 잠금(POSIX `flock`, Windows `msvcrt.locking`)입니다. 잠금 파일은
  `git rev-parse --git-common-dir` 아래 `full_suite_slot.lock`, 점유 정보는 같은 위치의
  `full_suite_slot.info` 에 둡니다. 프로세스가 강제 종료되면 운영체제가 잠금을 자동으로
  풀므로 남은 잠금 파일이 다음 실행을 막지 않습니다.
- `tests/conftest.py` 의 `pytest_configure` 가 실제 pytest 실행에서만 슬롯을 잡습니다.
  단위 시험이 가짜 config 로 `pytest_configure` 를 직접 부를 때는 잠그지 않습니다.
- 대상은 수집 대상 시험 파일이 100개 이상인 실행의 컨트롤러 프로세스입니다. xdist
  worker(`workerinput` 또는 `PYTEST_XDIST_WORKER`), 소수 파일 실행, `--collect-only` 는
  기다리지 않습니다.
- 잠금을 쥔 실행은 환경변수 `FULL_SUITE_SLOT_HELD=1` 을 남깁니다. 자식 프로세스(전량
  시험 안에서 띄우는 하위 pytest 포함)는 이 값을 보고 다시 기다리지 않으므로 교착이
  없습니다.
- 기다리는 동안 점유자의 pid, 경로, 시작 시각을 표준오류로 알립니다. 대기 상한을
  넘기면 시험을 돌리지 않고 `pytest.UsageError` 로 0 이 아닌 종료 코드로 끝납니다.
- 잠금 파일을 만들 수 없거나 git 공통 디렉터리를 찾을 수 없는 환경(CI, git 없음)에서는
  경고만 내고 그대로 실행합니다.

## 환경변수

| 변수 | 기본값 | 설명 |
| --- | --- | --- |
| `FULL_SUITE_SLOT_TIMEOUT_SECONDS` | `1500` | 잠금 대기 상한(초). 0 이하나 잘못된 값은 기본값으로 돌아갑니다. |
| `FULL_SUITE_SLOT_HELD` | 없음 | 잠금을 쥔 실행과 그 자식이 설정됩니다. 사용자가 직접 설정하지 않습니다. |

상위 도구 제한 시간(`orca_level1_gate` 900초, `orca_run_verification` 1800초)은 이
기능으로 바꾸지 않습니다.

## 확인

```sh
uv run pytest tests/test_full_suite_slot_20261222.py -q
```

시험은 임시 git 저장소에서 두 전량 시험이 겹치지 않는지, 잠금을 쥔 프로세스를 강제
종료한 뒤 다음 실행이 이어지는지, 소수 파일·`--collect-only`·하위 pytest 가 기다리지
않는지, 대기 상한 초과가 0 이 아닌 종료 코드로 끝나는지 확인합니다.

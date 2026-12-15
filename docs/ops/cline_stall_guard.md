# Cline 워커 정체 방지 (sleep 확인 정체)

> 작성일: 2026-12-15
> 대상: cline CLI 3.0.76 (`@cline/core` dist/index.js, `@cline/cli-darwin-arm64/bin/cline`)
> 과업: `.orca/capsules/task_086662cc8db0/capsule.yaml`

---

## 1. 원인

Cline 워커가 긴 명령(전량 시험 등)을 배경으로 돌린 뒤 `sleep 28; grep ... /tmp/x.log` 같은
30초 미만 확인을 반복하다가 "기다리겠다"는 텍스트만 쓰고 턴을 끝내고 멈춥니다.

| 요소 | 사실 | 근거 |
| --- | --- | --- |
| 도구 타임아웃 | `run_commands` 의 `timeoutMs` 기본값이 30000 이고 CLI 가 설정으로 넘기는 경로가 없습니다 | `@cline/core` `fy()` (`t.bashTimeoutMs??30000`) |
| 도구 설명 | "For long-running commands, run them in background and redirect output to a tmp file that you can read from later." 가 설명문에 박혀 있습니다 | 같은 함수의 `description` 문자열 |
| 결과 | 워커는 배경 실행 + sleep 확인을 고르고, 확인 대기 중 턴을 끝내면 대화형(-i) 모드라 입력이 올 때까지 멈춥니다 | 2026-12-15 하루 정체 5건이 모두 `sleep 28/29` 확인 직후 |

---

## 2. 두 겹 방지

| 겹 | 파일 | 하는 일 |
| --- | --- | --- |
| 1. PreToolUse 훅 | `scripts/orca_cline_hooks/PreToolUse.py`, `scripts/orca_bg_wait.py` | `run_commands` 입력의 sleep 확인 명령을 `orca_bg_wait.py` 블로킹 대기로 바꿉니다(overrideInput) |
| 2. 정체 감시기 | `scripts/orca_cline_supervisor.py` | 워커 터미널 화면이 3회 연속 그대로이고 입력 대기면 배경 로그 결과와 함께 `orca terminal send --enter` 로 깨웁니다 |

두 겹 모두 `scripts/orca_cline_launch.py` 가 워커를 띄울 때 자동으로 붙습니다.
`--no-stall-guard` 하나로 함께 끌 수 있습니다.

### 2.1 훅 (1겹)

Cline 은 `--hooks-dir <path>` 로 추가 훅 디렉터리를 받고, 그 안에서 **파일 이름이 이벤트명**인
실행 파일(`PreToolUse.py` 등)을 찾아 `tool_call` 이벤트마다 실행합니다
(`@cline/core` `zi/r7`, 확장자 허용 목록에 `.py` 포함). 페이로드는 표준입력 JSON 입니다.

```json
{"hookName": "tool_call",
 "tool_call": {"name": "run_commands", "input": <원래 입력>},
 "preToolUse": {"toolName": "run_commands", "parameters": {...}}}
```

표준출력은 제어 JSON 한 덩어리이고(`D9`, 마지막 `HOOK_CONTROL\t` 줄 또는 전체 JSON),
허용 키는 `contextModification|cancel|review|errorMessage|context|overrideInput` 입니다.
이 훅은 `{"overrideInput": ...}` 만 출력합니다. **`cancel` 은 실행 전체를 멈추므로 쓰지 않습니다.**

바꾸는 규칙(`PreToolUse.rewrite_command`):

| 입력 | 출력 |
| --- | --- |
| `sleep 28; grep -n passed /tmp/pytest_full.log` | `"<python>" "scripts/orca_bg_wait.py" --max-seconds 25 --log /tmp/pytest_full.log; grep -n passed /tmp/pytest_full.log` |
| `sleep 5; cat /tmp/short.log` | 같은 형태, `--max-seconds 5` (상한은 `min(N,25)`) |
| `sleep 90` (확인 명령 없음) | `sleep 25; echo '<턴을 끝내지 말라>'` |
| `sleep 2; cat /tmp/a.log` | 그대로 (5초 미만은 확인 대기로 보지 않음) |
| `for i in 1 2 3; do ...; sleep 90; done` | 그대로 (루프의 sleep 은 재시도 간격일 수 있음) |
| `tail -f /tmp/build.log` | `tail -n 50 /tmp/build.log` |
| sleep 이 없거나 다른 도구 | 무응답(아무것도 출력하지 않음) |

입력 형태(문자열·배열·`{commands}`·`{command}`/`{cmd}`)는 원래 형태 그대로 되돌려 씁니다.
`{command, args}` 형태는 args 가 뒤에 붙어 문장이 깨질 수 있어 손대지 않습니다(제한 사항).
JSON 이 깨졌거나 예외가 나면 아무것도 출력하지 않고 종료 코드 0 으로 끝나 원래 명령이 그대로
실행됩니다(`@cline/core` `Ev` 는 파싱 실패 시 그 훅을 건너뜁니다).

`orca_bg_wait.py` 는 로그에 pytest 요약줄(`passed|failed|error ... in N.NNs`)이나 `--marker`
정규식이 나오면 즉시 `DONE`, `--max-seconds` 가 지나면 `STILL_RUNNING` 과 함께
"텍스트만 쓰고 턴을 끝내지 말라"는 안내를 출력합니다.

### 2.2 감시기 (2겹)

런처가 `os.execvpe` 직전에 `subprocess.Popen(start_new_session=True)` 로 띄웁니다.
인자는 `--terminal <워커 핸들>`, `--worktree`, `--log <워크트리>/.orca/cline_supervisor.log`,
`--task-id`, `--report <Capsule report_path>` 입니다.

| 항목 | 값 | 비고 |
| --- | --- | --- |
| 점검 주기 | 60초 | `--poll-seconds` |
| 정체 판정 | 화면 끝 12줄 해시가 3회 연속 동일 | `--stall-threshold`. **마지막 명령의 sleep 여부는 보지 않습니다** |
| 깨우기 문구 | 최근 화면의 `*.log` 에 결과 줄이 있으면 그 줄, 없으면 일반 재개 문구 | 화면 밖 로그는 보지 않음 |
| 답장 전달 | `orca orchestration check --all` 로 이 워커에게 온 코디네이터 reply 본문을 조회해 `orca terminal send --enter` 로 전달. 같은 메시지 id 는 한 번만 | 화면이 입력 대기이거나 정체일 때 수행. `--all` 은 `handled` 를 바꾸지 않아 워커의 unread 를 소비하지 않음 |
| 중복 방지 | 같은 화면 해시에는 두 번 보내지 않음 | `woke_digest` |
| 깨우기 상한 | 최대 6회, 넘으면 종료 | `--max-wakes` |
| 종료 조건 | (a) 부모(런처가 exec 된 cline) 프로세스 종료, (b) `orca terminal read` 실패 또는 상태 exited, (c) 정체 상태에서 보고서 파일 생성, (d) 깨우기 상한, (e) `--max-runtime-seconds`(기본 8시간) | 프로세스 잔류 금지 |

정체 판정에서 sleep 을 보지 않는 이유: 2026-12-15 정체 3건이 sleep 없이 일어났습니다.
(1) `orca ask` 로 질문한 뒤 코디네이터가 `orca orchestration reply` 로 답했지만 워커가 답을 받지
못하고 몇 시간 대기, (2) 의도만 쓰고 턴을 끝낸 경우, (3) 명령 실행 표시가 멈춘 채 3시간.
그래서 "화면이 3회 연속 그대로"만으로 정체로 보고, 답장이 있으면 그 본문을 먼저 전달합니다.

orca 호출은 `orca` 인자로 주입할 수 있어 시험이 가짜 함수로 대체합니다.
보고서 경로는 `<워크트리>/.orca/capsules/<task_id>/capsule.yaml` 의 `report_path` 를 읽어
정합니다(없으면 보고서 조건 없이 동작).


---

## 3. 켜는 법과 끄는 법

```sh
# 기본값: 두 겹 모두 켜짐
orca terminal create --worktree path:<워크트리> --title "<섹션명>" \
  --command "uv run python scripts/orca_cline_launch.py \
    --model cline-pass/deepseek-v4.1-flash-1017 --role builder"
orca orchestration dispatch --task <task_id> --to <handle> --return-preamble --json

# 두 겹을 모두 끄기
uv run python scripts/orca_cline_launch.py --model ... --role builder --no-stall-guard

# 훅 디렉터리만 바꾸기
uv run python scripts/orca_cline_launch.py --model ... --hooks-dir <경로>
```

감시 로그는 `<워크트리>/.orca/cline_supervisor.log` 이고, 훅 payload 표본이 필요하면
`ORCA_CLINE_HOOK_DUMP=<파일>` 을 주면 표준입력 원문이 그 파일에 덧붙습니다.

---

## 4. 실측 (2026-12-15, cline 3.0.76, ClinePass deepseek-v4.1-flash-1017)

| 시나리오 | 결과 |
| --- | --- |
| 헤드리스 실행 + 워크스페이스 `.clinerules/hooks/PreToolUse.py` | 훅이 실행되어 `sleep 8; cat /tmp/...` 가 `orca_bg_wait.py` 호출로 바뀌었습니다(콘솔에 치환된 명령이 찍힘). 이때 훅을 다른 디렉터리로 복사하면 `Path(__file__).parent.parent` 기준 스크립트 경로가 어긋나 실패하므로 `find_bg_wait()` 로 저장소의 `scripts/orca_bg_wait.py` 를 찾도록 보강했습니다 |
| 헤드리스 실행 + `--hooks-dir` 만(워크스페이스 훅 디렉터리 없음) | 훅이 실행되지 않았습니다. `--hooks-dir` 는 `CLINE_HOOKS_DIR` 환경변수만 설정하는데 이 빌드의 훅 탐색 경로 계산은 그 변수를 읽지 않습니다(`<configDir>/hooks`, `<워크스페이스>/.clinerules/hooks`, `<워크스페이스>/.cline/hooks`) |
| TUI(`-i`) 2회(훅 디렉터리 없음/있음) | 훅이 실행되지 않았습니다(payload 표본 없음). 워커는 원래 `sleep 20; cat ...` 명령을 그대로 실행했습니다 |
| 훅 실패 경로 | 깨진 stdin 에서 종료 코드 0 무출력(시험 고정) |

증거 파일: `.orca/evidence/cline_stall_guard_smoke.md`(gitignore 경로라 커밋되지 않음),
수집 스크립트 `.orca/evidence/cline_stall_guard_smoke.sh`.

**한계와 다음 단계**: 이 빌드의 TUI 경로는 PreToolUse 훅을 실행하지 않으므로, 오늘 워커(TUI)에서
실효 방어는 2겹 감시기입니다. 훅은 워크스페이스 `.clinerules/hooks` 에 두면 헤드리스에서 즉시
동작하고, 런처는 상위 버전의 훅 배선을 위해 `--hooks-dir` 를 계속 넘깁니다. TUI 훅이 배선되는
버전이 나오면 런처가 `<워크트리>/.clinerules/hooks` 에 훅을 배포하도록 확장하고 이 표를 다시
측정해 갱신합니다.


---

## 5. 검증

```sh
uv run pytest tests/test_cline_stall_guard_20261215.py tests/test_orca_cline_launch_20261213.py -q
uv run pytest tests/ -q -m "not data_assets"
python3 scripts/validate_agent_rules.py --quiet
```

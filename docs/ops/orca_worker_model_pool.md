# Orca 워커 모델 풀 정본

> **작성일**: 2026-08-30
> **수정일**: 2027-01-01
> **버전**: v1.0.0
> **배정표 정본**: [`scripts/orca_model_router.py`](../../scripts/orca_model_router.py) 의 `TIER_POLICY`
> 본 문서는 배정 근거와 가용성 실측을 기록합니다. 실제 배정은 코드가 결정하며, 문서와
> 코드가 어긋나면 코드가 정본입니다.

---

## 1. 역할별 모델 배정 정책 (TIER_POLICY)

이 표는 [`scripts/orca_model_router.py`](../../scripts/orca_model_router.py)의 `TIER_POLICY` 사본이며 불일치 시 코드가 정본입니다. 아래 표는 1·2순위만 발췌했으며 builder high와 investigator high의 3순위 `qwen-plus`는 싣지 않았습니다.

| 역할 (`role`) | 위험도 (`risk`) | 1순위 (Primary) | 2순위 (Fallback) |
| --- | :---: | --- | --- |
| `reviewer` | `high` | `qwen-plus` | `gemini-flash-high` |
| `reviewer` | `medium` | `qwen-plus` | `gemini-flash-medium` |
| `reviewer` | `low` | `qwen-plus` | `gemini-flash-medium` |
| `builder` | `high` | `cmd-deepseek-flash` | `opencode-muse-spark` |
| `builder` | `medium` | `cmd-deepseek-flash` | `qwen-plus` |
| `builder` | `low` | `cmd-deepseek-flash` | `qwen-plus` |
| `investigator` | `high` | `opencode-muse-spark` | `gemini-flash-high` |
| `investigator` | `medium` | `gemini-flash-medium` | `qwen-plus` |
| `investigator` | `low` | `gemini-flash-low` | `gemini-flash-medium` |
| `benchmarker` | `high` | `gemini-flash-high` | `qwen-plus` |
| `benchmarker` | `medium` | `gemini-flash-medium` | `qwen-plus` |
| `benchmarker` | `low` | `gemini-flash-medium` | `gemini-flash-low` |
| `documenter` | `high` | `gemini-flash-high` | `qwen-plus` |
| `documenter` | `medium` | `gemini-flash-medium` | `qwen-plus` |
| `documenter` | `low` | `gemini-flash-low` | `gemini-flash-medium` |
| `__default__` | `high` | `gemini-flash-high` | `qwen-plus` |
| `__default__` | `medium` | `gemini-flash-medium` | `qwen-plus` |
| `__default__` | `low` | `gemini-flash-medium` | `qwen-plus` |

### 1.1 등록 모델 풀 발췌

`MODEL_POOL` 전체 키를 싣지 않고 자주 쓰는 키만 발췌합니다.

| 풀 키 | 모델 ID | 제공자 | 자동 배정 (`auto_selectable`) | 배정 대상 및 용도 |
| --- | --- | :---: | :---: | --- |
| `gemini-flash-high` | `gemini-3.8-flash-high` | Gemini | O (`True`) | 고난도 추론·코딩, high 위험도 전용 |
| `gemini-flash-medium` | `gemini-3.8-flash-medium` | Gemini | O (`True`) | 기본 주력 워커 (investigator/benchmarker/documenter) |
| `gemini-flash-low` | `gemini-3.8-flash-low` | Gemini | O (`True`) | low 위험도 investigator/documenter 주 모델, benchmarker fallback |
| `gemini-3.7-flash-high` | `gemini-3.7-flash-high` | Gemini | X (`False`) | Gemini 3.7 Flash 수동 지정 전용 (3.8 롤백 및 비교 검증용) |
| `gemini-3.7-flash-medium` | `gemini-3.7-flash-medium` | Gemini | X (`False`) | Gemini 3.7 Flash 수동 지정 전용 (3.8 롤백 및 비교 검증용) |
| `gemini-3.7-flash-low` | `gemini-3.7-flash-low` | Gemini | X (`False`) | Gemini 3.7 Flash 수동 지정 전용 (3.8 롤백 및 비교 검증용) |
| `qwen-plus` | `qwen3.7-plus` | Alibaba | O (`True`) | reviewer 주 모델, 기타 역할의 fallback |
| `deepseek-pro` | `deepseek-v4-pro` | Alibaba | X (`False`) | 복잡한 SQL·RAG·레이턴시 회귀 분석 (자동 배정 제외, 명시 지정 전용) |
| `glm` | `glm-5.2` | Alibaba | X (`False`) | 독립 교차 검토 (자동 배정 제외, 명시 지정 전용) |
| `qwen-max` | `qwen3.8-max-preview` | Alibaba | X (`False`) | 상신/충돌 판정용 (자동 배정 제외, 명시 지정 전용) |
| `qwen-max-legacy` | `qwen3.7-max` | Alibaba | X (`False`) | 레거시 모델 (신규 자동 배정 제외) |
| `claude-sonnet` | `claude-sonnet-5` | Claude | O (`True`) | 로컬 Claude Pro 수동 보조 워커 (TIER_POLICY 자동 배정 제외, WORKER_MODEL_NOTICE 후 명시 배정) |
| `grok-4.6` | `grok-4.6` | Grok | X (`False`) | SuperGrok 로컬 Grok CLI. effort high 는 코디네이터 등급으로 워커 자동 배정 제외, 워커 등급은 medium/low. WORKER_MODEL_NOTICE 후 명시 배정 |
| `grok-4.5` | `grok-4.5` | Grok | X (`False`) | SuperGrok 로컬 Grok CLI. grok-4.5 워커 모델. WORKER_MODEL_NOTICE 후 명시 배정 |
| `opencode-muse-spark` | `opencode/muse-spark-1.3-contributor-free` | OpenCode | O (`True`) | A+ 고난도 워커. `investigator` high 의 1순위이자 `builder` high 의 2순위. `reviewer`/`benchmarker` 는 명시 지정 전용 |
| `cmd-deepseek-flash` | `deepseek/deepseek-v4.1-flash` | Command Code | O (`True`) | **빌더 기본 모델**(2026-09-20 사용자 지시). 추론 등급은 `--effort` 로 지정하며 `reviewer` 는 배정 대상이 아님 |
| `cmd-glm-flash` | `z-ai/glm-5.3-flash` | Command Code | X (`False`) | 2026-09-21 등록. 명시 지정 전용 저가 후보. `--effort` 는 `default`/`low`/`high`/`max` 이며 `medium` 없음 |
| `cmd-hy4-preview` | `tencent/hy4-preview` | Command Code | X (`False`) | 2026-09-21 등록. 명시 지정 전용. `--effort` 는 `default`/`low`/`medium`/`high` 이며 `max` 없음. 입력 단가가 기본 빌더의 약 5배 |
| `qwen-nemotron-ultra-free` | `nvidia/nemotron-3-ultra-550b-a55b:free` | Qwen (OpenRouter 경유) | X (`False`) | 2026-10-13 등록. 명시 지정 전용 리뷰어. qwen CLI 의 OpenRouter 프로바이더 경유, `-i` 대화형 TUI |
| `cmd-cat-jam-free` | `stealth/cat-jam:free` | Command Code | X (`False`) | 2026-10-18 등록. 명시 지정 전용 무료 빌더/조사. `--effort` 는 `default`/`low`/`medium`/`high`/`xhigh`/`max` |
| `cmd-beam-free` | `reflection/beam:free` | Command Code | X (`False`) | 2026-10-18 등록. 명시 지정 전용 무료 리뷰어. `--effort` 는 `default`/`low`/`medium`/`high`/`xhigh`/`max` |
| `cmd-minimax-flash-free` | `minimax/minimax-m3.1-flash:free` | Command Code | X (`False`) | 2026-10-20 등록. 명시 지정 전용 무료 빌더/조사. `--effort` 는 `default`/`low`/`medium`/`high`/`xhigh`/`max` |
| `cmd-glyph-free` | `stealth/glyph-cluster:free` | Command Code | X (`False`) | 2026-10-18 등록. 명시 지정 전용 무료 빌더/조사 보조. `--effort` 는 `default`/`low`/`medium`/`high`/`xhigh` (max 없음) |
| `opendesign-deepseek-flash` | `opendesign/deepseek-v4.1-flash` | OpenDesign | X (`False`) | 2027-01-01 사용자 지정 빌더. pi 로 실행하며 명세는 14장 |
| `opendesign-kimi-flash` | `opendesign/kimi-k3.2-flash` | OpenDesign | X (`False`) | 2027-01-01 사용자 지정 리뷰어. pi 로 실행하며 명세는 14장 |

`gemini-3.7-flash-*`, `deepseek-pro`, `glm`, `qwen-max`, `grok-4.6`, `grok-4.5`, `cmd-glm-flash`, `cmd-hy4-preview`, `qwen-nemotron-ultra-free` 모델은 `auto_selectable=False`로 설정되어 자동 배정되지 않으며, `--model` 명시 지정과 `WORKER_MODEL_NOTICE`를 거쳐야 사용됩니다.

리뷰어에 빌더와 같은 모델 계열을 배정하지 않습니다. 같은 추론 편향이 검토를 그대로 통과시키기 때문입니다. 현재 정책에서 빌더가 Command Code 계열(`cmd-deepseek-flash`)인 동안 리뷰어는 `qwen-plus`(Alibaba Token Plan)이며, 사용자 지시로 `opencode-muse-spark` 를 명시 배정하는 경로도 계열이 갈라집니다.

### 1.2 Command Code(cmd) 추론 등급

Command Code CLI 는 추론 등급을 모델 ID 가 아니라 `--effort` 플래그로 받습니다.
**모델마다 받는 등급이 다릅니다.** 아래 표가 등록된 세 모델의 등급 정본입니다.

| 모델 | 등급 | CLI 인자 | 배정되는 위험도 |
| --- | --- | --- | :---: |
| `deepseek/deepseek-v4.1-flash` | `default` | (플래그 없음) | `low` |
| `deepseek/deepseek-v4.1-flash` | `low` | `--effort low` | 명시 지정 전용 |
| `deepseek/deepseek-v4.1-flash` | `high` | `--effort high` | `medium` |
| `deepseek/deepseek-v4.1-flash` | `max` | `--effort max` | `high` |
| `z-ai/glm-5.3-flash` | `default` | (플래그 없음) | `low` |
| `z-ai/glm-5.3-flash` | `low` | `--effort low` | 명시 지정 전용 |
| `z-ai/glm-5.3-flash` | `high` | `--effort high` | `medium` |
| `z-ai/glm-5.3-flash` | `max` | `--effort max` | `high` |
| `tencent/hy4-preview` | `default` | (플래그 없음) | `low` |
| `tencent/hy4-preview` | `low` | `--effort low` | 명시 지정 전용 |
| `tencent/hy4-preview` | `medium` | `--effort medium` | `medium` |
| `tencent/hy4-preview` | `high` | `--effort high` | `high` |
| `stealth/cat-jam:free` | `default` | (플래그 없음) | `low` |
| `stealth/cat-jam:free` | `low` | `--effort low` | 명시 지정 전용 |
| `stealth/cat-jam:free` | `medium` | `--effort medium` | 명시 지정 전용 |
| `stealth/cat-jam:free` | `high` | `--effort high` | 명시 지정 전용 |
| `stealth/cat-jam:free` | `xhigh` | `--effort xhigh` | 명시 지정 전용 |
| `stealth/cat-jam:free` | `max` | `--effort max` | `high` |
| `reflection/beam:free` | `default` | (플래그 없음) | `low` |
| `reflection/beam:free` | `low` | `--effort low` | 명시 지정 전용 |
| `reflection/beam:free` | `medium` | `--effort medium` | 명시 지정 전용 |
| `reflection/beam:free` | `high` | `--effort high` | 명시 지정 전용 |
| `reflection/beam:free` | `xhigh` | `--effort xhigh` | 명시 지정 전용 |
| `reflection/beam:free` | `max` | `--effort max` | `high` |
| `minimax/minimax-m3.1-flash:free` | `default` | (플래그 없음) | `low` |
| `minimax/minimax-m3.1-flash:free` | `low` | `--effort low` | 명시 지정 전용 |
| `minimax/minimax-m3.1-flash:free` | `medium` | `--effort medium` | 명시 지정 전용 |
| `minimax/minimax-m3.1-flash:free` | `high` | `--effort high` | 명시 지정 전용 |
| `minimax/minimax-m3.1-flash:free` | `xhigh` | `--effort xhigh` | 명시 지정 전용 |
| `minimax/minimax-m3.1-flash:free` | `max` | `--effort max` | `high` |
| `stealth/glyph-cluster:free` | `default` | (플래그 없음) | `low` |
| `stealth/glyph-cluster:free` | `low` | `--effort low` | 명시 지정 전용 |
| `stealth/glyph-cluster:free` | `medium` | `--effort medium` | 명시 지정 전용 |
| `stealth/glyph-cluster:free` | `high` | `--effort high` | 명시 지정 전용 |
| `stealth/glyph-cluster:free` | `xhigh` | `--effort xhigh` | `high` |

정리하면 `deepseek/deepseek-v4.1-flash` 와 `z-ai/glm-5.3-flash` 는 `medium` 이 없고,
`tencent/hy4-preview` 는 `max` 가 없습니다. `default` 는 `--effort` 를 붙이지 않는
모델 기본값입니다.

등급 대응은 각 풀의 `effort_by_risk` 가 정본이며 `effort_for_model(model, risk)` 로
조회합니다. 목록 밖의 값을 주면 CLI 가 종료 코드 0 으로 "Unknown effort" 만 출력하고
기본 등급으로 진행하므로 등급 지정이 조용히 무시됩니다. 런처
(`scripts/orca_cmd_launch.py`)가 인자 해석 직후 `MODEL_POOL` 의 모델별
`effort_levels` 로 값을 검사해, 받지 않는 등급이면 표준 오류에 사유를 쓰고 종료 코드
2 로 끝냅니다. 미등록 모델은 `default` 또는 미지정만 허용합니다.

워커 창은 다음처럼 띄웁니다.

```bash
orca terminal create --worktree path:<워크트리> --title "<섹션명>" \
  --command "uv run python scripts/orca_cmd_launch.py --model deepseek/deepseek-v4.1-flash --effort max --auto"
```

명시 지정 전용 두 모델은 `--model` 로 직접 지정하며 `WORKER_MODEL_NOTICE` 를 남깁니다.

```bash
orca terminal create --worktree path:<워크트리> --title "<섹션명>" \
  --command "uv run python scripts/orca_cmd_launch.py --model tencent/hy4-preview --effort high --auto"
```

---

## 2. 가용성 실측 (2026-08-30, Qwen Code v0.22.3)

등록 전에 이 저장소에서 `qwen -m <ID> -p ping` 으로 직접 확인한 결과입니다.

| 모델 ID | 결과 | 조치 |
| --- | :---: | --- |
| `qwen3.7-plus` | 응답 | 등록 (L1) |
| `deepseek-v4-pro` | 응답 | 등록 (L2) |
| `glm-5.2` | 응답 | 등록 (L3) |
| `qwen3.8-max-preview` | 응답 | 등록 (L4) |
| `qwen3.7-max` | 응답 | 등록하되 자동 배정 제외 |
| `qwen3.8-max` | **401 인증 오류** | **미등록** |
| `qwen3.8-flash` | **401 인증 오류** | **미등록** |

두 가지를 기록해 둡니다.

첫째, 공개 문서는 `qwen3.8-max-preview` 를 쓰면 `qwen3.8-max` 로 라우팅된다고
안내하므로 ID 를 `qwen3.8-max` 로 갱신하는 것이 옳아 보입니다. **이 계정에서는
반대입니다.** 동작하는 것은 preview ID 이고 `qwen3.8-max` 는 401 입니다. 문서가
안내하는 ID 가 이 계정에서 동작한다는 보장이 없으므로 등록 전 probe 가 필수입니다.
이것이 이번 조사에서 실제로 막은 유일한 오배정입니다.

둘째, `qwen3.8-flash` 는 경량·대량 워커의 비용을 한 단계 더 내릴 후보였으나 이
계정에서는 쓸 수 없습니다. Token Plan 등급이 바뀌면 다시 probe 해서 판단합니다.

---

## 3. 가용성 실측 (2026-09-04, Claude Code v2.1.259)

등록 전에 이 환경의 로컬 Claude Code CLI(`/opt/homebrew/bin/claude`)로 직접 확인한 결과입니다.

| 모델 ID | 결과 | canonicalModel | provider | contextWindow | 조치 |
| --- | :---: | :---: | :---: | :---: | --- |
| `claude-sonnet-5` | 응답 (코드 0) | `claude-sonnet-5` | `firstParty` | 1,000,000 | 풀 등록 (`claude-sonnet`) |
| `sonnet` | 응답 (코드 0) | `claude-sonnet-5` | `firstParty` | 1,000,000 | 별칭 확인 |

핵심 확인 사실 및 운용 정책:

1. **실행 환경 및 실측 결과**: `/opt/homebrew/bin/claude` 2.1.259 (Claude Code)가 Claude Pro 구독 기반으로 canonical model `claude-sonnet-5`, contextWindow 1,000,000, effort `medium`에서 정상 응답함을 확인했다.
2. **성공 호출 형식**: `claude -p ping --model claude-sonnet-5 --effort medium --output-format json --tools "" --no-session-persistence --safe-mode` 형식으로 호출하며 정상 응답(`result: pong`, 종료 코드 0)을 수신한다.
3. **전송 경로와 모델 패밀리 분리**: 기존 `claude-sonnet-4-6`은 Antigravity(`agy`) 경로였으며 이번 워커 대상이 아니다. `claude-opus-thinking` 등 Antigravity Claude 풀은 `agy` probe 경로를 유지하고, `claude-sonnet` 풀만 로컬 Claude CLI(`claude-cli`) 전용 probe 전송 경로를 사용한다. 리뷰어 독립성 판정을 위한 모델 패밀리 `provider_for_model`은 `claude` 값을 그대로 유지한다.
4. **수동 보조 워커 정책**: Gemini `TIER_POLICY` 자동 배정은 변경하지 않으며, `claude-sonnet`은 자동 fallback에 추가되지 않는다. Claude Pro Sonnet 5는 `WORKER_MODEL_NOTICE`를 남긴 후 `--model claude-sonnet-5 --effort medium`으로 명시 배정하는 수동 보조 워커로 운용한다.

---

## 4. 가용성 실측 (2026-09-04, Grok CLI v1.0.13)

등록 전에 이 환경의 로컬 Grok CLI(`/opt/homebrew/bin/grok`)로 직접 확인한 결과입니다.

| 모델 ID | 결과 | provider | probe_provider | contextWindow | 조치 |
| --- | :---: | :---: | :---: | :---: | --- |
| `grok-4.6` | 응답 (코드 0) | `grok` | `grok` | 1,000,000 | 풀 등록 (`grok-4.6`) |
| `grok-4.5` | 응답 (코드 0) | `grok` | `grok` | 1,000,000 | 풀 등록 (`grok-4.5`) |

핵심 확인 사실 및 운용 정책:

1. **실행 환경 및 실측 결과**: `/opt/homebrew/bin/grok` 1.0.13 (5e9a58528b76) [stable]이 SuperGrok 구독 기반으로 grok.com 계정 로그인 상태에서 정상 응답함을 확인했다. `grok models` 결과 사용 가능한 모델은 `grok-4.6`(기본값)과 `grok-4.5` 두 개뿐이다.
2. **성공 호출 형식**: `grok -p "<프롬프트>" --model grok-4.6 --output-format plain` 형식으로 호출하며 정상 응답(종료 코드 0, stdout 출력)을 수신한다. `-p`는 `--single`의 별칭이다.
3. **추론 수준 및 등급 분리**: grok CLI는 `--effort` 플래그(별칭 `--reasoning-effort`, 값: low, medium, high)를 지원한다. 사용자 정책상 **effort high는 코디네이터 등급이며 워커 자동 배정 대상이 아니다.** 워커로 사용하는 것은 effort medium과 low, 그리고 grok-4.5다.
4. **리뷰어 및 워커 배정 정책**: Gemini `TIER_POLICY` 자동 배정은 변경하지 않으며, Grok은 자동 배정이나 자동 fallback 목록에 추가되지 않는다. Grok 계열은 `WORKER_MODEL_NOTICE`를 남긴 후 명시 배정으로만 사용하며, `provider_for_model`이 `grok`을 반환하므로 빌더(Gemini 계열)와 다른 계열로 독립 리뷰어 역할을 수행할 수 있다.

---

## 5. 가용성 실측 및 등록 (2026-09-05, OpenCode Muse Spark 1.3)

등록 전에 OpenCode CLI로 직접 가용성과 도구 사용을 확인한 결과입니다.

| 모델 ID | 결과 | provider | tier | auto_selectable | 조치 |
| --- | :---: | :---: | :---: | :---: | --- |
| `opencode/muse-spark-1.3-contributor-free` | 응답 (코드 0) | `opencode` | `free` | `True` | 풀 등록 (`opencode-muse-spark`). 2026-09-06 자동 배정 개방 |
| `opencode-go/muse-spark-1.3-contributor` | 세션 쿠키 미설정 | `opencode` | - | - | 미등록 (현재 사용 불가) |

핵심 확인 사실 및 운용 정책:

1. **실행 환경 및 실측 결과**: `opencode run --model opencode/muse-spark-1.3-contributor-free` 로 기본 응답과 도구 사용을 모두 확인했다. 파일 읽기 도구를 정상 호출하여 `pyproject.toml` 의 프로젝트 이름을 정확히 조회하고 종료 코드 0으로 완료됨을 실측 검증했다.
2. **무료 기여자 티어 등록 및 유료 경로 제외**: 무료 경로인 `opencode/muse-spark-1.3-contributor-free` 만 등록한다. 유료 경로인 `opencode-go/muse-spark-1.3-contributor` 는 세션 쿠키가 설정되어 있지 않아 현재 사용할 수 없다.
3. **추론 등급(--variant) 은 검증 불가로 확정**: 2026-09-06 실측에서 `opencode run --variant high`, `--variant max`, 그리고 존재하지 않는 문자열 `--variant zzzznotavariant` 가 **모두 종료 코드 0 으로 정상 응답**했다. 아무 값이나 통과하므로 이 플래그로는 추론 등급을 확인할 수 없다. 또한 워커가 실제로 뜨는 TUI 형태(`opencode <project>`)에는 `--variant` 자체가 없고, Orca 는 `agent opencode` 에 대해 `Agent opencode does not support launch-time model selection` 으로 `--model`/`--effort` 주입을 거부한다. 세 경로가 모두 막혀 있으므로 등급 매핑을 넣지 않고 `variant: capability_unknown` 을 확정 상태로 유지한다.
4. **역할과 자동 배정 범위**: `suitable_for` 는 `builder`, `investigator`, `reviewer`, `benchmarker` 네 가지다. 그중 **자동 배정은 `TIER_POLICY` 의 `(builder, high)` 와 `(investigator, high)` 두 조합뿐**이며 각각 후보 선두에 놓인다. `medium` 과 `low` 는 기존 워커가 그대로 맡는다. 단순 문서 수정, 포매팅, 변수명 변경, 단순 lint 수정 같은 과제까지 A+ 워커로 올리면 얻는 것 없이 토큰만 늘어나기 때문이다. `reviewer` 와 `benchmarker` 는 `suitable_for` 에만 두고 `TIER_POLICY` 에는 넣지 않는다. 병합 판정과 수치 해석은 임계 경로이며, 무료 티어 스택을 그 경로에 자동으로 올리지 않는다는 기존 규칙을 그대로 따른다. 두 역할은 `--model` 명시 지정과 `WORKER_MODEL_NOTICE` 를 거쳐야 쓴다.
5. **승격 근거 (2026-09-06 확정)**: 외부의 검증되지 않은 벤치마크 수치는 인용하지 않는다. 승격 근거는 **합성 경합이 아니라 실제로 병합된 과제**다. 2026-09-06 Wave U 에서 이 스택이 동시 3대로 다음을 완주했고 전부 `main` 에 병합됐다.

| Task | 내용 | 커밋 | Level 1 게이트 | 독립 리뷰 |
| --- | --- | --- | :---: | :---: |
| `task_22feaa12468c` | CI 타이밍 의존 테스트 결정화 | `6b7cabe` | PASS | `pass` (gemini-3.8-flash-high) |
| `task_2e5e76ac2508` | R-05 정합성 검사 모집단 분리 | `5d93ec6` | PASS | `pass` (gemini-3.8-flash-high) |
| `task_1be3814beb14` | Z2 후속 정리 | `b89b02e` | PASS | `pass` (gemini-3.8-flash-medium) |

세 건 모두 계약 위반 0건, 범위 초과 0건이었고 전량 테스트를 통과했다. `6b7cabe` 는 GitHub Actions Run `34006441984` 에서 Windows 를 포함한 10개 작업 전량 통과로 목표를 실제로 달성했음이 확인됐다.

**이 근거의 한계도 함께 적는다.** 표본은 하루, 과제 3건이다. `benchmarks/free_workers` README 4장이 지적하듯 이 수준의 표본으로 스택 간 순위를 말할 수는 없다. 여기서 말할 수 있는 것은 "이 스택이 이 저장소의 high 난이도 빌더 과제를 게이트와 독립 리뷰를 통과하는 품질로 완주한다" 까지다. 자동 배정을 `high` 두 조합으로만 좁힌 것도 그 때문이다.

6. **임계 판정은 여전히 코디네이터 몫이다**: DB 스키마 변경, 데이터 무손실 최종 판정, 마이그레이션과 컷오버, 배포 결정, 보안 경계 변경, 여러 워커 결과의 최종 통합은 이 모델에 맡기지 않는다. `classify_risk` 가 그런 목적을 `high` 로 분류하므로 **구현 워커로는 배정될 수 있으나**, 병합 여부는 Level 3 에서 코디네이터가 판정한다. 워커 배정과 최종 결정권은 다른 층이다.

---

## 6. probe 응답 본문 검사 (방어적 보강)

`probe_model` 은 종료 코드로 가용성을 판정합니다. 2026-08-30 실측에서 Qwen Code
CLI 는 인증 실패와 미지원 모델에 **종료 코드 1 과 stderr 오류**를 돌려주므로 기존
게이트가 이미 올바르게 거부합니다. `qwen3.8-max` 와 `qwen3.8-flash` 도 이 경로로
걸러졌습니다.

`STDOUT_ERROR_MARKERS` 는 실재한 구멍을 막은 것이 아니라 **앞으로 등록될 CLI 를
위한 방어적 보강**입니다. 종료 코드 0 으로 끝내면서 오류를 응답 본문에 적는 CLI 가
들어오면 종료 코드만으로는 죽은 모델을 걸러내지 못합니다. 그때 본문의 오류 표지를
함께 보고 fail-closed 로 막습니다.

> **측정 함정 기록**: 최초 조사에서 이 동작을 "종료 코드 0, stdout 에 오류" 로
> 잘못 기록했습니다. 원인은 CLI 가 아니라 확인에 쓴 셸 명령입니다.
> `out=$(cmd 2>&1 | tail -3); echo $?` 는 `cmd` 가 아니라 **`tail` 의 종료 코드**를
> 읽고, `2>&1` 이 stderr 를 stdout 처럼 보이게 합니다. CLI 의 종료 코드와 스트림을
> 확인할 때는 파이프와 `2>&1` 없이 파일로 분리해 측정하십시오.

---

## 7. 워커 기동

Qwen Code 워커는 [`scripts/orca_qwen_launch.py`](../../scripts/orca_qwen_launch.py)
로 띄웁니다. 터미널을 먼저 만들고 나중에 명령을 밀어 넣으면 Orca 가 그 터미널을
에이전트 터미널로 등록하지 않아 좌측 목록에 워커 행이 생기지 않고, 사용자가 진행을
눈으로 볼 수 없습니다.

```bash
orca terminal create --worktree path:<워크트리> --title "<섹션명>" \
  --command "uv run python scripts/orca_qwen_launch.py --model qwen-plus"
orca orchestration dispatch --task <task_id> --to <handle> --return-preamble --json
# 결과의 preamble 을 <워크트리>/.orca/preamble.txt 로 쓰면 런처가 이어받습니다
```

런처는 등록되지 않은 모델 ID 를 기동 전에 거부합니다. 미등록 ID 로 띄우면 화면에는
워커가 뜬 채 인증 오류만 답하므로 사람이 원인을 찾기 어렵습니다.

Kimi 런처와 다른 점은 기본이 `-i` 라는 것입니다. 지시문을 실행한 뒤 대화형 세션이
남으므로 코디네이터가 `orca terminal send` 로 후속 지시와 반려 사유를 같은 세션에
보낼 수 있습니다. `--one-shot` 을 주면 `-p` 단발 실행으로 바뀝니다.

### 7.1 Grok 워커 기동

Grok 워커는 `orca terminal create --worktree path:<워크트리> --command grok` 으로 로컬 grok CLI TUI 대화형 터미널을 띄운 뒤 `dispatch --terminal` 로 붙입니다.

```bash
# 1. Grok TUI 터미널 생성 (대화형 TUI 기동)
orca terminal create --worktree path:<워크트리> --title "<섹션명>" --command grok

# 2. (선택) 워커 터미널 사전 준비 절차
uv run python scripts/orca_taskctl.py prepare-worker --terminal <handle> --cli-type grok

# 3. Task Dispatch 및 터미널 부착
uv run python scripts/orca_taskctl.py dispatch --intent <intent_path> --terminal <handle> --model grok-4.6
```

`orca terminal create --worktree path:<워크트리> --command grok` 으로 TUI 를 띄운 후 `dispatch --terminal` 로 붙이면, `orca_taskctl` 이 터미널 메타데이터, `--agent`/`--model` 플래그, 또는 `orca terminal show` 명령 조회를 통해 CLI 종류를 `grok` 으로 자동 인식하여 안전하게 작업을 투입합니다.

---

## 8. 자동 승인 모드

Qwen Code 는 **기동 시점부터 Auto mode** 이고 `shift+tab` 은 그 모드를 벗어나는
순환 키입니다. 따라서 Antigravity 계열과 달리 모드 전환 키를 보내지 않습니다.
보내면 오히려 자동 승인을 끄게 됩니다. `orca_taskctl.py` 의
`classify_file_edit_auto_approve_support` 가 `cli_type` 또는 모델 ID 로 Qwen 계열을
판정해 fail-closed 로 전송을 건너뜁니다.

---

## 9. 워커에 위임하지 않는 판정

다음은 모델 등급과 무관하게 코디네이터가 직접 판단합니다.

- G1 데이터 무손실 판정
- G3 컷오버 판정
- `main` 병합 판정
- 승격 및 게이트 통과 판정

L4 상신 모델을 쓰더라도 이 네 가지는 위임하지 않습니다.

---

## 10. 실적 관찰 항목

단가만으로 워커를 고르지 않습니다. **싼 워커가 코디네이터 검증을 30분 더 쓰게
만들면 실제로는 비싼 워커입니다.** 이 저장소의 조율 설계는 코디네이터 검증 비용을
핵심 자원으로 봅니다. 다음을 관찰해 배정표를 갱신합니다.

| 항목 | 의미 |
| --- | --- |
| Task 성공률 | 반려 없이 acceptance 를 통과한 비율 |
| 재작업 횟수 | rework Task 발급 건수 |
| `worker_done` 까지 wall-clock | 대기 시간 포함 실제 소요 |
| 코디네이터가 고친 LOC | 워커 산출물 보정량 |
| 계약 위반 | 커밋 누락, 허용 범위 이탈, 검증 명령 미실행 |

2026-08-30 E4 사례를 기준선으로 둡니다. 무료 풀 `or-free/minimax-m3` 워커가 측정
자체는 완주했으나 분석 문서에서 원시 JSON 과 어긋나는 수치 4건을 냈고 Capsule 이
지정한 검증 명령 2개 중 1개를 실행하지 않았습니다. 코디네이터가 전량 검산해야
했습니다.

---

## 11. 가용성 실측 (2026-09-21, Command Code cmd)

등록 전에 코디네이터가 이 계정에서 `cmd -p "Reply with exactly: pong" --model <ID>`
로 직접 확인한 결과입니다. GOAT 요금제 한도 때문에 저가 모델만 워커 후보로 보고
probe 했으며, 리뷰어 독립성은 CLI 단위 provider 분리를 그대로 유지합니다.

2026-10-18 사용자 결정으로 명시 지정 리뷰어는 모델 계열(family) 단위로
판정합니다. 같은 cmd CLI 라도 계열이 다른 빌더·리뷰어 조합
(stealth/cat-jam:free 와 reflection/beam:free)은 허용하며, 계열이 같거나
확인할 수 없으면 지금처럼 거부합니다. 자동 선택 경로의 provider 단위 제외는
그대로 유지합니다.

| 모델 ID | 종료 코드 | 응답 | 소요 | 받는 등급 | 받지 않는 등급 | 조치 |
| --- | :---: | :---: | :---: | --- | --- | --- |
| `z-ai/glm-5.3-flash` | 0 | `pong` | 8초 | `low`, `high`, `max` | `medium`, `xhigh`, `zzzz` | 풀 등록 (`cmd-glm-flash`), 명시 지정 전용 |
| `tencent/hy4-preview` | 0 | `pong` | 5초 | `low`, `medium`, `high` | `max`, `xhigh`, `zzzz` | 풀 등록 (`cmd-hy4-preview`), 명시 지정 전용 |

두 모델의 확인 사실과 운용 정책은 다음과 같습니다.

1. **받는 등급이 다르다**: `--effort low`, `high`, `max` 는 GLM-5.3 Flash 에서
   "Reasoning effort set to `<등급>` for GLM-5.3 Flash." 를 출력하고 정상
   응답했습니다. Hy4 Preview 는 `low`, `medium`, `high` 가 정상이었습니다.
2. **목록 밖 등급은 조용히 무시된다**: 두 모델 모두 `--effort medium`, `xhigh`,
   `zzzz`(Hy4 는 `max`)에 대해 종료 코드 0 으로
   "Unknown effort ... Supported: ..." 만 출력하고 기본 등급으로 진행했습니다.
   CLI 가 실패로 알려 주지 않으므로 런처가 모델별 `effort_levels` 로 먼저 거부합니다.
3. **자동 배정하지 않는다**: 두 풀 모두 `auto_selectable=False` 이며 `TIER_POLICY`
   와 무료 순서에 넣지 않았습니다. `suitable_for` 는 `builder`, `investigator`,
   `benchmarker`, `documenter` 이고 `reviewer` 는 두지 않습니다. 빌더 기본값이 같은
    cmd 계열이므로 리뷰어로 쓰면 독립 판정이 되지 않습니다. 다만 2026-10-18
    결정에 따라 명시 지정 리뷰어는 모델 계열 단위로 판정하므로, cmd CLI 안에서도
    계열이 다른 조합(stealth/cat-jam:free 빌더와 reflection/beam:free 리뷰어)은
    허용됩니다.
4. **Hy4 는 고난도 전용**: `tencent/hy4-preview` 의 입력 단가가 기본 빌더
   (`cmd-deepseek-flash`)의 약 5배이므로 저가 후보 탐색의 목적에 맞지 않습니다.
   고난도 과제에만 `--model` 로 명시 지정하고 `WORKER_MODEL_NOTICE` 를 남깁니다.
5. **등급 계약의 정본은 코드다**: 이 절의 표는 probe 기록이며, 실제 검사는
   `MODEL_POOL` 의 `effort_levels` 와 런처의 `allowed_effort_levels()` 가 수행합니다.
   문서와 코드가 어긋나면 코드가 정본입니다.

---

## 12. 등록 (2026-10-13, Qwen Code 경유 OpenRouter Nemotron 3 Ultra)

등록 전 확인 사실과 운용 정책입니다. 이 환경에는 `OPENROUTER_API_KEY` 가 없을 수
있어 실제 호출 probe 를 고정할 수 없으므로, 아래 근거는 코디네이터가 사용자 qwen
설정에서 관측한 동작과 `MODEL_POOL` 등록 계약에 한정합니다.

| 항목 | 값 |
| --- | --- |
| 풀 키 | `qwen-nemotron-ultra-free` |
| 모델 ID | `nvidia/nemotron-3-ultra-550b-a55b:free` |
| provider | `qwen` (qwen CLI 의 OpenRouter 프로바이더 경유) |
| tier | `free` |
| `auto_selectable` | `False` (명시 지정 전용) |
| `suitable_for` | `reviewer` |
| 런처 | `scripts/orca_qwen_launch.py` (`-i` 대화형 TUI) |

핵심 확인 사실 및 운용 정책:

1. **현상**: `orca_taskctl.py dispatch --model nvidia/nemotron-3-ultra-550b-a55b:free`
   는 "명시 지정 모델이 MODEL_POOL 에 등록되어 있지 않습니다" 로 거부됐고,
   `scripts/orca_qwen_launch.py --model 같은 값` 도 "등록되지 않은 ID" 로
   기동을 거부했습니다. 사용자 `~/.qwen/settings.json` 에는 이 모델이
   `[OpenRouter] NVIDIA: Nemotron 3 Ultra (free)`, envKey `OPENROUTER_API_KEY` 로
   등록돼 있고 `qwen -m nvidia/nemotron-3-ultra-550b-a55b:free` TUI 가 정상
   동작합니다. 2026-10-13 M1·B1·O1 리뷰를 이 스택으로 수행했습니다.
2. **제공자 선택**: 이 런처로 뜨므로 `provider` 를 `qwen` 으로 둡니다. 라우터의
   provider 는 실행기와 독립 판정 계열을 함께 보는 값입니다. 빌더 기본값
   `cmd-deepseek-flash`(provider `cmd`)와 다른 계열이라 리뷰어 독립 판정을
   통과합니다. 같은 모델의 kimi 경로 등록 `or-free-nemotron-ultra`
   (provider `kimi-openrouter`)와는 별개 항목입니다.
3. **자동 배정 금지**: 무료 풀 규칙에 따라 `auto_selectable=False` 이며
   `TIER_POLICY` 와 `FREE_BUILDER_ORDER`/`FREE_INVESTIGATOR_ORDER` 어디에도 넣지
   않습니다. `reviewer` 는 무료 풀 개방 대상이 아니므로 `--allow-free` 로도
   선택되지 않고 오직 `--model` 명시 지정으로만 배정됩니다.
4. **qwen 런처 허용**: 런처의 허용 목록 `registered_qwen_models()` 는 `MODEL_POOL`
   에서 provider 가 `qwen` 인 항목으로 파생하므로 이 ID 가 자동 포함됩니다. kimi
   경로는 `-p` 단발이라 대화형 재개가 불가능하지만, 이 항목은 `-i` 대화형 세션이
   남아 코디네이터가 후속 지시와 반려 사유를 같은 세션에 보낼 수 있습니다.
5. **probe 고정**: `OPENROUTER_API_KEY` 가 없는 환경에서는 실제 호출 probe 가
   실패하므로 시험은 네트워크 없이 고정합니다. 등록 계약은 라우터 시험과 qwen
   런처 시험이 검증합니다.

## 13. OpenCode Go 워커 추론 등급 (2026-11-23)

빌더 `opencode-go/deepseek-v4.1-flash` 와 리뷰어 `opencode-go/glm-5.3-flash` 는 대화형 TUI 에서도
추론 등급을 고정합니다. 3장 3번의 "검증 불가" 는 `opencode run --variant` 플래그 경로에 대한 판정이며,
이 두 모델에는 다른 경로를 씁니다.

| 항목 | 내용 |
| --- | --- |
| 제공 등급 | `low`, `high`, `max` (medium 없음). opencode v2.3.2 `GET /api/model` 의 `variants` 로 확인 |
| 주입 경로 | `scripts/orca_opencode_launch.py` 가 `OPENCODE_CONFIG_CONTENT` 의 `agent.build` 에 `model`·`variant` 를 넣음. `opencode debug agents` 에서 `variant` 반영 확인 |
| 기본값 | `--variant` 생략 시 `high` (사용자 지시) |
| 조정 | Task 마다 `--variant low` 또는 `--variant max` 를 명시. 목록 밖 값은 런처가 거부 |

등급 선택 기준입니다. 토큰 소모와 모델 능력을 함께 봅니다.

| 등급 | 쓰는 경우 |
| --- | --- |
| `low` | 절차적 과제(문서 갱신, 기계적 치환, 단순 시험 보강), 범위가 좁은 재검증 리뷰 |
| `high` | 기본. 일반 구현, 회귀 위험이 있는 수정, 표준 독립 리뷰 |
| `max` | 집계 정의·성능 설계처럼 판단 실수가 비싼 과제, 같은 Task 에서 반려가 반복될 때 |

`OPENCODE_MODEL_VARIANTS` 에 없는 opencode 모델은 종전처럼 대화형에서 `--variant` 를 거부합니다.

### 13.1 토큰 절약 워커 프로필

2026-11-23 `opencode stats` 실측에서 워커 14세션 635스텝의 캐시 읽기가 7,208만 토큰으로
새 입력(135만)의 50배였다. 비용은 스텝마다 다시 읽는 컨텍스트 크기와 스텝 수가 결정한다.
같은 세션 2번째 턴부터 입력의 약 99% 가 캐시 적중했고, MCP 서버를 켜고 끈 차이는 Code Mode
덕분에 입력 토큰에 나타나지 않았다(15,864 대 16,576). 그래서 런처가 등록 모델 워커에만 다음을
`OPENCODE_CONFIG_CONTENT` 로 넣는다. 전역 `~/.config/opencode` 설정은 건드리지 않는다.

| 설정 | 값 | 이유 |
| --- | --- | --- |
| `tool_output` | `max_lines 400`, `max_bytes 16384` | 기본 51,200바이트 출력이 압축 전까지 매 스텝 다시 읽힌다 |
| `compaction` | `buffer 800000`, `keep.tokens 20000` | 창 100만에서 기본 여유 15% 는 거의 발동하지 않는다. 약 20만에서 요약한다 |
| `update` | `disable` | 기동 때 업그레이드 확인 생략 |
| `snapshots` | `false` | 턴마다 만드는 git 스냅숏 생략. 워커는 커밋으로 남긴다 |
| 리뷰어 `steps` | 150 | 마지막 스텝은 도구 없이 요약을 강제해 리뷰가 늘어지지 않게 한다 |

`compaction.buffer` 는 창 대비 여유 토큰이라 창이 작은 모델에 넣으면 매 턴 압축된다. 그래서
창 100만이 확인된 등록 모델에만 넣는다. Capsule 기본 사실(`BASE_GROUND_TRUTH`)에도 셸 명령 묶기,
출력 줄이기, 전량 시험 앞 실행 규칙을 넣었다. 배경 시험을 기다리는 대기 턴과 깨우기 턴이
2026-11-23 빌더 2대에서 반복됐기 때문이다.

### 13.2 워커 전용 상태 디렉터리

`OPENCODE_CONFIG_CONTENT` 만으로는 등급이 고정되지 않는다. opencode TUI 는 전역 상태 파일
`~/.local/state/opencode/model.json` 의 `variant` 맵(`"<provider>/<model>": "<variant>"`)에 기억한
값을 에이전트 설정보다 우선한다. 그래서 `--variant low` 로 띄운 워커도 실제 요청은 `high` 로
나갔다(2026-11-23 세션 내보내기 `model.variant` 로 확인).

런처는 `OPENCODE_MODEL_VARIANTS` 등록 모델을 대화형으로 띄울 때만 작업 디렉터리 아래
`.orca/opencode-state/<모델-등급>/opencode/model.json` 을 만들어 확정 등급을 적고, 그 디렉터리를
`XDG_STATE_HOME` 으로 넘긴다(`.orca` 는 gitignore 대상). `recent` 에는 해당 모델을 넣고 `variant`
맵에는 그 모델 하나만 기록한다. `XDG_DATA_HOME`(인증)과 `XDG_CONFIG_HOME`, 사용자의 전역 상태는
읽지도 쓰지도 않는다. 등록 밖 모델, kilo, `--one-shot` 경로는 종전과 같다.

적용 확인은 화면 상태줄이 아니라 `opencode session export` 메시지의 `model.variant` 로 한다.

### 13.3 측정 도구

Dispatch 마다 같은 자로 재려면 `scripts/opencode_session_stats.py` 를 씁니다. `--directory-suffix` 는
`opencode session list` 에서 directory 가 그 접미사로 끝나는 세션만 골라 export 하고, 이미 받아 둔
파일은 `--export <파일>...` 로 직접 읽습니다. 세션마다 스텝 수, 평균·최대 컨텍스트, 총 읽기, 새 입력,
출력+추론, 실제 적용 `model.variant` 집합을 표로 출력하고 마지막 줄에 합계를 냅니다(`--json` 선택).

    uv run python scripts/opencode_session_stats.py --directory-suffix <워크트리 이름> --limit 50

표의 `variant` 열이 런처 `--variant` 지정이 실제로 적용됐는지 판정하는 근거입니다. 화면 상태줄이나
`OPENCODE_CONFIG_CONTENT` 값이 아니라 세션 기록의 `model.variant` 만 신뢰합니다.

## 14. OpenDesign 워커 명세 (2027-01-01)

OpenDesign Go 요금제의 두 모델을 pi 로 실행합니다. 2027-01-01 사용자 지정이며, 자동 배정하지 않고
`--model` 로 명시할 때만 씁니다. 실행 정본은 `MODEL_POOL` 의 두 항목입니다.

### 14.1 모델과 역할

| 항목 | 빌더 | 리뷰어 |
| --- | --- | --- |
| 풀 키 | `opendesign-deepseek-flash` | `opendesign-kimi-flash` |
| 모델 ID | `opendesign/deepseek-v4.1-flash` | `opendesign/kimi-k3.2-flash` |
| 맡기는 일 | 구현, 조사 | 독립 리뷰, 조사 |
| 계열(`family`) | `deepseek` | `kimi` |
| 추론 등급 | `low`, `medium`, `high`, `max` | `high` 하나 |
| 위험도별 등급 | low·medium 은 `high`, high 는 `max` | 모두 `high` |
| pi 문맥 / 출력 설정 | 328,000 / 128,000 토큰 | 232,000 / 32,000 토큰 |

- 두 모델은 제공자가 같으므로 독립 리뷰 여부는 계열로 가립니다. 빌더와 리뷰어에 모두 DeepSeek 을
  지정하면 라우터가 거부합니다.
- 문맥과 출력 값은 2027-01-01 `GET /v1/models` 의 `context_budget` 과 `output_budget` 입니다.
  모델 자체의 최대 문맥은 두 모델 모두 약 105만 토큰입니다.
- Kimi 에 `max` 를 지정해도 pi 는 오류를 내지 않습니다. 실제로 어떤 등급이 적용됐는지 응답만으로는
  알 수 없으므로 호출하는 쪽에서 `high` 로 지정합니다.

### 14.2 접속 설정

| 항목 | 값 |
| --- | --- |
| 설정 파일 | `~/.pi/agent/models.json` 의 `providers.opendesign` (저장소 밖, Git 미추적) |
| 주소 | `https://amr-link.open-design.ai/v1` |
| 형식 | `openai-completions`, 추론 등급은 최상위 `reasoning_effort` 로 전달 |
| 키 | 환경변수 `OPENDESIGN_API_KEY` 참조. 값을 설정 파일·저장소·로그·메모에 적지 않음 |

```json
"opendesign": {
  "baseUrl": "https://amr-link.open-design.ai/v1",
  "api": "openai-completions",
  "apiKey": "$OPENDESIGN_API_KEY",
  "compat": {
    "thinkingFormat": "openai",
    "supportsReasoningEffort": true,
    "maxTokensField": "max_tokens"
  },
  "models": [
    {
      "id": "deepseek-v4.1-flash",
      "contextWindow": 328000,
      "maxTokens": 128000,
      "reasoning": true,
      "thinkingLevelMap": {
        "off": null, "minimal": null, "low": "low", "medium": "medium",
        "high": "high", "xhigh": null, "max": "max"
      }
    },
    {
      "id": "kimi-k3.2-flash",
      "contextWindow": 232000,
      "maxTokens": 32000,
      "reasoning": true,
      "thinkingLevelMap": {
        "off": null, "minimal": null, "low": null, "medium": null,
        "high": "high", "xhigh": null, "max": null
      }
    }
  ]
}
```

키를 등록하기 전에 열린 셸에는 환경변수가 없습니다. 그 셸에서는 pi 가 `No API key found for opendesign`
으로 끝나므로 모델 장애로 읽지 말고 새 로그인 셸에서 다시 확인합니다.

### 14.3 기동

`scripts/orca_taskctl.py dispatch` 에는 pi 런처가 없어 이 모델의 런처를 자동으로 고르지 못합니다.
Task 를 만든 뒤 `worker-start` 로 띄웁니다.

```bash
# 빌더
orca orchestration worker-start --task <task_id> --agent pi \
  --model opendesign/deepseek-v4.1-flash --effort max --worktree path:<워크트리> --run <run_id> --json

# 리뷰어
orca orchestration worker-start --task <task_id> --agent pi \
  --model opendesign/kimi-k3.2-flash --effort high --worktree path:<워크트리> --run <run_id> --json
```

1. 기동 전 가용성은 `zsh -lic "pi --list-models opendesign"` 과 라우터의 `probe_model` 로 확인합니다.
2. 기동 뒤 터미널 상태줄에 `(opendesign) deepseek-v4.1-flash • max` 처럼 제공자, 모델, 등급이
   맞게 나오는지 확인합니다.
3. 멈춘 작업은 새 Task 를 만들지 않고 `worker-stop` 뒤 `worker-start --task <같은 task> --retry-of <dispatch>`
   로 이어갑니다.

### 14.4 한도와 비용

공식 문서의 2027-01-01 기준 값입니다.

| 항목 | Go 요금제 |
| --- | --- |
| 동시 실행 | 작업 공간 전체 10개. 앱과 모든 키가 함께 씀 |
| DeepSeek V4.1 Flash | 5시간 $10, 7일 $30, 차감 배수 0.5 |
| Kimi K3.2 Flash | 월 최대 $100. 5시간·7일 한도와 배수는 문서에 없음 |
| 차감 순서 | Coding Plan, 회원 보너스, API 지갑 순 |

- **한도를 다 쓰면 API 지갑 잔액에서 자동으로 빠집니다.** 이때는 오류가 나지 않아 워커가 알 수
  없습니다. 추가 결제를 막으려면 콘솔에서 지갑 잔액과 Auto top-up 을 확인합니다.
- `429` 는 동시 실행 초과, 한도 소진, 짧은 시간의 과다 호출 중 하나입니다. 2027-01-01 에 요청 16건을
  한꺼번에 보내자 `tier_limit_exceeded`(`limit_kind: concurrency`, `limit: 10`)가 났습니다.
- `503` 은 상위 제공자 혼잡이므로 잠시 뒤 다시 시도합니다.

### 14.5 운영 규칙

1. 쓰기 워커는 다른 풀과 합쳐 3대까지입니다.
2. 한도 오류나 `429` 가 반복되면 워커는 커밋하고 멈춥니다. 다른 모델로 바꾸는 일은 사용자가 정합니다.
3. 키가 노출되면 콘솔의 API keys 에서 폐기하고 새로 발급합니다. 실행 중인 워커는 기동할 때의 키를 계속
   쓰므로 키를 바꾼 뒤 14.3 의 3번 절차로 다시 띄웁니다.
4. 모델이나 등급을 바꾸기 전에 공식 문서와 `GET /v1/models` 를 먼저 확인합니다.

### 14.6 확인 기록 (2027-01-01, pi 1.12.0)

| 확인 항목 | 결과 |
| --- | --- |
| `probe_model` | 두 모델 모두 정상 응답 |
| pi 파일 읽기 도구 | 두 모델 모두 정상 |
| DeepSeek `max` 기동 | Orca 워커 2대의 상태줄에서 확인 |
| Kimi 리뷰 실적 | 아직 없음. 첫 리뷰는 판정과 근거를 코디네이터가 함께 대조 |

공식 문서: [빠른 시작](https://router.open-design.ai/docs/md/en/quickstart.md),
[추론 설정](https://router.open-design.ai/docs/md/en/text-models.md),
[요금과 한도](https://router.open-design.ai/docs/md/en/billing.md),
[오류 대응](https://router.open-design.ai/docs/md/en/troubleshooting.md),
[FAQ](https://open-design.ai/help/faq/)

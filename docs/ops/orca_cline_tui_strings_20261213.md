# Cline(ClinePass) TUI 문자열 근거

> 작성일: 2026-12-13
> 위치: git 이 추적하는 문서 경로입니다. 병합 게이트는 `git archive` 로 푼 깨끗한 트리에서
> 시험을 돌리므로, 추적되지 않는 경로에 두면 이 근거가 사라집니다.
> 목적: `scripts/orca_worker_watch.py` 에 추가한 Cline 차단 신호와
> `scripts/orca_cline_launch.py` 의 모델·추론 등급 허용 목록이 실제 cline 패키지
> 어디에서 나온 값인지 남깁니다.

---

## 1. 대상 패키지

| 항목 | 값 |
| --- | --- |
| npm 패키지 | `cline` 3.0.76 (`/opt/homebrew/lib/node_modules/cline`) |
| 실행 바이너리 | `/opt/homebrew/lib/node_modules/cline/node_modules/@cline/cli-darwin-arm64/bin/cline` (Bun 컴파일 바이너리, 약 122MB) |
| 확인 방법 | `grep -aob '<문자열>' <바이너리>` 로 바이트 오프셋을 얻고 `dd if=<바이너리> bs=1 skip=<오프셋-여유> count=<길이>` 로 주변 코드를 읽었습니다 |

---

## 2. 한도 소진 (failure)

TUI 메시지 조립 코드, 오프셋 77938525 부근:

```js
function l(e){return["ClinePass limit reached",W1(e)??e.trim(),"Switch to Cline usage-based billing and retry with the Cline provider.","Interactive CLI: open the model selector with /model, choose Cline, then retry.","Headless CLI: rerun with --provider cline."].filter((r)=>r.trim().length>0).join(`\n`)}
```

서버 메시지 판정 상수, 오프셋 65546804 부근:

```js
var Xi="the user is not subscribed to required model plan",$i="no access to clinepass subscription models yet. subscribe to clinepass",
    Zi="you have reached your",Ji="clinepass limit",mo="please try again later."
```

- 감시기 신호: `clinepass limit reached` -> `ClinePass 구독 한도 소진` (failure)
- 감시기 신호: `no access to clinepass subscription models yet` -> `ClinePass 구독 없음` (failure)

## 3. 인증 만료 (failure)

오프셋 78096882, 81945586 부근 두 곳에서 같은 문구를 던집니다.

```js
if(!r)throw Error("Cline account requires re-authentication. Run cline auth cline.");
```

- 감시기 신호: `requires re-authentication` -> `Cline 인증 만료` (failure)

## 4. 승인 대기 대화창 (prompt)

TUI 승인 컴포넌트, 오프셋 81872151 부근:

```js
r.jsxDEV(xa,{title:"Cline needs permission", ...
  children:"Approve tool call?" ... r.jsxDEV(pa,{label:"[y] Approve"}), r.jsxDEV(pa,{label:"[n] Deny"})
```

- 감시기 신호: `Cline needs permission` -> `Cline 도구 승인 대화창` (prompt)
- 감시기 신호: `Approve tool call?` -> `Cline 도구 승인 대화창` (prompt)

## 5. cline-pass 모델 카탈로그

오프셋 62151700 부근 카탈로그(`cline-pass` 키)에서 ID 와 `reasoningOptions` 를
확인했습니다. `--thinking` 은 CLI 플래그가 받는 `none|low|medium|high|xhigh` 만
남겼습니다(`max`, `minimal` 은 플래그에 없습니다).

| 모델 ID | 카탈로그 effort | 런처 허용 등급 |
| --- | --- | --- |
| `cline-pass/deepseek-v4.1-flash-1017` | none, low, high, max | none, low, high |
| `cline-pass/deepseek-v4-pro` | none, high, xhigh | none, high, xhigh |
| `cline-pass/glm-5.3` | low, high, max | low, high |
| `cline-pass/glm-5.3-flash` | low, high, max | low, high |
| `cline-pass/kimi-k3` | none, low, high, max | none, low, high |
| `cline-pass/kimi-k3.1-pro` | none, low, high, max | none, low, high |
| `cline-pass/qwen3.8-max` | low, medium, xhigh | low, medium, xhigh |
| `cline-pass/minimax-m3.1-flash` | low, medium, high, xhigh, max | low, medium, high, xhigh |
| `cline-pass/muse-spark-1.3-contributor` | minimal, low, medium, high, xhigh, max | low, medium, high, xhigh |

`cline --help` (3.0.76) 확인 사항:

```
-i, --tui
-P, --provider <id>           Provider id (default: cline)
-m, --model <model-id>        Model to use for the session with the selected provider
-c, --cwd <path>              Working directory
--thinking <level>            none|low|medium|high|xhigh
--auto-approve <boolean>      Set tool auto-approval for all tools (default: true)
```

프롬프트를 위치 인자로 넘기면 TUI 가 뜨면서 첫 지시로 실행됩니다(코디네이터 실측,
2026-12-13: `cline -i -P cline-pass -m <id> "<preamble>"`, 상태줄에
`ClinePass: DeepSeek V4.1 Flash 1017 (high)` 가 표시됨).

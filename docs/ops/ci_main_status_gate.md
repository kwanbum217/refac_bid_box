# main CI 장기 실패 병합 게이트

`scripts/ci_main_status_gate.py`는 `gh run list --workflow ci.yml --branch main`에서
main의 최신 실행과 마지막 성공 시각을 확인합니다. 최신 실행이 실패했고 마지막 성공 이후
24시간을 넘겼으면 실패 job 이름과 함께 종료 코드 1을 반환합니다.

병합 훅은 `scripts/premerge_full_suite_gate.py`의 `prepare-commit-msg` 경로에서 이 검사를
호출합니다. 변경 파일이 `.github/`, `Dockerfile`, 이번 CI 실패 시험과 대상 코드, 게이트 연결
파일, 게이트 문서와 증거에 한정되면 CI 복구 변경으로 통과합니다. 그 밖의 변경은
`--ci-repair '사유'`를 명시해 통과시킬 수 있습니다.

`gh` 실행 또는 GitHub 조회가 실패하면 경고를 출력하고 통과합니다. 이 동작은 오프라인 병합을
막지 않도록 fail-open으로 정했습니다. 로컬에서 확인하려면 다음 명령을 사용합니다.

```sh
python3 scripts/ci_main_status_gate.py --base main --head MERGE_HEAD
python3 scripts/ci_main_status_gate.py --ci-repair 'CI 복구 변경'
```

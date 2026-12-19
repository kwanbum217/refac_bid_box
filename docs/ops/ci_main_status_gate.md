# main CI 장기 실패 병합 게이트

`scripts/ci_main_status_gate.py`는 `gh run list --workflow ci.yml --branch main`에서
main의 최신 실행과 마지막 성공 시각을 확인합니다. 최신 실행이 실패했고 마지막 성공 이후
24시간을 넘겼으면 실패 job 이름과 함께 종료 코드 1을 반환합니다.

병합 훅은 `scripts/premerge_full_suite_gate.py`의 `prepare-commit-msg` 경로에서 이 검사를
호출합니다. 사유 없이 CI 복구로 인정하는 파일은 `.github/workflows/*.yml`,
`.github/vulnerability-allowlist.yml`, `Dockerfile`, `.dockerignore`뿐입니다. 이 밖의 변경은
기능 파일 여부와 관계없이 `--ci-repair '사유'`를 명시해야 통과합니다.
병합 훅 경로에서는 환경변수 `CI_REPAIR_REASON`에 사유를 넣으면 같은 복구 사유로
전달되며, 사유가 사용되면 게이트 출력에 남습니다.

`gh` 실행 또는 GitHub 조회가 실패하면 경고를 출력하고 통과합니다. 이 동작은 오프라인 병합을
막지 않도록 fail-open으로 정했습니다. 로컬에서 확인하려면 다음 명령을 사용합니다.

```sh
python3 scripts/ci_main_status_gate.py --base main --head MERGE_HEAD
python3 scripts/ci_main_status_gate.py --ci-repair 'CI 복구 변경'
CI_REPAIR_REASON='CI 복구 변경' python3 scripts/ci_main_status_gate.py --head MERGE_HEAD
```

## CVE-2026-136270 해소 확인

`Dockerfile` runtime 단계가 `libc6`·`libc-bin`을 Debian 13(trixie) 보안 수정판으로
올리므로 최종 이미지의 dpkg 상태에는 취약판이 남지 않아 Trivy 예외를 등록하지 않습니다.

```sh
docker build -t refac-bid-box-root:orca-gate .
docker run --rm --entrypoint dpkg refac-bid-box-root:orca-gate -s libc6 libc-bin
```

- 확인 결과: `libc6` 2.41-12+deb13u6, `libc-bin` 2.41-12+deb13u6 (수정판)
- Debian 수정 버전: 2.41-12+deb13u6 (베이스 이미지에는 2.41-12+deb13u5)

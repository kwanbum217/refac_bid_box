#!/usr/bin/env python3
"""기능 점검표 목록을 읽어 고친 파일에 맞는 항목을 실행하고 기록합니다.

- list: 점검 항목 목록
- select: --files 또는 --base 와 이어진 항목 선택
- run: 단계별 실행, .cache/system_checklist/<시각>-<단계>.json 기록
- check: 목록 자체 검증(중복 id, 빈 통과 기준, 없는 경로/명령)

종료 코드: 전부 통과 0, fail 있음 1, 입력·목록 오류 2,
fail 없이 undetermined·manual·unmapped 가 남음 3.
"""

from __future__ import annotations

import argparse
import fnmatch
import glob
import json
import os
import subprocess  # nosec B404 - 인자 목록 명령 실행용으로만 씁니다
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = PROJECT_ROOT / "config/system_checklist.yaml"
RECORD_DIR = PROJECT_ROOT / ".cache/system_checklist"
ALLOWED_STAGES = ("pre_merge", "post_deploy", "weekly")
ALLOWED_NEEDS = ("server", "db", "worker", "none")
ALLOWED_KINDS = ("http", "command", "manual")
ALLOWED_POST_URLS = {
    "/api/v1/evaluations/recommend",
    "/api/v1/predictions/predict-price",
}
SESSION_ENV_NAMES = (
    "SYSTEM_CHECKLIST_SESSION_COOKIE",
    "SYSTEM_CHECKLIST_COOKIE",
    "SYSTEM_CHECKLIST_SESSION",
    "CHECKLIST_SESSION_COOKIE",
    "CHECKLIST_COOKIE",
    "CHECKLIST_SESSION",
    "BENCHMARK_SESSION_COOKIE",
)
DEFAULT_HTTP_TIMEOUT = 3.0


class ConfigError(Exception):
    pass


class UnresolvedPlaceholder(Exception):
    pass


class CheckFailure(Exception):
    pass


class CheckUndetermined(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"목록 파일이 없습니다: {path}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"목록 YAML 오류: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
        raise ConfigError("목록 파일에 items 배열이 없습니다.")
    return raw


def _normalize_rel(path: str) -> str:
    text = path.strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def _needs(item: dict[str, Any]) -> list[str]:
    value = item.get("needs", [])
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(v) for v in value]
    return []


def _pattern_matches(path: str, pattern: str) -> bool:
    rel = _normalize_rel(path)
    pat = _normalize_rel(pattern)
    if not pat:
        return False
    if fnmatch.fnmatchcase(rel, pat):
        return True
    if "/**/" in pat and fnmatch.fnmatchcase(rel, pat.replace("/**/", "/")):
        return True
    if pat.endswith("/"):
        return rel.startswith(pat)
    return pat.endswith("/**") and rel == pat[:-3]


def _pattern_has_file(root: Path, pattern: str) -> bool:
    pat = _normalize_rel(pattern)
    if not pat:
        return False
    target = root / pat
    if not any(ch in pat for ch in "*?["):
        return target.is_file()
    return any(Path(match).is_file() for match in glob.glob(str(target), recursive=True))


def validate_config(config: dict[str, Any], root: Path = PROJECT_ROOT) -> list[str]:
    errors: list[str] = []
    items = config.get("items")
    if not isinstance(items, list) or not items:
        return ["items 가 비어 있습니다."]
    seen_ids: dict[str, int] = {}
    for index, item in enumerate(items):
        prefix = f"items[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix}: 객체가 아닙니다.")
            continue
        item_id = item.get("id")
        if not isinstance(item_id, str) or not item_id.strip():
            errors.append(f"{prefix}: id 가 비어 있습니다.")
            label = prefix
        else:
            label = f"{item_id}"
            if item_id in seen_ids:
                errors.append(f"{label}: id 가 중복입니다.")
            seen_ids[item_id] = index
        for key in ("area", "title", "check", "criteria"):
            value = item.get(key)
            if not isinstance(value, str) or not value.strip():
                errors.append(f"{label}: {key} 가 비어 있습니다.")
        stages = item.get("stages")
        if not isinstance(stages, list) or not stages:
            errors.append(f"{label}: stages 가 비어 있습니다.")
        else:
            for stage in stages:
                if stage not in ALLOWED_STAGES:
                    errors.append(f"{label}: 알 수 없는 stages 값 {stage!r}")
        paths = item.get("paths")
        if not isinstance(paths, list) or not paths:
            errors.append(f"{label}: paths 가 비어 있습니다.")
        else:
            for pattern in paths:
                if not isinstance(pattern, str) or not _pattern_has_file(root, pattern):
                    errors.append(f"{label}: paths 가 실제 파일과 맞지 않습니다: {pattern!r}")
        needs = item.get("needs")
        needs_list = [needs] if isinstance(needs, str) else needs
        if not isinstance(needs_list, list) or not needs_list:
            errors.append(f"{label}: needs 가 비어 있습니다.")
        else:
            for need in needs_list:
                if need not in ALLOWED_NEEDS:
                    errors.append(f"{label}: 알 수 없는 needs 값 {need!r}")
            if "none" in needs_list and len(needs_list) > 1:
                errors.append(f"{label}: needs none 은 다른 값과 함께 쓸 수 없습니다.")
        kind = item.get("kind")
        if kind not in ALLOWED_KINDS:
            errors.append(f"{label}: 알 수 없는 kind 값 {kind!r}")
        if not isinstance(item.get("slow"), bool):
            errors.append(f"{label}: slow 는 true/false 여야 합니다.")
        if kind == "http":
            method = str(item.get("method", "GET")).upper()
            url = item.get("url")
            if method not in ("GET", "POST"):
                errors.append(f"{label}: http method 는 GET/POST 만 허용합니다: {method}")
            if not isinstance(url, str) or not url.startswith("/"):
                errors.append(f"{label}: http url 이 / 로 시작하지 않습니다.")
            else:
                path_only = urllib.parse.urlsplit(url).path
                if method == "POST" and path_only not in ALLOWED_POST_URLS:
                    errors.append(f"{label}: 저장하지 않는 POST 만 허용합니다: {path_only}")
            if "auth" in item and not isinstance(item["auth"], bool):
                errors.append(f"{label}: auth 는 true/false 여야 합니다.")
            if "accept_status" in item:
                statuses = item["accept_status"]
                if not isinstance(statuses, list) or not all(isinstance(s, int) for s in statuses):
                    errors.append(f"{label}: accept_status 는 정수 배열이어야 합니다.")
        if kind == "command":
            command = item.get("command")
            if (
                not isinstance(command, list)
                or not command
                or not all(isinstance(t, str) for t in command)
            ):
                errors.append(f"{label}: command 는 비어 있지 않은 문자열 배열이어야 합니다.")
            else:
                for index, token in enumerate(command):
                    if "<" in token or ">" in token:
                        errors.append(
                            f"{label}: 자리표시자가 있는 command 는 manual 이어야 합니다: {token}"
                        )
                    if (
                        token.endswith(".py")
                        and ("/" in token or token.startswith("scripts"))
                        and not (root / token).is_file()
                    ):
                        errors.append(f"{label}: command 파일이 없습니다: {token}")
                    if index > 0 and command[index - 1] == "-m":
                        module_path = root / (token.replace(".", "/") + ".py")
                        if not module_path.is_file():
                            errors.append(f"{label}: command 모듈 파일이 없습니다: {token}")
                if command[0] == "make" and not (root / "Makefile").is_file():
                    errors.append(f"{label}: Makefile 이 없습니다.")
            if "undetermined_exit_codes" in item:
                codes = item["undetermined_exit_codes"]
                if (
                    not isinstance(codes, list)
                    or not codes
                    or not all(
                        isinstance(code, int) and not isinstance(code, bool) and code > 0
                        for code in codes
                    )
                ):
                    errors.append(
                        f"{label}: undetermined_exit_codes 는 1 이상 정수 배열이어야 합니다."
                    )
        elif "undetermined_exit_codes" in item:
            errors.append(f"{label}: undetermined_exit_codes 는 command 항목에만 쓸 수 있습니다.")
    return errors


def _load_items(config_path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    config = _read_yaml(config_path)
    errors = validate_config(config)
    if errors:
        raise ConfigError("; ".join(errors))
    return config, list(config["items"])


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603 B607 - 고정 git 인자 목록으로 호출합니다
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=False,
    )


def _base_changed_files(base: str, root: Path = PROJECT_ROOT) -> list[str]:
    files: set[str] = set()
    triple = _git(root, "diff", "--name-only", f"{base}...HEAD")
    if triple.returncode == 0:
        files.update(line.strip() for line in triple.stdout.splitlines() if line.strip())
    else:
        double = _git(root, "diff", "--name-only", base)
        if double.returncode != 0:
            raise ConfigError(f"기준 브랜치를 비교하지 못했습니다: {base}")
        files.update(line.strip() for line in double.stdout.splitlines() if line.strip())
    for extra_args in (
        ("diff", "--name-only"),
        ("diff", "--name-only", "--cached"),
        ("ls-files", "--others", "--exclude-standard"),
    ):
        result = _git(root, *extra_args)
        if result.returncode == 0:
            files.update(line.strip() for line in result.stdout.splitlines() if line.strip())
    return sorted(_normalize_rel(f) for f in files if f.strip())


def _normalize_cli_files(values: list[str] | None, root: Path = PROJECT_ROOT) -> list[str]:
    if not values:
        return []
    files: list[str] = []
    for chunk in values:
        for part in str(chunk).split(","):
            raw = part.strip()
            if not raw:
                continue
            p = Path(raw)
            if p.is_absolute():
                try:
                    raw = str(p.resolve().relative_to(root.resolve()))
                except ValueError:
                    raw = str(p)
            rel = _normalize_rel(raw)
            if rel not in files:
                files.append(rel)
    return files


def _is_service_file(path: str) -> bool:
    rel = _normalize_rel(path)
    if rel.startswith(("src/", "frontend/src/", "migrations/")):
        return True
    return "/migrations/" in rel


def _item_matches_files(item: dict[str, Any], files: list[str]) -> bool:
    for pattern in item.get("paths", []):
        if any(_pattern_matches(f, str(pattern)) for f in files):
            return True
    return False


def _unmapped_files(items: list[dict[str, Any]], files: list[str]) -> list[str]:
    unmapped = []
    for path in files:
        if not _is_service_file(path):
            continue
        if not any(_item_matches_files(item, [path]) for item in items):
            unmapped.append(path)
    return unmapped


def _item_brief(item: dict[str, Any]) -> dict[str, Any]:
    brief = {
        "id": item.get("id"),
        "area": item.get("area"),
        "title": item.get("title"),
        "kind": item.get("kind"),
        "stages": item.get("stages", []),
        "slow": item.get("slow", False),
        "needs": _needs(item),
        "paths": item.get("paths", []),
        "check": item.get("check"),
        "criteria": item.get("criteria"),
    }
    if item.get("undetermined_exit_codes"):
        brief["undetermined_exit_codes"] = list(item["undetermined_exit_codes"])
    return brief


def _select_items(
    items: list[dict[str, Any]],
    files: list[str],
    *,
    stage: str | None = None,
) -> list[dict[str, Any]]:
    selected = []
    for item in items:
        if not _item_matches_files(item, files):
            continue
        if stage is not None:
            if stage not in item.get("stages", []):
                continue
            if item.get("slow") and stage != "weekly":
                continue
        selected.append(item)
    return selected


def _stage_items(items: list[dict[str, Any]], stage: str) -> list[dict[str, Any]]:
    selected = []
    for item in items:
        if stage not in item.get("stages", []):
            continue
        if item.get("slow") and stage != "weekly":
            continue
        selected.append(item)
    return selected


def _get_path(data: Any, path: str) -> Any:
    cur = data
    if path in ("$", ""):
        return cur
    for part in path.split("."):
        if isinstance(cur, dict):
            if part not in cur:
                return _MISSING
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            if idx >= len(cur):
                return _MISSING
            cur = cur[idx]
        else:
            return _MISSING
    return cur


_MISSING = object()


def _meaningful(value: Any) -> bool:
    if value is _MISSING or value is None:
        return False
    if isinstance(value, str) and not value.strip():
        return False
    return not (isinstance(value, (list, dict)) and len(value) == 0)


def _session_cookie() -> tuple[str | None, str | None]:
    for name in SESSION_ENV_NAMES:
        value = os.environ.get(name)
        if value and value.strip():
            return name, value.strip()
    return None, None


def _cookie_header(value: str) -> str:
    if "=" in value:
        return value
    return f"bidbox_session={value}"


def _http_request(
    url: str,
    *,
    method: str = "GET",
    payload: Any = None,
    cookie: str | None = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    follow_redirects: bool = False,
) -> tuple[int, dict[str, str], str, str]:
    headers = {
        "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
        "User-Agent": "system-checklist/1.0",
    }
    if cookie:
        headers["Cookie"] = _cookie_header(cookie)
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    parsed = urllib.parse.urlsplit(url)
    encoded_path = urllib.parse.quote(parsed.path, safe="/:@!$&'()*+,;=-._~%")
    encoded_query = urllib.parse.quote(parsed.query, safe="=&?/:@!$'()*+,;%-._~")
    encoded_url = urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, encoded_path, encoded_query, parsed.fragment)
    )
    request = urllib.request.Request(encoded_url, data=data, headers=headers, method=method)
    handler = urllib.request.HTTPRedirectHandler() if follow_redirects else _NoRedirect()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), handler)
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(2_000_000).decode("utf-8", errors="replace")
            return response.status, dict(response.headers.items()), body, response.geturl()
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(2_000_000)
            body = raw.decode("utf-8", errors="replace") if raw else ""
        except Exception:
            body = ""
        headers_out = dict(exc.headers.items()) if exc.headers else {}
        return exc.code, headers_out, body, exc.geturl() or url


def _parse_json_text(text: str) -> Any:
    stripped = text.strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass
    for idx, ch in enumerate(stripped):
        if ch in "{[":
            try:
                return json.loads(stripped[idx:])
            except json.JSONDecodeError:
                continue
    raise ValueError("JSON 을 찾지 못했습니다.")


def _extract_sample(data: Any) -> dict[str, Any] | None:
    if isinstance(data, list):
        for entry in data:
            if isinstance(entry, dict):
                return entry
        return None
    if isinstance(data, dict):
        for key in (
            "bids",
            "items",
            "results",
            "recent_bids",
            "recent_results",
            "data",
        ):
            if key in data:
                found = _extract_sample(data[key])
                if found is not None:
                    return found
        for value in data.values():
            if isinstance(value, list):
                found = _extract_sample(value)
                if found is not None:
                    return found
    return None


def _pick_sample_id(sample: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        if key in sample and sample[key] not in (None, ""):
            return str(sample[key])
    return None


class _RunContext:
    def __init__(self, base_url: str, root: Path) -> None:
        self.base_url = base_url.rstrip("/")
        self.root = root
        self.cookie_name, self.cookie = _session_cookie()
        self.bootstrap: dict[str, str] = {}
        self.bootstrap_error: str | None = None
        self.deadline: float | None = None

    def _bootstrap_request(self, path: str) -> Any:
        url = self.base_url + path
        try:
            status, _headers, body, _final = _http_request(
                url,
                cookie=self.cookie,
                timeout=5.0,
                follow_redirects=False,
            )
        except (TimeoutError, urllib.error.URLError, OSError) as exc:
            raise CheckUndetermined("표본 조회 실패(서버 연결 불가)") from exc
        if status != 200:
            raise CheckUndetermined(f"표본 조회 실패 (HTTP {status})")
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise CheckUndetermined("표본 조회 응답이 JSON 이 아닙니다.") from exc

    def prepare_bootstrap(self, items: list[dict[str, Any]]) -> None:
        need_bid = False
        need_result = False
        markers = ("{bid_pk}", "{bid_id}", "{bid_ntce_no}", "{bid_ntce_ord}")
        for item in items:
            if item.get("kind") != "http":
                continue
            blob = json.dumps(item, ensure_ascii=False)
            if any(marker in blob for marker in markers):
                need_bid = True
            if "{result_pk}" in blob:
                need_result = True
        if need_bid:
            try:
                data = self._bootstrap_request("/api/v1/bids?page=1&page_size=1")
                sample = _extract_sample(data)
                if sample is None:
                    raise CheckUndetermined("공고 표본이 없습니다.")
                bid_id = _pick_sample_id(
                    sample, ("id", "bid_id", "bid_pk", "pk", "announcement_id")
                )
                notice_no = _pick_sample_id(sample, ("bid_ntce_no", "bidNtceNo"))
                notice_ord = _pick_sample_id(sample, ("bid_ntce_ord", "bidNtceOrd")) or "000"
                if bid_id is None and notice_no is None:
                    raise CheckUndetermined("공고 표본에서 식별자를 찾지 못했습니다.")
                if bid_id is not None:
                    self.bootstrap["bid_pk"] = bid_id
                    self.bootstrap["bid_id"] = bid_id
                if notice_no is not None:
                    self.bootstrap["bid_ntce_no"] = notice_no
                    self.bootstrap["bid_ntce_ord"] = notice_ord
            except CheckUndetermined as exc:
                self.bootstrap_error = str(exc)
        if need_result:
            try:
                data = self._bootstrap_request("/api/v1/bids/results?page=1&page_size=1")
                sample = _extract_sample(data)
                if sample is None:
                    raise CheckUndetermined("낙찰 결과 표본이 없습니다.")
                result_id = _pick_sample_id(sample, ("id", "result_id", "result_pk", "pk"))
                if result_id is None:
                    raise CheckUndetermined("낙찰 결과 표본에서 식별자를 찾지 못했습니다.")
                self.bootstrap["result_pk"] = result_id
            except CheckUndetermined as exc:
                self.bootstrap_error = self.bootstrap_error or str(exc)

    def resolve(self, value: Any) -> Any:
        if isinstance(value, str):
            result = value
            for key, replacement in self.bootstrap.items():
                result = result.replace("{" + key + "}", replacement)
            if "{" in result and "}" in result:
                if self.bootstrap_error:
                    raise UnresolvedPlaceholder(self.bootstrap_error)
                raise UnresolvedPlaceholder("필요한 표본 식별자가 없습니다.")
            return result
        if isinstance(value, list):
            return [self.resolve(v) for v in value]
        if isinstance(value, dict):
            resolved = {k: self.resolve(v) for k, v in value.items()}
            for key in ("bid_id", "bid_pk"):
                if key in resolved and isinstance(resolved[key], str) and resolved[key].isdigit():
                    resolved[key] = int(resolved[key])
            return resolved
        return value


def _make_result(
    item: dict[str, Any],
    status: str,
    reason: str,
    duration_ms: int,
    **extra: Any,
) -> dict[str, Any]:
    result = {
        "id": item.get("id"),
        "area": item.get("area"),
        "title": item.get("title"),
        "kind": item.get("kind"),
        "status": status,
        "reason": reason,
        "duration_ms": duration_ms,
    }
    result.update(extra)
    return result


def _evaluate_json_checks(item: dict[str, Any], data: Any) -> str | None:
    for path in item.get("null_undetermined_paths", []) or []:
        value = _get_path(data, str(path))
        if value is _MISSING or value is None:
            raise CheckUndetermined(f"{path} 관측 없음(worker 또는 의존 대상 꺼짐)")
    if isinstance(data, dict) and data.get("error") not in (None, "", False):
        raise CheckFailure("오류 응답(error)이 반환됨")
    if item.get("json_nonempty_object") and (not isinstance(data, dict) or not data):
        raise CheckFailure("JSON 객체가 비어 있음")
    for path, expected in (item.get("json_equals") or {}).items():
        value = _get_path(data, str(path))
        if value is _MISSING:
            raise CheckFailure(f"JSON 필드 없음: {path}")
        if value != expected:
            raise CheckFailure(f"JSON 값 불일치: {path}={value!r} (기대 {expected!r})")
    for path in item.get("json_required_nonnull", []) or []:
        value = _get_path(data, str(path))
        if not _meaningful(value):
            raise CheckFailure(f"JSON 필수 필드 없음 또는 비어 있음: {path}")
    for path, minimum in (item.get("json_min_length") or {}).items():
        value = _get_path(data, str(path))
        if not isinstance(value, (list, dict)):
            raise CheckFailure(f"JSON 컬렉션 필드 없음: {path}")
        if len(value) < int(minimum):
            raise CheckFailure(f"JSON 컬렉션이 너무 짧음: {path}={len(value)} < {minimum}")
    groups = item.get("json_any_of")
    if groups:
        satisfied = False
        for group in groups:
            paths = group if isinstance(group, list) else [group]
            if all(_meaningful(_get_path(data, str(path))) for path in paths):
                satisfied = True
                break
        if not satisfied:
            raise CheckFailure("허용한 응답 필드 묶음이 모두 비어 있음")
    schedules_required = item.get("schedules_required")
    if schedules_required:
        schedules = _get_path(data, "schedules")
        if not isinstance(schedules, dict):
            raise CheckFailure("schedules 가 없습니다.")
        for name in schedules_required:
            entry = schedules.get(name)
            if not isinstance(entry, dict):
                raise CheckFailure(f"schedules.{name} 없음")
            if entry.get("success") is not True:
                raise CheckFailure(f"schedules.{name}.success 가 true 가 아님")
    return None


def _evaluate_http_response(
    item: dict[str, Any],
    status: int,
    headers: dict[str, str],
    body: str,
    final_url: str,
    auth: bool,
) -> tuple[str, str]:
    accept = item.get("accept_status") or [200]
    if status in (401, 403) and auth:
        raise CheckUndetermined("로그인 세션이 유효하지 않음")
    if auth and final_url and "/accounts/login" in final_url:
        raise CheckUndetermined("로그인 세션이 없거나 만료됨")
    if status in (301, 302, 303, 307, 308):
        location = ""
        for key, value in headers.items():
            if key.lower() == "location":
                location = value
                break
        if auth or "/accounts/login" in location:
            raise CheckUndetermined("로그인 세션이 없거나 만료됨")
        if final_url and "/accounts/login" in final_url:
            raise CheckUndetermined("로그인 세션이 없거나 만료됨")
        if status not in accept:
            raise CheckFailure(
                f"예상하지 못한 리다이렉트 (HTTP {status}, {location or 'location 없음'})"
            )
    if status not in accept:
        raise CheckFailure(f"HTTP {status} (허용 {accept})")
    if not body.strip():
        raise CheckFailure("응답 본문이 비어 있음")
    lower = body.lower()
    if "internal server error" in lower or "traceback (most recent call last)" in lower:
        raise CheckFailure("응답 본문에 서버 오류 문구가 있음")

    expected_json = any(
        key in item
        for key in (
            "json_equals",
            "json_required_nonnull",
            "json_min_length",
            "json_any_of",
            "json_nonempty_object",
            "schedules_required",
            "null_undetermined_paths",
        )
    )
    content_type = ""
    for key, value in headers.items():
        if key.lower() == "content-type":
            content_type = value.lower()
            break
    if expected_json or "application/json" in content_type:
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise CheckFailure("JSON 응답을 해석하지 못함") from exc
        _evaluate_json_checks(item, data)
        if item.get("json_not_error_body") and isinstance(data, dict):
            detail = data.get("detail")
            if isinstance(detail, str) and detail.strip().lower().startswith("error"):
                raise CheckFailure("오류 본문")
    for marker in item.get("body_contains", []) or []:
        if marker not in body:
            raise CheckFailure(f"본문에 필요한 문구 없음: {marker}")
    if item.get("body_contains_any") and not any(
        marker in body for marker in item["body_contains_any"]
    ):
        raise CheckFailure("본문에 필요한 문구가 하나도 없음")
    for marker in item.get("body_not_contains", []) or []:
        if marker in body:
            raise CheckFailure(f"본문에 금지 문구 있음: {marker}")
    return "pass", "응답 확인"


def _run_http_item(item: dict[str, Any], ctx: _RunContext) -> dict[str, Any]:
    started = time.perf_counter()
    auth = bool(item.get("auth", False))
    if auth and not ctx.cookie:
        return _make_result(
            item,
            "undetermined",
            f"로그인 세션 환경변수 없음 ({SESSION_ENV_NAMES[0]})",
            int((time.perf_counter() - started) * 1000),
        )
    try:
        url_path = ctx.resolve(str(item.get("url", "")))
        payload_template = item.get("payload")
        payload = ctx.resolve(payload_template) if payload_template is not None else None
    except UnresolvedPlaceholder as exc:
        return _make_result(
            item,
            "undetermined",
            str(exc),
            int((time.perf_counter() - started) * 1000),
        )
    url = url_path if url_path.startswith("http") else ctx.base_url + url_path
    method = str(item.get("method", "GET")).upper()
    timeout = float(item.get("timeout", DEFAULT_HTTP_TIMEOUT))
    follow = bool(item.get("follow_redirects", False))
    try:
        status, headers, body, final_url = _http_request(
            url,
            method=method,
            payload=payload,
            cookie=ctx.cookie if auth or ctx.cookie else None,
            timeout=timeout,
            follow_redirects=follow,
        )
    except (TimeoutError, urllib.error.URLError, OSError) as exc:
        reason = (
            "요청 시간 초과"
            if "timed out" in str(exc).lower() or isinstance(exc, TimeoutError)
            else "서버에 연결할 수 없음"
        )
        return _make_result(
            item,
            "undetermined",
            reason,
            int((time.perf_counter() - started) * 1000),
        )
    try:
        status_name, reason = _evaluate_http_response(item, status, headers, body, final_url, auth)
        return _make_result(
            item,
            status_name,
            reason,
            int((time.perf_counter() - started) * 1000),
            http_status=status,
        )
    except CheckUndetermined as exc:
        return _make_result(
            item,
            "undetermined",
            str(exc),
            int((time.perf_counter() - started) * 1000),
            http_status=status,
        )
    except CheckFailure as exc:
        return _make_result(
            item,
            "fail",
            str(exc),
            int((time.perf_counter() - started) * 1000),
            http_status=status,
        )


def _run_command_item(item: dict[str, Any], ctx: _RunContext) -> dict[str, Any]:
    started = time.perf_counter()
    command = list(item.get("command", []))
    try:
        command = [ctx.resolve(token) for token in command]
    except UnresolvedPlaceholder as exc:
        return _make_result(
            item,
            "undetermined",
            str(exc),
            int((time.perf_counter() - started) * 1000),
        )
    timeout = float(item.get("timeout", 60))
    cap_text = os.environ.get("SYSTEM_CHECKLIST_ITEM_TIMEOUT_SECONDS")
    if cap_text:
        try:
            cap = float(cap_text)
        except ValueError:
            cap = 0.0
        if cap > 0:
            timeout = min(timeout, cap)
    total_timed_out = False
    if ctx.deadline is not None:
        remaining = ctx.deadline - time.monotonic()
        if remaining <= 0:
            return _make_result(
                item,
                "undetermined",
                "전체 시간 제한 초과",
                int((time.perf_counter() - started) * 1000),
            )
        if remaining < timeout:
            timeout = remaining
            total_timed_out = True
    try:
        completed = subprocess.run(  # nosec B603 - 설정된 인자 목록을 shell 없이 호출합니다
            command,
            cwd=str(ctx.root),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return _make_result(
            item,
            "undetermined",
            "전체 시간 제한 초과" if total_timed_out else "명령 시간 초과",
            int((time.perf_counter() - started) * 1000),
        )
    except FileNotFoundError:
        return _make_result(
            item,
            "fail",
            f"명령을 찾을 수 없음: {command[0]}",
            int((time.perf_counter() - started) * 1000),
        )
    except OSError as exc:
        return _make_result(
            item,
            "fail",
            f"명령 실행 오류: {exc}",
            int((time.perf_counter() - started) * 1000),
        )
    duration = int((time.perf_counter() - started) * 1000)
    combined = (completed.stdout or "") + (completed.stderr or "")
    if completed.returncode != 0:
        tail = combined.strip()[-400:]
        undetermined_codes = item.get("undetermined_exit_codes") or []
        if completed.returncode in undetermined_codes:
            return _make_result(
                item,
                "undetermined",
                f"종료 코드 {completed.returncode}: 측정 보류" + (f": {tail}" if tail else ""),
                duration,
                exit_code=completed.returncode,
            )
        return _make_result(
            item,
            "fail",
            f"종료 코드 {completed.returncode}" + (f": {tail}" if tail else ""),
            duration,
            exit_code=completed.returncode,
        )
    try:
        for marker in item.get("stdout_contains", []) or []:
            if marker not in combined:
                raise CheckFailure(f"출력에 필요한 문구 없음: {marker}")
        for marker in item.get("stdout_not_contains", []) or []:
            if marker in combined:
                raise CheckFailure(f"출력에 금지 문구 있음: {marker}")
        requires = item.get("stdout_json_require") or []
        equals = item.get("stdout_json_equals") or {}
        if requires or equals:
            try:
                data = _parse_json_text(completed.stdout or "")
            except ValueError as exc:
                raise CheckFailure("명령 JSON 출력을 해석하지 못함") from exc
            for path in requires:
                value = _get_path(data, str(path))
                if not _meaningful(value):
                    raise CheckFailure(f"명령 JSON 필드 없음: {path}")
            for path, expected in equals.items():
                value = _get_path(data, str(path))
                if value is _MISSING:
                    raise CheckFailure(f"명령 JSON 필드 없음: {path}")
                if value != expected:
                    raise CheckFailure(f"명령 JSON 값 불일치: {path}={value!r} (기대 {expected!r})")
    except CheckFailure as exc:
        return _make_result(
            item,
            "fail",
            str(exc),
            duration,
            exit_code=completed.returncode,
        )
    tail = (completed.stdout or "").strip()[-300:]
    return _make_result(
        item,
        "pass",
        "종료 코드 0",
        duration,
        exit_code=completed.returncode,
        output=tail,
    )


def _run_manual_item(item: dict[str, Any]) -> dict[str, Any]:
    return _make_result(item, "manual", "사람 확인 필요", 0)


def _run_one_item(item: dict[str, Any], ctx: _RunContext) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        kind = item.get("kind")
        if kind == "manual":
            return _run_manual_item(item)
        if kind == "command":
            return _run_command_item(item, ctx)
        return _run_http_item(item, ctx)
    except Exception as exc:
        reason = f"항목 처리 예외: {type(exc).__name__}: {exc}"
        if ctx.cookie:
            reason = reason.replace(ctx.cookie, "[REDACTED]")
        duration = int((time.perf_counter() - started) * 1000)
        return _make_result(item, "undetermined", reason, duration)


def _run_items(
    items: list[dict[str, Any]], base_url: str, root: Path = PROJECT_ROOT
) -> list[dict[str, Any]]:
    ctx = _RunContext(base_url, root)
    total_text = os.environ.get("SYSTEM_CHECKLIST_TOTAL_TIMEOUT_SECONDS")
    if total_text:
        try:
            total_budget = float(total_text)
        except ValueError:
            total_budget = 0.0
        if total_budget > 0:
            ctx.deadline = time.monotonic() + total_budget
    try:
        ctx.prepare_bootstrap([item for item in items if item.get("kind") == "http"])
    except Exception as exc:
        ctx.bootstrap_error = f"표본 조회 예외: {type(exc).__name__}: {exc}"
    results_by_index: dict[int, dict[str, Any]] = {}
    http_indices = []
    for index, item in enumerate(items):
        if ctx.deadline is not None and time.monotonic() >= ctx.deadline:
            results_by_index[index] = _make_result(item, "undetermined", "전체 시간 제한 초과", 0)
            continue
        kind = item.get("kind")
        if kind == "http":
            http_indices.append(index)
        else:
            results_by_index[index] = _run_one_item(item, ctx)
    if http_indices:
        with ThreadPoolExecutor(max_workers=4) as pool:
            future_map = {
                index: pool.submit(_run_one_item, items[index], ctx) for index in http_indices
            }
            for index in http_indices:
                results_by_index[index] = future_map[index].result()
    return [results_by_index[i] for i in range(len(items))]


def _repo_metadata(root: Path) -> dict[str, Any]:
    commit_result = _git(root, "rev-parse", "HEAD")
    commit = commit_result.stdout.strip() if commit_result.returncode == 0 else "unknown"
    status_result = _git(root, "status", "--porcelain")
    raw = status_result.stdout.strip() if status_result.returncode == 0 else ""
    changed = [line[3:].strip() for line in raw.splitlines() if line.strip()]
    return {
        "commit": commit,
        "worktree_status": "clean" if not raw else "dirty",
        "worktree_changes": changed[:100],
    }


def _exit_code(results: list[dict[str, Any]], unmapped: list[str]) -> int:
    if any(r.get("status") == "fail" for r in results):
        return 1
    if unmapped:
        return 3
    if any(r.get("status") in ("undetermined", "manual") for r in results):
        return 3
    return 0


def _summary(results: list[dict[str, Any]], unmapped: list[str]) -> dict[str, int]:
    summary = {  # nosec B105 - 점검 상태 이름입니다
        "pass": 0,
        "fail": 0,
        "undetermined": 0,
        "manual": 0,
        "unmapped": len(unmapped),
    }
    for result in results:
        status = str(result.get("status"))
        if status in summary:
            summary[status] += 1
    return summary


def _write_record(payload: dict[str, Any], stage: str, root: Path | None = None) -> Path:
    target_root = PROJECT_ROOT if root is None else root
    record_dir = target_root / ".cache/system_checklist"
    record_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%dT%H%M%S%fZ")
    path = record_dir / f"{timestamp}-{stage}.json"
    suffix = 1
    while path.exists():
        path = record_dir / f"{timestamp}-{suffix}-{stage}.json"
        suffix += 1
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _print_item_list(items: list[dict[str, Any]]) -> None:
    for item in items:
        slow = " slow" if item.get("slow") else ""
        stages = ",".join(item.get("stages", []))
        print(
            f"{item.get('id')}\t{item.get('area')}\t{item.get('title')}\t{item.get('kind')}{slow}\t{stages}"
        )


def _cmd_list(args: argparse.Namespace) -> int:
    try:
        _config, items = _load_items(Path(args.config).resolve())
    except ConfigError as exc:
        print(f"목록 오류: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps([_item_brief(item) for item in items], ensure_ascii=False, indent=2))
    else:
        _print_item_list(items)
    return 0


def _cmd_select(args: argparse.Namespace) -> int:
    try:
        _config, items = _load_items(Path(args.config).resolve())
        if args.files:
            files = _normalize_cli_files(args.files)
            base = None
        else:
            base = args.base or "main"
            files = _base_changed_files(base)
    except ConfigError as exc:
        print(f"목록 오류: {exc}", file=sys.stderr)
        return 2
    selected = _select_items(items, files)
    unmapped = _unmapped_files(items, files)
    code = 3 if unmapped else 0
    if args.json:
        briefs = [_item_brief(item) for item in selected]
        print(
            json.dumps(
                {
                    "base": base,
                    "files": files,
                    "items": briefs,
                    "selected": briefs,
                    "unmapped": unmapped,
                    "exit_code": code,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        if selected:
            _print_item_list(selected)
        else:
            print("선택된 항목이 없습니다.")
        if unmapped:
            print("미매핑 서비스 파일:")
            for path in unmapped:
                print(f"- {path}")
    return code


def _cmd_run(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    try:
        _config, items = _load_items(Path(args.config).resolve())
    except ConfigError as exc:
        print(f"목록 오류: {exc}", file=sys.stderr)
        return 2
    stage = args.stage
    files: list[str] = []
    unmapped: list[str] = []
    if args.all or (not args.files and not args.base and stage in ("post_deploy", "weekly")):
        selected = _stage_items(items, stage)
    else:
        if not args.files and not args.base:
            print("입력 오류: --files, --base, --all 중 하나가 필요합니다.", file=sys.stderr)
            return 2
        try:
            files = (
                _normalize_cli_files(args.files)
                if args.files
                else _base_changed_files(args.base or "main")
            )
        except ConfigError as exc:
            print(f"입력 오류: {exc}", file=sys.stderr)
            return 2
        selected = _select_items(items, files, stage=stage)
        unmapped = _unmapped_files(items, files)
    raw_kinds = getattr(args, "kinds", None)
    if raw_kinds:
        kinds: list[str] = []
        for raw in raw_kinds:
            for part in str(raw).split(","):
                kind = part.strip()
                if not kind:
                    continue
                if kind not in ALLOWED_KINDS:
                    print(f"입력 오류: 알 수 없는 kind 값 {kind!r}", file=sys.stderr)
                    return 2
                if kind not in kinds:
                    kinds.append(kind)
        selected = [item for item in selected if item.get("kind") in kinds]
    results = _run_items(selected, args.base_url)
    total_duration = int((time.perf_counter() - started) * 1000)
    metadata = _repo_metadata(PROJECT_ROOT)
    code = _exit_code(results, unmapped)
    timestamp = datetime.now().isoformat(timespec="seconds")
    payload: dict[str, Any] = {
        "timestamp": timestamp,
        "stage": stage,
        "base_url": args.base_url,
        "commit": metadata["commit"],
        "worktree_status": metadata["worktree_status"],
        "worktree_changes": metadata["worktree_changes"],
        "duration_ms": total_duration,
        "files": files,
        "unmapped": unmapped,
        "results": results,
        "summary": _summary(results, unmapped),
        "exit_code": code,
    }
    record_root = (
        Path(args.record_root).expanduser().resolve()
        if getattr(args, "record_root", None)
        else PROJECT_ROOT
    )
    try:
        record_path = _write_record(payload, stage, record_root)
    except OSError as exc:
        print(f"기록 오류: {exc}", file=sys.stderr)
        return 2
    payload["record_path"] = str(record_path.relative_to(record_root))
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"[{stage}] {len(results)}개 항목, {total_duration}ms")
        for result in results:
            print(
                f"{str(result.get('status')).upper()}\t{result.get('id')}\t"
                f"{result.get('title')}\t{result.get('reason')}"
            )
        if unmapped:
            print("미매핑 서비스 파일:")
            for path in unmapped:
                print(f"- {path}")
        summary = payload["summary"]
        print(
            "요약: "
            f"통과={summary['pass']} 실패={summary['fail']} "
            f"확인불가={summary['undetermined']} 수동={summary['manual']} "
            f"미매핑={summary['unmapped']}"
        )
        print(f"기록: {payload['record_path']}")
    return code


def _cmd_check(args: argparse.Namespace) -> int:
    path = Path(args.config).resolve()
    try:
        config = _read_yaml(path)
    except ConfigError as exc:
        message = str(exc)
        if args.json:
            print(
                json.dumps(
                    {"ok": False, "errors": [message], "item_count": 0},
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(f"목록 오류: {message}", file=sys.stderr)
        return 2
    errors = validate_config(config)
    item_count = len(config.get("items", [])) if isinstance(config.get("items"), list) else 0
    if args.json:
        print(
            json.dumps(
                {"ok": not errors, "errors": errors, "item_count": item_count},
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        if errors:
            print("목록 검증 실패:")
            for error in errors:
                print(f"- {error}")
        else:
            print(f"목록 검증 통과: {item_count}개 항목")
    return 0 if not errors else 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="refac_bid_box 기능 점검표 목록·선택·실행기")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="점검 항목 목록")
    p_list.add_argument("--config", default=str(DEFAULT_CONFIG))
    p_list.add_argument("--json", action="store_true")
    p_list.set_defaults(func=_cmd_list)

    p_select = sub.add_parser("select", help="고친 파일과 이어진 항목 선택")
    p_select.add_argument("--config", default=str(DEFAULT_CONFIG))
    p_select.add_argument("--base", default=None)
    p_select.add_argument("--files", nargs="+", action="extend", default=None)
    p_select.add_argument("--json", action="store_true")
    p_select.set_defaults(func=_cmd_select)

    p_run = sub.add_parser("run", help="점검 항목 실행 및 기록")
    p_run.add_argument("--config", default=str(DEFAULT_CONFIG))
    p_run.add_argument("--stage", choices=ALLOWED_STAGES, default="pre_merge")
    p_run.add_argument("--base", default=None)
    p_run.add_argument("--files", nargs="+", action="extend", default=None)
    p_run.add_argument("--all", action="store_true")
    p_run.add_argument(
        "--kinds",
        "--kind",
        dest="kinds",
        nargs="+",
        action="extend",
        default=None,
        help="실행할 항목 종류 제한 (http, command, manual; 쉼표 구분 가능)",
    )
    p_run.add_argument("--base-url", default="http://localhost:8000")
    p_run.add_argument(
        "--record-root",
        default=None,
        help="점검 기록을 저장할 기준 디렉터리 (기본: 실행기 프로젝트 루트)",
    )
    p_run.add_argument("--json", action="store_true")
    p_run.set_defaults(func=_cmd_run)

    p_check = sub.add_parser("check", help="목록 자체 검증")
    p_check.add_argument("--config", default=str(DEFAULT_CONFIG))
    p_check.add_argument("--json", action="store_true")
    p_check.set_defaults(func=_cmd_check)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

"""병합 전 브랜치가 새로 얻은 키를 최종 HEAD 가 그대로 내는지 확인합니다."""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(".orca/evidence")
head = {}
for line in (HERE / "gssync_head.jsonl").read_text(encoding="utf-8").splitlines():
    if line.strip():
        row = json.loads(line)
        head[row["notice"]] = row["rule_key"]
base = {}
for line in (HERE / "gssync_base.jsonl").read_text(encoding="utf-8").splitlines():
    if line.strip():
        row = json.loads(line)
        base[row["notice"]] = row["rule_key"]

print("GN keys in base", sum(1 for k in base.values() if k and "_GN_" in k))
print("GN keys in head", sum(1 for k in head.values() if k and "_GN_" in k))
print("HOUSEHOLD base", sum(1 for k in base.values() if k and "HOUSEHOLD" in k))
print("HOUSEHOLD head", sum(1 for k in head.values() if k and "HOUSEHOLD" in k))

missing = []
for name in ("gensvc_changed.tsv", "noannex_changed.tsv"):
    lines = (HERE / name).read_text(encoding="utf-8").splitlines()
    header = lines[0].split("\t")
    ni, ki = header.index("notice"), header.index("head_rule_key")
    for line in lines[1:]:
        if not line.strip():
            continue
        parts = line.split("\t")
        notice, want = parts[ni], parts[ki]
        if not want:
            continue
        if head.get(notice) != want:
            missing.append((name, notice, want, head.get(notice)))
print("branch-gained keys not kept:", len(missing))
for row in missing[:15]:
    print(" ", row)

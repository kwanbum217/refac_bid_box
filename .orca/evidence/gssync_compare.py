"""두 코드 트리(기준 c0210507, 최종 HEAD)의 원문 캐시 전량 판정을 비교합니다."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

HERE = Path(".orca/evidence")


def load(name: str) -> dict[str, dict]:
    rows = {}
    for line in (HERE / name).read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            rows[row["notice"]] = row
    return rows


def main() -> int:
    base = load("gssync_base.jsonl")
    head = load("gssync_head.jsonl")
    lost = [
        (n, base[n]["rule_key"]) for n in base if base[n]["rule_key"] and not head[n]["rule_key"]
    ]
    replaced = [
        (n, base[n]["rule_key"], head[n]["rule_key"])
        for n in base
        if base[n]["rule_key"]
        and head[n]["rule_key"]
        and base[n]["rule_key"] != head[n]["rule_key"]
    ]
    new = [
        (n, head[n]["rule_key"]) for n in base if head[n]["rule_key"] and not base[n]["rule_key"]
    ]
    print("base keys", sum(1 for r in base.values() if r["rule_key"]))
    print("head keys", sum(1 for r in head.values() if r["rule_key"]))
    print("lost", len(lost), "replaced", len(replaced), "new", len(new))
    for row in lost[:10]:
        print("LOST", row)
    for row in replaced[:10]:
        print("REPLACED", row)
    print("new by key:")
    for key, count in Counter(key for _n, key in new).most_common():
        print(" ", count, key)
    lines = ["notice\tnotice_date\tbase_rule_key\thead_rule_key\tchange_type"]
    for notice, _key in lost:
        lines.append(
            "\t".join(
                [notice, base[notice]["date"] or "", base[notice]["rule_key"] or "", "", "lost"]
            )
        )
    for notice, before, after in replaced:
        lines.append("\t".join([notice, base[notice]["date"] or "", before, after, "replaced"]))
    for notice, key in new:
        lines.append("\t".join([notice, head[notice]["date"] or "", "", key, "new"]))
    (HERE / "gssync_changed.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("wrote", len(lines) - 1, "rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

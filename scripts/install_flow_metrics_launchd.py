"""주간 flow-metrics LaunchAgent를 출력하거나 설치합니다."""

from __future__ import annotations

import argparse
import plistlib
import shutil
import sys
from pathlib import Path

TEMPLATE = Path("ops/launchd/com.refacbidbox.flow-metrics.plist")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="주간 지표 LaunchAgent 설치")
    parser.add_argument("--install", action="store_true", help="LaunchAgents에 실제 설치")
    parser.add_argument("--template", type=Path, default=TEMPLATE)
    parser.add_argument(
        "--destination",
        type=Path,
        default=Path.home() / "Library/LaunchAgents/com.refacbidbox.flow-metrics.plist",
    )
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    try:
        data = plistlib.loads(args.template.read_bytes())
    except (OSError, plistlib.InvalidFileException) as exc:
        print(f"plist 템플릿 읽기 실패: {exc}", file=sys.stderr)
        return 2
    data["WorkingDirectory"] = str(args.repo.resolve())
    arguments = data.get("ProgramArguments", [])
    if arguments and arguments[0] == "__UV__":
        uv = shutil.which("uv")
        if not uv:
            print("uv 실행 파일을 찾지 못했습니다.", file=sys.stderr)
            return 2
        arguments[0] = uv
    if args.install:
        args.destination.parent.mkdir(parents=True, exist_ok=True)
        args.destination.write_bytes(plistlib.dumps(data, sort_keys=False))
        print(f"설치했습니다: {args.destination}")
    else:
        print(plistlib.dumps(data, sort_keys=False).decode("utf-8"), end="")
        print("기본 모드는 출력만 합니다. 실제 설치에는 --install을 지정하세요.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

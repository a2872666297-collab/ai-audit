#!/usr/bin/env python3
"""把下载目录里的文件按扩展名归档；默认只预览，--apply 才移动。"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

CATEGORY_BY_SUFFIX = {
    ".pdf": "PDFs",
    ".txt": "Documents",
    ".md": "Documents",
    ".jpg": "Images",
    ".jpeg": "Images",
    ".png": "Images",
    ".zip": "Archives",
    ".xlsx": "Spreadsheets",
}


def category_for(path: Path) -> str:
    return CATEGORY_BY_SUFFIX.get(path.suffix.lower(), "Other")


def build_plan(directory: Path) -> tuple[list[tuple[Path, Path]], list[str]]:
    """返回 (将要移动的源→目标, 需跳过的冲突说明)；只读，不创建目录。"""
    moves: list[tuple[Path, Path]] = []
    skipped: list[str] = []
    for item in sorted(directory.iterdir()):
        if not item.is_file() or item.name.startswith("."):
            continue
        destination = directory / category_for(item) / item.name
        if destination.exists():
            skipped.append(f"{item.name}（{destination.parent.name}/ 已有同名文件，不覆盖）")
        else:
            moves.append((item, destination))
    return moves, skipped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按扩展名整理下载目录（默认仅预览）")
    parser.add_argument("directory", nargs="?", type=Path,
                        default=Path.home() / "Downloads", help="要整理的目录")
    parser.add_argument("--apply", action="store_true", help="真正移动文件；不加只预览")
    args = parser.parse_args(argv)
    directory = args.directory.expanduser()
    if not directory.is_dir():
        print(f"目录不存在: {directory}", file=sys.stderr)
        return 2

    moves, skipped = build_plan(directory)
    for source, destination in moves:
        print(f"{source.name} -> {destination.parent.name}/")
    for message in skipped:
        print(f"跳过: {message}")
    if not args.apply:
        print("仅预览，未移动任何文件。确认后加 --apply。")
        return 0

    moved = 0
    for source, destination in moves:
        if destination.exists():
            print(f"跳过: {source.name}（执行前出现同名目标）")
            continue
        destination.parent.mkdir(exist_ok=True)
        shutil.move(str(source), str(destination))
        moved += 1
    print(f"已整理 {moved} 个文件；预览时跳过冲突 {len(skipped)} 个。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

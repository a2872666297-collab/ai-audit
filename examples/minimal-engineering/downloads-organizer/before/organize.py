"""下载目录整理脚本（改造前示例）。

它确实能完成整理，但默认直接移动文件：没有预览、没有冲突处理、没有测试，
目录也写死在本机 Downloads。只作反面样板，请勿在真实目录运行。
"""
from pathlib import Path
import shutil

DOWNLOAD_DIR = Path.home() / "Downloads"
FOLDERS = {
    ".pdf": "PDFs",
    ".txt": "Documents",
    ".md": "Documents",
    ".jpg": "Images",
    ".jpeg": "Images",
    ".png": "Images",
    ".zip": "Archives",
}


def organize() -> None:
    for item in DOWNLOAD_DIR.iterdir():
        if item.is_file():
            folder = FOLDERS.get(item.suffix.lower(), "Other")
            target = DOWNLOAD_DIR / folder
            target.mkdir(exist_ok=True)
            # 同名目标的后果依赖平台/文件系统：可能被覆盖，也可能直接报错。
            shutil.move(str(item), str(target / item.name))


if __name__ == "__main__":
    organize()

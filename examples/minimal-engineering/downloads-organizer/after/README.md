# downloads organizer

把下载目录里散落的小文件按扩展名归档。**默认只预览；加 `--apply` 才移动。**

```bash
python organize_downloads.py "/path/to/Downloads"           # 先看计划，不改文件
python organize_downloads.py "/path/to/Downloads" --apply   # 确认后执行
python -m unittest discover -s tests -v                     # 运行测试
```

不覆盖同名目标、跳过以 `.` 开头的隐藏文件；只用 Python 标准库，无需安装依赖。

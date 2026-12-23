#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""auditkit integrate：把 SKILL.md 安装到共享技能桥（一处安装多 harness 可见）、安装终端快捷命令、生成 MCP 配置片段。"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path

from .core import AuditError, home_dir, now_iso, write_json
from .bridge_common import AI_AUDIT_HOME, pick_python_interpreter

SHIM_MARKER = "ai-audit-bridge shim"
KNOWN_HARNESS_SKILL_DIRS = {
    "claude-code": ".claude/skills",
    "codex": ".codex/skills",
    "kimi-code": ".kimi-code/skills",
    "workbuddy": ".workbuddy/skills",
    "minimax": ".minimax/skills",
    "zcode": ".zcode/skills",
    "deepseek-harness": ".dsh/skills",
}


def render_skill_text(skills_dir: Path | None = None, python_bin: str | None = None) -> str:
    tpl_path = AI_AUDIT_HOME / "skills" / "ai-audit" / "SKILL.md"
    if not tpl_path.is_file():
        raise AuditError(f"仓库内缺少 Skill 模板: {tpl_path}")
    tpl = tpl_path.read_text(encoding="utf-8")
    py = (python_bin or pick_python_interpreter()).replace("\\", "/")
    bridge_py = (AI_AUDIT_HOME / "tools" / "ai_bridge.py").as_posix()
    auditkit_py = (AI_AUDIT_HOME / "tools" / "auditkit.py").as_posix()
    return (tpl.replace("{{AI_AUDIT_HOME}}", AI_AUDIT_HOME.as_posix())
               .replace("{{PYTHON_BIN}}", py)
               .replace("{{BRIDGE_PY}}", bridge_py)
               .replace("{{AUDITKIT_PY}}", auditkit_py)
               .replace("{{SHARED_SKILLS_DIR}}", (skills_dir or Path.home() / ".agents" / "skills").as_posix()))


def _visible_harnesses(skills_dir: Path) -> list[str]:
    out = []
    for name, rel in KNOWN_HARNESS_SKILL_DIRS.items():
        p = Path.home() / rel
        try:
            if p.is_dir() and (p / "ai-audit" / "SKILL.md").is_file():
                out.append(name)
        except OSError:
            continue
    return sorted(out)


def _write_with_backup(path: Path, content: str, marker: str | None, newline: str = "\n", executable: bool = False) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    existed = path.exists()
    backed_up = None
    if existed:
        old = path.read_text(encoding="utf-8", errors="replace")
        if old.replace("\r\n", "\n") == content.replace("\r\n", "\n"):
            return {"path": str(path), "written": False, "reason": "内容已一致（幂等跳过）"}
        if marker and marker not in old:
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            bkp = path.with_name(path.name + f".bak-{ts}")
            shutil.copy2(path, bkp)
            backed_up = str(bkp)
    norm = content.replace("\n", newline)
    path.write_text(norm, encoding="utf-8", newline="")
    if executable:
        try:
            os.chmod(path, 0o755)
        except OSError:
            pass
    return {"path": str(path), "written": True, "backup": backed_up}


def _shim_paths(shim_dir: Path) -> tuple[Path, Path]:
    return shim_dir / "ai-audit", shim_dir / "ai-audit.cmd"


def install_all(skills_dir: Path | None = None, shim_dir: Path | None = None, python_bin: str | None = None) -> dict:
    skills_dir = (skills_dir or Path.home() / ".agents" / "skills").resolve()
    shim_dir = (shim_dir or Path.home() / ".local" / "bin").resolve()
    py = pick_python_interpreter(python_bin)

    skill_target = skills_dir / "ai-audit" / "SKILL.md"
    skill_text = render_skill_text(skills_dir, py)
    sk_res = _write_with_backup(skill_target, skill_text, marker="name: ai-audit")

    py_posix = py.replace("\\", "/")
    bridge_posix = (AI_AUDIT_HOME / "tools" / "ai_bridge.py").as_posix()
    sh_content = f"#!/usr/bin/env bash\n# {SHIM_MARKER}\nexec \"{py_posix}\" \"{bridge_posix}\" \"$@\"\n"
    sh_path, cmd_path = _shim_paths(shim_dir)
    sh_res = _write_with_backup(sh_path, sh_content, marker=SHIM_MARKER, newline="\n", executable=True)
    cmd_content = f"@echo off\nREM {SHIM_MARKER}\n\"{py}\" \"{AI_AUDIT_HOME / 'tools' / 'ai_bridge.py'}\" %*\n"
    cmd_res = _write_with_backup(cmd_path, cmd_content, marker=SHIM_MARKER, newline="\r\n", executable=False)

    on_path = any(os.path.normcase(str(Path(p).resolve())) == os.path.normcase(str(shim_dir))
                  for p in os.environ.get("PATH", "").split(os.pathsep) if p)
    return {
        "ok": True, "skills_dir": str(skills_dir), "shim_dir": str(shim_dir),
        "python_interpreter": py, "skill": sk_res, "shims": [sh_res, cmd_res],
        "shim_dir_on_path": on_path,
        "visible_in_harnesses": _visible_harnesses(skills_dir),
        "note": "共享技能目录下的改动会被所有指向该目录的 harness 立即看到；终端快捷命令 ai-audit 在任何 cwd 都写档案到 ai-audit 仓库",
    }


def uninstall_all(skills_dir: Path | None = None, shim_dir: Path | None = None) -> dict:
    skills_dir = (skills_dir or Path.home() / ".agents" / "skills").resolve()
    shim_dir = (shim_dir or Path.home() / ".local" / "bin").resolve()
    removed, kept = [], []

    skill_target = skills_dir / "ai-audit" / "SKILL.md"
    if skill_target.is_file():
        skill_target.unlink()
        removed.append(str(skill_target))
        parent = skill_target.parent
        try:
            parent.rmdir()  # 仅当目录为空时删除，保留任何非本工具文件
        except OSError:
            pass
    for sh in _shim_paths(shim_dir):
        if sh.is_file():
            txt = sh.read_text(encoding="utf-8", errors="replace")
            if SHIM_MARKER in txt:
                sh.unlink()
                removed.append(str(sh))
            else:
                kept.append(f"{sh}（非本工具生成的脚本，保留不动）")
    return {"ok": True, "removed": removed, "kept": kept}


def status_all(skills_dir: Path | None = None, shim_dir: Path | None = None) -> dict:
    skills_dir = (skills_dir or Path.home() / ".agents" / "skills").resolve()
    shim_dir = (shim_dir or Path.home() / ".local" / "bin").resolve()
    sk = skills_dir / "ai-audit" / "SKILL.md"
    sh, cmd = _shim_paths(shim_dir)
    on_path = any(os.path.normcase(str(Path(p).resolve())) == os.path.normcase(str(shim_dir))
                  for p in os.environ.get("PATH", "").split(os.pathsep) if p)
    up_to_date = sk.is_file() and sk.read_text(encoding="utf-8") == render_skill_text(skills_dir, pick_python_interpreter())
    return {
        "installed_skill": sk.is_file(), "skill_path": str(sk), "skill_up_to_date_with_template": up_to_date,
        "posix_shim_exists": sh.is_file(), "cmd_shim_exists": cmd.is_file(),
        "shim_dir": str(shim_dir), "shim_dir_on_path": on_path,
        "visible_in_harnesses": _visible_harnesses(skills_dir),
        "shared_skills_resolves_to": str(skills_dir),
    }


def mcp_config_snippet(client: str = "generic", python_bin: str | None = None) -> dict:
    py = pick_python_interpreter(python_bin)
    server_py = (AI_AUDIT_HOME / "tools" / "mcp_server.py").as_posix()
    entry = {"command": py, "args": [server_py, "--home", AI_AUDIT_HOME.as_posix()]}
    client = (client or "generic").lower()
    if client == "codex":
        args_toml = ", ".join(json.dumps(a) for a in entry["args"])
        text = f"[mcp_servers.ai-audit]\ncommand = {json.dumps(py)}\nargs = [{args_toml}]\n"
        return {"format": "toml", "client": "codex", "snippet": text, "config_path_hint": "~/.codex/config.toml（追加后重启 Codex 生效；本命令不会自动修改该文件）"}
    standard = {"mcpServers": {"ai-audit": entry}}
    notes = {
        "workbuddy": "合并进 ~/.workbuddy/mcp.json 的 mcpServers 后，还需在连接器管理页右上角自定义连接器入口对 ai-audit 点「信任」才会激活（工具不会自动激活）",
        "claude": "可存为项目根目录 .mcp.json 或用 claude mcp add 命令添加；重启会话后生效",
        "kimi": "合并到对应 harness 的 mcpServers 配置后重启会话",
        "generic": "标准 MCP stdio 配置片段（command 为绝对路径 python，args 为服务器脚本绝对路径）",
    }
    return {"format": "json", "client": client, "config": standard, "note": notes.get(client, notes["generic"]), "auto_written": False}


def cmd_integrate(args) -> int:
    mode = args.integrate_action
    skills_dir = Path(args.skills_dir).resolve() if args.skills_dir else None
    shim_dir = Path(args.shim_dir).resolve() if args.shim_dir else None
    if mode == "install":
        res = install_all(skills_dir, shim_dir, args.python)
        write_json(home_dir(args) / "audits" / "bridge-install.json", {**res, "installed_at": now_iso()})
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if mode == "uninstall":
        print(json.dumps(uninstall_all(skills_dir, shim_dir), ensure_ascii=False, indent=2))
        return 0
    if mode == "status":
        print(json.dumps(status_all(skills_dir, shim_dir), ensure_ascii=False, indent=2))
        return 0
    if mode == "print-mcp-config":
        print(json.dumps(mcp_config_snippet(args.client or "generic", args.python), ensure_ascii=False, indent=2))
        return 0
    raise AuditError(f"未知 integrate 动作: {mode}")

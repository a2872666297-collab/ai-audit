#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""审计模块：扫描、画像、清单、依赖图、影响分析、确定性检查、抽样、基线与账本。"""

from __future__ import annotations

import ast
import hashlib
import json
import posixpath
import random
import re
import sys
import uuid

from datetime import datetime
from pathlib import Path
from .core import (
    AuditError, CODE_EXTS, CONTENT_OUTPUT_EXTS, IGNORE_FILE_NAMES, MANIFEST_NAMES, OUTPUT_DIR_NAMES,
    TEXT_EXTS, _norm_rel_path, _target_for_slug, audit_dir, count_lines, find_secret_matches, home_dir,
    is_secret_like_name, is_test_path, iter_files, load_json, now_iso, parse_dependencies, read_text,
    redact_text, resolve_target, sha256_file, slug_ok_or_raise, walk_and_hash, write_json,
)
from .agentguard import summarize_coding_agent_surface

def cmd_scan(args) -> int:
    target = resolve_target(args.target)
    files_info, digest, total_bytes = walk_and_hash(target)

    rels = sorted(files_info.keys())
    coding_agent_surface = summarize_coding_agent_surface(rels)
    by_ext: dict[str, dict] = {}
    top_dirs: dict[str, int] = {}
    manifests, entries, tests, docs, ci, dockerfiles, secret_like = [], [], [], [], [], [], []
    lines_total = 0

    entry_names = {
        "main.py", "app.py", "run.py", "cli.py", "index.js", "index.ts", "server.js",
        "app.js", "app.ts", "main.ts", "app.tsx", "Main.java", "main.go", "main.rs",
    }

    for rel in rels:
        info = files_info[rel]
        ext = Path(rel).suffix.lower() or "(none)"
        b = by_ext.setdefault(ext, {"count": 0, "bytes": 0})
        b["count"] += 1
        b["bytes"] += info["size"]

        top = rel.split("/", 1)[0] if "/" in rel else "."
        top_dirs[top] = top_dirs.get(top, 0) + 1

        name = Path(rel).name
        low = name.lower()
        depth = rel.count("/")

        if ext in TEXT_EXTS and info["size"] <= 1_000_000:
            lines_total += count_lines(read_text(target / rel))

        if low in MANIFEST_NAMES or low.endswith(".csproj"):
            if len(manifests) < 30:
                manifests.append(rel)
        is_entry = name in entry_names or low in {n.lower() for n in entry_names}
        if not is_entry and ext in {".py", ".js", ".ts", ".mjs", ".cjs"} and info["size"] <= 100_000 and len(entries) < 30:
            head = read_text(target / rel, limit=20000)
            if "__name__ == " in head or "__main__" in head or "app.listen(" in head or "createServer(" in head:
                is_entry = True
        if is_entry and len(entries) < 30:
            entries.append(rel)
        if is_test_path(rel):
            tests.append(rel)
        if low.startswith("readme") or low == "agents.md" or rel.startswith("docs/") and ext == ".md":
            docs.append(rel)
        if rel.startswith(".github/workflows/") or low in {"jenkinsfile", "azure-pipelines.yml", ".gitlab-ci.yml"} or rel.startswith(".circleci/"):
            ci.append(rel)
        if low.startswith("dockerfile") or low.startswith("docker-compose"):
            dockerfiles.append(rel)
        if is_secret_like_name(name):
            secret_like.append(rel)

    content_like_outputs = []
    for rel in rels:
        top = rel.split("/", 1)[0] if "/" in rel else ""
        if top and top.lower() in OUTPUT_DIR_NAMES and Path(rel).suffix.lower() in CONTENT_OUTPUT_EXTS:
            content_like_outputs.append(rel)

    summary = {
        "slug": args.slug,
        "target": str(target),
        "scanned_at": now_iso(),
        "digest": digest,
        "files_total": len(rels),
        "total_bytes": total_bytes,
        "lines_total": lines_total,
        "by_ext": dict(sorted(by_ext.items(), key=lambda kv: (-kv[1]["count"], kv[0]))[:30]),
        "top_dirs": top_dirs,
        "manifests": manifests,
        "entries": entries,
        "tests": {"count": len(tests), "files": tests[:150]},
        "docs": {"count": len(docs), "files": docs[:60]},
        "ci": ci[:30],
        "dockerfiles": dockerfiles[:15],
        "output_dirs": sorted({r.split("/", 1)[0] for r in content_like_outputs if "/" in r}),
        "content_like_outputs": {"count": len(content_like_outputs), "files": content_like_outputs[:50]},
        "secret_like_files": secret_like[:50],
        "coding_agent_surface": coding_agent_surface,
        "test_file_count": len(tests),
        "files": files_info,
    }

    if getattr(args, "digest_only", False):
        print(json.dumps({"target": str(target), "files_total": len(rels), "digest": digest}, ensure_ascii=False, indent=2))
        return 0

    if not getattr(args, "slug", None):
        raise AuditError("scan 需要 --slug（或使用 --digest-only）")
    slug_ok_or_raise(args.slug)
    out_dir = audit_dir(home_dir(args), args.slug)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "scan.json", summary)

    printed = {k: v for k, v in summary.items() if k != "files"}
    print(json.dumps(printed, ensure_ascii=False, indent=2))
    return 0


def cmd_hash(args) -> int:
    target = resolve_target(args.target)
    files_info, digest, _ = walk_and_hash(target)
    print(json.dumps({"target": str(target), "files_total": len(files_info), "digest": digest}, ensure_ascii=False, indent=2))
    return 0


LLM_DEP = ["openai", "anthropic", "google-generativeai", "google-genai", "genai", "dashscope",
           "zhipuai", "qianfan", "ollama", "litellm", "mistralai", "cohere", "deepseek", "volcengine",
           "langchain-openai", "langchain_community", "langchain", "openai-agents", "@anthropic-ai/sdk", "openai"]


AGENT_DEP = ["langgraph", "langchain", "crewai", "autogen", "pyautogen", "openai-agents", "semantic-kernel",
             "llama-index", "llama_index", "pydantic-ai", "agno", "smolagents", "dify", "swarm", "langchain-core"]


MULTI_DEP = ["crewai", "autogen", "pyautogen", "swarm", "langgraph-supervisor", "langgraph-swarm"]


RAG_DEP = ["chromadb", "faiss", "faiss-cpu", "pinecone", "qdrant", "weaviate", "milvus", "pgvector",
           "sentence-transformers", "llama-index", "llama_index", "langchain-community", "langchaincommunity"]


WEB_DEP = ["flask", "django", "fastapi", "streamlit", "gradio", "uvicorn", "gunicorn", "tornado", "aiohttp",
           "react", "vue", "next", "nuxt", "svelte", "@angular/core", "express", "koa", "fastify",
           "spring-boot-starter-web", "gin-gonic", "rails", "laravel/framework", "actix-web", "axum"]


DB_DEP = ["sqlalchemy", "psycopg2", "psycopg2-binary", "pymysql", "mysqlclient", "pymongo", "redis",
          "prisma", "@prisma/client", "sequelize", "typeorm", "mongoose", "pg", "mysql2", "better-sqlite3",
          "alembic", "drizzle-orm", "peewee", "tortoise-orm", "gorm", "hibernate-core", "mybatis"]


EXT_DEP = ["requests", "httpx", "aiohttp", "urllib3", "axios", "node-fetch", "got", "selenium", "playwright",
           "beautifulsoup4", "bs4", "scrapy", "tweepy", "python-telegram-bot", "lark-oapi", "wechaty"]


BATCH_DEP = ["schedule", "apscheduler", "celery", "rq", "dramatiq", "croniter", "node-cron"]


def _scan_code_signals(target: Path, code_files: list[str], patterns: dict[str, list[re.Pattern]], flags_out: dict):
    """在代码文件中查找模式，记录首个命中（文件:行）。"""
    hits: dict[str, list[str]] = {k: [] for k in patterns}
    for rel in code_files:
        text = read_text(target / rel, limit=400_000)
        if not text:
            continue
        lines = text.splitlines()
        for key, rxs in patterns.items():
            if len(hits[key]) >= 3:
                continue
            for rx in rxs:
                for idx, line in enumerate(lines, 1):
                    if rx.search(line):
                        if len(hits[key]) < 3:
                            hits[key].append(f"{rel}:{idx}")
                        break
    return hits


def cmd_flags(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    scan = load_json(adir / "scan.json")
    target = Path(scan["target"])
    files = scan.get("files", {})
    rels = sorted(files.keys())

    deps = parse_dependencies(target, files)
    dep_names = set(deps.keys())
    dep_text = " ".join(dep_names)

    def dep_has(keywords: list[str]) -> list[str]:
        found = []
        for kw in keywords:
            kw_l = kw.lower()
            if kw_l in dep_names:
                found.append("dep:" + kw)
            elif len(kw_l) > 3 and kw_l in dep_text:
                found.append("dep~:" + kw)
        return found

    code_files = [r for r in rels if Path(r).suffix.lower() in CODE_EXTS and files[r]["size"] <= 400_000]
    # 忽略测试夹具/示例里的注入文本影响：仍读取，但只用于信号统计
    patterns = {
        "llm": [re.compile(p, re.IGNORECASE) for p in [
            r"openai", r"anthropic", r"chat\.completions", r"responses\.create", r"dashscope", r"zhipuai",
            r"genai", r"llm", r"completion\(", r"messages\.create", r"ollama", r"litellm"]],
        "agent": [re.compile(p) for p in [
            r"tool_calls", r"function_call", r"create_react_agent", r"AgentExecutor", r"@tool\b",
            r"class\s+\w*Agent\b", r"def\s+\w*agent\b", r"tools\s*=", r"bind_tools", r"ToolNode"]],
        "multi_agent": [re.compile(p, re.IGNORECASE) for p in [
            r"multi[-_ ]?agent", r"handoff", r"Crew\(", r"AgentRole", r"supervisor", r"GroupChat"]],
        "rag": [re.compile(p, re.IGNORECASE) for p in [
            r"chromadb", r"faiss", r"pinecone", r"qdrant", r"weaviate", r"milvus", r"vectorstore",
            r"vector_store", r"embedding", r"retriev"]],
        "web": [re.compile(p) for p in [
            r"from\s+flask", r"import\s+flask", r"Flask\(", r"FastAPI\(", r"from\s+fastapi", r"django",
            r"streamlit", r"gradio", r"express\(", r"createServer", r"@app\.(route|get|post)", r"app\s*=\s*FastAPI"]],
        "db": [re.compile(p, re.IGNORECASE) for p in [
            r"sqlite3\.connect", r"sqlalchemy", r"psycopg2", r"pymysql", r"pymongo", r"mongoose\.",
            r"prisma", r"create_engine", r"sqlite:///", r"jdbc:", r"redis", r"postgres"]],
        "external_api": [re.compile(p) for p in [
            r"requests\.(get|post|put|delete|request|Session)", r"httpx\.", r"axios\.", r"\bfetch\(",
            r"urllib\.request", r"aiohttp", r"playwright", r"selenium", r"BeautifulSoup"]],
        "publish": [re.compile(p, re.IGNORECASE) for p in [
            r"自动发布", r"发布文章", r"群发", r"publish_post", r"auto_publish", r"post_to", r"上传到平台", r"定时发布"]],
        "content": [re.compile(p) for p in [
            r"小红书", r"公众号", r"短视频", r"文案", r"选题", r"视频脚本", r"文章生成", r"改写"]],
        "ecommerce": [re.compile(p, re.IGNORECASE) for p in [
            r"亚马逊", r"选品", r"1688", r"\basin\b", r"listing", r"供应链", r"利润", r"profit", r"margin", r"成本价"]],
        "financial": [re.compile(p, re.IGNORECASE) for p in [
            r"profit", r"margin", r"利润", r"成本", r"售价", r"cost_price", r"profit_rate"]],
        "untrusted": [re.compile(p, re.IGNORECASE) for p in [
            r"BeautifulSoup", r"scrapy", r"爬取", r"抓取", r"scrape", r"crawl", r"upload", r"用户输入", r"input\("]],
    }
    hits = _scan_code_signals(target, code_files, patterns, {})

    output_files = scan.get("content_like_outputs", {}).get("files", [])
    output_dirs = scan.get("output_dirs", [])
    filenames = " ".join(Path(r).name.lower() for r in rels)

    def evidence(key: str) -> list[str]:
        ev = dep_has({"llm": LLM_DEP, "agent": AGENT_DEP, "multi_agent": MULTI_DEP, "rag": RAG_DEP,
                      "web": WEB_DEP, "db": DB_DEP, "external_api": EXT_DEP, "batch": BATCH_DEP}.get(key, []))
        ev = ev + hits.get(key, [])
        return ev

    ev_llm = evidence("llm")
    ev_agent = evidence("agent")
    ev_multi = evidence("multi_agent")
    ev_rag = evidence("rag")
    ev_web = evidence("web")
    ev_db = evidence("db")
    ev_ext = evidence("external_api")
    ev_batch = evidence("batch") + [f"dir:{x}" for x in output_dirs[:3]]

    batch_name_hit = bool(re.search(r"(^|[/_\-. ])(run_|batch|pipeline|crawl|scrape|generate|export|main\.py|run\.py)", filenames))
    has_llm = bool(ev_llm)
    has_agent = bool(ev_agent)
    has_multi = bool(ev_multi)
    has_rag = bool(ev_rag)
    has_web = bool(ev_web)
    has_db = bool(ev_db)
    has_external_api = bool(ev_ext) or has_web
    has_batch_outputs = bool(output_dirs) or bool(hits.get("batch", [])) or batch_name_hit or bool(dep_has(BATCH_DEP))
    has_generated_content = bool(output_files) or bool(hits["content"])
    has_financial_calc = bool(hits["financial"]) and (has_external_api or has_batch_outputs or bool(hits["ecommerce"]))
    has_untrusted_input = has_external_api or bool(hits["untrusted"])

    if (has_generated_content and (has_web or hits["publish"])) or has_financial_calc or hits["publish"]:
        risk = "high"
    elif has_llm or has_agent or has_rag or has_external_api:
        risk = "medium"
    else:
        risk = "low"

    # 主类型打分
    type_scores = {
        "content-automation": (3 if has_generated_content and has_llm else 0) + (2 if hits["content"] else 0) + (1 if has_generated_content else 0),
        "agent": (3 if has_agent else 0) + (2 if has_multi else 0) + (1 if has_llm else 0),
        "rag-knowledge": (3 if has_rag else 0) + (1 if has_llm else 0),
        "ecommerce-analysis": (3 if has_financial_calc else 0) + (2 if hits["ecommerce"] else 0) + (1 if has_external_api else 0),
        "workflow-automation": (2 if has_batch_outputs and has_external_api else 0) + (1 if hits.get("batch", []) else 0) + (1 if has_llm else 0),
        "web-service": (3 if has_web else 0) + (1 if has_db else 0),
        "general-software": (1 if (scan.get("manifests") or scan.get("tests", {}).get("count")) else 0) + (2 if not (has_llm or has_agent or has_rag or has_web) else 0),
    }
    order = ["content-automation", "agent", "rag-knowledge", "ecommerce-analysis", "workflow-automation", "web-service", "general-software"]
    best = max(order, key=lambda k: (type_scores[k], -order.index(k)))
    sorted_scores = sorted(type_scores.values(), reverse=True)
    gap = sorted_scores[0] - (sorted_scores[1] if len(sorted_scores) > 1 else 0)
    if type_scores[best] >= 3 and gap >= 1:
        conf = "high"
    elif type_scores[best] >= 2:
        conf = "medium"
    else:
        conf = "low"
        best = best if type_scores[best] > 0 else "general-software"

    if has_generated_content and (has_llm or hits["content"]):
        template = "T-CONTENT"
    elif has_financial_calc or (hits["ecommerce"] and (has_external_api or has_batch_outputs)):
        template = "T-SELECT"
    elif has_rag or (has_llm and not has_agent and not has_generated_content):
        template = "T-DATA"
    elif best in {"web-service", "general-software"}:
        template = "T-SOFT"
    else:
        template = "T-GENERIC"

    flags = {
        "has_llm": {"value": has_llm, "evidence": ev_llm[:5]},
        "has_agent": {"value": has_agent, "evidence": ev_agent[:5]},
        "has_multi_agent": {"value": has_multi, "evidence": ev_multi[:5]},
        "has_rag": {"value": has_rag, "evidence": ev_rag[:5]},
        "has_web": {"value": has_web, "evidence": ev_web[:5]},
        "has_db": {"value": has_db, "evidence": ev_db[:5]},
        "has_external_api": {"value": has_external_api, "evidence": ev_ext[:5]},
        "has_batch_outputs": {"value": has_batch_outputs, "evidence": ev_batch[:5] + (["filename-pattern"] if batch_name_hit else [])[:1]},
        "has_generated_content": {"value": has_generated_content, "evidence": output_files[:3] + hits["content"][:2]},
        "has_financial_calc": {"value": has_financial_calc, "evidence": hits["financial"][:3] + [f"code:{x}" for x in hits["ecommerce"][:2]]},
        "has_untrusted_input": {"value": has_untrusted_input, "evidence": (ev_ext[:2] + hits["untrusted"][:3])},
    }

    preset = "high_risk" if risk == "high" else ("light_tool" if risk == "low" and best == "general-software" and not (has_llm or has_agent or has_rag) else "default")

    profile_path = adir / "profile.json"
    profile = load_json(profile_path) if profile_path.exists() else {}
    profile.update({
        "slug": slug,
        "target": str(target),
        "type": best,
        "type_confidence": conf,
        "type_scores": type_scores,
        "flags": flags,
        "risk_level": risk,
        "suggested_template": template,
        "suggested_preset": preset,
        "hints_source": "rules",
        "updated_at": now_iso(),
    })
    profile.setdefault("business_goal", "")
    profile.setdefault("deliverables", [])
    profile.setdefault("open_questions", [])
    profile.setdefault("architecture", {})
    profile.setdefault("confirmed_type", "")
    profile.setdefault("created_at", now_iso())
    write_json(profile_path, profile)

    active = [k for k, v in flags.items() if v["value"]]
    print(json.dumps({
        "slug": slug, "type": best, "type_confidence": conf, "type_scores": type_scores,
        "active_flags": active, "risk_level": risk, "suggested_template": template,
        "suggested_preset": preset, "profile": str(profile_path),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_checklist(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    profile = load_json(adir / "profile.json")
    rubric = load_json(home / "rubric" / "rubric.v1.json")
    acceptance = load_json(home / "rubric" / "acceptance.v1.json")
    scoring_path = adir / "scoring.json"
    if scoring_path.exists() and not args.force:
        raise AuditError("scoring.json 已存在；如需重建请加 --force（会覆盖已填写内容）")

    flags = profile.get("flags", {})
    active = {k for k, v in flags.items() if (v.get("value") if isinstance(v, dict) else v)}

    dims = {}
    total_items = 0
    for dim in rubric["dimensions"]:
        items = []
        for it in dim["items"]:
            trig = it.get("trigger") or []
            if trig and not any(t in active for t in trig):
                continue
            items.append({"id": it["id"], "title": it["title"], "weight": it["weight"],
                          "state": "not_checked", "level": None, "evidence": []})
            total_items += 1
        dims[dim["id"]] = {"name": dim["name"], "weight": dim["weight"], "items": items}

    frozen = None
    acc_path = adir / "acceptance.json"
    if acc_path.exists():
        frozen = load_json(acc_path)
    if frozen and frozen.get("criteria"):
        template_id = frozen.get("template")
        template_name = frozen.get("template_name", "")
        criteria = [{"id": c["id"], "name": c["name"], "weight": c["weight"],
                     "state": "not_checked", "level": None, "evidence": []} for c in frozen["criteria"]]
    else:
        template_id = profile.get("suggested_template") or "T-GENERIC"
        template = next((t for t in acceptance["templates"] if t["id"] == template_id), acceptance["templates"][-1])
        template_id = template["id"]
        template_name = template["name"]
        criteria = [{"id": c["id"], "name": c["name"], "weight": c["weight"],
                     "state": "not_checked", "level": None, "evidence": []} for c in template["criteria"]]

    scoring = {
        "project": {"slug": slug, "name": profile.get("business_goal") or slug,
                    "type": profile.get("type", ""), "composite_preset": profile.get("suggested_preset", "default")},
        "rubric_version": rubric["version"],
        "dimensions": dims,
        "output": {"template": template_id, "template_name": template_name,
                   "sample_coverage": None, "criteria": criteria,
                   "acceptance_hash": frozen.get("frozen_hash") if frozen else None},
        "proportionality": {
            "review": {"overengineering_checked": False, "underengineering_checked": False,
                       "five_questions_completed": False, "evidence": [], "scope": ""},
            "oe": [], "ug": [],
        },
    }
    write_json(scoring_path, scoring)
    print(json.dumps({
        "slug": slug, "scoring": str(scoring_path), "dimensions": len(dims),
        "items": total_items, "output_template": template_id, "template_name": template_name, "criteria": len(criteria),
        "active_flags": sorted(active),
    }, ensure_ascii=False, indent=2))
    return 0


PY_SUFFIXES = (".py",)


JS_SUFFIXES = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")


JS_IMPORT_RES = [
    re.compile(r"""from\s+['"](\.{1,2}/[^'"]+)['"]"""),
    re.compile(r"""import\s*\(\s*['"](\.{1,2}/[^'"]+)['"]"""),
    re.compile(r"""require\s*\(\s*['"](\.{1,2}/[^'"]+)['"]"""),
]


def _resolve_js(spec: str, current: str, rel_set: set) -> str | None:
    base = posixpath.normpath(posixpath.join(posixpath.dirname(current), spec))
    candidates = [base]
    candidates += [base + ext for ext in (".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".json")]
    candidates += [base + "/index" + ext for ext in (".js", ".ts", ".tsx", ".jsx")]
    for c in candidates:
        if c in rel_set:
            return c
    return None


def build_import_graph(target: Path, rels: list[str]):
    rel_set = set(rels)
    edges: set[tuple[str, str, str]] = set()
    py_files = [r for r in rels if r.lower().endswith(PY_SUFFIXES)]
    js_files = [r for r in rels if Path(r).suffix.lower() in JS_SUFFIXES]

    module_map: dict[str, list[str]] = {}
    for rel in py_files:
        mod = rel[:-3].replace("/", ".")
        if mod.endswith(".__init__"):
            mod = mod[: -len(".__init__")]
        module_map.setdefault(mod, []).append(rel)

    for rel in py_files:
        text = read_text(target / rel, limit=600_000)
        if not text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        cur_dir_parts = rel.split("/")[:-1]

        def resolve(mod_name: str, level: int) -> list[str]:
            out = []
            if level and level > 0:
                base = cur_dir_parts[: len(cur_dir_parts) - (level - 1)] if level > 1 else cur_dir_parts
                if level - 1 > len(cur_dir_parts):
                    return out
                full = ".".join([p for p in base if p] + ([mod_name] if mod_name else []))
                if full in module_map:
                    out.extend(module_map[full])
            else:
                if mod_name in module_map:
                    out.extend(module_map[mod_name])
                parts = mod_name.split(".")
                for i in range(len(parts) - 1, 0, -1):
                    prefix = ".".join(parts[:i])
                    if prefix in module_map:
                        out.extend(module_map[prefix])
            return out

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for t in resolve(alias.name, 0):
                        if t != rel:
                            edges.add((rel, t, "import"))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                resolved = resolve(mod, node.level or 0)
                for t in resolved:
                    if t != rel:
                        edges.add((rel, t, "import"))
                for alias in node.names:
                    sub = (mod + "." + alias.name) if mod else alias.name
                    for t in resolve(sub, node.level or 0):
                        if t != rel:
                            edges.add((rel, t, "import"))

    for rel in js_files:
        text = read_text(target / rel, limit=600_000)
        if not text:
            continue
        for rx in JS_IMPORT_RES:
            for m in rx.finditer(text):
                t = _resolve_js(m.group(1), rel, rel_set)
                if t and t != rel:
                    edges.add((rel, t, "import"))

    return {"nodes": rels, "edges": [{"from": a, "to": b, "kind": k} for a, b, k in sorted(edges)]}


def cmd_graph(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    scan = load_json(adir / "scan.json")
    target_raw = args.target or scan.get("target")
    target = resolve_target(target_raw)
    scan_target = scan.get("target")
    if scan_target and str(Path(scan_target).resolve()) == str(target):
        rels = sorted(scan.get("files", {}).keys())
    else:
        files_info, _, _ = walk_and_hash(target)
        rels = sorted(files_info.keys())
    code_rels = [r for r in rels if Path(r).suffix.lower() in CODE_EXTS]
    graph = build_import_graph(target, code_rels)
    graph["slug"] = slug
    graph["target"] = str(target)
    graph["created_at"] = now_iso()
    write_json(adir / "graph.json", graph)
    print(json.dumps({"slug": slug, "nodes": len(graph["nodes"]), "edges": len(graph["edges"]),
                      "out": str(adir / "graph.json")}, ensure_ascii=False, indent=2))
    return 0


def cmd_impact(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    graph = load_json(adir / "graph.json")
    changed = [c.strip().replace("\\", "/").lstrip("./") for c in (args.changed or "").split(",") if c.strip()]
    if not changed:
        raise AuditError("--changed 至少提供一个相对路径，多个用逗号分隔")
    reverse: dict[str, set] = {}
    for e in graph.get("edges", []):
        reverse.setdefault(e["to"], set()).add(e["from"])
    affected = set(changed)
    stack = list(changed)
    while stack:
        cur = stack.pop()
        for up in reverse.get(cur, set()):
            if up not in affected:
                affected.add(up)
                stack.append(up)
    affected_sorted = sorted(affected)
    tests = [f for f in affected_sorted if is_test_path(f)]
    result = {
        "slug": slug,
        "changed": sorted(set(changed)),
        "affected": affected_sorted,
        "affected_tests": tests,
        "unaffected_count": max(0, len(graph.get("nodes", [])) - len(affected_sorted)),
        "stale_note": "以上受影响文件相关的既有证据/测试结论应视为过期并重新验证；未受影响文件可复用缓存。",
    }
    write_json(adir / "impact.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _overengineering_candidates(target: Path, file_meta: dict, texts: dict) -> list:
    """确定性过度工程化候选提示：只作为五问检验的线索，绝不直接扣分。"""
    cands = []
    deps = parse_dependencies(target, file_meta)
    corpus = "\n".join(text for rel, text in texts.items() if Path(rel).suffix.lower() in CODE_EXTS).lower()
    skip_deps = {"pytest", "ruff", "mypy", "black", "flake8", "isort", "tox", "nox", "setuptools", "wheel",
                 "build", "twine", "eslint", "prettier", "typescript", "vite", "webpack", "nodemon", "ts-node"}
    aliases = {"beautifulsoup4": ["bs4"], "python-dotenv": ["dotenv"], "pillow": ["pil"], "pyyaml": ["yaml"],
               "scikit-learn": ["sklearn"], "opencv-python": ["cv2"], "python-telegram-bot": ["telegram"],
               "lark-oapi": ["lark_oapi"], "google-generativeai": ["google.generativeai"],
               "langchain-openai": ["langchain_openai"], "langchain-community": ["langchain_community"],
               "@prisma/client": ["prisma"]}
    for dep, src in sorted(deps.items()):
        dlow = dep.lower()
        if dlow in skip_deps or dlow.startswith("@types/") or dlow.startswith("eslint-"):
            continue
        token = dlow.split("/")[-1].lstrip("@") if "/" in dlow else dlow
        cand_tokens = set(aliases.get(dlow, [])) | {dlow, dlow.replace("-", "_"), dlow.replace("-", ""), token.replace("-", "_")}
        if not any(tok and tok in corpus for tok in cand_tokens):
            cands.append({"kind": "unused_dependency", "name": dep, "declared_in": src,
                          "note": "候选提示：声明但未在代码文本中发现引用，需人工确认（可能由框架/配置/动态加载使用）；不直接扣分"})
    for rel, text in sorted(texts.items()):
        if Path(rel).suffix.lower() in CODE_EXTS and text:
            n_lines = count_lines(text)
            if n_lines > 400:
                cands.append({"kind": "oversized_module", "path": rel, "lines": n_lines, "threshold": 400,
                              "note": "候选提示：模块行数超过阈值，请结合职责判断是否过大；不直接扣分"})
    body_groups = {}
    for rel, text in texts.items():
        if not rel.lower().endswith(".py") or not text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and len(node.body) >= 4:
                dump = ast.dump(ast.Module(body=node.body, type_ignores=[]), annotate_fields=True, include_attributes=False)
                h = hashlib.sha256(dump.encode("utf-8")).hexdigest()
                body_groups.setdefault(h, []).append({"path": rel, "name": node.name, "line": node.lineno})
    for entries in body_groups.values():
        uniq = {(e["path"], e["name"]) for e in entries}
        if len(entries) >= 2 and len(uniq) >= 2:
            cands.append({"kind": "duplicate_function_body", "samples": entries[:6],
                          "note": "候选提示：多个函数函数体 AST 完全一致（重复逻辑），需人工确认是否有意为之；不直接扣分"})
    return cands[:40]


def cmd_checks(args) -> int:
    target = resolve_target(args.target)
    json_checked = 0
    json_invalid = []
    secret_findings = []
    test_files = 0
    code_files = 0
    file_meta = {}
    texts = {}
    for p in iter_files(target):
        rel = p.relative_to(target).as_posix()
        ext = p.suffix.lower()
        name = p.name.lower()
        try:
            size = p.stat().st_size
        except OSError:
            continue
        file_meta[rel] = {"size": size, "sha256": "", "mtime": 0}
        if is_test_path(rel):
            test_files += 1
        if ext in CODE_EXTS:
            code_files += 1
        if ext == ".json" and name not in IGNORE_FILE_NAMES and size <= 2_000_000:
            json_checked += 1
            try:
                json.loads(read_text(p))
            except Exception as exc:
                json_invalid.append({"path": rel, "error": str(exc)[:200]})
        if ext in TEXT_EXTS and size <= 600_000 and not is_secret_like_name(p.name):
            text = read_text(p)
            texts[rel] = text
            if len(secret_findings) < 300:
                for hit in find_secret_matches(text, rel):
                    secret_findings.append(hit)
                    if len(secret_findings) >= 300:
                        break
    candidates = _overengineering_candidates(target, file_meta, texts)
    by_kind = {}
    for c in candidates:
        by_kind[c["kind"]] = by_kind.get(c["kind"], 0) + 1
    print(json.dumps({
        "target": str(target),
        "json_checked": json_checked,
        "json_invalid": json_invalid,
        "secret_finding_count": len(secret_findings),
        "secret_findings": secret_findings,
        "test_files": test_files,
        "code_files": code_files,
        "overengineering_candidate_count": len(candidates),
        "overengineering_candidate_kinds": by_kind,
        "overengineering_candidates": candidates,
        "candidate_note": "以上为确定性候选提示，仅用于触发五问检验，不直接构成扣分或改造建议",
    }, ensure_ascii=False, indent=2))
    return 0


DELIVERY_INDEX_CANDIDATES = ("runs/current.json", "current.json", "delivery.json", "delivery-index.json")
_DELIVERY_KEYS = ("artifacts", "evidence", "outputs", "files", "deliverables")
_DOC_COMMAND_RE = re.compile(
    r"^(?:npm (?:run [\w:.-]+|test|ci|audit)|node [\w./\\:-]+\.(?:mjs|js|cjs|ts)[^\x60]*|python3? [\w./\\:-]+\.py[^\x60]*|pytest[^\x60]*)$"
)
_VERIFY_KEYWORDS = re.compile(
    r"(?:^|[\s:./_-])(verify|check|test|gate|typecheck|lint|secrets|audit:deps|health|status|dry|validate|review)(?:$|[\s:./_-])",
    re.I,
)


def _delivery_paths_from_manifest(m: dict) -> list[str]:
    out: list[str] = []
    if not isinstance(m, dict):
        return out
    for key in _DELIVERY_KEYS:
        rows = m.get(key)
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and isinstance(row.get("path"), str) and row["path"].strip():
                    out.append(row["path"].replace("\\", "/").strip())
                elif isinstance(row, str) and row.strip():
                    out.append(row.replace("\\", "/").strip())
    return out


def _deepchecks_payload(target: Path, slug: str) -> dict:
    files = []
    for p in iter_files(target):
        rel = p.relative_to(target).as_posix()
        try:
            st = p.stat()
        except OSError:
            continue
        files.append({"rel": rel, "size": st.st_size, "mtime": st.st_mtime})
    by_rel = {f["rel"]: f for f in files}
    output_tops = {d.lower() for d in OUTPUT_DIR_NAMES}
    excluded_tops = output_tops | {"archive", "demo_raw", "runs", "docs"}

    # ---- A. 模块内聚/耦合确定性指标 ----
    code_rels = []
    for f in files:
        rel = f["rel"]
        ext = Path(rel).suffix.lower()
        top = rel.split("/", 1)[0].lower() if "/" in rel else ""
        if ext in CODE_EXTS and not is_test_path(rel) and top not in excluded_tops and f["size"] <= 600_000:
            code_rels.append(rel)
    graph = build_import_graph(target, code_rels)
    fan_out = {}
    fan_in = {}
    for e in graph.get("edges") or []:
        fan_out[e["from"]] = fan_out.get(e["from"], 0) + 1
        fan_in[e["to"]] = fan_in.get(e["to"], 0) + 1
    lines = {rel: count_lines(read_text(target / rel, limit=600_000)) for rel in code_rels}
    oversized = [{"path": rel, "lines": lines[rel], "local_imports": fan_out.get(rel, 0), "imported_by": fan_in.get(rel, 0)}
                 for rel in sorted(code_rels, key=lambda x: -lines.get(x, 0)) if lines.get(rel, 0) > 400][:40]
    god = [x for x in oversized if x["lines"] >= 800][:20]
    high_fanout = [{"path": rel, "local_imports": fan_out[rel], "lines": lines.get(rel, 0)}
                   for rel in sorted(fan_out, key=lambda x: -fan_out[x]) if fan_out[rel] >= 25][:20]
    top_fanin = [{"path": rel, "imported_by": fan_in[rel], "lines": lines.get(rel, 0)}
                 for rel in sorted(fan_in, key=lambda x: -fan_in[x])][:15]
    modules = {
        "code_files": len(code_rels), "edges": len(graph.get("edges") or []), "total_lines": sum(lines.values()),
        "max_lines": max(lines.values()) if lines else 0,
        "thresholds": {"oversized": 400, "god": 800, "high_fanout": 25},
        "oversized_count": sum(1 for v in lines.values() if v > 400), "god_count": sum(1 for v in lines.values() if v >= 800),
        "high_fanout_count": sum(1 for v in fan_out.values() if v >= 25),
        "oversized_modules": oversized, "god_modules": god, "high_fanout_modules": high_fanout, "top_fanin": top_fanin,
    }

    # ---- B. 子项目覆盖 ----
    manifests = []
    for f in files:
        rel = f["rel"]
        name = Path(rel).name.lower()
        if name in MANIFEST_NAMES or name.endswith(".csproj"):
            manifests.append(rel)
    root_manifests = [m for m in manifests if "/" not in m]
    sub_dirs = sorted({m.rsplit("/", 1)[0] for m in manifests if "/" in m and m.split("/", 1)[0].lower() not in excluded_tops})
    subprojects = []
    for d in sub_dirs[:30]:
        mf = next((m for m in manifests if m.startswith(d + "/")), "")
        tests = [f["rel"] for f in files if f["rel"].startswith(d + "/") and is_test_path(f["rel"])]
        subprojects.append({"dir": d, "manifest": mf, "test_files": len(tests), "has_tests": bool(tests)})

    # ---- C. 交付索引与游离产出 ----
    index_files = [f["rel"] for f in files if f["rel"] in DELIVERY_INDEX_CANDIDATES]
    manifest_files = sorted(f["rel"] for f in files if f["rel"].lower().endswith("manifest.json") and f["rel"].split("/", 1)[0] == "runs")
    indexed_paths: set[str] = set()
    current_index = None
    primary_deliverables: list[str] = []
    for idx_rel in index_files:
        if "current" not in Path(idx_rel).name.lower():
            continue
        try:
            idx = json.loads(read_text(target / idx_rel))
        except Exception:
            continue
        current_index = idx_rel
        topics = idx.get("topics") if isinstance(idx, dict) else None
        if isinstance(topics, dict):
            for t in topics.values():
                mp = t.get("manifestPath") if isinstance(t, dict) else None
                if not isinstance(mp, str):
                    continue
                mp = mp.replace("\\", "/")
                if mp not in by_rel and not (target / mp).is_file():
                    indexed_paths.add(mp)
                    continue
                try:
                    m = json.loads(read_text(target / mp))
                except Exception:
                    continue
                for row in (m.get("artifacts") or []):
                    if isinstance(row, dict) and isinstance(row.get("path"), str):
                        primary_deliverables.append(row["path"].replace("\\", "/"))
                indexed_paths.update(_delivery_paths_from_manifest(m))
                indexed_paths.add(mp)
    for mrel in manifest_files:
        try:
            m = json.loads(read_text(target / mrel))
        except Exception:
            continue
        indexed_paths.update(_delivery_paths_from_manifest(m))
    unindexed = []
    if current_index:
        for f in files:
            rel = f["rel"]
            top = rel.split("/", 1)[0].lower() if "/" in rel else ""
            low = rel.lower()
            if top not in output_tops:
                continue
            if not low.endswith((".md", ".html", ".htm")) or f["size"] < 800:
                continue
            if any(x in low for x in ("/backup/", "/snapshots/", "/archive/", "/cache/", "/node_modules/")):
                continue
            if Path(rel).name.lower() in {"readme.md", "changelog.md", "license.md"} or is_test_path(rel):
                continue
            if rel in indexed_paths or any(rel.startswith(ip.rstrip("/") + "/") for ip in indexed_paths):
                continue
            unindexed.append({"path": rel, "bytes": f["size"], "mtime": datetime.fromtimestamp(f["mtime"]).astimezone().isoformat(timespec="seconds")})
        unindexed.sort(key=lambda x: x["mtime"], reverse=True)
    delivery_index = {
        "index_found": bool(current_index), "current_index": current_index, "manifests_found": len(manifest_files),
        "indexed_path_count": len(indexed_paths), "primary_deliverables": sorted(set(primary_deliverables))[:60],
        "unindexed_output_count": len(unindexed), "unindexed_outputs": unindexed[:40],
    }

    # ---- D. 兄弟交付物分组（同目录多种格式并存的报告） ----
    groups: dict[str, list] = {}
    for f in files:
        rel = f["rel"]
        top = rel.split("/", 1)[0].lower() if "/" in rel else ""
        low = rel.lower()
        if top not in output_tops or any(x in low for x in ("/backup/", "/snapshots/", "/archive/", "/cache/")):
            continue
        ext = Path(rel).suffix.lower()
        if ext in {".md", ".html", ".htm"} and f["size"] >= 800 and Path(rel).name.lower() not in {"readme.md", "changelog.md"}:
            groups.setdefault(rel.rsplit("/", 1)[0] if "/" in rel else ".", []).append(f)
    sibling_groups = []
    for d, fs in groups.items():
        if len(fs) < 2:
            continue
        newest = max(x["mtime"] for x in fs)
        sibling_groups.append({"dir": d, "newest_mtime": datetime.fromtimestamp(newest).astimezone().isoformat(timespec="seconds"),
                               "files": [{"path": x["rel"], "bytes": x["size"]} for x in sorted(fs, key=lambda y: y["rel"])][:12]})
    sibling_groups.sort(key=lambda g: g["newest_mtime"], reverse=True)

    # ---- E. 文档中声明的命令（验真/自检类） ----
    doc_candidates = []
    for f in files:
        rel = f["rel"]
        low = rel.lower()
        name = Path(rel).name.lower()
        size = f["size"]
        if size > 500_000 or not low.endswith(".md"):
            continue
        if not (name.startswith("readme") or name in {"agents.md", "contributing.md"} or rel.startswith("docs/")):
            continue
        if "/archive/" in low or "/reviews/" in low or "/adr/" in low or "/validation/" in low:
            continue
        doc_candidates.append(rel)
    doc_candidates.sort(key=lambda r: (0 if "/" not in r else 1, r))
    commands = []
    seen_cmd = set()
    span_re = re.compile(r"\x60([^\x60\n]{3,180})\x60")
    for rel in doc_candidates[:80]:
        text = read_text(target / rel, limit=400_000)
        for lineno, line in enumerate(text.splitlines(), 1):
            for m in span_re.finditer(line):
                cmd = m.group(1).strip()
                if not _DOC_COMMAND_RE.match(cmd) or not _VERIFY_KEYWORDS.search(cmd):
                    continue
                cmd_norm = re.sub(r"\s+", " ", cmd)
                if cmd_norm in seen_cmd:
                    continue
                seen_cmd.add(cmd_norm)
                commands.append({"doc": rel, "line": lineno, "command": cmd_norm[:180]})
                if len(commands) >= 60:
                    break
            if len(commands) >= 60:
                break
        if len(commands) >= 60:
            break

    required = [
        {"id": "module_cohesion", "item": "arch-cohesion", "what": "上帝文件、超大模块、扇入扇出、职责混杂"},
        {"id": "state_coupling", "item": "arch-state-coupling", "what": "全局共享状态、隐式时序耦合、循环依赖例外"},
        {"id": "delivery_index", "item": "data-delivery-index", "what": "游离于交付索引外的输出、未登记的轮次"},
        {"id": "delivery_verify", "item": "rel-delivery-verify", "what": "实际执行仓库的验真/自检命令并核对同轮 md/html/json"},
        {"id": "test_delivery_gap", "item": "test-delivery-gap", "what": "测试是否覆盖交付物一致性与验真（而非只跑单测）"},
        {"id": "subprojects", "item": "req-subprojects", "what": "子项目/独立清单逐一覆盖并说明测试是否执行"},
        {"id": "security_history", "item": "sec-history", "what": "全历史密钥扫描、锁文件依赖漏洞扫描（未跑则降级）"},
        {"id": "external_egress", "item": "sec-egress", "what": "外部文本发往第三方模型/服务的数据边界"},
        {"id": "documented_claims", "item": "doc-claims-executed", "what": "文档声明的验真/自检命令逐条实测（见 documented_commands）"},
        {"id": "cost_recompute", "item": "eff-cost-recompute", "what": "报告/清单中的成本与计数复算对账"},
    ]
    return {
        "slug": slug, "target": str(target), "checked_at": now_iso(),
        "modules": modules, "subprojects": subprojects, "root_manifests": root_manifests,
        "delivery_index": delivery_index, "sibling_deliverable_groups": sibling_groups[:25],
        "documented_commands": commands,
        "required_deep_checks": required,
        "note": "以上是确定性线索，必须逐项在评分/证据/报告中给出结论；缺失 deepchecks 或必评项未评会让完整度变为 incomplete",
    }


def cmd_deepchecks(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    target = _target_for_slug(home, slug, args)
    adir = audit_dir(home, slug)
    payload = _deepchecks_payload(target, slug)
    write_json(adir / "deepchecks.json", payload)
    m = payload["modules"]
    di = payload["delivery_index"]
    printed = {
        "slug": slug, "out": str(adir / "deepchecks.json"),
        "modules": {k: m[k] for k in ("code_files", "edges", "max_lines", "oversized_count", "god_count", "high_fanout_count")},
        "god_modules": m["god_modules"][:8],
        "top_fanin": m["top_fanin"][:6],
        "subprojects": payload["subprojects"][:10],
        "delivery_index": {"index_found": di["index_found"], "current_index": di["current_index"],
                           "unindexed_output_count": di["unindexed_output_count"], "unindexed_outputs": di["unindexed_outputs"][:8]},
        "sibling_group_count": len(payload["sibling_deliverable_groups"]),
        "documented_command_count": len(payload["documented_commands"]),
        "documented_commands": payload["documented_commands"][:10],
        "required_deep_checks": [x["id"] for x in payload["required_deep_checks"]],
    }
    print(json.dumps(printed, ensure_ascii=False, indent=2))
    return 0


def cmd_sample(args) -> int:
    base = resolve_target(args.dir)
    count = args.count
    if count < 1:
        raise AuditError("--count 必须 >= 1")
    exts = None
    if args.ext:
        exts = {e.strip().lower() if e.strip().startswith(".") else "." + e.strip().lower() for e in args.ext.split(",") if e.strip()}
    items = []
    for p in iter_files(base):
        if exts is not None and p.suffix.lower() not in exts:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        rel = p.relative_to(base).as_posix()
        items.append({"path": str(p), "rel": rel, "size": st.st_size, "mtime": st.st_mtime,
                      "mtime_iso": datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds")})
    if not items:
        print(json.dumps({"dir": str(base), "total": 0, "count": 0, "seed": args.seed, "samples": []}, ensure_ascii=False, indent=2))
        return 0
    items_sorted = sorted(items, key=lambda x: (x["mtime"], x["rel"]))
    selected = []
    if len(items_sorted) <= count:
        for it in reversed(items_sorted):
            rec = dict(it); rec["role"] = "all"
            selected.append(rec)
    elif count == 1:
        rec = dict(items_sorted[-1]); rec["role"] = "latest"
        selected.append(rec)
    else:
        latest = items_sorted[-1]
        earliest = items_sorted[0]
        chosen_keys = {latest["rel"], earliest["rel"]}
        rec = dict(latest); rec["role"] = "latest"; selected.append(rec)
        rec = dict(earliest); rec["role"] = "earliest"; selected.append(rec)
        remaining = [it for it in items_sorted if it["rel"] not in chosen_keys]
        k = min(count - 2, len(remaining))
        rng = random.Random(args.seed)
        for it in rng.sample(remaining, k):
            rec = dict(it); rec["role"] = "random"; selected.append(rec)
    samples = []
    for it in selected:
        samples.append({
            "path": it["path"], "rel": it["rel"], "role": it["role"],
            "size": it["size"], "mtime": it["mtime_iso"],
            "sha256": sha256_file(Path(it["path"])),
        })
    out = {"dir": str(base), "total": len(items), "count": len(samples), "seed": args.seed, "samples": samples}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_redact(args) -> int:
    if bool(args.text is not None) == bool(args.file):
        raise AuditError("redact 需要且只能提供 --text 或 --file 之一")
    if args.text is not None:
        new_text, n = redact_text(args.text)
        sys.stdout.write(new_text + ("" if new_text.endswith("\n") else "\n"))
        return 0
    p = Path(args.file).resolve()
    if not p.is_file():
        raise AuditError(f"文件不存在: {p}")
    raw = read_text(p)
    new_text, n = redact_text(raw)
    if args.in_place:
        p.write_text(new_text, encoding="utf-8")
        print(json.dumps({"file": str(p), "redactions": n, "in_place": True}, ensure_ascii=False))
    else:
        sys.stdout.write(new_text)
    return 0


def cmd_baseline(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    target = _target_for_slug(home, slug, args)
    files_info, digest, _ = walk_and_hash(target)
    rubric = load_json(home / "rubric" / "rubric.v1.json")
    baseline = {
        "slug": slug, "target": str(target), "created_at": now_iso(),
        "rubric_version": rubric.get("version"), "digest": digest,
        "files_total": len(files_info),
        "files": {rel: info["sha256"] for rel, info in sorted(files_info.items())},
    }
    write_json(adir / "baseline.json", baseline)
    print(json.dumps({"slug": slug, "files_total": len(files_info), "digest": digest,
                      "baseline": str(adir / "baseline.json")}, ensure_ascii=False, indent=2))
    return 0


def cmd_diff(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    baseline = load_json(adir / "baseline.json")
    target = _target_for_slug(home, slug, args)
    files_info, digest, _ = walk_and_hash(target)
    old = baseline.get("files") or {}
    new = {rel: info["sha256"] for rel, info in files_info.items()}
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    modified = sorted(r for r in (set(new) & set(old)) if new[r] != old[r])
    result = {
        "slug": slug, "baseline_created_at": baseline.get("created_at"),
        "baseline_digest": baseline.get("digest"), "current_digest": digest,
        "unchanged": len(set(new) & set(old)) - len(modified),
        "added": added, "modified": modified, "removed": removed,
        "counts": {"added": len(added), "modified": len(modified), "removed": len(removed)},
    }
    write_json(adir / "diff.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


LEDGER_ACCURACY_FIELDS = ["input_token_accuracy", "output_token_accuracy", "cache_token_accuracy", "external_cost_accuracy"]


LEDGER_INT_FIELDS = ["input_tokens", "output_tokens", "cache_tokens", "model_calls", "tool_calls",
                     "external_api_calls", "wall_time_sec", "files_total", "files_read", "findings_total", "findings_confirmed"]


ACCURACY_VALUES = {"measured", "estimated", "unknown"}


def _ledger_summary(adir: Path) -> dict:
    p = adir / "ledger.jsonl"
    entries = []
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    sum_fields = ["input_tokens", "output_tokens", "cache_tokens", "model_calls", "tool_calls",
                  "external_api_calls", "wall_time_sec", "files_read", "findings_total", "findings_confirmed"]
    totals = {f: 0 for f in sum_fields}
    missing = {f: 0 for f in sum_fields}
    by_mode: dict[str, int] = {}
    acc_counts = {f: {"measured": 0, "estimated": 0, "unknown": 0} for f in LEDGER_ACCURACY_FIELDS}
    for e in entries:
        m = str(e.get("mode", "UNKNOWN"))
        by_mode[m] = by_mode.get(m, 0) + 1
        for f in sum_fields:
            v = e.get(f)
            if isinstance(v, int) and not isinstance(v, bool):
                totals[f] += v
            else:
                missing[f] += 1
        for f in LEDGER_ACCURACY_FIELDS:
            a = e.get(f, "unknown")
            if a not in acc_counts[f]:
                a = "unknown"
            acc_counts[f][a] += 1
    runs = len(entries)
    total_tokens = totals["input_tokens"] + totals["output_tokens"]
    confirmed = totals["findings_confirmed"]
    out = {
        "slug": adir.name,
        "runs": runs,
        "by_mode": by_mode,
        "totals": totals,
        "missing_counts": missing,
        "accuracy_counts": acc_counts,
        "total_tokens_known": total_tokens,
        "tokens_per_run": round(total_tokens / runs, 1) if runs else None,
        "tokens_per_confirmed_finding": round(total_tokens / confirmed, 1) if confirmed > 0 else None,
        "avg_wall_time_sec": round(totals["wall_time_sec"] / max(1, runs - missing["wall_time_sec"]), 1) if runs - missing["wall_time_sec"] > 0 else None,
        "latest_timestamp": entries[-1].get("timestamp") if entries else None,
        "ledger_file": str(p),
    }
    return out


def cmd_ledger(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    if getattr(args, "summary", False):
        print(json.dumps(_ledger_summary(adir), ensure_ascii=False, indent=2))
        return 0
    if not getattr(args, "entry", None):
        raise AuditError("ledger 需要 --entry FILE 追加记录，或使用 --summary 查看汇总")
    entry = load_json(Path(args.entry).resolve())
    if not isinstance(entry, dict):
        raise AuditError("账本条目必须是 JSON 对象")
    mode = entry.get("mode")
    if mode not in {"AUDIT", "PLAN", "IMPLEMENT", "VERIFY"}:
        raise AuditError("账本 mode 必须是 AUDIT / PLAN / IMPLEMENT / VERIFY")
    for f in LEDGER_ACCURACY_FIELDS:
        acc = entry.get(f, "unknown")
        if acc not in ACCURACY_VALUES:
            raise AuditError(f"{f} 必须是 measured / estimated / unknown")
        entry[f] = acc
    if entry.get("external_cost") is not None and isinstance(entry.get("external_cost"), bool):
        raise AuditError("external_cost 必须是数字或 null")
    for f in LEDGER_INT_FIELDS:
        entry.setdefault(f, None)
        v = entry.get(f)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise AuditError(f"{f} 必须是非负整数或 null")
    if "models" in entry and entry["models"] is not None and not isinstance(entry["models"], list):
        raise AuditError("models 必须是数组")
    entry.setdefault("run_id", "r-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6])
    entry.setdefault("timestamp", now_iso())
    line = json.dumps(entry, ensure_ascii=False)
    # 防止账本夹带完整密钥
    red, n = redact_text(line)
    if n:
        line = red
    adir.mkdir(parents=True, exist_ok=True)
    with (adir / "ledger.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(json.dumps({"slug": slug, "run_id": entry["run_id"], "ledger": str(adir / "ledger.jsonl")}, ensure_ascii=False, indent=2))
    return 0


def _locator_file(locator: str) -> str:
    s = str(locator or "").strip()
    if not s:
        return ""
    m = re.match(r"^[A-Za-z]:[\\/]", s)
    start = 3 if m else 0
    idx = s.find(":", start)
    path = s[:idx] if idx != -1 else s
    return _norm_rel_path(path)


def _reverse_affected(graph: dict, changed) -> set:
    reverse: dict = {}
    for e in graph.get("edges") or []:
        reverse.setdefault(e.get("to"), set()).add(e.get("from"))
    affected = set(changed)
    stack = list(changed)
    while stack:
        cur = stack.pop()
        for up in reverse.get(cur, set()):
            if up not in affected:
                affected.add(up)
                stack.append(up)
    return affected


def cmd_incremental(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    baseline_path = adir / "baseline.json"
    if not baseline_path.exists():
        raise AuditError("缺少 baseline.json，请先完成首次审计并保存基线")
    baseline = load_json(baseline_path)
    target = resolve_target(args.target) if getattr(args, "target", None) else resolve_target(baseline["target"])
    files_info, digest, _ = walk_and_hash(target)
    old = baseline.get("files") or {}
    new = {r: i["sha256"] for r, i in files_info.items()}
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    modified = sorted(r for r in (set(new) & set(old)) if new[r] != old[r])
    changed = sorted(set(added) | set(modified) | set(removed))
    graph_used = False
    affected = set(changed)
    gpath = adir / "graph.json"
    if gpath.exists():
        g = load_json(gpath)
        if g.get("target") and str(Path(g["target"]).resolve()) == str(target):
            affected = _reverse_affected(g, changed)
            graph_used = True
    affected_sorted = sorted(affected)
    affected_set = set(affected_sorted)
    ev = {}
    ev_path = adir / "evidence.jsonl"
    if ev_path.exists():
        for line in ev_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if item.get("id"):
                    ev[item["id"]] = item
    stale_ev = set()
    for eid, item in ev.items():
        fp = _locator_file(item.get("locator", ""))
        if fp and fp in affected_set:
            stale_ev.add(eid)
    scoring_path = adir / "scoring.json"
    if not scoring_path.exists():
        raise AuditError("缺少 scoring.json")
    scoring = load_json(scoring_path)
    stale_items = []
    cached_items = []
    for did, dspec in (scoring.get("dimensions") or {}).items():
        for it in dspec.get("items") or []:
            if it.get("state") != "scored":
                continue
            refs = list(it.get("evidence") or [])
            s = [r for r in refs if r in stale_ev]
            if s:
                stale_items.append({"kind": "dimension", "owner": did, "item": it.get("id"), "stale_evidence": s, "previous_level": it.get("level")})
            elif refs:
                cached_items.append({"kind": "dimension", "owner": did, "item": it.get("id"), "level": it.get("level")})
    out = scoring.get("output") or {}
    for c in out.get("criteria") or []:
        if c.get("state") != "scored":
            continue
        refs = list(c.get("evidence") or [])
        s = [r for r in refs if r in stale_ev]
        if s:
            stale_items.append({"kind": "criterion", "owner": "output", "item": c.get("id"), "stale_evidence": s, "previous_level": c.get("level")})
        elif refs:
            cached_items.append({"kind": "criterion", "owner": "output", "item": c.get("id"), "level": c.get("level")})
    invalidated = []
    if args.invalidate and stale_items:
        stale_keys = {(x["kind"], x["owner"], x["item"]): set(x["stale_evidence"]) for x in stale_items}
        for did, dspec in (scoring.get("dimensions") or {}).items():
            for it in dspec.get("items") or []:
                key = ("dimension", did, it.get("id"))
                if key in stale_keys and it.get("state") == "scored":
                    sids = stale_keys[key]
                    it["evidence"] = [r for r in (it.get("evidence") or []) if r not in sids]
                    it["stale_evidence"] = sorted(set(it.get("stale_evidence") or []) | sids)
                    it["state"] = "not_checked"
                    it["level"] = None
                    invalidated.append(f"dimension:{did}/{it.get('id')}")
        for c in out.get("criteria") or []:
            key = ("criterion", "output", c.get("id"))
            if key in stale_keys and c.get("state") == "scored":
                sids = stale_keys[key]
                c["evidence"] = [r for r in (c.get("evidence") or []) if r not in sids]
                c["stale_evidence"] = sorted(set(c.get("stale_evidence") or []) | sids)
                c["state"] = "not_checked"
                c["level"] = None
                invalidated.append(f"criterion:output/{c.get('id')}")
        if any(x["kind"] == "criterion" for x in stale_items):
            out["sample_coverage"] = None
        scoring["output"] = out
        write_json(scoring_path, scoring)
    total_scored = len(cached_items) + len(stale_items)
    plan = {
        "slug": slug, "created_at": now_iso(), "target": str(target),
        "baseline_created_at": baseline.get("created_at"), "current_digest": digest, "graph_used": graph_used,
        "changed": {"added": added, "modified": modified, "removed": removed,
                    "counts": {"added": len(added), "modified": len(modified), "removed": len(removed)}},
        "affected_files": affected_sorted,
        "affected_tests": [f for f in affected_sorted if is_test_path(f)],
        "stale_evidence": sorted(stale_ev), "stale_items": stale_items,
        "cached_items_count": len(cached_items), "cached_items": cached_items,
        "reuse_ratio": round(len(cached_items) / total_scored, 4) if total_scored else None,
        "invalidate_requested": bool(args.invalidate), "invalidated": invalidated,
    }
    write_json(adir / "incremental-plan.json", plan)
    compact = {k: plan[k] for k in ("slug", "graph_used", "changed", "affected_files", "affected_tests",
                                    "stale_evidence", "cached_items_count", "reuse_ratio",
                                    "invalidate_requested", "invalidated")}
    compact["stale_items"] = [f"{x['kind']}:{x['owner']}/{x['item']}" for x in stale_items]
    compact["plan_file"] = str(adir / "incremental-plan.json")
    print(json.dumps(compact, ensure_ascii=False, indent=2))
    return 0

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audit 拆分模块：audit_profile（由 audit.py 按职责拆出，经 audit 门面导出）。"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import posixpath
import random
import re
import sys
import tokenize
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


TECH_SIGNAL_KEYS = {"llm", "agent", "multi_agent", "rag", "web", "db", "external_api", "untrusted"}


def _code_view_lines(rel: str, text: str) -> list[str]:
    """去掉注释与字符串字面量后的代码视图：技术类信号只匹配真实 import/调用/标识符，避免把依赖名清单或夹具文本当成使用证据。"""
    lines = text.splitlines()
    if not rel.lower().endswith(".py"):
        out = []
        for line in lines:
            s = re.sub(r"//.*$", "", line)
            s = re.sub(r"/\*.*?\*/", "", s)
            s = re.sub(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`", " ", s)
            out.append(s)
        return out
    masked = [list(line) for line in lines]
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            tname = tokenize.tok_name.get(tok.type, "")
            if tok.type not in (tokenize.STRING, tokenize.COMMENT) and not tname.startswith("FSTRING"):
                continue
            (sr, sc), (er, ec) = tok.start, tok.end
            for ln in range(sr, er + 1):
                if ln - 1 >= len(masked):
                    break
                row = masked[ln - 1]
                a = sc if ln == sr else 0
                b = ec if ln == er else len(row)
                for i in range(a, min(b, len(row))):
                    row[i] = " "
    except (tokenize.TokenError, IndentationError):
        pass
    return ["".join(row) for row in masked]


def _scan_code_signals(target: Path, code_files: list[str], patterns: dict[str, list[re.Pattern]], flags_out: dict):
    """在非测试代码文件中查找模式，记录首个命中（文件:行）；技术类信号在去字符串/注释后的代码视图上匹配。"""
    hits: dict[str, list[str]] = {k: [] for k in patterns}
    kw_hits: dict[str, set] = {k: set() for k in patterns}
    for rel in code_files:
        low = rel.lower()
        parts = set(Path(rel).parts[:-1])
        name = Path(rel).name.lower()
        if is_test_path(rel) or name.startswith(("test_", "bench_")) or parts & {"tests", "test", "fixtures", "fixture", "bench", "bench_work"}:
            continue  # 测试与夹具不是生产行为，不作为技术/业务信号
        text = read_text(target / rel, limit=400_000)
        if not text:
            continue
        raw_lines = text.splitlines()
        code_lines = _code_view_lines(rel, text)
        for key, rxs in patterns.items():
            if len(hits[key]) >= 3:
                continue
            lines = code_lines if key in TECH_SIGNAL_KEYS else raw_lines
            for pidx, rx in enumerate(rxs):
                for idx, line in enumerate(lines, 1):
                    if key not in TECH_SIGNAL_KEYS and re.match(r'^\s*(?:r["\']|re\.compile\(|\s*\")', line):
                        continue  # 跳过正则/模式定义行，避免把关键词表自身当作业务信号
                    if rx.search(line):
                        kw_hits[key].add(pidx)
                        if len(hits[key]) < 3:
                            hits[key].append(f"{rel}:{idx}")
                        break
    return hits, kw_hits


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
            r"genai", r"\bllm\b", r"completion\(", r"messages\.create", r"ollama", r"litellm"]],
        "agent": [re.compile(p) for p in [
            r"tool_calls", r"function_call", r"create_react_agent", r"AgentExecutor", r"@tool\b",
            r"class\s+\w*Agent\b", r"def\s+(?:\w+_)?agent\b", r"tools\s*=", r"bind_tools", r"ToolNode"]],
        "multi_agent": [re.compile(p, re.IGNORECASE) for p in [
            r"multi[-_ ]agent\b|MultiAgent[A-Z]\w*|multi_agent\b", r"handoff\(", r"Crew\(", r"AgentRole", r"supervisor", r"GroupChat"]],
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
            r"profit\w*", r"\bmargin\b", r"利润", r"成本价|成本核算|商品成本|采购成本", r"售价", r"cost_price", r"profit_rate"]],
        "untrusted": [re.compile(p, re.IGNORECASE) for p in [
            r"BeautifulSoup", r"scrapy", r"爬取", r"抓取", r"scrape", r"crawl", r"upload", r"用户输入", r"input\("]],
    }
    hits, kw_hits = _scan_code_signals(target, code_files, patterns, {})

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
    has_generated_content = bool(output_files) or (len(kw_hits["content"]) >= 3 or (len(kw_hits["content"]) >= 2 and (has_llm or has_external_api or has_web)))
    ev_ecom = hits["ecommerce"] if (len(kw_hits["ecommerce"]) >= 2 and (has_external_api or has_batch_outputs or bool(output_files))) else []
    has_financial_calc = bool(hits["financial"]) and (has_external_api or has_batch_outputs or bool(ev_ecom))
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
        "ecommerce-analysis": (3 if has_financial_calc else 0) + (2 if ev_ecom else 0) + (1 if has_external_api else 0),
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
    elif has_financial_calc or (ev_ecom and (has_external_api or has_batch_outputs)):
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
        "has_financial_calc": {"value": has_financial_calc, "evidence": hits["financial"][:3] + [f"code:{x}" for x in ev_ecom[:2]]},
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

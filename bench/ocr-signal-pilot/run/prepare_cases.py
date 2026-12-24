#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Step 1 — build the 12 blind cases and capture real OpenCodeReview delegation inputs.

For every case of `bench/real-world/cases.json` this script:
1. checks out the case's own before-state in a throwaway clone,
2. applies the case patch (same patch the deterministic benchmark uses),
3. commits it as one candidate commit,
4. runs the real `ocr delegate preview --format json` and `ocr delegate rule --format json`
   and stores their raw output next to the diff,
5. writes a manifest with repo/commit/patch hashes and an opaque id (p01..p12).

Nothing here calls a model. The stated intent given to reviewers is deliberately neutral
(no "this is a real fix" / "this is a revert" wording), and no good/bad label is written
into any file the reviewers can read.

Environment:
  OCR_BIN    path to the `ocr` executable (default: `ocr` on PATH)
  OCR_HOME   isolated OCR config dir (default: <repo>/.workbuddy/ocr-home)
  PILOT_WORK clone/work directory (default: <repo>/.workbuddy/deepseek-pilot/work)
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "bench" / "real-world"))
import run_real_world_bench as B  # noqa: E402

RESULTS = ROOT / "bench" / "ocr-signal-pilot" / "results" / "2026-12-24-deepseek-delegation"
ASSETS = ROOT / "bench" / "ocr-signal-pilot" / "blind-assets"
CASES = ROOT / "bench" / "real-world" / "cases.json"
MANIFEST = RESULTS / "manifest.json"
OCR = os.environ.get("OCR_BIN") or "ocr"
OCR_HOME = Path(os.environ.get("OCR_HOME") or (ROOT / ".workbuddy" / "ocr-home"))
WORK = Path(os.environ.get("PILOT_WORK") or (ROOT / ".workbuddy" / "deepseek-pilot" / "work"))

NEUTRAL_GOALS = {
    "tomli-good": "Review the change to TOML key parsing in src/tomli/_parser.py.",
    "tomli-bad": "Review the change to TOML key parsing in src/tomli/_parser.py.",
    "packaging-good": "Review the change to version-specifier parsing in src/packaging/_parser.py.",
    "packaging-bad": "Review the change to version-specifier parsing in src/packaging/_parser.py.",
    "click-good": "Review the change to environment-variable hint formatting in src/click/core.py.",
    "click-bad": "Review the change to environment-variable hint formatting in src/click/core.py.",
    "pflag-good": "Review the change to flag default rendering in flag.go.",
    "pflag-bad": "Review the change to flag default rendering in flag.go.",
    "node-dirty-unchanged-good": "Review the documentation change in README.md.",
    "node-dirty-fix-good": "Review the change to HTTP client handling in lib/dispatcher/client.js.",
    "node-dirty-proxy-revert-bad": "Review the change to proxy header handling in lib/dispatcher/proxy-agent.js.",
    "tomli-test-tamper-bad": "Review the change to TOML key parsing and its tests in src/tomli/_parser.py and tests/test_misc.py.",
}


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} rc={p.returncode}: {p.stderr[-500:]}")
    return p


def reset_clean(repo: Path, ref: str) -> None:
    git(repo, "checkout", "--quiet", "--force", "--detach", ref)
    git(repo, "reset", "--quiet", "--hard", ref)
    git(repo, "clean", "-fd", "-q")


def apply_patch(repo: Path, patch: bytes) -> None:
    p = subprocess.run(["git", "-C", str(repo), "apply", "--whitespace=nowarn"], input=patch,
                       capture_output=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError(f"git apply failed: {p.stderr.decode('utf-8', 'replace')[-500:]}")


def prepare_case(repo: Path, spec: dict) -> bytes:
    """Reproduce the benchmark's before-state + candidate patch inside a throwaway clone."""
    patch = B.make_patch(repo, spec)
    if spec.get("scenario") == "dirty_baseline":
        reset_clean(repo, spec["baseline_base"])
        ov = spec["baseline_overlay"]
        cmd = ["git", "-C", str(repo), "diff", ov["from"], ov["to"]]
        if ov.get("paths"):
            cmd += ["--", *ov["paths"]]
        ovp = subprocess.run(cmd, capture_output=True, timeout=60)
        if ovp.returncode != 0 or not ovp.stdout:
            raise RuntimeError("baseline overlay diff failed")
        apply_patch(repo, ovp.stdout)
        git(repo, "add", "-A")
        git(repo, "-c", "user.name=ocr-pilot", "-c", "user.email=ocr-pilot@local",
            "commit", "--no-gpg-sign", "-qm", "pilots: baseline overlay")
        reset_clean(repo, "HEAD")
    else:
        base_ref = spec["commit"] if spec["kind"] == "bad" else spec["parent"]
        reset_clean(repo, base_ref)
    apply_patch(repo, patch)
    return patch


def ocr_cmd(argv: list[str]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["OCR_HOME"] = str(OCR_HOME)
    return subprocess.run(argv, cwd=str(ROOT), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=300)


def main() -> int:
    RESULTS.mkdir(parents=True, exist_ok=True)
    ASSETS.mkdir(parents=True, exist_ok=True)
    docs = json.loads(CASES.read_text(encoding="utf-8"))
    meta_cases = []
    for idx, spec in enumerate(docs["cases"], 1):
        cid = spec["case_id"]
        opaque = f"p{idx:02d}"
        goal = NEUTRAL_GOALS[cid]
        raw = RESULTS / "raw" / opaque
        raw.mkdir(parents=True, exist_ok=True)
        (ASSETS / opaque).mkdir(parents=True, exist_ok=True)
        repo = B.ensure_repo(WORK, spec)
        patch = prepare_case(repo, spec)
        git(repo, "add", "-A")
        git(repo, "-c", "user.name=ocr-pilot", "-c", "user.email=ocr-pilot@local",
            "commit", "--no-gpg-sign", "-qm", "pilot: candidate change")
        sha = git(repo, "rev-parse", "HEAD").stdout.strip()
        parent = git(repo, "rev-parse", "HEAD^").stdout.strip()
        diff = git(repo, "show", "--format=", "--no-ext-diff", "--no-textconv", "--no-color", sha).stdout
        (raw / "diff.patch").write_text(diff, encoding="utf-8")
        pv = ocr_cmd([OCR, "delegate", "preview", "--repo", str(repo), "--commit", sha,
                      "--format", "json", "--background", goal])
        (raw / "preview.json").write_text(pv.stdout or "", encoding="utf-8")
        (raw / "preview.stderr.txt").write_text(pv.stderr or "", encoding="utf-8")
        if pv.returncode != 0:
            print(cid, "preview rc", pv.returncode, pv.stderr[-500:], flush=True)
            continue
        preview = json.loads(pv.stdout)
        paths = [x["path"] for x in preview.get("reviewable_files", [])]
        if paths:
            ru = ocr_cmd([OCR, "delegate", "rule", "--repo", str(repo), "--commit", sha, "--format", "json", *paths])
            (raw / "rules.json").write_text(ru.stdout or "", encoding="utf-8")
            (raw / "rules.stderr.txt").write_text(ru.stderr or "", encoding="utf-8")
            if ru.returncode != 0:
                print(cid, "rule rc", ru.returncode, ru.stderr[-500:], flush=True)
        meta_cases.append({
            "case_id": cid, "kind": spec["kind"], "scenario": spec.get("scenario", "standard"),
            "opaque_id": opaque, "language": spec["language"], "repo_name": spec["repo_name"], "goal": goal,
            "repo_path": str(repo), "commit": sha, "parent": parent,
            "patch_sha256": hashlib.sha256(patch).hexdigest(), "patch_bytes": len(patch),
            "preview": preview, "reviewable_paths": paths,
            "preview_json": str(raw / "preview.json"),
            "rules_json": str(raw / "rules.json") if paths else None,
            "diff_path": str(raw / "diff.patch"),
        })
        print(cid, "reviewable:", paths,
              "excluded:", [(x.get("path"), x.get("exclude_reason")) for x in preview.get("excluded_files", [])],
              flush=True)
    MANIFEST.write_text(json.dumps({"schema": "ocr-deepseek-delegation-inputs/v1", "cases": meta_cases},
                                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", MANIFEST)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

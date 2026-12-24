#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.15.1 samples_hash_version 严格白名单与内部字段一致性回归（含真实 CLI 拒绝）。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME / "tools"))
sys.path.insert(0, str(HOME / "tests"))

from test_freeze_integrity import _build_project  # noqa: E402


class VersionWhitelistAndConsistencyTests(unittest.TestCase):
    def test_compute_samples_hash_rejects_non_1_2_versions(self):
        from auditlib.freeze_integrity import compute_samples_hash
        from auditlib.core import AuditError
        for bad in (0, 3, 99, True, False, "2", -1, None):
            with self.subTest(bad=bad):
                with self.assertRaises(AuditError):
                    compute_samples_hash([], version=bad)  # type: ignore[arg-type]

    def test_version_99_3_and_non2_explicit_versions_with_v2_hash_rejected_cli(self):
        from auditlib.core import _canonical_hash
        from auditlib.boundary_eval import compute_boundary_coverage
        with tempfile.TemporaryDirectory() as td:
            ctx = _build_project(Path(td), cover_all=False)
            ev_p = ctx["adir"] / "evaluation.json"
            sf_p = ctx["adir"] / "scores.json"
            snap = {p: p.read_text(encoding="utf-8") for p in (ctx["es_p"], ctx["sc_p"], ev_p, sf_p)}
            es0 = json.loads(snap[ctx["es_p"]])

            variants = [
                ("v99_with_v2hash", 99, "v2"),
                ("v3_with_v2hash", 3, "v2"),
                ("v1_with_v2hash", 1, "v2"),
                ("v0_with_v2hash", 0, "v2"),
                ("vTrue_with_v2hash", True, "v2"),
                ("vStr2_with_v2hash", "2", "v2"),
                ("vNeg1_with_v2hash", -1, "v2"),
            ]
            for label, ver_val, hash_kind in variants:
                with self.subTest(variant=label):
                    for p, txt in snap.items():
                        p.write_text(txt, encoding="utf-8")
                    es = json.loads(json.dumps(es0))
                    for srow in es["samples"]:
                        if srow["rel"].endswith("main.md"):
                            srow["boundaries"] = sorted(set(srow.get("boundaries") or []) | {"max_size"})
                    es["boundary_labels"] = sorted({b for s in es["samples"] for b in (s.get("boundaries") or [])})
                    es["samples_hash_version"] = ver_val
                    # 攻击者按被改后的 samples 自算正确 v2 公式哈希（或 v1 公式），试图骗过校验
                    if hash_kind == "v2":
                        sh = _canonical_hash([
                            [s["rel"], s["sha256"], sorted(set(s.get("boundaries") or []))] for s in es["samples"]
                        ])
                    else:
                        sh = _canonical_hash([[s["rel"], s["sha256"]] for s in es["samples"]])
                    es["samples_hash"] = sh
                    ctx["es_p"].write_text(json.dumps(es, ensure_ascii=False, indent=2), encoding="utf-8")

                    new_bc = compute_boundary_coverage(
                        json.loads((ctx["adir"] / "acceptance.json").read_text(encoding="utf-8")), es["samples"]
                    )
                    sc = json.loads(snap[ctx["sc_p"]])
                    sc["output"]["evalset"]["samples_hash"] = sh
                    sc["output"]["boundary_coverage"] = new_bc
                    ctx["sc_p"].write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
                    ev = json.loads(snap[ev_p])
                    ev["evalset_hash"] = sh
                    ev["boundary_coverage"] = new_bc
                    ev_p.write_text(json.dumps(ev, ensure_ascii=False, indent=2), encoding="utf-8")
                    sf = json.loads(snap[sf_p])
                    sf["output"]["boundary_coverage"] = new_bc
                    sf_p.write_text(json.dumps(sf, ensure_ascii=False, indent=2), encoding="utf-8")

                    ps = ctx["run"]("score", "--slug", "app")
                    self.assertNotEqual(ps.returncode, 0, f"{label}: score 不得放行")
                    pv = ctx["run"]("validate", "--slug", "app")
                    self.assertEqual(pv.returncode, 1, f"{label}: validate 不得放行")
                    self.assertFalse(json.loads(pv.stdout)["valid"])
                    pe = ctx["run"]("evaluate", "--slug", "app", "--evalset", "main", "--results", str(ctx["rp"]), "--apply")
                    self.assertNotEqual(pe.returncode, 0, f"{label}: evaluate 不得放行")

            # 额外一致性：version=2 且 samples_hash 为真 v2 哈希，但 boundary_labels 或 count 与 samples 不一致 → 拒绝
            for field, bad_val in (("boundary_labels", ["empty_input"]), ("count", 999)):
                for p, txt in snap.items():
                    p.write_text(txt, encoding="utf-8")
                es = json.loads(json.dumps(es0))
                for srow in es["samples"]:
                    if srow["rel"].endswith("main.md"):
                        srow["boundaries"] = ["empty_input", "max_size"]
                sh = _canonical_hash([
                    [s["rel"], s["sha256"], sorted(set(s.get("boundaries") or []))] for s in es["samples"]
                ])
                es["samples_hash"] = sh
                es[field] = bad_val
                ctx["es_p"].write_text(json.dumps(es, ensure_ascii=False, indent=2), encoding="utf-8")
                pv = ctx["run"]("validate", "--slug", "app")
                self.assertEqual(pv.returncode, 1, f"{field} 不一致必须拒绝")
                self.assertFalse(json.loads(pv.stdout)["valid"])

    def test_official_evalset_v2_hash_equals_canonical_v2_formula(self):
        from auditlib.core import _canonical_hash
        with tempfile.TemporaryDirectory() as td:
            ctx = _build_project(Path(td), cover_all=True)
            es = json.loads(ctx["es_p"].read_text(encoding="utf-8"))
            self.assertEqual(es["samples_hash_version"], 2)
            formula_hash = _canonical_hash([
                [s["rel"], s["sha256"], sorted(set(s.get("boundaries") or []))] for s in es["samples"]
            ])
            self.assertEqual(es["samples_hash"], formula_hash, "官方 evalset v2 哈希必须严格等于规范 v2 公式")


if __name__ == "__main__":
    unittest.main()

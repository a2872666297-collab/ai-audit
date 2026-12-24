#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验收冻结哈希与固定样本集哈希的统一计算与内容复算（纯标准库，零第三方依赖）。

设计口径（向后兼容）：
- frozen_hash 公式与历史版本完全一致：frozen_core 仅取 template / template_name / criteria /
  level_anchors / sampling 五个键，boundary_requirements 非空时才加入该键。旧公式不改一个字节，
  新增的是「校验方从文件内容重算并与 frozen_hash 比对」，拦截手改 acceptance.json 但保留原哈希。
- samples_hash v2（新样本集显式写 samples_hash_version=2）覆盖 [rel, sha256, sorted(boundaries)]。
  版本判定严格白名单：仅整数 2（非 bool）走 v2；仅 None/缺省走 legacy_v1（仅覆盖 [rel, sha256]）；
  其余任何显式版本值（1、0、99、True、"2" 等）一律判 mismatch 拒绝，同时校验 count 与 boundary_labels 一致。
  已声明 boundary_requirements 时，evaluate、score、validate 一律拒绝 legacy_v1（防降级绕过），须升级 v2 重评。
安全边界说明（诚实口径）：与无密钥哈希链/未签名 git commit 同理，本机制拦截单侧或部分手改、旧哈希未同步、
版本混淆降级与内部字段不一致；若有人按公开公式离线构造与官方 evalset/evaluate 逐字节等价的全部产物文件，
等价于离线重跑官方确定性命令本身（防此类全量重算伪造需引入签名/HMAC 密钥，非本机制口径，不虚称可防）。
"""

from __future__ import annotations

from .core import AuditError, _canonical_hash

_CORE_KEYS = ("template", "template_name", "criteria", "level_anchors", "sampling")


def frozen_core_from(doc: dict) -> dict:
    """从 acceptance sheet（或 frozen_core）提取参与冻结哈希的核心字段。"""
    core = {k: doc[k] for k in _CORE_KEYS if k in doc}
    b = doc.get("boundary_requirements") or []
    if b:
        core["boundary_requirements"] = list(b)
    return core


def compute_frozen_hash(doc: dict) -> str:
    """按冻结公式计算 frozen_hash（与 cmd_acceptance 生成公式完全一致）。"""
    return _canonical_hash(frozen_core_from(doc))


def compute_samples_hash(samples: list, version: int = 2) -> str:
    """计算固定样本集哈希：仅允许 version=2（含 boundaries）或 version=1（兼容公式），其它值抛 AuditError。"""
    if isinstance(version, bool) or version not in (1, 2):
        raise AuditError(f"非法的 samples_hash 版本号（仅支持整数 1 或 2）: {version!r}")
    if version == 2:
        payload = [
            [s.get("rel"), s.get("sha256"), sorted({str(b) for b in (s.get("boundaries") or [])})]
            for s in (samples or [])
        ]
    else:
        payload = [[s.get("rel"), s.get("sha256")] for s in (samples or [])]
    return _canonical_hash(payload)


def evalset_hash_status(evalset: dict) -> tuple[str, str]:
    """按严格版本白名单复算并比对存储 samples_hash 与内部字段一致性。

    返回 (status, expected_hash)：status ∈ ok_v2 / legacy_v1 / mismatch。
    """
    samples = evalset.get("samples") or []
    stored = evalset.get("samples_hash")
    # 内部元数据一致性：即便自算了哈希，count / boundary_labels 与 samples 不一致也拒绝
    if "count" in evalset and evalset.get("count") != len(samples):
        return "mismatch", compute_samples_hash(samples, version=2)
    if "boundary_labels" in evalset:
        exp_labels = sorted({str(b) for s in samples for b in (s.get("boundaries") or [])})
        if evalset.get("boundary_labels") != exp_labels:
            return "mismatch", compute_samples_hash(samples, version=2)

    raw_ver = evalset.get("samples_hash_version")
    if raw_ver is None:
        exp = compute_samples_hash(samples, version=1)
        return ("legacy_v1", exp) if stored == exp else ("mismatch", exp)
    if isinstance(raw_ver, int) and not isinstance(raw_ver, bool) and raw_ver == 2:
        exp = compute_samples_hash(samples, version=2)
        return ("ok_v2", exp) if stored == exp else ("mismatch", exp)
    # 其它一切显式版本值（1/0/99/True/"2"/-1 等）一律视为非法版本拒绝，绝不回退放行
    return "mismatch", compute_samples_hash(samples, version=2)


def verify_freeze_inputs(acceptance: dict, evalset: dict, evalset_name: str) -> None:
    """cmd_evaluate 前置强校验（严格抛 AuditError，拒绝在已手改的冻结基准上继续评测）。"""
    fh = (acceptance or {}).get("frozen_hash")
    if isinstance(fh, str) and fh:
        try:
            actual = compute_frozen_hash(acceptance)
        except (AuditError, KeyError, TypeError) as exc:
            raise AuditError(f"acceptance.json 无法复算 frozen_hash（冻结结构不完整或非法）: {exc}") from exc
        if actual != fh:
            raise AuditError(
                "acceptance.json 的 frozen_hash 与文件内容复算不一致（冻结验收标准可能被手改）；"
                "如确需变更请用 acceptance --force --note \"原因\" 重新冻结后重新走 checklist/evalset/evaluate"
            )
    status, _ = evalset_hash_status(evalset)
    if status == "mismatch":
        raise AuditError(
            f"evalsets/{evalset_name}.json 的 samples_hash 与样本清单（含 boundaries 标签）复算不一致"
            "（固定样本集可能被手改）；请用 evalset --force 重建并重新 evaluate"
        )
    if status == "legacy_v1" and ((acceptance or {}).get("boundary_requirements") or []):
        raise AuditError(
            f"evalsets/{evalset_name}.json 为 v1 旧样本哈希（未绑定 boundaries 标签），不能用于已声明业务边界的新评测；"
            "请用 evalset --force 重建固定样本集（v2 哈希）后重新 evaluate"
        )


def freeze_integrity_issues(acceptance: dict, evalset: dict | None, name: str) -> tuple[list[str], list[str]]:
    """score/validate 的绑定校验侧问题收集（不抛异常，转成 errors/warnings 列表）。"""
    errors: list[str] = []
    warnings: list[str] = []
    fh = (acceptance or {}).get("frozen_hash") if isinstance(acceptance, dict) else None
    if isinstance(fh, str) and fh:
        try:
            ok = compute_frozen_hash(acceptance) == fh
        except (AuditError, KeyError, TypeError):
            ok = False
        if not ok:
            errors.append(
                "acceptance.json 的 frozen_hash 与文件内容复算不一致（冻结验收标准被手改，禁止绕过；"
                "请恢复原文件或用 acceptance --force 重新冻结后重走评测）"
            )
    if isinstance(evalset, dict):
        status, _ = evalset_hash_status(evalset)
        if status == "mismatch":
            errors.append(
                f"evalsets/{name}.json 的 samples_hash 与样本清单（含 boundaries 标签）复算不一致"
                "（禁止手改样本集 rel/sha256/boundaries 后沿用旧 samples_hash）"
            )
        elif status == "legacy_v1":
            if (acceptance or {}).get("boundary_requirements"):
                # 防降级绕过：已声明业务边界时 v1 不绑定 boundaries，必须升级为 v2 并重跑 evaluate，不能只告警
                errors.append(
                    f"evalsets/{name}.json 为 v1 旧样本哈希（未绑定 boundaries 标签），不能保护已声明的业务边界要求"
                    "（拒绝降级绕过）；请用 evalset --force 重建为 v2 样本集并重新 evaluate --apply"
                )
            else:
                warnings.append(
                    f"evalsets/{name}.json 为 v1 旧样本哈希（未绑定 boundaries 标签），建议用 evalset --force 重建并重新 evaluate"
                )
    return errors, warnings

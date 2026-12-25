# -*- coding: utf-8 -*-
"""图纸预审（layer audit）：建模之前，先把「每条线是什么」判清楚。

逐图层汇总 + 逐图元判定（role 已在读图时按 层名/线型/几何 给出 Claim）。
用途：
  * 看每个图层的功能类型：轮廓线 / 虚线 / 中心线 / 剖面线 / 尺寸标注 / 图框；
  * 抓「同层混合」（同一层里既有剖面线又有轮廓线）与「未定性」
    （默认按可见轮廓处理的图元 —— 这是最容易静默污染的）；
  * 输出可直接贴进报告的表。

入口：``python -m src.rebuild.inspect <dxf> --layers``
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .model import Drawing

# role.value → 给人看的类型名
ROLE_NAMES: dict[str, str] = {
    "visible": "轮廓线",
    "hidden": "虚线",
    "axis": "中心线",
    "hatch_lines": "剖面线",
    "hatch_boundary": "剖面线边界",
    "hatch_fill": "剖面填充",
    "break_line": "断裂线",
    "section_cut": "剖切线",
    "thin": "细实线",
    "unknown": "标注/尺寸附属",
}


@dataclass
class LayerAudit:
    layer: str
    linetype: str
    n: int
    roles: dict[str, int]
    methods: dict[str, int]
    tiers: dict[str, int]
    verdict: str
    mixed: bool = False
    guessed: int = 0      # 仍是「默认 guess=visible」的图元数

    def as_dict(self) -> dict:
        return dict(layer=self.layer, linetype=self.linetype, n=self.n,
                    roles=self.roles, methods=self.methods, tiers=self.tiers,
                    verdict=self.verdict, mixed=self.mixed, guessed=self.guessed)


def _tier_name(t) -> str:
    return str(getattr(t, "value", t))


def audit_layer(d: Drawing, layer: str) -> LayerAudit:
    evs = [e for e in d.evidence if e.layer == layer]
    roles = Counter(e.role.value for e in evs)
    methods = Counter(str(e.role.method) for e in evs)
    tiers = Counter(_tier_name(e.role.tier) for e in evs)
    lt = next((e.linetype for e in evs if e.linetype), "")
    guessed = sum(1 for e in evs
                  if e.role.method == "default" or str(e.role.tier) == "GUESS"
                  or _tier_name(e.role.tier) == "GUESS")
    mixed = len([r for r in roles if roles[r] > 0]) > 1

    rsum = dict(roles)
    sheet = set(getattr(d, "sheet_frame", None) or ())
    if sheet and evs and all(e.handle in sheet for e in evs):
        return LayerAudit(layer=layer, linetype=lt, n=len(evs), roles=rsum,
                          methods=dict(methods), tiers=dict(tiers),
                          verdict="图框（图纸外框，聚类前已摘）", mixed=mixed,
                          guessed=guessed)
    if set(rsum) == {"axis"}:
        verdict = "中心线 / 轴线"
    elif set(rsum) == {"hidden"}:
        verdict = "虚线（不可见轮廓）"
    elif set(rsum) <= {"unknown"}:
        verdict = "尺寸标注 / 引线附属（不参与轮廓）"
    elif set(rsum) == {"hatch_lines"}:
        verdict = "剖面线"
    elif set(rsum) == {"visible"}:
        verdict = "轮廓线"
    elif "hatch_lines" in rsum and "visible" in rsum:
        verdict = (f"混合：剖面线 {rsum.get('hatch_lines', 0)} 条 + "
                   f"轮廓线 {rsum.get('visible', 0)} 条（逐图元已分）")
    elif "hatch_lines" in rsum or "hatch_boundary" in rsum:
        verdict = "剖面线 + 其它（混合）"
    elif set(rsum) == {"visible", "hidden"}:
        verdict = "轮廓线 + 虚线"
    elif set(rsum) == {"axis", "visible"}:
        verdict = "中心线 + 轮廓线"
    else:
        verdict = "混合: " + ", ".join(
            f"{ROLE_NAMES.get(r, r)}×{c}" for r, c in rsum.items())
    return LayerAudit(layer=layer, linetype=lt, n=len(evs), roles=rsum,
                      methods=dict(methods), tiers=dict(tiers),
                      verdict=verdict, mixed=mixed, guessed=guessed)


def audit_drawing(d: Drawing) -> list[LayerAudit]:
    """逐图层审计；按图层名排序。附：图框（B 层）是读图阶段已识别摘除的。"""
    layers = sorted({e.layer for e in d.evidence})
    return [audit_layer(d, lay) for lay in layers]


def audit_report(d: Drawing) -> str:
    out = []
    out.append("=" * 78)
    out.append("图纸预审（layer audit）— 先判每条线是什么，再建模")
    out.append("=" * 78)
    out.append(f"{'层':<4}{'线型':<10}{'图元数':>6}  类型 / 结论")
    out.append("-" * 78)
    for a in audit_drawing(d):
        line = f"{a.layer:<4}{a.linetype:<10}{a.n:>6}  {a.verdict}"
        if a.guessed and not a.mixed:
            line += f"   ⚠ 其中 {a.guessed} 条仍是「默认当可见」未定性"
        if a.mixed:
            line += f"   ⚠ 同层混合"
        out.append(line)
    n_guess = sum(a.guessed for a in audit_drawing(d))
    out.append("-" * 78)
    out.append(f"图元合计 {len(d.evidence)} 条，文字 {len(d.texts)} 条。"
               f" 未定性（默认当可见轮廓）: {n_guess} 条。")
    return "\n".join(out)


def audit_json(d: Drawing) -> list[dict]:
    return [a.as_dict() for a in audit_drawing(d)]

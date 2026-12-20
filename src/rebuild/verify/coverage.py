# -*- coding: utf-8 -*-
"""覆盖率（ARCHITECTURE §6.3）。

分两个层次，阶段 0 只做前者：

1. **读取覆盖率**（本模块）：图纸里有多少图元被框架**读到并归位**了 ——
   有没有图元没进任何视图、有没有文字没被分类、有多少数值还只是"推测"。
   它是"图纸 → 理解"的覆盖。
2. **解释覆盖率**（阶段 3~4）：模型的每个特征能不能解释图纸里的图元、
   图纸里的每个图元能不能被某个特征解释（双向）。那需要特征树。

**为什么读取覆盖率现在就有用**：旧管线的失败模式之一是**静默丢弃**
（剖面标题整条丢、视图外图元不理）。丢弃是无声的，所以需要一把
"读到了百分之几"的尺子 —— 数字掉下去就是丢东西了。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..evidence.model import Drawing
from ..evidence.text_parser import TextKind
from ..model.claim import Tier
from ..model.questions import Question, QuestionList


@dataclass
class Coverage:
    """一张图纸的读取覆盖率。"""

    n_evidence: int = 0
    n_evidence_in_view: int = 0
    n_texts: int = 0
    n_texts_classified: int = 0
    n_dimensions: int = 0
    #: 逐 tier 的图元数（角色 Claim 的置信度分布）
    tier_hist: dict[str, int] = field(default_factory=dict)
    orphans: list[str] = field(default_factory=list)   # 没进任何视图的图元
    unparsed: list[str] = field(default_factory=list)  # 没分类的文字
    questions: QuestionList = field(default_factory=QuestionList)

    @property
    def evidence_ratio(self) -> float:
        return self.n_evidence_in_view / self.n_evidence if self.n_evidence else 1.0

    @property
    def text_ratio(self) -> float:
        return (self.n_texts_classified / self.n_texts) if self.n_texts else 1.0

    def summary(self) -> str:
        return (f"图元归位 {self.n_evidence_in_view}/{self.n_evidence}"
                f"（{self.evidence_ratio * 100:.1f}%）  "
                f"文字分类 {self.n_texts_classified}/{self.n_texts}"
                f"（{self.text_ratio * 100:.1f}%）  "
                f"标注 {self.n_dimensions} 条")


def coverage(d: Drawing) -> Coverage:
    """算读取覆盖率。孤儿图元与未分类文字一并列出（不静默）。"""
    c = Coverage(n_evidence=len(d.evidence), n_texts=len(d.texts),
                 n_dimensions=len(d.dimensions))

    assigned: set[str] = set()
    for v in d.views:
        assigned |= set(v.all_handles())

    for e in d.evidence:
        key = Tier(e.role.tier).name
        c.tier_hist[key] = c.tier_hist.get(key, 0) + 1
        if e.handle in assigned:
            c.n_evidence_in_view += 1
        else:
            c.orphans.append(str(e.handle))

    for t in d.texts:
        if t.kind in (TextKind.PLAIN, TextKind.UNKNOWN):
            c.unparsed.append(f"{t.handle}:{t.text[:20]}")
        else:
            c.n_texts_classified += 1

    if c.orphans:
        c.questions.add(Question(
            "图元未归入任何视图",
            f"{len(c.orphans)} 个图元不在任何视图内（前几个："
            + ", ".join(c.orphans[:5]) + "）",
            evidence=tuple(c.orphans[:5]),
        ))
    return c


@dataclass
class ExplainCoverage:
    """轮廓图元被特征引用（evidence）的比例 —— 解释覆盖率的下界。

    只数「特征 evidence 或参数 Claim 直接引用的 handle」；一个特征通常只引
    几个**决定性**图元（圆、层线、剖面标题），所以这个比例天然偏低，**不是**
    "丢了这么多"。它的用途是纵向对比：同一批图纸上这个数掉下去，说明新加的
    识别把图元消费掉却没有落到特征上（或引用被删）—— 是回归信号。
    """

    n_contours: int = 0
    n_referenced: int = 0
    by_role: dict[str, int] = field(default_factory=dict)

    @property
    def ratio(self) -> float:
        return (self.n_referenced / self.n_contours) if self.n_contours else 1.0

    def summary(self) -> str:
        return (f"轮廓图元被特征引用 {self.n_referenced}/{self.n_contours}"
                f"（{self.ratio * 100:.1f}%，下界）")


def explain_coverage(d: Drawing, part) -> ExplainCoverage:
    """算解释覆盖率的下界（见 ExplainCoverage docstring）。"""
    refs: set[str] = set()
    for f in part.features:
        for h in (f.evidence or ()):
            refs.add(str(h))
        for c in (f.params or {}).values():
            for h in (getattr(c, "evidence", None) or ()):
                refs.add(str(h))
    contours = []
    for e in d.evidence:
        kind = getattr(e.kind, "value", e.kind)
        if str(kind) != "edge":
            continue
        role = getattr(e.role, "value", e.role)
        role = getattr(role, "value", role)
        contours.append((str(e.handle), str(role)))
    cov = ExplainCoverage(n_contours=len(contours))
    for handle, role in contours:
        if handle in refs:
            cov.n_referenced += 1
        cov.by_role[role] = cov.by_role.get(role, 0) + 1
    return cov


def _view_levels(d, corr, dir_name: str) -> dict[float, float]:
    """立面视图里**可见水平层线**的累计长度：``z -> 长度``（模型坐标）。"""
    from ..model.geom2d import Line2
    out: dict[float, float] = {}
    for fr in corr.frames.values():
        if fr.v_axis == dir_name:
            view = next((v for v in d.views if v.id == fr.view_id), None)
            if view is None:
                continue
            for h in view.evidence:
                e = d.by_handle(h)
                if e is None or not isinstance(e.geom, Line2):
                    continue
                role = getattr(e.role, "value", None)
                role = getattr(role, "value", role)
                if str(role) != "visible":
                    continue
                g = e.geom
                z1, z2 = fr.v_to_model(g.start.y), fr.v_to_model(g.end.y)
                if abs(z1 - z2) > 1e-6:
                    continue                      # 不是水平线
                ln = abs(fr.u_to_model(g.end.x) - fr.u_to_model(g.start.x))
                key = round((z1 + z2) / 2.0, 1)
                out[key] = out.get(key, 0.0) + ln
        elif fr.u_axis == dir_name:
            view = next((v for v in d.views if v.id == fr.view_id), None)
            if view is None:
                continue
            for h in view.evidence:
                e = d.by_handle(h)
                if e is None or not isinstance(e.geom, Line2):
                    continue
                role = getattr(e.role, "value", None)
                role = getattr(role, "value", role)
                if str(role) != "visible":
                    continue
                g = e.geom
                z1, z2 = fr.u_to_model(g.start.x), fr.u_to_model(g.end.x)
                if abs(z1 - z2) > 1e-6:
                    continue
                ln = abs(fr.v_to_model(g.end.y) - fr.v_to_model(g.start.y))
                key = round((z1 + z2) / 2.0, 1)
                out[key] = out.get(key, 0.0) + ln
    return out


def _feature_levels(part, dir_name: str) -> set[float]:
    """特征树能解释的轴向坐标集合（基体/孔/凸台/腔的端点 + 圆角端点）。"""
    from ..model.geom import Vector3
    axes = {"x": Vector3(1, 0, 0), "y": Vector3(0, 1, 0), "z": Vector3(0, 0, 1)}
    axis = axes.get(dir_name)
    if axis is None:
        return set()
    out: set[float] = set()

    def add(z: float) -> None:
        out.add(round(float(z), 2))

    def span(f) -> tuple[float, float] | None:
        p = f.params or {}
        a = p.get("axial_at")
        if a is None:
            return None
        t0 = float(a.value)
        for k in ("depth", "height", "length"):
            if k in p:
                return t0, t0 + float(p[k].value)
        return None

    def base_top(f) -> float | None:
        p = f.params or {}
        if f.placement is None or "length" not in p:
            return None
        return f.placement.value.as_vector.dot(axis) + float(p["length"].value)

    for f in part.features:
        p = f.params or {}
        t = f.type.value
        if t == "base":
            if p.get("dir") is not None and p["dir"].value == dir_name \
                    and f.placement is not None:
                z0 = f.placement.value.as_vector.dot(axis)
                add(z0)
                add(z0 + float(p["length"].value))
        elif t in ("pocket", "hole", "boss"):
            ax = f.axis.value if (f.axis is not None and f.axis.value is not None) else None
            if t == "pocket" or ax is None or abs(ax.direction.dot(axis)) > 0.999:
                r = span(f)
                if r is not None:
                    add(r[0])
                    add(r[1])
        elif t == "fillet":
            r = float(p["radius"].value) if "radius" in p else 0.0
            mode = p.get("mode")
            mv = mode.value if mode is not None else None
            if mv == "end_round" or r <= 0 or not f.depends_on:
                continue
            dep = part.by_id(f.depends_on[0]) if hasattr(part, "by_id") else None
            if dep is None or dep.type.value != "base":
                continue
            top = base_top(dep)
            if top is None:
                continue
            if mv == "top_round":
                add(top)
                add(top - r)
            elif mv == "root":
                add(top)
                add(top + r)
        elif t == "chamfer":
            if not f.depends_on or "distance" not in p:
                continue
            dep = part.by_id(f.depends_on[0]) if hasattr(part, "by_id") else None
            if dep is None or dep.type.value != "base":
                continue
            top = base_top(dep)
            if top is None:
                continue
            c = float(p["distance"].value)
            add(top)
            add(top - c)
    return out


def unexplained_levels(d, corr, part, dir_name: str, *,
                       min_len: float = 1.0,
                       tol: float = 0.3) -> list[tuple[float, float]]:
    """可见水平层线里**特征树解释不了**的那些（按 z 排序，返回 (z, 累计长度)）。

    层线 = 立面视图里的水平实线。它们通常是某个顶面/台阶的边：特征树里若有
    对应的基体/腔/孔端点或圆角端点（±tol），就算被解释；对不上的层线是
    「图纸画了、模型没建」的直接证据（bracket 的 z=12/36 台面就是这样露出来的）。
    """
    levels = _view_levels(d, corr, dir_name)
    if any(f.type.value == "revolve" for f in part.features):
        # 回转体的母线自带所有层线；这个通道只面向"拉伸体 + 抬升区"的零件
        return []
    explained = _feature_levels(part, dir_name)
    out: list[tuple[float, float]] = []
    for z, ln in sorted(levels.items()):
        if ln < min_len:
            continue
        if any(abs(z - e) <= tol for e in explained):
            continue
        out.append((z, round(ln, 1)))
    return out


def coverage_report(c: Coverage) -> str:
    """人读的覆盖率报告。"""
    out = [
        "-" * 72,
        "读取覆盖率",
        "-" * 72,
        f"  {c.summary()}",
    ]
    if c.tier_hist:
        dist = "  ".join(f"{k}={v}" for k, v in sorted(c.tier_hist.items()))
        out.append(f"  角色依据分布  {dist}")
    if c.orphans:
        out.append(f"  ⚠ 未归位图元 {len(c.orphans)} 个："
                   + ", ".join(c.orphans[:8]))
    if c.unparsed:
        out.append(f"  未分类文字 {len(c.unparsed)} 条（纯文字/技术要求，"
                   "不含可抽信息属正常）：")
        for u in c.unparsed[:8]:
            out.append(f"    {u}")
    return "\n".join(out)

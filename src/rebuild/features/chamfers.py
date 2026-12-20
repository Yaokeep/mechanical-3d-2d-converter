# -*- coding: utf-8 -*-
"""基体顶边的 45° 倒角 —— 立视图里的一条 45° 斜线。

## 为什么要有它

倒角此前**完全没有识别器**（`FeatureType.CHAMFER` 只在 `emit/occ_builder.py`、
`emit/sw_builder.py` 与 `library.py` 里出现），图纸上的「C1 / 1×45°」顶边倒角
或只画斜线的倒角，全都不会建。

## 判据（严格，宁可漏）

立视图（高度轴 = 拉伸方向，水平轴 = 轮廓的 b1 或 b2）里的一条可见 LINE：

- 两端 Δu、Δz 的绝对值都 = c，c ∈ [CHAMFER_MIN, CHAMFER_MAX]；
- 方向 45° ± ANG_TOL_DEG；
- 高端点 z ≈ base_top（±TOP_TOL）；低端点落在轮廓直边 u_wall（±WALL_TOL）；
- 轮廓里在 u_wall 处有**直段**（等水平坐标的线段）—— 弧边倒角暂不做；
- c ≥ 0.5：小弧离散出来的 0.3~0.4mm 伪斜线挡掉（bracket 图实测 50 条）。

生成 `CHAMFER(distance=c, angle_deg=45, edges=[顶边中点])`，`depends_on=[base]`。

注意：`CHAMFER` 的 `edges` 是**棱上点**（见 `emit/occ_builder._edge_points`），
这里给的是该顶边在另一坐标方向的中点（不在角点上，避免选到多条棱被判歧义）。

两种立视图取向都认：`v_axis == 拉伸方向`（高度在 v）与 `u_axis == 拉伸方向`
（高度在 u，如 block_3view 的 V2 是 (y,z)、拉伸方向 y 落在 u 上）。
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from ..evidence.model import Role
from ..model.claim import Claim, Tier
from ..model.feature_tree import Feature, FeatureType
from ..model.geom import Point3
from ..model.geom2d import Line2, Profile2
from ..model.ids import FeatureId
from .library import mk_claim, profile_plane
from .recognizer import _PLANE_AXES

if TYPE_CHECKING:
    from ..evidence.dxf_reader import Drawing
    from ..views.correspondence import CorrespondenceResult
    from .recognizer import RecognizeReport

__all__ = ["top_edge_chamfers"]

#: 倒角尺寸范围（mm）——小于 0.5 的是弧离散的伪斜线
CHAMFER_MIN, CHAMFER_MAX = 0.5, 10.0
#: 45° 的方向容差（度）
ANG_TOL_DEG = 1.5
#: 高端点到 base_top 的容差（mm）
TOP_TOL = 0.15
#: 低端点到轮廓直边的容差（mm）
WALL_TOL = 0.25


def _walls(prof: Profile2, org_a: float, org_b: float, along: str,
           b1_axis: str) -> list[tuple[float, float, float]]:
    """轮廓里等水平坐标的直段：``(u_wall, 沿向 lo, 沿向 hi)``。"""
    out: list[tuple[float, float, float]] = []
    for s in prof.segments:
        if s.kind != "line":
            continue
        a1, c1 = org_a + s.p1.x, org_b + s.p1.y
        a2, c2 = org_a + s.p2.x, org_b + s.p2.y
        if along == b1_axis:            # 水平轴 = b1 ⇒ 墙是等 b1 的段
            if abs(a1 - a2) > 1e-6 or abs(c2 - c1) < 1e-6:
                continue
            out.append((a1, min(c1, c2), max(c1, c2)))
        else:                            # 水平轴 = b2 ⇒ 墙是等 b2 的段
            if abs(c1 - c2) > 1e-6 or abs(a2 - a1) < 1e-6:
                continue
            out.append((c1, min(a1, a2), max(a1, a2)))
    return out


def top_edge_chamfers(d: "Drawing", corr: "CorrespondenceResult", base: Feature,
                      rep: "RecognizeReport", plan=None) -> list[Feature]:
    """基体顶边的 45° 倒角（判据见模块 docstring）。

    ``plan``（HeightPlan）：给出多个顶面（基体顶 + 各抬升区顶 ``t_hi``）时，
    倒角可以发生在任一顶面上（凸台顶边也会被 C1 倒角）。
    """
    prof_c = base.params.get("profile")
    prof = prof_c.value if prof_c is not None else None
    dir_name = base.params["dir"].value if "dir" in base.params else None
    if not isinstance(prof, Profile2) or not isinstance(dir_name, str):
        return []
    b1_axis, b2_axis = _PLANE_AXES[dir_name]
    b1v, b2v = profile_plane(dir_name)
    axis_vec = b1v.cross(b2v)
    org = base.placement.value.as_vector
    org_t = org.dot(axis_vec)
    base_top = org_t + float(base.params["length"].value)
    org_a, org_b = org.dot(b1v), org.dot(b2v)
    # 倒角可能落在的顶面（模型坐标）：基体顶 + 抬升区顶
    tops = [base_top]
    if plan is not None:
        seen = {round(base_top, 3)}
        for z in (getattr(plan, "zones", None) or []):
            t = round(float(z.t_hi), 3)
            if t not in seen:
                seen.add(t)
                tops.append(float(z.t_hi))

    out: list[Feature] = []
    for fr in corr.frames.values():
        if fr.v_axis == dir_name:
            h_axis, height_is_v = fr.u_axis, True
        elif fr.u_axis == dir_name:
            h_axis, height_is_v = fr.v_axis, False
        else:
            continue
        if h_axis not in (b1_axis, b2_axis):
            continue
        walls = _walls(prof, org_a, org_b, h_axis, b1_axis)
        if not walls:
            continue
        view = next((v for v in d.views if v.id == fr.view_id), None)
        if view is None:
            continue
        for h in view.evidence:
            e = d.by_handle(h)
            if e is None or not isinstance(e.geom, Line2):
                continue
            if e.role.value != Role.VISIBLE:
                continue
            g = e.geom
            if height_is_v:
                u1, t1 = fr.u_to_model(g.start.x), fr.v_to_model(g.start.y)
                u2, t2 = fr.u_to_model(g.end.x), fr.v_to_model(g.end.y)
            else:
                u1, t1 = fr.v_to_model(g.start.y), fr.u_to_model(g.start.x)
                u2, t2 = fr.v_to_model(g.end.y), fr.u_to_model(g.end.x)
            du, dt = u2 - u1, t2 - t1
            c = abs(dt)
            if not (CHAMFER_MIN <= c <= CHAMFER_MAX):
                continue
            if abs(abs(du) - c) > c * math.tan(math.radians(ANG_TOL_DEG)) + 1e-6:
                continue
            if t1 >= t2:
                hi_u, hi_t, lo_u, lo_t = u1, t1, u2, t2
            else:
                hi_u, hi_t, lo_u, lo_t = u2, t2, u1, t1
            top = next((t for t in tops if abs(hi_t - t) <= TOP_TOL), None)
            if top is None:
                continue
            wall = next((w for w in walls if abs(w[0] - lo_u) <= WALL_TOL), None)
            if wall is None:
                continue
            u_wall, w0, w1 = wall
            if abs(hi_u - lo_u) > c + 0.1:
                continue
            mid = (w0 + w1) / 2.0
            if h_axis == b1_axis:
                b1c, b2c = u_wall, mid
            else:
                b1c, b2c = mid, u_wall
            p = (org + b1v * b1c + b2v * b2c
                 + axis_vec * (top - org_t))
            point = Point3(p.x, p.y, p.z)
            ev = (str(h),)
            out.append(Feature(
                id=FeatureId(-1),
                type=Claim(FeatureType.CHAMFER, "projection:top_edge_chamfer",
                           Tier.PROJECTION, ev),
                params={
                    "distance": mk_claim(c, "projection:top_edge_chamfer",
                                         Tier.PROJECTION, ev),
                    "angle_deg": mk_claim(45.0, "projection:top_edge_chamfer",
                                          Tier.PROJECTION, ev),
                    "edges": mk_claim((point,), "projection:top_edge_chamfer",
                                      Tier.PROJECTION, ev),
                },
                depends_on=[base.id],
                source_view=fr.view_id,
                evidence=list(ev),
            ))
    return out

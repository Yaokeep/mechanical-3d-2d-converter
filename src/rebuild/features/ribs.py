# -*- coding: utf-8 -*-
"""水平凸台上的「筋/台」（rib）—— 与凸台同高同长的矩形台 + 顶缘 R 圆角。

## 证据（bracket 三视图，实测）

- V1（u=x, v=z）：凸台顶 z=36 上有**可见层线** run `[188.42, 193.3]`，run 的一端
  压在凸台轴坐标上（轴线 x=193.3）；run 是台面顶平的切线边。
- V2（u=y, v=z）：凸台两端 y=141.05/161.05 处有 **r3 弧**（圆角矩形的角），
  弧心 (144.05, 33) / (158.05, 33)：R = 凸台顶 − 弧心 z = 3，弧心到端面 = R。
- 逐点判内外（compare_detail --at）：缺的是凸台圆柱 ↔ 外接盒之间的**薄楔**
  （(188.5,155.1,13) 基准 IN、重建 OUT），盒本身大部分与凸台/圆盘重叠。

## 几何

台体 = 矩形（垂直于凸台轴的坐标 `[run.lo − R, 凸台轴]`、凸台轴向 `[t0, t0+h]`），
沿 z 从 `轴 z − R` 拉到 `轴 z + R`。顶缘圆角 R 只倒「x_lo 边 + 两条 y 边」
（x_hi 边与凸台圆柱相切，不倒）。底缘与盘壁的凹圆角（R28.5 环面）另做。
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from ..evidence.model import Role
from ..model.claim import Claim, Tier
from ..model.feature_tree import Feature, FeatureType
from ..model.geom import Point3
from ..model.geom2d import Point2, Profile2, ProfileSeg2
from ..model.ids import FeatureId
from .library import axis_from_point, ir_point, mk_claim
from .roundovers import _level_runs

if TYPE_CHECKING:
    from ..evidence.dxf_reader import Drawing
    from ..views.correspondence import CorrespondenceResult
    from .recognizer import RecognizeReport

__all__ = ["boss_ribs"]

#: 圆角半径范围（mm）
RIB_R_MIN, RIB_R_MAX = 0.8, 8.0
#: run 端与凸台轴的对齐容差（mm）
RIB_AXIS_TOL = 0.8
#: 台面最小宽度（mm）
RIB_MIN_WIDTH = 1.0
#: 角弧的角跨度要求（度）—— 圆角矩形的角是 ~90°
RIB_ARC_MIN, RIB_ARC_MAX = 50.0, 130.0


def _coverage(items: list[tuple[float, float, str]]) -> float:
    """弧区间的角度并集长度（度）；items = [(a0, a1, handle)]。"""
    ivs = sorted((a, b) for a, b, _ in items)
    total = 0.0
    cur_a = cur_b = None
    for a, b in ivs:
        if cur_b is None:
            cur_a, cur_b = a, b
        elif a <= cur_b + 0.05:
            cur_b = max(cur_b, b)
        else:
            total += cur_b - cur_a
            cur_a, cur_b = a, b
    if cur_b is not None:
        total += cur_b - cur_a
    return total


def _dir_name_of(vec) -> str | None:
    for name, x, y, z in (("x", 1.0, 0.0, 0.0), ("y", 0.0, 1.0, 0.0),
                          ("z", 0.0, 0.0, 1.0)):
        if abs(vec.x * x + vec.y * y + vec.z * z) > 0.999:
            return name
    return None


def boss_ribs(d: "Drawing", corr: "CorrespondenceResult",
              part, rep: "RecognizeReport") -> list[Feature]:
    """水平凸台旁的矩形台（判据见模块 docstring）。"""
    from ..model.geom2d import Arc2

    out: list[Feature] = []
    for f in part.features:
        if f.type.value != FeatureType.BOSS.value or f.axis is None:
            continue
        ax = f.axis.value
        o, dv = ax.origin, ax.direction
        dir_name = _dir_name_of(dv)
        if dir_name not in ("x", "y"):
            continue                                  # 只做水平凸台
        p = f.params or {}
        if not all(k in p for k in ("radius", "axial_at", "height")):
            continue
        R = float(p["radius"].value)
        t0 = float(p["axial_at"].value)
        h = float(p["height"].value)
        other = "y" if dir_name == "x" else "x"
        axis_other = o.y if other == "y" else o.x
        z_top = o.z + R
        # 立面：u=other, v=z（看得到层线）
        fe = next((fr for fr in corr.frames.values()
                   if fr.v_axis == "z" and fr.u_axis == other), None)
        if fe is None:
            continue
        runs = [r for r in _level_runs(d, fe, other, z_top)
                if r.span >= RIB_MIN_WIDTH and abs(r.hi - axis_other) <= RIB_AXIS_TOL]
        if not runs:
            continue
        run = max(runs, key=lambda r: r.span)
        # 端视图：u=凸台轴向, v=z —— 找角弧定 R
        fs = next((fr for fr in corr.frames.values()
                   if fr.v_axis == "z" and fr.u_axis == dir_name), None)
        if fs is None:
            continue
        view = next((v for v in d.views if v.id == fs.view_id), None)
        if view is None:
            continue
        # 角弧常被 HLR 按切点切成几段（bracket 是 45°+45°）：按圆心聚簇、角度并集
        groups: dict[tuple[float, float], list[tuple[float, float, str]]] = {}
        r_by_group: dict[tuple[float, float], float] = {}
        for hh in view.evidence:
            e = d.by_handle(hh)
            if e is None or not isinstance(e.geom, Arc2):
                continue
            role = getattr(e.role, "value", None)
            role = getattr(role, "value", role)
            if str(role) != "visible":
                continue
            g = e.geom
            cy, cz = fs.u_to_model(g.center.x), fs.v_to_model(g.center.y)
            r = z_top - cz
            if not (RIB_R_MIN <= r <= RIB_R_MAX):
                continue
            if not (abs(cy - (t0 + r)) <= 0.5 or abs(cy - (t0 + h - r)) <= 0.5):
                continue
            key = (round(cy, 1), round(cz, 1))
            a0 = math.degrees(min(g.start_angle, g.end_angle))
            a1 = math.degrees(max(g.start_angle, g.end_angle))
            groups.setdefault(key, []).append((a0, a1, str(hh)))
            r_by_group[key] = r
        if not groups:
            continue
        key = max(groups, key=lambda k: _coverage(groups[k]))
        total = _coverage(groups[key])
        if not (RIB_ARC_MIN <= total <= RIB_ARC_MAX):
            continue
        r_arc = r_by_group[key]
        arc_handle = groups[key][0][2]
        x_lo = run.lo - r_arc
        x_hi = axis_other
        if x_hi - x_lo < RIB_MIN_WIDTH:
            continue
        # 矩形（在 (other, dir_name) 平面）：other ∈ [x_lo, x_hi]，轴向 ∈ [t0, t0+h]
        def pt(oa: float, ob: float) -> Point2:
            if dir_name == "y":
                return Point2(oa, ob)             # (x, y)
            return Point2(ob, oa)                 # (y, x) → 存 (x, y) 时 x=轴向
        if dir_name == "y":
            corners = [pt(x_lo, t0), pt(x_hi, t0), pt(x_hi, t0 + h), pt(x_lo, t0 + h)]
        else:
            corners = [pt(x_lo, t0), pt(x_hi, t0), pt(x_hi, t0 + h), pt(x_lo, t0 + h)]
        segs = tuple(ProfileSeg2("line", corners[i], corners[(i + 1) % 4])
                     for i in range(4))
        prof = Profile2(segments=segs)
        z0 = o.z - R
        origin = ir_point(Point3(0.0, 0.0, 0.0), "z", 0.0, 0.0, z0)
        ev = tuple(dict.fromkeys(list(run.handles) + [arc_handle]
                                 + list(f.evidence[:1])))
        rib = Feature(
            id=FeatureId(-1),
            type=Claim(FeatureType.BASE, "projection:boss_rib", Tier.PROJECTION, ev),
            params={
                "dir": mk_claim("z", "projection:boss_rib", Tier.PROJECTION, ev),
                "length": mk_claim(2.0 * R, "projection:boss_rib", Tier.PROJECTION, ev),
                "profile": Claim(prof, "projection:boss_rib_contour",
                                 Tier.PROJECTION, ev),
                "origin": mk_claim(origin, "projection:boss_rib", Tier.PROJECTION, ev),
            },
            placement=Claim(origin, "projection:boss_rib", Tier.PROJECTION, ev),
            source_view=fe.view_id, evidence=list(ev),
        )
        # 只切到台体下半的腔/缺口必须先切（月牙缺口 2..24），台体再补上来；
        # 贯穿台体整个高度的（张缝 1.8..46）则要在台体之后切（槽穿过台体）。
        deps: list[int] = []
        bx0 = min(c.x for c in corners)
        bx1 = max(c.x for c in corners)
        by0 = min(c.y for c in corners)
        by1 = max(c.y for c in corners)
        for g in part.features:
            if g.type.value != FeatureType.POCKET.value:
                continue
            gp = g.params or {}
            a, dpt = gp.get("axial_at"), gp.get("depth")
            if a is None or dpt is None:
                continue
            if float(a.value) + float(dpt.value) >= z_top - 0.5:
                continue
            pc = gp.get("profile")
            pv = pc.value if pc is not None else None
            if not isinstance(pv, Profile2):
                continue
            xs = [q.x for s in pv.segments for q in (s.p1, s.p2)]
            ys = [q.y for s in pv.segments for q in (s.p1, s.p2)]
            if max(xs) < bx0 or min(xs) > bx1 or max(ys) < by0 or min(ys) > by1:
                continue
            deps.append(int(g.id))
        rib.depends_on = deps
        # 顶缘圆角：倒 x_lo 边（seg3）与两条 y 边（seg0/seg2）；x_hi 边与凸台相切
        top = Feature(
            id=FeatureId(-1),
            type=Claim(FeatureType.FILLET, "projection:boss_rib_top_round",
                       Tier.PROJECTION, ev),
            params={
                "radius": mk_claim(r_arc, "projection:boss_rib_top_round",
                                   Tier.PROJECTION, ev),
                "mode": mk_claim("top_round", "projection:boss_rib_top_round",
                                 Tier.PROJECTION, ev),
                "segments": mk_claim((0, 2, 3), "projection:boss_rib_top_round",
                                     Tier.PROJECTION, ev),
            },
            placement=Claim(origin, "projection:boss_rib_top_round",
                            Tier.PROJECTION, ev),
            depends_on=[rib.id],
            source_view=fe.view_id, evidence=list(ev),
        )
        # 调用方按「rib 先、fillet 后」的顺序分配 id，并把 fillet 的 depends_on
        # 从占位 -1 改成 rib 的实际 id（见 recognizer 的写回循环）。
        out.append(rib)
        out.append(top)
        # 底缘圆角（v0.6.83）：与顶缘同段号，mode=bottom_round（刀向下扫）
        bottom = Feature(
            id=FeatureId(-1),
            type=Claim(FeatureType.FILLET, "projection:boss_rib_bottom_round",
                       Tier.PROJECTION, ev),
            params={
                "radius": mk_claim(r_arc, "projection:boss_rib_bottom_round",
                                   Tier.PROJECTION, ev),
                "mode": mk_claim("bottom_round",
                                 "projection:boss_rib_bottom_round",
                                 Tier.PROJECTION, ev),
                "segments": mk_claim((0, 2, 3), "projection:boss_rib_bottom_round",
                                     Tier.PROJECTION, ev),
            },
            placement=Claim(origin, "projection:boss_rib_bottom_round",
                            Tier.PROJECTION, ev),
            depends_on=[rib.id],
            source_view=fe.view_id, evidence=list(ev),
        )
        out.append(bottom)
        # ⚠ 角球（corner_ball）试过（v0.6.86）—— **不建**：gold 的角不是「角隅盒−球」。
        # 验收的点探针 挂耳点 (145.57,9.38,31.35) gold = (185.67,160.48,33.35) drg
        # 期望 IN：它在球外（距球心 3.64 > 3）却仍是材料 ⇒ gold 的角保留了两条
        # 圆角柱面交出的材料，不是被球削掉的；我们的 ball 一砍就把这点切没了
        # （acceptance 挂耳点 IN→OUT）。compare_detail 里 Sphere ×2 的"位置匹配"
        # 只说明面在、不说明材料对。发射器的 corner_ball 模式保留（形态另议）。
        # 台体底面与盘壁的内角凹圆角（R = 盘壁 + r；gold 是 R28.5 环面）：
        # 找「圆过台体角点」的基体圆弧（盘），绕其轴在台体 y 跨度内补一圈。
        for g in part.features:
            if g.type.value != FeatureType.BASE.value or g.id == rib.id:
                continue
            pc = (g.params or {}).get("profile")
            pv = pc.value if pc is not None else None
            if not isinstance(pv, Profile2):
                continue
            arcs = [s for s in pv.segments if s.kind == "arc" and s.center is not None]
            if not arcs:
                continue
            c = arcs[0].center
            rad = float(arcs[0].radius)
            if rad <= r_arc:
                continue
            corners_x = [q.x for q in (Point2(bx0, by0), Point2(bx1, by0),
                                       Point2(bx1, by1), Point2(bx0, by1))]
            # 台体的外角（远离凸台轴的那两个）应落在盘壁上
            d_y = abs(by0 - c.y)
            if d_y >= rad:
                continue
            if abs(math.hypot(x_lo - c.x, d_y) - rad) > 0.6:
                continue
            half = math.degrees(math.asin(min(1.0, d_y / rad)))
            center = ir_point(Point3(0.0, 0.0, 0.0), "z", c.x, c.y, z0)
            rtheta = (-half, half)
            # 回转刀裁进台体范围（(x0,x1,y0,y1,z0,z1)）——不然圆角外缘会伸出
            # 台体 y 端面 1.17mm（θ=23° 时半径 28.5 的外缘 = ±11.17）。
            clip_box = ((x_lo, x_hi, t0, t0 + h, z0 - r_arc, z_top)
                        if dir_name == "y"
                        else (t0, t0 + h, x_lo, x_hi, z0 - r_arc, z_top))
            root = Feature(
                id=FeatureId(-1),
                type=Claim(FeatureType.FILLET, "projection:boss_rib_root_round",
                           Tier.PROJECTION, ev),
                params={
                    "radius": mk_claim(r_arc, "projection:boss_rib_root_round",
                                       Tier.PROJECTION, ev),
                    "mode": mk_claim("root", "projection:boss_rib_root_round",
                                     Tier.PROJECTION, ev),
                    "below": mk_claim(True, "projection:boss_rib_root_round",
                                      Tier.PROJECTION, ev),
                    "wall_r": mk_claim(rad, "projection:boss_rib_root_round",
                                       Tier.PROJECTION, ev),
                    "theta_deg": mk_claim(rtheta,
                                          "projection:boss_rib_root_round",
                                          Tier.PROJECTION, ev),
                    "clip": mk_claim(clip_box, "projection:boss_rib_root_round",
                                     Tier.PROJECTION, ev),
                },
                placement=Claim(axis_from_point(center, "z"),
                                "projection:boss_rib_root_round",
                                Tier.PROJECTION, ev),
                depends_on=[rib.id],
                source_view=fe.view_id, evidence=list(ev),
            )
            out.append(root)
            break
    return out

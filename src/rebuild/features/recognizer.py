# -*- coding: utf-8 -*-
"""特征识别 —— 证据 + 对应 + 约定 ⇒ 特征树（ARCHITECTURE §6.3、阶段 3）。

## 本模块的立场：**只认有依据的特征，认不出的如实留着**

旧管线是"先造几何、再反推特征"（`dxf_to_sw_features.py` 从 CSG 结果切片
反推）—— 等于把烧掉的信息再猜一遍。这里是反的：先把**说得清依据的**特征
装进树，每一条都带 evidence 与 tier；说不清的地方变成 ``OpenQuestion``，
由覆盖率的缺口说话（未解释的图元有多少，report 里看得见）。

于是"这个零件重建得对不对"变成可查的问题：**特征树解释了哪些图元、
没解释哪些、每个数字的依据是什么。**

## 三路来源，按可信度参与 merge

1. **剖面标题**（ANNOTATED，最硬）——「B—B 横剖 x=121.89（穿 r25.5 孔轴）」
   直接给出"这里有一条沿 Z 的孔轴，半径 25.5"
2. **跨视图对应**（PROJECTION）—— 一个视图里的圆 + 正交视图里的轮廓对
   ⇒ ``CylinderHint``（圆柱，含长度与"孔还是凸台"）
3. **约定**（CONVENTION）—— 阵列/螺纹/对称面

同一特征被多路说中时**不挑一个丢一个**：值取高 tier，其余进备选、
证据合并（§3 原则二）。bracket 上正是这样：B—B 的 r25.5 与俯视图的
r25.5 圆说的是同一个凸台，合并后证据有两条。

## 不做的事（写下来是为了以后别顺手加）

- **环提取不在本模块里**（2026-10-07 起已接线）：轮廓环是独立的证据通道
  ``views/ring.py``（旧管线"边图→封闭环"那块的最重分量），本模块只负责
  把它换算成发射器契约挂到基体上；**提到环就按环建基体**，提不到才退回
  视图包围盒近似（并如实报一条待确认）
- **不把"未注圆角"塞进特征树**：那是全局技术条件，不是可定位的特征。
  它已经在约定层（``simplification.fillets``）报出来了，重复一遍只会
  让发射器收到建不出来的特征
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..evidence.model import Role
from ..model.claim import Claim, Tier
from ..model.feature_tree import Feature, FeatureType, Part, SymmetryOp
from ..model.geom import Axis3, Point3, Vector3
from ..model.geom2d import Point2, Profile2, ProfileSeg2, profile_span
from ..model.ids import FeatureId
from ..model.questions import OpenQuestion, Question, QuestionList
from ..views.correspondence import (MATCH_TOL, CorrespondenceResult,
                                    CylinderHint, ViewFrame)
from ..views.ring import extract_ring
from .library import ir_point, mk_claim, profile_plane
from .solver import Conflict, SolveReport, merge_with_conflict, solve

if TYPE_CHECKING:
    from ..evidence.brief import UserBrief
    from .brief_apply import BriefApplyReport
    from .callouts import CalloutBindings, HoleBinding
    from .height_zones import HeightPlan
    from .revolve import RevolvePlan

#: 两条轴"是同一条"的判据：垂直距离 + 方向夹角
AXIS_POS_TOL = 0.6       # mm
AXIS_DIR_TOL = 1e-3      # 方向余弦差（轴向必须几乎一致）

#: 拉伸方向 → 轮廓平面的两个模型轴（与 ``library.profile_plane`` 同一张表）
_PLANE_AXES: dict[str, tuple[str, str]] = {
    "x": ("y", "z"), "y": ("z", "x"), "z": ("x", "y")}

#: 基体外轮廓环的**跨度覆盖率**下限：环的几何 bbox 必须铺满轮廓跨度。
#: ring.py 自身的 0.75 门控只保证"这个环像外轮廓"，应付不了"内部子环"：
#: 实测 PF60K 的 V1 提出一个 48 段台阶区子环，覆盖率 1.00×0.76 恰好过门，
#: 基体因此丢 24% 高度（体积 −31.4% → −71.5%）。真外轮廓在四张验证图上
#: 全是 1.00×1.00，空隙干净，0.98 只是留出浮点与出图抖动。
RING_SPAN_MIN = 0.98

#: 轮廓视图选择（P1-B）：最薄方向的轮廓视图若恰好是**包围盒矩形**
#: （环面积 / 环 bbox 面积 的缺口 ≤ 0.5%），它没有携带任何形状信息——
#: "看不见的正是拉伸方向"这条启发式在该件上失效（实测「轴测量」：
#: x 跨度 40 最薄，但左视图 V2 的环 2640.00 = 44×60 恰好是包围盒，
#: 沿 x 拉伸得到纯包围盒棱柱，bbox 比金值大 +20/+116）。切换要求
#: 候选视图的非矩形度 ≥ 10%（有值得相信的形状），否则维持原判。
PROFILE_RECT_EPS = 0.005
PROFILE_SWITCH_MIN = 0.10


def _dirs_parallel(a: Vector3, b: Vector3) -> bool:
    return max(abs(a.x - b.x), abs(a.y - b.y), abs(a.z - b.z)) < AXIS_DIR_TOL


def _dirs_parallel_either_way(a: Vector3, b: Vector3) -> bool:
    """同一条直线（方向可反）。识别的轴朝向由证据定，正负号不作区分。"""
    return _dirs_parallel(a, b) or _dirs_parallel(
        a, Vector3(-b.x, -b.y, -b.z))


def axis_distance(a: Axis3, b: Axis3) -> float | None:
    """两条平行轴的垂直距离；不平行返回 None。

    点线距离用叉积：``|(p2−p1) × d| / |d|``（d 已归一）。
    """
    if not _dirs_parallel(a.direction, b.direction):
        return None
    v = b.origin - a.origin
    cross = v.cross(a.direction)
    return cross.norm


@dataclass
class RecognizeReport:
    """识别过程的可读输出（report.py 消费）。"""

    part: Part
    questions: QuestionList = field(default_factory=QuestionList)
    notes: list[str] = field(default_factory=list)
    #: 同一参数两路"硬依据"对不上（§6.2 说的"图纸自相矛盾"）
    conflicts: list[Conflict] = field(default_factory=list)
    #: 求解报告（``recognize`` 末尾自动跑一次；单独调 ``solve`` 则为 None）
    solved: SolveReport | None = None
    #: 回转体检测的产出（``revolve.detect_revolve``；None = 非回转体）。
    #: 基体已换成 REVOLVE 时，附属体（方料/键槽）与消解材料也在这里。
    revolve: "RevolvePlan | None" = None
    #: 高度分解的产出（``height_zones.decompose``；None = 未分解）。
    #: 成立时基体的 ``length`` 已被改短（降到最低公共顶面），材料总跨度
    #: 以 ``zones.span()`` 为准 —— ``derive_through`` 必须照它判通孔。
    zones: "HeightPlan | None" = None
    #: 用户 brief（``evidence.brief.UserBrief``；None = 纯图纸输入）
    brief: "UserBrief | None" = None
    #: brief 落地账本（``features.brief_apply.BriefApplyReport``）；
    #: None = 没有 brief。**不是**"brief 没改动"——后者是空账本
    brief_apply: "BriefApplyReport | None" = None

    def describe(self) -> str:
        lines = [f"识别出 {len(self.part.features)} 个特征"]
        for f in self.part.features:
            lines.append(f"  #{f.id} {f.type.value} "
                         f"依据 {f.type.method} <{f.type.tier.name}> "
                         f"图元 {len(f.evidence)} 项")
        lines.extend("  " + n for n in self.notes)
        if self.solved is not None:
            lines.append("  —— 求解 ——")
            lines.extend("  " + ln for ln in
                         self.solved.describe(questions=False).splitlines())
        if self.questions:
            lines.append(f"  待确认 {len(self.questions)} 项")
            lines.extend("    " + str(q) for q in self.questions)
        return "\n".join(lines)


# ---- 1) 基体 ----

def _extents(frames) -> dict[str, float]:
    """各模型轴上的零件总跨度（断裂视图的轴不参与）。

    ⚠ 取**各视图自身跨度的最大值**，不是所有视图 abs 区间的并集（v0.6.95）：
    不同视图的同一根模型轴，图纸给出的是各自坐标系下的数 —— 布局平移
    （俯视图画在主视图下方等）会让它们的绝对值错开。实测 GB 例图 DR-01：
    右视图 y=121.5..133.5、俯视图 y=99.5..111.5（都长 12）—— 并集算出
    max−min = 34 ⇒ 基体沿 y 拉伸 34（真值 12）。
    """
    out: dict[str, float] = {}
    for a in "xyz":
        spans = [f.model_span(a) for f in frames.values()]
        spans = [s for s in spans if s is not None]
        if spans:
            out[a] = max(s[1] - s[0] for s in spans)
    return out


def _outer_circle(corr: CorrespondenceResult, frame: ViewFrame) -> CylinderHint | None:
    """单视图里"顶到图面外沿"的那个圆 —— 它是**基体的外轮廓**，不是特征。

    判据只有一条：直径 = 图面跨度（容差 2%）。不做同心性检查 ——
    单视图里所有圆的轴都是图面法向，本来就同轴。
    """
    span = max(frame.u_span[1] - frame.u_span[0],
               frame.v_span[1] - frame.v_span[0])
    best: CylinderHint | None = None
    for c in corr.cylinders():
        h = c.mapping.value
        if not isinstance(h, CylinderHint):
            continue
        if abs(h.radius * 2.0 - span) > max(1.0, 0.02 * span):
            continue
        if best is None or h.radius > best.radius:
            best = h
    return best


def guess_single_depth(corr: CorrespondenceResult, frame: ViewFrame
                       ) -> tuple[float, str, tuple[float, ...]]:
    """单视图的**厚度猜测** —— 返回 (值, 依据串, 备选值)。

    图纸只画了一个视图 ⇒ 垂直于图面的那一维**图上不存在**，任何数值都是
    猜的。这里沿用旧管线 ``dxf_to_3d_general.py`` 的三档启发式（原样照抄，
    因为三个单视图回归基线正是它给出的）：

        估算深度（:7598）:  depth = 最大孔径×4 或 图面跨度×0.3，再 max(·, 10)
        圆形主体修正(:8759):  外轮廓是圆且半径<100 ⇒ depth = max(depth×0.15, 10)

    实测复现：plate_100x60 → 20、l_bracket → 18、flange_d80 → 24，
    与 ``run_simple_regression.py`` 的金值逐位相同。

    **降级成 GUESS 是本框架与旧管线的全部差别**：旧管线把这个数当成
    ``projection`` 直接发射，调用方无从分辨"量出来的"与"编出来的"；
    这里它是 ``Tier.GUESS``，备选值一并列出，并由调用方报成拦路待确认项。
    """
    radii = [c.mapping.value.radius for c in corr.cylinders()
             if isinstance(c.mapping.value, CylinderHint)]
    max_r = max(radii) if radii else 0.0
    span = max(frame.u_span[1] - frame.u_span[0],
               frame.v_span[1] - frame.v_span[0])
    if max_r > 0:
        base, method = max_r * 4.0, "guess:max_hole_dia_x4"
        alts = (round(span * 0.3, 3), 10.0)
    else:
        base, method = span * 0.3, "guess:view_span_x0.3"
        alts = (10.0,)
    # 外轮廓是圆 ⇒ 圆形零件，实测该档才是基线值
    outer = _outer_circle(corr, frame)
    circular = outer is not None and outer.radius < 100.0
    depth = max(base, 10.0)
    if circular:
        depth = max(depth * 0.15, 10.0)
        method += "+circular_body_x0.15"
    depth = round(depth, 6)
    # 备选里不能重复主值（``Claim`` 会拒绝），圆形零件取 0.15 档后
    # 恰好与主值撞车是常态（24 = 160×0.15 而 24 也在备选里）
    return depth, method, tuple(a for a in alts if abs(a - depth) > 1e-9)


def _revolve_base(dir_name: str, radius: float, length: float, centre: Point3,
                  ev: tuple, source_view: str, method: str,
                  dir_claim: Claim | None = None) -> Feature:
    """圆轮廓的基体 = **回转体**（法兰/盘/套），不是棱柱。

    ``radius_profile`` 按 ``library`` 的 REVOLVE 契约给：``[(沿轴坐标, 半径)]``，
    整圆柱就是一条水平母线（两点的闭合由发射器补轴段，见 occ_builder）。
    """
    return Feature(
        id=FeatureId(0),
        type=Claim(FeatureType.REVOLVE, method, Tier.PROJECTION, evidence=ev),
        params={
            "dir": dir_claim or Claim(dir_name, "projection:view_normals",
                                      Tier.PROJECTION, evidence=ev),
            "angle_deg": Claim(360.0, "convention:full_revolve",
                               Tier.CONVENTION, evidence=ev),
            "radius_profile": Claim([(0.0, radius), (length, radius)],
                                    "projection:circle_outline",
                                    Tier.PROJECTION, evidence=ev),
            "origin": Claim(centre, "projection:circle_center",
                            Tier.PROJECTION, evidence=ev),
        },
        axis=Claim(Axis3(centre, _axis_vector(dir_name)), method,
                   Tier.PROJECTION, evidence=ev),
        placement=Claim(centre, "projection:circle_center", Tier.PROJECTION,
                        evidence=ev),
        source_view=source_view,
        evidence=list(ev),
    )


def _profile_circle(corr: CorrespondenceResult, dir_name: str,
                    lo1: float, hi1: float, lo2: float,
                    hi2: float) -> CylinderHint | None:
    """轮廓外沿是不是一个圆 —— 是则返回那个圆。

    判据三条（全中才算）：轴与拉伸方向平行、直径 = 轮廓两个跨度、圆心在轮廓中心。
    """
    r_want = (hi1 - lo1) / 2.0
    if abs((hi2 - lo2) / 2.0 - r_want) > max(0.5, 0.02 * r_want):
        return None                      # 轮廓不是方的，先排除
    c1, c2 = (lo1 + hi1) / 2.0, (lo2 + hi2) / 2.0
    b1_axis, b2_axis = _PLANE_AXES[dir_name]
    for c in corr.cylinders():
        h = c.mapping.value
        if not isinstance(h, CylinderHint):
            continue
        if abs(h.radius - r_want) > max(0.5, 0.02 * r_want):
            continue
        if not _dirs_parallel_either_way(h.axis.direction, _axis_vector(dir_name)):
            continue
        co = {"x": h.axis.origin.x, "y": h.axis.origin.y, "z": h.axis.origin.z}
        if abs(co[b1_axis] - c1) > 0.5 or abs(co[b2_axis] - c2) > 0.5:
            continue
        return h
    return None


def _outline_ring_profile(d, frame: ViewFrame, dir_name: str,
                          lo1: float, hi1: float, lo2: float, hi2: float
                          ) -> tuple[Profile2 | None, str]:
    """正对轮廓平面的那个视图 → (a, b) 系的 ``Profile2``（轮廓环通道）。

    证据链：视图可见轮廓边 → ``views.ring.extract_ring``（含覆盖率门控）
    → 视图 2D 坐标过 ``ViewFrame`` 平移到模型系 → 按 ``_PLANE_AXES``
    转置 → 相对轮廓角点 (lo1, lo2) 的 (a, b) 坐标（与包围盒路径**同一
    套坐标口径**，只是形状从矩形换成真轮廓）。

    坐标转置时**弧的旋向可能翻转**：视图的 (u, v) 与平面的 (b1, b2)
    顺序未必一致（沿 y 拉伸的平面是 (z, x)，而前视图 u=x、v=z 恰好
    对调）。映射是轴置换 + 翻面，线性部分行列式恒为 ±1，故整幅环
    **统一保向或统一反向**——用基向量叉积一次定号，逐段沿用环的
    ``ccw``（反向时取反），``sa``/``ea`` 按映射后的端点重算。
    曾用「弧中点弦叉积」逐段重判，但那是拿**吸附后的顶点**与圆上
    精确中点比：微弧矢高小于顶点吸附误差时符号由噪声决定（实测
    D79307-剖面 0.013° 微弧被翻成 359.987° 近整圆，基体自交）。

    返回 ``(profile, 说明)``；不可用时 profile=None，说明串写明原因供
    报告与待确认项引用。注意**跨度覆盖率门控**（``RING_SPAN_MIN``）：
    环的 bbox 必须铺满 (lo1..hi1, lo2..hi2) 给的轮廓跨度，否则它是
    内部子环（实测 PF60K V1 的台阶区子环 0.76 覆盖率），不是外轮廓。
    """
    b1_axis, b2_axis = _PLANE_AXES[dir_name]
    if frame.p_axis != dir_name:
        return None, f"{frame.view_id} 的投影方向不是 {dir_name}（看不到该轮廓面）"
    if {b1_axis, b2_axis} & set(frame.broken_axes):
        return None, "视图沿轮廓轴断裂，跨度残缺"
    view = next((v for v in d.views if v.id == frame.view_id), None)
    if view is None:
        return None, "视图对象缺失"
    res = extract_ring(d, view)
    if res.ring is None:
        return None, res.note or "环提取无结果"

    def fwd(p: Point2) -> Point2:
        # 必须走 ``u_to_model``/``v_to_model``：帧的翻面（``u_flip``/``v_flip``，
        # 由 ``resolve_frame_mirrors`` 的跨视图投票裁决）就写在那两个方法里。
        # 曾经这里直接用 ``p.x + u_off`` —— bracket 俯视图 V0 判为翻面（u 与
        # 模型 x 反向，实测 u=185.302 处是模型 x=22 的臂端），照搬 u ⇒ 基体轮廓
        # 沿 x 镜像（臂端与环对调），与同图纸读出的圆孔坐标不自洽。
        m = {frame.u_axis: frame.u_to_model(p.x),
             frame.v_axis: frame.v_to_model(p.y)}
        return Point2(m[b1_axis] - lo1, m[b2_axis] - lo2)

    # 映射朝向：fwd 的线性部分是轴置换 × 翻面，行列式恒为 ±1。
    # 整幅环在映射后统一保向（det>0）或统一反向（det<0），一次定号即可。
    o = fwd(Point2(0.0, 0.0))
    ex = fwd(Point2(1.0, 0.0))
    ey = fwd(Point2(0.0, 1.0))
    det = ((ex.x - o.x) * (ey.y - o.y)
           - (ex.y - o.y) * (ey.x - o.x))
    if abs(det) < 1e-12:
        return None, "轮廓映射退化（u/v 轴共线）"
    flip = det < 0.0

    segs: list[ProfileSeg2] = []
    for s in res.ring.segs:
        p1, p2 = fwd(s.p1), fwd(s.p2)
        if s.kind != "arc":
            segs.append(ProfileSeg2("line", p1, p2))
            continue
        if s.center is None or s.radius <= 0:
            return None, "弧段缺圆心/半径（环数据不完整）"
        c = fwd(s.center)
        segs.append(ProfileSeg2(
            "arc", p1, p2, c, s.radius, s.ccw != flip,
            math.atan2(p1.y - c.y, p1.x - c.x),
            math.atan2(p2.y - c.y, p2.x - c.x)))
    prof = Profile2(tuple(segs))
    if prof.chain_break() is not None:
        return None, "映射后段链断开（已被守卫拒绝）"
    if prof.signed_area() < 0.0:
        # 转置对调轴 ⇒ 环翻成 CW，统一回契约的 CCW 正面积
        prof = prof.reversed()
    # 跨度覆盖率门控（见 ``RING_SPAN_MIN``）：外轮廓必须铺满轮廓跨度，
    # 内部子环（台阶区/局部轮廓）在 ring.py 的 0.75 门控下会漏网
    bb = prof.bbox()
    w, h = hi1 - lo1, hi2 - lo2
    if w > 0.0 and h > 0.0:
        cw, ch = bb.width / w, bb.height / h
        if min(cw, ch) < RING_SPAN_MIN:
            return None, (f"环只覆盖轮廓跨度 {cw:.2f}×{ch:.2f}"
                          f"（< {RING_SPAN_MIN}）—— 疑似内部子环，弃用")
    note = (f"{len(prof.segments)} 段（面积 {res.ring.area:.2f}，"
            f"覆盖率 {res.ring.coverage[0]:.2f}×{res.ring.coverage[1]:.2f}，"
            f"rule={res.ring.rule}）")
    return prof, note


#: 锥化剪影判据的容差（比例口径，相对视图跨度）
TAPER_TOL = 0.02


@dataclass(frozen=True)
class _Taper:
    """锥化体判据的结论：沿 ``axis`` 自低端收敛到一点（宽端在 t_lo 一侧）。"""

    axis: str
    views: tuple[str, ...]


def _detect_taper(d, frames, ext: dict[str, float],
                  rep: RecognizeReport) -> "_Taper | None":
    """锥化体（棱锥）判据：侧看轮廓是**干净的三角形**（``图形练习`` 的四棱锥）。

    词汇很窄，五条全中才算（读不出的形状宁可不说，不许猜）：
    1. 某视图的可见轮廓环恰好 3 条直线段；
    2. 底边是**唯一**一条平行于视图 u/v 轴的边（等腰三角形的斜边比底长，
       不能拿"最长边"当底）⇒ 锥化轴 = 该视图的另一条轴；
    3. 顶点在底边中垂线上（偏移 ≤ 2% 跨度）——与"绕轴缩到中心一点"同一读法；
    4. 底边长度 = 底面视图（``p_axis`` = 锥化轴）沿同一条模型轴的跨度 ——
       这条把"三角棱柱"的读法排除在外（棱柱的底面视图跨度对不上底边宽）；
    5. 底/顶分别落在锥化轴跨度的两端，且**宽端在低端**（倒锥不在词汇表，
       检出即记账但不采用）。

    多视图报出不同锥化轴 ⇒ 判无 + 记账（互相矛盾的证据不强行调和）。
    """
    found: list[_Taper] = []
    for frame in frames.values():
        view = next((v for v in d.views if v.id == frame.view_id), None)
        if view is None:
            continue
        res = extract_ring(d, view)
        if res.ring is None or len(res.ring.segs) != 3:
            continue
        segs = res.ring.segs
        if any(s.kind != "line" for s in segs):
            continue
        span = max(frame.u_span[1] - frame.u_span[0],
                   frame.v_span[1] - frame.v_span[0])
        tol = max(0.5, TAPER_TOL * span)
        # 底边 = **唯一**一条与视图轴平行的边（不能取"最长边"：等腰三角形的
        # 斜边比底边长，图形练习里 67.08 > 60，取最长会取到斜边）
        base_edges = [(s.p1, s.p2) for s in segs
                      if abs(s.p1.y - s.p2.y) <= tol or abs(s.p1.x - s.p2.x) <= tol]
        if len(base_edges) != 1:
            continue
        a, bpt = base_edges[0]
        apex = next((s.p1 for s in segs
                     if s.p1.distance_to(a) > 1e-9
                     and s.p1.distance_to(bpt) > 1e-9), None)
        if apex is None:
            continue
        if abs(a.y - bpt.y) <= tol:               # 水平底边 ⇒ 沿 v 轴锥化
            axis_name, edge_axis = frame.v_axis, frame.u_axis
            base_pos, apex_pos = (a.y + bpt.y) / 2.0, apex.y
            base_len = abs(a.x - bpt.x)
            centred = abs(apex.x - (a.x + bpt.x) / 2.0) <= tol
            to_model = frame.v_to_model
        elif abs(a.x - bpt.x) <= tol:             # 竖直底边 ⇒ 沿 u 轴锥化
            axis_name, edge_axis = frame.u_axis, frame.v_axis
            base_pos, apex_pos = (a.x + bpt.x) / 2.0, apex.x
            base_len = abs(a.y - bpt.y)
            centred = abs(apex.y - (a.y + bpt.y) / 2.0) <= tol
            to_model = frame.u_to_model
        else:
            continue
        if not centred or axis_name not in ext:
            continue
        mspan = frame.model_span(axis_name)
        if mspan is None:
            continue
        m_lo, m_hi = mspan
        base_m, apex_m = to_model(base_pos), to_model(apex_pos)
        if abs(base_m - m_hi) <= tol and abs(apex_m - m_lo) <= tol:
            rep.notes.append(
                f"锥化剪影（{frame.view_id}）：三角形朝 −{axis_name} 收敛 —— "
                "倒锥不在本词汇表内，该视图不作数")
            continue
        if abs(base_m - m_lo) > tol or abs(apex_m - m_hi) > tol:
            continue                              # 两端没顶满跨度 ⇒ 不是收敛到端点
        plan = next((f2 for f2 in frames.values() if f2.p_axis == axis_name), None)
        if plan is None:
            continue
        pspan = plan.model_span(edge_axis)
        if pspan is None or abs(base_len - (pspan[1] - pspan[0])) > tol:
            continue
        found.append(_Taper(axis_name, (frame.view_id,)))
    if not found:
        return None
    axes = {t.axis for t in found}
    if len(axes) > 1:
        rep.notes.append(
            f"锥化剪影出现在多个轴上（{sorted(axes)}），互相矛盾 ⇒ 不认定锥化")
        return None
    views = tuple(dict.fromkeys(v for t in found for v in t.views))
    rep.notes.append(
        f"锥化剪影：{', '.join(views)} 的可见轮廓是三角形（顶点居中、两端顶满跨度）"
        f"⇒ 基体读作沿 {found[0].axis} 自低端**收敛到一点**（锥化拉伸）")
    return _Taper(found[0].axis, views)


def _single_face_base(d, corr: CorrespondenceResult, frames,
                      rep: RecognizeReport) -> Feature:
    """单视图基体：看得见的那个面按实量，看不见的那一维按猜。

    与 ``base_feature`` 的分工是"信息量的差别"，不是"代码的差别"：
    三个视图齐了才能说"沿最薄的方向拉伸"（那是量出来的），只有一个
    视图时连"哪一维是深度"都是约定 —— 故 ``dir`` 也是 GUESS。
    """
    frame = next(iter(frames.values()))
    dir_name = frame.p_axis
    b1_axis, b2_axis = _PLANE_AXES[dir_name]
    ev = tuple(dict.fromkeys(e for v in d.views for e in v.evidence[:1]))
    depth, method, alts = guess_single_depth(corr, frame)
    same_normal = len({f.p_axis for f in frames.values()}) == 1
    # 跨度按**轴名**取而不是按 u/v 顺序：p=y 的前视图 (u,v)=(x,z) 与轮廓
    # 平面 (b1,b2)=(z,x) 恰好对调，按顺序取会把轮廓转 90°
    if (frame.u_axis, frame.v_axis) == (b1_axis, b2_axis):
        (lo1, hi1), (lo2, hi2) = frame.u_span, frame.v_span
    elif (frame.u_axis, frame.v_axis) == (b2_axis, b1_axis):
        (lo1, hi1), (lo2, hi2) = frame.v_span, frame.u_span
    else:
        raise ValueError(
            f"{frame.view_id} 的可见轴 ({frame.u_axis},{frame.v_axis}) 与 "
            f"{dir_name} 向轮廓平面 ({b1_axis},{b2_axis}) 不相配")
    box = [(0.0, 0.0), (hi1 - lo1, 0.0), (hi1 - lo1, hi2 - lo2), (0.0, hi2 - lo2)]
    origin = ir_point(Point3(0.0, 0.0, 0.0), dir_name, lo1, lo2, 0.0)
    # 视图少了两个 ⇒ "哪个方向是深度"是**约定**（图面=xy 平面），
    # 两个备选列出来：同一张图转 90° 也是自洽的读法
    dir_claim = Claim(dir_name, "guess:drawing_plane_is_xy", Tier.GUESS,
                      evidence=ev, alternatives=tuple(_PLANE_AXES[dir_name]))
    outer = _outer_circle(corr, frame)
    if outer is not None:
        # 外轮廓是圆 ⇒ 基体是**回转体**（法兰/盘），不是棱柱。
        # 按包围盒做棱柱会把圆盘做成方板：面积差 1−π/4 ≈ 21%，是"数字对得上
        # 结构却错"的典型。
        c = outer.axis.origin
        f = _revolve_base(dir_name, outer.radius, depth,
                          Point3(c.x, c.y, c.z), ev, frame.view_id,
                          "projection:single_view_circle", dir_claim)
        rep.notes.append(
            f"基体（单视图）：外轮廓是圆 r{outer.radius:.2f} ⇒ 按**回转体**建"
            f"（不是包围盒棱柱），沿 {dir_name} 高 {depth:.2f} —— **厚度是猜的**"
            f"（{method}）")
        rep.questions.add(Question(
            OpenQuestion.MISSING_DIMENSION,
            f"图纸只有 {len(frames)} 个视图口径可用，{dir_name} 向尺寸图上不存在 ⇒ "
            f"圆盘厚度按「{method}」猜成 {depth:.2f}"
            f"（备选 {'/'.join(f'{a:g}' for a in alts)}）",
            view=frame.view_id, evidence=ev[:1]))
        return f
    # 轮廓环通道：视图轮廓边 → 闭合环 → (a, b) 系 Profile2。提得到就用
    # 真轮廓，提不到（环失败/断裂/纯圆/子环）才退回包围盒矩形并如实登记
    ring_prof, ring_note = _outline_ring_profile(d, frame, dir_name,
                                                 lo1, hi1, lo2, hi2)
    if ring_prof is not None:
        profile_claim = Claim(ring_prof, "projection:view_outline_ring",
                              Tier.PROJECTION, evidence=ev)
    else:
        profile_claim = Claim(box, "projection:view_bounds", Tier.PROJECTION,
                              evidence=ev)
    f = Feature(
        id=FeatureId(0),
        type=Claim(FeatureType.BASE, "projection:single_view_outline",
                   Tier.PROJECTION, evidence=ev),
        params={
            "dir": dir_claim,
            "length": Claim(depth, method, Tier.GUESS, evidence=ev,
                            alternatives=alts),
            "profile": profile_claim,
            "origin": Claim(origin, "projection:view_bounds", Tier.PROJECTION,
                            evidence=ev),
        },
        placement=Claim(origin, "projection:view_bounds", Tier.PROJECTION,
                        evidence=ev),
        source_view=frame.view_id,
        evidence=list(ev),
    )
    if ring_prof is not None:
        rep.notes.append(
            f"基体（单视图）：轮廓取**轮廓环** —— {ring_note}；视图包围盒 "
            f"{hi1 - lo1:.2f}×{hi2 - lo2:.2f}（{b1_axis},{b2_axis} 面）沿 "
            f"{dir_name} 拉伸 {depth:.2f} —— **厚度是猜的**（{method}）")
    else:
        rep.notes.append(
            f"基体（单视图）：轮廓 {hi1 - lo1:.2f}×{hi2 - lo2:.2f}"
            f"（{b1_axis},{b2_axis} 面）沿 {dir_name} 拉伸 {depth:.2f} —— "
            f"**厚度是猜的**（{method}）；按视图包围盒近似（环不可用："
            f"{ring_note}）")
    rep.questions.add(Question(
        OpenQuestion.MISSING_DIMENSION,
        f"图纸只有 {len(frames)} 个视图口径可用，{dir_name} 向尺寸图上不存在 ⇒ "
        f"厚度按「{method}」猜成 {depth:.2f}"
        f"（备选 {'/'.join(f'{a:g}' for a in alts)}）；"
        "发射前需人确认（旧管线在此处直接当已知量用）",
        view=frame.view_id, evidence=ev[:1]))
    if same_normal:
        rep.notes.append("所有视图法向一致 ⇒ 深度方向无歧义，只有长度是猜的")
    return f


def _ring_fill(d, frame: ViewFrame) -> float | None:
    """视图轮廓环的**非矩形度**：1 − 环面积 / 环 bbox 面积。

    0 = 环恰好铺满包围盒（矩形视图，没有任何形状信息）；越大越有形状。
    环不可用（``extract_ring`` 无结果）返回 None —— "没有环"与
    "环是矩形"是两种不同的缺口，调用方分开处置。
    """
    view = next((v for v in d.views if v.id == frame.view_id), None)
    if view is None:
        return None
    res = extract_ring(d, view)
    if res.ring is None:
        return None
    bb = res.ring.bbox
    abb = bb.width * bb.height
    if abb <= 0.0:
        return None
    return 1.0 - res.ring.area / abb


def _choose_extrude_dir(d, frames, ext: dict[str, float],
                        rep: RecognizeReport,
                        brief=None) -> tuple[str, str, str | None]:
    """选拉伸方向 + 轮廓视图 → ``(方向, 依据 method, 指定视图 id 或 None)``。

    默认沿用"沿最薄方向拉伸"（板类零件的自然读法）。例外（P1-B）：
    最薄方向的正视轮廓视图**恰好是一个矩形** —— 那说明该方向的视图只
    读到包围盒、没有任何形状信息，沿它拉伸的"基体"就是一个包围盒棱柱。
    此时改取**非矩形度最大**的另一个视图作拉伸轮廓（至少 10% 有形状），
    并记一条 note 说明换了视图。

    只处理"环存在但是矩形"的情形；最薄视图**没有环**时维持原行为
    （包围盒回退 + 拦路待确认）——那是"没读出来"，不该拿另一个视图的
    形状去猜（§3 原则二：歧义不提前消解）。

    **用户 brief**（可选）只在这条启发式上替用户说话：``main_view`` 指定
    轮廓视图、``axis`` 指定拉伸轴。两者都要求该视图**有可用的轮廓环**
    （环是形状的唯一依据）——brief 能说"从哪个视图拉"，不能说"这个视图
    长什么样"。环缺失/是矩形时记一条 note 后照图纸证据选，不硬切。

    实测对照（P1-B 立项数据）：轴测量 最薄 x=40 的 V2 非矩形度 0.000
    ⇒ 切到 V0（0.509，p=z）沿 z 拉伸 60，bbox 与金值逐位一致；bracket
    最薄 z=44 的 V0 非矩形度 0.232 ⇒ 不切；YZYX 最薄 z≈187.5 的 V3
    非矩形度 0.026 ⇒ 不切；IMU 最薄 y=20 的 V1 非矩形度 0.003 但其余
    视图全是矩形（0.000）⇒ 无候选，维持 y。
    """
    # ---- brief：主视图 / 拉伸轴（USER 级，只切这条启发式）----
    if brief is not None:
        want_vid = (brief.main_view or "").strip()
        if want_vid:
            f = next((f for f in frames.values()
                      if f.view_id.lower() == want_vid.lower()), None)
            fill = _ring_fill(d, f) if f is not None else None
            if f is not None and fill is not None and fill > PROFILE_RECT_EPS:
                rep.notes.append(
                    f"基体：按用户 brief 指定主视图 {f.view_id}（p={f.p_axis}，"
                    f"非矩形度 {fill:.3f}）沿 {f.p_axis} 拉伸 {ext.get(f.p_axis, 0):.2f}")
                return f.p_axis, "user:brief:main_view", f.view_id
            rep.notes.append(
                f"基体：brief 指定主视图 {want_vid}，但"
                + ("该视图不存在" if f is None else
                   "该视图没有可用轮廓环" if fill is None else
                   f"其环是包围盒矩形（非矩形度 {fill:.3f}）")
                + " —— 形状没有依据，按图纸证据选")
        want_axis = (brief.axis or "").strip().lower()
        if want_axis in ext:
            f = next((f for f in frames.values() if f.p_axis == want_axis), None)
            fill = _ring_fill(d, f) if f is not None else None
            if f is not None and fill is not None and fill > PROFILE_RECT_EPS:
                rep.notes.append(
                    f"基体：按用户 brief 指定轴 {want_axis} 拉伸 "
                    f"{ext[want_axis]:.2f}（轮廓视图 {f.view_id}，"
                    f"非矩形度 {fill:.3f}）")
                return want_axis, "user:brief:axis", None
            rep.notes.append(
                f"基体：brief 指定拉伸轴 {want_axis}，但"
                + ("没有轮廓视图" if f is None else
                   "轮廓视图没有可用环" if fill is None else
                   f"轮廓环是包围盒矩形（非矩形度 {fill:.3f}）")
                + " —— 形状没有依据，按图纸证据选")
    thinnest = min(ext, key=lambda a: ext[a])
    prof = next((f for f in frames.values() if f.p_axis == thinnest), None)
    fill = _ring_fill(d, prof) if prof is not None else None
    # 最薄方向的轮廓视图是「剖视」（派生视图，ring 通道拒收 ⇒ fill=None）时，
    # 不能就此退回包围盒 —— 另找可用的非剖视轮廓视图（成图大赛「托架」：
    # 最薄 x=84 的 p=x 视图 V1 是剖视，拿它当基体 → 包围盒；改取 V0 的轮廓）。
    sec_prof = False
    if prof is not None and d is not None:      # selftest 里 d=None 的单元调用
        _pv = next((v for v in d.views if v.id == prof.view_id), None)
        sec_prof = bool(_pv is not None and _pv.is_section)
    if (fill is None and not sec_prof) or (fill is not None and fill > PROFILE_RECT_EPS):
        return thinnest, "projection:thinnest_extent", None
    best: tuple[str, float] | None = None
    for vid, f in frames.items():
        if prof is not None and vid == prof.view_id:
            continue
        v = _ring_fill(d, f)
        if v is None or v < PROFILE_SWITCH_MIN:
            continue
        if best is None or v > best[1]:
            best = (vid, v)
    if best is None:
        return thinnest, "projection:thinnest_extent", None
    f = frames[best[0]]
    fill_txt = (f"非矩形度 {fill:.3f}" if fill is not None else "剖视/无环")
    rep.notes.append(
        f"基体：最薄方向 {thinnest}（跨度 {ext[thinnest]:.2f}）的轮廓视图 "
        f"{prof.view_id if prof else '?'} 的环无形状信息"
        f"（{fill_txt}）—— 该视图没有形状信息，"
        f"改取非矩形度最大的视图 {f.view_id}（{best[1]:.3f}，p={f.p_axis}）"
        f"沿 {f.p_axis} 拉伸 {ext[f.p_axis]:.2f}")
    return f.p_axis, "projection:informative_view", f.view_id


def base_feature(d, corr: CorrespondenceResult, rep: RecognizeReport,
                 brief=None) -> Feature:
    """基体：正对轮廓平面的视图 → **轮廓环** → 一块拉伸体。

    轮廓优先取视图轮廓环（``views/ring`` 通道，允许圆弧段）；环不可用
    （覆盖率不足/断裂/纯圆视图）才退回视图包围盒矩形，并报一条拦路
    待确认项说明缺口。

    **选哪条轴拉伸**：取零件最小的那个正跨度 —— 板类零件的自然读法是
    "沿最薄的方向拉伸"。这条是启发式（tier=PROJECTION 而非 CONVENTION），
    且必须报出来，因为"最薄方向不是拉伸方向"的零件（如长轴套）会被读错。
    最薄方向的轮廓视图恰好是包围盒矩形时改取形状最完整的视图，见
    ``_choose_extrude_dir``（P1-B，轴测量按 x 拉出包围盒棱柱的根因）。
    三角形剪影（``_detect_taper``）优先于它：那直接给出锥化轴与收敛方向
    （图形练习的四棱锥），此时基体带 `taper_scale` 参数、按锥化拉伸发射。

    轮廓坐标是"垂直拉伸方向的那个平面"上的 (a, b)，按
    ``library.profile_plane`` 的右手基向量落位 —— 发射器用同一张表，
    所以沿 Y 拉伸的板不会被转 90°。

    只有一个视图能定平面时走 ``_single_face_base``（那一维是猜的）。
    """
    frames = corr.frames
    ext = _extents(frames)
    if not ext:
        raise ValueError("没有任何视图给出可用跨度，无法定基体")
    if len(ext) < 3:
        return _single_face_base(d, corr, frames, rep)
    tap = _detect_taper(d, frames, ext, rep)
    if tap is not None:
        # 锥化轴优先于"最薄方向"：三角形剪影是更强的证据（它直接给出收敛
        # 方向与底/顶两端），且三向跨度并列时"最薄"本来就无从选起
        # （图形练习三向都是 60，按 min 取到的是字典序首位的 x）
        dir_name = tap.axis
        dir_method = "projection:taper_axis"
        chosen_vid = None
    else:
        # 回转体优先于"最薄方向"：≥3 条共轴同心圆 + 轴向剖面扫出母线，
        # 是比"沿最薄向拉板"强得多的读法（PF60K 按板读体积 −63%）。
        # 检测不成立（同心圆不够/扫描失败）返回 None，原路径不受影响。
        from .revolve import detect_revolve
        rv = detect_revolve(d, corr, rep)
        if rv is not None:
            rep.revolve = rv
            return rv.base
        dir_name, dir_method, chosen_vid = _choose_extrude_dir(
            d, frames, ext, rep, brief=brief)
    # 轮廓取"看不出的正是拉伸方向"的那个视图（它正对着这个平面）；
    # ``_choose_extrude_dir`` 判最薄视图无形状信息时可能改指别的视图
    prof_view = (frames.get(chosen_vid) if chosen_vid is not None else None)
    if prof_view is None:
        prof_view = next((f for f in frames.values() if f.p_axis == dir_name),
                         next(iter(frames.values())))
    b1_axis, b2_axis = _PLANE_AXES[dir_name]
    lo1 = min(f.model_span(b1_axis)[0] for f in frames.values()
              if f.model_span(b1_axis) is not None)
    hi1 = max(f.model_span(b1_axis)[1] for f in frames.values()
              if f.model_span(b1_axis) is not None)
    lo2 = min(f.model_span(b2_axis)[0] for f in frames.values()
              if f.model_span(b2_axis) is not None)
    hi2 = max(f.model_span(b2_axis)[1] for f in frames.values()
              if f.model_span(b2_axis) is not None)
    box = [(0.0, 0.0), (hi1 - lo1, 0.0), (hi1 - lo1, hi2 - lo2), (0.0, hi2 - lo2)]
    t_lo = min(f.model_span(dir_name)[0] for f in frames.values()
               if f.model_span(dir_name) is not None)
    length = ext[dir_name]
    ev = tuple(dict.fromkeys(e for v in d.views for e in v.evidence[:1]))
    # 轮廓外沿是个圆 ⇒ 回转体（法兰/盘），不是棱柱。实测「法兰练习」：
    # 按包围盒做 80×80 的方板 = 128,000，而金值 94,248（圆盘）—— 差 35%。
    # 锥化剪影已成立时不走这条：底面的圆外沿 + 三角形侧影是**圆锥**，按
    # 回转体建会得到平顶圆柱（形状错），而锥化拉伸正是对它的读法
    circ = None if tap is not None else _profile_circle(
        corr, dir_name, lo1, hi1, lo2, hi2)
    if circ is not None:
        c = circ.axis.origin
        prof_f = next((f for f in frames.values()
                       if f.p_axis == dir_name), prof_view)
        # 圆轮廓的拉伸高度：该圆自己的轴向轮廓对跨度（hint.length）比总跨度小
        # 时，用它 —— 说明外圆只在那一截上（后面是更小的台阶/凸台）。
        # 实测 GB 例图「法兰盘三视图」：外圆 r103 的轮廓对只跨 10（盘身厚 10），
        # 上面还有 r74 凸台再 10；按总跨度 20 拉圆柱会把凸台吞掉（体积 +52%）。
        rev_len = length
        if circ.length is not None and 0.0 < circ.length < length - 1e-6:
            rev_len = circ.length
        f = _revolve_base(dir_name, circ.radius, rev_len,
                          Point3(c.x, c.y, c.z), ev, prof_f.view_id,
                          "projection:circle_outline")
        rep.notes.append(
            f"基体：轮廓外沿是圆 r{circ.radius:.2f} ⇒ 按**回转体**建"
            f"（不是包围盒棱柱），沿 {dir_name} 高 {rev_len:.2f}"
            + ("" if rev_len == length
               else f"（取该圆轮廓对跨度 {circ.length:.2f}，总跨度 {length:.2f}）"))
        return f
    origin = ir_point(Point3(0.0, 0.0, 0.0), dir_name, lo1, lo2, t_lo)
    # 轮廓环通道（同 _single_face_base）：提得到真轮廓就用，提不到才退回
    # 包围盒矩形 + 拦路待确认（"包围盒近似"的登记在这些靶子上就此消失）
    ring_prof, ring_note = _outline_ring_profile(d, prof_view, dir_name,
                                                 lo1, hi1, lo2, hi2)
    if ring_prof is not None:
        pmethod = "projection:view_outline_ring"
        profile_claim = Claim(ring_prof, pmethod, Tier.PROJECTION, evidence=ev)
    else:
        pmethod = "projection:view_bounds"
        profile_claim = Claim(box, pmethod, Tier.PROJECTION, evidence=ev)
    params: dict[str, Claim] = {
        "dir": Claim(dir_name, dir_method, Tier.PROJECTION, evidence=ev),
        "length": Claim(length, "projection:view_bounds", Tier.PROJECTION,
                        evidence=ev),
        # 轮廓**相对 origin**（发射器按 ir_point(origin, dir, a, b, t) 落位）；
        # 写成绝对坐标会与 origin 叠加一次，造出双倍偏移的零件
        "profile": profile_claim,
        "origin": Claim(origin, "projection:view_bounds", Tier.PROJECTION,
                        evidence=ev),
    }
    taper_on = tap is not None and ring_prof is not None
    if taper_on:
        # 锥化拉伸契约（见 library.OPTIONAL_PARAMS）：顶部截面 = 底面轮廓
        # 相对 bbox 中心按 (sa, sb) 缩放；(0, 0) = 收敛到一点（棱锥）。
        # 只在底面环可用时给 —— 拿包围盒矩形当底面再收锥是另一种错形状
        params["taper_scale"] = Claim((0.0, 0.0), "projection:taper_silhouette",
                                      Tier.PROJECTION, evidence=ev)
    f = Feature(
        id=FeatureId(0),
        type=Claim(FeatureType.BASE, pmethod, Tier.PROJECTION, evidence=ev),
        params=params,
        placement=Claim(origin, "projection:view_bounds", Tier.PROJECTION,
                        evidence=ev),
        source_view=prof_view.view_id,
        evidence=list(ev),
    )
    if taper_on:
        rep.notes.append(
            f"基体：底面轮廓取**轮廓环**（{prof_view.view_id}）—— {ring_note}；"
            f"沿 {dir_name} 自低端**锥化拉伸**收敛到一点"
            f"（依据 {'、'.join(tap.views)} 的三角形剪影），角点在 "
            f"({origin.x:.2f},{origin.y:.2f},{origin.z:.2f})")
    elif ring_prof is not None:
        extra = ""
        if tap is not None:
            extra = (f"；**检出锥化剪影（{'、'.join(tap.views)}）但底面视图的"
                     "轮廓环不可用 ⇒ 未按锥化建**，形状存疑")
        rep.notes.append(
            f"基体：轮廓取**轮廓环**（{prof_view.view_id}）—— {ring_note}；"
            f"沿 {dir_name} 拉伸 {length:.2f}，角点在 "
            f"({origin.x:.2f},{origin.y:.2f},{origin.z:.2f}){extra}")
    else:
        rep.notes.append(
            f"基体：轮廓 {hi1 - lo1:.2f}×{hi2 - lo2:.2f}（{b1_axis},{b2_axis} 面）"
            f"沿 {dir_name} 拉伸 {length:.2f}，角点在 "
            f"({origin.x:.2f},{origin.y:.2f},{origin.z:.2f})；"
            f"按视图包围盒近似（环不可用：{ring_note}）")
        rep.questions.add(Question(
            OpenQuestion.AMBIGUOUS_FEATURE,
            f"基体只按视图包围盒近似（{b1_axis},{b2_axis} 面上的矩形 "
            f"{hi1 - lo1:.2f}×{hi2 - lo2:.2f} 沿 {dir_name} 拉伸 {length:.2f}）—— "
            f"轮廓内的台阶/缺口**没有**被解释；轮廓环通道不可用（{ring_note}）",
            view=prof_view.view_id, evidence=ev[:1],
        ))
    return f


# ---- 2) 圆柱（跨视图对应） ----

#: 剖面材料反证（圆角色）的门槛 —— 与 height_zones 的分区反证同源
#: （``REBUT_ZONE``/``REBUT_BAND``），但对象是圆柱提示而不是高度分区。
REBUT_CYL_EMPTY = 0.03      # 圆区间内材料覆盖率 ≤ 此值 ⇒ 剖切面上是空的
REBUT_CYL_END = 0.03        # 沿轴一端 25% 段空 ⇒ 盲孔开口那一端
REBUT_CYL_MATERIAL = 0.10   # 另一端 25% 段有材料（证明确实画了剖面线）
REBUT_CYL_OVERALL = 0.10    # 视图整体材料覆盖率下限（局部剖/非剖面保护）
_REBUT_CYL_NU = 32          # 沿轴采样点数
_REBUT_CYL_NP = 5           # 垂直轴分层数


def _axis_name_of(vec: Vector3) -> str | None:
    """方向向量 → 轴名（只认与坐标轴平行的方向）。"""
    for name, comp in (("x", vec.x), ("y", vec.y), ("z", vec.z)):
        if abs(abs(comp) - 1.0) < 1e-6:
            return name
    return None


def _section_materials(d, corr) -> dict:
    """剖视帧 → HATCH 材料判据。只收**带剖面线**的剖视（``has_hatch``）。

    返回 ``{view_id: (frame, material_fn, view)}``。
    """
    from ..evidence.model import ViewType
    from .material import material_map

    out: dict = {}
    for fr in corr.frames.values():
        if fr.view_type != ViewType.SECTION:
            continue
        v = next((x for x in d.views if x.id == fr.view_id), None)
        if v is None or v.bbox is None:
            continue
        mm = material_map(d, fr, v.bbox)
        if getattr(mm, "has_hatch", False):
            out[fr.view_id] = (fr, mm, v)
    return out


def _rebut_by_section(hint: CylinderHint, mats: dict
                      ) -> tuple[bool | None, tuple[float, float] | None]:
    """剖面材料反证：轮廓对来自剖视图时，用**剖面线**复核"凸台"判定。

    为什么需要：剖视图里可见轮廓**全是实线**（剖切面的轮廓），"实线对 ⇒
    凸台"在那里不成立 —— 孔壁在剖视图中同样是实线。实测 20180425 气缸
    前盖：r57.5 / r18 / r3.5 的轮廓对全部来自 A—A 剖视的实线，逐条判成
    凸台；而剖面线说死 r18 区间整段无材料（中心方孔）、r3.5 区间贴一端
    无材料（Ø7 盲孔）——那些是孔，不是凸台。

    **只做单向修正**（True → False），绝不做 False/None → True：
    剖切面可能根本没穿过这个圆（剖面图上"有材料"只说明周围有料），
    "有材料"不能证明是凸台（§3 原则二：没定就不许定）。

    判据（圆轴必须落在剖视帧的 u/v 之内，否则剖切面不含该轴 ⇒ 跳过）：

    - 圆区间内材料覆盖 ≤ 3% ⇒ **通孔/空腔**（沿轴全空）；
    - 沿轴一端 25% 段 ≤ 3% 且另一端 ≥ 10% ⇒ **盲孔/腔**，开口在那端；
    - 其余不动。

    返回 ``(solid, span_override)``：判成通孔时 ``span_override`` 取剖面
    视野里沿轴的**全跨度**（剖切面上整段无料 = 沿轴贯穿，轮廓对只量到
    其中一段）；其余情况 ``None``（不改 span —— 盲孔深度仍以轮廓对为准，
    剖面的空白段可能连着别的腔，比轮廓对更不可靠）。
    """
    if hint.solid is not True:
        return hint.solid, None
    pm = hint.profile_method or ""
    if not pm.startswith("outline:"):
        return hint.solid, None
    got = mats.get(pm.split(":", 1)[1])
    if got is None:
        return hint.solid, None
    fr, mm, _v = got
    ax = _axis_name_of(hint.axis.direction)
    if ax is None:
        return hint.solid, None
    if fr.u_axis == ax:
        along_u = True
        perp = fr.v_axis
    elif fr.v_axis == ax:
        along_u = False
        perp = fr.u_axis
    else:
        return hint.solid, None            # 剖切面不含该圆轴
    org = hint.axis.origin
    perp_val = {"x": org.x, "y": org.y, "z": org.z}[perp]
    span_a = fr.model_span(ax)
    span_p = fr.model_span(perp)
    if span_a is None or span_p is None:
        return hint.solid, None
    a0, a1 = span_a
    if a1 - a0 <= 1e-6:
        return hint.solid, None
    r = hint.radius

    def sample(plo: float, phi: float, alo: float, ahi: float) -> float:
        hit = 0
        tot = 0
        for j in range(_REBUT_CYL_NP):
            p = plo + (phi - plo) * (j + 0.5) / _REBUT_CYL_NP
            for i in range(_REBUT_CYL_NU):
                a = alo + (ahi - alo) * (i + 0.5) / _REBUT_CYL_NU
                tot += 1
                pt = Point2(a, p) if along_u else Point2(p, a)
                if mm(pt):
                    hit += 1
        return hit / max(tot, 1)

    overall = sample(span_p[0], span_p[1], a0, a1)
    if overall < REBUT_CYL_OVERALL:
        return hint.solid, None            # 视图没画足剖面线（局部剖）⇒ 无判据
    zone = sample(perp_val - r, perp_val + r, a0, a1)
    if zone <= REBUT_CYL_EMPTY:
        return False, (a0, a1)             # 剖切面上整段无料 ⇒ 通孔/空腔
    quart = (a1 - a0) * 0.25
    lo_end = sample(perp_val - r, perp_val + r, a0, a0 + quart)
    hi_end = sample(perp_val - r, perp_val + r, a1 - quart, a1)
    if lo_end <= REBUT_CYL_END and hi_end >= REBUT_CYL_MATERIAL:
        return False, None                 # 开口在 a0 端（盲孔）
    if hi_end <= REBUT_CYL_END and lo_end >= REBUT_CYL_MATERIAL:
        return False, None                 # 开口在 a1 端（盲孔）
    return hint.solid, None


def _cyl_claim(hint: CylinderHint,
               solid: bool | None = None) -> Claim[FeatureType]:
    """孔还是凸台 —— **没定就不许定**（§3 原则二）。

    ``CylinderHint.solid`` 由正交视图里那两条轮廓线是实线还是虚线给出，
    这是二者唯一的消解依据。它没算出来（None）时只能给 GUESS + 备选。
    ``solid`` 参数是剖面材料反证（``_rebut_by_section``）给的修正值：
    只可能把 True 翻成 False，依据是剖面线而不是轮廓线，故 method 记
    ``projection:section_empty``。
    """
    ev = hint.axis.radius.evidence if hint.axis.radius else ()
    s = hint.solid if solid is None else solid
    if s is True:
        return Claim(FeatureType.BOSS, "projection:outline_visible",
                     Tier.PROJECTION, evidence=ev)
    if s is False:
        return Claim(FeatureType.HOLE,
                     "projection:outline_hidden" if hint.solid is False
                     else "projection:section_empty",
                     Tier.PROJECTION, evidence=ev)
    return Claim(FeatureType.HOLE, "unresolved:outline", Tier.GUESS,
                 alternatives=(FeatureType.BOSS,))


def _base_outline(base: Feature):
    """基体自身的外轮廓圆 → 它**不是**特征，是基体本身。

    单视图圆盘里最大的那个圆会被跨视图对应读成"沿轴的一个圆柱"；而
    沿基体自己的轴、半径又等于基体半径的圆柱只可能是基体的轮廓线
    （实测 flange_d80：Ø80 外圆被读成一个 r40 的孔、法兰练习里被读成
    一个 r40 的凸台 —— 两者都是把零件本身又加/减了一遍）。

    两条通道：回转体基体比 ``radius_profile``；轮廓环基体比**环上的弧**
    —— 轮廓由大弧构成时同样会被读成"圆柱"（实测 20180425 气缸前盖：
    φ155 双平边盘的外轮廓是两段 r77.5 弧，合计 191.6° ≥ 180°，corr 层
    把它合成一个 r77.5 的 GUESS 孔，``--force`` 发射时布尔把整个基体
    切空）。弧的圆心与半径都在轮廓 (a, b) 系里，圆心的 3D 点先减基体
    原点、再投影到轮廓基向量上比对。
    """
    # ① 回转体基体：外径圆
    prof = base.params.get("radius_profile")
    if prof is not None and isinstance(prof.value, (list, tuple)) and prof.value:
        r_max = max(float(r) for _, r in prof.value)
        ax = base.axis.value if base.axis is not None else None
        if ax is None:
            return None

        def skip_revolve(hint: CylinderHint) -> bool:
            if abs(hint.radius - r_max) > 0.05:
                return False
            if not _dirs_parallel_either_way(hint.axis.direction, ax.direction):
                return False
            d = axis_distance(hint.axis, ax)
            return d is not None and d <= AXIS_POS_TOL

        return skip_revolve

    # ② 轮廓环基体：环上的弧（圆心 + 半径都对上 ⇒ 是轮廓线本身）
    prof_claim = base.params.get("profile")
    dir_claim = base.params.get("dir")
    origin_claim = base.params.get("origin")
    if (prof_claim is None or dir_claim is None or origin_claim is None
            or not isinstance(prof_claim.value, Profile2)):
        return None
    dir_name = dir_claim.value
    if dir_name not in _PLANE_AXES:
        return None
    origin = origin_claim.value
    b1, b2 = profile_plane(dir_name)
    arcs = [(s.center.x, s.center.y, s.radius)
            for s in prof_claim.value.segments
            if s.kind == "arc" and s.center is not None and s.radius > 0]
    if not arcs:
        return None
    axis_dir = _axis_vector(dir_name)

    def skip_profile(hint: CylinderHint) -> bool:
        if not _dirs_parallel_either_way(hint.axis.direction, axis_dir):
            return False
        v = hint.axis.origin - origin
        a, b = v.dot(b1), v.dot(b2)
        return any(abs(hint.radius - r) <= 0.05
                   and math.hypot(a - ca, b - cb) <= 0.05
                   for ca, cb, r in arcs)

    return skip_profile


def _bound_hole_feature(b: "HoleBinding", hint: CylinderHint, c,
                        next_id: int, rep: RecognizeReport) -> Feature | None:
    """孔标注绑定的圆 ⇒ HOLE 特征（拒绝发射时返回 None 并报拦路疑问）。

    **标注压过投影**：绑定成立时即便投影侧把该圆读成了凸台（轮廓实线），
    也按标注建孔 —— 实测 YZYX 的 φ13 组有两处正是这样（半剖的剖切侧孔壁
    画在可见层，被读成"凸台"）。相悖时只记账，不去改写投影侧的结论：别的
    圆还可能靠那一路，分歧留在报告里给人看。

    深度出口见 ``callouts.bound_hole_params``：有 span ⇒ 按画出来的区间切；
    只有标注深度 ⇒ 孔口位置无依据 ⇒ **拒绝发射**（拦路疑问），不许按 0 起
    硬切（YZYX 的 4×Ø10 深25 若从 z=0 起，会横切掉整段法兰）。
    """
    from .callouts import bound_hole_params
    hc = b.callout
    ev = tuple(hint.axis.radius.evidence) if hint.axis.radius else ()
    params, why = bound_hole_params(b, ev)
    if not params:
        rep.notes.append(
            f"圆 r{hint.radius:g}：已绑孔标注「{hc.text}」但{why}")
        rep.questions.add(Question(
            OpenQuestion.MISSING_DIMENSION,
            f"#{next_id}：孔标注「{hc.text}」的孔口位置未知（{why}）",
            view=c.views[0] if c.views else "", evidence=ev))
        return None
    if hint.axis.radius is not None:
        params["radius"] = hint.axis.radius
    if hint.solid is True:
        rep.notes.append(
            f"圆 r{hint.radius:g}：投影侧读成凸台（轮廓实线），但孔标注"
            f"「{hc.text}」明写是孔 ⇒ 按标注建孔")
    f = Feature(
        id=FeatureId(next_id), type=Claim(FeatureType.HOLE, "annotation:hole_callout",
                                          Tier.ANNOTATED, evidence=ev),
        params=params,
        axis=Claim(hint.axis, "projection:circle_plus_outline",
                   Tier.PROJECTION, ev),
        placement=Claim(hint.axis.origin, "projection:cylinder",
                        Tier.PROJECTION, ev),
        source_view=c.views[0] if c.views else "",
        evidence=list(ev),
    )
    _how_cn = {"projection:outline_pair": "轮廓对读出的",
               "callout:group_span": "组内轮廓对读出（传播）",
               "zone:concentric_mouth": "孔口＝同心材料分区顶面、深度按标注"}
    rep.notes.append(
        f"圆 r{hint.radius:g}：孔标注「{hc.text}」⇒ 建为孔"
        + (f"（轴向 {params['axial_at'].value:.2f}.."
           f"{params['axial_at'].value + params['depth'].value:.2f}，"
           + _how_cn.get(params["axial_at"].method, "轮廓对读出的") + "）"
           if "depth" in params else "（按通孔发射）"))
    return f


def cylinder_features(corr: CorrespondenceResult, rep: RecognizeReport,
                      next_id: int, skip=None,
                      no_feature: list[CylinderHint] | None = None,
                      draws_hidden: bool = False,
                      bindings=None,
                      mats: dict | None = None,
                      section_views: set[str] | None = None) -> list[Feature]:
    """一个 ``CylinderHint`` 一条特征。``skip`` 是基体外轮廓的判据（见上）。

    ``no_feature`` 收下"**没有建成特征**的圆"（供 ``_resolve_questions``
    把它们的 corr 层疑问裁决成"非圆柱"）—— 与 ``skip`` 不是一回事：
    skip 是"这圆是基体自己/已被分区表达"，这里收的是"连轮廓线都没有、
    判不出是什么"。

    ``draws_hidden``：这张图纸**整体上画不画隐藏线**。它决定"找不到轮廓对"
    是强负证据还是空证据 —— 画了隐藏线的图纸（HLR 出图）里，真圆柱被遮挡的
    轮廓线**本该出现**；不画隐藏线的简图上什么都不出现（实测 block_3view：
    4 个 Ø10 孔的轮廓线全图都没有，但孔是真的 —— 那种情况照旧走 GUESS）。

    ``bindings``：``features.callouts`` 的孔标注绑定（``CalloutBindings``）。
    绑定的圆**走另一条路**（见 ``_bound_hole_feature``）：图上明写的直径/深度
    是 ``Tier.ANNOTATED`` 的证据，比"从轮廓反推"更具体，而且这类圆之所以
    需要绑定，恰恰因为投影侧什么都没有（半剖省了孔壁、简化画法不画轮廓对）
    —— 所以绑定分支必须在下面那条"没有轮廓对 ⇒ 不建特征"的强负证据**之前**。

    ``mats``：``_section_materials`` 的剖面材料判据。给了就用它复核"轮廓对
    来自剖视图"的 solid 判定（见 ``_rebut_by_section``）——剖视图里实线
    不代表凸台，剖面线才说话。
    """
    out: list[Feature] = []
    for c in corr.cylinders():
        hint = c.mapping.value
        assert isinstance(hint, CylinderHint)
        if skip is not None and skip(hint):
            continue
        ev = tuple(hint.axis.radius.evidence) if hint.axis.radius else ()
        b = bindings.of(ev) if bindings is not None else None
        if b is not None:
            f = _bound_hole_feature(b, hint, c, next_id, rep)
            if f is not None:
                out.append(f)
                next_id += 1
            continue
        if hint.length is None and hint.solid is None and draws_hidden:
            # 图纸画了隐藏线，而正交视图里**一条**间距 2r 的轮廓线都没有
            # ⇒ 没有可量取的轴向长度，也没有实/虚判据。这种圆边不许当独立
            # 圆柱特征（§3 原则二"没定就不许定"）—— 建孔建凸台都是替用户
            # 拍板。实测 bracket r9：那是两处 R3 铸造圆角环面与外圆柱的相切
            # 圆（金值里根本没有 r9 柱面），按 GUESS 孔发射会凭空切掉 14.4mm³。
            # 疑问在 corr 层已报（"找不到间距 2r 的轮廓对"）；这里只记账，
            # 消解在 recognize() 收尾（依据 = 这条强负证据本身）。
            if no_feature is not None:
                no_feature.append(hint)
            rep.notes.append(
                f"圆 r{hint.radius:g}：图纸画了隐藏线，而正交视图里没有任何"
                "间距 2r 的轮廓对 ⇒ 孔/凸台与轴向长度都判不出，**不建特征**"
                "（记缺口，待确认项交 _resolve_questions 裁决）")
            continue
        solid, span_ov = (_rebut_by_section(hint, mats) if mats
                          else (hint.solid, None))
        if solid is True and section_views:
            _rv = str(getattr(hint, 'radius_method', '') or '').rsplit(':', 1)[-1]
            if _rv in section_views:
                # 剖视图里的可见圆 != 凸台：剖切面把孔壁露出来了，实线也能是孔。
                # 实测托架 V1 剖视的 4 个同心小圆被 outline_visible 判成 8 个 boss
                # (还重复) -> X 向发射尺寸 110.28 冲出图纸 84 -> 自检撤回。
                solid = False
                rep.notes.append('剖视圆：r%g 来自剖视图 %s -> 不按可见=凸台，判孔' % (hint.radius, _rv))
        if solid != hint.solid:
            rep.notes.append(
                f"剖面反证：r{hint.radius:g} 在剖视图"
                f"{hint.profile_method.split(':', 1)[-1]} 的圆区间里"
                + ("整段无剖面线 ⇒ 判孔（不是凸台）"
                   if span_ov is not None else
                   "贴一端无剖面线 ⇒ 判孔/腔（不是凸台）"))
        t = _cyl_claim(hint, solid)
        span = span_ov if span_ov is not None else hint.span
        length = (span[1] - span[0]) if span_ov is not None else hint.length
        params: dict[str, Claim] = {}
        if hint.axis.radius is not None:
            params["radius"] = hint.axis.radius
        if span is not None and span[1] > span[0]:
            # 轴向位置（P1-A）：轮廓对的 span 是"从哪儿到哪儿"的实测区间，
            # 换算到模型系后直接就是轴向起点。契约：HOLE 的 axial_at = 孔口、
            # BOSS 的 axial_at = 凸台起始处 —— 两者的几何区间都是 [lo, hi]，
            # 而轴向单位向量恒为 +轴（correspondence 的 dirs 表），故取 lo。
            # 不写它，发射器只能按 0 起：held-out 件上孔全部落到零件外
            # （IMU 基体 y101..121，孔按 0 起 → 一个也没切中）。
            params["axial_at"] = mk_claim(
                span[0], "projection:section_empty_span" if span_ov is not None
                else "projection:outline_pair_span",
                Tier.PROJECTION, ev)
        if length is not None:
            params["height" if t.value == FeatureType.BOSS else "depth"] = mk_claim(
                length, "projection:section_empty_span" if span_ov is not None
                else "projection:outline_pair", Tier.PROJECTION, ev)
        f = Feature(
            id=FeatureId(next_id), type=t, params=params,
            axis=Claim(hint.axis, "projection:circle_plus_outline",
                       Tier.PROJECTION, ev),
            placement=Claim(hint.axis.origin, "projection:cylinder", Tier.PROJECTION,
                            ev),
            source_view=c.views[0] if c.views else "",
            evidence=list(ev),
        )
        out.append(f)
        if t.value == FeatureType.HOLE and "depth" not in params:
            # 文本里点出 `#id.depth` 与 `#id.through`：这两个字段是同一桩
            # 未定事（深度不知道 ⇒ 通孔/盲孔也不知道），求解层的"欠定"兜底
            # 靠这两个记号去重，别只点一个
            rep.questions.add(Question(
                OpenQuestion.MISSING_DIMENSION,
                f"#{f.id}.depth / #{f.id}.through：r{hint.radius:g} 在正交视图里"
                "找不到配对的轮廓 ⇒ 深度未知，通孔/盲孔也未定",
                view=f.source_view, evidence=ev))
        next_id += 1
    return out


def _resolve_questions(rep: RecognizeReport, plan,
                       no_feature: list[CylinderHint],
                       corr: "CorrespondenceResult | None" = None,
                       bindings: "CalloutBindings | None" = None) -> int:
    """分区/轮廓证据已把圆的角色定死 ⇒ **裁决** corr 层留下的歧义疑问。

    ``QuestionList.resolve`` 不删条目：把它移进已裁决区并记下答案与裁决者
    （见 ``model/questions.py``）。只裁决**图元全部有结论**的疑问 —— 一条
    圆边还没定，疑问就原样保留（宁可多问，§3 原则二）。

    四类消解（依据都来自识别期新证据，不是放宽门槛）：
      * 「同一圆心上有 N 条同心圆边」→ ``independent``：每个圆各由分区/
        特征层独立解释（材料分区、切除分区、凸台、或非特征切边）——
        "沉孔/台阶"那个假设需要两个圆**成对**解释同一段轴向，分区读数
        不支持它；
      * 「既有实线对又有虚线对」→ ``boss``/``hole``：分区剪影把该圆
        所在的区域读成了材料/切除（实测 bracket r25.5 材料、r15.7 切除），
        比"实线对长度 vs 虚线对长度"这一路更强；
      * 「消影」→ ``boss``/``hole``：母线带内实/虚并存（半圆柱面或孔壁
        虚线被可见优先去重吃掉的图面），按分区/特征剪影裁决；与特征现值
        相悖时回流改写 type（``_settle_cyl_type``）；
      * 「找不到间距 2r 的轮廓对」→ ``neither``：图纸画了隐藏线仍然全无
        轮廓 ⇒ 非圆柱特征（曲面切边/圆角足迹，实测 r9 = R3 环面相切圆）；
        **已被孔标注绑定的除外** ⇒ ``hole``：图上明写了这是什么孔
        （半剖/简化画法省掉轮廓线，正因如此才需要标注来补）；
        **角色已由分区/特征剪影定死的除外** ⇒ ``boss``/``hole``：
        轮廓对缺席是半剖/简化画法的省笔，不是"非圆柱"的证据（YZYX 5 条）。
    """
    qs = rep.questions
    roles: dict[str, tuple[str, str]] = {}      # 圆边 handle → (种类, 人话)

    def put(hint: CylinderHint, kind: str, text: str) -> None:
        ev = hint.axis.radius.evidence if hint.axis.radius else ()
        for h in ev:
            roles[h] = (kind, text)

    if plan is not None:
        for z in plan.zones:
            what = "材料分区" if z.role == "material" else "切除分区"
            for h in z.hints:
                r = h.axis.radius.value if h.axis.radius else 0.0
                put(h, "material" if z.role == "material" else "cut",
                    f"r{r:g} → {what} z[{z.t_lo:.2f},{z.t_hi:.2f}]")
    for f in rep.part.features:
        if f.type.value not in (FeatureType.HOLE.value, FeatureType.BOSS.value):
            continue
        rad = f.params.get("radius")
        if rad is None or not isinstance(rad.value, (int, float)):
            continue
        kind = "material" if f.type.value == FeatureType.BOSS.value else "cut"
        for h in f.evidence:
            roles.setdefault(h, (
                kind, f"r{float(rad.value):g} → 特征 #{f.id}"
                      f"（{'凸台' if kind == 'material' else '孔'}）"))
    for h in no_feature:
        put(h, "none", f"r{h.radius:g} → 非特征（图上全无间距 2r 的轮廓对）")

    # 圆边 handle → 半径（消影裁决回流改写特征时按**半径**匹配特征，
    # 不能只看 handle —— 同心圆边的证据会被"盘+中心孔"共享，实测
    # r25.5 圆边 handle 同时落在 #3（r15.7 孔）的 evidence 里）
    rad_map: dict[str, float] = {}
    if corr is not None:
        for c in corr.cylinders():
            hint = c.mapping.value
            if isinstance(hint, CylinderHint) and hint.axis.radius is not None:
                for h in hint.axis.radius.evidence:
                    rad_map[str(h)] = hint.axis.radius.value

    n = 0
    for q in list(qs.find(OpenQuestion.AMBIGUOUS_FEATURE)):
        ev = tuple(q.evidence)
        if not ev:
            continue
        # 三类的 evidence 结构不同，**各自的"图元全部有结论"判据也不同**：
        #   · 同心圆：ev = 全部圆边 handle ⇒ 逐条都要在 roles 里；
        #   · 实/虚冲突：ev = (圆边, 实线对 h1/h2, 虚线对 h1/h2) —— **只有
        #     ev[0] 是圆边**，线对 handle 设计上就不进 roles（角色表管的是
        #     圆）⇒ 只看 ev[0]；
        #   · 无轮廓对：ev = (圆边,) ⇒ 必须在 roles 且角色为 none。
        if "同一圆心上有" in q.detail:
            if not all(h in roles for h in ev):
                continue                  # 还有圆边没结论：保留疑问
            ans = ("independent（同一圆心各自成立："
                   + "；".join(roles[h][1] for h in dict.fromkeys(ev)) + "）")
            by = "height:zone" if plan is not None else "recognize:circle_roles"
            if qs.resolve(q, ans, by):
                n += 1
        elif "既有实线轮廓对" in q.detail:
            if ev[0] not in roles:
                continue                  # 圆边还没结论：保留疑问
            kind, text = roles[ev[0]]
            if kind not in ("material", "cut"):
                continue
            ans = (("boss（" if kind == "material" else "hole（") + text
                   + "——实/虚线之争由分区剪影裁决）")
            if qs.resolve(q, ans, "height:zone"):
                n += 1
        elif "消影" in q.detail:
            if ev[0] not in roles:
                continue                  # 圆边还没结论：保留疑问
            kind, text = roles[ev[0]]
            if kind not in ("material", "cut"):
                continue
            ans = ("boss（" if kind == "material" else "hole（") + text \
                + "——实/虚并存之疑由分区/特征剪影裁决）"
            if qs.resolve(q, ans, "recognize:hlr_occlude"):
                n += 1
                _settle_cyl_type(rep, str(ev[0]), kind,
                                 rad_map.get(str(ev[0])))
        elif "找不到间距 2r 的轮廓对" in q.detail:
            bnd = bindings.of(ev) if bindings is not None else None
            if bnd is not None:
                # 绑定在场：疑问问的"是孔还是凸台、轴向多长"已被图上那句话说清
                # （同类圆同视图同半径 ⇒ 疑问按 (kind, view, detail) 去重合并时
                # 绑定的圆全在同一组里，拿合并后的代表 handle 判定成立）
                ans = (f"hole（孔标注「{bnd.callout.text}」："
                       + (f"深 {bnd.callout.depth:g}"
                          if bnd.callout.depth is not None else "未注深度⇒通孔")
                       + (f"，轴向 {bnd.span[0]:.2f}..{bnd.span[1]:.2f} 由轮廓对读出"
                          if bnd.span is not None
                          else "；孔口位置另见疑问")
                       + "—— 图线缺失是半剖/简化画法所致）")
                if qs.resolve(q, ans, "recognize:callout_bind"):
                    n += 1
            elif all(h in roles and roles[h][0] == "none" for h in ev):
                ans = ("neither（图纸画了隐藏线却没有任何间距 2r 的轮廓 ⇒ "
                       "不是孔也不是凸台，是曲面切边/圆角足迹）")
                if qs.resolve(q, ans, "recognize:no_outline_pair"):
                    n += 1
            elif all(h in roles and roles[h][0] in ("material", "cut")
                     for h in ev):
                # 第三出口（v0.6.31）：圆边角色已被分区/特征剪影定死（材料/
                # 切除）—— 半剖省孔壁、简化画法不画轮廓对，让"找不到间距 2r
                # 的轮廓对"成了空证据，由分区剪影裁决（YZYX 5 条：815 材料
                # ⇒ boss，813/82D 切除 ⇒ hole，82B/82C 材料 ⇒ boss）。
                # 混合角色（部分 none）仍保留疑问。
                ks = [roles[h][0] for h in ev]
                kind = "material" if "material" in ks else "cut"
                text = "；".join(dict.fromkeys(roles[h][1] for h in ev))
                ans = ("boss（" if kind == "material" else "hole（") + text \
                    + "——轮廓对缺席之疑由分区/特征剪影裁决）"
                bg = "height:zone" if plan is not None \
                    else "recognize:circle_roles"
                if qs.resolve(q, ans, bg):
                    n += 1
    return n


def _settle_cyl_type(rep: RecognizeReport, handle: str, kind: str,
                     radius: float | None) -> None:
    """裁决与特征现值相悖时，回流改写特征 type（height↔depth 键同步）。

    分区/特征剪影（roles）是比"投影轮廓实/虚"更强的证据。消影/混合壁
    之疑被裁决成与特征现值**相反**的结论时（读成凸台、实际切除区，或
    反过来），把 type Claim 升级为 PROJECTION 级裁决值；一致则只记账
    不改写。改判为孔时通孔/盲孔仍未知，补 MISSING_DIMENSION 疑问
    （§3 原则二：消影场景没有独立的深度证据，宁可多问）。

    匹配特征**同时**看 handle 与半径：同心圆边的证据会被"盘+中心孔"
    共享（实测 r25.5 圆边 handle 落在 #3 r15.7 孔的 evidence 里），
    只按 handle 会把孔误改写成凸台。
    """
    want = FeatureType.BOSS if kind == "material" else FeatureType.HOLE
    for f in rep.part.features:
        if f.type.value not in (FeatureType.HOLE.value, FeatureType.BOSS.value):
            continue
        if handle not in {str(x) for x in f.evidence}:
            continue
        rad = f.params.get("radius")
        if radius is not None and (rad is None
                                   or abs(float(rad.value) - radius) > 0.05):
            continue                      # 共享证据的同心圆边：不是这条
        if f.type.value == want.value:
            return                          # 一致：只记账不改写
        ev = tuple(f.evidence)
        f.type = Claim(want, "recognize:hlr_occlude", Tier.PROJECTION,
                       evidence=ev)
        src, dst = ("height", "depth") if want is FeatureType.HOLE \
            else ("depth", "height")
        if src in f.params and dst not in f.params:
            f.params[dst] = f.params.pop(src)
        rep.notes.append(
            f"特征 #{f.id}：消影/混合壁之疑经分区剪影裁决为"
            f"{'凸台' if want is FeatureType.BOSS else '孔'}，type 改写"
            f"（{src}→{dst} 参数键同步）")
        if want is FeatureType.HOLE:
            rep.questions.add(Question(
                OpenQuestion.MISSING_DIMENSION,
                f"#{f.id}.depth / #{f.id}.through：r{float(f.params['radius'].value):g} "
                "经消影裁决改判为孔，但通孔/盲孔未定（消影场景无独立深度证据）",
                view=f.source_view, evidence=ev))
        return


# ---- 3) 剖面标题给的轴线 ----

def _cylinder_owner(corr: CorrespondenceResult, part: Part,
                    axis: Axis3) -> Feature | None:
    """圆通道里已读出的圆柱 = 标题声明的这条吗？是 ⇒ 返回树里持有它图元的特征。

    判据：半径相容（``MATCH_TOL``）＋轴平行＋轴位一致（``AXIS_POS_TOL``）。
    "持有"按图元 handle 交集找 —— 高度分区的抬升/切除、凸台、孔都是拿圆
    图元建的，handle 就在 ``evidence`` 里。
    """
    assert axis.radius is not None
    best: tuple[float, Feature | None] | None = None
    for c in corr.cylinders():
        hint = c.mapping.value
        if abs(hint.radius - axis.radius.value) > MATCH_TOL:
            continue
        d = axis_distance(hint.axis, axis)
        if d is None or d > AXIS_POS_TOL:
            continue
        hs = set(hint.evidence)
        owner = next((f for f in part.features if hs & set(f.evidence)), None)
        if best is None or d < best[0]:
            best = (d, owner)
        if d == 0.0:
            break
    return best[1] if best is not None else None


def merge_section_axes(corr: CorrespondenceResult, rep: RecognizeReport,
                       part: Part) -> None:
    """把剖面标题/中心线给出的 3D 轴并进特征树。

    三种归宿，按"该轴/该半径是否已被别处表达"排（顺序不能换）：

    1. 已有特征与它**同轴且半径相容**（|Δr| ≤ ``MATCH_TOL``）⇒ 合并
       （标注压投影，证据并起来）。同轴**异径**的特征不是它的宿主 ——
       bracket 塔柱上标题 r25.5（外圆）与树里 #3 r15.7（内孔）同轴，
       只按轴距匹配会把 #3 的半径篡改成 r25.5（v0.6.21 剖面图实测病）。
    2. 圆通道已读出这条圆柱（半径相容＋轴位一致）⇒ 事实已在树里
       （高度分区/凸台/孔），**不新建孤儿特征**，标题证据并给持有该
       圆图元的特征，只记账。
    3. 都没有且**带半径** ⇒ 图纸明写的一处孔/凸台，建成新特征；
       不带半径的中心线（``radius is None``）⇒ 别硬造特征，只记待确认。
       半径来自十字中心线交点上的圆（method ``centerline:*``）时**不建** ——
       那只是圆通道的复述，圆没建成特征是圆通道自己的结论（无轮廓对/已被
       分区表达），疑问在那边已经报过，这里再报一次是同一桩事的第二种问法。
    """
    for c in corr.axes():
        axis = c.mapping.value
        assert isinstance(axis, Axis3)
        r_new = axis.radius
        same: list[tuple[float, Feature]] = []
        for f in part.features:
            if f.axis is None or f.axis.value is None:
                continue
            d = axis_distance(f.axis.value, axis)
            if d is None or d > AXIS_POS_TOL:
                continue
            old = f.params.get("radius")
            if (r_new is not None and old is not None and old.value is not None
                    and abs(old.value - r_new.value) <= MATCH_TOL):
                same.append((abs(old.value - r_new.value), f))
        if same:
            same.sort(key=lambda t: t[0])
            _absorb(same[0][1], axis, c, rep)
            continue
        if r_new is None:
            # 先问轮廓弧：这条轴旁边若立着一条被判为轮廓弧的弧（同轴），
            # 那"缺半径"是误诊 —— 半径图上有（弧就是它的读数），缺的是**形状
            # 识别**（拱顶/剖分面半圆孔等，见 ``_profile_arc``）。那桩事已在
            # 对应层报过 UNRECOGNIZED_PROFILE 疑问，这里不换一个说法再报一遍
            # （本函数自己的规矩：同一桩事只报一次）。
            pals = [p for p in corr.profiles
                    if (dd := axis_distance(p.axis, axis)) is not None
                    and dd <= AXIS_POS_TOL]
            if pals:
                rep.notes.append(
                    f"{'×'.join(c.views)} 的中心线轴与轮廓弧同轴（"
                    + "、".join(sorted(f"{p.view} r{p.axis.radius.value:g}"
                                       for p in pals))
                    + "）—— 半径图上有、形状未识别，疑问已在轮廓弧一处报过")
                continue
            rep.questions.add(Question(
                OpenQuestion.MISSING_DIMENSION,
                f"{'×'.join(c.views)} 的中心线定出一条 3D 轴"
                f"（过 {'(' + ', '.join(f'{q:.2f}' for q in (axis.origin.x, axis.origin.y, axis.origin.z)) + ')'}），"
                "但图纸没给它的半径 ⇒ 是参考轴还是某个特征的轴未定",
                evidence=tuple(e for _, e in c.refs)))
            continue
        owner = _cylinder_owner(corr, part, axis)
        if owner is not None:
            for e in (h for _, h in c.refs):
                if e not in owner.evidence:
                    owner.evidence.append(e)
            rep.notes.append(
                f"r{r_new.value:g} 轴（{'中心线交点' if str(r_new.method).startswith('centerline:') else '剖面标题'}）"
                f"与已读圆柱重合（宿主 #{owner.id}）⇒ 只并证据，不另建特征")
            continue
        if str(r_new.method).startswith("centerline:"):
            rep.notes.append(
                f"十字中心线交点 r{r_new.value:g} 处不另建特征"
                "（半径是圆通道的复述，该圆未成特征 —— 疑问在圆通道那边）")
            continue
        f = Feature(
            id=part.next_id(),
            type=Claim(FeatureType.HOLE, "note:section_title", Tier.ANNOTATED,
                       evidence=axis.radius.evidence),
            params={"radius": axis.radius,
                    "through": mk_claim(True, "note:section_title", Tier.ANNOTATED,
                                        axis.radius.evidence)},
            axis=Claim(axis, "note:section_title", Tier.ANNOTATED,
                       axis.radius.evidence),
            placement=Claim(axis.origin, "note:section_title", Tier.ANNOTATED,
                            axis.radius.evidence),
            source_view=c.views[0] if c.views else "",
            evidence=list(axis.radius.evidence),
        )
        part.add(f)
        rep.notes.append(
            f"#{f.id} 由剖面标题建成：r{axis.radius.value:g} 轴沿 "
            f"{_axis_name(axis.direction)}")


def _absorb(f: Feature, axis: Axis3, c, rep: RecognizeReport) -> None:
    """同一根轴的二次声明并进已有特征：值取高 tier，证据合起来。"""
    old = f.params.get("radius")
    new = axis.radius
    if new is not None and old is not None:
        merged, conflict = merge_with_conflict(
            old, new, label=f"#{f.id} 半径的两路声明")
        f.params["radius"] = merged
        if conflict is not None:
            rep.conflicts.append(conflict)
        if new.tier > old.tier:
            rep.notes.append(
                f"#{f.id} 半径被剖面标题精化：{old.value:g} → {new.value:g}"
                f"（{old.tier.name} → {new.tier.name}）")
    ev = new.evidence if new is not None else ()
    for h in ev:
        if h not in f.evidence:
            f.evidence.append(h)
    rep.notes.append(f"#{f.id} 与 {'×'.join(c.views)} 的轴线并为一处"
                     f"（共 {len(f.evidence)} 项依据）")


def _material_extent(base: Feature, rep: "RecognizeReport | None" = None
                     ) -> dict[str, float]:
    """基体在三个模型轴上的"材料厚度"（轮廓环/包围盒同一口径：轮廓跨度）。

    拉伸方向上是 ``length``；轮廓平面内的两轴上是轮廓的宽/高
    （``profile_span`` —— 点列取 max、Profile2 取 bbox，见 geom2d）。
    写成一张表而不是"孔轴必须与拉伸方向同向才判"—— PF60K 的孔沿 z、
    基体沿 y 拉伸，孔轴与拉伸方向不同，但 z 向的材料厚度就是轮廓的
    z 跨度，照样能判。

    回转体（法兰/盘）走另一支：轴向厚度 = 母线沿轴的最大坐标，两个径向
    尺寸 = 2×最大半径。**基体可能是 REVOLVE 而不是 BASE**（圆轮廓走
    `_revolve_base`），只认 "base" 会让整张表取不出来 —— 实测 flange_d80 /
    法兰练习 四个 Ø8 孔因此一个 `through` 都没挂上，发射器直接以缺参数拒绝。
    """
    dir_name = base.params["dir"].value
    b1, b2 = _PLANE_AXES[dir_name]
    if base.type.value == FeatureType.REVOLVE.value:
        prof = base.params["radius_profile"].value
        r = max(float(rr) for _, rr in prof)
        return {dir_name: max(float(t) for t, _ in prof), b1: 2.0 * r, b2: 2.0 * r}
    w1, w2 = profile_span(base.params["profile"].value)
    # 高度分解成立时 ``length`` **不再是材料厚度**（基体已降到最低公共顶面，
    # 抬升区把材料补回去）—— 沿拉伸方向的厚度改取图纸读出的材料总跨度。
    # 不这么换，bracket 的 r15.7 环孔（深 44 vs 分解后基体 22）会被判成通孔
    # 之外的东西…… 更糟的是 r6 槽（深 28）也会被判通孔
    zones = getattr(rep, "zones", None)
    t = float(base.params["length"].value)
    if zones is not None:
        t = zones.span()[1] - zones.span()[0]
    return {dir_name: t, b1: w1, b2: w2}


def derive_through(part: Part, rep: RecognizeReport) -> None:
    """通孔还是盲孔 —— 由「孔深 vs 该轴上的材料厚度」推（旧管线全靠猜）。

    材料厚度取基体在该轴上的跨度。基体目前只有包围盒级精度，故
    tier=DERIVED 而不是 ANNOTATED —— 但它至少是**推出来的**，
    依据（深度/厚度两个数）写进报告，而不是一个静默的 False。

    每一处孔都必须有 ``through``：发射器不知道"通孔"该不该默认，
    缺参数就抛异常。所以定不下来的地方给 GUESS 值 + 备选 + 缺口计数，
    而不是让字段缺席。
    """
    base = next((f for f in part.features
                 if f.type.value in ("base", "revolve")), None)
    if base is None:
        return
    thick = _material_extent(base, rep)
    unknown = 0
    for f in part.features:
        if f.type.value != "hole":
            continue
        cur = f.params.get("through")
        if cur is not None and (cur.tier > Tier.DERIVED or cur.tier == Tier.USER):
            # 图纸明写的（剖面标题「穿…孔轴」）不降级；用户 brief 明写的
            # （通/盲 + 深度）同样不降级 —— USER 夹在 PRIOR 与 PROJECTION
            # 之间，单靠 ``> Tier.DERIVED`` 会把 brief 覆盖掉
            continue
        depth = f.params.get("depth")
        ax = f.axis.value if f.axis is not None else None
        name = _axis_name(ax.direction) if ax is not None else ""
        mat = next((v for k, v in thick.items()
                    if name in (f"+{k.upper()}", f"−{k.upper()}")), None)
        ev = tuple(f.evidence[:1])
        if depth is not None and mat is not None:
            through = depth.value >= mat - AXIS_POS_TOL
            f.params["through"] = Claim(through, "derived:depth_vs_material",
                                        Tier.DERIVED, ev)
            rep.notes.append(
                f"#{f.id} 深 {depth.value:.2f} vs 该轴材料厚 {mat:.2f} ⇒ "
                f"{'通孔' if through else '盲孔'}")
            continue
        # 深度不知道（没配到轮廓对），或孔轴不是主轴（材料厚度算不出来）
        # ⇒ 按制图惯例"没画底轮廓即通孔"取 True，但配对失败也有同样表现：
        # 只给 GUESS 并保留 False 作备选（歧义不消解）
        f.params["through"] = Claim(True, "unresolved:no_bottom_contour",
                                    Tier.GUESS, ev, alternatives=(False,))
        unknown += 1
    if unknown:
        rep.notes.append(
            f"{unknown} 处孔的通孔/盲孔未定（深度或该轴材料厚度缺失）⇒ "
            "暂按通孔、备选盲孔")


#: ``axial_at`` 里**坐标在图纸系**的那几种方法（P1-A 平移的适用表）。
#: 反例（本表绝不收录）：``height:zone_cut`` / ``projection:side_axis_span``
#: （高度分解只在棱柱基体上跑，发射系与图纸系重合）、``revolve:*`` /
#: ``axis_bore:*`` / ``side_axis:*``（本来就按发射系/轴系写）、
#: ``derived:through_base_span``（本函数刚写的，已是发射系）。
_DRAWING_SPAN_METHODS = frozenset({
    "projection:outline_pair_span",     # cylinder_features 的轮廓对
    "projection:outline_pair",          # callouts 本圆轮廓对
    "callout:group_span",               # callouts 组内传播
    "zone:concentric_mouth",            # 孔口=同心分区顶面（图纸系读数）
})

#: ``axial_at`` 是**切刀下界哨兵**而不是读数的方法（通孔"下界不拘"那条路）。
#: 它们原先一律写 0.0（``callouts._THROUGH_START``）——在图纸原点落在材料
#: 内部、或材料全在负半轴时，发射器的 ``t_lo = min(t0, t_hi−EPS)−EPS``
#: 会把"通孔"切成半截（只剩 t0 以上的材料被去掉）。故这里把它们换成
#: **基体材料端**（同一套 ``_base_emit_range``），几何上严格等价于"切穿"。
_THROUGH_SENTINEL_METHODS = frozenset({
    "convention:no_depth_means_through",
    "annotation:hole_callout",
})


def _axis_name(d: Vector3) -> str:
    for name, v in (("+X", (1, 0, 0)), ("−X", (-1, 0, 0)), ("+Y", (0, 1, 0)),
                    ("−Y", (0, -1, 0)), ("+Z", (0, 0, 1)), ("−Z", (0, 0, -1))):
        if max(abs(d.x - v[0]), abs(d.y - v[1]), abs(d.z - v[2])) < 1e-6:
            return name
    return f"({d.x:.2f},{d.y:.2f},{d.z:.2f})"


def _total_span(corr, axis: str) -> tuple[float, float] | None:
    """零件在某个模型轴上的总跨度（所有视图给出的最大值）。"""
    spans = [f.model_span(axis) for f in corr.frames.values()]
    spans = [s for s in spans if s is not None]
    if not spans:
        return None
    return (min(s[0] for s in spans), max(s[1] for s in spans))


def _coord(p: Point3, axis: str) -> float:
    return float({"x": p.x, "y": p.y, "z": p.z}[axis])


def _base_emit_range(base: Feature | None, axis: str
                     ) -> tuple[float, float] | None:
    """基体在**发射坐标系**里沿某个模型轴的材料区间 (lo, hi)。

    这张表是 P1-A 的锚：特征树的轴向坐标必须和基体在同一坐标系里。
    两种基体的口径不同（这是既有实现，不是本函数引入的）：

    * **BASE（棱柱）**：``origin`` 就是图纸系里的轮廓角点，profile 坐标
      相对它 ⇒ 发射坐标 = 图纸坐标，平移量 0。
    * **REVOLVE（回转体）**：``radius_profile`` 的沿轴坐标**相对轴原点**，
      而 ``_revolve_base`` 的轴原点沿轴分量恒为 0 ⇒ 基体总落在 0 起，
      图纸里的轴向偏移（实测法兰练习前视图 v=1786.7..1806.7）没有带进来。
      两者的差就是需要的平移量；不补，span 读出的 ``axial_at`` 会落到
      零件外（法兰练习的 Ø10 通孔会被切成零厚度圆盘）。

    回转体的径向轴：材料区间 = 轴原点 ± 母线最大半径（母线绕轴回转）。
    """
    if base is None:
        return None
    if base.type.value == FeatureType.REVOLVE.value:
        prof = base.params.get("radius_profile")
        ax = base.axis.value if base.axis is not None else None
        if prof is None or ax is None:
            return None
        name = _axis_name(ax.direction)
        if name[:1] not in "+−":
            return None
        ax_axis = name[-1].lower()
        pts = [(float(t), float(r)) for t, r in prof.value]
        if axis == ax_axis:
            sgn = 1.0 if name.startswith("+") else -1.0
            o = _coord(ax.origin, axis)
            vals = [o + sgn * t for t, _ in pts]
            return (min(vals), max(vals))
        rmax = max(r for _, r in pts)
        o = _coord(ax.origin, axis)
        return (o - rmax, o + rmax)
    if base.type.value != FeatureType.BASE.value:
        return None
    dirn = base.params.get("dir")
    org = base.params.get("origin")
    length = base.params.get("length")
    if dirn is None or org is None or length is None:
        return None
    dirn = dirn.value
    org = org.value
    if axis == dirn:
        o = _coord(org, axis)
        return (o, o + float(length.value))
    b1, b2 = _PLANE_AXES[dirn]
    if axis not in (b1, b2):
        return None
    prof = base.params.get("profile")
    if prof is None:
        return None
    if isinstance(prof.value, Profile2):
        bb = prof.value.bbox()
        rng = (bb.xmin, bb.xmax) if axis == b1 else (bb.ymin, bb.ymax)
    else:
        w1, w2 = profile_span(prof.value)
        rng = (0.0, w1) if axis == b1 else (0.0, w2)
    o = _coord(org, axis)
    return (o + rng[0], o + rng[1])


def _axis_shift(base: Feature | None, corr, axis: str) -> float:
    """图纸系 → 发射系的轴向平移量（基体区间低端之差）。

    只在**回转体基体的轴向**上非 0（``_revolve_base`` 把沿轴坐标写成 0 起，
    图纸里的轴向偏移没有带进发射系）。两条"必为 0"的情形要显式返回 0，
    不能靠区间相减碰运气：

    * 棱柱基体：``origin`` 就取图纸跨度下界（``ir_point(…, lo1, lo2, t_lo)``）
      ⇒ 两套系本来就重合；
    * 回转体的**径向**轴：``origin`` 的径向坐标来自 ``to_model`` 换算，
      仍是图纸系 ⇒ 两套系也重合（用总区间相减反而会被"轴外还有别的特征"
      拉出假平移）。
    """
    if base is None or base.type.value != FeatureType.REVOLVE.value:
        return 0.0
    ax = base.axis.value if base.axis is not None else None
    if ax is None:
        return 0.0
    name = _axis_name(ax.direction)
    if name[:1] not in "+−" or name[-1].lower() != axis:
        return 0.0
    draw = _total_span(corr, axis)
    emit = _base_emit_range(base, axis)
    if draw is None or emit is None:
        return 0.0
    return emit[0] - draw[0]


def bind_axial_positions(part: Part, rep: RecognizeReport, corr) -> None:
    """轴向起点收口（P1-A）：每条 HOLE/BOSS 的 ``axial_at`` 都必须在发射系。

    三件事，按证据强弱依次做：

    1. **平移**：识别期由轮廓对 span 读出的起点是**图纸系**坐标；回转体基体
       的发射系相对图纸系有一个轴向平移（``_axis_shift``）。不补这一步，
       法兰练习的 Ø10 通孔会被切到 1786 之外（旧行为"按 0 起"恰好落在
       发射系的 0，是巧合而不是读数）。
    2. **通孔补齐起点**：材料必在孔口的 +轴向 一侧（发射器契约），故起点取
       基体材料区间里与 +轴向相反的那一端 —— 几何推论（tier=DERIVED），
       不是"默认 0"。实测 IMU 基体在 y101..121，通孔按 0 起时一个也没切中
       材料（+10.05% 静默错误的主因）。
    3. **盲孔 / 凸台无依据 ⇒ 拦路**：没有 span 就没有孔口/起始处，按 §3
       原则二报疑问，不许交给发射器按 0 起（那会把孔切到零件外、把凸台
       长到空气里）。

    轴向非主轴（斜孔）时区间表里没有可用行 —— 只记账，不改。
    """
    base = next((f for f in part.features
                 if f.type.value in (FeatureType.BASE.value,
                                     FeatureType.REVOLVE.value)), None)
    for f in part.features:
        if f.type.value not in (FeatureType.HOLE.value, FeatureType.BOSS.value):
            continue
        ax = f.axis.value if f.axis is not None else None
        if ax is None:
            continue
        name = _axis_name(ax.direction)
        if name[:1] not in "+−":
            continue                     # 斜轴：跨度/基体区间都无定义
        axis = name[-1].lower()
        # DERIVED 级必须带证据（Claim 不变式）：特征自己没有就借基体的 ——
        # "材料从哪儿起"本来就是基体读出来的
        ev = tuple(f.evidence[:1]) or (tuple(base.evidence[:1]) if base else ())

        cur = f.params.get("axial_at")
        if cur is not None:
            th = f.params.get("through")
            through = bool(th.value) if th is not None else False
            if through and cur.method in _THROUGH_SENTINEL_METHODS:
                # 通孔哨兵（0.0）⇒ 换成基体材料端：几何等价于"切穿"，
                # 但不再依赖"图纸原点恰在材料外侧"这个未言明的巧合
                emit = _base_emit_range(base, axis)
                if emit is not None:
                    val = emit[0] if name.startswith("+") else emit[1]
                    if abs(float(cur.value) - val) > 1e-9:
                        f.params["axial_at"] = Claim(
                            val, "derived:through_base_span",
                            Tier.DERIVED if ev else Tier.GUESS, ev)
                        rep.notes.append(
                            f"#{f.id} 通孔切刀下界由哨兵 {float(cur.value):g}"
                            f" 换成基体材料端 {val:.2f}（derived:through_base_span）")
                continue
            # 只有"从图纸系读出的 span"需要平移；分区切/剖面标题/标注
            # 各自已经与基体同源，不动（避免二次平移）
            if cur.method in _DRAWING_SPAN_METHODS:
                shift = _axis_shift(base, corr, axis)
                if abs(shift) > 1e-9:
                    val = float(cur.value) + shift
                    alts = tuple(
                        float(a) + shift if isinstance(a, (int, float)) else a
                        for a in cur.alternatives)
                    f.params["axial_at"] = Claim(
                        val, cur.method, cur.tier, cur.evidence,
                        tuple(a for a in alts if a != val))
                    rep.notes.append(
                        f"#{f.id} 轴向起点图纸系 {float(cur.value):.2f}"
                        f" → 发射系 {float(cur.value) + shift:.2f}"
                        f"（回转体基体的轴向平移 {shift:+.2f}）")
            continue

        if f.type.value == FeatureType.HOLE.value:
            th = f.params.get("through")
            through = bool(th.value) if th is not None else False
            if through:
                emit = _base_emit_range(base, axis)
                if emit is not None:
                    # t = (p−o)·d：d 指向 +轴 ⇒ 起点取低端；d 指向 −轴 ⇒ 取高端
                    val = emit[0] if name.startswith("+") else emit[1]
                    f.params["axial_at"] = Claim(
                        val, "derived:through_base_span",
                        Tier.DERIVED if ev else Tier.GUESS, ev)
                    rep.notes.append(
                        f"#{f.id} 通孔没有轮廓对 span ⇒ 轴向起点取基体材料端 "
                        f"{val:.2f}（{name} 向，derived:through_base_span）")
                else:
                    rep.notes.append(
                        f"#{f.id} 通孔没有轮廓对 span，基体区间也取不到 ⇒ "
                        "发射器按 0 起（未消除的缺口）")
                continue
            # brief 把一条投影通孔改判成盲孔时，孔口面同样落在基体材料端
            # （材料必在孔口的 +轴向 一侧，与通孔切刀下界同一条几何契约）。
            # 只对**brief 明确断言过**的盲孔这么做 —— 图纸自己读出的盲孔
            # 没有孔口证据时仍旧拦路（原则二），不能拿这条当默认 0 的后门。
            dep = f.params.get("depth")
            by_brief = (dep is not None and dep.method.startswith("user:brief")) \
                or (th is not None and th.method.startswith("user:brief"))
            if by_brief and dep is not None:
                emit = _base_emit_range(base, axis)
                if emit is not None:
                    val = emit[0] if name.startswith("+") else emit[1]
                    f.params["axial_at"] = Claim(
                        val, "derived:brief_blind_mouth",
                        Tier.DERIVED if ev else Tier.GUESS, ev)
                    rep.notes.append(
                        f"#{f.id} 盲孔由用户 brief 声明、孔口图上未读出 ⇒ "
                        f"孔口取基体材料端 {val:.2f}（{name} 向，"
                        f"derived:brief_blind_mouth；要改端面请在 brief 里"
                        f"给 direction/axial_at）")
                    continue

        # 盲孔 / 凸台：起点无依据 ⇒ 拦路（发射器的 0 默认不是读数）
        what = "孔口" if f.type.value == FeatureType.HOLE.value else "凸台起始处"
        detail = (f"#{f.id}.axial_at：{'盲孔' if f.type.value == FeatureType.HOLE.value else '凸台'}"
                  f"的{what}位置图上没有读出（无轮廓对 span / 无分区切 / 无标注）"
                  f"—— 按 0 起会把特征放到零件外")
        key = f"#{f.id}.axial_at"
        if not any(key in q.detail for q in rep.questions):
            rep.questions.add(Question(
                OpenQuestion.MISSING_DIMENSION, detail,
                view=f.source_view, evidence=ev))


# ---- 4) 约定：阵列 / 螺纹 / 对称 ----

def pattern_features(conv, corr: CorrespondenceResult, rep: RecognizeReport,
                     part: Part) -> list[Feature]:
    """均布孔阵列 ⇒ PATTERN 特征（child 指向被阵列的那个孔）。

    ``Pattern`` 是**图纸系**表达（与 ``Symmetry`` 同理），必须经视图坐标系
    翻到模型系才能与孔轴比位置 —— 直接拿图纸坐标比模型坐标是"看着像对上了"
    的经典错法。
    """
    from ..conventions import ConvKind
    out: list[Feature] = []
    if conv is None:
        return out
    for c in conv.of_kind(ConvKind.PATTERN):
        p = c.value
        frame = corr.frames.get(p.view)
        if frame is None:
            rep.questions.add(Question(
                OpenQuestion.AMBIGUOUS_VIEW,
                f"{p.view} 认出 {p.n}×φ{2 * p.hole_radius:g} 的均布阵列"
                f"（分布圆 R{p.radius:g}），但该视图没有坐标系 ⇒ "
                "阵列中心在模型系里的位置未定",
                view=p.view, evidence=c.evidence))
            continue
        center3 = frame.to_model(p.center.x, p.center.y)
        # 被阵列的孔**不在分布圆心上**，而在分布圆上：判据是"孔轴到阵列中心的
        # **面内**距离 ≈ 分布圆半径"且"半径 ≈ 阵列孔半径"。早期版本比的是
        # 轴心到圆心的距离 ≤ 容差（= 在圆心处找孔），PF60K 上必然找不到 child
        child = None
        on_circle = 0
        for f in part.features:
            if f.type.value == "pattern" or f.axis is None or f.axis.value is None:
                continue
            r = f.params.get("radius")
            if r is None or abs(r.value - p.hole_radius) > 0.05:
                continue
            o = f.axis.value.origin
            cm = {"x": o.x, "y": o.y, "z": o.z}
            cn = {"x": center3.x, "y": center3.y, "z": center3.z}
            d = ((cm[frame.u_axis] - cn[frame.u_axis]) ** 2
                 + (cm[frame.v_axis] - cn[frame.v_axis]) ** 2) ** 0.5
            if abs(d - p.radius) <= AXIS_POS_TOL:
                if child is None:
                    child = f
                on_circle += 1
        params = {
            "kind": mk_claim("circular", "convention:pattern", Tier.CONVENTION,
                             c.evidence),
            "count": mk_claim(p.n, "convention:pattern", Tier.CONVENTION,
                              c.evidence),
            "bc_radius": mk_claim(p.radius, "convention:pattern", Tier.CONVENTION,
                                  c.evidence),
            "start_deg": mk_claim(p.angles[0] if p.angles else 0.0,
                                  "convention:pattern", Tier.CONVENTION,
                                  c.evidence),
        }
        f = Feature(
            id=part.next_id(),
            type=Claim(FeatureType.PATTERN, "convention:pattern",
                       Tier.CONVENTION, c.evidence),
            params=params,
            placement=Claim(center3, "convention:pattern",
                            Tier.CONVENTION, c.evidence),
            source_view=p.view, evidence=list(c.evidence),
        )
        if child is not None:
            f.depends_on.append(child.id)
            f.params["child"] = mk_claim(child.id, "convention:pattern",
                                         Tier.CONVENTION, c.evidence)
            if on_circle >= p.n:
                # 图上 n 个圆**全部逐个画出**且各有独立特征 ⇒「均布阵列」与
                # 「n 个独立孔位」两种读法的位置逐个相同，阵列只是给分布加注
                # （发射器的覆盖去重保证不重复建）—— 这正是"图上没写「均布」
                # 字样"那条疑问的消解依据：不靠默认值，靠两读等效。
                for q in rep.questions.find(OpenQuestion.AMBIGUOUS_FEATURE,
                                            view=p.view,
                                            detail_contains="等距落在"):
                    rep.questions.resolve(
                        q, "均布阵列（n 个圆全部有独立特征，与逐孔读法位置一致）",
                        "convention:pattern_read_all")
        else:
            rep.questions.add(Question(
                OpenQuestion.AMBIGUOUS_FEATURE,
                f"认出 {p.n}×φ{2 * p.hole_radius:g} 的均布阵列（分布圆 R{p.radius:g}），"
                "但没找到被阵列的那个孔 ⇒ 阵列挂在哪个特征上未定",
                view=p.view, evidence=c.evidence))
        out.append(f)
    return out


def thread_links(conv, rep: RecognizeReport, part: Part) -> int:
    """螺纹标注挂到对应的孔上（挂不上就报出来，不静默丢）。"""
    from ..conventions import ConvKind
    n = 0
    if conv is None:
        return 0
    for c in conv.of_kind(ConvKind.THREAD):
        spec = c.value
        for f in part.features:
            if f.axis is None or f.axis.value is None:
                continue
            if spec.hole_ref is None or spec.hole_ref not in f.evidence:
                continue
            f.params["thread"] = mk_claim(spec.code, "convention:thread_code",
                                          Tier.CONVENTION, (spec.text_ref,))
            n += 1
            break
    return n


def symmetries(conv, corr: CorrespondenceResult, part: Part,
               rep: RecognizeReport) -> None:
    """对称面 —— 约定层给的是**图纸系**，这里翻成模型系。

    翻译需要视图坐标系（``ViewFrame``）：图纸里的"竖中心线"在模型系是
    垂直于该视图 u 轴的那个面。这一步是 views 层的存在价值之一 ——
    约定层只说"这张图上 u 向对称"，不抢答模型轴。
    """
    from ..conventions import ConvKind
    if conv is None:
        return
    for c in conv.of_kind(ConvKind.SYMMETRY):
        s = c.value
        frame = corr.frames.get(s.view)
        if frame is None:
            rep.questions.add(Question(
                OpenQuestion.AMBIGUOUS_VIEW,
                f"{s.view} 判出{'左右' if s.which == 'u' else '上下'}对称，"
                "但该视图没有坐标系 ⇒ 对称面在模型系里的位置未定",
                view=s.view, evidence=c.evidence))
            continue
        if s.which == "u":
            at = frame.u_to_model(s.at)
            normal = _axis_vector(frame.u_axis)
        else:
            at = frame.v_to_model(s.at)
            normal = _axis_vector(frame.v_axis)
        point = {'x': Point3(at, 0.0, 0.0), 'y': Point3(0.0, at, 0.0),
                 'z': Point3(0.0, 0.0, at)}[frame.u_axis if s.which == "u"
                                            else frame.v_axis]
        part.symmetry.append(Claim(SymmetryOp(normal.normalized(), point),
                                   f"convention:symmetry:{s.view}",
                                   Tier.CONVENTION, c.evidence))
        rep.notes.append(
            f"对称面：法向 {_axis_name(normal)} 过 {frame.u_axis if s.which == 'u' else frame.v_axis}"
            f"={at:.2f}（支撑率 {s.support:.0%}）")


def _axis_vector(name: str) -> Vector3:
    return {"x": Vector3(1.0, 0.0, 0.0), "y": Vector3(0.0, 1.0, 0.0),
            "z": Vector3(0.0, 0.0, 1.0)}[name]


# ---- 主入口 ----

def recognize(d, corr: CorrespondenceResult, conv=None,
              qs: QuestionList | None = None,
              brief=None) -> RecognizeReport:
    """图纸 → 特征树（含待确认项）。

    ``d`` 是已过 ``detect_views``/``type_views`` 的 ``Drawing``。
    ``brief`` 是可选 ``evidence.brief.UserBrief``：用户在生成前写的零件
    描述。它只在图纸读不出/读歧义的地方补话（``Tier.USER``，低于投影与
    标注），落点见 ``features.brief_apply``。
    """
    questions = qs if qs is not None else QuestionList()
    rep = RecognizeReport(part=Part(questions=questions), questions=questions,
                          brief=brief)
    if not corr.frames:
        rep.questions.add(Question(
            OpenQuestion.UNKNOWN_VIEW, "没有可用的视图坐标系，无法识别特征"))
        return rep

    part = rep.part
    if conv is not None:                    # 约定先行：对称/阵列要挂到特征上
        symmetries(conv, corr, part, rep)
    # 孔标注绑定（``conventions.callout`` 的消费端）：图上明写的「n~∅d 深h」
    # 落到具体的圆上。**必须先于高度分解**——被绑定的圆不再当分区依据
    # （见 height_zones.decompose 的 exclude），否则它们会被分区消费掉，
    # 轮不到 cylinder_features 按标注建孔（实测 YZYX：23 个分区吃掉了
    # **全部** 23 条圆提示）。
    from .callouts import bind_hole_groups
    binds = bind_hole_groups(conv, corr, d)
    for nt in binds.notes:
        rep.notes.append("孔标注：" + nt)

    base = base_feature(d, corr, rep, brief=brief)
    part.add(base)
    rv = rep.revolve
    next_id = 1
    skip = _base_outline(base)
    if rv is not None:
        # 回转体的附属体（方料块 × N、键槽）紧随基体进树 —— 它们都是
        # **材料/切除**，顺序只对发射器的布尔序列有意义（材料先、切除后，
        # 圆柱特征在更后面，天然满足）
        solids = list(rv.solids) + ([rv.pocket] if rv.pocket is not None else [])
        for f in solids:
            f.id = FeatureId(next_id)
            part.add(f)
            next_id += 1
        if rv.cone is not None:
            # 锥化过渡区：独立锥台 REVOLVE（材料）+ 4 个 POCKET 帽切 +
            # 内腔补偿切（HOLE/环带 POCKET——锥台实心盘填掉的内腔切回）。
            # 与键槽同纪律——都紧跟基体进树，布尔序由 LAYER 保证
            # （REVOLVE=0 < POCKET=3 = HOLE=3；帽切与补偿切无空间交集）
            for f in [rv.cone.cone] + rv.cone.caps + rv.cone.restores:
                f.id = FeatureId(next_id)
                part.add(f)
                next_id += 1
        skip = rv.skip_outline          # 跳过**全部** Rset 同心圆（不只最外）
        rep.notes.append(
            f"附着：方料 {len(rv.solids)} 块、键槽 {'有' if rv.pocket else '无'}"
            f"，特征自 #{next_id} 号续编")
    else:
        # 高度分解（阶段 7）：基体目前是"俯视轮廓 × 全高"，而真实零件在
        # 轮廓内**分区不同高**（臂薄、腹板中、环台高）—— 侧视图剪影给出
        # 每块的顶/底，轮廓里的圆给出分区边界。成立时基体就地降高、
        # 抬升区与切除区作为 BASE/HOLE/POCKET 紧随基体进树；不成立只记账。
        from .height_zones import decompose, side_axis_spans
        plan = decompose(d, corr, base, rep, exclude=binds.handles())
        rep.zones = plan
        if plan is not None:
            first = next_id
            for f in plan.features():
                f.id = FeatureId(next_id)
                part.add(f)
                next_id += 1
            done = {id(h) for h in plan.consumed()}
            prev = skip

            def skip(hint: CylinderHint) -> bool:
                return ((prev is not None and prev(hint)) or id(hint) in done)
            rep.notes.append(
                f"高度分解：{len(plan.raises)} 块抬升区、{len(plan.cuts)} 块"
                f"切除区自 #{first} 号续编（这些圆已由分区表达，不再重复建圆柱）")
    # 内腔轮廓：基体视图里**隐藏线围出的面** = 从外表面开进去的缺口/腔。
    # 外环只描述最外一圈，这类结构此前没有消费者（IMU 两个 L 形角缺口被
    # 基体填成实心）。只在基体视图取（其它视图的隐藏面是凸台/孔的背面
    # 轮廓）；沿轴范围由垂直视图多数票读，读不到不建（原则二）。
    # 判据与反例见 inner_profiles 模块文档。
    from .inner_profiles import inner_pockets
    for f in inner_pockets(d, corr, base, rep):
        f.id = FeatureId(next_id)
        part.add(f)
        next_id += 1
    # 外表面开口：圆所在的视图里，**可见面**的边界除孔提示圆边外还有其它段
    # ⇒ 开口不是圆孔，是整个面的轮廓（stadium 槽、钥匙孔）。命中的提示由
    # 这条 POCKET 覆盖，从 cylinder_features 的 skip 里排除（见该模块文档）。
    from .openings import opening_pockets
    open_feats, open_used = opening_pockets(d, corr, base, rep)
    for f in open_feats:
        f.id = FeatureId(next_id)
        part.add(f)
        next_id += 1
    if open_used:
        prev_open = skip

        def skip(hint: CylinderHint) -> bool:
            return ((prev_open is not None and prev_open(hint))
                    or id(hint) in open_used)
        rep.notes.append(
            f"开口：{len(open_used)} 条孔的圆边已并入 POCKET 轮廓，"
            "不再单独建圆柱")
    # 绕坐标轴的回转族（YZYX 塔/盘/止口/侧裙）：端视图里的**短弧簇**（同圆心
    # ≥3 条互异半径、画不满的轮廓弧）定出回转轴，子午视图的轴向线跨视图取交
    # 得母线。`detect_revolve` 的入口是圆柱提示（圆边 ≥ 3），短弧全被它当
    # "不是圆"丢掉了——这里正是那批弧的出口。不成立时零命中。
    from .axis_revolve import detect_axis_revolve
    for f in detect_axis_revolve(d, corr, rep):
        f.id = FeatureId(next_id)
        part.add(f)
        next_id += 1
    if rep.zones is not None:
        # 孔口定位（§C6 第三段）：标注给了深度、轮廓对却没读到的孔组，用
        # **同心材料分区的顶面**定孔口（4~∅10-7H 深25 ⇒ z[120,145]）。
        # 必须在 cylinder_features 之前 —— 那里按绑定建孔，无 span 即拒绝发射。
        from .callouts import infer_callout_mouth_spans
        if infer_callout_mouth_spans(binds, corr, rep.zones, rep.notes):
            rep.notes.append(
                "孔口定位：轮廓对缺席的标注孔由同心材料分区顶面定出孔口")
    # 圆角（阶段 7 第四笔）：基体顶边的凸 R 与抬升区根部的凹 R —— 依据分别是
    # 「z = 顶−R」与「z = 顶+R」两条切线层线。分解不做时 base_top = 全高，
    # 半径门（TOP_R/ROOT_R 范围）自然把不成立的层线挡掉。
    from .roundovers import raise_root_fillets, top_roundovers
    # v0.6.57: 高度分解后，抬升区/凸台各自是一个 BASE 特征（如 bracket 的
    # base #1 = 8 段 r25.5 圆盘、base #2 = r20 长圆）。顶边圆角此前只对主基体
    # 做 —— 抬升区顶缘的凸圆角永远读不到（基准的 R22.5 环面就是这么丢的）。
    # 非主基体不带 HeightPlan：它的带 = 自己的 placement 起点..顶面，
    # 而 plan.t_lo 是主基体的底。
    roundover_feats: list[Feature] = []
    from .chamfers import top_edge_chamfers
    for b in part.features:
        if b.type.value != FeatureType.BASE.value:
            continue
        got = top_roundovers(d, corr, b, rep.zones if b is base else None, rep)
        roundover_feats += got
        if not got:
            # 顶边已经被圆角占用的基体不再找倒角（同一条棱只能倒一次）
            roundover_feats += top_edge_chamfers(d, corr, b, rep, plan=rep.zones)
    roundover_feats += raise_root_fillets(d, corr, base, rep.zones, rep)
    for f in roundover_feats:
        f.id = FeatureId(next_id)
        part.add(f)
        next_id += 1
    # 图纸整体画不画隐藏线 —— 决定"找不到轮廓对"是强负证据（HLR 出图，本该
    # 有）还是空证据（简图，本来就没有）。见 cylinder_features 的 docstring。
    # ⚠️ `Evidence.role` 是 **Claim[Role]**（角色可被推翻，见 evidence/model.py），
    # 直接 `e.role == Role.HIDDEN` 恒为假（Claim 与 Role 不同型）—— 取 `.value`。
    draws_hidden = any(e.role.value == Role.HIDDEN for e in d.evidence)
    no_feature: list[CylinderHint] = []
    mats = _section_materials(d, corr)
    # 端面台阶裁决：剖面线给出端面沿拉伸轴的位置**随另一轴的变化** ——
    # 主面 / 端面凸台 / 沉台是材料读数，不是猜测。基体长度取自视图跨度并集
    # （只保证包住零件），凸台与沉台都被拉满在里面：20180425 气缸前盖
    # 33 → 32，右端 Ø75×1 凸台、左端 Ø70×1 沉台（A—A 截面剩余多料的 87%）。
    # 必须在 cylinder_features 之前：被剖面说死的圆边（r35 是沉台的边，
    # 不是凸台）要并入 skip —— 同一张圆边不能两种解释都建。
    from .face_steps import face_steps
    step_feats, step_used = face_steps(d, corr, part, rep, mats, conv=conv)
    for f in step_feats:
        f.id = FeatureId(next_id)
        part.add(f)
        next_id += 1
    if step_used:
        prev_step = skip
        used_ids = {id(h) for h in step_used}

        def skip(hint: CylinderHint) -> bool:
            return ((prev_step is not None and prev_step(hint))
                    or id(hint) in used_ids)
    for f in cylinder_features(corr, rep, next_id=next_id, skip=skip,
                               no_feature=no_feature,
                               draws_hidden=draws_hidden, bindings=binds,
                               mats=mats,
                               section_views={v.id for v in d.views if v.is_section}):
        part.add(f)
    # 凸台端面的凸圆角（v0.6.62）：要在 cylinder_features 建出 BOSS 之后才挂得上
    # （bracket 的 R9 环面 = 水平凸台 r12 两端的 R3 端面圆角）。
    from .roundovers import boss_end_rounds
    for f in boss_end_rounds(d, corr, rep):
        f.id = part.next_id()
        part.add(f)
    # 剖面材料通道：只有**剖切面穿过内部**才看得见的孔，在任何正交视图里都
    # 不成圆 —— `cylinder_features` 的入口是圆柱提示，一条也读不到（实测
    # 20180425 气缸前盖的中心阶梯孔/Ø7 横孔）。剖面图的地面真值在 HATCH：
    # 沿剖面内两轴扫掠空腔 → 恒定区间段 → 直径标注/同轴链给圆柱性证据。
    # 剖面材料是**直接证据**，压过投影猜测：与剖面段同轴的旧 HOLE（按轮廓对
    # 猜的通孔）由 `replace_coaxial` 摘掉；孔标注绑定不动（图上明写更强）。
    from .section_bore import replace_coaxial, section_bores
    sec_feats = section_bores(d, corr, conv, rep, mats=mats)
    if sec_feats:
        replace_coaxial(part, sec_feats, rep)
        for f in sec_feats:
            f.id = part.next_id()
            part.add(f)
    # 塔腔（YZYX 式）：搭在圆柱塔上的「冠—拱壳」腔——剖面帧里冠线两端各接
    # 「同心弧对」（小弧 = 冠角、大弧 = 塔端部外形圆角、弧顶 = 塔顶母线，
    # 两弧同心是因为腔冠与塔顶壳等厚），自小弧自由端起链式追踪端点/切向
    # 连续的轮廓直到结合面，沿塔横向挤出 |y| ≤ W（W 由冠面与塔柱面在相贯
    # 线上相切推论）。依赖特征树里已有回转塔（axis_revolve 所建）。读不齐
    # 只记账、不建（见该模块 docstring）。
    from .tower_cavity import tower_cavity
    k = tower_cavity(d, corr, part, rep)
    if k:
        rep.notes.append(f"塔腔：{k} 个特征进树")
    if rep.zones is not None:
        n = side_axis_spans(d, corr, part, rep.zones.dir_name, rep)
        if n:
            rep.notes.append(f"侧轴凸台：{n} 个的轴向区间已读出并改写 height/axial_at")
        # 侧通道（阶段 7 续）：挂耳身上的月牙缺口 / 张缝 / 销孔 —— 依据全是
        # 轴平行线段对，与 cylinder_features（读圆）两条腿走路。月牙缺口要
        # 插在凸台**之前**（先切假料、凸台再补圆柱），故由该模块自己定位插入点。
        from .side_channels import side_channels
        m = side_channels(d, corr, part, rep)
        if m:
            rep.notes.append(f"侧轴凸台：月牙缺口/张缝/销孔共 {m} 个特征进树")
        # 凸台旁的矩形台（rib）+ 顶缘圆角（v0.6.82）：要在 side_axis_spans 把
        # 侧轴凸台的 axial_at/height 改写之后才认得（改写前 t0=0 对不上角弧）。
        from .ribs import boss_ribs
        rib_last = None
        for f in boss_ribs(d, corr, part, rep):
            f.id = part.next_id()
            if f.type.value == FeatureType.BASE.value:
                rib_last = f.id
            elif rib_last is not None and list(f.depends_on) == [-1]:
                f.depends_on = [rib_last]
            part.add(f)
        # 侧凹槽族（YZYX 式）：甲板抬升 / 深腔 / 浅腔平台 / 唇外修剪 / 壁根圆角。
        # 依据 = 俯视「隐藏壁面 + 可见唇线 + 带内端面线」+ 剖面（法向 ∥ 凹槽长轴）
        # 的槽底/斜肩/甲板顶/平台/壁根圆角。读不齐只记账、不建（见该模块 docstring）。
        from .side_recess import side_recess
        k = side_recess(d, corr, part, rep)
        if k:
            rep.notes.append(f"侧凹槽族：{k} 个特征进树")
    # 剖面边界补扫（YZYX 右端块式）：短弧表覆盖不到的半径（Ø160 腔 / 筒 /
    # 凹填角只在剖面视图里以「轴向线 × HATCH 材料边界」存在）由材料双探针
    # 读出——内侧材料 ⇒ REVOLVE 母线、外侧材料 ⇒ HOLE。必须最后跑：`used`
    # 排除集要看到全树（塔腔冠 r177.5 在 POCKET 里、r80/r105 的腔壁同理）。
    from .axis_revolve import axis_bore_scan
    m = axis_bore_scan(d, corr, part, rep)
    if m:
        rep.notes.append(f"剖面补扫：{m} 个特征进树")
    merge_section_axes(corr, rep, part)
    # ---- 用户 brief（可选）----
    # 必须在所有"读图"通道跑完之后：它只能补图纸没读出/读出歧义的地方，
    # 不能替图纸说话（Tier.USER < PROJECTION）。又必须在 `_resolve_questions`
    # 之前：brief 新建的特征要能被角色裁决看见，否则图上那条圆仍按"没建成
    # 特征"记缺口（20180425 的 #9 r19 即此类）。`used_hints` 过滤掉已被
    # brief 消费的圆提示，避免它们继续挂在 no_feature 里。
    if brief is not None:
        from .brief_apply import apply_brief
        rpt = apply_brief(part, rep, brief, corr=corr, base=base)
        rep.brief_apply = rpt
        if rpt.used_hints:
            used_ids = {id(h) for h in rpt.used_hints}
            before = len(no_feature)
            no_feature = [h for h in no_feature if id(h) not in used_ids]
            rep.notes.append(
                f"brief：{before - len(no_feature)} 条圆提示已由 brief 建成特征，"
                f"不再计入缺口")
        if rpt.touched or rpt.conflicts or rpt.resolved:
            rep.notes.append(rpt.describe())
        for nt in rpt.notes:
            rep.notes.append(nt)
    # 圆角色信息来源有三路：高度分区的材料/切除、无轮廓对的负证据、孔标注，
    # 以及**特征树里已建成的孔/凸台**（它的 type 本身就是一路证据——IMU 的
    # r4 键孔圆靠 V0 的整段虚线对读成 hole，V1 壁带里的实/虚并存由它裁决；
    # 此前守卫只看前三路，无分区也无标注的图纸上这类疑问会一直挂着 → 误拦
    # 发射）。`_resolve_questions` 内部只在图元全部有结论时才裁决，缺一条
    # 就保留疑问，故无条件调用是安全的。
    # 分区/轮廓证据把圆的角色定死之后，把 corr 层的歧义疑问**裁决**掉
    # （移进 resolved 并记答案+裁决者）—— 不删条目，报告里仍可追"当时
    # 怎么想的"。
    n = _resolve_questions(rep, rep.zones, no_feature, corr, binds)
    if n:
        rep.notes.append(
            f"疑问消解：{n} 条圆歧义由分区角色/负轮廓证据裁决（见 resolved）")
    for f in pattern_features(conv, corr, rep, part):
        part.add(f)
    if thread_links(conv, rep, part):
        rep.notes.append("螺纹标注已挂到对应孔上")
    # 通孔/盲孔必须等剖面标题那一路也进树之后才能判（标题可能已明写「穿…」）
    derive_through(part, rep)
    # 轴向起点收口（P1-A）：通孔取零件跨度端、盲孔/凸台无依据即拦路
    bind_axial_positions(part, rep, corr)
    # 展开剖的**孔深**通道（必须在 `derive_through` 之后：那一步才统一给每条孔
    # 写上 `through`，此前 `params["through"]` 可能还不存在）：B—B/C—C 这类沿
    # 弯折剖切线展开的剖视没有可用视图帧（水平轴是展开长度、不是模型轴）⇒
    # `section_bores` 整条跳过，代价是 20180425 的「6×Ø14 深 9 + Ø9 通」被投影
    # 读成 Ø14 通孔（孔被钻穿，肉眼一眼可见）。孔深沿另一条视图轴（v）读得出，
    # 且只**改既有通孔的深度**、不新建 —— 展开剖的轴线位置没有证据（§3 原则二）。
    from .section_bore import bind_section_depths
    k = bind_section_depths(d, corr, conv, part, rep)
    if k:
        rep.notes.append(f"剖面孔深度：{k} 个投影通孔按展开剖读出的深度改为盲孔")
    # 求解**在层内收尾**：先验/关系/欠定兜底共用同一个待确认清单，
    # 否则调用方忘了传 qs 就会重复报（求解层去重正是靠这份清单）
    rep.solved = solve(part, qs=questions)
    if brief is not None:
        # solve 的 apply_prior 会给"图上标注的非标准值"挂标准值备选并升疑问
        # （#33 r21 vs R10 标准 20）。brief 已明写同一个值时由用户拍板 ——
        # 撤备选、销疑问；值不一致则保留疑问（那正是该问人的）。
        from .brief_apply import confirm_brief
        late = confirm_brief(part, rep, brief)
        if late.resolved:
            if rep.brief_apply is not None:
                rep.brief_apply.resolved += late.resolved
                rep.brief_apply.notes.extend(late.notes)
            rep.notes.extend(late.notes)
    if rv is not None:
        # 消解**必须在 solve 之后**：solve 才把"type 未定/标准值偏离"的
        # 疑问挂进清单，消解端（角孔定型/螺纹底孔先验）才有对象可裁
        from .revolve import attach_revolve
        attach_revolve(d, corr, rv, part, rep)
    _settle_concentric_owned(part, rep)
    rep.conflicts.extend(rep.solved.conflicts)
    return rep


def _settle_concentric_owned(part, rep) -> None:
    """「同一圆心上有 N 条同心圆边」的歧义 —— 若每条圆边的 handle 都已

    各自落进一个**已定型**特征的 evidence（基体/凸台/孔），这个歧义其实已经
    被特征消化掉了：图纸上的三个同心圆 = 外缘(基体) + 凸台边 + 孔边。
    实测 GB 例图「法兰盘三视图」：r103→revolve 基体、r74→boss、r54→hole，
    每个都带自己的圆边证据，但 attach_revolve 的覆盖判据只认
    「⊆ absorbed」或「⊆ holes」，这一基体+凸台+孔的混合组永远判不过 ⇒ 拦路。
    """
    owner: dict[str, Feature] = {}
    for f in part.features:
        if f.type.value in ("fillet", "pattern", "chamfer"):
            continue
        if not f.type.is_settled:
            continue
        for h in f.evidence:
            owner.setdefault(str(h), f)
    for q in list(rep.questions.find(OpenQuestion.AMBIGUOUS_FEATURE,
                                     detail_contains="条同心圆边")):
        ev = [str(x) for x in q.evidence]
        if ev and all(e in owner for e in ev):
            rep.questions.resolve(
                q, "各圆边已各自成特征（" + "、".join(
                    f"#{owner[e].id}:{owner[e].type.value}" for e in ev) + "）",
                "recognize:concentric_owned")


__all__ = [
    "RecognizeReport", "axis_distance", "base_feature", "cylinder_features",
    "derive_through", "bind_axial_positions", "merge_section_axes",
    "pattern_features", "recognize",
    "symmetries", "thread_links",
]

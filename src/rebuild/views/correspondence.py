# -*- coding: utf-8 -*-
"""跨视图对应关系 —— "三维思维"的技术核心（ARCHITECTURE §4.3、§6.1）。

## 为什么它是承重点

旧管线：三个视图**各自**拉伸成棱柱再求交。代码不知道"俯视图里那个圆"
和"主视图里那两条虚线"是同一个孔，于是"3D 定位"变成一次碰运气的搜索。

本模块：先确立**视图 → 模型的坐标映射**（``ViewFrame``），再把每个图元
翻译成它约束的 3D 对象 —— 圆柱轴、位置约束、点。之后 3D 定位退化成
**投影射线求交**，是平凡算术。

```
俯视图：中心线过圆 c=(45.3, 151.1)          （图纸系）
主视图：中心线 x=45.3
⇒ Axis3(过 (45.3, y?, ...), 向 Z, r=25.5)   ← 两个视图各给一半信息
```

## 模型坐标系（本模块的约定）

**与图纸系同向，原点取零件包围盒最小角**：X = 图纸横向、Z = 图纸纵向、
Y = 由俯视图/侧视图补出的第三向。这样"图纸上量到的图元坐标"与"模型坐标"
只差一个平移，不需要旋转 —— 而平移在 `ViewFrame` 里一处解决。

## 视图 → 模型轴的三张表

| 视图 | 图纸横向 u | 图纸纵向 v | 投影方向（第三轴） |
|---|---|---|---|
| 主/后视 | X | Z | Y |
| 俯/仰视 | X | Y | Z |
| 左/右侧视 | Y | Z | X |
| 剖视 | 由**切平面法向**定（法向 = 投影方向） | | |

剖视那一行是**可推的**：切平面法向即观察方向，剩下两轴就是视图内的 u/v。
实测 bracket：`A—A 纵向全剖 y=0.00` ⇒ 法向 Y ⇒ 视图内容是 (X,Z)，
与 V3 实测 203.3×44.0 吻合；`B—B 横剖 x=121.89` ⇒ 法向 X ⇒ 内容是 (Y,Z)，
与 V4 的 51.0×44.0 吻合。**两个都逐位吻合**，所以这条推理可用。

## 各来源的可信度（对应 ARCHITECTURE §4.3 的四条）

1. **图上明标**（剖面标题的切平面与半径）→ tier=ANNOTATED
2. **中心线**（同视图十字交叉 / 跨视图共线）→ tier=CONVENTION
3. **投影**（圆 ⇒ 轴向为投影方向的圆柱）→ tier=PROJECTION
4. **几何一致**（等半径对、平行线对）→ tier=PROJECTION（仅作候选）

## 遗留（诚实清单）

- **镜像歧义按证据消解，没证据就不动**：REAR/BOTTOM/RIGHT 这些视图自身
  未定性时，`mirror_axes` 只标出"符号未定"；`resolve_frame_mirrors` 再用
  **跨视图轮廓证据**（圆 ↔ 正交视图的轮廓对）判定要不要翻面，翻面写在
  `ViewFrame.u_flip`/`v_flip` 上，全模块一处生效。证据不足（对称零件两解
  同分）时保持现行解释 —— 那条路仍是"两种都算、都不选"。
- **POINT 对应只做有界版**：端点两两配对是组合爆炸，此处只对
  "与圆/弧心重合或在包围盒极值上"的特征点做配对（见 `_points`），
  全量版属于阶段 3 求解器的活。
- **拱形/型面外缘还没读**：弧画到的部分**不足半圈**、且未画到的那部分过半
  落在视图轮廓之外时，判为**轮廓弧**而非"被遮挡的圆"（`_profile_arc`；
  YZYX 的塔拱即此），报 `UNRECOGNIZED_PROFILE` 疑问并**少建一个特征** ——
  比按整圆柱读、多建一根 φ375×345 的错料诚实。画到 ≥ 半圆的弧不在此列
  （键槽开口、半剖分面上的轴承半孔、半圆槽都是圆上少画一截，圆是真的）。
  拱这类形状的识别规则是后续工作。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

from ..evidence.model import Drawing, Evidence, Kind, Role, View, ViewType
from ..evidence.text_parser import CutSpec, TextKind
from ..model.claim import Claim, Tier, merge
from ..model.geom import Axis3, Point3, Vector3
from ..model.geom2d import Arc2, BBox2, Circle2, Line2, Point2
from ..model.ids import EvidenceRef
from ..model.questions import OpenQuestion, Question, QuestionList

#: 几何配对容差（mm）。图纸是"示意精确"：位置能对上就到 1e-6 级，
#: 对不上通常是差几毫米 —— 这个容差卡在中间，避免把噪声配对、
#: 又不至于漏掉出图误差级的真实对应。
MATCH_TOL = 0.6
#: 重合图元合并容差（mm）：同一条圆边被重复画时半径逐位相等，只须防浮点
#: 噪声。必须远小于优先数特征差（≥0.5）——曾用 MATCH_TOL=0.6 把 PF60K
#: 同圆心的 r8（φ16 沉孔）与 r8.5（φ17 凸台）并成一组取 8.5，r8 圆柱 hint
#: 永不出现 → 沉孔带漏切 +1,005.3（v0.6.25 实测根因，见 CHANGELOG）。
DUP_TOL = 0.05
#: 视图间共享轴的取值一致性容差（比 MATCH_TOL 松：视图间可能有出图偏差）
AGREE_TOL = 1.0
#: 中心线"线段真的交叉"判定容差（mm）。中心线是**有限长线段**，交点必须
#: 落在双方跨度内才算数（无限延长线相交不算）——见 axes_from_centerlines。
#: 0.5 只留给端点噪声；放大它会把"某孔的十字标记纵线"与别处的横线错配成伪轴。
EXT_TOL = 0.5

#: 镜像投票的门槛（mm）：翻面解释必须比现行解释多解释这么长的轮廓线，才动
#: 帧的朝向。对称零件上两解同分（差 0），按此纪律保持现行解释不动。
MIRROR_MARGIN = 10.0

#: 视图类型 → (图纸横向对应的模型轴, 图纸纵向对应的模型轴)
_AXES_OF_VIEW: dict[ViewType, tuple[str, str]] = {
    ViewType.FRONT: ("x", "z"), ViewType.REAR: ("x", "z"),
    ViewType.TOP: ("x", "y"), ViewType.BOTTOM: ("x", "y"),
    ViewType.LEFT: ("y", "z"), ViewType.RIGHT: ("y", "z"),
}
_ALL_AXES = ("x", "y", "z")

#: 视图权威序 —— 镜像投票只许"低权威视图向高权威视图看齐"（否则两视图会
#: 互相翻面、没有不动点）。序与 solve_frames 里"跨度基准视图"的偏好一致
#: （x: 主 > 俯；y: 俯 > 左；z: 主 > 左），只是把三个轴合成一个全序。
_AUTHORITY: dict[ViewType, int] = {
    ViewType.FRONT: 0, ViewType.REAR: 1, ViewType.TOP: 2,
    ViewType.BOTTOM: 3, ViewType.LEFT: 4, ViewType.RIGHT: 5,
}


def _authority(v: View) -> int:
    """视图的权威等级（越小越权威；未定性的一律最低）。"""
    return _AUTHORITY.get(v.resolved_type, 99)


def _other(axes: tuple[str, str]) -> str:
    return next(a for a in _ALL_AXES if a not in axes)


@dataclass(frozen=True)
class ViewFrame:
    """视图 → 模型的坐标映射（纯平移，见模块开头的坐标系约定）。

    ``u_axis``/``v_axis`` 是图纸横向/纵向对应的模型轴，``p_axis`` 是投影方向
    （即"这个视图看不出来的那一维"）。``u_off``/``v_off`` 把图纸坐标平移到
    模型系：``模型坐标 = 图纸坐标 + 偏移``。

    ``mirror_axes`` 列出**符号未定**的轴：俯/仰、主/后、左/右 各自只差一次
    镜像，未定性时同一张图纸有两种解释。此处的立场是
    **两种都算、都不选**（§3 原则二），由 gate 决定要不要降级。

    ``u_flip``/``v_flip`` 是**已裁决**的翻面：跨视图证据（圆 ↔ 正交视图里的
    轮廓对）判定该轴与其余视图互为镜像时置位（见
    :func:`resolve_frame_mirrors`），此后 ``u_to_model`` 默认就按翻面映射 ——
    不用每个调用方各自记得传 ``mirror=True``。未裁决时两字段都是 False，
    行为与旧版逐位一致。

    ``broken_axes`` 列出**被断裂画法打断**的轴：该向的图只画了一部分，
    跨度是残缺值。立场同样是"不猜"——``model_span`` 对这类轴返回 ``None``，
    让所有拿跨度做判断的调用方（区间一致性、总尺寸定标）自动退让，
    而不是拿一个偏小的跨度去把一个零件按比例压扁。
    """

    view_id: str
    view_type: ViewType
    u_axis: str
    v_axis: str
    p_axis: str
    u_off: float = 0.0
    v_off: float = 0.0
    #: 该视图的 u/v 在模型系里覆盖的区间（用于镜像翻转与一致性检查）
    u_span: tuple[float, float] = (0.0, 0.0)
    v_span: tuple[float, float] = (0.0, 0.0)
    mirror_axes: tuple[str, ...] = ()
    broken_axes: tuple[str, ...] = ()
    #: 已裁决的翻面（跨视图证据判定，见 resolve_frame_mirrors）
    u_flip: bool = False
    v_flip: bool = False

    def u_to_model(self, u: float, mirror: bool = False) -> float:
        """图纸横向坐标 → 模型坐标（``mirror`` 按 u 跨度翻转）。

        ``mirror=True`` 要的是**另一种解释**：已裁决翻面时给回现行解释，
        未裁决且该轴在 ``mirror_axes`` 里时给翻面解释。
        """
        val = u + self.u_off
        if self.u_flip ^ (mirror and self.u_axis in self.mirror_axes):
            lo, hi = self.u_span
            val = lo + hi - val
        return val

    def v_to_model(self, v: float, mirror: bool = False) -> float:
        val = v + self.v_off
        if self.v_flip ^ (mirror and self.v_axis in self.mirror_axes):
            lo, hi = self.v_span
            val = lo + hi - val
        return val

    def to_model(self, u: float, v: float, mirror: bool = False) -> Point3:
        """图纸坐标 → 模型点（第三维取 0，由别的视图补）。"""
        coords = {self.u_axis: self.u_to_model(u, mirror),
                  self.v_axis: self.v_to_model(v, mirror),
                  self.p_axis: 0.0}
        return Point3(coords["x"], coords["y"], coords["z"])

    def model_span(self, axis: str) -> tuple[float, float] | None:
        """该视图在某个模型轴上覆盖的区间。

        断裂画法打断的轴返回 ``None``（跨度残缺，不可作任何定标依据）。
        """
        if axis in self.broken_axes:
            return None
        if axis == self.u_axis:
            return self.u_span
        if axis == self.v_axis:
            return self.v_span
        return None

    def __str__(self) -> str:
        tag = f" 断裂={','.join(self.broken_axes)}" if self.broken_axes else ""
        flips = "".join(a for a, on in ((self.u_axis, self.u_flip),
                                        (self.v_axis, self.v_flip)) if on)
        tag += f" 翻面={flips}" if flips else ""
        return (f"{self.view_id}({self.view_type.value}) "
                f"u={self.u_axis}+{self.u_off:.2f} v={self.v_axis}+{self.v_off:.2f} "
                f"p={self.p_axis}{tag}")


# ---- 圆柱提示：圆（一个视图）+ 轮廓线（另一个视图）合成的 3D 解释 ----

@dataclass(frozen=True)
class CylinderHint:
    """一个圆柱的 3D 解释 —— 孔/凸台识别器的输入。

    `solid` 是**歧义的答案**（§3 原则二）：True = 多了材料（凸台），
    False = 少了材料（孔），None = 还没定。它由正交视图里那两条轮廓线是
    实线还是虚线决定 —— 这是"孔 vs 凸台"唯一的消解依据。
    """

    axis: Axis3
    radius: float
    length: float | None = None
    solid: bool | None = None
    #: 半径的来源说明（如 "circle:1F"）
    radius_method: str = ""
    #: 轮廓来源说明
    profile_method: str = ""
    #: 这个解释的全部图元 handle（圆边 + 轮廓对）—— 下游建 Feature 时当证据用
    evidence: tuple[str, ...] = ()
    #: 轴向跨度（**模型坐标**，已排序 (lo, hi)）—— 由轮廓对的 ``_Pair.span``
    #: 经该视图 frame 换算而来。`length` 只说"多长"，`span` 才说"从哪儿到
    #: 哪儿"：盲孔发射器要的 ``axial_at`` 是后者（YZYX 的 4×Ø10 深25 在
    #: z120..145，只有 length 就只好按 0 起、横切法兰）。None = 没读到 ——
    #: 下游与 length=None 同等对待，不许拿 0 顶替。
    span: tuple[float, float] | None = None
    #: 同一条轴在正交视图里读到的**全部**轮廓对区间（模型坐标，已排序、
    #: 去重）。``span`` 只留最长的一对（长度口径）；``spans`` 让下游判
    #: 贯通/盲孔：同一根孔轴在零件近壁与远壁各画一段轮廓对（D79307 钥匙孔
    #: x=17.9..20.0 与 50.8..52.9），两段各自贴着基体材料区间的两端 ⇒ 通孔。
    spans: tuple[tuple[float, float], ...] = ()

    @property
    def resolved(self) -> bool:
        return self.length is not None and self.solid is not None


class CorrKind(StrEnum):
    AXIS = "axis"        # 中心线/切平面 ⇒ 同一条 3D 轴
    POINT = "point"      # 顶点对 ⇒ 3D 点（投影射线求交）
    FEATURE = "feature"  # 圆(视图A) ↔ 轮廓对(视图B) ⇒ 圆柱


@dataclass(frozen=True)
class Correspondence:
    """一条跨视图对应。``mapping`` 是它产出的 3D 解释。"""

    kind: CorrKind
    refs: tuple[tuple[str, EvidenceRef], ...]     # (视图 id, handle) 对
    mapping: Claim[Any]
    note: str = ""

    @property
    def views(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(v for v, _ in self.refs))

    def __str__(self) -> str:
        return (f"{self.kind.value:8} {'×'.join(self.views):14} "
                f"{self.mapping}   {self.note}")


@dataclass(frozen=True)
class ProfileArc:
    """被判为**轮廓弧**的弧 —— "圆"被证伪（未画部分在视图轮廓之外，见
    ``_profile_arc``），但它的圆心与半径仍是真读数，记下来给下游：
    识别器拿它避免把同轴的中心线轴误诊成"图纸没给半径"（YZYX 塔的轴即此，
    半径其实标得清清楚楚 —— R187.5 / R95 / Ø96.5… —— 缺的是形状识别）。
    """

    view: str
    #: 若这条弧按圆柱读会落在的 3D 轴（圆心 × 投影方向；半径随 Claim 带依据）
    axis: Axis3
    handles: tuple[EvidenceRef, ...]


@dataclass
class CorrespondenceResult:
    correspondences: list[Correspondence] = field(default_factory=list)
    frames: dict[str, ViewFrame] = field(default_factory=dict)
    questions: QuestionList = field(default_factory=QuestionList)
    #: 各视图里判为轮廓弧的弧（不进 ``correspondences`` —— 它们没有 3D 解释）
    profiles: list[ProfileArc] = field(default_factory=list)

    def by_kind(self, kind: CorrKind) -> list[Correspondence]:
        return [c for c in self.correspondences if c.kind == kind]

    def axes(self) -> list[Correspondence]:
        """所有产出了 ``Axis3`` 的对应（报告与识别器的主要消费品）。"""
        return [c for c in self.correspondences
                if isinstance(c.mapping.value, Axis3)]

    def cylinders(self) -> list[Correspondence]:
        return [c for c in self.correspondences
                if isinstance(c.mapping.value, CylinderHint)]


# ---- 1) 视图坐标系 ----

def solve_frames(d: Drawing, qs: QuestionList | None = None,
                 broken: dict[str, tuple[str, ...]] | None = None
                 ) -> tuple[dict[str, ViewFrame], QuestionList]:
    """给每个视图确立 图纸坐标 → 模型坐标 的映射，并做**跨视图一致性检查**。

    一致性检查是白拿的冗余：主视图与俯视图都给出 X 向尺寸、主视图与左视图
    都给出 Z 向尺寸、俯视图与左视图都给出 Y 向尺寸。两路不符 ⇒ 图纸本身
    不自洽（或某视图定性错了），**必须报出来而不是挑一个用**。

    ``broken``：断裂视图（详见 ``conventions.linetype``）。该视图沿某方向的
    图面跨度和位置本来就是残缺的（波浪线处截掉了一段），所以它

    - 不能当该方向的**基准视图**（会把零件尺寸定小）
    - 不参与该方向的**一致性检查**（拿残缺尺寸比完整尺寸必然"不一致"）

    而其他视图仍能给出该方向的完整尺寸 —— 这正是"另找依据"的落点。
    """
    questions = qs if qs is not None else QuestionList()
    broken = broken or {}

    def broken_axes_of(v: View) -> tuple[str, ...]:
        """把约定层的图纸方向（u/v）翻成模型轴名 —— 这需要视图的轴向表，
        故只有本函数（视图坐标系的家）能做这个翻译。"""
        dirs = broken.get(v.id, ())
        if not dirs or v.id not in axis_of:
            return ()
        ua, va = axis_of[v.id]
        return tuple(a for d_, a in (("u", ua), ("v", va)) if d_ in dirs)

    typed = [v for v in d.views if v.bbox is not None and v.resolved_type]
    if not typed:
        # 视图形不成对（只有一个视图，或有视图但都没定性）—— 图纸并没有
        # "什么都看不出来"，它仍然把**正对着的那个面**画全了。此时按
        # "图面即 xy 平面、第三维沿 z" 建一个约定坐标系，让识别层能照常量
        # 出轮廓与孔，只把**垂直于图面的那一维**留成未知（recognizer 会把
        # 它降成 GUESS + 拦路待确认项）。返回空表则连轮廓都拿不到，是过度拒绝。
        if not d.views:
            return {}, questions
        v = max((x for x in d.views if x.bbox is not None),
                key=lambda x: (x.bbox.xmax - x.bbox.xmin)
                * (x.bbox.ymax - x.bbox.ymin), default=None)
        if v is None:
            return {}, questions
        assert v.bbox is not None
        frame = ViewFrame(
            view_id=v.id, view_type=v.resolved_type or v.type.value,
            u_axis="x", v_axis="y", p_axis="z",
            u_span=(v.bbox.xmin, v.bbox.xmax),
            v_span=(v.bbox.ymin, v.bbox.ymax),
        )
        questions.add(Question(
            OpenQuestion.AMBIGUOUS_VIEW,
            f"{v.id} 是唯一可用的视图且未能定性 ⇒ 按「图面即 xy 平面」"
            "建坐标（垂直于图面的一维留作未知，由特征层降级为猜测）",
            view=v.id,
        ))
        return {v.id: frame}, questions

    # 先定各视图的 u/v/p 轴。**两遍走**：正交视图先定向，剖视后定向——
    # 剖面标题只写「A—A」时切平面位置读不出来（CutSpec.is_located=False），
    # 但布局关系仍把轴说死了，而那条推断要参考已定向的正交视图。
    axis_of: dict[str, tuple[str, str]] = {}
    for v in typed:
        t = v.resolved_type
        assert t is not None
        if t in _AXES_OF_VIEW:
            axis_of[v.id] = _AXES_OF_VIEW[t]
        # SIDE/UNKNOWN/AUXILIARY/DETAIL 不参与（它们的轴未知）
    for v in typed:
        if v.resolved_type != ViewType.SECTION:
            continue
        axes = _section_axes(v)
        by_layout = ""
        if axes is None:
            got = _section_axes_by_layout(v, typed, axis_of)
            if got is not None:
                axes, by_layout = got
        if axes is None:
            questions.add(Question(
                OpenQuestion.MISSING_SECTION_POS,
                f"{v.id} 是剖视图但切平面位置未知，且与已定向视图没有"
                "同行/同列关系，无法确定它的视图坐标轴",
                view=v.id, evidence=tuple(v.annotations[:1]),
            ))
            continue
        axis_of[v.id] = axes

    # 模型各轴的范围：谁给的最可信，按"该视图的主方向"优先
    span: dict[str, tuple[float, float]] = {}
    # 首选视图类型没有时（例如投影制未定、视图只能按先验叫成 RIGHT/BOTTOM），
    # 后面的类型仍能当该轴的基准 —— 否则 span 不设、各视图坐标互不对齐。
    # 实测 GB 例图 DR-01：V0=RIGHT、V3=BOTTOM（先验命名的备选是 LEFT/TOP），
    # y 轴没有 TOP/LEFT 可作基准 ⇒ V0 121.5..133.5 与 V3 99.5..111.5 并存 ⇒
    # 基体长 12 而四孔轴向 121.54..133.46 落在基体之外 ⇒ 孔切了个空（体积 +4%）。
    for axis, prefer in (("x", (ViewType.FRONT, ViewType.TOP, ViewType.BOTTOM,
                               ViewType.LEFT, ViewType.RIGHT)),
                         ("z", (ViewType.FRONT, ViewType.LEFT, ViewType.RIGHT,
                               ViewType.TOP, ViewType.BOTTOM)),
                         ("y", (ViewType.TOP, ViewType.LEFT, ViewType.BOTTOM,
                               ViewType.RIGHT))):
        for want in prefer:
            hit = [v for v in typed if v.resolved_type == want
                   and v.id in axis_of and axis in axis_of[v.id]
                   and axis not in broken_axes_of(v)]
            if hit:
                v = hit[0]
                ua, va = axis_of[v.id]
                assert v.bbox is not None
                span[axis] = ((v.bbox.xmin, v.bbox.xmax) if axis == ua
                              else (v.bbox.ymin, v.bbox.ymax))
                break

    frames: dict[str, ViewFrame] = {}
    for v in typed:
        if v.id not in axis_of:
            continue
        ua, va = axis_of[v.id]
        pa = _other((ua, va))
        assert v.bbox is not None
        broken_here = broken_axes_of(v)
        # 偏移：让本视图的 u/v 区间与已定的模型区间对齐。
        # **跨度一致**（差 ≤ 容差）时按左缘对齐 —— 视图间平移是布局，
        # 左缘是自然基准。**跨度不一致**时左缘对齐会引入半个跨度差的伪
        # 平移：实测 PF60K 俯视图只画 ±30 的方框，r40 的角弧不撑 bbox，
        # X 向跨度 60 vs 主视图的 80，左缘对齐把圆心平移了 10mm（与主视
        # 图轴线错位、所有圆的配对轮廓都找不到）。此时按**中心对齐**并
        # 记账 —— 中心是跨度的固有基准，与子集关系无关。
        # **断裂轴不参与**：残缺跨度与完整跨度比必然"不一致"，比它没有
        # 意义（该轴的内容坐标本来就是拼接的残片，不构成定标依据）。
        def _align(own: tuple[float, float], ref: tuple[float, float] | None,
                   axis: str, is_broken: bool) -> tuple[float, tuple[float, float]]:
            """返回 (偏移, 该轴区间登记)。ref=None ⇒ 本视图自己定。"""
            olo, ohi = own
            if ref is None:
                return 0.0, own
            rlo, rhi = ref
            if is_broken:
                return rlo - olo, ref
            w_o, w_r = ohi - olo, rhi - rlo
            if abs(w_o - w_r) <= max(MATCH_TOL, 0.01 * max(w_o, w_r)):
                off = rlo - olo
            else:
                off = (rlo + rhi) / 2.0 - (olo + ohi) / 2.0
                questions.add(Question(
                    OpenQuestion.AMBIGUOUS_VIEW,
                    f"{axis.upper()} 向跨度两路不一致：{v.id} 量得 {w_o:.2f}、"
                    f"基准视图量得 {w_r:.2f}（差 {abs(w_o - w_r):.2f}）——"
                    "按**中心对齐**（左缘对齐会引入半个跨度差的伪平移）",
                    view=v.id, evidence=tuple(v.evidence[:1]),
                    candidates=(f"中心对齐 {off:+.2f}", f"左缘对齐 {rlo - olo:+.2f}"),
                ))
            # 登记该轴区间（有基准时借基准的区间，与跨视图并集口径一致）
            return off, ref

        u_off, u_span = _align((v.bbox.xmin, v.bbox.xmax), span.get(ua), ua,
                               ua in broken_here)
        v_off, v_span = _align((v.bbox.ymin, v.bbox.ymax), span.get(va), va,
                               va in broken_here)
        mirror: tuple[str, ...] = ()
        # 俯/仰、主/后、左/右 只差一次镜像 —— 方向没定就两种解释都留着
        t = v.resolved_type
        if t in (ViewType.BOTTOM, ViewType.REAR, ViewType.RIGHT) or (
                not v.type.is_settled):
            mirror = (ua,) if ua in ("y",) or t == ViewType.REAR else (va,)
        frame = ViewFrame(
            view_id=v.id, view_type=t, u_axis=ua, v_axis=va, p_axis=pa,
            u_off=u_off, v_off=v_off,
            u_span=u_span, v_span=v_span, mirror_axes=mirror,
            broken_axes=broken_axes_of(v),
        )
        frames[v.id] = frame

        # ---- 一致性检查（同一个模型轴被两个视图各说了一次） ----
        # ⚠️ 修复前此检查恒不触发：比较的第二项用的是 u_lo/u_hi，而它们
        # 在基准缺失时就是 mine 的拷贝、存在时又恰等于 ref ⇒ 条件恒真。
        # 现在改回拿**本视图自身的 bbox 跨度**与基准跨度比。
        broken_here = broken_axes_of(v)
        for axis, mine in ((ua, (v.bbox.xmin, v.bbox.xmax)),
                           (va, (v.bbox.ymin, v.bbox.ymax))):
            if axis in broken_here:
                continue     # 断裂视图的跨度量的是残缺的部分，比了必然"不一致"
            ref = span.get(axis)
            if ref is None:
                continue
            a, b = mine[1] - mine[0], ref[1] - ref[0]
            if abs(a - b) > max(MATCH_TOL, 0.01 * max(a, b)):
                questions.add(Question(
                    OpenQuestion.AMBIGUOUS_VIEW,
                    f"{axis.upper()} 向尺寸两路不一致：{v.id} 给 {a:.2f}、"
                    f"基准视图给 {b:.2f}（差 {abs(a - b):.2f}）—— "
                    "可能是视图定性错或图纸本身不自洽",
                    view=v.id, evidence=tuple(v.evidence[:1]),
                    candidates=(f"{a:.2f}", f"{b:.2f}"),
                ))
    resolve_frame_mirrors(d, frames, questions)
    return frames, questions


def resolve_frame_mirrors(d: Drawing, frames: dict[str, ViewFrame],
                          qs: QuestionList) -> None:
    """用**跨视图证据**消解帧的镜像歧义 —— 就地更新 ``frames`` 的翻面位。

    圆在正交视图里的侧面轮廓是一对间距 2r 的平行线，**圆心必然落在这对线
    的正中间**。圆心在该轴上的坐标，现行解释与跨度镜像解释各给一个值，
    哪个值上真画着线对，就是哪个解释成立 —— 这是**图纸内部**的硬约束，
    不需要模型也不需要基准。

    实测 bracket 俯视图（V0）：r25.5 / r15.7 圆按现行解释在 u=45.30，主视图
    里 45.30 处没有任何间距 51 / 31.4 的竖线对；按跨度镜像落到 162.0，**正好**
    压上主视图的两对竖线 u=136.50/187.48（环外壁）与 146.30/177.67（孔壁），
    逐位吻合。翻面后环、臂、耳全部回到与主视图一致的一侧，与图纸自带的
    B—B 标题（`x=121.89 穿 r25.5 孔轴`，模型系坐标）也一致。

    判决纪律（§3 原则二）：只在**翻面解释明显更被图面支持**时翻
    （多解释 ``MIRROR_MARGIN`` 以上的轮廓长度）；对称零件上两解同分，
    保持现行解释不动。裁决记入 ``qs.resolved``（记下"谁、凭什么翻的"）。

    只向**权威更高**的视图看齐（``_AUTHORITY``），故投票无环：主视图永远
    是 x/z 的锚，俯视图是 y 的锚。
    """
    idx = _index(d)
    order = sorted((v for v in d.views if v.id in frames and v.bbox is not None),
                   key=_authority)
    for v in order:
        f = frames.get(v.id)
        if f is None or v.bbox is None:
            continue
        circles = _circles_of(d, idx, v)
        if not circles:
            continue
        partners = [w for w in order
                    if w.id != v.id and _authority(w) < _authority(v)]
        if not partners:
            continue
        for axis in (f.u_axis, f.v_axis):
            lo, hi = f.u_span if axis == f.u_axis else f.v_span
            score_id = score_flip = 0.0
            for handle, center, r in circles:
                if r <= 0.0:
                    continue
                want_id = (f.u_to_model(center.x) if axis == f.u_axis
                           else f.v_to_model(center.y))
                want_flip = lo + hi - want_id
                best_id = best_flip = 0.0
                for w in partners:
                    wf = frames[w.id]
                    if wf.p_axis == f.p_axis:
                        continue
                    if wf.u_axis == f.p_axis:
                        along, perp_axis = "h", wf.v_axis
                    elif wf.v_axis == f.p_axis:
                        along, perp_axis = "v", wf.u_axis
                    else:
                        continue
                    if perp_axis != axis:
                        continue        # 该伙伴给的是另一条轴的证据
                    for pr in _parallel_line_pairs(idx, w, along, 2 * r):
                        got = (wf.u_to_model(pr.perp_mid)
                               if perp_axis == wf.u_axis
                               else wf.v_to_model(pr.perp_mid))
                        if abs(got - want_id) <= MATCH_TOL:
                            best_id = max(best_id, pr.length)
                        if abs(got - want_flip) <= MATCH_TOL:
                            best_flip = max(best_flip, pr.length)
                score_id += best_id
                score_flip += best_flip
            if score_flip < score_id + MIRROR_MARGIN:
                continue
            flip_field = "u_flip" if axis == f.u_axis else "v_flip"
            frames[v.id] = f = replace(f, **{flip_field: True})
            q = qs.add(Question(
                OpenQuestion.INCONSISTENT_FRAME,
                f"{v.id} 的 {axis.upper()} 轴与其余视图互为镜像：圆按现行解释"
                f"只被 {score_id:.1f}mm 轮廓线支持，按跨度镜像翻面后被 "
                f"{score_flip:.1f}mm 支持 —— 按跨视图轮廓证据翻面"
                f"（圆心重新落进正交视图的轮廓对正中）",
                view=v.id,
                evidence=tuple(h for h, _, _ in circles[:4]),
                candidates=(f"不翻面（{score_id:.1f}）", f"翻面（{score_flip:.1f}）"),
            ))
            qs.resolve(q, f"翻面 {axis}", by="correspondence:mirror_vote")


def _section_axes(v: View) -> tuple[str, str] | None:
    """剖视图的内容轴 = 切平面内的两轴（法向即投影方向）。"""
    cut = v.cut
    if not isinstance(cut, CutSpec) or not cut.is_located:
        return None
    n = cut.cut_axis
    if n not in _ALL_AXES:
        return None
    rest = [a for a in _ALL_AXES if a != n]
    # 图纸纵向对应 Z（本仓库出图与常规一致），故若含 z 则 z 为 v
    if "z" in rest:
        return (rest[0], "z") if rest[0] != "z" else ("x", "z")
    return (rest[0], rest[1])


def _section_axes_by_layout(
        v: View, typed: list[View],
        axis_of: dict[str, tuple[str, str]]
) -> tuple[tuple[str, str], str] | None:
    """剖视图的视图轴按**布局关系**推断 —— 返回 ((u, v), 锚视图 id)。

    剖面标题只写「A—A」、不写切平面位置时（20180425 气缸前盖实测），
    切平面法向读不出来，但**制图布局**仍把视图轴说死了：竖剖视图与主视图
    **高平齐**（同一水平带、纵向区间重合）⇒ 它的纵向就是主视图的纵向、
    横向是主视图的**深度轴**（零件厚度方向 p）、剖切面法向是主视图的横向；
    与俯视图**长对正**（同一竖直带）⇒ 与俯视图同一组轴（水平剖视图看的是
    俯视平面本身）。

    **只认另一维完全重合**（``AGREE_TOL``）：剖视是派生视图，位置由人摆，
    不像正交视图只求"大致对齐"。锚视图必须是已定向的**非剖视**视图——
    拿另一个未定向的剖视当锚只会把错误传递下去。

    ⚠️ 这条推断只给**视图坐标系**，不给切平面位置：剖切面在法向上的
    坐标仍是未知（``MISSING_SECTION_POS`` 那条非拦路疑问保留）。
    """
    assert v.bbox is not None
    for w in typed:
        if w.id == v.id or w.id not in axis_of or w.bbox is None:
            continue
        if w.resolved_type == ViewType.SECTION:
            continue
        ua, va = axis_of[w.id]
        pa = _other((ua, va))
        # 高平齐（同行）：纵向区间重合 ⇒ 竖剖，横向换成锚视图的深度轴
        if (abs(v.bbox.ymin - w.bbox.ymin) <= AGREE_TOL
                and abs(v.bbox.ymax - w.bbox.ymax) <= AGREE_TOL):
            cand = (pa, va)
            if len(set(cand)) == 2:
                return cand, w.id
        # 长对正（同列）：横向区间重合。**只有锚是俯/仰视图时才敢读**——
        # 水平剖视图看的就是俯视平面本身，轴与俯视图相同；而同列于主视图
        # 的剖视既可能是仰视位置的竖剖（轴同主视图）也可能是俯视剖，两种
        # 候选读法都自洽，不猜（§3 原则二）。
        if (w.resolved_type in (ViewType.TOP, ViewType.BOTTOM)
                and abs(v.bbox.xmin - w.bbox.xmin) <= AGREE_TOL
                and abs(v.bbox.xmax - w.bbox.xmax) <= AGREE_TOL):
            return (ua, va), w.id
    return None


# ---- 2) 剖面标题 ⇒ 3D 轴线 ----

def _section_extent(frames: dict[str, ViewFrame], axis: str) -> tuple[float, float] | None:
    """零件在某模型轴上的总跨度（取所有视图给出的最大值）。"""
    spans = [f.model_span(axis) for f in frames.values()]
    spans = [s for s in spans if s is not None]
    if not spans:
        return None
    return (min(s[0] for s in spans), max(s[1] for s in spans))


@dataclass(frozen=True)
class _Row:
    """一个剖面的定位结果：方向与垂直位置已定，只差切平面法向上的坐标。

    ``cands`` 是该法向上由**几何**给出的候选位置（半径 r 的圆）。标题给的是
    **符号**位置，两者之差就是配准关系 —— 见 :func:`_solve_registration`。
    """

    v: View
    cut: CutSpec
    n: str                       # 切平面法向轴
    axis_dir: str                # 孔轴方向（切平面内的另一轴）
    perp: str                    # 垂直于孔轴的方向
    center: float                # 孔轴在模型系的垂直坐标
    centers: dict[str, float]    # 每个候选方向 → 垂直于它的中心（备选轴要用）
    r: float
    refs: tuple[tuple[str, EvidenceRef], ...]
    rule: str
    cands: tuple[tuple[float, EvidenceRef, str], ...] = ()   # (位置, 圆, 来源视图)
    extra_alts: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Reg:
    """同一法向轴上、所有剖面**共用**的配准关系（标题坐标 → 模型坐标）。

    kind: ``translate``（模型 = 标题 + param）/ ``mirror``（模型 = param − 标题）
    / ``none``（无从判定，按标题原值用）。
    """

    kind: str = "none"
    param: float = 0.0

    def pos_of(self, title: float) -> float:
        if self.kind == "translate":
            return title + self.param
        if self.kind == "mirror":
            return self.param - title
        return title


def axes_from_sections(d: Drawing, frames: dict[str, ViewFrame],
                       qs: QuestionList) -> list[Correspondence]:
    """剖面标题 → 3D 轴线（**本仓库唯一可用的轴线来源**，见模块注释）。

    标题给出两件硬信息：切平面位置与半径。剩下两件要推：

    - **方向**：轴必在切平面内（标题写"穿 … 孔轴"），即在剩余两个轴之一上。
      主判据与坐标系无关：**垂直于轴**的那个方向上截面跨度 ≈ 2R（切平面过轴
      ⇒ 截出直径）。备判据（孔没切到轴时）才是"沿轴跨度 ≈ 零件总跨度"。
    - **垂直位置**：垂直于轴的那个方向上取截面跨度的中点。
    - **切平面位置**：**不能直接用标题值** —— 标题写在出图侧的零件坐标系里，
      与图纸视图坐标系之间差一个平移甚至镜像，由 :func:`_solve_registration`
      跨剖面联合配准。
    """
    idx = _index(d)
    # ---- 第一遍：逐剖面定位（方向 + 垂直位置），收集配准候选 ----
    rows: list[_Row] = []
    for v in d.views:
        if v.resolved_type != ViewType.SECTION or v.bbox is None:
            continue
        cut = v.cut
        if not isinstance(cut, CutSpec) or not cut.is_located:
            continue
        if cut.radius is None and cut.diameter is None:
            continue                       # 无半径 ⇒ 只知切平面，不知轴
        r = cut.radius if cut.radius is not None else cut.diameter / 2.0  # type: ignore[operator]
        title = next((t for t in d.texts
                      if t.kind == TextKind.SECTION_TITLE
                      and t.cut is not None and t.cut.label == cut.label), None)
        refs: tuple[tuple[str, EvidenceRef], ...] = (
            ((v.id, title.handle),) if title is not None else ()
        )
        n = cut.cut_axis
        in_plane = [a for a in _ALL_AXES if a != n]
        if v.id not in frames:
            qs.add(Question(
                OpenQuestion.MISSING_SECTION_POS,
                f"{v.id}（{cut.label}）的切平面位置读到了，但视图坐标系没建起来",
                view=v.id, evidence=tuple(v.annotations[:1]),
            ))
            continue
        f = frames[v.id]
        # 截面在**本视图自己的**图纸范围里占多长 —— 不能用 frame 的对齐窗口
        # （那是"零件在该轴上的总跨度"，各视图共享，用它算得分恒等于 1）。
        assert v.bbox is not None
        span_d = {}
        for axis in in_plane:
            if axis == f.u_axis:
                span_d[axis] = abs(f.u_to_model(v.bbox.xmax)
                                   - f.u_to_model(v.bbox.xmin))
            elif axis == f.v_axis:
                span_d[axis] = abs(f.v_to_model(v.bbox.ymax)
                                   - f.v_to_model(v.bbox.ymin))
        total = {a: _section_extent(frames, a) for a in in_plane}

        # 判据一（主）：**垂直于轴**的跨度 ≈ 2R —— 切平面过轴就截出直径。
        # 这条与坐标系无关，是最硬的信号。实测 bracket：63/64 两个剖面都是
        # 5/5 与 40/40 逐位吻合。
        # 判据二（备）：轴方向上的截面跨度 ≈ 零件总跨度（旧规则，只在
        # 判据一失效时用 —— 孔没切到轴、或半径是别的特征的）。
        scores: dict[str, tuple[float, float]] = {}
        for axis in in_plane:
            perp = next(a for a in in_plane if a != axis)
            d_perp, d_axis = span_d.get(perp), span_d.get(axis)
            if d_perp is None or d_axis is None:
                continue
            e1 = abs(d_perp - 2 * r) / max(2 * r, 1e-9)
            tot = total.get(axis)
            e2 = (abs(d_axis - (tot[1] - tot[0])) / max(tot[1] - tot[0], 1e-9)
                  if tot else 1.0)
            scores[axis] = (e1, e2)

        DIR_TOL = 0.15
        cand = [a for a, (e1, _) in scores.items() if e1 <= DIR_TOL]
        rule = "convention:section_diameter"
        if not cand:
            cand = [a for a, (_, e2) in scores.items() if e2 <= DIR_TOL]
            rule = "convention:section_extent"
        if not cand:
            qs.add(Question(
                OpenQuestion.AMBIGUOUS_FEATURE,
                f"{cut.label}（{v.id}）截面形状判不出孔轴方向："
                f"垂直跨度 {[f'{a}:{span_d.get(a, 0):.2f}' for a in in_plane]}、"
                f"2R={2 * r:.2f} —— 切平面可能没穿过孔轴",
                view=v.id, evidence=tuple(v.annotations[:1]),
                candidates=tuple(in_plane),
            ))
            continue
        # 判据二（沿轴跨度≈零件总跨度）在**整幅横截面**上是恒真的：一个
        # 40×20 的箱体横截面，x/y 两个方向都铺满零件总跨度，谁都得分 0
        # （IMU B—B：真轴沿 y，截面 40×20 让 x 以更小的判据一误差抢先）。
        # 此时问几何：标题说"穿 r 孔轴"，那个 r 圆的轴方向必然有视图把它
        # **画成圆**（p_axis = 轴方向，见 _cut_pos_candidates）。按这条
        # 收窄候选，才能把中心/配准都落到有圆证明的那条轴上。
        if len(cand) > 1:
            proven = [a for a in cand
                      if _cut_pos_candidates(d, idx, frames, v, cut, a, r)]
            if proven:
                cand = proven
        cand.sort(key=lambda a: scores[a])
        axis_dir = cand[0]
        perp = next(a for a in in_plane if a != axis_dir)
        # 每个候选方向都先记下"垂直于它的中心" —— 备选轴要用**另一个方向**的
        # 中心，产出时才需要，故这里一次算全
        centers: dict[str, float] = {}
        for a in cand:
            pa = next(x for x in in_plane if x != a)
            if pa == f.u_axis:
                lo, hi = f.u_to_model(v.bbox.xmin), f.u_to_model(v.bbox.xmax)
            else:
                lo, hi = f.v_to_model(v.bbox.ymin), f.v_to_model(v.bbox.ymax)
            centers[a] = (lo + hi) / 2.0

        cands = _cut_pos_candidates(d, idx, frames, v, cut, axis_dir, r)
        if not cands and rule == "convention:section_extent":
            # 退到判据二还没有配准圆：方向与中心都只是从"截面铺满全幅"
            # 推的（整幅横截面恒真），没有任何半径 r 的圆证明这条轴存在。
            # 按标题凭空建一根通孔轴会把"图上没画的东西"切出来（IMU C—C
            # 的 r2 实为缺口圆角、不是孔，按标题建孔多切 π·2²×全厚）。
            # §3 原则二：证据不足就不建，疑问留给报告。
            qs.add(Question(
                OpenQuestion.MISSING_SECTION_POS,
                f"{cut.label}：标题写切平面 {n}={cut.cut_pos:g}、半径 {r:g}，"
                "但图纸里既没有 2R 跨度的截面判据、也没有半径 R 的圆可用于"
                "配准/定向 —— 轴的位置无从谈起，不建特征",
                view=v.id, evidence=tuple(v.annotations[:1]),
                candidates=tuple(in_plane),
            ))
            continue
        if not cands:
            qs.add(Question(
                OpenQuestion.MISSING_SECTION_POS,
                f"{cut.label}：标题写 {n}={cut.cut_pos:g}，但图纸里没有半径 {r:g} 的圆"
                "可用于配准 —— 切平面在模型系的真实位置未知，暂按标题原值使用"
                "（可能与视图坐标系不同源）",
                view=v.id, evidence=tuple(v.annotations[:1]),
            ))
        rows.append(_Row(
            v=v, cut=cut, n=n, axis_dir=axis_dir, perp=perp,
            center=centers[axis_dir], centers=centers, r=r, refs=refs,
            rule=rule, cands=cands, extra_alts=tuple(cand[1:]),
        ))

    if not rows:
        return []

    # ---- 配准：**跨剖面联合**求解（单个剖面区分不了平移与镜像） ----
    regs = _solve_registration(rows, qs)

    # ---- 第二遍：产出轴线 ----
    out: list[Correspondence] = []
    dirs = {"x": Vector3(1, 0, 0), "y": Vector3(0, 1, 0), "z": Vector3(0, 0, 1)}
    for row in rows:
        v, cut, n = row.v, row.cut, row.n
        reg = regs.get(n, _Reg())
        pos_n = reg.pos_of(cut.cut_pos)
        hit = _match_cand(row, pos_n)
        reg_ev: tuple[EvidenceRef, ...] = (hit[1],) if hit else ()
        reg_note = _reg_note(reg, row, pos_n, hit[2] if hit else "")
        coords = {row.axis_dir: 0.0, row.perp: row.center, n: pos_n}
        origin = Point3(coords["x"], coords["y"], coords["z"])

        radius_claim = Claim(row.r, "note:section_title", Tier.ANNOTATED,
                             evidence=row.refs[0][1:] or ())
        method = f"note:section_title+{row.rule}({cut.label})"
        evidence = tuple(h for _, h in row.refs) + reg_ev
        alts: tuple[Axis3, ...] = ()
        if row.extra_alts:
            # 备选轴：方向换另一个候选，位置改由**那个方向**的截面跨度中点定
            other = row.extra_alts[0]
            alt_perp = next(a for a in (row.axis_dir, row.perp) if a != other)
            c2 = {n: pos_n, other: 0.0,
                  alt_perp: row.centers.get(other, row.center)}
            alts = (Axis3(Point3(c2["x"], c2["y"], c2["z"]), dirs[other],
                          radius_claim),)
        mapping = Claim(Axis3(origin, dirs[row.axis_dir], radius_claim), method,
                        Tier.ANNOTATED, evidence=evidence, alternatives=alts)
        out.append(Correspondence(
            CorrKind.AXIS, row.refs, mapping,
            note=f"{cut.label} 切平面 {n}={cut.cut_pos:g}（{reg_note}）"
                 f"⇒ 轴沿 {row.axis_dir.upper()}，半径 {row.r:g}",
        ))
    return out


#: 剖面标题半径 ↔ 配准圆的容差（mm）。标题是标注数（1~2 位小数），
#: 圆是精确几何，只容忍量化误差；与圆柱配对的 MATCH_TOL 分开（见
#: ``_cut_pos_candidates`` 的注）。
_SECTION_R_TOL = 0.1


def _cut_pos_candidates(d: Drawing, idx: dict[str, Evidence],
                        frames: dict[str, ViewFrame], v: View, cut: CutSpec,
                        axis_dir: str, r: float
                        ) -> tuple[tuple[float, EvidenceRef, str], ...]:
    """由**几何**给出切平面的候选模型坐标：在"投影方向 = 孔轴"的视图里找半径 r 的圆。

    标题里的坐标是出图侧在**零件自身坐标系**里写的，而图纸的视图有各自的
    摆放偏移 —— 两者之间至少差一个平移，实测 bracket 还差一个镜像。直接拿标题
    的数字当模型坐标用是**静默的错**（它错得很像对的：数值合理、量级正常）。

    配准只能靠几何：切平面法向 n、半径 r 的孔，必然在"投影方向 = 孔轴方向"
    的那个视图里留下一个**半径 r 的圆**；这些圆沿 n 的坐标就是切平面在模型系
    里的位置。

    ⚠️ 半径匹配必须**紧**（``_SECTION_R_TOL``），不能用圆柱配对的
    ``MATCH_TOL``（0.6mm）—— 0.6mm 会把标题的 r2.0 匹配到 r1.65 的孔上，
    于是"这个剖面有配准圆"的假证据让一根不存在的 r2 轴拿到位置与方向
    （IMU C—C 的 r2 实为缺口圆角；配准候选混入 r1.65 孔后，两个剖面的
    平移关系互不相容，切平面位置全错，凭空切出两个通孔）。
    """
    n = cut.cut_axis
    out: list[tuple[float, EvidenceRef, str]] = []
    for w in d.views:
        if w.id == v.id or w.id not in frames or w.bbox is None:
            continue
        wf = frames[w.id]
        if wf.p_axis != axis_dir:
            continue          # 该视图看不出来"孔轴方向"这一维 ⇒ 圆不成圆
        for h, p, cr in _circles_of(d, idx, w):
            if abs(cr - r) > _SECTION_R_TOL:
                continue
            if wf.u_axis == n:
                pos = wf.u_to_model(p.x)
            elif wf.v_axis == n:
                pos = wf.v_to_model(p.y)
            else:
                continue
            out.append((pos, h, w.id))
    return tuple(out)


#: 配准关系"同一条"的容差：标题坐标是 2 位小数（121.89 实为 121.885 这类
#: 舍入误差 ≤ 5µm），两条剖面各自给出的常量必须在这个容差内才算一致
REG_TOL = 0.05


def _g(p: float, t: float, kind: str) -> float:
    """候选圆坐标 p 与标题坐标 t 在某种关系下的"常量"。

    平移：模型 = 标题 + k ⇒ k = p − t；镜像：模型 = k − 标题 ⇒ k = p + t。
    """
    return p - t if kind == "translate" else p + t


def _covering_params(rows: list[_Row], kind: str) -> list[float]:
    """所有"每个剖面都至少有一个候选圆与之相容"的关系常量（去重后）。

    关键在**每个剖面至少一个**，不是"全部候选都相等"：一个剖面里同半径的
    圆可以有好几个（bracket 的 r20 在长圆两端各一个），标题只指其中一个，
    其余是同一半径的无关圆 —— 旧的"全部候选同值"口径遇到这种图纸直接塌成
    "配准失败"（实测剖面图 r20 补出第二个候选后，两条剖面都被打回标题原值，
    在 x=121.89 处凭空切出 Ø51 孔，体积 −25%）。
    """
    ks = [_g(p, r.cut.cut_pos, kind) for r in rows for p, _, _ in r.cands]
    out: list[float] = []
    for k in ks:
        if all(any(abs(_g(p, r.cut.cut_pos, kind) - k) <= REG_TOL
                   for p, _, _ in r.cands) for r in rows):
            out.append(k)
    uniq: list[float] = []
    for k in sorted(out):
        if not uniq or abs(k - uniq[-1]) > REG_TOL:
            uniq.append(k)
    return uniq


def _solve_registration(rows: list[_Row],
                        qs: QuestionList) -> dict[str, _Reg]:
    """跨剖面**联合**解出"标题坐标 → 模型坐标"的关系 —— 单个剖面解不出这件事。

    一个剖面只有一组候选圆时，"平移"与"镜像"都能拟合它（自由度为 1，欠定）。
    只有两个及以上剖面给出**同一个**关系才算数。这正是 bracket 的情形：

    - 平移解不存在：B—B 的偏移 −76.59、C—C 的 +203.41 互不相同
    - 镜像解存在：k = 167.191 同时拟合两者（45.301+121.89 = 185.301−18.11）

    ⇒ 符号通道与图面几何**互为镜像**。这不是"缺信息"，是两路证据矛盾，
    必须报出来（``INCONSISTENT_FRAME``）而不是悄悄选一路。位置仍取几何值 ——
    几何是零件的直接投影，符号是它的转录。
    """
    groups: dict[str, list[_Row]] = {}
    for row in rows:
        groups.setdefault(row.n, []).append(row)

    out: dict[str, _Reg] = {}
    for n, group in groups.items():
        have = [r for r in group if r.cands]
        if not have:
            out[n] = _Reg()          # 位置无从判定，按标题原值（Question 已单报）
            continue
        ev = tuple(h for r in have for _, h, _ in r.cands[:1])
        tr = _covering_params(have, "translate")
        if len(tr) == 1:
            out[n] = _Reg("translate", tr[0])
            continue
        mi = _covering_params(have, "mirror")
        if len(mi) == 1 and len(have) >= 2:
            k = mi[0]
            out[n] = _Reg("mirror", k)
            qs.add(Question(
                OpenQuestion.INCONSISTENT_FRAME,
                f"切平面法向 {n}：剖面标题的坐标与图面坐标**互为镜像**"
                f"（图面 = {k:.3f} − 标题；{len(have)} 个剖面各自独立给出同一常量），"
                f"而平移解不存在（候选偏移 {sorted({round(p - r.cut.cut_pos, 2) for r in have for p, _, _ in r.cands})}）。"
                "出图侧至少有一个视图的投影方向与常规相反"
                "（本仓库 project_shape_to_2d 取 dx = up × dz，"
                "dz=(0,0,-1) 时把俯视图画成了仰视图）。切平面位置已按几何圆配准，"
                "**不要改用标题原值**",
                evidence=ev,
                candidates=(f"mirror:{k:.3f}",)
                           + tuple(f"offset:{o:.2f}" for o in
                                   sorted({round(p - r.cut.cut_pos, 2)
                                           for r in have for p, _, _ in r.cands})),
            ))
            continue
        qs.add(Question(
            OpenQuestion.AMBIGUOUS_FEATURE,
            f"切平面法向 {n}：{len(group)} 个剖面给出的配准关系互不相容 —— "
            f"没有一种平移（候选 "
            f"{sorted({round(p - r.cut.cut_pos, 2) for r in have for p, _, _ in r.cands})}）"
            f"或镜像（候选 "
            f"{sorted({round(p + r.cut.cut_pos, 2) for r in have for p, _, _ in r.cands})}）"
            "能同时覆盖每个剖面至少一个候选圆；"
            "符号通道与几何通道不同源，切平面位置暂按标题原值使用（可疑）",
            evidence=ev,
            candidates=tuple(f"offset:{o:.2f}" for o in sorted(
                {round(p - r.cut.cut_pos, 2) for r in have for p, _, _ in r.cands})),
        ))
        out[n] = _Reg()
    return out


def _match_cand(row: _Row, pos: float) -> tuple[float, EvidenceRef, str] | None:
    """找出与配准结果吻合的那个候选圆（用于证据与 note 的出处）。"""
    best: tuple[float, EvidenceRef, str] | None = None
    for cand in row.cands:
        if abs(cand[0] - pos) > MATCH_TOL:
            continue
        if best is None or abs(cand[0] - pos) < abs(best[0] - pos):
            best = cand
    return best


def _reg_note(reg: _Reg, row: _Row, pos: float, src: str) -> str:
    """配准过程的自然语言交代（写进 Correspondence.note，报告可见）。"""
    t = row.cut.cut_pos
    if reg.kind == "translate":
        if abs(reg.param) < 0.01:
            return f"与圆 {src} 配准吻合" if src else "与视图坐标系同源"
        return (f"标题 {t:g} + 出图偏移 {reg.param:+.2f} = {pos:.2f}"
                + (f"（圆 {src}）" if src else ""))
    if reg.kind == "mirror":
        return (f"标题 {t:g} 经图面镜像 {reg.param:.3f}−标题 = {pos:.2f}"
                + (f"（圆 {src}）" if src else ""))
    return f"未配准，按标题原值 {t:g}"


# ---- 3) 中心线 ⇒ 轴线 / 位置约束 ----

def _centerline_orient(geom: Line2) -> tuple[str, float] | None:
    """中心线的走向：("v", 图纸x) 竖线 / ("h", 图纸y) 横线；斜线返回 None。"""
    dx = abs(geom.end.x - geom.start.x)
    dy = abs(geom.end.y - geom.start.y)
    if dy > 0 and dx <= 1e-6 * max(1.0, dy):
        return ("v", (geom.start.x + geom.end.x) / 2.0)
    if dx > 0 and dy <= 1e-6 * max(1.0, dx):
        return ("h", (geom.start.y + geom.end.y) / 2.0)
    return None


def _dedup_centerlines(segs: list[tuple[EvidenceRef, float, float, float]]
                       ) -> list[tuple[list[EvidenceRef], float, float, float]]:
    """同一条中心线被画了两遍（逐位重合的重复实体）⇒ 并成一条，图元并列。

    YZYX 实测：V3 的竖、横中心线各有一对逐位重合的重复实体（8AA/8BA、
    8AB/8BB）—— 不去重的话每处真交点在疑问表里都翻倍成两条。
    """
    groups: dict[tuple[int, int, int],
                 list[tuple[EvidenceRef, float, float, float]]] = {}
    for h, pos, lo, hi in segs:
        key = (round(pos / DUP_TOL), round(lo / DUP_TOL), round(hi / DUP_TOL))
        groups.setdefault(key, []).append((h, pos, lo, hi))
    return [([h for h, *_ in items], items[0][1], items[0][2], items[0][3])
            for items in groups.values()]


def axes_from_centerlines(d: Drawing, frames: dict[str, ViewFrame],
                          qs: QuestionList) -> list[Correspondence]:
    """中心线 ⇒ 3D 轴（同视图十字交叉）或 ⇒ 位置约束（跨视图共线）。

    框架首批九张靶子里只有 block_3view 带中心线（6 条，不成网）；YZYX 是
    第一张**中心线成网**的真图纸（V3 一张里 35 条），两条纪律由它实测定下：

    * **交叉要"线段真的交叉"**——中心线是有限长线段。把每个竖线×每个横线
      按无限延长线全组合（V3 得 306 对）只剩 18 处是真交点，其余全是把各孔
      十字标记的纵线与别处的横线错配出来的伪轴（98 条"参考轴还是特征轴
      未定"疑问里 90 条出自这里）；
    * **交点上的圆给出半径**——真交点处图上有圆（YZYX 18/18），半径不必猜。
      挂到轴上走 ``merge_section_axes`` 与特征/分区并轴：图上的十字标记与圆
      本就是同一个特征的两种画法，合起来才是完整声明。
    """
    # 收集：每个视图里的竖直/水平中心线（连线段跨度一起收，交叉判定要用）
    vert: dict[str, list[tuple[EvidenceRef, float, float, float]]] = {}
    horiz: dict[str, list[tuple[EvidenceRef, float, float, float]]] = {}
    for e in d.evidence:
        if e.kind != Kind.AXIS or not isinstance(e.geom, Line2):
            continue
        v = d.view_of(e.handle)
        if v is None or v.id not in frames:
            continue
        o = _centerline_orient(e.geom)
        if o is None:
            continue            # 斜中心线（斜视图用）暂不处理
        g = e.geom
        if o[0] == "v":
            vert.setdefault(v.id, []).append(
                (e.handle, o[1], min(g.start.y, g.end.y), max(g.start.y, g.end.y)))
        else:
            horiz.setdefault(v.id, []).append(
                (e.handle, o[1], min(g.start.x, g.end.x), max(g.start.x, g.end.x)))

    out: list[Correspondence] = []
    idx: dict[str, Evidence] | None = None

    # ---- 3a 同视图交叉 ⇒ 一条垂直于该视图的 3D 轴 ----
    for vid, vs in vert.items():
        f = frames[vid]
        if f.u_axis not in ("x", "y") or f.v_axis not in ("x", "y", "z"):
            continue
        hs = horiz.get(vid, [])
        if not hs:
            continue
        if idx is None:
            idx = _index(d)
        view = next((x for x in d.views if x.id == vid), None)
        circles: list[tuple[Point3, float, EvidenceRef]] = []
        if view is not None:                      # 视图里的圆（模型坐标）
            for h, c2, r2 in _circles_of(d, idx, view):
                circles.append((f.to_model(c2.x, c2.y), r2, h))
        vs_u = _dedup_centerlines(vs)
        hs_u = _dedup_centerlines(hs)
        for v_hs, x_l, vy0, vy1 in vs_u:
            for h_hs, y_l, hx0, hx1 in hs_u:
                # 线段真的交叉吗？（无限延长线相交不算 —— 见 docstring）
                if not (hx0 - EXT_TOL <= x_l <= hx1 + EXT_TOL
                        and vy0 - EXT_TOL <= y_l <= vy1 + EXT_TOL):
                    continue
                um, vm = f.u_to_model(x_l), f.v_to_model(y_l)
                coords = {f.u_axis: um, f.v_axis: vm, f.p_axis: 0.0}
                origin = Point3(coords["x"], coords["y"], coords["z"])
                dirs = {"x": Vector3(1, 0, 0), "y": Vector3(0, 1, 0),
                        "z": Vector3(0, 0, 1)}
                refs = tuple((vid, h) for h in [*v_hs, *h_hs])
                ev = tuple(h for _, h in refs)
                # 交点上正好有圆 ⇒ 半径由图给出（同心组取**最小**者：最内圈
                # 是孔本体；其余同心圆的声明在圆通道那边各走各的）
                # 比对**本视图平面内**的两根轴坐标（v0.6.95）：曾写死比 mc.x/origin.x
                # 与 mc.y/origin.y —— 前视图（u=x,v=z）时 mc.y≡0、origin.y≡0 恒成立
                # ⇒ "附近的圆"只按 x 过滤，同列的两个孔会被并成一组（取最小半径）。
                # 实测 GB 例图 DR-01：左上孔的十字轴拿到左下孔的 r4.500280254099222
                # （差 1e-15）→ 与真圆 r…2235 合并成"备选"⇒ 歧义拦路。
                near = [(r2, h2) for mc, r2, h2 in circles
                        if abs(getattr(mc, f.u_axis) - getattr(origin, f.u_axis))
                        <= MATCH_TOL
                        and abs(getattr(mc, f.v_axis) - getattr(origin, f.v_axis))
                        <= MATCH_TOL]
                note = f"{vid} 十字中心线交点 ⇒ 垂直于该视图的轴"
                if near:
                    near.sort(key=lambda t: t[0])
                    r2, h2 = near[0]
                    mapping = Claim(
                        Axis3(origin, dirs[f.p_axis],
                              Claim(r2, "centerline:circle_at_cross",
                                    Tier.PROJECTION, evidence=(h2,))),
                        "convention:centerline_cross", Tier.CONVENTION,
                        evidence=(h2, *ev),
                    )
                    note += f"，半径由图上的 r{r2:g} 圆给出"
                else:
                    mapping = Claim(
                        Axis3(origin, dirs[f.p_axis]),
                        "convention:centerline_cross", Tier.CONVENTION,
                        evidence=ev,
                    )
                out.append(Correspondence(CorrKind.AXIS, refs, mapping, note=note))

    # ---- 3b 跨视图共线 ⇒ 同一位置约束（轴方向由第三视图或圆补） ----
    pos: dict[tuple[str, str], list[tuple[str, EvidenceRef, float]]] = {}
    for vid, vs in vert.items():
        f = frames[vid]
        for h, x_l, _lo, _hi in vs:      # 4 元组：跨段判定只用位置
            val = f.u_to_model(x_l)
            key = (f.u_axis, f"{val:.1f}")
            pos.setdefault(key, []).append((vid, h, val))
    for vid, hs in horiz.items():
        f = frames[vid]
        for h, y_l, _lo, _hi in hs:
            val = f.v_to_model(y_l)
            key = (f.v_axis, f"{val:.1f}")
            pos.setdefault(key, []).append((vid, h, val))

    for (axis, _), items in pos.items():
        views = {v for v, _, _ in items}
        if len(views) < 2:
            continue                    # 单视图内的位置不算"跨视图对应"
        vals = [val for _, _, val in items]
        if max(vals) - min(vals) > AGREE_TOL:
            continue                    # 位置对不上 ⇒ 不是同一条轴（防误配）
        refs = tuple((v, h) for v, h, _ in items)
        mapping = merge([Claim(val, f"centerline:{v}", Tier.CONVENTION,
                               evidence=(h,)) for v, h, val in items])
        out.append(Correspondence(
            CorrKind.AXIS, refs, mapping,
            note=f"{len(views)} 个视图的中心线在 {axis.upper()}={vals[0]:.2f} 共线 "
                 "⇒ 同一位置（轴方向待第三视图补）",
        ))
    return out


# ---- 4) 圆 ⇒ 圆柱（+ 与正交视图的轮廓线配对） ----

def _index(d: Drawing) -> dict[str, Evidence]:
    """handle → Evidence。

    ``Drawing.by_handle`` 是**线性扫描**，这几处热循环里逐 handle 调它
    等于 O(n²)（6600 图元的图纸实测卡死），故就地建一次索引。
    """
    return {e.handle: e for e in d.evidence}


#: 多段 ARC 拼成一条圆边的角覆盖门限（弧度）——取 ~170°，不是整圈。
#: 实测（bracket 剖面图）：抬升长圆左端 r20 只画了朝内那半圈（另半圈图纸上
#: 根本没有，可见/隐藏两层各 4 段弧、合起来 90°..270°），只认 CIRCLE / 整圆
#: 弧的旧读法把这条圆边整条丢掉 —— 一处漏读级联三处结构错：长圆被读成两个
#: 圆盘（材料区少一块），r6 长槽被读成"抬升盘 + 切除盘"（凭空多料 + 切错位）。
#: 取 170° 而不是 90°：抬升区根部圆角（环面 ±57.78°）在俯视图里也是弧，
#: 门限放到 90° 会把圆角弧读成圆边。
ARC_COVER_MIN = math.radians(170.0)
#: 覆盖判定的采样精度（弧度，0.5°）——只判"盖没盖够"，不需要精确
ARC_COVER_BIN = math.radians(0.5)

#: "轮廓弧 vs 圆边"判定的三个门槛（见 ``_profile_arc``）：未覆盖角域的下限
#: （缺口不到半圈的不构成"拱"嫌疑）、视图轮廓盒的外扩余量（mm）、未覆盖部分
#: 落在盒外的比例下限。
PROFILE_ARC_GAP_MIN = math.radians(180.0)
PROFILE_ARC_TOL = 0.5
PROFILE_ARC_OUT_FRAC = 0.5


def _arc_hits(spans: list[tuple[float, float]]) -> bytearray:
    """把弧段打到 0.5° 的角位掩码上 —— ``_arc_cover`` / ``_profile_arc`` 的共用底座。

    端点取整（``round``）意味着**覆盖会被算得比实际宽一点**：单段 169.86°
    实测报 170.5°（YZYX 拱弧正是这样越过了 ``ARC_COVER_MIN``）—— 所以
    "覆盖够了"不能单独作为"是圆"的依据，还得看没盖到的那部分在哪儿。
    """
    n = int(round(2 * math.pi / ARC_COVER_BIN))
    hit = bytearray(n)
    for s, w in spans:
        if w >= 2 * math.pi - 1e-9:
            return bytearray(b"\x01") * n
        i0 = int(round((s % (2 * math.pi)) / ARC_COVER_BIN))
        i1 = int(round(((s % (2 * math.pi)) + w) / ARC_COVER_BIN))
        for i in range(i0, i1 + 1):
            hit[i % n] = 1
    return hit


def _arc_cover(spans: list[tuple[float, float]]) -> float:
    """多段弧在 [0, 2π) 上的覆盖合计（弧度）。``spans`` 给 (起角, 跨角) 对。"""
    return sum(_arc_hits(spans)) * ARC_COVER_BIN


def _profile_arc(cx: float, cy: float, r: float,
                 spans: list[tuple[float, float]], bbox: BBox2 | None) -> bool:
    """多段弧拼出的"圆"，是不是**轮廓弧**（拱形/型面外缘）而不是圆边？

    两条判据同时成立才拦（缺一不可）：

    ① **未画到的角域超过半圈**（``PROFILE_ARC_GAP_MIN``）——画到的部分不足
       半圆时，"其余被遮挡/重合"的整圆假设**无界**（一个半圆拱长得一模一样），
       不能按圆读；画到 ≥ 半圆则假设有界（至多补半圈），键槽开口（缺口 31.5°）、
       半孔/半圆槽（画满一整个直径）都不受影响。
    ② **缺口过半落在视图包围盒之外**。视图包围盒是该向全部可见/隐藏轮廓的
       包络 —— **盒外按制图法不可能有材料**；圆"没画的那截"整条在盒外，就
       不是"被遮挡的圆"，是拱。

    实测四例（两条判据的边界都见过了）：

    - YZYX 齿箱上盖 V0/V4：各一条 R187.5 弧，覆盖 169.86°（5.07°..174.93°），
      圆心落在视图底边（剖分面）上 —— 未画的下半圈整条在盒外（塔本形是
      z≥0 的半圆柱拱）。缺口 190.1° > 180° ⇒ 拦。它被 ``ARC_COVER_MIN``
      放行、按整圆读会合成 φ375×345 的实心圆柱：38.1M mm³ ≈ 全模型 38.3M
      里几乎全部（v0.6.31 实测）。
    - YZYX 半剖分面上的轴承半孔（r48.25/80/83/84.5/107.5）：覆盖 180.5°、
      缺口 179.5° ≤ 180° ⇒ **不拦**。画到一整个直径才停在剖分面上，圆假设
      有界；而按整圆柱当**切除**读恰是正解 —— 缺失的半圈整条在盒体材料之外。
    - bracket 剖面图抬升长圆左端 r20（8 段弧盖 90°..270°）：缺口 ~180° 但
      落在板内（判据②不成立）⇒ 不拦，仍是圆边。
    - 20160112 阶梯轴 V1 φ43 键槽截面（7 段弧盖 328.5°，缺口 31.5° = 键槽
      开口）、轴测量 V1 r20 半圆槽（2×90°，缺口 179.5°）⇒ 均不拦 —— 圆是
      真的，开口/半边只是圆上少画的一截。
    """
    if bbox is None or r <= 0.0:
        return False
    hit = _arc_hits(spans)
    miss = [i for i, h in enumerate(hit) if not h]
    if len(miss) * ARC_COVER_BIN <= PROFILE_ARC_GAP_MIN:
        return False
    box = bbox.expanded(PROFILE_ARC_TOL)
    outside = 0
    for i in miss:
        a = (i + 0.5) * ARC_COVER_BIN
        x, y = cx + r * math.cos(a), cy + r * math.sin(a)
        if not (box.xmin <= x <= box.xmax and box.ymin <= y <= box.ymax):
            outside += 1
    return outside >= PROFILE_ARC_OUT_FRAC * len(miss)


#: 圆心离视图 bbox 多远以内仍算该视图的几何（mm）。真实特征圆的圆心必在
#: 视图轮廓之内；超出的只可能是图面符号/家具被并进了视图证据表。
VIEW_BBOX_TOL = 0.5


def _center_in_view(c: Point2, bbox: BBox2 | None,
                    tol: float = VIEW_BBOX_TOL) -> bool:
    """圆心是否落在视图 bbox 内（含容差）——视图之外的圆不是该视图的几何。"""
    if bbox is None:
        return True
    return (bbox.xmin - tol <= c.x <= bbox.xmax + tol
            and bbox.ymin - tol <= c.y <= bbox.ymax + tol)


#: 折线圆判据：闭合环顶点数下限、顶点到质心距离的最大相对偏差。
#: 下限 40：bracket 剖面图 V3 有个 26 边的 r3 折线环（不是要当圆的圆），
#: 16 边会把它当真圆、体积 +508 且挂耳盒探针翻红；DR-02 的 Ø24/Ø12 是 109/77 边。
POLY_CIRCLE_MIN_N = 40
POLY_CIRCLE_DEV = 0.02


def _polygon_circles(d: Drawing, idx: dict[str, Evidence], v: View
                     ) -> list[tuple[tuple[EvidenceRef, ...], Point2, float]]:
    """闭合折线近似的圆（v0.6.94）。

    实测 GB 例图 DR-02（STEP→DXF 生成器出的图）：Ø24/Ø12 圆是 110/78 边的
    LWPOLYLINE（bulge=0，全是 Line2 弦段）⇒ 圆边通道拿不到任何圆/弧，孔一个
    都认不出。判据：把视图里**可见**的 Line2 按端点拼图，取每个「每点度 2」
    的闭合环；顶点数 ≥16 且各顶点到质心的距离都落在 r±2% 内 ⇒ 折线圆，
    圆心=质心、半径=平均半径。
    """
    vis = []
    for h in v.evidence:
        e = idx.get(h)
        if (e is not None and e.kind == Kind.EDGE
                and e.role.value == "visible" and isinstance(e.geom, Line2)):
            vis.append(e)
    adj: dict[tuple[float, float], list[tuple[tuple[float, float], EvidenceRef]]] = {}
    for e in vis:
        g = e.geom
        a = (round(g.start.x, 2), round(g.start.y, 2))
        b = (round(g.end.x, 2), round(g.end.y, 2))
        if a == b:
            continue
        adj.setdefault(a, []).append((b, e.handle))
        adj.setdefault(b, []).append((a, e.handle))
    seen: set[tuple[float, float]] = set()
    out: list[tuple[tuple[EvidenceRef, ...], Point2, float]] = []
    for s in adj:
        if s in seen or len(adj[s]) != 2:
            continue
        loop = [s]
        handles: list[EvidenceRef] = []
        prev = None
        cur = s
        ok = True
        while True:
            nb = adj[cur]
            if len(nb) != 2:          # 走进分叉/死端 —— 不是闭合环
                ok = False
                break
            if nb[0][0] != prev:
                nxt, hnd = nb[0]
            elif nb[1][0] != prev:
                nxt, hnd = nb[1]
            else:
                ok = False
                break
            handles.append(hnd)
            prev, cur = cur, nxt
            if cur == s:
                break
            if cur in loop or len(loop) > 5000:
                ok = False
                break
            loop.append(cur)
        seen.update(loop)
        if not ok:
            continue
        n = len(loop)
        if n < POLY_CIRCLE_MIN_N:
            continue
        cx = sum(q[0] for q in loop) / n
        cy = sum(q[1] for q in loop) / n
        ds = [math.hypot(q[0] - cx, q[1] - cy) for q in loop]
        r = sum(ds) / n
        if r <= 0.0 or max(abs(x - r) for x in ds) > POLY_CIRCLE_DEV * r:
            continue
        out.append((tuple(handles), Point2(cx, cy), r))
    return out


def _circle_edges_of(d: Drawing, idx: dict[str, Evidence], v: View
                     ) -> tuple[list[tuple[EvidenceRef, Point3, float]],
                                list[tuple[EvidenceRef, float]]]:
    """视图里的圆边 → (圆边, 被判为轮廓弧的弧)。

    圆边：整圆、张角 2π 的弧、按 (圆心, 半径) 归组后角覆盖 ≥ ``ARC_COVER_MIN``
    的多段弧。各段**逐条进列表**：同心的同半径多条会被
    `cylinders_from_circles` 并成一条（依据并列，不误报同心）。

    第二项是被 ``_profile_arc`` 拦下的弧（(handle, 半径)）——**不进圆边**，
    返回给调用方记账（``cylinders_from_circles`` 报"轮廓弧未识别"疑问）。
    拦它不是保守默认：它作为圆**已证伪**（圆没画完的那截在视图轮廓之外，
    不可能是被遮挡），详见 ``_profile_arc``。

    **圆心必须在视图 bbox 内**（容差 ``VIEW_BBOX_TOL``）：视图证据表里会混进
    图面符号（实测 20180425：右下角表面粗糙度符号里的 r1.68 圆被并进 V1，
    圆柱通道把它读成一个贯穿小孔）。视图 bbox 之外的圆，不可能是该视图的几何。
    """
    out: list[tuple[EvidenceRef, Point3, float]] = []
    rejected: list[tuple[EvidenceRef, float]] = []
    arcs: dict[tuple[int, int, int], list[tuple[EvidenceRef, Arc2]]] = {}
    for h in v.evidence:
        e = idx.get(h)
        if e is None or e.kind != Kind.EDGE:
            continue
        g = e.geom
        if isinstance(g, Circle2):
            if not _center_in_view(g.center, v.bbox):
                continue
            out.append((e.handle, Point3(g.center.x, g.center.y, 0.0), g.radius))
        elif isinstance(g, Arc2):
            span = (g.end_angle - g.start_angle) % (2 * math.pi)
            if span > 2 * math.pi - 0.02:
                if not _center_in_view(g.center, v.bbox):
                    continue
                out.append((e.handle, Point3(g.center.x, g.center.y, 0.0), g.radius))
            else:
                key = (round(g.center.x / MATCH_TOL), round(g.center.y / MATCH_TOL),
                       round(g.radius / MATCH_TOL))
                # 跨度不进 key：同一条圆边的各段半径相同 ⇒ 按 (圆心, 半径) 分组
                arcs.setdefault(key, []).append((e.handle, g))
    for items in arcs.values():
        spans = [(a.start_angle, (a.end_angle - a.start_angle) % (2 * math.pi))
                 for _, a in items]
        if _arc_cover(spans) < ARC_COVER_MIN:
            continue
        c, r = items[0][1].center, items[0][1].radius
        if not _center_in_view(c, v.bbox):
            continue
        if _profile_arc(c.x, c.y, r, spans, v.bbox):
            rejected.extend((handle, r) for handle, _ in items)
            continue
        for handle, _ in items:
            out.append((handle, Point3(c.x, c.y, 0.0), r))
    for hs, c, r in _polygon_circles(d, idx, v):
        if not _center_in_view(c, v.bbox):
            continue
        out.append((hs[0], Point3(c.x, c.y, 0.0), r))
    return out, rejected


def _circles_of(d: Drawing, idx: dict[str, Evidence], v: View
                ) -> list[tuple[EvidenceRef, Point3, float]]:
    """视图里的圆边（不含轮廓弧）→ (handle, 图纸圆心, 半径)。

    只要圆边各调用方用这个；要一并拿"被拦下的轮廓弧"（记账用）走
    ``_circle_edges_of``，两者同源。
    """
    return _circle_edges_of(d, idx, v)[0]


@dataclass(frozen=True)
class _Pair:
    """两条平行轮廓线构成的一对（圆柱在某视图里的侧面轮廓）。"""

    h1: EvidenceRef
    h2: EvidenceRef
    sep: float          # 两线间距 = 直径
    perp_mid: float     # 间距中点（图纸坐标，沿"垂直于线"的方向）
    length: float       # 两线长度的较小者 = 圆柱轴向长度
    visible: bool
    #: 较短那条线**沿线方向**的端点区间（图纸坐标）—— 换算到模型系就是
    #: 这根圆柱的轴向跨度。只有长度是不够的：`axial_at` 需要的是"从哪儿到
    #: 哪儿"，缺了它发射器只能按 0 起（YZYX 的 4×Ø10 深25 在 z120..145，
    #: 按 0 起会横切法兰）。默认 (0,0) = 没读到（老调用方不受影响）。
    span: tuple[float, float] = (0.0, 0.0)
    #: 这条逻辑线由图纸上的多段共线碎线拼成时（``_merge_collinear``），
    #: h1/h2 只是各族的**代表**（最长段），这里补上其余段的 handle 作证据。
    extra: tuple[str, ...] = ()


#: 共线判定：法向坐标差 ≤ 此值（mm）的两段直线算同一条轮廓线。
#: 图纸量化 ~0.01mm，取两倍；再大就会把两条相邻的真棱并成一条。
_COLLINEAR_TOL = 0.02
#: 并线的沿线间隙上限（mm）——与并集量尺同口径（见 ``_MERGE_GAP``）。
_COLLINEAR_GAP = 0.1
#: 隐藏线（虚线）的并线间隙上限：虚线本来就是「线段—空隙—线段」画出来的，
#: 实测 GB 例图 DR-02 的虚线节距 = 2.45 线 + 1.06 空。若按 0.1 的实线间隙去并，
#: 一对虚线轮廓的"长度"只是其中一截短划（2.45）⇒ 孔深读成 2.45（真值 6 / 14）。
#: 只对隐藏线放宽到 1.2（可见轮廓线仍按 0.1 —— 可见线断开是两条真棱）。
#: 实测间隙：DR-02 的虚线 1.06、DR-01 的 1.34 ⇒ 取 1.5 覆盖两种画法。
_COLLINEAR_HIDDEN_GAP = 1.5


def _merge_collinear(items: list[tuple[EvidenceRef, float, float, bool,
                                       tuple[float, float]]]
                     ) -> list[tuple[EvidenceRef, float, float, bool,
                                    tuple[float, float], tuple[str, ...]]]:
    """把同角色、共线、首尾相接的直线段并成"逻辑线"。

    为什么必须并：PDF 矢量化的图纸常把**一条轮廓线拆成多段**（IMU：键槽的
    隐藏轮廓在 y=112.5 断开、Ø3.3 孔的轮廓在 y=102.5 断开——两段几何上完全
    连续）。逐段配对挑"最长的一对"只会挑到其中一段，``_Pair.span`` 记的
    轴向跨度就被截短（IMU r4 槽读成 104..112.5、实际 104..121；r1.65 孔读成
    深 1.5、实际 3）。并线后长度与跨度都按整条逻辑线算。

    只并**同角色**（可见/隐藏不混——重合的实/虚两条线是不同证据）、法向
    坐标差 ≤ ``_COLLINEAR_TOL``、沿线间隙 ≤ ``_COLLINEAR_GAP`` 的段；
    间隙更大的是两条真棱，不许连。返回项的末位是全部被并入的 handle
    （配对时一并记进证据）。
    """
    if not items:
        return []
    out: list[tuple[EvidenceRef, float, float, bool, tuple[float, float],
                    tuple[str, ...]]] = []
    # 先按角色分、再按法向坐标聚类：不许用网格 round——坐标恰好压在
    # 网格边界两侧的两段会被拆进不同桶（与 MATCH_TOL 分桶同一类坑）。
    by_role: dict[bool, list] = {}
    for it in items:
        by_role.setdefault(it[3], []).append(it)
    for vis, grp in by_role.items():
        grp.sort(key=lambda t: t[1])
        i = 0
        while i < len(grp):
            j = i + 1
            while j < len(grp) and grp[j][1] - grp[i][1] <= _COLLINEAR_TOL:
                j += 1
            # 这一族共线（法向差 ≤ tol）：按沿线区间并段
            fam = sorted(grp[i:j], key=lambda t: t[4][0])
            cur = [fam[0]]
            hi = fam[0][4][1]
            gap = _COLLINEAR_GAP if vis else _COLLINEAR_HIDDEN_GAP
            for nxt in fam[1:]:
                if nxt[4][0] <= hi + gap:
                    cur.append(nxt)
                    hi = max(hi, nxt[4][1])
                else:
                    out.append(_logical_line(cur))
                    cur, hi = [nxt], nxt[4][1]
            out.append(_logical_line(cur))
            i = j
    return out


def _logical_line(parts: list) -> tuple[EvidenceRef, float, float, bool,
                                        tuple[float, float], tuple[str, ...]]:
    """一族共线段 →（代表 handle=最长段, 法向坐标均值, 长度, 角色, 区间,
    全部 handle）。"""
    rep = max(parts, key=lambda t: t[2])
    lo = min(t[4][0] for t in parts)
    hi = max(t[4][1] for t in parts)
    perp = sum(t[1] for t in parts) / len(parts)
    return (rep[0], perp, hi - lo, parts[0][3], (lo, hi),
            tuple(t[0] for t in parts))


def _parallel_line_pairs(idx: dict[str, Evidence], v: View, along: str,
                         want_sep: float) -> list[_Pair]:
    """找视图里**指定朝向、指定间距**的平行线对 —— 圆柱的侧面轮廓。

    ``along``：线条在图纸里的朝向，"h" 水平 / "v" 竖直。
    调用方由"圆柱轴对应视图的哪一轴"推出（见 cylinders_from_circles）。

    实现要点：**不做两两配对**。2711+3821 条边的图纸上 O(n²) 是分钟级
    （实测卡死），改为按垂直坐标分桶，只查 ±want_sep 那几个桶 —— O(n)。
    进桶前先过 ``_merge_collinear``：一条轮廓线被图纸拆成多段时按整条算。
    """
    horizontal = along == "h"
    raw: list[tuple[EvidenceRef, float, float, bool, tuple[float, float]]] = []
    for h in v.evidence:
        e = idx.get(h)
        if e is None or e.kind != Kind.EDGE or not isinstance(e.geom, Line2):
            continue
        # **只有可见/隐藏轮廓能当侧面轮廓**：剖面图的剖面线边界与可见轮廓
        # 完全重合，若混进来，"实线还是虚线"就变成了"先碰上哪条重合实体"
        # 的运气。实测 bracket 的 C—C 剖视图：r20（真值是环状挂耳的外径，
        # 与 r25.5 结构相同）因先碰上 hatch 角色 → solid=False 读成孔，
        # 而 r25.5 碰上实线 → 凸台——同一图纸同一结构两种答案。
        if e.role.value not in (Role.VISIBLE, Role.HIDDEN):
            continue
        g = e.geom
        dx, dy = abs(g.end.x - g.start.x), abs(g.end.y - g.start.y)
        major, minor = (dx, dy) if horizontal else (dy, dx)
        if major <= 1e-9 or minor > 1e-6 * major:
            continue                      # 斜线 / 短线不算轮廓
        perp = (g.start.y + g.end.y) / 2.0 if horizontal \
            else (g.start.x + g.end.x) / 2.0
        line_len = major
        if line_len <= 1e-9:
            continue
        # 沿线方向的端点区间（图纸坐标）—— 圆柱的轴向跨度（见 _Pair.span）
        a0, a1 = ((g.start.x, g.end.x) if horizontal
                  else (g.start.y, g.end.y))
        along_span = (min(a0, a1), max(a0, a1))
        raw.append((h, perp, line_len, e.role.value == Role.VISIBLE,
                    along_span))

    bucketed: dict[int, list[tuple[EvidenceRef, float, float, bool,
                                   tuple[float, float], tuple[str, ...]]]] = {}
    for it in _merge_collinear(raw):
        bucketed.setdefault(round(it[1] / MATCH_TOL), []).append(it)

    out: list[_Pair] = []
    span = round(want_sep / MATCH_TOL)
    for b, items in bucketed.items():
        for h1, p1, len1, vis1, sp1, hs1 in items:
            for nb in range(b + span - 1, b + span + 2):
                for h2, p2, len2, vis2, sp2, hs2 in bucketed.get(nb, []):
                    if h1 == h2 or vis1 != vis2:
                        continue
                    if nb == b and h1 > h2:
                        # 同桶（间距 < 容差）时对称访问会给出两次，按名字去一次。
                        # ⚠️ 曾对所有桶都做 `h1 > h2`——那是按 **handle 字符串**
                        # 去重：handle 序与位置序不一致的合法对会被整对丢弃
                        # （实测 bracket：x=2.00 与 x=42.03 的可见轮廓对
                        # "1955"/"1918" 因 1955>1918 被误判重复，r20 只剩
                        # 剖面线的重合对可配对）。向上搜索每个对只访问一次，
                        # 无需去重；只有同桶对称才要。
                        continue
                    sep = abs(p2 - p1)
                    if abs(sep - want_sep) > MATCH_TOL:
                        continue
                    # 跨度取**较短那条线**的区间（与 length 同一条线：
                    # 长度是 min(len1,len2)，跨度也必须是它的，否则"长 12"
                    # 和"从 z=0 到 z=145"这对矛盾数据会一起流下去）
                    out.append(_Pair(h1, h2, sep, (p1 + p2) / 2.0,
                                     min(len1, len2), vis1,
                                     sp1 if len1 <= len2 else sp2,
                                     extra=tuple(dict.fromkeys(hs1 + hs2))))
    return out


_MERGE_GAP = 0.1     # 并集量尺的合并间隙：影子碎段间 ≤0.1mm 的缝算连续


def _merge_total(spans: list[tuple[float, float]]) -> float:
    """一维区间的并集总长 —— 影子碎段的公平计长。

    出图侧的可见优先去重会把被吃掉的隐藏线打成 0.37mm 步的碎段群，
    逐段配对永远挑不出"最长的一条"；并集量尺把它们合起来跟可见轮廓
    比（间隙 ≤ ``_MERGE_GAP`` 视为连续，跨越更大缺口才断开）。
    """
    total = 0.0
    cur_lo = cur_hi = None
    for lo, hi in sorted(spans):
        if cur_hi is not None and lo <= cur_hi + _MERGE_GAP:
            cur_hi = max(cur_hi, hi)
        else:
            if cur_hi is not None:
                total += cur_hi - cur_lo
            cur_lo, cur_hi = lo, hi
    if cur_hi is not None:
        total += cur_hi - cur_lo
    return total


def _band_totals(idx: dict[str, Evidence], v: View, along: str,
                 perp_mid: float, r: float) -> tuple[float, float, float, float]:
    """圆柱**两壁母线带**内的实/虚轮廓并集总长（**分壁**统计）。

    母线带 = ``perp_mid ± r ± MATCH_TOL`` 两条窄带 —— 圆柱的轮廓线就该
    在这里。返回 ``(lo_vis, lo_hid, hi_vis, hi_hid)``：每条带内可见段、
    隐藏段各自做并集合并（``_merge_total``，沿线方向）。

    用途："HLR 重合消影/混合壁"检测。半圆柱面与被消影的孔壁在图上都是
    **一壁实线、另一壁虚线**；同一条带内实虚混杂的则是异源结构（实测
    r25.5 塔柱带内有基体侧缘圆角轮廓重叠，跨壁合计量尺 44 vs 44 误报，
    分壁才分得开）。逐段配对看不到被可见优先去重打碎的隐藏影子
    （0.37mm 步碎段群），并集量尺能把两侧拉平。
    """
    horizontal = along == "h"
    bands: dict[str, list[tuple[float, float]]] = {
        "lo_vis": [], "lo_hid": [], "hi_vis": [], "hi_hid": []}
    for h in v.evidence:
        e = idx.get(h)
        if e is None or e.kind != Kind.EDGE or not isinstance(e.geom, Line2):
            continue
        if e.role.value not in (Role.VISIBLE, Role.HIDDEN):
            continue
        g = e.geom
        dx, dy = abs(g.end.x - g.start.x), abs(g.end.y - g.start.y)
        major, minor = (dx, dy) if horizontal else (dy, dx)
        if major <= 1e-9 or minor > 1e-6 * major:
            continue                      # 斜线 / 短线不算轮廓
        perp = (g.start.y + g.end.y) / 2.0 if horizontal \
            else (g.start.x + g.end.x) / 2.0
        if abs(abs(perp - perp_mid) - r) > MATCH_TOL:
            continue
        key = ("lo" if perp < perp_mid else "hi") \
            + ("_vis" if e.role.value == Role.VISIBLE else "_hid")
        bands[key].append(
            (min(g.start.x, g.end.x), max(g.start.x, g.end.x))
            if horizontal
            else (min(g.start.y, g.end.y), max(g.start.y, g.end.y)))
    return (_merge_total(bands["lo_vis"]), _merge_total(bands["lo_hid"]),
            _merge_total(bands["hi_vis"]), _merge_total(bands["hi_hid"]))


def cylinders_from_circles(d: Drawing, frames: dict[str, ViewFrame],
                           qs: QuestionList
                           ) -> tuple[list[Correspondence], list[ProfileArc]]:
    """圆 ⇒ 圆柱轴；再拿正交视图里的轮廓对补上长度与"孔还是凸台"。

    返回 (圆柱对应, 被判为轮廓弧的弧) —— 后者没有 3D 解释，只记账。

    **同心圆不合并**：同一个圆心上的多个圆是**多条圆边**，可能读成
    沉孔/倒角/台阶（同一根轴上的两个直径），也可能读成"盘 + 中心孔"、
    "凸台 + 通孔"—— 它们是两种特征布局，图纸本身分不出来（§3 原则二：
    歧义不提前消解）。这里每个半径各报一条，把"这是哪种"留给求解层与
    待确认项。曾经的做法是只取最大半径（文档里写"外径取最大、内径取最小"
    但代码只做了前半句），后果实测：flange_d80 的 Ø40 中心孔**整个消失**，
    体积从 85,652 涨到 115,811（+35%）。
    """
    out: list[Correspondence] = []
    prof: list[ProfileArc] = []
    idx = _index(d)
    for v in d.views:
        if v.bbox is None:
            continue
        if v.id not in frames:
            # 剖面视图但投影轴/位置未定（MISSING_SECTION_POS 未解）⇒ 里面的圆边没有
            # 3D 轴解释，不能建圆柱；但**要记账**，不静默丢（20180425 的 V2/V3）。
            if v.resolved_type == ViewType.SECTION:
                e2, p2 = _circle_edges_of(d, idx, v)
                if e2 or p2:
                    qs.add(Question(
                        OpenQuestion.UNKNOWN_PROJECTION,
                        f"{v.id} 是剖面视图但投影轴/位置未定（剖切标记没解出来），"
                        f"其中 {len(e2) + len(p2)} 条圆/弧没有 3D 轴解释，"
                        "不建圆柱特征 —— 此处记账，不当没看见",
                        view=v.id,
                        evidence=(tuple(h for h, _, _ in e2)
                                  + tuple(h for h, _ in p2))))
            continue
        f = frames[v.id]
        edges, profile = _circle_edges_of(d, idx, v)
        if profile:
            rs = "、".join(f"r{r:g}" for r in sorted({r for _, r in profile}))
            qs.add(Question(
                OpenQuestion.UNRECOGNIZED_PROFILE,
                f"{v.id} 有 {len(profile)} 条弧（{rs}）未画到的部分过半落在"
                "本视图轮廓之外 —— 判为**轮廓弧**（半圆拱/型面外缘，如剖分面上的"
                "半圆孔、罩壳的拱顶），不按整圆柱读（视图轮廓之外不可能有材料，"
                "被遮挡的圆不会遮到外面）。这类轮廓还没有识别规则，"
                "对应形状尚未读出",
                view=v.id, evidence=tuple(h for h, _ in profile)))
        dirs = {"x": Vector3(1, 0, 0), "y": Vector3(0, 1, 0),
                "z": Vector3(0, 0, 1)}
        for handle, r in profile:
            c3 = f.to_model(idx[handle].geom.center.x,   # type: ignore[union-attr]
                            idx[handle].geom.center.y)   # type: ignore[union-attr]
            prof.append(ProfileArc(
                v.id, Axis3(c3, dirs[f.p_axis],
                            Claim(r, f"profile_arc:{v.id}", Tier.PROJECTION,
                                  evidence=(handle,))),
                (handle,)))
        merged: dict[tuple[int, int], list[tuple[EvidenceRef, Point3, float]]] = {}
        for handle, center, r in edges:
            key = (round(center.x / MATCH_TOL), round(center.y / MATCH_TOL))
            merged.setdefault(key, []).append((handle, center, r))
        for group in merged.values():
            group.sort(key=lambda it: -it[2])          # 半径降序
            # 同半径的多条圆边 = 同一条圆边被重复画了（重合图元）⇒ 并成一条；
            # **半径不同**的才是"多条同心圆边"，各报一条（见 docstring）
            uniq: list[list[tuple[EvidenceRef, Point2, float]]] = []
            for item in group:
                if uniq and abs(uniq[-1][-1][2] - item[2]) <= DUP_TOL:
                    uniq[-1].append(item)
                else:
                    uniq.append([item])
            refs0 = [(v.id, h) for h, _, _ in group]
            ev = tuple(h for h, _, _ in group)
            if len(uniq) > 1:
                qs.add(Question(
                    OpenQuestion.AMBIGUOUS_FEATURE,
                    f"{v.id} 同一圆心上有 {len(uniq)} 条同心圆边（"
                    + " / ".join(f"r{g[0][2]:g}" for g in uniq)
                    + "）—— 是沉孔/倒角/台阶（一根轴上两个直径），"
                    "还是同一面上的两个独立圆边（如盘+中心孔）？"
                    "每条圆边各建一个特征，交由约束裁剪",
                    view=v.id, evidence=ev,
                    candidates=("step", "counterbore", "independent"),
                ))
            origin = f.to_model(group[0][1].x, group[0][1].y)
            for same in uniq:
                out.append(_circle_to_cylinder(
                    d, idx, v, f, frames, qs, tuple(h for h, _, _ in same),
                    same[0][2], origin, dirs[f.p_axis], refs0))
    return out, prof


def _circle_to_cylinder(d: Drawing, idx, v: View, f: ViewFrame, frames: dict,
                        qs: QuestionList, handles: tuple, r: float,
                        origin: Point3, axis_dir: Vector3,
                        refs0: list[tuple[str, EvidenceRef]]
                        ) -> Correspondence:
    """一条圆边 ⇒ 一个圆柱的对应（长度与"孔/凸台"靠正交视图的轮廓对补）。

    ``handles`` 是这条圆边的全部图元（重合图元会有多条），``refs0`` 是同一
    圆心上的**全部**圆边 —— 它们共同证明"这根轴在这里"。

    圆柱轴向 = ``f.p_axis``。在别的视图 ``w`` 里，它要么画在 ``w`` 的横向、
    要么画在 ``w`` 的纵向 —— 两种情况下的"垂直方向"分别映射到 ``w.v_axis`` /
    ``w.u_axis``，**必须过 frame 换算**才能和模型坐标比（直接拿图纸坐标比
    模型坐标是错的，这里错过一次）。
    """
    handle = handles[0]
    marker = f"circle:{v.id}"
    radius_claim = Claim(r, marker, Tier.PROJECTION, evidence=handles)
    hint = CylinderHint(Axis3(origin, axis_dir, radius_claim), r,
                        radius_method=marker,
                        evidence=tuple(h for _, h in refs0))
    refs: list[tuple[str, EvidenceRef]] = list(refs0)
    best: tuple[_Pair, str, float] | None = None
    best_vis: _Pair | None = None
    best_hid: _Pair | None = None
    #: 每个正交视图里匹配半径的**最长**轮廓对（含 along）——最佳对只说明
    #: 长度/轴向，混合壁检查必须逐视图看：一个视图的成对长度短于另一视图
    #: 时不影响它自己壁带里的实/虚构成（bracket r25.5：V1 左壁只画了
    #: 上段 25mm，V2 两壁都是 44mm 整段 ⇒ 全局最佳对换到 V2 后，V1 壁带
    #: 里"基体圆角轮廓与孔壁虚线重叠"的真实歧义就被跳过了）。
    per_view: list[tuple[_Pair, View, str]] = []
    #: 全部匹配轮廓对的 (模型区间, 可见) —— 见 ``CylinderHint.spans``
    span_pairs: list[tuple[tuple[float, float], bool]] = []
    for w in d.views:
        if w.id == v.id or w.id not in frames or w.bbox is None:
            continue
        wf = frames[w.id]
        if wf.p_axis == f.p_axis:
            continue                # 同向视图给不出正交信息
        if wf.u_axis == f.p_axis:
            along, perp_axis = "h", wf.v_axis
        elif wf.v_axis == f.p_axis:
            along, perp_axis = "v", wf.u_axis
        else:
            continue
        want = {"x": origin.x, "y": origin.y, "z": origin.z}[perp_axis]
        vbest: _Pair | None = None
        for pr in _parallel_line_pairs(idx, w, along, 2 * r):
            got = (wf.u_to_model(pr.perp_mid) if perp_axis == wf.u_axis
                   else wf.v_to_model(pr.perp_mid))
            # 中心对位容差：除名义 MATCH_TOL(0.6) 外，允许 2%·r 的余量。
            # 实测托架 r19 孔：V1 剖视里 2r 线对在 z=273.5/275.0（孔心 274.25，
            # 偏 0.75；间距 38.5 也带 0.5 的余量）—— 原来 0.75>0.6 判不中 ⇒
            # 「找不到配对轮廓」→ 孔深/通孔未定 + hole/boss GUESS。
            if abs(got - want) > MATCH_TOL + 0.02 * r:
                continue
            if pr.span[1] > pr.span[0]:
                conv_w = wf.u_to_model if along == "h" else wf.v_to_model
                s0, s1 = conv_w(pr.span[0]), conv_w(pr.span[1])
                span_pairs.append(((min(s0, s1), max(s0, s1)), pr.visible))
            # 等长时别让浮点噪声（10.0 vs 10.000000000000002）决定「哪个视图的
            # 跨度算数」—— 实测法兰盘：V2（bottom，镜像未裁决）的 r9 线对把
            # 3 个螺栓孔的 span 顶成镜像侧 269.9..279.9（应 259.9..269.9）。
            # 等长（±1e-6）保 first-seen（views 顺序）；长度显著相差才替换。
            if best is None or pr.length > best[0].length + 1e-6:
                best = (pr, w, got)
            if vbest is None or pr.length > vbest.length + 1e-6:
                vbest = pr
            if pr.visible:
                if best_vis is None or pr.length > best_vis.length:
                    best_vis = pr
            elif best_hid is None or pr.length > best_hid.length:
                best_hid = pr
        if vbest is not None:
            per_view.append((vbest, w, along))
    if best is not None:
        pr, w, _ = best
        wid = w.id
        refs += [(wid, pr.h1), (wid, pr.h2)]
        refs += [(wid, x) for x in pr.extra
                 if x not in (pr.h1, pr.h2)]
        solid: bool | None = pr.visible
        # 轴向跨度：轮廓对的沿线区间经**该视图自己的 frame** 换算到模型系。
        # ⚠️ 不能复用循环里的 `along`——best 是历遍所有 w 后的最优，along 却
        # 停留在最后一个被扫到的视图上（换视图就会把 x 区间读成 y 区间）。
        wfr = frames[wid]
        along_w = "h" if wfr.u_axis == f.p_axis else "v"
        conv = wfr.u_to_model if along_w == "h" else wfr.v_to_model
        span: tuple[float, float] | None = None
        if pr.span[1] > pr.span[0]:
            a0m, a1m = conv(pr.span[0]), conv(pr.span[1])
            span = (min(a0m, a1m), max(a0m, a1m))
        # 实/虚轮廓冲突：同一条圆柱轮廓在图上既有实线对又有虚线对、两者
        # 量级又可比时，"实线=凸台、虚线=孔"这条判据在这张图上失效 ——
        # 实线对很可能是**另一条棱**恰在该位置的重合投影（实测 bracket：
        # r6/r15.7 的实线对在真值 HLR 里确有一条真实可见边与之重合，是
        # 图纸本身的真歧义，不是出图伪影）。此时不许替用户拍板（§3 原则
        # 二），留 solid=None 由识别层记 GUESS、交求解层/后置消解。
        # 判据取"短的 ≥ 长的一半"：实测冲突样本都落在 0.5 附近（11/22、
        # 10.25/20.5、14/28、5/10、5.05/10.10），而真正的单侧证据比值
        # 都远小于 0.5（bracket r20 为 4.54/19、PF60K r30 为 9.87/56.5）。
        # ⚠️ 上面这类"同一条轮廓线实/虚并存"抓不到的另一类：虚线对被
        # **可见优先去重**吃掉的样本（bracket r12：可见对 3.00 长，实为
        # 薄壁缘的棱，孔壁虚线与之重合后没进图）—— 逐段配对的长度判据
        # 永远赢不了，由下方的并集量尺（HLR 重合消影/混合壁通道）补。
        if (best_vis is not None and best_hid is not None
                and min(best_vis.length, best_hid.length)
                >= 0.5 * max(best_vis.length, best_hid.length)):
            solid = None
            qs.add(Question(
                OpenQuestion.AMBIGUOUS_FEATURE,
                f"{v.id} 的 r{r:g} 圆在正交视图里既有实线轮廓对（最长 "
                f"{best_vis.length:.2f}）又有虚线轮廓对（最长 "
                f"{best_hid.length:.2f}），量级可比 —— 实线对可能是另一条"
                "棱的重合投影，孔/凸台未定",
                view=v.id,
                evidence=(handle, best_vis.h1, best_vis.h2,
                          best_hid.h1, best_hid.h2),
                candidates=("hole", "boss"),
            ))
        elif solid is not None:
            # HLR 重合消影 / 混合壁（分壁并集量尺）：逐段配对只看得见
            # "最长的一对"，被出图侧可见优先去重打碎的隐藏影子（0.37mm
            # 步、共 12mm 的碎段群）永远赢不过 3mm 的可见对 —— 把两壁
            # 母线带内的实/虚段各自并集起来，**同一壁带内实虚并存、量级
            # 相当**就报疑。这类图面有多种读法：半圆柱面（bracket r12
            # 叉尖端壁：lo 壁实 12 / 虚 12、hi 壁纯实）、孔壁虚线被异源
            # 可见棱重合吃掉（消影）、或同带异源结构重叠（r25.5 塔柱带
            # 内基体圆角轮廓 44 vs 44）—— 都是图面真实歧义，逐段配对
            # 判不出。实线轮廓仍是直接证据（solid 不动），这里只**报疑**
            # （§3 原则二），交 _resolve_questions 按分区/特征剪影裁决；
            # 纯 boss 两壁全实、纯孔两壁全虚都不报。
            reported = False
            for pw, pv, palong in per_view:
                lo_v, lo_h, hi_v, hi_h = _band_totals(idx, pv, palong,
                                                      pw.perp_mid, r)
                for wv, wh, wl in ((lo_v, lo_h, "下"), (hi_v, hi_h, "上")):
                    if (wv >= 0.5 and wh >= 0.5
                            and min(wv, wh) >= 0.5 * max(wv, wh)):
                        qs.add(Question(
                            OpenQuestion.AMBIGUOUS_FEATURE,
                            f"{v.id} 的 r{r:g} 圆在正交视图里{wl}壁母线带内"
                            f"实/虚轮廓并存且量级相当（实 {wv:.2f} vs 虚 "
                            f"{wh:.2f}）—— 可能是半圆柱面，也可能是孔壁虚线"
                            "被可见优先去重消影、只剩异源可见棱；暂按实线轮廓"
                            "读，存疑待裁决",
                            view=v.id,
                            evidence=(handle, pw.h1, pw.h2),
                            candidates=("hole", "boss"),
                        ))
                        reported = True
                        break      # 一壁报一条就够了
                if reported:
                    break          # 一根圆柱报一条就够了（跨视图不重复）
        # 全部轮廓对区间：按已裁决的 solid 筛（孔只看虚线对、凸台只看实线对；
        # solid 未定时全收），0.05mm 内视为同一段（同一壁的重复/合并残片）。
        use = [sp for sp, vis in span_pairs if solid is None or vis == solid]
        spans: list[tuple[float, float]] = []
        for lo, hi in sorted(use):
            if spans and lo - spans[-1][1] <= 0.05:
                spans[-1] = (spans[-1][0], max(spans[-1][1], hi))
            else:
                spans.append((lo, hi))
        hint = CylinderHint(hint.axis, r, length=pr.length, solid=solid,
                            radius_method=marker, profile_method=f"outline:{wid}",
                            evidence=tuple(h for _, h in refs), span=span,
                            spans=tuple(spans))
        return Correspondence(
            CorrKind.FEATURE, tuple(refs),
            Claim(hint, f"corr:circle+outline({v.id}+{wid})", Tier.PROJECTION,
                  evidence=tuple(h for _, h in refs)),
            note=f"r{r:g} 圆柱，长 {pr.length:.2f}"
                 + (f"，轴向 {span[0]:.2f}..{span[1]:.2f}" if span else "")
                 + "，"
                 + ("孔/凸台未定（实/虚轮廓证据相当）" if solid is None
                    else ("凸台（轮廓实线）" if solid else "孔（轮廓虚线）")),
        )
    qs.add(Question(
        OpenQuestion.AMBIGUOUS_FEATURE,
        f"{v.id} 的 r{r:g} 圆在正交视图里找不到间距 2r 的轮廓对 —— "
        "无法确定它是孔还是凸台、也不知道轴向长度",
        view=v.id, evidence=(handle,),
        candidates=("hole", "boss"),
    ))
    return Correspondence(
        CorrKind.FEATURE, tuple(refs),
        Claim(hint, f"corr:circle({v.id})", Tier.PROJECTION,
              evidence=(handle,)),
        note=f"r{r:g} 圆柱，轴沿 {f.p_axis.upper()}；"
             "正交视图里没找到匹配的轮廓对（长度与孔/凸台未定）",
    )


# ---- 5) 特征点 ⇒ 3D 点（有界版） ----

def _key_points(idx: dict[str, Evidence], v: View
                ) -> list[tuple[EvidenceRef, Point2, str]]:
    """视图里**有辨识度**的点：圆心/弧心（去重）。

    **刻意不收包围盒极值点**：一个视图的每条边上都有落在极值上的端点，
    两视图配对时它们会两两组合出成百上千条"交点"（实测 400 条上限瞬间打满，
    全是 (2.0, y, 2.0) 这样的垃圾）。圆心不一样 —— 它是**形状特征**的位置，
    两个视图里的圆心若投影交会，那是同一个孔的锚点。
    端点配对要靠拓扑（同一个环上的顶点）而不是坐标巧合，留给求解器。
    """
    out: list[tuple[EvidenceRef, Point2, str]] = []
    seen: set[tuple[int, int]] = set()
    for h in v.evidence:
        e = idx.get(h)
        if e is None or e.kind != Kind.EDGE:
            continue
        g = e.geom
        if not isinstance(g, (Circle2, Arc2)):
            continue
        key = (round(g.center.x / MATCH_TOL), round(g.center.y / MATCH_TOL))
        if key in seen:
            continue                  # 同心圆（沉孔/倒角）只取一次
        seen.add(key)
        out.append((e.handle, g.center, "center"))
    return out


def points_from_vertices(d: Drawing, frames: dict[str, ViewFrame],
                         qs: QuestionList, cap: int = 400
                         ) -> list[Correspondence]:
    """端点/圆心 ⇒ 3D 点（**投影射线求交**）。

    有界版本：只收"有辨识度的点"（见 ``_key_points``），且只在
    **轴互补**的两个视图之间配对（主 (x,z) × 俯 (x,y) ⇒ 补出 y）。
    全量两两配对是阶段 3 求解器的活。

    产出用于：给识别器一个确定的 3D 定位锚（"这个凸台的顶面圆心在
    (121.89, 0, 44)"），也是 `verify/predict` 反查的落点。
    """
    out: list[Correspondence] = []
    idx = _index(d)
    by_id = {v.id: v for v in d.views}
    ids = [v.id for v in d.views if v.id in frames and v.bbox is not None]

    def val(f: ViewFrame, p: Point2, axis: str) -> float | None:
        """点在某个模型轴上的取值（该轴不在本视图可见范围内则为 None）。"""
        if axis == f.u_axis:
            return f.u_to_model(p.x)
        if axis == f.v_axis:
            return f.v_to_model(p.y)
        return None

    for i, va in enumerate(ids):
        if len(out) >= cap:
            break
        pts_a = _key_points(idx, by_id[va])
        if not pts_a:
            continue
        fa = frames[va]
        for vb in ids[i + 1:]:
            fb = frames[vb]
            if fb.p_axis == fa.p_axis:
                continue            # 投影方向相同 ⇒ 两视图给同样的两维，交不出第三维
            # 两视图共有且都看得见的轴（3 轴里排除两个投影方向后剩下的那个）
            shared = next(a for a in _ALL_AXES
                          if a not in (fa.p_axis, fb.p_axis))
            # 桶键用**共见轴**的取值：只有它相近的点才可能对应
            buckets: dict[int, list[tuple[EvidenceRef, Point2, str]]] = {}
            for h, p, kind in pts_a:
                v = val(fa, p, shared)
                if v is not None:
                    buckets.setdefault(round(v / MATCH_TOL), []).append((h, p, kind))
            for h2, p2, k2 in _key_points(idx, by_id[vb]):
                v_shared = val(fb, p2, shared)
                if v_shared is None:
                    continue
                b0 = round(v_shared / MATCH_TOL)
                for b in (b0 - 1, b0, b0 + 1):
                    for h1, p1, k1 in buckets.get(b, []):
                        if abs(val(fa, p1, shared) - v_shared) > MATCH_TOL:
                            continue
                        # A 补 B 看不见的那一维，B 补 A 看不见的那一维
                        coords: dict[str, float] = {shared: v_shared}
                        for axis, src, pt2 in ((fb.p_axis, fa, p1),
                                               (fa.p_axis, fb, p2)):
                            got = val(src, pt2, axis)
                            if got is None:
                                break
                            coords[axis] = got
                        if len(coords) != 3:
                            continue
                        pt = Point3(coords["x"], coords["y"], coords["z"])
                        out.append(Correspondence(
                            CorrKind.POINT, ((va, h1), (vb, h2)),
                            Claim(pt, f"corr:projection({va}({k1})+{vb}({k2}))",
                                  Tier.PROJECTION, evidence=(h1, h2)),
                            note=f"两视图投影交会 ⇒ 3D 点 "
                                 f"({pt.x:.2f},{pt.y:.2f},{pt.z:.2f})",
                        ))
                        if len(out) >= cap:
                            return out
    return out


# ---- 主入口 ----

def build_correspondence(d: Drawing, qs: QuestionList | None = None,
                         broken: dict[str, tuple[str, ...]] | None = None
                         ) -> CorrespondenceResult:
    """算出图纸里的全部跨视图对应。副作用：无（frames 记在返回值里）。

    ``broken`` 是约定层给出的断裂视图（``{view_id: ("u"/"v", …)}``，
    见 ``conventions.linetype``）—— 断裂视图沿某方向的图面坐标**整条不可用**，
    必须在这里就挡掉，否则后面每一条对应都会静默用错坐标。
    """
    questions = qs if qs is not None else QuestionList()
    frames, questions = solve_frames(d, questions, broken=broken)
    res = CorrespondenceResult(frames=frames, questions=questions)
    if not frames:
        return res

    res.correspondences.extend(axes_from_sections(d, frames, questions))
    res.correspondences.extend(axes_from_centerlines(d, frames, questions))
    cyls, profiles = cylinders_from_circles(d, frames, questions)
    res.correspondences.extend(cyls)
    res.profiles.extend(profiles)
    res.correspondences.extend(points_from_vertices(d, frames, questions))

    if not res.axes():
        questions.add(Question(
            OpenQuestion.MISSING_SECTION_POS,
            "图纸里没有任何可定位的轴线（无中心线、无带半径的剖面标题）—— "
            "特征的三维定位只能靠轮廓投影，误差会显著变大",
        ))
    return res


def describe(res: CorrespondenceResult) -> str:
    """人读的对应关系报告。"""
    lines: list[str] = []
    if res.frames:
        lines.append("视图坐标系（图纸 → 模型，纯平移）")
        for f in res.frames.values():
            lines.append(f"  {f}")
    lines.append("")
    for kind, title in ((CorrKind.AXIS, "轴线/位置对应"),
                        (CorrKind.FEATURE, "圆柱（圆 + 轮廓）"),
                        (CorrKind.POINT, "3D 点（投影交会）")):
        items = res.by_kind(kind)
        lines.append(f"{title}（{len(items)} 条）")
        if not items:
            lines.append("  （无）")
        for c in items[:24]:
            lines.append(f"  {c}")
        if len(items) > 24:
            lines.append(f"  … 另有 {len(items) - 24} 条")
        lines.append("")
    if res.profiles:
        by_view: dict[str, list[str]] = {}
        for p in res.profiles:
            by_view.setdefault(p.view, []).append(
                f"r{p.axis.radius.value:g}@"
                f"({p.axis.origin.x:.1f},{p.axis.origin.y:.1f},"
                f"{p.axis.origin.z:.1f})")
        lines.append(f"轮廓弧（未识别为特征，不进圆柱通道）（{len(res.profiles)} 条）")
        for v, rs in by_view.items():
            lines.append(f"  {v}: {'、'.join(rs)}")
        lines.append("")
    return "\n".join(lines)

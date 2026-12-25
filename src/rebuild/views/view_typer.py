# -*- coding: utf-8 -*-
"""视图定性 —— 每个视图是主/俯/左/剖（ARCHITECTURE §4.2、§6.1）。

## 两条依据，强弱分明

1. **图上明写的标签**（tier=ANNOTATED）—— 最可信，直接采信。
2. **布局对齐关系**（tier=CONVENTION / PRIOR）—— 无标签时才用。

## 无标签时的几何规则（已用带标签的图纸反验）

制图约定：**同一轴向的两个视图会对齐**。于是——

- **X 区间重叠** ⇒ 两视图垂直堆叠 ⇒ 共享图纸横向的那根轴
- **Y 区间重叠** ⇒ 两视图左右并排 ⇒ 共享图纸竖向的那根轴
- **同时有一个"列伙伴"和一个"行伙伴"的视图 = 主视图**；
  它的列伙伴是俯/仰视图，行伙伴是左/右侧视图。

这条规则**与投影制无关**（只用到"对齐"这一公约），故可以在不知道
第一角/第三角的情况下先把主视图定下来。实测：无标签的
``bracket_angker_三视图_v4.dxf`` 与带中文标签的剖面图纸布局一致，
推出的主/俯/左与标签逐个吻合。

## 两处歧义的**同一个根**

- **列伙伴在上还是下**：第一角俯视图在主视图**下**方，第三角在**上**方。
- **行伙伴在左还是右**：第一角左视图在主视图**右**方，第三角右视图在**右**方。

两处都由**投影制**决定，而判错投影制会让整个零件镜像（ARCHITECTURE §4.2）。
所以本模块**只从标题栏明写的画法标志读投影制**，绝不从布局反推 ——
本仓库的出图脚本恰恰是非标准布局（实测：俯视图在主视图**上方**，
左视图又在主视图**右方**，两种画法都解释不了）。判不出就如实保留备选、
报一条 ``UNKNOWN_PROJECTION``：用户回答一次，两处歧义同时消解。

## 俯/仰 与 主/后 是真歧义，不是没做

俯视图与仰视图、主视图与后视图各自只差一次镜像，**同一张图纸无论怎么算
都判不出**（要靠第二张图纸或三维先验）。故取位置推算的值 + 另一个作备选，
让 gate 决定是否降级 —— 而不是静默当俯视图用。
"""
from __future__ import annotations

from ..evidence.model import Drawing, ProjectionMethod, View, ViewType
from ..evidence.text_parser import CutSpec, TextKind, strip_mtext_codes
from ..model.claim import Claim, Tier
from ..model.geom2d import BBox2
from ..model.questions import OpenQuestion, Question, QuestionList

#: 区间重叠容差（mm）—— 视图是精确对齐的，给一点余量防浮点比较
ALIGN_TOL = 0.5

#: 等长判据的容差（三等定律用）——相对 2% 与绝对 0.5mm 取大
EXTENT_TOL_FRAC = 0.02
EXTENT_TOL_ABS = 0.5


def _overlap(a_lo: float, a_hi: float, b_lo: float, b_hi: float) -> bool:
    return min(a_hi, b_hi) - max(a_lo, b_lo) > ALIGN_TOL


def _same_extent(a: float, b: float) -> bool:
    """两段长度是否"等长"（同一根轴上的投影长度必然相等）。"""
    return abs(a - b) <= max(EXTENT_TOL_ABS,
                             EXTENT_TOL_FRAC * max(abs(a), abs(b)))


def _partners(views: list[View]) -> tuple[dict[str, list[View]], dict[str, list[View]]]:
    """算出每个视图的列伙伴/行伙伴。

    列伙伴 = X 区间重叠（垂直堆叠）；行伙伴 = Y 区间重叠（左右并排）。
    """
    cols: dict[str, list[View]] = {v.id: [] for v in views}
    rows: dict[str, list[View]] = {v.id: [] for v in views}
    for i, a in enumerate(views):
        if a.bbox is None:
            continue
        for b in views[i + 1:]:
            if b.bbox is None:
                continue
            if _overlap(a.bbox.xmin, a.bbox.xmax, b.bbox.xmin, b.bbox.xmax):
                cols[a.id].append(b)
                cols[b.id].append(a)
            if _overlap(a.bbox.ymin, a.bbox.ymax, b.bbox.ymin, b.bbox.ymax):
                rows[a.id].append(b)
                rows[b.id].append(a)
    return cols, rows


#: 视图中 HATCH_BOUNDARY 图元数 ≥ 此值 ⇒ 剖视图（图上有剖面材料）
SECTION_HATCH_MIN = 3


def _section_marker_of(d: Drawing, v: View):
    """视图标注里的「X—X」剖视标记（剖视图上方的标题/剖切线端点文字）。"""
    for h in v.annotations:
        t = d.text_by_handle(h)
        if t is not None and t.kind == TextKind.SECTION_MARKER:
            return t
    return None


def _hatched_views(d: Drawing, views: list[View]) -> set[str]:
    """含剖面线边界的视图 id 集合 —— 它们是剖视图。

    剖视图与父视图是**剖切对应**，不遵循三等定律的等长关系（剖切面转 90°
    后展开，宽高本来就不等）。它们仍可作主视图（YZYX 的 A—A 全剖就是），
    故不排除出候选，只在**评分**时跳过等长判定。
    """
    by_handle = {e.handle: e for e in d.evidence}
    out: set[str] = set()
    for v in views:
        # hatch_boundary = HATCH 边界图元；hatch_lines = 按图层约定认出的剖面线
        # （这张 GB 例图的剖面线是逐条 LINE 放在 HATCH 层上，没有 HATCH 实体）。
        n = sum(1 for h in v.evidence
                if h in by_handle and by_handle[h].role.value
                in ("hatch_boundary", "hatch_lines"))
        if n >= SECTION_HATCH_MIN:
            out.add(v.id)
    return out


def _extent_score(v: View, cols: dict[str, list[View]],
                  rows: dict[str, list[View]],
                  sections: set[str] | None = None) -> int:
    """候选主视图的"三等定律"得分：满足的伙伴数 − 违背的伙伴数。

    列伙伴在共享轴（图纸横向）上应等宽（长对正），行伙伴应等高（高平齐）。
    违背的伙伴说明它不是标准三视图的那一对 —— 局部视图/辅助视图只画零件的
    一部分，本来就不与主视图等长，故天然被这条排除。

    ``sections`` 里的剖视伙伴**跳过**等长判定（既不加也不减）：剖视图按
    剖切位置配置，不与父视图等长（实测 20180425 气缸前盖：B—B 剖视宽
    86.67 与主视图 39.69 不等，把主视图候选扣成 0 分、与右视图打平 ⇒
    全部 UNKNOWN）。
    """
    assert v.bbox is not None
    sections = sections or set()
    w = v.bbox.xmax - v.bbox.xmin
    h = v.bbox.ymax - v.bbox.ymin
    score = 0
    for p in cols[v.id]:
        if p.id in sections:
            continue
        assert p.bbox is not None
        score += 1 if _same_extent(w, p.bbox.xmax - p.bbox.xmin) else -1
    for p in rows[v.id]:
        if p.id in sections:
            continue
        assert p.bbox is not None
        score += 1 if _same_extent(h, p.bbox.ymax - p.bbox.ymin) else -1
    return score


def _pick_front_by_extent(cands: list[View], cols: dict[str, list[View]],
                          rows: dict[str, list[View]],
                          sections: set[str] | None = None) -> View | None:
    """多候选时用**三等定律**裁决主视图（长对正/高平齐）。

    为什么需要（2026-10-12，YZYX 齿箱上盖）：判据"恰好一个视图同时有行、列
    伙伴"只对三视图 L 型布局成立。YZYX 是两列多行的 5 视图布局，**五个视图
    全都有行有列伙伴** ⇒ 判据失效 ⇒ 全表 UNKNOWN ⇒ 特征树 0 条。

    补充依据是投影本身的性质（GB 制图"三等定律"）：
      · 长对正：主视图与俯视图**同宽**（都量零件的 X 向）
      · 高平齐：主视图与左视图**同高**（都量零件的 Z 向）
      · 宽相等：俯视图的高 = 左视图的宽（本函数未用，留作后续加严）
    换个说法：**真正的锚点，它的每个对齐伙伴都在共享轴上与它等长**。

    YZYX 实测（尺寸取自检测出的视图包围盒，只含轮廓图元）：
      V1 345×187.5 —— 列伙伴 V3(345×395) 同宽 ✓、行伙伴 V0(395×187.5) 同高 ✓ ⇒ +2
      V0 395×187.5 —— V4(395×187.5) ✓、V1 同高 ✓、V2(224×121) ✗ ⇒ +1
      V3 345×395、V4 395×187.5 ⇒ −1（其伙伴是 V2 局部视图 / 异向视图）
    唯一最大者 V1 ⇒ 主视图 —— 与手工读图一致（A—A 全剖即主视图）。

    最高分不唯一（如正方形零件几个视图全同尺寸）或 ≤0 时返回 None，
    让 ``_type_without_front`` 照旧报疑 —— 不硬猜。
    """
    if len(cands) < 2:
        return None
    scored = sorted(cands,
                    key=lambda v: -_extent_score(v, cols, rows, sections))
    best = _extent_score(scored[0], cols, rows, sections)
    if best <= 0 or _extent_score(scored[1], cols, rows, sections) == best:
        return None
    return scored[0]


def _y_center(b: BBox2) -> float:
    return (b.ymin + b.ymax) / 2.0


def _x_center(b: BBox2) -> float:
    return (b.xmin + b.xmax) / 2.0


def _vert_choice(above: bool, method: ProjectionMethod | None
                 ) -> tuple[ViewType, ViewType]:
    """列伙伴（俯/仰）的取舍 → (采用值, 备选值)。

    标准：第一角俯视图在主视图**下**方，第三角在**上**方。
    投影制未知时默认"俯视图在上"—— 这是**本仓库出图脚本的布局**
    （`bracket_angker_图纸_20260922_剖面图.dxf` 里三个视图都带中文标签，
    实测俯视图就在主视图上方），属于项目先验而非通用约定，故 tier=PRIOR。
    """
    third = method == ProjectionMethod.THIRD_ANGLE
    if above:
        return (ViewType.TOP, ViewType.BOTTOM) if third or method is None \
            else (ViewType.BOTTOM, ViewType.TOP)
    return (ViewType.BOTTOM, ViewType.TOP) if third or method is None \
        else (ViewType.TOP, ViewType.BOTTOM)


def _horiz_choice(right: bool, method: ProjectionMethod | None
                  ) -> tuple[ViewType, ViewType]:
    """行伙伴（左/右）的取舍 → (采用值, 备选值)。

    标准：第一角左视图在主视图**右**方，第三角右视图在**右**方。
    投影制未知时默认"第一角"—— 依据是本仓库带标签的图纸把主视图**右**侧的
    视图标成"左视图"，同样是项目先验，tier=PRIOR。
    """
    third = method == ProjectionMethod.THIRD_ANGLE
    if right:
        return (ViewType.RIGHT, ViewType.LEFT) if third \
            else (ViewType.LEFT, ViewType.RIGHT)
    return (ViewType.LEFT, ViewType.RIGHT) if third \
        else (ViewType.RIGHT, ViewType.LEFT)


# ---- 各条依据 ----

def _claim_from_label(v: View, t) -> Claim[ViewType] | None:
    """标签直接给出的类型。SIDE 只说了"是个侧视图"，左右未定 ⇒ 返回 None。"""
    if not t.view_type or t.view_type == ViewType.SIDE:
        return None
    return Claim(ViewType(t.view_type), "label:view_label",
                 Tier.ANNOTATED, evidence=(t.handle,))


def _side_label_of(d: Drawing, v: View):
    """本视图的标签若只写了"侧视图"，返回它（用来给位置推断补一个更硬的依据）。"""
    if v.label_handle is None:
        return None
    t = d.text_by_handle(v.label_handle)
    if t is not None and t.view_type == ViewType.SIDE:
        return t
    return None


def _direction_label_of(d: Drawing, v: View):
    """本视图的标签若是**向视图标题**（「c 向」），返回它。

    向视图按箭头方向投射、配置位置自由 ⇒ **对齐关系对它不成立**，
    不许按"在主视图下方/右侧"去定它的类型（YZYX 实测：V2「c 向」既与
    V0/V4 同列、又与大拱同列，任何对齐读法都是巧合）。它的类型来自
    图上的箭头标记，那是另一条证据链；在那之前如实报"未定性"即可。
    """
    if v.label_handle is None:
        return None
    t = d.text_by_handle(v.label_handle)
    if t is not None and t.kind == TextKind.DIRECTION_VIEW:
        return t
    return None


# ---- 主入口 ----

def type_views(d: Drawing, qs: QuestionList | None = None) -> QuestionList:
    """给 ``d.views`` 逐个定性，并把欠定项写进返回的 QuestionList。

    副作用：填 ``View.type``；若有投影制标志，也填 ``View.method``。
    """
    questions = qs if qs is not None else QuestionList()

    # ---- 0) 投影制：只认标题栏明写的符号 ----
    method: ProjectionMethod | None = None
    method_ev = ()
    for t in d.texts:
        if t.kind == TextKind.PROJECTION and t.projection:
            method = ProjectionMethod(t.projection)
            method_ev = (t.handle,)
            break
    if method is None:
        questions.add(Question(
            OpenQuestion.UNKNOWN_PROJECTION,
            "图纸未标注第一角/第三角画法 —— 左/右侧视与俯/仰视的取舍只能猜测",
        ))
    else:
        for v in d.views:
            v.method = Claim(method, "title_block:projection",
                             Tier.ANNOTATED, method_ev)

    # ---- 1) 标签与剖面标题（ANNOTATED，最硬） ----
    for v in d.views:
        if v.cut is not None:
            # 剖视图：切平面来自剖面标题文字，属图上明标
            v.type = Claim(ViewType.SECTION, "note:section_title",
                           Tier.ANNOTATED, tuple(v.annotations[:1]))
            continue
        if v.label_handle is None:
            continue
        t = d.text_by_handle(v.label_handle)
        if t is None:
            continue
        claim = _claim_from_label(v, t)
        if claim is not None:
            v.type = claim

    # ---- 2) 布局关系：给还没有定性的视图（含只写了"侧视图"的）定类型 ----
    _type_by_layout(d, questions, method)

    # ---- 3) 兜底：还是没定性的一律报出来，绝不静默当成主视图 ----
    for v in d.views:
        if v.resolved_type is None and v.type.value == ViewType.UNKNOWN:
            dl = _direction_label_of(d, v)
            if dl is not None:
                # 向视图：缺口说清楚是"投射方向没读出来"，不是"这是个谜"。
                # 标题按洗净文本显示（ParsedText.text 存的是原始串，YZYX 实测
                # 带 ``\Fromans,gbcbig|c134;`` 字体码，直接印出来是噪声）
                questions.add(Question(
                    OpenQuestion.UNKNOWN_VIEW,
                    f"{v.id} 是向视图（标题「{strip_mtext_codes(dl.text)}」）："
                    "按图上箭头方向投射、配置位置自由 ⇒ 不属于三视图对齐关系，"
                    "类型与投射方向要另从箭头标记读",
                    view=v.id, evidence=(dl.handle,),
                ))
                continue
            questions.add(Question(
                OpenQuestion.UNKNOWN_VIEW, "视图类型未能判定",
                view=v.id, evidence=tuple(v.evidence[:1]),
                candidates=("front", "top", "left", "right", "section"),
            ))
    return questions


def _type_by_layout(d: Drawing, qs: QuestionList,
                    method: ProjectionMethod | None) -> None:
    """按对齐关系定位：先找主视图，再把未定性的视图相对它定位。

    **必须在全量视图上算对齐关系**（含已由标签定性的），
    否则"已知主视图 + 未定性侧视图"这种最常见的情形会因为
    传入的列表里没有主视图而判不出来。
    """
    views = [v for v in d.views if v.bbox is not None]
    if not views:
        return
    # 向视图（「c 向」）不参与对齐定性 —— 但**留在 views 里**：它的包围盒
    # 与主视图不等长，正是"三等定律"排除非三视图伙伴的依据（YZYX 实测：
    # 拿掉 V2 后 V0 与 V1 的得分打平，主视图就裁不出来了）
    untyped = [v for v in d.views if v.resolved_type is None
               and _direction_label_of(d, v) is None]
    if not untyped:
        return

    cols, rows = _partners(views)
    sections = _hatched_views(d, views)

    # 主视图：优先用已定性的；否则用"同时有列伙伴和行伙伴"者
    front = next((v for v in views if v.resolved_type == ViewType.FRONT), None)
    if front is None:
        # 全图恰好一个非剖视视图、且剖视视图与它同行/同列 ⇒ 它是主视图。
        # 剖视是**派生视图**，不能反过来当锚：实测 20180425 气缸前盖——
        # A—A 剖视（33×115、64 条剖面线边界）与圆盘主视图（155×115）同高，
        # 不带这条时剖视靠"与非剖视视图高平齐"在主视图竞争里拿 +1 胜出，
        # 主视图被降成左视图；随后剖切面上的**可见腔壁**又被当成凸台轮廓
        # （可见线 ⇒ solid=True ⇒ BOSS），φ115 内腔被填成实心。
        # 判据只认投影证据（剖面材料边界），不认「X—X」标题——标题可能
        # 只绑到剖切线端点的俯视图上（bracket 剖面图实测 V0=top 带 A—A）。
        plain = [v for v in untyped if v.id not in sections
                 and _section_marker_of(d, v) is None]
        if len(plain) == 1:
            pv = plain[0]
            # 若另有「既有列伙伴又有行伙伴」的视图（典型：带剖面线的全剖主视图），
            # 而这张唯一的非剖视视图只占一边（如托架：V2 只与 V0 长对正、没有
            # 行伙伴）→ 不能凭“唯一非剖视”把它当主视图。让下面的 both_partners
            # 分支按布局证据选（成图大赛图：V0=全剖主视图 / V1=右视图 / V2=俯视图）。
            both = [v for v in untyped if cols[v.id] and rows[v.id]]
            if any(pv in cols[s.id] or pv in rows[s.id]
                   for s in views if s.id in sections) and (pv in both or not both):
                # 唯一的非剖视视图若远小于最大的剖视图（「壳体」：V3 19×14 vs
                # V0 72×57 的 SECTION）⇒ 它多半不是主视图（像局部小图），
                # 改取面积最大的剖视图当主视图（全剖主视图）。
                _pa = (pv.bbox.width * pv.bbox.height) if pv.bbox is not None else 0.0
                _secs = [s for s in views if s.id in sections and s.bbox is not None]
                _ms = max((s.bbox.width * s.bbox.height for s in _secs), default=0.0)
                if _ms > 0 and _pa < 0.15 * _ms:
                    _f = max(_secs, key=lambda s: s.bbox.width * s.bbox.height)
                    front = _f
                    front.type = Claim(ViewType.FRONT,
                                       "layout:largest_section_as_front",
                                       Tier.PRIOR,
                                       evidence=tuple(front.evidence[:1]))
                else:
                    front = pv
                    front.type = Claim(ViewType.FRONT, "layout:sole_plain_view",
                                       Tier.CONVENTION,
                                       evidence=tuple(front.evidence[:1]))
    if front is None:
        cands = [v for v in untyped if cols[v.id] and rows[v.id]]
        if len(cands) == 1:
            front = cands[0]
            front.type = Claim(ViewType.FRONT, "layout:both_partners",
                               Tier.CONVENTION,
                               evidence=tuple(front.evidence[:1]))
        elif len(cands) > 1:
            # 多候选（2×2 以上的网格布局）：用三等定律裁决，裁不出就照旧报疑
            front = _pick_front_by_extent(cands, cols, rows, sections)
            if front is not None:
                front.type = Claim(ViewType.FRONT, "layout:equal_extent",
                                   Tier.CONVENTION,
                                   evidence=tuple(front.evidence[:1]))

    if front is None:
        _type_without_front(views, untyped, cols, qs)
        # v0.6.104 的「多对同宽选主」分支在 _type_without_front 里只定了
        # front/top 就返回了，其余视图（零件1 的 V0 侧视、V3/V4 等）一直
        # UNKNOWN。这里如果已经挑出了主视图，就重跑一遍本函数：此时
        # front 已存在，会走下面的 for 循环把其它未定性的视图按布局定完。
        if any(v.resolved_type == ViewType.FRONT for v in d.views):
            _type_by_layout(d, qs, method)
        return

    assert front.bbox is not None
    for v in untyped:
        if v is front or v.bbox is None:
            continue
        ref = tuple(v.evidence[:1])
        # 只写了"侧视图"的标签是 ANNOTATED 依据 —— 位置推断据此升一档可信度
        side_label = _side_label_of(d, v)
        if side_label is not None:
            ref = (side_label.handle,)

        # 带剖面材料边界的视图**就是**剖视图（投影证据，比标题硬：标题可能
        # 只绑到剖切线端点的俯视图上——bracket 剖面图实测 V0=top 带 A—A、
        # 本体不是剖视）。剖视是派生视图，不参与布局定性，否则它的剖切面
        # 可见线会被下游当成"正交视图可见轮廓对"（solid=True ⇒ 凸台）。
        # 被选为 front 的视图不受影响（YZYX 的 A—A 全剖就是主视图）。
        if v.id in sections:
            v.type = Claim(ViewType.SECTION, "projection:hatch_material",
                           Tier.PROJECTION, ref)
            continue

        # 「X—X」剖视标记 + 与主视图**不满足三等** ⇒ 独立剖视图。
        # 剖视图按剖切位置配置，与父视图不对齐（实测 20180425 气缸前盖：
        # B—B 画在主视图正下方但与主视图不等宽、C—C 既不同列也不同行）；
        # 若按布局把它们当俯/侧视图，跨度读数会两路矛盾，孔也配不上轮廓对。
        # 原位剖视（主视图位置的局部剖）仍由主视图竞争选中，不受影响。
        marker = _section_marker_of(d, v)
        if marker is not None:
            ok = False
            if v in cols[front.id]:
                ok = _same_extent(v.bbox.xmax - v.bbox.xmin,
                                  front.bbox.xmax - front.bbox.xmin)
            elif v in rows[front.id]:
                ok = _same_extent(v.bbox.ymax - v.bbox.ymin,
                                  front.bbox.ymax - front.bbox.ymin)
            if not ok:
                v.type = Claim(ViewType.SECTION, "note:section_marker",
                               Tier.CONVENTION, (marker.handle,))
                continue

        if v in cols[front.id]:
            # 列伙伴 = 俯/仰视图。上下由投影制决定：第一角俯在下、第三角俯在上。
            above = _y_center(v.bbox) > _y_center(front.bbox)
            val, alt = _vert_choice(above, method)
            if method is not None:
                v.type = Claim(val, f"convention:{method.value}",
                               Tier.CONVENTION, ref)
            else:
                v.type = Claim(val, "prior:layout:above_front", Tier.PRIOR, ref,
                               alternatives=(alt,))
                qs.add(Question(
                    OpenQuestion.UNKNOWN_PROJECTION,
                    f"{v.id} 在主视图 {front.id} 的"
                    f"{'上' if above else '下'}方：第一角应为"
                    f"{alt.value}、第三角应为{val.value} —— 俯/仰只差一次镜像",
                    view=v.id, evidence=ref,
                    candidates=(val.value, alt.value),
                ))
        elif v in rows[front.id]:
            # 行伙伴 = 左/右侧视图 —— 判错整件沿 X 镜像（§4.2）
            right = _x_center(v.bbox) > _x_center(front.bbox)
            val, alt = _horiz_choice(right, method)
            if method is not None:
                v.type = Claim(val, f"convention:{method.value}",
                               Tier.CONVENTION, ref)
            else:
                v.type = Claim(val, "prior:layout:side_position",
                               Tier.PRIOR, ref, alternatives=(alt,))
                qs.add(Question(
                    OpenQuestion.UNKNOWN_PROJECTION,
                    f"{v.id} 在主视图 {front.id} 的"
                    f"{'右' if right else '左'}侧：第一角应为"
                    f"{_horiz_choice(right, ProjectionMethod.FIRST_ANGLE)[0].value}"
                    f"、第三角应为"
                    f"{_horiz_choice(right, ProjectionMethod.THIRD_ANGLE)[0].value}",
                    view=v.id, evidence=ref,
                    candidates=(val.value, alt.value),
                ))
        else:
            qs.add(Question(
                OpenQuestion.UNKNOWN_VIEW,
                f"{v.id} 与主视图 {front.id} 既不同列也不同行，类型未定",
                view=v.id, evidence=ref, candidates=("auxiliary", "detail"),
            ))


def _type_without_front(views: list[View], untyped: list[View],
                        cols: dict[str, list[View]], qs: QuestionList) -> None:
    """找不到主视图时的退路：只有一对共享宽度 ⇒ 按"下者为主"推。

    这条是**纯猜**（tier=PRIOR），因为主/后视图与俯/仰视图各自同宽，
    单靠宽度分不出谁是谁。
    """
    pairs = [(a, b) for i, a in enumerate(views) for b in views[i + 1:]
             if b in cols[a.id]]
    if len(pairs) > 1:
        # 多对「同宽」：例如下箱体 —— 主/俯 一对 523 宽，G—G/H—H 又凑出一对 137 宽。
        # 不去等"唯一对"：取**面积最大的一对**当 主+俯；**上面那个当主视图**
        # （第一角布局，俯视图在主视图下方；也符合「最能体现形状的一面当主视图」：
        # 下箱体的主视图是带 3 个轴承座半圆孔的正面）。
        a, b = max(pairs, key=lambda ab: (ab[0].bbox.width * ab[0].bbox.height
                                           + ab[1].bbox.width * ab[1].bbox.height))
        upper, lower = ((a, b) if _y_center(a.bbox) > _y_center(b.bbox)
                        else (b, a))
        if upper in untyped:
            upper.type = Claim(ViewType.FRONT, "layout:largest_pair_upper_front",
                               Tier.PRIOR, evidence=tuple(upper.evidence[:1]))
        if lower in untyped:
            lower.type = Claim(ViewType.TOP, "layout:largest_pair_upper_front",
                               Tier.PRIOR, evidence=tuple(lower.evidence[:1]),
                               alternatives=(ViewType.BOTTOM,))
        for v in (upper, lower):
            qs.add(Question(
                OpenQuestion.AMBIGUOUS_VIEW,
                f"{upper.id} 与 {lower.id} 是面积最大的一对同宽视图：按「上者为主」"
                f" 定为主视图 {upper.id} / 俯视图 {lower.id}",
                view=v.id, evidence=tuple(v.evidence[:1]),
                candidates=("front", "top", "bottom"),
            ))
        return
    if len(pairs) == 1:
        a, b = pairs[0]
        assert a.bbox is not None and b.bbox is not None
        lower, upper = ((a, b) if _y_center(a.bbox) < _y_center(b.bbox) else (b, a))
        if lower in untyped:
            lower.type = Claim(ViewType.FRONT, "prior:layout:shared_width_pair",
                               Tier.PRIOR, evidence=tuple(lower.evidence[:1]))
        if upper in untyped:
            upper.type = Claim(ViewType.TOP, "prior:layout:shared_width_pair",
                               Tier.PRIOR, evidence=tuple(upper.evidence[:1]),
                               alternatives=(ViewType.BOTTOM,))
        for v in (lower, upper):
            qs.add(Question(
                OpenQuestion.AMBIGUOUS_VIEW,
                f"缺主视图锚点：{lower.id} 与 {upper.id} 共享宽度，"
                f"按'下者为主、上者为俯'推定 —— 主/后、俯/仰都无法排除",
                view=v.id, evidence=tuple(v.evidence[:1]),
                candidates=("front", "rear", "top", "bottom"),
            ))
        return
    for v in untyped:
        qs.add(Question(
            OpenQuestion.UNKNOWN_VIEW,
            "布局不足以判定视图类型（缺对齐关系）",
            view=v.id, evidence=tuple(v.evidence[:1]),
            candidates=("front", "top", "left", "right"),
        ))


def describe_views(d: Drawing) -> str:
    """视图一览（人读报告用）。"""
    lines: list[str] = []
    for v in d.views:
        b = v.bbox
        box = (f"({b.xmin:8.2f},{b.ymin:8.2f})-({b.xmax:8.2f},{b.ymax:8.2f})"
               if b is not None else "（无包围盒）")
        size = f"[{b.xmax - b.xmin:7.2f} x {b.ymax - b.ymin:7.2f}]" if b else ""
        lines.append(f"  {v.id}  {str(v.type):30} {box} {size}")
        lines.append(f"      几何 {len(v.evidence):5d} 项   "
                     f"标注 {len(v.annotations):3d} 项"
                     + (f"   投影制 {v.method.value}"
                        if v.method is not None else ""))
        t = d.text_by_handle(v.label_handle) if v.label_handle else None
        if t is not None:
            lines.append(f"      标签 {t.text!r}  依据 {t.handle}")
        cut = v.cut
        if isinstance(cut, CutSpec):
            loc = (f"{cut.cut_axis}={cut.cut_pos:g}" if cut.is_located
                   else "位置未知")
            lines.append(f"      剖面 {cut.label} {cut.kind or ''} 切平面 {loc}"
                         + (f"  r={cut.radius:g}" if cut.radius else ""))
    return "\n".join(lines) if lines else "  （未分离出视图）"

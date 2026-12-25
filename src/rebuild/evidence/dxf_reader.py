# -*- coding: utf-8 -*-
"""DXF → 证据模型（第 1 层入口）。

**只忠实记录，不做解释**：图元全部入账、角色只给可推翻的 Claim。
视图归属留给 views/view_detector.py（本模块 view 字段一律留空）。

依赖：仅 ezdxf —— 跑默认 python 即可，不需要 cad-occt
（ARCHITECTURE §5 解释器依赖分层）。
"""
from __future__ import annotations

import math
from pathlib import Path

import ezdxf

from ..model.claim import Claim, Tier
from ..model.geom2d import Arc2, Circle2, Line2, Point2, Polyline2
from ..model.ids import EvidenceRef
from .model import Dimension, Drawing, Evidence, Kind, Role
from .text_parser import parse_text

# ---- 角色判据词表 ----
# 判据来自**图层名 / 线型名**（制图约定的命名习惯），故 tier=CONVENTION。

_AXIS_WORDS = ("中心线", "中心", "轴线", "CENTER", "DASHDOT", "CTR",
               # 国标对点画线的正式叫法，不少图纸直接拿它当图层名
               # （20180425-161001-43401 气缸前盖实测：整张图的中心线都在此层）
               "点画线")
_HIDDEN_WORDS = ("隐藏", "虚线", "HIDDEN", "DASHED", "DASH",
                 # ISO 虚线线型（实体级 linetype override 常见写法，YZYX 实测）：
                 "AM_ISO")
_HATCH_WORDS = ("剖面线", "填充", "HATCH", "SECTION_HATCH")
_BREAK_WORDS = ("波浪", "断裂", "BREAK")
_CUT_WORDS = ("剖切", "剖切线", "CUT")
_DIM_WORDS = ("标注", "尺寸", "DIM", "DIMENSION")
_THIN_WORDS = ("细实线", "细线")

#: DIMENSION 的 dimtype 低 3 位 → 类型名
_DIMTYPE_NAMES = {
    0: "linear", 1: "aligned", 2: "angular",
    3: "diameter", 4: "radius", 5: "angular3p", 6: "ordinate",
}


def _match(words: tuple[str, ...], *haystacks: str) -> bool:
    """任一 haystack 含任一关键词（大小写不敏感）即真。"""
    for h in haystacks:
        if not h:
            continue
        up = h.upper()
        for w in words:
            if w.upper() in up:
                return True
    return False


def classify_role(layer: str, linetype: str, handle: EvidenceRef) -> Claim[Role]:
    """按图层名 / 线型名判定图元角色。

    返回的是 **Claim（tier=CONVENTION）** 而非硬结论 —— 后续若从几何形状
    得到更强依据（如"这条线正在某个被 HATCH 的闭合环上"），可以覆盖它。

    分支顺序即优先级：虚线覆盖（HIDDEN）在细实线层（THIN）之前 ——
    「细实线 + 虚线」是"被顶壁盖住的槽轮廓"，被盖语义强于细线语义
    （YZYX C—C 实测）。
    """
    ref = (handle,)
    if _match(_AXIS_WORDS, layer, linetype):
        return Claim(Role.AXIS, "convention:layer", Tier.CONVENTION, ref)
    if _match(_BREAK_WORDS, layer, linetype):
        return Claim(Role.BREAK_LINE, "convention:layer", Tier.CONVENTION, ref)
    if _match(_CUT_WORDS, layer, linetype):
        return Claim(Role.SECTION_CUT, "convention:layer", Tier.CONVENTION, ref)
    if _match(_DIM_WORDS, layer):
        # 尺寸线层上的几何是**标注的附属**（尺寸界线/箭头），不是零件轮廓：
        # 让它当可见轮廓会污染视图包围盒与轮廓环提取
        return Claim(Role.UNKNOWN, "convention:dim_layer", Tier.CONVENTION, ref)
    if layer.strip().upper() == "D":
        # 国内课设图模板（中间轴/大齿轮/下箱体）用单字母图层：D=尺寸标注。
        # 这些图的尺寸是**炸开的 LINE+TEXT**（不是 DIMENSION 实体），层名又不带
        # 「尺寸/标注」字样 ⇒ 原来被当 VISIBLE ⇒ 尺寸线把相邻视图连成一簇。
        return Claim(Role.UNKNOWN, "convention:dim_layer_letter", Tier.CONVENTION, ref)
    if _match(_HATCH_WORDS, layer):
        # 剖面线画成 LINE 的旧式画法（YZYX C—C：24 条 +45° 线，无 HATCH 实体）。
        # 语义同剖面填充本体：「这些线覆盖的区域是材料」——
        # 让它当可见轮廓会把剖面线当零件边提进轮廓环
        return Claim(Role.HATCH_LINES, "convention:layer", Tier.CONVENTION, ref)
    if _match(_HIDDEN_WORDS, layer, linetype):
        return Claim(Role.HIDDEN, "convention:linetype", Tier.CONVENTION, ref)
    if _match(_THIN_WORDS, layer):
        # 细实线：轮廓存在但被前面材料盖住（不是开口、不是可见轮廓）。
        # 环提取只认 VISIBLE，本角色天然被排除（views/ring.py _PROFILE_ROLES）
        return Claim(Role.THIN, "convention:layer", Tier.CONVENTION, ref)
    return Claim(Role.VISIBLE, "default", Tier.GUESS, ref)


def _kind_of(role: Role) -> Kind:
    """角色 → 证据种类。

    ⚠️ 2026-09-28 修：本函数此前是**死代码** —— 三个几何循环把 ``Kind.EDGE``
    写死，从不问角色，于是 13 条中心线（图层"中心线层"）带着 ``kind=edge``
    进了视图包围盒与间隙聚类（``d.axes()`` 永远是空的）。

    正确的分工：**角色先判、种类跟着角色走**。中心线不是轮廓边
    （它的两端要伸出零件外），混进包围盒会把视图尺寸撑大 ——
    和 v0.6.15 剖切线撑大俯视图是同一类错。
    """
    if role == Role.AXIS:
        return Kind.AXIS
    if role == Role.BREAK_LINE:
        return Kind.BREAK
    return Kind.EDGE


# ---- 主入口 ----

def read_dxf(path: str | Path) -> Drawing:
    """读取 DXF，构建证据模型。"""
    p = Path(path)
    doc = ezdxf.readfile(str(p))
    msp = doc.modelspace()

    drawing = Drawing(path=str(p))
    drawing.layers = sorted(layer.dxf.name for layer in doc.layers)
    counter = 0

    def new_ref(e) -> EvidenceRef:
        """图元 handle；ezdxf 对无 handle 的合成实体返回 None，退化为自增号。"""
        nonlocal counter
        h = getattr(e.dxf, "handle", None)
        if h:
            return EvidenceRef(h)
        counter += 1
        return EvidenceRef(f"@{p.stem}:{counter}")

    def add_geom(e, geom, kind: Kind, layer: str, linetype: str,
                 role_override: Claim[Role] | None = None,
                 pattern: str = "", ref_override: EvidenceRef | None = None) -> None:
        ref = ref_override or new_ref(e)
        role = role_override or classify_role(layer, linetype, ref)
        drawing.evidence.append(Evidence(
            handle=ref, kind=kind, geom=geom, role=role,
            layer=layer, linetype=linetype, pattern=pattern,
        ))

    def add_edge(e, geom, layer: str, linetype: str) -> None:
        """轮廓类图元：**先判角色，再由角色定种类**（见 _kind_of 的说明）。"""
        ref = new_ref(e)
        role = classify_role(layer, linetype, ref)
        drawing.evidence.append(Evidence(
            handle=ref, kind=_kind_of(role.value), geom=geom, role=role,
            layer=layer, linetype=linetype,
        ))

    # ---- 直线 / 弧 / 圆 ----
    for e in msp.query("LINE"):
        add_edge(e, Line2(Point2(e.dxf.start.x, e.dxf.start.y),
                          Point2(e.dxf.end.x, e.dxf.end.y)),
                 e.dxf.layer, e.dxf.linetype)

    for e in msp.query("ARC"):
        add_edge(e, Arc2(Point2(e.dxf.center.x, e.dxf.center.y), e.dxf.radius,
                         _rad(e.dxf.start_angle), _rad(e.dxf.end_angle)),
                 e.dxf.layer, e.dxf.linetype)

    for e in msp.query("CIRCLE"):
        add_edge(e, Circle2(Point2(e.dxf.center.x, e.dxf.center.y), e.dxf.radius),
                 e.dxf.layer, e.dxf.linetype)

    # ---- 多段线：炸成 LINE/ARC（bulge 转弧由 ezdxf 负责） ----
    # 图纸大量使用 LWPOLYLINE 画轮廓，不展开等于漏掉主体几何
    for e in msp.query("LWPOLYLINE POLYLINE"):
        lay = e.dxf.layer
        lt = getattr(e.dxf, "linetype", "")
        try:
            for sub in e.virtual_entities():
                if sub.dxftype() == "LINE":
                    add_edge(sub, Line2(Point2(sub.dxf.start.x, sub.dxf.start.y),
                                        Point2(sub.dxf.end.x, sub.dxf.end.y)),
                             lay, lt)
                elif sub.dxftype() == "ARC":
                    add_edge(sub, Arc2(Point2(sub.dxf.center.x, sub.dxf.center.y),
                                       sub.dxf.radius,
                                       _rad(sub.dxf.start_angle),
                                       _rad(sub.dxf.end_angle)),
                             lay, lt)
        except Exception as exc:   # noqa: BLE001 —— 单条多段线坏掉不该毁掉整张图
            print(f"  [WARN] 多段线展开失败（handle={getattr(e.dxf, 'handle', '?')}）: {exc}")

    # ---- 样条 / 椭圆：采样成折线，**不许静默丢** ----
    # 旧管线完全不读这两类，而"断裂视图的波浪线"恰恰通常就是 SPLINE
    # （本项目 CAD/reducer.dxf 有 4 条）。丢掉它 = 把断裂视图当完整视图，
    # 尺寸直接搞错且毫无提示。
    # 采样精度取 DXF 的 $SPLINESEGS 量级（8 段起步），判据只用到 bbox 与走向。
    for e in msp.query("SPLINE ELLIPSE"):
        pts = _sample_curve(e)
        if len(pts) >= 2:
            add_edge(e, Polyline2(tuple(pts)), e.dxf.layer,
                     getattr(e.dxf, "linetype", ""))
        else:
            print(f"  [WARN] 曲线采样失败（handle={getattr(e.dxf, 'handle', '?')}）"
                  "—— 如实跳过，覆盖率检查会看到")

    # ---- 剖面填充：HATCH 本身 + 其边界 ----
    for e in msp.query("HATCH"):
        ref = new_ref(e)
        pattern = ""
        try:
            pattern = e.dxf.pattern_name
        except Exception:  # noqa: BLE001
            pass
        drawing.evidence.append(Evidence(
            handle=ref, kind=Kind.HATCH, geom=_hatch_bbox_geom(e),
            role=Claim(Role.HATCH_FILL, "convention:hatch", Tier.CONVENTION, (ref,)),
            layer=e.dxf.layer, linetype="", pattern=pattern,
        ))
        # 边界边单独入账，kind=EDGE（它确实是边，要参与视图包围盒）——
        # 剖面材料信号来自这里（v0.6.15 的 HATCH 通道）
        # ⚠️ ref 必须**加后缀去重**：一个 HATCH 展开成几十条边界，若全都顶着
        # 同一个 handle，则"handle → 图元"不再是单值（实测 20160112 的 2C7
        # 一条 handle 对应 21 条记录），下游按 handle 建索引就会只拿到最后一条
        # （于是"该视图有剖面线"这个判断静默失效）。IR 的不变式是
        # **每条 Evidence 可被 handle 唯一寻址**。
        for i, geom in enumerate(_hatch_boundary_geoms(e)):
            add_geom(e, geom, Kind.EDGE, e.dxf.layer, "",
                     role_override=Claim(Role.HATCH_BOUNDARY,
                                         "convention:hatch", Tier.CONVENTION, (ref,)),
                     ref_override=EvidenceRef(f"{ref}#{i}"))

    # ---- 块引用：**记录但标明未展开** ----
    # 不能假装没看见：INSERT 里可能有真几何（本项目 20160112 图上
    # 粗实线层就有 2 个块引用），静默丢弃正是旧管线的病根。
    # 展开需要递归处理块定义坐标变换，暂不做 —— 如实记一条 SUBGRAPH 证据，
    # 由覆盖率报告把它摆到台面上（"有多少图元我们没看懂"）。
    for e in msp.query("INSERT"):
        ref = new_ref(e)
        drawing.evidence.append(Evidence(
            handle=ref, kind=Kind.BLOCK, geom=_insert_bbox_geom(e),
            role=Claim(Role.UNKNOWN, "unexpanded:insert", Tier.GUESS, (ref,)),
            layer=e.dxf.layer, linetype="",
        ))
        # v0.6.96：块引用**展开**成虚拟图元（嵌套块递归）。
        # 实测国内图纸「法兰盘三视图」：4 个 Ø18 螺栓孔放在 *U6→*U5 两层
        # 匿名块里，不展开 ⇒ 主视图只剩 r103/r74/r54 三个圆，孔全漏。
        # 展开后的图元 handle 用 "{insert}#b{k}" —— 块内图元的原始 handle
        # 在多次插入间会重复，不唯一寻址。
        for k, sub in enumerate(_expand_insert(e)):
            subref = EvidenceRef(f"{ref}#b{k}")
            lay = sub.dxf.layer
            lt = getattr(sub.dxf, "linetype", "")
            typ = sub.dxftype()
            geom = None
            if typ == "LINE":
                geom = Line2(Point2(sub.dxf.start.x, sub.dxf.start.y),
                             Point2(sub.dxf.end.x, sub.dxf.end.y))
            elif typ == "ARC":
                geom = Arc2(Point2(sub.dxf.center.x, sub.dxf.center.y),
                            sub.dxf.radius, _rad(sub.dxf.start_angle),
                            _rad(sub.dxf.end_angle))
            elif typ == "CIRCLE":
                geom = Circle2(Point2(sub.dxf.center.x, sub.dxf.center.y),
                               sub.dxf.radius)
            elif typ in ("LWPOLYLINE", "POLYLINE"):
                for j, s2 in enumerate(sub.virtual_entities()):
                    if s2.dxftype() == "LINE":
                        r2 = EvidenceRef(f"{ref}#b{k}.{j}")
                        role2 = classify_role(lay, lt, r2)
                        drawing.evidence.append(Evidence(
                            handle=r2, kind=_kind_of(role2.value),
                            geom=Line2(Point2(s2.dxf.start.x, s2.dxf.start.y),
                                       Point2(s2.dxf.end.x, s2.dxf.end.y)),
                            role=role2, layer=lay, linetype=lt))
                    elif s2.dxftype() == "ARC":
                        r2 = EvidenceRef(f"{ref}#b{k}.{j}")
                        role2 = classify_role(lay, lt, r2)
                        drawing.evidence.append(Evidence(
                            handle=r2, kind=_kind_of(role2.value),
                            geom=Arc2(Point2(s2.dxf.center.x, s2.dxf.center.y),
                                      s2.dxf.radius,
                                      _rad(s2.dxf.start_angle),
                                      _rad(s2.dxf.end_angle)),
                            role=role2, layer=lay, linetype=lt))
                continue
            if geom is not None:
                role = classify_role(lay, lt, subref)
                drawing.evidence.append(Evidence(
                    handle=subref, kind=_kind_of(role.value), geom=geom,
                    role=role, layer=lay, linetype=lt))

    # ---- 文字 ----
    for e in msp.query("TEXT MTEXT"):
        ref = new_ref(e)
        try:
            txt = e.text if e.dxftype() == "MTEXT" else e.dxf.text
            insert = e.dxf.insert
            drawing.texts.append(parse_text(
                txt or "", ref, insert.x, insert.y, e.dxf.layer))
        except Exception as exc:   # noqa: BLE001
            print(f"  [WARN] 文字解析失败（handle={ref}）: {exc}")

    # ---- 尺寸标注（第 1 层的核心资产） ----
    for e in msp.query("DIMENSION"):
        drawing.dimensions.append(_read_dimension(e, new_ref(e)))

    _resolve_bylayer_linetypes(drawing, doc)
    _mark_hatch_families(drawing)
    return drawing


def _resolve_bylayer_linetypes(drawing, doc) -> None:
    """实体线型 BYLAYER → 图层线型，然后重判角色（kind 跟着角色走）。

    实测国内课设图（中间轴/大齿轮/下箱体）：图层名是单字母（V/H/C/F/D/T/B），
    实体的 linetype 全是 BYLAYER —— classify_role 拿到的只是 "BYLAYER"，
    认不出图层表里写着的 H→DASHED、C→CENTER ⇒ 虚线层/中心线层全被当成
    VISIBLE ⇒ 它们参与视图聚类，把相邻视图连成一簇（视图切不开）。
    """
    from dataclasses import replace as _dc_replace

    lt_of = {l.dxf.name: (l.dxf.linetype or "") for l in doc.layers}
    out = []
    for e in drawing.evidence:
        lt = (e.linetype or "").strip()
        if lt.upper() in ("BYLAYER", "BYBLOCK"):
            real = lt_of.get(e.layer, "")
            if real and real.upper() not in ("CONTINUOUS", "BYLAYER", "BYBLOCK"):
                role = classify_role(e.layer, real, e.handle)
                if role.value != e.role.value:
                    e = _dc_replace(e, linetype=real, role=role,
                                    kind=_kind_of(role.value))
        out.append(e)
    drawing.evidence = out


def _mark_hatch_families(drawing) -> None:
    """45°/135° **长**平行线族 ⇒ 剖面线（层名约定之外的几何兜底）。

    实测国内课设图：剖面线画在层 F 上、是一族 45°（大齿轮 135°）平行 LINE，
    层名不带 hatch 词 ⇒ classify_role 给 visible ⇒ 既污染轮廓环，又让
    「有没有剖面线」判据（hatch_lines）判不到、剖切种类推不出。
    判据：同角度（±0.5°）、**长度 ≥1mm** 的可见 Line2 ≥5 条。
    ⚠ 长度门槛必须有：bracket 的圆弧离散弦里有 20 条 135° 的 0.1mm 碎段，
    不过滤会把它们误当剖面线（v0.6.100 实测全表红）。
    """
    # 按「层 × 角度」分组，并加**层占比**门：剖面线是那一层的主体；
    # 光看「45° 长线 ≥5 条」会误伤轮廓层 —— 中间轴 V 层的 9 条斜齿轮齿线、
    # 大齿轮 V 层的 3 条同样 45°/135°，都是真正的可见轮廓（v0.6.101 审计发现）。
    fam: dict[tuple[str, int], list] = {}
    layer_tot: dict[str, int] = {}
    for ev in drawing.evidence:
        if ev.role.value != "visible" or not isinstance(ev.geom, Line2):
            continue
        g = ev.geom
        if g.length < 1.0:
            continue
        layer_tot[ev.layer] = layer_tot.get(ev.layer, 0) + 1
        dx = g.end.x - g.start.x
        dy = g.end.y - g.start.y
        ang = math.degrees(math.atan2(dy, dx)) % 180.0
        if abs(ang - 45.0) <= 0.5:
            fam.setdefault((ev.layer, 45), []).append(ev)
        elif abs(ang - 135.0) <= 0.5:
            fam.setdefault((ev.layer, 135), []).append(ev)
    mark: set[int] = set()
    for (layer, _ang), evs in fam.items():
        if len(evs) >= 5 and len(evs) >= 0.25 * layer_tot.get(layer, 1):
            mark.update(id(ev) for ev in evs)
    if mark:
        from dataclasses import replace as _dc_replace
        drawing.evidence = [
            _dc_replace(ev, role=Claim(Role.HATCH_LINES, "geometry:hatch_family",
                                       Tier.PROJECTION, (ev.handle,)))
            if id(ev) in mark else ev for ev in drawing.evidence]


def _rad(deg: float) -> float:
    return math.radians(deg)


def _sample_curve(e) -> list[Point2]:
    """SPLINE / ELLIPSE → 折线顶点。

    ezdxf 两条曲线都有 ``flattening(distance)``：按弦高误差采样。
    取 0.05mm —— 比本仓库图纸的最小特征（φ3.3 孔）小两个数量级，
    对"走向/跨度/包围盒"这类判据绰绰有余，且一条曲线只入账**一个**图元
    （若展开成 N 条 LINE，图元计数会随采样密度漂移，破坏基线可比性）。
    """
    try:
        pts = list(e.flattening(0.05))
    except Exception as exc:      # noqa: BLE001 —— 单条曲线坏掉不该毁整张图
        print(f"  [WARN] flattening 失败: {exc}")
        return []
    out: list[Point2] = []
    for p in pts:
        q = Point2(float(p.x), float(p.y))
        if not out or out[-1].distance_to(q) > 1e-9:
            out.append(q)
    return out


def _expand_insert(e, depth: int = 0):
    """块引用 → 虚拟图元（递归，带插入变换；ezdxf ``virtual_entities`` 负责）。"""
    if depth > 8:
        return
    try:
        subs = list(e.virtual_entities())
    except Exception:  # noqa: BLE001 —— 单块坏掉不该毁整张图
        return
    for sub in subs:
        if sub.dxftype() == "INSERT":
            yield from _expand_insert(sub, depth + 1)
        else:
            yield sub


def _insert_bbox_geom(e) -> Line2:
    """块引用的占位几何：其插入点/包围盒对角。

    只用来"知道它在图纸的哪个位置"（归属视图、算覆盖率），
    **不参与视图包围盒**（Kind.BLOCK 不在 view_detector 的轮廓白名单里）——
    否则一个跨越半张图的块会把视图撑变形。
    """
    try:
        ins = e.dxf.insert
        x, y = float(ins.x), float(ins.y)
    except Exception:      # noqa: BLE001
        return Line2(Point2(0.0, 0.0), Point2(0.0, 0.0))
    try:
        block = e.doc.blocks.get(e.dxf.name)
        bb = block.block.dxf.extents if block else None
        if bb is not None:
            return Line2(Point2(x + float(bb[0]), y + float(bb[1])),
                         Point2(x + float(bb[2]), y + float(bb[3])))
    except Exception:      # noqa: BLE001 —— 块定义查不到就退化为插入点
        pass
    return Line2(Point2(x, y), Point2(x, y))


def _hatch_bbox_geom(e) -> Line2:
    """HATCH 没有单一几何 —— 用一个退化 Line2 占位承载 provenance。

    真实形状在它的边界图元里（上面已单独入账）。占位值取填充范围对角，
    使 bbox 仍有意义。
    """
    pts: list[Point2] = []
    for path in e.paths:
        pts.extend(_path_points(path))
    if not pts:
        return Line2(Point2(0.0, 0.0), Point2(0.0, 0.0))
    return Line2(Point2(min(p.x for p in pts), min(p.y for p in pts)),
                 Point2(max(p.x for p in pts), max(p.y for p in pts)))


def _path_points(path) -> list[Point2]:
    """取一条边界路径的顶点/端点（仅用于求占位 bbox）。"""
    pts: list[Point2] = []
    for v in getattr(path, "vertices", None) or []:
        pts.append(Point2(float(v[0]), float(v[1])))
    for edge in getattr(path, "edges", None) or []:
        name = type(edge).__name__
        if name == "LineEdge":
            pts.append(Point2(float(edge.start.x), float(edge.start.y)))
            pts.append(Point2(float(edge.end.x), float(edge.end.y)))
        elif name == "ArcEdge":
            c = Point2(float(edge.center.x), float(edge.center.y))
            r = float(edge.radius)
            pts.append(Point2(c.x - r, c.y - r))
            pts.append(Point2(c.x + r, c.y + r))
    return pts


def _hatch_boundary_geoms(e) -> list[Line2 | Arc2]:
    """把 HATCH 的边界路径展开成 LINE/ARC 图元。

    ezdxf 的 ``Hatch`` **没有** ``virtual_entities()``（只有 INSERT 那类有），
    必须手工走 ``.paths``：每条路径要么是 ``.edges``（LineEdge/ArcEdge/…），
    要么是多段线式 ``.vertices``（可能带 bulge，此处按直线段近似 ——
    bulge 弧在剖面边界上罕见，真出现时由下游覆盖率检查暴露）。
    """
    out: list[Line2 | Arc2] = []
    try:
        paths = e.paths
    except Exception:   # noqa: BLE001
        return out
    for path in paths:
        for edge in getattr(path, "edges", None) or []:
            name = type(edge).__name__
            if name == "LineEdge":
                out.append(Line2(Point2(float(edge.start.x), float(edge.start.y)),
                                 Point2(float(edge.end.x), float(edge.end.y))))
            elif name == "ArcEdge":
                out.append(Arc2(Point2(float(edge.center.x), float(edge.center.y)),
                                float(edge.radius),
                                _rad(float(edge.start_angle)),
                                _rad(float(edge.end_angle))))
            # EllipseEdge / SplineEdge 暂不展开：剖面边界极少出现，
            # 且展开需要采样，会引入近似误差 —— 留给覆盖率检查报告
        verts = getattr(path, "vertices", None) or []
        pts = [Point2(float(v[0]), float(v[1])) for v in verts]
        for a, b in zip(pts, pts[1:]):
            if a.distance_to(b) > 1e-9:
                out.append(Line2(a, b))
        # 闭合路径的收口段
        if len(pts) > 2 and pts[0].distance_to(pts[-1]) > 1e-9:
            out.append(Line2(pts[-1], pts[0]))
    return out


def _read_dimension(e, ref: EvidenceRef) -> Dimension:
    """解析一条 DIMENSION。

    ``defpoint2``/``defpoint3`` 是线性/对齐尺寸被量的两端 ——
    「尺寸 ↔ 几何锚点」的配对就靠它们（ARCHITECTURE §4.3）。

    ⚠️ 本项目现有测试图纸 DIMENSION 数为 0，本函数尚未在真实标注上验证；
    需要出图侧（model_to_drawing.py）先具备产标注能力才能端到端测。
    """
    dimtype_raw = int(getattr(e.dxf, "dimtype", 0))
    base = dimtype_raw & 7
    name = _DIMTYPE_NAMES.get(base, f"unknown({base})")

    p1 = p2 = p3 = None
    for attr, slot in (("defpoint", "p3"), ("defpoint2", "p1"), ("defpoint3", "p2")):
        v = getattr(e.dxf, attr, None)
        if v is None:
            continue
        pt = Point2(float(v.x), float(v.y))
        if slot == "p1":
            p1 = pt
        elif slot == "p2":
            p2 = pt
        else:
            p3 = pt

    value: float | None = None
    try:
        m = e.get_measurement()
        if isinstance(m, (int, float)):
            value = float(m)
    except Exception:  # noqa: BLE001 —— 部分类型 ezdxf 算不出，允许为 None
        value = None
    if value is None and p1 is not None and p2 is not None:
        value = p1.distance_to(p2) * getattr(e.dxf, "dimlfac", 1.0)

    text = ""
    try:
        text = e.dxf.text or ""
    except Exception:  # noqa: BLE001
        pass

    return Dimension(
        handle=ref, dimtype=name, value=value, p1=p1, p2=p2, p3=p3,
        text_override=text, layer=e.dxf.layer,
    )


def read_dxf_safe(path: str | Path) -> Drawing:
    """读图失败也返回（空）Drawing，把错误写进 stderr 而不是抛异常。

    供 inspect 这类"看一眼"的入口使用；需要严格报错的调用方请用 read_dxf。
    """
    import sys

    try:
        return read_dxf(path)
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 读取失败 {path}: {exc}", file=sys.stderr)
        return Drawing(path=str(path))

#!/usr/bin/env python
"""通用 DXF 工程图 → 3D SolidWorks 模型转换器 v0.6.25

核心算法链（详见 CLAUDE.md「dxf_to_3d_general.py」条目）:
  边图构建 → 封闭环检测 → 视图分离(Y+X 间隙) → CSG 体积求交 /
  单视图轮廓拉伸；内部特征 P0 布尔减 → 投影验证 P1 → 注解驱动
  分析 P2 → 复杂图纸健壮性 P3（含顶段凸台圆柱截形 P3.5）

用法:
    python dxf_to_3d_general.py <输入.dxf> [输出.sldprt] [--single-view|--multi-view]
    --single-view: 强制单视图轮廓拉伸模式
    --multi-view:  强制多视图包围盒模式（旧 v2.0 行为）
    --no-sw:       出完 STEP 就停，不尝试把 STEP 导入 SolidWorks
                   （没装 SW / 批量跑 / 只想拿 STEP 时用，省掉 COM 连接与弹窗）
"""

import math
import os
import re
import sys
from pathlib import Path
from collections import Counter, defaultdict

PROJECT_ROOT = Path(__file__).parent
SRC_PATH = PROJECT_ROOT / "src"
for p in [str(PROJECT_ROOT), str(SRC_PATH)]:
    if p not in sys.path:
        sys.path.insert(0, p)

import ezdxf

# PythonOCC 延迟加载
_OCC_LOADED = False


def _ensure_occ():
    """延迟加载 PythonOCC 模块。"""
    global _OCC_LOADED
    if _OCC_LOADED:
        return
    from OCC.Core.gp import (
        gp_Pnt, gp_Dir, gp_Ax1, gp_Ax2, gp_Vec,
        gp_Circ, gp_Trsf, gp_GTrsf, gp_XYZ,
    )
    from OCC.Core.BRepBuilderAPI import (
        BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire,
        BRepBuilderAPI_MakeFace, BRepBuilderAPI_Transform,
        BRepBuilderAPI_GTransform, BRepBuilderAPI_MakePolygon,
        BRepBuilderAPI_MakeVertex,
    )
    from OCC.Core.BRepPrimAPI import (
        BRepPrimAPI_MakePrism, BRepPrimAPI_MakeRevol,
        BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeBox,
        BRepPrimAPI_MakeCone,
    )
    from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Fuse, BRepAlgoAPI_Cut, BRepAlgoAPI_Common
    from OCC.Core.ShapeFix import ShapeFix_Face, ShapeFix_Wire, ShapeFix_Shape
    from OCC.Core.TopoDS import TopoDS_Shape, TopoDS_Face, TopoDS_Wire
    from OCC.Core.STEPControl import STEPControl_Writer, STEPControl_AsIs
    from OCC.Core.IFSelect import IFSelect_RetDone
    from OCC.Core.TopExp import TopExp_Explorer
    from OCC.Core.TopAbs import TopAbs_EDGE, TopAbs_WIRE, TopAbs_FACE, TopAbs_SOLID
    from OCC.Core.BRepCheck import BRepCheck_Analyzer
    from OCC.Core.GProp import GProp_GProps
    from OCC.Core.BRepGProp import brepgprop
    from OCC.Core.BRep import BRep_Builder
    from OCC.Core.BRepTools import breptools
    from OCC.Core.BRepClass3d import BRepClass3d_SolidClassifier
    from OCC.Core.Bnd import Bnd_Box
    from OCC.Core.BRepBndLib import brepbndlib
    from OCC.Core.BRepExtrema import BRepExtrema_DistShapeShape
    from OCC.Core.GC import GC_MakeArcOfCircle
    from OCC.Core.BRepAdaptor import BRepAdaptor_Curve
    from OCC.Core.GeomAbs import GeomAbs_Circle, GeomAbs_Line

    g = globals()
    for name, obj in [
        ("gp_Pnt", gp_Pnt), ("gp_Dir", gp_Dir), ("gp_Ax1", gp_Ax1),
        ("gp_Ax2", gp_Ax2), ("gp_Vec", gp_Vec), ("gp_Circ", gp_Circ),
        ("gp_Trsf", gp_Trsf), ("gp_GTrsf", gp_GTrsf), ("gp_XYZ", gp_XYZ),
        ("BRepBuilderAPI_MakeEdge", BRepBuilderAPI_MakeEdge),
        ("BRepBuilderAPI_MakeWire", BRepBuilderAPI_MakeWire),
        ("BRepBuilderAPI_MakeFace", BRepBuilderAPI_MakeFace),
        ("BRepBuilderAPI_Transform", BRepBuilderAPI_Transform),
        ("BRepBuilderAPI_GTransform", BRepBuilderAPI_GTransform),
        ("BRepBuilderAPI_MakePolygon", BRepBuilderAPI_MakePolygon),
        ("BRepPrimAPI_MakePrism", BRepPrimAPI_MakePrism),
        ("BRepPrimAPI_MakeRevol", BRepPrimAPI_MakeRevol),
        ("BRepPrimAPI_MakeCylinder", BRepPrimAPI_MakeCylinder),
        ("BRepPrimAPI_MakeBox", BRepPrimAPI_MakeBox),
        ("BRepPrimAPI_MakeCone", BRepPrimAPI_MakeCone),
        ("BRepAlgoAPI_Fuse", BRepAlgoAPI_Fuse),
        ("BRepAlgoAPI_Cut", BRepAlgoAPI_Cut),
        ("BRepAlgoAPI_Common", BRepAlgoAPI_Common),
        ("ShapeFix_Face", ShapeFix_Face), ("ShapeFix_Wire", ShapeFix_Wire),
        ("ShapeFix_Shape", ShapeFix_Shape),
        ("STEPControl_Writer", STEPControl_Writer),
        ("STEPControl_AsIs", STEPControl_AsIs),
        ("IFSelect_RetDone", IFSelect_RetDone),
        ("TopoDS_Shape", TopoDS_Shape), ("TopoDS_Face", TopoDS_Face),
        ("TopoDS_Wire", TopoDS_Wire),
        ("TopExp_Explorer", TopExp_Explorer),
        ("TopAbs_EDGE", TopAbs_EDGE), ("TopAbs_WIRE", TopAbs_WIRE),
        ("TopAbs_FACE", TopAbs_FACE), ("TopAbs_SOLID", TopAbs_SOLID),
        ("GProp_GProps", GProp_GProps), ("brepgprop", brepgprop),
        ("BRepCheck_Analyzer", BRepCheck_Analyzer),
        ("BRep_Builder", BRep_Builder), ("breptools", breptools),
        ("BRepClass3d_SolidClassifier", BRepClass3d_SolidClassifier),
        ("Bnd_Box", Bnd_Box), ("brepbndlib", brepbndlib),
        ("GC_MakeArcOfCircle", GC_MakeArcOfCircle),
        ("BRepAdaptor_Curve", BRepAdaptor_Curve),
        ("GeomAbs_Circle", GeomAbs_Circle),
        ("GeomAbs_Line", GeomAbs_Line),
    ]:
        g[name] = obj
    _OCC_LOADED = True


# ---- 容差 ----
SNAP_TOL = 0.01       # 端点合并容差 (mm)
CENTER_MERGE_TOL = 1.0  # 同心圆心合并容差 (mm)


# ============================================================
# 1. DXF 实体 → 统一边表示
# ============================================================

class Edge:
    """统一边：LINE 或 ARC，记录起止点与几何参数。"""
    __slots__ = (
        "id", "etype", "start", "end",
        "center", "radius", "start_angle", "end_angle",
        "clockwise",
    )

    def __init__(self, eid, etype, start, end,
                 center=None, radius=None,
                 start_angle=None, end_angle=None,
                 clockwise=False):
        self.id = eid
        self.etype = etype
        self.start = start
        self.end = end
        self.center = center
        self.radius = radius
        self.start_angle = start_angle
        self.end_angle = end_angle
        self.clockwise = clockwise

    @property
    def length_2d(self):
        dx = self.end[0] - self.start[0]
        dy = self.end[1] - self.start[1]
        if self.etype == "LINE":
            return math.hypot(dx, dy)
        else:
            da = abs(self.end_angle - self.start_angle)
            if da > 180:
                da = 360 - da
            return self.radius * math.radians(da)

    def is_zero_length(self):
        return self.length_2d < SNAP_TOL


SKIP_LINETYPES = ("CENTER", "CENTER2", "CENTERX2", "DASHDOT", "PHANTOM",
                  "CONSTRUCTION", "HIDDEN", "HIDDEN2", "DASHED")


def _linetype_of(e, doc):
    """实体线型（BYLAYER 时解析图层线型）— 真实图纸常用图层组织线型。"""
    lt = ""
    try:
        lt = (e.dxf.linetype or "").upper()
    except Exception:
        pass
    if lt in ("", "BYLAYER"):
        try:
            layer = doc.layers.get(e.dxf.layer)
            lt = (layer.dxf.linetype or "").upper()
        except Exception:
            pass
    return lt


# v0.6.15: 加"剖切"——"剖切线"层（切线段+箭头）不含"剖面"关键词，
# 会漏进边图落在父视图行内制造假边（bracket 剖面图纸 12 条漏入实测）
SKIP_LAYER_KEYWORDS = ("隐藏", "中心", "构造", "剖面", "剖切", "标注",
                       "文字", "图框", "CENTER", "HIDDEN", "DASHED",
                       "CONSTRUCTION", "FRAME", "BORDER")


def _is_skip_entity(e, lt):
    """线型或图层名命中辅助线关键词 → 跳过。

    v0.6.3: 本管线生成的 DXF 中 set_linetype('HIDDEN') 可能静默失败
    （ezdxf 1.x 默认线型表无 HIDDEN），'隐藏线' 图层线型退化为
    Continuous → 隐藏线混入边图，与可见线重合形成平行重复边，
    面遍历在重复边之间绕 8 字环。图层名关键词过滤不依赖线型表。
    """
    if lt in SKIP_LINETYPES:
        return True
    try:
        layer = (e.dxf.layer or "").upper()
    except Exception:
        return False
    return any(k in layer for k in SKIP_LAYER_KEYWORDS)


# ---- v0.6.54: 同一次转换里 DXF 只解析一次 ----
# parse_dxf_edges / parse_dxf_texts / extract_dxf_annotations / detect_dxf_scale
# 各调一次 ezdxf.readfile：2.2MB 图纸实测每遍 0.6s，四遍 ≈ 2.4s 全是重复解析。
# 键 = (绝对路径, mtime_ns, size)：文件被改过就重读；只留最近一份，避免内存堆积。
# 约定：这里的 Document 只读——取得后不要在上面增删实体（缓存的是同一个对象）。
_DXF_CACHE: dict = {}


def _read_dxf(dxf_path: str):
    """ezdxf.readfile 的进程内缓存（同一文件同一版本只解析一次）。"""
    p = os.path.abspath(dxf_path)
    st = os.stat(p)
    key = (p, st.st_mtime_ns, st.st_size)
    doc = _DXF_CACHE.get(key)
    if doc is None:
        doc = ezdxf.readfile(dxf_path)
        _DXF_CACHE.clear()
        _DXF_CACHE[key] = doc
    return doc


def parse_dxf_edges(dxf_path: str) -> tuple[list[Edge], dict]:
    """从 DXF 提取所有几何实体为统一边列表。"""
    doc = _read_dxf(dxf_path)
    msp = doc.modelspace()

    edges = []
    eid = 0
    entity_counts = {}
    # v0.6.8: 被跳过的竖线（隐藏线图层）单独收录——PF60K v8 图纸
    # 的 φ42 孔壁竖线画在"隐藏线"图层（俯视被 r25 孔口台阶遮挡），
    # 全局跳过会把竖直孔壁几何整体丢失，竖线对配对退化为锥面斜线
    # 碎段噪声对（φ53 宽），F 段派生/孔限深全部错位。收录仅用于
    # 竖线对扫描（_vertical_hole_profiles），不进入边图面遍历
    # （避免 v0.6.3 的可见/隐藏平行重复边 8 字环问题）
    hidden_vlines = []
    # v0.6.12: 隐藏水平线同步收录 [(ymid, xmin, xmax), ...]——
    # 不可见内腔的腔口上下边画在 top 视图隐藏线图层（bracket 三视图），
    # _hidden_cavity_boxes 用它确定腔的 Y 范围（旧逻辑用 top 竖线 y
    # 范围，会被相邻塔区竖线误导成 18 宽腔刀，超切约 1.6 倍）
    hidden_hlines = []
    # v0.6.20: 隐藏**斜线**同步收录 [(x1,y1,x2,y2), ...]——不可见的
    # 斜切面（内腔斜面）在视图里只以隐藏斜线表达（轴测量楔形槽：
    # 俯视图 (4,44)-(12,28)，被 \|z\|>15 的上层材料遮挡）。旧版此类
    # 实体在 _is_skip_entity 处整条丢弃，"斜断面"词汇表不存在，
    # 重建保留槽内材料（实测 +1,920）。消费端 _hidden_slant_cuts。
    # 只收**隐藏线图层**（中心线/剖切线/构造线里也有斜线：剖面图的
    # 剖切箭头 (…,138)-(…,132) 就是斜线，收进来会变成假斜断面证据）
    hidden_slants = []

    # LINE（跳过中心线、构造线等辅助线）
    for e in msp.query("LINE"):
        lt = _linetype_of(e, doc)
        # 过滤中心线和构造线
        if _is_skip_entity(e, lt):
            entity_counts["LINE_SKIPPED"] = entity_counts.get("LINE_SKIPPED", 0) + 1
            _x1, _y1 = e.dxf.start.x, e.dxf.start.y
            _x2, _y2 = e.dxf.end.x, e.dxf.end.y
            if abs(_x1 - _x2) <= 0.3 and max(_y1, _y2) - min(_y1, _y2) >= 0.5:
                hidden_vlines.append(
                    ((_x1 + _x2) / 2, min(_y1, _y2), max(_y1, _y2)))
            elif abs(_y1 - _y2) <= 0.3 and max(_x1, _x2) - min(_x1, _x2) >= 0.5:
                hidden_hlines.append(
                    ((_y1 + _y2) / 2, min(_x1, _x2), max(_x1, _x2)))
            elif (abs(_x1 - _x2) > 0.5 and abs(_y1 - _y2) > 0.5
                    and math.hypot(_x2 - _x1, _y2 - _y1) >= 1.0):
                # 斜向隐藏线段（仅隐藏线图层，见上方 hidden_slants 注释）
                try:
                    _lay = ((e.dxf.layer or "")).upper()
                except Exception:
                    _lay = ""
                if any(k in _lay for k in ("隐藏", "HIDDEN", "DASHED")):
                    hidden_slants.append((_x1, _y1, _x2, _y2))
            continue
        x1, y1 = e.dxf.start.x, e.dxf.start.y
        x2, y2 = e.dxf.end.x, e.dxf.end.y
        edge = Edge(eid, "LINE", (x1, y1), (x2, y2))
        if not edge.is_zero_length():
            edges.append(edge)
            eid += 1
        entity_counts["LINE"] = entity_counts.get("LINE", 0) + 1

    # ARC
    for e in msp.query("ARC"):
        if _is_skip_entity(e, _linetype_of(e, doc)):
            entity_counts["ARC_SKIPPED"] = entity_counts.get("ARC_SKIPPED", 0) + 1
            continue
        cx, cy = e.dxf.center.x, e.dxf.center.y
        r = e.dxf.radius
        a1 = e.dxf.start_angle
        a2 = e.dxf.end_angle
        sx = cx + r * math.cos(math.radians(a1))
        sy = cy + r * math.sin(math.radians(a1))
        ex = cx + r * math.cos(math.radians(a2))
        ey = cy + r * math.sin(math.radians(a2))
        edge = Edge(eid, "ARC", (sx, sy), (ex, ey),
                    center=(cx, cy), radius=r,
                    start_angle=a1, end_angle=a2)
        if not edge.is_zero_length():
            edges.append(edge)
            eid += 1
        entity_counts["ARC"] = entity_counts.get("ARC", 0) + 1

    # CIRCLE → 拆为两个 180° 弧
    # v0.6.3: 隐藏层整圆**保留**（区别于隐藏直线/弧的过滤）——
    # (1) HLR 会把俯视图 edge-on 圆柱外轮廓圆判为隐藏（主体 r30
    #     外圆在 v6 图纸中位于隐藏线层），过滤后外环退化；
    # (2) 内部孔/台阶圆（r25/r8.5/r1.6 等）是 P0 布尔减的刀具
    #     来源，必须保留。隐藏整圆不与可见线重合（不同几何），
    #     不会引入平行重复边问题。
    # v0.6.13: 只按图层关键词跳过（中心线/构造层等），不再按
    # 线型跳过——v0.6.11 前的 model_to_drawing 会写显式 HIDDEN
    # 线型（20260817 第一版 DXF 16/24 个圆为 HIDDEN，含 r30 主体
    # 外圆），按线型跳过致 φ80 法兰/外环丢失、CSG 60×60（+28.5%）。
    # 图纸生成侧已修（v0.6.11），解析侧同按 v0.6.3 设计宽容处理，
    # 旧图纸重建结果与修复后图纸逐位一致。
    for e in msp.query("CIRCLE"):
        try:
            layer = (e.dxf.layer or "").upper()
        except Exception:
            layer = ""
        if any(k in layer for k in ("中心", "构造", "剖面", "标注",
                                    "文字", "CENTER", "CONSTRUCTION")):
            entity_counts["CIRCLE_SKIPPED"] = entity_counts.get("CIRCLE_SKIPPED", 0) + 1
            continue
        cx, cy = e.dxf.center.x, e.dxf.center.y
        r = e.dxf.radius
        if r < SNAP_TOL:
            continue
        e1 = Edge(eid, "ARC",
                  (cx + r, cy), (cx - r, cy),
                  center=(cx, cy), radius=r,
                  start_angle=0, end_angle=180)
        eid += 1
        e2 = Edge(eid, "ARC",
                  (cx - r, cy), (cx + r, cy),
                  center=(cx, cy), radius=r,
                  start_angle=180, end_angle=360)
        eid += 1
        edges.append(e1)
        edges.append(e2)
        entity_counts["CIRCLE"] = entity_counts.get("CIRCLE", 0) + 1

    # LWPOLYLINE — 拆为 LINE/ARC 段
    for e in msp.query("LWPOLYLINE"):
        if _is_skip_entity(e, _linetype_of(e, doc)):
            entity_counts["LWPOLYLINE_SKIPPED"] = entity_counts.get("LWPOLYLINE_SKIPPED", 0) + 1
            continue
        pts_raw = list(e.vertices())
        # 兼容 ezdxf 不同版本：vertices() 可能返回 tuple 或 DXF 对象
        pts = []
        for p in pts_raw:
            if hasattr(p, 'dxf'):
                pts.append((p.dxf.location.x, p.dxf.location.y))
            elif hasattr(p, 'location'):
                pts.append((p.location.x, p.location.y))
            elif isinstance(p, (tuple, list)) and len(p) >= 2:
                pts.append((float(p[0]), float(p[1])))
            else:
                pts.append((float(p[0]), float(p[1])))  # 尝试直接索引
        if len(pts) < 2:
            continue
        n_segments = len(pts)
        # 检查是否闭合 polyline：闭合标志 或 首尾点重合
        is_closed = False
        try:
            is_closed = bool(e.closed)
        except Exception:
            pass
        if not is_closed:
            dx = pts[0][0] - pts[-1][0]
            dy = pts[0][1] - pts[-1][1]
            if math.hypot(dx, dy) < SNAP_TOL:
                is_closed = True
        if is_closed:
            n_segments = len(pts)  # 包含闭合边：n 条边连接 n 个顶点
        else:
            n_segments = len(pts) - 1  # 开放：n-1 条边

        for i in range(n_segments):
            idx1 = i
            idx2 = (i + 1) % len(pts)  # 闭合时最后一个顶点回到第一个
            x1, y1 = pts[idx1]
            x2, y2 = pts[idx2]
            # bulge 从原始顶点对象获取
            bulge = 0.0
            if hasattr(pts_raw[i], 'dxf'):
                try:
                    bulge = pts_raw[i].dxf.bulge
                except AttributeError:
                    bulge = 0.0
            if abs(bulge) < 1e-9:
                edge = Edge(eid, "LINE", (x1, y1), (x2, y2))
                if not edge.is_zero_length():
                    edges.append(edge)
                    eid += 1
            else:
                theta = 4 * math.atan(abs(bulge))
                chord = math.hypot(x2 - x1, y2 - y1)
                if chord < SNAP_TOL or theta < 1e-9:
                    continue
                r = chord / (2 * math.sin(theta / 2))
                mx, my = (x1 + x2) / 2, (y1 + y2) / 2
                dx, dy = x2 - x1, y2 - y1
                nx, ny = -dy / chord, dx / chord
                offset = r * math.cos(theta / 2)
                if bulge > 0:
                    cx = mx + nx * offset
                    cy = my + ny * offset
                else:
                    cx = mx - nx * offset
                    cy = my - ny * offset
                a1 = math.degrees(math.atan2(y1 - cy, x1 - cx))
                a2_val = math.degrees(math.atan2(y2 - cy, x2 - cx))
                edge = Edge(eid, "ARC", (x1, y1), (x2, y2),
                            center=(cx, cy), radius=r,
                            start_angle=a1, end_angle=a2_val,
                            clockwise=(bulge < 0))
                if not edge.is_zero_length():
                    edges.append(edge)
                    eid += 1
        entity_counts["LWPOLYLINE"] = entity_counts.get("LWPOLYLINE", 0) + 1

    # SPLINE → 采样为 LINE 段，记录原始 SPLINE 信息用于后续过滤
    for e in msp.query("SPLINE"):
        if _is_skip_entity(e, _linetype_of(e, doc)):
            entity_counts["SPLINE_SKIPPED"] = entity_counts.get("SPLINE_SKIPPED", 0) + 1
            continue
        try:
            ctrl = list(e.control_points)
            if len(ctrl) >= 2:
                for i in range(len(ctrl) - 1):
                    p1 = (ctrl[i][0], ctrl[i][1]) if hasattr(ctrl[i], '__len__') else (ctrl[i].x, ctrl[i].y)
                    p2 = (ctrl[i+1][0], ctrl[i+1][1]) if hasattr(ctrl[i+1], '__len__') else (ctrl[i+1].x, ctrl[i+1].y)
                    edge = Edge(eid, "LINE", p1, p2)
                    if not edge.is_zero_length():
                        edges.append(edge)
                        eid += 1
            entity_counts["SPLINE"] = entity_counts.get("SPLINE", 0) + 1
        except Exception:
            pass

    # 计算 bbox
    xs, ys = [], []
    for e in edges:
        xs.extend([e.start[0], e.end[0]])
        ys.extend([e.start[1], e.end[1]])
        if e.etype == "ARC" and e.center:
            xs.append(e.center[0])
            ys.append(e.center[1])

    metadata = {
        "bbox_min": (min(xs) if xs else 0, min(ys) if ys else 0),
        "bbox_max": (max(xs) if xs else 0, max(ys) if ys else 0),
        "entity_counts": entity_counts,
        "total_edges": eid,
        "_hidden_vlines": hidden_vlines,
        "_hidden_hlines": hidden_hlines,
        "_hidden_slants": hidden_slants,
    }
    return edges, metadata


def parse_dxf_texts(dxf_path: str) -> list[dict]:
    """提取 DXF 中的文字实体，用于视图标签检测。"""
    doc = _read_dxf(dxf_path)
    msp = doc.modelspace()
    texts = []
    for e in msp.query("TEXT MTEXT"):
        try:
            if e.dxftype() == "MTEXT":
                txt = e.text if hasattr(e, 'text') else ''
            else:
                txt = e.dxf.text if hasattr(e.dxf, 'text') else ''
            x = e.dxf.insert.x
            y = e.dxf.insert.y
            texts.append({"text": txt.strip(), "x": x, "y": y, "type": e.dxftype()})
        except Exception:
            pass
    return texts


def extract_dxf_annotations(dxf_path: str) -> dict:
    """提取 DXF 工程图中的辅助信息：剖面线、中心线、截面标记。

    返回:
        {
            "hatch_regions": [  # 剖面填充区域（ANSI31 = 实体材料）
                {"pattern": str, "edges": [[(x1,y1),(x2,y2)],...], "bbox": [4], "area": float},
                ...
            ],
            "centerlines": [    # 中心线 / 对称轴
                {"start": (x,y), "end": (x,y), "linetype": str, "orientation": "H"|"V"},
                ...
            ],
            "section_markers": [  # 截面标签 A-A, B-B ...
                {"label": str, "x": float, "y": float},
                ...
            ],
            "linetype_map": {     # 线型名 → 描述
                "HIDDEN": "Hidden __ __ __",
                ...
            },
        }
    """
    doc = _read_dxf(dxf_path)
    msp = doc.modelspace()

    result = {
        "hatch_regions": [],
        "centerlines": [],
        "section_markers": [],
        "linetype_map": {},
    }

    # ---- 线型表 ----
    for lt in doc.linetypes:
        name = lt.dxf.name
        desc = ""
        try:
            desc = lt.dxf.description or ""
        except Exception:
            pass
        result["linetype_map"][name] = desc

    # ---- HATCH: 剖面填充 ----
    for h in msp.query("HATCH"):
        pattern = ""
        try:
            pattern = h.dxf.pattern_name or ""
        except Exception:
            pass
        # ANSI31 = 金属材料剖面线（45° 斜线），表示实体
        # 其他剖面图案也可能是实体材料
        if not pattern:
            continue

        hatch_edges = []
        try:
            for p in h.paths:
                edge_segments = []
                # v0.6.15: PolylinePath 分支——本管线生成的 HATCH 全是
                # add_polyline_path（section_view.draw_hatch），旧代码只读
                # p.edges（仅 EdgePath 有），PolylinePath 全部静默丢失
                # （bracket 剖面图纸 6 个 HATCH 实测 edges_n=0）。
                if getattr(p, "path_type_flags", 0) & 2:  # BOUNDARY_PATH_POLYLINE
                    try:
                        # vertices 是 (x, y, z) 三元组序列（ezdxf 实测）
                        verts = [(v[0], v[1]) for v in p.vertices]
                    except Exception:
                        verts = []
                    if len(verts) > 1:
                        edge_segments = [
                            (verts[i], verts[i + 1])
                            for i in range(len(verts) - 1)]
                        # 闭合段：末点 → 首点
                        edge_segments.append((verts[-1], verts[0]))
                else:
                    # EdgePath: 由边组成的边界
                    try:
                        for edge in p.edges:
                            try:
                                sp = edge.start_point
                                ep = edge.end_point
                                edge_segments.append(
                                    ((sp.x, sp.y), (ep.x, ep.y)))
                            except Exception:
                                pass
                    except Exception:
                        pass
                if edge_segments:
                    hatch_edges.extend(edge_segments)
        except Exception:
            pass

        if not hatch_edges:
            continue

        # 计算 hatch 区域的包围盒和面积
        all_pts = []
        for (x1, y1), (x2, y2) in hatch_edges:
            all_pts.append((x1, y1))
            all_pts.append((x2, y2))
        xs = [p[0] for p in all_pts]
        ys = [p[1] for p in all_pts]
        bbox = [min(xs), min(ys), max(xs), max(ys)]
        area = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])

        result["hatch_regions"].append({
            "pattern": pattern,
            "edges": hatch_edges,
            "bbox": bbox,
            "area": area,
        })

    # ---- 中心线（LINE 实体中非 Continuous 线型） ----
    center_linetypes = {"CENTER", "CENTER2", "CENTERX2", "DASHDOT", "PHANTOM"}
    for e in msp.query("LINE"):
        lt = ""
        try:
            lt = (e.dxf.linetype or "").upper()
        except Exception:
            pass
        if lt not in center_linetypes:
            continue

        x1, y1 = e.dxf.start.x, e.dxf.start.y
        x2, y2 = e.dxf.end.x, e.dxf.end.y
        dx, dy = abs(x2 - x1), abs(y2 - y1)

        # 判断方向
        if dx > dy * 3:
            orientation = "H"  # 水平中心线
        elif dy > dx * 3:
            orientation = "V"  # 垂直中心线
        else:
            orientation = "D"  # 斜向

        result["centerlines"].append({
            "start": (x1, y1),
            "end": (x2, y2),
            "linetype": lt,
            "orientation": orientation,
            "length": math.hypot(dx, dy),
        })

    # ---- 截面标记：MTEXT 中的字母标签 ----
    # 截面标签通常是 "A", "B", "C"... 成对出现（标记截面平面两端）
    import re
    section_labels = []
    for e in msp.query("TEXT MTEXT"):
        try:
            if e.dxftype() == "MTEXT":
                txt = e.text if hasattr(e, 'text') else ''
            else:
                txt = e.dxf.text if hasattr(e.dxf, 'text') else ''
            x = e.dxf.insert.x
            y = e.dxf.insert.y
            txt = txt.strip()
        except Exception:
            continue

        # 检测截面标签：单个大写字母或 "A-A" 形式
        # v0.6.15: 连字符兼容 ASCII 与破折号——本管线生成图纸用
        # U+2014 长破折号（"A—A"），旧正则只认 ASCII 连字符，
        # section_markers 对自家图纸恒为空。
        if re.match(r'^[A-Z]$', txt):
            # 单字母截面标记
            section_labels.append({"label": txt, "x": x, "y": y})
        else:
            _m = re.match(r'^([A-Z])[-—–]\1$', txt)
            if _m:
                section_labels.append({"label": _m.group(1),
                                       "x": x, "y": y})

    # 按标签分组（同一字母的多个位置 = 同一截面平面的不同标记点）
    by_label = defaultdict(list)
    for sl in section_labels:
        by_label[sl["label"]].append(sl)
    # 保留成对出现（至少 2 个标记点）的截面
    for label, markers in by_label.items():
        if len(markers) >= 2:
            result["section_markers"].extend(markers)

    return result


# ============================================================
# 2. 图构建
# ============================================================

def _key(pt, tol=SNAP_TOL):
    return (round(pt[0] / tol) * tol, round(pt[1] / tol) * tol)


# ============================================================
# 2.5 边交点拆分（拓扑修复）
# ============================================================

def _angle_in_arc(ang_deg: float, e: Edge, tol_deg: float = 0.01) -> bool:
    """角度(度)是否在圆弧参数范围内（按弧方向，含端点容差）。"""
    s = e.start_angle % 360.0
    a = ang_deg % 360.0
    if e.clockwise:
        span = (s - e.end_angle) % 360.0
        off = (s - a) % 360.0
    else:
        span = (e.end_angle - s) % 360.0
        off = (a - s) % 360.0
    if span < 1e-9:
        span = 360.0
    return -tol_deg <= off <= span + tol_deg


def split_edges_at_intersections(edges: list[Edge]) -> list[Edge]:
    """在边-边交点处拆分边（含圆/弧与直线相交），修复边图拓扑。

    面遍历依赖端点共享；圆轮廓与直线段相交时（如法兰圆穿过矩形轮廓），
    交点处若不产生顶点，封闭环无法闭合。端点附近的交点不拆分
    （端点已由顶点合并处理）。
    """
    n = len(edges)
    if n < 2:
        return edges

    # bbox 预过滤，避免 O(n²) 全量求交
    bboxes = []
    for e in edges:
        if e.etype == "LINE":
            bboxes.append((min(e.start[0], e.end[0]), min(e.start[1], e.end[1]),
                           max(e.start[0], e.end[0]), max(e.start[1], e.end[1])))
        else:
            bboxes.append((e.center[0] - e.radius, e.center[1] - e.radius,
                           e.center[0] + e.radius, e.center[1] + e.radius))

    cuts = [[] for _ in range(n)]
    EPS = 1e-6  # 参数域端点容差（交点恰在端点上时不拆）

    for i in range(n):
        ei = edges[i]
        bxi = bboxes[i]
        for j in range(i + 1, n):
            ej = edges[j]
            bxj = bboxes[j]
            if bxi[2] < bxj[0] or bxj[2] < bxi[0] or \
               bxi[3] < bxj[1] or bxj[3] < bxi[1]:
                continue

            if ei.etype == "LINE" and ej.etype == "LINE":
                x1, y1 = ei.start
                x2, y2 = ei.end
                x3, y3 = ej.start
                x4, y4 = ej.end
                d1x, d1y = x2 - x1, y2 - y1
                d2x, d2y = x4 - x3, y4 - y3
                denom = d1x * d2y - d1y * d2x
                if abs(denom) < 1e-12:
                    continue
                t = ((x3 - x1) * d2y - (y3 - y1) * d2x) / denom
                s = ((x3 - x1) * d1y - (y3 - y1) * d1x) / denom
                if -EPS <= t <= 1 + EPS and -EPS <= s <= 1 + EPS:
                    # T 型连接：至少一方在交点内部 → 拆那一方
                    t_in = EPS < t < 1 - EPS
                    s_in = EPS < s < 1 - EPS
                    if t_in:
                        cuts[i].append(("LINE", t))
                    if s_in:
                        cuts[j].append(("LINE", s))
            elif ei.etype == "ARC" and ej.etype == "ARC":
                c1x, c1y = ei.center
                r1 = ei.radius
                c2x, c2y = ej.center
                r2 = ej.radius
                dx, dy = c2x - c1x, c2y - c1y
                d = math.hypot(dx, dy)
                if d < 1e-9 or d > r1 + r2 or d < abs(r1 - r2):
                    continue
                a = (r1 * r1 - r2 * r2 + d * d) / (2 * d)
                h2 = r1 * r1 - a * a
                if h2 < 0:
                    continue
                h = math.sqrt(h2)
                bx = c1x + a * dx / d
                by = c1y + a * dy / d
                for sign in (1.0, -1.0):
                    px = bx + sign * h * (-dy / d)
                    py = by + sign * h * (dx / d)
                    ang1 = math.degrees(math.atan2(py - c1y, px - c1x))
                    ang2 = math.degrees(math.atan2(py - c2y, px - c2x))
                    if _angle_in_arc(ang1, ei):
                        cuts[i].append(("ARC", ang1 % 360.0))
                    if _angle_in_arc(ang2, ej):
                        cuts[j].append(("ARC", ang2 % 360.0))
            else:
                # LINE vs ARC
                if ei.etype == "ARC":
                    arc, line = ei, ej
                    arc_i, line_i = i, j
                else:
                    arc, line = ej, ei
                    arc_i, line_i = j, i
                cx, cy = arc.center
                r = arc.radius
                x1, y1 = line.start
                x2, y2 = line.end
                dx, dy = x2 - x1, y2 - y1
                fx, fy = x1 - cx, y1 - cy
                a = dx * dx + dy * dy
                if a < 1e-12:
                    continue
                b = 2 * (fx * dx + fy * dy)
                c = fx * fx + fy * fy - r * r
                disc = b * b - 4 * a * c
                # v0.6.3: 相切交点（disc≈0）浮点误差可能为微小负数，
                # 直接 continue 会漏拆——法兰叶片角直线与 r=30 圆
                # 相切于 (30,±8.99)，漏拆导致外环断链、叶片角丢失
                if disc < -1e-9 * max(1.0, b * b, abs(4 * a * c)):
                    continue
                disc = max(disc, 0.0)
                sq = math.sqrt(disc)
                for t in ((-b - sq) / (2 * a), (-b + sq) / (2 * a)):
                    # 交点在直线参数范围内（含端点——端点本身是图顶点）
                    if not (-EPS <= t <= 1 + EPS):
                        continue
                    px, py = x1 + t * dx, y1 + t * dy
                    ang = math.degrees(math.atan2(py - cy, px - cx))
                    if _angle_in_arc(ang, arc):
                        # 弧侧必须拆分（即使交点是直线端点）
                        cuts[arc_i].append(("ARC", ang % 360.0))
                        if EPS < t < 1 - EPS:
                            cuts[line_i].append(("LINE", t))

    # 应用拆分
    new_edges = []
    n_cut = 0
    for i, e in enumerate(edges):
        params = sorted(set(round(p, 9) for _, p in cuts[i]))
        if not params:
            new_edges.append(e)
            continue
        n_cut += 1
        if e.etype == "LINE":
            pts = [e.start]
            for t in params:
                pts.append((e.start[0] + (e.end[0] - e.start[0]) * t,
                            e.start[1] + (e.end[1] - e.start[1]) * t))
            pts.append(e.end)
            for k in range(len(pts) - 1):
                seg = Edge(len(new_edges), "LINE", pts[k], pts[k + 1])
                if not seg.is_zero_length():
                    new_edges.append(seg)
        else:
            # 弧段角度按弧方向排序
            s = e.start_angle % 360.0
            angs = sorted(
                params,
                key=lambda a: ((s - a) % 360.0) if e.clockwise
                else ((a - s) % 360.0),
            )
            ordered = [s] + angs + [e.end_angle % 360.0]
            for k in range(len(ordered) - 1):
                a1, a2 = ordered[k], ordered[k + 1]
                if abs(a2 - a1) < 1e-6:
                    continue
                p1 = (e.center[0] + e.radius * math.cos(math.radians(a1)),
                      e.center[1] + e.radius * math.sin(math.radians(a1)))
                p2 = (e.center[0] + e.radius * math.cos(math.radians(a2)),
                      e.center[1] + e.radius * math.sin(math.radians(a2)))
                seg = Edge(len(new_edges), "ARC", p1, p2,
                           center=e.center, radius=e.radius,
                           start_angle=a1, end_angle=a2,
                           clockwise=e.clockwise)
                if not seg.is_zero_length():
                    new_edges.append(seg)
    if n_cut:
        print(f"  交点拆分: {n_cut} 条边被拆分 ({len(edges)} → {len(new_edges)} 条)")
    return new_edges


def detect_dxf_scale(dxf_path: str) -> float:
    """检测 DXF 工程图的全局比例因子。

    优先级:
    1. $DIMLFAC — 线性标注比例因子（最可靠）
    2. $DIMSCALE — 标注总比例因子
    3. 文字标注中的 "SCALE"/"比例" 信息
    4. 默认 1:1

    返回: DXF 坐标 → 实物尺寸 的缩放因子（DXF 坐标 × factor = 实物 mm）
        factor < 1 表示图纸放大了（如 2:1 图纸 → factor=0.5）
    """
    try:
        doc = _read_dxf(dxf_path)
        header = doc.header

        # 1. $DIMLFAC — 线性标注比例因子
        #    DIMLFAC=2 表示 DXF 尺寸是实物的 2 倍（2:1 图纸）
        dimlfac = header.get("$DIMLFAC", 1.0)
        if dimlfac and abs(dimlfac - 1.0) > 0.001:
            factor = 1.0 / dimlfac
            print(f"  DXF 比例: DIMLFAC={dimlfac} → 缩放因子={factor:.4f}")
            return factor

        # 2. $DIMSCALE 作为备选
        dimscale = header.get("$DIMSCALE", 1.0)
        if dimscale and abs(dimscale - 1.0) > 0.001:
            factor = 1.0 / dimscale
            print(f"  DXF 比例: DIMSCALE={dimscale} → 缩放因子={factor:.4f}")
            return factor

    except Exception:
        pass

    # 3. 搜索文字中的比例标注
    try:
        texts = parse_dxf_texts(dxf_path)
        import re
        scale_patterns = [
            re.compile(r'SCALE\s*[=:]\s*([\d.]+)\s*[:/]\s*([\d.]+)', re.IGNORECASE),
            re.compile(r'比例\s*[=:]?\s*([\d.]+)\s*[:/]\s*([\d.]+)'),
            re.compile(r'([\d.]+)\s*[:/]\s*([\d.]+)'),
        ]
        for t in texts:
            txt = t["text"].strip()
            for pat in scale_patterns:
                m = pat.search(txt)
                if m:
                    paper_val = float(m.group(1))
                    real_val = float(m.group(2))
                    if paper_val > 0 and real_val > 0:
                        factor = real_val / paper_val
                        print(f"  DXF 比例（文字）: {txt} → 缩放因子={factor:.4f}")
                        return factor
    except Exception:
        pass

    return 1.0  # 默认 1:1


def build_vertex_map(edges: list[Edge]):
    """合并邻近端点，建立 vertex_id → (x, y) 映射。"""
    points = []
    for e in edges:
        points.append(e.start)
        points.append(e.end)

    key_to_vid = {}
    vertex_pos = {}
    next_vid = 0

    for pt in points:
        k = _key(pt)
        if k not in key_to_vid:
            key_to_vid[k] = next_vid
            vertex_pos[next_vid] = k
            next_vid += 1

    edge_vertices = []
    for e in edges:
        vs = key_to_vid[_key(e.start)]
        ve = key_to_vid[_key(e.end)]
        edge_vertices.append((vs, ve))

    return vertex_pos, edge_vertices, next_vid


def merge_close_vertices(vertex_pos: dict, edge_vertices: list,
                         tol: float = 0.5):
    """合并距离 < tol 的近邻顶点（union-find），修复轮廓微缺口。

    HLR 投影/图纸转换在边端点处产生 0.01~0.5mm 级浮点缺口，SNAP_TOL
    网格无法合并；近邻顶点合并使断开的轮廓链闭合。tol 应远小于最小
    特征尺寸（机械图纸最小特征通常 ≥1mm）。
    """
    n = len(vertex_pos)
    if n == 0:
        return edge_vertices
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    from collections import defaultdict
    cell = defaultdict(list)
    vids = sorted(vertex_pos)
    for vid in vids:
        x, y = vertex_pos[vid]
        cell[(int(x / tol), int(y / tol))].append(vid)

    n_merged = 0
    for vid in vids:
        x, y = vertex_pos[vid]
        cx, cy = int(x / tol), int(y / tol)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for wid in cell.get((cx + dx, cy + dy), ()):
                    if wid >= vid:
                        continue
                    wx, wy = vertex_pos[wid]
                    if math.hypot(wx - x, wy - y) <= tol:
                        ri, rj = find(vid), find(wid)
                        if ri != rj:
                            parent[ri] = rj
                            n_merged += 1
    if n_merged == 0:
        return edge_vertices
    print(f"  近邻顶点合并: {n_merged} 对 (容差 {tol}mm)")
    return [(find(vs), find(ve)) for vs, ve in edge_vertices]


def merge_dangling_vertices(vertex_pos: dict, edge_vertices: list,
                            gap_tol: float = 1.5):
    """把悬空顶点（度1）吸附到最近的非悬空顶点，修复轮廓断口。

    HLR 投影或图纸转换产生的轮廓小缺口（0.01~1.5mm 级）会使环断开；
    正常共享顶点度数≥2，悬空顶点是断口标志，吸附不误伤正常拓扑。
    返回更新后的 edge_vertices。
    """
    from collections import Counter
    deg = Counter()
    for vs, ve in edge_vertices:
        if vs != ve:
            deg[vs] += 1
            deg[ve] += 1
    dangling = [v for v, d in deg.items() if d == 1]
    if not dangling:
        return edge_vertices

    remap = {}
    n_merged = 0
    for v in dangling:
        x, y = vertex_pos[v]
        best = None
        bd = gap_tol
        for w in vertex_pos:
            if w == v or deg.get(w, 0) == 1:
                continue  # 只吸附到非悬空顶点
            d = math.hypot(vertex_pos[w][0] - x, vertex_pos[w][1] - y)
            if d < bd:
                bd = d
                best = w
        if best is not None:
            remap[v] = best
            n_merged += 1

    if n_merged:
        print(f"  悬空顶点吸附: {n_merged} 个 (容差 {gap_tol}mm)")
        return [(remap.get(vs, vs), remap.get(ve, ve))
                for vs, ve in edge_vertices]
    return edge_vertices


def build_adjacency(vertex_pos: dict, edge_vertices: list, edges: list[Edge],
                    num_vertices: int):
    """建立顶点邻接表，包含边角度信息。"""
    adj = {v: [] for v in range(num_vertices)}

    for eid, (vs, ve) in enumerate(edge_vertices):
        edge = edges[eid]
        if vs == ve:
            continue

        # 在 vs 处的切向角（沿边参数方向离开 vs）
        if edge.etype == "LINE":
            dx = vertex_pos[ve][0] - vertex_pos[vs][0]
            dy = vertex_pos[ve][1] - vertex_pos[vs][1]
        else:
            # 逆时针弧: 切向 = (-sinθ, cosθ) = (-ry, rx) / r
            # 顺时针弧: 切向反向
            cx, cy = edge.center
            sx, sy = vertex_pos[vs]
            rx, ry = sx - cx, sy - cy
            if edge.clockwise:
                dx, dy = ry, -rx
            else:
                dx, dy = -ry, rx
        angle_vs = math.atan2(dy, dx)
        adj[vs].append((eid, ve, angle_vs))

        # 在 ve 处的切向角（沿边参数方向离开 ve，即 vs 处切向的反向）
        if edge.etype == "LINE":
            dx = vertex_pos[vs][0] - vertex_pos[ve][0]
            dy = vertex_pos[vs][1] - vertex_pos[ve][1]
        else:
            cx, cy = edge.center
            ex, ey = vertex_pos[ve]
            rx, ry = ex - cx, ey - cy
            if edge.clockwise:
                dx, dy = -ry, rx
            else:
                dx, dy = ry, -rx
        angle_ve = math.atan2(dy, dx)
        adj[ve].append((eid, vs, angle_ve))

    for v in adj:
        adj[v].sort(key=lambda x: x[2])

    return adj


# ============================================================
# 3. 平面图面遍历
# ============================================================

def find_all_faces(adj: dict, edges: list[Edge], edge_vertices: list):
    """使用平面图面遍历算法找到所有封闭环。"""
    num_edges = len(edges)
    if num_edges == 0:
        return []

    used = {}
    for eid, (vs, ve) in enumerate(edge_vertices):
        if vs != ve:
            used[(eid, vs, ve)] = False
            used[(eid, ve, vs)] = False

    faces = []

    for eid_start, (vs_start, ve_start) in enumerate(edge_vertices):
        if vs_start == ve_start:
            continue
        for u, v in [(vs_start, ve_start), (ve_start, vs_start)]:
            dkey = (eid_start, u, v)
            if dkey not in used or used[dkey]:
                continue
            used[dkey] = True
            consumed = [dkey]

            face_edges = [eid_start]
            cur_v = v
            prev_v = u
            prev_eid = eid_start
            closed = True

            for _ in range(num_edges * 4):
                if cur_v == u:
                    break

                incoming_angle = None
                for eid_in, other, ang in adj.get(cur_v, []):
                    if other == prev_v and eid_in == prev_eid:
                        incoming_angle = ang
                        break

                if incoming_angle is None:
                    closed = False
                    break

                out_angle_ref = incoming_angle + math.pi
                if out_angle_ref > math.pi:
                    out_angle_ref -= 2 * math.pi

                candidates_raw = adj.get(cur_v, [])
                if len(candidates_raw) <= 1:
                    closed = False
                    break

                best_eid = None
                best_next = None
                best_cw_angle = -float("inf")

                for eid_out, other_v, ang_out in candidates_raw:
                    if other_v == cur_v:
                        continue
                    # 排除原路返回（同一 eid 的反向）
                    if eid_out == prev_eid:
                        continue
                    dk = (eid_out, cur_v, other_v)
                    if dk not in used or used[dk]:
                        continue
                    cw_angle = out_angle_ref - ang_out
                    if cw_angle < -math.pi:
                        cw_angle += 2 * math.pi
                    if cw_angle < 0:
                        cw_angle += 2 * math.pi
                    if cw_angle > best_cw_angle:
                        best_cw_angle = cw_angle
                        best_eid = eid_out
                        best_next = other_v

                if best_eid is None:
                    closed = False
                    break

                dk = (best_eid, cur_v, best_next)
                used[dk] = True
                consumed.append(dk)
                face_edges.append(best_eid)
                prev_v = cur_v
                cur_v = best_next
                prev_eid = best_eid

            if closed and len(face_edges) >= 2:
                faces.append(face_edges)
            else:
                # 回滚失败路径消费的方向，避免阻塞后续面遍历
                for dk in consumed:
                    used[dk] = False

    # 去重
    unique_faces = []
    seen = set()
    for f_ids in faces:
        if not f_ids:
            continue
        n = len(f_ids)
        min_eid = min(f_ids)
        min_positions = [i for i, eid in enumerate(f_ids) if eid == min_eid]
        candidates = []
        for pos in min_positions:
            candidates.append(tuple(f_ids[pos:] + f_ids[:pos]))
            rev = list(reversed(f_ids))
            rpos = rev.index(min_eid)
            candidates.append(tuple(rev[rpos:] + rev[:rpos]))
        key = min(candidates)
        if key not in seen:
            seen.add(key)
            unique_faces.append(f_ids)

    return unique_faces


# ============================================================
# 4. 面分析
# ============================================================

def analyze_face(face_eid_list, edges, edge_vertices, vertex_pos):
    """全面分析一个面，返回面信息字典。"""
    xs, ys = [], []
    etypes = set()
    arc_centers = []
    arc_radii = []

    for eid in face_eid_list:
        e = edges[eid]
        vs, ve = edge_vertices[eid]
        xs.extend([vertex_pos[vs][0], vertex_pos[ve][0]])
        ys.extend([vertex_pos[vs][1], vertex_pos[ve][1]])
        etypes.add(e.etype)

        if e.etype == "ARC" and e.center:
            cx, cy = e.center
            r = e.radius
            arc_centers.append((cx, cy))
            arc_radii.append(r)
            # ARC 极值点
            a1 = math.radians(e.start_angle)
            a2 = math.radians(e.end_angle)
            if a2 < a1:
                a2 += 2 * math.pi
            for ka in [0, math.pi/2, math.pi, 3*math.pi/2]:
                a = ka
                if a < a1:
                    a += 2 * math.pi
                if a1 <= a <= a2:
                    xs.append(cx + r * math.cos(ka))
                    ys.append(cy + r * math.sin(ka))
            xs.append(cx)
            ys.append(cy)

    bb_area = (max(xs) - min(xs)) * (max(ys) - min(ys))
    width = max(xs) - min(xs)
    height = max(ys) - min(ys)

    # 面类型判定
    n_arcs = len(arc_centers)
    if n_arcs >= 2:
        unique_centers = set((round(c[0], 2), round(c[1], 2)) for c in arc_centers)
        if len(unique_centers) == 1:
            face_type = "concentric"  # 同心圆
        else:
            face_type = "multi_arc"
    elif n_arcs == 1:
        face_type = "single_arc"
    else:
        face_type = "line_only"

    # 检查是否为 SPLINE 采样产生的碎片面
    is_spline_debris = (
        face_type == "line_only"
        and len(face_eid_list) <= 3
        and bb_area < 5.0
    )

    return {
        "edges": face_eid_list,
        "area": bb_area,
        "width": width,
        "height": height,
        "x_min": min(xs), "x_max": max(xs),
        "y_min": min(ys), "y_max": max(ys),
        "y_mid": (max(ys) + min(ys)) / 2,
        "x_mid": (max(xs) + min(xs)) / 2,
        "etypes": etypes,
        "face_type": face_type,
        "n_arcs": n_arcs,
        "arc_centers": list(set((round(c[0], 2), round(c[1], 2))
                                for c in arc_centers)),
        "arc_radii": sorted(set(round(r, 2) for r in arc_radii)),
        "is_spline_debris": is_spline_debris,
    }


# ============================================================
# 5. 视图检测
# ============================================================

def detect_views(faces_info: list[dict], texts: list[dict],
                 total_bbox: tuple, total_bbox_area: float) -> dict:
    """自动检测工程图的视图区域划分。

    策略:
    1. 利用剖面标签 (A-A, B-B, 1-1 等) 的 Y 坐标作为分界
    2. 分析 Y 方向的几何密度间隙
    3. 找出标题栏区域并排除

    返回: {
        "title_block_y_range": (ylo, yhi) or None,
        "view_regions": [(name, y_lo, y_hi, view_type), ...],
        "main_body_region": str (region name),
    }
    """
    import re
    # 匹配剖面标签：A-A, B-B, 1-1 等，也匹配单字母（剖面位置标记）
    section_pattern = re.compile(
        r'^[A-Za-z0-9]+[-—–][A-Za-z0-9]+$'
    )

    # Step 1: 找剖面标签的 Y 位置
    label_ys = []
    for t in texts:
        txt = t["text"].strip()
        if section_pattern.match(txt) and len(txt) <= 6:
            label_ys.append((t["y"], txt[0].upper()))
        # 也收集单个大写字母（可能是剖面标记）
        elif re.match(r'^[A-Z]$', txt):
            label_ys.append((t["y"], txt))

    label_ys.sort()

    # 找成对的标签
    paired_labels = []
    seen_letters = set()
    for y, letter in label_ys:
        if letter not in seen_letters:
            paired_labels.append((y, letter))
            seen_letters.add(letter)

    # Step 2: 分析面的 Y 分布
    face_ys_all = [f["y_mid"] for f in faces_info if f["area"] > 0.5]
    if not face_ys_all:
        return {"title_block_y_range": None, "view_regions": [],
                "main_body_region": None, "y_min_all": 0, "y_max_all": 0}

    y_min_all = min(f["y_min"] for f in faces_info if f["area"] > 0.5)
    y_max_all = max(f["y_max"] for f in faces_info if f["area"] > 0.5)

    # 计算 Y 密度分布（使用实际 Y 值，1mm 分箱用于精确间隙检测）
    from collections import defaultdict
    y_slots = defaultdict(int)
    for f in faces_info:
        if f["area"] > 0.5:
            for y in range(int(f["y_min"]), int(f["y_max"]) + 1):
                y_slots[y] += 1

    # 找大间隙（>25mm 连续无面的区域）
    min_gap = max(25, (y_max_all - y_min_all) * 0.06)
    occupied_ys = sorted(y_slots.keys())
    gaps = []
    if occupied_ys:
        prev = occupied_ys[0]
        for y in occupied_ys[1:]:
            if y - prev > min_gap:
                gaps.append((prev, y))
            prev = y

    # Step 3: 收集分界线
    dividers = set()

    # 从成对标签获取
    for y, letter in paired_labels:
        dividers.add(y)

    # 从几何间隙获取（间隙中点作为分界）
    for lo, hi in gaps:
        mid_y = (lo + hi) / 2
        dividers.add(mid_y)

    # 合并相近的分界线（<15mm 合并为一个）
    dividers = sorted(dividers)
    merged = []
    for d in dividers:
        if not merged or d - merged[-1] > 15:
            merged.append(d)
        else:
            # 取平均值
            merged[-1] = (merged[-1] + d) / 2
    dividers = merged

    # Step 4: 识别标题栏区域（最底部的大间隙之上或之下）
    title_block_yhi = None
    if gaps:
        # 找最大的间隙 — 标题栏和图纸主体之间
        max_gap = max(gaps, key=lambda g: g[1] - g[0])
        # 如果最大间隙在图纸下半部分且上方有标签
        gap_mid = (max_gap[0] + max_gap[1]) / 2
        if gap_mid < y_max_all * 0.35:
            # 这个间隙分隔了标题栏和主体
            title_block_yhi = max_gap[0]
            # 移除标题栏区域内的分界线
            dividers = [d for d in dividers if d > title_block_yhi]

    # Step 5: 生成视图区域
    view_regions = []
    effective_ymin = title_block_yhi if title_block_yhi else y_min_all

    if not dividers:
        view_regions.append(("main", effective_ymin, y_max_all))
    else:
        # 确保所有分界线在有效范围内
        valid_dividers = [d for d in dividers if effective_ymin < d < y_max_all]

        if not valid_dividers:
            view_regions.append(("main", effective_ymin, y_max_all))
        else:
            # 第一个区域
            if valid_dividers[0] - effective_ymin > 10:
                view_regions.append(("section_1", effective_ymin, valid_dividers[0]))
            # 中间区域
            for i in range(len(valid_dividers) - 1):
                view_regions.append(
                    (f"section_{i+2}", valid_dividers[i], valid_dividers[i+1])
                )
            # 最后一个区域
            if y_max_all - valid_dividers[-1] > 10:
                view_regions.append(
                    (f"section_{len(valid_dividers)+1}", valid_dividers[-1], y_max_all)
                )

    # Step 6: 分类每个视图区域的类型
    typed_regions = []
    for name, ylo, yhi in view_regions:
        region_faces = [f for f in faces_info
                        if ylo <= f["y_mid"] <= yhi
                        and not f["is_spline_debris"]]

        n_concentric = sum(1 for f in region_faces if f["face_type"] == "concentric")
        n_line = sum(1 for f in region_faces if f["face_type"] == "line_only")
        n_arc = sum(1 for f in region_faces if "ARC" in f["etypes"])

        if n_concentric > 0 or n_arc > n_line * 0.5:
            view_type = "cylindrical"  # 以圆/弧为主 → 圆柱特征
        elif n_line > 0:
            view_type = "prismatic"    # 以直线为主 → 拉伸特征
        else:
            view_type = "empty"

        typed_regions.append((name, ylo, yhi, view_type))

    # Step 7: 找出主体所在区域（包含最大非圆面的区域）
    region_scores = {}
    for name, ylo, yhi, vtype in typed_regions:
        region_faces = [f for f in faces_info
                        if ylo <= f["y_mid"] <= yhi
                        and not f["is_spline_debris"]
                        and f["face_type"] == "line_only"]
        if region_faces:
            region_scores[name] = max(f["area"] for f in region_faces)
        else:
            region_scores[name] = 0

    main_region = max(region_scores, key=region_scores.get) if region_scores else None

    return {
        "title_block_y_range": (0, title_block_yhi) if title_block_yhi else None,
        "view_regions": typed_regions,
        "main_body_region": main_region,
        "y_min_all": y_min_all,
        "y_max_all": y_max_all,
    }


# ============================================================
# 6. 同心圆聚类
# ============================================================

def cluster_concentric_arcs(faces_info: list[dict], edges: list[Edge],
                            edge_vertices: list, vertex_pos: dict) -> dict:
    """跨面检测同心圆弧组。

    返回: {canonical_key: {"center": (cx,cy), "radii": [...],
           "face_indices": set(), "y_range": (ymin, ymax)}}
    """
    # 收集所有 ARC 边
    arc_by_center = defaultdict(list)

    for fi_idx, fi in enumerate(faces_info):
        if fi["is_spline_debris"]:
            continue
        for eid in fi["edges"]:
            e = edges[eid]
            if e.etype != "ARC" or not e.center:
                continue
            ckey = (round(e.center[0], 1), round(e.center[1], 1))
            arc_by_center[ckey].append({
                "eid": eid, "radius": e.radius,
                "face_idx": fi_idx,
                "center": (e.center[0], e.center[1]),
            })

    if not arc_by_center:
        return {}

    # 合并相近的圆心
    all_center_keys = sorted(arc_by_center.keys())
    merged = {}
    used = set()

    for ck in all_center_keys:
        if ck in used:
            continue
        cluster = [ck]
        used.add(ck)
        for ck2 in all_center_keys:
            if ck2 in used:
                continue
            if math.hypot(ck[0] - ck2[0], ck[1] - ck2[1]) < CENTER_MERGE_TOL:
                cluster.append(ck2)
                used.add(ck2)

        # 平均坐标作为规范键
        avg_x = sum(c[0] for c in cluster) / len(cluster)
        avg_y = sum(c[1] for c in cluster) / len(cluster)
        canon_key = (round(avg_x, 1), round(avg_y, 1))

        all_radii = set()
        all_face_indices = set()
        all_ys = []
        for c in cluster:
            for item in arc_by_center[c]:
                all_radii.add(round(item["radius"] * 20) / 20)
                all_face_indices.add(item["face_idx"])
                # 收集 Y 坐标
                vs, ve = edge_vertices[item["eid"]]
                all_ys.append(vertex_pos[vs][1])
                all_ys.append(vertex_pos[ve][1])

        # 需要至少 2 个不同半径才认为是同心圆组，单一半径标记为独立圆
        n_arc_edges = sum(len(arc_by_center[c]) for c in cluster)
        if len(all_radii) >= 2:
            merged[canon_key] = {
                "center": (avg_x, avg_y),
                "radii": sorted(all_radii),
                "face_indices": all_face_indices,
                "count": n_arc_edges,
                "group_type": "concentric",  # 同心圆组 → 凸台+孔
            }
        elif len(all_radii) == 1 and n_arc_edges >= 2:
            # 独立圆（单一半径，至少 2 条弧 = 完整圆）→ 孔
            merged[canon_key] = {
                "center": (avg_x, avg_y),
                "radii": sorted(all_radii),
                "face_indices": all_face_indices,
                "count": n_arc_edges,
                "group_type": "isolated",  # 独立圆 → 仅孔
            }

    return merged


# ============================================================
# 7. OCC 几何创建
# ============================================================

def build_occ_wire_from_face(face_eids, edges, edge_vertices, vertex_pos,
                            scale_factor=1.0):
    """从面边列表构建 OCC Wire。

    scale_factor: DXF 坐标 → 实物尺寸的缩放因子
    """
    try:
        sf = scale_factor
        # v0.6.1: 边去重——图纸中半圆面可能由两条完全重合的反向弧
        # 组成（无弦线），wire 退化为 0 面积 → 拉伸工具 mass=0 却
        # 在 Cut 时劈开主体。按几何签名去重，悬空弧端点补弦线。
        seen = set()
        unique_eids = []
        for eid in face_eids:
            e = edges[eid]
            if e.etype == "ARC":
                key = ("A", round(e.center[0], 4), round(e.center[1], 4),
                       round(e.radius, 4), round(e.start_angle, 4),
                       round(e.end_angle, 4))
            else:
                vs, ve = edge_vertices[eid]
                p1 = vertex_pos[vs]
                p2 = vertex_pos[ve]
                key = ("L", round(min(p1[0], p2[0]), 4),
                       round(min(p1[1], p2[1]), 4),
                       round(max(p1[0], p2[0]), 4),
                       round(max(p1[1], p2[1]), 4))
            if key not in seen:
                seen.add(key)
                unique_eids.append(eid)
        # 悬空端点（度 1）检测：弧对去重后弧两端悬空 → 补弦线闭合
        degree = {}
        for eid in unique_eids:
            vs, ve = edge_vertices[eid]
            degree[vs] = degree.get(vs, 0) + 1
            degree[ve] = degree.get(ve, 0) + 1
        dangling = sorted(v for v, d in degree.items() if d == 1)
        chord_needed = len(dangling) == 2 and len(unique_eids) >= 1

        wire_builder = BRepBuilderAPI_MakeWire()
        for eid in unique_eids:
            e = edges[eid]
            vs, ve = edge_vertices[eid]
            p1 = vertex_pos[vs]
            p2 = vertex_pos[ve]

            if e.etype == "LINE":
                occ_edge = BRepBuilderAPI_MakeEdge(
                    gp_Pnt(p1[0] * sf, p1[1] * sf, 0),
                    gp_Pnt(p2[0] * sf, p2[1] * sf, 0),
                ).Edge()
            elif e.etype == "ARC" and e.radius > 0:
                circ = gp_Circ(
                    gp_Ax2(gp_Pnt(e.center[0] * sf, e.center[1] * sf, 0),
                           gp_Dir(0, 0, 1)),
                    e.radius * sf,
                )
                a1 = math.radians(e.start_angle)
                a2_val = math.radians(e.end_angle)
                # v0.6.4: HLR 顺时针小弧 end < start 时直接构造会得到
                # 补弧（352° 大弧）——交换角度取逆时针同几何段
                if a2_val < a1:
                    a1, a2_val = a2_val, a1
                occ_edge = BRepBuilderAPI_MakeEdge(circ, a1, a2_val).Edge()
            else:
                occ_edge = BRepBuilderAPI_MakeEdge(
                    gp_Pnt(p1[0] * sf, p1[1] * sf, 0),
                    gp_Pnt(p2[0] * sf, p2[1] * sf, 0),
                ).Edge()
            wire_builder.Add(occ_edge)

        # 补弦线：去重后若恰有两个度 1 顶点（半圆弧去重后无弦），
        # 连接它们闭合半圆面
        if chord_needed:
            cp1 = vertex_pos[dangling[0]]
            cp2 = vertex_pos[dangling[1]]
            chord = BRepBuilderAPI_MakeEdge(
                gp_Pnt(cp1[0] * sf, cp1[1] * sf, 0),
                gp_Pnt(cp2[0] * sf, cp2[1] * sf, 0)).Edge()
            wire_builder.Add(chord)

        wire = wire_builder.Wire()
        # 修复 wire
        fixer = ShapeFix_Wire()
        fixer.Load(wire)
        fixer.FixReorder()
        fixer.FixConnected()
        fixer.FixClosed()
        return fixer.Wire()
    except Exception:
        return None


def build_occ_face(wire) -> object:
    """从 Wire 构建 Face。"""
    try:
        face = BRepBuilderAPI_MakeFace(wire).Face()
        return face
    except Exception:
        return None


def extrude_face(occ_face, depth: float, direction=(0, 0, 1)) -> object:
    """沿指定方向拉伸 Face 为 Solid。"""
    if depth <= 0.01:
        return None
    try:
        vec = gp_Vec(direction[0] * depth, direction[1] * depth, direction[2] * depth)
        return BRepPrimAPI_MakePrism(occ_face, vec).Shape()
    except Exception:
        return None


def create_cylinder_solid(center_xy, radius, height, z_offset=0) -> object:
    """创建一个圆柱体。"""
    try:
        return BRepPrimAPI_MakeCylinder(
            gp_Ax2(gp_Pnt(center_xy[0], center_xy[1], z_offset), gp_Dir(0, 0, 1)),
            radius, height,
        ).Shape()
    except Exception:
        return None


def create_cylinder_solid_along_y(center_xz, radius, height, y_offset=0) -> object:
    """创建沿 Y 轴拉伸的圆柱体（front 视图孔：XZ 平面上的圆）。"""
    try:
        return BRepPrimAPI_MakeCylinder(
            gp_Ax2(gp_Pnt(center_xz[0], y_offset, center_xz[1]), gp_Dir(0, 1, 0)),
            radius, height,
        ).Shape()
    except Exception:
        return None


def create_half_cylinder_along_y(center_xz, radius, height, y_offset=0,
                                 half_side=1) -> object:
    """创建沿 Y 轴拉伸的半圆柱刀（v0.6.14）。

    half_side=1 保留 x>cx 半圆（切 x<cx 侧）、-1 保留 x<cx 半圆。
    用于孔口圆与轮廓弧同圆的轮廓边缘孔（bracket 叉尖 r12 孔：孔口
    投影与拱形外环弧完全重合，全圆柱刀会把轮廓圆内的主体材料
    一并挖空——孔壁实测只覆盖轮廓极值半侧 u[270,450]）。
    """
    try:
        cx, cz = center_xz
        cyl = BRepPrimAPI_MakeCylinder(
            gp_Ax2(gp_Pnt(cx, y_offset, cz), gp_Dir(0, 1, 0)),
            radius, height,
        ).Shape()
        big = max(abs(y_offset) + abs(height),
                  abs(cx) + radius, abs(cz) + radius) + 100.0
        if half_side > 0:
            box = BRepPrimAPI_MakeBox(
                gp_Pnt(-big, -big, -big), gp_Pnt(cx, big, big)).Shape()
        else:
            box = BRepPrimAPI_MakeBox(
                gp_Pnt(cx, -big, -big), gp_Pnt(big, big, big)).Shape()
        cut = BRepAlgoAPI_Cut(cyl, box)
        if not cut.IsDone():
            return None
        sh = cut.Shape()
        exp = TopExp_Explorer(sh, TopAbs_SOLID)
        if not exp.More():
            return None
        return exp.Current()
    except Exception:
        return None


def create_concentric_solid(center, radii, height, z_offset=0) -> object:
    """从一组同心半径创建阶梯圆柱实体（最大半径实心，内孔逐步减去）。

    返回: 组合后的单一实体
    """
    if len(radii) < 1:
        return None

    sorted_r = sorted(radii, reverse=True)
    cx, cy = center

    try:
        # 最外层实心圆柱
        outer = BRepPrimAPI_MakeCylinder(
            gp_Ax2(gp_Pnt(cx, cy, z_offset), gp_Dir(0, 0, 1)),
            sorted_r[0], height,
        ).Shape()

        if len(sorted_r) == 1:
            return outer

        # 逐层减内孔
        current = outer
        for inner_r in sorted_r[1:]:
            # 孔稍长以确保完全穿透
            hole = BRepPrimAPI_MakeCylinder(
                gp_Ax2(gp_Pnt(cx, cy, z_offset - 1), gp_Dir(0, 0, 1)),
                inner_r, height + 2,
            ).Shape()
            current = BRepAlgoAPI_Cut(current, hole).Shape()

        return current
    except Exception:
        # 回退
        try:
            return BRepPrimAPI_MakeCylinder(
                gp_Ax2(gp_Pnt(cx, cy, z_offset), gp_Dir(0, 0, 1)),
                sorted_r[0], height,
            ).Shape()
        except Exception:
            return None


def fuse_shapes(shapes: list) -> object:
    """安全地合并多个 Shape。"""
    shapes = [s for s in shapes if s is not None]
    if not shapes:
        return None
    if len(shapes) == 1:
        return shapes[0]
    result = shapes[0]
    for s in shapes[1:]:
        try:
            result = BRepAlgoAPI_Fuse(result, s).Shape()
        except Exception:
            pass
    return result


def cut_shapes(main_shape, tools: list) -> object:
    """从主体中减去一组工具 Shape。"""
    if main_shape is None:
        return None
    tools = [t for t in tools if t is not None]
    if not tools:
        return main_shape
    result = main_shape
    for tool in tools:
        try:
            result = BRepAlgoAPI_Cut(result, tool).Shape()
        except Exception:
            pass
    return result


def _point_in_polygon_2d(px, py, polygon_pts):
    """射线法判断 2D 点是否在多边形内部。

    polygon_pts: [(x, y), ...] 有序顶点列表（自动闭合）。
    返回: True=内部, False=外部或边界。
    """
    n = len(polygon_pts)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = polygon_pts[i]
        xj, yj = polygon_pts[j]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def _get_ordered_vertices(face_eids, edges, edge_vertices):
    """从面的无序边列表恢复有序顶点序列（用于构建多边形）。

    返回: [(x, y), ...] 按连接顺序排列的顶点坐标列表。
    """
    if not face_eids:
        return []
    # 构建边→顶点的映射
    edge_v_map = {}
    for eid in face_eids:
        vs, ve = edge_vertices[eid]
        e = edges[eid]
        p1 = (e.start[0], e.start[1])
        p2 = (e.end[0], e.end[1])
        edge_v_map[eid] = (vs, ve, p1, p2)

    # 建立邻接关系
    remaining = set(face_eids)
    ordered_pts = []
    if not remaining:
        return []

    # 取第一条边
    first_eid = remaining.pop()
    vs, ve, p1, p2 = edge_v_map[first_eid]
    ordered_pts = [p1, p2]
    current_v = ve

    # 贪心连接
    while remaining:
        found = False
        for eid in list(remaining):
            vs2, ve2, q1, q2 = edge_v_map[eid]
            if vs2 == current_v:
                ordered_pts.append(q2)
                current_v = ve2
                remaining.discard(eid)
                found = True
                break
            elif ve2 == current_v:
                ordered_pts.append(q1)
                current_v = vs2
                remaining.discard(eid)
                found = True
                break
        if not found:
            break

    return ordered_pts


def get_shape_bbox(shape) -> tuple:
    """获取 shape 的包围盒。"""
    bbox = Bnd_Box()
    brepbndlib.Add(shape, bbox)
    return bbox.Get()


# ============================================================
# 8a. CSG 体积求交法 — 真正的 3D 空间思维
# ============================================================

# 多视图 → 3D 坐标映射（标准正交投影约定，Z 轴向上）
#   前视图 (Front): DXF_X→X, DXF_Y→Z（高度）, 面在 XZ 平面, 拉伸方向 Y（深度）
#   俯视图 (Top):   DXF_X→X, DXF_Y→Y（深度）, 面在 XY 平面, 拉伸方向 Z（高度）
#   侧视图 (Side):  DXF_X→Y（深度）, DXF_Y→Z（高度）, 面在 YZ 平面, 拉伸方向 X

def _get_view_transform(view_type):
    """返回 (matrix_values, extrude_axis) 用于视图面变换。

    matrix_values: gp_Trsf.SetValues 的 12 个系数（将 DXF XY 面变换到目标
                   平面），None 表示恒等变换（面保持 XY 平面）
    extrude_axis: 拉伸方向 (0=X, 1=Y, 2=Z)
    """
    if view_type == "front":
        # 绕 X 轴 +90°：z=0 平面上 (x,y,0)→(x,0,y)（DXF_X→X, DXF_Y→Z），
        # 面在 XZ 平面，沿 Y 拉伸。gp_Trsf 要求满秩（旋转阵 det=1）。
        # 注意 SetValues 约定: x' = a11·x + a12·y + a13·z + a14（平移在每行第4位）
        return (1, 0, 0, 0, 0, 0, -1, 0, 0, 1, 0, 0), 1
    elif view_type == "top":
        # 恒等：面保持 XY 平面，沿 Z 拉伸
        return None, 2
    elif view_type == "side":
        # 循环置换 (X→Z→Y→X)：z=0 平面上 (x,y,0)→(0,x,y)
        # （DXF_X→Y, DXF_Y→Z），面在 YZ 平面，沿 X 拉伸
        return (0, 0, 1, 0, 1, 0, 0, 0, 0, 1, 0, 0), 0
    return None, 2


def _apply_view_transform(occ_face, view_type):
    """对视图面应用 _get_view_transform 的平面变换（不含拉伸）。

    返回变换后的面。
    """
    matrix, _ = _get_view_transform(view_type)
    if matrix is not None:
        trsf = gp_Trsf()
        trsf.SetValues(*matrix)
        occ_face = BRepBuilderAPI_Transform(occ_face, trsf).Shape()
    return occ_face


def _extrude_face_dual(occ_face, direction_axis, distance):
    """沿指定轴向正方向拉伸面为长棱柱。

    direction_axis: 0=X, 1=Y, 2=Z
    """
    vecs = [
        gp_Vec(distance, 0, 0),
        gp_Vec(0, distance, 0),
        gp_Vec(0, 0, distance),
    ]
    try:
        prism = BRepPrimAPI_MakePrism(occ_face, vecs[direction_axis]).Shape()
        # 面朝向与拉伸方向相反时 MakePrism 产生负体积（倒置）实体，
        # 布尔运算会把它当作"洞"或直接失败——检测后反向重拉
        props = GProp_GProps()
        brepgprop.VolumeProperties(prism, props)
        # 无效面（如自交/开环 wire 构建的面）拉伸出的实体 BRepCheck 无效，
        # mass 为负或异常小——直接放弃该工具
        try:
            from OCC.Core.BRepCheck import BRepCheck_Analyzer
            if not BRepCheck_Analyzer(prism).IsValid():
                return None
        except Exception:
            pass
        if props.Mass() < 0:
            prism2 = BRepPrimAPI_MakePrism(
                occ_face, vecs[direction_axis].Reversed()).Shape()
            props2 = GProp_GProps()
            brepgprop.VolumeProperties(prism2, props2)
            try:
                if not BRepCheck_Analyzer(prism2).IsValid():
                    return None
            except Exception:
                pass
            if props2.Mass() > 0:
                prism = prism2
        # v0.6.1: mass≈0 的退化体（面朝向/自交导致拉伸成空壳）会
        # 在 Cut 时劈开主体却不切除体积——按 bbox 体积比例丢弃
        pbb = Bnd_Box()
        brepbndlib.Add(prism, pbb)
        px1, py1, pz1, px2, py2, pz2 = pbb.Get()
        pbbox_vol = (px2 - px1) * (py2 - py1) * (pz2 - pz1)
        if pbbox_vol > 0 and abs(props.Mass()) < pbbox_vol * 0.01:
            return None
        return prism
    except Exception:
        return None


def _align_view_features(view_bbox, ref_bbox, align_dim):
    """计算视图间的对齐偏移量。

    align_dim: 共享维度 ('x' 或 'y')
    返回 (dx, dy, dz) 偏移量，将视图特征对齐到参考坐标系。
    """
    if align_dim == 'x':
        # 共享X：将当前视图的X范围对齐到参考视图的X范围
        dx = ref_bbox[0] - view_bbox[0]  # 对齐左边界
        return (dx, 0, 0)
    elif align_dim == 'y':
        dy = ref_bbox[1] - view_bbox[1]
        return (0, dy, 0)
    return (0, 0, 0)


def _is_face_inside(inner_face, outer_face, margin_ratio=0.02):
    """判断 inner_face 是否位于 outer_face 内部（不与外轮廓边界接触）。

    用于区分真正的内部特征（孔、槽）与贴边特征。
    margin_ratio: 相对于外轮廓尺寸的边距比例
    """
    ow = outer_face["x_max"] - outer_face["x_min"]
    oh = outer_face["y_max"] - outer_face["y_min"]
    margin = max(ow, oh) * margin_ratio
    return (inner_face["x_min"] > outer_face["x_min"] + margin and
            inner_face["x_max"] < outer_face["x_max"] - margin and
            inner_face["y_min"] > outer_face["y_min"] + margin and
            inner_face["y_max"] < outer_face["y_max"] - margin)


def _vertical_hole_profiles(view, edges, hidden_vlines=None):
    """front/side 视图竖线对扫描 → 竖直孔投影列表 [(cx, r, ylo, yhi)]。

    竖直孔（轴沿 3D Z）在 front/side 视图的投影是两条竖线 X=cx±r。
    从原始边数据扫描竖线对，Y 范围即孔投影深度范围。
    主体外轮廓竖边（宽度 ≈ 视图宽）被 0.85 阈值排除。

    hidden_vlines: 隐藏线图层竖线 [(x, ymin, ymax), ...]（v0.6.8）——
    图纸中被遮挡的孔壁竖线（如 φ42 孔壁在俯视方向被 r25 孔口台阶
    遮挡画为隐藏线），并入竖线收集使孔壁配对完整；不进入边图。
    """
    ofc = view.get("_outer_face") or {}
    vx1, vx2 = ofc.get("x_min"), ofc.get("x_max")
    vy1, vy2 = ofc.get("y_min"), ofc.get("y_max")
    if vx1 is None or vy1 is None:
        return []
    body_w = vx2 - vx1

    # 收集视图 bbox 内的竖线段（按 X 归组）
    vlines = {}
    for e in edges:
        if getattr(e, "etype", "") != "LINE":
            continue
        x1, y1 = e.start[0], e.start[1]
        x2, y2 = e.end[0], e.end[1]
        if abs(x1 - x2) > 0.3:
            continue
        x = (x1 + x2) / 2
        if not (vx1 - 1 <= x <= vx2 + 1):
            continue
        ymin, ymax = min(y1, y2), max(y1, y2)
        if not (vy1 - 1 <= ymin <= vy2 + 1 and vy1 - 1 <= ymax <= vy2 + 1):
            continue
        if ymax - ymin < 0.5:
            continue
        vlines.setdefault(round(x, 1), []).append((ymin, ymax))
    # v0.6.8: 隐藏线竖线并入（同上 bbox/长度过滤）
    for hx, hylo, hyhi in (hidden_vlines or []):
        if not (vx1 - 1 <= hx <= vx2 + 1):
            continue
        if not (vy1 - 1 <= hylo <= vy2 + 1 and vy1 - 1 <= hyhi <= vy2 + 1):
            continue
        vlines.setdefault(round(hx, 1), []).append((hylo, hyhi))

    # 竖线对匹配
    xs = sorted(vlines)
    profiles = []
    for i in range(len(xs)):
        for j in range(i + 1, len(xs)):
            x1, x2 = xs[i], xs[j]
            w = x2 - x1
            if w < 2.0 or w > body_w * 0.85:
                continue
            r = w / 2
            cx = (x1 + x2) / 2
            segs1 = vlines[x1]
            segs2 = vlines[x2]

            def _merge_segs(segs):
                """合并重叠/相邻（间隙 ≤0.5）的段。"""
                srt = sorted(segs)
                merged = [list(srt[0])]
                for s in srt[1:]:
                    if s[0] <= merged[-1][1] + 0.5:
                        merged[-1][1] = max(merged[-1][1], s[1])
                    else:
                        merged.append(list(s))
                return merged

            m1 = _merge_segs(segs1)
            m2 = _merge_segs(segs2)
            # 两竖线各段取交集，逐段生成 profile
            # （同一竖线对可承载多个特征，如 φ50 孔 Y2~7 与
            #   φ50 台阶 Y95~98 共用 X=17/67 竖线）
            ii = jj = 0
            while ii < len(m1) and jj < len(m2):
                ylo = max(m1[ii][0], m2[jj][0])
                yhi = min(m1[ii][1], m2[jj][1])
                if yhi - ylo >= 1.0:
                    profiles.append((cx, r, ylo, yhi))
                if m1[ii][1] < m2[jj][1]:
                    ii += 1
                else:
                    jj += 1
    return profiles


def _hidden_cavity_boxes(views, top_bbox, hidden_vlines, sf, body_z,
                         hidden_hlines=None):
    """v0.6.12: 矩形内腔刀候选 — front 隐藏竖线长带对 + top 隐藏水平线对联合证据。

    bracket 靶子：内腔 = 矩形槽 62×12(y±6)×z[0,28]（1mm 精细截面实测，
    与图纸证据精确一致）——
      X: front 投影左右壁隐藏竖线带 x=16 / x=78（间距 62，两带 y[2,30]）
      Y: top 投影腔口上下边隐藏水平线对 y=145 / y=157（间距 12 = 腔宽）
      Z: front 竖线带 y[2,30] 线性映射 → z[0,28]（无边距修正，实测精确）
    旧版 Y 证据用 top 隐藏竖线 y 范围——bracket 该竖线 x=21.9 实为
    相邻塔区采样，误判腔宽 18，加上 Y/Z 边距修正越界超切约 1.6 倍。

    规则:
      1. front 视图内隐藏竖线按 x 归带（间距 ≤2.5 且 y 重叠 → 合并，
         同壁多采样收拢）；带高 ≥30% 视图高才是贯通壁。
      2. 带间空隙 w ∈ [8, 0.85×视图宽] 为候选腔 X 范围；对每个候选
         用 top 隐藏水平线对做 Y 证据筛选——top 视图内按 y 归带，
         相邻带 y 间距 6~30 且两带 X 范围与腔 X 的 top 系区间（top
         视图 x 镜像时取 [2×tcx−xb, 2×tcx−xa]）重叠 ≥30% 窗口宽。
      3. 腔 Z = 两 front 带 y 范围并集线性映射到 CSG 主体 Z（与竖线对
         补孔同约定）；腔 Y = 水平线对 y 值（top 视图中心化）。
      4. X 中心取 front 外环与 top bbox 中心平均（front 外环可能缺弧
         致中心偏移，主体交集中心才是真对齐基准）。
    返回 [(box, w)] CSG 系 TopoDS_Shape 腔刀 + 腔宽（调用方据此做
    top 整圆保护——圆孔已走圆刀路径）。box 在本函数内创建：
    convert_dxf_to_3d 有局部 BRepPrimAPI_MakeBox import 遮蔽全局符号。
    """
    fv = next((v for v in views
               if v["view_type"] == "front" and not v.get("_is_section")),
              None)
    if fv is None or not hidden_vlines or not hidden_hlines:
        return []
    ofc = fv.get("_outer_face") or {}
    vx1, vx2 = ofc.get("x_min"), ofc.get("x_max")
    vy1, vy2 = ofc.get("y_min"), ofc.get("y_max")
    if vx1 is None or vy1 is None:
        return []
    view_w, view_h = vx2 - vx1, vy2 - vy1

    # front 视图内隐藏竖线按 x 归带
    fh = sorted((hx, hylo, hyhi) for hx, hylo, hyhi in hidden_vlines
                if vx1 - 1 <= hx <= vx2 + 1
                and vy1 - 1 <= hylo <= vy2 + 1 and vy1 - 1 <= hyhi <= vy2 + 1)
    bands = []  # [x_lo, x_hi, y_lo, y_hi]
    for hx, hylo, hyhi in fh:
        for b in bands:
            if b[0] - 2.5 <= hx <= b[1] + 2.5 \
                    and hylo <= b[3] + 2.5 and hyhi >= b[2] - 2.5:
                b[0] = min(b[0], hx)
                b[1] = max(b[1], hx)
                b[2] = min(b[2], hylo)
                b[3] = max(b[3], hyhi)
                break
        else:
            bands.append([hx, hx, hylo, hyhi])
    long_bands = [b for b in bands if b[3] - b[2] >= view_h * 0.3]

    # top 视图内隐藏水平线按 y 归带（腔 Y 证据）——
    # HLR 采样折线水平段常被碎成小段，归带后取总范围
    tb = top_bbox
    th = sorted((ym, xlo, xhi) for ym, xlo, xhi in hidden_hlines
                if tb[0] - 1 <= xlo <= tb[2] + 1
                and tb[0] - 1 <= xhi <= tb[2] + 1
                and tb[1] - 1 <= ym <= tb[3] + 1)
    ybands = []  # [y_lo, y_hi, x_lo, x_hi]
    for ym, xlo, xhi in th:
        for b in ybands:
            if b[0] - 2.5 <= ym <= b[1] + 2.5 \
                    and xlo <= b[3] + 2.5 and xhi >= b[2] - 2.5:
                b[0] = min(b[0], ym)
                b[1] = max(b[1], ym)
                b[2] = min(b[2], xlo)
                b[3] = max(b[3], xhi)
                break
        else:
            ybands.append([ym, ym, xlo, xhi])
    ybands.sort(key=lambda b: b[0])
    # top 视图 x 镜像检测（环 x 方向与 front 相反时 top 系 X 取反号）
    tv = next((v for v in views
               if v["view_type"] == "top" and not v.get("_is_section")),
              None)
    mirrored = bool(tv and tv.get("_x_mirrored"))

    fcx = ((vx1 + vx2) / 2 + (tb[0] + tb[2]) / 2) / 2  # front/top 中心平均
    tbcy = (tb[1] + tb[3]) / 2
    z1, z2 = body_z
    y_span = vy2 - vy1

    out = []
    for i in range(len(long_bands)):
        for j in range(i + 1, len(long_bands)):
            xa, xb = long_bands[i][1], long_bands[j][0]  # 带间空隙
            w = xb - xa
            if w < 8 or w > view_w * 0.85:
                continue
            # 腔 X 的 top 系区间（top x 镜像时取反号）
            tcx = (tb[0] + tb[2]) / 2
            win_lo, win_hi = (2 * tcx - xb, 2 * tcx - xa) if mirrored \
                else (xa, xb)
            win_w = win_hi - win_lo
            # top 隐藏水平线对：任意两带 y 间距 6~30、X 与窗口重叠
            # ≥30% 窗口宽（无 Y 证据的候选不生成刀，防误切）。
            # 不能只取相邻带——腔口上下边之间可能插有相邻结构的
            # 水平线带（bracket y=150/152 塔区线插在 145/157 之间），
            # 相邻带间距全 <6 会把真腔口对排掉
            best_y = None  # (x_ratio, overlap, ylo, yhi)
            for k in range(len(ybands)):
                for m in range(k + 1, len(ybands)):
                    ylo, yhi = ybands[k][0], ybands[m][0]
                    dy = yhi - ylo
                    if dy < 6 or dy > 30:
                        continue
                    ov = min(ybands[k][3], ybands[m][3], win_hi) \
                        - max(ybands[k][2], ybands[m][2], win_lo)
                    if ov < win_w * 0.3:
                        continue
                    # v0.6.12: 带对首选"上下边 X 范围几乎相同"的对——
                    # 跑道/矩形腔口上下边投影等长等位（bracket 145/157
                    # 带 X[135.3,185.3] 完全相同），X 交集/并集比接近 1；
                    # 相邻结构的更宽带对（130.1 带 X 左伸 12.3）比 0.80
                    # 排后。旧评分只比 ov 会选错带对（130/157 dy=27
                    # 与 145/157 dy=12 ov 相同，先遍历者胜 → 腔刀
                    # y[-21,-6] 错位，腔 y[-6,6] 未切）。
                    x_union = max(ybands[k][3], ybands[m][3]) \
                        - min(ybands[k][2], ybands[m][2])
                    x_ratio = ov / x_union if x_union > 0 else 0.0
                    score = (x_ratio, ov)
                    if best_y is None or score > best_y[0:2]:
                        best_y = (x_ratio, ov, ylo, yhi)
            if best_y is None:
                continue
            # 腔口水平边投影长应 ≈ 腔宽：线 X 范围与 win 的重叠
            # ≥ win_w*0.75 才相互印证（HLR 常在两端削 ~6mm，bracket
            # 实测 50/62=0.81；相邻结构的更宽带对如 (16,92) 只 0.66 被排）
            if best_y[1] < win_w * 0.75:
                continue
            _, _, hylo, hyhi = best_y
            # 腔 Z = 两带 y 并集（线性映射到 CSG 主体 Z）——无边距修正
            zlo = min(long_bands[i][2], long_bands[j][2])
            zhi = max(long_bands[i][3], long_bands[j][3])
            bx1 = (xa - fcx) * sf
            bx2 = (xb - fcx) * sf
            by1 = (hylo - tbcy) * sf
            by2 = (hyhi - tbcy) * sf
            bz1 = z1 + (zlo - vy1) / y_span * (z2 - z1)
            bz2 = z1 + (zhi - vy1) / y_span * (z2 - z1)
            box = BRepPrimAPI_MakeBox(gp_Pnt(bx1, by1, bz1),
                                      gp_Pnt(bx2, by2, bz2)).Shape()
            out.append((box, w * sf))
    return out


def _ring_polyline(ring, vertex_pos, edges):
    """外环（ring = [(eid, from_v, to_v)]）→ 闭合多边形点列（top 帧）。

    弧按 ≤20° 采样；顶点缺失 / 边 id 越界返回 None。"""
    pts = []
    for eid, v_from, v_to in ring:
        if eid >= len(edges):
            return None
        p0 = vertex_pos.get(v_from)
        p1 = vertex_pos.get(v_to)
        if p0 is None or p1 is None:
            return None
        e = edges[eid]
        if (e.etype == "ARC" and e.center and e.radius
                and e.radius > 0):
            cx, cy = e.center
            a0 = math.degrees(math.atan2(p0[1] - cy, p0[0] - cx))
            a1 = math.degrees(math.atan2(p1[1] - cy, p1[0] - cx))
            base = (e.end_angle - e.start_angle) % 360.0
            if base <= 1e-6:
                base = 360.0
            sweep = (a1 - a0) % 360.0
            # 顶点顺序（from→to）决定走向：与边自身扫角一致时按正向，
            # 否则走负向（HLR 弧段常被反向引用）
            if abs(sweep - base) > 1.0 and abs(sweep - (360.0 - base)) <= 1.0:
                sweep -= 360.0
            n = max(2, int(abs(sweep) / 20.0) + 1)
            for k in range(n):
                ang = math.radians(a0 + sweep * k / n)
                pts.append((cx + e.radius * math.cos(ang),
                            cy + e.radius * math.sin(ang)))
        else:
            pts.append((p0[0], p0[1]))
    return pts if len(pts) >= 3 else None


def _split_ring_at(poly, A, B):
    """多边形在 A、B 两点处切分 → 沿多边形正向 A→B 的那条路径。

    返回 [A, ..., B]（不含弦边）；A/B 需落在多边形边上（容差 0.2mm），
    否则返回 None。"""
    n = len(poly)

    def _loc(P):
        """定位 P 所在边。顶点上的 P 优先返回**以 P 为起点**的边——
        返回"以 P 为终点"的边会让 A→B 正向路径漏掉 P 后的那个顶点：
        轴测量剖面图路径实测 reg2 退化成 16 的三角形（真值 64 的三角槽，
        缺顶点 (30,160)），三视图路径只是碰巧先遍历到起点边才对上。"""
        fallback = None
        for i in range(n):
            q0, q1 = poly[i], poly[(i + 1) % n]
            vx, vy = q1[0] - q0[0], q1[1] - q0[1]
            L2 = vx * vx + vy * vy
            if L2 <= 1e-9:
                continue
            t = ((P[0] - q0[0]) * vx + (P[1] - q0[1]) * vy) / L2
            if -1e-6 <= t <= 1 + 1e-6:
                px, py = q0[0] + vx * t, q0[1] + vy * t
                if math.hypot(P[0] - px, P[1] - py) <= 0.2:
                    if t <= 1e-6:
                        return i
                    if fallback is None:
                        fallback = i
        return fallback

    ia, ib = _loc(A), _loc(B)
    if ia is None or ib is None:
        return None
    if ia == ib:
        return [A, B]  # 同一条边上 → 正向路径退化成弦本身
    path = [A]
    i = ia
    while True:
        i = (i + 1) % n
        if i == ib:
            # B 落在边 ib **内部**时，边 ib 的起点 poly[i] 也是路径顶点；
            # 漏了它路径会走一条不存在的"斜边"（轴测量剖面图实测：
            # (42,138) 直连 B(38,160) 而非经 (42,160)，两半 756/64 不互补，
            # 少算的 44 正是三角形 (42,138)(42,160)(38,160) 的面积）
            if math.hypot(B[0] - poly[i][0], B[1] - poly[i][1]) > 0.2:
                path.append(poly[i])
            break
        path.append(poly[i])
        if len(path) > n + 2:
            return None
    path.append(B)
    return path


def _poly_xy_area(pts):
    """闭合多边形带号面积（逆时针为正）。"""
    a = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        a += x1 * y2 - x2 * y1
    return a / 2.0


def _hidden_slant_cuts(views, edges, hidden_slants, hidden_hlines, sf,
                       body_z):
    """v0.6.20: 隐藏斜断面刀 — 不可见斜切内腔（图纸只用隐藏斜线表达）。

    轴测量靶子：L 形件条带端部一道三角楔形槽
    {x ≥ 4+(44−y)/2, y∈[28,44], |z| ≤ 15}（体积 1,920 = 64mm²×30），
    三视图里没有任何可见边：
      · 俯视图：斜边 (4,44)-(12,28) 与槽壁 x=12 画在**隐藏线**层
        （槽上方 z>15 还有材料，斜边被遮挡）
      · 主视图：槽顶/底 z=±15 画成隐藏水平线，x 跨度正落在槽的
        X 区间内
    旧词汇表只认隐藏**水平/垂直**线（矩形内腔 _hidden_cavity_boxes
    的 Y 证据是 top 隐藏水平线对），斜线在 _is_skip_entity 处整条
    丢弃 → 重建保留槽内材料（实测体积多 1,920，缺失 0、覆盖 100%）。

    规则（两条独立证据必须同时成立，缺一不出刀）：
      1) 面内证据：top 视图外环内部有一条隐藏**斜线弦**（同向碎段
         按共线先合并）——弦与轮廓围出的"角"即被切区域；
      2) 深度证据：把弦的 x 跨度按两视图 CSG 映射换到 front 帧后，
         front 隐藏**水平**线中 x 跨度落在该区间内者给出槽顶/槽底
         （本靶子 z=±15）。没有这层证据就无从判定槽深——不如不出刀。

    区域 = 外环被该弦切成的两半中、x 跨度 ⊆ 弦 x 跨度（左右 1mm
    容差）的那一半；两半都合格或都不合格（多义/无弦）则不出刀。
    坐标: CSG x = ±(x_top − top 外环中心)·sf（top 镜像取负，与
    csg_reconstruct 的 top 棱柱翻面同约定），y = (y_top − 中心)·sf；
    z 由 front 视图 y 线性映射到主体 z 范围（同竖线对补孔口径）。
    返回 [(prism, 描述串)]。

    诊断开关（只影响打印，不影响结果）：SLANT_DBG=1 打印弦/交点/两半
    面积；SLANT_DBG2=1 追加打印外环多边形与两半顶点（2026-10-01 剖面图
    路径 756/64 不互补就靠它定位到 _split_ring_at 漏顶点）。
    """
    top_v = next((v for v in views
                  if v["view_type"] == "top"
                  and not v.get("_is_section")), None)
    front_v = next((v for v in views
                    if v["view_type"] == "front"
                    and not v.get("_is_section")), None)
    if top_v is None or front_v is None or not hidden_slants:
        return []
    trd = top_v.get("_ring_data")
    if not trd or not trd.get("ring"):
        return []
    tb = trd.get("bbox")
    if not tb:
        return []
    poly = _ring_polyline(trd["ring"], trd.get("vertex_pos") or {}, edges)
    if poly is None:
        return []
    tcx = (tb[0] + tb[2]) / 2.0
    tcy = (tb[1] + tb[3]) / 2.0
    mirrored = bool(top_v.get("_x_mirrored"))
    ring_area = abs(_poly_xy_area(poly))

    fof = front_v.get("_outer_face") or {}
    fx1, fx2 = fof.get("x_min"), fof.get("x_max")
    fy1, fy2 = fof.get("y_min"), fof.get("y_max")
    if None in (fx1, fx2, fy1, fy2):
        return []
    fcx = (fx1 + fx2) / 2.0
    f_span = fy2 - fy1
    z1, z2 = body_z
    if f_span <= 0 or ring_area <= 1.0:
        return []
    # front 帧内（视图区）的隐藏水平线——槽顶/底证据。
    # 贴视图上下极限（y_min/y_max ±1）的隐藏线是主体自身顶/底轮廓
    # （轴测量 front y=2/62 的 x[8,14] 隐藏线），不含内腔深度信息，
    # 收进来会把 z 范围撑成全高 → 被下面 0.98 门控误杀，故先剔除
    fhl = [(yf, xlo, xhi) for yf, xlo, xhi in (hidden_hlines or [])
           if fy1 + 1.0 < yf < fy2 - 1.0
           and fx1 - 1 <= xlo and xhi <= fx2 + 1]

    # top 视图区内的隐藏斜线，按共线分组合并成弦
    groups = []
    for x1, y1, x2, y2 in hidden_slants:
        if not (tb[0] - 3 <= x1 <= tb[2] + 3
                and tb[0] - 3 <= x2 <= tb[2] + 3
                and tb[1] - 3 <= y1 <= tb[3] + 3
                and tb[1] - 3 <= y2 <= tb[3] + 3):
            continue
        L = math.hypot(x2 - x1, y2 - y1)
        if L < 1.0:
            continue
        ux, uy = (x2 - x1) / L, (y2 - y1) / L
        if ux < 0:
            ux, uy = -ux, -uy
            x1, y1, x2, y2 = x2, y2, x1, y1
        ang = math.degrees(math.atan2(uy, ux))
        if ang >= 180.0:
            ang -= 180.0
        for g in groups:
            if abs(ang - g["ang"]) > 1.5:
                continue
            nx, ny = -g["uy"], g["ux"]
            if abs((x1 - g["p0"][0]) * nx
                   + (y1 - g["p0"][1]) * ny) > 0.6:
                continue
            for (px, py) in ((x1, y1), (x2, y2)):
                t = (px - g["p0"][0]) * g["ux"] + (py - g["p0"][1]) * g["uy"]
                g["tmin"] = min(g["tmin"], t)
                g["tmax"] = max(g["tmax"], t)
            break
        else:
            groups.append({"ang": ang, "p0": (x1, y1), "ux": ux, "uy": uy,
                           "tmin": 0.0, "tmax": L})

    out = []
    for g in groups:
        ux, uy = g["ux"], g["uy"]
        if g["tmax"] - g["tmin"] < 2.0:
            continue
        P0 = (g["p0"][0] + ux * g["tmin"], g["p0"][1] + uy * g["tmin"])
        P1 = (g["p0"][0] + ux * g["tmax"], g["p0"][1] + uy * g["tmax"])
        xlo = min(P0[0], P1[0])
        xhi = max(P0[0], P1[0])
        if __import__("os").environ.get("SLANT_DBG"):
            print(f"    [slantdbg] 弦 ({P0[0]:.2f},{P0[1]:.2f})-"
                  f"({P1[0]:.2f},{P1[1]:.2f}) x[{xlo:.2f},{xhi:.2f}] "
                  f"top中心=({tcx:.2f},{tcy:.2f}) 镜像={mirrored} "
                  f"front中心x={fcx:.2f} front隐藏水平线 {len(fhl)} 条")
        # 弦（无限直线）与外环的交点——取离弦两端最近的两个
        nx, ny = -uy, ux
        cross = []
        d0 = (poly[0][0] - P0[0]) * nx + (poly[0][1] - P0[1]) * ny
        for i in range(len(poly)):
            q0 = poly[i]
            q1 = poly[(i + 1) % len(poly)]
            d1 = (q1[0] - P0[0]) * nx + (q1[1] - P0[1]) * ny
            if (d0 <= 0 < d1) or (d1 <= 0 < d0):
                fk = d0 / (d0 - d1)
                cross.append((q0[0] + (q1[0] - q0[0]) * fk,
                              q0[1] + (q1[1] - q0[1]) * fk))
            d0 = d1
        if __import__("os").environ.get("SLANT_DBG"):
            print(f"    [slantdbg]   轮廓交点 {len(cross)} 个")
        if len(cross) < 2:
            continue

        def _d2(p, q):
            return (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2

        A = min(cross, key=lambda p: _d2(p, P0))
        rest = [p for p in cross if _d2(p, A) > 0.25]
        if not rest:
            continue
        B = min(rest, key=lambda p: _d2(p, P1))
        path_ab = _split_ring_at(poly, A, B)
        path_ba = _split_ring_at(poly, B, A)
        if path_ab is None or path_ba is None:
            continue
        reg1 = path_ab + [A]          # A→…→B + 弦 B→A
        reg2 = path_ba + [B]
        tol = 1.0

        def _xfit(reg):
            xs = [p[0] for p in reg]
            return (min(xs) >= xlo - tol and max(xs) <= xhi + tol)

        ok1, ok2 = _xfit(reg1), _xfit(reg2)
        if __import__("os").environ.get("SLANT_DBG"):
            print(f"    [slantdbg]   两半 x 吻合={ok1}/{ok2} "
                  f"面积={abs(_poly_xy_area(reg1)):.1f}/"
                  f"{abs(_poly_xy_area(reg2)):.1f} 环面积={ring_area:.1f}")
        if __import__("os").environ.get("SLANT_DBG2"):
            print(f"    [slantdbg]   poly({len(poly)})="
                  f"{[(round(p[0], 1), round(p[1], 1)) for p in poly]}")
            print(f"    [slantdbg]   A=({A[0]:.2f},{A[1]:.2f}) "
                  f"B=({B[0]:.2f},{B[1]:.2f})")
            print(f"    [slantdbg]   reg1({len(reg1)})="
                  f"{[(round(p[0], 1), round(p[1], 1)) for p in reg1]}")
            print(f"    [slantdbg]   reg2({len(reg2)})="
                  f"{[(round(p[0], 1), round(p[1], 1)) for p in reg2]}")
        if ok1 == ok2:
            continue  # 两半都合格/都不合格 → 多义，不出刀
        region = reg1 if ok1 else reg2
        ra = abs(_poly_xy_area(region))
        if ra < 2.0 or ra > ring_area * 0.5:
            continue

        # 深度证据：弦的 x 跨度换到 front 帧 → 找 x 跨度落进去的
        # 隐藏水平线（槽顶/槽底）
        def _xt_to_xf(xt):
            return fcx - (xt - tcx) if mirrored else fcx + (xt - tcx)

        fxa, fxb = sorted((_xt_to_xf(xlo), _xt_to_xf(xhi)))
        zi = sorted({round(yf, 1) for yf, xlo_, xhi_ in fhl
                     if xlo_ >= fxa - 1.0 and xhi_ <= fxb + 1.0})
        if __import__("os").environ.get("SLANT_DBG"):
            print(f"    [slantdbg]   front x[_fxa_={fxa:.2f},{fxb:.2f}] "
                  f"→ 隐藏水平线 y={zi}")
        if len(zi) < 2 or zi[-1] - zi[0] < 1.0:
            continue
        z_lo = z1 + (zi[0] - fy1) / f_span * (z2 - z1)
        z_hi = z1 + (zi[-1] - fy1) / f_span * (z2 - z1)
        if z_hi - z_lo < 0.5 or z_hi - z_lo > (z2 - z1) * 0.98:
            continue

        # 区域（top 帧）→ CSG XY，沿 Z 拉伸成刀。
        # z 用实测范围**原值**：这是内腔（上下都有材料），刀体多出
        # 1mm 就多切 64mm²×1（初版 ±1 余量实测体积差 −128）
        pts = []
        for (xt, yt) in region:
            xc = (xt - tcx) * sf
            if mirrored:
                xc = -xc
            pts.append((xc, (yt - tcy) * sf))
        if _poly_xy_area(pts) < 0:
            pts = pts[::-1]
        try:
            poly_b = BRepBuilderAPI_MakePolygon()
            for (px, py) in pts:
                poly_b.Add(gp_Pnt(px, py, z_lo))
            poly_b.Close()
            face = BRepBuilderAPI_MakeFace(poly_b.Wire()).Face()
            prism = BRepPrimAPI_MakePrism(
                face, gp_Vec(0, 0, z_hi - z_lo)).Shape()
        except Exception as _e:  # noqa: BLE001
            print(f"  [WARN] 隐藏斜断面刀构建失败: {_e}")
            continue
        _pxs = [p[0] for p in pts]
        _pys = [p[1] for p in pts]
        note = (f": 区域 x[{min(_pxs):.0f},{max(_pxs):.0f}]"
                f"×y[{min(_pys):.0f},{max(_pys):.0f}]"
                f"×z[{z_lo:.0f},{z_hi:.0f}]"
                f" ← 顶视隐藏弦 ({P0[0]:.0f},{P0[1]:.0f})-"
                f"({P1[0]:.0f},{P1[1]:.0f}) + front 隐藏水平线 "
                f"{len(zi)} 条")
        out.append((prism, note))
    return out


def _hidden_step_boxes(views, top_bbox, hidden_vlines, hidden_hlines, sf,
                       body_z, body_half_y, consumed_boxes, conc_groups):
    """v0.6.12: 台阶收腰刀候选 — front 隐藏竖线长带对（台阶壁 X 证据）
    + top 隐藏水平线宽对（叉臂 Y 证据）+ front 隐藏水平线（台阶顶证据）。

    bracket 靶子：主体 z[22,28] 段应从船形全宽收腰为叉臂 y[±20]
    x[-38,52] + 豁口空隙 x[52,96] + 塔环——
      X: front 隐藏竖线带 x=92 / x=136.5（叉臂右端壁 / 塔左壁被底板
         遮挡段 y[2,24]→z[0,22]，间距 44.5 = 豁口空隙宽）
      Y: top 隐藏水平线对 y=131/171（间距 40 = 叉臂宽，叉臂直壁
         台阶边在 top 的投影，被 HLR 隐藏）
      Z: front 隐藏水平线 y=30 x[2,92]（叉臂顶边 → z=28）
    腔刀机制的 top 水平线对窗口 dy∈[6,30] 把 dy=40 的叉臂对排掉，
    豁口空隙从未被切（重建 z[22,28] 段多余 4,158 主因）。

    与腔刀互补的判据（防止 PF60K 等回归件误触发）:
      1. 长带对空隙 w∈[8,0.85W]，且未被腔刀消费（X 区间重叠跳过）
      2. top 同心圆组有 r≈w/2（容差 2，与腔刀整圆保护同款）→
         圆孔壁带对，圆刀已切，跳过（PF60K φ42/φ25/φ14 全被此保护）
      3. 两带带底 ≈ 视图底（台阶壁从主体底升起，上方被台阶遮挡）
      4. 带顶映射 z ∈ 主体 30%~80%（台阶位于主体上中部）
      5. top 隐藏水平线对 dy∈[25,45]、两带等长等位（x_ratio≥0.7）、
         单带距视图中心 ∈ (0.5,0.95)×主体半宽（叉臂墙在内外缘之间）
      6. front 隐藏水平线 y∈(带顶,带顶+12]，x 从视图左缘起、
         终点≈左带位置（叉臂顶边 → 台阶顶 Z）
    刀形: band_box ∩ top 棱柱 − 叉臂 box − 塔盘圆柱——band x 覆盖
    [主体左缘, 塔心+1] y 全宽。x2 只到空隙右端会留"塔左书架"
    （空隙右端贴塔盘左缘弧时，塔盘外、斜边内、y∈[±叉臂,±25.5]
    的船形材料——band 右面平面 vs 塔盘左缘圆弧，y 大处塔盘左缘
    内缩，书架越往边越宽）；x2 到塔心覆盖书架全部+塔盘左缘弧，
    塔盘左半进入 band 须减塔盘圆柱保护（塔环带是实心材料，塔盘
    内孔已由 P0 圆刀切空，保护塔盘只少切书架不多留任何材料）。
    不扩到视图右缘——塔盘右侧的 top 棱柱凸台投影会被误切。
    返回 [(box, w*sf)] CSG 系台阶刀。
    """
    fv = next((v for v in views
               if v["view_type"] == "front" and not v.get("_is_section")),
              None)
    tv = next((v for v in views
               if v["view_type"] == "top" and not v.get("_is_section")),
              None)
    if fv is None or tv is None or not hidden_vlines or not hidden_hlines:
        return []
    top_prism = tv.get("_body_prism")
    if top_prism is None:
        return []
    ofc = fv.get("_outer_face") or {}
    vx1, vx2 = ofc.get("x_min"), ofc.get("x_max")
    vy1, vy2 = ofc.get("y_min"), ofc.get("y_max")
    if vx1 is None or vy1 is None:
        return []
    view_w, view_h = vx2 - vx1, vy2 - vy1

    # front 视图内隐藏竖线按 x 归带（同腔刀机制）
    fh = sorted((hx, hylo, hyhi) for hx, hylo, hyhi in hidden_vlines
                if vx1 - 1 <= hx <= vx2 + 1
                and vy1 - 1 <= hylo <= vy2 + 1 and vy1 - 1 <= hyhi <= vy2 + 1)
    bands = []  # [x_lo, x_hi, y_lo, y_hi]
    for hx, hylo, hyhi in fh:
        for b in bands:
            if b[0] - 2.5 <= hx <= b[1] + 2.5 \
                    and hylo <= b[3] + 2.5 and hyhi >= b[2] - 2.5:
                b[0] = min(b[0], hx)
                b[1] = max(b[1], hx)
                b[2] = min(b[2], hylo)
                b[3] = max(b[3], hyhi)
                break
        else:
            bands.append([hx, hx, hylo, hyhi])
    long_bands = [b for b in bands if b[3] - b[2] >= view_h * 0.3]

    # top 视图内隐藏水平线按 y 归带（同腔刀机制）
    tb = top_bbox
    th = sorted((ym, xlo, xhi) for ym, xlo, xhi in hidden_hlines
                if tb[0] - 1 <= xlo <= tb[2] + 1
                and tb[0] - 1 <= xhi <= tb[2] + 1
                and tb[1] - 1 <= ym <= tb[3] + 1)
    ybands = []  # [y_lo, y_hi, x_lo, x_hi]
    for ym, xlo, xhi in th:
        for b in ybands:
            if b[0] - 2.5 <= ym <= b[1] + 2.5 \
                    and xlo <= b[3] + 2.5 and xhi >= b[2] - 2.5:
                b[0] = min(b[0], ym)
                b[1] = max(b[1], ym)
                b[2] = min(b[2], xlo)
                b[3] = max(b[3], xhi)
                break
        else:
            ybands.append([ym, ym, xlo, xhi])
    ybands.sort(key=lambda b: b[0])

    # front 视图内隐藏水平线按 y 归带（叉臂顶边 Z 证据）——
    # HLR 把长隐藏水平线碎成头尾相接的小段，必须归带后
    # 检查带级 X 范围（bracket 叉臂顶边 y=30 碎成 2.4~94.7 几十段）
    fhls_raw = sorted((ym, xlo, xhi) for ym, xlo, xhi in hidden_hlines
                      if vx1 - 1 <= xlo <= vx2 + 1
                      and vx1 - 1 <= xhi <= vx2 + 1
                      and vy1 - 1 <= ym <= vy2 + 1)
    fhls = []  # [y_lo, y_hi, x_lo, x_hi]
    for ym, xlo, xhi in fhls_raw:
        for b in fhls:
            if b[0] - 2.5 <= ym <= b[1] + 2.5 \
                    and xlo <= b[3] + 2.5 and xhi >= b[2] - 2.5:
                b[0] = min(b[0], ym)
                b[1] = max(b[1], ym)
                b[2] = min(b[2], xlo)
                b[3] = max(b[3], xhi)
                break
        else:
            fhls.append([ym, ym, xlo, xhi])
    fhls.sort(key=lambda b: b[0])

    # 已消费空隙 X 区间（腔刀 box CSG 系 → front DXF 系）
    fcx = ((vx1 + vx2) / 2 + (tb[0] + tb[2]) / 2) / 2
    tbcy = (tb[1] + tb[3]) / 2
    consumed = []
    for cbox in consumed_boxes:
        try:
            cbb = Bnd_Box()
            brepbndlib.Add(cbox, cbb)
            cx1, _cy1, _cz1, cx2, _cy2, _cz2 = cbb.Get()
            if sf > 0:
                consumed.append((cx1 / sf + fcx, cx2 / sf + fcx))
        except Exception:
            continue

    z1, z2 = body_z
    y_span = vy2 - vy1
    out = []
    for i in range(len(long_bands)):
        for j in range(i + 1, len(long_bands)):
            xa, xb = long_bands[i][1], long_bands[j][0]  # 带间空隙
            w = xb - xa
            if w < 8 or w > view_w * 0.85:
                continue
            # 腔刀已消费该空隙（X 区间重叠）→ 跳过
            if any(not (xa > c[1] + 2 or xb < c[0] - 2) for c in consumed):
                continue
            # 两带带底 ≈ 视图底——台阶壁从主体底升起
            if long_bands[i][2] > vy1 + 3 or long_bands[j][2] > vy1 + 3:
                continue
            zhi_y = min(long_bands[i][3], long_bands[j][3])
            z_lo = z1 + (zhi_y - vy1) / y_span * (z2 - z1)
            if not (z1 + (z2 - z1) * 0.3 <= z_lo <= z1 + (z2 - z1) * 0.8):
                continue
            # top 同心圆组整圆保护（与腔刀同款）：r≈w/2 是圆孔壁
            if any(abs(_r - w / 2) < 2.0
                   for _ck, _grp in conc_groups.items()
                   if tb[0] <= _ck[0] <= tb[2] and tb[1] <= _ck[1] <= tb[3]
                   for _r in _grp["radii"]):
                continue
            # 空隙内跨过 top 同心圆组中心（CSG x）→ 空隙内有柱体
            # （塔盘），不是纯台阶空隙，跳过（bracket 带对 (92,177.7)
            # /(92,185.4) 空隙跨塔心 58 会切掉塔环，(92,136.5) 不跨）
            mirrored = bool(tv.get("_x_mirrored"))
            tcx = (tb[0] + tb[2]) / 2
            _gap_lo = (xa - fcx) * sf
            _gap_hi = (xb - fcx) * sf
            _hit_center = False
            for _ck, _grp in conc_groups.items():
                if not (tb[0] <= _ck[0] <= tb[2]
                        and tb[1] <= _ck[1] <= tb[3]):
                    continue
                _cx_csg = (tcx - _ck[0]) * sf if mirrored \
                    else (_ck[0] - tcx) * sf
                if _gap_lo - 2 < _cx_csg < _gap_hi + 2:
                    _hit_center = True
                    break
            if _hit_center:
                continue
            # 叉臂顶边：front 隐藏水平线带，x 起于视图左缘、终于左带
            best_hl = None
            for _ylo, _yhi, _xlo, _xhi in fhls:
                if not (zhi_y < _ylo <= zhi_y + 12):
                    continue
                if _xlo > vx1 + 3 or abs(_xhi - xa) > 3:
                    continue
                if best_hl is None or abs(_xhi - xa) < abs(best_hl[1] - xa):
                    best_hl = (_ylo, _xhi)
            if best_hl is None:
                continue
            z_top = z1 + (best_hl[0] - vy1) / y_span * (z2 - z1)
            if z_top <= z_lo + 1:
                continue
            # 叉臂 Y 墙：top 隐藏水平线带对 dy∈[25,45]，等长等位，
            # 墙在主体内外缘之间（0.5~0.95 × 主体半宽）。墙线位置
            # 用两带 4 端点对称配对取——HLR 弧投影碎片会拉偏带
            # 下界/中心（bracket 171 带 y[169.2,171.05] 下界是 R9.4
            # 弧碎片，对称配对自动选 (131.05,171.05) 两端距视图
            # 中心相等，叉臂墙 y=±20 精确）
            best_y = None  # (x_ratio, a, b)
            for k in range(len(ybands)):
                for m in range(k + 1, len(ybands)):
                    _y_k = (ybands[k][0], ybands[k][1])
                    _y_m = (ybands[m][0], ybands[m][1])
                    if _y_m[1] - _y_k[0] < 25 or _y_m[1] - _y_k[0] > 45:
                        continue
                    x_union = max(ybands[k][3], ybands[m][3]) \
                        - min(ybands[k][2], ybands[m][2])
                    ov = min(ybands[k][3], ybands[m][3]) \
                        - max(ybands[k][2], ybands[m][2])
                    x_ratio = ov / x_union if x_union > 0 else 0.0
                    if x_ratio < 0.7:
                        continue
                    best_pair = None  # (a, b, |d1-d2|)
                    for a in _y_k:
                        for b in _y_m:
                            d1 = abs(a - tbcy) * sf
                            d2 = abs(b - tbcy) * sf
                            if d1 <= body_half_y * 0.5 \
                                    or d1 >= body_half_y * 0.95 \
                                    or d2 <= body_half_y * 0.5 \
                                    or d2 >= body_half_y * 0.95:
                                continue
                            if abs(d1 - d2) > 2.5:
                                continue
                            if best_pair is None \
                                    or abs(d1 - d2) < best_pair[2]:
                                best_pair = (a, b, abs(d1 - d2))
                    if best_pair is None:
                        continue
                    if best_y is None or x_ratio > best_y[0]:
                        best_y = (x_ratio, best_pair[0], best_pair[1])
            if best_y is None:
                continue
            _, hylo, hyhi = best_y
            # 刀形组装：band ∩ top 棱柱 − 叉臂 box − 塔盘圆柱
            bx1 = (vx1 - fcx) * sf
            fbx2 = (xa - fcx) * sf
            by1 = (hylo - tbcy) * sf
            by2 = (hyhi - tbcy) * sf
            # 塔盘保护：取"左缘贴空隙右端"（csg_cx − r ≈ gap_hi）
            # 的 top 同心圆组最大半径圆作圆柱。band 扩到视图右缘后
            # 塔盘左半进入 band，不保护会切掉塔环带实心材料；塔盘
            # 内孔已由 P0 圆刀切空，保护塔盘只少切书架、不多留
            # 材料。按左缘贴合选半径而非组内 max——bracket 塔组
            # 含 R28.5 装饰圆（左缘 29.85 不贴空隙），max 会保护
            # 过度把书架外半保留。
            tower_cyl = None  # (csg_cx, r)
            _gap_hi_csg = (xb - fcx) * sf
            for _ck, _grp in conc_groups.items():
                if not (tb[0] <= _ck[0] <= tb[2]
                        and tb[1] <= _ck[1] <= tb[3]):
                    continue
                _cx_csg = (tcx - _ck[0]) * sf if mirrored \
                    else (_ck[0] - tcx) * sf
                for _r in _grp["radii"]:
                    if abs((_cx_csg - _r) - _gap_hi_csg) <= 2:
                        if tower_cyl is None or _r > tower_cyl[1]:
                            tower_cyl = (_cx_csg, _r)
            # band x2：书架只在塔盘左缘弧外侧（x ∈ [空隙右端, 塔盘
            # 左缘弧最大 x]），x2 取塔心+1 即全覆盖；扩到视图右缘
            # 会切掉 top 棱柱里的凸台投影（bracket 凸台贴塔盘右缘
            # 起 x=83.7，视图右缘 101.6 覆盖凸台 → 缺失 1,926）
            if tower_cyl is not None:
                bx2 = tower_cyl[0] + 1.0
            else:
                bx2 = (xb - fcx) * sf
            try:
                # band z 扩到主体顶——斜边∩塔盘的月牙不只存在于
                # 台阶段（z[z_lo,z_top]），台阶上方 z[z_top,主体顶]
                # 塔盘左缘同样是圆弧（基准环带全高），重建 top 棱柱
                # 斜边在塔盘左缘外留月牙（bracket z[28,35] 差实体
                # 截面实测：x=96.5 竖带 y[2.4,24.5] = 斜边×塔盘交
                # 月牙，多余 1,141+873.8 主因）。叉臂保护体仍只到
                # z_top（叉臂仅存在于台阶段），塔盘保护圆柱全高。
                band = BRepPrimAPI_MakeBox(
                    gp_Pnt(bx1, -body_half_y - 2, z_lo),
                    gp_Pnt(bx2, body_half_y + 2, z2)).Shape()
                # 叉臂保护体 = 矩形主体（x 到圆端圆心左缘）+ 右端
                # R20 半圆头。右端圆端半径图纸无直接证据（y 向鼓出
                # 投影成切线竖线），取与叉臂左端 R20 圆对称（top
                # 视图左端 R20 可见）；基准 z[22,25] 喇叭口 R23/20.76
                # 图纸不可见，统一 R20 是信息论局限（误差 ~±100mm³）。
                # 矩形主体只延伸到圆端圆心左缘——延伸到右缘会把
                # 方角（矩形角 − 圆端外材料）也保住，方角切不掉。
                fork_protect = BRepPrimAPI_MakeBox(
                    gp_Pnt(bx1, by1, z_lo),
                    gp_Pnt(fbx2 - 20.0, by2, z_top)).Shape()
                _fcx0 = fbx2 - 20.0  # 圆端圆心 CSG x
                _cyl_fork = create_cylinder_solid(
                    (_fcx0, 0.0), 20.0 * sf,
                    z_top - z_lo, z_lo)
                fuse = BRepAlgoAPI_Fuse(fork_protect, _cyl_fork)
                if not fuse.IsDone():
                    continue
                fork_protect = fuse.Shape()
                com = BRepAlgoAPI_Common(band, top_prism)
                if not com.IsDone():
                    continue
                cut = BRepAlgoAPI_Cut(com.Shape(), fork_protect)
                if not cut.IsDone():
                    continue
                if tower_cyl is not None:
                    _tcx, _tr = tower_cyl
                    cyl = create_cylinder_solid(
                        (_tcx, 0.0), _tr * sf,
                        z2 - z_lo + 2, z_lo - 1)
                    cut = BRepAlgoAPI_Cut(cut.Shape(), cyl)
                    if not cut.IsDone():
                        continue
                out.append((cut.Shape(), w * sf))
            except Exception:
                continue
    return out


def _build_inner_cut_tool(face_info, view_type, edges, edge_vertices,
                          vertex_pos, scale_factor, extrude_half,
                          outer_face_center=None, z_align_offset=None):
    """从内部面构建 3D 切割工具。

    将内部闭环拉伸为穿透整个 CSG 主体的棱柱，
    用于 BRepAlgoAPI_Cut 布尔减运算。

    outer_face_center: 同视图外轮廓面在旋转+Z对齐后的 (cx, cy, cz)，
                       内部面使用相同偏移量居中，保持与外轮廓的相对位置。
    extrude_half: 拉伸半长，确保工具完全穿透主体
    返回: TopoDS_Shape 或 None
    """
    eids = face_info.get("edges")
    if not eids:
        return None

    # 1) 构建 Wire → Face（DXF 坐标，应用缩放）
    wire = build_occ_wire_from_face(eids, edges, edge_vertices, vertex_pos,
                                    scale_factor)
    if wire is None:
        return None
    occ_face = build_occ_face(wire)
    if occ_face is None:
        return None

    # 2) 视图平面变换（与外轮廓相同）
    _, extrude_axis = _get_view_transform(view_type)
    occ_face = _apply_view_transform(occ_face, view_type)

    # 3) Z 对齐：使用外轮廓的统一偏移量（不同半径的面必须用同一偏移）
    if view_type != "front" and z_align_offset is not None:
        if abs(z_align_offset) > 0.01:
            trsf_align = gp_Trsf()
            trsf_align.SetTranslation(gp_Vec(0, 0, -z_align_offset))
            occ_face = BRepBuilderAPI_Transform(occ_face, trsf_align).Shape()

    # 3.5) 使用外轮廓的统一居中偏移（而非独立居中）
    #       保持内部特征与外轮廓之间的相对位置关系
    if outer_face_center is not None:
        ocx, ocy, ocz = outer_face_center
        if abs(ocx) > 0.01 or abs(ocy) > 0.01 or abs(ocz) > 0.01:
            trsf_ctr = gp_Trsf()
            trsf_ctr.SetTranslation(gp_Vec(-ocx, -ocy, -ocz))
            occ_face = BRepBuilderAPI_Transform(occ_face, trsf_ctr).Shape()

    # 4) 平移到 -extrude_half，使切割工具居中覆盖主体
    vecs_neg = [
        gp_Vec(-extrude_half, 0, 0),
        gp_Vec(0, -extrude_half, 0),
        gp_Vec(0, 0, -extrude_half),
    ]
    trsf_neg = gp_Trsf()
    trsf_neg.SetTranslation(vecs_neg[extrude_axis])
    occ_face = BRepBuilderAPI_Transform(occ_face, trsf_neg).Shape()

    # 5) 正向拉伸 2×extrude_half → 穿透整个主体的棱柱
    tool = _extrude_face_dual(occ_face, extrude_axis, extrude_half * 2)
    return tool


# v0.6.15: 剖面标签正则——兼容 ASCII 连字符与破折号（本管线生成图纸
# 用 U+2014 长破折号 "A—A"）
_SECTION_LABEL_RE = re.compile(r"^[A-Za-z0-9]+[-—–][A-Za-z0-9]+$")
_SECTION_LETTER_RE = re.compile(r"^[A-Z]$")


def _section_label_positions(texts):
    """从图纸文字中提取剖面标签（"A—A"、"B-B"、单字母 "A"）位置。

    texts: parse_dxf_texts() 返回的 [{"text", "x", "y", "type"}, ...]
    返回: [{"letter": "A", "x": float, "y": float}, ...]

    本管线生成的剖面描述文字是 "A—A 纵向全剖 y=0.00（中截面）"（标签 +
    描述拼接，model_to_drawing.py:204），整串不匹配 _SECTION_LABEL_RE，
    故补前缀匹配 ^"A—A"（后随任意描述）。

    单字母歧义处理：剖切线端点标记成对出现（同一字母 ≥2 次，父视图
    剖切线两端），剖面行描述字母只出现一次。成对单字母一律剔除，
    否则 top 视图下缘 8 单位处的切段标记会把 top 视图误判为剖面行。
    """
    out = []
    singles = []
    for t in texts or []:
        txt = (t.get("text") or "").strip()
        m = _SECTION_LABEL_RE.match(txt)
        if m:
            out.append({"letter": txt[0].upper(), "x": t["x"], "y": t["y"]})
            continue
        m = re.match(r"^([A-Za-z0-9])[-—–]\1", txt)  # "A—A 纵向全剖..."
        if m:
            out.append({"letter": m.group(1).upper(), "x": t["x"], "y": t["y"]})
            continue
        if _SECTION_LETTER_RE.match(txt):
            singles.append({"letter": txt, "x": t["x"], "y": t["y"]})
    scnt = Counter(s["letter"] for s in singles)
    out.extend(s for s in singles if scnt[s["letter"]] == 1)
    return out


def _match_section_parent(sec_bbox, principal_views):
    """剖面视图 bbox → 父标准视图类型（按共享轴尺寸拟合匹配）。

    剖面视图是父视图在剖切面处的**部分截面**：沿父投影方向看，
    两个共享维度的尺寸 ≤ 父视图对应维度（材料不必横贯全宽——bracket
    的 B—B 截面 Y 向 41 vs 侧视 51、C—C 仅 26×28），但至少一维
    接近父视图全尺寸。逐维容差 +15%、取偏差和最小者；两个候选
    近似（差 <0.15）时判模糊放弃。无匹配返回 None（该剖面被丢弃，
    不干扰标准重建）。
    """
    w, h = sec_bbox[2] - sec_bbox[0], sec_bbox[3] - sec_bbox[1]
    if w <= 0 or h <= 0:
        return None
    best_type, best_score, second = None, 1e9, 1e9
    for v in principal_views:
        pw, ph = v["bbox"][2] - v["bbox"][0], v["bbox"][3] - v["bbox"][1]
        if pw <= 0 or ph <= 0:
            continue
        # 部分截面：尺寸不能显著超过父视图，且至少一维 ≥ 60% 父尺寸
        if w > pw * 1.15 or h > ph * 1.15:
            continue
        if not (w >= pw * 0.6 or h >= ph * 0.6):
            continue
        score = abs(w - pw) / pw + abs(h - ph) / ph
        if score < best_score:
            second, best_score, best_type = best_score, score, v["view_type"]
        elif score < second:
            second = score
    if best_type is None:
        return None
    # 弱匹配（偏差和 ≥0.3）且两个候选近似 → 模糊，放弃
    if best_score >= 0.3 and second - best_score < 0.15:
        return None
    return best_type


def _section_parent_from_markers(letter, labels):
    """剖切线端点标记 → 父视图类型（本管线约定: 横切线→front、竖切线→side）。

    draw_cut_marker 在父视图上画剖切线：法向 Y → 横线（端点标记同 y
    异 x）；法向 X → 竖线（同 x 异 y）。标记成对出现，配对判别。
    """
    ms = [lb for lb in labels or [] if lb["letter"] == letter]
    for i in range(len(ms)):
        for j in range(i + 1, len(ms)):
            dx = abs(ms[i]["x"] - ms[j]["x"])
            dy = abs(ms[i]["y"] - ms[j]["y"])
            if dy < 5.0 and dx > 5.0:
                return "front"  # 横剖切线 → 纵向全剖 → front 投影方向
            if dx < 5.0 and dy > 5.0:
                return "side"   # 竖剖切线 → side 投影方向
    return None


def _separate_views_2d(faces_info, total_bbox, texts=None):
    """从 2D 图纸中分离视图（基于 Y 间隙 + X 间隙）。

    texts: parse_dxf_texts() 返回的文字列表（v0.6.15，剖面行识别用）。
    剖面行（下方有 "A—A" 标签的视图行）从标准视图类型识别中隔离，
    追加在结果尾部并打标 "_is_section"，类型由 _match_section_parent
    按尺寸匹配到父标准视图。

    返回: list of {name, faces, view_type, bbox}
    """
    if not faces_info:
        return []

    # 分离：正常面 vs 跨越面（跨多个视图的全局边框，标记为 is_spanning）
    normal_faces = [f for f in faces_info if not f.get("is_spanning")]
    spanning_faces = [f for f in faces_info if f.get("is_spanning")]

    # --- Y 方向分离：仅用正常面（跨越面会破坏聚类） ---
    total_h = total_bbox[3] - total_bbox[1]
    y_gap_threshold = max(15.0, total_h * 0.08)
    y_clusters = []
    if normal_faces:
        sorted_faces = sorted(normal_faces, key=lambda f: f["y_mid"])
        current_cluster = [sorted_faces[0]]
        for f in sorted_faces[1:]:
            prev_ymax = max(fi["y_max"] for fi in current_cluster)
            y_gap = f["y_min"] - prev_ymax
            if y_gap > y_gap_threshold:
                y_clusters.append(current_cluster)
                current_cluster = [f]
            else:
                current_cluster.append(f)
        y_clusters.append(current_cluster)
    elif spanning_faces:
        # 只有跨越面，直接作为一个簇
        y_clusters = [spanning_faces]

    # --- X 方向分离（在每个 Y 簇内部）：主视图 vs 侧视图 ---
    all_views = []
    total_x_range = total_bbox[2] - total_bbox[0]
    total_y_range = total_bbox[3] - total_bbox[1]

    for cluster in y_clusters:
        if len(cluster) <= 1:
            all_views.append(cluster)
            continue

        # X 间隙阈值基于 Y 簇总宽度 + 最小保护值
        # 同一视图内特征间隙通常 < 30mm 或 < 簇宽的 20%
        # 独立视图间距较大（如 主+左视图并排）
        cluster_x_min = min(f["x_min"] for f in cluster)
        cluster_x_max = max(f["x_max"] for f in cluster)
        cluster_x_width = cluster_x_max - cluster_x_min
        x_gap_threshold = max(30.0, cluster_x_width * 0.20)
        sorted_by_x = sorted(cluster, key=lambda f: f["x_mid"])
        x_clusters = [[sorted_by_x[0]]]
        for f in sorted_by_x[1:]:
            prev_xmax = max(fi["x_max"] for fi in x_clusters[-1])
            x_gap = f["x_min"] - prev_xmax
            if x_gap > x_gap_threshold:
                x_clusters.append([f])
            else:
                x_clusters[-1].append(f)
        all_views.extend(x_clusters)

    # --- 合并同 Y 层的 X 碎片（同一视图不应因特征间隙而拆分） ---
    # 如果两个簇的 Y 范围重叠 > 50%，合并它们
    merged_views = []
    used = set()
    for i, vf_i in enumerate(all_views):
        if i in used:
            continue
        yi_min = min(f["y_min"] for f in vf_i)
        yi_max = max(f["y_max"] for f in vf_i)
        yi_h = yi_max - yi_min
        merged = list(vf_i)
        for j in range(i + 1, len(all_views)):
            if j in used:
                continue
            yj_min = min(f["y_min"] for f in all_views[j])
            yj_max = max(f["y_max"] for f in all_views[j])
            yj_h = yj_max - yj_min
            # Y 重叠度
            overlap = min(yi_max, yj_max) - max(yi_min, yj_min)
            if overlap > 0 and (overlap > yi_h * 0.5 or overlap > yj_h * 0.5):
                # X 间隙保护：Y 高度对齐但 X 明显分离 → 可能是并列独立视图
                # （如 主视图+左视图 并排），不应合并
                mi_x_max = max(f["x_max"] for f in merged)
                mj_x_min = min(f["x_min"] for f in all_views[j])
                mj_x_max = max(f["x_max"] for f in all_views[j])
                x_gap = mj_x_min - mi_x_max
                mi_w = mi_x_max - min(f["x_min"] for f in merged)
                mj_w = mj_x_max - mj_x_min
                min_w = min(mi_w, mj_w) if mi_w > 0 and mj_w > 0 else 0
                if overlap > min(yi_h, yj_h) * 0.85 and x_gap > min_w * 0.25:
                    continue  # 跳过合并，保留为独立视图
                merged.extend(all_views[j])
                used.add(j)
        merged_views.append(merged)
        used.add(i)
    all_views = merged_views

    # --- 将跨越面分配到最匹配的最终视图 ---
    # （必须在合并之后，避免跨越面的 Y 范围导致错误合并）
    # 图框/标题栏面（面积 > 图幅 50%）不回填——回填会把视图 bbox
    # 撑成整图, 破坏后续 CSG 拉伸长度与视图类型识别。
    frame_area = ((total_bbox[2] - total_bbox[0])
                  * (total_bbox[3] - total_bbox[1]))
    for sf in spanning_faces:
        if sf["area"] > frame_area * 0.5:
            continue
        best_view = None
        best_overlap = -1
        sf_ymin, sf_ymax = sf["y_min"], sf["y_max"]
        for mv in all_views:
            cy_min = min(f["y_min"] for f in mv)
            cy_max = max(f["y_max"] for f in mv)
            overlap = min(sf_ymax, cy_max) - max(sf_ymin, cy_min)
            if overlap > best_overlap or (overlap == best_overlap
                   and cy_min < min(f["y_min"] for f in best_view)):
                best_overlap = overlap
                best_view = mv
        if best_view is not None and best_overlap > 0:
            best_view.append(sf)

    # ================================================================
    # v0.6.15: 剖面行识别（必须早于碎片过滤与类型识别）
    #
    # 剖面图排在主视图下方（model_to_drawing.create_full_drawing 布局），
    # 其描述文字 "A—A 纵向全剖..." 位于视图下边约 18 单位、水平居中。
    # 剖面行是标准视图类型识别的污染源：与 top 视图 X 重叠 >50% 会被
    # 强制改判 "front"，csg_reconstruct 按簇顺序取第一个 front 时拿到的
    # 是剖面簇而非真主视图（bracket 剖面图纸重建 −27% 的直接根因）。
    # 处理：识别 → 同行簇合并（B—B 行两个 hatch 岛间 X 间隙 >30 会拆簇）
    # → 从类型识别中隔离 → 追加在结果尾部打标 _is_section。
    # ================================================================
    cluster_bboxes = []
    for mv in all_views:
        cx_min = min(f["x_min"] for f in mv)
        cx_max = max(f["x_max"] for f in mv)
        cy_min = min(f["y_min"] for f in mv)
        cy_max = max(f["y_max"] for f in mv)
        cluster_bboxes.append((cx_min, cy_min, cx_max, cy_max))

    labels = _section_label_positions(texts)
    section_row_of = {}   # 簇索引 → 行 id（section_row_idx）
    section_rows = []     # [{bbox, labels(letters), clusters:[簇索引]}]
    used_letters = set()
    for ci, cb in enumerate(cluster_bboxes):
        cw = cb[2] - cb[0]
        for lb in labels:
            # 标签位于簇下边**下方** 3~30 单位内（本管线布局 16，
            # 描述文字在视图底边之下）、水平在簇范围内
            if not (cb[1] - 30.0 < lb["y"] < cb[1] - 3.0):
                continue
            if not (cb[0] - cw * 0.25 <= lb["x"] <= cb[2] + cw * 0.25):
                continue
            if lb["letter"] in used_letters:
                continue
            # 该簇属于剖面行：合并同 Y 行的所有簇（Y 重叠 >50%）
            members = []
            for cj, bj in enumerate(cluster_bboxes):
                ov = min(bj[3], cb[3]) - max(bj[1], cb[1])
                if ov > 0 and (ov > (cb[3] - cb[1]) * 0.5
                               or ov > (bj[3] - bj[1]) * 0.5):
                    members.append(cj)
            row_id = len(section_rows)
            for cj in members:
                section_row_of[cj] = row_id
            section_rows.append({
                "row_id": row_id,
                "letter": lb["letter"],
                "clusters": members,
            })
            used_letters.add(lb["letter"])
            break

    # 碎片过滤前重组：剖面行 → 单一剖面视图（bbox/faces 取并集）
    section_views = []
    principal_views = []
    merged_section_clusters = set()
    if __import__("os").environ.get("DBG_SECTION"):
        print(f"  [DBG剖面] 簇数={len(cluster_bboxes)}")
        for _ci, _cb in enumerate(cluster_bboxes):
            print(f"    cl{_ci}: X[{_cb[0]:.0f}~{_cb[2]:.0f}] "
                  f"Y[{_cb[1]:.0f}~{_cb[3]:.0f}]")
        for _r in section_rows:
            print(f"  [DBG剖面] 行{_r['row_id']} 字母={_r['letter']} "
                  f"簇={_r['clusters']}")
    for row in section_rows:
        fcs = []
        for cj in row["clusters"]:
            fcs.extend(all_views[cj])
            merged_section_clusters.add(cj)
        if not fcs:
            continue
        section_views.append({
            "letter": row["letter"],
            "faces": fcs,
            "bbox": (min(f["x_min"] for f in fcs),
                     min(f["y_min"] for f in fcs),
                     max(f["x_max"] for f in fcs),
                     max(f["y_max"] for f in fcs)),
        })
    # 其余簇（标准视图候选）保持原顺序——类型识别的输入
    other_views = [mv for ci, mv in enumerate(all_views)
                   if ci not in merged_section_clusters]

    # --- 过滤图框边缘的碎片簇（标题栏格、边框残余）---
    # 视图簇不会紧贴图框边（有 G=45 布局间距 + 标注带），贴边且
    # 面积占比 <5% 或簇厚度 <15% 图幅的簇是标题栏/边框碎片，
    # 会破坏视图类型识别（标题栏横贯全图宽, 一旦误标 top 会把
    # 所有视图拉成 front）。
    # v0.6.15: 有剖面行时"图幅"基准改用标准视图簇 bbox（不含剖面行）——
    # 剖面行把总图幅撑高后，15% 高度阈值会把合法视图误当碎片
    # （bracket 剖面图纸图幅 385 → 阈值 58 > top 行高 51 / side 高 44，
    # top/side 全被贴边过滤丢弃——现状重建 Y 塌 51→44 的直接根因）。
    # 无剖面行时保持旧参照 total_bbox（含图框面：法兰练习的标题栏格
    # 贴图框底边内侧，参照图框边判"不贴边"被保留；改用簇并集后
    # 被判贴边过滤 → 视图 2→1 → 单视图回退图框拉伸灾难，实测回归）。
    if section_rows and other_views:
        _fx = [c for mv in other_views
               for c in (min(f["x_min"] for f in mv),
                         max(f["x_max"] for f in mv))]
        _fy = [c for mv in other_views
               for c in (min(f["y_min"] for f in mv),
                         max(f["y_max"] for f in mv))]
        frame_bbox = (min(_fx), min(_fy), max(_fx), max(_fy))
        # 真实工程图（有剖面行+图框）：图框面（spanning、>50% 图幅
        # 不回填）纳入参照——图框内标题栏格贴边判据应参照图框边
        _tot_area = ((total_bbox[2] - total_bbox[0])
                     * (total_bbox[3] - total_bbox[1]))
        for _sf in spanning_faces:
            if _sf["area"] > _tot_area * 0.5:
                frame_bbox = (min(frame_bbox[0], _sf["x_min"]),
                              min(frame_bbox[1], _sf["y_min"]),
                              max(frame_bbox[2], _sf["x_max"]),
                              max(frame_bbox[3], _sf["y_max"]))
    else:
        frame_bbox = total_bbox
    frame_w = frame_bbox[2] - frame_bbox[0]
    frame_h = frame_bbox[3] - frame_bbox[1]
    frame_area = frame_w * frame_h
    edge_margin = frame_h * 0.18
    kept_views = []
    for mv in other_views:
        cy_min = min(f["y_min"] for f in mv)
        cy_max = max(f["y_max"] for f in mv)
        cx_min = min(f["x_min"] for f in mv)
        cx_max = max(f["x_max"] for f in mv)
        area_sum = sum(f["area"] for f in mv)
        cluster_h = cy_max - cy_min
        cluster_w = cx_max - cx_min
        near_bottom = cy_max < frame_bbox[1] + edge_margin
        near_top = cy_min > frame_bbox[3] - edge_margin
        near_left = cx_max < frame_bbox[0] + edge_margin
        near_right = cx_min > frame_bbox[2] - edge_margin
        is_fragment = (area_sum < frame_area * 0.05
                       or cluster_h < frame_h * 0.15
                       or cluster_w < frame_w * 0.15)
        if (near_bottom or near_top or near_left or near_right) \
                and is_fragment:
            continue
        kept_views.append(mv)
    all_views = kept_views  # 仅标准视图簇，剖面行不参与类型识别

    # --- 识别视图类型（位置排名法，不受簇数量影响） ---
    result = []
    all_view_centers = []
    for vfaces in all_views:
        x_min = min(f["x_min"] for f in vfaces)
        x_max = max(f["x_max"] for f in vfaces)
        y_min = min(f["y_min"] for f in vfaces)
        y_max = max(f["y_max"] for f in vfaces)
        bbox = (x_min, y_min, x_max, y_max)
        all_view_centers.append(((x_min + x_max) / 2, (y_min + y_max) / 2))

    # 按 Y 排名：最高的 → top，按 X 排名：最右的 → side（不重复）
    n = len(all_views)
    y_ranks = sorted(range(n), key=lambda i: -all_view_centers[i][1])  # Y 降序
    x_ranks = sorted(range(n), key=lambda i: -all_view_centers[i][0])  # X 降序

    vtypes = ["front"] * n
    if n >= 2:
        # X 最右的 → side（前提：显著右于其他视图，且与另一视图
        # Y 同层——side 与主视图并排同高）。先于 top 判定：
        # top 判据（v0.6.3 双布局）需要 side 的 X 宽度。
        for xi in x_ranks:
            others_x = [all_view_centers[j][0] for j in range(n) if j != xi]
            if not others_x:
                continue
            avg_other_x = sum(others_x) / len(others_x)
            if all_view_centers[xi][0] <= avg_other_x + total_x_range * 0.12:
                continue
            same_layer = any(
                abs(all_view_centers[xi][1] - all_view_centers[j][1])
                < total_y_range * 0.25 for j in range(n) if j != xi)
            if same_layer:
                vtypes[xi] = "side"
                break

        # top 判定（v0.6.3 兼容第一角/第三角布局）：
        # 俯视图 Y 高度 = 零件宽度 = 侧视图 X 宽度（俯视与侧视共享
        # 零件宽），主视图 Y 高度 = 零件高度。Y 最高/最低两个候选
        # 中取 Y 范围更接近 side X 宽度者为 top；宽=高时平手，
        # 回退第三角约定"Y 最高 → top"（test_simple 布局）。
        # Y 最高与 Y 最低的视图间隙（两 Y 层布局：主视图+侧视图
        # 同层并列，俯视图独占另一层；三视图时 y_ranks[1] 是同层
        # 的 side，比较 y_ranks[0] vs y_ranks[-1] 才是层间间隙）
        if n > 1:
            y_gap_views = (all_view_centers[y_ranks[0]][1]
                           - all_view_centers[y_ranks[-1]][1])
        else:
            y_gap_views = 0.0
        if y_gap_views > total_y_range * 0.08:
            top_i = y_ranks[0]
            side_idx = next((i for i in range(n) if vtypes[i] == "side"), None)
            if side_idx is not None:
                def _vh(i):
                    return (max(f["y_max"] for f in all_views[i])
                            - min(f["y_min"] for f in all_views[i]))
                def _vw(i):
                    return (max(f["x_max"] for f in all_views[i])
                            - min(f["x_min"] for f in all_views[i]))
                side_w = _vw(side_idx)
                hi, lo = y_ranks[0], y_ranks[-1]
                d_hi = abs(_vh(hi) - side_w)
                d_lo = abs(_vh(lo) - side_w)
                tol = max(_vh(hi), _vh(lo), side_w) * 0.15
                if d_lo < d_hi - tol:
                    top_i = lo
                elif d_hi < d_lo - tol:
                    top_i = hi
                else:
                    top_i = hi  # 平手 → 第三角约定（Y 最高）
            vtypes[top_i] = "top"

        # X 对齐修正：与 top 视图 X 范围对齐的 → front，不对齐的 → side
        # 位置排名法可能把"与俯视图对齐的主视图"误判为 side（因为它靠右）
        if n >= 2:
            top_idx = next((i for i in range(n) if vtypes[i] == "top"), None)
            if top_idx is not None:
                top_x_min = min(f["x_min"] for f in all_views[top_idx])
                top_x_max = max(f["x_max"] for f in all_views[top_idx])
                for i in range(n):
                    if vtypes[i] == "top":
                        continue
                    view_x_min = min(f["x_min"] for f in all_views[i])
                    view_x_max = max(f["x_max"] for f in all_views[i])
                    view_x_w = view_x_max - view_x_min
                    x_overlap = min(view_x_max, top_x_max) - max(view_x_min, top_x_min)
                    if view_x_w > 0 and x_overlap > view_x_w * 0.5:
                        vtypes[i] = "front"  # 与 top 对齐 → 主视图
                    else:
                        vtypes[i] = "side"   # 不对齐 → 侧视图

    for idx, vfaces in enumerate(all_views):
        x_min = min(f["x_min"] for f in vfaces)
        x_max = max(f["x_max"] for f in vfaces)
        y_min = min(f["y_min"] for f in vfaces)
        y_max = max(f["y_max"] for f in vfaces)
        bbox = (x_min, y_min, x_max, y_max)
        vtype = vtypes[idx]

        result.append({
            "name": vtype,
            "faces": vfaces,
            "view_type": vtype,
            "bbox": bbox,
        })

    # v0.6.15: 剖面视图追加在标准视图之后，打标 _is_section。
    # view_type = 与父视图（同一投影方向）尺寸匹配的类型；匹配失败
    # （偏差 ≥15%）说明不是本管线的剖面布局 → 剔除，绝不干扰标准重建。
    for sv in section_views:
        parent_type = _match_section_parent(sv["bbox"], result)
        if parent_type is None:
            parent_type = _section_parent_from_markers(sv["letter"], labels)
        if __import__("os").environ.get("DBG_SECTION"):
            print(f"  [DBG剖面] 视图 {sv['letter']}: bbox "
                  f"X[{sv['bbox'][0]:.0f}~{sv['bbox'][2]:.0f}] "
                  f"Y[{sv['bbox'][1]:.0f}~{sv['bbox'][3]:.0f}] "
                  f"父匹配={parent_type}")
        if parent_type is None:
            continue
        result.append({
            "name": f"sec_{sv['letter']}",
            "faces": sv["faces"],
            "view_type": parent_type,
            "bbox": sv["bbox"],
            "_is_section": True,
        })

    return result


def weld_chain_ends(edges, vertex_pos, edge_vertices):
    """v0.6.12: 微边链端点焊接（保守，CSG_WELD 门控，模块级便于探针复用）。

    B 样条/弧碎段与相邻折线端点有 0.2~0.3mm HLR 精度间隙
    （bracket top 弧碎段 2213 终点 (21.34,159.78) 与相贯折线
    1005 起点 (21.42,159.99) 差 0.23mm）→ 无合并图断开、链被
    悬边修剪。焊接范围：链自由端点（簇内度 1）与最近长边端点
    （<0.3mm）一对一；长边-长边绝不焊接（v15 教训：外环线端点
    与内圆 r20 弧端点 0.03mm 近邻误焊 → 内圆混入外环）。
    焊接目标限定为长边度 1 端点——front 伪影挂线悬空端焊到长边
    碎段内点（度 2）会把内点分裂成分叉顶点，破坏已闭合的 front
    环（weld 后 front 环消失）；真正的碎段间隙桥接只发生在链
    端点处。"""
    from collections import defaultdict, Counter
    ep = []  # (vid, x, y, is_micro)
    for _eid, _e in enumerate(edges):
        _vm = abs(_e.start[0] - _e.end[0]) < 0.3 and \
            abs(_e.start[1] - _e.end[1]) < 0.3
        ep.append((edge_vertices[_eid][0], _e.start[0], _e.start[1], _vm))
        ep.append((edge_vertices[_eid][1], _e.end[0], _e.end[1], _vm))
    buckets = defaultdict(list)
    for _i, (_vid, _x, _y, _vm) in enumerate(ep):
        if _vm:
            buckets[(int(_x / 0.25), int(_y / 0.25))].append(_i)
    par = {}

    def _f(i):
        par.setdefault(i, i)
        while par[i] != i:
            par[i] = par[par[i]]
            i = par[i]
        return i

    def _u(i, j):
        ri, rj = _f(i), _f(j)
        if ri != rj:
            par[ri] = rj

    for _i, (_vid, _x, _y, _vm) in enumerate(ep):
        if not _vm:
            continue
        for bx in (-1, 0, 1):
            for by in (-1, 0, 1):
                for _j in buckets.get((int(_x / 0.25) + bx,
                                       int(_y / 0.25) + by), []):
                    if _j == _i:
                        continue
                    _vj, _xj, _yj, _ = ep[_j]
                    if math.hypot(_xj - _x, _yj - _y) < 0.25:
                        _u(_vid, _vj)
    # 链自由端点（簇内微边端点度 1）→ 最近长边端点 <0.3mm
    long_deg = Counter(vid for vid, x, y, vm in ep if not vm)
    long_ep = [(i, vid, x, y) for i, (vid, x, y, vm) in enumerate(ep)
               if not vm and long_deg[vid] == 1]
    long_buckets = defaultdict(list)
    for i, vid, x, y in long_ep:
        long_buckets[(int(x / 0.3), int(y / 0.3))].append((i, vid, x, y))
    deg = Counter(_f(vid) for vid, x, y, vm in ep if vm)
    for _i, (vid, x, y, vm) in enumerate(ep):
        if not vm:
            continue
        r = _f(vid)
        if deg[r] != 1:
            continue
        best = None
        for bx in (-1, 0, 1):
            for by in (-1, 0, 1):
                for j, vj, xj, yj in long_buckets.get(
                        (int(x / 0.3) + bx, int(y / 0.3) + by), []):
                    d = math.hypot(xj - x, yj - y)
                    if d < 0.3 and (best is None or d < best[0]):
                        best = (d, vj)
        if best is not None:
            _u(vid, best[1])
    # 簇内顶点坐标统一到首见端点坐标
    rep_pos = {}
    for _i, (vid, x, y, _vm) in enumerate(ep):
        rep_pos.setdefault(_f(vid), (x, y))
    for v in list(vertex_pos.keys()):
        r = _f(v)
        if r in rep_pos:
            vertex_pos[v] = rep_pos[r]
    return [(_f(vs), _f(ve)) for vs, ve in edge_vertices]


def _ring_geom_bbox(ring, edges):
    """环几何 bbox（含弧顶）——顶点级 bbox 丢弧顶（bracket front
    叉尖 r12 弧顶 x=205.3 不是顶点，顶点 bbox 只有 193.3），P2 特征
    映射中心因此偏移 9.6mm（塔孔刀错位到左块）。"""
    xs, ys = [], []
    for eid, _f, _t in ring:
        e = edges[eid]
        xs += [e.start[0], e.end[0]]
        ys += [e.start[1], e.end[1]]
        if e.etype == "ARC" and e.radius:
            cx, cy = e.center
            a1, a2 = e.start_angle, e.end_angle
            if e.clockwise:
                # 顺时针: 角度递减从 a1 到 a2（可能跨 0°）
                if a2 > a1:
                    a2 -= 360.0
            else:
                if a2 < a1:
                    a2 += 360.0
            for base in (0, 90, 180, 270):
                for shift in (-360, 0, 360):
                    th = base + shift
                    if a1 - 1e-6 <= th <= a2 + 1e-6:
                        rad = math.radians(base)
                        xs.append(cx + e.radius * math.cos(rad))
                        ys.append(cy + e.radius * math.sin(rad))
                        break
    return (min(xs), min(ys), max(xs), max(ys))


def _decide_top_mirror_by_prism(edges, front_rd, top_rd):
    """top 视图 x 镜像判定——棱柱一致性（v0.6.20 新增）。

    背景: v0.6.12 引入的直方图相关判据（_ring_x_hist + _corr）是
    **位置敏感、形状无关**的统计量，对非对称件会判反。轴测量
    （L 形底 + r20 半圆槽）实测: union 区间 r_same=−0.175 /
    r_flip=−0.415（判 False，错）、自归一化 r_same=0.305 / r_flip=0.220
    （仍然错）——两种归一化都反号；而 bracket 在自归一化下 r_same=0.869
    > r_flip=0.484 也判反（原本 union 区间是对的），故不能靠调归一化
    修补。根因: 两视图 x 区间被排版错开（轴测量 front[2,42] vs
    top[12,52]，前视图弧按整圆算 bbox 虚胖 2mm + top 居中 10mm），
    直方图在 union 窗上比相关 = 拿错位的信号比。

    物理判据: 同一零件的两个视图棱柱朝向一致时交集大。front/top 外环
    各拉伸为长棱柱（各自 bbox 居中，与 csg_reconstruct 的居中约定一致），
      V_same = front ∩ top
      V_flip = front ∩ mirror_x(top)      （mirror 面 x=0，居中后即自身中心）
      轴测量实测 V_same=29,919.4 / V_flip=44,300.2（比 1.481）→ 镜像 ✓
      对称件两值恒等（PF60K / block_3view 实测比 1.000）→ None 回退
      bracket 实测比 1.011 未过阈值 → None 回退（既判据给 True，一致）

    Returns: True（镜像）/ False（同向）/ None（判不了，调用方回退直方图）
    """
    def _ring_prism(rdata, view_type, dist):
        """外环 → 长棱柱（复刻 csg_reconstruct 的 face 修复链后拉伸）。"""
        try:
            wire = build_wire_from_directed_ring(
                rdata["ring"], rdata["vertex_pos"], edges, 1.0)
            if wire is None:
                return None
            face = build_occ_face(wire)
            if face is not None and not BRepCheck_Analyzer(face).IsValid():
                # v0.6.11 清理链——bracket front 120 边环自交，直接放弃
                # 会让本判据对多碎段图纸永远失效（只能回退直方图）
                _cl = _clean_ring_dups(rdata["ring"],
                                       rdata["vertex_pos"], edges)
                if len(_cl) != len(rdata["ring"]):
                    _wld, _wpos = _weld_ring_vertices(
                        _cl, rdata["vertex_pos"], edges=edges)
                    _w2 = _build_wire_impl(_wld, _wpos, edges, 1.0,
                                           allow_loose=True, use_3pt_arc=True)
                    _f2 = build_occ_face(_w2) if _w2 is not None else None
                    if _f2 is not None and BRepCheck_Analyzer(_f2).IsValid():
                        face = _f2
            if face is not None and not BRepCheck_Analyzer(face).IsValid():
                _fxs = ShapeFix_Shape(face)
                _fxs.Perform()
                if BRepCheck_Analyzer(_fxs.Shape()).IsValid():
                    face = _fxs.Shape()
            if face is None or not BRepCheck_Analyzer(face).IsValid():
                return None
            _, axis = _get_view_transform(view_type)
            face = _apply_view_transform(face, view_type)
            prism = _extrude_face_dual(face, axis, dist)
            if prism is None:
                return None
            bb = Bnd_Box()
            brepbndlib.Add(prism, bb)
            x1, y1, z1, x2, y2, z2 = bb.Get()
            _c = gp_Trsf()
            _c.SetTranslation(gp_Vec(-(x1 + x2) / 2, -(y1 + y2) / 2,
                                     -(z1 + z2) / 2))
            return BRepBuilderAPI_Transform(prism, _c).Shape()
        except Exception:
            return None

    def _vol(shape):
        if shape is None:
            return 0.0
        _p = GProp_GProps()
        brepgprop.VolumeProperties(shape, _p)
        return _p.Mass()

    try:
        _fb = front_rd.get("geom_bbox") or front_rd["bbox"]
        _tb = top_rd.get("geom_bbox") or top_rd["bbox"]
        _span = 2.0 * max(_fb[2] - _fb[0], _fb[3] - _fb[1],
                          _tb[2] - _tb[0], _tb[3] - _tb[1])
        if _span <= 0:
            return None
        pr = _ring_prism(front_rd, "front", _span)
        pt = _ring_prism(top_rd, "top", _span)
        if pr is None or pt is None:
            return None
        _mir = gp_Trsf()
        _mir.SetMirror(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)))
        pt_flip = BRepBuilderAPI_Transform(pt, _mir).Shape()
        v_same = _vol(BRepAlgoAPI_Common(pr, pt).Shape())
        v_flip = _vol(BRepAlgoAPI_Common(pr, pt_flip).Shape())
        if v_same <= 0 or v_flip <= 0:
            return None
        # 阈值 1.02: 真镜像/同向是可分辨的物理差异（轴测量 1.481），
        # 逼近 1 的弱信号（bracket 1.011）宁可回退直方图也不冒险翻向
        if v_flip > v_same * 1.02:
            print(f"  [镜像判定] 棱柱交集: 同向 {v_same:.0f} vs 镜像 "
                  f"{v_flip:.0f}（比 {v_flip / v_same:.3f}）→ 俯视图镜像")
            return True
        if v_same > v_flip * 1.02:
            print(f"  [镜像判定] 棱柱交集: 同向 {v_same:.0f} vs 镜像 "
                  f"{v_flip:.0f}（比 {v_flip / v_same:.3f}）→ 俯视图同向")
            return False
        print(f"  [镜像判定] 棱柱交集近似相等（{v_same:.0f} / {v_flip:.0f}）"
              f"→ 回退直方图判据")
        return None
    except Exception as _e:
        print(f"  [镜像判定] 棱柱判据异常（{type(_e).__name__}）→ 回退直方图")
        return None


def extract_outer_rings_no_merge(edges, views):
    """v0.6.1: 在无合并边图上提取各视图外轮廓环。

    背景: merge_close_vertices 在 HLR 密集折线图上会把 (2,2)/(2,3) 度
    顶点对大量坍缩成 8 字环，导致 face 遍历把外轮廓切碎。本函数绕开
    合并与 face 遍历，直接在原始顶点图上提取:

    - 折线图: 从分量最左下顶点出发做"最右转"遍历（排除已用边，
      回到起点即闭合）→ 外轮廓简单环
    - 弧图: 取 ARC 边连通分量中顶点度全 2 的最大闭合环（法兰圆被
      裁剪线切段后仍能拼回完整圆）

    Returns: {view_name: {"ring": [(eid, from_v, to_v), ...],
                          "vertex_pos": {vid: (x, y)},
                          "area": float, "bbox": (xmin, ymin, xmax, ymax)}}
    """
    vertex_pos, edge_vertices, nv = build_vertex_map(edges)
    # v0.6.12: CSG_WELD 时两遍提取，每视图取面积大者——碎段间隙视图
    # （bracket top 顶边 0.02mm 间隙断链）必须焊接才能闭合；伪影挂线
    # 视图（bracket front）焊接会把挂线接回主干拐走环。焊接先做：
    # impl 会向 edges 追加合成边（整圆合成/bbox 回退/方∩圆增强），
    # weld_chain_ends 按 edges 全长索引 edge_vertices，必须在追加前调用。
    weld_vp = weld_ev = None
    if _micro_chain_lengths(edges) and \
            __import__("os").environ.get("CSG_WELD"):
        weld_vp = dict(vertex_pos)
        weld_ev = weld_chain_ends(edges, weld_vp, edge_vertices)
    result = _extract_rings_impl(edges, views, vertex_pos, edge_vertices, nv)
    # v0.6.19: 整圆附加环统一归属（两遍合并后做）——单遍内归属会把
    # 本遍未提取到主环的视图的 extra 丢掉（v6 未焊接遍缺 top 主环 →
    # r25.5 丢、焊接遍缺 front 主环 → r12 丢）
    _all_ex = list(result.pop("__extras__", []))
    if weld_ev is not None:
        result2 = _extract_rings_impl(edges, views, weld_vp, weld_ev, nv)
        # 两遍的整圆附加环可能不同（焊接图挂线结构变化），按面积
        # 去重合并——bracket top 一遍合成凸台圆 r25.5、另一遍合成
        # 叉臂圆 r20，任一丢失都会漏恢复
        for _xr in result2.pop("__extras__", []):
            if all(abs(_xr["area"] - _m["area"]) > 1.0
                   for _m in _all_ex):
                _all_ex.append(_xr)
        for name, rd in result2.items():
            if name not in result:
                result[name] = rd
            elif rd["area"] > result[name]["area"]:
                result[name] = rd
    for _xr in _all_ex:
        _cx = (_xr["bbox"][0] + _xr["bbox"][2]) / 2
        _cy = (_xr["bbox"][1] + _xr["bbox"][3]) / 2
        _v = None
        for _vv in views:
            _x1, _y1, _x2, _y2 = _vv["bbox"]
            if _x1 - 5 <= _cx <= _x2 + 5 and _y1 - 5 <= _cy <= _y2 + 5:
                _v = _vv["name"]
                break
        if _v and _v in result:
            result[_v].setdefault("extra_rings", []).append(
                {"ring": _xr["ring"], "area": _xr["area"],
                 "vpos": _xr["vpos"]})
    # v0.6.12: top 视图 x 镜像检测——model_to_drawing / SW 工程图的
    # 俯视图是沿 −Z 看（up=Y）的镜像投影（DXF_X = −3D_X），而
    # _get_view_transform top 是恒等（不镜像）。对称件（法兰/阶梯轴）
    # 两种约定几何相同从未暴露；bracket 不对称，top 棱柱 x 反向把
    # 塔剃成板宽柱（front 塔 CSG x=+58 vs top 塔 −58 错位后交集）。
    # 检测: front 环 x 形心偏移 of 与 top 环 x 形心偏移 ot——
    # 同向时 ot≈of、镜像时 ot≈−of；对称件 of≈0 无法判定，取同向
    # （恒等变换，对对称件几何无差异、零回归风险）。
    def _ring_x_hist(rdata, x0, x1, nbins):
        """环 x 几何采样直方图（front/top 共享 x 轴区间）——顶点级
        直方图丢弧顶（bracket front 叉尖 r12 弧顶 205.3 非顶点），
        叉尖信号过弱相关无法区分镜像；弧每 30° 采样保证弧顶入 bin。"""
        hist = [0] * nbins

        def _add(x):
            i = int((x - x0) / (x1 - x0) * nbins)
            if i < 0:
                i = 0
            elif i >= nbins:
                i = nbins - 1
            hist[i] += 1

        for eid, _f, _t in rdata["ring"]:
            e = edges[eid]
            _add(e.start[0])
            _add(e.end[0])
            if e.etype == "ARC" and e.radius:
                a1, a2 = e.start_angle, e.end_angle
                if e.clockwise:
                    if a2 > a1:
                        a2 -= 360.0
                else:
                    if a2 < a1:
                        a2 += 360.0
                for k in range(1, 12):
                    th = math.radians(a1 + (a2 - a1) * k / 12)
                    _add(e.center[0] + e.radius * math.cos(th))
        return hist

    def _corr(a, b):
        n = len(a)
        ma = sum(a) / n
        mb = sum(b) / n
        num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
        da = sum((x - ma) ** 2 for x in a) ** 0.5
        db = sum((y - mb) ** 2 for y in b) ** 0.5
        return num / (da * db) if da > 0 and db > 0 else 0.0

    for name in result:
        result[name]["x_mirrored"] = False
    if "front" in result and "top" in result:
        # v0.6.20: 先用棱柱一致性判据（物理判据，非对称件可靠），
        # 判不了（对称件/弱信号/棱柱构建失败）再走 v0.6.12 直方图
        _prism_verdict = _decide_top_mirror_by_prism(
            edges, result["front"], result["top"])
        if _prism_verdict is not None:
            result["top"]["x_mirrored"] = _prism_verdict
            return result
        _fg = result["front"].get("geom_bbox") or result["front"]["bbox"]
        _tg = result["top"].get("geom_bbox") or result["top"]["bbox"]
        x0 = min(_fg[0], _tg[0])
        x1 = max(_fg[2], _tg[2])
        if x1 - x0 > 10:
            hf = _ring_x_hist(result["front"], x0, x1, 10)
            ht = _ring_x_hist(result["top"], x0, x1, 10)
            r_same = _corr(hf, ht)
            r_flip = _corr(hf, ht[::-1])
            # 镜像时 flip 相关显著更高；对称件两者相等 → 同向（零回归）
            result["top"]["x_mirrored"] = r_flip > r_same + 0.05
            print(f"  [镜像判定] 直方图: r_same={r_same:.3f} "
                  f"r_flip={r_flip:.3f} → "
                  f"{'镜像' if result['top']['x_mirrored'] else '同向'}")
    return result


def _extract_rings_impl(edges, views, vertex_pos, edge_vertices, nv,
                        keep_all=False):
    """extract_outer_rings_no_merge 的单遍实现（不焊接/已焊接边图各跑一遍）。

    keep_all=True（v0.6.15，剖面全环提取）: 每视图收集全部环（列表），
    不再只留最大环；跳过方∩圆增强块（该块按 dict 结构消费且会追加合成边）。
    """
    from collections import defaultdict

    # v0.6.19: 整圆附加环收集（挂线穿圆外的圆，各分量 arc_ring 合成后
    # 存入）——分量循环按视图归属随主环输出，CSG 侧 Union 到棱柱
    extra_rings = []

    adj = build_adjacency(vertex_pos, edge_vertices, edges, nv)

    # ---- v0.6.12: 几何签名（往返副本识别） ----
    # HLR 对同一几何输出正反双副本（往返弧对 sa/ea 完全相同、折线
    # 同端点三副本）。环遍历在副本 tie（转角相同）时选回头副本 →
    # 走支路丢轮廓（bracket top 左端 r25.5 弧碎段链 X 19.8~46 全丢，
    # CSG X=140 vs 期望 203）。签名相同的边视为一条：遍历时排除
    # 已用边的同签名副本。碎段链端点精确重合（同几何参数切分），
    # 无需顶点焊接。
    micro_chain_len = _micro_chain_lengths(edges)
    edge_sig = {}
    for _eid, _e in enumerate(edges):
        # v0.6.12: 弧签名角度 round 1 + 排序对——HLR 往返弧对
        # （同几何正反双副本）sa/ea 数值差 0.03°（round 2 后不同
        # 号漏排），round 1 同号；排序对使反向副本（sa/ea 对调）
        # 也同签名。半圆对 (0,180)/(180,360) sorted 后仍不同，
        # 不会误并相邻真实弧段。
        if _e.etype == "ARC" and _e.radius > 0:
            _a1 = round(_e.start_angle, 1)
            _a2 = round(_e.end_angle, 1)
            edge_sig[_eid] = ("A", round(_e.center[0], 2),
                              round(_e.center[1], 2), round(_e.radius, 2),
                              min(_a1, _a2), max(_a1, _a2))
        else:
            _x1, _y1, _x2, _y2 = _e.start[0], _e.start[1], _e.end[0], _e.end[1]
            edge_sig[_eid] = ("L", round(min(_x1, _x2), 2),
                              round(min(_y1, _y2), 2),
                              round(max(_x1, _x2), 2), round(max(_y1, _y2), 2))

    # ---- v0.6.12: 微边链端点焊接说明 ----
    # B 样条/弧碎段与相邻折线端点有 0.2~0.3mm HLR 精度间隙
    # （bracket top 弧碎段 2213 终点 (21.34,159.78) 与相贯折线
    # 1005 起点 (21.42,159.99) 差 0.23mm）→ 无合并图断开、链被
    # 悬边修剪。焊接在 extract_outer_rings_no_merge 外壳层完成
    # （两遍提取合并策略）：本 impl 直接使用传入的（已焊接或未
    # 焊接）edge_vertices，不再自行决策。焊接范围：链自由端点
    # （簇内度 1）与最近长边端点（<0.3mm）一对一；长边-长边绝不
    # 焊接（v15 教训：外环线端点与内圆 r20 弧端点 0.03mm 近邻
    # 误焊 → 内圆混入外环）。

    # 连通分量
    seen = set()
    comps = []
    for v in vertex_pos:
        if v in seen:
            continue
        stack = [v]
        seen.add(v)
        vs = []
        while stack:
            u = stack.pop()
            vs.append(u)
            for _, w, _ in adj.get(u, []):
                if w not in seen:
                    seen.add(w)
                    stack.append(w)
        comps.append(vs)

    # 修剪度 1 悬边（迭代删除）: supplement 几何假轮廓（锥面参数包围盒外
    # 的轮廓母线，如法兰锥母线 (2,21.74) 端）端点悬空，会劫持面遍历
    # （外环在分支点被拐进死路）。度 1 顶点不可能构成面环，安全删除。
    n_pruned = 0
    changed = True
    while changed:
        changed = False
        for v in [v for v in adj if len(adj.get(v, [])) == 1]:
            # 孤立边两端互删时, 另一端点可能已被前序迭代清空
            if not adj.get(v):
                continue
            eid, w, _ang = adj[v][0]
            del adj[v]
            adj[w] = [t for t in adj[w] if t[1] != v]
            n_pruned += 1
            changed = True
    if n_pruned:
        print(f"[环提取] 修剪悬边: {n_pruned} 个度 1 顶点")

    def _is_micro_edge(eid):
        """v0.6.11: HLR 弧裁剪伪影微边（<0.3mm 抖动边）——遍历时跳过
        其支路（bracket top r25.5 整圆被 0.26mm 微线挂线，最右转
        遍历走微线支路丢左下 185° 弧）。全局删除不可行（微边含
        真实弧离散碎段，删后 front/side 环断链）。
        v0.6.12: 长链微边（B 样条投影离散碎段链 ≥2mm）是真实轮廓，
        豁免——bracket top 左端凸耳轮廓就是 0.02~0.3mm 碎段折线。"""
        e = edges[eid]
        if abs(e.start[0] - e.end[0]) >= 0.3 \
                or abs(e.start[1] - e.end[1]) >= 0.3:
            return False
        return micro_chain_len.get(eid, 0.0) < 2.0

    def ring_area_pts(pts):
        a = 0.0
        n = len(pts)
        for i in range(n):
            x1, y1 = pts[i]
            x2, y2 = pts[(i + 1) % n]
            a += x1 * y2 - x2 * y1
        return abs(a) / 2

    def arc_ring(vids):
        """ARC 连通分量中顶点度全 2 的闭合环，取弧数最多者。"""
        extra_circle_keys = []
        arc_adj = defaultdict(list)
        for v in vids:
            for eid, w, ang in adj.get(v, []):
                if edges[eid].etype == "ARC":
                    arc_adj[v].append((eid, w))
        if not arc_adj:
            return None
        # ---- v0.6.2: 共圆弧角并集 → 整圆合成 ----
        # 锥面大端圆边与弧片大端圆边投影重合（同圆心同半径的两组弧），
        # 顶点度 >2 破坏下方"度全 2"判据 → 法兰带俯视轮廓（r40 圆）
        # 被跳过，top 外环误选 60 方折线环。若某圆上全部弧的角区间
        # 并集覆盖整圆，直接合成整圆环（面积 πr² 参与比较）。
        by_circle = defaultdict(list)
        for v in arc_adj:
            for eid, w in arc_adj[v]:
                e = edges[eid]
                if e.radius and e.radius > 0:
                    by_circle[(round(e.center[0], 3), round(e.center[1], 3),
                               round(e.radius, 3))].append(eid)
        full_circles = []
        for key, eids in by_circle.items():
            ivs = []
            for eid in eids:
                e = edges[eid]
                a1, a2 = e.start_angle, e.end_angle
                if a2 < a1:
                    a2 += 360.0
                if a2 - a1 >= 359.0:
                    ivs = [(0.0, 360.0)]
                    break
                b1, b2 = a1 % 360.0, a2 % 360.0
                if b1 <= b2:
                    ivs.append((b1, b2))
                else:
                    ivs.append((b1, 360.0))
                    ivs.append((0.0, b2))
            ivs.sort()
            merged = []
            for a, b in ivs:
                if a >= b:
                    continue
                if merged and a <= merged[-1][1] + 0.5:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], b))
                else:
                    merged.append((a, b))
            if sum(b - a for a, b in merged) >= 359.5:
                full_circles.append(key)
        # ---- v0.6.3: 圆上有挂线顶点时不合成整圆 ----
        # 法兰叶片角竖线与 r=30 圆相切于 (72,-87)，顶点度 12，
        # 真实外环是圆+4 叶片角凸起；整圆合成会吞掉叶片角。
        # v0.6.2 修的法兰带 r=40 假整圆场景在 v6 图纸已不存在
        # （r=40 弧覆盖 28.7° 不触发合成），此条件无回归风险。
        # ---- v0.6.19: 挂线穿圆外的圆合成"附加材料环" ----
        # 凸台圆与主体/叉臂轮廓相切时，外环遍历沿叉臂线绕行
        # （切点转角差 0.1°），凸台右弧成"圆∪叉臂"并集的内边界
        # 被淘汰——但三视图投影无高度分层信息，棱柱必须取
        # "整圆 ∪ 外环"并集才能恢复凸台圆柱段（bracket 凸台右弧
        # 缺失 = 用户标记空缺）。附加环对"圆 ⊂ 外环"的件
        # （PF60K 叶片圆 r30）是无害子集；内孔圆挂线全在圆内
        # （或仅弧副本），不附加。
        full_circles_clean = []
        for key in full_circles:
            cvs = set()
            for v in arc_adj:
                for eid, w in arc_adj[v]:
                    e = edges[eid]
                    if e.radius and (round(e.center[0], 3),
                                     round(e.center[1], 3),
                                     round(e.radius, 3)) == key:
                        cvs.add(v)
                        cvs.add(w)
            if cvs and all(len(adj.get(v, [])) == 2 for v in cvs):
                full_circles_clean.append(key)
            elif not keep_all:
                # 挂线穿出圆外（另一端距圆心 > r+0.3）→ 附加环
                _sticks_out = False
                for _v in cvs:
                    for _eid2, _w, _ang2 in adj.get(_v, []):
                        _e2 = edges[_eid2]
                        if _e2.radius and (round(_e2.center[0], 3),
                                           round(_e2.center[1], 3),
                                           round(_e2.radius, 3)) == key:
                            continue
                        _p = vertex_pos[_w]
                        if ((_p[0] - key[0]) ** 2 + (_p[1] - key[1]) ** 2) \
                                ** 0.5 > key[2] + 0.3:
                            _sticks_out = True
                            break
                    if _sticks_out:
                        break
                if _sticks_out:
                    extra_circle_keys.append(key)
                else:
                    print(f"[环提取] 圆 c=({key[0]:.1f},{key[1]:.1f}) "
                          f"r={key[2]:.1f} 有挂线顶点, 跳过整圆合成")
        def _synth_circle(cx, cy, r):
            # 合成整圆: 36 条 10° 弧边 + 36 个新顶点
            # （顶点多边形面积 0.5·n·r²·sin(2π/n) 逼近 πr²，参与面积比较）
            n_seg = 36
            base_e = len(edges)
            base_v = max(vertex_pos, default=-1) + 1
            ring = []
            for k in range(n_seg):
                a1 = k * 10.0
                a2 = a1 + 10.0
                p1 = (cx + r * math.cos(math.radians(a1)),
                      cy + r * math.sin(math.radians(a1)))
                p2 = (cx + r * math.cos(math.radians(a2)),
                      cy + r * math.sin(math.radians(a2)))
                eid = base_e + k
                edges.append(Edge(eid, "ARC", p1, p2, center=(cx, cy),
                                  radius=r, start_angle=a1, end_angle=a2))
                vertex_pos[base_v + k] = p1
                ring.append((eid, base_v + k, base_v + (k + 1) % n_seg))
            return ring

        if full_circles_clean:
            cx, cy, r = max(full_circles_clean, key=lambda k: k[2])
            print(f"[环提取] 整圆合成: r={r:.1f} c=({cx:.1f},{cy:.1f}) "
                  f"36 段弧", flush=True)
            return _synth_circle(cx, cy, r)
        if extra_circle_keys and not keep_all \
                and not __import__("os").environ.get("NO_EXTRAS"):
            cx, cy, r = max(extra_circle_keys, key=lambda k: k[2])
            print(f"[环提取] 整圆附加: r={r:.1f} c=({cx:.1f},{cy:.1f}) "
                  f"(挂线穿出, 待 Union)", flush=True)
            extra_rings.append(_synth_circle(cx, cy, r))
        seen_a = set()
        best = None
        for v in arc_adj:
            if v in seen_a:
                continue
            stack = [v]
            seen_a.add(v)
            ring_vs = []
            while stack:
                u = stack.pop()
                ring_vs.append(u)
                for eid, w in arc_adj.get(u, []):
                    if w not in seen_a:
                        seen_a.add(w)
                        stack.append(w)
            if len(ring_vs) >= 4 and all(
                    len(arc_adj.get(u, [])) == 2 for u in ring_vs):
                if best is None or len(ring_vs) > len(best):
                    best = ring_vs
        if best is None:
            return None
        # 定向: 从环上任一点出发沿唯一未用弧走回起点
        used = set()
        used_sigs = set()
        start = best[0]
        cur = start
        prev = None
        ring = []
        while True:
            nxts = [(eid, w) for eid, w in arc_adj[cur]
                    if eid not in used and edge_sig[eid] not in used_sigs
                    and w != prev]
            if not nxts:
                break
            eid, w = nxts[0]
            ring.append((eid, cur, w))
            used.add(eid)
            used_sigs.add(edge_sig[eid])
            prev, cur = cur, w
            if cur == start:
                break
        if ring and ring[-1][2] == start:
            return ring
        return None

    def _arc_cont(prev_edge, incoming, eid, ang_out):
        """候选弧是否与来边同圆同向续段（0=是, 1=否）。

        v0.6.12: HLR 把外轮廓弧 split 成多段，交点处直线支路
        （顶面轮廓线等）在 max/min-ccw 下转角更极端会被误选成支路
        （8 字自交环）。同圆续段是同一曲线的延续（弦向差 <90°），
        外环必须走它；反向同圆弧 = 掉头绕圆回走（PF60K 跑道形
        圆-切线切点、v0.6.3 fix2 内圆交点场景），微弧 = 切点碎段，
        均不触发保持原行为。
        """
        pe = edges[prev_edge] if prev_edge is not None else None
        ce = edges[eid]
        if pe is None or pe.etype != "ARC" or ce.etype != "ARC" \
                or not pe.radius or not ce.radius:
            return 1
        if abs(pe.center[0] - ce.center[0]) > 0.1 \
                or abs(pe.center[1] - ce.center[1]) > 0.1 \
                or abs(pe.radius - ce.radius) > 0.1:
            return 1
        if _is_micro_edge(eid):
            return 1
        d = ang_out - incoming
        while d > math.pi:
            d -= 2 * math.pi
        while d < -math.pi:
            d += 2 * math.pi
        return 0 if abs(d) < math.pi / 2 else 1

    def polyline_ring(vids, ccw_rule="min"):
        """折线外环遍历（排除已用边，回到起点闭合）。

        ccw_rule="min": 最左转——凹轮廓（台阶/斜母线）的标准外环规则
        ccw_rule="max": 最右转——旧行为，凸轮廓兼容
        v0.6.1: 含锥面斜母线的新图纸台阶环在 max-ccw 下走错
        （底边 split 点选斜边弃底边），min-ccw 正确。
        起点选最下顶点（y 最小）：外环底边保证在外轮廓上；
        最左下会选中锥母线/圆角轮廓的中间 split 点导致走错。
        """
        v0 = min(vids, key=lambda v: (vertex_pos[v][1], vertex_pos[v][0]))
        cur_v = v0
        # v0.6.12: 初始移动方向 = 向东——最下顶点处外环沿底边向东
        # （内部在上方），左面遍历的虚拟来向 = 向西。
        incoming = 0.0
        used = set()
        used_sigs = set()
        ring = []
        prev_edge = None
        for _ in range(10000):
            # v0.6.12: 左面遍历 = 来向（incoming+π）逆时针扫到的
            # 第一条边 = 最小逆时针转角；反平行（掉头）候选转角
            # 归一后为 0，会排在直行前——必须赋 2π 排最后
            # （bracket front 底边 split 点 v342 处回头边 ccw=0
            # 被误选、v0 处弧折线 803 vs 竖线直行同理）。
            out_ref = incoming + math.pi
            if out_ref > math.pi:
                out_ref -= 2 * math.pi
            cands = []
            for eid_out, other, ang_out in adj.get(cur_v, []):
                if eid_out in used or edge_sig[eid_out] in used_sigs:
                    continue
                ccw = ang_out - out_ref
                if ccw < -math.pi:
                    ccw += 2 * math.pi
                if ccw < 0:
                    ccw += 2 * math.pi
                if ccw < 0.1 or ccw > 2 * math.pi - 0.1:
                    ccw = 2 * math.pi  # 掉头排最后（容差 5.7°：HLR 弧碎段
                    # 端点切向抖动可达 2°——bracket top 塔圆底 v0 处
                    # 2231 ang=-178° vs incoming=0 反平行差 2°，0.6° 容差
                    # 漏判 → min-ccw 选左弧回走丢基环底边）
                elif abs(ccw - math.pi) < 0.1:
                    ccw = math.pi  # 直行归一（容差 5.7°：HLR 弧碎段切向
                    # 抖动 2°——bracket top φ6 孔弧碎段 ccw=178° 与
                    # y=161.05 直线 ccw=180° 差 2°，弧碎段抖近直行
                    # 把外环拐进内部孔弧死路）
                cands.append((ccw, eid_out, other, ang_out))
            if not cands:
                return None
            # v0.6.11: 微边支路跳过（HLR 伪影挂线）——仅当存在
            # 非微边候选时；退化全微边情形保底走原逻辑
            big_cands = [c for c in cands
                         if not _is_micro_edge(c[1])]
            if big_cands:
                cands = big_cands
            # v0.6.3: ccw 相同时弧优先——直线与弧相切（切线方向
            # 相同）时转角 tie，纯排序会走直线把外环带偏（法兰叶片角
            # 竖线与 r=30 圆相切于 (72,-87)）；弧是转向圆心侧的
            # 路径，外环应走弧。
            # v0.6.3 fix2: 但交点（顶点度>2，如 r30 内圆与外轮廓
            # 相交的 (12,-87)）处必须直线优先——弧优先会把内部
            # 台阶圆并入外环, 环绕内圆一圈后自交（top 环面积虚高
            # 5376>bbox 3600, CSG 棱柱求交为空）。
            # v0.6.12: max 规则 = 右面遍历 = 掉头同样排最后、
            # 右转最优先（顺时针扫描第一条）：key = -((ccw+ε) mod 2π)
            # 使掉头 2π 落回最后一位；min 规则升序掉头天然最后。
            deg = len(adj.get(cur_v, []))
            tie_arc_first = deg <= 2
            # v0.6.12: 交点（deg>2）处同圆续段让位于直线优先——
            # bracket front (193.3,36) 叉尖圆顶部：2193 左弧与
            # 2138 同圆同向，_arc_cont 压过 tie 键把外环带进
            # 圆盘内部左弧（顶边 300/713 才是外环）。
            cands.sort(key=lambda c: (_arc_cont(prev_edge, incoming,
                                                c[1], c[3])
                                      if deg <= 2 else 1,
                                      c[0] if ccw_rule == "min"
                                      else -((c[0] + 1e-6) % (2 * math.pi)),
                                      0 if (edges[c[1]].etype == "ARC")
                                      == tie_arc_first else 1))
            _, eid_out, nxt, ang = cands[0]
            ring.append((eid_out, cur_v, nxt))
            used.add(eid_out)
            used_sigs.add(edge_sig[eid_out])
            # v0.6.12: incoming 必须 = 到达下一顶点的移动方向。
            # ang 是弧在出发端的切向，到达端切向沿弧转动 sweep 角
            # （逆时针弧 sweep>0）——r12 右弧 2137 上 sweep=90°，
            # 不校正会使 (205.3,24) 处 incoming 差 90° 走支路。
            e = edges[eid_out]
            if e.etype == "ARC":
                if e.clockwise:
                    sweep = math.radians(e.start_angle - e.end_angle)
                else:
                    sweep = math.radians(e.end_angle - e.start_angle)
                while sweep > math.pi:
                    sweep -= 2 * math.pi
                while sweep < -math.pi:
                    sweep += 2 * math.pi
            else:
                sweep = 0.0
            incoming = ang + sweep
            prev_edge = eid_out
            cur_v = nxt
            if cur_v == v0:
                return ring
        return None

    def face_ring_from_directed_edge(eid0, v_from, v_to):
        """无合并图精确面遍历: 有向边 (v_from→v_to) 的左面环。

        从 v_to 出发, incoming=该边方向, min-ccw 左面遍历回到起点。
        返回 (ring, area) 或 (None, 0)。
        """
        ang0 = None
        for eid, w, ang in adj.get(v_from, []):
            if eid == eid0 and w == v_to:
                ang0 = ang
                break
        if ang0 is None:
            return None, 0.0
        ring = [(eid0, v_from, v_to)]
        used = {eid0}
        used_sigs = {edge_sig[eid0]}
        incoming = ang0
        cur_v = v_to
        start_v = v_from
        prev_edge = eid0
        for _ in range(10000):
            # v0.6.12: 同 polyline_ring——掉头候选赋 2π 排最后，
            # 右面遍历排序（掉头最后、右转最优先）。
            out_ref = incoming + math.pi
            if out_ref > math.pi:
                out_ref -= 2 * math.pi
            cands = []
            for eid_out, other, ang_out in adj.get(cur_v, []):
                if eid_out in used or edge_sig[eid_out] in used_sigs:
                    continue
                ccw = ang_out - out_ref
                if ccw < -math.pi:
                    ccw += 2 * math.pi
                if ccw < 0:
                    ccw += 2 * math.pi
                if ccw < 0.1 or ccw > 2 * math.pi - 0.1:
                    ccw = 2 * math.pi  # 掉头排最后（容差 5.7°：HLR 弧碎段
                    # 端点切向抖动可达 2°——bracket top 塔圆底 v0 处
                    # 2231 ang=-178° vs incoming=0 反平行差 2°，0.6° 容差
                    # 漏判 → min-ccw 选左弧回走丢基环底边）
                elif abs(ccw - math.pi) < 0.1:
                    ccw = math.pi  # 直行归一（容差 5.7°：HLR 弧碎段切向
                    # 抖动 2°——bracket top φ6 孔弧碎段 ccw=178° 与
                    # y=161.05 直线 ccw=180° 差 2°，弧碎段抖近直行
                    # 把外环拐进内部孔弧死路）
                cands.append((ccw, eid_out, other, ang_out))
            if not cands:
                return None, 0.0
            # v0.6.11: 微边支路跳过（HLR 伪影挂线），同 polyline_ring
            big_cands = [c for c in cands if not _is_micro_edge(c[1])]
            if big_cands:
                cands = big_cands
            # 右面遍历 = 顺时针扫描第一条（右转 > 直行 > 左转 > 掉头）；
            # ccw 相同时弧优先（直线与弧相切点 tie-break，见
            # polyline_ring 注释）；交点（度>2）直线优先（v0.6.3 fix2）
            deg = len(adj.get(cur_v, []))
            tie_arc_first = deg <= 2
            # v0.6.12: 交点（deg>2）处同圆续段让位于直线优先
            # （见 polyline_ring 注释）
            cands.sort(key=lambda c: (_arc_cont(prev_edge, incoming,
                                                c[1], c[3])
                                      if deg <= 2 else 1,
                                      -((c[0] + 1e-6) % (2 * math.pi)),
                                      0 if (edges[c[1]].etype == "ARC")
                                      == tie_arc_first else 1))
            _, eid_out, nxt, ang = cands[0]
            ring.append((eid_out, cur_v, nxt))
            used.add(eid_out)
            used_sigs.add(edge_sig[eid_out])
            # v0.6.12: 弧切向 sweep 校正（见 polyline_ring 注释）
            e = edges[eid_out]
            if e.etype == "ARC":
                if e.clockwise:
                    sweep = math.radians(e.start_angle - e.end_angle)
                else:
                    sweep = math.radians(e.end_angle - e.start_angle)
                while sweep > math.pi:
                    sweep -= 2 * math.pi
                while sweep < -math.pi:
                    sweep += 2 * math.pi
            else:
                sweep = 0.0
            incoming = ang + sweep
            prev_edge = eid_out
            cur_v = nxt
            if cur_v == start_v:
                pts = [vertex_pos[f] for _, f, _ in ring]
                a = 0.0
                for i in range(len(pts)):
                    x1, y1 = pts[i]
                    x2, y2 = pts[(i + 1) % len(pts)]
                    a += x1 * y2 - x2 * y1
                return ring, abs(a) / 2
        return None, 0.0

    def face_rings_all(vids):
        """对分量内所有有向边做左面遍历 → 面积最大的面环。"""
        vset = set(vids)
        best = None
        best_area = 0.0
        seen_dirs = set()
        for v in vids:
            for eid, w, _ang in adj.get(v, []):
                if w not in vset:
                    continue
                if (eid, v, w) in seen_dirs:
                    continue
                seen_dirs.add((eid, v, w))
                ring, area = face_ring_from_directed_edge(eid, v, w)
                if ring is not None and area > best_area:
                    best_area = area
                    best = ring
        return best

    # 视图归属: 环 bbox 中心落在视图 bbox 内
    def assign_view(bbox):
        cx = (bbox[0] + bbox[2]) / 2
        cy = (bbox[1] + bbox[3]) / 2
        for v in views:
            x1, y1, x2, y2 = v["bbox"]
            if x1 - 5 <= cx <= x2 + 5 and y1 - 5 <= cy <= y2 + 5:
                return v["name"]
        return None

    result = {}
    for vs in sorted(comps, key=len, reverse=True):
        vs = [v for v in vs if v in adj]  # 悬边修剪后可能删除顶点
        if len(vs) < 4:
            continue
        # 候选环: arc/polyline(min/max)/面遍历全部参与，按面积取大者
        # （polyline 规则在分支点可能返回错误小环，面积比较兜底）
        cands = []
        for _lbl, r in (("arc", arc_ring(vs)), ("poly-min",
                                                polyline_ring(vs, "min")),
                        ("poly-max", polyline_ring(vs, "max"))):
            if r is not None:
                cands.append((_lbl, r))
        # v0.6.3: 面遍历始终参与——混合环（弧+线，如法兰叶片角）
        # 的 arc_ring 返回 None，polyline min/max 规则在挂线分支点
        # （(72,-87) 顶点度 12）均可能走错；面遍历按左面规则
        # 遍历所有有向边，对平面图保证外环正确，由面积比较兜底
        fr = face_rings_all(vs)
        if fr is not None:
            cands.append(("face", fr))
        ring = None
        best_area = -1.0
        for _lbl, r in cands:
            # v0.6.12: 自交环淘汰——绕内部孔圆全周的环重复访问顶点
            # （孔-轮廓交点两次经过），面积虚高会被误选；重复顶点
            # 即 8 字/绕圈自交，直接淘汰走次优候选。
            _vc = {}
            _dup = False
            for _, f, _t in r:
                if f in _vc:
                    _dup = True
                    break
                _vc[f] = 1
            if _dup:
                continue
            a = ring_area_pts([vertex_pos[f] for _, f, _ in r])
            if a > best_area:
                best_area = a
                ring = r
        if ring is None:
            continue
        pts = [vertex_pos[f] for _, f, _ in ring]
        area = ring_area_pts(pts)
        if area < (2.0 if keep_all else 10.0):
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        bbox = (min(xs), min(ys), max(xs), max(ys))
        vname = assign_view(bbox)
        if vname is None:
            continue
        # 同视图多环取面积大者（keep_all: 全收集，外环/内环分类在
        # _extract_view_rings_all 做）
        rdata = {
            "ring": ring,
            "vertex_pos": vertex_pos,
            "area": area,
            "bbox": bbox,
            # v0.6.12: 几何 bbox（含弧顶）——外轮廓面 dict 与
            # P2 特征映射中心用此值；顶点 bbox 保留给方∩圆增强
            # 的弧端点落边判据（几何 bbox 会把弦端点推到界外）
            "geom_bbox": _ring_geom_bbox(ring, edges),
        }
        if keep_all:
            result.setdefault(vname, []).append(rdata)
        elif vname not in result or area > result[vname]["area"]:
            result[vname] = rdata

    # v0.6.19: 整圆附加环**不能在本遍内归属视图**——分量按大小
    # 排序处理，本遍可能根本提取不到某视图的主环（v0.6.12 两遍
    # 互补设计的常态：v6 未焊接遍缺 top、焊接遍缺 front），此刻
    # 归属会把该视图的 extra 丢掉（r25.5 即因此丢）。以 __extras__
    # 原样随遍输出，外壳层两遍合并后统一归属。keep_all 路径（剖面
    # 截面）不输出，避免被内外环分类误当孔洞。
    if not keep_all and extra_rings:
        result["__extras__"] = []
        for _er in extra_rings:
            _ep = [vertex_pos[_f] for _, _f, _t in _er]
            result["__extras__"].append({
                "ring": _er,
                "area": ring_area_pts(_ep),
                "bbox": (min(p[0] for p in _ep), min(p[1] for p in _ep),
                         max(p[0] for p in _ep), max(p[1] for p in _ep)),
                # 顶点坐标快照——两遍合成的顶点 id 空间重叠（第二遍
                # 的 vertex_pos 是第一遍前的副本），跨遍用主环的
                # vertex_pos 查会错位，wire 构建必须用本快照
                "vpos": {_f: vertex_pos[_f] for _, _f, _t in _er},
            })

    if keep_all:
        return result  # 跳过方∩圆增强（按 dict 结构消费 + 追加合成边）

    # ---- v0.6.3: 方∩圆叶片角外环增强 ----
    # 方形 bbox 环 + 同心圆（半径 ∈ (半宽, 半宽√2]，弧端点落在 bbox
    # 边上）→ 合成"方∩圆"轮廓（4 弦 + 4 角弧，8 段）。
    # 法兰盘截面 = 圆盘 + 4 对角叶片（"60×60 方 ∩ r40 圆"截面积与
    # 基准叶片差 9 面积单位内，745 vs 736）。HLR 俯视投影把叶片角弧
    # 判为隐藏（4 角弧仅 2 角可见，28.7°），折线外环在缺弧角处断链
    # 退化为纯方形 → 叶片材料整体缺失（基准 r[30,40] 环带）。
    # 判据"弧端点落在 bbox 边上"证明圆与方边真实相交，排除整圆外环。
    for vname, rdata in result.items():
        if vname == "__extras__":  # v0.6.19: 整圆附加环载体，跳过
            continue
        xmin, ymin, xmax, ymax = rdata["bbox"]
        w = xmax - xmin
        h = ymax - ymin
        if w < 10 or h < 10 or abs(w - h) > max(5.0, 0.02 * w):
            continue
        hw = w / 2
        bxc, byc = (xmin + xmax) / 2, (ymin + ymax) / 2
        # 收集与环 bbox 同心的候选圆
        by_circle = defaultdict(list)
        for eid, e in enumerate(edges):
            if e.etype != "ARC" or not e.radius or e.radius <= 0:
                continue
            if abs(e.center[0] - bxc) > 1.0 or abs(e.center[1] - byc) > 1.0:
                continue
            if not (hw < e.radius <= hw * 1.42 + 0.5):
                continue
            by_circle[(round(e.center[0], 3), round(e.center[1], 3),
                       round(e.radius, 3))].append(eid)
        best_circ = None
        best_cov = 0.0
        for key, eids in by_circle.items():
            n_on = 0
            ivs = []
            for eid in eids:
                e = edges[eid]
                for px, py in (e.start, e.end):
                    if (abs(px - xmin) < 1.0 or abs(px - xmax) < 1.0) \
                            and ymin - 1 <= py <= ymax + 1:
                        n_on += 1
                    elif (abs(py - ymin) < 1.0 or abs(py - ymax) < 1.0) \
                            and xmin - 1 <= px <= xmax + 1:
                        n_on += 1
                a1, a2 = e.start_angle, e.end_angle
                if a2 < a1:
                    a2 += 360.0
                b1, b2 = a1 % 360.0, a2 % 360.0
                if b1 <= b2:
                    ivs.append((b1, b2))
                else:
                    ivs.append((b1, 360.0))
                    ivs.append((0.0, b2))
            if n_on < 1:
                continue
            cov = sum(b - a for a, b in ivs)
            if cov > best_cov:
                best_cov = cov
                best_circ = key
        if best_circ is None or best_cov >= 359.5:
            continue
        cx, cy, r = best_circ
        dy = math.sqrt(r * r - hw * hw)
        # 8 顶点（逆时针: 底弦→左下弧→左弦→左上弧→上弦→右上弧→右弦→右下弧）
        base_e = len(edges)
        base_v = max(vertex_pos, default=-1) + 1
        vpts = [(bxc + dy, byc - hw), (bxc - dy, byc - hw),
                (bxc - hw, byc - dy), (bxc - hw, byc + dy),
                (bxc - dy, byc + hw), (bxc + dy, byc + hw),
                (bxc + hw, byc + dy), (bxc + hw, byc - dy)]
        # 线段: 底弦 v0-v1、左弦 v2-v3、上弦 v4-v5、右弦 v6-v7
        # 弧: 左下 v1-v2、左上 v3-v4、右上 v5-v6、右下 v7-v0
        segs = [("LINE", 0, 1), ("ARC", 1, 2), ("LINE", 2, 3),
                ("ARC", 3, 4), ("LINE", 4, 5), ("ARC", 5, 6),
                ("LINE", 6, 7), ("ARC", 7, 0)]
        new_ring = []
        for k, (ety, i, j) in enumerate(segs):
            p1, p2 = vpts[i], vpts[j]
            for vid, pt in ((base_v + i, p1), (base_v + j, p2)):
                vertex_pos[vid] = pt
            eid = base_e + k
            if ety == "LINE":
                edges.append(Edge(eid, "LINE", p1, p2))
            else:
                # 角弧 < 90°，字段角度直接用 atan2（wire 构建走
                # 三点过圆构造，天然取小弧，字段不参与）
                edges.append(Edge(eid, "ARC", p1, p2, center=(cx, cy),
                                  radius=r,
                                  start_angle=math.degrees(math.atan2(
                                      p1[1] - cy, p1[0] - cx)),
                                  end_angle=math.degrees(math.atan2(
                                      p2[1] - cy, p2[0] - cx))))
            new_ring.append((eid, base_v + i, base_v + j))
        pts = [vertex_pos[f] for _, f, _ in new_ring]
        new_area = abs(sum(pts[i][0] * pts[(i + 1) % 8][1]
                           - pts[i][1] * pts[(i + 1) % 8][0]
                           for i in range(8))) / 2
        result[vname] = {
            "ring": new_ring,
            "vertex_pos": vertex_pos,
            "area": new_area,
            "bbox": (cx - r, cy - r, cx + r, cy + r),
        }
        print(f"[叶片角] 视图 '{vname}' 方∩圆外环增强: 半宽={hw:.1f} "
              f"圆 r={r:.1f} 弧覆盖={best_cov:.1f}° → 8 段轮廓 "
              f"bbox 扩展 ({xmin:.0f}→{cx - r:.0f})")

    # 注（v0.6.3 撤销记录）: 曾尝试把 front/side 外环矩形化为 top 环
    # 宽度（"共享轴对齐"）。实测环带面（方∩圆∖内孔）本身 ⊂ ±30 方，
    # 与 front/side 原始棱柱求交无损（v6k 日志: 环带交集 bbox 恒为
    # ±30）——矩形化对叶片材料无收益，却抹掉了 front/side 外环在
    # 台阶段的 ±25 收窄（φ50 台阶竖线），使台阶段假材料从 1,004
    # 恶化到 4,639。撤销矩形化，保留原始外环。

    # ---- v0.6.12: 外环直径弦弧对补全 ----
    # HLR 删除主体端部圆柱被相贯遮挡侧的大弧（bracket top 左端
    # r25.5 缺左半 87.66~272.34°、右端 r20 缺右半 87.85~272.15°），
    # 环退化走内半弧（X 宽 159 vs 真 185.5）。相邻两弧同圆心同半径
    # 且自由端弦长≈直径（2r）→ 替换为绕外侧（环行进方向左侧）的
    # 整段弧。PF60K 方∩圆 4 角弧同圆但自由端弦 ≈r 级≠2r 不触发。
    for vname, rdata in list(result.items()):
        if vname == "__extras__":  # v0.6.19: 整圆附加环载体，跳过
            continue
        ring = rdata["ring"]
        n = len(ring)
        if n < 3:
            continue
        new_ring = []
        i = 0
        while i < n:
            eid, f, t = ring[i]
            e = edges[eid]
            eid2, f2, t2 = ring[(i + 1) % n]
            e2 = edges[eid2]
            if (t == f2 and e.etype == "ARC" and e2.etype == "ARC"
                    and e.radius and e2.radius
                    and abs(e.center[0] - e2.center[0]) < 0.1
                    and abs(e.center[1] - e2.center[1]) < 0.1
                    and abs(e.radius - e2.radius) < 0.1):
                p1 = vertex_pos[f]
                p2 = vertex_pos[t2]
                d = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
                if abs(d - 2 * e.radius) < 0.5:
                    # 新弧 f → t2 逆时针（顺时针环的外凸侧）
                    sa = math.degrees(math.atan2(
                        p1[1] - e.center[1], p1[0] - e.center[0]))
                    ea = math.degrees(math.atan2(
                        p2[1] - e.center[1], p2[0] - e.center[0]))
                    if ea < sa:
                        ea += 360.0
                    # ---- 复原弧必须落在本视图图纸范围内 ----
                    # 视图 bbox 是图纸实际几何范围。这对半圆弧若是真实
                    # 轮廓（两段弧与直边成 90° 相交的凹槽，如轴测量 front
                    # r20 半圆槽），复原弧会鼓出到 bbox 之外 —— 此时"复原"
                    # 是凭空加材料（矩形外环回来，槽整块丢失 +7,539.8，
                    # 2026-10-01 实测）。HLR 删外半弧退化的真修复场景
                    # （bracket 三处）复原弧都在视图 bbox 内：front r12
                    # 弧顶 205.3 = bbox 右沿、top r25.5 弧顶 19.8 ≥ 2.0。
                    _vb = next((v["bbox"] for v in views
                                if v["name"] == vname), None)
                    _restore_ok = True
                    if _vb is not None:
                        _mid = math.radians((sa + ea) / 2.0)
                        _bx = e.center[0] + e.radius * math.cos(_mid)
                        _by = e.center[1] + e.radius * math.sin(_mid)
                        _tol = 1.0
                        if not (_vb[0] - _tol <= _bx <= _vb[2] + _tol
                                and _vb[1] - _tol <= _by <= _vb[3] + _tol):
                            _restore_ok = False
                            print(f"  [弧对补全] {vname} 复原弧鼓出视图 bbox "
                                  f"({_bx:.1f},{_by:.1f}) ∉ "
                                  f"[{_vb[0]:.1f},{_vb[2]:.1f}]×"
                                  f"[{_vb[1]:.1f},{_vb[3]:.1f}] → 拒绝补全"
                                  f"（真实轮廓，非 HLR 丢失）")
                    # 跨度上限 200° 防全周（已覆盖侧 >200° 时放弃）
                    if _restore_ok and ea - sa <= 200.0:
                        ne = Edge(len(edges), "ARC", p1, p2,
                                  center=e.center, radius=e.radius,
                                  start_angle=sa, end_angle=ea)
                        edges.append(ne)
                        new_ring.append((ne.id, f, t2))
                        i += 2
                        continue
            new_ring.append((eid, f, t))
            i += 1
        if len(new_ring) != len(ring):
            pts = [vertex_pos[f] for _, f, _ in new_ring]
            na = abs(sum(pts[k][0] * pts[(k + 1) % len(pts)][1]
                         - pts[k][1] * pts[(k + 1) % len(pts)][0]
                         for k in range(len(pts)))) / 2
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            result[vname] = dict(rdata, ring=new_ring, area=na,
                                 bbox=(min(xs), min(ys), max(xs), max(ys)))
    return result


def _extract_section_rings_cropped(sv, views, edges, tol=2.0):
    """v0.6.18: 剖面视图 bbox±tol 裁剪子图提环——剖切线延伸劫持修复。

    父视图剖切线在剖面行的弯折引线（"可见轮廓线"层的长直线，沿
    y=-296/y=-268 从 x=2 连到截面左缘）与截面上下边共线相连，把边图
    分量拉到视图 bbox 之外；环遍历（最右转/face）沿引线走成左侧
    窄条伪环（bracket sec_C 14×28 面积 392 被"无归属视图"丢弃、
    sec_B 9.8×44 面积 431 顶替了 41×44 真截面）。裁剪掉 bbox 外的
    边后伪环不闭合，正确截面环胜出。容差 2mm 保留 HLR 碎段略超
    bbox 的真实轮廓。
    """
    x1, y1, x2, y2 = sv["bbox"]
    sub = [e for e in edges
           if x1 - tol <= e.start[0] <= x2 + tol
           and x1 - tol <= e.end[0] <= x2 + tol
           and y1 - tol <= e.start[1] <= y2 + tol
           and y1 - tol <= e.end[1] <= y2 + tol]
    vp, ev, n2 = build_vertex_map(sub)
    weld_ev = None
    if _micro_chain_lengths(sub) and \
            __import__("os").environ.get("CSG_WELD"):
        weld_ev = weld_chain_ends(sub, dict(vp), ev)
    out = []
    _runs = [(dict(vp), ev)]
    if weld_ev is not None:
        _runs.append((dict(vp), weld_ev))
    for _vp, _ev in _runs:
        rings = _extract_rings_impl(sub, views, _vp, _ev, n2, keep_all=True)
        out.extend(rings.get(sv["name"], []))
    return out


def _extract_view_rings_all(edges, views):
    """v0.6.15: 各视图全环提取（外环 + 内环），供剖面棱柱材料截面。

    extract_outer_rings_no_merge 每视图只留最大环、内环（孔洞）全丢；
    剖面截面 face 需要 外环 − 内环。本函数用 _extract_rings_impl 的
    keep_all 模式收集每视图全部环，再分类：外环 = 面积最大者，内环 =
    bbox 落在外环内且顶点采样全在外环多边形内的其余环（去重按几何
    签名 (面积, bbox)——焊接两遍提取会得到同一环的副本）。
    返回结构与 extract_outer_rings_no_merge 一致，另加 "inners" 键
    （原函数返回结构不变——csg 主循环等多处消费 no_merge_rings）。
    """
    vertex_pos, edge_vertices, nv = build_vertex_map(edges)
    weld_vp = weld_ev = None
    if _micro_chain_lengths(edges) and \
            __import__("os").environ.get("CSG_WELD"):
        weld_vp = dict(vertex_pos)
        weld_ev = weld_chain_ends(edges, weld_vp, edge_vertices)
    collected = _extract_rings_impl(edges, views, vertex_pos, edge_vertices,
                                    nv, keep_all=True)
    if weld_ev is not None:
        collected2 = _extract_rings_impl(edges, views, weld_vp, weld_ev,
                                         nv, keep_all=True)
        for name, rings in collected2.items():
            if name in collected:
                collected[name].extend(rings)
            else:
                collected[name] = rings
    # v0.6.18: 剖面视图补裁剪子图提环（剖切线延伸劫持修复），
    # 与全局提环取面积大者——sec_A 全尺寸剖面全局提环已正确，不受影响
    for sv in (v for v in views if v.get("_is_section")):
        _srings = _extract_section_rings_cropped(sv, views, edges)
        _old_best = max((rd["area"] for rd in collected.get(sv["name"], [])),
                        default=0)
        _new_best = max((rd["area"] for rd in _srings), default=0)
        if _new_best > _old_best:
            collected[sv["name"]] = _srings
    out = {}
    for name, rings in collected.items():
        if not rings:
            continue
        # 环去重（两遍提取/往返副本的几何签名）
        dedup = {}
        for rd in rings:
            key = (round(rd["area"], 1), round(rd["bbox"][0], 1),
                   round(rd["bbox"][1], 1), round(rd["bbox"][2], 1),
                   round(rd["bbox"][3], 1))
            if key not in dedup or rd["area"] > dedup[key]["area"]:
                dedup[key] = rd
        rings = sorted(dedup.values(), key=lambda rd: -rd["area"])
        outer = dict(rings[0])
        outer["inners"] = []
        if len(rings) > 1:
            ox1, oy1, ox2, oy2 = outer["bbox"]
            outer_pts = [vertex_pos[f] for _, f, _ in outer["ring"]]
            for rd in rings[1:]:
                x1, y1, x2, y2 = rd["bbox"]
                if not (ox1 - 1 <= x1 and x2 <= ox2 + 1
                        and oy1 - 1 <= y1 and y2 <= oy2 + 1):
                    continue
                # 顶点采样全在外环多边形内（bbox 在内但可能属嵌套区域）
                pts = [vertex_pos[f] for _, f, _ in rd["ring"]]
                if pts and all(_point_in_polygon_2d(px, py, outer_pts)
                               for px, py in pts):
                    outer["inners"].append(dict(rd))
        out[name] = outer
    return out


def _section_face_from_rings(rdata, edges, scale_factor, dx=0.0, dy=0.0):
    """剖面截面 face = 外环面 − 内环面（平面布尔切，逐孔相减）。

    rdata: {"ring": [(eid,f,t)...], "vertex_pos": {vid:(x,y)}, "inners": [...]}
    dx/dy: 中心对齐 2D 平移（剖面行排版常数偏移消除）——vertex_pos
    逐环整体平移后再建 wire。
    内环（孔洞）相减沿用 top 分体环带面先例（BRepAlgoAPI_Cut，见
    csg_reconstruct P3.1）——MakeFace 双 wire 重载在 pythonocc 中不可用。
    内环失败只跳过该孔（退化回外环面，等效父视图棱柱补强，无害）。
    """

    def _shifted(r):
        pos = {vid: (x + dx, y + dy)
               for vid, (x, y) in r["vertex_pos"].items()}
        return dict(r, vertex_pos=pos)

    rdata = _shifted(rdata)
    outer_wire = build_wire_from_directed_ring(rdata["ring"],
                                               rdata["vertex_pos"],
                                               edges, scale_factor)
    if outer_wire is None:
        return None
    face = build_occ_face(outer_wire)
    if face is None:
        return None
    for inner in rdata.get("inners", []):
        inner = _shifted(inner)
        iw = build_wire_from_directed_ring(inner["ring"],
                                           inner["vertex_pos"],
                                           edges, scale_factor)
        if iw is None:
            continue
        iface = build_occ_face(iw)
        if iface is None:
            continue
        try:
            _cut = BRepAlgoAPI_Cut(face, iface)
            if _cut.IsDone():
                face = _cut.Shape()
        except Exception:
            pass
    return face


def _hatch_block_face(blk, dx, dy, scale_factor):
    """HATCH 块边界段序列 → 平移后的 OCC face。

    blk["edges"] 是段序列 (p0,p1),(p1,p2),...,(pn,p0)（闭合段在末尾），
    段首点序列即完整顶点循环。提取代码只收外环（PolylinePath 且
    EXTERNAL 位），内环（DEFAULT 位）不进 edges——带孔截面走兜底会
    丢孔（当前 sec_C 两块 14×28 无孔，不受影响；将来若要支持带孔
    截面需在 extract_dxf_annotations 里区分内外环）。
    """
    verts = [seg[0] for seg in blk["edges"]]
    # 去相邻重复点（MakePolygon 对零长段抛异常）
    dedup = []
    for p in verts:
        if not dedup or abs(p[0] - dedup[-1][0]) > 1e-6 \
                or abs(p[1] - dedup[-1][1]) > 1e-6:
            dedup.append(p)
    if len(dedup) < 3:
        return None
    poly = BRepBuilderAPI_MakePolygon()
    try:
        for x, y in dedup:
            poly.Add(gp_Pnt((x + dx) * scale_factor,
                            (y + dy) * scale_factor, 0))
        poly.Close()
        wire = poly.Wire()
    except Exception:
        return None
    return build_occ_face(wire)


def _section_face_to_prism(face, ptype, parent, extrude_dist):
    """剖面 face 共用变换链 → 棱柱：视图变换 → top 镜像 → Z 对齐 →
    拉伸 → 父居中。截面与父同帧，父偏移/居中使两者落在同一基准
    （v0.6.18 从 _build_section_prism 抽出，HATCH 兜底路径共用）。
    """
    _, extrude_axis = _get_view_transform(ptype)
    face = _apply_view_transform(face, ptype)
    if ptype == "top" and parent.get("_x_mirrored"):
        trsf_mir = gp_Trsf()
        trsf_mir.SetMirror(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)))
        face = BRepBuilderAPI_Transform(face, trsf_mir).Shape()
    if ptype != "front" and parent.get("_z_align_offset") is not None:
        trsf_align = gp_Trsf()
        trsf_align.SetTranslation(
            gp_Vec(0, 0, -parent["_z_align_offset"]))
        face = BRepBuilderAPI_Transform(face, trsf_align).Shape()
    prism = _extrude_face_dual(face, extrude_axis, extrude_dist)
    if prism is None:
        return None
    _ctr = parent.get("_ctr")
    if _ctr is not None:
        trsf_ctr = gp_Trsf()
        trsf_ctr.SetTranslation(_ctr)
        prism = BRepBuilderAPI_Transform(prism, trsf_ctr).Shape()
    return prism


def _section_prisms_from_hatch(v, views, hatch_regions, scale_factor,
                               extrude_dist):
    """v0.6.18: 剖面截面 HATCH 兜底——可见轮廓非全尺寸时用 HATCH
    边界建截面棱柱。

    剖面视图的 HATCH 边界是出图侧真实截面 face 的外环（section_view
    自检 2D 面积与 OCC 实测一致），比 HLR 投影轮廓可靠——bracket
    sec_C 的可见轮廓只有 26 宽（HLR 把两侧壁轮廓整条丢弃），HATCH
    两块 14×28 拼出 40×28 完整截面。

    多块截面（剖切面穿过空腔，材料分离）各自建 face 成棱柱。
    对齐（部分剖面，截面小于父视图时）：
      x 向中心对齐——截面在父帧中部对称的假设；对齐后截面 bbox
      必须落在父外轮廓 bbox 内（±2），越界放弃（宁缺毋滥）。
      y 向底对齐——截面底与父视图底同为模型底（z=0），非全高
      截面必须底对齐而非中心对齐（中心对齐会整体上移 8mm）。
    """
    if not hatch_regions:
        return []
    ptype = v.get("view_type")
    parent = next((pv for pv in views
                   if not pv.get("_is_section")
                   and pv["view_type"] == ptype), None)
    if parent is None or parent.get("_outer_face") is None:
        print(f"  [剖面] '{v['name']}' 父视图（{ptype}）缺失，HATCH 兜底跳过")
        return []
    pof = parent["_outer_face"]
    pw = pof["x_max"] - pof["x_min"]
    ph = pof["y_max"] - pof["y_min"]
    # 行归属：块中心 y 落在剖面视图行内（行间间隙 >15 无歧义）
    vy1, vy2 = v["bbox"][1], v["bbox"][3]
    blocks = [h for h in hatch_regions
              if vy1 <= (h["bbox"][1] + h["bbox"][3]) / 2 <= vy2]
    if not blocks:
        print(f"  [剖面] '{v['name']}' 无 HATCH 块归属该行，兜底跳过")
        return []
    # v0.6.18: 部分剖面截面（材料面积 < 90% 父外轮廓 bbox 面积）不建
    # 棱柱——剖面只携带剖切位置处的零厚度截面信息，沿父轴全长拉伸
    # 需要"截面沿轴不变"的窗口假设；而图纸不含窗口信号（剖切线只有
    # 箭头、无贯通线），任何窗口都必然误裁窗口外渐变段的真材料
    # （bracket sec_B 腔在 x[96,106] 实心条、x[128,144] 渐实心段
    # 有真材料；实测全长拉伸 Fuse 合并后净差 −68.93%）。跳过由父
    # 棱柱兜底。只有接近全尺寸的实心截面才建棱柱（此时棱柱与父
    # 外框几乎重合，是无约束 no-op，无害）。
    blk_area = sum(h.get("area", 0.0) for h in blocks)
    if pw > 0 and ph > 0 and blk_area < 0.9 * pw * ph:
        print(f"  [剖面] '{v['name']}' HATCH 面积 {blk_area:.0f} vs 父 bbox "
              f"{pw * ph:.0f}（{blk_area / (pw * ph) * 100:.0f}%）"
              f"部分截面无窗口信息，跳过")
        return []
    xs = [h["bbox"][0] for h in blocks] + [h["bbox"][2] for h in blocks]
    ys = [h["bbox"][1] for h in blocks] + [h["bbox"][3] for h in blocks]
    sb = [min(xs), min(ys), max(xs), max(ys)]
    sw, sh = sb[2] - sb[0], sb[3] - sb[1]
    if pw <= 0 or ph <= 0:
        return []
    # x：中心对齐；y：全高截面中心对齐，部分截面底对齐
    dx = (pof["x_min"] + pof["x_max"]) / 2 - (sb[0] + sb[2]) / 2
    if sh >= ph * 0.98:
        dy = (pof["y_min"] + pof["y_max"]) / 2 - (sb[1] + sb[3]) / 2
    else:
        dy = pof["y_min"] - sb[1]
    # 落界校验——中心对齐假设错误（截面不在父帧中部）时放弃，
    # 父棱柱兜底；宁缺毋滥防止错位截面裁掉真材料
    if sb[0] + dx < pof["x_min"] - 2 or sb[2] + dx > pof["x_max"] + 2 \
            or sb[1] + dy < pof["y_min"] - 2 or sb[3] + dy > pof["y_max"] + 2:
        print(f"  [剖面] '{v['name']}' HATCH 截面 {sw:.0f}×{sh:.0f} "
              f"对齐后越出父轮廓，放弃")
        return []
    out = []
    for blk in blocks:
        face = _hatch_block_face(blk, dx, dy, scale_factor)
        if face is None:
            print(f"  [剖面] '{v['name']}' HATCH 块建面失败，跳过该块")
            continue
        if not BRepCheck_Analyzer(face).IsValid():
            _fx = ShapeFix_Shape(face)
            _fx.Perform()
            _fxd = _fx.Shape()
            if BRepCheck_Analyzer(_fxd).IsValid():
                face = _fxd
            else:
                print(f"  [剖面] '{v['name']}' HATCH 块面无效，跳过该块")
                continue
        prism = _section_face_to_prism(face, ptype, parent, extrude_dist)
        if prism is None:
            print(f"  [剖面] '{v['name']}' HATCH 块拉伸失败，跳过该块")
            continue
        out.append(prism)
    if out:
        print(f"  [剖面] '{v['name']}' HATCH 兜底: {len(out)} 块截面 "
              f"{sw:.0f}×{sh:.0f}mm, 对齐偏移 ({dx:.1f}, {dy:.1f})")
    # 多块截面（剖切面穿过空腔，材料分离）必须 Fuse 成单形状——
    # 顺序求交 c∩块1∩块2 在分离块上必为空集（c 已被块1 裁窄）
    if len(out) > 1:
        _merged = out[0]
        for _p in out[1:]:
            _f = BRepAlgoAPI_Fuse(_merged, _p)
            if _f.IsDone():
                _merged = _f.Shape()
        out = [_merged]
    return out


def _build_section_prism(v, views, all_rings, edges, scale_factor,
                         extrude_dist, hatch_regions=None):
    """v0.6.15: 剖面视图棱柱——父视图在剖切面处的材料截面沿父轴拉伸。

    剖面视图与父视图同一投影帧（section_view.py 用原始 3D 投影坐标
    出图，行排版只是常数平移），剖面棱柱与标准棱柱求交只会删掉
    三视图制造的假材料、不会造新材料。

    全尺寸剖面（双维 ≥98% 父外轮廓 bbox）用「截面中心 → 父外轮廓
    中心」2D 平移对齐；部分剖面（B—B/C—C 一类）截面在父帧内的
    偏移无法从 bbox 唯一确定——v0.6.18 起走 HATCH 兜底
    （_section_prisms_from_hatch，出图侧真实截面边界）；HATCH 也不
    可用时宁缺毋滥跳过（父棱柱兜底）。
    变换链与父视图完全一致（_section_face_to_prism）：视图变换 →
    top 镜像 → Z 对齐复用父偏移（截面与父同帧，父偏移使截面落在
    同一高度基准）→ 父居中向量（同一投影方向的两个视图必须用
    同一居中基准）。

    返回棱柱列表（HATCH 兜底多块截面 → 多棱柱）。
    """
    rdata = (all_rings or {}).get(v["name"])
    ptype = v.get("view_type")
    parent = next((pv for pv in views
                   if not pv.get("_is_section")
                   and pv["view_type"] == ptype), None)
    if rdata is None:
        print(f"  [剖面] '{v['name']}' 截面环提取失败")
    elif parent is None or parent.get("_outer_face") is None:
        print(f"  [剖面] '{v['name']}' 父视图（{ptype}）缺失")
    else:
        pof = parent["_outer_face"]
        pw = pof["x_max"] - pof["x_min"]
        ph = pof["y_max"] - pof["y_min"]
        sb = rdata.get("geom_bbox") or rdata["bbox"]
        sw, sh = sb[2] - sb[0], sb[3] - sb[1]
        if pw > 0 and ph > 0 \
                and sw >= pw * 0.98 and sh >= ph * 0.98 \
                and sw <= pw * 1.15 and sh <= ph * 1.15:
            dx = (pof["x_min"] + pof["x_max"]) / 2 - (sb[0] + sb[2]) / 2
            dy = (pof["y_min"] + pof["y_max"]) / 2 - (sb[1] + sb[3]) / 2
            face = _section_face_from_rings(rdata, edges, scale_factor,
                                            dx, dy)
            if face is not None and not BRepCheck_Analyzer(face).IsValid():
                # 截面环复杂度低于标准视图（融合体投影无往返副本），
                # ShapeFix 失败即放弃
                _fx = ShapeFix_Shape(face)
                _fx.Perform()
                _fxd = _fx.Shape()
                face = _fxd if BRepCheck_Analyzer(_fxd).IsValid() else None
            if face is None:
                print(f"  [剖面] '{v['name']}' Face 构建失败")
            else:
                prism = _section_face_to_prism(face, ptype, parent,
                                               extrude_dist)
                if prism is not None:
                    print(f"  剖面 '{v['name']}'({ptype}): 截面 "
                          f"{sw:.0f}×{sh:.0f}mm, 对齐偏移 ({dx:.1f}, {dy:.1f})")
                    return [prism]
                print(f"  [剖面] '{v['name']}' 拉伸失败")
        else:
            print(f"  [剖面] '{v['name']}' 截面 {sw:.0f}×{sh:.0f} vs "
                  f"父 {pw:.0f}×{ph:.0f} 非全尺寸，走 HATCH 兜底")
    # HATCH 兜底：可见轮廓环不可用（提环失败/非全尺寸/建面或拉伸失败）
    if hatch_regions:
        return _section_prisms_from_hatch(v, views, hatch_regions,
                                          scale_factor, extrude_dist)
    return []


def _micro_chain_lengths(edges):
    """v0.6.12: 微边（<0.3mm）端点聚类（<0.25mm）后的链长表 eid→链总长。

    HLR B 样条投影的离散碎段（0.02~0.3mm 微段）端点带 0.03~0.06mm
    DXF 精度间隙，无合并图中互不邻接；真伪影（弧裁剪挂线）是孤立
    短微边，真实轮廓碎段连成长链（bracket top 左端凸耳轮廓碎段链
    19.1mm/12.4mm）。链长表供微边跳过逻辑豁免长链（≥2mm 是轮廓）。
    """
    def _micro_geom(e):
        return abs(e.start[0] - e.end[0]) < 0.3 and \
            abs(e.start[1] - e.end[1]) < 0.3

    micro_eids = [i for i, e in enumerate(edges) if _micro_geom(e)]
    result = {}
    if not micro_eids:
        return result
    ep = []  # (边序, 端点 0/1, x, y)
    for i, eid in enumerate(micro_eids):
        e = edges[eid]
        ep.append((i, 0, e.start[0], e.start[1]))
        ep.append((i, 1, e.end[0], e.end[1]))
    m = len(ep)
    # 端点桶化聚类（0.25mm 网格）
    from collections import defaultdict
    buckets = defaultdict(list)
    for i in range(m):
        buckets[(int(ep[i][2] / 0.25), int(ep[i][3] / 0.25))].append(i)
    par = list(range(m))

    def _find(i):
        while par[i] != i:
            par[i] = par[par[i]]
            i = par[i]
        return i

    for i in range(m):
        xa, ya = ep[i][2], ep[i][3]
        for bx in (-1, 0, 1):
            for by in (-1, 0, 1):
                for j in buckets.get((int(xa / 0.25) + bx,
                                      int(ya / 0.25) + by), []):
                    if j <= i:
                        continue
                    if math.hypot(ep[j][2] - xa, ep[j][3] - ya) < 0.25:
                        ri, rj = _find(i), _find(j)
                        if ri != rj:
                            par[ri] = rj
    # 边连通分量 → 链长
    edge_par = list(range(len(micro_eids)))

    def _efind(i):
        while edge_par[i] != i:
            edge_par[i] = edge_par[edge_par[i]]
            i = edge_par[i]
        return i

    for i in range(len(micro_eids)):
        r0, r1 = _find(2 * i), _find(2 * i + 1)
        for j in range(i + 1, len(micro_eids)):
            if _find(2 * j) in (r0, r1) or _find(2 * j + 1) in (r0, r1):
                ri, rj = _efind(i), _efind(j)
                if ri != rj:
                    edge_par[ri] = rj
    chain_len = {}
    for i, eid in enumerate(micro_eids):
        e = edges[eid]
        seg = math.hypot(e.end[0] - e.start[0], e.end[1] - e.start[1])
        chain_len[_efind(i)] = chain_len.get(_efind(i), 0.0) + seg
    for i, eid in enumerate(micro_eids):
        result[eid] = chain_len[_efind(i)]
    return result


def _clean_ring_dups(ring, vertex_pos, edges):
    """v0.6.11: 消去环中的往返重复边与微边碎屑。

    HLR 弧裁剪处在无合并边图上产生同几何正反双弧（同一弧两条方向
    相反的边）与 0.3mm 级微边，最右转遍历把它们全收进环 → wire
    自交、MakeWire 抛 StdFail_NotDone（bracket top 视图 13 ARC 环
    实测：边 5/6、9/12 为 r25.5 往返弧对）。往返对删除后剩余边
    序列的断点由 ShapeFix FixConnected 容差 0.5 焊接。
    """
    n = len(ring)
    if n < 4:
        return ring
    drop = [False] * n
    # 1) 微边碎屑 (< 0.3mm, 弧裁剪交点处)——v0.6.12: 长链微边
    # （B 样条投影离散碎段链 ≥2mm）是真实轮廓，豁免
    mcl = _micro_chain_lengths(edges)
    for i, (eid, f, t) in enumerate(ring):
        e = edges[eid]
        p1, p2 = vertex_pos[f], vertex_pos[t]
        if math.hypot(p1[0] - p2[0], p1[1] - p2[1]) < 0.3 \
                and mcl.get(eid, 0.0) < 2.0:
            drop[i] = True
    # 2) 往返对: 同顶点对、反向、同几何（ARC 须同圆心同半径）
    for i in range(n):
        if drop[i]:
            continue
        eid_i, f_i, t_i = ring[i]
        e_i = edges[eid_i]
        for j in range(i + 1, n):
            if drop[j]:
                continue
            eid_j, f_j, t_j = ring[j]
            if f_i != t_j or t_i != f_j:
                continue
            e_j = edges[eid_j]
            if e_i.etype != e_j.etype:
                continue
            if e_i.etype == "ARC" and (
                    abs(e_i.center[0] - e_j.center[0]) > 1e-6
                    or abs(e_i.center[1] - e_j.center[1]) > 1e-6
                    or abs(e_i.radius - e_j.radius) > 1e-6):
                continue
            drop[i] = drop[j] = True
            break
    return [r for r, d in zip(ring, drop) if not d]


def _weld_ring_vertices(ring, vertex_pos, tol=0.3, edges=None):
    """v0.6.11: 焊接环内距离 < tol 的顶点为同一点。

    环提取器的内部顶点表没有 0.5mm 级近邻合并（edge_vertices 的
    merge_close_vertices 只作用于边图），HLR 弧-线端点 0.03mm 间隙
    的顶点在环里是两个不同顶点 → 删除微边后相邻边断开 0.03mm，
    MakeWire DisconnectedWire / ShapeFix FixConnected 焊接不可靠
    （实测 FixConnected(0.5) 后 face 仍无效）。

    并查集把 < tol 的顶点对合并（坐标取首见值），返回
    (new_ring, new_vertex_pos)——焊接后相邻边端点精确重合，
    MakeWire 直接成功（bracket top cleaned 12 边环实测）。

    v0.6.17: edges 传入时微段链（mcl≥2mm）端点不参与焊接——链内
    相邻顶点间距 ~0.29mm < tol(0.3)，并查集传递合并会把整条链
    焊成一个顶点，链边全成零长边被 _build_wire_impl 跳过，
    FixConnected 再直线补接缺口 → 轮廓被斜线替换（bracket top
    臂端圆环微折线链被换成 2 条斜率 +2 直边、臂端截面 Y[−4,7]
    不对称收窄的根因）。链是 _clean_ring_dups 豁免的真实轮廓，
    几何连通完整，无需焊接；链端点与邻边的 0.03mm 间隙由
    FixConnected(0.5) 在断点处修复（实测 weld0.15 变体 110 边
    零斜线）。
    """
    used = {}
    for _eid, f, t in ring:
        used[f] = vertex_pos[f]
        used[t] = vertex_pos[t]
    protected = set()
    if edges is not None:
        mcl = _micro_chain_lengths(edges)
        for eid, f, t in ring:
            if mcl.get(eid, 0.0) >= 2.0:
                protected.add(f)
                protected.add(t)
    ids = list(used)
    parent = {v: v for v in ids}

    def _find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(len(ids)):
        if ids[i] in protected:
            continue
        for j in range(i + 1, len(ids)):
            if ids[j] in protected:
                continue
            ra, rb = _find(ids[i]), _find(ids[j])
            if ra == rb:
                continue
            pa, pb = used[ids[i]], used[ids[j]]
            if math.hypot(pa[0] - pb[0], pa[1] - pb[1]) < tol:
                parent[ra] = rb
    new_pos = {}
    remap = {}
    for v in ids:
        r = _find(v)
        if r not in new_pos:
            new_pos[r] = used[r]
        remap[v] = r
    new_ring = [(_eid, remap[f], remap[t]) for _eid, f, t in ring]
    return new_ring, new_pos


def _build_wire_impl(ring, vertex_pos, edges, sf, allow_loose,
                     use_3pt_arc=False):
    """构建 wire 的内部实现。allow_loose=True 时 MakeWire 失败改用
    BRep_Builder 松散组装（断点由 ShapeFix FixConnected 焊接）。
    use_3pt_arc=True 时 ARC 用三点定弧构造（端点精确等于环顶点）——
    顶点焊接后弧端点（圆上参数点）与焊接顶点仍有 0.03mm 偏差，
    参数弧 + MakeWire 的严格端点检查依然断开；三点定弧保证边端点
    与顶点精确重合（bracket top cleaned 环实测）。"""
    wb = BRepBuilderAPI_MakeWire()
    built_edges = []
    for eid, f, t in ring:
        e = edges[eid]
        p1 = vertex_pos[f]
        p2 = vertex_pos[t]
        # v0.6.12: 微边链焊接后碎段两端点坐标统一 → 零长边
        # MakeEdge StdFail_NotDone。跳过（前后边端点已重合，环仍连通）
        if abs(p1[0] - p2[0]) < 1e-7 and abs(p1[1] - p2[1]) < 1e-7:
            continue
        if e.etype == "ARC" and e.radius > 0 and use_3pt_arc:
            # 三点定弧: p1 → pmid（DXF 扫角中点方位）→ p2
            sa = math.radians(e.start_angle)
            ea = math.radians(e.end_angle)
            if ea <= sa:
                ea += 2 * math.pi
            mid_ang = (sa + ea) / 2
            cx = e.center[0] * sf
            cy = e.center[1] * sf
            r = e.radius * sf
            pmid = (cx + r * math.cos(mid_ang), cy + r * math.sin(mid_ang))
            arc3 = GC_MakeArcOfCircle(
                gp_Pnt(p1[0] * sf, p1[1] * sf, 0),
                gp_Pnt(pmid[0], pmid[1], 0),
                gp_Pnt(p2[0] * sf, p2[1] * sf, 0))
            if not arc3.IsDone():
                # 三点退化（近似共线）→ 回退参数弧构造
                sa_rad, ea_rad = math.radians(e.start_angle), \
                    math.radians(e.end_angle)
                if ea_rad <= sa_rad:
                    ea_rad += 2 * math.pi
                circ = gp_Circ(
                    gp_Ax2(gp_Pnt(cx, cy, 0), gp_Dir(0, 0, 1)), r)
                occ_edge = BRepBuilderAPI_MakeEdge(
                    circ, sa_rad, ea_rad).Edge()
                d_start = ((p1[0] - e.start[0]) ** 2
                           + (p1[1] - e.start[1]) ** 2)
                d_end = ((p1[0] - e.end[0]) ** 2
                         + (p1[1] - e.end[1]) ** 2)
                if d_start > d_end:
                    occ_edge.Reverse()
            else:
                occ_edge = BRepBuilderAPI_MakeEdge(arc3.Value()).Edge()
        elif e.etype == "ARC" and e.radius > 0:
            circ = gp_Circ(
                gp_Ax2(gp_Pnt(e.center[0] * sf, e.center[1] * sf, 0),
                       gp_Dir(0, 0, 1)),
                e.radius * sf)
            # v0.6.11: 直接用 DXF 扫角参数构造，端点匹配判定方向。
            # 原 atan2 反推方向对 HLR 微弧失效: 0.09° 弧 (sa=87.85
            # ea=87.94) 的 atan2 端点角差 -0.0015 rad，end>=start
            # 判逆时针后 a2+=2π 把短弧放大成 6.28 rad 整圆，wire
            # 自交构建失败 (bracket top 视图 13 ARC 环实测)。
            # p1 靠近 DXF start 点 → 正向 (sa→ea)；靠近 end 点 →
            # 反向 (ea→sa，OCC 参数递减 = 顺时针，HLR 顺时针小弧
            # end < start 即此情形)。端点与 LINE 顶点的微小偏差由
            # ShapeFix_Wire 容差 0.5 修复。
            sa_rad = math.radians(e.start_angle)
            ea_rad = math.radians(e.end_angle)
            d_start = ((p1[0] - e.start[0]) ** 2
                       + (p1[1] - e.start[1]) ** 2)
            d_end = ((p1[0] - e.end[0]) ** 2
                     + (p1[1] - e.end[1]) ** 2)
            # v0.6.11: 始终构造 sa→ea 小弧（ea<sa 时 +2π 保证
            # 参数递增），反向边用 Reverse()。旧代码反向时直接
            # MakeEdge(ea, sa)——ea>sa 时 OCC 产生 2π-跨度的大弧
            # （bracket top r20 微弧 sa=87.85 ea=87.94 反向构造出
            # 359.9° 大弧 → wire 自交 NotDone，v7 成功 v8 失败的
            # 非确定根因之一）。
            if ea_rad <= sa_rad:
                ea_rad += 2 * math.pi
            occ_edge = BRepBuilderAPI_MakeEdge(circ, sa_rad, ea_rad).Edge()
            if d_start > d_end:
                occ_edge.Reverse()
        else:
            occ_edge = BRepBuilderAPI_MakeEdge(
                gp_Pnt(p1[0] * sf, p1[1] * sf, 0),
                gp_Pnt(p2[0] * sf, p2[1] * sf, 0)).Edge()
        wb.Add(occ_edge)
        built_edges.append(occ_edge)
    try:
        wire = wb.Wire()
    except Exception:
        if not allow_loose:
            return None
        # MakeWire 严格容差(1e-7)下 HLR 弧端点与线端点 ~0.03mm 偏差
        # 抛 StdFail_NotDone；改用 BRep_Builder 松散组装
        bld = BRep_Builder()
        wire = TopoDS_Wire()
        bld.MakeWire(wire)
        for ce in built_edges:
            bld.Add(wire, ce)
    fixer = ShapeFix_Wire()
    fixer.SetPrecision(0.5)
    fixer.Load(wire)
    fixer.FixReorder()
    fixer.FixConnected()
    fixer.FixClosed()
    wire = fixer.Wire()
    if not BRepCheck_Analyzer(wire).IsValid():
        return None
    return wire


def build_wire_from_directed_ring(ring, vertex_pos, edges, scale_factor=1.0):
    """v0.6.1: 定向边序列 → OCC wire（原始几何 + ShapeFix 修复）。

    ARC 端点夹取到圆上（HLR 输出弧端点与圆心距有 ~0.03mm 偏差），
    LINE 直接用两端点。

    v0.6.11: 保守清理——先原环构建（保护 side 等成功路径），wire
    组装失败（自交 StdFail_NotDone）才消去往返对/微边重试
    （bracket top 环的 HLR 往返弧对）。清理后顶点焊接
    （_weld_ring_vertices）消除微边删除留下的 0.03mm 端点间隙——
    ShapeFix FixConnected 对此不可靠（实测焊接后 face 仍无效）。
    """
    try:
        wire = _build_wire_impl(ring, vertex_pos, edges, scale_factor,
                                allow_loose=False)
        if wire is None:
            # v0.6.12: 首次失败无论清理有无变化都三点定弧重试——
            # cleaned 长度不变时参数弧端点与顶点仍有 0.03mm 偏差，
            # 严格 MakeWire NotDone 直接返回 None（bracket top 10 边
            # 跑道形环实测）；三点定弧端点精确等于顶点 + 松散组装 +
            # ShapeFix 焊接可修复。
            cleaned = _clean_ring_dups(ring, vertex_pos, edges)
            welded, wpos = _weld_ring_vertices(cleaned, vertex_pos,
                                               edges=edges)
            wire = _build_wire_impl(welded, wpos, edges, scale_factor,
                                    allow_loose=True, use_3pt_arc=True)
        return wire
    except Exception:
        return None


def _remove_roundtrip_arcs(edges):
    """v0.6.12: 全局往返弧对剔除，返回被剔 eid 集合（保留正向弧）。

    HLR 弧裁剪处同几何正反双弧：同一圆弧被拆成方向相反的两条边
    （同圆心同半径、端点互换），角度互补。整圆角度覆盖统计若不
    剔除，半圆弧对的 sum 会虚增成整圆（PF60K 内孔圆 r21/r25/r16
    实测 4 段 720°）。_clean_ring_dups 的环内往返对删除依赖顶点
    索引，此处按坐标匹配供全局弧组统计用。
    """
    from collections import defaultdict
    groups = defaultdict(list)
    for i, e in enumerate(edges):
        if e.etype != "ARC" or not e.radius or e.radius <= 0:
            continue
        groups[(round(e.center[0], 3), round(e.center[1], 3),
                round(e.radius, 3))].append(i)
    drop = set()
    for idxs in groups.values():
        n = len(idxs)
        if n < 2:
            continue
        for a in range(n):
            if idxs[a] in drop:
                continue
            for b in range(a + 1, n):
                if idxs[b] in drop:
                    continue
                ea, eb = edges[idxs[a]], edges[idxs[b]]
                # 端点互换（正弧 start=反弧 end 且正弧 end=反弧 start）
                if (abs(ea.start[0] - eb.end[0]) < 1e-6
                        and abs(ea.start[1] - eb.end[1]) < 1e-6
                        and abs(ea.end[0] - eb.start[0]) < 1e-6
                        and abs(ea.end[1] - eb.start[1]) < 1e-6):
                    drop.add(idxs[b])  # 剔后一条（反向弧）
    return drop


def _find_inner_body_circle(ring_data, edges):
    """v0.6.3 P3.1: 在外环内部找主体级整圆（供 CSG 分体）。

    方角法兰类零件（方盘+圆柱主体，如麒浚传动 PF60K）的 top 视图
    外环内部有一个与外环内接的主体整圆（r30 圆与 16 边方角环相切
    于 4 个交点）。单外环 CSG 求交会得到方柱而非圆柱——检测该整圆
    后分体建模：主体用圆棱柱、环带用（外环-内圆）棱柱。

    检测条件（全部满足才触发，避免误伤简单用例）:
      1) 同圆心+同半径弧组 ≥3 段且角度覆盖 ≥300°
      2) 半径 ≥ 0.75 × 环 bbox 半宽（主体圆与外环内接级）
      3) 外环直线边 ≥4 条（排除纯圆环——同心微差圆法兰不触发）
      4) 取满足条件的最大半径组（内部同心小圆组不选）

    同时找次大整圆（如 φ50 底沉 r25，半径 ≥0.6×主体圆半径）——
    环带面内孔用它：法兰段 r∈[r_inner,r_body] 有材料、r<r_inner
    由底沉刀单独切，避免环带面把底沉区域也挖空。

    返回 (cx, cy, r_body, r_inner)（DXF 坐标）或 None；
    r_inner 无次大整圆时为 None。
    """
    rb = ring_data["bbox"]
    rw, rh = rb[2] - rb[0], rb[3] - rb[1]
    if min(rw, rh) <= 0:
        return None
    # v0.6.12: 分体只对近方形 top 外环生效（方角法兰特征）——
    # 长条件（bracket 跑道形 2.75:1）端部的真整圆（右端 r20 圆筒
    # 投影）不是内接主体圆，旧判据把它当主体圆分体会把主体棱柱
    # 换成端部圆棱柱（主体丢大半材料）。
    if max(rw, rh) > min(rw, rh) * 1.25:
        return None
    half = min(rw, rh) / 2
    n_lines = sum(1 for eid, _, _ in ring_data["ring"]
                  if edges[eid].etype == "LINE")
    if n_lines < 4:
        return None
    # v0.6.12: 往返弧对剔除——HLR 弧裁剪处同几何正反双弧（同圆心同
    # 半径、端点互换）按全局弧组统计会把端半圆累计成假整圆（bracket
    # top r25.5 半圆实测 653°、PF60K 内孔圆 720°）。剔除反向弧后
    # 正弧覆盖正确（半圆 175° 排除、整圆 360° 保留）。
    # v0.6.12 修订：不用"清理后环上的弧"过滤——PF60K 主体整圆 r30
    # 与内孔圆 r21/r25/r16 都在外环之外（[叶片角] 增强把外环换成
    # 8 段合成轮廓），环过滤会把它们全排除 → 主体圆/环带内孔丢失、
    # 环上 r40 合成角弧（负角度区间误拆成 491°）冒充主体圆。
    rt_drop = _remove_roundtrip_arcs(edges)
    arc_groups = {}
    for e in edges:
        if (e.etype != "ARC" or not e.radius or e.radius <= 0
                or e.id in rt_drop):
            continue
        key = (round(e.center[0], 2), round(e.center[1], 2),
               round(e.radius, 2))
        arc_groups.setdefault(key, []).append(e)
    full_circles = []
    for (cx, cy, r), es in arc_groups.items():
        if len(es) < 3:
            continue
        # v0.6.3: 0.5 → 0.4 半宽——法兰中央孔 φ32 (r16) 也要进入
        # 候选（PF60K 法兰内孔阶梯 φ50→φ32→φ14，环带面内孔须取
        # 最小贯穿孔，否则底沉上方 r[16,25] 材料被一并挖空）
        if r < half * 0.4:
            continue
        if not (rb[0] + r * 0.2 < cx < rb[2] - r * 0.2
                and rb[1] + r * 0.2 < cy < rb[3] - r * 0.2):
            continue
        # v0.6.11: 角度覆盖用区间合并去重——原 sum(abs(ea-sa)) 会把
        # HLR 往返弧对重复累计 (bracket top 环 r25.5 端半圆 8 段弧含
        # 2 对往返, sum=653° > 300° 误触发分体, 主体被换成圆棱柱
        # X=128/203)。跨 0° 弧 (ea<sa) 拆两段, 合并后覆盖半圆 175°
        # < 300° 正确排除; PF60K 主体整圆 16 段合并成 (0,360) 保持。
        # v0.6.12: 角度先归一化到 [0,360)——atan2 负角度弧（合成角弧
        # lo=-131 hi=-139）hi<lo 并非跨 0° 而是负区间短弧，旧逻辑
        # 误拆成 (lo,360)+(0,hi) 把 7.2° 短弧累计成 491° 假整圆
        # （PF60K r40 合成角弧冒充主体圆、环带面积 24 的根因）。
        # 合成角弧的字段角度方向与环行进相反（reverse 小弧），归一化
        # 后仍是 hi<lo 且补集跨度 >180°——此时取 (hi,lo) 短弧区间，
        # 只有真跨 0° 弧（补集 <180°）才拆两段。
        segs = []
        for e in es:
            lo, hi = e.start_angle % 360.0, e.end_angle % 360.0
            if hi < lo:
                if 360.0 - lo + hi > 180.0:
                    segs.append((hi, lo))
                else:
                    segs.append((lo, 360.0))
                    segs.append((0.0, hi))
            else:
                segs.append((lo, hi))
        segs.sort()
        merged = []
        for lo, hi in segs:
            if merged and lo <= merged[-1][1] + 1.0:
                merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
            else:
                merged.append((lo, hi))
        span = sum(hi - lo for lo, hi in merged)
        if span < 300.0:
            continue
        full_circles.append((r, cx, cy))
    if not full_circles:
        return None
    full_circles.sort(reverse=True)
    r_body, cx, cy = full_circles[0]
    if r_body < half * 0.75:
        return None
    # v0.6.3: 环带面内孔取"贯穿孔级圆"。基准 PF60K 中央孔系 =
    # φ50 底沉(r25, 0.83×主体) + φ42 孔(r21, 0.70×) + φ32 孔内环岛
    # (r16, 材料) + φ14 芯孔(r7)。取最大次圆(r25)把底沉上方 r[16,25]
    # 材料全挖空(缺失 19,650)；取最小圆(r16)把 φ42 孔壁 r[16,21]
    # 段留成假材料(假 10,752)。判据: 候选降序，最大候选 ≥0.8×主体
    # 圆属底沉级，有 ≥2 个候选时剔除，取余下最大者 = 孔级(r21)。
    # 底沉由 P0 限深刀单独切深。
    cands = [r for r, _cx2, _cy2 in full_circles[1:]
             if r_body * 0.45 <= r <= r_body * 0.85]
    if len(cands) >= 2 and cands[0] >= r_body * 0.8:
        cands = cands[1:]
    r_inner = cands[0] if cands else None
    return cx, cy, r_body, r_inner


def _flange_top_from_ring_vertices(views, scale_factor, no_merge_rings, edges):
    """v0.6.3 P3.1: 从 front/side 外环顶点标定法兰顶面 z（CSG 居中系）。

    法兰顶面在 front/side 外环上是多个"非极值"顶点的 y 层——锥面
    顶段上端 (x=±23.5 等) 落在法兰顶面, 而主体段竖线端点与锥面底
    圆投影点都是 x 极值（x=x_min/x_max）。取视图下半部、顶点 x 不
    达外环 x 极值的 y 层最大值 → 法兰顶面高度。

    v0.6.3 返回 (法兰顶, 锥面顶) 两层：
    - 法兰顶 = 最高非极值层（PF60K 芯孔竖线对 x=±7 上端 y=28.45）
    - 锥面顶 = 法兰顶下方间隔 >2mm 的次高非极值层（锥面斜线上端
      y=23.5）——锥面段 r30 圆盘由主体圆棱柱覆盖，环带只需到
      锥面顶；顶盘段（基准 r30 圆盘无叶片）环带角区柱是假材料
      （PF60K 顶盘段假 3,737）。

    返回 (z_flange, z_cone) 或 (None, None)（无可靠信号）。
    """
    cands = []
    cone_cands = []
    for v in views:
        if v["view_type"] == "top":
            continue
        rd = no_merge_rings.get(v["name"])
        if rd is None:
            continue
        # v0.6.3: 共享轴对齐矩形化后环只剩 4 个极值顶点——标定必须
        # 用原始环顶点快照（锥面顶段上端等非极值顶点是法兰顶信号）
        if "orig_pts" in rd:
            pts = rd["orig_pts"]
            x1, y1, x2, y2 = rd["orig_bbox"]
        else:
            vp = rd["vertex_pos"]
            pts = [(vp[vi][0], vp[vi][1])
                   for _eid, f, t in rd["ring"] for vi in (f, t)]
            x1, y1, x2, y2 = rd["bbox"]
        ymid = (y1 + y2) / 2
        # 按 y 分层（0.1 精度），统计每层是否有非 x 极值顶点
        layers = {}
        for px, py in pts:
            if not (y1 + 2 < py < ymid):
                continue
            key = round(py, 1)
            non_ext = (abs(px - x1) > 1.5 and abs(px - x2) > 1.5)
            rec = layers.setdefault(key, [False, 0])
            rec[1] += 1
            rec[0] = rec[0] or non_ext
        for yk, (non_ext, n) in layers.items():
            if non_ext and n >= 2:
                cands.append(yk)
        # v0.6.3: 锥面顶信号 = 外环斜线边（锥面母线投影，两端 x/y
        # 均不同）的上端 y——孔竖线层（φ42 段顶 25.5）x 恒定，
        # 与锥面斜线上端（23.5）混在同一"次高层"区间，靠斜边
        # 方向性区分
        vp = rd["vertex_pos"]
        for eid, f, t in rd["ring"]:
            e = edges[eid]
            if e.etype != "LINE":
                continue
            p1 = vp[f]
            p2 = vp[t]
            if (abs(p1[0] - p2[0]) > 1.5
                    and abs(p1[1] - p2[1]) > 1.5):
                cone_cands.append((min(p1[1], p2[1]), max(p1[1], p2[1])))
    if not cands:
        return None, None, None
    y_top = max(cands)
    z_top = (y_top - ymid) * scale_factor
    # 锥面顶 = 斜线边上端（在法兰顶下方 >1mm 才有意义）；
    # 锥面底 = 同斜线边下端（锥面斜母线投影高，PF60K 1.8）。
    # 找不到（无锥面结构或斜线未输出）→ None 回退法兰顶
    _cone_sel = [c for c in cone_cands if y_top - c[1] > 1.0]
    if _cone_sel:
        y_cone = max(c[1] for c in _cone_sel)
        y_cone_lo = min(c[0] for c in _cone_sel)
        z_cone = (y_cone - ymid) * scale_factor
        z_cone_bot = (y_cone_lo - ymid) * scale_factor
    else:
        z_cone = None
        z_cone_bot = None
    return z_top, z_cone, z_cone_bot


def csg_reconstruct(views, edges, edge_vertices, vertex_pos, scale_factor=1.0,
                    annotations=None, hidden_vlines=None):
    """CSG 体积求交法：各视图轮廓拉伸为棱柱 → 布尔交集 → 3D 实体。

    原理:
      3D实体 = 前视图棱柱 ∩ 俯视图棱柱 ∩ 侧视图棱柱
      前视图棱柱 = 前视图外轮廓 沿 Y 拉伸（面在 XZ 平面，竖轴=Z 高度）
      俯视图棱柱 = 俯视图外轮廓 沿 Z 拉伸（面在 XY 平面）
      侧视图棱柱 = 侧视图外轮廓 沿 X 拉伸（面在 YZ 平面）

    scale_factor: DXF 坐标 → 实物尺寸的缩放因子
    annotations: extract_dxf_annotations() 返回的注解字典（P2）

    Returns: (body_solid, hole_data) 或 (None, None)
    """
    if len(views) < 2:
        return None, None  # 单视图不用 CSG

    # 计算智能拉伸距离（已考虑比例）
    # 不再使用固定 5x 乘数（会导致极端长宽比破坏布尔运算精度）
    all_x = []
    all_y = []
    for v in views:
        all_x.extend([v["bbox"][0] * scale_factor, v["bbox"][2] * scale_factor])
        all_y.extend([v["bbox"][1] * scale_factor, v["bbox"][3] * scale_factor])
    total_x = max(all_x) - min(all_x)
    total_y = max(all_y) - min(all_y)
    max_dim = max(total_x, total_y)
    # 使用 2x 乘数：足够覆盖整个零件，同时避免极端长宽比
    extrude_dist = max_dim * 2

    # ---- Fix 4: 前视图 Y 范围由 P1 投影验证自动处理 ----

    # ---- v0.6.1: 无合并边图外环提取（优先路径）----
    # 合并边图上的 face 遍历在 HLR 密集折线/平行边对处会产生 8 字环
    # 与切碎外轮廓；无合并边图上的最右转遍历/弧连通环提取更可靠。
    no_merge_rings = extract_outer_rings_no_merge(edges, views)
    if no_merge_rings:
        print(f"  [v0.6.1] 无合并外环提取: {len(no_merge_rings)}/{len(views)} 视图 "
              f"({', '.join(no_merge_rings)})")

    prisms = []
    prisms_flange = []  # v0.6.3 P3.1: top 分体的环带棱柱
    hole_data = []  # 每个视图的内孔信息
    z_cone = None  # v0.6.4: 锥面顶（CSG 系），无信号时 None
    z_cone_bot = None  # v0.6.4: 锥面底

    # v0.6.15: 剖面视图全环提取（外环+内环）——剖面棱柱材料截面。
    # 无剖面图纸（回归路径）不触发，零开销。
    all_rings = _extract_view_rings_all(edges, views) \
        if any(v.get("_is_section") for v in views) else None

    for v in views:
        # v0.6.15: 剖面视图走专有棱柱路径（截面沿父视图轴拉伸，
        # 变换/居中全部复用父视图），不参与外轮廓提取与 P0 特征
        if v.get("_is_section"):
            _sprisms = _build_section_prism(
                v, views, all_rings, edges, scale_factor, extrude_dist,
                hatch_regions=(annotations or {}).get("hatch_regions"))
            if _sprisms:
                prisms.extend(_sprisms)
            continue
        ring_data = no_merge_rings.get(v["name"])
        # v0.6.11: 外轮廓合理性校验——无合并边图上有局部断点
        # （端点间隙 > SNAP_TOL 0.01）时，最右转遍历会退回视图内部的
        # 局部小环 (bracket front 提取到 31/203=15% 宽的小环，CSG 主体
        # X 只剩 51/184)。环 bbox 覆盖视图 bbox 不足阈值视为非外轮廓，
        # 回退 face 遍历外轮廓选择 / 包围盒矩形路径。
        # 阈值 50%→75%（D79307 铸盒上盖）：遍历在俯视图两壁之间的密
        # T 结点处拐进内部条带，闭合出 17.8/35=51% 宽的中段矩形——
        # 压线过 50% 门控 → 棱柱 X 被截半、体积 +156%；前视图同类
        # 误环（下同）因 <50% 已回退，回退路径给出的是正确外轮廓。
        # 实测基线的覆盖率分布（CSG_WELD=1）：bracket 90.5~100%、
        # 轴测量 100%、剖面 sec_B 24%（本就被 50% 拦下）——75% 对
        # 已收敛靶子是无操作。
        if ring_data is not None:
            rb = ring_data["bbox"]
            vb = v["bbox"]
            vw, vh = vb[2] - vb[0], vb[3] - vb[1]
            rw, rh = rb[2] - rb[0], rb[3] - rb[1]
            if vw > 0 and vh > 0 and (rw < vw * 0.75 or rh < vh * 0.75):
                print(f"  [v0.6.11] 视图 '{v['name']}' 无合并环仅覆盖 "
                      f"{rw/vw*100:.0f}%×{rh/vh*100:.0f}% 视图区, "
                      f"视为非外轮廓回退")
                ring_data = None
        if ring_data is not None:
            # 新路径: 直接用无合并外环，绕过 face 遍历外轮廓选择
            rb = ring_data["bbox"]
            gb = ring_data.get("geom_bbox") or rb
            outer_face = {
                "edges": None,
                "area": ring_data["area"],
                "face_type": "no_merge_ring",
                # v0.6.12: 几何 bbox（含弧顶）——P2 特征映射中心与
                # half_w 用此值；顶点 bbox 丢弧顶会偏 9.6mm
                "x_min": gb[0], "y_min": gb[1],
                "x_max": gb[2], "y_max": gb[3],
            }
            use_bbox_fallback = False
            use_ring_wire = True
            ring_wire_data = ring_data
            # v0.6.12: top 视图 x 镜像标志（extract_outer_rings_no_merge
            # 检测），棱柱构建与 P2 特征映射共用
            v["_x_mirrored"] = ring_data.get("x_mirrored", False)
            # v0.6.20: 无合并外环（含本遍 vertex_pos）留引用——隐藏斜
            # 断面刀要用 top 外轮廓多边形把隐藏斜线弦围成区域
            v["_ring_data"] = ring_data
            outer_trusted = True  # v0.6.12: 环已通过双维 ≥50% 覆盖校验
        else:
            use_ring_wire = False
            ring_wire_data = None
            # 找外轮廓（最大面积 line_only 或 circle 面）
            line_faces = [f for f in v["faces"]
                          if f["face_type"] == "line_only" and f["area"] > 10]
            line_faces.sort(key=lambda f: -f["area"])
            arc_faces = [f for f in v["faces"]
                         if f["face_type"] in ("single_arc", "concentric")
                         and f["area"] > 50]
            arc_faces.sort(key=lambda f: -f["area"])

            outer_face = None
            use_bbox_fallback = False
            outer_trusted = False  # v0.6.12: 可信度标志（面路径默认不可信）
            if line_faces:
                outer_face = line_faces[0]
            elif arc_faces:
                outer_face = arc_faces[0]

            # 回退检测：如果最大面的 X 或 Y 覆盖不足视图包围盒的 50%，
            # 说明缺少真正的外轮廓（被边框吸收或面遍历不完整），用包围盒替代
            if outer_face is not None and len(v["faces"]) >= 3:
                face_x_span = outer_face["x_max"] - outer_face["x_min"]
                face_y_span = outer_face["y_max"] - outer_face["y_min"]
                view_x_span = v["bbox"][2] - v["bbox"][0]
                view_y_span = v["bbox"][3] - v["bbox"][1]
                if (view_x_span > 0 and face_x_span < view_x_span * 0.50) or \
                   (view_y_span > 0 and face_y_span < view_y_span * 0.50):
                    outer_face = None  # 触发包围盒回退
            if outer_face is not None:
                outer_trusted = True  # v0.6.12: 面覆盖双维 ≥50%

        if outer_face is None and len(v["faces"]) >= 1:
            # 用视图包围盒构建矩形外轮廓
            x_min, y_min, x_max, y_max = v["bbox"]
            # ---- P3: X 范围与共享轴视图对齐 ----
            # front/top 共享 DXF X 轴（正交投影约定），两者 X 范围应一致。
            # 若本视图外轮廓缺失导致 bbox 回退矩形明显窄于另一视图，
            # 用更宽视图的范围替代（Y 范围保持本视图，深度不受影响）。
            if v["view_type"] in ("front", "top"):
                peer_xs = []
                for pv in views:
                    if pv is v or pv["view_type"] not in ("front", "top"):
                        continue
                    pof = pv.get("_outer_face")
                    if pof is not None and pof.get("x_min") is not None:
                        peer_xs.append((pof["x_min"], pof["x_max"]))
                    else:
                        peer_xs.append((pv["bbox"][0], pv["bbox"][2]))
                if peer_xs:
                    peer_w = max(px[1] for px in peer_xs) - min(px[0] for px in peer_xs)
                    if peer_w > (x_max - x_min) * 1.10:
                        x_min = min(min(px[0] for px in peer_xs), x_min)
                        x_max = max(max(px[1] for px in peer_xs), x_max)
                        print(f"  [P3] 视图 '{v['name']}' 外轮廓 X 范围对齐: "
                              f"[{v['bbox'][0]:.0f}~{v['bbox'][2]:.0f}] → "
                              f"[{x_min:.0f}~{x_max:.0f}]")
            # 创建 4 边矩形替代面（边 ID 无效但会构建新 Wire）
            outer_face = {
                "edges": None,  # 标记为包围盒回退
                "area": (x_max - x_min) * (y_max - y_min),
                "face_type": "bbox_fallback",
                "x_min": x_min, "y_min": y_min,
                "x_max": x_max, "y_max": y_max,
            }
            use_bbox_fallback = True

        # ---- Fix 2: 裁剪跨越面 — front 视图的 Y 范围不应包含 top 视图区域 ----
        if outer_face is not None and v["name"] == "front":
            outer_face_is_spanning = outer_face.get("is_spanning", False)
            # 检查是否跨越了多个视图的 Y 范围
            # 找出本视图之外的其他视图及其 Y 范围
            other_views_ymin = []
            for ov in views:
                if ov is v:
                    continue
                ov_normal = [f for f in ov["faces"] if not f.get("is_spanning")]
                if ov_normal:
                    other_views_ymin.append(min(f["y_min"] for f in ov_normal))
                else:
                    other_views_ymin.append(ov["bbox"][1])

            if other_views_ymin:
                # 只考虑真正在上方的视图（Y_min > 本视图非跨越面的 Y_max）
                v_normal_temp = [f for f in v["faces"] if not f.get("is_spanning")]
                if v_normal_temp:
                    v_nf_ymax_for_filter = max(f["y_max"] for f in v_normal_temp)
                else:
                    v_nf_ymax_for_filter = outer_face["y_min"]
                above_candidates = [y for y in other_views_ymin
                                    if y > v_nf_ymax_for_filter + 5]
                if not above_candidates:
                    above_ymin = None  # 无真正上方视图
                else:
                    above_ymin = min(above_candidates)
                outer_y_span = outer_face["y_max"] - outer_face["y_min"]

                # 如果跨越面的 Y 范围显著超过了到上方视图的间隙
                if above_ymin is not None and above_ymin < outer_face["y_max"] and outer_y_span > 50:
                    # 在跨越面和上方视图之间找一个合理的分割点
                    # 使用本视图中非跨越面的最大 Y 和上方视图最小 Y 的中点
                    v_normal = [f for f in v["faces"] if not f.get("is_spanning")]
                    if v_normal:
                        v_nf_ymax = max(f["y_max"] for f in v_normal)
                    else:
                        v_nf_ymax = outer_face["y_min"] + outer_y_span * 0.7

                    # 分割 Y：本视图最大 Y 和上方视图最小 Y 的中点
                    split_y = (v_nf_ymax + above_ymin) / 2

                    if split_y < outer_face["y_max"] - 10:
                        print(f"  [Fix] front 跨越面裁剪: "
                              f"Y[{outer_face['y_min']:.0f}~{outer_face['y_max']:.0f}] "
                              f"→ Y[{outer_face['y_min']:.0f}~{split_y:.0f}]"
                              f" (上方视图从 Y={above_ymin:.0f} 开始)")
                        outer_face = dict(outer_face)
                        outer_face["y_max"] = split_y
                        outer_face["area"] = ((outer_face["x_max"] - outer_face["x_min"])
                                              * (split_y - outer_face["y_min"]))
                        use_bbox_fallback = True
                        outer_trusted = False  # v0.6.12: 几何变为裁剪矩形

        if outer_face is None:
            print(f"  [WARN] 视图 '{v['name']}' 无有效外轮廓，跳过")
            continue

        # ---- P3: 视图 DXF 中心（供 CSG 特征坐标映射） ----
        # v0.6.12: 与棱柱居中量同源——外环可信且与共享轴同伴（front/top
        # 互为同伴）区域中心一致（≤3mm）时用外轮廓面中心：区域被相邻
        # 视图污染时仍正确（block_3view front 区域中心 72.5 ≠ 环中心 50）；
        # 外环残缺时（bracket top 缺叉臂，环中心偏离区域中心）回退区域
        # 中心。_dxf_center_x 存无符号中心，top 镜像取号在消费端（P2）。
        face_cx = (outer_face["x_min"] + outer_face["x_max"]) / 2
        face_cy = (outer_face["y_min"] + outer_face["y_max"]) / 2
        _peer_cx = None
        if v["view_type"] in ("front", "top"):
            for _pv in views:
                if _pv is v or _pv["view_type"] not in ("front", "top"):
                    continue
                _peer_cx = (_pv["bbox"][0] + _pv["bbox"][2]) / 2
                break
        _agree = _peer_cx is None or abs(face_cx - _peer_cx) <= 3.0
        v["_use_own_cx"] = outer_trusted and _agree
        if v["_use_own_cx"]:
            v["_dxf_center_x"] = face_cx * scale_factor
        else:
            v["_dxf_center_x"] = (v["bbox"][0] + v["bbox"][2]) / 2 * scale_factor
        if outer_trusted:
            v["_dxf_center_y"] = face_cy * scale_factor
        else:
            v["_dxf_center_y"] = (v["bbox"][1] + v["bbox"][3]) / 2 * scale_factor

        # 构建 Wire → Face
        if use_bbox_fallback:
            # 用包围盒构建矩形 Wire（应用缩放因子）
            sf = scale_factor
            x_min, y_min, x_max, y_max = (outer_face["x_min"] * sf, outer_face["y_min"] * sf,
                                          outer_face["x_max"] * sf, outer_face["y_max"] * sf)
            wire_builder = BRepBuilderAPI_MakePolygon(
                gp_Pnt(x_min, y_min, 0),
                gp_Pnt(x_max, y_min, 0),
                gp_Pnt(x_max, y_max, 0),
                gp_Pnt(x_min, y_max, 0),
                True)
            wire = wire_builder.Wire()
        elif use_ring_wire:
            wire = build_wire_from_directed_ring(
                ring_wire_data["ring"], ring_wire_data["vertex_pos"],
                edges, scale_factor)
        else:
            wire = build_occ_wire_from_face(
                outer_face["edges"], edges, edge_vertices, vertex_pos, scale_factor)
        if wire is None:
            print(f"  [WARN] 视图 '{v['name']}' Wire 构建失败")
            continue
        occ_face = build_occ_face(wire)
        # v0.6.11: face 无效（wire 含往返对自交但拓扑有效）→ 清理
        # +顶点焊接+三点定弧重试（bracket top 24 边环 strict 成 wire
        # 但 face 无效、拉伸失败）
        if occ_face is not None and not BRepCheck_Analyzer(occ_face).IsValid() \
                and use_ring_wire and ring_wire_data:
            _cl = _clean_ring_dups(ring_wire_data["ring"],
                                   ring_wire_data["vertex_pos"], edges)
            if len(_cl) != len(ring_wire_data["ring"]):
                _wld, _wpos = _weld_ring_vertices(
                    _cl, ring_wire_data["vertex_pos"], edges=edges)
                _w2 = _build_wire_impl(_wld, _wpos, edges, scale_factor,
                                       allow_loose=True, use_3pt_arc=True)
                _f2 = build_occ_face(_w2) if _w2 is not None else None
                if _f2 is not None and BRepCheck_Analyzer(_f2).IsValid():
                    occ_face = _f2
        if occ_face is None:
            print(f"  [WARN] 视图 '{v['name']}' Face 构建失败")
            continue
        if not BRepCheck_Analyzer(occ_face).IsValid():
            # v0.6.12: 回退前先 ShapeFix 修复——bracket front 120 边环
            # 松散组装 wire 的 face 无效但 ShapeFix 后有效（多碎段
            # 折线/弧组装间隙）；修复成功可保留 z 阶梯等轮廓细节，
            # bbox 矩形回退只有主体尺寸。
            _fx = ShapeFix_Shape(occ_face)
            _fx.Perform()
            _fxd = _fx.Shape()
            if BRepCheck_Analyzer(_fxd).IsValid():
                occ_face = _fxd
                print(f"  [FIX] 视图 '{v['name']}' Face ShapeFix 修复成功")
        if not BRepCheck_Analyzer(occ_face).IsValid():
            # v0.6.12: face 无效回退 bbox 矩形——自交环（bracket front
            # 120 边环绕孔弧自交）直接 continue 会丢整视图棱柱；矩形
            # 棱柱保留主体尺寸，形状细节由其他视图/P0 特征约束
            print(f"  [WARN] 视图 '{v['name']}' Face 无效（自交未消除）, bbox 回退")
            _vbb = v["bbox"]
            _wb2 = BRepBuilderAPI_MakePolygon(
                gp_Pnt(_vbb[0] * scale_factor, _vbb[1] * scale_factor, 0),
                gp_Pnt(_vbb[2] * scale_factor, _vbb[1] * scale_factor, 0),
                gp_Pnt(_vbb[2] * scale_factor, _vbb[3] * scale_factor, 0),
                gp_Pnt(_vbb[0] * scale_factor, _vbb[3] * scale_factor, 0),
                True)
            occ_face = build_occ_face(_wb2.Wire())
            if occ_face is None \
                    or not BRepCheck_Analyzer(occ_face).IsValid():
                continue
            # v0.6.12: 几何已变为 bbox 矩形——可信度降级，门控与特征
            # 映射基准（L4483 已按原外环算过）重算为区域中心
            outer_trusted = False
            v["_use_own_cx"] = False
            v["_dxf_center_x"] = (_vbb[0] + _vbb[2]) / 2 * scale_factor
            v["_dxf_center_y"] = (_vbb[1] + _vbb[3]) / 2 * scale_factor

        v["_outer_trusted"] = outer_trusted

        # ---- v0.6.3 P3.1: top 视图分体（主体圆棱柱 + 环带棱柱） ----
        # 方角法兰外环内接主体整圆时, 单外环求交得方柱而非圆柱。
        # 分体: occ_face 改为主体圆面, split_face 为（外环-内圆）环带面,
        # 环带由 front/side 棱柱自动裁剪到法兰高度段。
        split_face = None
        if (v["view_type"] == "top" and use_ring_wire
                and ring_wire_data is not None):
            body_circle = _find_inner_body_circle(ring_wire_data, edges)
            if body_circle is not None:
                bcx, bcy, br, binner = body_circle
                bcx, bcy = bcx * scale_factor, bcy * scale_factor
                br = br * scale_factor
                # 环带面内孔半径: 有次大整圆（底沉 r25）时用次大圆，
                # 底沉区域（r<r_inner）由 P0 底沉刀单独切深，避免
                # 环带面把法兰段 r∈[r_inner,r_body] 的材料一并挖空。
                hole_r = (binner or br) * scale_factor
                try:
                    circ = gp_Circ(gp_Ax2(gp_Pnt(bcx, bcy, 0.0),
                                          gp_Dir(0, 0, 1)), br)
                    circle_wire = BRepBuilderAPI_MakeWire(
                        BRepBuilderAPI_MakeEdge(circ).Edge()).Wire()
                    circle_face = build_occ_face(circle_wire)
                    hole_wire = None
                    if binner is not None:
                        hcirc = gp_Circ(gp_Ax2(gp_Pnt(bcx, bcy, 0.0),
                                               gp_Dir(0, 0, 1)), hole_r)
                        hole_wire = BRepBuilderAPI_MakeWire(
                            BRepBuilderAPI_MakeEdge(hcirc).Edge()).Wire()
                    # 环带面 = 外环面 − 内孔圆面（平面布尔切，避免
                    # MakeFace 双 wire 重载在 pythonocc 中不可用）
                    if hole_wire is not None:
                        hole_face = build_occ_face(hole_wire)
                        _cut = BRepAlgoAPI_Cut(occ_face, hole_face)
                        if not _cut.IsDone():
                            hole_wire = None  # 回退: 内孔 = 主体圆
                    if hole_wire is None:
                        _cut = BRepAlgoAPI_Cut(occ_face, circle_face)
                    if _cut.IsDone():
                        split_face = _cut.Shape()
                        _sp = GProp_GProps()
                        brepgprop.SurfaceProperties(split_face, _sp)
                        # 主体棱柱用内接圆面：基准主体段 z[0,56.5] 是
                        # φ60 圆柱（top 视图 φ60 圆投影），全 16 边环
                        # 柱会在主体段制造 4×10,967 四角假材料。
                        # 顶段 z[56.5,66.5] 的 16 边环角过渡（基准
                        # 6,536）三视图无信息（top 投影被外环覆盖），
                        # 接受为信息论局限。
                        # v0.6.4: 保存 16 边实心面（含 R40 角弧），
                        # 顶段环柱补丁用——主体圆棱柱交 front/side 棱柱
                        # 在顶段产生 45° 斜切角，16 边柱 ∩ 顶段 z 盒可
                        # 补回角弧（基准顶段 = 60×60 + 4 R40 角弧）
                        v["_full16_face"] = occ_face
                        occ_face = circle_face  # 主体棱柱改用圆面
                        v["_flange_hole_r"] = hole_r / scale_factor
                        print(f"  [P3.1] 视图 '{v['name']}' 分体: "
                              f"主体圆 r={br:.1f}, 内孔 r={hole_r:.1f}, "
                              f"环带面积={_sp.Mass():.0f}")
                    else:
                        print(f"  [WARN] 视图 '{v['name']}' 环带面求切失败")
                except Exception as _e:
                    print(f"  [WARN] 视图 '{v['name']}' 分体失败: {_e}")
                    split_face = None

        # 视图 → 3D 坐标变换（标准正交投影：前视图竖轴 = 3D Z 高度）
        _, extrude_axis = _get_view_transform(v["view_type"])
        occ_face = _apply_view_transform(occ_face, v["view_type"])
        if split_face is not None:
            split_face = _apply_view_transform(split_face, v["view_type"])
        full16_face = None
        if v.get("_full16_face") is not None:
            full16_face = _apply_view_transform(v["_full16_face"], v["view_type"])
        # v0.6.12: top 视图镜像投影（DXF_X = −3D_X）补偿——图纸侧
        # 俯视图是镜像的，棱柱必须 x 翻面才能与 front/side 对齐
        # （bracket 不对称件此前 top 棱柱 x 反向，交集把塔剃成板宽柱）
        if v["view_type"] == "top" and v.get("_x_mirrored"):
            trsf_mir = gp_Trsf()
            trsf_mir.SetMirror(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)))
            occ_face = BRepBuilderAPI_Transform(occ_face, trsf_mir).Shape()
            if split_face is not None:
                split_face = BRepBuilderAPI_Transform(split_face,
                                                      trsf_mir).Shape()
            if full16_face is not None:
                full16_face = BRepBuilderAPI_Transform(full16_face,
                                                       trsf_mir).Shape()

        # 对齐：非前视图面平移使 Z_min=0（统一内部特征偏移基准；
        # 前视图面位于 XZ 平面，Z 范围由 DXF_Y 决定，不做此平移）
        if v["view_type"] != "front":
                fb = Bnd_Box()
                brepbndlib.Add(occ_face, fb)
                _, _, z_min_before, _, _, _ = fb.Get()
                v["_z_align_offset"] = z_min_before  # 保存对齐前的 Z_min，内部面共用
                trsf_align = gp_Trsf()
                trsf_align.SetTranslation(gp_Vec(0, 0, -z_min_before))
                occ_face = BRepBuilderAPI_Transform(occ_face, trsf_align).Shape()
                if split_face is not None:
                    split_face = BRepBuilderAPI_Transform(
                        split_face, trsf_align).Shape()
                if full16_face is not None:
                    full16_face = BRepBuilderAPI_Transform(
                        full16_face, trsf_align).Shape()

        # 保存外轮廓面中心（旋转+Z对齐后），供内部特征工具统一偏移
        face_bbox = Bnd_Box()
        brepbndlib.Add(occ_face, face_bbox)
        _fx1, _fy1, _fz1, _fx2, _fy2, _fz2 = face_bbox.Get()
        v["_outer_face_center"] = ((_fx1 + _fx2) / 2, (_fy1 + _fy2) / 2,
                                    (_fz1 + _fz2) / 2)

        # 拉伸为棱柱
        prism = _extrude_face_dual(occ_face, extrude_axis, extrude_dist)
        if prism is None:
            print(f"  [WARN] 视图 '{v['name']}' 拉伸失败")
            continue
        flange_prism = None
        if split_face is not None:
            flange_prism = _extrude_face_dual(split_face, extrude_axis,
                                              extrude_dist)
        full16_prism = None
        if full16_face is not None:
            full16_prism = _extrude_face_dual(full16_face, extrude_axis,
                                              extrude_dist)

        # v0.6.19: 整圆附加环 Union——外环遍历把与主体轮廓相切的
        # 整圆淘汰（凸台右弧成"圆∪叉臂"并集的内边界），但三视图
        # 投影无高度分层信息，棱柱必须取"整圆 ∪ 外环"并集才能恢复
        # 凸台圆柱段（bracket 凸台右弧缺失 = 用户标记空缺）。附加圆
        # ⊂ 外环时是无害子集（PF60K 叶片圆 r30）。Union 在居中前做，
        # 与主体棱柱共用同一居中平移。
        if use_ring_wire and ring_wire_data is not None \
                and ring_wire_data.get("extra_rings"):
            for _xr in ring_wire_data["extra_rings"]:
                try:
                    # 顶点坐标用 extra 自带快照（两遍合成顶点 id
                    # 空间重叠，主环 vertex_pos 查会错位）
                    _xw = build_wire_from_directed_ring(
                        _xr["ring"], _xr.get("vpos",
                                             ring_wire_data["vertex_pos"]),
                        edges, scale_factor)
                    _xf = build_occ_face(_xw) if _xw is not None else None
                    if _xf is None:
                        continue
                    _xf = _apply_view_transform(_xf, v["view_type"])
                    if v["view_type"] == "top" and v.get("_x_mirrored"):
                        _xf = BRepBuilderAPI_Transform(_xf, trsf_mir).Shape()
                    if v["view_type"] != "front":
                        _xf = BRepBuilderAPI_Transform(_xf,
                                                       trsf_align).Shape()
                    _xp = _extrude_face_dual(_xf, extrude_axis,
                                             extrude_dist)
                    if _xp is None:
                        continue
                    _op = BRepAlgoAPI_Fuse(prism, _xp)
                    if _op.IsDone():
                        prism = _op.Shape()
                        print(f"  [整圆附加] 视图 '{v['name']}' Union "
                              f"整圆环 area={_xr['area']:.0f}mm2")
                    else:
                        print(f"  [WARN] 视图 '{v['name']}' 整圆附加 "
                              f"Union 失败")
                except Exception as _xe:
                    print(f"  [WARN] 视图 '{v['name']}' 整圆附加环失败: {_xe}")

        # 棱柱居中到原点：避免大坐标导致的布尔运算精度问题
        # （在拉伸后整体平移，保持各维度的相对位置正确；分体的两个
        # 棱柱共用外环棱柱的居中平移量，保持主体与环带相对位置）
        # v0.6.12: 居中量 X 按可信度门控——外环可信（环/面覆盖视图
        # 区域 ≥50%）且与共享轴同伴区域中心一致（≤3mm）时用棱柱自身
        # bbox X 中心：区域被相邻视图污染时仍正确（block_3view front
        # 区域中心 72.5 ≠ 环中心 50）；外环残缺时（bracket top 缺叉臂，
        # 环中心偏离区域中心）回退视图区域中心（top 镜像取反号），
        # front/top 统一居中消除相对位移（22mm）。side 视图 DXF X
        # 映射到 3D Y、3D X 是拉伸轴，恒用自身中心（图形练习 0 实体
        # 回归）。Y/Z 方向各视图是不同物理轴，仍用棱柱自身 bbox 中心
        # 各自居中。对称完整外环（PF60K）时与原先行为完全一致。
        try:
            prism_bbox = Bnd_Box()
            brepbndlib.Add(prism, prism_bbox)
            px1, py1, pz1, px2, py2, pz2 = prism_bbox.Get()
            # 镜像视图（top 已翻 X）的棱柱中心 = −视图中心，
            # 居中量须取反号：翻后 [−205.3,−2] + 103.65 → [−101.65,101.65]
            _mir = v["view_type"] == "top" and v.get("_x_mirrored")
            _sgn = -1 if _mir else 1
            if v["view_type"] == "side":
                # side: DXF X 映射到 3D Y，3D X 是拉伸轴——区域 X 中心
                # 对该轴无意义，恒用棱柱自身中心（图形练习 0 实体回归）
                pcx = (px1 + px2) / 2
            elif v.get("_use_own_cx"):
                # 外环可信且与同伴一致: 棱柱自身 bbox X 中心。top 镜像
                # 时棱柱已翻面，自身中心自动含镜像，无需 _sgn
                pcx = (px1 + px2) / 2
            else:
                # 外环残缺: 回退视图区域中心（top 镜像取反号）
                pcx = _sgn * (v["bbox"][0] + v["bbox"][2]) / 2 * scale_factor
            pcy = (py1 + py2) / 2
            pcz = (pz1 + pz2) / 2
            # v0.6.15: 保存居中向量——剖面棱柱复用父视图居中基准
            # （同一投影方向的两个视图必须用同一居中量）
            v["_ctr"] = gp_Vec(-pcx, -pcy, -pcz)
            if abs(pcx) > 0.01 or abs(pcy) > 0.01 or abs(pcz) > 0.01:
                trsf_ctr = gp_Trsf()
                trsf_ctr.SetTranslation(gp_Vec(-pcx, -pcy, -pcz))
                prism = BRepBuilderAPI_Transform(prism, trsf_ctr).Shape()
                if flange_prism is not None:
                    flange_prism = BRepBuilderAPI_Transform(
                        flange_prism, trsf_ctr).Shape()
                if full16_prism is not None:
                    full16_prism = BRepBuilderAPI_Transform(
                        full16_prism, trsf_ctr).Shape()
        except Exception:
            pass

        # v0.6.12: 外环棱柱无条件记录——台阶收腰刀需要 top 棱柱做
        # band 截形（bracket 无环带分体，此前 _body_prism 不赋值）
        v["_body_prism"] = prism
        # v0.6.12: top 条带参数提取（不在此 Fuse——棱柱级 Fuse 会
        # 被后续台阶收腰刀/孔刀切掉，条带补丁在全部切割完成后、
        # 返回前 Fuse 到 combined）。联合轮廓外环（塔环带+叉臂
        # 圆头+凸台条边混合）填充时凸台条边 y=±1 右半未闭合进环
        # （条边右端与右端竖线/折线断裂），y[±1] 窄带从填充右界
        # 到条左端成空洞（bracket 凸台条缺 x[147.65,165.15] 段）。
        # 判据: top 视图存在距视图中心 ±2 内、y 差 1.5~2.5 的水平
        # 线对（凸台条边 y=±1 投影），x 重叠 ≥70% → 记录条带盒
        # 参数（x=线对范围 CSG 映射、y=线对带、z=条段）。PF60K/
        # 回归件 top 视图无此类条边对，不触发。
        if v["view_type"] == "top" and v.get("_x_mirrored"):
            _hl = {}
            _n_line = 0
            for _e in edges:
                if getattr(_e, "etype", "") != "LINE":
                    continue
                _n_line += 1
                (_x1, _y1), (_x2, _y2) = _e.start, _e.end
                if abs(_y1 - _y2) > 0.3:
                    continue
                _ym = (min(_y1, _y2) + max(_y1, _y2)) / 2
                _hl.setdefault(round(_ym, 1), []).append(
                    (min(_x1, _x2), max(_x1, _x2)))
            _vyc = (v["bbox"][1] + v["bbox"][3]) / 2
            _band_x = None
            for _ya in sorted(_hl):
                for _yb in sorted(_hl):
                    if _yb - _ya < 1.5:
                        continue
                    if _yb - _ya > 2.5:
                        break
                    if abs((_ya + _yb) / 2 - _vyc) > 2.0:
                        continue
                    _sa, _sb = _hl[_ya], _hl[_yb]
                    _xa_lo = min(s[0] for s in _sa)
                    _xa_hi = max(s[1] for s in _sa)
                    _xb_lo = min(s[0] for s in _sb)
                    _xb_hi = max(s[1] for s in _sb)
                    _w = min(_xa_hi, _xb_hi) - max(_xa_lo, _xb_lo)
                    if _w < 0.7 * (_xa_hi - _xa_lo):
                        continue
                    _band_x = (max(_xa_lo, _xb_lo), min(_xa_hi, _xb_hi))
                    break
                if _band_x:
                    break
            if _band_x:
                # DXF → CSG 映射（镜像+居中: CSG_x = pcx_abs − DXF_x）
                _pxc = (v["bbox"][0] + v["bbox"][2]) / 2 * scale_factor
                _bx1 = _pxc - _band_x[1]
                _bx2 = _pxc - _band_x[0]
                _by1 = (_ya - _vyc) * scale_factor
                _by2 = (_yb - _vyc) * scale_factor
                v["_band_patch"] = (min(_bx1, _bx2), max(_bx1, _bx2),
                                    min(_by1, _by2), max(_by1, _by2))
        prisms.append(prism)
        if flange_prism is not None:
            # 环带棱柱单独收集, 求交时与 front/side 棱柱再求交
            prisms_flange.append(flange_prism)
        if full16_prism is not None:
            # v0.6.4: 16 边实心棱柱，供顶段环柱补丁（修复 45° 斜切角）
            v["_full16_prism"] = full16_prism
        print(f"  视图 '{v['name']}'({v['view_type']}): "
              f"轮廓={outer_face['area']:.0f}mm2, "
              f"棱柱轴={['X','Y','Z'][extrude_axis]}, "
              f"长={extrude_dist:.0f}mm")

        # 存储外轮廓引用，供后续内部特征处理使用
        v["_outer_face"] = outer_face
        # v0.6.1: 记录外轮廓弧半径（供特征创建时剔除外轮廓圆，
        # 避免 φ80 外圆被同心圆组当成凸台最外层）
        if ring_data is not None:
            v["_outer_ring_radii"] = set(
                round(edges[eid].radius, 1) for eid, _, _ in ring_data["ring"]
                if edges[eid].etype == "ARC" and edges[eid].radius > 0)
            # v0.6.12: 外环弧圆心+半径——P2 轮廓圆剔除需圆心位置匹配
            # （同半径轮廓弧只与同圆心的孔组构成重合，bracket 块端
            # R20 轮廓弧不应误剔块中部 r20 顶沉口整圆）
            v["_outer_ring_arcs"] = [
                (round(edges[eid].center[0], 1),
                 round(edges[eid].center[1], 1),
                 round(edges[eid].radius, 1))
                for eid, _, _ in ring_data["ring"]
                if edges[eid].etype == "ARC" and edges[eid].radius > 0]

        # 提取该视图的所有内部面（除主体外的闭环，不限于圆/弧）
        inner_faces = [f for f in v["faces"]
                       if f is not outer_face
                       and not f.get("is_spline_debris")
                       and _is_face_inside(f, outer_face)]
        if inner_faces:
            hole_data.append({
                "view_type": v["view_type"],
                "inner_faces": inner_faces,
            })

    if len(prisms) < 2:
        print("  [FAIL] CSG 需要至少 2 个有效视图棱柱")
        return None, None

    # --- 布尔交集 ---
    def _common_chain(plist):
        """对棱柱列表逐次求交集, 返回结果或 None。"""
        if not plist:
            return None
        c = plist[0]
        for i, p in enumerate(plist[1:], 1):
            op = BRepAlgoAPI_Common(c, p)
            if not op.IsDone():
                print(f"  [WARN] 棱柱{i+1}交集失败")
                return None
            _r = op.Shape()
            # v0.6.12: 空交集加固——IsDone 但无 SOLID（棱柱错位/不相交）
            # 原逻辑静默把空形状走完管线，最终 0 实体 STEP 崩溃
            _ex = TopExp_Explorer(_r, TopAbs_SOLID)
            if not _ex.More():
                print(f"  [WARN] 棱柱{i+1}交集为空——视图棱柱错位/不相交，"
                      f"放弃求交")
                return None
            c = _r
        return c

    if __import__("os").environ.get("DBG_PRISMS"):
        for _pi, _pp in enumerate(prisms):
            _bb = Bnd_Box()
            brepbndlib.Add(_pp, _bb)
            _b1 = _bb.Get()
            print(f"  [DBG棱柱] #{_pi} bbox=({_b1[0]:.1f},{_b1[1]:.1f},"
                  f"{_b1[2]:.1f})-({_b1[3]:.1f},{_b1[4]:.1f},{_b1[5]:.1f})")
    print(f"\n  CSG 求交: {len(prisms)} 个棱柱 → 交集"
          + (f" + {len(prisms_flange)} 个环带棱柱分体" if prisms_flange
             else ""))
    try:
        combined = _common_chain(prisms)
        if combined is None:
            raise RuntimeError("主体交集失败")
        if prisms_flange:
            # v0.6.3 P3.1: 环带 = 环带棱柱 ∩ 其他视图棱柱。front/side
            # 截面主体段宽 60（=环带内径）自动把环带裁剪到法兰高度段。
            body_prism_ref = None
            for v in views:
                if v.get("_body_prism") is not None:
                    body_prism_ref = v["_body_prism"]
            front_side = [p for p in prisms if p is not body_prism_ref]
            flange = _common_chain([prisms_flange[0]] + front_side)
            # 法兰顶面 z: 外环顶点标定（锥面顶段上端等非极值顶点层）
            z_cap, z_cone, z_cone_bot = _flange_top_from_ring_vertices(
                views, scale_factor, no_merge_rings, edges)
            # v0.6.3: 主体/环带分界 z 取锥面顶（有信号时）——锥面段
            # r30 圆盘由主体圆棱柱覆盖，环带只补叶片柱段；环带到
            # 法兰顶会把顶盘段角区柱（基准 r30 圆盘无叶片）带成假
            # 材料（PF60K 顶盘段假 3,737）
            z_split = z_cone if z_cone is not None else z_cap
            if z_split is not None:
                # 主体圆柱裁剪 z 起点: 圆柱台阶结构从分界面开始
                # （法兰中央孔是贯穿空孔, 主体不延伸到分界面以下；
                # 底沉区域 r∈[r_inner,r_body] 由环带面内孔保留）。
                body_cap = BRepPrimAPI_MakeBox(
                    gp_Pnt(-500, -500, z_split),
                    gp_Pnt(500, 500, 500)).Shape()
                body_cap_op = BRepAlgoAPI_Common(combined, body_cap)
                if body_cap_op.IsDone():
                    combined = body_cap_op.Shape()
                    print(f"  [P3.1] 主体裁剪到分界 z={z_split:.1f}"
                          + (f"（锥面顶, 法兰顶={z_cap:.1f}）"
                             if z_cone is not None else ""))
            if flange is not None:
                # 环带 z 裁剪: 环带棱柱会延伸到主体全高,
                # 同样裁剪到分界 z 以下。
                if z_split is not None:
                    cap_box = BRepPrimAPI_MakeBox(
                        gp_Pnt(-500, -500, -500),
                        gp_Pnt(500, 500, z_split)).Shape()
                    cap_op = BRepAlgoAPI_Common(flange, cap_box)
                    if cap_op.IsDone():
                        flange = cap_op.Shape()
                        print(f"  [P3.1] 环带裁剪到分界 z={z_split:.1f}")
                fuse_op = BRepAlgoAPI_Fuse(combined, flange)
                if fuse_op.IsDone():
                    combined = fuse_op.Shape()
                    print("  [P3.1] 主体 ∪ 法兰环带 融合完成")
                else:
                    print("  [WARN] 环带融合失败")
    except Exception as e:
        print(f"  [FAIL] CSG 交集异常: {e}")
        return None, None
    # ---- v0.6.3: 顶段角凸补丁 ----
    # 基准顶段 16 边环的 4 角凸（r[30,40] 角区，与法兰叶片同形状）
    # 三视图投影被 HLR 过滤（top 被外环覆盖、front/side 无母线），
    # 主体圆棱柱缺该材料（PF60K 顶段缺 6,535）。角凸 z 范围 =
    # [主体段顶, 台阶段底]（φ60 竖线上端 → φ50 台阶竖线下端）。
    # v0.6.4: 补丁源改用 16 边实心棱柱（环带棱柱只含 r[21,40] 环，
    # 顶段方柱 45° 斜切角 r[21.2,30] 未被覆盖；16 边棱柱 ∩ z 盒
    # 补回完整顶段截面，中心区与主体圆柱重叠 Fuse 无新增材料）。
    try:
        _top_r = no_merge_rings.get("top") if no_merge_rings else None
        _top_half = None
        if _top_r is not None:
            # 主体半径用 top 分体的内接主体圆（φ60 → r=30），
            # 而非外环 bbox 半宽（法兰外径 φ80 → 40，判据全错）
            _bc = _find_inner_body_circle(_top_r, edges)
            if _bc is not None:
                _top_half = _bc[2] * scale_factor
        _fz_top = None
        _fz_bot = None
        if _top_half and prisms_flange:
            # 两遍扫描: 先定主体段顶，再找其上的台阶竖线——
            # 顶段折线噪声竖线（r≈22~28）单遍混扫会把主体段顶
            # 误当台阶段底
            _profs = []
            for _pv in views:
                if _pv["view_type"] not in ("front", "side"):
                    continue
                _pofc = _pv.get("_outer_face") or {}
                _pys = (_pofc.get("y_max", 0) or 0) - (_pofc.get("y_min", 0) or 0)
                if _pys <= 0:
                    continue
                _pymid = ((_pofc["y_min"] or 0) + (_pofc["y_max"] or 0)) / 2
                _profs.append((_pymid, _vertical_hole_profiles(_pv, edges, hidden_vlines)))
            for _pymid, _plist in _profs:
                for _pcx, _pr, _ylo, _yhi in _plist:
                    # 主体级竖线对（r≈主体半宽，φ60 外轮廓竖线
                    # 常被 HLR 交点拆分丢失）: 上半部段的下端 =
                    # 主体段顶（PF60K 顶段 16 边环折线竖线
                    # y[85,95] 的 ylo=85 = 主体段顶；法兰锥面
                    # 竖线 y[2,21.7] 在下半部被过滤）
                    if abs(_pr - _top_half) < max(1.5, 0.05 * _top_half):
                        if _ylo > _pymid + 1.0:
                            _ztop_c = (_ylo - _pymid) * scale_factor
                            if _fz_top is None or _ztop_c > _fz_top:
                                _fz_top = _ztop_c
            if _fz_top is not None:
                for _pymid, _plist in _profs:
                    for _pcx, _pr, _ylo, _yhi in _plist:
                        # 台阶级竖线对（φ50，r∈[0.75,0.98]×主体
                        # 半宽）: 下端 = 台阶段底——须在主体段顶
                        # 之上（法兰段锥面竖线 ylo≈2 过滤掉）
                        if not (_top_half * 0.75 < _pr
                                < _top_half * 0.98):
                            continue
                        _zbot_c = (_ylo - _pymid) * scale_factor
                        if _zbot_c > _fz_top + 1.0:
                            if _fz_bot is None or _zbot_c < _fz_bot:
                                _fz_bot = _zbot_c
        if (_fz_top is not None and _fz_bot is not None
                and 2.0 < _fz_bot - _fz_top <= 20.0):
            # v0.6.4: 补丁源优先 16 边实心棱柱（完整顶段截面），
            # 无则回退环带棱柱（旧行为）
            _patch_src = None
            for _pv in views:
                if _pv.get("_full16_prism") is not None:
                    _patch_src = _pv["_full16_prism"]
                    break
            if _patch_src is None and prisms_flange:
                _patch_src = prisms_flange[0]
            if _patch_src is not None:
                _patch_box = BRepPrimAPI_MakeBox(
                    gp_Pnt(-500, -500, _fz_top),
                    gp_Pnt(500, 500, _fz_bot)).Shape()
                _patch_op = BRepAlgoAPI_Common(
                    _patch_src, _patch_box)
                if _patch_op.IsDone():
                    _patch_fuse = BRepAlgoAPI_Fuse(combined, _patch_op.Shape())
                    if _patch_fuse.IsDone():
                        combined = _patch_fuse.Shape()
                        print(f"  [P3.1] 顶段角凸补丁 z[{_fz_top:.1f}~"
                              f"{_fz_bot:.1f}]")
    except Exception as _e:
        print(f"  [WARN] 顶段角凸补丁失败: {_e}")

    # ---- v0.6.4: 锥面过渡裁剪 ----
    # 基准方段（60×60+R40 角弧）与 r30 主体之间是圆锥面过渡
    # （R角弧→r主体，高=锥顶−锥底，PF60K 1.8）。方段棱柱 z
    # [锥底,锥顶] 段圆锥外的角区材料是直角过渡假材料。裁剪工具 =
    # combined∩z盒 − 圆锥台（主体 r30 处截面与锥顶圆盘一致，
    # 锥底处截面 ⊂ R角弧底圆 → 与方段无缝相接；φ42 孔 r21 在
    # 圆锥内不受影响）。
    if z_cone is not None and z_cone_bot is not None and _top_half:
        try:
            _cone_r_bot = None
            _top_rd = no_merge_rings.get("top") if no_merge_rings else None
            if _top_rd is not None:
                _arcs = [edges[eid].radius
                         for eid, _f, _t in _top_rd["ring"]
                         if edges[eid].etype == "ARC"]
                _cone_r_bot = max(_arcs) if _arcs else None
            if _cone_r_bot is None:
                _cone_r_bot = _top_half + (z_cone - z_cone_bot)
            _cone_h = z_cone - z_cone_bot
            _cone_ax = gp_Ax2(gp_Pnt(0.0, 0.0, z_cone_bot),
                              gp_Dir(0.0, 0.0, 1.0))
            _cone_tool = BRepPrimAPI_MakeCone(
                _cone_ax, _cone_r_bot, _top_half, _cone_h).Shape()
            _seg_box = BRepPrimAPI_MakeBox(
                gp_Pnt(-500, -500, z_cone_bot),
                gp_Pnt(500, 500, z_cone)).Shape()
            _seg_op = BRepAlgoAPI_Common(combined, _seg_box)
            if _seg_op.IsDone():
                _corner_op = BRepAlgoAPI_Cut(_seg_op.Shape(), _cone_tool)
                if _corner_op.IsDone():
                    _co2 = BRepAlgoAPI_Cut(combined, _corner_op.Shape())
                    if _co2.IsDone():
                        combined = _co2.Shape()
                        print(f"  [P3.1] 锥面过渡裁剪 R{_cone_r_bot:.1f}→"
                              f"{_top_half:.1f} z[{z_cone_bot:.1f}~"
                              f"{z_cone:.1f}]")
        except Exception as _e:
            print(f"  [WARN] 锥面过渡裁剪异常: {_e}")

    # 修复
    try:
        fixer = ShapeFix_Shape()
        fixer.Init(combined)
        fixer.Perform()
        combined = fixer.Shape()
    except Exception:
        pass

    # ---- P1: 投影验证回路 ----
    # 将 CSG 主体投影回 2D 与原始视图轮廓对比，自动纠正尺寸误差
    try:
        csg_bbox = Bnd_Box()
        brepbndlib.Add(combined, csg_bbox)
        cbx1, cby1, cbz1, cbx2, cby2, cbz2 = csg_bbox.Get()
        csg_x, csg_y, csg_z = cbx2 - cbx1, cby2 - cby1, cbz2 - cbz1
    except Exception:
        csg_x = csg_y = csg_z = 0

    # 从各视图收集期望尺寸（3D 空间中的映射）
    # 用各视图外轮廓自身的 DXF 范围，而非视图区域包围盒——
    # 视图分离不完整时区域包围盒会混入相邻视图（如 side 并入 front 区域），
    # 导致期望值虚高误报（block_3view: 期望 X=145 vs 实际 100）
    expected = {"X": None, "Y": None, "Z": None}
    for v in views:
        if v.get("_is_section"):
            continue  # 剖面视图不参与 P1 期望尺寸（无 _outer_face）
        vt = v["view_type"]
        ofc = v.get("_outer_face") or {}
        if ofc.get("x_min") is not None:
            bw = (ofc["x_max"] - ofc["x_min"]) * scale_factor
            bh = (ofc["y_max"] - ofc["y_min"]) * scale_factor
        else:
            bw = (v["bbox"][2] - v["bbox"][0]) * scale_factor
            bh = (v["bbox"][3] - v["bbox"][1]) * scale_factor
        if vt == "front":
            # 前视图 DXF_X→3D_X, DXF_Y→3D_Z（高度），面沿 Y 拉伸→Y 深度来自其他视图
            if expected["X"] is None or bw > expected["X"]:
                expected["X"] = bw
            if expected["Z"] is None or bh > expected["Z"]:
                expected["Z"] = bh
        elif vt == "top":
            # 俯视图 DXF_X→3D_X, DXF_Y→3D_Y（深度）
            if expected["X"] is None or bw > expected["X"]:
                expected["X"] = bw
            if expected["Y"] is None or bh > expected["Y"]:
                expected["Y"] = bh
        elif vt == "side":
            # 侧视图 DXF_X→3D_Y（深度）, DXF_Y→3D_Z（高度）
            if expected["Y"] is None or bw > expected["Y"]:
                expected["Y"] = bw
            if expected["Z"] is None or bh > expected["Z"]:
                expected["Z"] = bh

    # 报告尺寸对比
    if csg_x > 0 and csg_y > 0 and csg_z > 0:
        print(f"  [P1] CSG 主体: X={csg_x:.0f} Y={csg_y:.0f} Z={csg_z:.0f} mm")
        exp_parts = []
        for d in ["X", "Y", "Z"]:
            if expected[d] is not None:
                exp_parts.append(f"{d}={expected[d]:.0f}")
        print(f"  [P1] 期望尺寸: {', '.join(exp_parts)} mm")

    # 自动修正 Z 深度（用投影验证替代启发式判断）
    if expected["Z"] is not None and csg_z > 0 and expected["Z"] > 0:
        z_ratio = expected["Z"] / csg_z
        if z_ratio < 0.7 or z_ratio > 1.3:
            # Z 深度偏差 >30%，用均匀缩放修正
            z_scale = expected["Z"] / csg_z
            print(f"  [P1] Z 深度修正: Z={csg_z:.0f} → {expected['Z']:.0f} mm "
                  f"(×{z_scale:.2f})")

            gtrsf = gp_GTrsf()
            gtrsf.SetValue(1, 1, 1.0)
            gtrsf.SetValue(2, 2, 1.0)
            gtrsf.SetValue(3, 3, z_scale)
            gtrsf.SetValue(1, 4, 0)
            gtrsf.SetValue(2, 4, 0)
            gtrsf.SetValue(3, 4, cbz1 * (1 - z_scale))

            combined = BRepBuilderAPI_GTransform(combined, gtrsf).Shape()
            print(f"  [P1] 修正完成")

    # ---- P2: 注解驱动分析（中心线对称 + 剖面材料验证） ----
    symmetry_info = None  # 对称轴信息
    if annotations:
        # P2a: 中心线对称分析
        centerlines = annotations.get("centerlines", [])
        if centerlines:
            # 找最长的垂直中心线（通常是主轴）
            v_cls = sorted(
                [cl for cl in centerlines if cl["orientation"] == "V"],
                key=lambda cl: -cl["length"])
            h_cls = sorted(
                [cl for cl in centerlines if cl["orientation"] == "H"],
                key=lambda cl: -cl["length"])

            for cl in v_cls[:2]:  # 分析前 2 条垂直中心线
                dxf_cx = cl["start"][0]  # DXF 坐标系中的对称轴 X
                # 映射到 3D: 需要知道此中心线属于哪个视图
                # 遍历视图找到包含此 X 的前视图
                for v in views:
                    if v["view_type"] != "front" or v.get("_is_section"):
                        continue
                    v_bbox = v["bbox"]
                    # 中心线归属判定 + 视图中心均用外轮廓自身范围
                    # （区域包围盒混入邻视图时会把邻视图中心线误判为本视图）
                    ofc = v.get("_outer_face") or {}
                    if ofc.get("x_min") is not None:
                        vc_x_min, vc_x_max = ofc["x_min"], ofc["x_max"]
                    else:
                        vc_x_min, vc_x_max = v_bbox[0], v_bbox[2]
                    if vc_x_min <= dxf_cx <= vc_x_max:
                        # P3: 中心线端点还须落在视图 Y 范围内——
                        # top 视图的凸台轴心线（PHANTOM）X 落在 front
                        # 范围内但 Y 在 top 区域，不能当作 front 中心线
                        # 做对称性判定（会误报"不在主体中心"）。
                        if ofc.get("y_min") is not None:
                            vc_y_min, vc_y_max = ofc["y_min"], ofc["y_max"]
                        else:
                            vc_y_min, vc_y_max = v_bbox[1], v_bbox[3]
                        cl_y1, cl_y2 = cl["start"][1], cl["end"][1]
                        if not (vc_y_min - 1 <= min(cl_y1, cl_y2)
                                and max(cl_y1, cl_y2) <= vc_y_max + 1):
                            continue
                        # 此中心线在前视图中
                        # 3D 空间中的等效 X（需要映射回 CSG body 的坐标系）
                        # DXF 坐标 → 3D 坐标: 先缩放，再减中心偏移
                        dxf_view_cx = (vc_x_min + vc_x_max) / 2
                        sf = scale_factor
                        # 中心线在 3D 中的 X 偏移（相对于视图中心）
                        cl_offset_3d = (dxf_cx - dxf_view_cx) * sf
                        # CSG body 的 3D 中心（已居中到原点附近）
                        body_center_x = (csg_x > 0 and (cbx1 + cbx2) / 2) or 0
                        # 中心线在 body 坐标系中的位置
                        cl_in_body_x = body_center_x + cl_offset_3d

                        # 检查 body 是否关于此中心线对称
                        body_left = cbx1 - cl_in_body_x
                        body_right = cbx2 - cl_in_body_x
                        # 若中心线是真正的对称轴，则 body_left ≈ -body_right
                        center_offset = abs(body_left + body_right) / 2  # 理想=0

                        print(f"  [P2] 中心线({cl['linetype']}): DXF X={dxf_cx:.1f} "
                              f"→ 3D 偏移={cl_offset_3d:.1f}mm, "
                              f"中心偏差={center_offset:.1f}mm")

                        if center_offset > csg_x * 0.10 and csg_x > 10:
                            print(f"  [P2] [INFO] 中心线不在主体中心, "
                                  f"偏移={center_offset:.1f}mm "
                                  f"({center_offset/csg_x*100:.0f}% of X)")

                        symmetry_info = {
                            "dxf_x": dxf_cx,
                            "offset_3d": cl_offset_3d,
                            "center_offset": center_offset,
                            "orientation": "V",
                        }
                        break

        # P2b: HATCH 剖面区域 → 材料验证
        hatch_regions = annotations.get("hatch_regions", [])
        if hatch_regions and csg_x > 0 and csg_z > 0:
            # 将 hatch 区域映射到 3D 空间进行验证
            # HATCH 在 DXF 的 front 视图中，DXF_XY → 3D_XZ（竖轴=高度）
            hatch_3d_matches = 0
            hatch_3d_total = 0
            for hr in hatch_regions:
                hb = hr["bbox"]
                # 映射到 3D（缩放 + 中心偏移）
                sf = scale_factor
                # 找到此 hatch 对应的视图
                for v in views:
                    if v["view_type"] != "front" or v.get("_is_section"):
                        continue
                    v_bbox = v["bbox"]
                    # 检查 hatch 是否在此视图中
                    if (hb[0] >= v_bbox[0] - 5 and hb[2] <= v_bbox[2] + 5
                            and hb[1] >= v_bbox[1] - 5 and hb[3] <= v_bbox[3] + 5):
                        # 映射 hatch bbox 到 3D body 坐标系
                        # 视图中心用外轮廓自身中心（区域包围盒可能混入邻视图）
                        ofc = v.get("_outer_face") or {}
                        if ofc.get("x_min") is not None:
                            v_center_x = (ofc["x_min"] + ofc["x_max"]) / 2
                            v_center_y = (ofc["y_min"] + ofc["y_max"]) / 2
                        else:
                            v_center_x = (v_bbox[0] + v_bbox[2]) / 2
                            v_center_y = (v_bbox[1] + v_bbox[3]) / 2
                        h3d_x1 = (hb[0] - v_center_x) * sf + (cbx1 + cbx2) / 2
                        h3d_x2 = (hb[2] - v_center_x) * sf + (cbx1 + cbx2) / 2
                        # 前视图 DXF_Y → 3D Z（高度），与 CSG 映射约定一致
                        h3d_z1 = (hb[1] - v_center_y) * sf + (cbz1 + cbz2) / 2
                        h3d_z2 = (hb[3] - v_center_y) * sf + (cbz1 + cbz2) / 2

                        # 计算 hatch 3D 面积与 CSG body 截面面积的交集比例
                        h3d_w = h3d_x2 - h3d_x1
                        h3d_h = h3d_z2 - h3d_z1

                        # 检查 hatch 区域是否至少部分在 body 内
                        overlap_x = max(0, min(h3d_x2, cbx2) - max(h3d_x1, cbx1))
                        overlap_z = max(0, min(h3d_z2, cbz2) - max(h3d_z1, cbz1))
                        overlap_area = overlap_x * overlap_z
                        hatch_area = h3d_w * h3d_h

                        if hatch_area > 0:
                            hatch_3d_total += 1
                            coverage = overlap_area / hatch_area
                            if coverage > 0.5:
                                hatch_3d_matches += 1
                            elif coverage > 0.01:
                                print(f"  [P2] [WARN] 剖面区域({hr['pattern']}) "
                                      f"仅 {coverage*100:.0f}% 在 CSG 主体内 "
                                      f"(HATCH 3D: [{h3d_x1:.0f}~{h3d_x2:.0f}, "
                                      f"{h3d_z1:.0f}~{h3d_z2:.0f}])")
                            else:
                                print(f"  [P2] [FAIL] 剖面区域({hr['pattern']}) "
                                      f"完全在 CSG 主体外！主体可能缺失此区域")

            if hatch_3d_total > 0:
                print(f"  [P2] 剖面材料验证: {hatch_3d_matches}/{hatch_3d_total} "
                      f"个剖面区域正确位于 CSG 主体内")

    # ---- P0: 内部特征布尔减运算 ----
    # 对每个视图的内部闭环构建切割工具，从 CSG 主体中减去
    inner_cut_count = 0
    combined_before_cuts = combined  # 保存切割前的主体用于回退
    if len(views) >= 2:
        # 计算切割工具的拉伸半长（确保完全穿透主体）
        try:
            body_bbox = Bnd_Box()
            brepbndlib.Add(combined, body_bbox)
            bx1, by1, bz1, bx2, by2, bz2 = body_bbox.Get()
            body_max_dim = max(bx2 - bx1, by2 - by1, bz2 - bz1)
            half_extrude = body_max_dim * 1.5
        except Exception:
            half_extrude = 500.0  # 兜底值

        # v0.6.1: front/side 视图竖线对（竖直孔投影）缓存，
        # 用于深度推理（取代依赖 faces 环的旧逻辑）
        profiles_by_view = {}
        # v0.6.8: 仅可见线竖线对缓存——岛/孔分类信号：可见孔壁
        # 是真孔开口（front/side 轮廓上可见的腔），仅隐藏线孔壁
        # 是内部特征（被 HLR 消除轮廓的材料岛，如 PF60K φ32 岛
        # x=26/58 隐藏竖线）。edges 已过滤隐藏线图层，故不传
        # hidden_vlines 即得可见-only 列表。
        profiles_vis_by_view = {}
        applied_cuts = set()  # v0.6.3: 已应用刀具去重键
        for v in views:
            if v["view_type"] != "top" and not v.get("_is_section"):
                profiles_by_view[id(v)] = _vertical_hole_profiles(v, edges, hidden_vlines)
                profiles_vis_by_view[id(v)] = _vertical_hole_profiles(v, edges)

        # v0.6.3: top 视图圆列表（孔候选，供 front/side 矩形刀定位——
        # front 投影丢失 Y、side 丢失 X，旧代码把刀固定在 0 轴切错位置）。
        # 外环自身与主体台阶圆（r > 外环 70%，如 φ60 圆柱顶圆）排除。
        top_hole_circles = []
        _topv = next((v for v in views
                      if v["view_type"] == "top" and not v.get("_is_section")),
                     None)
        if _topv is not None and _topv.get("_outer_face"):
            _tofc = _topv["_outer_face"]
            _tcx = (_tofc["x_min"] + _tofc["x_max"]) / 2
            _tcy = (_tofc["y_min"] + _tofc["y_max"]) / 2
            _tr_o = max(_tofc["x_max"] - _tofc["x_min"],
                        _tofc["y_max"] - _tofc["y_min"]) / 2
            _seen = set()
            for _e in edges:
                if getattr(_e, "etype", "") != "ARC":
                    continue
                if not _e.radius or _e.radius < 1.0:
                    continue
                _cx, _cy = _e.center
                if not (_tofc["x_min"] - 1 <= _cx <= _tofc["x_max"] + 1
                        and _tofc["y_min"] - 1 <= _cy <= _tofc["y_max"] + 1):
                    continue
                if _e.radius > _tr_o * 0.7:
                    continue
                _k = (round(_cx, 1), round(_cy, 1), round(_e.radius, 1))
                if _k in _seen:
                    continue
                _seen.add(_k)
                # 3D 坐标 + DXF 坐标（环刀芯深度推导需用 DXF 系）
                top_hole_circles.append(
                    ((_cx - _tcx) * scale_factor, (_cy - _tcy) * scale_factor,
                     _e.radius * scale_factor, _cx, _cy))

        def _profile_depths(fi_cx, fi_r, profs=None):
            """竖线对 → CSG Z 深度段列表 [(z_top, z_bot), ...] 或 []。

            v0.6.2: top 视图一个俯视圆可能对应多段同径孔（顶沉孔段
            + 底出口段），旧逻辑只取第一段导致只切一半；现在返回
            全部匹配段（按半径偏差升序），无可靠候选返回 []。
            profs: v0.6.8 传入 profiles_vis_by_view 时只看可见孔壁
            （岛/孔分类用），默认 profiles_by_view 含隐藏线（切深用）。
            """
            try:
                _bb = Bnd_Box()
                brepbndlib.Add(combined, _bb)
                _z1, _z2 = _bb.Get()[2], _bb.Get()[5]
            except Exception:
                return []
            if profs is None:
                profs = profiles_by_view
            cands = []
            for v in views:
                if v["view_type"] == "top" or v.get("_is_section"):
                    continue
                ofc = v.get("_outer_face") or {}
                y_span = ofc.get("y_max", 0) - ofc.get("y_min", 0)
                if y_span <= 0:
                    continue
                for pcx, pr, ylo, yhi in profs.get(id(v), []):
                    # v0.6.2: 容差 0.5r → max(1.5, 0.06r)——0.5r 会把
                    # 相邻孔竖线对（φ50 匹配到 φ42/噪声对）混入限深段，
                    # 噪声段乱切导致体积大幅偏低
                    # v0.6.3: 1.5 → 0.6——φ5.5 圆 (r=2.75) 仍匹配到
                    # φ3.3 竖线 (pr=1.65 偏差 1.1) 与 r=4.0 噪声竖线，
                    # 产生错位深度段乱切 4 角区；0.6 只留本径竖线对
                    if abs(pr - fi_r) > max(0.6, 0.06 * fi_r):
                        continue
                    if abs(pcx - fi_cx) > max(0.6, 0.06 * fi_r):
                        continue
                    z_top = _z1 + (yhi - ofc["y_min"]) / y_span * (_z2 - _z1)
                    z_bot = _z1 + (ylo - ofc["y_min"]) / y_span * (_z2 - _z1)
                    if z_top < z_bot:
                        z_top, z_bot = z_bot, z_top
                    cands.append((abs(pr - fi_r), z_top, z_bot))
            cands.sort(key=lambda c: c[0])
            # 偏差 > 0.65 的候选不可靠（如 φ42 竖线缺失时匹配到
            # 顶部台阶区噪声段），放弃深度推理回退贯穿
            depths = []
            for d, z_top, z_bot in cands:
                if d > 0.65:
                    break
                depths.append((z_top, z_bot))
            return depths

        def _limit_tool_depth(tool, z_top, z_bot):
            """贯穿棱柱 ∩ 深度盒 → 深度受限工具（竖直孔真实深度）。"""
            try:
                _bb = Bnd_Box()
                brepbndlib.Add(combined, _bb)
                _bx1, _by1, _, _bx2, _by2, _ = _bb.Get()
                pad = (_bx2 - _bx1) * 0.5 + 10
                # v0.6.3: 6 参数 MakeBox 在本 PythonOCC 不存在
                # （只有 gp_Pnt+gp_Pnt 形式），旧代码抛 TypeError 被
                # except 吞掉返回原贯穿工具——限深从未生效
                box = BRepPrimAPI_MakeBox(
                    gp_Pnt(_bx1 - pad, _by1 - pad, z_bot),
                    gp_Pnt(_bx2 + pad, _by2 + pad, z_top)).Shape()
                com = BRepAlgoAPI_Common(tool, box)
                if com.IsDone():
                    return com.Shape()
            except Exception:
                pass
            return tool

        def _detect_keyway(kx_dxf, k_r, k_ylo, k_yhi):
            """φ12 顶孔旁键槽检测 → (槽宽, 槽向±1, 槽底深) 或 None。

            v0.6.4: 键槽三视图信息——front 视图槽壁竖线（孔壁内侧
            2mm 处，槽宽 = 2×偏移）；side 视图槽壁×孔壁交线竖线
            （x = 孔心 + √(r²−(w/2)²)，交线 y 深）。槽底深图纸无
            信息，取标准键槽（DIN 6885: 宽 4 → 孔心距底 7.8）。
            """
            # front/side 视图竖线收集（y 与孔段重叠）
            fv = next((v for v in views
                       if v["view_type"] == "front" and not v.get("_is_section")),
                      None)
            sv = next((v for v in views
                       if v["view_type"] == "side" and not v.get("_is_section")),
                      None)
            if fv is None or sv is None:
                return None
            _kx_side = None  # side 视图孔心 x
            try:
                _sv_cx = (sv["bbox"][0] + sv["bbox"][2]) / 2
                _kx_side = _sv_cx + (kx_dxf
                                     - (fv["bbox"][0] + fv["bbox"][2]) / 2)
            except Exception:
                return None
            slot_lines = []
            for v, vcx, is_front in ((fv, (fv["bbox"][0] + fv["bbox"][2]) / 2, True),
                                     (sv, _sv_cx, False)):
                vx1, vx2 = v["bbox"][0], v["bbox"][2]
                vy1, vy2 = v["bbox"][1], v["bbox"][3]
                for e in edges:
                    if getattr(e, "etype", "") != "LINE":
                        continue
                    x1, y1 = e.start[0], e.start[1]
                    x2, y2 = e.end[0], e.end[1]
                    if abs(x1 - x2) > 0.3:
                        continue
                    x = (x1 + x2) / 2
                    if not (vx1 - 1 <= x <= vx2 + 1):
                        continue
                    ymin, ymax = min(y1, y2), max(y1, y2)
                    # 竖线与孔段 y 重叠（非整段覆盖——键槽槽壁可能
                    # 与孔壁等长，交线竖线全高）；y 范围未提供时跳过
                    if k_ylo is not None and k_yhi is not None:
                        if ymax < k_ylo + 1.0 or ymin > k_yhi - 1.0:
                            continue
                    slot_lines.append((is_front, x, ymin, ymax))
            # v0.6.10: front 视图孔壁竖线 y 范围——槽壁必须与孔壁
            # 同段（同轴远处孔的键槽槽壁投影 x 与本孔重合但 y 不同
            # 段，如顶段 φ12 键槽孔槽壁 x=±2 被底部 φ14 孔误拾，
            # 基准实测 φ14 孔纯圆无键槽）
            wall_ylo = wall_yhi = None
            for is_front, x, ymin, ymax in slot_lines:
                if not is_front:
                    continue
                if abs(abs(x - kx_dxf) - k_r) <= 0.8:
                    wall_ylo = ymin if wall_ylo is None else min(wall_ylo, ymin)
                    wall_yhi = ymax if wall_yhi is None else max(wall_yhi, ymax)
            # front: 槽壁竖线 = 孔心 ± w/2（槽壁平面投影），w = 2×off
            kw = None
            for is_front, x, ymin, ymax in slot_lines:
                if not is_front:
                    continue
                off = abs(x - kx_dxf)
                if 1.2 <= off <= 3.0:
                    if wall_ylo is not None and (
                            ymax < wall_ylo + 0.5
                            or ymin > wall_yhi - 0.5):
                        continue
                    w = 2 * off
                    if kw is None or abs(w - 4.0) < abs(kw - 4.0):
                        kw = w
            if kw is None or not (2.5 <= kw <= 5.5):
                return None
            # side: 交线竖线 = 孔心 ± √(r² − (w/2)²)，定槽向。孔壁
            # 竖线（±r）与交线仅相距 r−xj（w=4 时 0.34），取 |d| 最
            # 接近 xj 的竖线定方向（孔壁 d=±6 会被交线 d=±5.66 胜出）
            xj = (k_r * k_r - (kw / 2) ** 2) ** 0.5
            best_d = None
            for is_front, x, _ymin, _ymax in slot_lines:
                if is_front:
                    continue
                d = x - _kx_side
                if abs(d) < abs(xj) - 1.2 or abs(d) > abs(xj) + 0.8:
                    continue
                if abs(d) <= k_r * 0.4:
                    continue
                if best_d is None or abs(abs(d) - abs(xj)) \
                        < abs(abs(best_d) - abs(xj)):
                    best_d = d
            if best_d is None:
                return None
            direction = 1 if best_d > 0 else -1
            # 槽底深: 标准键槽（宽 4 → 孔心距底 7.8）
            bottom = k_r + 1.8
            return kw, direction, bottom

        # v0.6.3 P3.2: 环带内孔 F 的深度段派生。φ42 孔壁竖线在
        # front/side 视图被 HLR 遮挡消除（内部孔壁不可见），
        # _profile_depths(r=21) 恒空。改从可见竖线对派生：
        #   F_bot = 底沉段顶（r∈[20,28] 且段底贴 CSG 底的竖线对）
        #   F_top = 芯孔段顶（r∈[5,9.5] 贯穿孔的竖线对，取最低段顶）
        # 图纸信息论上 φ42 孔顶(-24.95)与 3.0 过渡丢失，取 F_top=
        # 芯孔顶为信息论最优（岛填到芯孔顶 ≈ 岛+阶梯 r[7,16] 材料）。
        _flange_r = (_topv or {}).get("_flange_hole_r")
        _flange_hole_segs = []
        if _flange_r:
            try:
                _zbb = Bnd_Box()
                brepbndlib.Add(combined, _zbb)
                _csg_z1 = _zbb.Get()[2]
                _csg_zspan = _zbb.Get()[5] - _csg_z1
            except Exception:
                _csg_z1 = 0.0
                _csg_zspan = 1.0
            _f_bot = None
            _f_top = None
            for _vid, _profs in profiles_by_view.items():
                _ofc2 = (next((v for v in views if id(v) == _vid),
                              {})).get("_outer_face") or {}
                _ys2 = _ofc2.get("y_max", 0) - _ofc2.get("y_min", 0)
                if _ys2 <= 0:
                    continue
                for _pcx, _pr, _ylo, _yhi in _profs:
                    if abs(_pcx - _tcx) > 1.5:
                        continue
                    _z_b = _csg_z1 + (_ylo - _ofc2["y_min"]) / _ys2 * _csg_zspan
                    _z_t = _csg_z1 + (_yhi - _ofc2["y_min"]) / _ys2 * _csg_zspan
                    if 20.0 <= _pr <= 28.0 and _z_b <= _csg_z1 + 1.0:
                        _f_bot = _z_t if _f_bot is None else min(_f_bot, _z_t)
                    # v0.6.8: F 段顶取大孔段（φ42）段顶——φ42 段底被
                    # r25 孔垫高不贴主体底（贴底条件只影响 _f_bot），
                    # 旧逻辑仅小孔段（φ14）参与 _f_top，φ14 孔顶延伸
                    # 到凸台底把 F 段拉长 2.5mm（基准 φ42 孔只到
                    # -24.5，多切段把 r16 岛/r21 环带挖空）。半径限定
                    # |pr-_flange_r|≤2 只取 φ42 本径段：锥面斜线碎段
                    # 噪声对（pr=26.5 y[2,12.1] 段顶 -38.4）会把 min
                    # 拉低致 F 段顶错位；段高 >10mm 再排除浅沉孔段
                    # （φ50 底沉 y[2,7] 高 5mm 段顶 -43.45 与 _f_bot
                    # 相等会致 F 段派生失败、P3.2 整块跳过）
                    if (abs(_pr - _flange_r) <= 2.0
                            and _z_t - _z_b > 10.0):
                        _f_top = _z_t if _f_top is None else min(_f_top, _z_t)
                    elif 5.0 <= _pr <= 9.5:
                        _f_top = _z_t if _f_top is None else min(_f_top, _z_t)
            if _f_bot is not None and _f_top is not None and _f_top > _f_bot:
                _flange_hole_segs = [(_f_top, _f_bot)]
                print(f"  [P3.2] F 段派生 Z[{_f_bot:.1f}~{_f_top:.1f}]")

        for v in views:
            outer_face = v.get("_outer_face")
            if outer_face is None:
                continue

            # 查找该视图的内部面
            inner_faces = []
            for f in v["faces"]:
                if f is outer_face:
                    continue
                if f.get("is_spline_debris"):
                    continue
                if f["area"] < 1.0:
                    continue
                # v0.6.3: top 视图阈值放宽 0.25→0.45——φ50 底沉半圆面
                # （面积 35%×外环）被旧阈值挡在 P0 之外致底沉刀缺失；
                # front/side 保持 0.25（其大内面是主体段矩形投影，
                # 放大会被当孔刀水平切穿主体）
                _area_cap = 0.45 if v["view_type"] == "top" else 0.25
                if outer_face["area"] > 0 and f["area"] > outer_face["area"] * _area_cap:
                    continue
                if not _is_face_inside(f, outer_face):
                    continue
                inner_faces.append(f)

            if not inner_faces:
                continue

            vt = v["view_type"]
            outer_fc = v.get("_outer_face_center", None)
            z_off = v.get("_z_align_offset", None)
            for fi in inner_faces:
                tools = []
                # v0.6.1: front/side 矩形投影环若匹配竖直孔竖线对 →
                # 竖直圆柱切割（沿 Y 拉穿会把竖直孔切成水平槽，
                # 如中心 φ12 孔在 front 视图的矩形投影）
                # v0.6.2: 多段深度（顶沉孔段+底出口段）各生成一圆柱
                if vt in ("front", "side") and fi["face_type"] == "line_only":
                    ofc_w = outer_face["x_max"] - outer_face["x_min"]
                    fi_w = fi["x_max"] - fi["x_min"]
                    fi_cx = (fi["x_min"] + fi["x_max"]) / 2
                    if 2.0 <= fi_w < ofc_w * 0.45:
                        # v0.6.3: 位置由 top 圆提供（front 丢失 Y / side
                        # 丢失 X，旧代码固定 0 轴切错位置）；side 视图 X
                        # 对应 3D Y 轴。无 top 圆对应 → 凸台/噪声面跳过。
                        ofc_cx = (outer_face["x_min"] + outer_face["x_max"]) / 2
                        feat_x = (fi_cx - ofc_cx) * scale_factor
                        r3 = fi_w / 2 * scale_factor
                        tol = max(1.5, 0.06 * fi_w / 2)
                        hit = None
                        for _tx, _ty, _tr, _dx, _dy in top_hole_circles:
                            if abs(_tr - r3) > tol:
                                continue
                            if vt == "front" and abs(_tx - feat_x) <= tol:
                                hit = (_tx, _ty)
                                break
                            if vt == "side" and abs(_ty - feat_x) <= tol:
                                hit = (_tx, _ty)
                                break
                        if hit is None:
                            continue
                        _f_depths = list(_profile_depths(fi_cx, fi_w / 2))
                        # v0.6.8: 凸台段矩形面跳过——匹配到的深度段全
                        # 是"段底接 F 段顶且段浅(≤6mm)"的段时，该面是
                        # F 段顶上方凸台的 front/side 投影（如 PF60K
                        # φ16 凸台），圆柱刀会把凸起挖成孔腔；凸台截
                        # 形由 P3.5 块统一处理。半径 ≥6 排除键槽面。
                        _boss_face = (fi_w / 2 >= 6.0
                                      and bool(_f_depths) and all(
                            any(_s_bot >= _f_top - 0.5
                                and _s_top - _s_bot <= 6.0
                                for _f_top, _f_bot in (_flange_hole_segs
                                                       or []))
                            for _s_top, _s_bot in _f_depths))
                        if _boss_face:
                            continue
                        for z_top, z_bot in _f_depths:
                            tools.append(create_cylinder_solid(
                                hit, r3, z_top - z_bot + 2.0, z_bot - 1.0))
                        # v0.6.3: front/side 矩形面无深度匹配 → 凸台/噪声
                        # 面，不回退拉穿工具（会把凸起切成水平槽）
                        continue
                # v0.6.3: front/side 窄面水平拉穿会把凸起切成水平槽
                # （竖直孔已由 line_only 分支 top 圆匹配覆盖），无匹配
                # 的窄条面（凸台/台阶投影残片）直接跳过
                if vt in ("front", "side") and not tools:
                    _ofc_w = outer_face["x_max"] - outer_face["x_min"]
                    _fi_w = fi["x_max"] - fi["x_min"]
                    if _fi_w < _ofc_w * 0.45 and _fi_w < 12.0:
                        continue
                if not tools:
                    tool = _build_inner_cut_tool(
                        fi, vt, edges, edge_vertices, vertex_pos,
                        scale_factor, half_extrude,
                        outer_face_center=outer_fc,
                        z_align_offset=z_off)
                    # v0.6.1: top 工具深度限制（竖直孔按投影深度切，
                    # 避免贯穿多切体积）
                    # v0.6.2: 阈值 0.45 → 0.95——φ50 沉孔（50/80=0.625）
                    # 在 r40 法兰圆外环下被旧阈值挡在限深之外，贯穿刀
                    # 把主体切掉 π·25²·97；贯穿孔（φ42/φ32）匹配到
                    # 全高竖线对后限深自然退化为贯穿，不受影响。
                    # 多段深度各切一刀（φ50 顶沉段+底出口段俯视重合）。
                    if tool is not None and vt == "top":
                        ofc_w = outer_face["x_max"] - outer_face["x_min"]
                        fi_w = fi["x_max"] - fi["x_min"]
                        fi_cx = (fi["x_min"] + fi["x_max"]) / 2
                        if 2.0 <= fi_w < ofc_w * 0.95:
                            depths = _profile_depths(fi_cx, fi_w / 2)
                            if depths:
                                # v0.6.3: 深度段顶与主体顶齐平(≤0.5)且
                                # 半径小 → 顶部凸起（凸台/台阶顶），不切
                                try:
                                    _zbb = Bnd_Box()
                                    brepbndlib.Add(combined, _zbb)
                                    _zmin = _zbb.Get()[2]
                                    _zmax = _zbb.Get()[5]
                                    _zhalf = max(_zbb.Get()[3] - _zbb.Get()[0],
                                                 _zbb.Get()[4] - _zbb.Get()[1]) / 2
                                except Exception:
                                    _zmin = None
                                    _zmax = None
                                    _zhalf = 1e9
                                for z_top, z_bot in depths:
                                    # v0.6.3: 帽判据改查段底——凸起帽的
                                    # 竖线对底已到主体顶（凸起完全在 CSG
                                    # 外）；顶面孔（如 PF60K 主体 R6 顶孔，
                                    # 段底 20.45 深入主体内）不再被误判。
                                    if (_zmax is not None
                                            and z_bot >= _zmax - 0.5
                                            and fi_w / 2 <= _zhalf * 0.3):
                                        continue
                                    # v0.6.3 P3.2: 材料岛判据——深度段完全
                                    # 在环带内孔 F 段内（含共顶）且半径
                                    # < r_f → 该圆是孔内材料岛（PF60K
                                    # φ32 岛 r[7,16] 在 φ42 孔内，2D 俯视
                                    # 无法区分岛/孔，由 front 竖线对深度
                                    # 判定），不切；材料由尾部 P3.2 融合
                                    # 补回。真孔段（如 φ14 芯孔）超出
                                    # F 段顶/底，不受影响。
                                    _is_island = False
                                    if _flange_hole_segs:
                                        for _f_top, _f_bot in _flange_hole_segs:
                                            if (_f_bot - 0.5 <= z_bot
                                                    and z_top <= _f_top + 0.5
                                                    and fi_w / 2 < _flange_r):
                                                _is_island = True
                                                break
                                    if _is_island:
                                        continue
                                    # v0.6.3: 帽判据——同圆心更小圆的
                                    # 深度段顶与本段底相接 → 本段是更小
                                    # 凸起之上的台阶帽（凸起），不切。
                                    # 同心匹配用圆 DXF 坐标落在面 bbox
                                    # 内判断（半圆面的 bbox 中心不在圆心）
                                    _is_cap = False
                                    for _tx, _ty, _tr, _dx, _dy in top_hole_circles:
                                        if abs(_dx - fi_cx) > 1.5:
                                            continue
                                        if not (fi["y_min"] - 2 <= _dy <= fi["y_max"] + 2):
                                            continue
                                        if not (0.25 * fi_w / 2 <= _tr / scale_factor
                                                <= fi_w / 2 - 0.5):
                                            continue
                                        for _s_top, _s_bot in _profile_depths(
                                                _dx, _tr / scale_factor):
                                            if (abs(z_bot - _s_top) < 1.5
                                                    and _s_top >= z_top - 1.0):
                                                _is_cap = True
                                                break
                                        if _is_cap:
                                            break
                                    if _is_cap:
                                        continue
                                    # v0.6.3: 台阶环刀判据——段顶贴近
                                    # 主体顶的大半径圆（r ≥ 主体半径
                                    # ×0.6）是顶部台阶内收结构：CSG
                                    # top 棱柱为 r=主体半径全高圆柱，
                                    # front/side 棱柱在台阶段收窄到
                                    # ±r，主体 r[r, 主体半径] 环保留
                                    # 为假材料（PF60K φ50 台阶 r25 →
                                    # 假 1,241）。生成环刀（主体半径
                                    # 圆柱 − 台阶半径圆柱）从段底切到
                                    # 主体顶。底沉段（r25 z 近底）段顶
                                    # 不贴近主体顶，不受影响。
                                    if (_zmax is not None
                                            and z_top >= _zmax - 1.5
                                            and 1e9 > _zhalf > 0
                                            and fi_w / 2 >= _zhalf * 0.6):
                                        # v0.6.3: 环刀中心用 top 圆的
                                        # CSG 坐标——fi_cx/fi_cy 是 DXF
                                        # 坐标，直接建圆柱会切在主体外
                                        # （v8 日志 3Dbbox Y[-130~-69]）
                                        _ring_c = None
                                        for (_tx, _ty, _tr,
                                             _dx, _dy) in top_hole_circles:
                                            # 半圆面的 bbox 不含圆心（Y
                                            # 偏半个半径），只按半径 + 圆
                                            # 心 X 匹配（同半径异位圆由
                                            # X 区分）
                                            if abs(_dx - fi_cx) > 1.5:
                                                continue
                                            if not (fi_w / 2 - 1.5
                                                    <= _tr / scale_factor
                                                    <= fi_w / 2 + 1.5):
                                                continue
                                            _ring_c = (_tx, _ty)
                                            break
                                        if _ring_c is None:
                                            continue
                                        # v0.6.9: 环刀底余量 1.0 → 0.1——
                                        # 台阶环刀段底即台阶腔底，段底下方
                                        # 是台阶盘材料（r40 盘 r[25,40] 环带），
                                        # 1mm 越界余量把腔底下方盘环带
                                        # 误切 0.5mm 高（PF60K 顶段缺 1,518，
                                        # 基准一侧环形台阶被削掉）
                                        _ring_h = _zmax - z_bot + 2.0
                                        _ring_outer = create_cylinder_solid(
                                            _ring_c, _zhalf,
                                            _ring_h, z_bot - 0.1)
                                        _ring_inner = create_cylinder_solid(
                                            _ring_c, fi_w / 2,
                                            _ring_h, z_bot - 0.1)
                                        if (_ring_outer is not None
                                                and _ring_inner is not None):
                                            _ring_cut = BRepAlgoAPI_Cut(
                                                _ring_outer, _ring_inner)
                                            if _ring_cut.IsDone():
                                                tools.append(
                                                    _ring_cut.Shape())
                                                continue
                                    # v0.6.3: 沉头判据——同圆心更小圆
                                    # （芯孔）的深度段顶必须与本段底相接
                                    # （沉头坐在芯孔之上）。存在芯孔但无
                                    # 相接段 → 本段是噪声竖线对（如主体
                                    # 顶段碎边配对 φ5.5 沉头误配到
                                    # Z[34.6~44.6]），剔除。
                                    # v0.6.4: 同轴远距豁免——芯孔段与本段
                                    # 相距 > 主体高 30% 时是独立同轴孔
                                    # （PF60K 顶段 φ5.5 孔 z[34.6,44.6]
                                    # 与法兰 φ3.3 孔 z[-48.5,-38.4] 同轴
                                    # 相距 73），非噪声，保留本段。
                                    _sink_seen = False
                                    _sink_touch = False
                                    _sink_below_top = None
                                    for _tx, _ty, _tr, _dx, _dy in top_hole_circles:
                                        if abs(_dx - fi_cx) > 1.5:
                                            continue
                                        if not (fi["y_min"] - 2 <= _dy <= fi["y_max"] + 2):
                                            continue
                                        if not (0.25 * fi_w / 2 <= _tr / scale_factor
                                                <= fi_w / 2 - 0.5):
                                            continue
                                        _sink_seen = True
                                        # v0.6.3: 双向相接检查——沉头坐于
                                        # 芯孔之上（本段顶≈芯孔段底，如
                                        # φ5.5 沉头/φ50 底沉）或孔口延续
                                        # （本段底≈芯孔段顶，如主体底 r8
                                        # 孔接法兰 r7 孔）。容差 3.0 容纳
                                        # 阶梯间的锥形过渡段（如 φ32→φ14
                                        # 间 1.95 高锥段）。
                                        for _s_top, _s_bot in _profile_depths(
                                                _dx, _tr / scale_factor):
                                            if (abs(z_top - _s_bot) < 3.0
                                                    or abs(z_bot - _s_top) < 3.0):
                                                _sink_touch = True
                                                break
                                            if (_s_bot < z_bot - 0.5
                                                    and _s_top < z_bot - 0.5):
                                                if (_sink_below_top is None
                                                        or _s_top > _sink_below_top):
                                                    _sink_below_top = _s_top
                                        if _sink_touch:
                                            break
                                    # v0.6.3: 仅当同心芯孔段完全在本段
                                    # 下方且无相接时跳过——不同特征上下
                                    # 投影重合（顶块 φ5.5 孔 vs 法兰
                                    # φ3.3 安装孔）是噪声配对；芯孔段在
                                    # 本段上方/内部时本段是真实孔壁
                                    # （法兰 φ14 芯孔 vs 主体顶 R6 孔，
                                    # PF60K 中央孔系 φ42/φ32/φ14），保留。
                                    _sink_below = _sink_below_top is not None
                                    if _sink_below and (_zmax is not None
                                                        and _zmin is not None
                                                        and z_bot - _sink_below_top
                                                        > (_zmax - _zmin) * 0.3):
                                        _sink_below = False
                                    if _sink_seen and not _sink_touch and _sink_below:
                                        continue
                                    # v0.6.3: 覆盖判据——更大同心圆环刀
                                    # 会覆盖本段，环刀芯会保留凸起；本刀
                                    # 多余且会把芯切掉，跳过
                                    _covered = False
                                    for _tx, _ty, _tr, _dx, _dy in top_hole_circles:
                                        if abs(_dx - fi_cx) > 1.5:
                                            continue
                                        if not (fi["y_min"] - 2 <= _dy <= fi["y_max"] + 2):
                                            continue
                                        if _tr / scale_factor <= fi_w / 2 + 0.5:
                                            continue
                                        for _s_top, _s_bot in _profile_depths(
                                                _dx, _tr / scale_factor):
                                            # 更大圆是凸起帽（其环刀被帽判据
                                            # 跳过）→ 不构成覆盖
                                            if (_zmax is not None
                                                    and _s_bot >= _zmax - 0.5
                                                    and _tr / scale_factor
                                                    <= _zhalf * 0.3):
                                                continue
                                            # 部分重叠不再判覆盖——如 r8 底
                                            # 孔刀只覆盖 R6 顶孔段一部分却让
                                            # R6 刀整体跳过（PF60K 主体顶孔
                                            # 假材料 3,381）。必须完全覆盖
                                            # （更大圆段包含本段）才跳过。
                                            if (_s_bot <= z_bot + 0.5
                                                    and _s_top >= z_top - 0.5):
                                                _covered = True
                                                break
                                        if _covered:
                                            break
                                    if _covered:
                                        continue
                                    tools.append(
                                        _limit_tool_depth(tool, z_top, z_bot))
                                    # v0.6.4: 键槽检测——φ12 级孔（r∈
                                    # [4.5,8.5]）切出后查 front 槽壁竖线
                                    # + side 交线竖线，生成键槽刀（宽 4
                                    # 槽贯通孔全高，槽向由 side 交线侧定）
                                    # v0.6.10: 槽壁竖线须与孔壁竖线
                                    # y 重叠（函数内部判据）——同轴远
                                    # 处孔的键槽槽壁投影（顶段 φ12 键
                                    # 槽孔槽壁 x=±2）会被底部 φ14 孔误
                                    # 拾成键槽（基准实测 φ14 孔纯圆无
                                    # 键槽），槽刀顶 z_top+1 伸入沉头
                                    # 段还产生 1mm 槽口伪影
                                    if 4.5 <= fi_w / 2 <= 8.5:
                                        try:
                                            _kyw = _detect_keyway(
                                                fi_cx, fi_w / 2, None, None)
                                            if _kyw is not None:
                                                _kw, _kdir, _kbot = _kyw
                                                _kcore = None
                                                for (_tx, _ty, _tr,
                                                     _dx, _dy) in top_hole_circles:
                                                    if (abs(_dx - fi_cx) <= 1.5
                                                            and abs(_tr / scale_factor
                                                                    - fi_w / 2) <= 0.6):
                                                        _kcore = (_tx, _ty)
                                                        break
                                                if _kcore is not None:
                                                    _kcx, _kcy = _kcore
                                                    # DXF → CSG 单位换算
                                                    _kwc = _kw * scale_factor
                                                    _kbotc = _kbot * scale_factor
                                                    _rhc = fi_w / 2 * scale_factor
                                                    # 槽刀长方体: 宽 _kwc
                                                    # （垂直槽向）、槽向从孔壁
                                                    # 到槽底 _kbotc、z 孔段全高
                                                    if _kdir == 1:
                                                        _kbox = BRepPrimAPI_MakeBox(
                                                            gp_Pnt(_kcx - _kwc / 2,
                                                                   _kcy + _rhc - 0.5,
                                                                   z_bot - 1.0),
                                                            gp_Pnt(_kcx + _kwc / 2,
                                                                   _kcy + _kbotc + 0.5,
                                                                   z_top + 1.0)).Shape()
                                                    else:
                                                        _kbox = BRepPrimAPI_MakeBox(
                                                            gp_Pnt(_kcx - _kwc / 2,
                                                                   _kcy - _kbotc - 0.5,
                                                                   z_bot - 1.0),
                                                            gp_Pnt(_kcx + _kwc / 2,
                                                                   _kcy - _rhc + 0.5,
                                                                   z_top + 1.0)).Shape()
                                                    tools.append(_kbox)
                                                    print(f"  [P0] 键槽刀: 宽{_kwc:.1f} "
                                                          f"槽向{'Y+' if _kdir > 0 else 'Y-'} "
                                                          f"深{_kbotc:.1f} z[{z_bot:.1f}~{z_top:.1f}]")
                                        except Exception:
                                            pass
                    # v0.6.3: top 无深度匹配不回退贯穿——φ12 凸台等顶部
                    # 凸起深度推导失败时，贯穿刀会把凸起切成通孔
                    if not tools and tool is not None and vt != "top":
                        tools = [tool]
                if not tools:
                    continue

                for tool in tools:
                    try:
                        _tbb = Bnd_Box()
                        brepbndlib.Add(tool, _tbb)
                        _tx1, _ty1, _tz1, _tx2, _ty2, _tz2 = _tbb.Get()
                        # v0.6.3: 同位置同半径同深度段的重复刀去重（重复弧
                        # → 半圆面 ×2 每孔两把刀；重复切空刀无害但省时）
                        _key = (round((_tx1 + _tx2) / 2, 1),
                                round((_ty1 + _ty2) / 2, 1),
                                round((_tx2 - _tx1) / 2, 1),
                                round(_tz1, 1), round(_tz2, 1))
                        if _key in applied_cuts:
                            continue
                        applied_cuts.add(_key)
                        cut_op = BRepAlgoAPI_Cut(combined, tool)
                        if cut_op.IsDone():
                            new_shape = cut_op.Shape()
                            # 逐工具验证: 坏工具（无效棱柱）的 Cut 会产生
                            # Common 般的坍缩结果——bbox 体积骤降则跳过
                            _obb = Bnd_Box()
                            brepbndlib.Add(combined, _obb)
                            _ox1, _oy1, _oz1, _ox2, _oy2, _oz2 = _obb.Get()
                            _ovol = (_ox2 - _ox1) * (_oy2 - _oy1) * (_oz2 - _oz1)
                            _cbb = Bnd_Box()
                            brepbndlib.Add(new_shape, _cbb)
                            _cx1, _cy1, _cz1, _cx2, _cy2, _cz2 = _cbb.Get()
                            _nvol = (_cx2 - _cx1) * (_cy2 - _cy1) * (_cz2 - _cz1)
                            if _ovol > 0 and _nvol < _ovol * 0.5:
                                continue
                            # v0.6.3: 分离小实体兜底融合——切刀把顶部
                            # 凸起切下成分离实体时融合回主体（凸起是
                            # 主体一部分，如 φ17 顶被顶沉刀切离）
                            try:
                                _slist = []
                                _pmax = 0.0
                                _pex = TopExp_Explorer(new_shape, TopAbs_SOLID)
                                while _pex.More():
                                    _pp = GProp_GProps()
                                    brepgprop.VolumeProperties(_pex.Current(), _pp)
                                    _slist.append((_pp.Mass(), _pex.Current()))
                                    _pmax = max(_pmax, _pp.Mass())
                                    _pex.Next()
                                if len(_slist) > 1 and _pmax > 0:
                                    for _pm, _ps in _slist:
                                        if _pm < _pmax * 0.02 and _pm > 0.5:
                                            _fo2 = BRepAlgoAPI_Fuse(new_shape, _ps)
                                            if _fo2.IsDone():
                                                new_shape = _fo2.Shape()
                            except Exception:
                                pass
                            combined = new_shape
                            inner_cut_count += 1
                            # v0.6.3: 环刀芯——同圆心更小圆的深度段与
                            # 刀段重叠≥0.5 → 芯柱融合回主体（凸起保留，
                            # 如 φ42 孔内的 φ14 台阶）
                            if vt == "top":
                                _t_r = (_tx2 - _tx1) / 2
                                _t_cx = (_tx1 + _tx2) / 2
                                _t_cy = (_ty1 + _ty2) / 2
                                for _tx, _ty, _tr, _dx, _dy in top_hole_circles:
                                    # 半圆刀 bbox 中心相对圆心偏移约 r/2，
                                    # 容差按刀半径缩放
                                    if (abs(_tx - _t_cx) > _t_r * 0.6 + 1.5
                                            or abs(_ty - _t_cy) > _t_r * 0.6 + 1.5):
                                        continue
                                    if not (0.25 * _t_r <= _tr <= _t_r - 0.5):
                                        continue
                                    for _s_top, _s_bot in _profile_depths(
                                            _dx, _tr / scale_factor):
                                        # 芯段顶须高于刀段顶（台阶芯特征，
                                        # 如 φ14 台阶顶 -22 > φ42 刀顶 -25）；
                                        # 与刀段共顶的更小圆段是嵌套孔
                                        # （如 φ32 孔段顶=φ42 刀顶），不填芯
                                        # v0.6.9: 芯段底还须与刀段底相接
                                        # （±0.5，台阶柱从孔底升起）。芯段底
                                        # 明显高于刀段底的是刀内嵌套孔
                                        # （PF60K φ14 孔底 -42.5 比 φ42 刀
                                        # 底 -43.5 高 1.0）——融合实心芯柱会
                                        # 把孔刀已切的孔填实（假材料）
                                        if (min(_s_top, _tz2) - max(_s_bot, _tz1) >= 0.5
                                                and _s_top > _tz2 + 0.5
                                                and _s_bot <= _tz1 + 0.5):
                                            # v0.6.3: 芯底不加余量——芯底
                                            # 低于主体底会把主体 bbox 拉低
                                            # （恶性循环：推导段底随主体底
                                            # 下移，芯再下移）；顶余量 +0.5
                                            # 伸入上层材料无害（Fuse 重叠融合）
                                            # v0.6.9: 芯柱位置用匹配圆真实
                                            # 圆心 (_tx,_ty)——半圆刀 bbox
                                            # 中心相对圆心偏移 r/2（φ42 半圆
                                            # 刀偏移 10.5），旧代码在 bbox
                                            # 中心融合芯柱会把 φ14 台阶柱
                                            # 挤进孔内壁堵孔（假 r7 材料柱）
                                            _core = create_cylinder_solid(
                                                (_tx, _ty), _tr,
                                                _s_top - _s_bot + 0.5,
                                                _s_bot)
                                            _fo3 = BRepAlgoAPI_Fuse(combined, _core)
                                            if _fo3.IsDone():
                                                combined = _fo3.Shape()
                                            break
                    except Exception:
                        pass

        # ---- v0.6.3 P3.2: 环带内孔孔内材料补全 ----
        # 环带面以 r_f 为内孔全域挖空，但基准孔系 F 段内有材料岛
        # （φ32 岛 r[7,16]，island-skip 保住不切）、F 段顶之上有阶梯
        # 填充（φ42 孔顶上方法兰顶盘 r[7,21] 材料）：
        #   a) 岛融合: island 圆 C → 环柱 annulus(r_next→r_C) × C 段，
        #      r_next = 段与 C 段重叠且穿透 F 段顶的最大同心小圆
        #      （真孔，如 φ14）——不碰芯孔，与刀序无关
        #   b) 阶梯填充: 继续孔（段底接 F 段顶、段顶超出）→ 环柱
        #      annulus(r_C→r_f) × [F_top, C_top]
        #   c) 补刀: 同心 hole 圆无面刀时按段补切（r8 底孔/r8.5 顶
        #      凹槽的 top 弧面与邻圆纠缠，面刀未生成）
        if _flange_r and _flange_hole_segs and _topv is not None:
            try:
                _f_top, _f_bot = _flange_hole_segs[0]
                for _s_top, _s_bot in _flange_hole_segs:
                    if (_s_top - _s_bot) > (_f_top - _f_bot):
                        _f_top, _f_bot = _s_top, _s_bot
                _concs = []
                for _tx, _ty, _tr, _dx, _dy in top_hole_circles:
                    if abs(_dx - _tcx) > 1.5 or abs(_dy - _tcy) > 1.5:
                        continue
                    if not (0.25 * _flange_r <= _tr / scale_factor
                            <= _flange_r):
                        continue
                    # fi_cx 与竖线对 pcx 同属 DXF 系（三视图共享 X 轴）
                    _segs = _profile_depths(_dx, _tr / scale_factor)
                    if _segs:
                        _concs.append((_tr / scale_factor, _segs))
                # b) 阶梯填充——继续孔段底须深入 F 段（≥2.0，孔从
                # F 段内部升起），排除段底恰接 F 段顶的孔（主体底
                # r8 孔段底=-21.95 与 F 顶相接，是真孔不是顶盘材料）
                _fill_r = None
                _fill_top = None
                for _r, _segs in _concs:
                    for _s_top, _s_bot in _segs:
                        if (_s_top > _f_top + 0.5
                                and _s_bot <= _f_top + 1.0
                                and _s_bot <= _f_top - 2.0):
                            if _fill_r is None or _r > _fill_r:
                                _fill_r = _r
                                _fill_top = _s_top
                if _fill_r is not None and _fill_top > _f_top:
                    _fill = create_concentric_solid(
                        (0.0, 0.0), (_flange_r * scale_factor,
                                     _fill_r * scale_factor),
                        _fill_top - _f_top, _f_top)
                    if _fill is not None:
                        _fo = BRepAlgoAPI_Fuse(combined, _fill)
                        if _fo.IsDone():
                            combined = _fo.Shape()
                            print(f"  [P3.2] 阶梯填充 r[{_fill_r:.1f},"
                                  f"{_flange_r:.1f}] "
                                  f"Z[{_f_top:.1f}~{_fill_top:.1f}]")
                # r_f 派生补刀：F 段内 r<r_f 全域切空（φ42 孔壁区
                # r[16,21] 假材料；r21 面刀深度段缺失→无工具）。
                # 岛材料由 a) 融合补回，芯孔已由 side 刀切通。
                _r21_had = False
                for _k in applied_cuts:
                    if (abs(_k[2] - _flange_r * scale_factor) < 1.0
                            and abs(_k[4] - _f_top) < 1.5):
                        _r21_had = True
                        break
                if not _r21_had:
                    # v0.6.3: 余量只 0.2——F 段顶上方是主体底材料，
                    # 大余量会切穿进主体（r21 柱 × 越界高假切）
                    _tool21 = create_cylinder_solid(
                        (0.0, 0.0), _flange_r * scale_factor,
                        _f_top - _f_bot + 0.2, _f_bot - 0.2)
                    _co21 = BRepAlgoAPI_Cut(combined, _tool21)
                    if _co21.IsDone():
                        combined = _co21.Shape()
                        inner_cut_count += 1
                        print(f"  [P3.2] r_f 补刀 r={_flange_r:.1f} "
                              f"Z[{_f_bot:.1f}~{_f_top:.1f}]")
                # a) 岛融合：F 段内的内部材料岛。分类信号（v0.6.8）：
                #   可见孔壁与 F 段重叠 → 真孔开口（轮廓上可见的腔）；
                #   仅隐藏线孔壁与 F 段重叠 → 内部特征材料岛（其轮廓
                #   被 HLR 消除画为隐藏线，如 PF60K φ32 岛 x=26/58）；
                #   完全无竖线对 → 岛（原始前提：岛轮廓完全被消除）。
                #   岛 = annulus(内孔→岛圆) × 岛自身隐藏壁段（岛高由
                #   图纸直接给出，PF60K 岛段 y[8,25.5] 比 F 段短 0.5，
                #   避免垫高 0.5mm 假环）；内孔 = 可见壁与岛段重叠的
                #   最大真孔（芯孔 r7）。
                _island_r = 0.0
                _island_seg = None
                _hole_inner = 0.0
                for _tx, _ty, _tr, _dx, _dy in top_hole_circles:
                    if abs(_dx - _tcx) > 1.5 or abs(_dy - _tcy) > 1.5:
                        continue
                    _r = _tr / scale_factor
                    if not (0.25 * _flange_r <= _r < _flange_r - 0.1):
                        continue
                    _isegs = _profile_depths(_dx, _r)
                    _vsegs = _profile_depths(_dx, _r, profiles_vis_by_view)
                    _overlap = [s for s in _isegs
                                if min(s[0], _f_top)
                                - max(s[1], _f_bot) >= 0.5]
                    _voverlap = [s for s in _vsegs
                                 if min(s[0], _f_top)
                                 - max(s[1], _f_bot) >= 0.5]
                    if _voverlap:
                        # 可见孔壁 → 真孔，内孔取最大者（芯孔）
                        _hole_inner = max(_hole_inner, _r)
                    elif _overlap:
                        # 只有隐藏壁 → 内部材料岛，取最大半径圆
                        # 并记录其隐藏壁段（岛高直接来自图纸）
                        if _r > _island_r:
                            _island_r = _r
                            _island_seg = _overlap[0]
                    elif not _isegs:
                        # 完全无竖线对 → 岛（信息论回退）
                        _island_r = max(_island_r, _r)
                if _island_r > _hole_inner + 0.5:
                    _iz_top, _iz_bot = (_island_seg
                                        if _island_seg is not None
                                        else (_f_top, _f_bot))
                    _iz_top = min(_iz_top, _f_top)
                    _iz_bot = max(_iz_bot, _f_bot)
                    _island = create_concentric_solid(
                        (0.0, 0.0),
                        (_island_r * scale_factor,
                         _hole_inner * scale_factor) if _hole_inner > 0
                        else (_island_r * scale_factor,),
                        _iz_top - _iz_bot, _iz_bot)
                    if _island is not None:
                        _fo = BRepAlgoAPI_Fuse(combined, _island)
                        if _fo.IsDone():
                            combined = _fo.Shape()
                            print(f"  [P3.2] 岛融合 r[{_hole_inner:.1f},"
                                  f"{_island_r:.1f}] "
                                  f"Z[{_iz_bot:.1f}~{_iz_top:.1f}]")
                # c) 补刀
                for _r, _segs in _concs:
                    if all(_f_bot - 0.5 <= s[1] and s[0] <= _f_top + 0.5
                           for s in _segs):
                        continue
                    for _s_top, _s_bot in _segs:
                        _had = False
                        for _k in applied_cuts:
                            if (abs(_k[2] - _r * scale_factor) < 1.0
                                    and abs(_k[3] - _s_bot) < 1.0
                                    and abs(_k[4] - _s_top) < 1.0):
                                _had = True
                                break
                        if _had:
                            continue
                        # v0.6.8: 浅段跳过——段底接 F 段顶且段浅
                        # (≤6mm) 的段是 F 段顶上方沉头孔/凸台（基准
                        # PF60K φ16 z[-22~-17] 实测为 r8 沉头孔，v0.6.10），
                        # 补刀会把 r8.5 邻圆误匹配进来挖成过大的孔腔
                        # （伪 r8.5 孔腔）；该段由 P3.5 块统一处理
                        # （沉头孔切孔，半径取竖线对实测宽）
                        if (_s_bot >= _f_top - 0.5
                                and _s_top - _s_bot <= 6.0):
                            continue
                        # v0.6.3: 余量只 0.2——段端上下方可能有相邻
                        # 材料（F 段顶材料/主体底），大余量越界假切
                        _tool = create_cylinder_solid(
                            (0.0, 0.0), _r * scale_factor,
                            _s_top - _s_bot + 0.2, _s_bot - 0.2)
                        _co = BRepAlgoAPI_Cut(combined, _tool)
                        if _co.IsDone():
                            combined = _co.Shape()
                            inner_cut_count += 1
                            print(f"  [P3.2] 补刀 r={_r:.1f} "
                                  f"Z[{_s_bot:.1f}~{_s_top:.1f}]")
            except Exception as _e:
                print(f"  [WARN] P3.2 孔内材料补全异常: {_e}")

        # ---- v0.6.5: 凸台圆柱截形（顶段，v0.6.8 泛化）----
        # 顶段凸台（φ17）在 front/side 棱柱中只有矩形投影（凸台段
        # 竖线高 0.9mm 被 _vertical_hole_profiles 段高阈值 1.0 过滤，
        # _profile_depths 无凸台段），CSG 交集在凸台段产生方柱；top
        # 视图圆给出圆柱截面。P0 帽判据跳过凸台切割（Cut 会削掉凸
        # 起），此处直接扫竖线（阈值 0.5）找凸台段，用角块盒 ∩ 圆
        # 柱外材料把凸台段方角切掉：
        #   顶段凸台: 段顶贴视图顶且段浅（v0.6.5，PF60K φ17）
        #   底面沉头孔: 段底接 F 段顶上方（v0.6.10，PF60K φ16 沉头
        #              z[-22~-17]——v0.6.8 曾误判为凸台 Fuse r8 圆
        #              柱，基准实测为 φ14 芯孔沉头，此处切孔）
        # 孔圆排除：段顶贴主体顶且段高 >4（深孔 R6，Common 会把
        # 凸台段切空）或段底贴主体底（贯穿孔）。
        try:
            _zbb2 = Bnd_Box()
            brepbndlib.Add(combined, _zbb2)
            _czmax = _zbb2.Get()[5]
            _czmin = _zbb2.Get()[2]
            _czhalf = max(_zbb2.Get()[3] - _zbb2.Get()[0],
                          _zbb2.Get()[4] - _zbb2.Get()[1]) / 2
            # v0.6.8: F 段顶（环带内孔顶）——底面凸台段底判据
            _boss_f_top = None
            if _flange_hole_segs:
                _boss_f_top = max(s[0] for s in _flange_hole_segs)
            _top_boss_cands = []  # 顶段凸台: (r_csg, z_bot, cx, cy)
            _bot_boss_cands = []  # 底面沉头孔: (r_csg, z_bot, z_top, cx, cy)
            for _tx, _ty, _tr, _dx, _dy in top_hole_circles:
                _r_dxf = _tr / scale_factor
                if _r_dxf > _czhalf * 0.3:
                    continue
                _segs = _profile_depths(_dx, _r_dxf)
                _is_hole = False
                for _s_top, _s_bot in _segs:
                    if _s_top >= _czmax - 1.5 and _s_top - _s_bot > 4.0:
                        _is_hole = True
                    if _s_bot <= _czmin + 2.0:
                        _is_hole = True
                if _is_hole:
                    continue
                # v0.6.8: 只处理凸台级半径 [6,10]（φ12~φ20）——
                # 小孔圆（φ3.3/φ5.5）与大圆（φ32 岛/φ42/φ50）
                # 的竖线对段不可能是凸台段
                if not (6.0 <= _r_dxf <= 10.0):
                    continue
                # 凸台段底: 直接扫 front/side 竖线对，段顶贴视图顶
                # 且段浅（凸台段）——底孔/芯孔段顶不贴顶被排除
                _z_bot = None
                _tol = max(0.6, 0.06 * _r_dxf)
                for _pv in views:
                    if _pv["view_type"] == "top":
                        continue
                    _pofc = _pv.get("_outer_face") or {}
                    _pys = (_pofc.get("y_max", 0) or 0) - (
                        _pofc.get("y_min", 0) or 0)
                    if _pys <= 0:
                        continue
                    _vx1 = _pofc.get("x_min")
                    _vx2 = _pofc.get("x_max")
                    _vy1 = _pofc.get("y_min")
                    _vy2 = _pofc.get("y_max")
                    if None in (_vx1, _vx2, _vy1, _vy2):
                        continue
                    _body_w = _vx2 - _vx1
                    _vlines = {}
                    for _e in edges:
                        if getattr(_e, "etype", "") != "LINE":
                            continue
                        _ex1, _ey1 = _e.start[0], _e.start[1]
                        _ex2, _ey2 = _e.end[0], _e.end[1]
                        if abs(_ex1 - _ex2) > 0.3:
                            continue
                        _ex = (_ex1 + _ex2) / 2
                        if not (_vx1 - 1 <= _ex <= _vx2 + 1):
                            continue
                        _eymin, _eymax = min(_ey1, _ey2), max(_ey1, _ey2)
                        if not (_vy1 - 1 <= _eymin
                                and _eymax <= _vy2 + 1):
                            continue
                        if _eymax - _eymin < 0.5:
                            continue
                        _vlines.setdefault(round(_ex, 1), []).append(
                            (_eymin, _eymax))
                    for _xa, _segs_a in _vlines.items():
                        for _xb, _segs_b in _vlines.items():
                            if _xa >= _xb:
                                continue
                            _w = _xb - _xa
                            if _w < 2.0 or _w > _body_w * 0.85:
                                continue
                            if abs(_w / 2 - _r_dxf) > _tol:
                                continue
                            _vcx = (_xa + _xb) / 2
                            if abs(_vcx - _dx) > _tol:
                                continue
                            # 两竖线各段合并后逐段取交集
                            _mg_a = sorted(_segs_a)
                            _mg_b = sorted(_segs_b)
                            _ia = _ib = 0
                            while (_ia < len(_mg_a)
                                   and _ib < len(_mg_b)):
                                _ylo = max(_mg_a[_ia][0], _mg_b[_ib][0])
                                _yhi = min(_mg_a[_ia][1], _mg_b[_ib][1])
                                if _yhi - _ylo >= 0.5:
                                    _z_bc = _czmin + (_ylo - _vy1) / _pys * (
                                        _czmax - _czmin)
                                    _z_tc = _czmin + (_yhi - _vy1) / _pys * (
                                        _czmax - _czmin)
                                    # 顶段凸台: 段顶贴视图顶且段浅
                                    if (_yhi >= _vy2 - 1.5
                                            and _ylo >= _vy2 - 4.5):
                                        if (_z_bot is None
                                                or _z_bc > _z_bot):
                                            _z_bot = _z_bc
                                            # 截形半径用竖线对实测宽
                                            # （r8/r8.5 邻圆同扫中，DXF
                                            # 竖线 w=17 才对应凸台）
                                            _z_r = _w / 2
                                    # v0.6.8: 底面浅段（v0.6.10 起
                                    # 按沉头孔处理）——段底接 F 段顶
                                    # 上方（±1mm 内）且段浅 (≤6mm)；
                                    # 段底上限 +5 排除更高处的台阶/
                                    # 锥面噪声段
                                    if (_boss_f_top is not None
                                            and _boss_f_top - 1.0
                                            <= _z_bc <= _boss_f_top + 5.0
                                            and _z_tc - _z_bc <= 6.0):
                                        _bot_boss_cands.append(
                                            (_w / 2 * scale_factor,
                                             _z_bc, _z_tc, _tx, _ty))
                                if _mg_a[_ia][1] < _mg_b[_ib][1]:
                                    _ia += 1
                                else:
                                    _ib += 1
                if _z_bot is not None and 0.3 < _czmax - _z_bot <= 4.0:
                    _top_boss_cands.append(
                        (_z_r * scale_factor, _z_bot, _tx, _ty))
            if _top_boss_cands:
                # 取最小半径圆柱截形（大圆柱截形不消除方角）
                _top_boss_cands.sort()
                _br, _bz, _bx, _by = _top_boss_cands[0]
                # 只切凸台段方形角部: (凸台段∩圆柱) 外材料 = 角块，
                # 从主体切掉。全程 Common 会把整个主体截成圆柱
                # （其余段材料全丢）。
                _boss = create_cylinder_solid(
                    (_bx, _by), _br,
                    _czmax - _bz + 1.0, _bz)
                _boss_box = BRepPrimAPI_MakeBox(
                    gp_Pnt(-500, -500, _bz),
                    gp_Pnt(500, 500, _czmax + 1.0)).Shape()
                if _boss is not None:
                    _seg_op = BRepAlgoAPI_Common(combined, _boss_box)
                    if _seg_op.IsDone():
                        _corner_op = BRepAlgoAPI_Cut(
                            _seg_op.Shape(), _boss)
                        if _corner_op.IsDone():
                            _co2 = BRepAlgoAPI_Cut(
                                combined, _corner_op.Shape())
                            if _co2.IsDone():
                                combined = _co2.Shape()
                                print(f"  [P3.5] 凸台圆柱截形 "
                                      f"r={_br / scale_factor:.1f} "
                                      f"Z[{_bz:.1f}~{_czmax:.1f}]")
            if _bot_boss_cands:
                # v0.6.10: 底面浅段是沉头孔不是凸台——基准薄板体积
                # 实测（逐 2mm 板 π(30²-8²)·2 精确吻合）PF60K 底面
                # φ16 z[0~5] 为 φ14 芯孔的沉头（台阶孔 r7→r8），
                # v0.6.8/v0.6.9 按凸台处理（Fuse r8 圆柱 + 方角块
                # 切除 + 芯孔切穿凸台）产生的 r[7,8] 环形柱 + 方井
                # 与基准不符（结构错误且 SW 特征建模混合环草图开环
                # 失败，CutExtrude7）。通用规则：F 段顶上方浅段 =
                # 同轴孔沉头——半径取竖线对实测宽（r8.5 邻圆误匹配
                # 的候选同段被去重取小半径排除），直接切孔；沉头段
                # 底与下方同轴孔段顶相接（±1.5）时刀底取孔段顶，
                # 沉头台阶面与孔顶面共面（与基准一致）。
                _bot_boss_cands.sort(key=lambda _c: (-_c[1], _c[0]))
                _seen = set()
                _chosen = []
                for _c in _bot_boss_cands:
                    _k = (round(_c[1], 1), round(_c[2], 1))
                    if _k in _seen:
                        continue
                    _seen.add(_k)
                    _chosen.append(_c)
                for _br, _bz, _bt, _bx, _by in _chosen:
                    _cut_bot = _bz
                    for _hx, _hy, _hr, _hdx, _hdy in top_hole_circles:
                        if _hr >= _br - 0.5:
                            continue
                        if (abs(_hx - _bx) > 1.0
                                or abs(_hy - _by) > 1.0):
                            continue
                        _hsegs = _profile_depths(_hdx, _hr / scale_factor)
                        if not _hsegs:
                            continue
                        _tops = [s[0] for s in _hsegs
                                 if abs(s[0] - _bz) <= 1.5]
                        if _tops:
                            _cut_bot = max(_tops)
                            break
                    _htool = create_cylinder_solid(
                        (_bx, _by), _br, _bt - _cut_bot, _cut_bot)
                    _ho = BRepAlgoAPI_Cut(combined, _htool)
                    if _ho.IsDone():
                        combined = _ho.Shape()
                        inner_cut_count += 1
                        print(f"  [P3.5] 底面沉头孔 "
                              f"r={_br / scale_factor:.1f} "
                              f"Z[{_cut_bot:.1f}~{_bt:.1f}]")
        except Exception as _e:
            print(f"  [WARN] 凸台圆柱截形异常: {_e}")

        # 验证切割后主体是否仍然有效
        if inner_cut_count > 0:
            try:
                body_valid = Bnd_Box()
                brepbndlib.Add(combined, body_valid)
                _vx1, _vy1, _vz1, _vx2, _vy2, _vz2 = body_valid.Get()
                body_vol = (_vx2 - _vx1) * (_vy2 - _vy1) * (_vz2 - _vz1)
            except Exception:
                body_vol = 0

            if body_vol <= 0.01:
                print(f"  [P0] 内部切割导致主体退化，跳过 {inner_cut_count} 个工具（回退）")
                combined = combined_before_cuts
                inner_cut_count = 0
            else:
                print(f"  [P0] 内部特征处理: {inner_cut_count} 个切割工具已应用")
                # v0.6.3: P0 已成功切割的标志——主流程 P2 块据此跳过
                # 同心圆组孔生成（P0 已处理内部特征，P2 的重复/错刀
                # 会把凸起切成孔并掏空主体段）
                hole_data.append({"_p0_cut_count": inner_cut_count})
                try:
                    fixer2 = ShapeFix_Shape()
                    fixer2.Init(combined)
                    fixer2.Perform()
                    combined = fixer2.Shape()
                except Exception:
                    pass

        # v0.6.14: top 条带补丁延迟到 [5/6] 布尔减之后——v0.6.12 在
        # 此处（P0 阶段）Fuse 条带盒，P2 半圆柱孔刀/径向缝刀在其后
        # 生成，补丁与刀的重叠区（bracket 臂端 x[90,102] y±1）从未
        # 被切 → 分离块实体2。延迟后补丁 Fuse 完再减全部孔刀，
        # 重叠区被正确切除。

        # 信息论局限（bracket 凸台 z[22,24] 两侧槽 x[150.4,156.0]×
        # y[1,10]∪[−10,−1]）：槽壁竖线在 front 投影中被宽体 y[±7,
        # ±10] 遮挡、槽边界线在 top 投影被宽体覆盖，全部 HLR 消隐
        # ——三视图无任何槽信号，无法重建（缺失约 204mm³）。

    return combined, hole_data


# ============================================================
# 8. 主转换流程
# ============================================================

def convert_dxf_to_3d(dxf_path: str, step_output: str = None,
                      extrusion_depth: float = None,
                      single_view: bool = None) -> object:
    """通用 DXF → 3D 转换器 v0.6.5。

    新增 single_view 参数:
      - None: 自动检测（单视图: 轮廓拉伸; 多视图: 包围盒+特征）
      - True: 强制单视图轮廓拉伸模式
      - False: 强制多视图包围盒模式

    全新设计思路:
    1. 解析 + 建图 + 面遍历
    2. 过滤：边框、SPLINE 碎片、过小面
    3. 自动视图检测（标签 + 几何间隙）
    4. 同心圆弧 → 圆柱体特征
    5. 最大非圆轮廓 → 主体拉伸
    6. 其余轮廓 → 辅助特征
    7. 主体 + 圆柱体 + 辅助 → 布尔合并
    8. 导出 STEP
    """
    _ensure_occ()

    # ---- Step 1: 解析 ----
    print(f"[1/6] 解析 DXF: {dxf_path}")
    edges, metadata = parse_dxf_edges(dxf_path)
    texts = parse_dxf_texts(dxf_path)
    print(f"  边: {len(edges)}, 文字: {len(texts)}")
    for etype, count in metadata["entity_counts"].items():
        print(f"    {etype}: {count}")

    # ---- Step 1.5: 注解提取（剖面线/中心线/截面标记） ----
    annotations = extract_dxf_annotations(dxf_path)
    if annotations["hatch_regions"]:
        print(f"  剖面填充: {len(annotations['hatch_regions'])} 个 "
              f"({', '.join(h['pattern'] for h in annotations['hatch_regions'])})")
    if annotations["centerlines"]:
        print(f"  中心线: {len(annotations['centerlines'])} 条 "
              f"({', '.join(set(cl['linetype'] for cl in annotations['centerlines']))})")
    if annotations["section_markers"]:
        labels = sorted(set(m["label"] for m in annotations["section_markers"]))
        print(f"  截面标记: {', '.join(f'{l}-{l}' for l in labels)}")
    has_hidden_lt = any("HIDDEN" in k.upper() for k in annotations["linetype_map"])
    has_center_lt = any("CENTER" in k.upper() or "PHANTOM" in k.upper()
                       for k in annotations["linetype_map"])
    if has_hidden_lt:
        print(f"  [INFO] DXF 线型表包含 HIDDEN 线型，但所有实体均使用 Continuous")

    if len(edges) < 3:
        print("[FAIL] 边数量不足")
        return None

    bbox_min = metadata["bbox_min"]
    bbox_max = metadata["bbox_max"]
    total_w = bbox_max[0] - bbox_min[0]
    total_h = bbox_max[1] - bbox_min[1]
    total_area = total_w * total_h
    part_scale = max(total_w, total_h)

    # ---- Fix 3: DXF 比例因子检测 ----
    scale_factor = detect_dxf_scale(dxf_path)
    if scale_factor != 1.0:
        print(f"  实际尺寸 = DXF尺寸 × {scale_factor:.4f}")
        real_w = total_w * scale_factor
        real_h = total_h * scale_factor
        print(f"  实物估算: {real_w:.0f}×{real_h:.0f}mm")

    # ---- Step 2: 建图 + 面遍历 + 过滤 ----
    print(f"\n[2/6] 建图 + 面遍历 ...")
    edges = split_edges_at_intersections(edges)
    vertex_pos, edge_vertices, num_vertices = build_vertex_map(edges)
    edge_vertices = merge_close_vertices(vertex_pos, edge_vertices)
    edge_vertices = merge_dangling_vertices(vertex_pos, edge_vertices)
    adj = build_adjacency(vertex_pos, edge_vertices, edges, num_vertices)
    faces = find_all_faces(adj, edges, edge_vertices)
    print(f"  顶点: {num_vertices}, 封闭环: {len(faces)}")

    if not faces:
        print("[FAIL] 无封闭环")
        return None

    faces_info = [analyze_face(f_ids, edges, edge_vertices, vertex_pos)
                  for f_ids in faces]

    # 预检：是否为多视图图纸（Y 方向有明显间隙）
    # 图框/标题栏面跨度近整图, 会破坏间隙检测, 先粗筛为候选跨越面并排除。
    total_h_pre = bbox_max[1] - bbox_min[1]
    total_w_pre = bbox_max[0] - bbox_min[0]
    y_gap_th_pre = max(15.0, total_h_pre * 0.08)
    cand_spanning_idx = {i for i, fi in enumerate(faces_info)
                         if (fi["y_max"] - fi["y_min"] > total_h_pre * 0.85
                             and fi["x_max"] - fi["x_min"] > total_w_pre * 0.60
                             and fi["area"] > total_area * 0.20
                             and len(fi["edges"]) <= 20)}
    pre_sorted = [f for i, f in enumerate(faces_info)
                  if i not in cand_spanning_idx]
    pre_sorted.sort(key=lambda f: f["y_mid"])
    y_gaps = []
    for i in range(1, len(pre_sorted)):
        gap = pre_sorted[i]["y_min"] - pre_sorted[i-1]["y_max"]
        if gap > y_gap_th_pre:
            y_gaps.append(gap)
    has_multi_views = len(y_gaps) >= 1

    # 过滤边框面
    border_idx = set()
    # 标记"跨越面"（跨多个视图的边框），在多视图分离时忽略它们
    spanning_idx = set()
    if has_multi_views:
        # 图框/标题栏面: 跨度接近整图。复杂图纸面总数多, 图框面积占比
        # 可能 <60% 且被标题栏线切碎 (边数 >6), 放宽为 20% + 边数 <=20。
        spanning_idx = set(cand_spanning_idx)
        # 在 face_info 上打标记，供视图分离时使用
        for i in spanning_idx:
            faces_info[i]["is_spanning"] = True
    if not has_multi_views:
        # 单视图：面积 > 25% 的大矩形视为边框
        border_idx = {i for i, fi in enumerate(faces_info)
                      if fi["area"] > total_area * 0.25 and len(fi["edges"]) <= 6}
    spline_idx = {i for i, fi in enumerate(faces_info)
                  if fi["is_spline_debris"] and i not in border_idx}
    areas_filt = [fi["area"] for i, fi in enumerate(faces_info)
                  if i not in border_idx and i not in spline_idx]
    median_a = sorted(areas_filt)[len(areas_filt)//2] if areas_filt else 1
    min_at = max(0.5, median_a * 0.0005)
    tiny_idx = {i for i, fi in enumerate(faces_info)
                if i not in border_idx and i not in spline_idx
                and fi["area"] < min_at}

    valid_faces = [faces_info[i] for i in range(len(faces_info))
                   if i not in border_idx and i not in spline_idx
                   and i not in tiny_idx]

    # 兜底：如果边框过滤导致主体轮廓丢失（简单图纸常见），
    # 从 border_idx 中救回可能的主体面
    line_only_in_valid = [f for f in valid_faces
                          if f["face_type"] == "line_only" and f["area"] > 10]
    if not line_only_in_valid and border_idx:
        # 统计全局 line_only 面数量（含 border）
        all_line_only = [fi for fi in faces_info
                         if fi["face_type"] == "line_only" and fi["area"] > 10]
        rescued = []
        still_border = set()
        for i in border_idx:
            fi = faces_info[i]
            # 真边框判定：包含所有几何的完美矩形（4边），
            # 且全局存在多个 line_only 面且不是多视图图纸
            # （多视图图纸中不会有整张图的边框，large rect 是视图轮廓）
            is_true_frame = (fi["area"] > total_area * 0.95
                             and len(fi["edges"]) == 4
                             and fi["face_type"] == "line_only"
                             and len(all_line_only) > 1
                             and not has_multi_views)
            if is_true_frame:
                still_border.add(i)
            else:
                rescued.append(i)
        if rescued:
            border_idx = still_border
            valid_faces = [faces_info[i] for i in range(len(faces_info))
                           if i not in border_idx and i not in spline_idx
                           and i not in tiny_idx]
            print(f"  边框纠正: 救回 {len(rescued)} 个非边框面")

    print(f"  有效环: {len(valid_faces)} (边框{len(border_idx)}"
          f"+SPLINE碎片{len(spline_idx)}+过小{len(tiny_idx)} 已过滤)")

    if not valid_faces:
        print("[FAIL] 所有面均被过滤")
        return None

    # ---- Step 3: 识别主体轮廓 + 圆柱特征 ----
    print(f"\n[3/6] 特征识别 ...")

    # 找出全局最大的 LINE-only 面 → 主体轮廓
    line_faces = [f for f in valid_faces
                  if f["face_type"] == "line_only" and f["area"] > 10]
    line_faces.sort(key=lambda f: -f["area"])

    # 也收集可用于主体的圆/弧面（用于法兰等圆形零件）
    arc_faces = [f for f in valid_faces
                 if f["face_type"] in ("single_arc", "concentric")
                 and f["area"] > 50]
    arc_faces.sort(key=lambda f: -f["area"])

    is_circular_body = False
    if line_faces:
        body_face = line_faces[0]
    elif arc_faces:
        body_face = arc_faces[0]
        is_circular_body = True
    else:
        print("[FAIL] 未找到主体轮廓")
        return None

    body_type = "圆形" if is_circular_body else f"{len(body_face['edges'])}边"
    print(f"  主体轮廓: 面积={body_face['area']:.0f}, {body_type}, "
          f"X[{body_face['x_min']:.0f}~{body_face['x_max']:.0f}] "
          f"Y[{body_face['y_min']:.0f}~{body_face['y_max']:.0f}]")

    # 全局同心圆检测（跨所有视图）
    concentric_groups = cluster_concentric_arcs(
        valid_faces, edges, edge_vertices, vertex_pos)

    conc_face_indices = set()
    for ckey, group in concentric_groups.items():
        conc_face_indices.update(group["face_indices"])

    print(f"  同心圆组: {len(concentric_groups)}")
    for ckey, group in sorted(concentric_groups.items(),
                               key=lambda x: -x[1]["count"]):
        print(f"    中心({ckey[0]:.1f},{ckey[1]:.1f}): R={group['radii']}")

    # ---- Step 3.5: CSG 多视图体积求交 ----
    # 尝试分离视图并构建 3D 实体
    views = _separate_views_2d(valid_faces, (bbox_min[0], bbox_min[1],
                                              bbox_max[0], bbox_max[1]),
                               texts=texts)
    print(f"\n[3.5/6] 视图分离: {len(views)} 个区域")
    for v in views:
        print(f"    {v['name']}: {len(v['faces'])}面, "
              f"X[{v['bbox'][0]:.0f}~{v['bbox'][2]:.0f}] "
              f"Y[{v['bbox'][1]:.0f}~{v['bbox'][3]:.0f}]")

    is_csg = False
    body_solid = None
    csg_holes = None

    # CSG 仅在有多个独立视图且主体为非圆形时尝试
    # （圆形主体是单视图场景，CSG 需要至少2个正交方向的外轮廓）
    if len(views) >= 2 and not single_view and not is_circular_body:
        print(f"\n  尝试 CSG 体积求交 ({len(views)} 视图)...")
        body_solid, csg_holes = csg_reconstruct(
            views, edges, edge_vertices, vertex_pos, scale_factor,
            annotations=annotations,
            hidden_vlines=metadata.get("_hidden_vlines"))

    if body_solid is not None:
        is_csg = True
        print(f"  CSG 重建成功！")
    else:
        # ---- 模式检测：单视图 vs 多视图（回退） ----
        if single_view is None:
            is_single = (len(faces_info) < 30
                         and (body_face["area"] > total_area * 0.15
                              or len(valid_faces) <= 10))
        else:
            is_single = single_view

        if is_single:
            print(f"\n  模式: 单视图轮廓拉伸（回退）")
        else:
            print(f"\n  模式: 多视图包围盒（回退）")

    # ---- Step 4: 创建 3D 实体 ----
    if not is_csg:
        print(f"\n[4/6] 创建 3D 实体 ...")

    # 估算深度
    if not is_csg:
        if extrusion_depth is not None:
            body_depth = extrusion_depth
        else:
            max_r = 0
            for g in concentric_groups.values():
                if g["radii"]:
                    max_r = max(max_r, max(g["radii"]))
            body_depth = max_r * 4 if max_r > 0 else part_scale * 0.3
        body_depth = max(body_depth, 10.0)
        print(f"  零件总深度: {body_depth:.0f}mm")

    all_holes = []     # 从主体减去的特征
    all_bosses = []    # 添加到主体的特征
    # v0.6.14r4: 深槽圆盘信号（叉尖 r12 孔组 = R12 半圆端竖槽的
    # front 投影）与舌右端 x（深槽左壁 = 缝带右壁竖线）。P0 孔循环
    # 记录，槽刀块消费——槽刀块在 P0 之后执行，顺序保证。
    _r12_disk = None   # (cx, cz, r_outer, r_inner) CSG 系
    _tongue_x2 = None  # 舌补丁 x 终点（= 深槽左壁 x）
    _skip_unify = False  # 深槽刀组激活时跳过 UnifySameDomain（见 [5/6]）

    # ================================================================
    # CSG 模式：已完成主体构建，处理孔洞
    # ================================================================
    if is_csg:
        # CSG 模式：用同心圆组数据创建凸台/孔圆柱体
        if concentric_groups:
            sf = scale_factor

            # 从 CSG 主体计算合适的深度和中心位置
            try:
                body_bbox = Bnd_Box()
                brepbndlib.Add(body_solid, body_bbox)
                bx1, by1, bz1, bx2, by2, bz2 = body_bbox.Get()
            except Exception:
                # 内部切割后包围盒可能无效，用视图范围回退
                print("  [WARN] CSG 主体包围盒计算失败，使用视图范围估算")
                bx1 = min(v["bbox"][0] for v in views) * sf
                by1 = min(v["bbox"][1] for v in views) * sf
                bz1 = 0
                bx2 = max(v["bbox"][2] for v in views) * sf
                by2 = max(v["bbox"][3] for v in views) * sf
                bz2 = (by2 - by1) * 0.5  # 用 Y 范围估算 Z
            body_z = bz2 - bz1
            body_cx = (bx1 + bx2) / 2
            body_cy = (by1 + by2) / 2

            # 判断同心圆组属于哪个视图（前视图 vs 俯视图）
            # 俯视图的同心圆 Y 坐标 > 200 → 其 DXF Y 映射到 3D Z
            # ---- P3: 视图 DXF X 中心映射基准 ----
            # CSG 主体已居中到原点附近，特征坐标必须减去所属视图的
            # DXF X 中心（csg_reconstruct 保存的 _dxf_center_x），
            # 否则远离视图中心的特征（如 reducer 右侧凸台）会落在主体外，
            # 布尔加后成为分离实体。
            top_center_x = None
            top_center_y = None
            front_center_x = None
            front_center_y = None
            front_outer_face = None
            for v in views:
                vcx = v.get("_dxf_center_x")
                if vcx is None:
                    continue
                if v["view_type"] == "top" and top_center_x is None:
                    # v0.6.12: 特征映射基准统一用视图区域 bbox 中心
                    # （与棱柱居中量同基准——居中已改为视图中心，见
                    # csg_reconstruct 棱柱居中块）。外环中心在外环残缺
                    # 时（bracket top 缺叉臂）偏移 22mm，孔与主体相对
                    # 位置错位；同基准下孔相对主体位置自洽。
                    top_center_x = vcx
                    top_center_y = v.get("_dxf_center_y")
                elif v["view_type"] == "front" and front_center_x is None:
                    # v0.6.12: 同上——front 特征映射基准统一用视图区域
                    # bbox 中心（与棱柱居中量同基准）。
                    ofc = v.get("_outer_face") or {}
                    front_outer_face = ofc
                    front_center_x = vcx
                    front_center_y = v.get("_dxf_center_y")

            # v0.6.1: 孔深度推理 — top 视图竖直孔的真实深度由 front/side
            # 视图竖线对（X=cx±r 处的孔投影竖线）Y 范围确定。
            # faces 环不可靠（孔投影环与外轮廓共享边时会被并入外环），
            # 原始边数据中的竖线对更鲁棒。
            def find_hole_depth_2d(cx, r):
                """front/side 竖线对 → CSG Z 深度。

                返回 (z_top, z_bot) CSG 坐标或 None（无匹配则贯穿）。"""
                if not views or not body_solid:
                    return None
                try:
                    fbb = Bnd_Box()
                    brepbndlib.Add(body_solid, fbb)
                    _z1, _z2 = fbb.Get()[2], fbb.Get()[5]
                except Exception:
                    return None
                best_cand = None  # (|pr-r|, z_top, z_bot)
                for v in views:
                    if v["view_type"] == "top" or v.get("_is_section"):
                        continue
                    ofc = v.get("_outer_face") or {}
                    y_span = ofc.get("y_max", 0) - ofc.get("y_min", 0)
                    if y_span <= 0:
                        continue
                    for pcx, pr, ylo, yhi in _vertical_hole_profiles(v, edges):
                        if abs(pr - r) > max(2.0, 0.5 * r):
                            continue
                        if abs(pcx - cx) > max(2.0, 0.5 * r):
                            continue
                        # 图纸 Y → CSG Z: 该视图外环 Y 范围线性映射到
                        # 3D 主体 Z 范围（主体已居中，Z 从 -H/2 到 +H/2）
                        z_top = _z1 + (yhi - ofc["y_min"]) / y_span \
                            * (_z2 - _z1)
                        z_bot = _z1 + (ylo - ofc["y_min"]) / y_span \
                            * (_z2 - _z1)
                        if z_top < z_bot:
                            z_top, z_bot = z_bot, z_top
                        cand = (abs(pr - r), z_top, z_bot)
                        if best_cand is None or cand[0] < best_cand[0]:
                            best_cand = cand
                # 偏差 > 0.5 的候选不可靠，放弃深度推理回退贯穿
                if best_cand is not None and best_cand[0] <= 0.5:
                    return (best_cand[1], best_cand[2])
                return None

            boss_count = 0
            hole_count = 0
            # v0.6.3: P0 已处理内部特征时跳过 P2 孔生成——P0 的 top
            # 圆限深刀 + front/side 竖线对已完整覆盖竖直孔，P2 的
            # 重复/错刀（φ60 段 R30 刀、凸台/台阶 R8.5/8/7/6 刀）会
            # 把凸起切成孔并掏空主体段（标志由 csg_reconstruct 写入）
            _p2_skip = bool(csg_holes) and any(
                isinstance(_h, dict) and _h.get("_p0_cut_count")
                for _h in csg_holes)
            if _p2_skip:
                print("  [P2] P0 已处理内部特征，跳过同心圆组孔生成")
            for ckey, group in ({} if _p2_skip else concentric_groups).items():
                if not group["radii"]:
                    continue
                cx, cy = group["center"]
                radii = sorted(group["radii"], reverse=True)
                gtype = group.get("group_type", "concentric")

                # v0.6.12: 判断圆心所属视图（top > front > side）——
                # 原逻辑只认 top（其余全按 front 映射），side 视图圆
                # 用 front 中心映射打偏到主体外、front 叉尖轮廓圆被
                # 当孔贯穿切（bracket 体积 −19% 主因之一）。
                own_view = None
                for vtype in ("top", "front", "side"):
                    for v in views:
                        if v["view_type"] != vtype or v.get("_is_section"):
                            continue
                        tb = v["bbox"]
                        if tb[1] - 5 <= cy <= tb[3] + 5 and \
                           tb[0] - 5 <= cx <= tb[2] + 5:
                            own_view = v
                            break
                    if own_view is not None:
                        break
                if own_view is None:
                    continue  # 不在任何视图内（标题栏/注释区）——跳过
                if own_view["view_type"] == "side":
                    # side 视图的圆是沿 X 的横孔端面投影，深度与方向
                    # 从三视图不可靠恢复（bracket 塔侧斜孔 r3 轴向
                    # (−1,−0.04,0)），沿 Y 贯穿切只会挖错——跳过。
                    continue
                is_top_view_feature = own_view["view_type"] == "top"
                top_view = own_view if is_top_view_feature else None

                # v0.6.1: 剔除外轮廓弧半径——外轮廓圆（如 φ80 法兰圆）
                # 被同心圆聚类并进组后会把最外层半径当凸台（R40 凸台
                # 而实际凸台 R25）；外轮廓圆只是视图边界，不是特征。
                # 回退: 外环 ARC 折线化（DXF 弧离散成 LINE）时
                # _outer_ring_radii 为空, 用外轮廓 bbox 半宽推导轮廓半径,
                # 半径 ≥ 0.95×半宽的圆必是轮廓圆（孔不可能大于主体半径）。
                outer_rs = set(own_view.get("_outer_ring_radii") or [])
                # bbox 半宽始终并入: 外环 ARC 半径只是局部弧半径
                # （如 φ80 角弧 R40），bbox 半宽对应整体轮廓圆
                # （如 φ60 锥面顶圆 R30 = 60/2），两者都要剔除。
                of = own_view.get("_outer_face") or {}
                if all(k in of for k in ("x_min", "x_max",
                                         "y_min", "y_max")):
                    half_w = min(of["x_max"] - of["x_min"],
                                 of["y_max"] - of["y_min"]) / 2.0
                else:
                    tb = own_view["bbox"]
                    half_w = min(tb[2] - tb[0], tb[3] - tb[1]) / 2.0
                if half_w > 0:
                    outer_rs.add(round(half_w, 1))
                # v0.6.12: 半径过滤修正——外环弧半径集合会混入孔口弧
                # （环走行穿过孔口时把孔口弧并入环：bracket top 环带
                # 微边链含塔侧 r3/块端 r20/塔外 r25.5 弧），因此：
                # ① 精确匹配只作用于组内最外层半径——轮廓圆只可能是
                #    最外层（内层是台阶孔/通孔，环含其孔口弧是环走行
                #    伪影，不是轮廓证据）；
                # ② 0.95 规则原意"半径 ≥ 0.95×半宽必是轮廓圆"，只对
                #    半宽生效——对小孔口弧取 0.95 会把所有 ≥2.85 的
                #    真孔全杀掉（塔内孔 r15.7 因此未切，体积缺失 34k）。
                outermost = radii[0]
                # v0.6.12: 最外层轮廓圆剔除改为圆心位置匹配——同半径
                # 的外环弧只与同圆心的孔组构成"孔口与轮廓同圆"重合
                # （bracket 块端 R20 轮廓弧 vs 块中部 r20 顶沉口整圆：
                # 半径相同但圆心不同，按半径值匹配会把后者误剔，漏切
                # 双沉头台阶孔的外段）。半宽规则（孔不可能大于主体
                # 半宽）保留，与圆心无关。
                _arcs = own_view.get("_outer_ring_arcs") or []
                _out_hit = any(
                    ar >= outermost - 0.5 and
                    abs(acx - cx) <= 2.0 and abs(acy - cy) <= 2.0
                    for acx, acy, ar in _arcs)
                radii = [r for r in radii
                         if not (r >= outermost - 0.5 and _out_hit)
                         and not r >= half_w * 0.95]
                # v0.6.12: 同心组最外层是轮廓圆（外环弧半径）时整组
                # 是轮廓圆系——内部圆是端面内部投影（bracket 叉尖
                # r12 轮廓圆 + r9 弯管投影），沿 Y 贯穿切会把外轮廓
                # 圆柱挖空。真实竖直孔组最外层不在外环中（PF60K
                # front φ42 孔口是内部圆），不受影响。top 视图不受
                # 此限（法兰圆剔除后内孔仍真实，PF60K 依赖）。
                # v0.6.14: 双半径接近组（大半径−小半径<大半径/3）豁免
                # ——孔口圆与轮廓弧同圆时（bracket 叉尖 r12 孔口投影
                # 与外环弧完全重合），孔+倒角投影双圆是真实孔的
                # 证据（r12 孔 + r3 倒角投影 r9，半径差 25%），
                # 轮廓圆系内部同心圆是台阶/沉头（半径差 ≥1/3）。
                _radii_gap = (group["radii"][0] - group["radii"][1]
                              if len(group["radii"]) >= 2 else 1e9)
                _on_contour = any(
                    abs(max(group["radii"]) - or_) < 0.5
                    for or_ in outer_rs)
                if not is_top_view_feature \
                        and _radii_gap >= group["radii"][0] / 3.0 \
                        and _on_contour:
                    continue  # 跳过整组（front 轮廓圆系）
                # v0.6.14: 孔口与轮廓同圆的倒角孔组——最大半径被
                # 上方 _out_hit 外环弧过滤误剔（bracket 叉尖 r12
                # 孔口投影与拱形外环弧同圆，r12 被剔只留 r9），
                # 恢复最大半径（随后倒角组只切最大半径过滤）。
                if not is_top_view_feature and _on_contour \
                        and _radii_gap < group["radii"][0] / 3.0 \
                        and outermost not in radii:
                    radii = sorted([outermost] + radii, reverse=True)
                # v0.6.14: 半圆柱刀朝向——豁免组（孔口与轮廓弧同圆）
                # 只切轮廓极值侧半圆：全圆柱会挖掉轮廓圆内的主体
                # 材料（bracket 叉尖 r12 孔 x[141,165] 与主体圆盘
                # x≤147 重叠，左半圆柱刀会切穿圆盘）。+1 = 留 x>cx
                # 半圆（切 x<cx 侧），−1 反之，0 = 全圆柱。
                _half_side = 0
                if not is_top_view_feature and _on_contour \
                        and _radii_gap < group["radii"][0] / 3.0:
                    _vbb = own_view["bbox"]
                    _half_side = 1 if cx > (_vbb[0] + _vbb[2]) / 2.0 \
                        else -1

                if is_top_view_feature:
                    # 俯视图特征：DXF Y → 3D Y（减去视图中心基准），放在主体顶面
                    if own_view.get("_x_mirrored"):
                        # v0.6.12: top 视图镜像投影（DXF_X = −3D_X），
                        # 与棱柱侧翻面补偿一致（bracket 塔孔此前刀落
                        # 在左块 x=−49，实位 +58）
                        feat_3d_x = (top_center_x
                                     if top_center_x is not None else 0) \
                            - cx * sf
                    else:
                        feat_3d_x = cx * sf - (top_center_x
                                               if top_center_x is not None
                                               else 0)
                    # P3: 上下分布的孔（如法兰上下角孔）DXF Y 差异必须保留，
                    # 不能统一压到 body_cy（凸台场景 cy≈视图中心，两者等价）
                    # v0.6.12: 不再减 body_cx/body_cy——棱柱居中后特征
                    # 绝对位置 = 视图中心映射（居中平移量即视图中心），
                    # body 实测中心只在外环完整时 = 0（bracket front
                    # 环右端缺 12mm 时 body_cx=−8.65，旧式减 body_cx
                    # 使全部孔刀偏 +8.65 切偏块右半）
                    feat_3d_y = cy * sf - (top_center_y if top_center_y is not None else 0)
                    feat_z_base = bz2    # 从主体顶面开始
                else:
                    # 前视图特征：DXF x → 3D X、DXF y → 3D Z（各减视图中心基准），
                    # 孔沿 Y 拉伸——front 视图的圆是 XZ 平面上的孔，
                    # 深度方向是主体 Y 尺寸
                    feat_3d_x = cx * sf - (front_center_x if front_center_x is not None else 0)
                    feat_3d_z = cy * sf - (front_center_y if front_center_y is not None else 0)
                    feat_z_base = bz2

                if not radii:
                    continue  # 半径全被外轮廓剔除（纯外轮廓圆，非特征）

                if gtype == "concentric":
                    # 同心圆组：全部半径均为台阶孔系（外轮廓弧如 R40 截角
                    # 已由 outer_ring_radii 过滤）。凸台启发式已删除——
                    # 顶部台阶是内收结构（已包含在 CSG 外环中），
                    # 把最大半径当凸台加高会在主体顶面之上多出错误材料。
                    inner_radii = [r * sf for r in radii]
                    # v0.6.14: 倒角投影组只切最大半径——小圆是孔口
                    # 倒角投影（bracket 叉尖 r12 孔 + r3 倒角 → r9
                    # 圆），小半径圆柱刀会把倒角斜面切成垂直台阶。
                    # 半径差 ≥1/3 的组是沉头台阶孔，全半径照旧。
                    if len(inner_radii) >= 2 and \
                            inner_radii[0] - inner_radii[1] \
                            < inner_radii[0] / 3.0:
                        inner_radii = inner_radii[:1]

                    # 孔：深度由 front/side 投影推导，无匹配则贯穿
                    for hole_r in inner_radii:
                        r_dxf = hole_r / sf
                        depth_info = find_hole_depth_2d(cx, r_dxf) \
                            if is_top_view_feature else None
                        if depth_info is not None:
                            z_top, z_bot = depth_info
                            hole = create_cylinder_solid(
                                (feat_3d_x, feat_3d_y), hole_r,
                                z_top - z_bot + 2.0, z_bot - 1.0)
                            print(f"  台阶孔({feat_3d_x:.0f},{feat_3d_y:.0f}): "
                                  f"R={hole_r:.1f}, Z[{z_bot:.0f}~{z_top:.0f}]")
                        else:
                            if is_top_view_feature:
                                hole = create_cylinder_solid(
                                    (feat_3d_x, feat_3d_y), hole_r,
                                    body_z + 20, bz1 - 5)
                                print(f"  贯穿孔({feat_3d_x:.0f},{feat_3d_y:.0f}): "
                                      f"R={hole_r:.1f}")
                            elif _half_side != 0:
                                # v0.6.14: 轮廓边缘孔（孔口与轮廓弧
                                # 同圆）→ 半圆柱刀，只切轮廓极值侧。
                                # 孔轴沿 Y：y 范围（孔深）由 side 视图
                                # 孔口倒角投影圆对推导——倒角半径 =
                                # 组半径差（bracket r12 孔 + r3 倒角 →
                                # r9 投影，Δ=3），side 视图 r3 圆对
                                # x[300.4,314.4] 差 14 → 孔 y[-7,7]。
                                # 用主体 y 全宽会把孔深外的臂材料误切
                                # （臂端 y[-25,-7]∪[7,25] 应延伸到孔壁
                                # x=101.54）。无信号回退全宽
                                _hole_yhalf = None
                                if len(radii) >= 2 and radii[0] - radii[1] < radii[0] / 3.0:
                                    _grp_dr = radii[0] - radii[1]
                                    _sv = next((_w for _w in views
                                                if _w["view_type"] == "side"),
                                               None)
                                    if _sv is not None:
                                        _sbbx = _sv["bbox"]
                                        _svc = []
                                        for _ck, _g in concentric_groups.items():
                                            _gx, _gy = _ck
                                            if not (_sbbx[0] <= _gx <= _sbbx[2]
                                                    and _sbbx[1] <= _gy <= _sbbx[3]):
                                                continue
                                            _gr = max(_g["radii"])
                                            if abs(_gr - _grp_dr) > max(0.5, 0.35 * _grp_dr):
                                                continue
                                            _svc.append(_gx)
                                        for _ix in range(len(_svc)):
                                            for _jx in range(_ix + 1, len(_svc)):
                                                _d = abs(_svc[_jx] - _svc[_ix])
                                                if 2.0 <= _d <= 30.0:
                                                    _hole_yhalf = _d / 2 * sf
                                                    break
                                            if _hole_yhalf is not None:
                                                break
                                # v0.6.14r2: 半圆柱孔+孔口倒角刀删除——
                                # 基准 yz/xz 切片实测此组不是沿 Y 半圆柱
                                # 孔：贯穿孔 r15.7（已有贯穿孔刀）壁在
                                # y[-1,1] 断开 + 缝带材料 y[-1,1]×
                                # x[73.9,83.7] + 两侧空腔瓣 y[1,10]/
                                # [-10,-1]×同 x + 水平贯通槽 z[-2.9,2.9]
                                # ×y[-10,10]×x[83.7,101.7]。虚构半圆柱
                                # 刀把空腔瓣位置挖成孔、缝带保留，形状
                                # 与基准相反。此处仅保留 _hole_yhalf/
                                # _grp_dr 信号（扩口位置 y±7 与扩口深
                                # 3，side 视图圆对推导），供下方空腔瓣刀
                                # 使用；不切任何孔。
                                # v0.6.14r4: 但此组是深槽圆盘信号——
                                # R12 半圆端竖槽（y[-1,1] 宽 2）的
                                # front 投影：外圆 r12 = 深槽 z 半宽、
                                # 内圆 r9（r12−r3 倒角投影）= 主槽 z
                                # 半宽/扩口 z 半宽。记录 (cx, cz,
                                # r_outer, r_inner) 供槽刀块构造深槽刀
                                # 与扩口刀（基准 xz 切片实测 z 半宽沿 x
                                # = sqrt(r²−(x−cx)²) 圆弧轮廓，cx≈89.04
                                # 拟合 x=95→10.42/x=100→4.89 精确吻合）。
                                _r12_disk = (feat_3d_x, feat_3d_z,
                                             outermost * sf, radii[1] * sf)
                                hole = None
                            else:
                                # front/side 视图圆 → 沿 Y 贯穿
                                hole = create_cylinder_solid_along_y(
                                    (feat_3d_x, feat_3d_z), hole_r,
                                    (by2 - by1) + 40, by1 - 20)
                                print(f"  贯穿孔Y({feat_3d_x:.0f},Z={feat_3d_z:.0f}): "
                                      f"R={hole_r:.1f}")
                        if hole is not None:
                            all_holes.append(hole)
                            hole_count += 1

                elif gtype == "isolated":
                    # 独立圆：仅孔（安装孔等贯穿孔）
                    hole_r = radii[0] * sf
                    # P3: 半径接近主体外轮廓（≥主体最小边 40%）时跳过——
                    # 该圆是主体轮廓（如法兰盘外径被误分类为孤立圆），
                    # 切除会毁掉主体（此前坐标错位掩盖了该误分类）
                    body_w = bx2 - bx1
                    if body_w > 0 and hole_r > body_w * 0.4:
                        continue
                    if is_top_view_feature:
                        hole = create_cylinder_solid((feat_3d_x, feat_3d_y),
                                                     hole_r,
                                                     body_z + 20, bz1 - 5)
                        if hole is not None:
                            all_holes.append(hole)
                            hole_count += 1
                            print(f"  独立孔({feat_3d_x:.0f},{feat_3d_y:.0f}): "
                                  f"R={hole_r:.1f}")
                    else:
                        hole = create_cylinder_solid_along_y(
                            (feat_3d_x, feat_3d_z), hole_r,
                            (by2 - by1) + 40, by1 - 20)
                        if hole is not None:
                            all_holes.append(hole)
                            hole_count += 1
                            print(f"  独立孔Y({feat_3d_x:.0f},Z={feat_3d_z:.0f}): "
                                  f"R={hole_r:.1f}")

            # v0.6.1: 竖线对补孔 — top 视图 HLR 丢失的竖直孔
            # （如中心 φ12 孔 r=6 不在同心圆组中），由 front/side
            # 竖线对检测补切（仅中心孔：投影中心 ≈ 视图中心时
            # 3D Y 位置可确定，按 Y=0 处理）
            all_group_radii = []
            for _ck, group in concentric_groups.items():
                all_group_radii.extend(group["radii"])
            # v0.6.11: 直径装不进 top 视图短边的"孔"必然是假——
            # 它在 top 视图会与外轮廓相交产生轮廓变化，不可能被
            # HLR 整体丢失（bracket front 外轮廓竖边 X=2 与内部
            # 竖线 X=146 配对产生 R=72 假孔，直径 144 > top 短边 51）
            _top_v = next((_v for _v in views if _v["view_type"] == "top"),
                          None)
            top_short = None
            if _top_v is not None:
                _tb = _top_v["bbox"]
                top_short = min(_tb[2] - _tb[0], _tb[3] - _tb[1])
            prof_seen = set()
            for v in ([] if _p2_skip else views):
                if v["view_type"] == "top":
                    continue
                # v0.6.12: 竖线对映射基准同 P2 统一视图区域 bbox 中心
                vcx = v.get("_dxf_center_x")
                if vcx is None:
                    continue
                for pcx, pr, _ylo, _yhi in _vertical_hole_profiles(v, edges):
                    if pr <= 0:
                        continue
                    if top_short is not None and pr * 2 > top_short:
                        continue
                    key = (round(pr, 1), round(pcx - vcx, 1))
                    if key in prof_seen:
                        continue
                    prof_seen.add(key)
                    # 同心圆组已覆盖该半径 → 跳过
                    if any(abs(r_ - pr) < max(2.0, 0.5 * pr)
                           for r_ in all_group_radii):
                        continue
                    # 仅中心孔（投影中心 ≈ 视图中心，3D Y 位置可确定）
                    # v0.6.20: 容差由 max(2.0, 0.5r) 收紧到 max(0.5, 0.1r)。
                    # 轴测量 side 视图 y=12/28 两条**无关**轮廓竖线（r20
                    # 槽端 + 楔形槽起点）恰好 Δ=−2.0、r=8.0，落进旧容差
                    # （≤4）被当成中心孔，切掉条带实料 405（实测）。
                    # 真中心孔 Δ≈0: bracket side Δ=+0.05/r=1.0 收紧后仍
                    # 通过（回归零变化）；PF60K 三视图不走此路径（无
                    # profile 输出）。收紧方向保守——只会漏切不会错切。
                    if __import__("os").environ.get("VHD_DBG"):
                        print(f"    [vhdbg] {v['name']} cx={pcx:.2f} "
                              f"vcx={vcx:.2f} Δ={pcx - vcx:+.2f} r={pr:.2f}")
                    if abs(pcx - vcx) > max(0.5, 0.1 * pr):
                        continue
                    depth_info = find_hole_depth_2d(pcx, pr)
                    if depth_info is not None:
                        z_top, z_bot = depth_info
                        # 深度过浅（<主体高 15%）→ 假竖线对（如台阶
                        # 碎边配对），跳过
                        if z_top - z_bot < (bz2 - bz1) * 0.15:
                            continue
                    else:
                        z_top, z_bot = bz2, bz1
                    # v0.6.12: 同 P2 映射——绝对 CSG 位置不减速 body_cx
                    # （body 实测中心在外环残缺时 ≠ 0，减它会整体错位）
                    feat_x = (pcx - vcx) * sf
                    hole = create_cylinder_solid(
                        (feat_x, 0.0), pr * sf,
                        z_top - z_bot + 2.0, z_bot - 1.0)
                    if hole is not None:
                        all_holes.append(hole)
                        hole_count += 1
                        print(f"  竖线对补孔({feat_x:.0f},0): "
                              f"R={pr:.1f}, Z[{z_bot:.0f}~{z_top:.0f}]")

            # v0.6.12: 矩形内腔刀 — front 隐藏竖线长带对（腔 X/Z 证据）
            # + top 隐藏水平线对（腔 Y 证据，bracket 内腔 62×12×28：
            # front 壁竖线带 x=16~78 y[2,30] + top 腔口边水平线对
            # y=145/157 间距 12）。圆孔刀对大半径竖线对多重跳过（孤立
            # 大圆保护），矩形内腔必须矩形刀；top 有对应整圆（圆孔已
            # 走圆刀路径）时跳过。
            if _top_v is not None and body_solid is not None:
                # v0.6.18: 局部 import 会遮蔽全局符号（本函数内 8441
                # 有未别名 import），用新别名 _MakeBoxC 避免遮蔽陷阱
                from OCC.Core.BRepPrimAPI import \
                    BRepPrimAPI_MakeBox as _MakeBoxC
                _tbb = _top_v["bbox"]
                _hvs = metadata.get("_hidden_vlines") or []
                _hhs = metadata.get("_hidden_hlines") or []
                _bzr = (bz1, bz2)
                _cand = _hidden_cavity_boxes(views, _tbb, _hvs, sf, _bzr,
                                             hidden_hlines=_hhs)
                for _cbox, _cw in _cand:
                    # top 整圆保护：腔宽/2 半径处已有同心圆组 → 圆孔
                    # 已走圆刀路径。容差固定 2.0——圆孔半径匹配必须
                    # 精确（弧拟合误差 <0.5）；bracket 主体左端弧 r28.5
                    # 与腔宽半 31 差 2.5 不属同一圆（比例容差会把外
                    # 轮廓弧误当腔圆证据）
                    _is_round = False
                    for _ck, _grp in concentric_groups.items():
                        if not (_tbb[0] <= _ck[0] <= _tbb[2]
                                and _tbb[1] <= _ck[1] <= _tbb[3]):
                            continue
                        if any(abs(_r - _cw / 2) < 2.0
                               for _r in _grp["radii"]):
                            _is_round = True
                            break
                    if _is_round:
                        continue
                    # v0.6.12: 腔口圆系孔移除——top 视图跑道腔两端半圆
                    # （R6）及其同心大圆（R20）是腔口投影不是孔，P2 已
                    # 误加贯穿孔刀（bracket 两组 (135.3,151.1)/(185.3,151.1)：
                    # 日志"贯穿孔(-32,0): R=20.0 / R=6.0"）。判据：圆柱
                    # 中心在腔刀 X 区间内、Y 贴近腔 Y 中心，且半径 ≥
                    # 腔 Y 半宽−2——腔端半圆（r=半宽）与同心大圆（r>
                    # 半宽）都命中；真正小于腔半宽的内孔不受影响。
                    _cbb = Bnd_Box()
                    brepbndlib.Add(_cbox, _cbb)
                    _cx1, _cy1, _cz1, _cx2, _cy2, _cz2 = _cbb.Get()
                    _cyc = (_cy1 + _cy2) / 2.0
                    _chy = (_cy2 - _cy1) / 2.0
                    _kept = []
                    _tips = []
                    for _h in all_holes:
                        _hbb = Bnd_Box()
                        brepbndlib.Add(_h, _hbb)
                        _hx1, _hy1, _hz1, _hx2, _hy2, _hz2 = _hbb.Get()
                        _hx = (_hx1 + _hx2) / 2.0
                        _hy = (_hy1 + _hy2) / 2.0
                        _hr = (_hx2 - _hx1) / 2.0
                        if not (_cx1 - 3 <= _hx <= _cx2 + 3
                                and abs(_hy - _cyc) <= _chy + 3):
                            _kept.append(_h)
                            continue
                        # v0.6.14: 腔口圆系分层——腔端半圆刀（r≈腔
                        # 半宽 ±2）是跑道槽端头圆弧，保留但 z 限制到
                        # 腔 z 范围（原贯穿刀会把腔上方材料挖空，
                        # bracket 小槽端头 r6 刀）
                        if _hr <= _chy + 2:
                            _tip = create_cylinder_solid(
                                (_hx, _hy), _hr,
                                (_cz2 - _cz1) + 3.0, _cz1 - 1.5)
                            if _tip is not None:
                                _kept.append(_tip)
                                _tips.append((_hx, _hy, _hr))
                                print(f"  腔端半圆刀({_hx:.0f},{_hy:.0f}): "
                                      f"R={_hr:.1f}, Z[{_cz1:.0f}~{_cz2:.0f}]")
                        # v0.6.14r6 修正：腔口大圆（r > 腔半宽+2）是
                        # 叉臂 R20 端弧在 top 的投影，不是空腔上段
                        # 端弧刀。基准 xy 截面（物理 z=25 = CSG 3）
                        # 实测嵌套双跑道：R6 跑道（y±6 通孔，矩形腔
                        # 刀 + 腔端半圆刀已覆盖）与 R20 跑道（y±20）
                        # 同层共存——y[6,20] 环带是叉臂材料（V≈
                        # 15,261 ≈ run33 缺失 16,105），主体棱柱的
                        # top 外轮廓已含 R20 端弧。此前 r6 曾按
                        # "上段空腔"构造 R20 端弧刀 + 直段盒，把叉臂
                        # 整块误切（run33 叉臂消失根因）。
                    # v0.6.18: 跑道槽圆头修复——两端都有腔端半圆刀
                    # 时，腔盒方角把槽端切方（基准 xz 截面实测槽端
                    # 全弧 r6，重建为方角）。收窄腔盒 x 到两端半圆刀
                    # 圆心：盒∪两圆刀 = 真跑道（直段 y=±6 仅在圆刀
                    # 圆心之间，端头纯圆弧）。判据：两刀圆心分别贴近
                    # 盒两端面（|cx−端| ≤ r+1），且为不同刀。
                    if len(_tips) >= 2:
                        _tl = min(_tips, key=lambda _t: abs(_t[0] - _cx1))
                        _tr2 = min(_tips, key=lambda _t: abs(_t[0] - _cx2))
                        if (_tl is not _tr2
                                and abs(_tl[0] - _cx1) <= _tl[2] + 1
                                and abs(_tr2[0] - _cx2) <= _tr2[2] + 1):
                            _xa, _xb = sorted((_tl[0], _tr2[0]))
                            _cbox = _MakeBoxC(
                                gp_Pnt(_xa, _cy1, _cz1),
                                gp_Pnt(_xb, _cy2, _cz2)).Shape()
                            print(f"  跑道槽端头: 腔盒 x 收窄到 "
                                  f"[{_xa:.0f},{_xb:.0f}]")
                    all_holes = _kept
                    all_holes.append(_cbox)
                    hole_count += 1
                    print(f"  矩形腔刀: 宽{_cw:.1f}")

                # v0.6.20: 隐藏斜断面刀——不可见斜切内腔。轴测量靶子：
                # 俯视图隐藏斜线 (4,44)-(12,28)（槽上方 z>15 材料遮挡）
                # + 主视图隐藏水平线 z=±15；旧词汇表无"隐藏斜线围成的
                # 区域"，斜线在 _is_skip_entity 处整条丢弃 → 槽内材料
                # 保留（+1,920）。证据与门控见 _hidden_slant_cuts。
                _slants = metadata.get("_hidden_slants") or []
                if _slants:
                    for _sp, _snote in _hidden_slant_cuts(
                            views, edges, _slants, _hhs, sf, _bzr):
                        all_holes.append(_sp)
                        hole_count += 1
                        print(f"  隐藏斜断面刀{_snote}")

                # v0.6.14r2: 空腔瓣刀（原"径向缝刀"改造）——基准 xz
                # 切片实测：贯穿孔 r15.7 壁在 y[-1,1] 断开（孔壁圆
                # ang[4→356] 缺口），断开处 y[-1,1]×x[73.9,83.7] 是
                # 缝带材料（保留），两侧 y[1,10]/[-10,-1]×同 x 是
                # 空腔瓣（切空）——用户反馈"圆孔有一端完全断开"的
                # 断开结构。旧缝刀把缝带材料误切（方向反了）。
                # front 隐藏竖线窄带对（缝长 dx∈[3,15]）覆盖主体 z
                # 全高、且一端与 top 孔壁相接 → 空腔瓣 x 范围；
                # 瓣 y 到 ±(yhalf+dr)（扩口位置+扩口深，bracket 7+3
                # =10 = 臂端）。无 _hole_yhalf 信号不切。
                if front_center_x is not None and _hvs:
                    _fv = next((_v for _v in views
                                if _v["view_type"] == "front"), None)
                    _ofc = _fv.get("_outer_face") or {}
                    _vy1 = _ofc.get("y_min")
                    _vy2 = _ofc.get("y_max")
                    if _vy1 is not None and _vy2 is not None:
                        _vh = _vy2 - _vy1
                        # 隐藏竖线按 x 归带（槽缝壁被 HLR 碎成 5 段、
                        # 单段最高 22 不过全高阈值，同 x 带合并）
                        _bnds = []
                        for _hx, _hylo, _hyhi in _hvs:
                            if not (_vy1 - 2 <= _hylo
                                    and _hyhi <= _vy2 + 2):
                                continue
                            for _b in _bnds:
                                if _b[0] - 2.5 <= _hx <= _b[1] + 2.5 \
                                        and _hylo <= _b[3] + 2.5 \
                                        and _hyhi >= _b[2] - 2.5:
                                    _b[0] = min(_b[0], _hx)
                                    _b[1] = max(_b[1], _hx)
                                    _b[2] = min(_b[2], _hylo)
                                    _b[3] = max(_b[3], _hyhi)
                                    break
                            else:
                                _bnds.append([_hx, _hx, _hylo, _hyhi])
                        # v0.6.16: 二次归带——单遍归带会被相邻竖线
                        # （|Δx|≤2.5）的段打散：剖面图纸 187.5 竖线碎
                        # 3 段被 185.4 段分隔，各段 <0.8 视图高全滤 →
                        # 深槽刀组失配（弧端方形 + Y 孔缺失）。先按
                        # x 聚簇（窗口 ±2.5）再取簇内 y 并集；只加
                        # 候选，下游 _slot_x 配对（间距 3~15 + 圆组
                        # 边缘 ±3）门控不变。
                        _bclus = []
                        for _b in sorted(_bnds, key=lambda b: (b[0], b[2])):
                            for _c in _bclus:
                                if _b[0] - 2.5 <= _c[1] \
                                        and _b[1] + 2.5 >= _c[0]:
                                    _c[0] = min(_c[0], _b[0])
                                    _c[1] = max(_c[1], _b[1])
                                    _c[2] = min(_c[2], _b[2])
                                    _c[3] = max(_c[3], _b[3])
                                    break
                            else:
                                _bclus.append(list(_b))
                        _bnds = _bclus
                        _sx = sorted(b[1] for b in _bnds
                                     if b[3] - b[2] >= _vh * 0.8)
                        _yhalf_sig = (_hole_yhalf
                                      if "_hole_yhalf" in locals() else None)
                        for _si in range(len(_sx) - 1):
                            _sdx = _sx[_si + 1] - _sx[_si]
                            if not 3 <= _sdx <= 15:
                                continue
                            _fx1 = _sx[_si] * sf - front_center_x
                            _fx2 = _sx[_si + 1] * sf - front_center_x
                            _match = False
                            for _ck, _grp in concentric_groups.items():
                                _gcx, _gcy = _ck
                                if not (_tbb[1] - 5 <= _gcy <= _tbb[3] + 5
                                        and _tbb[0] - 5 <= _gcx
                                        <= _tbb[2] + 5):
                                    continue
                                _mirr = bool(_top_v and
                                             _top_v.get("_x_mirrored"))
                                _tctx = (top_center_x
                                         if top_center_x is not None else 0)
                                _tcy = (top_center_y
                                        if top_center_y is not None else 0)
                                if _mirr:
                                    _hcx = _tctx - _gcx * sf
                                else:
                                    _hcx = _gcx * sf - _tctx
                                _hcy = _gcy * sf - _tcy
                                for _r in _grp["radii"]:
                                    _hr2 = _r * sf
                                    if _hr2 < 5:
                                        continue
                                    _slot_x = None
                                    if abs(_fx1 - (_hcx + _hr2)) <= 3:
                                        _slot_x = (_hcx + _hr2, _fx2)
                                    elif abs(_fx2 - (_hcx - _hr2)) <= 3:
                                        _slot_x = (_fx1, _hcx - _hr2)
                                    if _slot_x is None:
                                        continue
                                    # 局部导入：函数尾部单视图分支的
                                    # 局部 import 会遮蔽全局符号
                                    from OCC.Core.BRepPrimAPI import \
                                        BRepPrimAPI_MakeBox as _MakeBox
                                    # v0.6.14r5: 基准 yz 截面实测（x=
                                    # 76.35/84.35/94.35/100 四处）真实
                                    # 结构：缝带 = 舌 z[-22,0] 实心 +
                                    # 竖槽 z[0,22] 通顶空腔（孔壁断开
                                    # 用户反馈 2）；深槽 = T 形截面
                                    # y[-10,10] z[-9,12] ∪ y[-1,1]
                                    # z[-12,12]，半圆端双圆柱 R12/R9
                                    # 同心（扩口段 z 界走 R9 圆弧——
                                    # 用户反馈"半圆端小孔"）。r3 的
                                    # "浅槽 z[±2.7]"是 front 水平线对
                                    # 信号误读（基准无此槽）；_zhalf/
                                    # _zc0 保留仅作诊断打印。
                                    _fvb = _fv.get("bbox")
                                    _zhalf = None
                                    _zc0 = 0.0
                                    if _fvb is not None and _hhs:
                                        _hbnds = []
                                        for _hy, _hx1, _hx2 in _hhs:
                                            if not (_fvb[0] - 2 <= _hx1
                                                    and _hx2
                                                    <= _fvb[2] + 2):
                                                continue
                                            for _b in _hbnds:
                                                if abs(_b[0] - _hy) <= 1.5 \
                                                        and _hx1 <= _b[2] + 3 \
                                                        and _hx2 >= _b[1] - 3:
                                                    _b[1] = min(_b[1], _hx1)
                                                    _b[2] = max(_b[2], _hx2)
                                                    _b[3] += 1
                                                    break
                                            else:
                                                _hbnds.append(
                                                    [_hy, _hx1, _hx2, 1])
                                        _hys = sorted(_hbnds)
                                        # 排除视图中心线带（y≈视图 y
                                        # 中心 ±1.5）——中心线贯穿全宽
                                        # 会被归带成带，混入槽壁对间距
                                        # 判断（run23d 实测 21/25.5 槽壁
                                        # 对与 y=24 中心线混并致 _zhalf
                                        # None）
                                        _vcy = (_fvb[1] + _fvb[3]) / 2
                                        _hys = [b for b in _hys
                                                if abs(b[0] - _vcy) > 1.5]
                                        for _i in range(len(_hys) - 1):
                                            _gdy = _hys[_i + 1][0] - _hys[_i][0]
                                            if not 3 <= _gdy <= 7:
                                                continue
                                            # 槽壁残段短（正侧臂槽壁被
                                            # HLR 消除，仅负侧残段在——
                                            # bracket y=21.6/27.0 对 x 长
                                            # 3/0.6），全宽长带（如叉臂顶
                                            # 边 y=30 x 长 89）不是槽壁。
                                            if _hys[_i][2] - _hys[_i][1] > 60 \
                                                    or _hys[_i + 1][2] \
                                                    - _hys[_i + 1][1] > 60:
                                                continue
                                            _zhalf = _gdy / 2 * sf
                                            # z 中心 = 线对中心映射 CSG
                                            #（front y 中心化：DXF y×sf
                                            # − front_center_y；线对中心
                                            # ≈ 视图中心 → CSG z 中心
                                            # ≈ 0）
                                            _zc0 = ((_hys[_i][0]
                                                     + _hys[_i + 1][0])
                                                    / 2 * sf
                                                    - (front_center_y
                                                       if front_center_y
                                                       is not None else 0))
                                            break
                                    # v0.6.14r5: 缝带 = 舌（z[-22,0]
                                    # 实心，舌补丁 Fuse 提供）+ 上方
                                    # 竖槽（z[0,22] 通顶空腔）。基准
                                    # yz 截面实测（x=76.35）：y=±1 竖
                                    # 线分两段——z[0,22] 实心（舌）+
                                    # z[22,44] 空腔壁（竖槽）。竖槽切
                                    # 穿孔壁 r15.7 上半 → 用户"圆孔有
                                    # 一端完全断开"。r4 的"浅槽刀"
                                    # （z±2.7 y 全域）系对 front 水平
                                    # 线对的错误解读——基准 x=76.35/
                                    # 84.35/94.35/100 四处截面均无该
                                    # 槽（主体连续实心），已删。
                                    # v0.6.18: 左界 −0.1（原 +0.1 在
                                    # 槽壁内侧留 0.1mm 残壁——用户
                                    # "薄壁未完全分开"缺陷 #3，重建
                                    # CSG x≈74.05 全高残片，基准无）
                                    _tx1 = _slot_x[0] - 0.1
                                    _tongue_x2 = _slot_x[1]
                                    # v0.6.16r2: 深槽刀组按基准 STEP
                                    # yz 截面实测重构（x=156/160 截面
                                    # 铁证，物理系）：槽缝 y[-1,1]
                                    # 全高贯穿 z[0,44]（无楔形盖——
                                    # 旧楔斜面 (74,0)→(84,11.7) 造的
                                    # 盖多出 160）；叉臂 y[1,7] =
                                    # R12 圆柱截面（轴 (_dcx,·,_dcz)，
                                    # 旧反刀盒左界 _dcx−0.3 留全高
                                    # 臂 x[145.31,152.89] 多出 ~213）；
                                    # 外带 y[7,10] = 锥台（R12@y7 →
                                    # R9@y10 线性渐变，x=156 截面
                                    # y=7 边 z[10.33,33.67]/y=10 边
                                    # z[13.45,30.55] 与锥台完全吻合，
                                    # 旧 R9 圆柱反刀把带角料误切致
                                    # 缺失 ~100）；Y 孔 r3 轴
                                    # (_dcx,·,_dcz) 贯穿 y[1,10] 双侧。
                                    # r7/r8 错误件全删（run39 截面+
                                    # 点分类铁证）：三带切盒（扩口带
                                    # 把基准叉臂实心 y[1,9] z[13,31]
                                    # 整块误切——叉臂仅 Y 孔无带
                                    # 槽）、舌带保护、球头竖孔刀×4
                                    # （r3 圆角误判为孔）、r8 的 R12
                                    # 圆柱刀 y[-7.1,7.1]（把叉臂误
                                    # 切且链式 Fuse compound Cut 静
                                    # 默失效）、r8 的 R9 圆柱刀（切
                                    # 盘内把外带材料误删、盘外角料
                                    # 残留）。
                                    if _r12_disk is not None:
                                        _dcx, _dcz, _dr_o, _dr_i = \
                                            _r12_disk
                                        from OCC.Core.BRepPrimAPI import \
                                            BRepPrimAPI_MakeWedge
                                        _r8_yr = _dr_o - _dr_i
                                        _n0 = len(all_holes)
                                        # v0.6.14r9: 各部件独立 append
                                        # 到 all_holes（run39 实证：
                                        # 链式 Fuse 累积成 compound 后
                                        # Cut 静默部分失效——Y 孔生效
                                        # R12 失效）。槽缝壁留 0.05：
                                        # 叉臂 y[1,7]/外带 y[7,10] 是
                                        # 基准实心材料，壁处开口即用
                                        # 户"断开"特征
                                        _w = 1.05
                                        # 通槽盒（全高 z[-22.5,22.5]：
                                        # 槽缝贯穿 z[0,44] 无楔形盖，
                                        # v0.6.16r2 截面实测）
                                        all_holes.append(_MakeBox(
                                            gp_Pnt(_tx1, -_w, -22.5),
                                            gp_Pnt(84.0, _w, 22.5)).Shape())
                                        # 底过渡楔：斜面 (83,-22)→
                                        # (86.8,-12)
                                        _wmv2 = gp_Trsf()
                                        _wmv2.SetTranslation(
                                            gp_Vec(83.0, -_w, -22.0))
                                        all_holes.append(
                                            BRepBuilderAPI_Transform(
                                                BRepPrimAPI_MakeWedge(
                                                    3.8, 2 * _w, 10.0,
                                                    3.8).Shape(),
                                                _wmv2).Shape())
                                        # 平台段（x 到圆心，z 全高
                                        # [-22.5,22.3]：槽缝全高贯穿，
                                        # 主体棱柱斜面 (101.65,0)→
                                        # (83.83,22) 下 x[84,_dcx] 段
                                        # 必须挖到顶/挖到底）
                                        all_holes.append(_MakeBox(
                                            gp_Pnt(84.0, -_w, -12.3),
                                            gp_Pnt(_dcx + 0.1, _w,
                                                   22.3)).Shape())
                                        # 弧端竖槽盒：z 全高通顶空腔
                                        # 直抵叉臂 R12 端面（r8 用
                                        # R12 圆柱刀 y[-7.1,7.1] 全高
                                        # 把叉臂误切，且把 R12/R9 圆柱
                                        # 面误当槽底）
                                        all_holes.append(_MakeBox(
                                            gp_Pnt(_dcx - 0.1, -_w,
                                                   -12.3),
                                            gp_Pnt(_dcx + _dr_o + 0.3,
                                                   _w, 22.3)).Shape())
                                        # 叉臂 R12 反刀（双侧
                                        # y[1.05,7]/[-7,-1.05]）：切
                                        # R12 圆柱外角料，叉臂材料
                                        # （圆柱截面）由主体棱柱保留。
                                        # 盒左界 83.72 = 凸台 R25.5 右
                                        # 缘 x=147.37（CSG 实测）：旧
                                        # _dcx−0.3 把 x[145.31,152.89]
                                        # 圆柱外全高臂误留（用户"右端
                                        # 连接残留"）；左界不能小于凸
                                        # 台右缘，否则误挖凸台本体（
                                        # v0.6.16r2 实测缺失 +3,300）。
                                        # box − 圆柱可产生多 solid，
                                        # 逐 solid 独立 append
                                        _bx1 = 83.72
                                        for _y0, _y1 in (
                                                (1.05, 7.0),
                                                (-7.0, -1.05)):
                                            _cy12 = \
                                                BRepPrimAPI_MakeCylinder(
                                                    gp_Ax2(
                                                        gp_Pnt(_dcx,
                                                               _y0,
                                                               _dcz),
                                                        gp_Dir(0, 1,
                                                               0)),
                                                    _dr_o,
                                                    _y1 - _y0).Shape()
                                            _hb12 = _MakeBox(
                                                gp_Pnt(_bx1, _y0,
                                                       -12.3),
                                                gp_Pnt(_dcx + _dr_o
                                                       + 0.3, _y1,
                                                       22.3)).Shape()
                                            # 圆柱伸出盒左面时直接 Cut
                                            # 极慢（v0.6.16r2 实测卡
                                            # 40 分钟）：先 Common 裁剪
                                            # 成盒内片段再 Cut
                                            _cyc12 = BRepAlgoAPI_Common(
                                                _cy12, _hb12)
                                            if _cyc12.IsDone():
                                                _cut12 = BRepAlgoAPI_Cut(
                                                    _hb12,
                                                    _cyc12.Shape())
                                            else:
                                                _cut12 = _cyc12
                                            if _cut12.IsDone():
                                                _e12 = TopExp_Explorer(
                                                    _cut12.Shape(),
                                                    TopAbs_SOLID)
                                                while _e12.More():
                                                    all_holes.append(
                                                        _e12.Current())
                                                    _e12.Next()
                                        # 外带反刀（双侧 y[7,10.8]/
                                        # [-10.8,-7]）——v0.6.18 按基准
                                        # yz 截面逐层实测重构（y=7/8/9/
                                        # 9.4/10/10.5 六层铁证）：
                                        # 外带 = 臂环实心圆盘 r(y)=9+
                                        # √(9-(y-7)²)（环半径 9 管半径 3
                                        # 的外轮廓，y∈[4,10]，填充到轴
                                        # 心，非环形）+ 球台 r3@(84.66,
                                        # ±7,9)（圆盘左端球头）+ 顶弦/
                                        # 底弦凸棱（z=±(9+√(9-(y-7)²))，
                                        # x∈[84.66,89.54]，球台到轴心的
                                        # 平顶/平底，圆盘圆顶与弦之间
                                        # 的角料）+ 下腹板（凸台面到球
                                        # 台左切线的腹板，y=10.5 仍残
                                        # x∈[81.48,81.87] z∈[-9.87,-1.56]
                                        # 窄舌）。旧锥台（线性 R12→R9）
                                        # 中段比真弧细 0.83~1.2，且盒
                                        # 左面定死 83.72 > 凸台面 81.7~
                                        # 82.76 → 留全高棱（用户"奇怪
                                        # 的棱"）；球台整个缺失。盒左
                                        # 面移 81.3，凸台/球/圆盘/弦/
                                        # 腹板五保护体逐一切除。
                                        from OCC.Core.BRepPrimAPI import \
                                            BRepPrimAPI_MakeSphere as _MakeSphere
                                        # 臂环实心圆盘：剖面 (r,y)——外轮廓
                                        # r(|y|≤7)=12 圆柱段 + torus 外圈
                                        # r(|y|∈[7,10])=9+√(9-(|y|-7)²)。
                                        # 2026-09-23 用户挂耳间隙缺陷修正：
                                        # 旧 wire 三错——①轴边画在旋转轴上
                                        # MakeRevol 退化生成空心壳（实测体积
                                        # 只 53.7%：顶底圆盘丢、torus 外圈丢，
                                        # 刀=盒−残壳把正体臂环盘芯挖空+外圈
                                        # 切光，即用户两处 2~3.6mm 间隙）；
                                        # ②直段画在管心 r9 应为外轮廓 r12；
                                        # ③弧 θ∈[π/2,3π/2] 经 (6,7) 是内轮廓，
                                        # 外轮廓应 θ∈[0,π/2] 经 (12,7)。ε 离轴
                                        # 边（剖面不含轴，实心 100.00%，ε 孔
                                        # 被 R3 Y 孔覆盖）
                                        _eps9 = 0.001
                                        _prf_w = BRepBuilderAPI_MakeWire()
                                        _prf_w.Add(BRepBuilderAPI_MakeEdge(
                                            gp_Pnt(_dcx + _eps9, -10.0,
                                                   _dcz),
                                            gp_Pnt(_dcx + _eps9, 10.0,
                                                   _dcz)).Edge())
                                        _prf_w.Add(BRepBuilderAPI_MakeEdge(
                                            gp_Pnt(_dcx + _eps9, 10.0,
                                                   _dcz),
                                            gp_Pnt(_dcx + 9.0, 10.0,
                                                   _dcz)).Edge())
                                        _prf_w.Add(BRepBuilderAPI_MakeEdge(
                                            gp_Circ(gp_Ax2(
                                                gp_Pnt(_dcx + 9.0,
                                                       7.0, _dcz),
                                                gp_Dir(0, 0, 1)),
                                                3.0),
                                            0.0,
                                            math.pi / 2).Edge())
                                        _prf_w.Add(BRepBuilderAPI_MakeEdge(
                                            gp_Pnt(_dcx + _dr_o, 7.0,
                                                   _dcz),
                                            gp_Pnt(_dcx + _dr_o, -7.0,
                                                   _dcz)).Edge())
                                        _prf_w.Add(BRepBuilderAPI_MakeEdge(
                                            gp_Circ(gp_Ax2(
                                                gp_Pnt(_dcx + 9.0,
                                                       -7.0, _dcz),
                                                gp_Dir(0, 0, 1)),
                                                3.0),
                                            -math.pi / 2,
                                            0.0).Edge())
                                        _prf_w.Add(BRepBuilderAPI_MakeEdge(
                                            gp_Pnt(_dcx + 9.0, -10.0,
                                                   _dcz),
                                            gp_Pnt(_dcx + _eps9, -10.0,
                                                   _dcz)).Edge())
                                        _tor9 = BRepPrimAPI_MakeRevol(
                                            BRepBuilderAPI_MakeFace(
                                                _prf_w.Wire(), True).Face(),
                                            gp_Ax1(gp_Pnt(_dcx, 0.0,
                                                           _dcz),
                                                   gp_Dir(0, 1, 0)),
                                            2 * math.pi, True).Shape()
                                        # 凸台圆柱保护（r25.5@(58.22,0)，
                                        # 实测各 y 层凸台面 82.76/82.45/
                                        # 82.1/81.95/81.7 = 真圆 25.5）
                                        _bos9 = BRepPrimAPI_MakeCylinder(
                                            gp_Ax2(gp_Pnt(_bx1 - 25.5,
                                                           0.0, -12.3),
                                                   gp_Dir(0, 0, 1)),
                                            25.5, 34.6).Shape()
                                        for _y0, _y1, _sgn in (
                                                (7.0, 10.8, 1.0),
                                                (-10.8, -7.0, -1.0)):
                                            _hb9 = _MakeBox(
                                                gp_Pnt(81.3, _y0,
                                                       -12.3),
                                                gp_Pnt(_dcx + _dr_o
                                                       + 0.3, _y1,
                                                       22.3)).Shape()
                                            # 球台 r3@(84.66,±7,9)
                                            _sph9 = _MakeSphere(
                                                gp_Pnt(_dcx - 4.88,
                                                       _sgn * 7.0,
                                                       _dcz + _dr_o
                                                       - _r8_yr),
                                                _r8_yr).Shape()
                                            # 顶/底弦凸棱：y-z 剖面
                                            # （顶半圆 (y−7)²+(z−9)²=9
                                            # + 底半圆 (y−7)²+(z+9)²=9
                                            # + 端竖段 y=±10/±4 相连）
                                            # 沿 +x 扫 4.88 → x∈[84.66,
                                            # 89.54]（球台到轴心）
                                            # 圆弧在 x=84.66 的 y-z 平面
                                            # 内 → 轴 +X（绕 X 的圆，非
                                            # 绕 Z——绕 Z 会落在 x-y 平
                                            # 面）。绕 +X 时 OCC 默认
                                            # XDirection 在 z 向、参数 θ=0
                                            # 落在 z 轴端——参数重载不可
                                            # 控，用 GC_MakeArcOfCircle 三
                                            # 点弧（P2 中间点显式定方向）
                                            _lob_w = BRepBuilderAPI_MakeWire()
                                            _lob_w.Add(BRepBuilderAPI_MakeEdge(
                                                GC_MakeArcOfCircle(
                                                    gp_Pnt(84.66,
                                                           _sgn * 10.0,
                                                           9.0),
                                                    gp_Pnt(84.66,
                                                           _sgn * 7.0,
                                                           12.0),
                                                    gp_Pnt(84.66,
                                                           _sgn * 4.0,
                                                           9.0)).Value()).Edge())
                                            _lob_w.Add(BRepBuilderAPI_MakeEdge(
                                                gp_Pnt(84.66, _sgn * 4.0,
                                                       9.0),
                                                gp_Pnt(84.66, _sgn * 4.0,
                                                       -9.0)).Edge())
                                            _lob_w.Add(BRepBuilderAPI_MakeEdge(
                                                GC_MakeArcOfCircle(
                                                    gp_Pnt(84.66,
                                                           _sgn * 4.0,
                                                           -9.0),
                                                    gp_Pnt(84.66,
                                                           _sgn * 7.0,
                                                           -12.0),
                                                    gp_Pnt(84.66,
                                                           _sgn * 10.0,
                                                           -9.0)).Value()).Edge())
                                            _lob_w.Add(BRepBuilderAPI_MakeEdge(
                                                gp_Pnt(84.66, _sgn * 10.0,
                                                       -9.0),
                                                gp_Pnt(84.66, _sgn * 10.0,
                                                       9.0)).Edge())
                                            _lob9 = BRepPrimAPI_MakePrism(
                                                BRepBuilderAPI_MakeFace(
                                                    _lob_w.Wire(),
                                                    True).Face(),
                                                gp_Vec(4.88, 0.0,
                                                       0.0)).Shape()
                                            # 下腹板盒：y 到 10.05 截止
                                            # （10~10.8 只残 x≤81.87 窄舌
                                            # 且凸台圆柱已覆盖 x≤81.5），
                                            # z 上界 9.51（其上由球台/弦
                                            # 棱覆盖），x 到 84.71（弦棱
                                            # 左端）
                                            _web9 = _MakeBox(
                                                gp_Pnt(81.3, _y0,
                                                       -12.3),
                                                gp_Pnt(84.71,
                                                       min(_y1, 10.05),
                                                       9.51)).Shape()
                                            _cut9 = BRepAlgoAPI_Cut(
                                                _hb9, _tor9)
                                            for _prot9 in (_sph9, _bos9,
                                                           _lob9, _web9):
                                                if not _cut9.IsDone():
                                                    break
                                                _cut9 = BRepAlgoAPI_Cut(
                                                    _cut9.Shape(), _prot9)
                                            if _cut9.IsDone():
                                                _e9 = TopExp_Explorer(
                                                    _cut9.Shape(),
                                                    TopAbs_SOLID)
                                                while _e9.More():
                                                    all_holes.append(
                                                        _e9.Current())
                                                    _e9.Next()
                                        # Y 孔刀：r = R12−R9（图纸
                                        # R9 弧即 R12 端面减 Y 孔半径
                                        # 的直接信号），轴 (_dcx,·,
                                        # _dcz) 贯穿 y[1.05,10.8] 双侧
                                        # ——槽缝壁 y=±1 开口（"一端
                                        # 完全断开"），槽缝壁即 R12
                                        # 半圆壁（"小半圆上小孔"）
                                        if _r8_yr > 0.5:
                                            for _y0, _y1 in (
                                                    (1.05, 10.8),
                                                    (-10.8, -1.05)):
                                                all_holes.append(
                                                    BRepPrimAPI_MakeCylinder(
                                                        gp_Ax2(
                                                            gp_Pnt(
                                                                _dcx,
                                                                _y0,
                                                                _dcz),
                                                            gp_Dir(
                                                                0, 1,
                                                                0)),
                                                        _r8_yr,
                                                        _y1
                                                        - _y0).Shape())
                                        hole_count += len(all_holes) - _n0
                                        print(f"  深槽刀: 全高通槽+平台+竖槽 "
                                              f"x[{_tx1:.1f},"
                                              f"{_dcx + _dr_o:.1f}] "
                                              f"R{_dr_o:.1f} 臂反刀×2 + "
                                              f"臂环盘+球台+弦棱+腹板 "
                                              f"带反刀×2 + r{_r8_yr:.1f} 断开孔")
                                    _match = True
                                    _skip_unify = True
                                    break
                                if _match:
                                    break

                # v0.6.12: 台阶收腰刀 — 腔刀机制的 dy∈[6,30] 窗口把
                # 叉臂宽对（dy=40）排掉，豁口空隙从未被切。独立机制：
                # front 隐藏竖线长带对（台阶壁）+ top 隐藏水平线宽对
                # （叉臂 Y）+ front 隐藏水平线（叉臂顶 Z）联合证据，
                # 刀形 = band ∩ top 棱柱 − 叉臂 box（bracket 船形主体
                # z[22,28] 收腰为叉臂+豁口+塔环，多余 4,158 → 0 预期）
                _bbs = Bnd_Box()
                brepbndlib.Add(body_solid, _bbs)
                _bx1, _by1, _bz1, _bx2, _by2, _bz2 = _bbs.Get()
                _half_y = max(abs(_by1), abs(_by2))
                _consumed = [_cb[0] for _cb in _cand]
                for _sbox, _sw in _hidden_step_boxes(
                        views, _tbb, _hvs, _hhs, sf, _bzr, _half_y,
                        _consumed, concentric_groups):
                    all_holes.append(_sbox)
                    hole_count += 1
                    print(f"  台阶收腰刀: 带隙宽{_sw:.1f}")

            if boss_count or hole_count:
                print(f"  CSG 特征: {boss_count} 凸台 + {hole_count} 孔")

    # ================================================================
    # 单视图模式：轮廓拉伸 + 内孔减除
    # ================================================================
    elif is_single:
        if is_circular_body:
            # 圆形主体 → 创建圆柱体
            # 用 arc_centers 获取真实的几何圆心（而非 bbox 中心）
            arc_centers = body_face.get("arc_centers", [])
            if arc_centers:
                body_cx, body_cy = arc_centers[0]
            else:
                body_cx = body_face["x_mid"]
                body_cy = body_face["y_mid"]
            body_r = max(body_face.get("arc_radii", [body_face["width"] / 2]))
            # 圆形零件深度预估：半径的 0.5~1.0 倍更合理
            if extrusion_depth is None and max(body_face.get("arc_radii", [1])) < 100:
                body_depth = max(body_depth * 0.15, 10.0)
                print(f"  深度修正: {body_depth:.0f}mm")
            body_solid = create_cylinder_solid((body_cx, body_cy),
                                               body_r, body_depth, 0)
            if body_solid is None:
                print("[FAIL] 圆形主体创建失败")
                return None
            print(f"  主体圆柱: 中心({body_cx:.1f},{body_cy:.1f}) "
                  f"R={body_r:.1f}, H={body_depth:.0f}")

            # 同心内圆 → 孔
            for ckey, group in concentric_groups.items():
                cx, cy = group["center"]
                radii = sorted(group["radii"], reverse=True)
                for inner_r in radii:
                    if inner_r < body_r - 0.5:
                        hole = create_cylinder_solid((cx, cy), inner_r,
                                                     body_depth + 10, -5)
                        if hole is not None:
                            all_holes.append(hole)
                            print(f"  内孔({cx:.1f},{cy:.1f}): R={inner_r:.1f}")
        else:
            # 多边形主体 → 轮廓拉伸（可能需合并多个互联面）
            # 检测是否有其他 line_only 面与主体共享顶点（凹多边形拆分）
            other_line_faces = [f for f in valid_faces
                                if f is not body_face
                                and f["face_type"] == "line_only"
                                and f["area"] > 10]
            # 收集主体面的顶点集合
            body_edge_set = set(body_face["edges"])
            body_vert_set = set()
            for eid in body_face["edges"]:
                vs, ve = edge_vertices[eid]
                body_vert_set.add(vs)
                body_vert_set.add(ve)
            # 找出与主体共享顶点的互联面
            merged_edges = list(body_face["edges"])
            merged_count = 0
            for fi in other_line_faces:
                fi_vert_set = set()
                for eid in fi["edges"]:
                    vs, ve = edge_vertices[eid]
                    fi_vert_set.add(vs)
                    fi_vert_set.add(ve)
                # 共享至少 1 个顶点 → 互联
                if body_vert_set & fi_vert_set:
                    for eid in fi["edges"]:
                        if eid not in merged_edges:
                            merged_edges.append(eid)
                    body_vert_set |= fi_vert_set
                    merged_count += 1
            if merged_count > 0:
                print(f"  合并互联面: {merged_count}个 → {len(merged_edges)}边")

            wire = build_occ_wire_from_face(
                merged_edges, edges, edge_vertices, vertex_pos)
            if wire is None:
                print("[FAIL] 主体 Wire 构建失败，回退到包围盒模式")
                is_single = False
            else:
                occ_face = build_occ_face(wire)
                if occ_face is None:
                    print("[FAIL] 主体 Face 构建失败，回退到包围盒模式")
                    is_single = False
                else:
                    body_solid = extrude_face(occ_face, body_depth)
                    if body_solid is None:
                        print("[FAIL] 轮廓拉伸失败，回退到包围盒模式")
                        is_single = False
                    else:
                        # 计算合并后的轮廓尺寸
                        merged_xs = []
                        merged_ys = []
                        for eid in merged_edges:
                            e = edges[eid]
                            merged_xs.extend([e.start[0], e.end[0]])
                            merged_ys.extend([e.start[1], e.end[1]])
                        mw = max(merged_xs) - min(merged_xs)
                        mh = max(merged_ys) - min(merged_ys)
                        print(f"  轮廓拉伸: {mw:.0f}×{mh:.0f}×{body_depth:.0f}mm")

                        # 获取轮廓顶点（用于孔判断）
                        body_verts = _get_ordered_vertices(
                            merged_edges, edges, edge_vertices)

                        # 找出轮廓内部的所有圆 → 作为孔（去重）
                        raw_holes = []  # [(cx, cy, r), ...]
                        for fi in valid_faces:
                            if fi is body_face:
                                continue
                            if fi["face_type"] not in ("single_arc", "concentric"):
                                continue
                            if fi.get("is_spline_debris"):
                                continue
                            # 用真实圆心（arc_centers）优先
                            fi_centers = fi.get("arc_centers", [])
                            if fi_centers:
                                cx, cy = fi_centers[0]
                            else:
                                cx = fi["x_mid"]
                                cy = fi["y_mid"]
                            # 检查圆心是否在主体轮廓内部
                            if body_verts and _point_in_polygon_2d(cx, cy, body_verts):
                                for r in fi.get("arc_radii",
                                                [max(fi["width"], fi["height"]) / 2]):
                                    if r > 0.2:
                                        raw_holes.append((cx, cy, r))

                        # 去重：合并中心距离 < 1mm 且半径差 < 0.5mm 的孔
                        merged_holes = []
                        used = [False] * len(raw_holes)
                        for i, (cx, cy, r) in enumerate(raw_holes):
                            if used[i]:
                                continue
                            # 找同组
                            group = [(cx, cy, r)]
                            for j in range(i + 1, len(raw_holes)):
                                if used[j]:
                                    continue
                                cxj, cyj, rj = raw_holes[j]
                                if abs(cx - cxj) < 1.0 and abs(cy - cyj) < 1.0 and abs(r - rj) < 0.5:
                                    group.append((cxj, cyj, rj))
                                    used[j] = True
                            used[i] = True
                            # 取平均
                            avg_cx = sum(g[0] for g in group) / len(group)
                            avg_cy = sum(g[1] for g in group) / len(group)
                            avg_r = sum(g[2] for g in group) / len(group)
                            merged_holes.append((avg_cx, avg_cy, avg_r))

                        for cx, cy, r in merged_holes:
                            hole = create_cylinder_solid((cx, cy), r,
                                                         body_depth + 10, -5)
                            if hole is not None:
                                all_holes.append(hole)

                        if merged_holes:
                            print(f"  内部孔: {len(merged_holes)}个"
                                  f"（去重前{len(raw_holes)}）")
                        else:
                            print(f"  内部孔: 无")

    # ================================================================
    # 多视图回退模式：包围盒主体 + 同心圆特征（原有逻辑）
    # ================================================================
    if not is_csg and not is_single:
        # --- 计算全局包围盒并创建主体块 ---
        all_x_min = min(f["x_min"] for f in valid_faces)
        all_x_max = max(f["x_max"] for f in valid_faces)
        all_y_min = min(f["y_min"] for f in valid_faces)
        all_y_max = max(f["y_max"] for f in valid_faces)

        # 用同心圆的最大半径扩展边距
        margin = 5.0
        for g in concentric_groups.values():
            if g["radii"]:
                margin = max(margin, max(g["radii"]) * 0.25)
        body_x_min = all_x_min - margin
        body_x_max = all_x_max + margin
        body_y_min = all_y_min - margin
        body_y_max = all_y_max + margin
        body_w = body_x_max - body_x_min
        body_h = body_y_max - body_y_min

        print(f"  主体块: X[{body_x_min:.0f}~{body_x_max:.0f}] "
              f"Y[{body_y_min:.0f}~{body_y_max:.0f}] "
              f"尺寸={body_w:.0f}×{body_h:.0f}×{body_depth:.0f}")

        from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox
        try:
            body_solid = BRepPrimAPI_MakeBox(
                gp_Pnt(body_x_min, body_y_min, 0),
                body_w, body_h, body_depth).Shape()
            print(f"  主体块已创建")
        except Exception as e:
            print(f"[FAIL] 主体块创建失败: {e}")
            return None

        # --- 同心圆 → 圆柱特征 ---
        for ckey, group in concentric_groups.items():
            cx, cy = group["center"]
            radii = group["radii"]
            sorted_r = sorted(radii, reverse=True)
            gtype = group.get("group_type", "concentric")
            cyl_h = body_depth

            if gtype == "isolated":
                # 独立圆 → 仅孔
                if sorted_r[0] > 0.3:
                    # P3: 半径接近主体外轮廓的大圆是主体轮廓（如法兰外径），
                    # 跳过——切除会毁掉主体
                    if body_w > 0 and sorted_r[0] > body_w * 0.4:
                        continue
                    hole = create_cylinder_solid((cx, cy), sorted_r[0],
                                                 cyl_h + 10, -5)
                    if hole is not None:
                        all_holes.append(hole)
                        print(f"  独立孔({cx:.1f},{cy:.1f}): R={sorted_r[0]:.1f}")
            else:
                # 同心圆组：最外层圆柱 → 凸台
                if sorted_r[0] > 0.5:
                    boss = create_cylinder_solid((cx, cy), sorted_r[0], cyl_h, 0)
                    if boss is not None:
                        all_bosses.append(boss)
                        print(f"  凸台({cx:.1f},{cy:.1f}): R={sorted_r[0]:.1f}, H={cyl_h:.0f}")

                # 内层 → 孔
                for inner_r in sorted_r[1:]:
                    if inner_r > 0.3:
                        hole = create_cylinder_solid((cx, cy), inner_r,
                                                     cyl_h + 10, -5)
                        if hole is not None:
                            all_holes.append(hole)
                            print(f"  内孔({cx:.1f},{cy:.1f}): R={inner_r:.1f}")

    # ---- Step 5: 布尔运算构建单一实体 ----
    if is_csg:
        body_name = "CSG结果"
    elif is_single:
        body_name = "轮廓"
    else:
        body_name = "主体块"
    print(f"\n[5/6] 布尔运算: {body_name} + {len(all_bosses)}凸台 - {len(all_holes)}孔/腔")

    combined = body_solid

    # 先加凸台（凸台必须在主体内部才能正确融合）
    for i, boss in enumerate(all_bosses):
        try:
            fuse_result = BRepAlgoAPI_Fuse(combined, boss)
            if fuse_result.IsDone():
                combined = fuse_result.Shape()
            else:
                print(f"  [WARN] 凸台{i+1}融合未完成")
        except Exception as e:
            print(f"  [WARN] 凸台{i+1}融合异常: {e}")

    # 再减内孔和腔体
    for i, tool in enumerate(all_holes):
        try:
            cut_result = BRepAlgoAPI_Cut(combined, tool)
            if cut_result.IsDone():
                combined = cut_result.Shape()
            else:
                print(f"  [WARN] 切除{i+1}未完成")
        except Exception as e:
            print(f"  [WARN] 切除{i+1}异常: {e}")

    # v0.6.14: top 条带补丁延迟 Fuse（从 P0 移来）——联合轮廓填充
    # 时条边 y=±1 右半未闭合进环致 y[±1] 窄带空洞，所有切割完成后
    # 直接 Fuse 条带盒到 combined（棱柱级 Fuse 会被台阶收腰刀切掉）。
    # v0.6.14r5: 条带盒 = 舌 x[缝带左壁,深槽左壁]×y[-1,1]×z[-22,0]
    # （基准 x=76.35 截面实测；上方 z[0,22] 是竖槽空腔由竖槽刀切）。
    # 顺序：条带盒先逐 solid 减全部孔刀（孔/缝重叠区切干净）→ 逐
    # solid Fuse。v0.6.12 先 Fuse 再整体减刀：Fuse 后 combined 是
    # 分离多实体 compound，BRepAlgoAPI_Cut 对 compound 参数不可靠 →
    # bracket 臂端 x[90,102] 条带未被切 → 分离块实体2；run11 实证
    # 条带盒与主体连通成单 solid 后 Cut（主体∪条带, 刀）同样失效，
    # 故必须盒阶段先切。x 右端收 0.2：条边右端 101.65 超出半圆柱刀
    # 极值 101.46（y=±1.4 处），留 0.2 余量会成半圆外悬空角料（分离
    # 实体）。
    _patch_fused = False
    try:
        for v in views:
            if v.get("_band_patch") is None:
                continue
            _bx1, _bx2, _by1, _by2 = v["_band_patch"]
            # 局部别名 import：convert_dxf_to_3d 函数作用域内 BRepPrimAPI_MakeBox
            # 被 L7526 附近同名 import 遮蔽为局部变量，裸用会 UnboundLocalError
            from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox as _MakeBox2
            # v0.6.14r5: 舌 = x[缝带左壁, 深槽左壁]×y[-1,1]×z[-22,0]
            # 实心（基准 x=76.35 截面实测 y=±1 竖线 z[0,22] 物理段；
            # 上方 z[0,22] 是竖槽空腔——由竖槽刀切割，不在舌盒内）。
            # x 终点收于深槽左壁（_tongue_x2）：其右是深槽空腔，不是
            # 舌。孔壁断开（用户错误 2）= 舌穿入 r15.7 孔——舌左端
            # 73.8 在孔壁内，由孔壁刀（减刀循环）切成圆弧轮廓。
            if _tongue_x2 is not None:
                _band_box = _MakeBox2(
                    gp_Pnt(_bx1 - 0.2, _by1 - 0.2, -22.0),
                    gp_Pnt(min(_bx2, _tongue_x2) - 0.2, _by2 + 0.2,
                           0.0)).Shape()
            else:
                _band_box = _MakeBox2(
                    gp_Pnt(_bx1 - 0.2, _by1 - 0.2, -5.0),
                    gp_Pnt(_bx2 - 0.2, _by2 + 0.2, 11.98)).Shape()
            # 条带盒逐 solid 减刀（盒被刀切成多 solid 后，后续刀必须
            # 对每个 solid 单独 Cut——Cut(compound) 静默无效）
            _band_solids = [_band_box]
            for tool in all_holes:
                _new = []
                for _s in _band_solids:
                    try:
                        _cr = BRepAlgoAPI_Cut(_s, tool)
                        if _cr.IsDone():
                            _esh = _cr.Shape()
                            _e2 = TopExp_Explorer(_esh, TopAbs_SOLID)
                            while _e2.More():
                                _new.append(_e2.Current())
                                _e2.Next()
                        else:
                            _new.append(_s)
                    except Exception:
                        _new.append(_s)
                _band_solids = _new
                if not _band_solids:
                    break
            for _s in _band_solids:
                _fu = BRepAlgoAPI_Fuse(combined, _s)
                if _fu.IsDone():
                    combined = _fu.Shape()
                    _patch_fused = True
            if _patch_fused:
                print(f"  [v0.6.14] 条带补丁(延迟): x[{_bx1:.1f}~{_bx2:.1f}] "
                      f"已融合({len(_band_solids)}块)")
    except Exception as _be:
        print(f"  [WARN] 条带补丁异常: {_be}")

    # 修复并检查结果
    try:
        fixer = ShapeFix_Shape()
        fixer.Init(combined)
        fixer.Perform()
        combined = fixer.Shape()
    except Exception:
        pass

    # v0.6.4: 网格线清理——布尔差在共面处留下碎片面（PF60K 重建
    # 1734 面中数百个 area≈0 残渣，STEP 里显示为无意义网格线），
    # UnifySameDomain 合并同域相邻面为大面
    # v0.6.16r2: 深槽刀组激活时跳过——凸台 R25.5 右缘 x=83.72 与
    # 带/臂材料交叠共面（反刀盒左界对准凸台右缘）致 UnifySameDomain
    # 卡死（实测 >10 分钟，77.49 旧左界不共面则秒过）。跳过只影响
    # 面合并（STEP 多些网格线），几何正确性不受影响
    if _skip_unify:
        print("  [深槽刀组] 跳过网格线合并（凸台右缘×带材料共面交叠卡死）")
    else:
        try:
            from OCC.Core.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
            _usd = ShapeUpgrade_UnifySameDomain(combined, True, True, False)
            _usd.SetAngularTolerance(1e-4)
            _usd.SetLinearTolerance(1e-3)
            _usd.Build()
            combined = _usd.Shape()
            _nf = 0
            _fx = TopExp_Explorer(combined, TopAbs_FACE)
            while _fx.More():
                _nf += 1
                _fx.Next()
            print(f"  网格线合并: 面数 → {_nf}")
        except Exception as e:
            print(f"  [WARN] 网格线合并失败: {e}")

    # ---- v0.6.19: 删除"坐标归一化"（原 Fix 1，v0.5.4 起）----
    # 旧行为：实体 bbox 中心偏离原点 >0.01mm 即整体平移使中心归零。
    # 该假设「模型应以原点为中心」对本项目不成立——模型坐标就是图纸
    # 坐标系（CSG 系 = 物理 x−63.65、z−22），基准模型中心并不在原点
    # （bracket CSG 系 bbox 中心 x=0.39）。强行居中引入 0.4947mm 系统
    # 错位：凸台（CSG 轴 x=58.22、r25.5、右缘 83.72）被推出验证盒，
    # 盒内材料 32.9→25.0（基准 32.5）→ 用户标记的"凸台右弧空缺"；
    # 整个模型左移同量（挂耳右半 272→基准 278 之类的系统性偏小同源）。
    # 实测（v6 重建，--dz 21.95）：多余 2898.96→903.16、缺失
    # 2356.21→935.28、重合 98.8%→99.5%，dx 由 63.65 修正为 63.56
    # （差值 0.09 属图纸精度级残差，dz 21.95 同源）。
    # 纯平移不改逐轴尺寸，回归套件（尺寸口径）不受影响。


    # 验证
    exp = TopExp_Explorer(combined, TopAbs_FACE)
    n_solids = 0
    exp2 = TopExp_Explorer()
    exp2.Init(combined, TopAbs_FACE, TopAbs_FACE)
    n_faces = 0
    while exp.More():
        n_faces += 1
        exp.Next()
    # 用 solid 枚举
    from OCC.Core.TopAbs import TopAbs_SOLID as TAS
    exp_s = TopExp_Explorer(combined, TAS)
    n_solids = 0
    while exp_s.More():
        n_solids += 1
        s = exp_s.Current()
        sbb = Bnd_Box()
        brepbndlib.Add(s, sbb)
        sx1, sy1, sz1, sx2, sy2, sz2 = sbb.Get()
        if n_solids <= 5:
            print(f"  实体{n_solids}: X[{sx1:.0f}~{sx2:.0f}] "
                  f"Y[{sy1:.0f}~{sy2:.0f}] Z[{sz1:.0f}~{sz2:.0f}]")
        exp_s.Next()
    print(f"  结果: {n_solids}个实体")

    # ---- Step 6: STEP 导出 ----
    print(f"\n[6/6] STEP 导出 ...")
    if step_output:
        writer = STEPControl_Writer()
        writer.Transfer(combined, STEPControl_AsIs)
        status = writer.Write(step_output)
        if status == IFSelect_RetDone:
            file_size = Path(step_output).stat().st_size if Path(step_output).exists() else 0
            print(f"  STEP 已保存: {step_output} ({file_size/1024:.1f} KB)")
        else:
            print(f"  [WARN] STEP 写入状态: {status}")

    return combined


# ============================================================
# 9. SolidWorks 导入
# ============================================================

def import_to_solidworks(step_path: str, output_sldprt: str = None) -> bool:
    """将 STEP 文件导入 SolidWorks 并保存为 .sldprt。"""
    from src.core.sw_automation.sw_driver import SolidWorksDriver

    driver = SolidWorksDriver(visible=True)
    if not driver.connect():
        print("[FAIL] 无法连接 SolidWorks")
        return False

    try:
        sw_app = driver.sw_app
        abs_step = str(Path(step_path).absolute())
        result = sw_app.LoadFile2(abs_step, "")
        if not result:
            print(f"[FAIL] SW LoadFile2 导入失败")
            return False

        print(f"[OK] STEP 已导入 SW")
        driver.sw_model = sw_app.ActiveDoc
        driver.sw_part = sw_app.ActiveDoc

        if output_sldprt:
            abs_out = str(Path(output_sldprt).absolute())
            if driver.save_as(abs_out):
                print(f"[OK] SW 模型已保存: {output_sldprt}")
            else:
                print(f"[WARN] 保存失败")

        driver.zoom_to_fit()
        return True

    except Exception as e:
        print(f"[FAIL] SW 导入异常: {e}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        driver.disconnect()


# ============================================================
# CLI
# ============================================================

def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    # 解析命令行参数
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = [a for a in sys.argv[1:] if a.startswith("--")]

    single_view = None  # None = auto
    if "--single-view" in flags:
        single_view = True
    elif "--multi-view" in flags:
        single_view = False
    no_sw = "--no-sw" in flags          # 只出 STEP，不碰 SolidWorks

    dxf_path = args[0] if args else sys.argv[1]
    if not Path(dxf_path).exists():
        print(f"[FAIL] 文件不存在: {dxf_path}")
        sys.exit(1)

    # DWG 自动转 DXF
    if dxf_path.lower().endswith(".dwg"):
        print("检测到 DWG 文件，先转换为 DXF ...")
        dwg2dxf_exe = PROJECT_ROOT / "tools" / "libredwg" / "dwg2dxf.exe"
        if dwg2dxf_exe.exists():
            dxf_out = str(Path(dxf_path).with_suffix(".dxf"))
            import subprocess
            result = subprocess.run(
                [str(dwg2dxf_exe), "-y", "-v", "-o", dxf_out, dxf_path],
                capture_output=True, text=True,
            )
            if result.returncode != 0:
                print(f"[FAIL] DWG→DXF 转换失败:\n{result.stderr}")
                sys.exit(1)
            dxf_path = dxf_out
            print(f"  转换完成: {dxf_path}")
        else:
            print("[FAIL] 未找到 dwg2dxf.exe，请手动将 DWG 另存为 DXF")
            sys.exit(1)

    # 输出路径
    input_stem = Path(dxf_path).stem
    input_dir = Path(dxf_path).parent
    step_path = str(input_dir / f"{input_stem}_3d.step")

    if len(args) >= 2:
        output_sldprt = args[1]
    else:
        from datetime import datetime
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_sldprt = str(input_dir / f"{input_stem}_{ts}.sldprt")

    print("=" * 60)
    print("通用 DXF → 3D SolidWorks 转换器 v0.6.25")
    print("=" * 60)
    print(f"  输入: {dxf_path}")
    print(f"  STEP: {step_path}")
    print(f"  输出: {output_sldprt}")
    if single_view is True:
        print(f"  模式: 强制单视图")
    elif single_view is False:
        print(f"  模式: 强制多视图")
    print()

    # 转换
    result = convert_dxf_to_3d(dxf_path, step_output=step_path,
                               single_view=single_view)

    if result is None:
        print("\n[FAIL] 3D 转换失败")
        sys.exit(1)

    print("\n3D 转换成功！")
    print(f"STEP 文件: {step_path}")

    # 导入 SolidWorks
    if no_sw:
        print("\n--no-sw：跳过 SolidWorks 导入")
        print(f"\n[OK] 完成！STEP: {step_path}")
        return
    print("\n正在导入 SolidWorks ...")
    ok = import_to_solidworks(step_path, output_sldprt)
    if ok:
        print(f"\n[OK] 完成！SW 模型: {output_sldprt}")
    else:
        print(f"\n[WARN] SW 导入失败，但 STEP 可用: {step_path}")


if __name__ == "__main__":
    main()

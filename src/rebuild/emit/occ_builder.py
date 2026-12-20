# -*- coding: utf-8 -*-
"""特征树 → OCC B-rep（精确实体）（ARCHITECTURE §5 emit 层的 OCC 侧）。

    python -m src.rebuild.emit.occ_builder --demo    # 自证：建模 + 体积核对（需 cad-occt）

## 这一层是什么、不是什么

特征树是**符号层**（每个数字都是 `Claim`，每个特征都有依据与置信度），OCC 是
**几何层**。夹在中间的发射器只做一件事：把**已定型的** Claim 翻译成 OCC 的
"面 + 布尔"。因此本模块：

* **不做几何推理**，也不补默认值 —— `features/library.py` 的契约说"缺参数就报
  `KeyError`，绝不默认 0"，这里同样：缺参数、类型未定（孔/凸台歧义未消解）
  一律抛 `OccBuildError` **并指名特征 id**。
* **不静默跳过**任何特征。旧管线的病根之一正是静默（特征没建出来模型仍然
  "看着差不多"）；本模块每一步都验 `IsDone()` / `BRepCheck_Analyzer`，
  失败即炸，绝不继续往下堆。
* **不用整体 compound 布尔**：逐特征两两 `BRepAlgoAPI_Fuse/Cut`。
  `section_view.py` 的模块注释记着"多实体 compound 布尔静默部分失败"的教训。

## 与 sw_builder.py 的对齐（同一棵特征树，两条腿必须给出同一个零件）

| 项 | 约定 |
|---|---|
| 参数名 | 完全按 `features/library.py`，本模块不另起一套 |
| `axial_at` | HOLE = **孔口**；POCKET / SLOT = **槽/腔的底**；BOSS = 凸台起始处 |
| `edges` | IR 系（mm）的 `"x,y,z"` **棱上点**，**给棱中点、不给角点**，多条分开给 |
| 缺参数 | 抛错并指名特征 id（本模块的错是 `OccBuildError`，SW 侧是 `SwBuildError`） |
| SLOT 几何 | 以轴为中心：`length` 沿 b1、`width` 沿 b2、`depth` 沿轴（与 sw_builder 同） |
| PATTERN | 只支持圆形阵列，且靠**几何重发** child 实现（不用原生阵列特征） |

**坐标是 IR 系毫米，不做任何换算**（SW 侧那条 `IR→SW` 旋转是 SW 的视图约定，
OCC 没有"某个方向是前视图"这回事）。好处是 `edges` 里的坐标可以直接当 OCC
坐标用，`step_probe` / `compare_models` 量出来的也就是 IR 系的尺寸。

b1/b2 基向量：沿轴的正向坐标轴走**循环后继**（z→b1=x、x→b1=y、y→b1=z），
`b2 = dir × b1`（右手）。这张表与 `sw_builder._FRAMES` 逐位一致 ——
两个发射器必须把同一个 `profile` 放到同一个平面上，否则同一棵特征树会在
SW 与 OCC 里造出互相转 90° 的零件。非轴向（任意方向轴）只有本模块支持，
b1 取"与 z、x、y 依次叉积的第一个非退化方向"（同 `library._perp`）。

## 已实测的 OCC 7.7.2 行为（本模块全部假设的来源，均为探针实测）

| 项 | 实测结论 |
|---|---|
| **圆柱顶圆的 seam 顶点是"角点"** | 圆柱侧面的 seam 是一条**沿母线的直线棱**（角 0 处），它与端面整圆共用顶点 `(圆心+r, y_c, z_top)`。整圆本身是**一条 360° 的棱**（不是两段半圆），所以一个棱中点就够；但给 seam 那个顶点会同时命中"圆"与"seam 直线"两条棱 → 按"并列即歧义"被拒（实测距离都是 0.000000）。这正是"不给角点"规则要挡的东西 |
| **`BRepPrimAPI_MakeCylinder` 是惰性的** | 不先调 `.Shape()` 时 `IsDone()` **恒为 False** —— 照"先判后取"写会把一个完全正常的圆柱误判成"构造失败"。`MakePrism`/`MakeRevol` 没有这个问题，但统一按"先取形状、再判成败"写 |
| 布尔精度 | `BRepAlgoAPI_Fuse/Cut` 是**精确布尔**：16000+π·8²·10 一类算例与解析值相对误差 ~1e-13，不是网格近似 |
| 回转母线与轴共线 | 母线末端补的"回到轴"的边整段落在旋转轴上，`BRepPrimAPI_MakeRevol` 照样出合法实体（不需要离轴 ε，也不必怕退化） |
| 棱枚举 | `TopExp_Explorer` 会把共享棱**访问两次**（每条棱属于两个面），必须用 `topexp.MapShapes` + `TopTools_IndexedMapOfShape` 去重，否则同一条棱被 Add 两次 |
| `TopExp.MapShapes_s` | pythonocc 7.7 里没有这个名字，是 `topexp.MapShapes(shape, TopAbs_EDGE, map)`；map 用 `.Size()`（没有 `Extent` / `__len__`），`FindKey` **1 起** |
| `gp_Circ` | 要 `gp_Ax2`（不是 `gp_Ax1`）：`gp_Circ(gp_Ax2(点, 向), r)` |
| 圆角/倒角 | `BRepFilletAPI_MakeFillet/MakeChamfer(shape)` → 逐棱 `Add(...)` → `Build()`。棱必须**取自同一 shape 实例**（每次布尔后都要在新 shape 上重新定位） |
| **`BRepBndLib::Add` 的盒子会虚胖** | 朴素 `Add` 对**斜面/斜圆柱**取的是未裁剪曲面的外延：40×40×20 的板被一根斜孔（工具轴不平行于坐标轴）Cut 后，盒子报成 `(0,0,-2.801)-(44.715,40,20)` —— **比基体还大**，而体积精确（32000−152.641623）。报数/验收一律用 `AddOptimal(s, box, False, False)`（精确几何；实测与解析外形逐位一致，轴对齐时两者同值） |

## 已知契约缺口（不在本模块擅自拍板，见交付报告）

1. `edges` 的**权威格式**在 `library.OPTIONAL_PARAMS` 里写作"见 emit/occ_builder"，
   本模块与 `sw_builder` 现已对齐为"`"x,y,z"` 棱上点 + 分号/列表分隔"，
   但 library 里的那句话仍指向一个不存在的定义。
2. SLOT 的 `length` 方向：`library._predict_slot` 把 `length` 画在**轴**上，而两个
   发射器都把 `length` 放在面内、`depth` 才沿轴 —— 预测与发射互相矛盾。
3. PATTERN 线性阵列只有 `pitch` **没有方向**，无法确定往哪儿排 → 直接拒绝。
4. CHAMFER 的 `angle_deg` ≠ 45° 时，`AddDA` 需要指定"距离量在哪个相邻面上"，
   契约没给 → 只支持 45°（等距），其余角度拒绝。
"""
from __future__ import annotations

import math
import os
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from OCC.Core.Bnd import Bnd_Box
from OCC.Core.BRep import BRep_Builder, BRep_Tool
from OCC.Core.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCC.Core.BRepAlgoAPI import (BRepAlgoAPI_Common, BRepAlgoAPI_Cut,
                                  BRepAlgoAPI_Fuse)
from OCC.Core.BRepBndLib import brepbndlib
from OCC.Core.BRepBuilderAPI import (BRepBuilderAPI_Copy,
                                     BRepBuilderAPI_MakeEdge,
                                     BRepBuilderAPI_MakeFace,
                                     BRepBuilderAPI_MakePolygon,
                                     BRepBuilderAPI_MakeVertex,
                                     BRepBuilderAPI_MakeWire)
from OCC.Core.BRepCheck import (BRepCheck_Analyzer,
                                BRepCheck_ListIteratorOfListOfStatus,
                                BRepCheck_NoError)
from OCC.Core.BRepClass import BRepClass_FaceClassifier
from OCC.Core.BRepClass3d import BRepClass3d_SolidClassifier
from OCC.Core.BRepExtrema import BRepExtrema_DistShapeShape
from OCC.Core.BRepFilletAPI import BRepFilletAPI_MakeChamfer, BRepFilletAPI_MakeFillet
from OCC.Core.BRepGProp import brepgprop
from OCC.Core.BRepOffsetAPI import BRepOffsetAPI_ThruSections
from OCC.Core.BRepTools import breptools
from OCC.Core.BRepPrimAPI import (BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone,
                                  BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism,
                                  BRepPrimAPI_MakeRevol, BRepPrimAPI_MakeSphere)
from OCC.Core.GC import GC_MakeArcOfCircle
from OCC.Core.GProp import GProp_GProps
from OCC.Core.Geom import Geom_Circle
from OCC.Core.GeomAbs import GeomAbs_Circle, GeomAbs_Plane
from OCC.Core.STEPControl import (STEPControl_AsIs, STEPControl_Reader,
                                  STEPControl_Writer)
from OCC.Core.TopAbs import (TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_ON,
                             TopAbs_SHELL, TopAbs_SOLID, TopAbs_WIRE)
from OCC.Core.TopExp import TopExp_Explorer, topexp
from OCC.Core.TopTools import (TopTools_IndexedDataMapOfShapeListOfShape,
                               TopTools_IndexedMapOfShape)
from OCC.Core.TopoDS import (TopoDS_Compound, TopoDS_Shell, TopoDS_Solid,
                             topods)
from OCC.Core.gp import gp_Ax1, gp_Ax2, gp_Circ, gp_Dir, gp_Pnt, gp_Vec

from ..features import library
from ..model.claim import Claim, Tier
from ..model.feature_tree import Feature, FeatureType, Part
from ..model.geom import Axis3, Point3, Vector3
from ..model.geom2d import Point2, Profile2, ProfileSeg2
from ..model.ids import FeatureId

__all__ = ["OccBuildError", "OccUnavailable", "build_shape", "build_step",
           "main", "occ_available"]

#: IR 轴向名 → 单位向量
_DIRS: dict[str, Vector3] = {
    "x": Vector3(1.0, 0.0, 0.0),
    "y": Vector3(0.0, 1.0, 0.0),
    "z": Vector3(0.0, 0.0, 1.0),
}

#: 坐标轴的循环后继（右手系的"下一个"）。profile 的 b1 取它，两发射器共用同一约定。
_NEXT: dict[str, str] = {"x": "y", "y": "z", "z": "x"}

#: 切割余量（mm）：通孔两端各多切一点，避免工具面与零件面**恰好共面**。
#: 共面布尔是几何核的老坑（SW 侧直接失败）；OCC 一般能吃下，但多切 0.5mm 到空气里
#: 没有代价，所以照 sw_builder 取同一个值。
_EPS = 0.5

#: 盲孔/盲腔刀的「破相切」余量（mm）。孔端正好落在另一腔体的切平面/相切母线上
#: 时，OCC 的精确布尔会**静默**产出错几何（`IsDone()`=True、`BRepCheck` 判有效）：
#: 实测 20180425 的 Ø7 竖孔顶 176.18 恰是 Ø40 横孔壁的最低母线 —— Cut 之后
#: 5.5mm 的孔段整段没切掉，还把相邻 0.7mm 的空腔填成材料；另一条孔底 216.18
#: 在同一位置，切完把横孔中段 20mm 全填实。端点外侧已经是**空**的（别的孔挖走
#: 的空间，不是图纸材料）时把刀多给这点，相切随之消失；端点外侧是材料就不动 ——
#: 盲孔底/腔底一律按读数。同 `_fuse` 的体积护栏：防的是核的静默错，不是读数。
CUT_BREAK_GAP = 0.1
#: 破相切时**逐环探测**的步长与上限（mm）。固定 `CUT_BREAK_GAP` 只够把刀挪出
#: 共面位置；但邻腔壁是**圆柱**，刀半径 r 处邻腔表面比相切母线低
#: ``R − √(R² − r²)``（20180425：Ø40 邻腔 × r3.44 刀 = 0.30mm），只给 0.1 会在
#: 孔壁边缘留一圈月牙薄片（实测 215.96..216.08 / 176.30..176.40，用户 3D 里
#: 看得见）。故外扩按「**刀端圆盘整体落进空腔**」判据逐级加，直到满足或到上限；
#: 到上限仍不满足则保持原值 —— 那是"刀端贴着别的腔壁但不该穿过去"，不赌。
#: 上限 3.0 的来历：孔口搭在**同行径邻腔**（圆柱面）上时，圆盘要退到
#: ``R − √(R² − r²)`` 以外才算全空 —— 刀半径≈邻腔半径时该值可达 ~r
#: （20180425 #39 r3.42 搭 #35 r3.5 需 2.72；#19 r3.5 搭 #36 r5.35 需 1.30）。
#: 判据本身是安全的：全空意味着刀端整体落在别的孔已挖走的空腔里，伸进去
#: 不切任何材料；圆盘比空腔大时（YZYX 窄槽）永远不达标、退回基础值。
_BREAK_STEP = 0.05
_BREAK_MAX = 3.0
#: 端面圆盘采样环 ``(半径系数, 点数)``。最外环取 0.999 而不是 0.95：孔口楔形
#: 沿半径单调增厚，只采到 0.95r 会在真实刀缘（r 处）留下 ``0.05r`` 宽的月牙
#: （#39 实测 0.55mm），用户 3D 里仍看得见。0.999 距刀缘仅 0.003mm，远大于
#: 分类器容差（1e-6），既采到边缘又不落到"刀缘正好贴着材料表面"的退化点上。
_DISC_RINGS = ((0.0, 1), (0.5, 8), (0.95, 16), (0.999, 24))

#: "棱上点"定位棱的距离容差（mm）。与 `sw_builder._EDGE_TOL` 同值同量级：
#: 宽到能容忍调用方把坐标舍到小数点后一位，又窄于任何有意义的几何间隔。
#: 容差内命中多条棱时**报歧义**，绝不赌一条。
_EDGE_TOL = 1e-3
#: 阵列"实例是否已被现有特征占掉"的判定容差（mm）。刻意比 `_EDGE_TOL` 松、与
#: `sw_builder._EDGE_TOL` 同值 0.1：两侧必须**同一判据**，否则 OCC 判"没占"照发、
#: SW 判"占"跳过，同一个零件在两个发射器里就差出一道薄片（图纸上孔位带 0.1mm
#: 级画图精度，见 CLAUDE.md 信息论局限表）。
_PATTERN_TOL = 0.1

#: 体积相对误差的判据（demo 默认）。OCC 是精确布尔，实测相对误差 ~1e-13
#: 量级，1e-9 已经是"明显有问题才算超"的宽线。
_VOL_TOL = 1e-9


class OccBuildError(RuntimeError):
    """特征建模失败。消息里**必须带特征 id** —— 没有 id 的失败没法定位。"""


class OccUnavailable(OccBuildError):
    """OCC 不可用（没装 pythonocc，或几何核跑不起来）。"""


# ---------------------------------------------------------------------------
# 可用性探测
# ---------------------------------------------------------------------------

def occ_available() -> bool:
    """OCC 是否**真的能干活**。不抛异常，也**没有副作用**（不写文件、不起进程）。

    本模块顶部就 import OCC —— 能 import 到本模块，说明 pythonocc 至少在。
    所以这里不做"能不能 import"的重复判断（那个由 `emit/__init__.occ_available`
    的懒加载包装负责），而是再往前一步：**造一个 10mm 立方体量它的体积**。
    这样能挡住"包装在、DLL 缺、几何核起不来"这类只在真跑几何时才暴露的故障
    —— 探测函数的结论应该是"能用"，不是"看着装了"。
    """
    try:
        from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox
        box = BRepPrimAPI_MakeBox(10.0, 10.0, 10.0).Shape()
        return abs(volume_of(box) - 1000.0) < 1e-6
    except Exception:
        return False


def volume_of(shape: Any) -> float:
    """一个 shape 的体积（mm³）；多实体自动求和。"""
    props = GProp_GProps()
    brepgprop.VolumeProperties(shape, props)
    return props.Mass()


# ---------------------------------------------------------------------------
# IR 语义取值
# ---------------------------------------------------------------------------

def _param(f: Feature, name: str) -> Any:
    """取必需参数；缺了直接抛 —— 与 `features/library` 契约一致（不默认 0）。"""
    try:
        c = f.param(name)
    except KeyError as e:
        raise OccBuildError(f"特征 #{f.id}（{f.type.value}）缺必需参数 {name!r}") from e
    if c.value is None:
        raise OccBuildError(f"特征 #{f.id}（{f.type.value}）的参数 {name!r} 值为 None")
    return c.value


def _opt(f: Feature, name: str, default: Any = None) -> Any:
    """取可选参数；没有就给调用方**显式指定**的默认（不是默默给 0）。"""
    c = f.params.get(name)
    return default if c is None else c.value


def _axial_at(f: Feature) -> float:
    """特征沿轴的起点坐标（`library.OPTIONAL_PARAMS` 里那条 `axial_at`）。

    ⚠️ 缺参数时按 **0** 起 —— 但 **0 是默认值、不是图纸读数**，所以这里必须
    记账打一行（判据与 `sw_builder._axial_at` 同一份，两边刻意各留一个实现：
    `sw_builder` 不许 import OCC，`occ_builder` 也不许 import win32com）：基体
    低面不在 0 的零件（bracket 的基体自 z=2 起）会因此让凸台伸出基体之外 ——
    实测整件 z 向 bbox 46 而基准 44。识别层迟早要把这个数给出来，在那之前
    至少不静默（"系统里不存在裸数值"在发射器一侧同样成立）。
    """
    v = _opt(f, "axial_at", None)
    if v is None:
        print(f"[emit] 特征 #{f.id}（{f.type.value}）没有 axial_at ⇒ 沿轴按 0 起"
              f"（默认值，非图纸读数；基体不在 0 起时会伸出基体）")
        return 0.0
    return float(v)


def _origin_of(f: Feature) -> Point3:
    """特征在 IR 系里的位置：优先轴原点，退回 placement。"""
    if f.axis is not None and f.axis.value is not None:
        return f.axis.value.origin
    p = f.placement.value
    return p if isinstance(p, Point3) else Point3(0.0, 0.0, 0.0)


def _axis_of(f: Feature) -> tuple[Point3, Vector3]:
    """(原点, 单位方向)。方向取 `Feature.axis`，退回 `params['dir']` 的轴向名。

    与 `features/library._dir_of` 同语义（那里是私有的，故此处自备一份）。
    """
    if f.axis is not None and f.axis.value is not None:
        a: Axis3 = f.axis.value
        return a.origin, a.direction.normalized()
    name = _opt(f, "dir", "z")
    if isinstance(name, Vector3):
        return _origin_of(f), name.normalized()
    if name not in _DIRS:
        raise OccBuildError(
            f"特征 #{f.id}: 轴向名 {name!r} 不可识别（只认 x/y/z 或 Vector3）")
    return _origin_of(f), _DIRS[name]


def _named_axis(d: Vector3) -> str | None:
    """方向是否与某条坐标轴同向；不是则 None（**不猜、不近似到最近的轴**）。"""
    w = d.normalized()
    for name, v in _DIRS.items():
        if w.dot(v) > 0.9995:
            return name
    return None


def _perp(d: Vector3) -> Vector3:
    """与 d 垂直的任一单位向量（调用方保证 d 非零）。

    与 `library._perp` 取同一规则（依次与 z、x、y 叉积，取第一个非退化的），
    这样"任意方向的轴"在预测层与发射层落成同一个平面。
    """
    for c in (Vector3(0.0, 0.0, 1.0), Vector3(1.0, 0.0, 0.0), Vector3(0.0, 1.0, 0.0)):
        v = d.cross(c)
        if v.norm > 1e-9:
            return v.normalized()
    raise OccBuildError("零向量没有垂直方向")


def basis_of(d: Vector3) -> tuple[Vector3, Vector3]:
    """(b1, b2)：垂直于 d 的右手基，b1 × b2 = d。profile 的坐标 (a, b) 落在这上面。"""
    w = d.normalized()
    name = _named_axis(w)
    b1 = _DIRS[_NEXT[name]] if name is not None else _perp(w)
    return b1, w.cross(b1)


def _pnt(p: Point3) -> gp_Pnt:
    return gp_Pnt(p.x, p.y, p.z)


def _at(o: Point3, b1: Vector3, b2: Vector3, d: Vector3,
        a: float, b: float, t: float) -> Point3:
    """面内坐标 (a,b) + 沿轴坐标 t → IR 点。"""
    return o + b1 * a + b2 * b + d * t


# ---------------------------------------------------------------------------
# 体元构造（工具体：先造出来，再与累计 shape 布尔）
# ---------------------------------------------------------------------------

def _dedupe(pts: list[Point3], tol: float = 1e-9) -> list[Point3]:
    """去掉相邻重复点 —— 零长边会让 `MakePolygon`/`MakeFace` 直接退化。"""
    out: list[Point3] = []
    for p in pts:
        if not out or p.distance_to(out[-1]) > tol:
            out.append(p)
    if len(out) > 1 and out[0].distance_to(out[-1]) <= tol:
        out.pop()
    return out


#: 母线「严格共圆」判据（mm）：≥4 个连续点、到外心距离与半径的偏差都 ≤ 此值。
#: 1e-6 意味着"这些点就是同一圆弧的采样"；图纸读出的实测点达不到这个精度，
#: 不会把折线误合成弧。
ARC_FIT_TOL = 1e-6


def _circum2(a: tuple[float, float], b: tuple[float, float],
             c: tuple[float, float]) -> tuple[float, float] | None:
    """三点外心（2D）；共线/退化返回 None。"""
    d = 2.0 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1])
               + c[0] * (a[1] - b[1]))
    if abs(d) < 1e-12:
        return None
    sa = a[0] * a[0] + a[1] * a[1]
    sb = b[0] * b[0] + b[1] * b[1]
    sc = c[0] * c[0] + c[1] * c[1]
    return ((sa * (b[1] - c[1]) + sb * (c[1] - a[1]) + sc * (a[1] - b[1])) / d,
            (sa * (c[0] - b[0]) + sb * (a[0] - c[0]) + sc * (b[0] - a[0])) / d)


def _arc_runs2(pr: list[tuple[float, float]], tol: float = ARC_FIT_TOL,
               max_step: float = math.radians(60.0)
               ) -> list[tuple[str, int, int]]:
    """母线 (t, r) 点列切成 [(kind, i0, j0)]，kind="arc" 的段严格共圆。

    只在「≥4 个连续点全在同一圆上」时出 arc —— 3 点定圆永远成立、没有证据
    价值；4 点 + ``tol`` 才说明是**圆弧的采样**而非折线。用途：母线里的圆角
    采样段若按折线发射，每个采样点会留下一圈环缝棱线（YZYX 塔 R15 转角在
    俯视图实测 306 段假棱，全是这些缝的投影）。

    再加两条防**矩形四角共圆陷阱**的判据（Thales：任何矩形四角共圆——"上→
    右→下"的直角路径会被三点定圆读成绕对角线的大弧，PF60K 基体实测 +360%）：
    ① 每条弦的**圆弧包角 ≤ ``max_step``**（真弧采样步距小；矩形那条 174° 的
    长边当场被拒）；② 脚步**同向推进**（真弧采样沿一个方向绕）。
    """
    n = len(pr)
    runs: list[tuple[str, int, int]] = []
    i = 0
    while i < n - 1:
        if i + 3 < n:
            c = _circum2(pr[i], pr[i + 1], pr[i + 2])
            if c is not None:
                cx, cy = c
                r0 = math.hypot(pr[i][0] - cx, pr[i][1] - cy)
                j = i + 1
                a_prev = math.atan2(pr[i][1] - cy, pr[i][0] - cx)
                sgn = 0
                while j < n and abs(
                        math.hypot(pr[j][0] - cx, pr[j][1] - cy) - r0) <= tol:
                    a = math.atan2(pr[j][1] - cy, pr[j][0] - cx)
                    dth = (a - a_prev + math.pi) % (2 * math.pi) - math.pi
                    if abs(dth) > max_step:
                        break
                    if sgn == 0:
                        sgn = 1 if dth > 0 else -1
                    elif (dth > 0) != (sgn > 0):
                        break
                    a_prev = a
                    j += 1
                j -= 1
                if j - i >= 3:
                    runs.append(("arc", i, j))
                    i = j
                    continue
        runs.append(("line", i, i + 1))
        i += 1
    return runs


def _polygon_face(pts: list[Point3], f: Feature, what: str):
    """由一串 IR 点造闭合平面 face（点必须共面，顺序即环序）。"""
    pts = _dedupe(pts)
    if len(pts) < 3:
        raise OccBuildError(f"特征 #{f.id}（{f.type.value}）{what}：有效点不足 3 个")
    poly = BRepBuilderAPI_MakePolygon()
    for p in pts:
        poly.Add(_pnt(p))
    poly.Close()
    if not poly.IsDone():
        raise OccBuildError(
            f"特征 #{f.id}（{f.type.value}）{what}：{len(pts)} 点环闭合失败")
    mk = BRepBuilderAPI_MakeFace(poly.Wire())
    if not mk.IsDone():
        raise OccBuildError(
            f"特征 #{f.id}（{f.type.value}）{what}：环共面性/自交导致建面失败")
    return mk.Face()


def _built(mk: Any, f: Feature, what: str) -> Any:
    """取构造器的结果并判成败。

    ⚠️ 必须先 `.Shape()` 再判 `IsDone()`：`BRepPrimAPI_MakeCylinder`（MakeOneAxis 系）
    是**惰性**的 —— 不取形状时 `IsDone()` 恒为 False，照"先判后取"的写法会把
    一个完全正常的圆柱误判成"构造失败"（实测）。MakePrism/MakeRevol 是急切的，
    但统一按这个顺序写，免得踩第二次。
    """
    shape = mk.Shape()
    if not mk.IsDone() or shape.IsNull():
        raise OccBuildError(f"特征 #{f.id}（{f.type.value}）{what}：构造失败")
    return shape


def _extrude(face: Any, d: Vector3, length: float, f: Feature, what: str):
    """把 face 沿 d 拉伸 length（mm）。"""
    if length <= 0.0:
        raise OccBuildError(f"特征 #{f.id}（{f.type.value}）{what}：拉伸长度必须为正，实得 {length}")
    return _built(
        BRepPrimAPI_MakePrism(face, gp_Vec(d.x * length, d.y * length, d.z * length)),
        f, what)


def _profile_face(f: Feature, profile: Any, t: float, what: str):
    """把 `profile` 在轴上坐标 t 处的平面内造成 face。

    两种契约：原始的 ``[(a, b), ...]`` 点列（多边形）与
    ``Profile2``（含圆弧段，views/ring 提取的环经 to_profile 而来）。
    """
    if isinstance(profile, Profile2):
        return _profile2_face(f, profile, t, what)
    if not isinstance(profile, (list, tuple)) or len(profile) < 3:
        raise OccBuildError(
            f"特征 #{f.id}（{f.type.value}）{what}：profile 需为 ≥3 点的点列，实得 {profile!r}")
    o, d = _axis_of(f)
    b1, b2 = basis_of(d)
    pts = [_at(o, b1, b2, d, float(a), float(b), t) for a, b in profile]
    return _polygon_face(pts, f, what)


#: 弧端点吸附容差（mm）：PDF 矢量化的图纸把弧端点量化到 0.01mm，
#: 与弧实体的圆心/半径可差几 µm（IMU 角缺口实测 6µm）。见 `_snap_arc_ends`。
ARC_END_SNAP = 0.05


def _snap_arc_ends(segs: tuple[ProfileSeg2, ...]) -> tuple[ProfileSeg2, ...]:
    """弧端点吸附回它自己的圆心/半径，并把相邻段端点焊成同一坐标。

    为什么必须做：``_profile2_face`` 用**三点弧**建棱，而
    ``GC_MakeArcOfCircle(P1, Pm, P2)`` 是**按三点重新拟合圆**——端点离
    圆弧几 µm，拟合出的圆心/半径就偏几十 µm；同一条圆被图纸拆成两段
    45° 弧时，两段拟合出略不同的圆，``BRepCheck_Analyzer`` 判**面无效**
    （IMU 角缺口实测：r2 拆 45°+45°、端点离圆 6µm，拟合 r=1.9616——
    面无效后布尔把工具体当成空集：`Common` 体积 0、`Cut` 只在共面壁上
    留一圈相切内环，材料一点没去）。偏差 ≤ ``ARC_END_SNAP`` 的端点按
    圆心/半径原位吸附（图纸精度内）；超过则不碰——那是弧和端点真的
    对不上，不能替图纸做主。

    吸附只改端点，再由相邻段"焊接"把线端点跟过来，链不会断。``sa``/
    ``ea`` 按吸附后的端点重算，保持"sa 是 p1 端角"的契约（Pm 由它取）。
    """
    n = len(segs)
    pts: list[list[Point2]] = [[s.p1, s.p2] for s in segs]
    snapped: list[list[bool]] = [[False, False] for _ in segs]
    for i, s in enumerate(segs):
        if s.kind != "arc" or s.center is None or s.radius <= 0.0:
            continue
        c, r = s.center, s.radius
        d1 = abs(math.hypot(pts[i][0].x - c.x, pts[i][0].y - c.y) - r)
        d2 = abs(math.hypot(pts[i][1].x - c.x, pts[i][1].y - c.y) - r)
        if d1 > ARC_END_SNAP or d2 > ARC_END_SNAP:
            continue                    # 弧与端点真的对不上：不替图纸做主
        pts[i][0] = Point2(c.x + r * math.cos(s.sa), c.y + r * math.sin(s.sa))
        pts[i][1] = Point2(c.x + r * math.cos(s.ea), c.y + r * math.sin(s.ea))
        snapped[i][0] = snapped[i][1] = True
    # 相邻段端点焊接：优先用吸附过的那个坐标（线端点差几 µm 跟过来）
    for i in range(n):
        j = (i + 1) % n
        if pts[i][1].distance_to(pts[j][0]) > ARC_END_SNAP:
            continue                    # 真断点：留给 chain_break 报
        if snapped[i][1] and not snapped[j][0]:
            pts[j][0] = pts[i][1]
        elif snapped[j][0] and not snapped[i][1]:
            pts[i][1] = pts[j][0]
        elif pts[i][1].distance_to(pts[j][0]) > 0.0:
            pts[j][0] = pts[i][1]       # 都不在圆上：取前一段端点为准
    out: list[ProfileSeg2] = []
    for i, s in enumerate(segs):
        p1, p2 = pts[i]
        if s.kind != "arc" or s.center is None or s.radius <= 0.0:
            out.append(ProfileSeg2("line", p1, p2))
            continue
        c = s.center
        out.append(ProfileSeg2(
            "arc", p1, p2, c, s.radius, s.ccw,
            math.atan2(p1.y - c.y, p1.x - c.x),
            math.atan2(p2.y - c.y, p2.x - c.x)))
    return tuple(out)


def _profile2_face(f: Feature, profile: Profile2, t: float, what: str):
    """带圆弧的轮廓（``Profile2``）→ 轴上 t 处平面内的 face。

    弧段用**三点弧** ``GC_MakeArcOfCircle(P1, Pm, P2)`` 建棱：方向由
    三点顺序唯一决定，不依赖 ``gp_Circ`` 参数化朝向（``MakeEdge(circ,
    P1, P2)`` 在起点参数大于终点时会绕出补弧，朝向语义易错）。弧中点
    Pm 按 ``sa→ea``（``ccw`` 定方向）取跨度中角——与 views/ring.py 记
    角度同约定：``sa`` 恒为 ``p1`` 端角、``ea`` 恒为 ``p2`` 端角。
    弧端点先过 ``_snap_arc_ends``（图纸量化误差会让三点弧拟合成另一个圆）。

    ⚠️ 段序必须是**遍历序**（首尾相接的闭合链）：``MakeWire.Add`` 对乱序
    边会自动重排，产出的 face 有时面积对、拉伸后体积错（实测乱序 D 形
    面积 957.08 应为 557.08），故进门先用 ``Profile2.chain_break`` 验链。
    """
    o, d = _axis_of(f)
    b1, b2 = basis_of(d)
    segs = _snap_arc_ends(profile.segments)
    if len(segs) < 2:
        raise OccBuildError(
            f"特征 #{f.id}（{f.type.value}）{what}：轮廓段数需 ≥2（两段弧可构成整圆），"
            f"实得 {len(segs)}")
    brk = Profile2(segs).chain_break()
    if brk is not None:
        s0, s1 = segs[brk], segs[(brk + 1) % len(segs)]
        raise OccBuildError(
            f"特征 #{f.id}（{f.type.value}）{what}：轮廓段序断开——段 {brk} 止点 "
            f"({s0.p2.x:.3f},{s0.p2.y:.3f}) 与段 {(brk + 1) % len(segs)} 起点 "
            f"({s1.p1.x:.3f},{s1.p1.y:.3f}) 相距 {s0.p2.distance_to(s1.p1):.3f}mm"
            "（段序必须是遍历序）")
    mk = BRepBuilderAPI_MakeWire()
    for s in segs:
        p1 = _pnt(_at(o, b1, b2, d, s.p1.x, s.p1.y, t))
        p2 = _pnt(_at(o, b1, b2, d, s.p2.x, s.p2.y, t))
        if s.kind != "arc":
            if p1.Distance(p2) <= 1e-9:
                continue          # 零长段（焊接产物）：不贡献几何，跳过
            emk = BRepBuilderAPI_MakeEdge(p1, p2)
            if not emk.IsDone():
                raise OccBuildError(
                    f"特征 #{f.id}（{f.type.value}）{what}：直线段建棱失败 "
                    f"({s.p1.x:.3f},{s.p1.y:.3f})→({s.p2.x:.3f},{s.p2.y:.3f})")
            mk.Add(emk.Edge())
            continue
        if s.center is None or s.radius <= 0.0:
            raise OccBuildError(
                f"特征 #{f.id}（{f.type.value}）{what}：弧段缺圆心/半径")
        span = ((s.ea - s.sa) if s.ccw else (s.sa - s.ea)) % (2.0 * math.pi)
        if span <= 1e-9:
            continue
        thm = s.sa + span / 2.0 if s.ccw else s.sa - span / 2.0
        pm = _pnt(_at(o, b1, b2, d,
                      s.center.x + s.radius * math.cos(thm),
                      s.center.y + s.radius * math.sin(thm), t))
        amk = GC_MakeArcOfCircle(p1, pm, p2)
        if not amk.IsDone():
            raise OccBuildError(
                f"特征 #{f.id}（{f.type.value}）{what}：弧段建弧失败")
        emk = BRepBuilderAPI_MakeEdge(amk.Value())
        if not emk.IsDone():
            raise OccBuildError(
                f"特征 #{f.id}（{f.type.value}）{what}：弧段转棱失败")
        mk.Add(emk.Edge())
    if not mk.IsDone():
        raise OccBuildError(
            f"特征 #{f.id}（{f.type.value}）{what}：{len(segs)} 段轮廓串线失败"
            "（段间不连续？）")
    fmk = BRepBuilderAPI_MakeFace(mk.Wire())
    if not fmk.IsDone():
        raise OccBuildError(
            f"特征 #{f.id}（{f.type.value}）{what}：轮廓成环建面失败（共面性/自交）")
    return fmk.Face()


def _cylinder(f: Feature, r: float, t_lo: float, t_hi: float, what: str):
    """沿特征轴、从 t_lo 到 t_hi 的圆柱（孔/凸台共用）。"""
    if r <= 0.0:
        raise OccBuildError(f"特征 #{f.id}（{f.type.value}）{what}：半径必须为正，实得 {r}")
    if t_hi - t_lo <= 0.0:
        raise OccBuildError(
            f"特征 #{f.id}（{f.type.value}）{what}：轴向区间为空（{t_lo:g}→{t_hi:g}）")
    o, d = _axis_of(f)
    base = o + d * t_lo
    return _built(BRepPrimAPI_MakeCylinder(
        gp_Ax2(_pnt(base), gp_Dir(d.x, d.y, d.z)), r, t_hi - t_lo), f, what)


def _cone(f: Feature, r1: float, r2: float, t_lo: float, t_hi: float, what: str):
    """沿特征轴、从 t_lo 到 t_hi 的圆锥（r1 在 t_lo 端，r2 在 t_hi 端）。"""
    for r in (r1, r2):
        if r <= 0.0:
            raise OccBuildError(
                f"特征 #{f.id}（{f.type.value}）{what}：锥半径必须为正，实得 {r}")
    if abs(r1 - r2) < 1e-9:
        raise OccBuildError(
            f"特征 #{f.id}（{f.type.value}）{what}：锥的两端半径相同（{r1:g}）")
    if t_hi - t_lo <= 0.0:
        raise OccBuildError(
            f"特征 #{f.id}（{f.type.value}）{what}：轴向区间为空（{t_lo:g}→{t_hi:g}）")
    o, d = _axis_of(f)
    base = o + d * t_lo
    return _built(BRepPrimAPI_MakeCone(
        gp_Ax2(_pnt(base), gp_Dir(d.x, d.y, d.z)), r1, r2, t_hi - t_lo), f, what)


# ---------------------------------------------------------------------------
# 布尔 + 自检
# ---------------------------------------------------------------------------

def _solids_of(shape: Any) -> list[Any]:
    """shape 里的所有 SOLID（explorer 遍历，不要求去重：solid 不共享）。"""
    out: list[Any] = []
    exp = TopExp_Explorer(shape, TopAbs_SOLID)
    while exp.More():
        out.append(exp.Current())
        exp.Next()
    return out


def _bbox_of(shape: Any) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    """各 SOLID 包围盒的并集；没有实体则 None。

    只并 SOLID 而不是裸 bbox：`verify/step_probe.py` 记着 SW 导出的 STEP 会带
    零厚度悬挂面片/游离顶点，裸 bbox 会把它们算进去而虚胖。
    """
    solids = _solids_of(shape)
    if not solids:
        return None
    box = Bnd_Box()
    for s in solids:
        # AddOptimal 而不是 Add：朴素 Add 会把**未裁剪曲面**的参数域外延算进来，
        # 斜孔 Cut 出来的盒子能比基体本身还大（见模块 docstring 的实测行）。
        # 关掉 useTriangulation —— 本模块从不做网格，走精确几何才是真盒。
        brepbndlib.AddOptimal(s, box, False, False)
    if box.IsVoid():
        return None
    x1, y1, z1, x2, y2, z2 = box.Get()
    return (x1, y1, z1), (x2, y2, z2)


def extents_of(shape: Any) -> tuple[float, float, float] | None:
    """实体域三向尺寸 (dx, dy, dz)；没有实体则 None（发射后自检用）。

    与 `_bbox_of` 同一口径（只并 SOLID、AddOptimal）—— 虚胖的盒子会把
    "超出图纸跨度"的判据搅乱，这里必须和验收量尺一致。
    """
    bb = _bbox_of(shape)
    if bb is None:
        return None
    lo, hi = bb
    return (hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2])


def _check(shape: Any, f: Feature, validate: bool) -> None:
    """建完一个特征立刻自检：没有实体、或 B-rep 无效，都点名报错。"""
    if shape is None or shape.IsNull():
        raise OccBuildError(f"特征 #{f.id}（{f.type.value}）建完后 shape 为空")
    if not _solids_of(shape):
        raise OccBuildError(
            f"特征 #{f.id}（{f.type.value}）建完后没有实体"
            f"（布尔把它整个切空了？）")
    if validate and not BRepCheck_Analyzer(shape).IsValid():
        raise OccBuildError(
            f"特征 #{f.id}（{f.type.value}）建完后 BRepCheck_Analyzer 判定 B-rep 无效")


def _boolean(op: Any, f: Feature, what: str, validate: bool) -> Any:
    """执行一次两两布尔并做自检。**不吞** `IsDone()==False` —— 那正是要报的错。"""
    if not op.IsDone():
        raise OccBuildError(f"特征 #{f.id}（{f.type.value}）布尔失败：{what}")
    shape = op.Shape()
    _check(shape, f, validate)
    return shape


#: 近共面 Fuse 的复算容差（依次尝试）。图纸坐标存 6 位小数，同一张面被两个
#: 读数分别量到时只差 ~1e-6mm —— 比 OCC 默认容差（1e-7）大、比图纸精度
#: （0.01mm）小三个数量级，正是"同一张面"而不是两个结构。
FUSE_FUZZY = (1e-6, 1e-5)


def _fuse(shape: Any, tool: Any, f: Feature, validate: bool) -> Any:
    """加材料 = Fuse，并核对**体积没有变小**。

    ⚠️ OCC 的精确布尔在近共面/相切时会**静默丢材料**（`IsDone()`=True、
    `BRepCheck` 也判有效，只是结果少一块）：实测 20180425 的基体
    （透镜轮廓 155×115×32，512,553mm³）与同深的 Ø115×32 凸台（完全含在
    基体内，332,380mm³）Fuse，默认精度返回**只剩凸台**（体积、bbox 都是
    凸台的）——整块基体蒸发，模型体积 512,553 → 336,798。两者的端面差
    1e-6mm：基体端面来自 HATCH 精确层位（6 位小数），凸台的 `axial_at`
    来自轮廓对 span（`(lo+hi)/2`，多带了小数），物理上是同一张面。
    加 fuzzy 到 1e-6 即正确复算（1e-5 更稳），故按体积判据自动重试，
    两次都失败才报错——**不留"图纸说没有这块材料"的模型**（同
    `pipeline._extent_selfcheck` 的原则）。
    """
    out = _boolean(BRepAlgoAPI_Fuse(shape, tool), f, "Fuse（加材料）", validate)
    v_need = max(volume_of(shape), volume_of(tool))
    tol = max(1e-6, 1e-9 * v_need)
    if volume_of(out) >= v_need - tol:
        return out
    v_bad = volume_of(out)
    for fz in FUSE_FUZZY:
        op = BRepAlgoAPI_Fuse(shape, tool)
        op.SetFuzzyValue(fz)
        op.Build()
        try:
            cand = _boolean(op, f, f"Fuse（加材料，fuzzy={fz:g}）", validate)
        except OccBuildError:
            continue
        if volume_of(cand) >= v_need - tol:
            print(f"[emit] 特征 #{f.id}（{f.type.value}）近共面 Fuse：默认精度"
                  f"静默丢材料（{v_bad:.1f} < {v_need:.1f}mm³）⇒ "
                  f"fuzzy={fz:g} 复算通过（{volume_of(cand):.1f}）")
            return cand
    raise OccBuildError(
        f"特征 #{f.id}（{f.type.value}）Fuse 静默丢材料：结果 {v_bad:.1f}mm³ < "
        f"操作数 {v_need:.1f}mm³（近共面/相切面），fuzzy "
        f"{'/'.join(f'{v:g}' for v in FUSE_FUZZY)} 均未修复")


def _cut(shape: Any, tool: Any, f: Feature, validate: bool) -> Any:
    return _boolean(BRepAlgoAPI_Cut(shape, tool), f, "Cut（去材料）", validate)


def _is_empty_at(shape: Any, p: Point3) -> bool:
    """点是否已在实体之外（零件外的空气，或别的孔挖走的空腔）。"""
    cls = BRepClass3d_SolidClassifier(shape)
    cls.Perform(_pnt(p), 1e-6)
    return cls.State() not in (TopAbs_IN, TopAbs_ON)


def _may_reopen(f: Feature) -> bool:
    """该孔的孔口是否允许**超过基础值**的深度外扩（防薄膜）。

    图纸用尺寸直接锚定了跨度的孔（`axial_at` 的 method 含 ``dim_span``）不参与：
    那种孔口是剖面上画实的台阶面——20180425 #33（Ø42 深 4.8）/ #34（Ø40 深 10）
    的孔口分别压在 Ø70 沉台的边缘与 Ø36 段的孔底上，圆盘要到 2.55 / 1.70mm 外
    （Ø70 沉台里）才"整体落进空腔"，外扩会把 Ø42↔Ø70 之间真实的环形台阶面
    削掉（实测 1358mm³）。

    推断出来的跨度没有独立尺寸佐证，孔口可能只是**搭在邻腔圆柱面上**：
    #19（Ø7，`projection:outline_pair_span`）孔口搭在 #36 圆柱面、#39
    （Ø6.8，`coaxial_span`）孔口搭在 #35 圆柱面 —— 那种情况圆盘外扩才是修复
    （楔形最厚 1.22 / 2.54mm，用户 3D 里看得见）。

    基础值的 0.1 不受此门控：它防的是 OCC 相切处的**静默错**（Cut 报成功却
    整段不切还把邻腔填实，v0.6.49 实测）。
    """
    c = f.params.get("axial_at")
    return "dim_span" not in ((c.method if c is not None else "") or "")


def _mouth_gap(cls: Any, o: Point3, d: Vector3, t0: float, sign: float,
               r: float, deep: bool = True) -> float | None:
    """端点 ``t0`` 沿 ``sign`` 方向要外扩多少，刀端**整张圆盘**才落进空腔。

    返回 ``None`` = 不触发：端点外侧 ``CUT_BREAK_GAP`` 处是**材料**（盲孔底 /
    腔底，读数就是读数，不许"加长"）。返回 ``CUT_BREAK_GAP`` = 触发了但到
    ``_BREAK_MAX`` 圆盘仍不能整体落进空腔（刀端贴窄槽；外扩本身仍要打破相切，
    全空不可达是常态）。返回更大的值 = 圆盘在那一深度整体在实体外。

    ``deep=False`` 时上限压到基础值：只打破相切，不做深度外扩（见
    ``_may_reopen``——尺寸锚定的孔口是图上的台阶面，不是薄膜）。

    判据是安全的：全空意味着刀端整体落在别的孔已挖走的空腔里，刀往那伸不切
    任何材料（穿过的只是孔口楔形本身——那正是要切掉的）。
    """
    e1 = _perp(d)
    e2 = d.normalized().cross(e1)

    def empty_at(t: float, a: float, b: float) -> bool:
        """轴坐标 t + 面内偏移 (a,b) 处是否在实体外。"""
        cls.Perform(_pnt(Point3(o.x + d.x * t + e1.x * a + e2.x * b,
                                o.y + d.y * t + e1.y * a + e2.y * b,
                                o.z + d.z * t + e1.z * a + e2.z * b)), 1e-6)
        return cls.State() not in (TopAbs_IN, TopAbs_ON)

    def disc_empty(t: float) -> bool:
        """半径 r 的端面圆盘是否整体在实体外（采样环见 ``_DISC_RINGS``）。"""
        for ring, n in _DISC_RINGS:
            for k in range(n):
                ang = 2.0 * math.pi * k / n
                if not empty_at(t, math.cos(ang) * ring * r,
                                math.sin(ang) * ring * r):
                    return False
        return True

    if not empty_at(t0 + sign * CUT_BREAK_GAP, 0.0, 0.0):
        return None                               # 端面外侧是材料 ⇒ 盲孔底，不动
    # 基础外扩恒为 CUT_BREAK_GAP（v0.6.49 的取值，YZYX 实测有效：TL 多 63→43）。
    # 只有"圆盘能整体穿出邻腔"时才继续加——那是 20180425 的圆柱邻腔场景，
    # 0.1 会在孔壁边缘留月牙。到上限仍不全空 ⇒ **退回基础值**，不是不外扩：
    # 圆盘比邻腔大时（刀端贴窄槽），外扩本身仍要打破相切，全空不可达是常态。
    if not deep:
        return CUT_BREAK_GAP
    limit = _BREAK_MAX
    gap = CUT_BREAK_GAP
    while not disc_empty(t0 + sign * gap) and gap + _BREAK_STEP <= limit + 1e-12:
        gap += _BREAK_STEP
    if not disc_empty(t0 + sign * gap):
        gap = CUT_BREAK_GAP
    return gap


def _break_tangency(shape: Any, o: Point3, d: Vector3,
                    t_lo: float, t_hi: float, r: float,
                    deep: bool = True) -> tuple[float, float]:
    """刀端落在相切/共面的邻腔上时向外扩，直到**整张端面圆盘都落进空腔**。

    触发判据不变：端点外侧 ``CUT_BREAK_GAP`` 处**已经是空的**（别的孔挖走的
    空间，不是图纸材料）才动；是材料就原样返回（盲孔底的读数不许被"加长"）。
    探测细节见 ``_mouth_gap``；``deep=False`` 时只做基础外扩（尺寸锚定的孔口，
    见 ``_may_reopen``）。

    ⚠️ 这里只能看到**已经切过**的孔挖出的空腔。切割顺序靠后的邻腔此刻还不
    存在（20180425 #19 孔口搭在 #36 上，而 #19 先切）——那种孔口楔形由
    ``_reopen_hole_mouths`` 在全部特征建完后补切。
    """
    cls = BRepClass3d_SolidClassifier(shape)     # 逐环探测要查上千点，复用分类器
    g = _mouth_gap(cls, o, d, t_lo, -1.0, r, deep)
    if g is not None:
        t_lo -= g
    g = _mouth_gap(cls, o, d, t_hi, 1.0, r, deep)
    if g is not None:
        t_hi += g
    return t_lo, t_hi


def _reopen_hole_mouths(shape: Any, order: list[Feature],
                        validate: bool) -> tuple[Any, int]:
    """孔口复检：全部特征建完后，用**最终空腔**重新问一遍每个盲孔端点。

    孔口楔形的另一半根源是**切割顺序**：孔端搭在后切的邻腔圆柱面上时，切它
    那一刻邻腔还不存在，`_break_tangency` 的触发判据（端点外侧已是空）不成立，
    平端面刀就在孔口边缘留下一圈随半径增厚的楔形——20180425 #19（r3.5 沿 y）
    孔口搭在 #36（r5.35 沿 z）圆柱面上，残留最厚 1.22mm；#39 搭在 #35 上最厚
    2.54mm。全部切除完成后空腔才是最终状态，此时逐端点重算「圆盘何时整体落进
    空腔」，比基础值深就补切延伸段——Cut 幂等，与已切区域重叠不会多切。

    只处理**圆柱盲孔**：通孔的端点由 `_axial_max` 按当时的材料定（复检时材料
    已被切走，重算会漂）；锥孔改端点会改锥度，那是另一笔账。尺寸直接锚定
    跨度的孔口也不动（见 ``_may_reopen``）。
    """
    cls = BRepClass3d_SolidClassifier(shape)
    n = 0
    for f in order:
        if FeatureType(f.type.value) != FeatureType.HOLE:
            continue
        if bool(_param(f, "through")):
            continue
        if _opt(f, "radius_top", None) is not None:
            continue
        if not _may_reopen(f):
            continue
        r = float(_param(f, "radius"))
        t0 = _axial_at(f)
        t_hi = t0 + float(_param(f, "depth"))
        o, d = _axis_of(f)
        for sign, t in ((-1.0, t0), (1.0, t_hi)):
            gap = _mouth_gap(cls, o, d, t, sign, r)
            if gap is None or gap <= CUT_BREAK_GAP + 1e-9:
                continue
            lo, hi = (t - gap, t) if sign < 0 else (t, t + gap)
            shape = _cut(shape, _cylinder(f, r, lo, hi, "孔口复检"), f, validate)
            cls = BRepClass3d_SolidClassifier(shape)
            n += 1
            print(f"  [孔口] #{f.id:<3} 端点 {t:g} 外扩 {gap:.2f}"
                  f"（刀端圆盘整体落进邻腔）")
    return shape, n


def _add_material(shape: Any, tool: Any, f: Feature, validate: bool) -> Any:
    """加材料：第一块就是它（基体），之后一律 Union（逐特征两两融合）。"""
    if shape is None:
        _check(tool, f, validate)
        return tool
    return _fuse(shape, tool, f, validate)


def _axial_max(shape: Any, o: Point3, d: Vector3) -> float:
    """材料沿 d 的最大坐标（相对 o）—— 通孔"切穿"要它的实测值。

    取包围盒 8 个角点在轴上的投影最大值：保守（宁可多切进空气，也不留皮）。
    """
    box = _bbox_of(shape)
    if box is None:
        raise OccBuildError("取包围盒失败（当前还没有实体？）")
    (x1, y1, z1), (x2, y2, z2) = box
    best: float | None = None
    for xi in (x1, x2):
        for yi in (y1, y2):
            for zi in (z1, z2):
                t = (Point3(xi, yi, zi) - o).dot(d)
                best = t if best is None else max(best, t)
    return float(best if best is not None else 0.0)


# ---------------------------------------------------------------------------
# 棱定位（圆角/倒角的 edges 契约）
# ---------------------------------------------------------------------------

def _edges_of(shape: Any) -> list[Any]:
    """shape 的所有棱，**去重**。

    不能直接用 `TopExp_Explorer`：每条棱属于两个相邻面，遍历会把同一条访问两次
    （`sw_builder` 的 `_find_edges` 也踩过同一坑，靠"最近点"当同一性判据去重）。
    这里用 `topexp.MapShapes` + `TopTools_IndexedMapOfShape`，按 IsSame 语义去重。
    """
    m = TopTools_IndexedMapOfShape()
    topexp.MapShapes(shape, TopAbs_EDGE, m)
    return [m.FindKey(i + 1) for i in range(m.Size())]


def _edge_points(f: Feature) -> list[Point3]:
    """解析 `edges` 参数 → 一组**棱上点**（IR mm）。

    格式（与 `sw_builder._edge_points` 逐字对齐，两个发射器必须认同一串东西）：
    整体是列表/元组，或一个用 `;` 分隔的字符串；每一项可以是 `Point3`、
    `(x, y, z)` 三元组、或 `"x,y,z"` 字符串。

    点的选取要求（由 `_select_edges` 的几何定位决定）：必须**落在棱上**
    （距棱 ≤ `_EDGE_TOL`），且**不要给角点/共点** —— 角点到多条棱的距离都是 0，
    会被判为歧义而拒绝（本模块的"整圆在 seam 处被劈成两段"是同一回事）。
    **给棱中点最稳。**
    """
    raw = _opt(f, "edges", None)
    if raw is None:
        raise OccBuildError(
            f"特征 #{f.id}（{f.type.value}）缺 `edges`：圆角/倒角必须指名被处理的棱"
            f"（不能默认「全部棱」—— 那是替用户做决定）"
        )
    items = raw if isinstance(raw, (list, tuple)) else str(raw).split(";")
    out: list[Point3] = []
    for it in items:
        if isinstance(it, Point3):
            out.append(it)
            continue
        if isinstance(it, (list, tuple)) and len(it) == 3:
            out.append(Point3(float(it[0]), float(it[1]), float(it[2])))
            continue
        try:
            xs = [float(v) for v in str(it).replace(" ", "").split(",")]
        except ValueError as e:
            raise OccBuildError(f"特征 #{f.id}: 棱标识 {it!r} 解不出坐标") from e
        if len(xs) != 3:
            raise OccBuildError(f"特征 #{f.id}: 棱标识 {it!r} 需要 3 个坐标")
        out.append(Point3(*xs))
    if not out:
        raise OccBuildError(f"特征 #{f.id}: `edges` 为空")
    return out


def select_edges(shape: Any, f: Feature, tol: float = _EDGE_TOL) -> list[Any]:
    """按棱上点**几何定位**棱：点到棱的最小距离 ≤ tol 才算命中。

    为什么不用"按索引/按最近面"这类启发式：那类做法在棱被劈开（整圆 → 两段弧）
    时会静默只处理一半，体积偏一半还不报错。这里的判据只有真实距离：

    * 一条都没命中 → 报"找不到"，列出最近的距离供排查；
    * 命中 ≥2 条（并列）→ 报"歧义"，因为那意味着给的是**角点**（多条棱的公共端点，
      例如圆柱顶圆与柱面 seam 直线共用的那个顶点）—— 由调用方改给棱中点，
      本模块**绝不挑一条**。

    同一个点重复命中同一条棱（给了冗余输入）不算歧义，去重后照用。
    """
    pts = _edge_points(f)
    edges = _edges_of(shape)
    if not edges:
        raise OccBuildError(f"特征 #{f.id}（{f.type.value}）选棱失败：当前 shape 没有棱")
    selected: list[Any] = []
    redundant = 0
    for p in pts:
        v = BRepBuilderAPI_MakeVertex(_pnt(p)).Vertex()
        hits: list[tuple[float, Any]] = []
        nearest = (float("inf"), None)
        for e in edges:
            d = BRepExtrema_DistShapeShape(v, e)
            if not d.IsDone():
                raise OccBuildError(
                    f"特征 #{f.id}（{f.type.value}）选棱失败：点到棱的距离计算未完成")
            dist = float(d.Value())
            if dist < nearest[0]:
                nearest = (dist, e)
            if dist <= tol:
                hits.append((dist, e))
        if not hits:
            raise OccBuildError(
                f"特征 #{f.id}（{f.type.value}）选棱失败：模型上找不到 IR 点 "
                f"({p.x:g}, {p.y:g}, {p.z:g}) 附近 {tol:g}mm 内的棱"
                f"（最近的一条也有 {nearest[0]:.4f}mm）"
            )
        if len(hits) > 1:
            # 只按距离排序：TopoDS_Edge 之间没有序关系，直接 sorted(元组) 会 TypeError
            ds = "、".join(f"{d:.6f}" for d, _ in sorted(hits, key=lambda t: t[0])[:4])
            raise OccBuildError(
                f"特征 #{f.id}（{f.type.value}）选棱有歧义：IR 点 "
                f"({p.x:g}, {p.y:g}, {p.z:g}) {tol:g}mm 内命中 {len(hits)} 条棱"
                f"（距离 {ds}）—— 给的多半是**角点**（多条棱的公共端点，"
                f"如圆柱顶圆与柱面 seam 直线共用的顶点）；请改给**棱中点**"
            )
        e = hits[0][1]
        if any(e.IsSame(x) for x in selected):
            redundant += 1                     # 同一棱被重复指名：去重，但要说出来
        else:
            selected.append(e)
    if redundant:
        print(f"  [emit] 特征 #{f.id}：edges 里 {redundant} 个点指向已选中的棱，已去重")
    return selected


# ---------------------------------------------------------------------------
# B-rep 卫生清理：剔除"寄生悬空面"，圆盘孔口膜连带把孔口还给宿主面
# ---------------------------------------------------------------------------
#
# 布尔残留的经典一景（2026-10-17 YZYX 实测定位到特征）：盲孔刀底/顶与材料面
# 精确共面时，后续布尔把该面两侧的材料都切掉、却没把它从壳里删掉 —— 留下一张
# **两侧皆空**的零厚度膜。它不是实体边界（不分隔材料），但 HLR 拿它当几何算：
# 膜遮住的棱被投影判成"隐藏"，BL 视图只导可见线 ⇒ 整圈孔口圆消失
# （YZYX 8 张 z=12 圆盘扣 8 个螺孔口，BL 因此缺 128 段）。
#
# 清理判据（**只用材料分类，不看数值**）：
#   1) 平面面（曲面暂不碰）且面积 ≥ _PRUNE_MIN_AREA（碎/退化面宁可不删）
#   2) 面内取一点 P（最长棱中点朝面内偏，BRepClass_FaceClassifier 复核）；
#      沿面法向 P±_PRUNE_EPS 用 BRepClass3d_SolidClassifier 分类：
#      两侧皆 OUT ⇒ 该面两侧都不是材料 ⇒ 寄生膜
#   3) 从所在壳里删掉该面（按面重建壳，见下）——实体材料一字未变，
#      变的只是 B-rep 拓扑
#
# 两类膜，处置不同：
#   · **普通膜**（plain）：直接删。删完外环棱若变孤儿，护栏会否决整批，
#     效果即"保持原样"（宁可不动）。
#   · **孔口膜**（cap，外环恰一条整圆棱 + 该棱邻一个圆柱孔壁）：只删不行 ——
#     那条圆棱会变孤儿，孔口圆反而更不可见。正解 = **把圆棱交给孔所在的那个
#     平面宿主面当内环**（宿主重建：原曲面 + 外环 + 旧内环 + 各孔口圆棱），
#     删膜后圆棱的邻面仍是 2 个（孔壁 + 宿主）⇒ 流形，孔口圆以宿主内环身份
#     回到 HLR 里。宿主判定：孔心半径 r+0.5 的 8 方向采样，找与孔口共面
#     （|Δz| ≤ 0.01mm）且采样点判 IN 的平面面。
#
# ⚠️ 25nm 病根（2026-10-17 实测）：YZYX 的圆盘膜/圆棱在图纸原生坐标
# z=1553.248475，而宿主面的曲面与全部 wire 在 4 位量化体系 z=1553.248500 ——
# 两者差 **25nm**，超 OCC 顶点/棱容差（1e-7mm = 0.1nm）250 倍，圆棱直接挂上
# 宿主面会让 BRepCheck 报 UnorientableShape(27)（最小复现 _t_gap.py：同面
# valid / 错位 1.5µm 即 [27]）。修法 = `_lift_rim_to()`：原地把圆棱几何与
# 顶点平移到宿主曲面 z（UpdateEdge/UpdateVertex，顶点容差 1e-4mm 让顶点与
# 曲线端点的 nm 级差别落在容差内）。wall 与 seam 引用的是同一个共享
# TShape，不需要重建。图纸本身干净（实测底面线与腔底线差精确 12.000000），
# 25nm 是"两套视图原点口径"的账。
#
# 护栏（每阶段各自判）：BRepCheck 有效、非流形/孤儿棱不增、**体积不变**
# （Δ ≤ max(1.0mm³, 1e-6·V)，实测挪棱后 Δ 0.01mm³）。cap 阶段失败 ⇒ 整批
# 回滚到入参形状（挪棱是原地改共享对象，没法逐条撤销）；plain 阶段失败 ⇒
# 只回滚 plain 阶段、保留 cap 成果。
# 埋入材料内部的两侧皆 IN 面（另一类布尔残留）**不动**：从壳里删它们会开口。
# `REBUILD_NO_PRUNE=1` 关闭（受控实验用，与 CSG_WELD 同类）。

#: 悬空判定沿面法向的偏置（mm）
_PRUNE_EPS = 0.05
#: 面内探针点从最长棱中点朝内偏的距离候选（mm），取第一个确认落在面内的
_PRUNE_INSETS = (0.5, 0.2, 0.05, 0.02)
#: 面积小于它的面不动（mm²）
_PRUNE_MIN_AREA = 0.05
#: 孔口盘找宿主面时，宿主平面与孔口平面的 z 容差（mm）——膜与宿主本该共面，
#: 实测偏差 25nm，0.01 足够宽又窄于任何有意义的几何间隔
_CAP_HOST_DZ = 0.01
#: 挪棱后圆棱顶点容差（mm = 0.1µm > 25nm 的量化差；同时远小于任何真实几何间隙）
_CAP_LIFT_TOL = 1e-4


def _edge_length(e: Any) -> float:
    props = GProp_GProps()
    brepgprop.LinearProperties(e, props)
    return props.Mass()


def _face_inner_point(face: Any, surf: Any) -> Any:
    """在（平面）面内找一个**确定落面**的探针点：最长棱中点朝面内偏。

    朝内方向取 T×n（面内、垂直棱），两侧都试 —— 哪边经
    `BRepClass_FaceClassifier` 判 IN 就用哪边；都不行返回 None（宁可不判）。
    """
    best, best_len = None, -1.0
    fexp = TopExp_Explorer(face, TopAbs_EDGE)
    while fexp.More():
        e = topods.Edge(fexp.Current())
        ln = _edge_length(e)
        if ln > best_len:
            best_len, best = ln, e
        fexp.Next()
    if best is None or best_len <= 0.0:
        return None
    try:
        c = BRepAdaptor_Curve(best)
        # 数值切线：这版 pythonocc 里 `D1(u)` 单参绑定是 4-arg 形式（TypeError），
        # 而 `Curve()` 取底层几何会**堆损坏**（0xc0000374 静默杀进程）——
        # 只走 `Value(u)`，切线用两点差分。
        u0, u1 = c.FirstParameter(), c.LastParameter()
        if not u1 > u0:
            return None
        u = 0.5 * (u0 + u1)
        p0 = c.Value(u)
        du = (u1 - u0) * 1e-3
        pa = c.Value(max(u0, u - du))
        pb = c.Value(min(u1, u + du))
    except Exception:
        return None
    tx, ty, tz = pb.X() - pa.X(), pb.Y() - pa.Y(), pb.Z() - pa.Z()
    tn = math.sqrt(tx * tx + ty * ty + tz * tz)
    if tn < 1e-12:
        return None
    t = (tx / tn, ty / tn, tz / tn)
    d = surf.Plane().Axis().Direction()
    n = (d.X(), d.Y(), d.Z())
    ud = (t[1] * n[2] - t[2] * n[1],
          t[2] * n[0] - t[0] * n[2],
          t[0] * n[1] - t[1] * n[0])
    for off in _PRUNE_INSETS:
        for sgn in (1.0, -1.0):
            q = gp_Pnt(p0.X() + sgn * off * ud[0],
                       p0.Y() + sgn * off * ud[1],
                       p0.Z() + sgn * off * ud[2])
            try:
                if BRepClass_FaceClassifier(face, q, 1e-6).State() == TopAbs_IN:
                    return q
            except Exception:
                break
    return None


def _edge_face_stats(shape: Any) -> tuple[int, int, int]:
    """(棱数, 非流形棱数[相邻面≠2], 孤儿棱数[相邻面=1])。"""
    emap = TopTools_IndexedMapOfShape()
    topexp.MapShapes(shape, TopAbs_EDGE, emap)
    fmap = TopTools_IndexedMapOfShape()
    topexp.MapShapes(shape, TopAbs_FACE, fmap)
    counts: dict[int, set[int]] = {}
    fexp = TopExp_Explorer(shape, TopAbs_FACE)
    while fexp.More():
        f = fexp.Current()
        fi = fmap.FindIndex(f)
        eexp = TopExp_Explorer(f, TopAbs_EDGE)
        while eexp.More():
            counts.setdefault(emap.FindIndex(eexp.Current()), set()).add(fi)
            eexp.Next()
        fexp.Next()
    bad = sum(1 for s in counts.values() if len(s) != 2)
    orphan = sum(1 for s in counts.values() if len(s) == 1)
    return len(counts), bad, orphan


def _wire_edges(w: Any) -> list[Any]:
    out = []
    ee = TopExp_Explorer(w, TopAbs_EDGE)
    while ee.More():
        out.append(topods.Edge(ee.Current()))
        ee.Next()
    return out


def _faces_of_edge(amap: Any, e: Any) -> list[Any]:
    """棱的相邻面（去重，IsSame 口径）。amap 须是 edge→faces 的祖先表。"""
    idx = amap.FindIndex(e)
    if idx == 0:
        return []
    lst = amap.FindFromIndex(idx)
    raw = []
    try:
        for x in lst:
            raw.append(x)
    except TypeError:
        from OCC.Core.TopTools import TopTools_ListIteratorOfListOfShape
        it = TopTools_ListIteratorOfListOfShape(lst)
        while it.More():
            raw.append(it.Value())
            it.Next()
    seen: list[Any] = []
    for x in raw:
        if not any(x.IsSame(s) for s in seen):
            seen.append(x)
    return seen


def _cap_rim(face: Any) -> Any:
    """孔口膜判据：外环恰一条棱且是整圆 ⇒ 返回该棱，否则 None。

    （只认圆盘：外环多段/非圆的膜走普通删除路径。）
    """
    try:
        edges = _wire_edges(breptools.OuterWire(face))
    except Exception:
        return None
    if len(edges) != 1:
        return None
    try:
        if BRepAdaptor_Curve(edges[0]).GetType() == GeomAbs_Circle:
            return edges[0]
    except Exception:
        return None
    return None


def _cap_host(rim: Any, cap: Any, wall: Any, all_faces: list[Any]) -> Any:
    """孔口膜的宿主平面面：孔心半径 r+0.5 的 8 方向采样，找共面且判 IN 的平面。

    找不到返回 None（该盘退化为普通膜处理）。
    """
    try:
        circ = BRepAdaptor_Curve(rim).Circle()
    except Exception:
        return None
    cen, rr = circ.Location(), circ.Radius()
    for k in range(8):
        ang = k * math.pi / 4.0
        q = gp_Pnt(cen.X() + (rr + 0.5) * math.cos(ang),
                   cen.Y() + (rr + 0.5) * math.sin(ang), cen.Z())
        for g in all_faces:
            if g.IsSame(cap) or g.IsSame(wall):
                continue
            try:
                s = BRepAdaptor_Surface(g)
                if s.GetType() != GeomAbs_Plane:
                    continue
                if abs(s.Plane().Location().Z() - cen.Z()) > _CAP_HOST_DZ:
                    continue
                if BRepClass_FaceClassifier(g, q, 1e-6).State() == TopAbs_IN:
                    return g
            except Exception:
                continue
    return None


def _lift_rim_to(rim: Any, z_h: float) -> float:
    """把圆棱的几何与顶点**原地**平移到宿主曲面 z（dz 返回值，单位 mm）。

    pythonocc 未暴露 gp_Circ 拷贝构造，只能由 gp_Ax2 重建；UpdateEdge/
    UpdateVertex 改的是共享 TShape，孔壁面/接缝自动看到新几何。
    """
    c = BRepAdaptor_Curve(rim)
    circ = c.Circle()
    dz = z_h - circ.Location().Z()
    if abs(dz) < 1e-9:
        return 0.0
    ax2 = circ.Position()
    ax2.Translate(gp_Vec(0.0, 0.0, dz))
    b = BRep_Builder()
    b.UpdateEdge(rim, Geom_Circle(gp_Circ(ax2, circ.Radius())), _CAP_LIFT_TOL)
    v1 = topods.Vertex(topexp.FirstVertex(rim))
    p1 = BRep_Tool.Pnt(v1)
    b.UpdateVertex(v1, gp_Pnt(p1.X(), p1.Y(), p1.Z() + dz), _CAP_LIFT_TOL)
    v2 = topods.Vertex(topexp.LastVertex(rim))
    if not v2.IsSame(v1):
        p2 = BRep_Tool.Pnt(v2)
        b.UpdateVertex(v2, gp_Pnt(p2.X(), p2.Y(), p2.Z() + dz), _CAP_LIFT_TOL)
    return dz


def _face_statuses(face: Any) -> list[int] | None:
    """单面 BRepCheck 状态码（空列表=无错；None=查询不到子状态表）。"""
    an = BRepCheck_Analyzer(face)
    an.IsValid()
    res = an.Result(face)
    if res is None:
        return None
    it = BRepCheck_ListIteratorOfListOfStatus(res.Status())
    bad = []
    while it.More():
        if it.Value() != BRepCheck_NoError:
            bad.append(it.Value())
        it.Next()
    return bad


def _rebuild_host_face(host: Any, rims: list[Any]) -> Any:
    """宿主面重建：原曲面 + 外环 + 旧内环 + 各孔口圆棱（作新内环）。

    返回新面（朝向随宿主）；构建失败或单面自检不过返回 None。
    圆棱方向试原向/反向两种（孔壁与膜的环绕向不一定同向，实测反向才是
    valid 的那侧）。
    """
    surf = BRep_Tool.Surface(host)
    outer = breptools.OuterWire(host)
    old_inner = []
    wexp = TopExp_Explorer(host, TopAbs_WIRE)
    while wexp.More():
        w = topods.Wire(wexp.Current())
        wexp.Next()
        if not w.IsSame(outer):
            old_inner.append(w)

    def build(reverse_inner: bool) -> Any:
        mk = BRepBuilderAPI_MakeFace(surf, outer)
        if not mk.IsDone():
            return None
        for w in old_inner:
            mk.Add(w)
        for e in rims:
            wm = BRepBuilderAPI_MakeWire(e.Reversed() if reverse_inner else e)
            if not wm.IsDone():
                return None
            mk.Add(wm.Wire())
        return mk.Face()

    nf_a, nf_b = build(False), build(True)
    st_a = _face_statuses(nf_a) if nf_a is not None else None
    st_b = _face_statuses(nf_b) if nf_b is not None else None
    nf = None
    if st_b == []:
        nf = nf_b
    elif st_a == []:
        nf = nf_a
    if nf is None:
        return None
    nf.Orientation(host.Orientation())
    return nf


def _rebuild_shells(shape: Any, drop: list[Any],
                    replace: list[tuple[Any, Any]]) -> Any:
    """按面重建全部壳：丢掉 drop 里的面、把 replace 的旧面换成新面。

    不做 BRep_Builder.Remove：它只摘面、壳的棱/点表里会残留"死边"，
    BRepCheck 立刻判无效（实测 21→36 非流形）。改为每个 solid 的每个壳用
    保留面重新 MakeShell+Add —— 表干净、无冻结核问题。
    """
    builder = BRep_Builder()
    new_solids: list[Any] = []
    sexp = TopExp_Explorer(shape, TopAbs_SOLID)
    while sexp.More():
        solid = topods.Solid(sexp.Current())
        sexp.Next()
        new_shells: list[Any] = []
        ssexp = TopExp_Explorer(solid, TopAbs_SHELL)
        while ssexp.More():
            shell = topods.Shell(ssexp.Current())
            ssexp.Next()
            keep: list[Any] = []
            ff = TopExp_Explorer(shell, TopAbs_FACE)
            while ff.More():
                f = topods.Face(ff.Current())
                ff.Next()
                if any(f.IsSame(d) for d in drop):
                    continue
                nh = None
                for old, new in replace:
                    if f.IsSame(old):
                        nh = new
                        break
                keep.append(nh if nh is not None else f)
            ns = TopoDS_Shell()
            builder.MakeShell(ns)
            for f in keep:
                builder.Add(ns, f)
            new_shells.append(ns)
        nsolid = TopoDS_Solid()
        builder.MakeSolid(nsolid)
        for sh in new_shells:
            builder.Add(nsolid, sh)
        new_solids.append(nsolid)
    out = TopoDS_Compound()
    builder.MakeCompound(out)
    for s in new_solids:
        builder.Add(out, s)
    return out


def _prune_guard(before: Any, after: Any) -> tuple[bool, str]:
    """清理护栏：BRepCheck 有效 + 非流形/孤儿棱不增 + 实体材料（体积）不变。"""
    n0, bad0, orphan0 = _edge_face_stats(before)
    n1, bad1, orphan1 = _edge_face_stats(after)
    valid = BRepCheck_Analyzer(after).IsValid()
    try:
        v0, v1 = volume_of(before), volume_of(after)
    except Exception as e:
        return False, f"体积测量失败（{e}）"
    vol_ok = abs(v1 - v0) <= max(1.0, 1e-6 * abs(v0))
    ok = valid and orphan1 <= orphan0 and bad1 <= bad0 and vol_ok
    return ok, (f"有效={valid} 棱{n0}->{n1} 非流形{bad0}->{bad1} "
                f"孤儿{orphan0}->{orphan1} 体积{v0:.2f}->{v1:.2f} (Δ{v1 - v0:+.2f})")


def _prune_dangling_faces(shape: Any) -> tuple[Any, list[Any]]:
    """剔除寄生悬空面（两侧皆 OUT 的平面膜），返回 (shape, 处理的面列表)。

    孔口膜（圆盘 + 圆柱孔壁邻面）走「圆棱挪到宿主平面 → 宿主重建带孔内环
    → 删膜」：孔口圆以宿主内环身份回到 HLR，不再被膜扣成隐藏。
    普通膜直接删（外环棱若变孤儿，plain 阶段护栏回滚 = 保持原样）。

    失败时按阶段回滚：cap 阶段失败整批回滚到入参形状（挪棱是原地改共享
    对象，没法逐条撤销）；plain 阶段失败只回滚该阶段。清理是卫生工作，
    宁可不动，也不能把 B-rep 修坏。
    """
    # 在**副本**上作业：挪棱原地改共享 TShape，失败时逐条撤销不成立，
    # 只有整棵树是副本、失败时丢掉整棵树，回滚才成立。
    work = BRepBuilderAPI_Copy(shape).Shape()

    # ---- ① 候选：两侧皆 OUT 的平面膜 ----
    cands: list[Any] = []
    fexp = TopExp_Explorer(work, TopAbs_FACE)
    while fexp.More():
        f = topods.Face(fexp.Current())
        fexp.Next()
        try:
            surf = BRepAdaptor_Surface(f)
            if surf.GetType() != GeomAbs_Plane:
                continue
            props = GProp_GProps()
            brepgprop.SurfaceProperties(f, props)
            if props.Mass() < _PRUNE_MIN_AREA:
                continue
        except Exception:
            continue
        p = _face_inner_point(f, surf)
        if p is None:
            continue
        d = surf.Plane().Axis().Direction()
        try:
            cls = BRepClass3d_SolidClassifier(work)
            cls.Perform(gp_Pnt(p.X() + _PRUNE_EPS * d.X(),
                               p.Y() + _PRUNE_EPS * d.Y(),
                               p.Z() + _PRUNE_EPS * d.Z()), 1e-6)
            a = cls.State() == TopAbs_IN
            cls.Perform(gp_Pnt(p.X() - _PRUNE_EPS * d.X(),
                               p.Y() - _PRUNE_EPS * d.Y(),
                               p.Z() - _PRUNE_EPS * d.Z()), 1e-6)
            b = cls.State() == TopAbs_IN
        except Exception:
            continue
        if not a and not b:
            cands.append(f)
    if not cands:
        return shape, []

    # ---- ② 分类：孔口膜（cap）vs 普通膜（plain） ----
    amap = TopTools_IndexedDataMapOfShapeListOfShape()
    topexp.MapShapesAndAncestors(work, TopAbs_EDGE, TopAbs_FACE, amap)
    all_faces: list[Any] = []
    fexp = TopExp_Explorer(work, TopAbs_FACE)
    while fexp.More():
        all_faces.append(topods.Face(fexp.Current()))
        fexp.Next()
    caps: list[tuple[Any, Any, Any]] = []      # (膜, 圆棱, 宿主)
    plain: list[Any] = []
    for f in cands:
        rim = _cap_rim(f)
        wall = None
        if rim is not None:
            for g in _faces_of_edge(amap, rim):
                if g.IsSame(f):
                    continue
                try:
                    if BRepAdaptor_Surface(g).GetType() != GeomAbs_Plane:
                        wall = g
                        break
                except Exception:
                    continue
        host = _cap_host(rim, f, wall, all_faces) if wall is not None else None
        if host is None:
            plain.append(f)
        else:
            caps.append((f, rim, host))

    # ---- ③ cap 阶段：挪棱 → 重建宿主 → 删膜 ----
    cur = shape
    handled: list[Any] = []
    if caps:
        host_rims: list[tuple[Any, list[Any]]] = []
        for cf, rim, hf in caps:
            try:
                z_h = BRepAdaptor_Surface(hf).Plane().Location().Z()
                _lift_rim_to(rim, z_h)
            except Exception:
                print("  [清洁] 孔口膜圆棱挪移失败 —— cap 阶段整批放弃")
                return shape, []
            ent = None
            for x in host_rims:
                if x[0].IsSame(hf):
                    ent = x
                    break
            if ent is None:
                ent = (hf, [])
                host_rims.append(ent)
            ent[1].append(rim)
        replace = []
        for hf, rims in host_rims:
            nf = _rebuild_host_face(hf, rims)
            if nf is None:
                print("  [清洁] 孔口膜宿主面重建失败 —— cap 阶段整批放弃")
                return shape, []
            replace.append((hf, nf))
        cand_a = _rebuild_shells(work, [c for c, _, _ in caps], replace)
        ok, desc = _prune_guard(shape, cand_a)
        if ok:
            cur = cand_a
            handled.extend(c for c, _, _ in caps)
            print(f"  [清洁] 孔口膜 {len(caps)} 张 → 圆棱并入宿主内环后删膜"
                  f"（宿主 {len(replace)} 张；{desc}）")
        else:
            print(f"  [清洁] 孔口膜 {len(caps)} 张清理护栏不过（{desc}）"
                  f"—— cap 阶段整批回滚")
            return shape, []

    # ---- ④ plain 阶段：普通膜直接删（失败只回滚本阶段） ----
    if plain:
        cand_b = _rebuild_shells(cur, plain, [])
        ok, desc = _prune_guard(cur, cand_b)
        if ok:
            cur = cand_b
            handled.extend(plain)
            print(f"  [清洁] 普通悬空膜 {len(plain)} 张已删（{desc}）")
        else:
            print(f"  [清洁] 普通悬空膜 {len(plain)} 张护栏不过（{desc}）"
                  f"—— plain 阶段回滚（保持原样）")
    return cur, handled


# ---------------------------------------------------------------------------
# 逐特征建模
# ---------------------------------------------------------------------------

def _profile_desc(profile: Any) -> str:
    """轮廓的描述串（点列 vs Profile2 两种契约的记账口径）。"""
    if isinstance(profile, Profile2):
        n_arc = sum(1 for s in profile.segments if s.kind == "arc")
        return f"{len(profile.segments)} 段轮廓（{n_arc} 弧）"
    return f"{len(profile)} 点轮廓"


def _profile_bbox_ab(profile: Any) -> tuple[float, float, float, float]:
    """轮廓在 (a, b) 系里的 bbox —— ``Profile2`` 含弧的四象限极值，点列取端点包围盒。"""
    if isinstance(profile, Profile2):
        bb = profile.bbox()
        return bb.xmin, bb.ymin, bb.xmax, bb.ymax
    xs = [float(p[0]) for p in profile]
    ys = [float(p[1]) for p in profile]
    return min(xs), min(ys), max(xs), max(ys)


def _scaled_profile(f: Feature, profile: Any, sa: float, sb: float,
                    what: str) -> Any | None:
    """轮廓相对 bbox 中心按 (sa, sb) 缩放；两轴都缩到 0 时返回 None（收敛成一点）。

    弧在**非等比**缩放下会变成椭圆（``ProfileSeg2`` 表达不了）⇒ 显式拒绝；
    等比缩放（sa == sb > 0）时半径与圆心同步缩放、角度与走向不变。
    """
    if sa < 0.0 or sb < 0.0:
        raise OccBuildError(
            f"特征 #{f.id}（{f.type.value}）{what}：锥化缩放系数不能为负"
            f"（({sa:g},{sb:g})；负系数 = 翻面镜像，不在契约内）")
    x0, y0, x1, y1 = _profile_bbox_ab(profile)
    ca, cb = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    # ⚠️ 缩放系数是**无量纲**的，不能用 _EPS = 0.5（那是切割余量 mm）：
    # 0.3 的锥化在它眼里会变成"退化到一点"
    if abs(sa) < 1e-9 and abs(sb) < 1e-9:
        return None
    if isinstance(profile, Profile2):
        if abs(sa - sb) > 1e-9 and any(s.kind == "arc" for s in profile.segments):
            raise OccBuildError(
                f"特征 #{f.id}（{f.type.value}）{what}：含弧轮廓不支持非等比锥化"
                f"（({sa:g},{sb:g}) 会把弧缩成椭圆，轮廓契约表达不了）")
        out = []
        for s in profile.segments:
            c = s.center
            out.append(ProfileSeg2(
                s.kind,
                Point2(ca + sa * (s.p1.x - ca), cb + sb * (s.p1.y - cb)),
                Point2(ca + sa * (s.p2.x - ca), cb + sb * (s.p2.y - cb)),
                None if c is None else Point2(ca + sa * (c.x - ca),
                                              cb + sb * (c.y - cb)),
                s.radius * sa if s.kind == "arc" else 0.0,
                s.ccw, s.sa, s.ea))
        return Profile2(tuple(out))
    return [(ca + sa * (float(p[0]) - ca), cb + sb * (float(p[1]) - cb))
            for p in profile]


def _loft_taper(f: Feature, profile: Any, length: float,
                sa: float, sb: float) -> Any:
    """底面轮廓（t=0）+ 顶部缩放截面（t=length）放样成锥化体。

    两个截面走同一条 `BRepOffsetAPI_ThruSections`：顶面退化（sa=sb=0）时
    改喂 ``AddVertex``（实测：60×60 底 + 顶点 = 棱锥实体，体积与解析值
    逐位一致 72,000.0；截锥路径 126,000.0 亦为解析值）。
    """
    if length <= 0.0:
        raise OccBuildError(f"特征 #{f.id}（{f.type.value}）锥化拉伸长度必须为正，实得 {length}")
    o, d = _axis_of(f)
    b1, b2 = basis_of(d)
    bottom = _profile_face(f, profile, 0.0, "基体底面")
    bw = breptools.OuterWire(bottom)
    if bw.IsNull():
        raise OccBuildError(f"特征 #{f.id}（{f.type.value}）基体底面取外环失败")
    mk = BRepOffsetAPI_ThruSections(True, True)     # isSolid, ruled（直纹面）
    mk.AddWire(bw)
    top_profile = _scaled_profile(f, profile, sa, sb, "基体顶面")
    if top_profile is None:
        x0, y0, x1, y1 = _profile_bbox_ab(profile)
        apex = _at(o, b1, b2, d, (x0 + x1) / 2.0, (y0 + y1) / 2.0, length)
        mk.AddVertex(BRepBuilderAPI_MakeVertex(_pnt(apex)).Vertex())
    else:
        top = _profile_face(f, top_profile, length, "基体顶面")
        tw = breptools.OuterWire(top)
        if tw.IsNull():
            raise OccBuildError(f"特征 #{f.id}（{f.type.value}）基体顶面取外环失败")
        mk.AddWire(tw)
    return _built(mk, f, "锥化拉伸")


def _build_base(shape: Any, f: Feature, validate: bool) -> tuple[Any, str]:
    """BASE：闭合轮廓沿轴拉伸成基体（零件的第一块材料）。

    ``taper_scale``（可选）给顶部截面的缩放 (sa, sb)：缺省 / ``(1, 1)`` 走
    直棱柱（``_extrude``），否则走 ``_loft_taper`` 放样 —— ``(0, 0)`` 是
    收敛到一点的棱锥（``图形练习`` 的四棱锥）。
    """
    o, d = _axis_of(f)
    length = float(_param(f, "length"))
    profile = _param(f, "profile")
    taper = _opt(f, "taper_scale", None)
    if taper is not None and not (abs(float(taper[0]) - 1.0) < 1e-12
                                  and abs(float(taper[1]) - 1.0) < 1e-12):
        sa, sb = float(taper[0]), float(taper[1])
        tool = _loft_taper(f, profile, length, sa, sb)
        return _add_material(shape, tool, f, validate), \
            (f"base 锥化拉伸 {_profile_desc(profile)} h={length:g}mm "
             f"顶部缩放 ({sa:g},{sb:g}) 沿 ({d.x:g},{d.y:g},{d.z:g})")
    face = _profile_face(f, profile, 0.0, "基体轮廓")
    tool = _extrude(face, d, length, f, "基体拉伸")
    return _add_material(shape, tool, f, validate), \
        f"base 拉伸 {_profile_desc(profile)} h={length:g}mm 沿 ({d.x:g},{d.y:g},{d.z:g})"


def _build_revolve(shape: Any, f: Feature, validate: bool) -> tuple[Any, str]:
    """REVOLVE：母线 `radius_profile = [(沿轴坐标, 半径)]` 绕轴回转。

    母线要**闭合成环**：末点 → 轴上垂足 → 沿轴回到首点垂足 → 首点。
    落在轴上的点（半径 0）与垂足重合，去重后自动省掉零长边 ——
    实测 `MakeRevol` 吃"闭合环含轴段"毫无问题，不需要偷偷离轴 ε
    （旧管线 `_tor9` 的 53.7% 空心体正是"把边画在旋转轴上"另加了一套错误的
    保护体补丁造成的，那是补丁的错，不是核的错）。

    母线里的**圆弧采样段**（连续 ≥4 点严格共圆，见 ``_arc_runs2``）改画真
    圆弧边：折线会留下逐点环缝（每圈一条棱），在端视/俯视里投影成图纸没有
    的横线堆。检测不到圆弧的母线走原折线路径，逐位不变。
    """
    o, d = _axis_of(f)
    ang = float(_param(f, "angle_deg"))
    profile = _param(f, "radius_profile")
    if not isinstance(profile, (list, tuple)) or len(profile) < 2:
        raise OccBuildError(
            f"特征 #{f.id}（revolve）母线至少 2 点，实得 {profile!r}")
    if ang <= 0.0:
        raise OccBuildError(f"特征 #{f.id}（revolve）回转角必须为正，实得 {ang}")
    b1, b2 = basis_of(d)
    # 母线点：(沿轴 t, 半径 r) → o + b1·r + d·t。径向取 b1（不是 b2）——
    # 回转体是绕轴的，径向取哪条都一样，但取 b1 与 `profile` 的 (a,b) 约定同源。
    pts = [_at(o, b1, b2, d, float(r), 0.0, float(t)) for t, r in profile]
    # 闭合成环：末点 → 轴上垂足 → 沿轴 → 首点的轴上垂足 → 首点（端点 r=0 时自动重合）
    feet = [_at(o, b1, b2, d, 0.0, 0.0, (p - o).dot(d)) for p in (pts[-1], pts[0])]
    runs = _arc_runs2([(float(t), float(r)) for t, r in profile])
    if any(kind == "arc" for kind, _, _ in runs):
        # 母线含**圆弧采样段**（严格共圆 ≥4 点）：改画真圆弧边。折线发射会把
        # 每个采样点变成一圈环缝棱线——YZYX 塔 R15 转角折线版俯视图 306 段
        # 假棱、全视图多 387（图纸没有这些缝）；真弧后塔=柱+环面+端面，干净。
        wire = BRepBuilderAPI_MakeWire()

        def _add(e: Any) -> None:
            wire.Add(e)
            if not wire.IsDone():
                raise OccBuildError(
                    f"特征 #{f.id}（revolve）回转母线连线失败"
                    f"（第 {wire.Error()} 号错误：端点不接/重复）")
        for kind, i0, j0 in runs:
            if kind == "line":
                for k in range(i0, j0):
                    _add(BRepBuilderAPI_MakeEdge(_pnt(pts[k]),
                                                 _pnt(pts[k + 1])).Edge())
            else:
                g = GC_MakeArcOfCircle(_pnt(pts[i0]), _pnt(pts[(i0 + j0) // 2]),
                                       _pnt(pts[j0]))
                if not g.IsDone():
                    raise OccBuildError(
                        f"特征 #{f.id}（revolve）母线第 {i0}..{j0} 点圆弧拟合失败")
                _add(BRepBuilderAPI_MakeEdge(g.Value()).Edge())
        for a, b in ((pts[-1], feet[0]), (feet[0], feet[1]), (feet[1], pts[0])):
            if a.distance_to(b) > 1e-9:
                _add(BRepBuilderAPI_MakeEdge(_pnt(a), _pnt(b)).Edge())
        mkf = BRepBuilderAPI_MakeFace(wire.Wire())
        if not mkf.IsDone():
            raise OccBuildError(
                f"特征 #{f.id}（revolve）回转母线（含圆弧）共面性/自交导致建面失败")
        face = mkf.Face()
    else:
        face = _polygon_face(pts + feet, f, "回转母线")
    tool = _built(BRepPrimAPI_MakeRevol(
        face, gp_Ax1(_pnt(o), gp_Dir(d.x, d.y, d.z)), library.radians(ang)),
        f, f"回转（{len(profile)} 点母线）")
    return _add_material(shape, tool, f, validate), \
        f"revolve {len(profile)} 点母线 {ang:g}° 绕 ({d.x:g},{d.y:g},{d.z:g})"


def _build_boss(shape: Any, f: Feature, validate: bool) -> tuple[Any, str]:
    """BOSS：圆柱凸台，自 `axial_at` 沿轴长出 `height`。"""
    r = float(_param(f, "radius"))
    h = float(_param(f, "height"))
    if h <= 0.0:
        raise OccBuildError(f"特征 #{f.id}（boss）高度必须为正，实得 {h}")
    t0 = _axial_at(f)
    tool = _cylinder(f, r, t0, t0 + h, "凸台")
    return _add_material(shape, tool, f, validate), f"boss Ø{2 * r:g}×{h:g} 自 {t0:g}"


def _build_hole(shape: Any, f: Feature, validate: bool) -> tuple[Any, str]:
    """HOLE：圆柱切除。`through=True` 切穿材料（按实测算深度，不用贯穿条件）。"""
    o, d = _axis_of(f)
    r = float(_param(f, "radius"))
    through = bool(_param(f, "through"))
    count = int(_opt(f, "count", 0) or 0)
    if count > 1:
        # 契约只说"同一轴上的孔数"，没给分布（间距/阵列）—— 按 1 个孔建就是**少建**，
        # 静默少建正是旧管线的病，故宁可拒绝（与 sw_builder 同判）。
        raise OccBuildError(
            f"特征 #{f.id}（hole）count={count} > 1：契约未定义这些孔如何分布"
            f"（间距/角度均缺），无法忠实发射；请改用 PATTERN 或补齐分布参数"
        )
    if shape is None:
        raise OccBuildError(f"特征 #{f.id}（hole）没有基体可切")
    t0 = _axial_at(f)                               # 契约：HOLE 的 axial_at = 孔口
    # 方向约定（两个发射器一致）：**轴向 = 钻入方向**，孔自孔口朝 +轴向 延伸。
    # 于是"自上而下钻盲孔"要写成轴指向 −z（而不是把 axial_at 填成孔底）——
    # 通孔那支也依赖同一约定（材料必须在孔口的 +轴向 一侧），两处自洽。
    if through:
        t_hi = _axial_max(shape, o, d) + _EPS
        t_lo = min(t0, t_hi - _EPS) - _EPS
        how = "通孔"
    else:
        depth = float(_param(f, "depth"))           # 契约：through=True 时忽略 depth
        t_lo, t_hi = t0, t0 + depth
        how = f"盲孔深{depth:g}（自 {t0:g} 朝 +轴向）"
    r_top = _opt(f, "radius_top", None)             # 锥孔：radius=起始端，radius_top=远端
    if r_top is not None and abs(float(r_top) - r) > 1e-9:
        tool = _cone(f, r, float(r_top), t_lo, t_hi, how)
        return _cut(shape, tool, f, validate), \
            f"cut 锥孔 Ø{2 * r:g}→Ø{2 * float(r_top):g} {how}"
    # 圆柱刀：端点贴着邻腔的相切面时外扩到端面圆盘整体落进空腔（锥刀不加 ——
    # 改端点会改锥度，那是另一笔账；实测出问题的两处都是圆柱）。
    t_lo, t_hi = _break_tangency(shape, o, d, t_lo, t_hi, r, _may_reopen(f))
    tool = _cylinder(f, r, t_lo, t_hi, how)
    return _cut(shape, tool, f, validate), f"cut Ø{2 * r:g} {how}"


def _build_pocket(shape: Any, f: Feature, validate: bool) -> tuple[Any, str]:
    """POCKET：闭合轮廓腔。契约里 `axial_at` = **腔底**，故自底向上挖 depth。"""
    profile = _param(f, "profile")
    depth = float(_param(f, "depth"))
    if depth <= 0.0:
        raise OccBuildError(f"特征 #{f.id}（pocket）深度必须为正，实得 {depth}")
    t_bot = _axial_at(f)
    o, d = _axis_of(f)
    face = _profile_face(f, profile, t_bot, "腔轮廓")
    tool = _extrude(face, d, depth, f, "腔拉伸")
    if shape is None:
        raise OccBuildError(f"特征 #{f.id}（pocket）没有基体可切")
    return _cut(shape, tool, f, validate), \
        f"cut 腔 {_profile_desc(profile)} 深{depth:g} 底 {t_bot:g}"


def _build_slot(shape: Any, f: Feature, validate: bool) -> tuple[Any, str]:
    """SLOT：矩形槽，以轴为中心，`length` 沿 b1 × `width` 沿 b2 × `depth` 沿轴。

    ⚠️ 契约缺口（见模块 docstring 第 2 条）：`library._predict_slot` 把 `length`
    画在**轴**上，与本约定（及 `sw_builder`）冲突。两个发射器先对齐同一套，
    预测层那条另案处理。
    """
    width = float(_param(f, "width"))
    length = float(_param(f, "length"))
    depth = float(_param(f, "depth"))
    for label, v in (("width", width), ("length", length), ("depth", depth)):
        if v <= 0.0:
            raise OccBuildError(f"特征 #{f.id}（slot）{label} 必须为正，实得 {v}")
    t_bot = _axial_at(f)                             # 契约：SLOT 的 axial_at = 槽底
    hw, hl = width / 2.0, length / 2.0
    face = _profile_face(f, [(-hl, -hw), (hl, -hw), (hl, hw), (-hl, hw)],
                         t_bot, "槽轮廓")
    o, d = _axis_of(f)
    tool = _extrude(face, d, depth, f, "槽拉伸")
    if shape is None:
        raise OccBuildError(f"特征 #{f.id}（slot）没有基体可切")
    return _cut(shape, tool, f, validate), \
        f"cut 槽 {length:g}×{width:g} 深{depth:g} 底 {t_bot:g}"


def _fillet_section(o: Point3, ea: Vector3, eb: Vector3, r: float, *,
                    add: bool):
    """圆角工具的剖面 face：在 ``ea``/``eb`` 张成的平面里、以 ``o`` 为原点。

    (a, b) 坐标与识别侧同一口径（见 `features/roundovers.py` 契约）：

    - ``add=False``（凸圆角**切**刀）：a 指向材料内（a=0 在壁上）、b 自
      **切线面**起，剖面 = 角方块 − 四分之一圆盘（圆心 (r, 0)）——即
      ``a ∈ [−1, u(b)]、u(b) = r − √(r²−b²)``，壁外多伸 1mm 落在空气里。
    - ``add=True``（凹圆角**补**料）：a 由壁向外、b 自基体顶面起，剖面 =
      角方块 − 四分之一圆盘（圆心 (r, r)），补上去正好把交角填成 R。
    """
    def P(a: float, b: float) -> Any:
        return gp_Pnt(o.x + ea.x * a + eb.x * b,
                      o.y + ea.y * a + eb.y * b,
                      o.z + ea.z * a + eb.z * b)

    c45 = math.cos(math.pi / 4.0) * r
    w = BRepBuilderAPI_MakeWire()
    if add:
        w.Add(BRepBuilderAPI_MakeEdge(P(0.0, 0.0), P(0.0, r)).Edge())
        w.Add(BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(
            P(0.0, r), P(r - c45, r - c45), P(r, 0.0)).Value()).Edge())
        w.Add(BRepBuilderAPI_MakeEdge(P(r, 0.0), P(0.0, 0.0)).Edge())
    else:
        w.Add(BRepBuilderAPI_MakeEdge(P(-1.0, 0.0), P(-1.0, r)).Edge())
        w.Add(BRepBuilderAPI_MakeEdge(P(-1.0, r), P(r, r)).Edge())
        w.Add(BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(
            P(r, r), P(r - c45, c45), P(0.0, 0.0)).Value()).Edge())
        w.Add(BRepBuilderAPI_MakeEdge(P(0.0, 0.0), P(-1.0, 0.0)).Edge())
    return BRepBuilderAPI_MakeFace(w.Wire()).Face()


def _top_round_tool(org: Point3, b1v: Vector3, b2v: Vector3, axis: Vector3,
                    s: ProfileSeg2, t_z0: float, r: float, ccw: bool,
                    down: bool = False):
    """轮廓一段（直线/弧）的凸圆角刀 —— 逐段**精确**扫掠（不近似、不圆角核）。

    直线段沿其方向 ``MakePrism``；圆弧段绕弧心竖轴 ``MakeRevol`` 角跨度。
    两者都还原成真圆弧边（`BRepFilletAPI` 在本零件任何子集上 IsDone=False，
    见 `features/roundovers.py` 模块 docstring）。

    ``down=True``：刀朝 −axis 那一侧扫（基体**底**缘的凸圆角，v0.6.83）。
    """
    def p_in(px: float, py: float) -> Point3:
        """轮廓局部 2D → placement 平面内的模型点。"""
        return org + b1v * px + b2v * py

    sgn = 1.0 if ccw else -1.0                  # 环 CCW ⇒ 材料在行进左方
    eb = Vector3(-axis.x, -axis.y, -axis.z) if down else axis
    if s.is_arc:
        cx, cy = s.center.x, s.center.y
        rad = math.hypot(s.p1.x - cx, s.p1.y - cy)
        if rad <= 1e-9:
            raise OccBuildError("轮廓弧半径退化，无法生成圆角刀")
        ux, uy = (s.p1.x - cx) / rad, (s.p1.y - cy) / rad
        # 弧自转方向与环同 ⇒ 凸角（材料朝圆心）；反向 ⇒ 凹角（材料背圆心）
        m = 1.0 if s.ccw == ccw else -1.0
        ea = b1v * (-ux * m) + b2v * (-uy * m)
        face = _fillet_section(p_in(s.p1.x, s.p1.y) + axis * t_z0, ea, eb,
                               r, add=False)
        c3 = p_in(cx, cy) + axis * t_z0
        span = ((s.ea - s.sa) % (2 * math.pi)) if s.ccw else \
               -((s.sa - s.ea) % (2 * math.pi))
        ax = gp_Ax1(gp_Pnt(c3.x, c3.y, c3.z), gp_Dir(axis.x, axis.y, axis.z))
        return BRepPrimAPI_MakeRevol(face, ax, span).Shape(), \
            f"弧 r{rad:g} 跨 {math.degrees(span):+.2f}°"
    dx, dy = s.p2.x - s.p1.x, s.p2.y - s.p1.y
    ln = math.hypot(dx, dy)
    if ln <= 1e-9:
        raise OccBuildError("轮廓线段长度退化，无法生成圆角刀")
    tx, ty = dx / ln, dy / ln
    ea = b1v * (-ty * sgn) + b2v * (tx * sgn)
    face = _fillet_section(p_in(s.p1.x, s.p1.y) + axis * t_z0, ea, eb,
                           r, add=False)
    vec = b1v * (tx * ln) + b2v * (ty * ln)
    return BRepPrimAPI_MakePrism(face, gp_Vec(vec.x, vec.y, vec.z)).Shape(), \
        f"线 L={ln:.3f}"


def _mate_prisms(f: Feature, part: Part, base_id: FeatureId, org: Point3,
                 axis: Vector3, t_lo: float, t_hi: float, cut_ids=None):
    """树里**别的**加料特征（BASE/BOSS、轴与刀平行）沿轴拉成棱柱 —— 供刀避让。

    刀（棱柱/回转体）不认材料归谁：切削域内一概切掉。可**抬升体落在自己轮廓
    之内**的那块材料属于抬升体，不该算基体顶边的倒圆。实测（bracket 第四笔，
    2026-10-10）不避让的代价：体育场内部被削 0.7mm²/mm —— 盒探针 x∈[25,60]、
    y∈[169.4,171.05]、z∈[21,24.2] 少 24.2，而金值那里恰好全满（184.80 = 盒体积）。

    返回 (棱柱表, 记账行表)。轴不平行 / 没有轮廓的**记账不避让**（读不出来就
    不猜），不静默。
    """
    prisms: list[Any] = []
    notes: list[str] = []
    for g in part.features:
        if g.id == base_id or g.type.value not in (FeatureType.BASE, FeatureType.BOSS):
            continue
        c = g.params.get("profile")
        if c is None or c.value is None:
            notes.append(f"#{g.id} 无轮廓未避让")
            continue
        o_g, d_g = _axis_of(g)
        if abs(abs(d_g.dot(axis)) - 1.0) > 1e-9:
            notes.append(f"#{g.id} 轴不平行未避让")
            continue
        # 刀的轴向区间 [t_lo, t_hi]（相对 org）换算到 g 自己的轴系坐标
        s = 1.0 if d_g.dot(axis) > 0 else -1.0
        c0 = (org - o_g).dot(d_g) + s * t_lo
        c1 = (org - o_g).dot(d_g) + s * t_hi
        t0, t1 = (c0, c1) if c0 <= c1 else (c1, c0)
        # 只避让**顶面高过刀下界**的伙伴（v0.6.85）：
        # 伙伴的轮廓棱柱是"这块平面不归基体顶边"的判据，但如果伙伴整个都在刀的
        # 下方（顶面 < 刀下界），它根本挡不住那条棱 —— 比如 rib 的顶缘圆角
        # （z 33..36）被站在下面的 #0 板（顶 24）挡住了，沿 x_lo 的那一段就白丢。
        # 注意：v0.6.84 曾用"轴向区间求交"代替，抬升区（底=基体顶）被整片丢掉、
        # 体积崩塌（191,882→49,686）。这里用的是"顶面高度"，不是区间求交。
        gp = g.params or {}
        if g.type.value == FeatureType.BASE.value:
            e_bot, e_top = 0.0, float(_param(g, "length"))
        else:
            e_bot = _axial_at(g)
            e_top = e_bot + float(_param(g, "height"))
        t_top = (o_g - org).dot(axis) + s * e_top
        t_bot = (o_g - org).dot(axis) + s * e_bot
        if t_top < t_lo - 0.5:
            notes.append(f"#{g.id} 顶面低于刀下界未避让")
            continue
        if t_bot > t_hi + 0.5:
            notes.append(f"#{g.id} 底面高于刀上界未避让")
            continue
        t0 -= 1.0
        t1 += 1.0
        face = _profile_face(g, c.value, t0, "避让棱柱")
        prism = _extrude(face, d_g, t1 - t0, g, "避让棱柱")
        # 扣掉已经发生过的切除（v0.6.90）：伙伴的轮廓是原始轮廓 —— 被 pocket
        # 切掉的区域不该还挡着刀（台体 x>188.4 那段的底缘圆角就是被已切的板
        # 轮廓挡住没切）。
        for cid in (cut_ids or ()):
            cut = next((x for x in part.features if x.id == cid), None)
            if cut is None:
                continue
            cp = cut.params or {}
            prof_c = cp.get("profile")
            a, dpt = cp.get("axial_at"), cp.get("depth")
            if prof_c is None or a is None or dpt is None:
                continue
            pv = prof_c.value
            if not isinstance(pv, Profile2):
                continue
            c0 = float(a.value)
            c1 = c0 + float(dpt.value)
            if abs(d_g.dot(axis)) < 0.999:        # 只扣同向的
                continue
            o_c = axis
            try:
                cf = _profile_face(cut, pv, c0, "切除棱柱")
            except Exception:                     # noqa: BLE001
                continue
            op = BRepAlgoAPI_Cut(prism, _extrude(cf, d_g, c1 - c0, cut, "切除棱柱"))
            if op.IsDone():
                prism = op.Shape()
        prisms.append(prism)
        notes.append(f"#{g.id} 避让")
    return prisms, notes


def _fillet_top_round(shape: Any, f: Feature, part: Part, r: float,
                      validate: bool) -> tuple[Any, str]:
    """``mode="top_round"``：基体顶边凸圆角（逐段刀，切）。

    几何全部取自 `depends_on[0]` 的基体：placement 平面 + `profile` 的段 +
    `length`（切线面 = 顶面 − R）。识别侧已用四道门选定段号，这里只负责把
    它们的**真实几何**扫成刀。
    """
    if not f.depends_on:
        raise OccBuildError(
            f"特征 #{f.id}（fillet，top_round）没有 depends_on —— 该模式的 "
            "placement/轮廓/切线面全取自基体，必须指到基体上")
    try:
        base = part.by_id(f.depends_on[0])
    except KeyError as e:
        raise OccBuildError(
            f"特征 #{f.id}（fillet，top_round）的 depends_on="
            f"{f.depends_on[0]} 不在特征树里") from e
    prof_c = base.params.get("profile")
    dir_c = base.params.get("dir")
    if prof_c is None or dir_c is None or not isinstance(prof_c.value, Profile2):
        raise OccBuildError(
            f"特征 #{f.id}（fillet，top_round）的基体 #{base.id} 没有 "
            "Profile2 的 profile+dir —— 该模式只支持轮廓环拉伸的基体")
    prof: Profile2 = prof_c.value
    dir_name = str(dir_c.value)
    b1v, b2v = library.profile_plane(dir_name)
    axis = b1v.cross(b2v)
    org = base.placement.value
    if not isinstance(org, Point3):
        raise OccBuildError(
            f"特征 #{f.id}（fillet，top_round）的基体 #{base.id} "
            f"placement 不是点（{type(org).__name__}）—— 轮廓坐标相对它")
    length = float(base.params["length"].value)
    mode = _opt(f, "mode", None)
    down = mode == "bottom_round"
    t_z0 = r if down else length - r      # 切线面相对 placement 平面的轴向距离
    if r > length:
        raise OccBuildError(
            f"特征 #{f.id}（fillet，{mode or 'top_round'}）R{r:g} > 基体高 {length:g}")
    idx = _opt(f, "segments", None)
    if not idx:
        raise OccBuildError(
            f"特征 #{f.id}（fillet，top_round）缺 `segments`（要倒圆的轮廓段下标）")
    segs = prof.segments
    ccw = prof.signed_area() > 0
    tools: list[Any] = []
    why: list[str] = []
    for k in idx:
        k = int(k)
        if not (0 <= k < len(segs)):
            raise OccBuildError(
                f"特征 #{f.id}（fillet，top_round）段号 {k} 越界"
                f"（轮廓 {len(segs)} 段）")
        tool, info = _top_round_tool(org, b1v, b2v, axis, segs[k], t_z0, r, ccw,
                                     down=down)
        tools.append(tool)
        why.append(f"#{k} {info}")
    cutter = tools[0]
    fused = 0
    for t in tools[1:]:                   # 合成一把刀再一次 Cut（逐次布尔更慢）
        op = BRepAlgoAPI_Fuse(cutter, t)
        if not op.IsDone():
            raise OccBuildError(
                f"特征 #{f.id}（fillet，top_round）逐段刀 Fuse 失败"
                f"（第 {fused + 1} 段之后）")
        cutter = op.Shape()
        fused += 1
    # 刀避让：抬升体自己轮廓内的材料不归基体顶边（见 `_mate_prisms` docstring）
    # 已发生过的切除（本刀之前建的 pocket/hole）要从避让棱柱里扣掉。
    prefix_cuts: list[int] = []
    try:
        order = library.build_order(part.features)
        ids = [x.id for x in order]
        pos = ids.index(f.id) if f.id in ids else len(ids)
        prefix_cuts = [int(x.id) for x in order[:pos]
                       if x.type.value in (FeatureType.POCKET.value,
                                           FeatureType.HOLE.value)]
    except Exception:                         # noqa: BLE001
        prefix_cuts = []
    if down:
        prisms, notes = _mate_prisms(f, part, base.id, org, axis, 0.0, t_z0,
                                     cut_ids=prefix_cuts)
    else:
        prisms, notes = _mate_prisms(f, part, base.id, org, axis, t_z0, t_z0 + r,
                                     cut_ids=prefix_cuts)
    for k, p in enumerate(prisms):
        op = BRepAlgoAPI_Cut(cutter, p)
        if not op.IsDone():
            raise OccBuildError(
                f"特征 #{f.id}（fillet，top_round）刀避让第 {k + 1} 个棱柱"
                f"（{notes[k]}）时布尔失败")
        cutter = op.Shape()
    avoid = f"，避让 {'、'.join(notes)}" if notes else ""
    out = _cut(shape, cutter, f, validate)
    edge = "底边" if down else "顶边"
    return out, (f"fillet R{r:g} {edge}（切线面 t={t_z0:g}，"
                 f"{len(tools)} 段：{'、'.join(why)}{avoid}）")


def _fillet_root(shape: Any, f: Feature, r: float,
                 validate: bool) -> tuple[Any, str]:
    """``mode="root"``：抬升区/凸台与基体顶面交角处的凹圆角（补料）。

    只在给出的角域内 ``MakeRevol`` 扫一圈剖面补上去 —— 位置全在 params/
    placement 里（placement 的 origin = 圆心 × 基体顶面、方向 = 轴向；
    ``theta_deg`` 自面内 b1 轴起算，与 `library.profile_plane` 同源）。
    """
    ax_c = f.placement
    ax = ax_c.value if ax_c is not None else None
    if not isinstance(ax, Axis3):
        raise OccBuildError(
            f"特征 #{f.id}（fillet，root）的 placement 不是轴线（"
            f"{type(ax).__name__}）—— 需要圆心×基体顶面 + 轴向")
    o, d = ax.origin, ax.direction.normalized()
    wall_r = float(_param(f, "wall_r"))
    if wall_r <= r:
        raise OccBuildError(
            f"特征 #{f.id}（fillet，root）壁半径 {wall_r:g} 不大于圆角半径 "
            f"{r:g}（刀会跨过轴心）")
    th = _param(f, "theta_deg")
    if not isinstance(th, (tuple, list)) or len(th) != 2:
        raise OccBuildError(
            f"特征 #{f.id}（fillet，root）`theta_deg` 必须是 (起, 止) 两元，"
            f"实得 {th!r}")
    t0, t1 = float(th[0]), float(th[1])
    span = t1 - t0
    if abs(span) <= 1e-9 or abs(span) >= 360.0:
        raise OccBuildError(
            f"特征 #{f.id}（fillet，root）角域 {span:g}° 不合法（要 0 < |角域| < 360）")
    b1v, b2v = basis_of(d)                # 与 library.profile_plane 同一约定
    rad = b1v * math.cos(math.radians(t0)) + b2v * math.sin(math.radians(t0))
    o_wall = o + rad * wall_r             # 壁上的 (a=0, b=0) 点
    # below=True：圆角补在基面**之下**（台体底与盘壁的内角，v0.6.83）
    below = bool(_opt(f, "below", False))
    eb = Vector3(-d.x, -d.y, -d.z) if below else d
    face = _fillet_section(o_wall, rad, eb, r, add=True)
    line = gp_Ax1(gp_Pnt(o.x, o.y, o.z), gp_Dir(d.x, d.y, d.z))
    tool = BRepPrimAPI_MakeRevol(face, line, math.radians(span)).Shape()
    clip = _opt(f, "clip", None)      # (x0,x1,y0,y1,z0,z1)：把回转刀裁进台体范围
    if clip is not None:
        box = BRepPrimAPI_MakeBox(gp_Pnt(float(clip[0]), float(clip[2]),
                                         float(clip[4])),
                                  gp_Pnt(float(clip[1]), float(clip[3]),
                                         float(clip[5]))).Shape()
        op = BRepAlgoAPI_Common(tool, box)
        op.Build()
        if not op.IsDone():
            raise OccBuildError(
                f"特征 #{f.id}（fillet，root）clip 裁刀布尔失败")
        tool = op.Shape()
    out = _add_material(shape, tool, f, validate)
    return out, (f"fillet R{r:g} 根部{'（基面下）' if below else ''}（壁 r{wall_r:g}，角域 "
                 f"{t0:.2f}°..{t1:.2f}°）")


def _end_round_tool(o: Point3, d: Vector3, u: Vector3, R: float, r: float,
                    t_end: float, near: bool) -> Any:
    """凸台端面圆角刀：绕轴回转的角隅区（端面 + 柱面 + 圆弧围成）。

    ``near=True``：端面在 t_end、材料在 +t 侧（凸台起点端）；``near=False``：
    材料在 −t 侧（凸台终点端）。刀只吃「端面角」那一圈材料。
    """
    s = 1.0 if near else -1.0

    def P(dt: float, dr: float) -> Any:
        return gp_Pnt(o.x + d.x * dt + u.x * dr,
                      o.y + d.y * dt + u.y * dr,
                      o.z + d.z * dt + u.z * dr)

    Pt = P(t_end + s * r, R)              # 柱面切点
    Pf = P(t_end, R - r)                  # 端面切点
    Pc = P(t_end, R)                      # 端面尖角
    Pmid = P(t_end + s * r * (1 - math.sqrt(0.5)), R - r + r * math.sqrt(0.5))
    w = BRepBuilderAPI_MakeWire()
    w.Add(BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(Pt, Pmid, Pf).Value()).Edge())
    w.Add(BRepBuilderAPI_MakeEdge(Pf, Pc).Edge())
    w.Add(BRepBuilderAPI_MakeEdge(Pc, Pt).Edge())
    face = BRepBuilderAPI_MakeFace(w.Wire()).Face()
    line = gp_Ax1(gp_Pnt(o.x, o.y, o.z), gp_Dir(d.x, d.y, d.z))
    return BRepPrimAPI_MakeRevol(face, line, 2.0 * math.pi).Shape()


def _fillet_end_round(shape: Any, f: Feature, part: Part, r: float,
                      validate: bool) -> tuple[Any, str]:
    """``mode="end_round"``：凸台端面的凸圆角（两端各一刀）。"""
    if not f.depends_on:
        raise OccBuildError(
            f"特征 #{f.id}（fillet，end_round）没有 depends_on —— "
            "端面圆角要挂在凸台上（取 axis/radius/height）")
    try:
        boss = part.by_id(f.depends_on[0])
    except KeyError as e:
        raise OccBuildError(
            f"特征 #{f.id}（fillet，end_round）的 depends_on="
            f"{f.depends_on[0]} 不在特征树里") from e
    rc = boss.params.get("radius")
    hc = boss.params.get("height")
    if rc is None or hc is None:
        raise OccBuildError(
            f"特征 #{f.id}（fillet，end_round）的凸台 #{boss.id} 没有 "
            "radius/height —— 该模式只支持圆柱凸台")
    R = float(rc.value)
    if R <= r:
        raise OccBuildError(
            f"特征 #{f.id}（fillet，end_round）圆角 R{r:g} 不小于凸台半径 {R:g}")
    o, d = _axis_of(boss)
    t0 = _axial_at(boss)
    t1 = t0 + float(hc.value)
    u = _perp(d)
    tools = [_end_round_tool(o, d, u, R, r, t0, near=True),
             _end_round_tool(o, d, u, R, r, t1, near=False)]
    cutter = tools[0]
    op = BRepAlgoAPI_Fuse(cutter, tools[1])
    if op.IsDone():
        cutter = op.Shape()
    out = _cut(shape, cutter, f, validate)
    return out, f"fillet R{r:g} 凸台端面（r{R:g}，两端）"


def _fillet_corner_ball(shape: Any, f: Feature, r: float,
                        validate: bool) -> tuple[Any, str]:
    """``mode="corner_ball"``：两条圆角在角部相交处的**球角**（滚球角）。

    参数 ``balls``：((cx,cy,cz), (x0,x1,y0,y1,z0,z1)) 列表 —— 球心 + 角隅小盒。
    刀 = 角隅小盒 − 球（盒子里球外的部分），切掉后角部就剩球面（滚球角）。
    """
    balls = _opt(f, "balls", None)
    if not balls:
        raise OccBuildError(
            f"特征 #{f.id}（fillet，corner_ball）缺 `balls`（球心 + 角隅盒）")
    tools: list[Any] = []
    for item in balls:
        (cx, cy, cz), (x0, x1, y0, y1, z0, z1) = item
        box = BRepPrimAPI_MakeBox(gp_Pnt(float(x0), float(y0), float(z0)),
                                  gp_Pnt(float(x1), float(y1), float(z1))).Shape()
        sph = BRepPrimAPI_MakeSphere(gp_Pnt(float(cx), float(cy), float(cz)),
                                     r).Shape()
        op = BRepAlgoAPI_Cut(box, sph)
        op.Build()
        if not op.IsDone():
            raise OccBuildError(
                f"特征 #{f.id}（fillet，corner_ball）角隅盒−球 布尔失败")
        tools.append(op.Shape())
    cutter = tools[0]
    for t in tools[1:]:
        op = BRepAlgoAPI_Fuse(cutter, t)
        if not op.IsDone():
            raise OccBuildError(
                f"特征 #{f.id}（fillet，corner_ball）角球刀 Fuse 失败")
        cutter = op.Shape()
    out = _cut(shape, cutter, f, validate)
    return out, f"fillet R{r:g} 角球 ×{len(tools)}"


def _build_fillet(shape: Any, f: Feature, part: Part,
                  validate: bool) -> tuple[Any, str]:
    """FILLET 三条腿：棱上点选棱（默认）/ 顶边凸圆角 / 根部凹圆角。

    后两条是"工具式"构造（扫剖面 → 布尔），因为 `BRepFilletAPI_MakeFillet`
    在本项目零件上 IsDone() 恒 False（见 `features/roundovers.py`）。
    """
    r = float(_param(f, "radius"))
    if r <= 0.0:
        raise OccBuildError(f"特征 #{f.id}（fillet）半径必须为正，实得 {r}")
    if shape is None:
        raise OccBuildError(f"特征 #{f.id}（fillet）没有基体可倒圆")
    mode = _opt(f, "mode", None)
    if mode in ("top_round", "bottom_round"):
        return _fillet_top_round(shape, f, part, r, validate)
    if mode == "root":
        return _fillet_root(shape, f, r, validate)
    if mode == "end_round":
        return _fillet_end_round(shape, f, part, r, validate)
    if mode == "corner_ball":
        return _fillet_corner_ball(shape, f, r, validate)
    if mode is not None:
        raise OccBuildError(
            f"特征 #{f.id}（fillet）mode={mode!r} 未知（只有 None/top_round/root/end_round）")
    edges = select_edges(shape, f)
    mk = BRepFilletAPI_MakeFillet(shape)
    for e in edges:
        mk.Add(r, e)
    mk.Build()
    if not mk.IsDone():
        raise OccBuildError(
            f"特征 #{f.id}（fillet）R{r:g} 建失败（{len(edges)} 条棱 —— "
            f"半径过大/相邻圆角干涉时核会拒绝）")
    out = mk.Shape()
    _check(out, f, validate)
    return out, f"fillet R{r:g} × {len(edges)} 棱"


def _build_chamfer(shape: Any, f: Feature, validate: bool) -> tuple[Any, str]:
    """CHAMFER：等距倒角（45°），棱由 `params["edges"]` 的棱上点定位。

    ⚠️ 契约缺口（见模块 docstring 第 4 条）：`angle_deg ≠ 45` 时 OCC 要用
    `AddDA(d1, d2, E, F)`，其中 F 是"距离 d1 量在哪个相邻面"的参考面 ——
    契约没给这个信息，两个选择会给出**不同**的几何。宁可拒绝也不替用户拍板。
    """
    dist = float(_param(f, "distance"))
    ang = float(_opt(f, "angle_deg", 45.0) or 45.0)
    if dist <= 0.0:
        raise OccBuildError(f"特征 #{f.id}（chamfer）倒角距离必须为正，实得 {dist}")
    if abs(ang - 45.0) > 1e-6:
        raise OccBuildError(
            f"特征 #{f.id}（chamfer）角度 {ang:g}° 暂不支持：契约未定义"
            f"「距离量在哪个相邻面上」（OCC 的 AddDA 必须指定参考面，"
            f"两个选择几何不同）。只支持 45° 等距倒角。"
        )
    if shape is None:
        raise OccBuildError(f"特征 #{f.id}（chamfer）没有基体可倒角")
    edges = select_edges(shape, f)
    mk = BRepFilletAPI_MakeChamfer(shape)
    for e in edges:
        mk.Add(dist, e)
    mk.Build()
    if not mk.IsDone():
        raise OccBuildError(
            f"特征 #{f.id}（chamfer）C{dist:g} 建失败（{len(edges)} 条棱）")
    out = mk.Shape()
    _check(out, f, validate)
    return out, f"chamfer C{dist:g} × {len(edges)} 棱"


def _build_pattern(shape: Any, f: Feature, part: Part, built: set[FeatureId],
                   validate: bool, allow_guess: bool = False) -> tuple[Any, str]:
    """PATTERN：目前只支持**圆形阵列**（把 child 的几何绕阵列轴复制后重发一遍）。

    为什么不用 OCC 的原生阵列：同 `sw_builder` 的取舍 —— 几何重发让每个副本
    都是**独立可核查**的一步（每步都过 BRepCheck），失败模式不再静默。
    ⚠️ 契约缺口：线性阵列只有 `pitch`、**没有方向**，无法确定往哪儿排 → 拒绝。
    """
    kind = str(_param(f, "kind"))
    count = int(_param(f, "count"))
    # 阵列中心 = 特征的 `placement`（与其它特征同一约定：位置只记一处）；
    # `center` 参数是可选的历史写法，给了才压过 placement。识别层挂的就是
    # placement（`pattern_features` 的 `center3`），早期版本只认 params 会
    # 误报"缺 center"，把一条本来完备的阵列挡在门外（flange_d80/法兰练习/PF60K）。
    center = _opt(f, "center", None)
    if center is None and f.placement is not None:
        center = f.placement.value
    child_id = _opt(f, "child", None)
    if kind != "circular":
        raise OccBuildError(
            f"特征 #{f.id}（pattern）kind={kind!r} 暂不支持"
            f"（线性阵列契约缺方向参数 —— 只有 pitch 无法确定往哪儿排）")
    if count < 2:
        raise OccBuildError(f"特征 #{f.id}（pattern）count={count} < 2 不构成阵列")
    if not isinstance(center, Point3):
        raise OccBuildError(f"特征 #{f.id}（pattern）缺 `center`（圆形阵列的分布圆圆心）")
    if child_id is None:
        raise OccBuildError(f"特征 #{f.id}（pattern）缺 `child`（被阵列的特征 id）")
    try:
        child = part.by_id(FeatureId(int(child_id)))
    except KeyError as e:
        raise OccBuildError(f"特征 #{f.id}（pattern）的 child={child_id!r} 不在特征树里") from e
    if child.id not in built:
        # 依赖没写在 depends_on 里就会走到这 —— 不报的话 child 会被建两次
        # （阵列一次 + 它自己一次），孔数凭空多一个，妥妥的静默错几何。
        raise OccBuildError(
            f"特征 #{f.id}（pattern）的 child=#{child.id} 尚未建出："
            f"`depends_on` 里必须列它（否则容器顺序会让 child 被建两次）")
    if child.type.value in (FeatureType.FILLET.value, FeatureType.CHAMFER.value):
        raise OccBuildError(
            f"特征 #{f.id}（pattern）的 child=#{child.id} 是 {child.type.value}："
            f"圆角/倒角不是「轴向工具体」，无法按几何重发阵列")
    co, cd = _axis_of(child)
    bc = _opt(f, "bc_radius", None)
    if bc is not None:
        r_now = ((co - center).cross(cd.normalized())).norm
        if abs(float(bc) - r_now) > 1e-3:
            raise OccBuildError(
                f"特征 #{f.id}（pattern）的 bc_radius={float(bc):g} 与"
                f"child 实际所在半径 {r_now:g} 不符 —— 阵列只会绕 center 复制"
                f"child 的现位置，两者不一致时发出来的分布圆是错的")
    # 阵列实例位置**已被其它特征占掉**的就不重发（判据与 `sw_builder.pattern_plan` 同）：
    # 识别器会同时产出"逐个孔各是一个特征"与"这些孔构成阵列"，位置逐个重合。
    # OCC 侧重复发射几何上无害（同处再切一刀/再并一块，结果不变），跳过是为了
    # 少做一次布尔、也避免共面布尔留下可疑面 —— 但**记账**必须做：跳过意味着
    # 那个实例是靠别的 IR 特征建的，验收核"特征数一致"时要认这笔账。
    # ⚠️ 实例位置**从 child 自身锚起**（+i·step），`start_deg` 不参与定位 ——
    # 它是图纸系相位读数，经视图镜像后与模型系角不直接可比；曾把绝对角当相对角
    # （`start + i·step` 旋转 child 的实际点），PF60K 实测幽灵位飞到无材料处。
    # 完整理由与实测见 `sw_builder.pattern_plan` 的 docstring（两处必须同口径）。
    sibs = [g for g in part.features
            if g.id != f.id and g.id != child.id
            and g.type.value == child.type.value]
    r_child = _opt(child, "radius", None)
    out: list[str] = []
    skipped: list[str] = []
    for i in range(1, count):                     # 第 0 个 = child 自身
        deg = i * 360.0 / count
        p = _rotate_about(co, center, cd, deg)
        hit = _twin_at(sibs, p, r_child)
        if hit is not None:
            skipped.append(str(hit.id))
            continue
        ghost = _clone_at(child, p, cd)
        # built 原样透传：ghost 是**已建好的子树**的副本，它眼里的"已建"应与原件
        # 一致；把 child.id 抠掉只会让嵌套阵列（child 本身又是阵列）误报"尚未建出"
        shape, info = _dispatch(shape, ghost, part, built, validate, allow_guess)
        out.append(f"{deg:g}°")
    tail = f"（副本 {', '.join(out)}）" if out else "（无需新建几何）"
    if skipped:
        tail += f"；{len(skipped)} 处实例已由 IR #{'、#'.join(skipped)} 建出，不重复发射"
    return shape, f"circular pattern × {count}{tail}"


def _twin_at(sibs: list[Feature], p: Point3, r_ref: Any) -> Feature | None:
    """在 `sibs` 里找"轴心落在 p（容差 `_PATTERN_TOL`）"的特征（没有则 None）。

    半径也差不多一致才算同一个孔：两个不同直径的同心孔不该互相顶掉。
    """
    for g in sibs:
        o, _d = _axis_of(g)
        if abs(o.x - p.x) > _PATTERN_TOL or abs(o.y - p.y) > _PATTERN_TOL \
                or abs(o.z - p.z) > _PATTERN_TOL:
            continue
        r_g = _opt(g, "radius", None)
        if r_ref is not None and r_g is not None and abs(float(r_ref) - float(r_g)) > 0.05:
            continue
        return g
    return None


def _clone_at(f: Feature, origin: Point3, direction: Vector3) -> Feature:
    """复制一个特征，把它的轴平移到 origin（阵列重发用）。"""
    return Feature(
        id=f.id, type=f.type, params=dict(f.params), placement=f.placement,
        axis=Claim(Axis3(origin, direction), "pattern:rotate", Tier.GUESS),
        depends_on=list(f.depends_on), evidence=list(f.evidence),
        source_view=f.source_view,
    )


def _rotate_about(p: Point3, axis_pt: Point3, axis_dir: Vector3, deg: float) -> Point3:
    """绕 (axis_pt, axis_dir) 把点 p 旋转 deg 度（Rodrigues）。"""
    k = axis_dir.normalized()
    v = p - axis_pt
    th = library.radians(deg)
    c, s = math.cos(th), math.sin(th)
    return axis_pt + v * c + k.cross(v) * s + k * (k.dot(v) * (1.0 - c))


#: 特征类型 → 建模函数。签名分两种：pattern 要多几个上下文参数。
_BUILDERS: dict[FeatureType, Callable[..., tuple[Any, str]]] = {
    FeatureType.BASE: _build_base,
    FeatureType.REVOLVE: _build_revolve,
    FeatureType.BOSS: _build_boss,
    FeatureType.HOLE: _build_hole,
    FeatureType.POCKET: _build_pocket,
    FeatureType.SLOT: _build_slot,
    FeatureType.FILLET: _build_fillet,
    FeatureType.CHAMFER: _build_chamfer,
}


def _dispatch(shape: Any, f: Feature, part: Part, built: set[FeatureId],
              validate: bool, allow_guess: bool = False) -> tuple[Any, str]:
    """按类型发一个特征；类型未定/缺参数/无实现一律点名报错。

    ``allow_guess`` 是**调用方的决定**，不是发射器的：发射器只负责把
    "这个类型是猜的"如实报出来，该不该照样建由上游（``pipeline.rebuild``
    的 ``force``）说了算。默认 False —— 歧义未消解就发射，等于替用户拍板。
    """
    if f.is_hypothesis:
        if not allow_guess:
            raise OccBuildError(
                f"特征 #{f.id} 的类型仍未定（{f.type.value}，备选 "
                f"{[a.value for a in f.type.alternatives]}）：歧义未消解就发射，等于替用户拍板"
            )
        print(f"  [GUESS] #{f.id} 类型 {f.type.value} 是**猜的**"
              f"（备选 {[a.value for a in f.type.alternatives]}）—— "
              "调用方给了 allow_guess，照主值建")
    t = FeatureType(f.type.value)
    missing = library.missing_params(f)
    if missing:
        raise OccBuildError(f"特征 #{f.id}（{t.value}）缺必需参数 {missing}（不默认 0）")
    if t is FeatureType.PATTERN:
        return _build_pattern(shape, f, part, built, validate, allow_guess)
    if t is FeatureType.FILLET:
        # 工具式圆角要顺着 depends_on 取基体的轮廓/placement（参数里只有
        # 段号与半径 —— 真实几何是基体的，抄一份进参数反而会有两个真相）
        return _build_fillet(shape, f, part, validate)
    fn = _BUILDERS.get(t)
    if fn is None:
        raise OccBuildError(f"特征 #{f.id} 的类型 {t.value} 尚无 OCC 发射实现")
    return fn(shape, f, validate)


# ---------------------------------------------------------------------------
# 建模主流程
# ---------------------------------------------------------------------------

def _trace_on() -> bool:
    """``EMIT_TRACE=1`` 打开逐特征体积追踪（调试用，不影响建模结果）。"""
    return os.environ.get("EMIT_TRACE", "").strip().lower() in ("1", "true", "yes")


def build_shape(part: Part, *, validate: bool = True,
                allow_guess: bool = False) -> Any:
    """把特征树建成一个 OCC 实体（`TopoDS_Shape`）。

    顺序由 `features/library.build_order` 定（先基体 → 凸台 → 切除 → 圆角/倒角；
    显式 `depends_on` 优先于层号），**不按 features 列表的书写顺序建** ——
    布尔序错在 SW 会静默失败，在 OCC 会造出错误的形状。

    `validate=True` 时每条特征建完做一次 `BRepCheck_Analyzer`，不通过即抛
    `OccBuildError` 并指名特征 id（不做"先建完再统一检查"—— 那样报不出是谁坏的）。

    `allow_guess` 见 `_dispatch`：默认拒绝发射任何**类型未定**的特征（那是在
    替用户拍板）；置 True 时按主值建并在 stdout 打 `[GUESS]` 记账 ——
    它的用途只有一个：拿"歧义未消解"的树去和旧管线基线做**可比性**测量。
    """
    features = list(part.features)
    try:
        order = library.build_order(features)
    except ValueError as e:                          # 依赖成环
        raise OccBuildError(f"特征树拓扑排序失败: {e}") from e
    if not order:
        raise OccBuildError("特征树是空的，没有可建的特征")
    kinds = {FeatureType(f.type.value) for f in order
             if f.type.is_settled or allow_guess}
    if not kinds & {FeatureType.BASE, FeatureType.REVOLVE}:
        raise OccBuildError(
            "特征树里没有基体（BASE/REVOLVE）：没有第一块材料，后续凸台/切除都无处安放")
    bad = [(f, library.missing_params(f)) for f in order if library.missing_params(f)]
    if bad:
        raise OccBuildError(
            "以下特征缺必需参数，拒绝建模（宁可拒绝，也不静默建出个错的）："
            + "; ".join(f"#{f.id} 缺{m}" for f, m in bad))

    print(f"[emit] 建模顺序: {[f'#{f.id}:{f.type.value}' for f in order]}")
    shape: Any = None
    built: set[FeatureId] = set()
    for f in order:
        try:
            shape, info = _dispatch(shape, f, part, built, validate, allow_guess)
        except OccBuildError:
            raise
        except Exception as e:                       # OCC 异常也要带上特征 id
            raise OccBuildError(f"特征 #{f.id}（{f.type.value}）建模抛异常: {e}") from e
        built.add(f.id)
        print(f"  [OK] #{f.id:<3} {f.type.value:8} {info}")
        # 体积追踪（EMIT_TRACE=1）：逐特征打印累计体积，定位"哪条特征加了/删了
        # 多少材料"——排查假料/缺料时不用逐特征重建
        if _trace_on():
            try:
                print(f"       [trace] 体积 {volume_of(shape):.2f}")
            except Exception:
                pass
    if shape is None:
        raise OccBuildError("建模结束但没有任何实体")
    # 孔口复检：修补"孔口搭在后切邻腔上"留下的楔形（切割顺序使第一遍看不到
    # 那个空腔）。放在全部特征之后、清洁之前——此处空腔才是最终状态。
    if os.environ.get("REBUILD_NO_HOLE_REOPEN", "").strip().lower() not in ("1", "true", "yes"):
        shape, _reopened = _reopen_hole_mouths(shape, order, validate)
        if _reopened:
            print(f"  [孔口] 复检补切 {_reopened} 处孔口楔形"
                  f"（后切邻腔在第一遍不可见；REBUILD_NO_HOLE_REOPEN=1 可关）")
    if os.environ.get("REBUILD_NO_PRUNE", "").strip().lower() not in ("1", "true", "yes"):
        shape, pruned = _prune_dangling_faces(shape)
        if pruned:
            where = []
            for f in pruned[:12]:
                box = Bnd_Box()
                brepbndlib.AddOptimal(f, box, False, False)
                x0, y0, z0, x1, y1, z1 = box.Get()
                where.append(f"({(x0 + x1) / 2:.1f},{(y0 + y1) / 2:.1f},"
                             f"{(z0 + z1) / 2:.1f})")
            tail = " 等" if len(pruned) > 12 else ""
            print(f"  [清洁] 剔除 {len(pruned)} 张寄生悬空面"
                  f"（两侧皆 OUT 的平面膜，布尔残留；实体材料未变）："
                  f"面心 {' '.join(where)}{tail}")
    return shape


def measure_shape(shape: Any) -> tuple[float, tuple[float, float, float] | None, int]:
    """(体积 mm³, 逐轴 bbox (dx,dy,dz) 或 None, 实体数)。

    bbox 取**各 SOLID 包围盒的并集**（同 `verify/step_probe.py`）：悬挂面片
    不属于任何 solid，自然被排除。
    """
    box = _bbox_of(shape)
    ext = None if box is None else (box[1][0] - box[0][0], box[1][1] - box[0][1],
                                    box[1][2] - box[0][2])
    return volume_of(shape), ext, len(_solids_of(shape))


def write_step(shape: Any, path: Path) -> Path:
    """把一个 OCC shape 写成 STEP（`STEPControl_AsIs`，单位随内核 = mm）。"""
    p = Path(path)
    if p.parent and str(p.parent) not in ("", "."):
        p.parent.mkdir(parents=True, exist_ok=True)
    w = STEPControl_Writer()
    # 写 STEP 时内核会往 stdout 直接打统计块（C++ 侧），而 Python 的 stdout 是
    # 带缓冲的 —— 不先 flush 的话重定向到文件时这批统计会跑到我们自己的打印**前面**。
    sys.stdout.flush()
    if w.Transfer(shape, STEPControl_AsIs) != 1:
        raise OccBuildError(f"STEP Transfer 失败: {p}")
    if w.Write(str(p)) != 1:
        raise OccBuildError(f"STEP 写出失败: {p}")
    sys.stdout.flush()
    return p


def build_step(part: Part, path: Path, *, validate: bool = True,
               allow_guess: bool = False) -> Path:
    """特征树 → STEP 文件。返回**实际写入**的路径（本函数不改名、不加时间戳 ——

    SW 侧之所以要时间戳后缀，是因为 SW 进程会锁住文件导致保存失败；STEP 是
    普通文件写，调用方想覆盖就覆盖。**文件名由调用方负责唯一**。
    """
    return build_step_with_extents(part, path, validate=validate,
                                   allow_guess=allow_guess)[0]


def build_step_with_extents(part: Part, path: Path, *, validate: bool = True,
                            allow_guess: bool = False
                            ) -> tuple[Path, tuple[float, float, float] | None]:
    """同 `build_step`，另外量一次**建出来的形状**的三向尺寸。

    尺寸取自内存里的 shape（不必读回 STEP），供 `pipeline` 的发射后自检
    （P1-C：模型 bbox vs 图纸跨度）用。量不了（没有实体）时尺寸为 None。
    """
    shape = build_shape(part, validate=validate, allow_guess=allow_guess)
    ext = extents_of(shape)
    return write_step(shape, Path(path)), ext


def read_step_volume(path: Path) -> tuple[float, int]:
    """读回 STEP 量 (体积, 实体数) —— 导出后的独立复核用（demo 里跑）。"""
    r = STEPControl_Reader()
    if r.ReadFile(str(path)) != 1:
        raise OccBuildError(f"STEP 读取失败: {path}")
    r.TransferRoots()
    shape = r.OneShape()
    if shape.IsNull():
        raise OccBuildError(f"STEP 内容为空: {path}")
    return volume_of(shape), len(_solids_of(shape))


# ---------------------------------------------------------------------------
# 自证 demo
# ---------------------------------------------------------------------------

def _claim(v: Any) -> Claim[Any]:
    """手工构造用的 Claim（**没有图纸依据**，故只能是 guess —— 它就该被报出来）。"""
    return Claim(v, "demo:handmade", Tier.GUESS)


@dataclass(frozen=True)
class _Scenario:
    """一个自证场景：解析真值 + 期望（正例核对体积，负例核对报错）。"""

    name: str
    make: Callable[[], Part]
    volume: float = 0.0
    extents: tuple[float, float, float] = (0.0, 0.0, 0.0)
    #: 非空 = **负例**：期待建模抛 OccBuildError 且消息里含这段文字
    expect_error: str = ""
    note: str = ""


def _demo_plate_hole() -> Part:
    """100×60×20 板 + Ø10 通孔。

    解析体积 = 100·60·20 − π·5²·20 = 120000 − 1570.796327 = 118429.203673 mm³
    """
    p = Part()
    p.add(Feature(
        id=FeatureId(0), type=_claim(FeatureType.BASE),
        params={"dir": _claim("z"), "length": _claim(20.0),
                "profile": _claim([(0.0, 0.0), (100.0, 0.0), (100.0, 60.0), (0.0, 60.0)])},
        axis=_claim(Axis3(Point3(0.0, 0.0, 0.0), _DIRS["z"])),
    ))
    p.add(Feature(
        id=FeatureId(1), type=_claim(FeatureType.HOLE),
        params={"radius": _claim(5.0), "through": _claim(True), "axial_at": _claim(0.0)},
        axis=_claim(Axis3(Point3(50.0, 30.0, 0.0), _DIRS["z"])),
        depends_on=[FeatureId(0)],
    ))
    return p


def _demo_shaft() -> Part:
    """三段阶梯轴（Ø20/Ø12/Ø8 各长 20）+ Ø6 轴向通孔。

    解析体积 = π(10²+6²+4²)·20 − π·3²·60 = 3040π − 540π = 2500π = 7853.981634 mm³
    """
    p = Part()
    p.add(Feature(
        id=FeatureId(0), type=_claim(FeatureType.REVOLVE),
        params={"angle_deg": _claim(360.0), "dir": _claim("z"),
                "radius_profile": _claim([(0.0, 10.0), (20.0, 10.0), (20.0, 6.0),
                                          (40.0, 6.0), (40.0, 4.0), (60.0, 4.0)])},
        axis=_claim(Axis3(Point3(0.0, 0.0, 0.0), _DIRS["z"])),
    ))
    p.add(Feature(
        id=FeatureId(1), type=_claim(FeatureType.HOLE),
        params={"radius": _claim(3.0), "through": _claim(True), "axial_at": _claim(0.0)},
        axis=_claim(Axis3(Point3(0.0, 0.0, 0.0), _DIRS["z"])),
        depends_on=[FeatureId(0)],
    ))
    return p


def _demo_plate_boss() -> Part:
    """40×40×10 板 + Ø16×10 凸台 + 板四竖棱 R3 圆角 + 凸台顶圆 C2 倒角。

    解析体积 = 16000 + π·8²·10 − 4·(3² − π·3²/4)·10 − [π·8²·2 − (π·2/3)(8²+8·6+6²)]
            = 16000 + 2010.619298 − 77.256660 − 92.153386 = 17841.209252 mm³
    （倒角那一项用 Pappus 独立验过：(r,z) 半平面里被削掉的三角形
      (8,18)-(8,20)-(6,20)，面积 2、形心半径 22/3 ⇒ 2π·2·(22/3) = 88π/3 = 92.153386）

    **edges 是本场景的重点**：凸台顶面那条棱是**一条 360° 的整圆**（不是两段半圆），
    所以一个棱中点就够 —— 取角 90° 的 (20,28,20)（避开它的两个端点）。
    若图省事给 seam 顶点 (28,20,20)：它同时落在"顶圆"与"柱面 seam 直线"上，
    距离并列 → 按"并列即歧义"被拒（见负例场景 reject_corner）。
    """
    p = Part()
    p.add(Feature(
        id=FeatureId(0), type=_claim(FeatureType.BASE),
        params={"dir": _claim("z"), "length": _claim(10.0),
                "profile": _claim([(0.0, 0.0), (40.0, 0.0), (40.0, 40.0), (0.0, 40.0)])},
        axis=_claim(Axis3(Point3(0.0, 0.0, 0.0), _DIRS["z"])),
    ))
    p.add(Feature(
        id=FeatureId(1), type=_claim(FeatureType.BOSS),
        params={"radius": _claim(8.0), "height": _claim(10.0), "axial_at": _claim(10.0)},
        axis=_claim(Axis3(Point3(20.0, 20.0, 0.0), _DIRS["z"])),
        depends_on=[FeatureId(0)],
    ))
    p.add(Feature(
        id=FeatureId(2), type=_claim(FeatureType.CHAMFER),
        params={"distance": _claim(2.0), "angle_deg": _claim(45.0),
                "edges": _claim("20,28,20")},
        depends_on=[FeatureId(1)],
    ))
    p.add(Feature(
        id=FeatureId(3), type=_claim(FeatureType.FILLET),
        params={"radius": _claim(3.0),
                "edges": _claim(["0,0,5", "40,0,5", "40,40,5", "0,40,5"])},
        depends_on=[FeatureId(0)],
    ))
    return p


def _demo_plate_pocket_slot() -> Part:
    """100×60×20 板 + 盲孔 + 腔 + 槽（三个切除特征互不重叠）。

    解析体积 = 120000 − π·5²·6 − 30·20·5 − 8·20·4
            = 120000 − 471.238898 − 3000 − 640 = 115888.761102 mm³

    这一场是给 HOLE(through=False) / POCKET / SLOT 三条 builder 用的：
    `axial_at` 的三套语义（孔口 / 腔底 / 槽底）只有真建出来量体积才验得了。
    腔与槽的轮廓都**不碰板的侧面**（共面切除是几何核的老坑）。
    """
    p = Part()
    p.add(Feature(
        id=FeatureId(0), type=_claim(FeatureType.BASE),
        params={"dir": _claim("z"), "length": _claim(20.0),
                "profile": _claim([(0.0, 0.0), (100.0, 0.0), (100.0, 60.0), (0.0, 60.0)])},
        axis=_claim(Axis3(Point3(0.0, 0.0, 0.0), _DIRS["z"])),
    ))
    p.add(Feature(                                  # 盲孔：口在 z=20，自上而下钻 6
        # 轴向 = 钻入方向，所以轴指向 −z、axial_at=0（= 轴原点处 = 顶面）。
        # 写成 dir=+z 而 axial_at=20 的话孔会朝 z=26 钻进空气里 —— 那是调用方
        # 把"孔口"错当成"孔底"了，本模块按约定忠实发射（不替调用方纠正方向）。
        id=FeatureId(1), type=_claim(FeatureType.HOLE),
        params={"radius": _claim(5.0), "through": _claim(False), "depth": _claim(6.0),
                "axial_at": _claim(0.0)},
        axis=_claim(Axis3(Point3(15.0, 15.0, 20.0), Vector3(0.0, 0.0, -1.0))),
        depends_on=[FeatureId(0)],
    ))
    p.add(Feature(                                  # 腔：底 z=15、往上 5
        id=FeatureId(2), type=_claim(FeatureType.POCKET),
        params={"profile": _claim([(-15.0, -10.0), (15.0, -10.0), (15.0, 10.0), (-15.0, 10.0)]),
                "depth": _claim(5.0), "axial_at": _claim(15.0)},
        axis=_claim(Axis3(Point3(50.0, 45.0, 0.0), _DIRS["z"])),
        depends_on=[FeatureId(0)],
    ))
    p.add(Feature(                                  # 槽：底 z=16、往上 4，20×8
        id=FeatureId(3), type=_claim(FeatureType.SLOT),
        params={"width": _claim(8.0), "length": _claim(20.0), "depth": _claim(4.0),
                "axial_at": _claim(16.0)},
        axis=_claim(Axis3(Point3(15.0, 45.0, 0.0), _DIRS["z"])),
        depends_on=[FeatureId(0)],
    ))
    return p


def _demo_flange_bolt_circle() -> Part:
    """Ø100×10 圆盘 + Ø20 中心通孔 + Ø8 螺栓孔 ×6（分布圆 Ø70）。

    解析体积 = π·50²·10 − π·10²·10 − 6·π·4²·10
            = 25000π − 1000π − 960π = 23040π = 72382.294739 mm³

    这一场是给 REVOLVE + PATTERN 用的：阵列靠"几何重发 child"实现，
    child 的位置已经在 Ø70 分布圆上，阵列绕 `center` 旋转复制。
    """
    p = Part()
    p.add(Feature(
        id=FeatureId(0), type=_claim(FeatureType.REVOLVE),
        params={"angle_deg": _claim(360.0), "dir": _claim("z"),
                "radius_profile": _claim([(0.0, 50.0), (10.0, 50.0)])},
        axis=_claim(Axis3(Point3(0.0, 0.0, 0.0), _DIRS["z"])),
    ))
    p.add(Feature(
        id=FeatureId(1), type=_claim(FeatureType.HOLE),
        params={"radius": _claim(10.0), "through": _claim(True), "axial_at": _claim(0.0)},
        axis=_claim(Axis3(Point3(0.0, 0.0, 0.0), _DIRS["z"])),
        depends_on=[FeatureId(0)],
    ))
    p.add(Feature(                                  # 第 1 个螺栓孔（阵列的 child）
        id=FeatureId(2), type=_claim(FeatureType.HOLE),
        params={"radius": _claim(4.0), "through": _claim(True), "axial_at": _claim(0.0)},
        axis=_claim(Axis3(Point3(35.0, 0.0, 0.0), _DIRS["z"])),
        depends_on=[FeatureId(0)],
    ))
    p.add(Feature(
        id=FeatureId(3), type=_claim(FeatureType.PATTERN),
        params={"kind": _claim("circular"), "count": _claim(6),
                "bc_radius": _claim(35.0), "center": _claim(Point3(0.0, 0.0, 0.0)),
                "child": _claim(2), "start_deg": _claim(0.0)},
        depends_on=[FeatureId(2)],
    ))
    return p


def _demo_reject_corner() -> Part:
    """**负例**：把倒角的棱点给成 seam 上的角点 (28,20,20) —— 必须被拒。

    这一场不核对体积，核对的是"**绝不静默挑一条**"这条硬规则真的在生效：
    该点同时落在"顶圆"与"柱面 seam 直线"上（距离并列，实测都是 0.000000），
    按启发式随便挑一条就会得到"只在 seam 附近倒一小段"的几何
    —— 与"整圈都倒"差着一整圈的材料，而没有任何报错。
    """
    p = _demo_plate_boss()
    p.by_id(FeatureId(2)).params["edges"] = _claim("28,20,20")
    return p


#: 场景表。`volume` / `extents` 是**解析真值**（公式写在各自 docstring 里）。
_SCENARIOS: dict[str, _Scenario] = {
    "plate_hole": _Scenario(
        "plate_hole", _demo_plate_hole,
        volume=100.0 * 60.0 * 20.0 - math.pi * 25.0 * 20.0,
        extents=(20.0, 60.0, 100.0),
        note="100×60×20 板 + Ø10 通孔"),
    "shaft": _Scenario(
        "shaft", _demo_shaft,
        volume=math.pi * (10.0 ** 2 + 6.0 ** 2 + 4.0 ** 2) * 20.0 - math.pi * 9.0 * 60.0,
        extents=(20.0, 20.0, 60.0),
        note="三段阶梯轴（REVOLVE）+ Ø6 通孔"),
    "plate_boss": _Scenario(
        "plate_boss", _demo_plate_boss,
        volume=(40.0 * 40.0 * 10.0 + math.pi * 64.0 * 10.0
                - 4.0 * (9.0 - math.pi * 9.0 / 4.0) * 10.0
                - (math.pi * 64.0 * 2.0 - math.pi * 2.0 / 3.0 * (64.0 + 48.0 + 36.0))),
        extents=(20.0, 40.0, 40.0),
        note="板 + 凸台 + R3 圆角×4 + C2 倒角（edges 定位实测）"),
    "plate_pocket_slot": _Scenario(
        "plate_pocket_slot", _demo_plate_pocket_slot,
        volume=120000.0 - math.pi * 25.0 * 6.0 - 30.0 * 20.0 * 5.0 - 8.0 * 20.0 * 4.0,
        extents=(20.0, 60.0, 100.0),
        note="板 + 盲孔 + 腔 + 槽（axial_at 三套语义）"),
    "flange_bolt_circle": _Scenario(
        "flange_bolt_circle", _demo_flange_bolt_circle,
        volume=math.pi * 2500.0 * 10.0 - math.pi * 100.0 * 10.0 - 6.0 * math.pi * 16.0 * 10.0,
        extents=(10.0, 100.0, 100.0),
        note="Ø100 圆盘（REVOLVE）+ Ø20 中心孔 + Ø8 螺栓孔 ×6（PATTERN）"),
    "reject_corner": _Scenario(
        "reject_corner", _demo_reject_corner,
        expect_error="选棱有歧义",
        note="负例：棱点给成 seam 角点，必须报歧义而不是挑一条"),
}


def _timestamped(dir_: Path, name: str) -> Path:
    """时间戳文件名，同一秒内连跑两次也不撞（STEP 是普通文件写，不怕覆盖，
    这里只是让每次 demo 的产物都能留痕对比）。"""
    dir_.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    cand = dir_ / f"_occ_{name}_{ts}.step"
    n = 1
    while cand.exists():
        cand = dir_ / f"_occ_{name}_{ts}_{n}.step"
        n += 1
    return cand


def _run_scenario(sc: _Scenario, out_dir: Path, tol_rel: float,
                  with_step: bool) -> bool:
    """跑一个场景并按解析真值判定。返回是否通过。"""
    print("\n" + "=" * 78)
    print(f"[demo] {sc.name}  — {sc.note}")
    if sc.expect_error:
        print(f"[demo] 负例：期待报错含 {sc.expect_error!r}")
    else:
        print(f"[demo] 解析体积 = {sc.volume:.6f} mm³   解析外形 = {sc.extents}")
    print("=" * 78)

    part = sc.make()
    if sc.expect_error:
        try:
            build_shape(part)
        except OccBuildError as e:
            ok = sc.expect_error in str(e)
            print(f"[demo] 上报错: {e}")
            print(f"[demo] 拒绝生效 {'PASS' if ok else 'FAIL'}"
                  f"（消息里{'含' if ok else '不含'} {sc.expect_error!r}）")
            return ok
        print("[demo] FAIL —— 该被拒绝的输入竟然建出来了（静默挑了一条棱？）")
        return False

    shape = build_shape(part)
    vol, ext, n_solids = measure_shape(shape)
    dev = (vol - sc.volume) / sc.volume if sc.volume else 0.0
    ok = abs(dev) <= tol_rel
    print(f"[demo] OCC 实测体积 = {vol:.6f} mm³  相对误差 {dev:+.3e}"
          f"  {'PASS' if ok else 'FAIL'}")
    if ext is not None:
        same = all(abs(a - b) < 1e-6
                   for a, b in zip(sorted(ext), sorted(sc.extents)))
        print(f"[demo] 逐轴 bbox = (dx={ext[0]:.6f}, dy={ext[1]:.6f}, dz={ext[2]:.6f})"
              f"（解析三向 {tuple(sorted(sc.extents))}）  {'PASS' if same else 'FAIL'}")
        ok &= same
    else:
        print("[demo] 逐轴 bbox = None  FAIL")
        ok = False
    print(f"[demo] 实体数 = {n_solids}  {'PASS' if n_solids == 1 else 'FAIL'}")
    ok &= (n_solids == 1)

    if with_step:
        step = write_step(shape, _timestamped(out_dir, sc.name))
        rvol, rn = read_step_volume(step)
        rdev = (rvol - sc.volume) / sc.volume
        rok = abs(rdev) <= tol_rel and rn == 1
        print(f"[demo] STEP 读回 {step.name}: 体积 {rvol:.6f} mm³（{rn} 实体）"
              f"  相对误差 {rdev:+.3e}  {'PASS' if rok else 'FAIL'}")
        ok &= rok
    return ok


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or "--help" in argv or "-h" in argv:
        print(__doc__)
        print("用法:")
        print("  python -m src.rebuild.emit.occ_builder --demo"
              " [--scenario plate_hole|shaft|plate_boss|plate_pocket_slot|"
              "flange_bolt_circle|reject_corner|all]"
              " [--out DIR] [--tol 1e-9] [--no-step]")
        print("  （--scenario 可单独给，等价于 --demo --scenario …）")
        return 0 if argv else 2

    out_dir = Path("CAD/temp_output")
    tol_rel = _VOL_TOL
    with_step = "--no-step" not in argv
    scen = "all"
    for flag, need in (("--out", "目录"), ("--tol", "相对误差"), ("--scenario", "场景名")):
        # 少给值就报用法，别让它掉进 IndexError 的栈里（CLI 的错也得说人话）
        if flag in argv and argv.index(flag) + 1 >= len(argv):
            print(f"{flag} 后面要跟{need}")
            return 2
    if "--out" in argv:
        out_dir = Path(argv[argv.index("--out") + 1])
    if "--tol" in argv:
        tol_rel = float(argv[argv.index("--tol") + 1])
    if "--scenario" in argv:
        scen = argv[argv.index("--scenario") + 1]

    if "--demo" not in argv and "--scenario" not in argv:
        print("只支持 --demo（发射器的输入是特征树，命令行没有别的入口）")
        return 2

    names = list(_SCENARIOS) if scen == "all" else [scen]
    for n in names:
        if n not in _SCENARIOS:
            print(f"[demo] 未知场景 {n!r}（可选 {list(_SCENARIOS)}）")
            return 2
    if not occ_available():
        print("[demo] OCC 不可用 —— 请用 cad-occt 环境跑（本 demo 要真建几何）")
        return 3

    overall = True
    for n in names:
        overall &= _run_scenario(_SCENARIOS[n], out_dir, tol_rel, with_step)

    print("\n" + "=" * 78)
    print("[demo] 总结:", "全部通过" if overall else "有失败项（见上）")
    print("=" * 78)
    return 0 if overall else 1


if __name__ == "__main__":
    raise SystemExit(main())

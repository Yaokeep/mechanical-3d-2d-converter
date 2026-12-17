#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""细节面差异 —— 两个 STEP 的面类型直方图 + 圆角/倒角面明细。

## 为什么要有它

体积 + bbox 全绿不代表形状对。实测 bracket 三视图：基准 81 个面（Plane 29 /
Cylinder 31 / **Torus 10** / BSpline 9 / **Sphere 2**），重建 92 个面（Plane 39 /
Cylinder 52 / **Torus 1** / Sphere 0）—— 体积只差 0.005%、bbox 逐轴相等，
但 9 个环面 + 2 个球面（圆角与角部过渡）没了。验收表量的是体积/bbox，
看不见这种"细节丢失"；这个仪器把它变成数字。

面类型与特征的对应（经验口径）：

- **Torus**   → 圆边上的圆角（如 Ø45 凸台顶缘 R3）；或凹圆角
- **Sphere**  → 两圆角相交处的球面过渡（ball corner）
- **Cone**    → 倒角（45° 斜切）/ 锥孔
- **BSpline** → 圆角与其它面的过渡混合面（OCC/ SW 都可能出）
- Plane / Cylinder 数量差更多来自布尔切分与离散精度（如 16 边棱柱近似真弧），
  单独看不说明问题。

## 用法

    $PY compare_detail.py <基准.step> <重建.step> [--all] [--json]

退出码恒为 0（诊断仪，不判红绿）。`--all` 会把每个 Torus/Sphere/Cone 面
的半径、中心、面积都打出来，便于和图纸上的标注对照。
"""
from __future__ import annotations

import json
import sys
from collections import Counter

# OCC 懒加载（与项目其它脚本同一约定：默认 python 只读文本，要 OCC 才用 $PY）
_OCC_READY = False


def _ensure_occ() -> None:
    global _OCC_READY
    if _OCC_READY:
        return
    import importlib
    for name in ("OCC.Core.STEPControl", "OCC.Core.TopExp", "OCC.Core.TopAbs",
                 "OCC.Core.BRepAdaptor", "OCC.Core.GeomAbs",
                 "OCC.Core.BRepGProp", "OCC.Core.GProp"):
        importlib.import_module(name)
    _OCC_READY = True


def _type_names() -> dict:
    from OCC.Core.GeomAbs import (
        GeomAbs_BSplineSurface, GeomAbs_BezierSurface, GeomAbs_Cone,
        GeomAbs_Cylinder, GeomAbs_OffsetSurface, GeomAbs_OtherSurface,
        GeomAbs_Plane, GeomAbs_Sphere, GeomAbs_SurfaceOfExtrusion,
        GeomAbs_SurfaceOfRevolution, GeomAbs_Torus,
    )
    return {
        GeomAbs_Plane: "Plane", GeomAbs_Cylinder: "Cylinder", GeomAbs_Cone: "Cone",
        GeomAbs_Sphere: "Sphere", GeomAbs_Torus: "Torus",
        GeomAbs_BezierSurface: "Bezier", GeomAbs_BSplineSurface: "BSpline",
        GeomAbs_SurfaceOfRevolution: "Revolution",
        GeomAbs_SurfaceOfExtrusion: "Extrusion",
        GeomAbs_OffsetSurface: "Offset", GeomAbs_OtherSurface: "Other",
    }


def _load(path: str):
    from OCC.Core.STEPControl import STEPControl_Reader
    r = STEPControl_Reader()
    if r.ReadFile(path) != 1:
        raise SystemExit(f"[FAIL] STEP 读不回：{path}")
    r.TransferRoots()
    return r.OneShape()


def _area(face) -> float:
    from OCC.Core.BRepGProp import brepgprop
    from OCC.Core.GProp import GProp_GProps
    p = GProp_GProps()
    brepgprop.SurfaceProperties(face, p)
    return p.Mass()


def faces(path: str) -> tuple[Counter, list[dict]]:
    """返回 (面类型计数, 圆角/倒角面明细)。"""
    from OCC.Core.BRepAdaptor import BRepAdaptor_Surface
    from OCC.Core.GeomAbs import GeomAbs_Cone, GeomAbs_Sphere, GeomAbs_Torus
    from OCC.Core.TopAbs import TopAbs_FACE
    from OCC.Core.TopExp import TopExp_Explorer

    names = _type_names()
    shape = _load(path)
    hist: Counter = Counter()
    details: list[dict] = []
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        face = exp.Current()
        surf = BRepAdaptor_Surface(face)
        kind = surf.GetType()
        hist[names.get(kind, str(kind))] += 1
        if kind in (GeomAbs_Torus, GeomAbs_Sphere, GeomAbs_Cone):
            rec = {"type": names[kind], "area": round(_area(face), 1)}
            if kind == GeomAbs_Torus:
                t = surf.Torus()
                c = t.Location()
                rec.update(major=round(t.MajorRadius(), 2),
                           minor=round(t.MinorRadius(), 2))
                rec["center"] = [round(c.X(), 1), round(c.Y(), 1), round(c.Z(), 1)]
            elif kind == GeomAbs_Sphere:
                s = surf.Sphere()
                c = s.Location()
                rec.update(radius=round(s.Radius(), 2))
                rec["center"] = [round(c.X(), 1), round(c.Y(), 1), round(c.Z(), 1)]
            else:
                k = surf.Cone()
                c = k.Location()
                import math
                rec.update(angle_deg=round(math.degrees(k.SemiAngle()), 2),
                           radius=round(k.RefRadius(), 2))
                rec["center"] = [round(c.X(), 1), round(c.Y(), 1), round(c.Z(), 1)]
            details.append(rec)
        exp.Next()
    return hist, details


def _sig(d: dict) -> str:
    if d["type"] == "Torus":
        return f"R{d['major']:g} r{d['minor']:g}"
    if d["type"] == "Sphere":
        return f"R{d['radius']:g}"
    return f"{d['angle_deg']:g}°"


def _only(gold: list[dict], built: list[dict]) -> Counter:
    """按（类型+半径签名）数出基准有、重建没有的面。"""
    g = Counter(f"{d['type']} {_sig(d)}" for d in gold)
    b = Counter(f"{d['type']} {_sig(d)}" for d in built)
    out: Counter = Counter()
    for k, n in g.items():
        if n > b.get(k, 0):
            out[k] = n - b.get(k, 0)
    return out


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    flags = {a for a in args if a.startswith("--")}
    paths = [a for a in args if not a.startswith("--")]
    if len(paths) < 2:
        print(__doc__)
        return 1
    _ensure_occ()
    gh, gd = faces(paths[0])
    bh, bd = faces(paths[1])
    if "--json" in flags:
        print(json.dumps({"gold": {"hist": dict(gh), "details": gd},
                          "rebuilt": {"hist": dict(bh), "details": bd},
                          "gold_only": dict(_only(gd, bd))},
                         ensure_ascii=False, indent=2))
        return 0

    kinds = sorted(set(gh) | set(bh),
                   key=lambda k: (-abs(gh.get(k, 0) - bh.get(k, 0)), k))
    print("面类型          基准     重建      差")
    for k in kinds:
        g, b = gh.get(k, 0), bh.get(k, 0)
        print(f"  {k:<12s}{g:>7d}{b:>9d}{b - g:>+8d}")
    print(f"  {'合计':<12s}{sum(gh.values()):>7d}{sum(bh.values()):>9d}"
          f"{sum(bh.values()) - sum(gh.values()):>+8d}")

    only = _only(gd, bd)
    print("\n基准独有（圆角/球面/锥面，按签名）:")
    if not only:
        print("  （无）")
    for k, n in sorted(only.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"  {k:<24s} ×{n}")

    if "--all" in flags:
        for label, ds in (("基准", gd), ("重建", bd)):
            print(f"\n{label} 明细:")
            for d in ds:
                print("  ", json.dumps(d, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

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

    $PY compare_detail.py <基准.step> <重建.step> [--all] [--json] [--no-fuse]

退出码恒为 0（诊断仪，不判红绿）。`--all` 会把每个 Torus/Sphere/Cone 面
的半径、中心、面积都打出来，便于和图纸上的标注对照。

⚠️ 多实体基准**默认先逐实体 Fuse**（与 compare_models 同口径）：bracket 基准
是 3 个相互重叠的 solid，不融合时那 2 个 R22.5 环面其实是两个 solid 的内部
接缝，融合后消失 —— 不融合就会把它们当"缺失的圆角"去追（2026-12-20 实测）。
`--no-fuse` 只用于看原始分体的面构成。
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


def _load(path: str, fuse: bool = True):
    from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCC.Core.STEPControl import STEPControl_Reader
    from OCC.Core.TopAbs import TopAbs_SOLID
    from OCC.Core.TopExp import TopExp_Explorer
    from OCC.Core.TopoDS import topods
    r = STEPControl_Reader()
    if r.ReadFile(path) != 1:
        raise SystemExit(f"[FAIL] STEP 读不回：{path}")
    r.TransferRoots()
    shape = r.OneShape()
    if not fuse:
        return shape
    # 多实体基准必须逐实体 Fuse 再量：bracket 基准是 3 个相互重叠的 solid，
    # 不融合时 R22.5 环面其实是两个 solid 的内部接缝（融合后消失），
    # 把它当"缺失的圆角"去追是假目标（2026-12-20 实测）。
    solids = []
    exp = TopExp_Explorer(shape, TopAbs_SOLID)
    while exp.More():
        solids.append(topods.Solid(exp.Current()))
        exp.Next()
    if len(solids) < 2:
        return shape
    fused = solids[0]
    for s in solids[1:]:
        op = BRepAlgoAPI_Fuse(fused, s)
        op.Build()
        if not op.IsDone():
            raise SystemExit(f"[FAIL] 基准多实体 Fuse 失败：{path}")
        fused = op.Shape()
    return fused


def _area(face) -> float:
    from OCC.Core.BRepGProp import brepgprop
    from OCC.Core.GProp import GProp_GProps
    p = GProp_GProps()
    brepgprop.SurfaceProperties(face, p)
    return p.Mass()


def faces(path: str, fuse: bool = True) -> tuple[Counter, list[dict]]:
    """返回 (面类型计数, 圆角/倒角面明细)。

    明细包含 Torus/Sphere/Cone（签名匹配用），以及 **BSpline 过渡面**（只列位置与
    面积：基准的相贯线过渡常被 CAD 切成 BSpline 片，重建没有——v0.6.72 起列出供定位）。
    """
    from OCC.Core.Bnd import Bnd_Box
    from OCC.Core.BRepAdaptor import BRepAdaptor_Surface
    from OCC.Core.BRepBndLib import brepbndlib
    from OCC.Core.GeomAbs import (GeomAbs_BSplineSurface, GeomAbs_Cone,
                                  GeomAbs_Sphere, GeomAbs_Torus)
    from OCC.Core.TopAbs import TopAbs_FACE
    from OCC.Core.TopExp import TopExp_Explorer

    names = _type_names()
    shape = _load(path, fuse=fuse)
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
        elif kind == GeomAbs_BSplineSurface:
            bb = Bnd_Box()
            brepbndlib.Add(face, bb)
            x1, y1, z1, x2, y2, z2 = bb.Get()
            rec = {"type": "BSpline", "area": round(_area(face), 1),
                   "center": [round((x1 + x2) / 2, 1), round((y1 + y2) / 2, 1),
                              round((z1 + z2) / 2, 1)],
                   "bbox": [round(x1, 1), round(y1, 1), round(z1, 1),
                            round(x2, 1), round(y2, 1), round(z2, 1)]}
            details.append(rec)
        exp.Next()
    return hist, details


def _planes(path: str, fuse: bool = True) -> dict[float, list]:
    """水平面（法向 ±z）按高度汇总：``z -> [面积, xmin, ymin, xmax, ymax]``。

    暴露「基准有而重建没有的台阶/台面」，并给出它们的平面范围。
    """
    from OCC.Core.Bnd import Bnd_Box
    from OCC.Core.BRepAdaptor import BRepAdaptor_Surface
    from OCC.Core.BRepBndLib import brepbndlib
    from OCC.Core.GeomAbs import GeomAbs_Plane
    from OCC.Core.TopAbs import TopAbs_FACE
    from OCC.Core.TopExp import TopExp_Explorer
    shape = _load(path, fuse=fuse)
    out: dict[float, list] = {}
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        face = exp.Current()
        surf = BRepAdaptor_Surface(face)
        if surf.GetType() == GeomAbs_Plane:
            n = surf.Plane().Axis().Direction()
            if abs(n.Z()) > 0.99:
                bb = Bnd_Box()
                brepbndlib.Add(face, bb)
                x1, y1, z1, x2, y2, z2 = bb.Get()
                if abs(z2 - z1) < 0.05:
                    key = round((z1 + z2) / 2.0, 1)
                    area = _area(face)
                    cur = out.get(key)
                    if cur is None:
                        out[key] = [area, x1, y1, x2, y2]
                    else:
                        cur[0] += area
                        cur[1] = min(cur[1], x1)
                        cur[2] = min(cur[2], y1)
                        cur[3] = max(cur[3], x2)
                        cur[4] = max(cur[4], y2)
        exp.Next()
    return out


def _sig(d: dict) -> str:
    if d["type"] == "Torus":
        return f"R{d['major']:g} r{d['minor']:g}"
    if d["type"] == "Sphere":
        return f"R{d['radius']:g}"
    if d["type"] == "BSpline":
        return f"a≈{d['area']:g}"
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


def _match(gold: list[dict], built: list[dict], tol: float = 2.0):
    """按（签名 + 位置）一对一匹配：先投票找平移，再在容差内贪心配对。

    返回 (offset, 匹配数, 基准未匹配列表, 重建多余列表)。位置用面中心
    （环面/球面/锥面 Location）Chebyshev 距离 ≤ tol 判同。
    """
    from collections import defaultdict
    gk: dict[str, list[dict]] = defaultdict(list)
    bk: dict[str, list[dict]] = defaultdict(list)
    for d in gold:
        gk[f"{d['type']} {_sig(d)}"].append(d)
    for d in built:
        bk[f"{d['type']} {_sig(d)}"].append(d)
    votes: Counter = Counter()
    for k in set(gk) & set(bk):
        for g in gk[k]:
            for b in bk[k]:
                votes[tuple(round(b["center"][i] - g["center"][i], 1)
                            for i in range(3))] += 1
    if not votes:
        return (0.0, 0.0, 0.0), 0, list(gold), list(built)
    offset = max(votes.items(), key=lambda kv: kv[1])[0]
    matched = 0
    gold_un: list[dict] = []
    built_un: list[dict] = []
    for k, gs in gk.items():
        bs = bk.get(k, [])
        used = [False] * len(bs)
        for g in gs:
            best, best_d = None, tol
            for j, b in enumerate(bs):
                if used[j]:
                    continue
                d = max(abs(b["center"][i] - (g["center"][i] + offset[i]))
                        for i in range(3))
                if d <= best_d:
                    best, best_d = j, d
            if best is None:
                gold_un.append(g)
            else:
                used[best] = True
                matched += 1
        for j, b in enumerate(bs):
            if not used[j]:
                built_un.append(b)
    return offset, matched, gold_un, built_un


def _fmt_face(d: dict) -> str:
    return f"{d['type']} {_sig(d)} @ {d.get('center')}"


def _classify_grid(gold, built, offset, grid: float):
    """体素采样对比材料：在基准系里撒点，分别用两个实体的分类器判内外。

    不走布尔（bracket 这对实体 `BRepAlgoAPI_Common/Cut` 在这套模型上
    静默返回空/整件）—— 逐点分类更慢但可靠。返回 (基准有/重建无, 重建有/基准无)。
    """
    from OCC.Core.BRepBndLib import brepbndlib
    from OCC.Core.BRepClass3d import BRepClass3d_SolidClassifier
    from OCC.Core.Bnd import Bnd_Box
    from OCC.Core.TopAbs import TopAbs_IN
    from OCC.Core.gp import gp_Pnt
    bb = Bnd_Box()
    brepbndlib.Add(gold, bb)
    x1, y1, z1, x2, y2, z2 = bb.Get()
    cg = BRepClass3d_SolidClassifier(gold)
    cb = BRepClass3d_SolidClassifier(built)
    gold_only: list[tuple[float, float, float]] = []
    built_only: list[tuple[float, float, float]] = []
    x = x1 + grid / 2.0
    while x < x2:
        y = y1 + grid / 2.0
        while y < y2:
            z = z1 + grid / 2.0
            while z < z2:
                cg.Perform(gp_Pnt(x, y, z), 1e-6)
                gin = cg.State() == TopAbs_IN
                cb.Perform(gp_Pnt(x + offset[0], y + offset[1], z + offset[2]), 1e-6)
                bin_ = cb.State() == TopAbs_IN
                if gin and not bin_:
                    gold_only.append((x, y, z))
                elif bin_ and not gin:
                    built_only.append((x, y, z))
                z += grid
            y += grid
        x += grid
    return gold_only, built_only


def _clusters(points, cell: float = 12.0):
    """把差异点按 cell 大小的格子聚类，返回 [(点数, bbox)] 降序。"""
    groups: dict[tuple[int, int, int], list[tuple[float, float, float]]] = {}
    for p in points:
        key = (int(p[0] // cell), int(p[1] // cell), int(p[2] // cell))
        groups.setdefault(key, []).append(p)
    out = []
    for ps in groups.values():
        xs = [p[0] for p in ps]
        ys = [p[1] for p in ps]
        zs = [p[2] for p in ps]
        out.append((len(ps), (round(min(xs), 1), round(min(ys), 1), round(min(zs), 1)),
                    (round(max(xs), 1), round(max(ys), 1), round(max(zs), 1))))
    out.sort(key=lambda t: -t[0])
    return out


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    flags = {a for a in args if a.startswith("--")}
    paths = [a for a in args if not a.startswith("--")]
    if len(paths) < 2:
        print(__doc__)
        return 1
    _ensure_occ()
    fuse = "--no-fuse" not in flags
    grid = 4.0
    for a in flags:
        if a.startswith("--grid="):
            grid = float(a.split("=", 1)[1])
    gh, gd = faces(paths[0], fuse=fuse)
    bh, bd = faces(paths[1], fuse=fuse)
    do_match = "--no-pos" not in flags
    offset, n_match, g_un, b_un = (_match(gd, bd) if do_match else
                                   ((0.0, 0.0, 0.0), 0, [], []))
    if "--json" in flags:
        print(json.dumps({"gold": {"hist": dict(gh), "details": gd},
                          "rebuilt": {"hist": dict(bh), "details": bd},
                          "gold_only": dict(_only(gd, bd)),
                          "match": {"offset": list(offset), "matched": n_match,
                                    "gold_unmatched": [_fmt_face(d) for d in g_un],
                                    "rebuilt_extra": [_fmt_face(d) for d in b_un]}},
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
        # 带上基准里该签名的位置（最多 2 个）——签名相同≠同一张面：v0.6.58 就是
        # 只看签名把 z=27 的根部圆角当成 z=9 的台阶口圆角（基准独有清单假性下降）。
        centers = [d.get("center") for d in gd
                   if f"{d['type']} {_sig(d)}" == k][:2]
        print(f"  {k:<24s} ×{n}   基准位置 {centers}")

    if do_match:
        print(f"\n位置匹配（自动平移 = ({offset[0]:g}, {offset[1]:g}, {offset[2]:g})，"
              f"容差 2mm）：匹配 {n_match}；基准未匹配 {len(g_un)}；重建多余 {len(b_un)}")
        for d in g_un:
            print("   基准未匹配:", _fmt_face(d))
        for d in b_un:
            print("   重建多余  :", _fmt_face(d))

    if "--diff" in flags:
        gshape = _load(paths[0], fuse=fuse)
        bshape = _load(paths[1], fuse=fuse)
        g_only, b_only = _classify_grid(gshape, bshape, offset, grid)
        print(f"\n材料差异采样（步距 {grid:g}mm，基准系）：基准有/重建无 {len(g_only)} 点；"
              f"重建有/基准无 {len(b_only)} 点")
        for label, pts in (("基准独有", g_only), ("重建独有", b_only)):
            for n, lo, hi in _clusters(pts)[:8]:
                print(f"   {label} {n:4d} 点  bbox=({lo[0]},{lo[1]},{lo[2]})-({hi[0]},{hi[1]},{hi[2]})")

    at = next((a for a in flags if a.startswith("--at=")), None)
    if at:
        # 逐点判内外：坐标按**重建系**给（基准点 = p − offset）
        from OCC.Core.BRepClass3d import BRepClass3d_SolidClassifier
        from OCC.Core.TopAbs import TopAbs_IN
        from OCC.Core.gp import gp_Pnt
        gshape = _load(paths[0], fuse=fuse)
        bshape = _load(paths[1], fuse=fuse)
        cg = BRepClass3d_SolidClassifier(gshape)
        cb = BRepClass3d_SolidClassifier(bshape)
        print("\n逐点材料判定（重建系坐标；基准点按平移对齐）：")
        for item in at.split("=", 1)[1].split(";"):
            try:
                x, y, z = (float(v) for v in item.split(","))
            except ValueError:
                continue
            cg.Perform(gp_Pnt(x - offset[0], y - offset[1], z - offset[2]), 1e-6)
            cb.Perform(gp_Pnt(x, y, z), 1e-6)
            print(f"   ({x:g},{y:g},{z:g})  基准 "
                  f"{'IN' if cg.State() == TopAbs_IN else 'OUT'}  "
                  f"重建 {'IN' if cb.State() == TopAbs_IN else 'OUT'}")

    if "--planes" in flags:
        gp = _planes(paths[0], fuse=fuse)
        bp = _planes(paths[1], fuse=fuse)
        if do_match:
            # 基准与重建常差一个平移（bracket 是 z+2）：先把基准高度对齐再比
            gp = {round(z + offset[2], 1): v for z, v in gp.items()}
        print("\n水平面按高度（面积 mm²；← = 差超过 max(2, 10%)）:")
        for z in sorted(set(gp) | set(bp)):
            gv, bv = gp.get(z), bp.get(z)
            g = gv[0] if gv else 0.0
            b = bv[0] if bv else 0.0
            flag = "  ←" if abs(g - b) > max(2.0, 0.1 * max(g, b)) else ""
            print(f"  z={z:6.1f}  基准 {g:9.1f}  重建 {b:9.1f}{flag}")
            if flag:
                dx, dy = (offset[0], offset[1]) if do_match else (0.0, 0.0)
                for label, vv in (("基准", gv), ("重建", bv)):
                    if vv:
                        add_x, add_y = (dx, dy) if label == "基准" else (0.0, 0.0)
                        print(f"      {label} bbox=({vv[1] + add_x:.1f},"
                              f"{vv[2] + add_y:.1f})-({vv[3] + add_x:.1f},"
                              f"{vv[4] + add_y:.1f})")

    if "--all" in flags:
        for label, ds in (("基准", gd), ("重建", bd)):
            print(f"\n{label} 明细:")
            for d in ds:
                print("  ", json.dumps(d, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

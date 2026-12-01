# -*- coding: utf-8 -*-
"""DSH CAD 插件桥：给 Host 插件用的 JSON 接口。

为什么需要这一层：`dxf_to_3d_general.py` 的 `main()` 在转换后会**无条件**调用
`import_to_solidworks()`（会拉起 SolidWorks 进程），插件里不能走那条 CLI；而
`convert_dxf_to_3d()` 函数本身只做「解析 → CSG → 导出 STEP」，不碰 SW。
本桥只补 CLI 做不到的部分，其余（rebuild / model_to_drawing / inspect /
compare_models）由插件直接调项目自身的命令行，避免出现第二份实现。

约定：

* stdout 只印进度（与项目脚本同一风格，便于插件回传 log_tail）；
* 机器可读结果写进 ``--result`` 指定的 JSON 文件（原子写）；
  **失败也写**，插件据此拿到结构化错误而不是只有一行 exit code；
* 输入输出路径一律由调用方给绝对路径。

用法::

    python cad_bridge.py dxf-to-step --dxf X.dxf --out Y.step \\
        [--mode auto|single|multi] --result r.json [--project-root DIR]
    python cad_bridge.py measure --step A.step [--step B.step ...] --result r.json
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import traceback
from pathlib import Path

#: 项目根的两个标志物（缺一不可，防止误判成子目录或别的仓库）
_MARKERS = ("dxf_to_3d_general.py", "src/rebuild/pipeline.py")

_MODE_SINGLE_VIEW = {"auto": None, "single": True, "multi": False}


def _project_root(explicit: str | None) -> Path:
    """定位项目根：显式给就以它为准，否则从本文件的上级目录往上找标志物。"""
    if explicit:
        root = Path(explicit).resolve()
        if not (root / _MARKERS[0]).exists():
            raise SystemExit(f"[FAIL] 不是项目根（缺 {_MARKERS[0]}）：{root}")
        return root
    here = Path(__file__).resolve()
    for parent in here.parents:
        if all((parent / m).exists() for m in _MARKERS):
            return parent
    raise SystemExit("[FAIL] 找不到项目根：请用 --project-root 指定"
                     "（含 dxf_to_3d_general.py 的目录）")


def _write_result(path: str | None, payload: dict) -> None:
    """把结果原子写到 --result（先写 .tmp 再替换，避免半截 JSON）。"""
    if not path:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2,
                              default=str), encoding="utf-8")
    os.replace(tmp, p)


def _measure(step: Path) -> dict | None:
    """复用回归套件的 STEP 量测（体积 / 逐轴 bbox / 实体数）。"""
    from run_simple_regression import analyze_step
    info = analyze_step(step)
    if info is None:
        return None
    return {
        "volume": round(float(info["volume"]), 2),
        "bbox": [round(float(v), 3) for v in info["bbox"]],
        "bbox_raw": [round(float(v), 3) for v in info["bbox_raw"]],
        "solids": int(info["solids"]),
    }


def _dwg_to_dxf(path: Path, root: Path) -> Path:
    """DWG 先用 LibreDWG 转成同名 DXF（与 dxf_to_3d_general.main 同一做法）。"""
    if path.suffix.lower() != ".dwg":
        return path
    exe = root / "tools" / "libredwg" / "dwg2dxf.exe"
    if not exe.exists():
        raise SystemExit(f"[FAIL] 未找到 dwg2dxf.exe：{exe}")
    out = path.with_suffix(".dxf")
    print(f"[DWG] {path.name} → {out.name}")
    r = subprocess.run([str(exe), "-y", "-v", "-o", str(out), str(path)],
                       capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise SystemExit(f"[FAIL] DWG→DXF 失败：{(r.stderr or '')[-800:]}")
    return out


def cmd_dxf_to_step(args: argparse.Namespace, root: Path) -> dict:
    """DXF/DWG → STEP（CSG 路径，绝不触碰 SolidWorks）。"""
    src = Path(args.dxf).resolve()
    src = _dwg_to_dxf(src, root)
    if not src.exists():
        raise SystemExit(f"[FAIL] 图纸不存在：{src}")

    out = (Path(args.out).resolve() if args.out
           else src.with_name(f"{src.stem}_3d.step"))
    out.parent.mkdir(parents=True, exist_ok=True)

    sys.path.insert(0, str(root))            # 与 main.py 同一约定
    import dxf_to_3d_general as d            # noqa: E402 —— OCC 懒加载，导入便宜

    payload: dict = {"ok": False, "engine": "csg", "input": str(src),
                     "step": str(out), "mode": args.mode}
    shape = d.convert_dxf_to_3d(str(src), step_output=str(out),
                                single_view=_MODE_SINGLE_VIEW[args.mode])
    if shape is None:
        payload["error"] = "转换返回 None：边数不足或视图识别失败（见日志）"
        return payload
    if not out.exists():
        payload["error"] = "STEP 未写出（见日志里的 [WARN] STEP 写入状态）"
        return payload

    payload["ok"] = True
    measured = _measure(out)
    if measured is None:
        # 文件在、但读不回来：不算转换失败，只是少了一组量测数
        payload["warning"] = "STEP 已写出但读回量测失败（文件可能不完整）"
    else:
        payload.update(measured)
    return payload


def cmd_measure(args: argparse.Namespace, _root: Path) -> dict:
    """量测一个或多个 STEP：体积 / 逐轴 bbox / 实体数。"""
    items = []
    ok = True
    for raw in args.step:
        p = Path(raw).resolve()
        if not p.exists():
            items.append({"step": str(p), "ok": False, "error": "文件不存在"})
            ok = False
            continue
        measured = _measure(p)
        if measured is None:
            items.append({"step": str(p), "ok": False, "error": "读取失败"})
            ok = False
            continue
        items.append({"step": str(p), "ok": True, **measured})
    return {"ok": ok, "items": items}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="cad_bridge", description="DSH CAD 插件桥")
    ap.add_argument("--project-root", default=None,
                    help="项目根（默认从本文件往上找）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("dxf-to-step", help="DXF/DWG → STEP（不出 SW）")
    p1.add_argument("--dxf", required=True)
    p1.add_argument("--out", default=None)
    p1.add_argument("--mode", choices=sorted(_MODE_SINGLE_VIEW), default="auto")
    p1.add_argument("--result", required=True)

    p2 = sub.add_parser("measure", help="STEP 量测")
    p2.add_argument("--step", action="append", required=True)
    p2.add_argument("--result", required=True)

    args = ap.parse_args(argv)
    result_path = args.result
    try:
        root = _project_root(args.project_root)
        # 根目录脚本（run_simple_regression / dxf_to_3d_general）都是按根目录直接导入的
        sys.path.insert(0, str(root))
        payload = (cmd_dxf_to_step(args, root) if args.cmd == "dxf-to-step"
                   else cmd_measure(args, root))
    except SystemExit as e:                       # _project_root / 前置检查
        _write_result(result_path, {"ok": False, "error": str(e.code)})
        print(str(e.code), file=sys.stderr)
        return 1
    except Exception as e:                        # noqa: BLE001 —— 记账不吞
        _write_result(result_path, {"ok": False,
                                    "error": f"{type(e).__name__}: {e}"})
        traceback.print_exc()
        return 1
    _write_result(result_path, payload)
    if not payload.get("ok"):
        print(f"[FAIL] {payload.get('error', '未知错误')}", file=sys.stderr)
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

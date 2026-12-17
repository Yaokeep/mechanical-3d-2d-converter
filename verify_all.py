#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""一键验收：把「改动后必跑」的几件套串起来跑，并给出可抄的结论行。

    python verify_all.py                # selftest + 验收表 + 简单回归
    python verify_all.py --sw           # 再加 SW 表（需 SolidWorks 2025）
    python verify_all.py --yz           # 再加 YZYX 无基准验收（27 点 + 五视图）
    python verify_all.py --quiet        # 只印每步结论与失败尾部
    python verify_all.py --only selftest|acceptance|regression|yz

为什么要有它：CLAUDE.md 里「改动后必跑」是三条命令、两条环境约定
（cad-occt 解释器 + Library/bin 进 PATH），每次都要手抄——
漏一条 PATH 就是 numpy.linalg 的 0xc06d007f 静默杀进程。
这里把「解释器自检 + 环境设置 + 依次执行 + 结论汇总」收进一个入口。

解释器：本脚本用**当前**解释器跑所有步骤。请用 cad-occt 的 python 启动：

    C:\\Users\\yaoshuo\\miniconda3\\envs\\cad-occt\\python.exe verify_all.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _env() -> dict:
    """子进程环境：PYTHONIOENCODING + conda 的 Library/bin 前置进 PATH（MKL 需要）。"""
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    lib_bin = Path(sys.executable).parent / "Library" / "bin"
    if lib_bin.is_dir():
        env["PATH"] = str(lib_bin) + os.pathsep + env.get("PATH", "")
    return env


def _steps(args: list[str]) -> list[tuple[str, list[str]]]:
    sw = "--sw" in args
    yz = "--yz" in args
    only = None
    if "--only" in args:
        i = args.index("--only")
        if i + 1 >= len(args):
            raise SystemExit("--only 需要一个步骤名：selftest|acceptance|regression|yz")
        only = args[i + 1]

    steps: list[tuple[str, list[str]]] = [
        ("selftest", [sys.executable, "-m", "src.rebuild.selftest"]),
        ("acceptance", [sys.executable, "run_rebuild_acceptance.py"]),
        ("regression", [sys.executable, "run_simple_regression.py"]),
    ]
    if sw:
        steps += [
            ("acceptance-sw", [sys.executable, "run_rebuild_acceptance.py", "--sw"]),
            ("regression-sw", [sys.executable, "run_simple_regression.py", "--sw"]),
        ]
    if yz:
        steps.append(("yz", [sys.executable, "yz_accept.py"]))
    if only:
        steps = [s for s in steps if s[0] == only]
        if not steps:
            raise SystemExit(f"没有这个步骤：{only}")
    return steps


def _run(name: str, cmd: list[str], env: dict, quiet: bool) -> tuple[bool, float, str]:
    head = f"\n=== {name} ==="
    if not quiet:
        print(head, flush=True)
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, cwd=str(ROOT), env=env,
                          capture_output=quiet, text=True,
                          encoding="utf-8", errors="replace")
    dt = time.perf_counter() - t0
    tail = ""
    if quiet:
        out = (proc.stdout or "") + (proc.stderr or "")
        tail = "\n".join(out.strip().splitlines()[-8:])
    return proc.returncode == 0, dt, tail


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    quiet = "--quiet" in args
    steps = _steps(args)

    # 解释器自检：没有 OCC 就别跑，否则每步都要等它失败一遍
    try:
        import OCC  # noqa: F401
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] 当前解释器没有 PythonOCC：{sys.executable}\n"
              f"       {type(e).__name__}: {e}\n"
              "       请用 cad-occt 的 python 启动（见脚本 docstring）",
              file=sys.stderr)
        return 3

    print("=" * 72)
    print("一键验收  " + "  ".join(n for n, _ in steps))
    print(f"解释器 {sys.executable}")
    print("=" * 72, flush=True)

    env = _env()
    results: list[tuple[str, bool, float, str]] = []
    for name, cmd in steps:
        ok, dt, tail = _run(name, cmd, env, quiet)
        results.append((name, ok, dt, tail))

    print("\n" + "=" * 72)
    print("汇总")
    for name, ok, dt, tail in results:
        print(f"  [{'OK' if ok else 'FAIL'}] {name:<14} {dt:6.1f}s")
        if tail and not ok:
            print("       " + tail.replace("\n", "\n       "))
    failed = [n for n, ok, _, _ in results if not ok]
    if failed:
        print(f"\n[RED] 未过：{', '.join(failed)}")
    else:
        print(f"\n[OK] 全部通过（{len(results)} 步）")
    print("=" * 72)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

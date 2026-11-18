# -*- coding: utf-8 -*-
"""客户问答导出：疑问清单（questions.json）与可填写 brief 模板。

这一层只做**胶水**：把识别层已有的 ``QuestionList`` 与 ``Feature`` 树
整理成客户能看的两个文件，不参与识别 / 求解 / 发射。

    python -m src.rebuild.rebuild <dxf> \
        --questions q.json --brief-template b.json

设计口径（方案 A）：
* ``qid`` = ``kind|view|detail`` 的内容哈希（见 ``Question.qid``）；
* ``audience`` 只是启发式：客户能凭零件描述回答的只有孔/槽/凸台类疑问，
  投影制 / 视图定性等留给工程师；
* 模板只收**能映射到具体特征**的客户项：detail 里的 ``#<id>`` 优先，
  其次 ``Question.evidence`` 与 ``Feature.evidence`` 求交集；映射不到就
  不猜（只留在 questions.json）；
* 预填只用 ``tier >= PROJECTION`` 的读数：GUESS / PRIOR 的值不写进模板，
  避免把"猜的"变成"用户确认的"。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .model.claim import Tier
from .model.feature_tree import Feature, FeatureType
from .model.geom import Point3, Vector3
from .model.questions import Question

#: 问题清单自身的格式版本（brief 模板不带此键 —— brief 解析器只认已知字段）。
SCHEMA_VERSION = 1

#: FeatureType → brief 的 type 字符串；BASE/REVOLVE/圆角/倒角不进模板。
_BRIEF_TYPE = {
    FeatureType.HOLE: "hole",
    FeatureType.BOSS: "boss",
    FeatureType.POCKET: "pocket",
    FeatureType.SLOT: "slot",
}

_FEATURE_REF = re.compile(r"#(\d+)")

_AXIS_VEC = {
    "x": Vector3(1.0, 0.0, 0.0),
    "y": Vector3(0.0, 1.0, 0.0),
    "z": Vector3(0.0, 0.0, 1.0),
}


# ---- 疑问清单 ----

def questions_document(res: Any) -> dict:
    """``RebuildResult`` → 机器可读的疑问清单（不含图元细节）。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "source": str(res.source),
        "blocking_count": len(res.blocking()),
        "questions": [
            {
                "qid": q.qid,
                "kind": q.kind.value,
                "view": q.view,
                "detail": q.detail,
                "candidates": [str(c) for c in q.candidates],
                "audience": q.audience,
                "blocking": q.blocking,
            }
            for q in res.questions
        ],
    }


def write_questions(res: Any, path: str | Path) -> Path:
    """把疑问清单写到 ``path``（UTF-8 JSON）。"""
    return _write_json(questions_document(res), path)


# ---- brief 模板 ----

def brief_template_document(res: Any) -> dict:
    """``RebuildResult`` → 可填写的 brief 模板（只含客户可答且可映射的项）。

    模板本身是合法的 brief（``parse_brief`` 可直接读）；未预填的字段
    表示"图纸/识别没有硬依据，需要客户确认"。
    """
    part = getattr(res, "part", None)
    features = getattr(part, "features", ()) if part is not None else ()

    entries: dict[int, dict] = {}
    unmapped: list[str] = []
    for q in res.questions:
        if q.audience != "customer":
            continue
        f = _feature_for_question(q, features)
        if f is None:
            unmapped.append(q.qid)
            continue
        entry = _brief_entry(f, q)
        if entry is None:
            continue
        key = int(f.id)
        if key in entries:
            entries[key]["note"] += f"；再答（疑问 {q.qid}）{q.detail}"
        else:
            entries[key] = entry

    brief = getattr(getattr(res, "report", None), "brief", None)
    doc: dict[str, Any] = {
        "part_type": getattr(brief, "part_type", "") if brief is not None else "",
        "notes": [
            "由客户可答疑问生成；填空后交给 rebuild --brief。",
            "未预填的字段表示图纸/识别没有硬依据，需要客户确认。",
            "工程师项（投影制/视图定性等）见 questions.json。",
        ],
        "features": list(entries.values()),
    }
    if unmapped:
        doc["notes"].append(
            "以下疑问未能映射到具体特征，未生成条目：" + "、".join(unmapped))
    return doc


def write_brief_template(res: Any, path: str | Path) -> Path:
    """把可填写的 brief 模板写到 ``path``（UTF-8 JSON）。"""
    return _write_json(brief_template_document(res), path)


# ---- 内部 ----

def _write_json(document: dict, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8")
    return p


def _by_id(features: Any, fid: int) -> Feature | None:
    for f in features:
        if int(f.id) == fid:
            return f
    return None


def _feature_for_question(q: Question, features: Any) -> Feature | None:
    """疑问 → 特征：``#<id>`` 优先，其次 evidence 交集；多义则不猜。"""
    m = _FEATURE_REF.search(q.detail)
    if m:
        f = _by_id(features, int(m.group(1)))
        if f is not None:
            return f
    if q.evidence:
        qev = set(q.evidence)
        hits = [f for f in features if qev & set(f.evidence)]
        if len(hits) == 1:
            return hits[0]
    return None


def _param(f: Feature, name: str) -> Any:
    """取有硬依据的参数值（tier >= PROJECTION）；否则返回 None。"""
    c = f.params.get(name)
    if c is None or c.value is None or c.tier < Tier.PROJECTION:
        return None
    return c.value


def _axis_name(d: Vector3) -> str | None:
    for name, v in _AXIS_VEC.items():
        if (abs(d.x - v.x) < 1e-6 and abs(d.y - v.y) < 1e-6
                and abs(d.z - v.z) < 1e-6):
            return name
        if (abs(d.x + v.x) < 1e-6 and abs(d.y + v.y) < 1e-6
                and abs(d.z + v.z) < 1e-6):
            return name
    return None


def _brief_entry(f: Feature, q: Question) -> dict | None:
    """特征 → 一条 brief 模板条目；不是可写的特征类型则返回 None。"""
    kind = _BRIEF_TYPE.get(f.type.value)
    if kind is None:
        return None

    entry: dict[str, Any] = {
        "type": kind,
        "note": f"（疑问 {q.qid}）{q.detail}",
    }

    radius = _param(f, "radius")
    if isinstance(radius, (int, float)):
        entry["d"] = round(2.0 * float(radius), 6)
    for name in ("depth", "through", "height"):
        value = _param(f, name)
        if value is not None and isinstance(value, (int, float, bool)):
            entry[name] = value

    if f.axis is not None and f.axis.tier >= Tier.PROJECTION:
        axis = f.axis.value
        if axis is not None:
            name = _axis_name(axis.direction)
            if name is not None:
                entry["axis"] = name

    if f.placement is not None and f.placement.tier >= Tier.PROJECTION:
        p = f.placement.value
        if isinstance(p, Point3):
            # 用 match_at 而不是 at：前者只用于在同半径特征间定位，
            # 后者会把该点的轴向投影写成孔的起点（盲孔会被挪到 0）。
            entry["match_at"] = [round(p.x, 6), round(p.y, 6),
                                 round(p.z, 6)]

    if not f.type.is_settled and kind in ("hole", "boss"):
        other, label = ("boss", "凸台") if kind == "hole" else ("hole", "孔")
        entry["note"] += f"；类型未定：若实为{label}，请把 type 改为 {other}"
    return entry

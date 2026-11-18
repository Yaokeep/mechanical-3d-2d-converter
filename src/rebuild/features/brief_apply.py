# -*- coding: utf-8 -*-
"""把用户 brief 落到特征树上（`evidence.brief` 的消费端）。

## 三条纪律

1. **不覆盖硬证据**：brief 是 `Tier.USER`（低于 PROJECTION）。目标参数已有
   投影/标注级读数且数值不符时，**保留图纸值**并报
   `OpenQuestion.BRIEF_CONFLICT`（拦路，交给人裁决）。数值相符则不动。
2. **不猜位置**：brief 只给"Ø14 深 9"而不给位置/数量时，优先匹配**既有**
   特征或**既有圆提示**（`corr.cylinders()`，图上确实画了那个圆）；
   两者都没有就不新建 —— 凭空放一个孔比少建一个孔更糟（§3 原则二）。
3. **改既有优先于新建**：同一条 brief 先按半径/轴向/位置匹配特征树，
   匹配不到才看未建成的圆提示，最后才用 brief 自带的 `at`/`positions`
   新建。这样"补充说明"不会把已经读对的特征重复建一遍。

## 匹配口径

* 半径容差 `max(0.5mm, 2%)`（图纸读数与 brief 都可能带小数）；
* 位置容差 `1.0mm`（`at` 到特征轴线的距离；有 `axial_at` 时再比沿轴坐标）；
* `count>1` 的声明按"组"处理：匹配到几个就改几个，少于声明数只记账
  （图纸可能没画/没读到），不在没有位置的情况下补齐；
* 一条声明没给位置且匹配到多个特征时，**按组应用**（这是
  "6×Ø14 深9"这类写法的自然读法），并在报告里说明。

## 新建特征的必要条件

* 孔：半径 + （`through` 或 `depth`）+ 位置（`at`/`positions`，或图上
  已有同半径圆提示可借其轴线）；轴向默认 +轴，可用 `direction` 指定钻入方向。
* 凸台：半径 + `height` + 位置/圆提示。

缺任何一项都不建，只记一条"未建原因"——这是 `MISSING_DIMENSION` 在 brief
侧的对应物。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from typing import Any, Iterable

from ..evidence.brief import BriefFeature, UserBrief
from ..model.claim import Claim, Tier
from ..model.feature_tree import Feature, FeatureType, Part
from ..model.geom import Axis3, Point3, Vector3
from ..model.ids import FeatureId
from ..model.questions import OpenQuestion, Question
from .library import mk_claim

#: 半径匹配容差：绝对 0.5mm 或相对 2%，取大者
R_TOL_ABS = 0.5
R_TOL_FRAC = 0.02
#: 位置/轴向匹配容差（mm）
POS_TOL = 1.0

_AXIS_VEC = {
    "x": Vector3(1.0, 0.0, 0.0),
    "y": Vector3(0.0, 1.0, 0.0),
    "z": Vector3(0.0, 0.0, 1.0),
}

_KIND_TO_TYPE = {
    "hole": FeatureType.HOLE,
    "boss": FeatureType.BOSS,
    "pocket": FeatureType.POCKET,
    "slot": FeatureType.SLOT,
    "base": FeatureType.BASE,
    "revolve": FeatureType.REVOLVE,
}


@dataclass
class BriefApplyReport:
    """brief 落地过程的可读账本（进 `RecognizeReport` 与 `--json`）。"""

    matched: int = 0
    created: int = 0
    conflicts: int = 0
    resolved: int = 0
    #: 被 brief 消费掉的圆提示（recognizer 用它把 `no_feature` 过滤掉，
    #: 否则 `_resolve_questions` 仍会把它们裁成"非特征"）
    used_hints: list[Any] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def touched(self) -> int:
        return self.matched + self.created

    def describe(self) -> str:
        if not (self.touched or self.conflicts or self.resolved):
            return "用户 brief：无改动"
        return (f"用户 brief：匹配 {self.matched} 个既有特征、新建 {self.created} 个、"
                f"冲突 {self.conflicts} 项、消解疑问 {self.resolved} 项")

    def as_dict(self) -> dict:
        return {"matched": self.matched, "created": self.created,
                "conflicts": self.conflicts, "resolved": self.resolved,
                "notes": list(self.notes)}


# ---- 小工具 ----

def _axis_name(d: Vector3) -> str | None:
    for name, v in _AXIS_VEC.items():
        if (abs(d.x - v.x) < 1e-6 and abs(d.y - v.y) < 1e-6
                and abs(d.z - v.z) < 1e-6):
            return name
        if (abs(d.x + v.x) < 1e-6 and abs(d.y + v.y) < 1e-6
                and abs(d.z + v.z) < 1e-6):
            return name
    return None


def _parallel(a: Vector3, axis: str) -> bool:
    v = _AXIS_VEC[axis]
    return abs(a.dot(v)) > 0.999


def _feature_radius(f: Feature) -> float | None:
    c = f.params.get("radius")
    if c is None or not isinstance(c.value, (int, float)):
        return None
    return float(c.value)


def _feature_axis(f: Feature) -> Axis3 | None:
    return f.axis.value if f.axis is not None and f.axis.value is not None else None


def _point_to_axis(p: Point3, a: Axis3) -> float:
    """点到轴线的垂距。"""
    v = p - a.origin
    d = a.direction.normalized()
    return v.cross(d).norm


def _fmt(v: float) -> str:
    return f"{v:g}"


def _stronger(c: Claim | None) -> bool:
    """已有 Claim 是否有资格压过 brief（PROJECTION 及以上）。"""
    return c is not None and c.tier >= Tier.PROJECTION


def _base_range(base: Feature | None, axis: str
                ) -> tuple[float, float] | None:
    """基体材料在发射系沿某轴的范围（借用识别器的唯一口径）。"""
    if base is None:
        return None
    from .recognizer import _base_emit_range   # 惰性导入，避免循环依赖
    try:
        return _base_emit_range(base, axis)
    except Exception:                          # noqa: BLE001 —— brief 不能因此炸掉
        return None


# ---- 匹配 ----

def _match_score(f: Feature, hint: BriefFeature) -> float | None:
    """匹配得分（越小越优先）；None = 不匹配。"""
    target_type = _KIND_TO_TYPE.get(hint.kind)
    if target_type is None:
        return None
    # 孔/凸台可以互相匹配（角色待裁决）；其它种类必须同型
    if hint.kind in ("hole", "boss"):
        if f.type.value not in (FeatureType.HOLE.value, FeatureType.BOSS.value):
            return None
    elif f.type.value != target_type.value:
        return None

    score = 0.0
    if f.type.value != target_type.value:
        score += 10.0                      # 同角色优先

    r_hint = hint.target_radius
    if r_hint is not None:
        r_f = _feature_radius(f)
        if r_f is None:
            return None
        tol = max(R_TOL_ABS, R_TOL_FRAC * max(abs(r_hint), 1e-9))
        dr = abs(r_f - r_hint)
        if dr > tol:
            return None
        score += dr / max(tol, 1e-9)

    if hint.axis is not None:
        a = _feature_axis(f)
        if a is None or not _parallel(a.direction, hint.axis):
            return None

    # ``match_at`` 只定位；``at`` 还兼作轴向起点（见 `_apply_axial`）。
    # 两者都给时，匹配按 match_at，轴向仍按 at —— 问题清单导出的模板
    # 正需要这个区分。
    loc = hint.match_at if hint.match_at is not None else hint.at
    if loc is not None:
        a = _feature_axis(f)
        p = Point3(*loc)
        dist = _point_to_axis(p, a) if a is not None else (
            p.distance_to(f.placement.value)
            if isinstance(f.placement.value, Point3) else 1e9)
        if dist > POS_TOL:
            return None
        score += dist / POS_TOL

    if hint.axial_at is not None:
        c = f.params.get("axial_at")
        if c is None or not isinstance(c.value, (int, float)):
            return None
        da = abs(float(c.value) - hint.axial_at)
        if da > POS_TOL:
            return None
        score += da / POS_TOL

    return score


def _candidates(part: Part, hint: BriefFeature) -> list[Feature]:
    scored: list[tuple[float, int, Feature]] = []
    for f in part.features:
        s = _match_score(f, hint)
        if s is not None:
            scored.append((s, int(f.id), f))
    scored.sort(key=lambda x: (x[0], x[1]))
    return [f for _s, _i, f in scored]


# ---- 应用 ----

def _conflict(rep: Any, rpt: BriefApplyReport, f: Feature, param: str,
              drawing: Any, brief: Any, detail: str) -> None:
    rpt.conflicts += 1
    msg = (f"#{f.id}.{param} 图纸读数 {drawing!r} 与用户 brief {brief!r} 冲突"
           f"（{detail}）—— 按优先级保留图纸值；改 brief 或确认图纸")
    rpt.notes.append(msg)
    rep.questions.add(Question(
        OpenQuestion.BRIEF_CONFLICT, msg,
        view=f.source_view, evidence=tuple(f.evidence[:1]),
        candidates=(drawing, brief)))


def _set_param(f: Feature, name: str, value: Any, method: str,
               evidence: tuple = ()) -> None:
    f.params[name] = Claim(value, method, Tier.USER, evidence=tuple(evidence))


def _apply_role(f: Feature, hint: BriefFeature, rep: Any,
                rpt: BriefApplyReport) -> None:
    target = _KIND_TO_TYPE.get(hint.kind)
    if target is None or hint.kind not in ("hole", "boss"):
        return
    cur = f.type
    if cur.value == target:
        if not cur.is_settled:
            # 图纸也倾向这个类型，只是还留着另一个分支 ⇒ brief 只负责
            # **裁掉备选**，不把 ANNOTATED/PROJECTION 降级成 USER
            f.type = replace(cur, alternatives=())
            rpt.notes.append(
                f"brief：#{f.id} 类型 {target.value} 与图纸主值一致 ⇒ "
                f"消解备选 {list(cur.alternatives)}")
        return
    if cur.is_settled and cur.tier >= Tier.PROJECTION:
        _conflict(rep, rpt, f, "type", cur.value.value, hint.kind,
                  f"图纸类型 {cur.tier.name}/{cur.method}")
        return
    old = cur.value.value + ("" if cur.is_settled else "?")
    f.type = Claim(target, f"user:brief:role:{hint.kind}", Tier.USER,
                   evidence=tuple(cur.evidence))
    rpt.notes.append(
        f"brief：#{f.id} 类型 {old} → {hint.kind}（用户声明；"
        f"图纸依据 {cur.method} 保留）")


def _apply_radius(f: Feature, hint: BriefFeature, rep: Any,
                  rpt: BriefApplyReport) -> None:
    target = hint.target_radius
    if target is None:
        return
    cur = f.params.get("radius")
    tol = max(R_TOL_ABS, R_TOL_FRAC * max(abs(target), 1e-9))
    ev = tuple(cur.evidence) if cur is not None else tuple(f.evidence[:1])
    if cur is None:
        _set_param(f, "radius", target, "user:brief:radius", ev)
        rpt.notes.append(f"brief：#{f.id} 半径补为 r{_fmt(target)}（用户声明）")
        return
    if isinstance(cur.value, (int, float)) and abs(float(cur.value) - target) <= tol:
        if not cur.is_settled:
            f.params["radius"] = replace(cur, alternatives=())
            rpt.notes.append(
                f"brief：#{f.id} 半径 r{_fmt(float(cur.value))} 与图纸一致 ⇒ "
                f"消解备选")
        return
    if cur.tier == Tier.USER:
        _set_param(f, "radius", target, "user:brief:radius", ev)
        return
    if cur.tier <= Tier.PRIOR or not cur.is_settled:
        _set_param(f, "radius", target, "user:brief:radius", ev)
        rpt.notes.append(
            f"brief：#{f.id} 半径 {_fmt(float(cur.value))} → r{_fmt(target)}"
            f"（原 {cur.tier.name}，用户声明更高）")
        return
    _conflict(rep, rpt, f, "radius",
              float(cur.value) if isinstance(cur.value, (int, float)) else cur.value,
              target, f"图纸 r{_fmt(float(cur.value))}")


def _apply_depth_through(f: Feature, hint: BriefFeature, rep: Any,
                         rpt: BriefApplyReport) -> None:
    if hint.kind != "hole":
        return
    ev = tuple(f.evidence[:1])

    # ---- through ----
    if hint.through is not None:
        cur = f.params.get("through")
        if _stronger(cur):
            if bool(cur.value) != bool(hint.through):
                _conflict(rep, rpt, f, "through", bool(cur.value),
                          hint.through, f"图纸 {cur.tier.name}/{cur.method}")
            elif not cur.is_settled:
                # 数值一致 ⇒ 保留更硬的图纸 Claim，只裁掉备选
                f.params["through"] = replace(cur, alternatives=())
                rpt.notes.append(
                    f"brief：#{f.id} 通孔/盲孔与图纸一致 ⇒ 消解备选")
        elif (cur is None or cur.tier != Tier.USER
              or bool(cur.value) != bool(hint.through)):
            _set_param(f, "through", bool(hint.through),
                       "user:brief:through", ev)
        if hint.through and f.params.get("depth") is not None \
                and f.params["depth"].tier == Tier.USER:
            f.params.pop("depth", None)

    # ---- depth ----
    if hint.depth is not None:
        cur = f.params.get("depth")
        tol = max(R_TOL_ABS, R_TOL_FRAC * max(abs(hint.depth), 1e-9))
        if cur is None:
            _set_param(f, "depth", float(hint.depth), "user:brief:depth", ev)
            rpt.notes.append(
                f"brief：#{f.id} 深度补为 {_fmt(hint.depth)}（用户声明）")
        elif isinstance(cur.value, (int, float)) \
                and abs(float(cur.value) - hint.depth) <= tol:
            if not cur.is_settled:
                f.params["depth"] = replace(cur, alternatives=())
                rpt.notes.append(
                    f"brief：#{f.id} 深度 {_fmt(float(cur.value))} 与图纸一致"
                    f" ⇒ 消解备选")
        elif cur.tier == Tier.USER:
            _set_param(f, "depth", float(hint.depth), "user:brief:depth", ev)
        elif cur.tier <= Tier.PRIOR or not cur.is_settled:
            _set_param(f, "depth", float(hint.depth), "user:brief:depth", ev)
            rpt.notes.append(
                f"brief：#{f.id} 深度 {_fmt(float(cur.value))} → "
                f"{_fmt(hint.depth)}（原 {cur.tier.name}）")
        else:
            _conflict(rep, rpt, f, "depth", float(cur.value), hint.depth,
                      f"图纸 {cur.tier.name}/{cur.method}")
        # 给了 depth 而没显式 through ⇒ 按盲孔（brief 的语义）
        if hint.through is None:
            t = f.params.get("through")
            if t is None or t.tier <= Tier.PRIOR or not t.is_settled:
                _set_param(f, "through", False, "user:brief:through", ev)
    elif hint.through is False:
        # brief 说盲孔但没给深度：把 through 定下来，深度仍缺（发射器会拒绝）
        cur = f.params.get("through")
        if not (_stronger(cur) and bool(cur.value) is True):
            _set_param(f, "through", False, "user:brief:through", ev)
        if f.params.get("depth") is None:
            rpt.notes.append(
                f"brief：#{f.id} 声明盲孔但未给深度 —— depth 仍缺，"
                f"发射器会拒绝而不是按 0 起")


def _apply_height(f: Feature, hint: BriefFeature, rep: Any,
                  rpt: BriefApplyReport) -> None:
    if hint.kind != "boss":
        return
    target = hint.target_height
    if target is None:
        return
    cur = f.params.get("height")
    tol = max(R_TOL_ABS, R_TOL_FRAC * max(abs(target), 1e-9))
    ev = tuple(cur.evidence) if cur is not None else tuple(f.evidence[:1])
    if cur is None:
        _set_param(f, "height", float(target), "user:brief:height", ev)
        rpt.notes.append(f"brief：#{f.id} 高度补为 {_fmt(target)}（用户声明）")
    elif isinstance(cur.value, (int, float)) \
            and abs(float(cur.value) - target) <= tol:
        if not cur.is_settled:
            f.params["height"] = replace(cur, alternatives=())
            rpt.notes.append(
                f"brief：#{f.id} 高度 {_fmt(float(cur.value))} 与图纸一致 ⇒ "
                f"消解备选")
    elif cur.tier == Tier.USER:
        _set_param(f, "height", float(target), "user:brief:height", ev)
    elif cur.tier <= Tier.PRIOR or not cur.is_settled:
        _set_param(f, "height", float(target), "user:brief:height", ev)
        rpt.notes.append(
            f"brief：#{f.id} 高度 {_fmt(float(cur.value))} → {_fmt(target)}"
            f"（原 {cur.tier.name}）")
    else:
        _conflict(rep, rpt, f, "height", float(cur.value), target,
                  f"图纸 {cur.tier.name}/{cur.method}")


def _apply_axial(f: Feature, hint: BriefFeature, rep: Any,
                 rpt: BriefApplyReport) -> None:
    target = hint.axial_at
    a = _feature_axis(f)
    if target is None and hint.at is not None and a is not None:
        target = (Point3(*hint.at) - a.origin).dot(a.direction.normalized())
    if target is None:
        return
    cur = f.params.get("axial_at")
    ev = tuple(cur.evidence) if cur is not None else tuple(f.evidence[:1])
    if cur is None:
        _set_param(f, "axial_at", float(target), "user:brief:axial_at", ev)
        rpt.notes.append(
            f"brief：#{f.id} 轴向起点补为 {_fmt(target)}（用户声明）")
        return
    if isinstance(cur.value, (int, float)) \
            and abs(float(cur.value) - float(target)) <= POS_TOL:
        if not cur.is_settled:
            f.params["axial_at"] = replace(cur, alternatives=())
            rpt.notes.append(
                f"brief：#{f.id} 轴向起点 {_fmt(float(cur.value))} 与图纸一致"
                f" ⇒ 消解备选")
        return
    if cur.tier == Tier.USER:
        _set_param(f, "axial_at", float(target), "user:brief:axial_at", ev)
        return
    if cur.tier <= Tier.PRIOR or not cur.is_settled:
        _set_param(f, "axial_at", float(target), "user:brief:axial_at", ev)
        rpt.notes.append(
            f"brief：#{f.id} 轴向起点 {_fmt(float(cur.value))} → {_fmt(target)}"
            f"（原 {cur.tier.name}）")
        return
    _conflict(rep, rpt, f, "axial_at", float(cur.value), float(target),
              f"图纸 {cur.tier.name}/{cur.method}")


def _apply_hint(f: Feature, hint: BriefFeature, rep: Any,
                rpt: BriefApplyReport) -> None:
    if hint.kind not in ("hole", "boss"):
        # v1 只落孔/凸台的参数；pocket/slot/base 的半径/深度语义各有各的
        # 契约，硬套会把参数写到发射器不认的位置上
        rpt.notes.append(
            f"brief：匹配到 #{f.id}（{f.type.value}），但 {hint.kind} 的参数"
            f"暂不支持自动改写 —— 已保留图纸值")
        return
    _apply_role(f, hint, rep, rpt)
    _apply_radius(f, hint, rep, rpt)
    _apply_depth_through(f, hint, rep, rpt)
    _apply_height(f, hint, rep, rpt)
    _apply_axial(f, hint, rep, rpt)
    if hint.note:
        rpt.notes.append(f"brief：#{f.id} {hint.note}")


# ---- 新建 ----

def _already_used(part: Part, hints: list[Any]) -> set[int]:
    """已被特征树消费的圆提示（按半径图元的 handle 判断）。"""
    used: set[int] = set()
    handles: set[str] = set()
    for f in part.features:
        handles.update(str(e) for e in f.evidence)
    for h in hints:
        ev = getattr(getattr(h, "axis", None), "radius", None)
        ids = {str(e) for e in (ev.evidence if ev is not None else ())}
        if ids & handles:
            used.add(id(h))
    return used


def _hint_candidates(corr: Any, hint: BriefFeature, part: Part,
                     rpt: BriefApplyReport) -> list[Any]:
    if corr is None:
        return []
    try:
        cyls = list(corr.cylinders())
    except Exception:                          # noqa: BLE001
        return []
    hints = [c.mapping.value for c in cyls
             if getattr(c, "mapping", None) is not None
             and getattr(c.mapping, "value", None) is not None]
    used = _already_used(part, hints)
    used.update(id(h) for h in rpt.used_hints)
    out = []
    target = hint.target_radius
    for h in hints:
        if id(h) in used:
            continue
        r = getattr(h, "radius", None)
        if target is not None and isinstance(r, (int, float)):
            tol = max(R_TOL_ABS, R_TOL_FRAC * max(abs(target), 1e-9))
            if abs(float(r) - target) > tol:
                continue
        elif target is not None:
            continue
        a = getattr(h, "axis", None)
        if hint.axis is not None and a is not None:
            if not _parallel(a.direction, hint.axis):
                continue
        out.append(h)
    return out


def _direction_vec(hint: BriefFeature, fallback: Vector3) -> Vector3:
    if hint.direction:
        sign = -1.0 if hint.direction.startswith("-") else 1.0
        return _AXIS_VEC[hint.direction[-1]] * sign
    if hint.axis:
        return _AXIS_VEC[hint.axis]
    return fallback


def _new_feature(part: Part, hint: BriefFeature, *, origin: Point3,
                 direction: Vector3, radius: float, through: bool | None,
                 depth: float | None, height: float | None,
                 axial_at: float, evidence: tuple = (),
                 source_view: str = "brief") -> Feature:
    kind = hint.kind
    target = _KIND_TO_TYPE[kind]
    ev = tuple(evidence)
    params: dict[str, Claim] = {
        "radius": mk_claim(float(radius), "user:brief:radius", Tier.USER, ev),
        "axial_at": mk_claim(float(axial_at), "user:brief:axial_at", Tier.USER, ev),
    }
    if kind == "hole":
        params["through"] = mk_claim(bool(through), "user:brief:through",
                                     Tier.USER, ev)
        if not through and depth is not None:
            params["depth"] = mk_claim(float(depth), "user:brief:depth",
                                       Tier.USER, ev)
    elif kind == "boss":
        params["height"] = mk_claim(float(height), "user:brief:height",
                                    Tier.USER, ev)
    f = Feature(
        id=part.next_id(),
        type=mk_claim(target, "user:brief:create", Tier.USER, ev),
        params=params,
        axis=mk_claim(Axis3(origin, direction.normalized()),
                      "user:brief:axis", Tier.USER, ev),
        placement=mk_claim(origin, "user:brief:position", Tier.USER, ev),
        source_view=source_view,
        evidence=list(ev),
    )
    part.add(f)
    return f


def _create_from_positions(part: Part, hint: BriefFeature, rep: Any,
                           rpt: BriefApplyReport, base: Feature | None) -> int:
    target = _KIND_TO_TYPE.get(hint.kind)
    if target not in (FeatureType.HOLE, FeatureType.BOSS):
        rpt.notes.append(
            f"brief：{hint.describe()} —— {hint.kind} 暂不支持自动新建"
            f"（只支持 hole/boss）")
        return 0
    radius = hint.target_radius
    if radius is None:
        rpt.notes.append(f"brief：{hint.describe()} 缺直径/半径 ⇒ 无法新建")
        return 0
    if hint.kind == "hole" and hint.through is None and hint.depth is None:
        rpt.notes.append(
            f"brief：{hint.describe()} 是孔但未给 through/depth ⇒ 无法新建"
            f"（深度没有依据，不按 0 起）")
        return 0
    if hint.kind == "boss" and hint.target_height is None:
        rpt.notes.append(f"brief：{hint.describe()} 是凸台但未给 height ⇒ 无法新建")
        return 0
    positions = hint.positions or ((hint.at,) if hint.at is not None else ())
    if not positions:
        rpt.notes.append(
            f"brief：{hint.describe()} 没有位置（at/positions），也没有匹配到"
            f"既有特征或圆提示 ⇒ 不新建（不猜位置）")
        return 0
    if hint.count > 1 and len(positions) == 1:
        rpt.notes.append(
            f"brief：{hint.describe()} 声明 {hint.count} 个但只给 1 个位置 ⇒ "
            f"只新建 1 个（其余无位置依据）")

    direction = _direction_vec(hint, _AXIS_VEC[hint.axis] if hint.axis
                               else Vector3(0.0, 0.0, 1.0))
    axis_name = _axis_name(direction)
    n = 0
    for p in positions:
        origin = Point3(*p)
        axial_at = hint.axial_at if hint.axial_at is not None else 0.0
        if hint.axial_at is None and axis_name is not None:
            # `at` 是孔口/凸台起点：轴原点就放在该点，沿轴坐标 0
            axial_at = 0.0
        f = _new_feature(
            part, hint, origin=origin, direction=direction, radius=radius,
            through=hint.through, depth=hint.depth, height=hint.target_height,
            axial_at=axial_at, source_view="brief")
        n += 1
        rpt.notes.append(
            f"brief：按位置新建 #{f.id} {hint.kind} Ø{_fmt(2 * radius)}"
            + (" 通" if hint.through else
               (f" 深{_fmt(hint.depth)}" if hint.depth is not None else ""))
            + f" @({p[0]:g},{p[1]:g},{p[2]:g})")
    rpt.created += n
    return n


def _create_from_hints(part: Part, hint: BriefFeature, corr: Any, rep: Any,
                       rpt: BriefApplyReport, base: Feature | None) -> int:
    target = _KIND_TO_TYPE.get(hint.kind)
    if target not in (FeatureType.HOLE, FeatureType.BOSS):
        return 0
    cands = _hint_candidates(corr, hint, part, rpt)
    if not cands:
        return 0
    # 给了位置就按位置排序，否则按出现顺序
    if hint.at is not None:
        p = Point3(*hint.at)
        cands.sort(key=lambda h: _point_to_axis(p, h.axis)
                   if getattr(h, "axis", None) is not None else 1e9)
    take = cands[:max(1, hint.count)]
    n = 0
    for h in take:
        a = getattr(h, "axis", None)
        if a is None:
            continue
        r = getattr(h, "radius", None)
        radius = hint.target_radius if hint.target_radius is not None else r
        if radius is None:
            continue
        direction = _direction_vec(hint, a.direction)
        axis_name = _axis_name(direction)
        span = getattr(h, "span", None)
        length = getattr(h, "length", None)
        through = hint.through
        depth = hint.depth
        if hint.kind == "hole" and through is None and depth is None:
            # 有圆提示但 brief 没说深/通 —— 仍然不建（深度无依据）
            rpt.notes.append(
                f"brief：{hint.describe()} 匹配到图上圆提示 r{_fmt(float(r))}，"
                f"但未给 through/depth ⇒ 仍不建")
            continue
        if hint.kind == "boss" and hint.target_height is None and length is None:
            rpt.notes.append(
                f"brief：{hint.describe()} 匹配到图上圆提示 r{_fmt(float(r))}，"
                f"但未给 height/轮廓对长度 ⇒ 仍不建")
            continue
        if depth is None and hint.kind == "hole" and through is False:
            depth = length
        if through is None and hint.kind == "hole":
            through = False
        axial_at = hint.axial_at
        if axial_at is None and span is not None:
            axial_at = float(span[0])
        if axial_at is None and through and axis_name is not None:
            rng = _base_range(base, axis_name)
            if rng is not None:
                axial_at = rng[0] if direction.dot(_AXIS_VEC[axis_name]) > 0 else rng[1]
        if axial_at is None:
            rpt.notes.append(
                f"brief：圆提示 r{_fmt(float(r))} 没有 span/位置 ⇒ 孔口无依据，不建")
            continue
        ev = tuple(getattr(getattr(h, "axis", None), "radius", None).evidence) \
            if getattr(getattr(h, "axis", None), "radius", None) is not None else ()
        view = ""
        try:
            for c in corr.cylinders():
                if c.mapping.value is h:
                    view = c.views[0] if c.views else ""
                    break
        except Exception:                      # noqa: BLE001
            pass
        f = _new_feature(
            part, hint, origin=a.origin, direction=direction, radius=float(radius),
            through=through, depth=depth, height=hint.target_height,
            axial_at=float(axial_at), evidence=ev, source_view=view or "brief")
        rpt.created += 1
        rpt.used_hints.append(h)
        n += 1
        rpt.notes.append(
            f"brief：按圆提示 r{_fmt(float(r))} 新建 #{f.id} {hint.kind} "
            f"Ø{_fmt(2 * float(radius))}"
            + (" 通" if through else
               (f" 深{_fmt(depth)}" if depth is not None else ""))
            + f"（轴线过 ({a.origin.x:.2f},{a.origin.y:.2f},{a.origin.z:.2f})）")
    return n


# ---- 收尾：brief 填上的参数对应疑问消解 ----

def _fully_settled(f: Feature) -> bool:
    claims = [f.type, *f.params.values(), f.placement]
    if f.axis is not None:
        claims.append(f.axis)
    if any(not c.is_settled or c.is_guessed or not c.has_basis for c in claims):
        return False
    if f.type.value == FeatureType.HOLE.value:
        if "through" not in f.params:
            return False
        if not bool(f.params["through"].value) and "depth" not in f.params:
            return False
    return True


_PARAM_REF = re.compile(r"#(\d+)\.(\w+)")


def _param_ready(f: Feature, name: str) -> bool:
    """单参数是否"已定 + 有依据"；`depth` 在通孔已定时本就不需要。"""
    c = f.params.get(name)
    if (c is not None and c.is_settled and c.has_basis
            and not c.is_guessed):
        return True
    if name == "depth":
        # 「#28.depth / #28.through」问的是一件事：深度还是通孔。brief 已把
        # through 定成 True ⇒ depth 根本不需要存在，不能拿它的缺席拦路
        t = f.params.get("through")
        return (t is not None and bool(t.value) and t.is_settled
                and t.has_basis and not t.is_guessed)
    return False


def _question_ready(q: Any, f: Feature) -> bool:
    """这条疑问涉及的那个参数（或整个特征）是否已有依据且无备选。

    疑问描述常带 ``#33.radius`` / ``#3.depth / #3.through`` 这种精确引用：
    只要求**它问的那个参数**已定，不要求整条特征都齐（#33 的 through 可能
    本来就不存在，不能因此让"半径标准值"的疑问永远挂着）。没有参数引用时
    才退回"整条特征已定"。
    """
    refs = [p for fid, p in _PARAM_REF.findall(q.detail)
            if int(fid) == int(f.id)]
    if refs:
        return all(_param_ready(f, name) for name in refs)
    return _fully_settled(f)


def _resolve_stale(part: Part, rep: Any, rpt: BriefApplyReport) -> None:
    qs = rep.questions
    for f in part.features:
        # `#3` 是 `#30` 的子串 —— 必须卡住数字边界，否则会拿 #30 的疑问
        # 去判 #3，或把 #30 的疑问按 #3 消解掉
        key = re.compile(rf"#{int(f.id)}(?!\d)")
        for q in list(qs.items):
            if q.kind not in (OpenQuestion.MISSING_DIMENSION,
                              OpenQuestion.AMBIGUOUS_FEATURE):
                continue
            if key.search(q.detail) is None:
                continue
            if not _question_ready(q, f):
                continue
            if qs.resolve(q, "用户 brief 已补齐", "user:brief"):
                rpt.resolved += 1


# ---- solve 之后的第二遍：撤销 brief 已确认值的标准值备选 ----

def confirm_brief(part: Part, rep: Any, brief: UserBrief | None) -> BriefApplyReport:
    """`solve` 之后把 brief 明确断言过的参数"定稿"。

    `apply_prior`（solve 内）会给**图上标注的非标准值**挂标准值备选并升
    `AMBIGUOUS_FEATURE` 疑问（#33 r21 vs R10 标准 20 就是这种）。用户 brief
    若已明写同一个值，这条歧义就有人拍板了 —— 值一致 ⇒ 撤备选、销疑问；
    值不一致 ⇒ 什么都不做（apply_prior 的疑问正是该留着问人的）。
    """
    rpt = BriefApplyReport()
    if brief is None:
        return rpt
    # 用户显式点名的疑问（关键词子串，大小写不敏感）：到这一步所有识别
    # 通道都已跑完，还把疑问挂着的就是图纸确实说不清的 —— 由用户拍板。
    # 只消解**已存在**的疑问，不会凭关键词造出"已解决"的假象。
    qs = rep.questions
    for pat in brief.dismiss:
        low = pat.lower()
        for q in list(qs.items):
            if low not in q.detail.lower():
                continue
            if qs.resolve(q, f"用户 brief 声明可忽略（含「{pat}」）",
                          "user:brief:dismiss"):
                rpt.resolved += 1
                rpt.notes.append(
                    f"brief：按用户声明忽略疑问「{q.detail[:60]}…」"
                    if len(q.detail) > 60 else
                    f"brief：按用户声明忽略疑问「{q.detail}」")
    for hint in brief.features:
        if hint.kind not in ("hole", "boss"):
            continue
        target_r = hint.target_radius
        pairs: list[tuple[str, float]] = []
        if target_r is not None:
            pairs.append(("radius", float(target_r)))
        if hint.depth is not None:
            pairs.append(("depth", float(hint.depth)))
        if hint.kind == "boss" and hint.target_height is not None:
            pairs.append(("height", float(hint.target_height)))
        if not pairs:
            continue
        for f in _candidates(part, hint):
            for name, value in pairs:
                c = f.params.get(name)
                if c is None or not isinstance(c.value, (int, float)):
                    continue
                tol = max(R_TOL_ABS, R_TOL_FRAC * max(abs(value), 1e-9))
                if abs(float(c.value) - value) > tol:
                    continue
                if not c.alternatives:
                    continue
                f.params[name] = replace(c, alternatives=())
                rpt.resolved += 1
                rpt.notes.append(
                    f"brief：#{f.id}.{name} = {float(c.value):g} 用户已确认 ⇒ "
                    f"撤销标准值备选 {list(c.alternatives)}")
    _resolve_stale(part, rep, rpt)
    return rpt


# ---- 入口 ----

def apply_brief(part: Part, rep: Any, brief: UserBrief | None, *,
                corr: Any = None, base: Feature | None = None) -> BriefApplyReport:
    """把 brief 落到 `part` 上。返回账本（含被消费的圆提示）。

    调用时机：所有识别通道跑完（`section_bores`/`axis_bore_scan` 之后）、
    `_resolve_questions` / `derive_through` / `solve` 之前。这样：
    * brief 新建的特征能被 `_resolve_questions` 看见（`no_feature` 需按
      `used_hints` 过滤）；
    * `derive_through` 会尊重 USER 级 `through`（见该函数）；
    * `solve` 不会把 USER 级参数当"纯猜"再报一遍。
    """
    rpt = BriefApplyReport()
    if brief is None:
        return rpt

    if brief.part_type:
        rpt.notes.append(f"brief：零件类型「{brief.part_type}」")
    if brief.main_view:
        rpt.notes.append(
            f"brief：主视图 {brief.main_view}（基体选择时优先，"
            f"若图纸轮廓更硬则图纸优先）")
    if brief.axis:
        rpt.notes.append(f"brief：主拉伸轴 {brief.axis}")
    if brief.symmetry:
        rpt.notes.append(f"brief：对称性 {', '.join(brief.symmetry)}（记录，未改几何）")
    for n in brief.notes:
        rpt.notes.append(f"brief：{n}")
    for d in brief.dismiss:
        rpt.notes.append(
            f"brief：声明可忽略含「{d}」的疑问（等全部识别通道跑完后生效）")
    for w in brief.warnings:
        rpt.notes.append(f"brief 警告：{w}")

    for hint in brief.features:
        cands = _candidates(part, hint)
        if cands:
            take = cands[:max(1, hint.count)] if hint.count > 1 else cands
            for f in take:
                _apply_hint(f, hint, rep, rpt)
                rpt.matched += 1
            if hint.count > 1 and len(cands) < hint.count:
                rpt.notes.append(
                    f"brief：{hint.describe()} —— 图纸只匹配到 {len(cands)} 个"
                    f"（声明 {hint.count} 个，差 {hint.count - len(cands)} 个"
                    f"可能没画/没读到）")
            continue
        # 没有既有特征：先看图上有没有同半径圆提示，再看 brief 自带的位置
        n = _create_from_hints(part, hint, corr, rep, rpt, base)
        if n == 0:
            _create_from_positions(part, hint, rep, rpt, base)

    _resolve_stale(part, rep, rpt)
    return rpt


__all__ = ["BriefApplyReport", "apply_brief", "confirm_brief"]

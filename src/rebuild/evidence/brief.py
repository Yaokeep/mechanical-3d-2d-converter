# -*- coding: utf-8 -*-
"""用户 brief —— 图纸之外的**第三路证据**（不是猜测，也不是图上标注）。

## 为什么需要这一层

`src/rebuild/` 的读图链只认图纸里能指认的东西。碰到下面三类信息，
它会按 §3 原则二**拒绝拍板**：

* 「这个圆是孔还是凸台」在单一视图里同形（20180425 的 23 个圆）；
* 半剖/简化画法省掉了孔壁轮廓，正交视图里没有可量取的深度
  （20180425 的 6×Ø14 深 9 + Ø9 通）；
* 图纸根本没画内部结构（只给了外形）。

这些信息并不总是"不存在"——它们可能在人脑子里、在装配关系里、
在加工工艺里。让用户在生成前用一段结构化文字说出来，比让识别器
从几何反推更便宜，也比发射器按默认值静默拍板更诚实。

## 优先级（CLAUDE.md 的约定）

    图纸标注 / 剖面 HATCH  >  投影读数  >  用户 brief  >  默认猜测

落到 `model.claim.Tier`：

    ANNOTATED(6) > CONVENTION(5) > DERIVED(4) > PROJECTION(3)
                 > USER(2) > PRIOR(1) > GUESS(0)

因此 brief **不会覆盖**图纸上读得出来的硬证据。两者冲突时保留图纸值，
并报一条 `OpenQuestion.BRIEF_CONFLICT`（拦路，交给人裁决）——不静默
覆盖，也不静默忽略。

## 格式

JSON 或 YAML 都可以；文件名后缀不限，按内容嗅探。最小例子::

    part_type: 气缸前盖
    axis: y
    features:
      - type: hole
        diameter: 14
        depth: 9
        count: 6
      - type: hole
        diameter: 9
        through: true
        count: 6
      - type: hole
        diameter: 38
        through: true
        at: [291.98, 0.0, 196.18]

字段别名见 `_FEATURE_KEYS` / `_TOP_KEYS`，中文键名也认（`孔` / `凸台` /
`直径` / `深度` / `通孔` / `数量` / `位置`）。解析器对**未知键只记警告、
不静默丢弃**（`UserBrief.warnings` 会进报告）；结构错误直接抛
`BriefError`——宁可让用户改一行 brief，也不要让一个打错的尺寸悄悄进模型。

本模块只依赖标准库（YAML 可选），跑默认 python 即可。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable


class BriefError(ValueError):
    """brief 结构错误（不是"字段没给"，而是给了但无法解释）。"""


#: 特征种类别名 → 规范名
_KINDS: dict[str, str] = {
    "hole": "hole", "孔": "hole", "圆孔": "hole", "通孔": "hole",
    "盲孔": "hole", "钻孔": "hole",
    "boss": "boss", "凸台": "boss", "圆柱": "boss", "凸柱": "boss",
    "pocket": "pocket", "腔": "pocket", "凹腔": "pocket", "内腔": "pocket",
    "slot": "slot", "槽": "slot", "凹槽": "slot",
    "base": "base", "基体": "base", "主体": "base",
    "revolve": "revolve", "回转": "revolve", "回转体": "revolve",
}

#: 顶层键别名 → 规范名
_TOP_KEYS: dict[str, str] = {
    "part_type": "part_type", "part": "part_type", "description": "part_type",
    "零件类型": "part_type", "零件": "part_type", "描述": "part_type",
    "main_view": "main_view", "base_view": "main_view", "view": "main_view",
    "主视图": "main_view", "视图": "main_view",
    "axis": "axis", "轴向": "axis", "轴": "axis", "拉伸轴": "axis",
    "symmetry": "symmetry", "对称": "symmetry", "对称性": "symmetry",
    "features": "features", "特征": "features",
    "notes": "notes", "note": "notes", "备注": "notes", "说明": "notes",
    "dismiss": "dismiss", "ignore": "dismiss", "忽略": "dismiss",
    "排除": "dismiss", "不拦": "dismiss",
    "source": "source", "来源": "source",
}

#: 特征键别名 → 规范名
_FEATURE_KEYS: dict[str, str] = {
    "type": "kind", "kind": "kind", "feature": "kind", "特征": "kind",
    "种类": "kind", "类型": "kind",
    "diameter": "diameter", "dia": "diameter", "d": "diameter",
    "phi": "diameter", "ø": "diameter", "Ø": "diameter",
    "直径": "diameter", "孔径": "diameter",
    "radius": "radius", "r": "radius", "半径": "radius",
    "depth": "depth", "深": "depth", "深度": "depth", "孔深": "depth",
    "height": "height", "h": "height", "高": "height", "高度": "height",
    "through": "through", "thru": "through", "通": "through",
    "通孔": "through", "是否通孔": "through",
    "count": "count", "n": "count", "数量": "count", "个数": "count",
    "axis": "axis", "轴向": "axis",
    "direction": "direction", "dir": "direction", "方向": "direction",
    "at": "at", "center": "at", "position": "at", "pos": "at",
    "位置": "at", "中心": "at",
    "match_at": "match_at", "match_position": "match_at",
    "定位": "match_at",
    "positions": "positions", "centers": "positions", "位置列表": "positions",
    "axial_at": "axial_at", "start": "axial_at", "孔口": "axial_at",
    "起点": "axial_at",
    "note": "note", "备注": "note", "说明": "note",
}

_NUM_RE = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)")


def _num(v: Any, what: str) -> float:
    """数字/数字字符串 → float。拒绝 bool（True 当 1 是静默错）。"""
    if isinstance(v, bool) or v is None:
        raise BriefError(f"{what} 需要数字，拿到 {v!r}")
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        m = _NUM_RE.search(v.replace("Ø", " ").replace("ø", " "))
        if m:
            return float(m.group(0))
    raise BriefError(f"{what} 需要数字，拿到 {v!r}")


def _opt_num(v: Any, what: str) -> float | None:
    return None if v is None else _num(v, what)


def _bool(v: Any, what: str) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in {"true", "yes", "y", "1", "是", "通", "通孔", "through"}:
            return True
        if s in {"false", "no", "n", "0", "否", "盲", "盲孔", "blind"}:
            return False
    raise BriefError(f"{what} 需要布尔值/是-否，拿到 {v!r}")


def _opt_bool(v: Any, what: str) -> bool | None:
    return None if v is None else _bool(v, what)


def _axis_of(v: Any, what: str) -> str | None:
    if v is None:
        return None
    s = str(v).strip().lower().replace("−", "-")
    if s in {"x", "y", "z"}:
        return s
    if len(s) == 2 and s[0] in "+-" and s[1] in "xyz":
        return s[1]
    raise BriefError(f"{what} 只认 x/y/z（可带 +/-），拿到 {v!r}")


def _direction_of(v: Any, what: str) -> str | None:
    if v is None:
        return None
    s = str(v).strip().lower().replace("−", "-")
    if s in {"x", "y", "z"}:
        return "+" + s
    s = s.replace(" ", "")
    if len(s) == 2 and s[0] in "+-" and s[1] in "xyz":
        return s
    # "正y" / "负y" 这类中文写法
    if s in {"正y", "正x", "正z"}:
        return "+" + s[-1]
    if s in {"负y", "负x", "负z"}:
        return "-" + s[-1]
    raise BriefError(f"{what} 只认 +x/-x/+y/-y/+z/-z，拿到 {v!r}")


def _point(v: Any, what: str) -> tuple[float, float, float] | None:
    if v is None:
        return None
    if isinstance(v, dict):
        try:
            return (float(v["x"]), float(v["y"]), float(v["z"]))
        except (KeyError, TypeError, ValueError):
            raise BriefError(f"{what} 需要 {{x,y,z}}，拿到 {v!r}") from None
    if isinstance(v, str):
        parts = [p for p in re.split(r"[,，\s]+", v.strip()) if p]
        if len(parts) == 3:
            return tuple(_num(p, what) for p in parts)  # type: ignore[return-value]
        raise BriefError(f"{what} 需要 3 个坐标，拿到 {v!r}")
    if isinstance(v, Iterable):
        parts = list(v)
        if len(parts) != 3:
            raise BriefError(f"{what} 需要 3 个坐标，拿到 {v!r}")
        return tuple(_num(p, what) for p in parts)  # type: ignore[return-value]
    raise BriefError(f"{what} 需要 3 个坐标，拿到 {v!r}")


def _count_of(v: Any, what: str) -> int:
    if v is None:
        return 1
    if isinstance(v, bool):
        raise BriefError(f"{what} 需要正整数，拿到 {v!r}")
    if isinstance(v, int):
        n = v
    elif isinstance(v, float) and v.is_integer():
        n = int(v)
    elif isinstance(v, str):
        m = re.search(r"\d+", v)
        if not m:
            raise BriefError(f"{what} 需要正整数，拿到 {v!r}")
        n = int(m.group(0))
    else:
        raise BriefError(f"{what} 需要正整数，拿到 {v!r}")
    if n < 1:
        raise BriefError(f"{what} 需要 ≥1，拿到 {n}")
    return n


@dataclass(frozen=True)
class BriefFeature:
    """用户对**一类**特征的声明。

    ``count`` 是"这类特征有几个"，不是"每个位置"。若 brief 只给一个
    ``at`` 而 ``count>1``，应用层会把它当"组描述"去匹配既有特征；
    要新建多个，请给 ``positions``。
    """

    kind: str
    count: int = 1
    diameter: float | None = None
    radius: float | None = None
    depth: float | None = None
    height: float | None = None
    through: bool | None = None
    axis: str | None = None
    direction: str | None = None
    at: tuple[float, float, float] | None = None
    #: 只用于**匹配既有特征**的位置（到轴线垂距）。与 ``at`` 的区别：
    #: ``at`` 同时把该点在轴上的投影落成轴向起点（``_apply_axial``）；
    #: ``match_at`` 不参与轴向起点 —— 问题清单/模板用它在同半径特征间
    #: 消歧，又不会悄悄改动孔的起始位置。
    match_at: tuple[float, float, float] | None = None
    positions: tuple[tuple[float, float, float], ...] = ()
    axial_at: float | None = None
    note: str = ""

    @property
    def target_radius(self) -> float | None:
        if self.radius is not None:
            return self.radius
        return None if self.diameter is None else self.diameter / 2.0

    @property
    def target_depth(self) -> float | None:
        return self.depth if self.depth is not None else self.height

    @property
    def target_height(self) -> float | None:
        return self.height if self.height is not None else self.depth

    def describe(self) -> str:
        bits = [f"{self.count}×{self.kind}"]
        r = self.target_radius
        if r is not None:
            bits.append(f"Ø{2 * r:g}")
        if self.through is True:
            bits.append("通")
        elif self.depth is not None:
            bits.append(f"深{self.depth:g}")
        elif self.height is not None:
            bits.append(f"高{self.height:g}")
        if self.axis:
            bits.append(f"轴{self.axis}")
        if self.direction:
            bits.append(f"向{self.direction}")
        if self.at is not None:
            bits.append("@" + ",".join(f"{c:g}" for c in self.at))
        if self.match_at is not None:
            bits.append("定位@" + ",".join(f"{c:g}" for c in self.match_at))
        if self.positions:
            bits.append(f"{len(self.positions)} 个位置")
        return " ".join(bits)

    def as_dict(self) -> dict:
        return {
            "kind": self.kind, "count": self.count,
            "diameter": self.diameter, "radius": self.radius,
            "depth": self.depth, "height": self.height,
            "through": self.through, "axis": self.axis,
            "direction": self.direction,
            "at": list(self.at) if self.at is not None else None,
            "match_at": (list(self.match_at)
                         if self.match_at is not None else None),
            "positions": [list(p) for p in self.positions],
            "axial_at": self.axial_at, "note": self.note,
        }


@dataclass(frozen=True)
class UserBrief:
    """一份完整的用户声明（零个或多个特征 + 全局提示）。"""

    part_type: str = ""
    main_view: str = ""
    axis: str | None = None
    symmetry: tuple[str, ...] = ()
    features: tuple[BriefFeature, ...] = ()
    notes: tuple[str, ...] = ()
    #: 要用户拍板的**疑问关键词**（子串匹配，大小写不敏感）：所有识别通道
    #: 跑完后仍挂着、且描述里含这些关键词的疑问被消解。用在"图上那几条
    #: 中心线是绘图辅助线""某个提示不是特征"这类图纸自己说不清的事上；
    #: 每条消解都记 method=``user:brief:dismiss``，报告里可追。
    dismiss: tuple[str, ...] = ()
    source: str = "<user>"
    warnings: tuple[str, ...] = ()

    def describe(self) -> str:
        lines = [f"用户 brief（{self.source}）："]
        if self.part_type:
            lines.append(f"  零件类型 {self.part_type}")
        if self.axis:
            lines.append(f"  主拉伸轴 {self.axis}")
        if self.main_view:
            lines.append(f"  主视图 {self.main_view}")
        if self.symmetry:
            lines.append(f"  对称 {', '.join(self.symmetry)}")
        for i, f in enumerate(self.features, 1):
            lines.append(f"  [{i}] {f.describe()}"
                         + (f" —— {f.note}" if f.note else ""))
        for n in self.notes:
            lines.append(f"  备注 {n}")
        for d in self.dismiss:
            lines.append(f"  忽略疑问（含「{d}」）")
        for w in self.warnings:
            lines.append(f"  ⚠ {w}")
        return "\n".join(lines)

    def as_dict(self) -> dict:
        return {
            "source": self.source,
            "part_type": self.part_type,
            "main_view": self.main_view,
            "axis": self.axis,
            "symmetry": list(self.symmetry),
            "features": [f.as_dict() for f in self.features],
            "notes": list(self.notes),
            "dismiss": list(self.dismiss),
            "warnings": list(self.warnings),
        }


def _feature_from_dict(raw: Any, where: str,
                       warnings: list[str]) -> BriefFeature:
    if not isinstance(raw, dict):
        raise BriefError(f"{where} 需要映射（type/diameter/...），拿到 {type(raw).__name__}")
    norm: dict[str, Any] = {}
    for k, v in raw.items():
        key = _FEATURE_KEYS.get(str(k).strip().lower(), None)
        if key is None:
            warnings.append(f"{where} 未知字段 {k!r}（已忽略）")
            continue
        if key in norm and norm[key] != v:
            warnings.append(f"{where} 字段 {k!r} 与前面的值冲突，取后者")
        norm[key] = v

    if "kind" not in norm:
        raise BriefError(f"{where} 缺 type（hole/boss/pocket/slot）")
    kind_raw = str(norm["kind"]).strip().lower()
    kind = _KINDS.get(kind_raw)
    if kind is None:
        raise BriefError(
            f"{where} 未知特征种类 {norm['kind']!r}（可用：{', '.join(sorted(set(_KINDS.values())))}）")

    radius = _opt_num(norm.get("radius"), f"{where}.radius")
    diameter = _opt_num(norm.get("diameter"), f"{where}.diameter")
    if radius is not None and diameter is not None:
        if abs(radius * 2.0 - diameter) > 1e-6:
            raise BriefError(
                f"{where} 同时给了 radius={radius:g} 与 diameter={diameter:g}，"
                f"二者不一致（直径应为 {2 * radius:g}）")
    if radius is None and diameter is not None:
        radius = diameter / 2.0

    depth = _opt_num(norm.get("depth"), f"{where}.depth")
    height = _opt_num(norm.get("height"), f"{where}.height")
    # `h` 这类别名按种类落位：孔 → 深，凸台 → 高
    if kind == "hole" and depth is None and height is not None:
        depth, height = height, None
    elif kind == "boss" and height is None and depth is not None:
        height, depth = depth, None
    elif kind in {"hole", "boss"} and depth is not None and height is not None:
        warnings.append(f"{where} 同时给了 depth 与 height，按 {kind} 取其一")
        if kind == "hole":
            height = None
        else:
            depth = None

    axis = _axis_of(norm.get("axis"), f"{where}.axis")
    direction = _direction_of(norm.get("direction"), f"{where}.direction")
    if axis is None and direction is not None:
        axis = direction[-1]
    elif axis is not None and direction is not None and direction[-1] != axis:
        warnings.append(f"{where}.direction={direction} 与 axis={axis} 不一致，取 axis")

    at = _point(norm.get("at"), f"{where}.at")
    match_at = _point(norm.get("match_at"), f"{where}.match_at")
    raw_positions = norm.get("positions")
    positions: tuple[tuple[float, float, float], ...] = ()
    if raw_positions is not None:
        if not isinstance(raw_positions, Iterable) or isinstance(raw_positions, str):
            raise BriefError(f"{where}.positions 需要位置列表")
        pts = []
        for i, p in enumerate(raw_positions, 1):
            pt = _point(p, f"{where}.positions[{i}]")
            assert pt is not None
            pts.append(pt)
        positions = tuple(pts)

    count = _count_of(norm.get("count"), f"{where}.count")
    if positions and count > 1 and len(positions) != count:
        warnings.append(
            f"{where} count={count} 但 positions 给了 {len(positions)} 个 —— "
            f"按 positions 的实际个数建")
    if count > 1 and not positions and at is not None:
        warnings.append(
            f"{where} count={count} 但只给了一个 at —— 该声明按组匹配既有特征；"
            f"要新建多个请用 positions 列表")

    through = _opt_bool(norm.get("through"), f"{where}.through")
    if kind == "hole":
        if through is None and depth is None:
            warnings.append(f"{where} 是孔但 through/depth 都没给 —— 深度仍待定")
        if through is True and depth is not None:
            warnings.append(f"{where} through=true 与 depth 同时给，发射时按通孔（depth 忽略）")

    note = str(norm.get("note", "")).strip()
    return BriefFeature(
        kind=kind, count=count,
        diameter=diameter, radius=radius,
        depth=depth, height=height, through=through,
        axis=axis, direction=direction, at=at, match_at=match_at,
        positions=positions,
        axial_at=_opt_num(norm.get("axial_at"), f"{where}.axial_at"),
        note=note,
    )


def parse_brief(obj: Any, *, source: str = "<user>") -> UserBrief:
    """把已反序列化的对象（dict/list/str）解析成 `UserBrief`。

    * ``list``  → 当作 ``{"features": [...]}``（最省事的写法）
    * ``str``   → 当作一条自由备注（纯文本 brief 也能用）
    * ``dict``  → 标准结构
    """
    if isinstance(obj, str):
        return UserBrief(notes=(obj.strip(),), source=source)
    if isinstance(obj, list):
        obj = {"features": obj}
    if not isinstance(obj, dict):
        raise BriefError(f"brief 顶层需要映射/列表/文本，拿到 {type(obj).__name__}")

    warnings: list[str] = []
    norm: dict[str, Any] = {}
    for k, v in obj.items():
        key = _TOP_KEYS.get(str(k).strip().lower(), None)
        if key is None:
            warnings.append(f"未知顶层字段 {k!r}（已忽略）")
            continue
        norm[key] = v

    part_type = str(norm.get("part_type", "") or "").strip()
    main_view = str(norm.get("main_view", "") or "").strip()
    axis = _axis_of(norm.get("axis"), "axis")

    sym_raw = norm.get("symmetry", ())
    if sym_raw is None:
        symmetry: tuple[str, ...] = ()
    elif isinstance(sym_raw, str):
        symmetry = tuple(s.strip() for s in re.split(r"[,，\s]+", sym_raw) if s.strip())
    elif isinstance(sym_raw, Iterable):
        symmetry = tuple(str(s).strip() for s in sym_raw if str(s).strip())
    else:
        raise BriefError(f"symmetry 需要字符串或列表，拿到 {sym_raw!r}")

    raw_features = norm.get("features", ())
    if raw_features is None:
        raw_features = ()
    if isinstance(raw_features, dict):
        raw_features = [raw_features]
    if not isinstance(raw_features, Iterable) or isinstance(raw_features, str):
        raise BriefError("features 需要列表（每项一个映射）")
    features = tuple(
        _feature_from_dict(f, f"features[{i}]", warnings)
        for i, f in enumerate(raw_features, 1))

    notes_raw = norm.get("notes", ())
    if isinstance(notes_raw, str):
        notes = (notes_raw.strip(),) if notes_raw.strip() else ()
    elif isinstance(notes_raw, Iterable):
        notes = tuple(str(n).strip() for n in notes_raw if str(n).strip())
    else:
        notes = (str(notes_raw),)

    dis_raw = norm.get("dismiss", ())
    if isinstance(dis_raw, str):
        dismiss = (dis_raw.strip(),) if dis_raw.strip() else ()
    elif isinstance(dis_raw, Iterable):
        dismiss = tuple(str(n).strip() for n in dis_raw if str(n).strip())
    else:
        dismiss = (str(dis_raw),)

    src = str(norm.get("source", "") or source)
    return UserBrief(
        part_type=part_type, main_view=main_view, axis=axis,
        symmetry=symmetry, features=features, notes=notes, dismiss=dismiss,
        source=src, warnings=tuple(warnings),
    )


def _load_yaml(text: str) -> Any:
    try:
        import yaml  # type: ignore[import-not-found]
    except Exception as e:                                  # noqa: BLE001
        raise BriefError(
            "brief 不是 JSON，且当前解释器没有 PyYAML —— 请把 brief 写成 "
            "JSON（.json），或在 cad-occt / 默认 python 环境安装 PyYAML") from e
    return yaml.safe_load(text)


def load_brief(path: str | Path) -> UserBrief:
    """从文件读 brief。按内容嗅探 JSON / YAML / 纯文本。"""
    p = Path(path)
    if not p.exists():
        raise BriefError(f"brief 文件不存在：{p}")
    text = p.read_text(encoding="utf-8-sig")
    stripped = text.lstrip()
    if not stripped:
        raise BriefError(f"brief 文件是空的：{p}")
    if stripped[0] in "[{":
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as e:
            raise BriefError(f"brief JSON 解析失败（{p}）：{e}") from e
    else:
        try:
            obj = _load_yaml(text)
        except BriefError:
            raise
        except Exception as e:                              # noqa: BLE001
            raise BriefError(f"brief YAML 解析失败（{p}）：{e}") from e
        if obj is None:
            raise BriefError(f"brief 文件没有有效内容：{p}")
    return parse_brief(obj, source=str(p))


def coerce_brief(brief: Any) -> UserBrief | None:
    """把 pipeline/CLI 的入参统一成 `UserBrief`。

    ``None`` / ``UserBrief`` / 路径字符串 / dict / list / 纯文本 都接受。
    `str` 的歧义（路径 vs 纯文本）按"文件存在就当路径"处理。
    """
    if brief is None or isinstance(brief, UserBrief):
        return brief
    if isinstance(brief, (str, Path)):
        s = str(brief)
        if Path(s).exists():
            return load_brief(s)
        return parse_brief(s, source="<inline>")
    return parse_brief(brief)


__all__ = [
    "BriefError", "BriefFeature", "UserBrief", "coerce_brief", "load_brief",
    "parse_brief",
]

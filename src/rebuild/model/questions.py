# -*- coding: utf-8 -*-
"""待确认项（ARCHITECTURE §2 目标 4「知道什么时候该拒绝」）。

**这一层不是错误日志，是产品输出。** 一个"图上确实没有这个信息"的结论
和"我算出来了"同样有价值 —— 旧管线的问题是它把两者都当成成功
（见 CLAUDE.md：卷尺模型 X=178 Y=2 Z=14 后强制 Z 拉伸 ×2.90 仍报"重建成功"）。

单独成模块而不是塞在 feature_tree 里：视图定性、约定识别、覆盖率检查
都要产出待确认项，让它们反过来依赖特征树是错的依赖方向。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .ids import EvidenceRef


class OpenQuestion(StrEnum):
    """欠定项的种类 —— 报告里要明确告诉用户"缺什么"。"""

    MISSING_DIMENSION = "缺尺寸标注"
    MISSING_SECTION_POS = "缺剖切位置"
    AMBIGUOUS_FEATURE = "特征歧义未消解"    # value 与 alternatives 并存
    AMBIGUOUS_VIEW = "视图歧义未消解"        # 同上，但落点是视图定性
    MISSING_VIEW = "缺视图"
    UNREADABLE_NOTE = "标注无法解析"
    UNKNOWN_PROJECTION = "投影制未确定"      # 第一角/第三角判不出
    #: 标注里的坐标与图面几何**不同源**（差镜像/坐标系不一致）——
    #: 不是"缺信息"，是两路证据互相矛盾，必须报出来而不是悄悄选一路
    INCONSISTENT_FRAME = "标注坐标系与图面不一致"
    #: **发射后自检**：建出来的模型在某个轴上的尺寸超出图纸视图跨度能解释的
    #: 范围（P1-C）。图纸说"哪儿都没这么宽"，模型却长出来了 —— 多半是
    #: 凸台/槽（多料/少料）角色读反，或基体拉伸方向选错。与 INCONSISTENT_FRAME
    #: 的分工：后者是**两路图纸证据**打架，这一条是**模型与图纸**打架
    INCONSISTENT_EXTENT = "发射尺寸与图纸跨度矛盾"
    #: **用户 brief 与图纸读数冲突**：brief 是低优先级证据（PROJECTION >
    #: USER > PRIOR），当它与投影/标注级读数数值不符时**保留图纸值**，
    #: 但必须报出来让人裁决 —— 不静默覆盖，也不静默忽略。
    BRIEF_CONFLICT = "用户 brief 与图纸冲突"
    #: 断裂视图（波浪线处断开）—— 该视图沿某方向的坐标**在图纸上就不存在**，
    #: 拿它当完整视图会把尺寸算错且毫无提示（旧管线完全没有这个概念）
    BROKEN_VIEW = "断裂视图（该向尺寸不可用）"
    UNKNOWN_VIEW = "视图未定性"
    #: 弧不是圆：多段弧的未画部分过半落在视图轮廓之外 ⇒ 判为拱形/型面外缘，
    #: 不按整圆柱读（见 correspondence._profile_arc）。**非拦路**——它说明
    #: "这块形状还没读出来"（少建一个特征），不会把已有特征建错；拦路的
    #: 定义见 pipeline.RebuildResult.blocking
    UNRECOGNIZED_PROFILE = "轮廓弧未识别为特征"
    OUT_OF_DOMAIN = "超出解释域"             # 自由曲面等（§12）


#: 必须由人来定的疑问（`pipeline.RebuildResult.blocking` 的唯一口径）。
#: 放在这里而不是 pipeline：问题清单/客户问答导出也要用它，避免反向依赖。
BLOCKING_KINDS: tuple[OpenQuestion, ...] = (
    OpenQuestion.AMBIGUOUS_FEATURE,
    OpenQuestion.MISSING_DIMENSION,
    OpenQuestion.INCONSISTENT_FRAME,
    OpenQuestion.OUT_OF_DOMAIN,
    OpenQuestion.INCONSISTENT_EXTENT,
    OpenQuestion.BRIEF_CONFLICT,
)

#: 客户凭零件描述就能回答的疑问种类；其余默认归工程师。
_CUSTOMER_KINDS = frozenset({OpenQuestion.MISSING_DIMENSION,
                             OpenQuestion.AMBIGUOUS_FEATURE})
#: detail 里出现这些词，才认为客户答得上来（孔/槽/凸台/尺寸类）。
_CUSTOMER_HINTS = ("孔", "槽", "凸台", "凹", "深", "厚", "直径", "半径",
                   "通", "沉", "台阶")
#: 出现这些词说明问的是读图/制图口径，不是零件长什么样 —— 留给工程师。
_ENGINEER_HINTS = ("投影制", "视图未定", "中心线", "轮廓环", "包围盒",
                   "剖切位置", "断裂视图", "坐标系", "轮廓弧")


@dataclass
class Question:
    """一个具体的"待确认"条目。

    ``candidates`` 是**还没排除掉的可能性**（如侧视图是左视图还是右视图）——
    有了它，人只需要回答一个问题，而不是重新看一遍图。
    """

    kind: OpenQuestion
    detail: str
    view: str = ""
    evidence: tuple[EvidenceRef, ...] = ()
    candidates: tuple[Any, ...] = ()

    def __str__(self) -> str:
        loc = f"[{self.view}] " if self.view else ""
        s = f"{loc}{self.kind.value}: {self.detail}"
        if self.candidates:
            s += f"（候选：{' / '.join(str(c) for c in self.candidates)}）"
        return s

    @property
    def qid(self) -> str:
        """稳定疑问 ID：``kind|view|detail`` 的内容哈希，与产生顺序无关。

        只用于问题清单/回答文件的对应。detail 文本一变 ID 就变 —— 这是
        有意的：旧回答不该悄悄套到新描述上（见 `questionnaire.py`）。
        """
        raw = f"{self.kind.value}|{self.view}|{self.detail}"
        return "Q" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]

    @property
    def audience(self) -> str:
        """``"customer"`` = 客户凭零件描述就能答；``"engineer"`` = 需要读图知识。

        这是**启发式**，不是硬契约：只用于把问题清单分成两栏，答错栏
        不会改变任何识别行为。
        """
        if self.kind not in _CUSTOMER_KINDS:
            return "engineer"
        if any(h in self.detail for h in _ENGINEER_HINTS):
            return "engineer"
        if any(h in self.detail for h in _CUSTOMER_HINTS):
            return "customer"
        return "engineer"

    @property
    def blocking(self) -> bool:
        """是否拦路（与 `RebuildResult.blocking()` 同一口径）。"""
        return self.kind in BLOCKING_KINDS


@dataclass
class Answer:
    """一条疑问的裁决 —— ``answer`` 是选中的候选（或新的结论）。

    ``by`` 记录**谁做的裁决**（如 ``"revolve:1V0"``）。这个字段不是装饰：
    报告里"这条疑问是谁解的"决定了它的可信度，也让人能顺藤摸到裁决逻辑。
    """

    question: Question
    answer: Any
    by: str = ""

    def __str__(self) -> str:
        return f"{self.question} ⇒ {self.answer}（by {self.by}）"


@dataclass
class QuestionList:
    """待确认项集合 —— 带去重，避免多路推理各报一遍。

    ``resolved`` 是**已裁决**的条目：疑问在后续推理里被新证据消解后，
    不删条目（删了就没人能回答"你当时怎么想的"），而是移到已裁决区并
    记下答案与裁决者。``blocking()`` 之类的下游查询只看未裁决的那部分。
    """

    items: list[Question] = field(default_factory=list)
    resolved: list[Answer] = field(default_factory=list)

    def add(self, q: Question) -> Question:
        for old in self.items:
            if old.kind == q.kind and old.view == q.view and old.detail == q.detail:
                return old
        self.items.append(q)
        return q

    def extend(self, qs: list[Question]) -> None:
        for q in qs:
            self.add(q)

    def by_kind(self, kind: OpenQuestion) -> list[Question]:
        """**未裁决**的指定种类疑问（已裁决的不会再拦路）。"""
        return [q for q in self.items if q.kind == kind]

    def find(self, kind: OpenQuestion, view: str = "", *,
             detail_contains: str = "") -> list[Question]:
        """按种类/视图/描述子串找**未裁决**的疑问（消解端的检索入口）。"""
        out = []
        for q in self.items:
            if q.kind != kind:
                continue
            if view and q.view != view:
                continue
            if detail_contains and detail_contains not in q.detail:
                continue
            out.append(q)
        return out

    def resolve(self, q: Question, answer: Any, by: str = "") -> bool:
        """裁决一条疑问：移出待办、记入 ``resolved``。返回是否命中。"""
        if q not in self.items:
            return False
        self.items.remove(q)
        self.resolved.append(Answer(q, answer, by))
        return True

    def __len__(self) -> int:
        return len(self.items)

    def __iter__(self):
        return iter(self.items)

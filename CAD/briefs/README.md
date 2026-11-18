# CAD/briefs — 用户 brief 与客户问答工作流

`--brief` 是"客户简单回答几个问题来确认模型"的落地通道：把图纸读不出的
信息（孔深 / 孔还是凸台 / 哪条中心线是绘图辅助线…）作为 `Tier.USER`
证据交给重建，而不是让识别器猜。

**优先级**：`USER` 低于图纸硬读数（`ANNOTATED` / `CONVENTION` /
`DERIVED` / `PROJECTION`）、高于先验与猜测。客户说法与图纸冲突时报
`BRIEF_CONFLICT`（拦路，**保留图纸值**），不会静默覆盖。

## 五步工作流

1. 先跑一次不带 brief 的重建，同时导出疑问清单与模板：

   ```bash
   python -m src.rebuild.rebuild 图纸.dxf \
       --questions out/questions.json \
       --brief-template out/brief_template.json
   ```

   - `questions.json`：全部疑问（`qid` / `kind` / `view` / `detail` /
     `candidates` / `audience` / `blocking`）。`audience: engineer` 的留给
     工程师，`customer` 的可以发给客户。
   - `brief_template.json`：只含**客户可答且能映射到具体特征 `#id`** 的
     条目；已按图纸硬读数预填（直径 / 轴向 / 深度…），**未预填的字段
     就是需要客户回答的问题**。每条的 `note` 带原疑问 `qid`，可回查
     `questions.json`。
   - 模板本身是合法 brief，`parse_brief` 能直接读回（selftest P4 守着）。

2. 把 `brief_template.json` 发给客户，只回答未预填字段：

   | 字段 | 含义 | 示例 |
   |---|---|---|
   | `depth` | 孔深（mm） | `"depth": 9` |
   | `through` | 通孔 | `"through": true` |
   | `type` | 角色改判 | `"hole"` → `"boss"` |
   | `count` | 这类特征有几个 | `"count": 4` |
   | `positions` | 逐件位置 | `[[x,y,z], ...]` |

   **不要改 `match_at`**：它只用于把答案对回既有特征（同半径消歧），
   不参与几何。模板位置必须用它而不是 `at`——`at` 会同时把该点的
   轴向投影写成孔的起点，盲孔会被静默挪到 0。

3. 把填好的 JSON 交回重建：

   ```bash
   python -m src.rebuild.rebuild 图纸.dxf \
       --brief out/brief_template.json --step out.step
   ```

4. 看账本：`用户 brief：匹配 N 个既有特征、新建 M 个、冲突 K 项、
   消解疑问 R 项`，以及剩余「待确认 / 拦路」数。出现 `BRIEF_CONFLICT`
   说明客户说法与图纸硬读数冲突，需要人工确认哪边错（程序保留图纸值）。

5. 回归：改 brief 通道后跑 `python -m src.rebuild.selftest`（577 项）与
   `$PY run_rebuild_acceptance.py`（OCC 表 9 绿）；**不带 brief 时所有
   靶子结果必须逐位不变**（brief 通道不参与任何决策）。

## 手写 brief 的格式

JSON / YAML / 纯文本均可，键名支持中文别名（`类型` / `直径` / `数量` /
`深` / `通` / `忽略`…），`Ø14`、`深9` 这类写法都能读。

```yaml
part_type: 气缸前盖
dismiss:
  - "V0 的中心线定出一条 3D 轴"     # 关键词消解疑问（绘图辅助线）
features:
  - type: hole
    d: 17          # 直径（也可用 radius）
    count: 4
    depth: 2
  - type: hole
    d: 11
    count: 4
    through: true
```

完整示例见 `20180425.yaml`（20180425 气缸前盖：拦路 50→0、体积
419,733.70→435,567.32、与基线交集 100%/缺失 0）。

常用定位字段：

| 字段 | 作用 |
|---|---|
| `at` | 特征位置，**同时**把轴向投影作为孔起点（新建特征时用） |
| `match_at` | 只匹配既有特征的位置，不改轴向起点（模板用这个） |
| `positions` | 多个位置（组描述） |
| `axial_at` | 显式轴向起点 / 孔口 |
| `direction` | `+y` / `-y` 等，盲孔从哪端钻 |

## 环境

`cad-occt` 自 2026-11-18 起已装 PyYAML 6.0.3，`--brief *.yaml` 可直接用。
旧环境没有 PyYAML 时：先用默认 python 读 YAML → `load_brief(...).as_dict()`
存成 JSON，再交给 cad-occt。

# 机械三维二维图互转

> Mechanical 3D-2D CAD Converter

机械工程 **三维模型 ↔ 二维工程图** 双向互转桌面工具。

## 功能特性

- 🔄 **3D → 2D 投影**：标准三视图（正视图 / 俯视图 / 右侧视图）、等轴测图、剖面图、HLR 消隐
- 🔧 **2D → 3D 重建**：从 DXF 草图拉伸（Extrude）/ 旋转（Revolve）生成 3D 实体
- 👁️ **交互式可视化**：3D 模型旋转/缩放/平移（PythonOCC），2D 工程图多视图布局（QGraphicsView）
- 📐 **自动标注**：线性尺寸、半径、直径自动生成
- 📁 **多格式支持**：STEP (AP203/214)、IGES (5.1/5.3)、STL (ASCII/Binary)、DXF、BREP

## 技术栈

| 组件 | 技术 |
|------|------|
| GUI 框架 | PyQt6 |
| CAD 内核 | OpenCASCADE Technology 7.7 (PythonOCC) |
| DXF 读写 | ezdxf |
| 数值计算 | NumPy |
| 日志 | Loguru |

## 环境要求

- Python 3.10+
- Windows 10+ / Linux (Ubuntu 20.04+) / macOS 12+
- **pythonocc-core** 建议通过 conda-forge 安装

## 快速开始

### 1. 创建虚拟环境

```bash
# 使用 conda（推荐，Windows 下更稳定）
conda create -n cad-converter python=3.11
conda activate cad-converter
conda install -c conda-forge pythonocc-core=7.7.2

# 安装其他依赖
pip install -r requirements.txt
```

### 2. 启动应用

```bash
python main.py
```

### 3. 基本操作

1. **打开 3D 模型**：`文件 → 打开模型` 选择 STEP/IGES/STL 文件
2. **生成工程图**：`3D→2D 投影 → 生成三视图` 自动生成 2D 工程图
3. **2D 转 3D**：`2D→3D 重建 → 拉伸建模` 导入 DXF 草图并拉伸为 3D 实体
4. **导出**：`文件 → 导出` 选择目标格式（STEP/IGES/STL/DXF）

> GUI 需要 PyQt6（见「环境要求」）。当前的转换主线走根目录命令行脚本，
> 不依赖 PyQt6，见下一节。

### 4. 命令行与一键验证

```bash
# 图纸 → STEP / SW（加 --no-sw 只出 STEP，不拉起 SolidWorks）
python dxf_to_3d_general.py CAD/test_simple/block_3view.dxf out.sldprt --no-sw

# STEP → 三视图 + 剖面图 DXF
python model_to_drawing.py model.step drawing.dxf

# 一键验收：重建框架 selftest + 验收表（OCC 表 9 绿）+ 简单回归（6/6）
# 用 cad-occt 的解释器启动；脚本会自动把它的 Library/bin 加进 PATH
python verify_all.py            # 加 --sw 跑 SW 表，--yz 跑 YZYX 无基准验收
```

开发约定与逐版本根因见 `CLAUDE.md` 与 `docs/CHANGELOG.md`。

## 项目结构

```
机械三维二维图互转/
├── main.py                     # 应用入口
├── requirements.txt            # Python 依赖
├── README.md
├── src/
│   ├── app.py                  # QApplication 初始化
│   ├── gui/                    # GUI 层
│   │   ├── main_window.py      # 主窗口
│   │   ├── view3d/             # 3D 视图（PythonOCC 渲染）
│   │   ├── view2d/             # 2D 工程图视图（QGraphicsView）
│   │   ├── dock_widgets/       # 可停靠面板（项目树/属性/控制台）
│   │   └── dialogs/            # 对话框（导入/导出/建模）
│   ├── core/                   # 核心逻辑层（与 GUI 解耦）
│   │   ├── model/              # 数据模型（Document / ShapeNode / ProjectionData）
│   │   ├── io/                 # 文件导入/导出（STEP / IGES / STL / DXF）
│   │   ├── projection/         # 3D→2D 投影引擎（HLR / 三视图 / 轴测图 / 剖面图）
│   │   ├── reconstruction/     # 2D→3D 重建引擎（线框 / 面 / 拉伸 / 旋转，已过时待删）
│   │   └── annotation/         # 自动尺寸标注引擎
│   ├── rebuild/                # 新框架：图纸理解 → 特征树 → 发射（当前主线，
│   │                           #   证据/视图/约定/特征/验证/发射六层，见 docs/ARCHITECTURE.md）
│   └── utils/                  # 工具模块（配置 / 日志 / 线程 / 单位换算）
├── resources/
│   └── styles/                 # QSS 主题（亮色 / 暗色）
└── tests/                      # 测试
```

## 开发路线图

当前版本 **v0.6.25**（详细进度以 `CLAUDE.md` 和 git log 为准）：

- [x] v0.1.0 — 项目脚手架（目录结构、GUI 骨架）
- [x] v0.2.0~v0.5.9 — SolidWorks COM 自动化、DXF→SW 全流程建模、
      DXF→3D 通用转换器（CSG 体积求交 + P0 内部特征 + P1 投影验证 +
      P2 注解驱动 + 三视图分离）
- [x] v0.6.0~v0.6.5 — P3 复杂图纸健壮性（reducer 263 边靶子）与
      闭环验证链驱动的精度修复（PF60K 法兰盘体积偏差 10,355 → 2,812，
      凸台/键槽/安装孔/锥面过渡逐一还原，回归套件 6/6）
- [x] v0.6.6~v0.6.13 — SW 原生特征模型（`dxf_to_sw_features.py`，18 特征
      全成）与闭环验证链工具修复（`model_to_drawing` 线型 bug、
      `compare_models` 重写），PF60K 体积偏差收敛至 <0.1%；bracket angker
      闭环验证驱动的棱柱居中量可信度门控（v0.6.12）；隐藏整圆解析
      宽容化——旧图纸显式 HIDDEN 线型圆不再被跳（v0.6.13）
- [x] v0.6.14 — bracket 闭环三特征修复（槽端通顶竖槽 + R12/R9 反向刀 +
      Y 孔 R12−R9 信号 + Cut(compound) 静默失败根因）
- [x] v0.6.15 — 多视图 + 剖面图识别重建：剖面视图作为形状约束棱柱与
      标准棱柱求交（`_build_section_prism`），出图侧自动结构分析追加
      剖面图（`section_view.py` + `model_to_drawing.py` 完整图纸）
- [x] v0.6.16 — 剖面图纸重建弧端方形 + Y 孔缺失修复：竖线带二次归带
      （x 聚簇 ±2.5 + y 并集）修复融合投影拆散的竖线段被 0.8×视图高
      过滤 → 深槽刀组（R12/R9 弧端反向刀 + Y 孔 r3）在剖面图纸失配；
      剖面图纸重建 201,112 → 199,267（+4.75% → +3.79%）
- [x] v0.6.17 — 臂端槽端圆形根因修复：`_weld_ring_vertices` 微段链
      端点保护（并查集传递合并曾把 HLR 圆环微折线链焊成一点 → 链边
      零长被跳 → FixConnected 斜线补接，轮廓 Y[−4,7] 不对称收窄）；
      深槽刀组按基准截面实测重构（全高通槽盒去楔形盖、锥台带反刀、
      反刀盒左界对准凸台右缘 83.72、Common 先裁剪防 Cut 卡死、
      深槽激活跳过 UnifySameDomain 防共面卡死）；`compare_models.py`
      加 `--split-axis` 按 x/y 段拆分；剖面图纸净差 +7,105（+3.70%）
      多余 8,836 / 缺失 1,730（臂端 x[165,166]/[167,168] 与基准 0/0
      完全一致）；三视图 −520（−0.27%）多余 1,499 / 缺失 1,989；
      简单回归 6/6
- [x] v0.6.18 — 用户 viewer 标记三缺陷根因修复：跑道槽端头方形
      （矩形腔刀 x 越界切掉 R6 半圆刀外侧弧角，腔盒收窄到两圆心之间
      [−82,−32]，端头弧面由半圆刀接管）；侧边 0.1mm 薄壁未分开
      （深槽刀左界 +0.1 → −0.1）；挂耳处全高怪棱（旧锥台反刀线性
      R12→R9 中段比真弧细 0.83~1.2 + 保护盒左面 83.72 定死大于凸台面 +
      球台整体缺失，重写为臂环盘 revolve+球台+弦棱+腹板五保护体切割链）；
      剖面图纸净差 +7,307.69（+3.81%），修复前旧代码 +7,104.99 与
      v0.6.17 历史基线逐位一致（净 +202.7 = 修复净加材料效应非回归）；
      简单回归 6/6
- [x] v0.6.19 — 两处独立修复：
      ① 删除"坐标归一化"（v0.5.4 起的 `Fix 1`）——该块假设「模型应以
      原点为中心」并把 bbox 中心平移到原点，而本项目模型坐标就是图纸
      坐标系（基准中心不在原点）→ bracket 被强行左移 0.4947mm，凸台被
      推出验证盒（盒内材料 32.9 → 25.0，基准 32.5）即用户 viewer 标记的
      "凸台右弧空缺"（#1 间隙 1.59mm / #2 间隙 2.59mm）；删除后标记盒
      恢复（#1 31.4 / #2 31.3 vs 基准 32.5 / 31.5），dx 口径 63.65 → 63.56；
      ② 新增"整圆附加环"——俯视图凸台整圆与叉臂轮廓相切时，外环遍历把
      凸台右弧当"圆 ∪ 叉臂"并集的内边界淘汰，按"挂线另一端距圆心 > r+0.3"
      判据合成 36 段弧环 Union 回棱柱（`NO_EXTRAS=1` 可关）。
      受控实验分离度量（v4 三视图）：多余 2,898.96 →（归一化）1,472.04 →
      （+extras）903.16，缺失 2,356.21 → 936.68 → 935.28，重合 98.8%→99.5%；
      剖面图纸 多余 8,946.99→8,183.39 / 缺失 1,638.74→698.10 / 99.1%→99.6%；
      PF60K `CSG_WELD=1` 263,119.41 逐位一致；简单回归 6/6
- [x] v0.6.20 — 轴测量闭环归零（多余 0.00 / 缺失 0.00 / 重合 100.0%）+
      D79307 出图：重建侧修复——①「隐藏斜断面刀」：不可见斜切内腔只以隐藏
      斜线表达，top 弦 + front 深度线两条独立证据缺一不出刀（`_split_ring_at`
      两处顶点定位坑同步修复）；② top 视图 x 镜像改判棱柱一致性物理判据
      （V_same vs V_flip），旧直方图判据对非对称件判反；③ 弧对补全加视图
      bbox 守卫（复原弧鼓出 bbox 即拒绝，防凭空加材料 +7,539.8）；④ 外轮廓
      覆盖门控 50%→75%（D79307 密 T 结点拐出 51% 宽中段矩形致棱柱截半）；
      ⑤ 中心孔容差 max(2.0,0.5r)→max(0.5,0.1r)。出图侧修复——中文标注改
      TTF 黑体样式（原 txt.shx 无 CJK 字形，全渲染成方框）/ 可见优先（HLR
      同棱双进 V+H 集致黑轮廓被涂蓝）/ 剖面位置夹进圆柱面 bbox + 视线反向
      / 空剖面守卫（判据取 OCC 实测面积）/ 退化零长 LINE 丢弃。
      新增样本 D79307 / IMU / 轴测量 + 齿箱上盖原始 DWG；简单回归 6/6
- [x] v0.6.21 — 新框架 `src/rebuild/` 阶段 5+6：轮廓环（视图环 → 带圆弧
      profile）与锥化词汇（l_bracket 19,800 / 图形练习 72,000 逐位转绿）、
      SW 基体拉伸破冰（碎片线链无损合并 + 劣弧 direction 语义）、多视图
      回转体识别（PF60K −63% → **+0.06%**，OCC/SW 两发射器交叉验证）
- [x] v0.6.22 — 新框架 `src/rebuild/` 阶段 7：高度分解 + 圆角/侧通道 +
      帧镜像裁决（bracket 三视图 +48.7% → **−0.01%**、剖面图 +84.1% →
      **+0.11%**）；验收表 **9 绿**（结构缺口清零），自检 331 项
- [x] v0.6.23 — 约定沉淀进 `conventions/`：YZYX 手工读图三约定前移
      （局部剖几何推断「c 向」+剖面线覆盖比、细实线=被盖轮廓、DIMENSION
      尺寸锚点），自检 367 项、验收表 9 绿逐位不变
- [x] v0.6.24 — 验证制度化（ASSESSMENT §D）：缺陷盒·点断言进验收表
      （`verify/box_probe.py` + bracket 5 盒 3 点，体积 0.5%/bbox 1mm
      阈值判红）；YZYX 无基准三件套入库（`yz_accept.py` 总入口，27 点
      材料探针 + 五视图投影评分基线判红）；CLAUDE.md 例行检查 SOP；
      自检 367 项、验收表 9 绿逐位不变、破坏性证明四条判红路径实测
- [x] v0.6.25 — PF60K 残余追平（26 特征，OCC 261,943.9 = **+0.0034%**：
      r8 沉孔漏切＝correspondence 同心圆合并容差收紧、锥区欠料＝锥台
      REVOLVE + 4 帽切 + 内腔补偿切）；SW 发射器三修（切除草图关推理
      捕捉 + 零宽缝环带剥缝/整圆原生实体），**SW 表 PF60K 转绿**——
      两发射器口径差 +1,062 → −8（bracket 真圆路径连锁改善）
- [x] v0.6.26~v0.6.52 — 收口前增量（未打 tag）：YZYX 读图（递归视图分离 /
      轮廓环 / 高度分解）、内部结构通道（剖面材料 / 端面台阶 / 展开剖孔深 /
      孔口楔形）、用户 brief 通道、客户问答导出（`--questions` /
      `--brief-template`，qid + 模板，见 `CAD/briefs/README.md`）。
      逐版本根因见 `docs/CHANGELOG.md`
- [ ] GUI 内 PythonOCC 集成 — `src/gui/view3d`、`projection`、
      `reconstruction` 模块骨架已就绪，待接入（核心算法已在根目录
      独立脚本 `dxf_to_3d_general.py` 等中完整实现）
- [ ] v1.0.0 — 测试、打包与发布

## 许可证

MIT License. OpenCASCADE Technology 版权所有 © Open CASCADE SAS.

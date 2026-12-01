# 发布到社区（runbook）

面向维护者。目标是让**任何人**在 DSH 里搜到并装上这个插件。

## 0. 前置条件

| 条件 | 现状 | 说明 |
|---|---|---|
| 仓库公开 | ✅ `github.com/Yaokeep/mechanical-3d-2d-converter`（远端已配） | 插件是仓库的前端，不公开仓库则插件装上是空壳 |
| 插件已提交 | ⬜ 还没提交 | 索引钉的是 commit，commit 里没有 `plugins/cad-converter` 就装不到代码 |
| npm 账号（可选） | ⬜ | 不发布也能用 Git 安装；想要 `pnpm add` 快就用 npm |
| 根 `LICENSE`（可选） | ⬜ 仓库根还没有 | 插件包内已放 MIT（`plugins/cad-converter/LICENSE`），仓库根建议补一份 |

**公开前的私密数据检查**：`三维/`、`图片/` 已在 `.gitignore` 里（未入库）；`CAD/temp_output/`
有 56 个入库文件（样板图纸），确认它们可以公开再推。`git ls-files | wc -l` 当前 365 个文件。

## 1. 先提交插件

```bash
git add plugins/cad-converter
git commit -m "v0.6.53: DSH 插件——图纸/三维互转链的前端工具"
git push origin master
```

## 2. 路线 A：Git 安装（零发布，先跑通这条）

```bash
# 生成索引（默认钉当前 HEAD 的 commit）
node plugins/cad-converter/market/make-index.mjs --out docs/market/index.json
```

脚本会打印安装 spec，形如：

```
git+https://github.com/Yaokeep/mechanical-3d-2d-converter.git#<40位commit>&path:/plugins/cad-converter
```

把 `index.json` 推到 GitHub Pages（例如放进 `docs/` 并在仓库设置里把 Pages 指向 `docs/`），
得到 `https://yaokeep.github.io/mechanical-3d-2d-converter/market/index.json`。

**自己先验证一遍**：DSH → Plugins/Discover → 添加索引 URL → 搜「机械图互转」→ 看到
中英文标题、描述、图标 → 安装 → 新会话里问「把 CAD/test_simple/block_3view.dxf 转成 STEP」。

**别人**有两条路：加这个索引 URL；或者直接给一条命令：

```
plugin_manager install_bundle: git+https://github.com/Yaokeep/mechanical-3d-2d-converter.git#<commit>&path:/plugins/cad-converter
```

## 3. 路线 B：npm 发布（可选，之后再做）

```bash
cd plugins/cad-converter
npm login                      # @yaokeep 这个 scope 必须属于你
npm publish --access public    # 首次；之后改 version 再 publish
```

发布成功后**重新生成索引**，换成 npm 来源：

```bash
node plugins/cad-converter/market/make-index.mjs --npm --out docs/market/index.json
```

npm 来源的 spec 是 `@yaokeep/cad-converter@0.1.0`，用户在 Discover 里装它时不再依赖 Git。

版本节奏：改 `package.json.version` → `npm publish` → 重新生成索引 → 推 Pages。

## 4. 兼容性

`engines.dsh` 写的是 `^0.2.2-rc.5`（当前运行时）。别人 DSH 版本差太远会在安装前被挡，
需要他自己 grant 豁免（`plugin_manager` 的 `set_version_exemption`，或 CLI
`dsh plugin --profile <p> allow-version <pkg>@<ver> --dsh-version <ver> --accept-risk`）。
所以范围别写太窄；现在这条已经允许 `0.2.x` 的后续版本。

## 5. 发布前自检

```bash
# 包内容是否完整（bridge/、docs/、locale/、license 都要在）
cd plugins/cad-converter && npm pack --dry-run

# 本地安装仍然可用（改完 package.json 的 name/version 后要重装一次）
plugin_manager remove_bundle  @yaokeep/cad-converter
plugin_manager install_bundle E:\项目\机械三维二维图互转\plugins\cad-converter
```

## 6. 使用者侧的前置

插件不认识「你的机器」，它需要两样东西：

1. **仓库**：插件装在 clone 下来的仓库里（默认自动找到），或配置 `projectRoot`；
2. **Python**：带 `pythonocc-core` 的解释器。首次调用会依次探测
   `config.pythonPath` → 环境变量 `CAD_CONVERTER_PYTHON` → `PATH` 上的 `python`/`python3`
   → `~/miniconda3|anaconda3|miniforge3/envs/cad-occt`。都不行就报错并列出试过的候选。

主要验证环境是 Windows + conda；Linux/macOS 只要给了带 OCC 的 `pythonPath` 同样可用
（插件不碰 SolidWorks，那条链只在仓库脚本里）。

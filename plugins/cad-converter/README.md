# CAD drawing converter (DSH plugin)

Turns an open mechanical drawing pipeline (DXF ⇄ STEP, three-view drawings, model
comparison) into four tools a DeepSeek Harness agent can call. The plugin is the
front end of [mechanical-3d-2d-converter](https://github.com/Yaokeep/mechanical-3d-2d-converter);
the conversion code stays in that repository.

| Tool | Does | Backend |
|---|---|---|
| `cad_dxf_to_step` | DXF/DWG → 3D STEP | `csg`: `dxf_to_3d_general.convert_dxf_to_3d` via `bridge/cad_bridge.py`; `rebuild`: `python -m src.rebuild.rebuild --step --json` |
| `cad_step_to_drawing` | STEP → three-view + sectioned DXF | `model_to_drawing.py` |
| `cad_inspect_drawing` | read a drawing: views, dimensions, texts, questions | `python -m src.rebuild.inspect --json` |
| `cad_compare_models` | volume / bbox / extra·missing material between two STEPs | `compare_models.py` |

## Install

1. Clone the converter repository — the plugin runs against it:

   ```bash
   git clone https://github.com/Yaokeep/mechanical-3d-2d-converter.git
   ```

2. Install the bundle, in one of three ways:
   - **Plugin market**: add the index URL in Discover, search "CAD drawing converter", install.
   - **Install spec**: `git+https://github.com/Yaokeep/mechanical-3d-2d-converter.git#<commit>&path:/plugins/cad-converter`
   - **Local directory**: Plugins → Add plugin → pick `<repo>/plugins/cad-converter`.

3. Give it a Python with `pythonocc-core` (the only interpreter that has OpenCASCADE).
   On first use the plugin probes, in order: `config.pythonPath` → `CAD_CONVERTER_PYTHON`
   → `python`/`python3` on `PATH` → `~/miniconda3|anaconda3|miniforge3/envs/cad-occt`.
   When nothing works it lists what it tried.

## Configuration

```yaml
- id: cad-converter
  name: '@yaokeep/cad-converter'
  config:
    pythonPath: 'C:\Users\you\miniconda3\envs\cad-occt\python.exe'  # optional, probed if omitted
    projectRoot: 'D:\code\mechanical-3d-2d-converter'               # optional, found from the plugin dir
    timeoutSeconds: 900                                             # optional
```

## Known limits

- `engine=rebuild` often **refuses to emit**: the newer framework records every dimension
  it could not read as a blocking question. Pass `brief` with those values and rerun, or
  fall back to `engine=csg`. A refusal is the design, not a failure.
- `engine=rebuild` accepts DXF only (ezdxf cannot read DWG); the csg path converts DWG first.
- `cad_step_to_drawing` needs the **original** STEP. Rebuilt models carry boolean-trimmed
  B-spline faces, and exact HLR then drops lines silently instead of failing.
- `cad_compare_models` does not align the two models: pass `dx/dy/dz` when their coordinate
  systems differ, otherwise the offset pollutes "extra"/"missing".
- Matching volume does not mean the structure is right. Look at the drawing and probe.

## Design note

`dxf_to_3d_general.py`'s CLI imports its STEP into SolidWorks unconditionally, which would
launch a CAD application from a chat tool. The plugin therefore calls `convert_dxf_to_3d()`
directly through `bridge/cad_bridge.py` and keeps SolidWorks out of the loop entirely.

Maintainer runbook for publishing: [PUBLISH.md](PUBLISH.md).

---

# 机械图互转（DSH 插件）

把机械图纸 ⇄ 三维的转换链包装成四个模型可调用的工具。插件只做「定位解释器 + 拼命令 +
解析结果」，转换算法仍在
[mechanical-3d-2d-converter](https://github.com/Yaokeep/mechanical-3d-2d-converter) 仓库里。

## 安装

1. 先 clone 转换仓库（插件是它的前端，没它跑不起来）；
2. 装 bundle：Discover 加市场索引 / 用 git spec / Plugins → Add plugin 选 `plugins/cad-converter`；
3. 给一个带 `pythonocc-core` 的 Python（首次调用自动探测，可用配置 `pythonPath`
   或环境变量 `CAD_CONVERTER_PYTHON` 指定）。

## 已知边界

- `engine=rebuild` 常**拒绝发射**（读不全的尺寸会记成拦路疑问）：用 `brief` 补后重跑，
  或退回 `engine=csg`；
- `engine=rebuild` 只吃 DXF；`cad_step_to_drawing` 只吃**原始** STEP（重建产物会让 HLR
  静默少线）；
- `cad_compare_models` 不自动对齐，坐标系不同必须给 `dx/dy/dz`；
- 体积吻合不等于结构正确，仍需看图与盒探针。

## 许可

MIT，见 [LICENSE](LICENSE)。

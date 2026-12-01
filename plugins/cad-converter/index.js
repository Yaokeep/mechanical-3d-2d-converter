/**
 * DSH Host 插件：把本仓库的机械图互转链暴露成模型可调用的工具。
 *
 * 边界（与项目自身的约定一致）：
 * - 「图纸 → STEP」两条引擎：`csg` 走根目录 `dxf_to_3d_general.py`（生产可用，
 *   任意零件图），`rebuild` 走新框架 `src/rebuild`（特征 + 尺寸，读不全就拦路
 *   拒绝发射）。两者都**不**拉起 SolidWorks —— csg 的 CLI 会无条件导入 SW，
 *   所以那条路走 `bridge/cad_bridge.py` 直接调 `convert_dxf_to_3d()`。
 * - 「STEP → 图纸」「图纸解读」「模型对比」直接调用项目原有命令，不复制实现。
 * - 所有 Python 调用共用 cad-occt 解释器（唯一的 OCC 环境），并把它的
 *   `Library/bin` 前置进 PATH —— 否则 numpy.linalg 会以 Windows 0xc06d007f
 *   静默杀进程（MKL 的 LAPACK DLL 延迟加载失败）。
 *
 * 只依赖 Node 内置模块：插件目录不在 dsh 安装目录下，包内的 `@deepseek-ai/*`
 * 在这里解析不到，因此工具定义手写原始 JSON Schema（与 defineTool 产出的同构，
 * 注册时 dsh-tools 会做同一套 assertSupportedJsonSchema 校验）。
 */
import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { homedir, tmpdir } from 'node:os'
import { dirname, isAbsolute, join, parse, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = 'cad-converter'
export const inject = ['tools']

/** 项目根的标志物：判定「这是不是那个 CAD 仓库」只靠它。 */
const PROJECT_MARKER = 'dxf_to_3d_general.py'
/** 进程输出的采集上限（字符）：要能装下完整 JSON（rebuild 的 --json 可达十几 KB），
 *  回传模型时再单独截成日志尾部。 */
const CAPTURE_CAP_CHARS = 512 * 1024
/** 单次调用的默认超时：大型图纸（五视图 + 剖面）实测可达数分钟。 */
const DEFAULT_TIMEOUT_SECONDS = 900

let PLUGIN_DIR = process.cwd()
try {
  PLUGIN_DIR = dirname(fileURLToPath(import.meta.url))
} catch {
  // 被非 file: 方式加载时退回 cwd —— resolveProjectRoot 还有项目根兜底
}

function configOf(config) {
  const given = config ?? {}
  const timeoutSeconds = Number(given.timeoutSeconds ?? DEFAULT_TIMEOUT_SECONDS)
  return {
    projectRoot: typeof given.projectRoot === 'string' && given.projectRoot ? given.projectRoot : null,
    pythonPath: typeof given.pythonPath === 'string' && given.pythonPath ? given.pythonPath : null,
    timeoutMs: (Number.isFinite(timeoutSeconds) && timeoutSeconds > 0 ? timeoutSeconds : DEFAULT_TIMEOUT_SECONDS) * 1000,
  }
}

/** 项目根：config → 环境变量 → 从插件目录/cwd 往上找标志文件。找不到就报错，不猜。 */
function resolveProjectRoot(cfg) {
  const fromConfig = cfg.projectRoot ?? process.env.CAD_CONVERTER_PROJECT_ROOT ?? null
  if (fromConfig) {
    const root = resolve(fromConfig)
    if (!existsSync(join(root, PROJECT_MARKER))) {
      throw new Error(`projectRoot 里没有 ${PROJECT_MARKER}：${root}（它应指向「机械三维二维图互转」仓库根目录）`)
    }
    return root
  }
  for (const start of [PLUGIN_DIR, process.cwd()]) {
    let dir = resolve(start)
    for (let depth = 0; depth < 8; depth += 1) {
      if (existsSync(join(dir, PROJECT_MARKER))) return dir
      const parent = dirname(dir)
      if (parent === dir) break
      dir = parent
    }
  }
  throw new Error(
    `找不到「机械三维二维图互转」仓库根（要含 ${PROJECT_MARKER}）。`
    + '两种修法：把插件装在 clone 下来的仓库里（默认就能找到），或在插件配置里写 projectRoot: <仓库绝对路径>。',
  )
}

/** 探测顺序：config.pythonPath → CAD_CONVERTER_PYTHON → PATH 上的 python/python3 →
 *  按本仓库 README 建的 conda 环境（envs/cad-occt）。命中结果缓存到进程结束。 */
let pythonCache = null

function pythonCandidates(cfg) {
  const candidates = []
  if (cfg.pythonPath) candidates.push(cfg.pythonPath)
  const fromEnv = process.env.CAD_CONVERTER_PYTHON
  if (fromEnv) candidates.push(fromEnv)
  candidates.push('python', 'python3')
  const home = homedir()
  for (const distro of ['miniconda3', 'anaconda3', 'miniforge3']) {
    candidates.push(join(home, distro, 'envs', 'cad-occt', 'python.exe'))
    candidates.push(join(home, distro, 'envs', 'cad-occt', 'bin', 'python'))
  }
  return [...new Set(candidates)]
}

/** 一句 import 就够判断「这个解释器带不带 OCC」，失败就换下一个候选。 */
async function probesOcc(candidate) {
  const run = await runPython(candidate, process.cwd(), ['-c', 'import OCC.Core.BRep; print("occ-ok")'], { timeoutMs: 60_000 })
  return run.code === 0 && run.stdout.includes('occ-ok')
}

async function resolvePython(cfg) {
  if (pythonCache !== null) return pythonCache
  const tried = []
  for (const candidate of pythonCandidates(cfg)) {
    if (isAbsolute(candidate) && !existsSync(candidate)) {
      tried.push(`${candidate}（文件不存在）`)
      continue
    }
    if (await probesOcc(candidate)) {
      pythonCache = candidate
      return candidate
    }
    tried.push(candidate)
  }
  throw new Error(
    '找不到可用的 Python：这个插件需要装了 pythonocc-core 的解释器。试过：\n  '
    + tried.join('\n  ')
    + '\n修法三选一：插件配置里写 pythonPath；设环境变量 CAD_CONVERTER_PYTHON；或按仓库 README 建一个名为 cad-occt 的 conda 环境。',
  )
}

function requireString(value, field) {
  if (typeof value !== 'string' || value.trim() === '') {
    throw new Error(`缺少参数 ${field}（需非空字符串路径）`)
  }
  return value
}

function requireFile(root, value, field) {
  const p = absPath(root, requireString(value, field))
  if (!existsSync(p)) throw new Error(`${field} 不存在：${p}`)
  return p
}

function absPath(root, p) {
  return isAbsolute(p) ? p : resolve(root, p)
}

function tail(buf) {
  return buf.length > CAPTURE_CAP_CHARS ? buf.slice(-CAPTURE_CAP_CHARS) : buf
}

/**
 * 跑一次 Python，只保留尾部日志。
 * @returns 退出码、尾部 stdout/stderr、是否超时、耗时
 */
function runPython(python, cwd, argv, { timeoutMs, signal }) {
  return new Promise((resolvePromise) => {
    const env = { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUNBUFFERED: '1' }
    const libBin = join(dirname(python), 'Library', 'bin')
    if (existsSync(libBin)) env.PATH = `${libBin};${env.PATH ?? ''}`

    const started = Date.now()
    let stdout = ''
    let stderr = ''
    let timedOut = false
    let finished = false

    const child = spawn(python, argv, { cwd, env, windowsHide: true })
    child.stdout.setEncoding('utf8')
    child.stderr.setEncoding('utf8')
    child.stdout.on('data', (chunk) => { stdout = tail(stdout + chunk) })
    child.stderr.on('data', (chunk) => { stderr = tail(stderr + chunk) })

    const timer = setTimeout(() => {
      timedOut = true
      child.kill()
    }, timeoutMs)
    const onAbort = () => child.kill()
    signal?.addEventListener('abort', onAbort, { once: true })

    const settle = (code) => {
      if (finished) return
      finished = true
      clearTimeout(timer)
      signal?.removeEventListener('abort', onAbort)
      resolvePromise({ code, stdout, stderr, timedOut, ms: Date.now() - started })
    }
    child.on('error', (error) => {
      stderr = tail(`${stderr}\n${error.message}`)
      settle(-1)
    })
    child.on('close', (code) => settle(code ?? -1))
  })
}

/** 模型可见的日志尾部：进程输出 + 超时提示。 */
function logTail(run) {
  const lines = []
  if (run.timedOut) lines.push('[超时] 已终止该次调用；可用 config.timeoutSeconds 放宽')
  if (run.stdout.trim()) lines.push(...run.stdout.trimEnd().split(/\r?\n/).slice(-14))
  if (run.stderr.trim()) lines.push('[stderr]', ...run.stderr.trimEnd().split(/\r?\n/).slice(-8))
  return lines.join('\n').slice(-2000)
}

function fail(message, run) {
  const tailText = run ? logTail(run) : ''
  return tailText ? `${message}\n${tailText}` : message
}

/** 从可能夹着别的输出的文本里取第一个完整 JSON 对象。 */
function extractJson(text) {
  const raw = typeof text === 'string' ? text.trim() : ''
  if (!raw) return null
  try {
    return JSON.parse(raw)
  } catch {
    const start = raw.indexOf('{')
    const end = raw.lastIndexOf('}')
    if (start < 0 || end <= start) return null
    try {
      return JSON.parse(raw.slice(start, end + 1))
    } catch {
      return null
    }
  }
}

function num(value) {
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

function round(value, digits = 2) {
  const n = num(value)
  if (n === null) return null
  const factor = 10 ** digits
  return Math.round(n * factor) / factor
}

/** compare_models 的 bbox 是字符串元组（'100.00', '30.00', '60.00'），去掉引号再转数。 */
function parseBboxList(text) {
  return [...text.matchAll(/bbox=\(([^)]+)\)/g)].map((m) => m[1]
    .split(',')
    .map((s) => round(s.trim().replace(/^['"]|['"]$/g, ''))))
}

/** 四个工具共用的输出约定：规范值里有 summary，render 直接给它。 */
const TEXT_OUTPUT = {
  schema: { type: 'object', additionalProperties: true },
  render: (_args, value) => [{ type: 'text', text: String(value?.summary ?? '') }],
}

/**
 * 规范值必须是 lossless JSON（undefined / NaN 都不行）：统一过一次
 * JSON 往返，丢掉 undefined 属性、把非有限数落成 null。
 */
function normalize(value) {
  const text = JSON.stringify(value ?? null)
  return text === undefined ? null : JSON.parse(text)
}

/** 用桥量测一个 STEP（体积 / 逐轴 bbox / 实体数）。 */
async function measureStep(cfg, root, python, signal, stepPath) {
  const dir = await mkdtemp(join(tmpdir(), 'dsh-cad-'))
  try {
    const resultPath = join(dir, 'measure.json')
    const run = await runPython(
      python,
      root,
      [join(PLUGIN_DIR, 'bridge', 'cad_bridge.py'), '--project-root', root,
        'measure', '--step', stepPath, '--result', resultPath],
      { timeoutMs: cfg.timeoutMs, signal },
    )
    if (!existsSync(resultPath)) return { error: logTail(run) }
    const payload = extractJson(await readFile(resultPath, 'utf8'))
    const item = payload?.items?.[0]
    if (!item?.ok) return { error: item?.error ?? payload?.error ?? logTail(run) }
    return { volume: round(item.volume), bbox: item.bbox, solids: item.solids }
  } finally {
    await rm(dir, { recursive: true, force: true }).catch(() => {})
  }
}

// ---------------------------------------------------------------------------
// 工具 1：图纸 → STEP
// ---------------------------------------------------------------------------

async function dxfToStep(args, exec, cfg) {
  const root = resolveProjectRoot(cfg)
  const python = await resolvePython(cfg)
  const input = requireFile(root, args.dxf, 'dxf')
  const engine = args.engine === 'rebuild' ? 'rebuild' : 'csg'

  if (engine === 'rebuild' && input.toLowerCase().endsWith('.dwg')) {
    throw new Error('engine=rebuild 只吃 DXF（ezdxf 读不了 DWG）：先跑一次 engine=csg，它会在 DWG 旁生成同名 .dxf；或手工另存为 DXF')
  }

  const stem = parse(input).name
  // 默认产物名跟各自管线一致：csg 用 <名>_3d.step，rebuild 用 <名>_重建.step
  // —— 同名会让「先 csg 再 rebuild」静默覆盖前一次结果
  const out = args.out
    ? absPath(root, args.out)
    : join(dirname(input), engine === 'rebuild' ? `${stem}_重建.step` : `${stem}_3d.step`)

  if (engine === 'rebuild') {
    const argv = ['-m', 'src.rebuild.rebuild', input, '--step', out, '--json']
    if (args.brief !== undefined) {
      argv.push('--brief', requireFile(root, args.brief, 'brief'))
    }
    // 与新框架自己的 --force 同义：有拦路疑问也照建，只为和旧管线基线比体积
    if (args.force === true) argv.push('--force')
    const run = await runPython(python, root, argv, { timeoutMs: cfg.timeoutMs, signal: exec.signal })
    const parsed = extractJson(run.stdout)
    if (!parsed) throw new Error(fail(`rebuild 没有输出可解析的 JSON（exit ${run.code}）`, run))
    const step = parsed.step && existsSync(parsed.step) ? parsed.step : null
    const blocking = Number(parsed.blocking ?? 0)
    const allQuestions = parsed.questions ?? []
    const blockingQuestions = allQuestions.filter((q) => q.blocking)
    const measured = step ? await measureStep(cfg, root, python, exec.signal, step) : {}
    const shownQuestions = blockingQuestions.slice(0, 6).map((q) => {
      return `${q.qid} ${q.kind}${q.view ? ` @${q.view}` : ''}${q.detail ? ` · ${q.detail}` : ''}`
    })
    const value = {
      ok: Boolean(step),
      engine: 'rebuild',
      input,
      step,
      features: (parsed.features ?? []).length,
      blocking,
      question_total: allQuestions.length,
      questions: shownQuestions,
      notes: (parsed.notes ?? []).slice(0, 4),
      errors: (parsed.errors ?? []).slice(0, 4),
      seconds: round(run.ms / 1000, 1),
      log_tail: logTail(run),
    }
    if (!step) {
      value.reason = blocking > 0
        ? `图纸有 ${blocking} 项拦路疑问，新框架按设计拒绝发射 STEP`
        : '未生成 STEP（见 log_tail）'
    }
    const lines = [step
      ? `已生成 STEP（engine=rebuild，${value.features} 个特征，${value.seconds}s）`
      : `未发射：${value.reason}`]
    if (step) lines.push(`  ${step}`)
    if (measured.volume) {
      lines.push(`  体积 ${measured.volume} mm³ · bbox ${measured.bbox?.join('×')} mm · ${measured.solids} 实体`)
    } else if (measured.error) {
      lines.push(`  [量测失败] ${String(measured.error).split('\n').slice(-3).join(' ').slice(0, 300)}`)
    }
    if (blockingQuestions.length) {
      lines.push(`  拦路疑问 ${blocking} 项（共 ${allQuestions.length} 项待确认）：`,
        ...shownQuestions.map((q) => `    ${q}`))
      if (blockingQuestions.length > shownQuestions.length) {
        lines.push(`    ……（还有 ${blockingQuestions.length - shownQuestions.length} 项未列）`)
      }
      if (!step) {
        lines.push('  下一步：用 brief 参数补这些尺寸/类型后重跑，或改用 engine=csg')
      }
    }
    if (value.notes.length) lines.push('  说明：', ...value.notes.map((n) => `    ${n}`))
    // 有结论时不再倒日志；只有"没解释的失败"才需要原文
    if (!step && !blocking && value.log_tail) lines.push('日志尾部:', value.log_tail)
    value.summary = lines.join('\n')
    return value
  }

  // csg：走桥，避开 CLI 末尾的 SolidWorks 导入
  const dir = await mkdtemp(join(tmpdir(), 'dsh-cad-'))
  try {
    const resultPath = join(dir, 'result.json')
    const run = await runPython(
      python,
      root,
      [join(PLUGIN_DIR, 'bridge', 'cad_bridge.py'), '--project-root', root,
        'dxf-to-step', '--dxf', input, '--out', out, '--mode', args.mode ?? 'auto',
        '--result', resultPath],
      { timeoutMs: cfg.timeoutMs, signal: exec.signal },
    )
    const payload = existsSync(resultPath)
      ? extractJson(await readFile(resultPath, 'utf8'))
      : null
    if (!payload) throw new Error(fail(`CSG 转换没有写出结果（exit ${run.code}）`, run))
    if (!payload.ok) {
      throw new Error(fail(`CSG 转换失败：${payload.error ?? '未知错误'}`, run))
    }
    const value = {
      ok: true,
      engine: 'csg',
      input: payload.input,
      step: payload.step,
      mode: payload.mode,
      volume: payload.volume ?? null,
      bbox: payload.bbox ?? null,
      solids: payload.solids ?? null,
      seconds: round(run.ms / 1000, 1),
      log_tail: logTail(run),
    }
    value.summary = [
      `已生成 STEP（engine=csg，mode=${value.mode}，${value.seconds}s）`,
      `  ${value.step}`,
      value.volume !== null
        ? `  体积 ${value.volume} mm³ · bbox ${value.bbox?.join('×')} mm · ${value.solids} 实体`
        : `  [量测失败] ${payload.warning ?? 'STEP 已写出但读不回来'}`,
    ].join('\n')
    return value
  } finally {
    await rm(dir, { recursive: true, force: true }).catch(() => {})
  }
}

// ---------------------------------------------------------------------------
// 工具 2：STEP → 二维工程图
// ---------------------------------------------------------------------------

async function stepToDrawing(args, exec, cfg) {
  const root = resolveProjectRoot(cfg)
  const python = await resolvePython(cfg)
  const input = requireFile(root, args.step, 'step')
  if (input.toLowerCase().endsWith('.sldprt')) {
    throw new Error('只接受 STEP：先用 sw_export_step.py 把 .sldprt 导成 STEP')
  }

  const stem = parse(input).name
  const out = args.out ? absPath(root, args.out) : join(dirname(input), `${stem}_三视图.dxf`)
  const withSections = args.sections !== false
  const argv = ['model_to_drawing.py', input, out]
  if (!withSections) argv.push('--no-section')

  const run = await runPython(python, root, argv, { timeoutMs: cfg.timeoutMs, signal: exec.signal })
  const sectionPath = join(dirname(out), `${parse(out).name}_剖面图.dxf`)
  const counts = /三视图\s*(\d+)\s*个\s*\+\s*剖面\s*(\d+)\s*个\s*\+\s*HATCH\s*(\d+)\s*块/.exec(run.stdout)
  const noInternal = /未检出内部结构/.test(run.stdout)
  const ok = run.code === 0 && existsSync(out)

  const value = {
    ok,
    step: input,
    dxf: existsSync(out) ? out : null,
    section_dxf: withSections && existsSync(sectionPath) ? sectionPath : null,
    views: counts ? Number(counts[1]) : null,
    sections: counts ? Number(counts[2]) : null,
    hatch: counts ? Number(counts[3]) : null,
    skipped_no_internal: noInternal,
    seconds: round(run.ms / 1000, 1),
    log_tail: logTail(run),
  }
  if (!ok) {
    value.summary = fail(`出图失败（exit ${run.code}）`, run)
    return value
  }
  const detail = value.views !== null
    ? `  三视图 ${value.views} 个 · 剖面 ${value.sections} 个 · HATCH ${value.hatch} 块`
    : !withSections
      ? '  三视图已生成（sections=false：未统计剖面 / HATCH）'
      : noInternal
        ? '  三视图已生成；未检出内部结构，跳过剖面图'
        : '  三视图已生成（未统计明细）'
  value.summary = [
    `已生成图纸（${value.seconds}s）`,
    detail,
    `  ${value.dxf}`,
    value.section_dxf ? `  ${value.section_dxf}` : '  （无剖面图）',
    '提示：若三视图线条明显偏少，多半是喂了重建产物——精确 HLR 对被布尔裁剪过的面静默少线。',
  ].join('\n')
  return value
}

// ---------------------------------------------------------------------------
// 工具 3：图纸解读（kind 在 JS 侧按段过滤：--json 输出的是全量 payload）
// ---------------------------------------------------------------------------

const INSPECT_KINDS = new Set(['full', 'views', 'dims', 'texts'])

async function inspectDrawing(args, exec, cfg) {
  const root = resolveProjectRoot(cfg)
  const python = await resolvePython(cfg)
  const input = requireFile(root, args.dxf, 'dxf')
  const kind = INSPECT_KINDS.has(args.kind) ? args.kind : 'full'

  const run = await runPython(
    python,
    root,
    ['-m', 'src.rebuild.inspect', input, '--json'],
    { timeoutMs: cfg.timeoutMs, signal: exec.signal },
  )
  const parsed = extractJson(run.stdout)
  if (!parsed) throw new Error(fail(`图纸解读没有输出可解析的 JSON（exit ${run.code}）`, run))

  const views = (parsed.views ?? []).map((v) => ({
    id: v.id,
    type: v.type,
    tier: v.tier,
    settled: v.settled,
    alternatives: v.alternatives ?? [],
    bbox: Array.isArray(v.bbox) ? v.bbox.map((n) => round(n, 2)) : null,
  }))
  const dimensions = (parsed.dimensions ?? []).map((d) => ({
    handle: d.handle,
    type: d.dimtype,
    value: round(d.value),
    text: d.text_override ?? null,
  }))
  const texts = {
    section_titles: (parsed.section_titles ?? []).map((t) => `${t.label ?? ''} ${t.text}`.trim()),
    view_labels: (parsed.view_labels ?? []).map((t) => `${t.text}→${t.view_type ?? '?'}`),
    section_markers: (parsed.section_markers ?? []).map((t) => t.text),
    notes: (parsed.notes ?? []).map((t) => t.text),
  }
  const questions = (parsed.questions ?? []).map((q) => {
    return `${q.kind}${q.view ? ` @${q.view}` : ''}${q.detail ? ` · ${q.detail}` : ''}${q.candidates?.length ? ` 备选 ${q.candidates.join('/')}` : ''}`
  })
  const textCount = Object.values(texts).reduce((sum, list) => sum + list.length, 0)

  const value = {
    ok: true,
    dxf: input,
    kind,
    counts: parsed.counts ?? null,
    layers: (parsed.layers ?? []).slice(0, 12),
    seconds: round(run.ms / 1000, 1),
  }
  const lines = [`图纸解读完成（${kind}，${value.seconds}s）`]
  if (value.counts) lines.push(`  元素计数：${JSON.stringify(value.counts)}`)
  if (value.layers.length) lines.push(`  图层：${value.layers.join(', ')}`)

  if (kind === 'views' || kind === 'full') {
    value.views = views.slice(0, 24)
    lines.push(`  视图 ${views.length} 个：`)
    for (const v of value.views) {
      lines.push(`    ${v.id} ${v.type}（tier ${v.tier}${v.settled ? '，已定' : '，未定'}）${v.alternatives.length ? ` 备选 ${v.alternatives.join('/')}` : ''}`)
    }
    if (views.length > value.views.length) lines.push(`    ……（共 ${views.length} 个，已截断）`)
  }

  if (kind === 'dims' || kind === 'full') {
    value.dimensions = dimensions.slice(0, 20)
    lines.push(`  尺寸标注 ${dimensions.length} 条${dimensions.length ? '：' : '（符号通道为空）'}`)
    for (const d of value.dimensions.slice(0, 10)) {
      lines.push(`    ${d.type} ${d.value ?? '?'}${d.text ? ` 「${d.text}」` : ''}  @${d.handle}`)
    }
    if (dimensions.length > 10) lines.push(`    ……（共 ${dimensions.length} 条，已截断）`)
  }

  if (kind === 'texts' || kind === 'full') {
    value.texts = texts
    lines.push(`  文字 ${textCount} 条（剖面标题 ${texts.section_titles.length} / 视图标签 ${texts.view_labels.length} / 剖切标记 ${texts.section_markers.length} / 注释 ${texts.notes.length}）`)
    const sample = [
      ...texts.section_titles.map((t) => `剖面标题 ${t}`),
      ...texts.view_labels.map((t) => `视图标签 ${t}`),
      ...texts.notes.map((t) => `注释 ${t}`),
    ].slice(0, 8)
    lines.push(...sample.map((t) => `    ${t}`))
  }

  if (kind === 'full') {
    value.questions = questions.slice(0, 8)
    if (questions.length) {
      lines.push(`  解读疑问 ${questions.length} 项：`)
      lines.push(...value.questions.map((q) => `    ${q}`))
      if (questions.length > value.questions.length) {
        lines.push(`    ……（共 ${questions.length} 项，已截断）`)
      }
    }
  }

  value.summary = lines.join('\n')
  return value
}

// ---------------------------------------------------------------------------
// 工具 4：两个 STEP 定量对比
// ---------------------------------------------------------------------------

function firstNumber(text, pattern) {
  const match = pattern.exec(text)
  return match ? round(match[1]) : null
}

async function compareModels(args, exec, cfg) {
  const root = resolveProjectRoot(cfg)
  const python = await resolvePython(cfg)
  const baseline = requireFile(root, args.baseline, 'baseline')
  const rebuilt = requireFile(root, args.rebuilt, 'rebuilt')

  const offsets = { dx: num(args.dx), dy: num(args.dy), dz: num(args.dz) }
  const aligned = Object.values(offsets).some((v) => v !== null && v !== 0)
  const argv = ['compare_models.py']
  for (const [flag, key] of [['--dx', 'dx'], ['--dy', 'dy'], ['--dz', 'dz']]) {
    const v = offsets[key]
    if (v !== null && v !== 0) argv.push(flag, String(v))
  }
  argv.push(baseline, rebuilt)

  const run = await runPython(python, root, argv, { timeoutMs: cfg.timeoutMs, signal: exec.signal })
  const text = run.stdout
  const volumes = [...text.matchAll(/体积=([\d.]+)/g)].map((m) => round(m[1]))
  const boxes = parseBboxList(text)
  const solids = [...text.matchAll(/实体=(\d+)/g)].map((m) => Number(m[1]))
  const ok = run.code === 0 && volumes.length >= 2

  const value = {
    ok,
    aligned,
    offsets: { dx: offsets.dx ?? 0, dy: offsets.dy ?? 0, dz: offsets.dz ?? 0 },
    baseline: { path: baseline, volume: volumes[0] ?? null, bbox: boxes[0] ?? null, solids: solids[0] ?? null },
    rebuilt: { path: rebuilt, volume: volumes[1] ?? null, bbox: boxes[1] ?? null, solids: solids[1] ?? null },
    volume_diff: firstNumber(text, /体积差\s*=\s*([+-]?[\d.]+)/),
    volume_diff_percent: firstNumber(text, /体积差\s*=\s*[+-]?[\d.]+\s*\(([+-]?[\d.]+)%\)/),
    extra: firstNumber(text, /多余材料\(重建-基准\)\s*=\s*([\d.]+)/),
    missing: firstNumber(text, /缺失材料\(基准-重建\)\s*=\s*([\d.]+)/),
    common: firstNumber(text, /交集体积\s*=\s*([\d.]+)/),
    common_ratio: firstNumber(text, /交集\/基准\s*=\s*([\d.]+)%/),
    seconds: round(run.ms / 1000, 1),
    log_tail: logTail(run),
  }
  if (!ok) {
    value.summary = fail(`对比失败（exit ${run.code}）`, run)
    return value
  }
  const lines = [
    `对比完成（${value.seconds}s${aligned ? `，已平移 dx=${value.offsets.dx} dy=${value.offsets.dy} dz=${value.offsets.dz}` : '，未平移对齐'}）`,
    `  基准 ${value.baseline.volume} mm³ · bbox ${value.baseline.bbox?.join('×') ?? '?'} mm · ${value.baseline.solids ?? '?'} 实体`,
    `  重建 ${value.rebuilt.volume} mm³ · bbox ${value.rebuilt.bbox?.join('×') ?? '?'} mm · ${value.rebuilt.solids ?? '?'} 实体`,
    `  体积差 ${value.volume_diff}（${value.volume_diff_percent}%）`,
    `  多余 ${value.extra} · 缺失 ${value.missing} · 交集 ${value.common}（${value.common_ratio}% of 基准）`,
  ]
  if (!aligned) {
    lines.push('  [警告] 未给 dx/dy/dz：重建系与基准系的整体错位会混进"多余/缺失"里，先按 CLAUDE.md 的口径对齐再报数。')
  }
  lines.push('提示：体积吻合不等于结构正确，仍需看图与盒探针复核。')
  value.summary = lines.join('\n')
  return value
}

// ---------------------------------------------------------------------------
// 注册
// ---------------------------------------------------------------------------

export function apply(ctx, config) {
  const cfg = configOf(config)
  const tools = [
    {
      name: 'cad_dxf_to_step',
      description:
        '把二维工程图（DXF/DWG）转成三维 STEP。engine=csg 走 dxf_to_3d_general（生产可用，任意零件图，.dwg 会先用 tools/libredwg 转 DXF）；'
        + 'engine=rebuild 走新框架 src/rebuild（读特征+尺寸，图纸读不全就拦路拒绝发射并回传疑问清单，此时用 brief 补信息重跑，或退回 csg）。'
        + '只产出 STEP，不启动 SolidWorks。',
      parameters: {
        type: 'object',
        additionalProperties: false,
        properties: {
          dxf: { type: 'string', description: '图纸路径（相对项目根或绝对路径）' },
          out: { type: 'string', description: '输出 STEP 路径；默认 csg 用 <图纸名>_3d.step、rebuild 用 <图纸名>_重建.step，与图纸同目录' },
          engine: { type: 'string', enum: ['csg', 'rebuild'], description: '转换引擎，默认 csg' },
          mode: {
            type: 'string',
            enum: ['auto', 'single', 'multi'],
            description: '仅 csg：auto 自动判视图数，single 强制单视图轮廓拉伸，multi 强制多视图包围盒',
          },
          brief: {
            type: 'string',
            description: '仅 rebuild：用户零件描述文件（JSON/YAML/纯文本），补图纸读不出或读歧义处（USER 级证据）',
          },
          force: {
            type: 'boolean',
            description: '仅 rebuild：有拦路疑问也照样发射（只为与旧管线基线比体积，不是正常用法）',
          },
        },
        required: ['dxf'],
      },
      output: TEXT_OUTPUT,
      execute: (args, exec) => dxfToStep(args, exec, cfg).then(normalize),
    },
    {
      name: 'cad_step_to_drawing',
      description:
        '把 STEP 模型投成二维工程图 DXF（三视图 + 自动剖视 + HATCH），返回产物路径与视图/剖面计数。'
        + '必须喂原始 STEP（SW 导出或基准模型）：重建产物带被布尔裁剪过的面，精确 HLR 会静默返回空线。',
      parameters: {
        type: 'object',
        additionalProperties: false,
        properties: {
          step: { type: 'string', description: '输入的 STEP 路径（原始模型，不要用重建产物）' },
          out: { type: 'string', description: '输出 DXF 路径；默认 <STEP名>_三视图.dxf' },
          sections: { type: 'boolean', description: '是否同时出剖面图，默认 true（剖面图另存为 *_剖面图.dxf）' },
        },
        required: ['step'],
      },
      output: TEXT_OUTPUT,
      execute: (args, exec) => stepToDrawing(args, exec, cfg).then(normalize),
    },
    {
      name: 'cad_inspect_drawing',
      description:
        '只读解读一张工程图：视图分离与定性（俯视/主视/剖视、置信层级、是否已定）、元素计数、图层、'
        + '尺寸标注、文字（剖面标题/视图标签/剖切标记/注释）与解读疑问。转换前用它判断图纸可读性与该选哪个引擎，不产出模型。',
      parameters: {
        type: 'object',
        additionalProperties: false,
        properties: {
          dxf: { type: 'string', description: '图纸路径' },
          kind: {
            type: 'string',
            enum: ['full', 'views', 'dims', 'texts'],
            description: '读哪一段：views 视图 / dims 尺寸 / texts 文字 / full 全部（默认）',
          },
        },
        required: ['dxf'],
      },
      output: TEXT_OUTPUT,
      execute: (args, exec) => inspectDrawing(args, exec, cfg).then(normalize),
    },
    {
      name: 'cad_compare_models',
      description:
        '定量对比两个 STEP：体积、逐轴 bbox、实体数，以及重建相对基准的多余/缺失材料与交集体积。'
        + '用于验收重建结果；volume 吻合不等于结构正确，仍需图纸与盒探针复核。'
        + '两模型坐标系不同时先给 dx/dy/dz 对齐，否则多余/缺失会混入整体错位伪影。',
      parameters: {
        type: 'object',
        additionalProperties: false,
        properties: {
          baseline: { type: 'string', description: '基准 STEP（真值模型）' },
          rebuilt: { type: 'string', description: '待验收的 STEP（重建产物）' },
          dx: { type: 'number', default: 0, description: '重建系→基准系的 x 平移（mm）' },
          dy: { type: 'number', default: 0, description: '重建系→基准系的 y 平移（mm）' },
          dz: { type: 'number', default: 0, description: '重建系→基准系的 z 平移（mm）' },
        },
        required: ['baseline', 'rebuilt'],
      },
      output: TEXT_OUTPUT,
      execute: (args, exec) => compareModels(args, exec, cfg).then(normalize),
    },
  ]

  // register() 自带 effect（dsh-tools 内部 layers.effect(ctx)），随插件卸载自动撤销
  for (const tool of tools) ctx.tools.register(tool)
}

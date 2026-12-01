#!/usr/bin/env node
/**
 * 生成 DSH 插件市场索引（format 1）。
 *
 *   node plugins/cad-converter/market/make-index.mjs            # 默认：Git 来源，钉当前 HEAD
 *   node plugins/cad-converter/market/make-index.mjs --npm      # npm 来源（先 npm publish）
 *   node plugins/cad-converter/market/make-index.mjs --out D:/web/index.json
 *
 * 为什么用脚本而不是手抄：索引里的 commit 是 40 位 SHA、publishTimestamp 是 Unix 秒、
 * 图标要能解析成 https 或 data: —— 手改一次就会错一次。生成后把它放到任意 https
 * 地址（GitHub Pages / 自建静态站），用户在 Discover 里加这个 URL 就能看到插件。
 *
 * ⚠ 先 `git add plugins/cad-converter && git commit && git push`，再生成：
 *   索引钉的是 commit，commit 里没有这个包，别人装了也没代码。
 */
import { execFileSync } from 'node:child_process'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const PKG_DIR = resolve(HERE, '..')
const REPO = resolve(PKG_DIR, '..', '..')
const PKG_REL = 'plugins/cad-converter'
const SEMVER = /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$/

function git(...args) {
  return execFileSync('git', ['-C', REPO, ...args], {
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
  }).trim()
}

function arg(name, fallback = null) {
  const at = process.argv.indexOf(name)
  return at >= 0 && process.argv[at + 1] ? process.argv[at + 1] : fallback
}

function fail(message) {
  console.error(`[FAIL] ${message}`)
  process.exit(1)
}

/** `git@github.com:owner/repo.git` / `ssh://git@host/owner/repo` → `https://host/owner/repo` */
function toHttpsRemote(remote) {
  let url = remote.trim().replace(/^git\+/, '')
  const scp = /^(?:[^@/]+@)?([^:/]+):(.+)$/.exec(url)
  if (scp && !url.includes('://')) url = `https://${scp[1]}/${scp[2]}`
  url = url.replace(/^ssh:\/\/[^/]+\//, 'https://').replace(/\.git$/, '')
  if (!url.startsWith('https://')) fail(`远端不是 https 可表达的形式：${remote}`)
  if (url.split('/').length - 3 < 2) fail(`远端仓库路径不足两段：${url}`)
  return url
}

function localized(file, fallback) {
  const meta = JSON.parse(readFileSync(join(PKG_DIR, 'locale', file), 'utf8')).meta ?? {}
  return { title: meta.title ?? fallback, description: meta.description }
}

const pkg = JSON.parse(readFileSync(join(PKG_DIR, 'package.json'), 'utf8'))
if (!SEMVER.test(pkg.version)) fail(`package.json 的 version 不是精确 SemVer：${pkg.version}`)
const useNpm = process.argv.includes('--npm')
const commit = arg('--commit', useNpm ? null : git('rev-parse', 'HEAD'))
const out = arg('--out', join(HERE, 'index.json'))

const zh = localized('zh.json', pkg.name)
const en = localized('en.json', pkg.name)
const icon = `data:image/svg+xml;base64,${readFileSync(join(PKG_DIR, 'icon.svg')).toString('base64')}`

let source
let publishTimestamp
let repoUrl = toHttpsRemote(pkg.repository.url)
if (useNpm) {
  source = { type: 'npm' }
  publishTimestamp = Math.floor(Date.now() / 1000)
} else {
  if (!/^[0-9a-f]{40}$/.test(commit)) fail(`commit 必须是 40 位小写 SHA：${commit}`)
  let hasPackage = true
  try {
    git('cat-file', '-e', `${commit}:${PKG_REL}/package.json`)
  } catch {
    hasPackage = false
  }
  if (!hasPackage) {
    console.warn(
      `[WARN] 这个 commit 里没有 ${PKG_REL}/package.json。\n`
      + '       先把插件提交并推送，再重新生成；否则别人按这个索引装到的是没有插件的仓库。',
    )
  }
  source = { type: 'git', url: repoUrl, commit, path: PKG_REL }
  repoUrl = repoUrl || source.url
  publishTimestamp = Number(git('show', '-s', '--format=%ct', commit))
  if (!Number.isInteger(publishTimestamp) || publishTimestamp <= 0) fail(`拿不到 commit 时间：${commit}`)
}

const index = {
  format: 1,
  title: { en: 'CAD drawing converter', zh: '机械图互转' },
  description: {
    en: 'DSH front end for an open mechanical drawing pipeline: DXF to STEP, STEP to three-view drawing, inspection, and model comparison.',
    zh: '开源的机械图纸/三维互转链的 DSH 前端：图纸转 STEP、STEP 出三视图、图纸体检、模型对比。',
  },
  metadata: {
    categories: { cad: { title: { en: 'CAD', zh: '机械 CAD' } } },
  },
  plugins: [{
    name: pkg.name,
    title: { en: en.title, zh: zh.title },
    description: { en: en.description, zh: zh.description },
    icon,
    author: pkg.author,
    homepage: pkg.homepage,
    repository: { url: repoUrl, directory: PKG_REL },
    metadata: { category: 'cad', keywords: pkg.keywords ?? [] },
    versions: [{
      version: pkg.version,
      publishTimestamp,
      source,
      engines: { dsh: pkg.engines.dsh },
    }],
  }],
}

mkdirSync(dirname(out), { recursive: true })
writeFileSync(out, `${JSON.stringify(index, null, 2)}\n`, 'utf8')
const spec = source.type === 'npm'
  ? `${pkg.name}@${pkg.version}`
  : `git+${source.url}.git#${source.commit}&path:/${source.path}`
console.log(`[OK] 索引已写出：${out}`)
console.log(`     安装 spec：${spec}`)
console.log('     下一步：把这个文件放到 https 地址（如 GitHub Pages），在 Discover 里添加它的 URL。')

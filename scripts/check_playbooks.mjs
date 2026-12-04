#!/usr/bin/env node
/**
 * scripts/check_playbooks.mjs
 *
 * execution-playbooks 静态校验器（仅依赖 Node 标准库）。
 * 可在随包资产根目录（assets/execution-playbooks）或已装配的目标仓库根目录运行。
 *
 * @version 1.0.0
 *
 * 用法：
 *   node scripts/check_playbooks.mjs [--root <dir>] [--json]
 *   node scripts/check_playbooks.mjs --check-invalid-fixture [--json]
 *
 * 退出码：0 = 校验通过；1 = 发现合规/静态错误；2 = 用法或目录参数错误。
 */

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const PLAYBOOK_NAME_RE = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
export const EXPECTED_PRINCIPLE_IDS = Object.freeze(
  Array.from({ length: 24 }, (_, idx) => `P${String(idx + 1).padStart(2, '0')}`)
);
export const MAX_PRINCIPLES_INDEX_BYTES = 4096;

const IGNORED_PLAYBOOK_FILES = new Set(['NOTICE.md', 'README.md']);
const FORBIDDEN_PLAYBOOK_NAMES = new Set([
  'shipping',
  'autopilot-full',
  'autopilot-stack',
  'worktree-per-writer',
  'worktree-cleanup'
]);
const REQUIRED_AGENT_DOCS = Object.freeze([
  'docs/agents/execution-principles.md',
  'docs/agents/subagent-contract.md',
  'docs/agents/engine-tool-map.md'
]);

const FORBIDDEN_LINE_RULES = Object.freeze([
  {
    code: 'FORBIDDEN_MERGE_COMMAND',
    re: /\b(?:gh\s+pr\s+merge|glab\s+mr\s+merge)\b/i,
    reason: '禁止在 playbook 或执行文档中出现可执行合并命令（gh pr merge / glab mr merge）'
  },
  {
    code: 'FORBIDDEN_AUTO_MERGE',
    re: /\bauto[_-]?merge\s*[:=]\s*(?:true|on|enabled)\b|\bmerge\b[^\n]*--auto\b|--auto\b[^\n]*\bmerge\b/i,
    reason: '禁止启用或配置自动合并指令（auto-merge / --auto merge）'
  },
  {
    code: 'FORBIDDEN_WORKTREE_ADD',
    re: /\bgit\s+worktree\s+add\b/i,
    reason: '禁止引入 worktree-per-writer（git worktree add）流程'
  },
  {
    code: 'FORBIDDEN_SESSION_START_HOOK',
    re: /"SessionStart"\s*:|hookEventName["']?\s*[:=]\s*["']?SessionStart/i,
    reason: '禁止注册常驻 SessionStart Hook'
  }
]);

const FORBIDDEN_MODEL_VALUE_RE = /^(?:claude-|gpt-|o[134]-|gemini-|sonnet|opus)/i;
const FORBIDDEN_FRONTMATTER_MODEL_RE = /^model\s*:\s*['"]?(?:claude-|gpt-|o[134]-|gemini-|sonnet|opus)/i;

function toPosix(p) {
  return p.split(path.sep).join('/');
}

function isInside(rootReal, targetReal) {
  return targetReal === rootReal || targetReal.startsWith(rootReal + path.sep);
}

function lstatOrNull(abs) {
  try {
    return fs.lstatSync(abs);
  } catch {
    return null;
  }
}

function safeExistingFile(rootReal, rel) {
  const abs = path.resolve(rootReal, rel);
  const st = lstatOrNull(abs);
  if (!st || st.isSymbolicLink() || !st.isFile()) return null;
  let real;
  try {
    real = fs.realpathSync(abs);
  } catch {
    return null;
  }
  if (!isInside(rootReal, real)) return null;
  return real;
}

function safeListMarkdownFiles(rootReal, relDir, { recursive = false, addError = null } = {}) {
  const absDir = path.resolve(rootReal, relDir);
  const dirStat = lstatOrNull(absDir);
  if (!dirStat) return [];
  if (dirStat.isSymbolicLink()) {
    addError?.('SYMLINK_NOT_ALLOWED', relDir, `禁止符号链接目录：${relDir}`);
    return [];
  }
  if (!dirStat.isDirectory()) return [];
  let dirReal;
  try {
    dirReal = fs.realpathSync(absDir);
  } catch {
    addError?.('PATH_ESCAPE_ROOT', relDir, `无法解析目录真实路径：${relDir}`);
    return [];
  }
  if (!isInside(rootReal, dirReal)) {
    addError?.('PATH_ESCAPE_ROOT', relDir, `目录真实路径越出根目录：${relDir}`);
    return [];
  }
  const out = [];
  const walk = (cur) => {
    const entries = fs.readdirSync(cur, { withFileTypes: true }).sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
    for (const entry of entries) {
      const abs = path.join(cur, entry.name);
      const entryRel = toPosix(path.relative(rootReal, abs));
      const entryStat = lstatOrNull(abs);
      if (entry.isSymbolicLink() || entryStat?.isSymbolicLink()) {
        addError?.('SYMLINK_NOT_ALLOWED', entryRel, `禁止符号链接条目：${entryRel}`);
        continue;
      }
      if (entry.isDirectory()) {
        if (recursive && entry.name !== 'node_modules' && entry.name !== '.git') walk(abs);
      } else if (entry.isFile() && entry.name.endsWith('.md')) {
        let real;
        try {
          real = fs.realpathSync(abs);
        } catch {
          addError?.('PATH_ESCAPE_ROOT', entryRel, `无法解析文件真实路径：${entryRel}`);
          continue;
        }
        if (isInside(rootReal, real)) {
          out.push(toPosix(path.relative(rootReal, real)));
        } else {
          addError?.('PATH_ESCAPE_ROOT', entryRel, `文件真实路径越出根目录：${entryRel}`);
        }
      }
    }
  };
  walk(dirReal);
  return out;
}

function stripQuotes(s) {
  const trimmed = s.trim();
  if ((trimmed.startsWith('"') && trimmed.endsWith('"')) || (trimmed.startsWith("'") && trimmed.endsWith("'"))) {
    return trimmed.slice(1, -1);
  }
  return trimmed;
}

/**
 * 解析 Markdown 顶部的 YAML frontmatter。
 * 支持单行标量、引号标量、块标量（> / >- / | / |-）、内联列表 [a, b] 与缩进 `- item` 列表。
 */
export function parseFrontmatter(text) {
  const normalized = text.replace(/^\uFEFF/, '');
  const lines = normalized.split(/\r?\n/);
  if (lines[0] !== '---') {
    return { present: false, closed: false, data: {}, bodyStartLine: 1, rawLines: [] };
  }
  let endIndex = -1;
  for (let i = 1; i < lines.length; i += 1) {
    if (lines[i] === '---') {
      endIndex = i;
      break;
    }
  }
  if (endIndex === -1) {
    return { present: true, closed: false, data: {}, bodyStartLine: 1, rawLines: lines.slice(1) };
  }
  const rawLines = lines.slice(1, endIndex);
  const data = {};
  let currentKey = null;
  let mode = null; // 'list' | 'block'
  let blockLines = [];

  const flushBlock = () => {
    if (mode === 'block' && currentKey !== null) {
      data[currentKey] = blockLines.join(' ').trim();
    }
    mode = null;
    blockLines = [];
  };

  for (const rawLine of rawLines) {
    if (mode === 'block') {
      if (/^[ \t]+/.test(rawLine) || rawLine.trim() === '') {
        blockLines.push(rawLine.trim());
        continue;
      }
      flushBlock();
    }
    if (mode === 'list') {
      const listMatch = rawLine.match(/^[ \t]+-\s*(.*)$/);
      if (listMatch && currentKey !== null) {
        const val = stripQuotes(listMatch[1]);
        if (val !== '') data[currentKey].push(val);
        continue;
      }
      if (rawLine.trim() === '') continue;
      mode = null;
    }
    if (rawLine.trim() === '' || rawLine.trim().startsWith('#')) continue;
    const keyMatch = rawLine.match(/^([A-Za-z_][\w-]*):(.*)$/);
    if (!keyMatch) continue;
    const key = keyMatch[1];
    const rest = keyMatch[2].trim();
    currentKey = key;
    if (rest === '>' || rest === '>-' || rest === '|' || rest === '|-') {
      mode = 'block';
      blockLines = [];
      data[key] = '';
    } else if (rest === '') {
      mode = 'list';
      data[key] = [];
    } else if (rest.startsWith('[') && rest.endsWith(']')) {
      const inner = rest.slice(1, -1).trim();
      data[key] = inner === '' ? [] : inner.split(',').map((item) => stripQuotes(item)).filter(Boolean);
    } else {
      data[key] = stripQuotes(rest);
    }
  }
  flushBlock();

  return {
    present: true,
    closed: true,
    data,
    bodyStartLine: endIndex + 2,
    rawLines
  };
}

/** GitHub 风格的 Markdown 标题锚点生成器（兼容 ASCII 与 CJK 字符）。 */
export function githubSlug(headingText) {
  let clean = headingText.trim();
  clean = clean.replace(/`([^`]*)`/g, '$1');
  clean = clean.replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1');
  clean = clean.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1');
  clean = clean.replace(/<[^>]+>/g, '');
  clean = clean.toLowerCase();
  clean = clean.replace(/[^\p{L}\p{N}\p{M}\s_-]/gu, '');
  clean = clean.replace(/\s/g, '-');
  return clean;
}

/** 按 CommonMark 剥离围栏代码块，返回 { lines, unclosedFence }。 */
export function proseLines(text) {
  const out = [];
  let fence = null;
  const raw = text.replace(/^\uFEFF/, '').split(/\r?\n/);
  raw.forEach((line, idx) => {
    const m = line.match(/^[ \t]*(?:>[ \t]*)*(`{3,}|~{3,})(.*)$/);
    if (fence) {
      if (m && m[1][0] === fence.ch && m[1].length >= fence.len && m[2].trim() === '') {
        fence = null;
      }
      return;
    }
    if (m && !(m[1][0] === '`' && m[2].includes('`'))) {
      fence = { ch: m[1][0], len: m[1].length, no: idx + 1 };
      return;
    }
    out.push({ line, no: idx + 1 });
  });
  return { lines: out, unclosedFence: fence ? fence.no : null };
}

/** 剥离行内反引号代码片段（同时兼容转义反引号）。 */
function stripInlineCode(line) {
  return line.replace(/\\`/g, '').replace(/(`+)(?:(?!\1)[\s\S])*?\1/g, '');
}

/** 收集 Markdown 文档中的全部合法锚点（标题 slug + HTML id/name）。 */
export function collectAnchors(text) {
  const anchors = new Set();
  const counts = new Map();
  const { lines } = proseLines(text);
  for (const { line } of lines) {
    const heading = line.match(/^\s{0,3}#{1,6}[ \t]+(.+?)(?:\s+#+\s*)?$/);
    if (heading) {
      const base = githubSlug(heading[1]);
      if (base) {
        const seen = counts.get(base) || 0;
        const slug = seen === 0 ? base : `${base}-${seen}`;
        counts.set(base, seen + 1);
        anchors.add(slug);
      }
    }
    for (const m of line.matchAll(/<a\b[^>]*\b(?:id|name)=["']([^"']+)["'][^>]*>/gi)) {
      anchors.add(m[1]);
    }
  }
  return anchors;
}

function normalizeExtendsList(raw) {
  if (raw === undefined) return { ok: true, values: [] };
  if (typeof raw === 'string') {
    const cleaned = raw.trim().replace(/^\.\//, '').replace(/\.md$/, '');
    return cleaned ? { ok: true, values: [cleaned] } : { ok: false, reason: 'extends 不能为空字符串' };
  }
  if (Array.isArray(raw)) {
    if (raw.length === 0) return { ok: false, reason: 'extends 为数组时不能为空' };
    const values = [];
    for (const item of raw) {
      if (typeof item !== 'string' || item.trim() === '') {
        return { ok: false, reason: 'extends 数组元素必须是非空字符串' };
      }
      values.push(item.trim().replace(/^\.\//, '').replace(/\.md$/, ''));
    }
    return { ok: true, values };
  }
  return { ok: false, reason: 'extends 必须是字符串或字符串数组' };
}

function detectExtendsCycles(graph, addError) {
  const state = new Map(); // 0/undefined=unvisited, 1=visiting, 2=done
  const stack = [];
  const reported = new Set();

  const dfs = (node) => {
    state.set(node, 1);
    stack.push(node);
    const deps = graph.get(node) || [];
    for (const dep of deps) {
      if (!graph.has(dep)) continue; // 缺失目标已单独报错
      const depState = state.get(dep);
      if (depState === 1) {
        const startIdx = stack.indexOf(dep);
        const cycle = [...stack.slice(startIdx), dep].join(' -> ');
        if (!reported.has(cycle)) {
          reported.add(cycle);
          addError('EXTENDS_CYCLE', `.agents/playbooks/${node}.md`, `检测到 extends 循环继承：${cycle}`);
        }
      } else if (!depState) {
        dfs(dep);
      }
    }
    stack.pop();
    state.set(node, 2);
  };

  for (const node of [...graph.keys()].sort()) {
    if (!state.get(node)) dfs(node);
  }
}

function checkLinksInFiles(rootReal, files, addError) {
  const anchorCache = new Map();
  const textCache = new Map();
  const readText = (rel) => {
    if (!textCache.has(rel)) textCache.set(rel, fs.readFileSync(path.join(rootReal, rel), 'utf8'));
    return textCache.get(rel);
  };
  const getAnchors = (rel) => {
    if (!anchorCache.has(rel)) anchorCache.set(rel, collectAnchors(readText(rel)));
    return anchorCache.get(rel);
  };
  const normLabel = (s) => s.trim().replace(/\s+/g, ' ').toLowerCase();

  const verifyLinkTarget = (fromRel, lineNo, targetRaw) => {
    const target = targetRaw.trim();
    const stripped = target.replace(/^<|>$/g, '').trim();
    if (!stripped || /^[a-z][a-z0-9+.-]*:/i.test(stripped)) return;
    const hashIdx = stripped.indexOf('#');
    const pathPartRaw = hashIdx >= 0 ? stripped.slice(0, hashIdx) : stripped;
    const fragPartRaw = hashIdx >= 0 ? stripped.slice(hashIdx + 1) : '';
    let pathPart = pathPartRaw;
    let fragPart = fragPartRaw;
    try {
      if (pathPart) pathPart = decodeURIComponent(pathPart);
      if (fragPart) fragPart = decodeURIComponent(fragPart);
    } catch {
      // 保留原始字符用于诊断
    }

    if (!pathPart) {
      if (fragPart && !getAnchors(fromRel).has(fragPart) && !getAnchors(fromRel).has(fragPart.toLowerCase())) {
        addError('LINK_ANCHOR_MISSING', `${fromRel}:${lineNo}`, `页内锚点不存在：#${fragPartRaw}`);
      }
      return;
    }

    const absTarget = path.resolve(path.dirname(path.join(rootReal, fromRel)), pathPart);
    const st = lstatOrNull(absTarget);
    let realTarget = absTarget;
    if (st) {
      if (st.isSymbolicLink()) {
        addError('LINK_ESCAPE_ROOT', `${fromRel}:${lineNo}`, `链接目标不能为符号链接：${target}`);
        return;
      }
      try {
        realTarget = fs.realpathSync(absTarget);
      } catch {
        realTarget = absTarget;
      }
    }
    if (!isInside(rootReal, realTarget)) {
      addError('LINK_ESCAPE_ROOT', `${fromRel}:${lineNo}`, `相对链接越出根目录：${target}`);
      return;
    }
    if (!st || (!st.isFile() && !st.isDirectory())) {
      addError('LINK_TARGET_MISSING', `${fromRel}:${lineNo}`, `相对链接目标不存在：${target}`);
      return;
    }
    if (fragPart) {
      if (!st.isFile() || !realTarget.endsWith('.md')) {
        addError('LINK_ANCHOR_MISSING', `${fromRel}:${lineNo}`, `仅 Markdown 文件支持章节锚点检查：${target}`);
        return;
      }
      const targetRel = toPosix(path.relative(rootReal, realTarget));
      const targetAnchors = getAnchors(targetRel);
      if (!targetAnchors.has(fragPart) && !targetAnchors.has(fragPart.toLowerCase())) {
        addError('LINK_ANCHOR_MISSING', `${fromRel}:${lineNo}`, `链接锚点不存在：${target}`);
      }
    }
  };

  for (const rel of files) {
    const content = readText(rel);
    const { lines, unclosedFence } = proseLines(content);
    if (unclosedFence !== null) {
      addError('UNCLOSED_FENCE', `${rel}:${unclosedFence}`, '代码围栏未闭合，后续链接未受校验');
    }
    const defs = new Set();
    const uses = [];
    for (const { line, no } of lines) {
      const def = line.match(/^ {0,3}\[([^\]]+)\]:\s*(?:<([^>\r\n]+)>|(\S+))/);
      if (def) {
        defs.add(normLabel(def[1]));
        verifyLinkTarget(rel, no, def[2] ?? def[3]);
        continue;
      }
      const prose = stripInlineCode(line);
      for (const m of prose.matchAll(/\]\((?:\s*<([^>\r\n]+)>|\s*([^)\s<>]+))(?:\s+(?:"[^"]*"|'[^']*'|\([^)\r\n]*\)))?\s*\)/g)) {
        verifyLinkTarget(rel, no, m[1] ?? m[2]);
      }
      for (const m of prose.matchAll(/\[([^\]]+)\]\[([^\]]*)\]/g)) {
        uses.push({ label: normLabel(m[2] || m[1]), no });
      }
    }
    for (const use of uses) {
      if (!defs.has(use.label)) {
        addError('LINK_REFERENCE_UNDEFINED', `${rel}:${use.no}`, `引用式链接标签未定义：[${use.label}]`);
      }
    }
  }
}

function checkPrinciplesFile(rootReal, rel, addError) {
  const real = safeExistingFile(rootReal, rel);
  if (!real) return;
  const text = fs.readFileSync(real, 'utf8').replace(/^\uFEFF/, '');
  const lines = text.split(/\r?\n/);

  const sec1Start = lines.findIndex((line) => /^##\s+1\.\s+/.test(line));
  const sec2Start = lines.findIndex((line) => /^##\s+2\.\s+/.test(line));
  if (sec1Start === -1 || sec2Start === -1 || sec2Start <= sec1Start) {
    addError('PRINCIPLES_STRUCTURE_INVALID', rel, '必须包含顺序正确的「## 1. 短索引」与「## 2. 原则叶正文」两节');
    return;
  }

  const indexSection = lines.slice(sec1Start, sec2Start).join('\n');
  const indexBytes = Buffer.byteLength(indexSection, 'utf8');
  if (indexBytes > MAX_PRINCIPLES_INDEX_BYTES) {
    addError(
      'PRINCIPLES_INDEX_TOO_LARGE',
      rel,
      `短索引节字节数超限：${indexBytes}B > ${MAX_PRINCIPLES_INDEX_BYTES}B`
    );
  }

  // 解析短索引表条目
  const indexEntries = new Map();
  for (let i = sec1Start + 1; i < sec2Start; i += 1) {
    const line = lines[i];
    if (!line.startsWith('|')) continue;
    const cells = line.split('|').slice(1, -1).map((c) => c.trim());
    if (cells.length < 2) continue;
    const idMatch = cells[0].match(/^(P\d{2})$/);
    if (!idMatch) continue;
    const id = idMatch[1];
    const anchorMatch = line.match(/\]\(#([^)\s]+)\)/);
    if (!anchorMatch) {
      addError('PRINCIPLES_INDEX_INVALID', `${rel}:${i + 1}`, `短索引条目 ${id} 缺少页内锚点链接 (#...)`);
      continue;
    }
    if (indexEntries.has(id)) {
      addError('PRINCIPLES_INDEX_DUPLICATE', `${rel}:${i + 1}`, `短索引条目重复：${id}`);
      continue;
    }
    indexEntries.set(id, { anchor: anchorMatch[1], line: i + 1 });
  }

  // 解析 §2 中的原则叶正文
  const leafEntries = new Map();
  let fence = null;
  let currentLeaf = null;
  const bodyNonEmpty = (leaf) => leaf.body.some((l) => l.trim() !== '');
  for (let i = sec2Start + 1; i < lines.length; i += 1) {
    const line = lines[i];
    const f = line.match(/^[ \t]*(`{3,}|~{3,})(.*)$/);
    if (fence) {
      if (f && f[1][0] === fence.ch && f[1].length >= fence.len && f[2].trim() === '') fence = null;
      if (currentLeaf) currentLeaf.body.push(line);
      continue;
    }
    if (f && !(f[1][0] === '`' && f[2].includes('`'))) {
      fence = { ch: f[1][0], len: f[1].length };
      if (currentLeaf) currentLeaf.body.push(line);
      continue;
    }
    const h2 = line.match(/^##\s+/);
    if (h2) break;
    const h3 = line.match(/^###\s+(P\d{2})\b(.*)$/);
    if (h3) {
      if (currentLeaf && !bodyNonEmpty(currentLeaf)) {
        addError('PRINCIPLES_LEAF_EMPTY', `${rel}:${currentLeaf.line}`, `原则叶 ${currentLeaf.id} 正文为空`);
      }
      const id = h3[1];
      const headingText = `${id}${h3[2]}`;
      const slug = githubSlug(headingText);
      if (leafEntries.has(id)) {
        addError('PRINCIPLES_LEAF_DUPLICATE', `${rel}:${i + 1}`, `原则叶标题重复：${id}`);
        currentLeaf = null;
      } else {
        currentLeaf = { id, slug, line: i + 1, body: [] };
        leafEntries.set(id, currentLeaf);
      }
      continue;
    }
    if (currentLeaf) currentLeaf.body.push(line);
  }
  if (currentLeaf && !bodyNonEmpty(currentLeaf)) {
    addError('PRINCIPLES_LEAF_EMPTY', `${rel}:${currentLeaf.line}`, `原则叶 ${currentLeaf.id} 正文为空`);
  }

  for (const expectedId of EXPECTED_PRINCIPLE_IDS) {
    if (!indexEntries.has(expectedId)) {
      addError('PRINCIPLES_INDEX_MISSING', rel, `短索引缺少原则条目 ${expectedId}`);
    }
    if (!leafEntries.has(expectedId)) {
      addError('PRINCIPLES_LEAF_MISSING', rel, `正文缺少原则叶标题 ### ${expectedId} ...`);
    }
    if (indexEntries.has(expectedId) && leafEntries.has(expectedId)) {
      const idxItem = indexEntries.get(expectedId);
      const leafItem = leafEntries.get(expectedId);
      if (idxItem.anchor !== leafItem.slug) {
        addError(
          'PRINCIPLES_ANCHOR_MISMATCH',
          `${rel}:${idxItem.line}`,
          `${expectedId} 短索引锚点 #${idxItem.anchor} 与叶标题锚点 #${leafItem.slug} 不一致`
        );
      }
    }
  }
  for (const id of indexEntries.keys()) {
    if (!EXPECTED_PRINCIPLE_IDS.includes(id)) {
      addError('PRINCIPLES_UNKNOWN_ID', `${rel}:${indexEntries.get(id).line}`, `短索引含未预期条目 ${id}`);
    }
  }
  for (const id of leafEntries.keys()) {
    if (!EXPECTED_PRINCIPLE_IDS.includes(id)) {
      addError('PRINCIPLES_UNKNOWN_ID', `${rel}:${leafEntries.get(id).line}`, `正文含未预期原则叶 ${id}`);
    }
  }
}

function checkForbiddenDirectives(rootReal, files, addError) {
  for (const rel of files) {
    const text = fs.readFileSync(path.join(rootReal, rel), 'utf8').replace(/^\uFEFF/, '');
    const lines = text.split(/\r?\n/);
    lines.forEach((line, i) => {
      for (const rule of FORBIDDEN_LINE_RULES) {
        if (rule.re.test(line)) {
          addError('FORBIDDEN_DIRECTIVE', `${rel}:${i + 1}`, `${rule.reason}（命中：${line.trim()}）`);
        }
      }
    });
  }
}

function checkForbiddenFrontmatterModel(rel, fm, addError) {
  let flaggedModel = false;
  for (const rawLine of fm.rawLines) {
    if (FORBIDDEN_FRONTMATTER_MODEL_RE.test(rawLine.trim())) {
      addError('FORBIDDEN_DIRECTIVE', rel, `禁止在 frontmatter 中硬编码厂商模型：${rawLine.trim()}`);
      flaggedModel = true;
    }
  }
  if (!flaggedModel && Object.hasOwn(fm.data, 'model')) {
    const modelVal = fm.data.model;
    if (typeof modelVal === 'string') {
      if (FORBIDDEN_MODEL_VALUE_RE.test(modelVal.trim())) {
        addError('FORBIDDEN_DIRECTIVE', rel, `禁止在 frontmatter 中硬编码厂商模型：${modelVal.trim()}`);
      }
    } else if (Array.isArray(modelVal)) {
      const matchedVendor = modelVal.some((item) => typeof item === 'string' && FORBIDDEN_MODEL_VALUE_RE.test(item.trim()));
      addError(
        'FORBIDDEN_DIRECTIVE',
        rel,
        matchedVendor
          ? `禁止在 frontmatter 列表中硬编码厂商模型：${JSON.stringify(modelVal)}`
          : 'frontmatter 的 model 字段禁止使用列表或非标量值'
      );
    } else {
      addError('FORBIDDEN_DIRECTIVE', rel, 'frontmatter 的 model 字段禁止使用非标量值');
    }
  }
}

/**
 * 对 rootDir 执行全部 execution-playbooks 静态校验。
 * 返回 { ok, root, playbooks, checkedFiles, errors }。
 */
export function validatePlaybooks(rootDir) {
  const errors = [];
  const addError = (code, location, message) => {
    errors.push({ code, location, message });
  };

  let rootReal;
  try {
    rootReal = fs.realpathSync(path.resolve(rootDir));
  } catch {
    addError('ROOT_NOT_FOUND', String(rootDir), `目录不存在或不可访问：${rootDir}`);
    return { ok: false, root: String(rootDir), playbooks: [], checkedFiles: [], errors };
  }
  if (!fs.statSync(rootReal).isDirectory()) {
    addError('ROOT_NOT_DIR', rootReal, `目标不是目录：${rootDir}`);
    return { ok: false, root: rootReal, playbooks: [], checkedFiles: [], errors };
  }

  // 1. 必需支撑文件与目录
  for (const docRel of REQUIRED_AGENT_DOCS) {
    const abs = path.resolve(rootReal, docRel);
    const st = lstatOrNull(abs);
    if (!st) {
      addError('REQUIRED_DOC_MISSING', docRel, `缺少必需文档：${docRel}`);
    } else if (st.isSymbolicLink() || !st.isFile() || !isInside(rootReal, fs.realpathSync(abs))) {
      addError('REQUIRED_DOC_INVALID', docRel, `${docRel} 必须是根内的普通文件`);
    } else if (fs.readFileSync(abs, 'utf8').trim() === '') {
      addError('REQUIRED_DOC_EMPTY', docRel, `必需文档为空：${docRel}`);
    }
  }

  // verify-app-template 或项目专属 verify-<app> 至少存在其一
  const skillsDirAbs = path.resolve(rootReal, '.agents/skills');
  const skillsDirStat = lstatOrNull(skillsDirAbs);
  let verifySkillFiles = [];
  if (skillsDirStat?.isSymbolicLink()) {
    addError('SYMLINK_NOT_ALLOWED', '.agents/skills', '禁止符号链接目录：.agents/skills');
  } else if (skillsDirStat && skillsDirStat.isDirectory()) {
    if (!isInside(rootReal, fs.realpathSync(skillsDirAbs))) {
      addError('PATH_ESCAPE_ROOT', '.agents/skills', '目录真实路径越出根目录：.agents/skills');
    } else {
      for (const entry of fs.readdirSync(skillsDirAbs, { withFileTypes: true })) {
        const entryAbs = path.join(skillsDirAbs, entry.name);
        const entryStat = lstatOrNull(entryAbs);
        if (entry.isSymbolicLink() || entryStat?.isSymbolicLink()) {
          addError('SYMLINK_NOT_ALLOWED', `.agents/skills/${entry.name}`, `禁止符号链接条目：.agents/skills/${entry.name}`);
          continue;
        }
        if (entry.isDirectory() && entry.name.startsWith('verify-')) {
          verifySkillFiles.push(...safeListMarkdownFiles(rootReal, `.agents/skills/${entry.name}`, { recursive: true, addError }));
        }
      }
    }
  }
  if (!verifySkillFiles.some((f) => f.endsWith('/SKILL.md'))) {
    addError('VERIFY_SKILL_MISSING', '.agents/skills/', '缺少 .agents/skills/verify-app-template/SKILL.md（或派生 verify-<app>/SKILL.md）');
  }
  for (const skillRel of verifySkillFiles.filter((f) => f.endsWith('/SKILL.md'))) {
    const text = fs.readFileSync(path.join(rootReal, skillRel), 'utf8');
    const fm = parseFrontmatter(text);
    if (!fm.present || !fm.closed) {
      addError('VERIFY_SKILL_FRONTMATTER_MISSING', skillRel, 'verify-*/SKILL.md 必须包含完整闭合的 YAML frontmatter（--- ... ---）');
      continue;
    }
    const hasDisableGuard =
      fm.data['disable-model-invocation'] === 'true' &&
      fm.rawLines.some((rawLine) => /^disable-model-invocation\s*:\s*true(?:\s+#.*)?$/.test(rawLine.trim()));
    if (!hasDisableGuard) {
      addError(
        'VERIFY_SKILL_INVOCATION_GUARD_MISSING',
        skillRel,
        'verify-*/SKILL.md 的 frontmatter 必须设置布尔值 disable-model-invocation: true，禁止缺失或设为 false'
      );
    }
    checkForbiddenFrontmatterModel(skillRel, fm, addError);
  }

  // 2. Playbooks Frontmatter 与 extends 校验
  const allPlaybookDirMd = safeListMarkdownFiles(rootReal, '.agents/playbooks', { recursive: false, addError });
  const playbookFiles = allPlaybookDirMd.filter((rel) => !IGNORED_PLAYBOOK_FILES.has(path.posix.basename(rel)));
  if (playbookFiles.length === 0) {
    addError('PLAYBOOKS_EMPTY', '.agents/playbooks/', '.agents/playbooks/ 下未找到任何 Playbook（.md）');
  }

  const playbooksByName = new Map();
  const extendsGraph = new Map();

  for (const rel of playbookFiles) {
    const fileBase = path.posix.basename(rel, '.md');
    const text = fs.readFileSync(path.join(rootReal, rel), 'utf8');
    const fm = parseFrontmatter(text);
    if (!fm.present || !fm.closed) {
      addError('FRONTMATTER_MISSING', rel, 'Playbook 必须包含完整闭合的 YAML frontmatter（--- ... ---）');
      continue;
    }

    checkForbiddenFrontmatterModel(rel, fm, addError);

    for (const reqField of ['name', 'description', 'when']) {
      const val = fm.data[reqField];
      if (typeof val !== 'string' || val.trim() === '') {
        addError('FRONTMATTER_MISSING_FIELD', rel, `frontmatter 缺少必填非空字段 ${reqField}`);
      }
    }

    const name = typeof fm.data.name === 'string' ? fm.data.name.trim() : '';
    if (name) {
      if (!PLAYBOOK_NAME_RE.test(name)) {
        addError('FRONTMATTER_INVALID_NAME', rel, `name 必须为小写短横线命名，收到 ${JSON.stringify(name)}`);
      }
      if (name !== fileBase) {
        addError('FRONTMATTER_NAME_MISMATCH', rel, `frontmatter name（${name}）与文件名（${fileBase}）不一致`);
      }
      if (FORBIDDEN_PLAYBOOK_NAMES.has(name)) {
        addError('FORBIDDEN_DIRECTIVE', rel, `禁止保留或引入越界 playbook：${name}`);
      }
      if (playbooksByName.has(name)) {
        addError('PLAYBOOK_DUPLICATE_NAME', rel, `Playbook 名称重复：${name}`);
      } else {
        playbooksByName.set(name, rel);
      }
    }

    const parsedExtends = normalizeExtendsList(fm.data.extends);
    if (!parsedExtends.ok) {
      addError('FRONTMATTER_INVALID_EXTENDS', rel, parsedExtends.reason);
      extendsGraph.set(fileBase, []);
    } else {
      for (const target of parsedExtends.values) {
        if (FORBIDDEN_PLAYBOOK_NAMES.has(target)) {
          addError('FORBIDDEN_DIRECTIVE', rel, `禁止继承越界 playbook：${target}`);
        }
      }
      extendsGraph.set(fileBase, parsedExtends.values);
    }
  }

  for (const [name, deps] of extendsGraph.entries()) {
    for (const dep of deps) {
      if (!extendsGraph.has(dep)) {
        addError(
          'EXTENDS_TARGET_MISSING',
          `.agents/playbooks/${name}.md`,
          `extends 目标不存在：${dep}（期望 .agents/playbooks/${dep}.md）`
        );
      }
    }
  }
  detectExtendsCycles(extendsGraph, addError);

  // 3. 24 条原则短索引与叶正文校验
  checkPrinciplesFile(rootReal, 'docs/agents/execution-principles.md', addError);

  // 4. 全部纳入范围文档的相对链接、锚点与禁用指令扫描
  const existingAgentDocs = REQUIRED_AGENT_DOCS.filter((rel) => safeExistingFile(rootReal, rel) !== null);
  const checkedFiles = [...new Set([...allPlaybookDirMd, ...existingAgentDocs, ...verifySkillFiles])].sort();
  checkLinksInFiles(rootReal, checkedFiles, addError);
  checkForbiddenDirectives(rootReal, checkedFiles, addError);

  return {
    ok: errors.length === 0,
    root: rootReal,
    playbooks: [...playbooksByName.keys()].sort(),
    checkedFiles,
    errors
  };
}

/**
 * 构造包含典型违规项的隔离临时夹具，并调用同一套 validatePlaybooks(tmpDir) 验证静态拦截生效。
 */
export function runInvalidFixtureSelfTest() {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'lazypack-playbooks-invalid-'));
  try {
    const write = (rel, content) => {
      const abs = path.join(tmpDir, rel);
      fs.mkdirSync(path.dirname(abs), { recursive: true });
      fs.writeFileSync(abs, content, 'utf8');
    };

    write('.agents/playbooks/bad-missing-when.md', '---\nname: bad-missing-when\ndescription: missing when field\n---\n\n# Missing When\n');
    write('.agents/playbooks/bad-missing-extends.md', '---\nname: bad-missing-extends\ndescription: missing parent\nwhen: always\nextends: nonexistent-parent\n---\n\n# Missing Extends\n');
    write('.agents/playbooks/cycle-a.md', '---\nname: cycle-a\ndescription: cycle a\nwhen: always\nextends: cycle-b\n---\n\n# Cycle A\n');
    write('.agents/playbooks/cycle-b.md', '---\nname: cycle-b\ndescription: cycle b\nwhen: always\nextends: cycle-a\n---\n\n# Cycle B\n');
    write('.agents/playbooks/bad-link-and-merge.md', '---\nname: bad-link-and-merge\ndescription: bad link and forbidden merge\nwhen: always\n---\n\n[broken](./nope.md#missing)\n\ngh pr merge --auto\n');
    write('docs/agents/execution-principles.md', '# Principles\n\n## 1. 短索引\n\n| ID | Desc | Trigger | Link |\n|---|---|---|---|\n| P01 | x | y | [P01](#p01-read-before-acting) |\n\n## 2. 叶正文\n\n### P01 Read Before Acting\n\nok\n');
    write('docs/agents/subagent-contract.md', '# Contract\n');
    write('docs/agents/engine-tool-map.md', '# Map\n');
    write('.agents/skills/verify-app-template/SKILL.md', '---\nname: verify-app-template\ndescription: template\n---\n\n# Verify\n');

    return validatePlaybooks(tmpDir);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

function parseCliArgs(argv) {
  let root = '.';
  let json = false;
  let invalidFixture = false;
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '-h' || arg === '--help') {
      return { help: true };
    }
    if (arg === '--json') {
      json = true;
    } else if (arg === '--check-invalid-fixture') {
      invalidFixture = true;
    } else if (arg === '--root') {
      if (i + 1 >= argv.length) {
        return { error: '--root 缺少目录参数' };
      }
      root = argv[i + 1];
      i += 1;
    } else if (arg.startsWith('--root=')) {
      root = arg.slice('--root='.length);
      if (!root) return { error: '--root 不能为空' };
    } else {
      return { error: `未知参数：${arg}` };
    }
  }
  return { help: false, root, json, invalidFixture };
}

function formatReport(result, invalidMode) {
  if (invalidMode) {
    const header = result.ok
      ? 'FAIL [invalid-fixture] 预期失败夹具居然未触发错误'
      : `EXPECTED_FAIL [invalid-fixture] 静态检查成功拦截 ${result.errors.length} 处预期错误：`;
    const details = result.errors.map((e) => `  - [${e.code}] ${e.location}: ${e.message}`).join('\n');
    return details ? `${header}\n${details}` : header;
  }
  if (result.ok) {
    return `OK [playbooks] ${result.playbooks.length} 份 playbook、${result.checkedFiles.length} 份文件静态检查全部通过`;
  }
  const lines = result.errors.map((e) => `FAIL [${e.code}] ${e.location}: ${e.message}`);
  lines.push(`静态检查失败：共 ${result.errors.length} 项错误`);
  return lines.join('\n');
}

export function main(argv = process.argv.slice(2)) {
  const opts = parseCliArgs(argv);
  if (opts.error) {
    process.stderr.write(`用法错误：${opts.error}\n`);
    return 2;
  }
  if (opts.help) {
    process.stdout.write(
      '用法: node scripts/check_playbooks.mjs [--root <dir>] [--json] [--check-invalid-fixture]\n'
    );
    return 0;
  }

  if (opts.invalidFixture) {
    const result = runInvalidFixtureSelfTest();
    if (opts.json) {
      process.stdout.write(`${JSON.stringify({ mode: 'invalid-fixture', ...result }, null, 2)}\n`);
    } else {
      process.stdout.write(`${formatReport(result, true)}\n`);
    }
    return result.ok ? 0 : 1;
  }

  const rootAbs = path.resolve(opts.root);
  if (!fs.existsSync(rootAbs) || !fs.statSync(rootAbs).isDirectory()) {
    process.stderr.write(`用法错误：根目录不存在或不是目录：${opts.root}\n`);
    return 2;
  }

  const result = validatePlaybooks(rootAbs);
  if (opts.json) {
    process.stdout.write(`${JSON.stringify({ mode: 'validate', ...result }, null, 2)}\n`);
  } else if (result.ok) {
    process.stdout.write(`${formatReport(result, false)}\n`);
  } else {
    process.stderr.write(`${formatReport(result, false)}\n`);
  }
  return result.ok ? 0 : 1;
}

function isEntryPoint() {
  if (!process.argv[1]) return false;
  try {
    return fs.realpathSync(process.argv[1]) === fs.realpathSync(fileURLToPath(import.meta.url));
  } catch {
    return false;
  }
}

if (isEntryPoint()) {
  process.exit(main(process.argv.slice(2)));
}

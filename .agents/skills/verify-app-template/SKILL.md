---
name: verify-app-template
description: >-
  Project-local verification skill generator and maintenance guide. Creates and maintains
  .agents/skills/verify-<app>/SKILL.md and features/ maps grounded in real runtime surfaces.
disable-model-invocation: true
---

# 项目本地验证技能生成器与维护模板（`verify-app-template`）

本模板用于在目标仓库按需生成并维护项目专属的真实表面验证技能（`.agents/skills/verify-<app>/SKILL.md` 与 `features/*.md`），将功能交付从「只跑了单元测试」推进到「在真实运行表面验证核心用户旅程」。

> **使用前置**：本技能带 `disable-model-invocation: true`，仅在维护者或执行者显式调用时使用，不得配置常驻自动触发，亦不得绕过该保护标志。

相关原则与契约：
- [工程行为原则：P02 以实证收口](../../../docs/agents/execution-principles.md#p02-verify-with-evidence)
- [工程行为原则：P17 严禁削弱验证](../../../docs/agents/execution-principles.md#p17-no-weakening-verification)
- [多宿主/多引擎工具映射表](../../../docs/agents/engine-tool-map.md)
- [features 映射结构说明](./features/README.md)

---

## 三大铁律（任何生成或维护流程都不得违背）

1. **Existing harnesses first（既有夹具优先）**：
   优先复用目标仓库现有的测试运行器、E2E 夹具、CLI 冒烟脚本、Dev Server 启动配置与容器/数据库种子；绝不在已有可靠测试框架之外另起炉灶制造平行验证体系。
2. **Never weaken the journey（绝不削弱验证旅程）**：
   面对真实运行验证失败时，只许修复应用代码或环境接线漏洞；**严禁**删减关键操作步骤、把真实接口替换成假数据 mock、放宽断言阈值或跳过登录/鉴权/持久化步骤来换取通过。
3. **交付前未真实运行过只是草稿（Untested Is Only a Draft）**：
   生成出来的 `verify-<app>/SKILL.md` 与 `features/<slug>.md` 在没有针对真实运行表面完整实跑一遍并记录真实输出之前，**只能标记为「草稿 / 未实跑」**，严禁宣称验证技能或被测旅程已验收通过。

---

## 一、生成项目本地 `verify-<app>` 的六步流程

1. **探测真实运行入口与既有夹具（只读）**：
   检查仓库根清单（`package.json`、`pyproject.toml`、`Cargo.toml`、`go.mod`）、启动脚本、既有 E2E/Playwright/CLI 测试目录及环境变量模板（`.env.example`）；不读取真实密钥文件。
2. **识别核心用户旅程与失败边界**：
   结合项目文档与核心模块入口，列出 3–7 条端到端关键旅程（例如 CLI 子命令冷启动、Web 主流程渲染与状态持久化、API 读写与权限拦截），明确每条旅程的成功判据与禁止削弱的断言点。
3. **创建项目本地技能目录**：
   在目标仓库建立 `.agents/skills/verify-<app>/SKILL.md`（`<app>` 取简洁小写短横线名）及 `.agents/skills/verify-<app>/features/`；所有派生出来的 `verify-<app>/SKILL.md` **必须在 YAML frontmatter 中保留 `disable-model-invocation: true`**，确保真实旅程验证仅在显式点名授权时触发而不被隐式自动调用，且**绝不写入用户级全局 Skill 目录**。
4. **编写 `features/<feature-slug>.md` 映射**：
   按 [features 映射结构说明](./features/README.md) 为每条核心旅程建立单页映射，写明：入口地址/命令、复用的既有夹具、前置条件、不可削弱的旅程步骤、断言与清理步骤。
5. **标注「草稿」状态并首次真实运行**：
   文件落盘后初始状态统一标为 `草稿（未实跑）`。若当前环境具备运行条件且已获授权，从头到尾在真实运行表面执行至少一条核心旅程并记录真实命令、退出码与观测结果；环境不具备条件时诚实保留「草稿 / 未验证」。
6. **纳入复查**：
   确认未写入密钥或绝对私有路径，未修改用户全局配置。

---

## 二、业务或接口变化后的维护流程

每当功能变更触及公共路由、CLI 子命令、数据模型或核心用户流程时：

1. **先查再改**：核对对应 `.agents/skills/verify-<app>/features/<feature-slug>.md` 是否仍匹配最新入口、参数和预期状态码。
2. **保持旅程强度**：若需求扩大，则追加断言或新增旅程步骤；仅当产品规格已明确移除旧行为时，才在注明原因的前提下替换废弃步骤（遵循「Never weaken the journey」）。
3. **改后必复跑**：修订后的旅程文件在重新真实运行通过前，其最新变更状态记为「待实跑草稿」，不得沿用变更前的历史通过记录冒充最新验收。

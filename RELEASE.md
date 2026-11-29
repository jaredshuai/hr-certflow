<!-- lazypack:start block=release-discipline src=DECISIONS.md@0.7.0 gen=cee4751c0d95793d input=138ed50eca62cedc fp=7b484666e98fd769 -->
# 发版与提交纪律 (RELEASE)

> 派生自 lazypack-discipline 固定层 DECISIONS.md@0.7.0（依据 lazypack-setup 内置快照编译，来源内容标识: 6f537b1ef390cbbfa9cea245fc615cb5f727fe2b；离线事实源查阅 lazypack-setup/references/DECISIONS.md）§5。

## 1. 提交与版本规则（固定段）

### 1.1 提交头 (Conventional Commits 1.0.0)
- 格式：`type(scope)!: 描述`
- 允许的 8 个 Angular type：`build`, `ci`, `docs`, `feat`, `fix`, `perf`, `refactor`, `test`，加上 `chore`, `revert`。
- 破坏性改动使用 `!` 或正文注明 `BREAKING CHANGE`。
- 脚注用 `Refs #n` 关联 issue（阶段性进展），用 `Closes #n` 关闭 issue（满足关闭条件）。

### 1.2 提交正文 (Google CL 规范)
- 第一行独立说清「改了什么」。
- 正文说清「为什么做此改动」、有哪些未做完或折衷之处、关联的 Issue / Bug 号。

### 1.3 版本号映射 (SemVer 2.0.0)
- `!` 或 `BREAKING CHANGE` -> Major 升级 (`vX.0.0`)
- `feat` -> Minor 升级 (`v0.X.0`)
- `fix` / `perf` -> Patch 升级 (`v0.0.X`)
- 其他 type 不触发版本发版。
- 每次发版必须在 Git 打对应版本标签（如 `v1.2.0`）。
- 变更记录 `CHANGELOG.md` 遵循 Keep a Changelog 1.1.0 格式：版本区段由提交历史经 `node scripts/changelog.mjs release --version <x.y.z>` 在发版时编译生成，结构以 `node scripts/changelog.mjs check` 校验，不手写条目；文件缺失时经 `node scripts/changelog.mjs init` 播种一次（setup 或人工执行，已存在则不覆盖）。
<!-- lazypack:end block=release-discipline -->

## 2. 项目打包与发布（项目层）

> 本区位于受管托管块之外，记录**这个项目怎么打包、怎么发布**。唯一操作手册是 [`docs/release-runbook.md`](docs/release-runbook.md)；本区只做索引与口径澄清，不另立第二套流程。以下事实来自 2026-11-29 对 runbook 与 `.github/workflows/*.yml` 的阅读；引入本文件的 PR 未执行任何发布步骤，下列发布命令在该 PR 中均为**未验证**（沿用既有 runbook 与工作流）。

### 2.1 打包形态

- 产物是两个容器镜像：`ghcr.io/jaredshuai/hr-certflow-api:<tag>` 与 `ghcr.io/jaredshuai/hr-certflow-web:<tag>`；`<tag>` 缺省为 12 位 GitHub SHA。
- 镜像只由 GitHub Actions 的 `release.yml` 构建并推送。本机 `docker build` 只是试打，不构成发版。
- 后端镜像依赖用 `uv sync --locked` 安装；前端基线为 Node.js 24。

### 2.2 发布入口

| 目的 | 入口 | 说明 |
|---|---|---|
| dev 晋升 | `gh workflow run release.yml --ref main -f environment=dev [-f image_tag=<tag>]` | 构建并推送镜像 → 更新 `deploy/gitops/dev/values.yaml` → 共享 k3s 冒烟 |
| release 晋升 | `gh workflow run promote-existing-image.yml --ref main -f environment=release -f image_tag=<dev-validated-tag> -f operation=promote` | 不重建镜像；同一 tag 必须先通过 dev 冒烟 |
| 回滚 | 同上，`-f operation=rollback -f image_tag=<last-known-good-tag>` | 回滚是 GitOps values 晋升，不走 `release.yml` |
| 复验冒烟 | `gh workflow run shared-k3s-smoke.yml` | 基础设施变更后对既有 tag 重跑冒烟 |
| HR 场景证据 | `gh workflow run hr-scenario-evidence.yml` | 只读取证，采集完整 HR 业务闭环的非敏感证据 |

完整参数、检查项与故障交接模板见 runbook 对应章节。Argo CD 自动同步与运行时密钥由平台侧拥有，密钥不进本仓。

### 2.3 版本标签与发版完成认定

- **标签由谁打**：仓库当前没有任何 git 版本标签，日常路径的镜像 tag 由 `release.yml` 按 SHA 生成。`release.yml` 同时监听 `v*` 标签推送与 GitHub Release 发布，但这两条触发目前都**无法完成 GitOps 晋升**：`actions/checkout` 在标签/Release 事件下检出的是 detached tag，而 `release.yml` 的「Commit promotion」步骤使用不带参数的 `git push`；detached HEAD 没有可推送的分支，该步骤会失败，`deploy/gitops/release/values.yaml` 不会更新（镜像仍会构建并推送）。所以这两条路径只能用于试构建，不是可用的发版路径；可用路径是 §2.2 的手动 `workflow_dispatch --ref main`。另外，基于新 tag 创建 Release 会同时触发 `push: tags` 与 `release: published` 两次运行，造成重复构建；这里不存在「两次 GitOps 提交竞态」——两次都会在 `git push` 处失败。标签只能由人推送；是否按 §1.3 启用 SemVer 标签**待维护者裁定**，未裁定前不要假定存在自动打标签。
- **与 CI 的先后**：PR 通过 CI → 合并 `main` → 手动触发 dev 晋升 → dev 冒烟通过 → 手动触发 release 晋升 → release 冒烟通过。标签/Release 触发路径（当前不可用，见上）即使修复也会跳过「先 dev 后 release」，使用前须自行确认该提交已在 dev 验证。
- **发版完成认定**（沿用 runbook）：dev 晋升以共享 k3s 冒烟门禁通过为准；release 晋升以 `promote-existing-image.yml` 的 release 冒烟通过为准。两者的冒烟作业都只在 `SHARED_K3S_SMOKE_ENABLED=true` 时运行，未开启时冒烟被跳过、不构成完成认定。Web/API 冒烟只证明运行时健康，完整 HR 业务闭环以 `hr-scenario-evidence.yml` 的证据为准。
- 本机试打不等于发版；不发版就不打版本标签；移动已推送标签须显式授权。

### 2.4 本仓与固定段的对应关系

- 块内固定段提到的 `CHANGELOG.md` 与 `scripts/changelog.mjs` 在本仓**尚未播种**（lazypack Phase 1a 试点只装配纪律文档与提交前 hook）；播种前不手写变更记录，是否启用待维护者裁定后另开实施票。

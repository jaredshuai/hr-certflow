# 变异测试（夜跑质检层）

变异测试是 CI 四门禁（format / lint / type / test）之外的**补充质检层**：把源码
机械地改坏一小处（运算符翻转、常量加减一、条件取反……），逐个确认现有用例
能否发现。「改坏了测试仍然全绿」的位置就是测试缺口。

- **不进 pre-commit，不进 PR 门禁**：首轮试点单次实跑约 4.5 分钟，按夜跑节奏用。
- **工具**：mutmut 2.5.1（`mutmut<3`；3.x 不再写 `.mutmut-cache`，配方链路读不到）。
- **来源**：[lazypack-discipline](https://github.com/jaredshuai/lazypack-discipline) 的
  `mutation-testing` 配方（recipe v1.2.0，上游 `f1248d1`）。`scripts/` 下 6 个工具脚本由配方**逐字分发**
  （5 个核心脚本文件头带 `@version 1.2.0`，加 1 个 Bash runner），升级方式见文末。
  v1.2.0（上游 [PR #155](https://github.com/jaredshuai/lazypack-discipline/pull/155)）新增
  `mutmut_nightly.py run-tests` 进程内 pytest 退出码归一、允许解析纯删除 diff，并补齐 `not`
  移除分类（统一报告契约 v1.3）。格式契约与运营手册：
  [运营手册](https://github.com/jaredshuai/lazypack-discipline/blob/main/docs/quality-gates/mutation-testing.md)、
  [夜跑闭环](https://github.com/jaredshuai/lazypack-discipline/blob/main/docs/quality-gates/nightly-mutation-loop.md)。

## 首轮试点范围

| 文件 | 职责 | 变异体 | Killed | Survived | 分数 |
| --- | --- | ---: | ---: | ---: | ---: |
| `backend/app/services/audit.py` | 审计载荷脱敏、审计写入 | 127 | 101 | 26 | 79.53% |
| `backend/app/services/notifications.py` | Webhook URL 脱敏、渠道分派、投递原因码 | 122 | 77 | 45 | 63.11% |
| 合计 | | 249 | 178 | 71 | **71.49%** |

选这两个文件的原因：都是安全相关的纯逻辑（凭据脱敏、渠道分派），守护用例是
不依赖数据库的快速单元用例；而且把慢用例 `test_access_wiring` /
`test_trusted_proxy` 也放进来（除 helm 渲染与 deploy 脚本用例外的全部非数据库
用例，29 个文件）重跑一轮，这两个文件的逐个变异体结果与快速守护集完全一致
（实测），不存在「因为少跑了用例才存活」的误报。

暂不纳入的文件与原因（`deps.py` 一行是实测结论，其余是只数了变异体、没有实跑的静态盘点）：

| 文件 | 原因 |
| --- | --- |
| `backend/app/api/deps.py` | 73 个变异体，完整分数 83.56%。4 个变异体只有慢用例 `test_access_wiring` / `test_trusted_proxy` 才能杀死，而把这两个文件放进 runner 会让每个存活变异体多花约 6 秒（整轮 14 分钟）。要么连慢用例一起纳入并接受预算，要么等 coverage 用例选择。 |
| `backend/app/api/access.py` | 54 个变异体（未实跑）：守护用例 `test_access_wiring` 单文件约 5 秒。 |
| `backend/app/core/config.py` | 139 个变异体（未实跑）：主体是 `Settings` 的 pydantic 字段默认值，按配置层处理属于结构性豁免；`parse_trusted_proxy_networks` / `validate_auth_settings` 两个纯函数值得纳入，但 mutmut 只能按文件圈范围，没法把它们单独拎出来。 |
| `backend/app/services/certificates.py` | 143 个变异体（未实跑）：证书状态的核心用例需要 `DATABASE_URL`，纯单元环境下会 skip，直接跑会把「没连库」误报成存活。 |
| `frontend/` | 用的是 `node:test`，Stryker 没有对应 runner（配方里提到可兜底的 `@stryker-mutator/command-runner` 已从 npm 下架）。 |

## 文件清单

| 路径 | 作用 |
| --- | --- |
| `setup.cfg` | `[mutmut]` 段：变异范围、测试目录、runner。mutmut 2.x 只读当前目录的配置，所以必须在仓库根。 |
| `pytest-mutation.ini` | 守护用例集（有序）与 pytest 开关，被 `setup.cfg` 的 runner 以 `-c` 引用；日常 pytest 不读它。 |
| `backend/pyproject.toml` 的 `mutation` extra | 声明 `mutmut<3`。`uv sync --extra dev` 不安装，不影响 CI 与镜像构建。 |
| `scripts/mutation-baseline.mjs` | 基线 init / check / update（棘轮只涨不跌）。配方分发。 |
| `scripts/parse-stryker-report.mjs` | Stryker 报告解析器。配方分发，本仓暂未用到（前端无 Stryker runner）。 |
| `scripts/parse_mutmut_report.py` | `.mutmut-cache` + `mutmut show all` → 统一变异体报告（契约 v1.3，输出保留 mutmut 原生 `nativeId`）。配方分发。 |
| `scripts/mutmut_nightly.py` | 本地 runner 与 Actions 共用的 mutmut 版本检查、超时参数、缓存完成/范围校验、六类结果导出与进程内 `run-tests` 退出码归一。配方分发。 |
| `scripts/create-mutation-issues.mjs` | 统一报告 → 按文件分组的补测 issue + `.mutation-queue/` 队列文件。配方分发。 |
| `scripts/nightly-mutation-runner.sh` | 本地一条龙包装脚本（cron / systemd 触发面）。配方分发。 |
| `.github/workflows/nightly-mutation-py.yml` | GitHub Actions 变异测试入口，仅保留手动 `workflow_dispatch`（默认 `--dry-run` 预览，勾选 `create_issues` 才实建补测 issue）；定时夜跑已迁出至公司多机弹性常驻池。 |
| `docs/setup/mutation-testing.{service,timer}`、`docs/setup/crontab.example` | 本地定时模板，默认不启用。 |
| `.mutation-baseline.json` | 变异分数基线，**提交进版本库**（棘轮依赖它）。 |
| `.equivalent-mutants.json` | 可选，等价变异体豁免清单，评审后提交。 |

每轮运行的产物（`.mutmut-cache`、`.mutmut-show-all.txt`、`.mutmut-run-output.txt`、
`mutmut-results-export.json`、`unified-mutation-report.json`、`.mutation-queue/`）已加进
`.gitignore`，不提交。

## 本地运行

```bash
# 1. 安装（mutmut 只在叠加 mutation extra 时进入 backend 虚拟环境）
uv sync --project backend --extra dev --extra mutation --locked

# 2. 只跑变异测试（必须在仓库根目录）。想让结果全量重算就先删 .mutmut-cache
PATH="$PWD/backend/.venv/bin:$PATH" mutmut run

# 3. 或者一条龙：实跑 -> 解析 -> 导出并基线检查 -> 补测 issue（--dry-run = 零 gh 调用）
#    配方 runner 经 scripts/mutmut_nightly.py 校验完成信号、SQLite 结构与变异范围，
#    全量命中缓存的重跑不再被误判成「陈旧缓存」而以退出码 2 失败，无需先删缓存
PATH="$PWD/backend/.venv/bin:$PATH" scripts/nightly-mutation-runner.sh --lang py --dry-run
```

`mutmut run` 在有存活变异体时以非零码退出（退出码是结果类别的按位或：2 有存活、
4 有超时、8 有可疑、1 致命错误），这是预期结果，不是故障。

注意：

- **mutmut 会就地改写被变异的源文件再还原**，必须在干净的工作区里串行运行；
  中途崩溃时源码可能停在变异状态，`git status` 能看出来（同目录会留 `.bak`）。
- **改了 runner 或范围之后先删 `.mutmut-cache`**：mutmut 2.x 的结果缓存与基线
  耗时只按测试文件内容取 hash，只改 runner 不会让旧结果失效。
- runner 的用例集里带 `--continue-on-collection-errors`，不能去掉：被变异模块在
  import 期崩溃时 pytest 默认退出码是 2，而 mutmut 2.x 只把退出码 1 当作
  「测试失败」，其余一律记成存活。

## 夜跑闭环

```
mutmut_nightly.py run       -> 校验完成信号 / SQLite 结构 / 变异范围，产出 .mutmut-cache
mutmut show all + parse_mutmut_report.py
                             -> unified-mutation-report.json（存活/可疑变异体，带替换片段与原生 nativeId）
mutmut_nightly.py export    -> mutmut-results-export.json  （六类状态的 id 清单）
mutation-baseline.mjs init|check   （首轮冻结，之后只涨不跌；回归退出码 2）
create-mutation-issues.mjs         （按文件分组：GitHub issue + .mutation-queue/*.json）
```

- **分数口径**：`score = (killed + timeout) / total × 100`（百分制）。Timeout 计入检出，
  Suspicious（测试明显变慢但没超时）不计入。
- **基线**：`.mutation-baseline.json` 记录 score / killed / survived / total。
  补测合入让分数上涨后执行 `mutation-baseline.mjs update` 再提交基线；
  分数下降时 workflow 失败并中止 issue 创建，由人先处理。
  变异范围或工具变化后基线不可比，手动删掉重新 `init`。
- **等价变异体**：确认某条存活变异体在任何输入下行为都不变时，不要硬写测试，
  按[豁免格式](https://github.com/jaredshuai/lazypack-discipline/blob/main/docs/formats/equivalent-mutants.md)
  记入 `.equivalent-mutants.json`（reason 必填且可检验），下一轮起不再出现在 issue 里。
  匹配键是 `file + line + mutationType` 三元组，`mutationType` 取统一报告的
  25 值闭集；同一行同类型有多条变异体时，命中即全部剔除，因此审查必须覆盖该位置
  的全部同类型变异体。
- **实建 issue**：与 open 状态的同名 issue 按文件去重，重复夜跑只跳过不重复建。

本地与 Actions 共用 `scripts/mutmut_nightly.py`：校验 mutmut 版本（>=2.5.1,<3）、
本轮完成信号（输出含 `2. Checking mutants`）、`.mutmut-cache` 的 SQLite 结构与
当前 `paths_to_mutate` / `paths_to_exclude` 范围，并每轮重新导出六类状态供基线检查。
致命错误位、越界退出码、中途 traceback、缺失完成信号、损坏缓存与范围不符都在
实跑步骤裁决为失败；**合法全缓存命中重跑**（mutmut 不重写 `.mutmut-cache`）经
上述校验后放行，不再误报退出码 2。

统一报告保留排序 ID `id` 与可交给 `mutmut show` / `mutmut apply` 的原生 `nativeId`；
字符串 `XX…XX` 包裹、实参变 `None`、注解 `|` → `&` 等形态各有独立分类
（不再是旧版笼统的 `Unknown`）。建单脚本默认加载当前目录的
`.equivalent-mutants.json`，并支持 `--labels` / `--label` 自定义与追加标签、
`--min-survivors` 设置每文件最少存活数阈值（低噪防重开）。

## 启用夜跑

### GitHub Actions（仅手动触发）

定时夜跑已迁出 GitHub Actions 至公司多机弹性常驻池，`.github/workflows/nightly-mutation-py.yml`
已移除 `schedule` 触发器，仅保留 Actions 页面手动触发（`workflow_dispatch`）作为按需复跑与排障入口：

- 手动触发默认 `--dry-run`（零 `gh` 调用，只上传 `.mutation-queue/` 预览与报告产物）。
- 勾选 `create_issues` 才真正建**按文件分组**的补测 issue：与 open 状态的同名 issue 去重，
  凭据用仓库自带的 `GITHUB_TOKEN`，无需额外 secret。

### 本机 cron / systemd

模板在 `docs/setup/`，二选一，启用步骤见文件头。两处适配：

- 这台机器的时区是 `America/New_York`，timer 的时间带了 `UTC` 后缀（北京时间
  03:00），cron 示例按本地时间换算过，改时间时注意换算。
- 防重叠由包装脚本自身的项目级互斥锁（项目根 `.mutation-nightly.lock/`，原子
  mkdir）负责，cron 示例不再需要 `flock`；全量命中 `.mutmut-cache` 缓存的重跑
  经完成信号与范围校验后放行，模板也不再需要每轮先删缓存。

## 首轮实测数据（2026-11-27，jxccs）

环境：Python 3.12.12、pytest 9.0.3、mutmut 2.5.1、Node 26.4.0；配方脚本来自
lazypack-discipline `9746a99`（@version 1.0.0）。mutmut 2.x 是**串行**的（单进程
逐个变异体，不随核数扩展），每个变异体都重新起一次 pytest。

| 轮次 | 变异范围 | 守护用例 | 基线耗时 | 总耗时 | Total | Killed | Survived | Timeout | Suspicious | 分数 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A（探索） | 3 文件（含 `deps.py`） | 除 helm / deploy 脚本用例外的全部非数据库用例（29 个文件） | 7.3s | 14m24s | 322 | 239 | 83 | 0 | 0 | 74.22% |
| B（探索） | 3 文件（含 `deps.py`） | 快速守护集（27 个文件） | 1.3s | 5m54s | 322 | 235 | 87 | 0 | 0 | 72.98% |
| C（**首轮定稿**） | 2 文件 | 快速守护集 | 1.3s | **4m35s** | 249 | 178 | 71 | 0 | 0 | **71.49%** |

- A → B 只差 4 个 `deps.py` 变异体（只有慢用例能杀死）；`audit.py` 与
  `notifications.py` 的结果在两轮之间逐条一致。
- Timeout / Suspicious 均为 0。mutmut 2.x 没有 Stryker 的 NoCoverage 类别；
  本轮没有启用 coverage 用例选择，untested / skipped 也是 0。
- 耗时几乎全在「每个变异体起一次 pytest」上：被杀死的变异体约 0.9 秒
  （首个失败即停），存活的要跑完守护集。

### 存活变异体的信噪比（71 条）

| 类别 | 条数 | 占比 | 说明 |
| --- | ---: | ---: | --- |
| 真缺口，高价值 | 17 | 24% | 安全 / 业务行为没被任何用例约束 |
| 真缺口，中价值 | 45 | 63% | 边界值、结果契约、未覆盖分支 |
| 噪声 | 9 | 13% | 等价变异体、日志文案、超时时间常量 |

71 条存活背后大约只有 20 处独立缺口：同一处缺口会裂成多条记录（敏感键名 9 条、
飞书 / 钉钉分派 8 条、邮件成功路径 14 条），一条参数化用例就能全部杀死。

抽样复核（在分析副本上 `mutmut apply` 后对比行为）：

| 变异体 | 原代码 | 变异后 | 判定 |
| --- | --- | --- | --- |
| `audit.py` L26 敏感键 `"password"` → `"XXpasswordXX"` | `{"password": "***"}` | `{"password": "hunter2"}` | **真缺口**：键名屏蔽表里 9 个词条没有被用例逐个钉住 |
| `notifications.py` L76 `"feishu"` → `"XXfeishuXX"` | 飞书渠道 `status: "sent"` | `status: "skipped"` | **真缺口**：`send_to_hr` 只被用 wecom / email 跑过，飞书、钉钉分派没有任何用例 |
| `audit.py` L116 截断计数 `-` → `+` | `__truncated_keys__: 1` | `__truncated_keys__: 101` | **真缺口**：字典超过 50 个键的截断分支从未被用例走到 |
| `notifications.py` L96 日志文案加 `XX` | 返回值相同 | 返回值相同 | **噪声**：只影响日志文本 |
| `deps.py`（探索轮）L29 注解 `str | None` → `str & None` | 行为相同 | 行为相同 | **等价变异体**：`from __future__ import annotations` 下注解不求值 |

`deps.py` 探索轮的 12 条存活里值得补的两处（都只在非数据库用例范围内成立）：
无操作人时的 `401` 状态码改成 `402` 没有被断言；`audit_actor_name` /
`audit_request_id` / `audit_ip_address` 三个辅助函数的非空返回路径没有用例。

## 补测闭环实测（2026-11-30，jxccs）

消化首轮夜跑自动建单的 Issue #55（`audit.py`，26 条）与 #56（`notifications.py`，45 条）：
只补测试、不改 `backend/app/` 业务代码，清缓存后按 `setup.cfg` 完整重跑（守护用例集
基线 1.7s，总耗时 3m51s；Timeout / Suspicious 均为 0）。

| 文件 | 变异体 | Killed | Survived | 分数 |
| --- | ---: | ---: | ---: | ---: |
| `backend/app/services/audit.py` | 127 | 101 → 126 | 26 → 1 | 79.53% → 99.21% |
| `backend/app/services/notifications.py` | 122 | 77 → 112 | 45 → 10 | 63.11% → 91.80% |
| 合计 | 249 | 178 → 238 | 71 → 11 | **71.49% → 95.58%** |

`.mutation-baseline.json` 同步棘轮到 95.58（killed 238 / survived 11 / total 249）。

补齐的真实缺口（按行为聚类，用例在 `test_audit_payload_sanitization.py` 与
`test_notification_router.py`，均已加入守护用例集）：

- `audit.py`：敏感键屏蔽表 15 个词条逐个钉住（首轮 9 个词条没有用例）；None / 数值 /
  布尔原样透传；字典超 50 键、列表超 20 项、字符串超 512 字符的截断边界与计数；
  dict 与 list 合计的深度上限（列表分支的深度递增从未被约束）；`load_audit_logs_for_resources`
  的空入参短路、查询形状（文本 ID、倒序、默认 `LIMIT 100`）、按 id 去重与倒序；掩码只保留
  成对的真实引号。
- `notifications.py`：飞书 / 钉钉 / 企微逐渠道分派到各自 URL 与各自消息体（首轮只跑过
  wecom / email）；未配置渠道与未知渠道 skipped 且零请求；邮件三项前置条件缺一即 skipped
  并给出原因码；邮件成功路径的 Subject / From / To / 正文与 SMTP 对话顺序（STARTTLS →
  登录 → 发送，空密码传空串）；多渠道结果保序且单渠道失败不影响其余渠道；失败日志只含
  原因码不含凭据；无 path 的 Webhook 地址规范化为 `scheme://host/`。

### 剩余 11 条存活体的分类

（2026-11-30 首轮补测后的分类；行号随 `notifications.py` 后续改动漂移，以
`.equivalent-mutants.json` 里登记的当前行号为准。配方升级到 v1.1.0 后这 11 条
已全部登记为豁免，理由逐条写明「现象 / 论证 / 失效条件」。）

| 类别 | 条数 | 位置 | 处置 |
| --- | ---: | --- | --- |
| 等价变异体，已登记 `.equivalent-mutants.json` | 1 | `audit.py:131` `{"value": sanitized}` 不可达分支（equiv-001） | 下一轮起不再进 issue |
| 等价但未登记 | 2 | `notifications.py` From 兜底值：只在 `send_to_hr` 的 mail_from 前置条件下不可达；注解 `\|` → `&`（PEP 563 下不求值） | 配方升级后登记为 equiv-009 / equiv-003 |
| 日志文案 | 2 | `notifications.py` 两处 `logger.warning` 模板 | 不写文案断言；「日志含原因码、不含凭据」已由用例约束 → equiv-005 / equiv-007 |
| 超时常量 | 2 | `notifications.py` 两处 `timeout=15` | 不钉常量 → equiv-006 / equiv-011 |
| 内部不变式的异常文案 | 2 | `notifications.py` 未知渠道 / 未配 SMTP 两处抛错 | 两处抛错经 `send_to_hr` 不可达（未知渠道、未配 SMTP 都走 skipped），不钉文案 → equiv-008 / equiv-010 |
| 结构属性 / 附带默认值 | 2 | `notifications.py` `frozen=True`；`resource_id=None` 默认值 | 无消费方区分，不为分数写伪测试 → equiv-002 / equiv-004 |

- 旧版解析器把 `notifications.py:64` 的两条变异（注解 `|` → `&` 与 `resource_id`
  默认值 `None` → `""`）都归到 `Unknown`，三元组碰撞导致按豁免格式 §4.4 整组不能豁免；
  新版解析器分别归类为 `ArithmeticOperator` 与 `KeywordLiteral`，两条得以独立登记。
- 其余各条按 `file + line + mutationType` 三元组精确命中，不再落进补测 issue。

### 配方升级 v1.1.0 实测（2026-12-03，jxccs）

删 `.mutmut-cache` 后按 `setup.cfg` 完整实跑一轮（255 个变异体，Timeout /
Suspicious 均为 0）。本轮同时把 `notifications.py` 里 OTel 埋点新增的 6 条真实缺口
用 `test_telemetry.py` 补测关闭（`business_span` / `mark_span_error` 的 span 名、
`batch.size` 属性、失败渠道判定），并把该文件加入 `pytest-mutation.ini` 守护用例集。

| 指标 | 升级前（配方 v1.0.0） | 升级后（配方 v1.1.0） |
| --- | --- | --- |
| 变异体 / Killed / Survived | 249 / 238 / 11 | 255 / 244 / 11 |
| 分数（`score = (killed + timeout) / total`） | 95.58% | **95.69%**（基线检查 PASS，delta +0.11） |
| 解析器 `Unknown` 归类 | 5 / 11（45%） | **0 / 11（0%）** |
| 统一报告带 mutmut 原生 `nativeId` | 否 | **是（11 / 11）** |
| 豁免过滤后建单 | 11 条存活全部进 issue | **0 条**（11 条全部命中豁免，`staleExemptionIds` 为空） |
| 全缓存命中重跑（代码未变） | runner 退出码 **2**（误判失败） | runner 退出码 **0** |

解析器分类对比（同一份 `.mutmut-cache`、同一份 `mutmut show all` 输出）：

| 归类 | v1.0.0 | v1.1.0 |
| --- | ---: | ---: |
| `StringLiteral` | 0 | 6 |
| `NumberLiteral` | 2 | 2 |
| `KeywordLiteral` | 1 | 2 |
| `KeywordArgument` | 3 | 0 |
| `ArithmeticOperator` | 0 | 1 |
| `Unknown` | **5** | **0** |

v1.0.0 无法归类的 5 条（`audit.py:131` 的 `{"value": sanitized}` 键名、
`notifications.py:64` 的注解 `|` → `&` 与默认值 `None` → `""`、两处异常文案）
在 v1.1.0 全部落到具体类型；其中注解 `|` → `&` 与默认值 `None` → `""` 原本因
同归 `Unknown` 而撞同一三元组、按豁免格式 §4.4 无法分开登记，现在可以各自登记。

## 实测踩坑

mutmut 2.5.1：

- 没有并发：单进程串行，耗时 ≈ 变异体数 × 单次 pytest 时间。
- `tests_pass` 只把 pytest 退出码 1 当失败；收集错误（退出码 2，例如 import 期
  崩溃）会被记成存活，runner 必须带 `--continue-on-collection-errors`。
- 配置文件只在选项取值为假时才生效：`test_time_multiplier`（默认 2.0）写在任何
  配置文件里都被忽略；`test_time_base`（默认 0.0）在 `setup.cfg` 里会拿到字符串，
  出现被杀死的变异体时直接 `TypeError`。
- `paths_to_mutate` 与 `runner` 必须写成单行（ConfigParser 会把续行原样保留成换行符）。
- `paths_to_mutate` 里不存在的路径被静默丢弃。
- 改 runner 不会让缓存失效（见上）。
- 类型注解里的 `|` 会被变异成 `&`，只有在该注解不被运行时求值时才等价：
  `from __future__ import annotations` 下的延迟求值保证不被求值，但引入
  `get_type_hints()` / Pydantic 等运行时解析后 `str & None` 会抛 `TypeError`，
  那时它是真实缺口而非等价体（配方运营手册 §3.4.6 同一口径）。
- 会被就地改写源文件，恢复后文件 mtime 变化（内容不变）。
- mutmut 2.x 没有一键导出 JSON 的子命令（`results` 是人读文本、`junitxml` 是 XML）；
  官方 `mutmut result-ids <status>` 按状态取 id 清单，是基线统计的唯一来源。

## 扩面

1. 把新模块加进 `setup.cfg` 的 `paths_to_mutate`，把它的守护用例加进
   `pytest-mutation.ini` 的 `testpaths`（越直接的越靠前）。
2. 删除 `.mutmut-cache` 重跑一轮，看耗时；单轮预算按夜跑可接受的上限定。
3. 核对 `mutmut results` 里的文件清单与预期一致（不存在的路径会被静默丢弃）。
4. 范围变了基线不可比：删除 `.mutation-baseline.json` 后重新 `init` 并提交。

## 升级配方脚本

`scripts/` 下的工具脚本不是托管配置，升级靠手动：从 lazypack-discipline 的
`skills/lazypack-setup/assets/mutation/scripts/` 重新复制**整套 6 个文件**
（`mutation-baseline.mjs`、`parse-stryker-report.mjs`、`parse_mutmut_report.py`、
`mutmut_nightly.py`、`create-mutation-issues.mjs`、`nightly-mutation-runner.sh`），
核对 5 个核心脚本的 `@version` 一致，再删 `.mutmut-cache` 重跑一轮。

本仓自 v1.1.0 起不再有本地脚本补丁：旧版唯一的本地改动（`create-mutation-issues.mjs`
给 `gh issue list` 加 `--limit 1000`）已被上游吸收（上游 `GH_LIST_LIMIT = '1000'`），
其余旧版缺口（缓存新鲜度误判、py 链路不导出结果、解析器大量 `Unknown`、无原生
id、标签写死）也均在上游 PR #144 内解决，当前已同步至配方 v1.2.0（上游 `f1248d1`）。
升级后只需保留本仓的运营差异：Actions 仅保留手动 `workflow_dispatch`（定时夜跑由公司多机弹性常驻池调度）、
安装路径（uv + backend 虚拟环境）、手动触发默认 `--dry-run`（勾选 `create_issues` 才实建）与试点范围。

升级后校验清单：

1. `git hash-object` 逐个比对上游 blob，确认逐字分发。
2. `node --check scripts/*.mjs` 与 `python -m py_compile scripts/*.py` 通过。
3. 删 `.mutmut-cache` 后完整实跑一轮，比对统一报告的存活体三元组与
   `.equivalent-mutants.json` 的登记项一一对应（无陈旧条目、无漏豁免）。
4. `mutation-baseline.mjs check` 无回归。
5. `create-mutation-issues.mjs --dry-run` 核对过滤与去重效果。
6. `nightly-mutation-runner.sh --lang py --dry-run` 跑通，再用同一缓存复跑一次，
   确认不再误报退出码 2。

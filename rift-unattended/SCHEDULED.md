---
name: rift-unattended
description: "在原 Paseo 会话中并行调度长时间无人值守任务，管理台账、Codex/Pi goal、30 分钟 heartbeat、按宿主分派的开发和独立验收子会话，以及 macOS/Linux 停滞巡查。适用于用户明确要求无人值守、unattended、离线期间继续推进或持续盯到验收的任务。"
---

# 定时汇报或停滞恢复模式

`$skill_dir` 取本次加载的 `SKILL.md` 所在目录的绝对路径。下文的脚本都从这个目录调用。

## 适用范围

- 在 Mac 本机 Paseo 和 Linux Agent Hub 内，原会话能通过本机 daemon 使用 Paseo heartbeat 即可运行任务台账、定时推进和普通维护提醒。Claude、OpenCode、MiniMax、CodeBuddy、Pi 等 provider 以本机实际可用的 Paseo 适配器为准。巡查器目前只为身份可核实且 provider、运行记录和持久化句柄均为 `codex` 的同一 Codex thread 绑定原生 goal；Pi 会话使用 `@narumitw/pi-goal` 的 `/goal` 作为会话目标、`@trevonistrevon/pi-loop` 的 `/loop` 作为可选循环，巡查器不绑定 Pi goal，仍以台账和 heartbeat 维持。其他 provider 使用原会话台账和 heartbeat。
- 从独立终端直接启动的 Codex 可以加载本 skill、使用宿主支持的原生 goal 和台账。缺少 Paseo 注入的 `PASEO_AGENT_ID` 时，继续可即时完成的工作，并在回执说明 Paseo heartbeat 和独立巡查登记暂不可用。需要无人值守时，从 Mac 本机 Paseo 开一个 Codex 会话。若要保留已有原生 thread，先结束该 thread 的独立终端运行，再用本机 Paseo 导入。不要手填 agent ID 或在会话外创建 heartbeat。

```bash
paseo agent run --provider codex --cwd "$task_dir" --no-wait "$task_prompt"
# 已有原生 Codex thread 且需要保持同一上下文时
paseo import --provider codex --cwd "$task_dir" "$codex_thread_id"
```

从 Paseo 中打开新建或导入的会话，在该会话恢复任务并核对原生 goal、`PASEO_AGENT_ID` 和工作区，再执行启动流程。

## 用户怎么触发

用户不需要自己敲 shell 命令。两种入口：

1. 在对话框里选择 `/rift-unattended`，然后直接写目标：交付物、验收条件、允许自动做什么、什么必须问用户、什么情况停机。
2. 不选 skill，直接说关键词：「无人值守」「继续推进」「盯到验收」「每 30 分钟巡查」；模型应加载本 skill。

下面的命令是**执行席内部**用的，不是让用户手工执行的。用户只需要把目标说清楚；provider 判定、goal、heartbeat、子会话收割都由执行席完成。

## 开箱即用（先判定 provider）

新会话、首次启用或换机器时，按这个顺序做，不要凭记忆拼命令。先判定 provider，**Codex 是默认主线，Pi 是补充路径，其他 provider 只用台账 + heartbeat**。

| provider | 目标机制 | 自检重点 | 启动 | 巡查登记 |
|---|---|---|---|---|
| `codex` | 原生 goal：`get_goal` / `create_goal` / `update_goal` | `codex` 可用、`native_goal: bound` | `paseo agent run --provider codex` 或 `paseo import` | `enroll --recover-plan-quota`（已授权时） |
| `pi` | 扩展 `/goal`，25 轮暂停 | `pi` ≥0.80.6、`pi-goal`、`native_goal: unbound` 正常 | `paseo agent reload` 后 `/goal status` | `enroll`，不要加 recover |
| 其他 | 无 goal；台账 + heartbeat | agent 存活、heartbeat 归属 | `paseo send` 等空闲 | `enroll`，不要伪造 goal |

1. **先自检（只读，不改任何东西）**

```bash
python3 "$skill_dir/scripts/agent_doctor.py" --agent "$PASEO_AGENT_ID"
```

看到 `RESULT: PASS` 才继续。只有 Pi 路径需要 `pi-goal`：缺时先 `pi install npm:@narumitw/pi-goal`；`pi-loop` 按需装。`native_goal: unbound` 对 Pi 和其他 provider 是正常状态；对 Codex 不是，要修。

2. **启动目标（按 provider 分流）**

**Codex（默认主线）**：在会话内先 `get_goal`，没有冲突目标再 `create_goal`，写入交付物、验收条件、允许停机和例外；阶段变化用 `update_goal`，完成用 `update_goal(status="complete")` 后 `get_goal` 回读。Codex 不需要 reload，也不要发 `/goal`。

**Pi（补充路径）**：只有刚装 `pi-goal`/`pi-loop` 才 reload，然后发 `/goal status`，确认没有冲突目标再启动：

```bash
paseo agent reload "$PASEO_AGENT_ID"
paseo send "$PASEO_AGENT_ID" "/goal status"
paseo send "$PASEO_AGENT_ID" "/goal 目标：<一句话>。交付物：<文件/链接/验收矩阵>。验收条件：<可复跑命令、可点击路径、PASS 判据>。允许自动：<部署、读回、清理等>。必须由用户决定：<发布、外发、真实客户等>。停机：<预算耗尽、连续阻塞、用户暂停>。"
```

⛔ 不要把 `/reload` 当普通消息发给模型，它不会加载扩展。Pi 默认自动续跑 25 轮后暂停，按 `/goal` 面板恢复；不要用 heartbeat 代替 25 轮暂停。

**其他 provider**：没有原生 goal，也没有 Pi 扩展；不要伪造 `get_goal`/`create_goal`，以台账 + heartbeat 维持，唤醒用 `paseo send` 等会话空闲。

3. **建立 30 分钟 heartbeat**

```bash
export PASEO_AGENT_ID="<完整 agent id>"
python3 "$skill_dir/scripts/watch.py" heartbeats
paseo heartbeat create --json --name "<任务名>-$(date +%Y%m%d)" \
  --cron '*/30 * * * *' --timezone Asia/Shanghai "<业务 prompt>"
python3 "$skill_dir/scripts/watch.py" leave      # 旧登记存在时
# Codex：只有已授权自动推进才加 --recover-plan-quota
python3 "$skill_dir/scripts/watch.py" enroll --heartbeat "<新 heartbeat id>"
python3 "$skill_dir/scripts/watch.py" status
```

Codex 登记后 `native_goal` 应为 `bound`；Pi 和其他 provider 为 `unbound` 是预期状态。heartbeat prompt 必须包含：

> 每轮必须给出一个具体动作、证据，或明确的“本轮无可推进，原因与下次复查条件”，不得静默。

4. **确认巡查结果**

`watch.py status` 返回 `status: ok` 才继续。`heartbeat_missing` 先重建 heartbeat 再 `leave` + `enroll`，它不影响正在运行的 goal；`native_goal: unbound` 对 Codex 不是正常状态，对 Pi 和其他 provider 正常。

5. **每轮收子会话结果**

只看四样：报告文件、工作域 inbox、`paseo logs`、git/部署产物。⛔ 不要只凭 `idle` 或 `LastUsage` 判断子会话死亡；有产物就是完成，没产物才按超时处理。

6. **回合汇报**

每个 heartbeat/目标回合至少报一个具体动作、证据，或“本轮无可推进，原因与下次复查条件”。⛔ 不允许静默。

### 常见故障对照

| 现象 | 判断 | 动作 |
|---|---|---|
| `native_goal: unbound` | Pi/其他 provider 正常；Codex 不正常 | Pi 不用修；Codex 查 thread/identity 和 enroll |
| `heartbeat_missing` | 登记指向的 heartbeat 已不存在 | 重新 `heartbeat create`，再 `watch.py leave` + `enroll`；goal 不受影响 |
| 子会话 `idle`、`LastUsage` 为 0 | 可能只是没有新回合 | 先查报告/inbox/logs；有产物按完成处理 |
| `paseo send` 返回 0 | 只代表入队，不代表已处理 | 查 `paseo logs` 或报告文件 |
| `/reload` 发文本没反应 | 扩展不会加载 | 用 `paseo agent reload` |
| 25 轮后停住 | Pi goal 保护 | 按 `/goal` 面板恢复，不是故障 |
| 模型容量、Jenkins、测试环境报错 | 多数是可自办事项 | 查登记凭据和现有通道；不要当用户阻塞 |

## 启动与唤醒

开工前从任务目录向上识别所属工作域，先查并读取该域的 `.ai/templates/工具箱清单.md`。缺失时使用该域已有的 skill 索引。工作域路径、工单和内部数据留在该域台账和证据中。

1. 在用户发起任务的原 Paseo 会话担任主脑。每次启动或被 heartbeat、巡查提醒唤醒时，先读当前会话台账和宿主状态。Codex 有原生 goal 工具时先 `get_goal`，核对目标归属、状态和剩余预算。Pi 会话安装了 `pi-goal` 时先 `/goal status`，确认是否已有未完成目标；没有冲突目标才用 `/goal <objective>` 启动会话目标。Pi 的 `/goal` 是会话目标，不是 Codex 原生 goal，不能调用 `get_goal`/`update_goal`。任务已暂停、阻塞、取消、交接、收尾或显式 token 预算耗尽时，只办理对应的停机或状态回报。Codex 套餐临时耗尽按下文等待回补，原注册有效期间可自动恢复。已有其他未结束任务的原生 goal 或 Pi 会话目标时，本任务只记入台账，等现有目标收尾或用户明确调整任务归属后再启动无人值守。
2. 核对原会话完整 ID（在 agent-scoped 环境取 `PASEO_AGENT_ID`，通过 `paseo agent inspect --json "$PASEO_AGENT_ID"` 验证）、工作区和 daemon。直接沿用现有设计或开发计划的编号、依赖和验收点，只补拆缺项。给任务一个稳定标识，记下交付物、验收条件、授权、预算、已有证据、子会话和人工依赖。用户在另一个会话统筹任务时，在台账登记用户指定或已核实授权的内部收报会话 ID。没有指定收报会话时，在原会话汇报。单纯咨询、演练、安装巡查器时跳过任务注册。
3. 复用同任务的目标。用户或宿主明确要求创建目标，且没有未完成目标时：Codex 用 `create_goal` 写入完整交付物与验收条件，再用 `get_goal` 回读；Pi 用 `/goal <objective>` 写入同一组交付物、验收条件、明确停机和例外，再用 `/goal status` 回读。仅按用户明确给出的 token 预算设置 `token_budget`（Codex）或 `/goal --tokens`（Pi）。目标工具不可用时，记录缺项，以会话台账维持范围。确认可开工后立即建任务板并派发首轮。
4. 在原会话先用 `watch.py heartbeats` 回读本地 daemon 的 heartbeat 元数据。Paseo 0.16.2 的 schedule 列表可能省略 heartbeat，按 ID 查询也可能返回 `Schedule not found`。`heartbeats` 在读取时核对 `target.type=agent` 和与 `PASEO_AGENT_ID` 一致的完整 `target.agentId`。输出用 `type: agent` 表示类型。按任务名、ID、`cadence.expression`、`cadence.timezone`、`status` 和 `nextRunAt` 核对记录。复用前核对 `maxRuns` 和 `expiresAt` 符合用户授权的次数和期限，且仍有下一次有效触发。已有暂停、撤销或到限决定时保留该决定。遇到同名、旧项目或不完整列表（`status=unknown`、`reason=heartbeat_listing_incomplete`）时，先消除歧义。回读不可用时，将 heartbeat 标为未核实，保持现有记录并继续授权范围内的即时工作。
5. 仅在完整回读确认本任务缺少 heartbeat 且授权仍有效时，用 agent-scoped `create_heartbeat` 设 `cron: "*/30 * * * *"`、用户的 IANA 时区（本工作区默认 `Asia/Shanghai`）、含任务标识的名称和下文业务 prompt。按用户限制传 `maxRuns` 或 `expiresIn`，CLI 对应 `--max-runs`、`--expires-in`。使用 CLI 前确认 daemon 与会话作用域，并分别运行下列命令，在两次回读之间核对结果。创建后再次从原会话回读，记录返回 ID、同一原会话目标、cron、时区、`status=active`、未来的 `nextRunAt` 和实际次数、期限限制。创建响应或回读失败时，先按同一任务标识查找记录，确认缺失后才重试。

```bash
python3 "$skill_dir/scripts/watch.py" heartbeats
paseo heartbeat create --json --name "$heartbeat_name" \
  --cron '*/30 * * * *' --timezone "$task_timezone" "$heartbeat_prompt"
python3 "$skill_dir/scripts/watch.py" heartbeats
```

6. 完成启动检查和可用的巡查登记后，先将当轮证据与会话 ID 写入工作域 inbox，再更新台账首屏与任务板并补位。在原 Paseo 会话发启动回执，写明进度摘要、goal 或台账状态、heartbeat ID 和下一次触发及次数与期限限制、巡查登记和本轮调度，包含独立验收安排及待核实状态。

业务 heartbeat prompt 带任务标识，要求「回读原会话 goal 与台账，核对归属、授权、预算和停机状态。检查子会话的版本与证据，完成项先存 inbox 再更新任务板和进度摘要。按并行调度流程补位并复查到期等待。沿用实施与独立验收分工，按台账首屏简报阶段增量、需用户决定的一件事或最终结果。」

## Codex 原生 goal（默认主线）

无人值守最初就是按 Codex 原生 goal 设计的，Codex 会话优先走这条；不要把 Pi 的 `/goal` 当成默认实现。

1. **启动会话**：新会话用 `paseo agent run --provider codex --cwd "$task_dir" --no-wait "$task_prompt"`；已有原生 thread 且要保留上下文时，先结束该 thread 的独立终端运行，再 `paseo import --provider codex --cwd "$task_dir" "$codex_thread_id"`。
2. **在会话内核对目标**：先 `get_goal`，确认没有其他未完成目标，再 `create_goal` 写完整交付物与验收条件；阶段变化用 `update_goal` 调整，完成用 `update_goal(status="complete")` 后 `get_goal` 回读。
3. **巡查绑定**：`python3 "$skill_dir/scripts/watch.py" enroll --heartbeat "<id>" --recover-plan-quota`。只有已授权自动推进的 Codex 任务才加 `--recover-plan-quota`；回读 `status` 应显示 `native_goal: bound`。
4. **`native_goal: unbound` 对 Codex 不是正常状态**。说明 thread 身份、持久化句柄或 watch 绑定没对上，要先修，不要当成可继续。
5. **在途消息**：Hub 上的 Codex CLI 0.172.0 已验证 `codex queue --thread <native-thread-id> --message <text>`（省略 `--resume`）在回合结束后处理；入队后按回合记录核实执行，勿用于唤醒 `paused` / `blocked` 目标。
6. **套餐额度**：只有 `usageLimited` / `usage_limited` 或明确的 `usage_limit_reached` 才由巡查按 `quota_retry_at` 恢复；普通 429、权限、计费错误和显式预算耗尽不触发。

## Pi 宿主（补充路径）

Pi 核心没有原生 goal。需要原会话自行续跑时，在 Pi 中安装并加载 `@narumitw/pi-goal`（要求 Pi ≥0.80.6）；需要重复轮询或事件驱动时再装 `@trevonistrevon/pi-loop`。loop 只用于确需重复执行的工作，不能拿它代替目标语义。

```bash
pi --version && pi list
pi install npm:@narumitw/pi-goal
pi install npm:@trevonistrevon/pi-loop   # 可选
```

已经有会话时，⛔ 不要把 `/reload` 当普通消息发给模型；它不会加载新扩展。用 `paseo agent reload <agent-id>` 重启底层进程，再发 `/goal status` 验证：

```bash
paseo agent reload "$PASEO_AGENT_ID"
paseo send "$PASEO_AGENT_ID" "/goal status"
paseo send "$PASEO_AGENT_ID" "/goal <objective>"
```

Pi goal 要点：

- 一个会话同时只保留一个未完成目标。目标必须写交付物、验收条件、允许停机/等待的边界，以及哪些事项必须由用户决定。默认自动续跑 25 轮后暂停，用 `/goal` 查看或恢复；不要靠反复 heartbeat 补足。
- 完成用 `goal_complete`，真实阻塞用 `goal_blocked`，只等外部事件用 `goal_wait`。Codex 的 `get_goal`/`update_goal`/`create_goal` 在 Pi 上不存在，不得在回执里伪造这些调用。
- `/loop` 只负责重复/定时执行，不改变目标状态；启用前先 `/loop` 查看当前配置和权限，避免与原 goal 叠加。不要把模型容量、Jenkins 凭据、测试环境或 MCP 当作阻塞。
- Pi 会话在巡查登记里显示 `native_goal: unbound` 是正常现象，不是故障；巡查器不会绑定 Pi goal，任务仍靠 heartbeat + 台账。不要把 `unbound` 或 `heartbeat_missing` 直接当成“不能继续”。

## 其他 provider

没有原生 goal，也没有 Pi 扩展时，不要伪造 `get_goal` / `create_goal`，也不要把 `/goal` 当前置。任务以**台账 + heartbeat**维持；`watch.py status` 的 `native_goal: unbound` 是预期状态。唤醒用 `paseo send`，等会话空闲再发；子会话结果仍以报告、inbox、logs、git 产物为准。

## 并行调度

**主脑边界（⛔ 硬规则）**：主脑只做调度、只读取证、读子会话产物、更新台账/任务板/写汇报、回读证据；不得亲自 edit/write 业务代码/测试/配置、写测试库、点浏览器、部署或执行验收。子会话全部 closed/inactive 不构成接手的理由；只向已有独立交付条件、写权明确的任务派单；空闲时不补造任务。主脑一旦开始写业务文件/执行验收，立刻停手改派。

1. 开工、启动回执前、子会话交付或退出、资源释放及获准恢复时，立即刷新任务板。按既有计划编号列出依赖、精确读写范围、共享资源和目标版本。依赖和资源均满足的未派项标 `ready`，有起跑证据的在途项标 `running`，等依赖、资源或起跑回执的项标 `waiting`，需解决实际障碍的项标 `blocked`。记下负责人和会话 ID、所等条件及满足后解锁的项。
2. 子会话统一用 `/rift-dispatch` 派发，优先使用其免费池。具体选模和回退由 `/rift-dispatch` 按任务和工作区授权处理。默认在同一调度轮连续或成批派发相互独立且资源允许的 `ready` 项，分别交给同族原生开发子任务或可见 Paseo 子会话。发出第一单后即可发下一单。优先影响交期或能解锁后续工作的项。对 Paseo 通道使用同工作区、`background: false`，优先续派已归属且空闲的会话。派单写明交付物、可测试的验收条件、预期证据和授权，回读父子会话 ID、工作区、分支和读写范围。派发回执待核实时保留该项占用，继续考虑其他独立项。
3. 依赖满足且有可用槽位就立即补位，可在其他同批项运行期间继续派单。单项卡住时处理该项或改派其他 `ready` 项。重叠写入、读取仍在变更的同一产物、同一产物修复后的复验、共享测试环境或全量回归的独占锁、生产授权均按既有约束串行。跨会话核对共享资源的占用者及部署版本，锁定验收所用版本。只能串行时，在台账写明确切依赖、锁、并发上限或预算约束，按可独立交付的边界拆分。
4. 工作回执分开记消息排队、该单实际起跑、可核实的新证据、超时或额度退出。用该单的回合或执行记录核实起跑。排队时保留占用，起跑后避免重复催发同一单。超时或额度退出后，先核实相关进程是否仍执行、已落盘产物和当前写入归属，再复用原会话或补位。归属未交清时保留占用，先推进其他独立项。原会话因忙碌跳过一次或多次 heartbeat，本身不足以判断任务停滞。⛔ 不要只凭 `idle`、`LastUsage` 或消息未回就判断子会话无产出；Paseo 子会话没有 Team `SendMessage` 通道，完成结果以**报告文件、inbox 落盘、`paseo logs` 和 git 产物**为准，每轮至少检查一次这些落地物。状态为 idle 但产物已落盘，就按完成处理并续派下一项。

进度格式提醒等非紧急消息优先等自然回合边界，Paseo 的 `queued` 回执只确认入队，忙时 `steer` 可能退化为 `interrupt` 或遭遇协议失败，使 Goal 进入 `blocked`。本机 Codex 先核对原生 thread ID 和宿主支持，Hub 上的 Codex CLI 0.172.0 已在隔离实测中验证 `codex queue --thread <native-thread-id> --message <text>`（省略 `--resume`）在测试中的在途回合正常完成后才处理消息，入队后按回合记录核实执行，勿用于唤醒 `paused` 或 `blocked` 的目标。未知宿主等会话空闲再发，用户紧急叫停可立即处理。

例如，A 和 B 资源独立，C 只依赖 A。首轮同时派 A 和 B。A 的依赖交付经核实后，有槽位就派 C，即使 B 仍在运行。

任务板记录本轮实际并发项及负责人、已解锁的下一项，以及谁在等什么。`running` 数、轮询次数和派单数量仅用于调度。

分工按用户已委托的职责和工作域授权判断，使用已有账号与正常测试部署、配置、验收手段即可分派给执行席完成，不因缺少额外具名发布人、配置负责人或设计开工单而自动添加第三方会签。宣布权限阻塞前先分清认证、权限、网络与实现缺口，说明对象、动作和真实结果，检查已有的合规替代路径，不得凭只读探测推断可写或不可写，也不为取证执行未获授权的高风险动作。只有真正需要人类决定或确实缺失能力的事项才上报，其余不依赖它的工作继续并行推进。

## 进度摘要

- 主脑在所属工作域现有推进台账的首屏就地维护一份当前快照，首轮、阶段交付、独立验收和范围变化后更新。历史和证据留在下方，每次更新替换首屏原摘要。原会话进展短报同步引用同一快照的完成率或局部实数、关键变化和下一步。涉及用户决定时，只给一件可执行的决定和依据。⛔ 每个 heartbeat/目标回合至少报一个具体动作、证据或明确的“本轮无可推进，原因与下次复查条件”，不得静默；不要把“只报增量”理解成“没有增量就不出声”。
- 标注统计截止时间和交付截止时间（未约定则注明）。用业务语言列出已完成、在做、未做和挂起的事项，以及关键下一步和负责人。在做事项注明所处阶段，例如已开发待部署、已部署待独立验收、已验收待生效。
- 完成率写明约定范围和计数单位，列出已完成项数／约定总项数及百分比（分子 ÷ 分母 × 100%）。分母按用户确认或现有计划的业务交付项或验收矩阵计数，范围变化时说明变动和原因。分子只计有证据证明达到约定完成条件的项，按需包括部署、独立验收及生效。部分通过的整项仍标当前阶段。全量分母缺失时，写明已核实的局部范围和实数，以及总体完成率暂不可计算的原因。以业务交付和验收证据计数，token、提交、测试数和会话活跃度不作进度分母或分子。

## 推进和验收

- 原会话主脑负责调查研判、比较可行方案并确定下一步、调度、查证进度、维护同域 inbox 和台账，以及向用户统一汇报。委派后只回读固定 SHA、原始证据索引及当前决策所需的最小上下文。若需扩大日志、源码或配置的搜索，编写取证脚本，查实时数据，修改业务源码、spec 或测试，或实际部署、运行回归，把证据缺口和预期产物交给该范围的唯一负责人。实施人超时同样按原归属处理，按已有授权续派、重拆或 fallback，暂时无人能接则记录等待条件和期限。
- 默认两级。原主脑直派同级的执行与独立验收子会话。仅多个独立子系统确需协调时，设 L2 协调人，用 `rift-dispatch` 新建或续派可见 L3，原主脑仍统一汇报。原主脑按项目既有 gates 组织独立人员交叉核验 L2 方案或代码。正式合入前依既有流程做一次审查，取得原有授权后合入。沿用当前启用的工具与流程。
- 实施子会话接单时核对验收条件和可测试性。实施和部署侧先做 self-check，并按 `rift-integration-qa` 在适用的授权测试环境真实部署，核对版本和实际用户路径，涉及 UI 时实点。按交付面取证，例如验证文档或技能的入口与可执行示例，验证后端的契约与实际请求。
- 无人值守编码包涉及高风险逻辑，或已有测试出现过假绿时，沿用项目的 TDD 和原计划的编号、版本与验收点。主脑按并行调度流程派三名相互独立的责任人，开发按同族原生优先派发，独验和代码审查使用独立 Paseo 会话。普通编码和非编码包按项目原流程推进。
  - 测试者从需求和公开接口写断言，在旧版或能复现错误的基线上先跑出 RED，记录验收点编号、命令、版本和原始输出。输出须能证明测试跑到了目标路径，失败来自对预期行为的断言。遇到环境错误，修好后重跑。
  - 实施者收到 RED 证据后，保留同一组断言，将实现改到 GREEN。需求和断言冲突时，带验收点编号和运行证据退回测试者澄清，由测试者按澄清结果重新取得 RED 后再继续。
  - 独立验收人复跑同一组断言，在旧版、已知坏版或隔离反例上取得 RED，在修复版上取得 GREEN，按既有验收格式签收。主脑核对验收点、版本和原始证据。
- 独立验收 agent 依据既有验收点设计复验，须独立于所验范围的作者和部署者。回读当前版本后，可将互不污染的验收范围分片并行。独立验收者逐条复验，适用时实点和复跑，负责签收并给出本轮命令或操作、真实输出、版本及 PASS/FAIL（含缺项）。主脑核对证据与版本，发现差异时明确缺口并协调原范围派修、重部署和独立复验，直到验收通过或达到约定的实际阻塞条件。
- 回读和取证时只筛取所需字段，避免日志或配置中相邻的凭据进入输出。发生误输出时避免复述该内容，由实际负责人按现有安全规则处置。
- 每完成一个任务或阶段，先将当轮原始证据或可验证的引用、版本、原会话和相关子会话 ID 写入所属工作域 inbox，再更新进度摘要与任务板并调度后续项。发布、外发、环境操作、审批和预算仍按原授权执行。
- `/loop` 或 `paseo-loop` 只在当前宿主查证支持且有助于执行或验收侧重复工作时使用，先看命令帮助。

## 独立巡查

在运行该会话的本地 Paseo daemon 所在账号下，从稳定的 skill 安装目录运行。先用 `--check` 查看本机状态，首次启用在用户授权范围内用 `--install`。两种安装方式都每五分钟执行 `watch.py check --deliver`。若原会话使用自定义 `PASEO_HOME` 或 `XDG_STATE_HOME`，确认服务和会话解析到同一份 daemon 与登记数据。

Mac 使用登录用户的 LaunchAgent `io.rift.unattended.watch`。安装和检查需使用该账号的图形登录域。核对回读中的 `installed`、`loaded`、`disabled` 和 `start_interval_seconds`。需要自定义路径时，在调用安装器的环境里传入实际值。

```bash
python3 "$skill_dir/scripts/install-launchagent.py" --dry-run
python3 "$skill_dir/scripts/install-launchagent.py" --check
python3 "$skill_dir/scripts/install-launchagent.py" --install
```

Linux 使用用户级 systemd timer。核对 unit 来源、启用状态、活动状态、下次触发和 user manager 的可用时段。自定义路径通过用户服务环境解析。迁移 skill 安装路径前先核对旧 unit 归属。

```bash
bash "$skill_dir/scripts/install-timer.sh" --dry-run
bash "$skill_dir/scripts/install-timer.sh" --install
bash "$skill_dir/scripts/install-timer.sh" --check
```

登记用原会话身份执行。`enroll` 核对指定 heartbeat 的归属和可用性。成功后对照启动回读，核对 `enrolled: true`、`heartbeat`、`target`（含完整 `agentId`）、`nextRunAt`、`maxRuns` 和 `expiresAt`。在原会话核实同任务的 Codex goal 后登记，巡查器会尝试只读验证并绑定该 Codex thread 和 goal ID，返回 `native_goal: bound` 或 `unbound`。绑定表示身份对应，当前状态见 `status`。已授权自动推进的 Codex 任务默认带 `--recover-plan-quota`，启动回执同时报告绑定成功且 `recover_plan_quota: true`，或说明尚未启用恢复。其他 provider（含 Pi）登记时省略该参数；Pi 的 `native_goal: unbound` 是预期状态，不表示不能继续，也不要求绑定。安装与登记各自独立，空登记时巡查无需模型和消息。

```bash
python3 "$skill_dir/scripts/watch.py" enroll --heartbeat "$heartbeat_id" --recover-plan-quota
python3 "$skill_dir/scripts/watch.py" status
python3 "$skill_dir/scripts/watch.py" progress --evidence "$evidence_ref"
python3 "$skill_dir/scripts/watch.py" wait --until "$when"  # RFC3339, with offset
python3 "$skill_dir/scripts/watch.py" check
```

只在有新产物、测量或复核记录时填写 `progress`，引用存在且可验证的记录。新证据会清除已登记的等待期限。`wait` 记录有限等待，`check` 用于只读诊断。

- **普通维护提醒**。下次触发时间缺失或逾期、连续两次 heartbeat 失败，或至少两次成功且 90 分钟无新证据时，启用投递的巡查器在核实 daemon 正常、原会话空闲后发出提醒，并对同一事件去重。已绑定的目标还须核实为同一个 `active` goal。
- **终态维护提醒**。heartbeat 记录丢失、自然到期或次数用尽时，只有已绑定并重新核实为同一个 `active` goal，且 daemon 正常、原会话空闲，才允许投递一次。无法证实原生目标归属及活动状态时，终态只留本地记录。仅标记为 `completed` 且无法归因到到期或次数上限的记录也只留本地。
- **收到维护提醒**。识别以 `Rift unattended check:` 开头的巡查消息，核对台账、goal、预算、授权和停机决定。先把提醒、当轮证据及会话 ID 写入工作域 inbox，再刷新任务板并在原会话报告进展和所需决定。维护提醒只触发查证、记录和汇报。用户或宿主按原授权恢复后立即重算并补位。重建或延长 heartbeat 仍依原授权处理。
- **Codex 套餐额度等待**。核实同一 goal 为 `usageLimited` / `usage_limited`，或 active goal 的本次 heartbeat 留下明确的 provider `usage_limit_reached` 错误时，保留原 goal 和 heartbeat。巡查器在登记里持久化 `quota_retry_at`，优先采用可核实的回补时间，缺少时间时约一小时重查。到点重新核对原目标、显式预算、heartbeat 授权期限、daemon 和待审批状态。只有原会话为 `idle`，或套餐受限已核实且 Paseo 报 `error`，才会执行同一目标的 `/goal resume` 或唤醒原会话按台账继续。持续受限的原生目标每个等待窗口最多尝试一次。active goal 的同一条 heartbeat 失败仅在确定未启动投递时择期重试，回执不确定时保留记录供排查。状态与回执看 `watch.py status`。普通 429、权限、计费错误和显式预算耗尽均不触发恢复。目标暂停、阻塞、更换或完成，原会话归档或关闭，heartbeat 撤销、已到限或已离开登记时，停止自动恢复。

有限等待期内及权限待处理时暂缓投递。heartbeat 已暂停或已撤销巡查登记时停止投递，已绑定 goal 停止或变化时停止向会话投递。用 `watch.py status` 查登记和提醒记录。Linux 可用 `journalctl --user -u rift-unattended.service` 查服务日志，Mac 可用 `install-launchagent.py --check` 查 LaunchAgent 的运行状态和最近退出码。

## 等待、停机与收尾

- **有限等待**。还有可推进的分支就继续做。只剩明确可复查的外部依赖时，记下复查条件和未来截止时间，若已登记巡查则通过 `wait --until` 写入带时区的 RFC3339 时间。在原会话汇报最后证据、复查条件和期限，在授权期限内保留现有的 30 分钟业务 heartbeat。到点前只处理依赖变化和用户指令。到点后逐项复查剩余事项，能推进就继续。有子会话仍在运行或有依据安排下一次复查时，更新等待时间并在授权期限内保留业务 heartbeat。只有能列明所有剩余事项各自的阻塞，且没有可自动推进的工作或有意义的复查，或触及用户停机、预算耗尽等明确边界时，才汇报并全停。
- **外部依赖与并行**。某一项遇到外部依赖时，继续其余能交付的分支。若所有剩余事项只等外部，且没有在途工作或能取得新证据的复查，就按下文的全停规则处理。不要为凑足阻塞回合重复读取相同状态。
- **交接**。将任务目标、授权、写入归属、版本、当轮证据及原会话和子会话 ID 写入工作域 inbox，再更新台账，注明独立验收结论、缺项和可继续项。交给接收方核实范围和证据后，原会话全停。
- **全停**。用户暂停、取消、显式 token 预算耗尽、已交接，或所有路径均阻塞且没有明确复查期限时，核对并解除本任务的巡查登记、撤销已验证归属的 heartbeat。用户明确暂停时按宿主协议更新同任务目标：Codex 用 `update_goal`，Pi 用 `goal_blocked` 或撤回 `/goal`。只有同一阻塞在至少连续三个目标回合复现、且无可实质推进的分支时，才标记 blocked；不要因为某条线等业务选择就全停，其他可推进线继续做。按 inbox、台账的顺序存证，在原会话报告最后证据、当前状态及恢复所需决定或条件。以后由原用户或宿主明确恢复，重新核实目标与定时状态。
- **全阻塞回执与清理**。任务全阻塞，或有事项需要用户决定时，均须主动汇报。原会话留档，另有已登记的收报会话时，通过可用的 agent-scoped Paseo 消息向它发一次简短回执。写清最后交付、卡点、谁已接单或仍待接收、用户要做的决定或恢复条件。全停时回读 Goal、本任务 heartbeat 和巡查的清理结果，明确是否还有下次唤醒。按实际记录标明已入队或已收到，发送失败记为待补报，避免反复唤醒业务或互发回执。开工时约定的半小时巡查随全停撤销。用户专门要求的等待期汇报、有据可查的有限等待和套餐回补沿用各自规则。
- **完成**。主脑核对独立验收的逐条结论、证据及对应版本，确认所有验收条件已通过且无待办。完成任务定时清理，对已达成的同任务目标收口：Codex 调 `update_goal(status="complete")` 再用 `get_goal` 回读，Pi 调 `goal_complete` 再用 `/goal status` 回读。先把验收和清理证据、会话 ID 写入工作域 inbox，再更新台账，在原会话报告结论和测试范围。有预算时按工具结果汇报最终 token 用量。

等待时遵守宿主的 goal 状态和预算。原生 goal 自动续行时，只处理本轮可推进事项、变化或到期查证。达到宿主的阻塞条件就更新状态并执行全停。

清理前从 `heartbeats` 核对本任务 ID 在原会话的归属，从 `status` 回读巡查登记的 heartbeat ID。分别执行以下命令。只对同一任务的登记执行 `leave`，只用 agent-scoped `delete_heartbeat` 或相同 daemon 的 CLI 撤销已核实的 ID。列表不完整且找不到该 ID 时，记为待核实。清理失败时记录具体状态，留在原会话处理。

```bash
python3 "$skill_dir/scripts/watch.py" leave
paseo heartbeat delete --json "$heartbeat_id"
python3 "$skill_dir/scripts/watch.py" heartbeats
python3 "$skill_dir/scripts/watch.py" status
```

确认该 ID 已从原会话 heartbeat 列表移除，且本任务登记已解除。停用主机巡查器需单独确认，因为它服务其他已登记任务。Mac 用 `python3 "$skill_dir/scripts/install-launchagent.py" --stop`，Linux 用 `bash "$skill_dir/scripts/install-timer.sh" --stop`。

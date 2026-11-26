---
name: rift-unattended
description: "在原 Paseo 会话中作为主脑执行需要长时间无人值守推进的任务。管理 Codex goal、30 分钟会话 heartbeat、可见子会话、证据验收和 Linux 独立停滞巡查。适用于用户明确要求无人值守、unattended、离线期间继续推进或持续盯到验收的任务。"
---

# 无人值守任务

`$skill_dir` 取本次加载的 `SKILL.md` 所在目录的绝对路径。下文的脚本都从这个目录调用。

## 启动与唤醒

1. 在用户发起任务的原 Paseo 会话担任主脑。每次启动或被 heartbeat、巡查提醒唤醒时，先读当前会话台账和宿主状态。Codex 有原生 goal 工具时先 `get_goal`，核对目标归属、状态和剩余预算。任务已暂停、阻塞、取消、交接、收尾或预算耗尽时，只办理对应的停机或状态回报。已有其他未结束任务的原生 goal 时，本任务只记入台账，等现有目标收尾或用户明确调整任务归属后再启动无人值守。
2. 核对原会话完整 ID（在 agent-scoped 环境取 `PASEO_AGENT_ID`，通过 `paseo agent inspect --json "$PASEO_AGENT_ID"` 验证）、工作区和 daemon。给任务一个稳定标识，记下交付物、验收条件、授权、预算、已有证据、子会话和人工依赖。单纯咨询、演练、安装巡查器时跳过任务注册。
3. 复用同任务的原生 goal。用户或宿主明确要求创建原生目标，且没有未完成目标时，用 `create_goal` 写入完整交付物与验收条件，再用 `get_goal` 回读。仅按用户明确给出的 token 预算设置 `token_budget`。原生工具不可用时，记录缺项，以会话台账维持范围。交互式 `/goal` 由支持该命令的界面和操作者使用。
4. 在原会话先用 `watch.py heartbeats` 回读 Linux 本地 daemon 的 heartbeat 元数据。Paseo 0.16.2 的 schedule 列表可能省略 heartbeat，按 ID 查询也可能返回 `Schedule not found`。`heartbeats` 在读取时核对 `target.type=agent` 和与 `PASEO_AGENT_ID` 一致的完整 `target.agentId`。输出用 `type: agent` 表示类型。按任务名、ID、`cadence.expression`、`cadence.timezone`、`status` 和 `nextRunAt` 核对记录。复用前核对 `maxRuns` 和 `expiresAt` 符合用户授权的次数和期限，且仍有下一次有效触发。已有暂停、撤销或到限决定时保留该决定。遇到同名、旧项目或不完整列表（`status=unknown`、`reason=heartbeat_listing_incomplete`）时，先消除歧义。回读不可用时，将 heartbeat 标为未核实，保持现有记录并继续授权范围内的即时工作。
5. 仅在完整回读确认本任务缺少 heartbeat 且授权仍有效时，用 agent-scoped `create_heartbeat` 设 `cron: "*/30 * * * *"`、用户的 IANA 时区（本工作区默认 `Asia/Shanghai`）、含任务标识的名称和下文业务 prompt。按用户限制传 `maxRuns` 或 `expiresIn`，CLI 对应 `--max-runs`、`--expires-in`。使用 CLI 前确认 daemon 与会话作用域，并分别运行下列命令，在两次回读之间核对结果。创建后再次从原会话回读，记录返回 ID、同一原会话目标、cron、时区、`status=active`、未来的 `nextRunAt` 和实际次数、期限限制。创建响应或回读失败时，先按同一任务标识查找记录，确认缺失后才重试。

```bash
python3 "$skill_dir/scripts/watch.py" heartbeats
paseo heartbeat create --json --name "$heartbeat_name" \
  --cron '*/30 * * * *' --timezone "$task_timezone" "$heartbeat_prompt"
python3 "$skill_dir/scripts/watch.py" heartbeats
```

6. 完成启动检查后，在原 Paseo 会话发一条用户可见的启动回执。写明原生 goal 的实际状态或当前使用会话台账、heartbeat ID 和下一次触发时间及次数与期限限制，以及独立巡查的登记结果。逐项说明尚未核实的状态。

业务 heartbeat prompt 带任务标识，要求「先回读原会话 goal 与台账，核对任务归属、授权、预算及暂停、取消、交接、收尾状态。仍有授权且可推进时，检查子会话和证据，推进可执行的下一步。若有带期限的等待，按已记录的检查条件复查。只报告阶段增量、需用户决定的一件事或最终结果。」启动后立即推进授权内的工作。子会话交付、构建结果、权限变化等事件到达时立即处理。

## 推进和验收

- 主脑负责决策、任务板、派发、独立验收和对用户汇报。把可并行的任务按写入范围拆开，有重叠按依赖串行。用 `rift-dispatch` 派同工作区、`background: false` 的可见 Paseo 子会话，优先续派已归属的会话。派发后核对父会话 ID、子会话 ID、工作区、分支和写入范围。任务说明写清预期交付、验收命令、证据及授权边界。
- 依本地策略核查当前可用免费档，优先派适配的免费档。仅在已授权槽位和适用策略范围内用 `rsw` 切换，按 `rift-dispatch` 选择合规 fallback，保留失败证据和预算。切换前核对是否会影响别人正在使用的槽位。能力不够时重拆任务、续派或通过合规路径更换执行者。
- 子会话交付时自己查看产物并复跑关键验证。按 `rift-integration-qa` 和适用流程核对实际构建、部署目标与用户路径，涉及界面时在授权测试环境实际点击，逐条记录结果与证据。遇失败先修复或续派，再验收。报告测试范围和实测缺项。
- 等待一条线时推进其他可执行项，例如部署受阻时先完成可独立验证的夹具或本地回归。只剩外部依赖时按下文进入有限等待或全停。终端中的 `/loop` 或 `paseo-loop` 只在当前宿主查证支持且确实能推进 worker / verifier 的重复工作时使用，先看命令帮助。原会话的定时由已经核实的 Paseo heartbeat 承担。
- 阶段汇报只从主会话给出进展、证据和下一步。只有确实有用户决定时，汇报一个可执行决定及依据。继续处理授权范围内的工作，遵守发布、外发、环境操作、审批和预算边界。

## 独立巡查

在运行该会话的 Linux 本地 daemon 所在账号下，从稳定的 skill 安装目录运行，先用 `--check` 查看本机状态，首次启用在用户授权范围内用 `--install`。安装器生成用户级 `rift-unattended.service` 与 `rift-unattended.timer`，每五分钟执行 `watch.py check --deliver`。它把可用的 Paseo（含 Volta shim）目录放进服务 PATH。系统通过自己的用户服务环境解析 `PASEO_HOME`、`XDG_STATE_HOME`。若原会话使用自定义值，先确认服务和会话解析到同一份 daemon 与登记数据。路径迁移前先核对旧 unit 归属，路径变化时安装器会把不同内容的 unit 视作冲突。

```bash
bash "$skill_dir/scripts/install-timer.sh" --dry-run
bash "$skill_dir/scripts/install-timer.sh" --install
bash "$skill_dir/scripts/install-timer.sh" --check
```

`--install` 与 `--check` 回读 unit 来源、启用状态、活动状态和下一次触发。核对同账号的 user manager 在所需运行时段可用。登记用原会话身份执行。`enroll` 核对指定 heartbeat 的归属和可用性。成功后对照启动回读，核对 `enrolled: true`、`heartbeat`、`target`（含完整 `agentId`）、`nextRunAt`、`maxRuns` 和 `expiresAt`。在原会话核实同任务的 Codex goal 后登记，巡查器会尝试只读验证并绑定该 Codex thread 和 goal ID，返回 `native_goal: bound` 或 `unbound`。绑定表示身份对应，当前状态见 `status`。安装与登记各自独立，空登记时巡查无需模型和消息。

```bash
python3 "$skill_dir/scripts/watch.py" enroll --heartbeat "$heartbeat_id"
python3 "$skill_dir/scripts/watch.py" status
python3 "$skill_dir/scripts/watch.py" progress --evidence "$evidence_ref"
python3 "$skill_dir/scripts/watch.py" wait --until "$when"  # RFC3339, with offset
python3 "$skill_dir/scripts/watch.py" check
```

只在有新产物、测量或复核记录时填写 `progress`，引用存在且可验证的记录。新证据会清除已登记的等待期限。`wait` 记录有限等待，`check` 用于只读诊断。

- **普通维护提醒**。下次触发时间缺失或逾期、连续两次 heartbeat 失败，或至少两次成功且 90 分钟无新证据时，启用投递的巡查器在核实 daemon 正常、原会话空闲后发出提醒，并对同一事件去重。已绑定的目标还须核实为同一个 `active` goal。
- **终态维护提醒**。heartbeat 记录丢失、自然到期或次数用尽时，只有已绑定并重新核实为同一个 `active` goal，且 daemon 正常、原会话空闲，才允许投递一次。无法证实原生目标归属及活动状态时，终态只留本地记录。仅标记为 `completed` 且无法归因到到期或次数上限的记录也只留本地。
- **收到维护提醒**。识别以 `Rift unattended check:` 开头的巡查消息，先核对原会话台账、goal 与预算、任务范围和用户的停机决定，再在原会话汇报最后进展、阻塞和需要的用户决定。两种维护提醒都只触发查证和汇报。恢复工作、派发子会话、重建或延长 heartbeat 需依原授权和用户或宿主的恢复动作处理。

有限等待期内及权限待处理时暂缓投递。heartbeat 已暂停或已撤销巡查登记时停止投递，已绑定 goal 停止或变化时停止向会话投递。用 `watch.py status` 查登记和提醒记录，用 `journalctl --user -u rift-unattended.service` 查系统日志。

## 等待、停机与收尾

- **有限等待**。还有可推进的分支就继续做。只剩明确可复查的外部依赖时，记下复查条件和未来截止时间，若已登记巡查则通过 `wait --until` 写入带时区的 RFC3339 时间。在原会话汇报最后证据、复查条件和期限，在授权期限内保留现有的 30 分钟业务 heartbeat。到点前只处理依赖变化和用户指令。到点后逐项复查剩余事项，能推进就继续。有子会话仍在运行或有依据安排下一次复查时，更新等待时间并在授权期限内保留业务 heartbeat。只有能列明所有剩余事项各自的阻塞，且没有可自动推进的工作或有意义的复查，或触及用户停机、预算耗尽等明确边界时，才汇报并全停。
- **全停**。用户暂停、取消、预算耗尽、已交接，或所有路径均阻塞且没有明确复查期限时，在原会话汇报最后证据、当前状态以及恢复所需的决定或条件。核对并解除本任务的巡查登记、撤销已验证归属的 heartbeat。用户明确暂停时按宿主协议更新同任务原生 goal。只有同一阻塞在至少连续三个 goal 回合复现、且无可实质推进的分支时，才调用 `update_goal(status="blocked")`。交接前记录目标、授权、证据和写入归属，交给接收方核实。以后由原用户或宿主明确恢复流程，重新核实 goal 与定时状态。
- **完成**。达成所有验收条件且无待办后，在原会话报告验收证据和缺项，完成任务定时清理。对已达成的同任务原生 goal 调用 `update_goal(status="complete")`，再用 `get_goal` 回读。有预算时按工具结果汇报最终 token 用量。

等待时遵守宿主的 goal 状态和预算。原生 goal 自动续行时，只处理本轮可推进事项、变化或到期查证。达到宿主的阻塞条件就更新状态并执行全停。

清理前从 `heartbeats` 核对本任务 ID 在原会话的归属，从 `status` 回读巡查登记的 heartbeat ID。分别执行以下命令。只对同一任务的登记执行 `leave`，只用 agent-scoped `delete_heartbeat` 或相同 daemon 的 CLI 撤销已核实的 ID。列表不完整且找不到该 ID 时，记为待核实。清理失败时记录具体状态，留在原会话处理。

```bash
python3 "$skill_dir/scripts/watch.py" leave
paseo heartbeat delete --json "$heartbeat_id"
python3 "$skill_dir/scripts/watch.py" heartbeats
python3 "$skill_dir/scripts/watch.py" status
```

确认该 ID 已从原会话 heartbeat 列表移除，且本任务登记已解除。停用主机巡查器需单独确认，因为它服务其他已登记任务。用 `bash "$skill_dir/scripts/install-timer.sh" --stop` 停止并禁用该安装器生成的 timer。

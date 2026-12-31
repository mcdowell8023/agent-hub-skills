---
name: rift-dispatch
description: "Rift Dispatch: analyze task → recommend model → create Paseo sub-session, or `pi -p` call, or `codex exec` review call. Triggers: 'rift-dispatch', 'rift dispatch', 'dispatch', '派任务', '派个子会话', '选模型', '用 codebuddy', '用 v4-pro', '用 GLM', 'model dispatch', '调度', 'dev sub-session'."
user-invocable: true
argument-hint: "[--model <name>] [--thinking <level>] [--pool auto|free|paid] [--public-input] [--hub] [--worktree <path>] [--free] <task description>"
---

# Rift Dispatch

个人与 WB 两个工作域都先检查适配的免费池，再决定模型和通道；维护派发器自身也须先用已部署的 `route` 取回执，再发模型请求。回执只代表选型。主会话模型和手头原生工具不能代替选模决定。阻塞先处理原因。

## 派单要点

- `python3 ~/.agents/skills/rift-dispatch/scripts/dispatch_control.py route --cwd "$task_dir" --task <类型>`。固定命令走 `script`；默认 `--pool auto` 按严格免费、已授权个人套餐、付费兜底排序。`--pool free` 只认零计费；`--pool paid` 跳过个人套餐，但仍先走免费候选。活跃清单、`publicOnly` 与任务例外以 [机器目录](model-catalog.json) 为准。常规派单只给 `--task`。个人 `--tier` 不用于 WB，WB 兜底按任务取 Codex 型号。AMD Token Factory 两个候选为 `publicOnly`，当前计费未核实（探活返回 `opencode-billing-unverified` 时跳过），只在公开或脱敏任务带 `--public-input` 时尝试。
- 用户授权套餐时先 `budget plan-models`，确认目标、顺序与范围，按原话登记 `plan-grant`，再用 `plan-show` 回读，不推定整套餐授权。
- `publicOnly` 候选自动跳过。只有任务确属独立公开或已脱敏输入时才显式加 `--public-input`；显式选择 publicOnly 型号但未确认会阻塞。个人付费排在免费之后，按成本分档。默认 read、routine 和 fix 取一档首选 buddy-fast。development 保持一档原序。算法、显式 fix 二档、complex 和 review 不降级。默认一档无可用才试二档，回执带实际档位和 fallbackReason。显式 --model、--tier 或 --thinking 不放宽付费约束，升级到更贵档位要说明原因。
- 仅同族开发（Codex→Codex、Claude Code→Claude）用 `native-subagent` 的宿主工具与参数，继承父权限。审查始终独立只读 Paseo：`--task review` 新开 `create-child`，不复用原生通道。跨宿主开发也走 `create-child`，回执带 `background:false`、`labels['rift.decision']`（创建子会话时保留，作真实归属）以及权限和通知参数。
- 保存 `decisionId` 与决定文件。`check-child --id <ID> --decision <决定 JSON> --parent <父 ID>` 可直接读落盘决定（含 `action`/`settings`），并把实际 provider、型号、模式、思考档与 `matched` 单独记到 `child-receipts`；它不是任务验收。旧决定缺字段返回 `invalid-decision` 明确原因，不当作通过。原生子会话用父宿主工具核对。
- 续派用 `existing --target <完整 UUID> --delegate`；无 `--delegate` 默认任何主体都不订阅，非父子、在途、平级、反向、跨机即使显式也不订阅。平级、向上（子向父）、旧运行时回报一律关闭完成通知。

本机已启用 `rift_send_agent_prompt`。同一交付只设一个主脑；长任务只发一次完成通知，主脑只读文件与 inbox，重复无新内容不再回复。

WB 旧应急、个人套餐精确授权、免费池、账号槽、创建与验收登记（`record-outcome`）的操作细节见 [选模与维护](model-routing.md)。历史资料见 [归档索引](history/pre-personal-plans/README.md)。

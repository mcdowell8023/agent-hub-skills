---
name: rift-dispatch
description: "Rift Dispatch: analyze task → recommend model → create Paseo sub-session, or `pi -p` call, or `codex exec` review call. Triggers: 'rift-dispatch', 'rift dispatch', 'dispatch', '派任务', '派个子会话', '选模型', '用 codebuddy', '用 v4-pro', '用 GLM', 'model dispatch', '调度', 'dev sub-session'."
user-invocable: true
argument-hint: "[--model <name>] [--thinking <level>] [--hub] [--worktree <path>] [--free] <task description>"
---

# Rift Dispatch

所有工作区先检查适配的免费池，再决定模型和通道。此规则同样适用于维护派发器本身。**每个新子任务先用已部署版 `route` 取得派单回执，再发模型请求。** 回执只代表选型；发单后把实际子任务 ID、provider/model 与回执关联到任务台账。若派发器返回阻塞，先处理原因。主会话的模型、手头可用的原生工具均不能代替选模决定。

## 派单

在实际宿主使用目标任务的目录，避免把派发器自身或主会话的目录误当成业务目录：

```bash
python3 ~/.agents/skills/rift-dispatch/scripts/dispatch_control.py route --cwd "$task_dir" --task development
```

- 固定命令（`script`）直接运行。模型任务的 `--pool auto` 和旧参数 `--pool paid` 都先走免费候选；显式付费型号和个人档位约束后续兜底。`--pool free` 只许免费，耗尽就返回未命中。若明确指定某个免费型号，只检验该候选。活跃清单与任务例外以 [机器目录](model-catalog.json) 为准。
- Codex→Codex、Claude Code→Claude 的开发，在返回 `native-subagent` 后使用给出的宿主工具和参数；原生子任务继承父权限。跨宿主或独立审查返回 `create-child` 时使用可见 Paseo 子会话、回执中的实际权限模式和通知参数。审查按 `--task review` 新开独立只读任务。宿主不明确时回读身份再传 `--parent-provider`。
- 收到 `decisionId` 后保存决定；任务说明填写可访问资料、可写范围、验收点与证据路径。Paseo 发单后用 `check-child --id <子会话 ID> --decision <完整决定 JSON 文件> --parent <父 ID>` 核对归属、模式和等待权限；有时限的等待可加 `--wait 120`。真实业务的生产、外发及破坏性操作沿用原授权。
- 续派 Paseo 会话使用 `existing --target <完整 UUID>` 输出的通知参数。跨主机加 `--remote`；平级和子向父回报显式关闭完成订阅。原生通道直接回读原生 ID 的结果。业务请求按写权与交付证据收口。

## WB 工作项应急

免费池没有合格结果时，正常使用 WB 订阅。Codex 具体账号额度确认耗尽后，仅允许对**当前工作项、当前任务目录、用户准许的钱包和数据范围**使用个人套餐。取得明确授权后用 `budget grant` 登记，再使用 `route --work-item <ID> --cwd <同目录> --task <类型>`。一次登记可以沿用到约定验收或结项；完成用 `budget revoke`。用户同意这套设计本身不构成某个工作项的付费授权。Codex 主脑已经停机时由有额度的宿主读取同一份台账接手。详见 [操作及维护](model-routing.md)。

## Qoder 赠额（非现金）

Qoder 现有的 Credits 是赠送积分：用掉积分但没花钱。严格零积分的 `--pool free` 和 `free-pool` 只认真正零计费的候选，不把赠额写成 `0`；gfmodel（GLM-5.3-Flash）在赠额路径里，不在严格免费池。

自动常规调度的顺序是先严格免费，再赠额（`--pool auto`），`--pool free` 仍只认零计费。赠额路径只在用户已就本机现有授权明确启用、未设置过期、未退役时启用，且仅放行 gfmodel；显式 `--model` 指向 gfmodel 也走这条路径，授权或退役状态不对就返回阻塞，不回退成零积分或别的 provider。

本节只写入口结论。启用、退役、耗尽判定、槽归属、账号槽读取与真实命令一律以 [操作及维护](model-routing.md#qoder-赠额非现金) 为准，本页不重复，避免两处说法漂移；账号槽本身见 [账号槽与 rsw](model-routing.md#账号槽与-rsw)。

## 探活、排队与回执

`free-pool` 是无业务数据的诊断，正式派单使用 `route`。实时目录、合成正文与实际计费共同决定免费资格。需比较 OpenRouter 与 OpenCode 自带模型时查[免费池的任务对照与 Hub 实测](model-routing.md#免费池)。等待中先看供应商队列和恢复时间，已有账号恢复流程按错误类型处理，业务请求不自动重放。代码与测试里的成本示例只用于离线复现。所有当前模型、顺序和替换步骤见 [操作及维护](model-routing.md)；历史资料位于 [归档索引](history/pre-personal-plans/README.md)。

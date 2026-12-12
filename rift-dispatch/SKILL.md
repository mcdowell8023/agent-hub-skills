---
name: rift-dispatch
description: "Rift Dispatch: analyze task → recommend model → create Paseo sub-session, or `pi -p` call, or `codex exec` review call. Triggers: 'rift-dispatch', 'rift dispatch', 'dispatch', '派任务', '派个子会话', '选模型', '用 codebuddy', '用 v4-pro', '用 GLM', 'model dispatch', '调度', 'dev sub-session'."
user-invocable: true
argument-hint: "[--model <name>] [--thinking <level>] [--hub] [--worktree <path>] [--free] <task description>"
---

# Rift Dispatch

从本技能目录执行以下入口。各客户端沿用当前工作区的 provider 白名单、父子归属、验收和外发授权。显式选择的模型或思考档优先。

## 派单

1. 用 `python3 scripts/local-policy.py --cwd "$PWD"` 核对允许的 provider。需要免费候选时用下方实测入口。两条都不可用时才使用工作区允许的 fallback；显式要求免费的任务返回未命中。
2. 用 `python3 scripts/dispatch_control.py plan --relation child --task development` 生成调用参数。查数、核状态、固定命令选 `read`；常规验收选 `verification`，开发选 `development`，高风险疑难判断选 `complex`。显式档位传 `--thinking`。将返回的思考档用于支持该档的 provider；特定免费模型的可用档以实际能力为准。
3. 同工作区用 agent-scoped `create_agent`，传 `background:false`、provider/model、任务和第 2 步的 settings/notifyOnFinish。续派现有会话时用 `python3 scripts/dispatch_control.py existing --target <完整 UUID>` 生成 send_agent_prompt 参数，再附上业务 prompt。程序从本机存储核对真实父会话，平级、反向、重复订阅或无法核实归属时返回 false。跨主机加 `--remote`；即使工作区相同也不推断对方是子会话。平级协同传 `--relation peer`，子向父回报传 `--relation report`；在 `send_agent_prompt` **显式传返回的 notifyOnFinish**。同一完成事件只走一个回报渠道，回执本身无需再回执。同一任务由一个主会话收口。
4. 入队只确认投递。收口核对所属子会话、真实运行版本、交付物与验收证据。前后台归属保持可见。

## 免费候选与账号恢复

- 普通派单统一调用 `python3 scripts/dispatch_control.py free-pool`，程序按目录尝试免费候选。单独诊断时才传 `--provider codebuddy` 或 `--provider qoder-cn`。以 `eligible:true` 及返回的 provider/model 分派。
- Qoder 从当前账号 ACP 目录实时筛选零倍率模型，再验证最小合成回答与实际零计费。付费、计费未知、只有退出码或空正文均不准入。CodeBuddy 同样核对真实应答和实际计费。业务请求不作为探活样本。
- 在授权使用 Qoder 且用户未指定模型时，优先派 `qoderclicn/gfmodel`（CLI 名 `GLM-5.3-Flash`）。免费池只在它通过零倍率和零计费核验后优先选用。免费模型也会排队。没有正文时先看 `RESOURCE_LIMIT`、`isQueued`、队列状态和等待时间，再决定继续等待或改走有授权的通道。
- Paseo 两个 ACP 入口在终端错误上走同一个恢复程序。直接 CLI 调用前记录 `python3 scripts/dispatch_accounts.py --agent qoder-cn --status` 返回的 stamp（CodeBuddy 改为 codebuddy）；实际失败时把**服务端诊断**从 stdin 交给同脚本的 `--apply --stamp <启动戳>`。它识别账号级 429，串行调用 rsw 并回读有效槽；已换过的旧戳、仍在排队的切换、公共限流和服务队列都不重复切号。账号切换只影响后续新任务，业务请求不自动重发。应答缺失时保留原失败状态。
- 长输出落到证据文件，向主会话传结论和路径。Codex 长任务需要试早压缩时，使用独立 40 万入口；其他客户端共用上述调度规则，沿用各自原生上下文机制。

需要历史型号、CLI 专用调用、异构评审、迁移或故障细节时，按章节读取 [路由参考](ROUTING-REFERENCE.md) 与 [模型路由](model-routing.md)。当前账号的免费资格以实测为准。

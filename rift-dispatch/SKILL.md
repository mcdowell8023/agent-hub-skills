---
name: rift-dispatch
description: "Rift Dispatch: analyze task → recommend model → create Paseo sub-session, or `pi -p` call, or `codex exec` review call. Triggers: 'rift-dispatch', 'rift dispatch', 'dispatch', '派任务', '派个子会话', '选模型', '用 codebuddy', '用 v4-pro', '用 GLM', 'model dispatch', '调度', 'dev sub-session'."
user-invocable: true
argument-hint: "[--model <name>] [--thinking <level>] [--hub] [--worktree <path>] [--free] <task description>"
---

# Rift Dispatch

从本技能目录执行以下入口。各客户端沿用当前工作区的 provider 白名单、父子归属、验收和外发授权。显式选择的模型或思考档优先。

## 派单

1. 给新任务选模型、通道和权限统一用 `python3 scripts/dispatch_control.py route --cwd <任务目录> --task <类型>`。默认先试适配的免费池；只许免费用 `--pool free`，明确使用套餐用 `--pool paid`。固定命令用 `script`，查数/摘要用 `read`，边界清楚的单文件实现用 `routine`，浏览器验收用 `verification`，局部修复用 `fix`，工程实现用 `development`，算法分析用 `algorithm`，混合工作用 `mixed`，复杂推理用 `complex`。个人付费模型使用一至三档，第四层仅用于独立审查。代码审查传 `--task review`；宿主识别不明时回读主会话后传 `--parent-provider codex|claude`。选择器只读取实际宿主的目录，在已授权的模型里选择。
2. `run-script` 直接运行已有命令。`native-subagent` 使用返回的 `tool` 和 `arguments`，附上任务和必要输入。Codex 主脑→Codex 开发使用 `spawn_agent`，Claude Code 主脑→Claude 开发使用 `Agent`，同样适用 WB 和 Paseo 内的主脑。原生子任务继承父权限，使用宿主返回的子任务 ID 验收。代码审查另建独立 Paseo 会话，遵循只读任务说明和原审查门禁。`create-child` 时原样采用返回的 provider、settings、background、notifyOnFinish。保存 decision JSON 至本任务台账目录。初始任务注明允许访问的路径、可写范围、所需命令、交付和验收。创建后用 `python3 scripts/dispatch_control.py check-child --id <ID> --decision <decision.json> --parent <原主会话ID>` 回读实际归属、模型、思考档、模式及待审批。在途任务由完成/权限事件驱动，需要等下一次状态时可用一次 `--wait 120` 的本地观察。收到 permission-pending 立即核实具体请求、动作和现有授权并报告最小缺项；不能把待授权当进展或靠重复派单解决。执行席根据目录选择 Bypass Permissions、Full Access、Default；Pi 无模式时省略 modeId。审查按只读约束执行。生产写入、对外发送等仍需原任务的专门授权。
3. 对 Paseo 通道，同工作区用 agent-scoped `create_agent`，传入第 2 步的派单参数和任务。续派现有会话时用 `python3 scripts/dispatch_control.py existing --target <完整 UUID>` 生成 send_agent_prompt 参数，再附上业务 prompt。程序从本机存储核对真实父会话，平级、反向、重复订阅或无法核实归属时返回 false。跨主机加 `--remote`；即使工作区相同也不推断对方是子会话。平级协同传 `--relation peer`，子向父回报传 `--relation report`；在 `send_agent_prompt` **显式传返回的 notifyOnFinish**。同一完成事件只走一个回报渠道，回执本身无需再回执。同一任务由一个主会话收口。
4. 入队只确认投递。收口核对所属子会话、真实运行版本、交付物与验收证据。前后台归属保持可见。

## 免费候选与账号恢复

- 普通派单由 `route` 做最终能力、授权与模式核对；独立诊断用 `python3 scripts/dispatch_control.py free-pool`，可传 `--provider codebuddy` 或 `--provider qoder-cn`。以 `eligible:true` 及返回的 provider/model 分派。
- Qoder 从当前账号 ACP 目录实时筛选零倍率模型，再验证最小合成回答与实际零计费。付费、计费未知、只有退出码或空正文均不准入。CodeBuddy 同样核对真实应答和实际计费。业务请求不作为探活样本。
- 在授权使用 Qoder 且用户未指定模型时，优先派 `qoderclicn/gfmodel`（CLI 名 `GLM-5.3-Flash`）。免费池只在它通过零倍率和零计费核验后优先选用。免费模型也会排队。没有正文时先看 `RESOURCE_LIMIT`、`isQueued`、队列状态和等待时间，再决定继续等待或改走有授权的通道。
- Paseo 两个 ACP 入口在终端错误上走同一个恢复程序。直接 CLI 调用前记录 `python3 scripts/dispatch_accounts.py --agent qoder-cn --status` 返回的 stamp（CodeBuddy 改为 codebuddy）；实际失败时把**服务端诊断**从 stdin 交给同脚本的 `--apply --stamp <启动戳>`。它识别账号级 429，串行调用 rsw 并回读有效槽；已换过的旧戳、仍在排队的切换、公共限流和服务队列都不重复切号。账号切换只影响后续新任务，业务请求不自动重发。应答缺失时保留原失败状态。
- 长输出落到证据文件，向主会话传结论和路径。Codex 长任务需要试早压缩时，使用独立 40 万入口；其他客户端共用上述调度规则，沿用各自原生上下文机制。

当前规则见 [模型路由](model-routing.md) 和 [生效目录](model-catalog.json)。旧套餐、历史评测和诊断材料仅供溯源，见 [历史参考](history/pre-personal-plans/ROUTING-REFERENCE.md)。

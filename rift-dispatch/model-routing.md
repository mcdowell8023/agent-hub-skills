# 派发模型与权限

运行 `scripts/dispatch_control.py route --cwd <目标目录> --task <类型>`。免费优先用 `--pool auto`，只许免费用 `--pool free`，已授权使用订阅套餐用 `--pool paid`。命令返回可见子会话的 provider/model、支持的思考档、权限模式和通知参数。显式模型需属于已授权范围并在本机实时目录中。实际派发前核对目标工作区，固定命令可直接交给程序。

## 公司工作区

只在公司策略命中且允许 Codex 时走以下订阅兜底。固定命令直接执行；明确的语言任务用 GPT-6 Luna / medium，视觉验收、有限范围实现、局部修复用 GPT-6.1 Terra / medium，普通跨模块工程用 GPT-6.2 Sol / medium，高风险综合判断用 GPT-6.2 Sol / high。显式提高思考档要写明任务依据；模型能力缺失或策略异常时返回具体原因。GPT-6.1 Sol 可按需点名。

## 个人已购套餐

- **第一档**优先消耗合适的周期额度。常规开发可以使用 MiniMax Code 的 MiniMax-M3.1-Flash；用户说明其额度五小时限额。Step 3.7 Flash 适合高频工具调用，CodeBuddy Hy4 Flash 用于范围清楚的常规实现与整理（目录 0.03×）。Step Router V1 是自动路由选项，按用户使用经验大多落 Step 3.7；固定模型、可重复对照及异构审查应显式选模型。
- **第二档**用 CodeBuddy GLM-5.3-Flash 或 DeepSeek V4.1 Flash 处理有依据的局部疑难或算法分析；双端以 Hub 当前精确 ID 和目录为准。0.08× 和 0.11× 是此次 CodeBuddy 快照，历史 V4 Flash 0.06× 不作为现行候选。
- **第三档**用 Step 5 处理复杂工程、长链根因与方案取舍。第四层是独立审查和交叉验证，不把不同套餐的倍率或模型名直接当成能力排序。百炼、火山 Coding、火山 Agent Plan 不进入自动付费树。宿主的目录、订阅窗口和用量分别核对；未取得的余额不得估算。

## 通道、权限与接手

先确定目标工作区和目标模型，再判宿主：Codex 主会话派 Codex **开发**走原生 subagent；Claude Code 主会话派 Claude **开发**同理。在 Paseo 里启动的主会话及 WB 都执行此规则。代码审查使用独立会话，独验按项目门禁保留。原生子任务用父宿主的工具保存子任务标识与产物，无法启动时报告缺项。脚本任务直接执行。

Paseo 新执行席按实际可用的 **Bypass Permissions → Full Access → Default** 顺序设置；Pi 如不暴露模式则省略 modeId。显式只读或独立审查按只读任务约束执行。原生开发继承父会话可用权限，宿主边界以及生产写入、对外发送等原有授权继续生效。

`check-child --id <ID> --decision <派单回执 JSON> --parent <父ID>` 用于 Paseo 子会话，核对已生效模型、权限、待批请求和归属。原生通道使用父宿主的状态、返回结果和实际产物验收。模型选型与通道的实测节省需同任务对照。

机器可读目录见 [model-catalog.json](model-catalog.json)，历史规则见 [历史快照](history/pre-personal-plans/model-routing.md)。

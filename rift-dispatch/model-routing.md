# 派发模型与权限

运行 `scripts/dispatch_control.py route --cwd <目标目录> --task <类型>`。免费优先用 `--pool auto`，只许免费用 `--pool free`，已授权使用订阅套餐用 `--pool paid`。命令返回可见子会话的 provider/model、支持的思考档、权限模式和通知参数。显式模型需属于已授权范围并在本机实时目录中。实际派发前核对目标工作区，固定命令可直接交给程序。

## 公司工作区

只在公司策略命中且允许 Codex 时走以下订阅兜底。固定命令直接执行；明确的语言任务用 GPT-6 Luna / medium，视觉验收、有限范围实现、局部修复用 GPT-6.1 Terra / medium，普通跨模块工程用 GPT-6.2 Sol / medium，高风险综合判断用 GPT-6.2 Sol / high。显式提高思考档要写明任务依据；模型能力缺失或策略异常时返回具体原因。GPT-6.1 Sol 可按需点名。

## 个人已购套餐

| 档位 | 模型与入口 | 建议交付 |
|---|---|---|
| 一 | CodeBuddy Hy4 Flash | 提取、归类、已有样例可对照的单文件修改、常规测试补齐。只读任务选 read，需要编辑选 routine。 |
| 二 | CodeBuddy GLM-5.3-Flash、DeepSeek V4 Flash、Pi 的 Step 3.7 Flash | GLM 用于局部修复及验收材料；DeepSeek 优先用于算法、边界分析；Step 3.7 可做工具调用与测试迭代。按宿主实际目录取同档候选。 |
| 三 | MiniMax Code 的 MiniMax-M3.1-Flash；Pi 的 Step Router V1 | 明确的多文件开发、UI 和工具链任务优先固定 MiniMax；工作跨度变化、允许自动路由时用 mixed 选 Router。要求可复现、锁模型或独立异构审查时显式选择固定模型。 |
| 四 | Pi 的 Step 5 | 疑难集成、跨模块设计及复杂故障归因。先列出约束、失败证据和验收条件。 |

档位表示选型建议。不同订阅的倍率、限额和实际成本独立。使用实际 Paseo provider 的精确 ID。宿主只提供 V4.1 时保留版本区别，未登记的 V4 候选可改走已授权的同档 Step 3.7。Step Plan 使用 Pi 的 `stepfun/` 区域并核对套餐端点。百炼、火山 Coding、火山 Agent Plan 退出自动决策和批量探活。按量付费及其他未入表通道须单独授权。

## 权限与接手

初始任务写明目标目录、读写范围和允许的命令。Codex 优先 auto-review；CodeBuddy 纯分析可用 plan，开发优先 auto，宿主缺此模式时用 acceptEdits。MiniMax Code 开发用 default；Pi 依适配器运行，不传不存在的 modeId。权限级别以宿主可用模式和实际回读为准，生产、对外和破坏性操作沿用业务授权。目录提供模型专用的 thinking 枚举时才传该字段。

创建后执行 `check-child --id <ID> --decision <派单回执 JSON> --parent <父ID>`。父子归属、已生效模型/模式或思考档不符时先处理差异。发现待审批向负责人回报具体操作及所缺授权；确认权限事件和工具实际生效后再签收。等待时可用有截止时间的 `--wait` 在本地观察。Paseo 主会话的正式委派继续使用可见子会话；独立 Codex CLI 的短只读并行子任务可以评估原生 subagent。两种路径的 token 差额需要同任务实测。

机器可读的生效目录见 [model-catalog.json](model-catalog.json)。过往评测、钱包阶梯及回退记录见 [历史快照](history/pre-personal-plans/model-routing.md)。

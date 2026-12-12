# 选模与维护

`model-catalog.json` 是当前派发目录。列出实际模型、可选 provider、免费顺序和套餐层级，使用 `python3 scripts/dispatch_control.py catalog-check --list`。本页说明维护方法；价格、能力与现场对比见各次变更记录。

## 最小修改

| 需要调整 | 修改位置 |
|---|---|
| 已有模型换成供应商的新型号 | 在 `models.<稳定键>` 一条记录中更新 `id`；厂商 CLI 名或原生宿主名称不同，再更新同一条的 `cliName` / `nativeId`。已有任务、档位按稳定键跟随。 |
| 已有模型参加或退出限免、调整尝试先后 | 在 `freePool` 列表增删或移动稳定键。实际选用仍要求所用通道当场可用且满足零计费证据。 |
| 更换同一供应商的本机 Paseo 注册入口 | 编辑其 `providers.<稳定键>` 的 `primaryHost` 和备选 `hosts`，验证新入口已在对应设备安装并登录。 |
| 调整默认任务模型、套餐层级、Qoder 会话默认 | 分别修改 `tasks`、`personalTiers` / `personalOptional` 或 Qoder provider 的 `sessionDefault` 引用。 |
| 接入现有兼容协议的新模型 | 在 `models` 登记一个键，按用途引用到所需的任务或候选列表。全新探活协议或认证格式还需要相应 adapter 和合同测试。 |

例如替换 `models.step-fast` 的供应商版本时，保留 `step-fast`，在该记录更新供应商 ID。将已有、支持免费计费核验的 `buddy-fast` 纳入促销时，只将此键加入 `freePool`；原套餐位置仍可在促销结束后使用。登记为候选不能代替实时准入。供应商采用 CLI 名/模型 ID 两个名称时写在同一条模型记录。

在业务 worktree 改目录后，离线跑：
```bash
python3 scripts/dispatch_control.py catalog-check --file model-catalog.json --list
python3 -m unittest discover -s scripts -p 'test_*.py'
```
提交、推送特性分支并更新维护 manifest 的 pin，再用仓库的 `scripts/sync-workflow-skills.py --execute` 在两端执行标准维护。更换已登记模型通常只产生一项业务配置变更，发布 pin 与验收记录用于版本追溯。CodeBuddy、Qoder 等 provider 本体、账号与权限由各宿主维护，新增真实服务端能力后需要在宿主完成对应安装或登录。

## 免费池

自动派单运行 `route`，只读检查运行 `catalog-check --list`。以机器目录 `freePool` 的顺序和当次回执为准。下面是 **2026-12-13 的 Hub 候选与任务对照**，供选型和以后维护使用。当前接入自动探活的通道是 CodeBuddy 与 Qoder；OpenCode 自带通道和 OpenRouter 仍属手动候选。跨通道同名模型分别核对目录、工具调用、当次费用与数据使用条款。历史成功、菜单可见和厂商免费标签各自只能证明一项。

### OpenRouter 候选

表中为供应商固定 ID。在已配置的 OpenCode 精选提供商中，完整名称使用 `openrouter-verified/` 加该 ID。Hub 测试要求模型实际调用 `read` 并逐字返回随机文件内容。同一型号的 OpenRouter 直连请求另行核对 `usage.cost=0`。各耗时为单次 OpenCode 用例。以 Hub 网络评估；Mac 从本机派单时另核可用性。

| OpenRouter ID | 日常模型参照与适合任务 | Hub 工具验证及选单状态 |
|---|---|---|
| `nvidia/nemotron-3.5-lightning:free` | 参照 HY4 Flash 派轻量工作，如读日志、提取错误、按模板归档 | 38.5 秒通过，已在精选选单 |
| `recursive/flint-v1.1:free` | 可试 Step 3.7 Flash 或 GLM-5.3-Flash 常接的小修、补边界测试、追局部调用链 | 17.4 秒通过，候选。省略 `tool_choice` 时成功，曾在显式要求调用工具时返回 404 |
| `nvidia/nemotron-3.5-super-vl:free` | 参照 DeepSeek Flash 或 GLM-5.3-Flash 的常规开发，有测试可验的跨文件修复。模型支持读图，本地图片输入待实测 | 5.6 秒通过，已在精选选单 |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | 可分担 DeepSeek Flash 的纯文本方案比较、依赖梳理与边界分析 | 5.1 秒通过，候选。与 Super VL 按任务选用 |

Nano Omni 的 API 工具调用成功，OpenCode 读文件 50 秒未完成，暂缓派单。任务参照描述的是适合交给模型的工作。NVIDIA 公布的 SWE-bench Pro 成绩为 Super VL 51.78、Ultra 49.66、DeepSeek V4 Flash 0731 版 56.91、GLM-5.3-Flash 59.70。CodeBuddy 当前的 V4.1 Flash 与该评测的 0731 版本应分别看待。HY4、Step 和 MiniMax 的类比均未在本轮做同题对测。[NVIDIA 评测表](https://github.com/NVIDIA-NeMo/Nemotron/blob/main/docs/nemotron/super35/evaluate.md)

### OpenCode 自带通道

以 `opencode models --standalone` 和 `paseo provider models opencode --json` 中 **以 `opencode/` 开头的 ID** 为准。Hub 两个入口本次各列出以下 11 项。表中省略共同前缀，建议先从熟悉的同名模型选起，再按任务选专用候选。

| OpenCode 自带 ID | 常用模型参照 | 优先尝试的任务 |
|---|---|---|
| `hy4-flash-free` | CodeBuddy HY4 Flash，同名另一个入口 | 日志初筛、结构化提取、固定步骤 |
| `deepseek-v4.1-flash-free` | CodeBuddy DeepSeek V4.1 Flash，同名另一个入口 | 常规开发、回归诊断、有测试的多文件修改 |
| `flint-v1.1-free` | 对照 Step 3.7 Flash、GLM-5.3-Flash 的局部编码任务 | 修复已复现的问题、补单测 |
| `nemotron-3.5-super-vl-free` | 同名 OpenRouter Super VL，对照 DeepSeek Flash 的开发任务 | 跨文件定位；准备好图片入口后可试截图排障 |
| `nemotron-3.5-lightning-free` | 同名 OpenRouter Lightning，对照 HY4 Flash | 轻量只读、分类、摘要 |
| `mimo-v2.6-flash-free`、`muse-ember-1.1-free` | 可试 MiniMax M3.1‑Flash、Step 3.7 Flash 的小任务 | 独立小改动、整理文档或生成测试草稿 |
| `subq-savant-1.4-free` | 可分担平常交给 Step 5 的长材料梳理环节 | 跨文档找证据、读长会话、列出相关路径 |
| `big-pickle`、`iceman-free`、`tidepool-alpha-free` | 官方以匿名限免模型提供，具体底模未公开 | 用公开样例做对照试验，暂缓作为固定兜底 |

Hub 当天另以免登录、无其他 provider 的隔离 OpenCode 会话抽测三个自带入口。DeepSeek 和 HY4 返回免费用量已达上限，Flint 返回模型不可用。其余八项仅核到目录。遇到这些结果时跳过本次候选，按原决策树继续。OpenRouter 的零费用回执只属于对应 OpenRouter 请求。OpenCode 的限免期、限流和数据留存按型号分别核对；NVIDIA 免费试用端点要求避免提交机密或个人资料。[OpenCode 型号、价格与隐私条款](https://opencode.ai/docs/console/models/) · [SubQ 官方介绍](https://subq.ai/introducing-subq-savant) · [NVIDIA 免费端点条款](https://openrouter.ai/nvidia/nemotron-3-ultra-550b-a55b:free)

后续若要接入自动派发，按上文“最小修改”注册相应 provider、零费用核验与工具探活后，再维护 `freePool` 稳定键。目录或实测有变化时更新本节对应行，价格和顺序由机器目录及现场回执决定。

## 公司目录与个人目录

两种目录都先检查适配的免费候选。目录中的模型名和探活成功各自只证明一部分，免费资格还要有实际的零计费回执。只免费指令在候选耗尽后停止。个人目录的订阅顺序见目录；订阅计划与现金 API 分开。WB 正常兜底从任务取 Codex 型号。固定命令走脚本。给某个订阅或型号的许可只约束免费池之后的候选。

WB 应急例外绑定设备、工作项、确切的规范化目录、允许的钱包和工作/资料范围。只在当前账号的官方 Codex 限额返回明确耗尽证据、且同项授权匹配时使用个人订阅。一般 429、空输出、模型目录缺项或限额接口不可用都不能单独触发例外。没有具体事项授权时先给出缺项；仍有脚本、已排队构建或独立在途任务时可继续推进。工作项结项时撤销本地授权。授权期限可额外设定，跨机接手时只在用户原授权覆盖两端的前提下，分别按对应目录登记。额度按机器当前账户读取。

```bash
# 只读
python3 scripts/dispatch_control.py budget quota
python3 scripts/dispatch_control.py budget show --work-item "$item" --cwd "$task_dir"
# 仅在用户对这一具体工作项、钱包和数据范围已明确同意后登记；可重复 --wallet
python3 scripts/dispatch_control.py budget grant --work-item "$item" --cwd "$task_dir" --wallet "$wallet" --scope "$approved_scope" --user-approved
python3 scripts/dispatch_control.py route --work-item "$item" --cwd "$task_dir" --task development
python3 scripts/dispatch_control.py budget revoke --work-item "$item" --cwd "$task_dir"
```
例外回执中的工作范围随派单一并交给实际执行人。只在已批准的钱包与资料范围内操作，原生产/对外授权照常执行。主会话本身额度已耗尽时，从可用宿主读取相同任务台账与已验证版本，核实在途占用后继续。

## 通道、权限与核对

路由成功后，主会话保存 `decisionId`，使用返回的通道发单并记录实际子任务 ID。原生同族开发、独立审查和跨宿主派发共用这一先决顺序。审查检查独立性和冻结版本；Paseo 子会话用 `check-child` 回读归属及权限；原生子任务用父宿主回读。派发器能为从此入口作出的选择留证，宿主的底层原生工具仍可被直接调用，核对时把缺少事前回执的派发单独列出。

## 历史

旧套餐树、计费快照和历史用例可按 [归档索引](history/pre-personal-plans/README.md) 显式离线回放。当前入口的 `catalog-check`、`route`、`free-pool` 和 `budget` 使用现行目录。

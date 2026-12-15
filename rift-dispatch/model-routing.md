# 选模与维护

`model-catalog.json` 是当前派发目录。列出实际模型、可选 provider、免费顺序、套餐层级和可登记的套餐候选，使用 `python3 scripts/dispatch_control.py catalog-check --list`。本页说明维护方法；价格、能力与现场对比见各次变更记录。下表中的厂商型号是带日期的选型参照，不是第二份目录；当前可派型号、顺序和 `publicOnly` 仍以机器目录与现场回执为准。

## 主脑选型

这节只给 **Codex 主会话自己的型号和思考档** 作参考，和子任务的 `route` 是两件事。`route` 仍按目录、`freePool`、赠额与付费兜底决定分给执行席的 provider/型号/档位；本节不改那条链，也不授权 agent 自行换型号。用户已指定型号、会话已经在跑时，按现有型号继续，不自行改档或换型号。团队与无人值守编排分别见 [rift-team](../rift-team/SKILL.md)、[rift-unattended](../rift-unattended/SKILL.md)。

| 任务 | 主脑型号 / 思考档 |
| --- | --- |
| 常规开发 | `gpt-6.2-sol` / `high` 起 |
| 独立小任务（仅此类用 `medium`） | `gpt-6.2-sol` / `medium` |
| 可验证的简单查询 | 轻档 `gpt-6-luna` |
| 复杂或高风险 | `high` 或 `xhigh`；确有必要再考虑 `gpt-6.3-astra`（先核当期可用） |

`medium` 只给独立小任务，常规开发不从 `medium` 起；它是本型号自己的思考档，⛔ 不宣称等于别的型号的 `high`，跨型号不做档位换算。本节只定主脑，不改免费优先、账号授权、审查隔离和研发关卡；这些仍由 `/rift-dispatch` 和各工作域规则负责。

## 最小修改

| 需要调整 | 修改位置 |
|---|---|
| 已有模型换成供应商的新型号 | 在 `models.<稳定键>` 一条记录中更新 `id`；厂商 CLI 名或原生宿主名称不同，再更新同一条的 `cliName` / `nativeId`。已有任务、档位按稳定键跟随。 |
| 已有模型参加或退出限免、调整尝试先后 | 在 `freePool` 列表增删或移动稳定键。实际选用仍要求所用通道当场可用且满足零计费证据。严格免费池只放真正零积分的键。 |
| 赠额模型进退或默认赠额型号 | 在 `giftPool` 增删稳定键，并给对应模型写 `creditSource: gift`。当前按目录顺序维护五个赠额候选；是否可用另由本机生命周期与现场 `0.10x Credit` 回执决定，不靠目录开关放行。 |
| 更换同一供应商的本机 Paseo 注册入口 | 编辑其 `providers.<稳定键>` 的 `primaryHost` 和备选 `hosts`，验证新入口已在对应设备安装并登录。 |
| 调整默认任务模型、套餐层级、Qoder 会话默认 | 分别修改 `tasks`、`personalTiers` / `personalOptional` 或 Qoder provider 的 `sessionDefault` 引用。 |
| 增删可登记的个人套餐候选 | 只在 `models` 登记稳定键与供应商 ID，在 `personalTiers` 或 `personalOptional` 给有效 rank，再把键加入 `plan_keys`，实际顺序取用户授权时重复给出的 `--model`。候选 provider 须声明 `planNative: true`（可选 `planModelPrefix` 精确前缀）或有效 `planEndpoint`；目录登记不构成用户授权。 |
| 接入现有兼容协议的新模型 | 在 `models` 登记一个键，按用途引用到所需的任务或候选列表。全新探活协议或认证格式还需要相应 adapter 和合同测试。 |

例如替换 `models.step-fast` 的供应商版本时，保留 `step-fast`，在该记录更新供应商 ID。将已有、支持免费计费核验的 `buddy-fast` 纳入促销时，只将此键加入 `freePool`；原套餐位置仍可在促销结束后使用。登记为候选不能代替实时准入。供应商采用 CLI 名/模型 ID 两个名称时写在同一条模型记录。

在业务 worktree 改目录后，离线跑：
```bash
python3 scripts/dispatch_control.py catalog-check --file model-catalog.json --list
python3 -B -m unittest discover -s scripts -p 'test_*.py'
```
提交、推送特性分支并更新维护 manifest 的 pin，再用仓库的 `scripts/sync-workflow-skills.py --execute` 在两端执行标准维护。更换已登记模型通常只产生一项业务配置变更，发布 pin 与验收记录用于版本追溯。CodeBuddy、Qoder 等 provider 本体、账号与权限由各宿主维护，新增真实服务端能力后需要在宿主完成对应安装或登录。

## 调度次序与准入

自动派单运行 `route`，只读检查运行 `catalog-check --list`。个人与 WB 两个工作域都先检查适配的严格免费候选，以机器目录 `freePool` 的顺序和当次回执为准。

1. 严格免费池：按目录顺序检查实时 provider、精确型号、模式、任务例外和思考档。CodeBuddy 要求现场零费率与零费用回执；OpenCode 要求现场精确 ID，并由隔离探活证明逐字读取 nonce 文件且每个 step 零 cost。
2. Qoder 赠额：仅 `--pool auto` 或显式赠额型号进入，按 `giftPool` 顺序逐个探活；排队转下一型号，整批共享 90 秒等待预算并复用同一份 CLI 目录。
3. 个人套餐：仅 `--pool auto`、非审查任务且存在精确 `plan-grant` 时，按获批的型号与顺序尝试 `plan_keys` 候选，排在免费与赠额之后、其他付费兜底之前。默认不可用回到原兜底；显式 `--model` 不串到其他套餐型号。
4. 付费兜底：个人按目录套餐层级与显式约束选择；WB 按任务取允许的 Codex 型号。旧应急钱包仍需官方 Codex 耗尽证据与精确工作项授权。

`--pool free` 在严格免费池后停止；`--pool paid` 跳过赠额和个人套餐，但仍先试严格免费池。显式免费型号只试该型号；显式赠额型号只走赠额，不回退到其他 provider。跨通道同名模型分别核对目录、工具调用、当次费用与数据使用条款。历史成功、菜单可见和厂商免费标签各自只能证明一项。

`publicOnly` 候选自动跳过。只有任务确属独立公开或已脱敏输入时，才显式加 `--public-input`；显式指定 publicOnly 型号但未确认时返回 `public-input-required`。该标志是人工确认，不替代脱敏检查，也不授权把公司、个人或客户资料交给公开端点。

免费候选与已授权赠额的思考档自适应。`--thinking` 请求档在该型号实时支持的档位内直接用，不支持改用实时有效默认档，都不行（型号不支持思考参数或默认档无效）就省略思考参数。已授权个人套餐和付费兜底严格保留请求档位，不自适应。显式型号、零计费验证、授权、任务例外与只读审查的原有规则不变。

### OpenRouter 候选

表中为供应商固定 ID 与 2026-12-13 的 Hub 工具验证记录。在已配置的 OpenCode 精选提供商中，完整名称使用 `openrouter-verified/` 加该 ID；当前机器目录只把 Lightning 与 Super VL 纳入自动 `freePool`，其余行保留作选型参照。Hub 测试要求模型实际调用 `read` 并逐字返回随机文件内容。同一型号的 OpenRouter 直连请求另行核对 `usage.cost=0`。各耗时为单次 OpenCode 用例。以 Hub 网络评估；Mac 从本机派单时另核可用性。

| OpenRouter ID | 日常模型参照与适合任务 | Hub 工具验证及选单状态 |
|---|---|---|
| `nvidia/nemotron-3.5-lightning:free` | 参照 HY4 Flash 派轻量工作，如读日志、提取错误、按模板归档 | 38.5 秒通过，已在精选选单 |
| `recursive/flint-v1.1:free` | 可试 Step 3.7 Flash 或 GLM-5.3-Flash 常接的小修、补边界测试、追局部调用链 | 17.4 秒通过，候选。省略 `tool_choice` 时成功，曾在显式要求调用工具时返回 404 |
| `nvidia/nemotron-3.5-super-vl:free` | 参照 DeepSeek Flash 或 GLM-5.3-Flash 的常规开发，有测试可验的跨文件修复。模型支持读图，本地图片输入待实测 | 5.6 秒通过，已在精选选单 |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | 可分担 DeepSeek Flash 的纯文本方案比较、依赖梳理与边界分析 | 5.1 秒通过，候选。与 Super VL 按任务选用 |

Nano Omni 的 API 工具调用成功，OpenCode 读文件 50 秒未完成，暂缓派单。任务参照描述的是适合交给模型的工作。NVIDIA 公布的 SWE-bench Pro 成绩为 Super VL 51.78、Ultra 49.66、DeepSeek V4 Flash 0731 版 56.91、GLM-5.3-Flash 59.70。CodeBuddy 当前的 V4.1 Flash 与该评测的 0731 版本应分别看待。HY4、Step 和 MiniMax 的类比均未在本轮做同题对测。[NVIDIA 评测表](https://github.com/NVIDIA-NeMo/Nemotron/blob/main/docs/nemotron/super35/evaluate.md)

### OpenCode 自带通道

以 `opencode models --standalone` 和 `paseo provider models opencode --json` 中 **以 `opencode/` 开头的 ID** 为准。下表是 2026-12-13 的 Hub 候选与任务对照，表中省略共同前缀；当前这些稳定键已接入自动免费池，但仍是 `publicOnly`，只有独立公开或已脱敏任务才能显式 `--public-input` 使用。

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

OpenCode 自动探活使用隔离 HOME、配置和临时目录，禁用 MCP、插件、指令与额外工具，只允许读取合成 nonce 文件；必须实际调用 `read` 并逐字返回 nonce，所有 `step-finish` 明确零 cost。成功缓存 300 秒，普通失败 60 秒，超时或共享配额 300 秒；最近耗时记录最多 20 条，只含型号、耗时和完成标志，不含提示词。旧 `free-pool` 入口自己做一次 Paseo 目录校验，`route` 使用现场目录与缓存。

## 公司目录与个人目录

两种目录都先检查适配的免费候选。目录中的模型名和探活成功各自只证明一部分，免费资格还要有实际的零计费回执。只免费指令在候选耗尽后停止。个人目录的订阅顺序见目录；订阅计划与现金 API 分开。WB 正常兜底从任务取 Codex 型号。固定命令走脚本。给某个订阅或型号的许可只约束免费池之后的候选。

个人付费按成本分档，排在免费与赠额之后。默认 read、routine 和 fix 取一档首选 buddy-fast，也就是 HY4 0.03 倍。常规 development 保持一档原序 MiniMax、Step、HY4。算法、显式 fix 二档、complex 和 review 不降级。映射只写在目录，代码里不写厂商型号。

默认一档在型号或入口不兼容时，按目录顺序继续试同档。同档确实无可用才试二档，回执写实际档位和 fallbackReason。显式 --model、--tier 或 --thinking 不放宽付费约束。升级到更贵档位要在派单说明里写原因。WB 兜底、授权与个人应急钱包、审查隔离和免费优先边界保持原样。

### 个人套餐精确授权

个人套餐是免费与赠额之后的已授权优先级，不是旧应急钱包，也不要求 Codex 耗尽。可登记候选只取 `model-catalog.json` 的 `plan_keys`；它只代表可登记清单，实际尝试顺序来自用户获批的 `--model`，列入目录不等于预授权。MiniMax Code 使用原生订阅入口（`planNative` 与精确 `planModelPrefix`），不伪造 Pi `planEndpoint`；Pi 入口仍严格使用目录中的套餐 endpoint。`personalOptional` 的档位只是调度标记，不代表价格或实测结论。厂商退役旧型号时，将 `legacy_plan_key` 显式设为 `null` 并从 `models`、`personalOptional`、`plan_keys` 移除该项，v1 授权随之失效，绝不隐式改指其他型号。

```bash
# 只读列出当前目录允许登记的候选
python3 scripts/dispatch_control.py budget plan-models

# 会话授权：省略 --work-item，--cwd 必须是 WB 根；按用户批准的精确顺序登记
python3 scripts/dispatch_control.py budget plan-grant \
  --cwd "$WB_ROOT" --model "$first_approved_key" --model "$second_approved_key" \
  --scope "$approved_scope" --expires-at "$expiry" --user-approved
# 只批准一个型号时，可省略第二个 --model。

# 工作项授权：精确工作项 + 精确任务目录；不带 --work-item 即会话范围
python3 scripts/dispatch_control.py budget plan-grant \
  --work-item "$item" --cwd "$task_dir" --model "$approved_key" \
  --scope "$approved_scope" --user-approved

# 查看 / 撤销对应授权
python3 scripts/dispatch_control.py budget plan-show --cwd "$WB_ROOT"
python3 scripts/dispatch_control.py budget plan-show --work-item "$item" --cwd "$task_dir"
python3 scripts/dispatch_control.py budget plan-revoke --cwd "$WB_ROOT"
python3 scripts/dispatch_control.py budget plan-revoke --work-item "$item" --cwd "$task_dir"
```

授权绑定本机、用户、会话/工作项、规范化目录、范围与获批型号，不扩到其他账号、工作区或工作项；不同工作项不串用，精确工作项授权优先于会话授权。获批顺序只用于候选准入，不自动重放已发送的业务请求。命中回执带 `priority:"personal-plan"`（旧授权兼容回执为 `priority:"step-plan"`）与 `grantTrigger:"post-free"`；审查任务、`--pool free` 和 `--pool paid` 明确拒绝。授权只写本机私有状态，不把真实工作项 ID、范围原文或账号资料提交到仓库。

旧 `budget step-plan-grant` 与已存 v1 授权永远仅覆盖 `legacy_plan_key`（`step-router`）原型号。新 `plan-grant` 是替换授权，不是在旧授权上追加；未来新增型号不会自动获批。旧型号下架后旧授权失效，不能借迁移扩大到其他型号。

### WB 旧应急例外

旧应急例外绑定设备、工作项、确切的规范化目录、允许的钱包和工作/资料范围。只在当前账号的官方 Codex 限额返回明确耗尽证据、且同项授权匹配时使用个人订阅。一般 429、空输出、模型目录缺项或限额接口不可用都不能单独触发例外。没有具体事项授权时先给出缺项；仍有脚本、已排队构建或独立在途任务时可继续推进。工作项结项时撤销本地授权。授权期限可额外设定，跨机接手时只在用户原授权覆盖两端的前提下，分别按对应目录登记。额度按机器当前账户读取。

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

## 账号槽与 rsw

账号槽由 rsw 管理，目录里只登记脱敏指纹，不写账号名。

CodeBuddy 账号恢复只认明确账号耗尽的 CLI 429，或结构化 429 同时带 code=6004 和 category=quota。裸 6004 加 quota、排队、共享限流和普通 429 都按退避处理，不切槽。恢复只在本机明确授权的冻结身份上进行，未授权不切，过期、冷却与同账号别名跳过，pending 不算成功，按原生 rsw effective 与身份核对，最多一个备用身份。确认切槽后只对免费候选重探一次合成回复，业务请求不重放。新增或改绑账号不继承授权，需重新明确授权后用下面命令登记。Qoder 沿用现有赠额授权，MiniMax 不自动切。账号动作只透传白名单枚举 switched、pending、stale-account、no-available-slot、can-switch、login-required、rsw-unavailable、unauthorized、gift-slot-not-authorized。原因码与非负整数计数同样走白名单，缺失的探活次数省略，非零费率记为跳过，错型号不记成功。轨迹不写原始报错或账号。

```bash
# 先对照脱敏身份，不把真实指纹写进仓库
python3 scripts/quota_recovery.py fingerprints
# 登记明确授权的账号指纹，多个 --fingerprint 重复给出
python3 scripts/quota_recovery.py authorize --fingerprint <指纹>
# 变更已冻结的授权要带 --replace
python3 scripts/quota_recovery.py authorize --replace --fingerprint <新指纹>
# 授权文件在 XDG_STATE_HOME/rift-dispatch/codebuddy-auth.json

rsw list <agent> --json      # 查看已登记槽：名称、脱敏身份、到期时间、指纹
rsw use <agent> <slot> --json # 切换当前生效槽
rsw status <agent> --json     # 读当前生效槽与全部登记槽
```

- **新进程读槽**：每个新进程、新会话都要重新读 `rsw status <agent> --json` 的 `effective`，不能沿用上一个进程缓存的槽名。`rsw use` 只影响之后的进程，已经在跑的进程仍按它自己读到的槽工作。
- **到期字段不是余额结论**：rsw 快照里的 `expires_at` 可能是 `0001-01-01` 这类占位值，赠额槽尤其如此。快照过期不等于槽不可用，授权看登记，余额看现场回执。
- **槽里有什么**：每个槽带 `name`、`identity.uid`、`identity.username`、`fingerprint`、`generation`。`identity.uid` 是账号身份，`fingerprint` 与 `generation` 跟着凭据走（刷新就变），只能当凭据版本，不能当账号身份。
- **MiniMax 槽**：MiniMax 是个人套餐钱包，目录键 `minimax-code`，默认不进 rsw 的免费/赠额槽。若某端把 MiniMax 账号登记成 rsw 槽，同样用 `rsw list minimax` / `rsw use minimax <slot>` 管理，并按上面一条在新进程重读生效槽。个人套餐的额度按机器当前账户读取。

## Qoder 赠额（非现金）

Qoder 的 Credits 是赠送的：消耗积分，没有现金支出。机器目录用 `creditSource: gift` 标记这类模型，`freePool` 和 `giftPool` 分开列。`--pool free` 与 `free-pool` 只走 `freePool`，回执要求正积分严格为零；赠额回执核对模型身份与没有现金扣费，接受正积分，不把积分写成 0。

自动调度的顺序是严格免费、赠额、已登记个人套餐、原有付费兜底。`--pool auto` 在严格免费未命中后，按 `giftPool` 顺序尝试本机已授权赠额，个人范围和工作区范围都支持。`--pool free` 仍只认零计费，`--pool paid` 不走赠额或个人套餐；显式 `--model` 指向赠额型号时只走赠额这条路径，授权不对就返回阻塞，不回退成零积分或别的 provider。

赠额路径要同时满足：本机已用 `qoder-gift enable` 登记用户对现有赠额的明确授权、没有过期、没有退役、当前账号已授权；候选是 `giftPool` 成员，现场目录精确命中 `modelId` 与 `cliName`，描述恰好为 `0.10x Credit`。不使用 `max` 子串过滤，`MiniMax-M3.1-Flash` 不会被误杀。回执必须披露有限且非负的 `total_credits`，实名型号匹配，现金费用为零。

- **登记即授权，余额靠现场**：enable 当场读取 rsw 登记的全部有名 Qoder 槽，为有稳定身份的槽各存一枚单向指纹。rsw 快照的到期字段不参与判断；快照显示过期但原生 CLI 仍在服务的槽照样冻结。重复 enable 不再加入新槽。授权范围不会因为探活或换进程而扩大。
- **只授权当前账号**：`enable --current-slot-only` 只冻结运行时当前生效、且有稳定身份的那个账号，其余已登记槽不进授权范围；当前槽没有稳定身份时命令报缺项并退出，不会默认改成全体。两种模式都遵守同一条边界：已有冻结授权之上不再加槽。
- **授权跟着账号走，不跟槽名走**：指纹取槽的稳定身份，优先 `identity.uid`，没有 uid 时退到 `identity.username`，只存单向摘要，不落原值。同一账号刷新凭据（`fingerprint`、`generation` 变化）指纹不变，授权继续有效；同名槽改绑到别人账号，指纹随之改变，**不沿用原授权**，余额未知就不探活、不扣费。缺稳定身份的槽一律不授权、不探活，只在 `qoder-gift status` 的 `unidentifiedSlots` 里计数说明。赠额的启动归因用这套账号指纹，与 `dispatch_accounts` 的 name-only stamp 相互独立；后者只服务旧的 rsw 恢复流程。
- **耗尽信号要有归属**：只有明确归属本账号的赠送/附加余额用光才算耗尽。官方 [CLI 用量说明](https://docs.qoder.cn/cli/usage) 的 `/usage` 报告（`Plan Credits Used 0/0, Add-on Credits Used 1/600`）是用量，不是耗尽；普通 429、排队、单窗限流、套餐额度、充值来源不明也不算；明确否定（`gift credits are not exhausted`、赠额未耗尽）同样不算。归属靠调用开始时读到的账号指纹判定，事后不回头认当前槽；状态里只留原因码，不写原始报错原文。
- **探活有边界**：未授权或已耗尽的槽不探活；live CLI 必须精确提供目标 ID 与 CLI 名，否则不拿别的型号顶替。一次探活只发一次请求，回执按启动槽与型号短时复用，退役高于缓存。整批共享 90 秒等待预算并复用同一份 CLI 目录，排队转下一型号，不按 45 秒乘五累积。
- **真实队列才早退**：只从当前进程族精确匹配的 `~/.qoder-cn/logs/runs/*-p<PID>/qodercli.log` 或结构化 CLI 流中的 `isQueued:true` 识别队列，读取服务端等待时间后早退并终止进程组。普通超时、本地 `queued`/`logs/latest` 或其他 PID 不误判为排队。
- **全部已授权槽耗尽才永久退役**：初次槽耗尽但其余获准槽未尽时保留可用候选，不切到未授权或已耗尽的槽。

没有可靠余额接口时，不依据普通 `/usage` 余额判断赠额是否还有：普通余额不等于购买授权。赠额耗尽后不自动充值、不买订阅、不换人账号续用。

生命周期状态在本机 `XDG_STATE_HOME/rift-dispatch/qoder-gift/`，不进仓库、不跨机同步、不改两端实际账号或配置。主会话按用户已授权的现有赠额执行启用和退役；这套命令只写状态，不碰供应商账户。

```bash
# 只读回读当前状态（未配置时保持原严格行为）
python3 scripts/dispatch_control.py qoder-gift status

# 用户当场明确授权后，登记本机使用现有赠额；可选 --expires-at 做限时
python3 scripts/dispatch_control.py qoder-gift enable --scope "现有赠额用于本机验收" --source "用户明确授权" --user-approved

# 只冻结当前生效的那个账号（缺证据时报缺项，不会默认全体，也不会扩到已有授权之外）
python3 scripts/dispatch_control.py qoder-gift enable --scope "仅当前账号赠额" --source "用户明确授权" --current-slot-only --user-approved

# 真正证明全部已授权赠额用完后，永久退役；之后不派单、不探活
python3 scripts/dispatch_control.py qoder-gift exhaust --evidence "供应商机器证据或用户确认" --user-approved

# 暂停赠额路径但不撤销永久退役
python3 scripts/dispatch_control.py qoder-gift disable
```

退役是持久状态，`route` 在新任务入口、显式赠额、会话默认注入和探活前都重新读它，旧缓存不能放行。`enable` 在已退役后拒绝；`exhaust` 可重复，幂等。

本机状态格式为 v2（按账号指纹冻结）。旧的本机状态是按槽名冻结的，指纹无法与账号指纹比对，读作「未配置」，需要用户重新授权启用；旧状态里的**退役结论继续有效**，不会被顺带清掉。

Qoder ACP 的会话默认型号只在赠额路径已启用且未退役时注入目录中的 `sessionDefault`；未授权时 Qoder 会话不锁定赠额型号，改用 CLI 自己的默认；命令里显式写出的 `-m`、`--model`、`--model=` 始终保留，不会把其他赠额型号重置为默认型号。

Qoder ACP 同样按这个状态走：已退役时在拉起子进程之前就拒绝启动；已行的会话在收到下一个新 prompt 时重读状态，明确报错并保留在途请求；非 Qoder 的错误不写 Qoder 状态；最后一次耗尽之后不再切换账号。真正的服务端额度、账号和凭据由各宿主按原边界维护，这里只维护派发器的本机开关与观察结果。

### 真实入口与并发

- 真实入口是本节命令：`dispatch_control.py route --pool auto ...` 决定通道并落一份决策留证（`XDG_STATE_HOME/rift-dispatch/decisions/<年-月>/<decisionId>.json`，0600），`qoder-gift status/enable/exhaust/disable` 维护本机生命周期，`rsw list/use/status` 管账号槽。
- 决策留证记下通道、provider、层级、赠额来源、`selected`、白名单 `grantTrigger`、`elapsedMs` 和免费探活轨迹。赠额命中时 `creditSource` 为 `gift`，轨迹状态为 `gift-selected`，付费兜底回执同样带轨迹（状态 `paid-fallback`）。`grantTrigger` 只接受 `post-free` 或 `codex-exhausted`，且轨迹必须已有脱敏 `candidates` 证据；个人套餐路径写 `post-free`。
- 轨迹逐候选记录实际思考档与来源（请求档 / 型号默认档 / 省略）、跳过原因码、缓存命中、冷却时长、`elapsedMs` 与 `recent` 近期成功率/耗时摘要（兼容字段 `recentProbe`）。`recent` 由 `workflow_route` 通过白名单统计构造，只含 window、count、successes、successRate、avgDurationMs、lastDurationMs。原因码覆盖 OpenCode 诊断白名单，不写原始报错或敏感字段。
- 免费与赠额回执按账号/启动槽与型号加锁复用，同一目标上的并发派单只发一次真实请求。复用 TTL 按探测完成时刻起算：免费成功 300 秒、普通失败 60 秒；赠额成功 120 秒、普通失败 30 秒；明确排队或探活超时（45s）冷却至少 300 秒（`isQueued:false` 不算排队），队列冷却取服务端 `retryAfterSeconds` 与 300 秒的较大值。服务端给出更晚的 reset 时刻时以服务端为准，缓存命中回报剩余秒数（`cacheRemaining`）。回执只选自己型号，`eligible` 为真且 model 严格匹配，错型号不选。排队不当余额耗尽，账号切换按启动槽隔离，退役仍高于缓存。生命周期写入用独占锁，槽标记互不覆盖，决策留证按次分文件互不串写。

## 通道、权限与核对

路由成功后，主会话保存 `decisionId`，使用返回的通道发单并记录实际子任务 ID。仅同族开发（Codex→Codex、Claude Code→Claude）使用 `native-subagent` 的宿主工具与参数，并继承父权限；`permission:"inherit"` 不额外扩权。审查始终走 `--task review` 的 Paseo `create-child`，检查独立性和冻结版本，不复用原生通道；跨宿主开发也走 `create-child`。Paseo 子会话用 `check-child` 回读归属、provider、型号、模式、思考档与待审批事件，原生子任务用父宿主回读。派发器能为从此入口作出的选择留证，宿主的底层原生工具仍可被直接调用，核对时把缺少事前回执的派发单独列出。

`check-child --id <ID> --decision <决定 JSON> --parent <父 ID>` 可直接读落盘决定（含 `action`/`settings`）；旧决定缺字段返回 `invalid-decision` 明确原因，不当作通过。它把预期/实际 provider、型号、模式、思考档、动作与 `matched` 单独追加到 `XDG_STATE_HOME/rift-dispatch/child-receipts/<年-月>.jsonl`，不写原始 prompt，也不把 `running` 记成任务成功。原生子会话不能用该命令观察，改用父宿主工具。

完成订阅只用于需要等结果的父子续派：`existing --target <完整 UUID> --delegate`，且必须同机、核实父子关系、尚未订阅才开启；跨机（`--remote`）不自动订阅，平级、向上（子向父）回报和旧运行时回报一律关闭完成通知。旧会话没有 `rift_send_agent_prompt` 时，回报走宿主现成方式，并显式关闭回报用的完成订阅，不能默认留着等通知。

## 结果登记（调度侧接口）

调度侧约定一个本地统计脚本，命令行形态如下；这里只给约定和可复用例子，不代表客户端已改：

```bash
python3 ~/.local/lib/rift-usage/current/dispatch_stats.py record-outcome \
  --decision-id <DECISION_ID> \
  --task <同一交付内稳定非敏感任务代号> \
  --agent-id <child> \
  --status pending|success|failed \
  --started-at <ISO> --ended-at <ISO> \
  [--tokens <N> 或 --thread-id <CodexThreadID>]
```

- `--task` 是同一交付内固定复用的非敏感代号，用来把多次记录归到同一件事；不写真实提示、客户名、邮箱、号码、真实工作项 ID 或其他 PII。代号示例：`usage-guard-1214`。
- `--tokens` 用于能读到用量的通道；Codex 原生子任务改用 `--thread-id` 对应线程，二选一，不把两者当同一字段。
- 创建时把 `route` 回执里的 `labels['rift.decision']` 随子会话创建一起保留，先记 `pending`：

```bash
python3 ~/.local/lib/rift-usage/current/dispatch_stats.py record-outcome \
  --decision-id "$DECISION_ID" --task "usage-guard-1214" \
  --agent-id "$CHILD_ID" --status pending \
  --started-at "2026-12-14T09:00:00+08:00"
```

- 子会话验收时再记最终结果；没验完保持 `pending`，失败记 `failed`，**未验收不要记 `success`**：

```bash
python3 ~/.local/lib/rift-usage/current/dispatch_stats.py record-outcome \
  --decision-id "$DECISION_ID" --task "usage-guard-1214" \
  --agent-id "$CHILD_ID" --status success \
  --started-at "2026-12-14T09:00:00+08:00" --ended-at "2026-12-14T10:15:00+08:00" \
  --tokens 12800
```

`record-outcome` 只做结果登记，不改免费池、赠额、付费兜底、权限模式或独立审查的判定；这些仍按上文各自入口执行。落盘决定含 `action` 与 `settings`，`check-child` 可直接读；旧决定缺字段时返回 `invalid-decision` 及原因码，不判为通过。

## 历史

旧套餐树、计费快照和历史用例可按 [归档索引](history/pre-personal-plans/README.md) 显式离线回放。当前入口的 `catalog-check`、`route`、`free-pool` 和 `budget` 使用现行目录。

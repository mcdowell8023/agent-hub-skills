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

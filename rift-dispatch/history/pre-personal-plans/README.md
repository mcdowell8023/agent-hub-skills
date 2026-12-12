# 旧套餐路由的离线回放

此目录保留旧版路由文档、模型目录、测试和探测夹具。命令从 `rift-dispatch/` 根目录执行。

| 想核对的内容 | 命令 |
| --- | --- |
| 当前生效目录的交叉引用、模型和路由配置 | `python3 scripts/consistency-check.py` |
| 当前路由和免费探测入口的离线测试 | `python3 -m unittest discover -s scripts` |
| 历史路由的 181 个用例 | `python3 scripts/pipeline-test.py --historical` |
| 历史 Markdown 决策树的覆盖率 | `python3 scripts/coverage-check.py --historical` |
| 归档文档、示例配置和脚本的一致性 | `python3 scripts/consistency-check.py --historical` |
| 旧探测行为的回放，本地回环服务与假 CLI | `bash scripts/probe-models-test.sh --historical` |
| 旧冷却记录的离线读写测试 | `bash scripts/cooldown-test.sh --historical` |

历史一致性检查只读取归档材料。本机 Pi 目录未随快照保存。旧探测脚本仅供离线夹具使用，历史结果只描述当时的规则。

现行免费探测返回 `eligible`、模型和渠道。普通入口 `bash scripts/probe-models.sh`、`--free` 和 `--all` 都委托 `dispatch_control.py free-pool` 取得首个通过准入的候选。输入 `provider/model` 可限于单个候选。CodeBuddy 兼容入口 `bash scripts/cb-probe.sh [model]` 始终限定在 CodeBuddy。OpenCode 旧清单接口仅输出当前免费池准入的 OpenCode 型号；当目录没有适配器时退出非零，`--plain` 输出为空。

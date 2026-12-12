# rift-unattended

在原 Paseo 会话里继续推进无人值守任务：台账、Codex/Pi goal、30 分钟 heartbeat、按宿主分派的开发和独立验收子会话、停滞巡查。

> 这是**用户说明**。执行细节在 [SKILL.md](SKILL.md)；下面的 shell 命令是执行席内部用的，普通用户不需要自己敲。

开发按宿主分派。Codex 和 Claude Code 的同族开发使用原生 subagent；审查单独开 Paseo 会话。

## 用户怎么触发

两种入口，任选其一：

1. 对话框里选择 `/rift-unattended`，然后直接写目标。
2. 不选 skill，直接说关键词：「无人值守」「继续推进」「盯到验收」「每 30 分钟巡查」「unattended」。

然后写清楚五件事：

- 目标：最终要交付什么。
- 交付物：报告、台账、文件或链接。
- 验收条件：什么算通过，最好有可复跑命令或可点击路径。
- 允许自动：部署、读回、清理、重派子会话等。
- 必须问用户：发布、外发、真实客户、默认分支操作等。
- 停机：预算耗尽、连续阻塞、用户暂停。

例子：

> 用 `/rift-unattended` 继续推进 CRM1124 剩余验收。目标是九项业务验收全部有共享 TEST 证据；交付物是台账和验收报告；验收条件是真实点击/API 读回通过；允许自动部署测试环境、读回、清理合成数据；发布和外发问我；连续两轮无产出就停。

## 三种让老会话用上它的方式

Skill 是会话启动时注入的，**不会自动热更新到已经跑着的会话**。老会话要用上，只有三条路：

### A. 原地加载（不改业务，推荐先试）

在旧会话的输入框里贴：

> 请加载 `/Users/mcdowell/.agents/skills/rift-unattended/README.md` 和同目录 `SKILL.md`，按其中的「用户怎么触发」「开箱即用」「provider 分流」执行。只更新你自己的操作规则，不要修改任何业务数据、业务任务或代码；加载完只回复“已加载”。

如果旧会话没有输入框，让 lead 代发同一条消息即可。它只改变操作规则，不碰业务。

### B. reload（只对 Pi 扩展可靠）

Pi 会话刚装/更新 `pi-goal`、`pi-loop` 时，才需要：

```bash
paseo agent reload "<agent-id>"
```

reload 只重启进程/扩展，**不保证**重新注入 skill 清单；Codex 和其他 provider 不要把它当唯一办法。

### C. 新会话接续（最可靠）

旧会话只做归档，新会话带上同一份任务书 + skill 启动。适合旧会话上下文已经很旧、或反复不读新规则的情况。归档用 `rift-reap`，不要直接删。

## provider 分流

| provider | 目标机制 | 老会话怎么接 |
|---|---|---|
| Codex（默认主线） | 原生 `get_goal` / `create_goal` / `update_goal` | 新会话最稳；原地加载后不要发 `/goal` |
| Pi（补充路径） | `/goal` 扩展，25 轮暂停 | 装扩展后 reload，再 `/goal`；`unbound` 正常 |
| 其他（CodeBuddy 等） | 无原生 goal，台账 + heartbeat | 只发“加载规则”消息，不要伪造 goal |

`native_goal: unbound` 对 Pi 和其他 provider 是正常状态；**对 Codex 不是**，要查 thread/身份绑定。

## 不要做什么

- 不要让用户手工敲 `agent_doctor.py`；它由执行席运行。
- 不要把 `/reload` 当普通消息发给模型，它不会加载扩展。
- 不要只凭 `status` / `LastUsage` 判活；子会话 idle 不等于完成，要看报告、inbox、logs、git 产物。
- 不要用 `cp` 分发 skill；本仓库是唯一源，各 runtime 目录用软链。

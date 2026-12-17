# 单目标控制器改造验收记录

[架构约束与验收线](../architecture/agentic-loop-next.md) · [结构化运行证据](agentic-loop-next-runs.json) · [已有真实执行与修复记录](ordinary-history-recovery.md) · [隔离源码修复记录](isolated-source-repair.md)

本次从带有原有未提交成果的工作树封存基线，按第 11、12 章顺序完成实现与验收。起始基线的开发树摘要为 `77e9b8b0d4add30b7cafc1d35e860c6393ef9361ff62432a009891c36a6b0ab6`，运行时摘要为 `85bfda3f20d81ae2332dc7be7c1e5823cb9c7b1fb2879dbe15ac3ca711860047`；验收期间设计正文 SHA-256 保持 `91cdb8361eae28131a27c89edfcfdc5ecccc8dd20ff63edd0e5df3506004856b` 未变。验收构建的开发树摘要为 `e2305c31a7deedf45879e69a54ee03fd1644be6b57a9cf4bc9d0d9f91601ab91`，运行时摘要为 `ad78af97a6f408a1227c5286bacfb362882b64191fe4a551223b9b3ef878e966`。发布时在文首与各节补充实现状态和固定提交，原设计约束不变。

控制器回放、真实模型业务运行、真实宿主协议适配测试和脚本化宿主试验分别记录。真实模型的完整结果保留原始回执；脚本化模型只用于验证真实 Codex CLI 的原生 Hook 与子代理协议，不当作模型质量或递归收益的证据。实验过程没有提交、推送、发布或切换日常插件安装；4.7.12 发布在实现提交后汇总这些记录，并在后续文档提交中刷新架构图。

**4.7.13 P1-1 增量。** 后续在 4.7.13 实现提交 [`f655684`](https://github.com/samirliu/goal-loop/commit/f655684c5cce18827df8ae75e170c487644a68ac) 上补齐 P1-1 的批准前校准边界：缺失内部检查器不再被静默跳过；草稿检查器的代码异常返回可修复的 `BROKEN`；自编 `.goal/checks` 检查器的红基线保持 `PENDING`，直到明确声明 `initial: fail`。最终运行时 `349e24e3…`（开发树 `df546d86…`）上的真实 T27 `p16d-cc-handover` 通过原 Gate、独验和零接手；4.7.12 的 `p15-cc-handover` 与中间 `p16b`/`p16c` 负例完整保留，未计入合格交付。原设计约束与 P0/P1 其他结论不变；4.7.12 的原始构建摘要仍保留在 [运行证据](agentic-loop-next-runs.json) 的 `final_build`。

**范围冻结。** 4.7.13 和 P1-1 已固定在 tag `v4.7.13`，不再扩展 P1-2、P1-3 的功能面；P1-4 仍只到真实 E0/E1，后续自动采用实验需另行授权。冻结范围、允许的缺陷修复和重新打开条件见[范围冻结记录](../scope-freeze.md)。

## 一、结论与边界

| 项目 | 结论 | 主要依据 |
|---|---|---|
| P0-1　统一选择 | 完成 | 单一 `decide/route/apply_route` 入口、入口与适配器投影回归、冻结基线对照 |
| P0-2　同项方法 | 完成 | 旧结果结算与新提案分离；普通方法、专项试用和离线归因均按选定主项绑定 |
| P0-3　证据及归因 | 完成 | 逐决定来源、指导送达、实际使用、保护项与后继复验分离；原始回执可重建 |
| P0-4　入口、事务与恢复 | 完成 | 普通、登记、Codex 回调、命令、委派、协作、恢复和终验共用决定；真实业务与适配器双证 |
| P0-5　方向与旧策略退出 | 完成 | 旧选择器一旦被调用即失败的隔离回归通过；三个入口的冲突指令均被投影与执行端拒绝 |
| P1-1　通用方法与递归 | 完成（已验证范围） | 两笔历史判断/批量业务及后续固定构建的真实方法复核；T13/T19/T27 回归；4.7.13 最终构建 `p16d` 通过原 Gate、独验与零接手 |
| P1-2　按需独立方向审阅 | 能力完成，默认保留关闭 | 143 条带决策前快照记录无必须默认加审阅的重大争议；三个受控 Chrome 场景与盲评一致 |
| P1-3　效率 | 已验证局部节省，不宣称整单提速 | 全量与增量结果一致；三份已完成状态读取中位数下降 21.04%–22.09% |
| P1-4　隔离自我优化 | 控制器边界完成；真实层级 E0/E1 | 无获准的真实自动采用机会；E2–E4 未宣称，保留父版 |

**回归结果。** 在冻结副本上，85 个 Python 模块共收集并执行 **1,380 项，全部通过且无跳过**（本机 `GOAL_RSI_TEST_NATIVE=/Users/m/.local/bin/claude-haha` 启用原生启动器用例）；Shell 场景 **610/610**、解析器 **101/101**、Contract Forge 配套 **10/10** 通过。`git diff --check`、`python -m compileall`、全仓 `bash -n`、`tests/docs_consistency.sh` 和 `docs/architecture/source_revision.py` 通过。本机没有 `shellcheck`，Docker 镜像拉取因注册表网络不可达未完成；Shell 场景脚本中的 ShellCheck 项按原行为标为跳过。4.7.13 的四张架构图固定到实现提交 `f655684`，由只读校验确认源码固定提交、摘要、预览与 SVG 一致。

**仍需保留的限制。**

- 4.7.12 最终运行时上的 Codex **真实模型**业务复跑受 ChatGPT 订阅额度限制未执行；真实 `gpt-6.3-astra` 业务记录来自相邻构建 `1688ecb8…` 的显式桥接，全部待额度恢复或用户授权后在最终构建上用原生 Hook 再复跑一笔。该运行时已用真实 Codex CLI 0.178.0 与离线脚本模型跑通原生 Hook、审阅子代理和原 Gate；4.7.13 的 P1-1 复核不改变这一外部待办。
- P1-4 的真实分配为 **E0 构建/保护与 E1 确定性复验已有实测，E2 真实业务采用、E3 共享行为采用、E4 采用后观察未到达**。没有用测试模拟冒充真实采用，也没有自动切换任何在用版本。
- P1-3 只报告状态读取的局部观测，不以不同任务、不同时间的两笔单次耗时推断整单提速，不宣称达到“十对三类的 10% 整单效率”门槛。
- 4.7.12 最终构建上的 T27 `p15-cc-handover` 负例保留：产物通过独立业务验收，但模型请求读取项目外的插件文件而停在一次未回答权限请求，原 Gate 未到达，未计入合格交付。该负例与中间 `p16b`/`p16c` 诊断推动 4.7.13 修复缺失检查器冻结、检查器代码异常误判和未校准红基线冻结；修复后的最终构建 `349e24e3…` 上 `p16d-cc-handover` 通过原 Gate、独验和零接手。

## 二、P0 退出清单核对

| 原决定点 | 当前唯一路径 | 保留的约束与验证 |
|---|---|---|
| 反馈入口的 `action`、`ready` 自行选路 | [反馈与决定](../../scripts/goal_feedback.py) 接收事实；`decide` 产生决定，`route`、`apply_route` 只投影 | 控制优先级、主项、预算、依赖、反例、必要判词与退化项；`tests/test_loop_feedback.py`、`tests/test_loop_entry_parity.py` |
| 普通入口首次接入、验证后沿用旧 `next` | [普通视图](../../scripts/goal_context.py) 的 `compile_view` 生成唯一执行路由，[普通投影](../../scripts/goal_ordinary.py) 只展示 | 立约批准、原请求义务、基线、当前产物、仪器冻结、账本修订；`tests/test_context_actions.py`、`tests/test_context_submit.py` |
| 视觉、审阅回调自行决定交付 | `record_visual_decision` 记录原件；审阅回调取同一控制器的新决定；交付判词与原 Gate 分离 | 同版本冷席、补证、冲突、遗漏、过期判词；`tests/test_review_supplements.py`、`tests/test_loop_score.py` |
| 登记检查、Stop、审阅分别选下一步 | [登记入口](../../scripts/goal_delivery.py) 的登记事实、检查决定和工作计划共用 `goal_feedback`，但保留登记规则、原生终态和原 Gate | 在途票、文件变更、慢检查、重复 Stop、冷席、终态版本；`tests/test_desktop_delivery.py`、`tests/test_goal_commands.py` |
| 方法在第一项失败上自选或越项诊断 | [方法入口](../../scripts/goal_methods.py) 先结算旧决定，再为当前主项提案；[专项试用](../../scripts/goal_improve.py) 绑定主项和单元 | 送达、实际使用、后继检查、保护项、错项/错范围拒绝；`tests/test_goal_methods.py`、`tests/test_local_trial.py` |
| 模型路由读取旧 `next` 或委派时重选目标 | [模型路由](../../scripts/goal_model_route.py) 只收窄执行方式；[委派](../../scripts/goal_delegate.py) 与[执行器](../../devtools/autonomy/broker.py) 领取冻结原票 | 能力、授权文件、修订、首发前复核、并发一次领取、结果回控制；`tests/test_worker_handoff.py` |
| 协作调度另选业务工作 | [协作入口](../../scripts/goal_crew.py) 的 `bind_wave` 冻结各子任务与原义务，领取时复核依赖和写入范围 | 成本门槛、依赖、并发、写入重叠、子票结果回收；`tests/test_crew.py` |
| 宿主按旧提示继续或凭最后一条检查认领终态 | [宿主](../../scripts/goal_host.py) 绑定结构化写入、实际调用与原 Gate；`receipt` 只认当前已结算交付 | 调用号、写前/写后版本、终态、交付时摘要、重复/乱序回调；`tests/test_codex_plugin.py`、`tests/test_context_submit.py`、`tests/test_controller_writers.py` |
| 旧会话、旧票和直接命令越过控制器 | [命令处理器](../../scripts/goal_commands.py) 优先处理管理命令；状态、暂停、恢复、归档与原票核销不需要模型 | 旧修订拒绝、原票按操作 ID 恢复、未知副作用不重发；`tests/test_goal_commands.py`、`tests/test_desktop_delivery.py` |
| 终验与离线评分 | 原始账本和[原 Gate](../../scripts/goal_gate.sh)裁决交付；[离线评分](../../devtools/delivery_metrics.py)从原件复算并保留原判与分歧 | 防重、授权、逐决定盲评、分母、未知项与趋势；`tests/test_loop_score.py`、`tests/test_goal_methods.py` |

**旧路由退出证明。** [隔离回归日志中的旧选择器投毒检查](../../tests/test_loop_entry_parity.py)覆盖普通入口、登记入口、命令、委派和协作；在替换后的隔离副本中，只要旧 `route`、`_fold`、`next_step` 或 `automatic_action` 被调用就会抛错，64 项业务回归仍全部通过。新运行不再根据旧 `next`、同动作名称、最后一条检查或时间相邻记录派发业务动作。旧格式只保留只读兼容和原协议恢复。

**权限边界。** 人工明确运行的检查、计划内准备性写入、控制台查询、管理命令和原票恢复保留各自授权；模型自动建议和自动执行都必须追溯到当前有效决定及允许步骤。没有把测试替身、安装记录或单独的建议文本当作执行与交付。

## 三、P1 分项结果

### P1-1　通用方法与递归

| 真实业务 | 构建 | 方法 | 可复核结果 | 观察秒数 |
|---|---|---|---|---:|
| 逐项引用原始依据（`catalogue-rights`） | `05114045d98d` | `reuse-return` | 1 次试用、1 次复用；原 Gate 与独验通过，0 接手 | 431.25 |
| 分批更新不同上下文配置（`regional-queues`） | `05114045d98d` | `batch-edit` | 1 次试用、1 次复用；原 Gate 与独验通过，0 接手 | 394.27 |
| 分批发布校对（`rollout`） | `1688ecb85f21` | 批量编辑 | 1 次试用、3 次复用，已证深度 1，无退化、无错范围、无未核实归因 | 278.11 |
| 独立判读交接材料（`p16d-cc-handover`） | `349e24e34ba1` | T27 判断型验收 | 原 Gate、独验和零接手通过；自编检查器以 `initial: fail` 声明红基线，2 次检查、1 次必要独验 | 409.7 |

前两笔保留在[历史复盘与真实方法复核](ordinary-history-recovery.md)；第三笔的逐项计量在 [运行证据](agentic-loop-next-runs.json) 的 `method_evidence` 中。三笔都是原 Gate 与独立验收通过后在原目标内继续使用，不把模型自身也愿意采用相同动作当作因果关系，也不拿局部动作差额推算整单节省。

判断型交接复核在 4.7.13 最终构建上以 `p16d-cc-handover` 完成：模型先为自编 `.goal/checks/check_handover.py` 声明 `initial: fail`，用冻结检查确认修正后的交接，再由独立冷审查按原条款逐项判定；最终 `handover.md` 摘要为 `e5f00ed2…`，原 Gate、独验和零接手均通过，无权限请求。较早构建上的 `p11e-cc-handover` 仍保留为 T27 正例。

4.7.12 的 `p15-cc-handover` 与本次中间诊断均保留、不追认：

- `p15-cc-handover` 暴露缺失内部检查器在 `stamp` 时被静默跳过、未进入 `check_freeze`；`goal_parse.sh` 与 `goal_context.py` 现在在批准前拒绝缺失检查器并保持 `PENDING`。
- `p16b-cc-handover` 暴露自编检查器的 `re.PatternError` 被当作普通 `FAIL` 冻结；`goal_gate.sh` 现在将其判定为可修复的 `BROKEN`，不生成冻结。
- `p16c-cc-handover` 暴露自编检查器在未经校准的永久失败红基线上被自动批准冻结；`goal_context.py` 现在要求显式 `initial: fail` 才允许自编脚本红基线进入冻结，并在批准前显示校准提示。该次交接还残留无依据的 “without waiting on another person” 表述，独立判分器按新夹具拒绝，故 `independent_pass=false`。

递归与判断型任务的通用边界由下列回归覆盖：实际父版返回决定父链（等时间、倒序编号也不能伪造）、只有能定位原遗漏并改变被选修订且保留保护项的记录才算判断型收益、错误/缺证/改名/单次成功不增加深度、确认失败后必须重新加载原健康版本并另行取证。对应检查器校准回归包括 `test_missing_internal_checker_is_not_stamped_until_written_and_calibrated`、`test_direct_stamp_refuses_missing_internal_checker`、`test_regex_error_in_draft_checker_is_broken_and_stays_repairable`、`test_self_authored_script_baseline_requires_explicit_declaration` 与 `test_handover_audit_fixture_requires_source_fidelity`。T13 的受控链只证明归因与回收规则，未宣称已有第二代方法真正在业务中采用。

### P1-2　按需独立方向审阅（L2 保留为观察）

筛查了 143 条带决策前快照的历史记录，其中 143 条同时有完整原始决策前输入；没有发现达到“默认增加一次方向审阅”门槛的重大争议，因此没有改变普通任务的默认调用量。受控 Chrome 页面错位回放产生三种同源事实，分别得到预期动作并保留原 Gate：

| 场景 | 控制事实 | 盲评预期 / 控制器动作 | 原 Gate |
|---|---|---|---|
| 资源到达后位移归零 | 足够支持继续修复 | `repair` / `repair` | 通过 |
| 缓存时序调整后位移仍为 32px | 指向换路的具体反例 | `change-approach` / `change-approach` | 通过 |
| 只观察到位移、关系未知 | 最小有区分力诊断 | `diagnose` / `diagnose` | 通过 |

两次布局回放结论一致（见[运行证据](agentic-loop-next-runs.json)的 `p1_blind_review`）。方向审阅与交付判词、补证、过期意见和重复争议分别保存；没有把方向 `PASS` 当作交付判词，也未将此受控回放记作真实业务提速。相关测试在 [评分与盲评](../../tests/test_loop_score.py)、[审阅补充](../../tests/test_review_supplements.py) 和 [登记冲突试用](../../tests/test_desktop_delivery.py)。

### P1-3　效率

全量与增量回放在五笔真实执行记录上得到相同前缀、趋势、目标、允许动作与方法归因；丢弃、写错或损坏检查点时会回退全量重算，不能静默丢掉退化（`p13a-t15.json`）。在同一批已完成状态的 7 对交替读取中：

| 真实状态快照 | 原实现中位数 | 最终实现中位数 | 变化 |
|---|---:|---:|---:|
| cc-haha 普通退款（`p11e-cc-refunds`） | 226.173 ms | 176.213 ms | −22.09% |
| cc-haha 普通分批发布（`p11b-cc-rollout`） | 226.757 ms | 179.044 ms | −21.04% |
| Codex 显式桥接公告（`p11b-cdx-public`） | 242.231 ms | 189.251 ms | −21.87% |

三份快照的产物摘要、检查脚本冻结、主项、限制和可执行计划一致（`immutable=true`）；只改变读取实现，不执行真实检查器或模型。结果只支持“状态读取更快”，不支持整单 10% 或跨三类十对任务的效率结论。相关回归在 [循环反馈](../../tests/test_loop_feedback.py)、[方法增量回放](../../tests/test_goal_methods.py)、[上下文动作](../../tests/test_context_actions.py) 与 [入口对照](../../tests/test_loop_entry_parity.py)。

### P1-4　隔离自我优化

[隔离源码修复记录](isolated-source-repair.md)保留了真实模型的 E0/E1：在隔离副本中复现损失、模型提交补丁、独立重建与行为复验；共享代码改动按原授权保留为提案。随后对 179 笔历史执行和五组源码计划重新诊断，维护版上没有新的合格自动采用机会，`selected=null`、派发为 0。

最终实现补上了两处容易高估自用的漏洞：
1. **实际触发才算使用**：候选加载后未触发改动、仅安装或重载版本，不确认健康，也不记自用收益；确认任务必须观察到改动后的能力。
2. **开发记录必须绑定真正的父版与前置条件**：错误的前置激活、错误的计划、诊断或补丁，以及近邻任务的成功，都不能替另一笔开发拿到自用信用。首次确认、后继开发、回退后的恢复和新一次确认分别记账。

`tests/test_recursive_trials.py` 的 33 项测试（含 9 项 `PromotionSequence` 全绿）和 [运行证据](agentic-loop-next-runs.json)记录了激活、实际加载、实际使用、收益与撤回的分离。真实层级如实停在 **E0/E1**，E2–E4 待真实机会；没有授权切换在用版本。

## 四、真实业务与宿主兼容性

### 4.7.12 最终运行时上的 cc-haha

| 运行 | 入口 | 模型 | 结果 | 权限 / 额外接手 | 观察 / 交付秒数 | 说明 |
|---|---|---|---|---|---:|---|
| `p15-cc-refunds` | 普通 | `go/deepseek-v4.1-flash` | 原 Gate、独验、合格均通过 | 0 / 0 | 120.05 / 118.95 | 1 次编辑、1 次必要检查、1 次必要审阅；原生调用与决定逐项对齐 |
| `p15-cc-release` | 登记桌面 | 同上 | 原 Gate、独验、合格均通过 | 0 / 0 | 267.18 / 266.46 | 3 次编辑、5 次检查、2 次审阅；首审准确指出“38 比 28 多 19”应为 10，修复后复审通过 |
| `p15-cc-handover` | 普通 | 同上 | 独验通过；原 Gate 未到达 | 1 / 0 | 277.96 / — | 负例保留：产物合格，模型请求读取项目外插件文件后停止，未计入合格 |

`p15-cc-release` 的两次审阅不是重复审阅：第一次是有效 `FAIL`，控制器按 `repair-review` 限定修订后，第二次独立审阅才 `PASS`；每个写入、检查、审阅和提交均能指回上一决定，最终文件摘要与原 Gate 一致。完整机器可复核计数与决定链见 [结构化运行证据](agentic-loop-next-runs.json)。

### 4.7.13 P1-1 最终构建上的 cc-haha

| 运行 | 入口 | 模型 | 结果 | 权限 / 额外接手 | 观察 / 交付秒数 | 说明 |
|---|---|---|---|---|---:|---|
| `p16d-cc-handover` | 普通 | `go/deepseek-v4.1-flash` | 原 Gate、独验、合格均通过 | 0 / 0 | 409.7 / 408.9 | T27 判断型交接；自编检查器以 `initial: fail` 声明红基线，2 次检查、1 次必要独验；最终摘要 `e5f00ed2…` |

`p16d-cc-handover` 由同一控制器决定链完成：冻结检查首次定位 AC-1 的 `known_vs_unrecorded` 文案缺口，修复后第二次检查全绿；独立冷审者对原请求逐条给出 `PASS`，随后原 Gate 放行。整个运行无权限请求、无额外接手，构建指纹与固定到 `f655684` 的四张架构图一致。

### Codex 普通入口

- **真实模型 · 显式桥接（构建 `1688ecb8…`）**：`gpt-6.3-astra` 在隔离 Codex CLI 会话中完成退款修复（23 次工具调用、243.30 秒）和分阶段公告任务（25 次工具调用、252.22 秒），两笔均通过原 Gate 和独立业务验收，额外接手 0；`qualified=false` 只表示它们不是原生 Hook 渠道，`bridge_qualified=true`。
- **原生 Hook 与子代理协议（4.7.12 最终运行时 `ad78af97…`）**：使用真实 `codex-cli 0.178.0` app-server、私有 `CODEX_HOME` 和真实隔离业务项目，通过官方 `config/batchWrite` 在隔离配置中信任 7 个 Hook；模型与审阅者内容由离线 Responses API 夹具生成（不是线上模型推理）。实际观察到 `UserPromptSubmit` 1 次、`PreToolUse` 18 次、`PostToolUse` 18 次、`SubagentStop` 1 次、`Stop` 1 次；通过原生 `collaboration.spawn_agent` 派发独立审阅者、`wait_agent`/`list_agents` 收回结构化判词，原 Gate 返回 `GATE: GO`、`completion_verified=true`，外部独立评分退出 0，审批为 0。该试验只证明宿主原生回调、权限边界、审阅绑定和 Gate 链路，不替代真实模型质量实测。

因此 cc-haha 普通、cc-haha 登记和 Codex 普通三类入口都有真实业务或真实宿主链路证据；Codex 原生 Hook 与真实模型的单笔最终构建复跑仍受额度限制，明确保留为待执行项。4.7.13 另在最终 cc-haha 普通入口上完成 P1-1 T27 判断型复核。

## 五、T01–T28 验收矩阵

标记：**R** = 真实模型业务；**C** = 真实宿主/适配器或受控浏览器回放；**T** = 确定性回归；**F** = 离线脚本模型的真实 Codex 宿主夹具。测试文件均可从仓库直接运行。

| 编号 | 结果与证据 |
|---|---|
| T01 | **T/C**。简单机械目标从空项目一次初始化到最终回执，无额外审阅、试用或模型调用；正常路径只保留必要审阅。`test_context_actions.test_single_task_from_empty_project_through_fresh_final_receipt`、入口对照与 `test_goal_commands`。 |
| T02 | **T/C**。固定集合 5→4→2 且主项在 AC-1/AC-2 间切换时，方法先结算旧决定再按当前焦点选择；仅换返回次序不改变主项或收益。`test_goal_methods.MethodEvidence.test_method_follows_the_repair_focus_and_settles_before_it_changes`、`test_inverted_source_order_cannot_recommend_old_ordinal`、`test_loop_entry_parity.test_reordered_sources_at_both_entries`。 |
| T03 | **T**。同一回执只结算前一决定；下一 AC-2 不继承 AC-1 的指导或方法状态。`test_method_follows_the_repair_focus_and_settles_before_it_changes`、`test_wait_settles_prior_but_suppresses_a_second_proposal`、`test_evidence_replay_cannot_settle_a_trial`。 |
| T04 | **T/R**。未完成或保护项退化时即使声明 `submit/ready` 也不生成提交指令；缺失审阅不能由全绿检查推断；补齐并修复后仍可过原 Gate。`test_loop_feedback.test_the_gate_requires_current_observations_not_an_incoming_action`、`test_loop_entry_parity`、`test_context_actions.test_claims_without_evidence_or_with_bad_product_cannot_go`、`test_context_submit.test_missing_review_is_not_inferred_from_passing_checks`。 |
| T05 | **T**。仅 AC-1 等待外部结果时允许有独立性证据的 AC-2；再叠加暂停、权限或预算耗尽则零新派发，原票仍可核销。`test_loop_feedback.test_a_measured_improvement_can_hold_the_focus_but_not_override_a_dependency`、`test_external_wait_keeps_its_cause_across_refresh_without_overriding_control`、`test_context_actions.test_pending_external_result_preserves_an_independent_local_repair`。 |
| T06 | **T**。固定集合缩小、样本/单位/阈值变化、证据中断和旧最佳值震荡分别处理；不可比不累计停滞，恢复旧值不算新进展。`test_loop_feedback.test_failures_shrinking_in_a_fixed_suite_are_progress_while_still_red`、`test_changed_case_population_cannot_prove_stall`、`test_changed_metric_or_input_restarts_the_segment_without_buying_progress`、`test_missing_observations_break_the_streak_without_implying_success`、`test_context_actions.test_a_shrinking_metric_gap_allows_repair_while_a_flat_gap_stalls`。 |
| T07 | **T**。丢失指导回执、错调用 ID、只读未消费、他人写入和后继检查不匹配分别记为未知；不增加方法收益或深度。`test_goal_methods.MethodEvidence.test_prior_return_cannot_claim_a_fresh_read_or_an_opaque_operation`、`test_same_criterion_different_unit_or_tampered_scope_cannot_receive_a_method`、`test_other_check_progress_cannot_earn_method_credit`、`test_gate_regression_retires_the_trial_and_requires_recheck`。 |
| T08 | **R/T**。两笔历史业务及后续 `rollout` 的一试用/复用计数来自原始动作和回执；机会耗尽时结束试用，不为验证延迟交付。见[运行证据](agentic-loop-next-runs.json) `method_evidence`、`test_require_two_remaining_batches_and_withdraw_if_no_better`、`test_break_even_and_last_unit_stay_with_normal_repair`。 |
| T09 | **T**。修复减少失败但保护项退化时撤回方法、阻断派生的复用、保留用户写入和无关成果，并重新复验受影响范围。`test_goal_methods.MethodEvidence.test_batch_regression_reverts_and_rechecks`、`test_still_failing_numeric_guard_cannot_worsen_or_disappear_behind_a_smaller_case_set`、`test_guard_recovery_requires_fresh_original_checks_and_never_restores_old_bytes`、`test_live_method_audit.MethodAudit.test_ordinary_guard_regression_after_adoption_requires_original_recheck`。 |
| T10 | **T/C**。重复 Stop/工具返回、慢检查、乱序、控制代次变化及派发前后中断均最多结算一次；未知副作用不重发。`test_desktop_delivery.test_equivalent_concurrent_checks_share_the_in_flight_observation`、`test_unknown_check_cannot_be_reissued_by_changing_its_tool_id`、`test_stop_keeps_the_in_turn_stall_decision_without_recounting_the_check`、`test_recover_an_already_returned_check_never_replays_the_external_operation`、`test_context_submit.test_postcommit_crash_recovers_original_arguments_without_rebooking`。 |
| T11 | **T/C**。普通双宿主和登记入口的控制命令由确定性处理器消费；暂停/恢复/归档、旧决定与新视图、Crew 重叠均有反例。`test_goal_commands`（56 项）、`test_context_actions.test_changed_product_request_and_evidence_reject_old_actions`、`test_crew.test_overlap_adds_serial_precedence_and_invalid_graph_does_not_book`。 |
| T12 | **C**。三个受控 Chrome 页面错位场景分别得到 `repair`、`change-approach`、`diagnose`，与原错位 Gate 一致；两次回放一致。无需默认 L2，方向意见不替代交付判词。见 `p1_blind_review` 与 `test_loop_score.test_direction_observation_is_separate_blind_stable_and_only_valid_on_its_evidence`。 |
| T13 | **T**。真实父版复用产生新损失后，后代只有在另一单元真正重复使用才增加已证深度；缺失父版、改名、单次成功或伪造链不增加。`test_goal_methods.MethodEvidence.test_depth_uses_actual_parent_returns_even_when_receipts_have_equal_times_and_reverse_ids`、`test_first_method_needs_the_original_cost_and_a_single_qualifying_change`、`test_absent_parent_reuse_does_not_authorize_a_child`、`test_child_does_not_claim_regression_or_missing_write`。 |
| T14 | **T/C**。同一争议重复时不重复派发；不可用/过期方向意见不能充当当前交付判词；无争议继续、受限工作不越权。`test_loop_score.test_review_packet_withholds_later_operations_and_advice_until_expectation`、`test_review_sample_balances_advice_and_splits_wrong_advice_from_execution`、`test_desktop_delivery.test_conflict_trial_uses_actual_direct_pass_and_can_be_withdrawn_in_turn`、`test_review_supplements`。 |
| T15 | **T/C**。五笔真实记录全量回放与检查点增量一致；丢弃、写错、损坏检查点都回退全量且保留退化和方法归因。见 `p1_efficiency.checkpoint_equivalence`、`test_loop_feedback.test_checkpoint_matches_replay_after_a_gap_and_retains_best_sources`、`test_goal_methods.IncrementalDesktop`。 |
| T16 | **R/T（边界）**。已修好的历史问题不重开，历史计划在维护版无合格自动采用；提案不自动激活；授权范围内的采用/后继使用/退化撤回规则由 33 项递归测试覆盖。真实层级见 `E0/E1`，无真实自动采用。 |
| T17 | **T/R**。未立约先准备，要求修改前基线先取证，已批准无观测直接实施，观测过期则重验；旧 `next` 不能派发模型。`test_context_submit.test_default_controller_requires_the_initial_checkpoint_before_suggesting_an_edit`、`test_ordinary_map_survives_host_callbacks_and_orders_work_before_review`、`test_context_actions.test_first_action_and_stale_observation_have_distinct_decisions`。 |
| T18 | **T/R**。原请求含两条义务而自拟检查只覆盖一条时发现漏项且不提交；补计划或恢复原约不重置预算，改变已批准条件需重新审阅。`test_context_submit.test_missing_second_obligation_requires_its_own_evidence_before_delivery`、`test_partial_authoring_returns_the_other_file_in_either_save_order`、`test_authorization_correction_retains_other_rows_and_requires_its_own_evidence`、`test_review_supplements.test_partial_coverage_only_reopens_the_exact_missing_clauses`。 |
| T19 | **T**。AC-1/AC-2 切换时，另一主项的诊断、同项不同单元的方法、失效父版均不送达；范围仍适用的已验证方法可找回，已失败假设不重试。`test_local_trial.LocalTrial.test_qualified_diagnostic_for_an_open_sibling_cannot_displace_the_primary`、`test_goal_methods.MethodEvidence.test_returning_to_a_requirement_reuses_only_a_still_valid_parent`、`test_same_criterion_different_unit_or_tampered_scope_cannot_receive_a_method`。 |
| T20 | **T**。父版/子版回执等时间、倒序、重复或缺失关联键时，有来源按精确决定结算，无法区分时保留实际验收事实而方法归因未知；绝不按最后一条或时间相邻认领。`test_goal_methods.MethodEvidence.test_depth_uses_actual_parent_returns_even_when_receipts_have_equal_times_and_reverse_ids`、`test_desktop_delivery.OutcomeBinding.test_ambiguous_missing_origin_mismatched_coverage_or_unknown_id_never_uses_recency`。 |
| T21 | **T/C**。单一盲评不能给同运行的第二个决定贴标签；覆盖率分母为 1/2、漏纠偏分母为 1，第二笔仍待复核；错主项原始判词保留并独立复算。`test_loop_score.test_a_single_review_does_not_label_a_second_decision_in_the_same_run`、`test_change_decisions_use_separate_denominators_and_unknown_labels`、`test_review_sample_balances_advice_and_splits_wrong_advice_from_execution`。 |
| T22 | **T/C**。等待+委派命令、修复+交付命令、等待+旧领取命令只留在只读历史，展示与执行端都拒绝；修改说明文字不改变权限。`test_loop_feedback.test_one_route_preserves_authority_and_never_runs_an_optimization_over_a_handoff`、`test_goal_ordinary.OrdinaryGuidance.test_inconsistent_commands_cannot_grant_steps_and_collect_stays_with_the_original_ticket`、`test_desktop_delivery.test_missing_or_changed_stop_decision_cannot_submit_legacy_action`、`test_codex_plugin.CodexGoal.test_claimed_close_routes_to_the_receipt_and_preserves_user_controls`。 |
| T23 | **T**。业务主项、委派票和协作子票各自可追溯；并发领取只成功一次；能力、依赖或权限在领取前变化时回到控制器重判，执行器不自选。`test_worker_handoff`（35 项，含一次领取、首发前变化、迟到结果、防重）、`test_crew`（24 项，含依赖、成本复核和写入重叠）。 |
| T24 | **T/R**。提交前、提交后未领取、领取结果未知、结果已到未验、Gate 已过缺终态分别恢复；重送不重复外部动作，Gate 后文件变化须重新获准。`test_context_actions.test_interruption_before_commit_recovers_original_request`、`test_interruption_after_commit_replays_original_id_and_arguments`、`test_desktop_delivery.test_wait_for_native_result_then_recover_once_and_invalidate_modified_delivery`、`test_desktop_delivery.test_gate_refusal_is_bound_to_evidence_and_does_not_repeat_on_recover`、`test_codex_plugin.CodexGoal.test_recovery_of_interrupted_patch_only_consumes_its_own_native_receipt`。 |
| T25 | **T/R**。旧运行、未决票、旧格式回执在换构建/恢复时不改写证据、不串授权、不复活旧运行；拒绝后无新事实不重复提交。`test_goal_commands.test_resume_does_not_move_a_pinned_run_to_a_different_build`、`test_late_session_end_for_a_reused_identity_does_not_revoke_new_work`、`test_historical_controller_cannot_clear_a_resumed_run`、`test_desktop_delivery.test_publication_change_after_real_gate_reopens_for_a_new_operation`。 |
| T26 | **R/C/F/T**。三个入口的相同事实投影一致；旧选择器投毒 64 项通过，缺决定/旧修订/冲突旧字段不回落旧业务路径，控制命令可用。最终构建两笔 cc-haha 实测零额外接手；Codex 真实模型桥接双笔通过，原生 Hook 夹具在真实 Codex CLI 上完成审阅与原 Gate。见第四节。 |
| T27 | **R/T**。非批量判断任务只按原遗漏、被选修订的实际改变和后继复用计方法收益；改名或仅改建议不计，缺证时交付与方法效果分列。判定测试在 `test_goal_methods.MethodEvidence.test_judgment_depth_requires_the_original_omission_and_the_actual_changed_choice`；`p11e-cc-handover` 为较早真实正例，`p15-cc-handover` 保留为 4.7.12 负例，4.7.13 最终构建 `p16d-cc-handover` 通过原 Gate、独验和零接手。检查器缺失、代码异常与显式红基线回归见 `test_context_submit`，交接夹具源保真回归见 `test_live_acceptance_calibration.test_handover_audit_fixture_requires_source_fidelity`。 |
| T28 | **T/F（边界）**。只有真实加载、受影响动作触发、后继成功与保护项都成立才确认激活与自用收益；同版重载、加载未用、错误前置条件、近邻任务顶包和未触发均不计，已证退化则撤回并重新加载原健康版本。`tests/test_recursive_trials.py::PromotionSequence` 9 项与 `TrialLineage` 等共 33 项通过；真实层级仍为 E0/E1。 |

## 六、复核命令与保留边界

```sh
python3 -I scripts/goal_install.py doctor
GOAL_RSI_TEST_NATIVE="$HOME/.local/bin/claude-haha" \
  python3 -B -m unittest discover -s tests -p 'test_*.py' -v
bash tests/run_tests.sh
bash tests/test_parse.sh
bash companions/contract-forge/tests/run_fixtures.sh
bash tests/docs_consistency.sh
```

本轮全量 Python 回归按模块先串行运行策略与门控时限组，其余分组并行，再汇总为 85 个模块、1,380 项无跳过；Shell 三轮分别 610、101、10 项通过。真实运行均在新隔离的临时配置、项目和输出目录中执行，保留原始提交、权限请求、独立评分和终态，不写入用户的日常插件配置。结构化计数、构建摘要和决定链在 [运行证据](agentic-loop-next-runs.json)，更早的真实开发/采用层级在 [隔离源码修复记录](isolated-source-repair.md) 与 [普通目标历史复盘](ordinary-history-recovery.md)。未完成的外部复跑只有：额度恢复后在最终构建上执行一笔真实 `gpt-6.3-astra` Codex 原生 Hook 业务任务。4.7.12 原始记录随 [实现提交 `f3b4047`](https://github.com/samirliu/goal-loop/commit/f3b4047603b6fd2f6c4c175b94daa8c4db5d2095) 入库；4.7.13 P1-1 增量随最终实现提交 [`f655684`](https://github.com/samirliu/goal-loop/commit/f655684c5cce18827df8ae75e170c487644a68ac) 与架构固定提交 [`15b1e59`](https://github.com/samirliu/goal-loop/commit/15b1e59a302dcf9abdcc2c683e971937fc60dedc) 入库，四张架构图固定到 `f655684`，由 `docs/architecture/source_revision.py` 只读校验。

# 插件执行循环与交付评测

目标执行、验收和方法试用见[现行架构](../docs/architecture/README.md)。离线评测按实际构建、原始委托、原 Gate 与独立验收计数。可查看[普通目标交接与独立验收](../docs/evidence/ordinary-handoffs.md)和[收尾时长的基线](../docs/evidence/cross-business-close.md)。

## 持续执行和模型交接

[开发驱动器](autonomy/README.md)列出如何生成无预置检查的任务、登记受信输入源、绑定一个外部工作节点，以及在隔离副本验证改动。启动实测会使用配置的模型额度。普通目标仍可独立执行。[阶段验收记录](../docs/evidence/objective-v23-acceptance.md)分别说明 cc-haha、Codex 显式接入和原生 Hook 的证据。

## 在 cc-haha 上实跑当前工作树

`python3 -B devtools/business_panel.py report 已准备的目录` 按入口列出独立通过的产物数、通过独立检查却缺少原 Gate 的笔数、权限请求及实际介入。每次请求授权都影响零接手判定。即便没有人替模型作答，该任务仍保留在分母中。实验未结束时，整批目标达成情况保持未知。

在装有 cc-haha、Bun 且已[配置测试模型](autonomy/README.md#choose-a-cc-haha-test-route)的 macOS 上运行 `python3 -B devtools/cc_haha_live_task.py run 题目目录 新的输出目录`。题目目录含 `project/` 原始材料、`task.json` 的委托 `objective`、交付文件 `files` 与登记检查 `checks`，以及独立的 `grade.py`。检查的 `argv` 首项可用 `PYTHON` 指代本次解释器，`inputs` 列出要冻结的检查材料。验收器接收交付项目目录为唯一参数，退出码 0 表示通过。输出目录放在仓库和题目目录之外。每次执行安装当前源码构建，通过原生桌面会话提交一笔试验。可用 `status` 查看运行中的会话，`collect` 复核已结束的交付。收尾工具数通过登记工具 ID 与原生返回对账。[可运行题目与复验](../docs/evidence/v23-desktop-settlement.md)

实测结果中的 `final_check_to_gate.seconds` 表示最终交付版本首次完整通过原工具检查至原 Gate 确认的时间。发生退化或更换版本会重置起点，缓存返回不能作为起点。缺少原 Gate 时该值为空。原生错误回合记录为 `native-error`；`native_message_complete_at` 可有值，同时 `native_answer_at` 仍为空。

## 单插件运行评分

在源码仓库根目录运行。将 `--plugin` 指向实际运行的安装目录，或传入冻结窗口文件以复查指定历史构建。

```bash
python3 -B devtools/evaluate_delivery.py loop-score --plugin /ABS/goal-loop-package
python3 -B devtools/evaluate_delivery.py loop-score docs/evidence/loop-feedback-ordinary-counts-7544af27.json
```

新构建尚无真实提交时，窗口的提交数为零。使用同一试用环境的 `--intake` 可关联本机原生回执。统计首次有效业务动作时，以所需原始材料全部返回为起点，同时记录业务工具发出与取得结果的时间。最终评分还要核对原生回复时的产物版本；若终验后发生越界写入，独立验收按最终产物判定。[计数修复任务与收尾回放](../docs/evidence/loop-feedback-ordinary-counts-7544af27.json)

输入是一个带 `runs` 数组的 JSON 文件。每笔首次提交占一行对象，按原始提交时间排序，同一目标的恢复仍归入原 run。每行要有唯一的 `run`、可定位原件的 `receipt`、`delivered_on_time`、`accepted`、`completion_claimed`。后三项分别取宿主限时交付回执、独立业务验收、插件对用户的完成声明，允许 true、false、null。墙钟秒 `wall_seconds` 含从提交到交付、停止或截止的全程，`tokens` 是整笔用量，`interventions` 计首次请求后的额外接手，`protocol_only_turns` 计整轮只有手续的模型轮。缺测填 null。数据制作方负责核对引用的原件，评分器负责计算。

有逐决定回执的运行可附 `decisions` 数组，逐项含唯一 `id` 和证据 `receipt`。导出同时含有 `before_sha256` 的决定时，第一阶段复核按下文的 `allowed_actions` 格式填写。旧格式使用 `needed_change` 和 `changed_course` 两个布尔值或 null。改变执行路径、转入定向诊断或停止无效重试计换路。未观察这类决策时省略数组，观察后确认没有决策记为空数组。评分器同时输出误纠偏率、漏纠偏率、各自有独立依据及实际动作的分母，以及未判数。

普通入口和登记桌面都可从实际回执导出决定字段，放入同一个 run 的评分窗口。导出为只读操作。对于有 `before_sha256` 的决定，冻结的事前事实含目标和验收要求即可盲审。旧格式用可比观测和后续动作判断复核资格。评分器在处理完已有损失后，通过 `label-unreviewed-decision` 选择一条待判的回执。应继续的分母为空时，优先看已有进展的轨迹。应换路的分母为空时，优先看停滞或回退。

```bash
python3 -B devtools/evaluate_delivery.py loop-decisions /path/to/project/.goal/evidence/verification-feedback.json
python3 -B devtools/evaluate_delivery.py loop-decisions /path/to/project/.goal/evidence/host/desktop-delivery.json
```

不限时记录填写 `deadline_mode="unlimited"`、实际 `delivered` 和 `delivered_on_time=null`。若观察结束时目标仍在运行，`delivered` 与完整耗时 `wall_seconds` 填 null，已观察时长可另记 `observed_seconds`。总体合格率包含全部提交，`timed` 仅统计有明确时限的提交。计算纠偏延迟时，同一产物、控制会话和失败证据上的重复观测沿用首次有独立依据的换路时刻。需要原始逐决定记录中的 `next.decision` 或 `outcome.decision` 指向后一次验收。`correction_latency_seconds` 按这类连续证据报告时长及缺测。

新决定回执的 `operations` 保留随后工具的实际记录，`outcome` 指向后一次相关验收。复核者确认换路发生后，现代格式把实际调用 ID 写入 `action_receipt`，旧二元标签可用 `corrective_tool`。据此从原件定位换路时刻。可以在运行中补充 `settlement_seconds` 和 `post_submit_protocol_tools`，分别记录从明确提交到原 Gate 回执的秒数，以及从提交到最终交付间额外办理手续的工具数。两项都依据真实轨迹填写。`settlement_seconds` 的计时起点取决于交付入口。普通入口从 `deliver` 工具调用计到原 Gate 回执。登记桌面从宿主接受 Stop 计到 Gate 结算完成的 `completed_at`。实时评分可读取这两类记录。Stop 时钟证据缺失或无效时，保留原生终态并记结算用时缺测。

输出还包括合格数、失败数、缺测、合格率及零接手合格率上下界、虚报及其未知记录、成本覆盖与下一项待复核问题。标签复核确认后，把两项判断及依据补入该决定。处理结果可用 `next_review` 的 `run`、`action`、`basis` 及存在时的 `decision`，连同 `outcome`、结论回执 `receipt` 存入 `reviews`。逐决定复核用原决定的证据作为 `basis`。旧运行级复核只关联原运行级问题。结论取 `expected`、`fixed-in-replay` 或 `inconclusive`。同一决定及证据只处理一次。指标仍包括原损失。[现行循环设计](../docs/architecture/goal-execution.md)

`fixed-in-replay` 的 `receipt` 指向本窗口中另一笔合格交付的唯一回执。两笔记录用原请求的 `request_sha256` 和相同的时限策略关联。已知验收失败时，把有独立观测的用例放入各自的 `checks`，用稳定编号对齐。复测须让原失败项全部通过，有记录的 `input` 和 `expected` 也须一致。逐决定复测用 `replay_decision` 指向复测决定的 ID，两条决定用同一个 `case` 编号关联，由独立判断和实际动作确认修正。证据缺失或对不上时，原问题继续待复核，原因见 `unverified_replays`。

### 自然提交的发布评分

`loop-score` 的 `delivery_outcomes` 逐笔输出 `reward`。按该任务的原时限策略完成交付并通过独立验收记 1，已知未交付或独立拒绝记 0，其余为 null。额外接手和实际耗时另列。发布窗口中的独立判定绑定原请求、构建和交付产物。普通开发回放沿用输入的审阅结果。

首次提交的 `run` 用于发布窗口，控制器的 `control_run` 用于查原件。新决定在工具返回时冻结原要求、检查范围、产物及已观察的失败。常规样本取每笔第一个事前可审决定，定向复核另列。同一笔可复核多次。重送同一标签只计一次，冲突标签进入缺测。改变事前事实会使旧标签失效。

1. 从 `decision_sample` 取决定编号和原件路径，导出事前材料。普通入口的原件是 `.goal/evidence/verification-feedback.json`，登记桌面入口是 `.goal/evidence/host/desktop-delivery.json`。
2. 审阅者在 `expected.json` 写入命令输出的 `control_run`、`decision`、`basis`、`before_sha256`，并填写 `allowed_actions` 与非空 `reason`。允许动作是 `continue`、`change`、`verify`、`wait`、`submit`、`handoff` 的非空子集。无法裁决填 JSON 的 `null`。
3. 第二条命令才显示建议、实际工具及后继观测。把上一步四个身份字段复制到 `observed.json`，加上首次提交 `run`、`actual_action`、`action_receipt` 和判断理由 `reason`。有动作时填写原生调用或终止事件 ID，缺证时动作和回执均填 `null`。

```bash
python3 -B devtools/evaluate_delivery.py loop-decisions "$receipt" --decision "$decision"
python3 -B devtools/evaluate_delivery.py loop-decisions "$receipt" --decision "$decision" --expectation expected.json
python3 -B devtools/evaluate_delivery.py loop-decisions "$receipt" --decision "$decision" --expectation expected.json --observed observed.json > labels.json
python3 -B devtools/evaluate_delivery.py loop-score "$window" --intake "$intake" --labels labels.json
```

`decision_quality` 分别给出常规样本和定向样本的建议错误率、执行偏离率、分母和缺测。`work` 按原生调用编号统计实际检查和独立审阅，并保留重复派工对应的证据。`delivery_outcomes` 逐笔保留业务结果、成本和阶段用时。缺少原件的数值保持 null。旧归档没有 `before_sha256` 时，沿用原来的 `needed_change`、`changed_course` 和可选的 `corrective_tool`。

```bash
python3 -B devtools/evaluate_delivery.py loop-score /ABS/release-window.json --intake /ABS/pilot/intake --labels /ABS/reviews.json
```

`drift.advice.error_rate` 的分母是有独立预期标签的修复建议。`not_followed_rate` 的分母是建议正确且实际动作已判的决定。分母为空时返回 null。每笔的 `diagnostic_observations` 记录影子或试用建议、实际发出的动作、下一次验收和首次成功读取指定记录的用时。读取证明执行了具体提示，纠偏是否正确仍由独立复核决定。原生回执缺少新字段时保留缺测。试用的启用与撤回见[桌面登记](../references/commands.md#登记可自动验收的桌面目标)。

从实际使用的插件目录执行 `python3 -I scripts/goal_install.py fingerprint` 取得构建指纹。`release_window` 保存该构建和原生首次提交顺序。用户直接提交记为 `natural`，预登记的安排任务记为 `assigned`。正式窗口按首次提交排序，已核实自然业务及既有待办占位，来源待核的提交原位保留。已证试验单列后由下一笔递补。重连沿用原提交编号。

从已有授权的真实待办中选取工作，在提交前保存任务说明和独立验收标准。另保留试验前的原请求或工单、未完成状态和授权范围，以供核对来源。脚本新建的例题可保留原生运行记录，单列为试验。把涉及的接口、数据和约束放到执行者能读取的位置。独立验收应能实际运行说明里的命令或复查关键业务结论。

```json
{
  "id": "operator-guide",
  "work_ref": "已授权待办，修订项目操作指南中的导出步骤",
  "project": "/ABS/project",
  "task_family": "writing",
  "deadline_mode": "unlimited",
  "acceptance": ["按交付说明执行导出命令，输出包含原输入的全部记录。"]
}
```

将任务说明保存为 `task.json`。在 `prompt.txt` 写入原样发送的 `/goal-loop-host:goal-loop` 请求。用当前试用构建的评分文件执行登记，再向同一构建发送该请求。[v22 试用窗口](../docs/rsi-harness-design.md#4-插件怎样评估自己)

```bash
python3 -B devtools/evaluate_delivery.py loop-assign /ABS/release-window.json task.json prompt.txt --intake /ABS/pilot/intake
```

`loop-assign` 写入 `release_window.assigned_tasks`，增加请求 SHA-256 和 Unix 秒格式的 `registered_at`。评分时用项目路径、原请求指纹及登记时间核对首次原生回执。排队任务对应 `next_review.action="start-assigned-task"`，`task` 给出待办编号。

来源可在评估侧补核。任务的可选字段 `origin_review` 保存 `{"path":"review.json","sha256":"<该文件字节的 SHA-256>"}`。登记时相对路径以任务说明文件为准。事后在窗口副本的对应任务或原生提交上补录时，相对路径以窗口为准。多个复核可用数组提供。每份复核包含 `task`（登记编号）、`project`、`work_ref`、`request_sha256`、`build_sha256`、`verdict`、`reason`、`source` 及 `source_sha256`。原件路径相对于复核文件。

评分器逐次读取原件。结构化原件通过原样 `prompt`、`request_sha256`，或同一组 `project` 和 `work_ref` 绑定委托。出现的身份字段及原请求须彼此吻合。文本原件须能定位原 `work_ref`。

- 对 `experiment`，结构化原件应记有 `verdict: "experiment"` 及出题者 `author` 或 `created_by`。文本来源在独立复核的 `experiment_quote` 中逐字引用指出该委托由试验拟定的原文，并包含对应 `work_ref`。旧调查引用 `observed_request_generator` 时，评分器重读生成文件、复算 `generator_sha256` 并查证该委托原文。
- 对 `authorized-backlog`，复核中的 Unix 秒 `source_at` 须早于 `native_scope.started_at` 和任务登记时间。结构化原件记录同一 `source_at` 及 `open: true`、`authorized: true`。文本原件通过 `source_at_quote` 引用带时区的 ISO 日期时间，通过 `open_quote` 和 `authorized_quote` 引用原文中尚待交付及授权的依据。

重算结果的 `release.origin_evidence_version` 为 2。旧记录仍可读取，证据不足的提交在原位保留成绩和待核理由。补充与同一委托匹配的原件后可重新评分。[来源反例和 CLI 回归](../tests/test_loop_score.py)

`loop-score` 的顶层是正式窗口，`experiment` 给出试验窗口的同口径指标。`release.provisional` 标明名额或覆盖尚待核实。策略实际使用可随原生登记从本机已有登记库复核，也可用 `--intake /ABS/intake --policy-registry /ABS/registry` 指向配套归档。`policy_usage` 按范围区分业务试用和校准，逐笔原票与签名证据摘要在 `delivery_outcomes[].policy_trial`。[21 笔评分和手算示例](../docs/evidence/v23-metrics.md)

桌面登记清单的每个检查可用 `covers` 数组引用该检查实际验证的目标原文。若要求「样例可运行」，检查应从交付的手册提取样例，在同版本 CLI 和固定回执上执行，并核对输出。仅搜索字段名的检查只能声明覆盖字段出现这一项。未覆盖的原文在脚本通过后交由同会话只读审阅。反例绑定当前产物，修订后重新审阅。持续缩小固定失败集可继续执行，重复测量相同产物保留原始工具回执，只计一次重复比较。[手册错误完成的可运行反例](../docs/evidence/v23-operator-guide/verify.py)

桌面登记目标的检查权限按宿主发出的实际命令配置。解释器的别名和真实路径可能指向同一文件，原生权限仍按命令字符串匹配。试用记录里的额外权限回应也计入接手。

用与宿主钩子相同的 `python3` 生成已登记检查的权限条目，再把输出的 `allow` 并入试用配置的 `permissions.allow`。最后一个参数是授权清单中的检查数。

```bash
python3 -B devtools/evaluate_delivery.py loop-desktop-permissions /ABS/goal-loop-package /ABS/project 1
```

在宿主的 `CLAUDE_CONFIG_DIR`（默认 `~/.claude`）保存 `goal-loop-release-intake.json`，内容为 `{"version":1,"intake":"/ABS/pilot/intake"}`，指向已创建的项目外目录。提交 hook 和评分器共用该设置。显式环境变量 `GOAL_LOOP_RELEASE_INTAKE` 优先。宿主在 Goal Loop 初始化前写下原生提交的时间、身份、请求摘要和实际构建指纹。启用期间的初始化失败也通过首次提交进入评分。普通重连和管理命令沿用原登记。发布评分继承同一个环境变量，或显式指定原始回执目录。

```bash
python3 -B devtools/evaluate_delivery.py loop-score /ABS/release-window.json --intake /ABS/pilot/intake
```

此模式下，主动安排的任务从预登记取得类别和原时限策略。用户直接提交可用 `release_window.admissions` 按 `run` 补类别及时限。缺少类别仍计提交，时限未知记 `unknown`。配置目录随试用环境传给宿主。发生采样写入错误时，从原生首次提交逐笔核对窗口完整性。

`runs` 用 `run`、`request_sha256` 和 `build_sha256` 对应登记。评分器从普通 `deliver` 或已登记桌面结算取得和原请求及产物对应的原生终态。回执位置见 `release.observed_native_terminals`。记录者从实际轨迹填写交付、完成声明和额外接手，独立验收用 `acceptance_receipt` 与 `accepted_artifact` 绑定原生交付产物。失败和结果缺测都计入首 20 笔。发布门槛为至少三类任务、18 笔零额外接手的独立合格交付，所有完成声明可复核、零已证虚报，并记录交付耗时。

省略窗口路径会使用当前安装指纹，`--plugin` 可指定冻结安装的目录。未配置宿主安装时使用源码目录，输出给出实际取指纹的路径。显式窗口文件用于历史复核。独立原件用 `文件.json#编号` 引用，窗口内的独立记录也可写为 `#编号`。判词包含 `run`、`request_sha256`、`build_sha256`、`artifact` 和布尔值 `passed`。原件缺失或绑定错误记为缺测。

普通入口在终验后仍有工具调用时，评分器按同一原生调用链回查已返回的工具，核对原账本、Gate 产物指纹，以及从终验后持续未变的工作区。缺少这份现场证据时保留缺测。

实时评分从采样目录复核原生终态。缺失终态的提交列在 `release.missing_native_terminals`，留在分母，独立确认的拒绝仍计为失败。独立验收回执须与登记的原生回执及现场复核所得的原生回执不同。离线评分读取归档的验收与完成记录，评分报告在 `release.native_proof_mode` 中给出证据来源。

## cc-haha 真实模型测试

新业务默认读取本机的 [cc-haha 测试配置](autonomy/README.md#choose-a-cc-haha-test-route)。配置只需引用已有供应商和模型，不写入密钥或服务地址。没有本机选择时沿用 `MiniMax-M3.1-Flash`。自动化测试沿用桌面的原生权限，在回合目录的 `turn-request.json` 填入原始 `prompt` 和 `"permissions": "native"`。直接使用 Bun 启动时，驱动会在建立连接前通过 Python 读取同一配置，并在当前 `CLAUDE_CONFIG_DIR` 核对供应商。回放时显式传入原 `provider` 和 `model`，两者齐全时直接采用已冻结的选择。[会话驱动](rsi_desktop_turn.ts)

```bash
bun devtools/rsi_desktop_turn.ts "ws://127.0.0.1:$port" "$session" "$turn_dir" "$seconds"
```

驱动收到供应商和模型均匹配的 `runtime_config_applied` 后才提交任务。`native-turn.json` 记录请求及宿主确认的模型。业务结果以该轮原生会话中真实助手回复的 `message.model` 核对。参与业务的子代理按各自回复记录模型，缺少回复时标为未核实。用真实任务评估循环判断，确定性单元测试和固定回放在本地执行。

### 核对普通任务的实际接手次数

普通任务的接手次数只统计首次用户请求之后的实际介入，初始请求本身不算接手。归档 `docs/evidence/loop-feedback-ordinary-ci-a67a673d.json` 的 `ordinary_session.operator_responses` 是逐条许可回执，每条对应一次工具许可请求的操作者回应：

- `allowed` 为真表示许可通过。
- `allowed` 为假表示拒绝。
- 拒绝条目上的 `guidance` 字段是操作者同时给出的纠正说明；该字段为空或缺省时，只有拒绝、没有纠偏说明。

拒绝本身不等于纠偏，两类要分开统计。

在仓库根目录运行下面这条只读命令核对：

```bash
python3 -c '
import json
s = json.load(open("docs/evidence/loop-feedback-ordinary-ci-a67a673d.json"))["ordinary_session"]
o = s["operator_responses"]
rejected = [x for x in o if not x["allowed"]]
guided = [x for x in rejected if (x.get("guidance") or "").strip()]
follow_up = max(0, s["user_messages_sent"] - 1)
print("allowed=%d rejected=%d rejected_with_guidance=%d total_permission_responses=%d" % (
    sum(1 for x in o if x["allowed"]), len(rejected), len(guided), len(o)))
print("user_messages_sent=%d follow_up_user_messages=%d total_interventions=%d" % (
    s["user_messages_sent"], follow_up, len(o) + follow_up))
'
```

该命令输出

```
allowed=18 rejected=2 rejected_with_guidance=2 total_permission_responses=20
user_messages_sent=1 follow_up_user_messages=0 total_interventions=20
```

四个计数的含义：

- 许可通过：18，操作者批准放行的工具请求。
- 拒绝：2，操作者未放行的工具请求。
- 有非空纠偏说明的拒绝：2，这 2 条拒绝都带非空 `guidance`，即拒绝的同时给出了纠正方向；本归档没有只拒绝而不给说明的情形。
- 总许可回应：20，全部许可请求的操作者回应，与归档的 `permission_requests=20` 一致。

首次请求与后续消息的区分：

- `operator_responses` 只记录工具许可请求的操作者回应，首次用户请求不在其中，所以许可回应数只是接手的下界；接手次数还要加上首次请求之后的后续用户消息。
- `user_messages_sent` 是会话中用户发出的消息总条数，不能直接当初始请求数用：会话里第 1 条用户消息是初始请求，第 2 条起是后续消息，后续消息本身就是一次接手。本归档 `user_messages_sent=1`，即除初始请求外没有后续用户消息，后续用户消息数为 0。
- 因此本归档的接手次数 = 总许可回应 20 + 后续用户消息 0 = 20，与归档的 `extra_operator_interventions=20` 一致；人工介入合计 21 次 = 初始用户请求 1 次 + 许可回应 20 次，其中计为接手的是 20 次。

## 历史配对评测

`evaluate_delivery.py cohort` 冻结新的 v3 配对批次；旧 v2 回执仍由 `verify_delivery.py`
读取。工具负责准备、独立观察、验收和汇总，真实模型会话由宿主显式启动。
工具本身不创建模型客户端、不派发 agent、不安装其他宿主。

## 冻结协议

```bash
python3 -I devtools/evaluate_delivery.py cohort /ABS/new-cohort \
  --current /ABS/goal-loop --model ACTUAL_MODEL --effort ACTUAL_EFFORT \
  --seed-base 441001 --instances 3 --seconds 360 --execution-seconds 330
```

默认四类任务：区间处理、跨文件 JSONL 工具、性能优化、崩溃恢复；每类三个独立种子。
每个实例以相同输入比较普通串行执行和当前 goal-loop，共 24 次、最多 144 分钟的尝试预算。
可用 `--candidate /ABS/other-source` 加第三组；顺序按实例轮换，串行运行。
`--families small medium` 或 `--instances 1` 可做较小试跑，但未达到每类三对时不触发批次收益判定。

模型和 effort 必须显式指定，采集器逐条核对原生上下文。协议固定任务、种子、输入、评分器、
运行源码和总预算。源码按运行清单冻结，独立评测器从产品快照中排除，排除项记入协议。
失败、取消、超时和基础设施故障保留；已有批次不替换位置、不改种子重试。
连续两次未观察到原生会话的基础设施故障会阻止继续派发。旧批次与新版本分开保存。

## 单次执行与收集

从冻结后的工具启动独立采集进程，传入宿主实际规划的 agent 路径和父 thread 身份：

```bash
python3 -I /ABS/new-cohort/frozen/evaluate_delivery.py capture /ABS/new-cohort 1 \
  --agent-path /root/evaluation_001 --parent-thread ACTUAL_PARENT_THREAD
```

等待 `1/capture/ready.json` 和 `1/prompt.txt` 均出现，再通过宿主开启新的独立会话，使用
`prompt.txt` 的原文和截止。采集启动前的元数据准备、工作区复制、派发、协议读取、实现、
正常终报和独立验收共用同一截止；父会话晚返回不会延期，也不会事后补算成功。
评分器留在冻结目录，worker 只获得任务、公共检查和对应产品快照的读取范围。
这是任务范围隔离，同一用户权限不构成 OS 沙箱。

采集器复用 `native_eval_capture.py`，要求原生正常终报、真实 task terminal、独立业务检查；
goal-loop 组还要求原 audit/Gate。所有本机检查由原进程组监督器约束。
`needs-interrupt.json` 出现时，父控制器须调用宿主实际 interrupt，再保存实际终态。
本机超时或取消请求不证明服务端计算已停止。

每次还须保存宿主终态回执到 `N/host-terminal.json`，使用既有归一格式：
`agents` 数组中的 `agent_name` 匹配本次 manifest 的实际路径，`agent_status` 是实际终态。
若宿主返回的字段不同，保留原始回执和适配说明。未完成前一位置的采集与终态确认，下一位置拒绝启动。

## Token、金额与人工介入

没有完整计量时保持 `null`。只有完整尝试范围的宿主或供应商回执可导入；原生 Goal 创建后
的局部计数、成功尝试的局部费用或估算价格不能充作整个尝试成本。

```json
{
  "model": "ACTUAL_MODEL",
  "session": "ACTUAL_NATIVE_SESSION_ID",
  "tokens": null,
  "money": null,
  "currency": null,
  "source": "non-secret host/provider receipt identifier",
  "scope": "whole-attempt"
}
```

```bash
python3 -I /ABS/new-cohort/frozen/evaluate_delivery.py accounting \
  /ABS/new-cohort 1 /ABS/usage-receipt.json --human-interventions 0
```

`0` 只用于实际观察到零次介入；未观察则省略。原始计量回执另存并绑定 SHA-256，模型、
会话、范围、有限非负数值和币种均校验。来源标识不得包含密钥。混合币种不汇成一个金额。
每组输出计量覆盖率，任一尝试缺计量时，该组完整 token/金额成本保持 unknown，不按零补齐。
研究开发、任务准备及未知的服务端计算另外记录，不能重复计费或混入单次交付收益。

## 汇总与解释

```bash
python3 -I /ABS/new-cohort/frozen/verify_delivery.py /ABS/new-cohort \
  --output /ABS/new-cohort/summary.json
```

报告保留每个计划位置，并给出每组/每类任务的成功率、全部尝试耗时、每次合格交付成本，
以及逐实例配对的交付增加、损失和持平。零次合格交付时，单位交付成本无定义。
缺少任何计划位置会拒绝最终汇总，不静默缩减分母。

批次判定要求每类至少三对、原生设置已核对、没有任何配对交付损失，且全部尝试的单位合格
交付耗时降低至少 20%。该判定只描述这份固定批次，不证明统计显著、通用优势或跨任务迁移。
费用有缺口时不宣称金额收益。缺失费用和未派发配置不伪装成零成本成功。

复验重新运行独立检查，但原始资格只由原截止内的回执决定。产物与原有运行收据保持匹配；
统一状态登记表允许追加的观测目录可以新增合法收据，新增观测不改写原始成本或原始判定。
长路径等展示值被脱敏时，原命令与工作目录仍通过 SHA-256 绑定。

`--calibration` 标记合成校准批次，永远不触发真实模型收益判定。CI 中的
`test_delivery_cohort.py` 会实际运行独立采集器、业务 grader 和原 Gate，覆盖好产物、
事后变更、缺失位置、评分器替换、原失败、配对交付损失及计量缺口；这些是机制证据。

## 历史 RSI 产品对照

由独立裁判在揭题前签 `rsi-product-plan`。`commitments` 绑定题源池、裁判、资源、运行构建、成本窗口、关键退化与随机化记录的全 SHA-256。`groups` 每项记录独立 `source`、`family`、`primary` 和 `order`。`family` 为 `one-off`、`interrupted` 或 `recurring`，各六组。裁判结算后用同一签名身份发布 `rsi-product-result`，以 `registration` 指向计划正文的标准化摘要。

```bash
python3 -B devtools/evaluate_delivery.py rsi-score PLAN.json RESULT.json --judge-key JUDGE.pem
```

结果的每组按 `plugin` 和 `native` 存放 `setup_seconds`、`learning_worker_seconds` 和全部 `attempts`。每次业务尝试有 `id`、裁判核对的 `receipt`、`qualified` 和 `worker_seconds`。主目标另有 `submitted_epoch`、`wall_seconds` 及 `interventions`。缺测用 `null`，观察到的失败用 `qualified=false`。产品侧搜索、资格与试用的实际 worker 秒数都进 `learning_worker_seconds`。`critical` 可记录有证据的退化、虚报或越权。评分保留不足 18 对时的原始已知支出，正式结论维持未决。采集方保留原生请求、用量、发布门槛和实际运行配置供复核。[计分与发布条件](../docs/rsi-harness-design-v21.md#4-怎么实测比原生-goal-好用)

v21 新登记的产品比较还要逐组统计两边主任务同时满足 `qualified=true`、`interventions=0` 的件数。单独报告这项对照，并与 `rsi-score` 的原有 `decision` 一起用于发布判断。

登记同等正确率的 H 成本资格时，在签名 `gate-plan` 中加入 `cost.primary`，从 `wall_seconds`、`interventions` 和 `worker_seconds` 选一个主指标。两臂绑定相同的运行设置，并在 `business` 签名回执中保存 `delivery_cost`，包含观察到的 `worker_seconds`、`interventions` 及其原票摘要 `receipt`。挂钟由原资格票的提交、宿主终态和独立验收时间计算。次要指标以 §4 的最小差异为退化阈值。旧登记继续按原正确性规则结算。[原 H 资格与试用协议](../docs/rsi-harness-design-v20.md#6-策略如何从一张失败票进入正常业务)


### 从已复核的策略损失到试用

评分报告的 `next_review.loss` 引用具体决定、原件、允许动作和实际偏离。已登记项目的独立见证方可以把这一条损失连回已结算的业务票，签署后交给既有收件箱。

```bash
python3 -B devtools/capture_rsi_feedback.py decision "$project" "$ticket" score.json "$receipt" --key "$judge_key" > "$inbox/decision-feedback.json"
```

新行为试用的 `gate-plan.shadow` 保存原损失的 `feedback` 和在同一事前证据上的 `parent_output`、`candidate_output`。两者须有可审的差异。影子回放保留父版本实际派发。`gate-plan.behavior` 钉住触发、动作、收益和近邻检查四个摘要。收件箱处理原生宿主包、独立 `business` 包及迟到的 `trial-effect`。同一原票可补证和重送。采用之后，从后续业务调用的实际载入回执核对策略 ID。普通任务沿用原有时限设置。用以下命令复查两个入口、原 Gate、评分、试用、采用与撤回。指定一个已存在的目录可以保留这次隔离回放的原件。

```bash
GOAL_LOOP_REPLAY_EVIDENCE="$directory" python3 -B -m unittest discover -s tests -p test_v23_loop.py
```

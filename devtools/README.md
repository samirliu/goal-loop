# 插件执行循环与交付评测

## 单插件运行评分

```bash
python3 -B devtools/evaluate_delivery.py loop-score docs/evidence/loop-feedback-v22-optional-deadline.json
```

输入是一个带 `runs` 数组的 JSON 文件。每笔首次提交占一行对象，按原始提交时间排序，同一目标的恢复仍归入原 run。每行要有唯一的 `run`、可定位原件的 `receipt`、`delivered_on_time`、`accepted`、`completion_claimed`。后三项分别取宿主限时交付回执、独立业务验收、插件对用户的完成声明，允许 true、false、null。墙钟秒 `wall_seconds` 含从提交到交付、停止或截止的全程，`tokens` 是整笔用量，`interventions` 计首次请求后的额外接手，`protocol_only_turns` 计整轮只有手续的模型轮。缺测填 null。数据制作方负责核对引用的原件，评分器负责计算。

有逐决定回执的运行可附 `decisions` 数组，逐项含唯一 `id`、证据 `receipt`、后续实际采取的 `changed_course`、按当时可见事实判定的 `needed_change`。两个判断为布尔值或 null。改变执行路径、转入定向诊断或停止无效重试计换路。未观察这类决策时省略数组，观察后确认没有决策记为空数组。评分器同时输出误纠偏率、漏纠偏率、各自有独立依据及实际动作的分母，以及未判数。

普通入口和登记桌面都可从实际回执导出决定字段，放入同一个 run 的评分窗口。导出为只读操作。验收仍有失败项、存在可比的观测且能看到后续动作时，导出标记 `reviewable`。两个独立判断留给复核者填写。评分器在处理完已有损失后，通过 `label-unreviewed-decision` 选择一条待判的回执。应继续的分母为空时，优先看已有进展的轨迹。应换路的分母为空时，优先看停滞或回退。

```bash
python3 -B devtools/evaluate_delivery.py loop-decisions /path/to/project/.goal/evidence/verification-feedback.json
python3 -B devtools/evaluate_delivery.py loop-decisions /path/to/project/.goal/evidence/host/desktop-delivery.json
```

不限时记录填写 `deadline_mode="unlimited"`、实际 `delivered` 和 `delivered_on_time=null`。若观察结束时目标仍在运行，`delivered` 与完整耗时 `wall_seconds` 填 null，已观察时长可另记 `observed_seconds`。总体合格率包含全部提交，`timed` 仅统计有明确时限的提交。纠偏延迟按独立复核确认的实际换路动作与决定的时间差统计，同时报告样本数及缺测。

输出还包括合格数、失败数、缺测、合格率及零接手合格率上下界、虚报及其未知记录、成本覆盖与下一项待复核问题。标签复核确认后，把两项判断及依据补入该决定。处理结果可用 `next_review` 的 `run`、`action`、`basis` 及存在时的 `decision`，连同 `outcome`、结论回执 `receipt` 存入 `reviews`。逐决定复核用原决定的证据作为 `basis`。旧运行级复核只关联原运行级问题。结论取 `expected`、`fixed-in-replay` 或 `inconclusive`。同一决定及证据只处理一次。指标仍包括原损失。[现行循环设计](../docs/rsi-harness-design.md)

## cc-haha 真实模型测试

新业务测试的主模型是 `MiniMax-M3.1-Flash`。在桌面测试会话中选择 MiniMax 供应商及该模型。自动化测试沿用桌面的原生权限，在回合目录的 `turn-request.json` 填入原始 `prompt` 和 `"permissions": "native"`。驱动使用与测试桌面相同的 `CLAUDE_CONFIG_DIR`，从供应商配置的模型中查找。已有归档回放可显式传入原 `provider` 和 `model`。[会话驱动](rsi_desktop_turn.ts)

```bash
bun devtools/rsi_desktop_turn.ts "ws://127.0.0.1:$port" "$session" "$turn_dir" "$seconds"
```

驱动收到供应商和模型均匹配的 `runtime_config_applied` 后才提交任务。`native-turn.json` 记录请求及宿主确认的模型。业务结果以该轮原生会话中真实助手回复的 `message.model` 核对。参与业务的子代理按各自回复记录模型，缺少回复时标为未核实。用真实任务评估循环判断，确定性单元测试和固定回放在本地执行。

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

## RSI 产品对照

由独立裁判在揭题前签 `rsi-product-plan`。`commitments` 绑定题源池、裁判、资源、运行构建、成本窗口、关键退化与随机化记录的全 SHA-256。`groups` 每项记录独立 `source`、`family`、`primary` 和 `order`。`family` 为 `one-off`、`interrupted` 或 `recurring`，各六组。裁判结算后用同一签名身份发布 `rsi-product-result`，以 `registration` 指向计划正文的标准化摘要。

```bash
python3 -B devtools/evaluate_delivery.py rsi-score PLAN.json RESULT.json --judge-key JUDGE.pem
```

结果的每组按 `plugin` 和 `native` 存放 `setup_seconds`、`learning_worker_seconds` 和全部 `attempts`。每次业务尝试有 `id`、裁判核对的 `receipt`、`qualified` 和 `worker_seconds`。主目标另有 `submitted_epoch`、`wall_seconds` 及 `interventions`。缺测用 `null`，观察到的失败用 `qualified=false`。产品侧搜索、资格与试用的实际 worker 秒数都进 `learning_worker_seconds`。`critical` 可记录有证据的退化、虚报或越权。评分保留不足 18 对时的原始已知支出，正式结论维持未决。采集方保留原生请求、用量、发布门槛和实际运行配置供复核。[计分与发布条件](../docs/rsi-harness-design-v21.md#4-怎么实测比原生-goal-好用)

v21 新登记的产品比较还要逐组统计两边主任务同时满足 `qualified=true`、`interventions=0` 的件数。单独报告这项对照，并与 `rsi-score` 的原有 `decision` 一起用于发布判断。

登记同等正确率的 H 成本资格时，在签名 `gate-plan` 中加入 `cost.primary`，从 `wall_seconds`、`interventions` 和 `worker_seconds` 选一个主指标。两臂绑定相同的运行设置，并在 `business` 签名回执中保存 `delivery_cost`，包含观察到的 `worker_seconds`、`interventions` 及其原票摘要 `receipt`。挂钟由原资格票的提交、宿主终态和独立验收时间计算。次要指标以 §4 的最小差异为退化阈值。旧登记继续按原正确性规则结算。[原 H 资格与试用协议](../docs/rsi-harness-design-v20.md#6-策略如何从一张失败票进入正常业务)

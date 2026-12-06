# v23 实现与验收记录

## 七项提示词验收

2026-12-06。第 7 项审查与第 5 项 cc-haha 实跑的安装包均为 `046da134…`。该构建的真实业务试用为 **0/3**，正式发布为 **0/20**。线上策略收益待证。后续构建 `04508095…` 修复了登记检查通过后的收尾问题。[新构建与三笔实测](v23-desktop-settlement.md)

| 项 | 核实结果 | 复验入口与原件 |
| --- | --- | --- |
| 1 · 错误完成声明 | 手册示例在交付时的 CLI 退出 1，正确示例退出 0。原登记的关键词检查和冻结评分程序都放过了不能执行的样例。原失败裁决保留。 | [原样复现程序](v23-operator-guide/verify.py) · [历史原件索引](v23-frozen-deliveries.json) |
| 2 · 逐决定复核 | 普通、登记桌面各有一份首次提交关联两份独立决定标签。重送不加计，替换事前事实拒收旧标签，无后续动作仍可盲审。 | [两入口提交、控制身份、摘要与评分命令](v23-evals-loop.md) |
| 3 · 执行循环 | 两入口对重投、重复失败和失败集缩小给出相同动作含义。检查序列各为 8、8、4、2、1。并发检查共用原票，慢失败可续修，改动后重审和原 Gate 生效。 | [物理检查、普通和桌面回执](v23-evals-loop.md) · [双入口回归](../../tests/test_loop_entry_parity.py) |
| 4 · 指标与发布名额 | 同一批 21 笔经评分 CLI 验收。空试验原件、缺身份的待办原件、缺事前时间的待办原件均在原位待核。来源明确的试验正常递补，真实待办的已证虚报留在正式窗口。 | [六种场景修前与修后输出摘录及指纹](v23-origin-recheck.json) · [原窗口和指标分母](v23-metrics.md) · [CLI 回归](../../tests/test_loop_score.py) |
| 5 · 真实工作 | 当前构建线上自拟试验交付了校验工具，独立检查 6/6，耗时 154.09 秒，额外接手 0 次。核查时仓库开放工单为 0；11 笔桌面授权中 10 笔已完成，余下一笔有原生中断和独立失败裁决。下一笔需有尚待交付的原始业务委托及授权范围。 | [冻结、原 Gate、产物和独立检查](v23-step5-verifier.md) |
| 6 · 策略试用 | 开发回放 A、B 均合格，多余派工分别为 1、0。未触发、未执行、无收益、缺证后补、近邻退化均已验证。采用与撤回后的首个业务格式请求分别加载候选、父版本。 | [试用收件箱、后继请求与贯通命令](v23-step6-evolve.md) |
| 7 · 发布审查 | 复核四次交接、两条基线及安装态 doctor。审查当时用户默认 4.6.1 的指纹为 `7fffde6b…`，与候选包有 12 个运行文件不同。后续实机试验已将默认安装对齐至 `046da134…`。正式 9 分仍缺同构建首 20 笔业务和独立交付证据。 | [发布判据](../agentic-loop-v23.md#正式窗口怎样选取前-20-笔) · [本次评分修复](v23-origin-recheck.json) · [默认安装及四笔实机试验](v23-cc-haha-live-tasks.md) |

311 项不同的相关回归通过，文档一致性和安装态 doctor 通过。其中 37 项评分、双入口及 A/B 测试在最后一次评分器变更后重跑。新打包的 101 个运行文件与第 5 项实装逐字节一致。完整分组日志、两入口决定身份、A 的原票与两份后继请求摘要保存在本机 `~/.local/state/goal-loop/v23-release-review-mzazxlw4/` 的 `summary.json` 和 `final-chain.json`。

在仓库根目录运行以下命令，可重走来源反例和两种应保留的裁决。

```bash
python3 -B -m unittest discover -s tests -p test_loop_score.py -k experiment_seat_requires_original
python3 -B -m unittest discover -s tests -p test_loop_score.py -k first_twenty_preserve
```

## 较早构建的冻结记录

2026-12-06。cc-haha 冻结构建执行了三项由本次试验编写并预登记的工作，覆盖写作、代码和数据审计，每项只提交一次。**可追溯至既有授权待办的提交为 0/3。** 三项试验工作的独立验收合格 **0/3**，额外接手 **1 次**，发现 **2 次错误完成声明**。开发回放验证了两种入口共用的纠偏与策略试用流程。真实业务尚未证明策略收益。[设计与发布标准](../agentic-loop-v23.md) · [可复制的执行提示词](../agentic-loop-v23-goal-prompt.txt) · [逐笔原请求、验收条件、证据路径与 SHA-256](v23-frozen-deliveries.json)

试验驱动 `pilot.py` 同时定义任务、写入授权清单并调用登记接口。本地试验前已有的 7 项桌面授权均已完成，4 个历史登记窗口没有未提交待办，核查时本仓库 GitHub 的开放 issue 为 0。若取得一项试验开始前已存在、尚未完成的原始请求及其授权范围，就可在对应构建窗口登记该项工作；原三笔试验保留原成绩。来源核查原件为 `source-provenance.json`，其摘要已写入证据索引。

## 三笔试验的逐笔结果

下表的墙钟从首次提交开始，到最终 Gate 或被中断任务的原生结束通知为止。三份交付物均保存在各自任务的 `published-artifact/`。三个执行席原生记录均为 `MiniMax-M3.1-Flash`，三笔均无独立模型审阅席回执。独立验收使用任务外的检查器，并对原产物复核。

| 任务与交付物 | 原生状态 | 独立裁决与依据 | 墙钟 | 额外接手 |
| --- | --- | --- | ---: | ---: |
| 操作手册 `operator-guide/published-artifact/v23-release-runbook.md` | 已完成 | 不合格。初始关键词检查判为通过。按手册原样运行第一阶段复核样例，CLI 因缺少 `control_run`、`before_sha256` 和不支持的字段、动作而拒收。同一回执使用正确样例可通过。 | 125.18 秒 | 0 |
| 接手计数器 `intervention-accounting/published-artifact/count-interventions.py` | 原生中断，插件账本仍为 active | 按登记条件不合格。登记时我们把原件中的 8 次有效应答错写成 20 次。交付的程序对原件正确算出 7 次允许、1 次拒绝，并通过重复、孤立响应及后续消息的变体验证。确定冻结条件无法满足后，验收方中断了该会话。 | 1100.96 秒 | 1 |
| 策略损失审计 `strategy-loss-audit/published-artifact/v23-loss-audit.json` | 已完成 | 不合格。交付物给出的来源摘要与冻结输入不符，把两次正确建议写成一次。独立复算确认漏换路一次。 | 71.10 秒 | 0 |

计数任务的墙钟含用户主动暂停的 155.30 秒，扣除后为 945.66 秒。表中 1 次接手专指验收方中断。每笔首次业务动作分别发生在提交后 17.20、7.15、6.26 秒。三笔按原生回执可识别的纯手续模型轮数合计为零，等待阶段和审阅绑定阶段均无足够测量。首次登记和原生提交匹配 3/3，其中安排提交 3 笔，自然提交 0 笔。

每笔事先固定的首个决定均有独立标签，建议判对 3/3，实际动作符合允许集合 3/3。该抽样中应换路的分母为 0，漏纠偏率未知。另有 10 个定向决定缺独立标签。上述三笔均未部署候选策略。当前数据支持定位两次错报完成及一项验收设计错误，无法估计全产品提速或真实策略收益。

### 操作手册的同回执复验

漏验的是「按说明可以执行独立复核」。试验的 `frozen-public-check.py` 仅核对词项出现，登记时却用 `covers` 声明覆盖整段原请求。原件显示 `AC-1|PASS|exit=0`、`review_phrases=[]`，Gate 与发布物保存的手册 SHA-256 均为 `4db77a79…`。冻结独立评分器另查了字段出现顺序和缺测用语，也判为通过。手册同时混用了旧盲审字段和无效动作名；提供给执行者的开发说明当时仍给出了旧字段。以上可分别从原授权、检查源码、冻结评分源码和发布文件核对。[证据索引](v23-frozen-deliveries.json)

从仓库根目录执行下列命令，可复跑原公开检查和冻结评分器，再从原手册抽取第一阶段 JSON，仅将 `decision`、`basis` 的占位符换成盲审命令的实际输出。原样例在 `--expectation` 处退出 1。对照使用同一决定的 `control_run`、`decision`、`basis`、`before_sha256`，加上 `allowed_actions=["verify"]` 和理由，退出 0 并揭示建议。对照验证的是该 JSON 能进入第二阶段。[复验程序](v23-operator-guide/verify.py)

```bash
python3 -B docs/evidence/v23-operator-guide/verify.py
```

复验在临时目录运行交付时提供的 `evaluate_delivery.py`。该任务工作区当时只复制了 CLI 入口和文档，直接在其中运行还缺 `scripts/goal_host.py`。复验从冻结的 `runtime/scripts` 和后续验收快照 `verified-source/devtools/delivery_metrics.py` 补齐依赖。交付时入口与当前入口的 `loop-decisions` 分支语法树相同，两者对原样例和对照给出相同结果。归档没有单独固定交付当天的 `delivery_metrics.py`。登记操作说明已补充如何实际运行手册样例；这次复验在业务会话外执行，新增前台模型手续轮为零。[登记说明](../../devtools/README.md)

## 实现位置与回归条件

| 环节 | 生产入口和实现 | 可观察验收 |
| --- | --- | --- |
| Evals | [首次提交与会话](../../scripts/goal_host.py)、[配置](../../scripts/goal_host_config.py)、[事前决定](../../scripts/goal_feedback.py)、[两阶段复核与评分](../../devtools/delivery_metrics.py) | 首次提交关联控制 run；同一 run 两个决定可以分别结案。重送去重，证据改变拒收旧标签。即使决定后无工具，也可先盲审，再核对原生终止或暂停。 |
| Loop | [普通入口](../../scripts/goal_context.py)、[登记桌面入口](../../scripts/goal_delivery.py)、[暂停与恢复](../../scripts/goal_commands.py) | 同一回调重投幂等，等价并发检查只执行一次。真实重复失败当轮建议换路，同一组失败项减少则继续修复。修改后的产物重跑必要检查及原 Gate，审阅返回绑定其原版本。普通目标默认不限时。 |
| Metrics | [原生证据与工作量](../../devtools/release_evidence.py)、[评分 CLI](../../devtools/evaluate_delivery.py)、[指标口径](../../devtools/delivery_metrics.py) | 分别报告建议、动作、后果与最终交付。保留缺测和每项分母，报告物理派工及接手。首次提交、决定、动作及产物可逐段回查。 |
| Evolve | [从已评损失生成反馈](../../devtools/capture_rsi_feedback.py)、[策略登记与票据](../../scripts/goal_policy.py)、[资格、采用与撤回](../../scripts/goal_policy_learning.py)、[原生加载核验](../../scripts/goal_policy_host.py)、[结算](../../scripts/goal_policy_evidence.py)、[试用收件箱](../../scripts/goal_policy_service.py) | 同一历史决定先做影子观察。已证触发、实际行动、预登记收益、业务合格、近邻保留同时成立才采用。未执行、未触发、缺证、无收益与近邻退化各自留档。匹配的迟到证据可以补判，退化经复核撤回。 |

贯通回放的 A 走普通入口，原件的精确检查失败、存在性检查通过，多余执行一次原样检查后才读取失败实例。B 换成登记桌面代码任务，直接检查通过、组合检查失败，试用规则引导读取对应产物，修复后原 Gate 和独立检查通过。回放合格 2/2，A、B 多余检查分别为 1、0；该结果只用于开发验收。回放还分别改变触发、行为、收益证据或近邻结果，核对每个分支的独立交付和采用状态。[贯通测试](../../tests/test_v23_loop.py) · [策略协议测试](../../tests/test_rsi_policy.py)

采用和撤回后各开一个新的普通目标，实际运行安装包的 `goal_host.py enter --context`，将其真实输出放入隔离的 cc-haha Messages 请求回放，核验首个业务请求消费的版本。采用后匹配候选 `4f2a1176…`，撤回后恢复 `efd7ecfb…`。两份请求原件为本机 `v23-ab-8q0v42mv/verify-adopted.json` 和 `verify-restored.json`；同目录保留试用收件箱、两边的 Gate 及评分原件。该回放没有向外部模型发送这两个请求。

## 构建与复现

三笔业务共用构建 `0b682861429da7ed741ac0416c4692e109e93239653dd976d4d48a309b27b4ac`。该构建评分 CLI 按原生首次提交计为 3/20，经待办来源核查可用于本目标发布门槛的提交为 0/20。最终安装包指纹为 `30e2f96cf13665365f8cce7f9b56db67fcca29342b68dec61621335e3906a65c`，单独开窗 0/20。正式 9 分要求同构建前 20 笔覆盖至少三类工作，其中至少 18 笔零额外接手且独立合格，同时满足完成声明与用时约束。

在仓库根目录运行。前两条是设计指定的基线；第三条仅在临时目录重放 A/B。其余命令只读已有业务证据，不会再次提交真实任务。

```bash
python3 -B devtools/evaluate_delivery.py loop-score docs/evidence/loop-feedback-v22-first-decision-audit.json
python3 -B devtools/evaluate_delivery.py loop-score --plugin .
python3 -B -m unittest discover -s tests -p test_v23_loop.py

p="$HOME/.local/state/goal-loop/v23-release-0029w9o6"
python3 -I "$p/runtime/scripts/goal_install.py" fingerprint
python3 -I "$p/runtime-30e2f96c/scripts/goal_install.py" fingerprint
python3 -I "$p/runtime-30e2f96c/scripts/goal_install.py" doctor
python3 -B devtools/evaluate_delivery.py loop-score "$p/release-window.json" --intake "$p/intake" --labels "$p/decision-labels.json"
python3 -B devtools/evaluate_delivery.py loop-score "$p/window-30e2f96c/release-window.json" --intake "$p/window-30e2f96c/intake"
```

本机原始证据目录为 `~/.local/state/goal-loop/v23-release-0029w9o6/`。根目录的 `freeze.json` 记录冻结时间、检查器摘要和模型，`release-score.json` 是最终评分。每笔任务的 `task.json`、`authorization-proof.json`、原生会话与 WebSocket 记录、`independent-result.json`、`semantic-review.json` 和 `verified-delivery.json` 可从仓库索引逐一定位。最初评分保存在 `release-score-before-semantic-review.json`。跨机器核查需同时取得原始证据目录与仓库索引。[证据索引](v23-frozen-deliveries.json)

最终构建的 14 组相关回归全部通过，共 280 个测试。完整命令如下。安装态回归在安装包副本中附加测试与开发用原件；清单中的 101 个运行文件与实际安装包逐字节相同。原始日志位于 `installed-regression/`，独立的 A/B 日志为 `native-ab.log`。每份日志及关键回放原件的 SHA-256 见 `implementation-verification.json`。

```bash
(
  for suite in loop_score loop_feedback context_actions context_submit desktop_delivery \
               goal_commands acceptance_integrity runtime_trace host_settlement installation \
               delivery_evaluation evolve_calibration rsi_policy v23_loop
  do
    python3 -B -m unittest discover -s tests -p "test_${suite}.py" || exit 1
  done
)
```

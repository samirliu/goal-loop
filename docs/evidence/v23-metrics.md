# v23 正式评分的名额与分母验收

2026-12-06。同一批 21 笔提交只更换第 1 笔的来源复核，提交顺序、交付物、独立裁决及采样覆盖均相同。原评分在三个场景都给出 19 笔合格、1 笔失败、1 次虚报，始终取不到第 21 笔。指定基线测试首先因缺少 `unknown_work_origin` 失败。归档保存基线日志、逐场景输入、修前与修后完整 CLI 标准输出，以及历史试验和开发校准的评分输出。[下载评分原件](v23-metrics-replay.zip)

| 第 1 笔来源 | 首 20 位确认业务 / 占位 | 正式合格 / 失败 / 未知 | 正式虚报 | 试验结果 | 第 21 笔 | 回放晋级条件 |
| --- | ---: | --- | ---: | --- | --- | --- |
| 待核 | 19 / 20，暂定 | 19 / 1 / 0 | 1 | 0 笔 | 窗外 | 未达到 |
| 已证试验 | 20 / 20 | 20 / 0 / 0 | 0 | 1 笔失败、1 次虚报 | 正式第 20 位 | 达到 |
| 已证既有授权待办 | 20 / 20 | 19 / 1 / 0 | 1 | 0 笔 | 窗外 | 未达到 |

三种情形的原生提交都是 21 笔。原件身份错配、摘要变化、矛盾、失效或缺失均有回归。单独把第 1 笔交付改为合格，所有名额及来源证据保持相同。另从原生登记日志进入 CLI，核对递补提交的工具返回也进入评分。覆盖缺失或计数对不上时，晋级保持关闭。[来源与活动登记回归](../../tests/test_loop_score.py) · [评分入口](../../devtools/evaluate_delivery.py) · [来源判定和分母](../../devtools/delivery_metrics.py)

## 从原件核对第五节指标

历史 Flash 试验使用冻结构建 `0b682861…`。原生登记、终态和独立交付裁决均为 3/3。原窗口补证前，三笔原位待核。在副本中，将三份复核分别绑定项目、登记编号、原请求和构建。已有来源调查的 SHA-256 为 `89bd4aeb261cbd3c89d38e049024c2d7a4119d4631299159fdb842abdca5a098`，调查所指的生成脚本也经摘要核对，包含三笔原请求。重算后，正式业务 0 笔，试验 0 合格、3 失败、0 未知。试验合格率区间为 [0, 0]，正式合格率缺测。[独立来源调查与逐笔交付索引](v23-frozen-deliveries.json)

| 指标 | 在原件上核出的分子、分母和缺测 |
| --- | --- |
| 完成声明与接手 | 已证虚报 2 笔，另 1 笔的完成声明未知。三笔额外接手依次为 0、1、0，共 1 次，为验收方中断。三笔纯手续轮均为 0。 |
| 常规与定向决定 | 常规样本 3 笔，两阶段齐全 3/3。建议错误 0/3，执行偏离 0/3，误纠偏 0/1。应换路且动作可判为 0，漏纠偏率缺测。定向样本 10 个，已独立判定 0/10。 |
| 派工与延迟 | 可审查的检查 11 次，必要 11，多余 0，必要性未知 0。未观察到独立判定需要换路的片段，延迟样本为 0，中位数缺测。逐调用的身份、原件和必要性在 `work.by_kind`。 |
| 用户耗时 | 三笔首个有效工具返回分别为 17.20、7.15、6.26 秒。原 Gate 用时分别为 125.18 秒、缺测、71.10 秒。计至原生终态分别为 125.18、1100.74、71.10 秒。共 1297.02 秒，因合格数为 0，每笔合格总耗时缺测。每笔保留提交、原生回答、Gate、可用交付或终止的时钟。 |
| 试用与后台成本 | 三笔历史试验均无可连接的策略票，策略范围未知 3/3。缺少原件的等待、审阅绑定和逐笔研究成本均保留缺测。独立开发校准有 4 个可核对的执行票，3 个在试用外，1 个在试用内。这一笔的触发、指定版本实际加载、指定动作、独立交付合格、收益和近邻保留均为 1/1。 |

**手算一次用户耗时。** 操作手册首次提交于 `1796536903.003011`，原生回答于 `1796537023.082`，原 Gate 和交付回执就绪于 `1796537028.185368`。终态墙钟为 `1796537028.185368 − 1796536903.003011 = 125.182357` 秒。独立复核失败，故该笔同时贡献 1 笔失败、1 次虚报和 0 次接手。中断任务另有观察者墙钟 1100.96 秒，表中采用首次登记至原生中断回执的 1100.74 秒。[原始计时与评审依据](v23-frozen-deliveries.json)

开发 A/B 两笔的原始评分见归档内 `ab-after.json`。定向复核建议错 0/2，实际偏离 1/2。另有 4 个定向决定和 2 个常规决定缺独立标签。A 的后继纠偏缺证。B 从 `1796540441.799229` 的重复失败到成功操作 `b-read` 的 `1796540441.902099`，差为 0.10287 秒，延迟为 1 个可测、1 个缺测。共 6 次检查，4 次必要、1 次多余、1 次未知，多余率为 1/5。另有 1 次必要审阅。实时登记回归还覆盖两次重叠等待，区间 [22, 27] 和 [24, 30] 取并集得到 8 秒。删去最后的返回，合计即为未知。[原生证据采集](../../devtools/release_evidence.py) · [试用与缺证分支回归](../../tests/test_v23_loop.py)

开发校准的策略票为 `0c5459447dfe4060bcd6f77b04d8a796`，原生业务请求加载版本 `4f2a1176…`。可在 `policy-after.json` 的逐笔结果找到票、计划及宿主和独立裁决原件摘要。历史业务收益仍待真实业务取证。

## 复现

从仓库根目录解压即可重跑三个来源场景。解压位置会体现在 CLI 的原件绝对路径中。每个场景的旧版输出在同目录的 `*-before.json`，新版输出在 `*-after.json`。

```bash
evidence=$(mktemp -d)
unzip -q docs/evidence/v23-metrics-replay.zip -d "$evidence"
for scenario in pending experiment authorized-backlog
do
  python3 -B devtools/evaluate_delivery.py loop-score "$evidence/$scenario-window.json" > "$evidence/$scenario-rerun.json"
done
python3 -B -m unittest discover -s tests -p test_loop_score.py -k first_twenty_preserve
python3 -B -m unittest discover -s tests -p test_loop_score.py
python3 -B -m unittest discover -s tests -p test_context_submit.py -k release_
python3 -B -m unittest discover -s tests -p test_loop_entry_parity.py
python3 -B -m unittest discover -s tests -p test_delivery_evaluation.py
python3 -B -m unittest discover -s tests -p test_v23_loop.py
```

本机历史原件及复算命令如下。历史终态、原分数及独立裁决保存在原目录，来源补证使用单独的窗口副本。

```bash
evidence="$HOME/.local/state/goal-loop/v23-metrics-EruR8a"
pilot="$HOME/.local/state/goal-loop/v23-release-0029w9o6"
calibration="$pilot/v23-ab-8q0v42mv"
python3 -B devtools/evaluate_delivery.py loop-score "$evidence/pilot-reclassified-window.json" --intake "$pilot/intake" --labels "$pilot/decision-labels.json"
python3 -B devtools/evaluate_delivery.py loop-score "$calibration/replay-window.json" --labels "$calibration/judgements.json"
python3 -B devtools/evaluate_delivery.py loop-score "$evidence/policy-replay-window.json" --intake "$calibration/intake" --policy-registry "$calibration/registry"
```

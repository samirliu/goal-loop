# v23 第 6 项 Evolve 隔离验收

2026-12-06。普通入口 A 和登记桌面入口 B 均通过原 Gate 和独立产物检查。A 多发 1 次检查，B 多发 0 次。隔离策略账本各记录 1 次采用、冻结和撤回。两个后继业务格式请求分别核对到了候选版本和恢复后的父版本。[完整证据包](v23-step6-evolve.zip) · [贯通测试](../../tests/test_v23_loop.py)

## 从损失到试用

| 环节 | 本次可复查的事实 | 包内原件 |
| --- | --- | --- |
| A 暴露损失 | 对同一文件，精确内容检查失败，非空检查通过。独立标签要求换路，Loop 建议也是换路，下一次实际调用 `a-extra` 又执行了原检查。随后读取失败样本，修复后的原 Gate 和独立字节比较均通过。相同回调重复投递后，评分仍只有一次多余派工。 | `A/evidence/verification-feedback.json`、`judgements.json`、`score-A.json`、`gate-A.json` |
| 原票进入收件箱 | 决定 `ffec9c680d314bb8bd9f3d0c8f67d5b2`、事前摘要 `1bf175ca…` 和实际调用绑定到原执行票 `859bce53…`。重新启动收件箱并重送相同反馈，数据库内该来源仍只有一条。 | `feedback-inbox/loss.json`、`parent-use.json`、`registry/projects/` |
| 影子、资格与范围 | 父策略执行了 A。影子比较保留其“换路”建议，候选把动作具体化为先读取失败样本。两者输出相同时，资格登记被拒。候选在八组校准数据中取得两胜、零退化，取得试用资格时其执行票数仍为 0。未登记项目请求没有获得试用票。 | `qualification.json` 给出同一条反馈、事前决定、四个预登记条件、两臂资格原件及适用范围 |
| B 执行 | 另一入口的代码文件先通过直接检查，组合检查在同一版本失败。试用请求携带候选规则，随后 `b-read` 成功读取对应的 `cli.py`。修复后必要复验 `b-fixed` 通过；原先通过的直接检查仍通过，最终文件逐字节符合独立预期。A、B 的多余检查数按各自提交分别复算为 1、0。 | `B/evidence/host/desktop-delivery.json`、`gate-B.json`、`score-AB.json`、`trial-ticket.json` |
| 试用结算 | 触发、指定版本加载、动作执行、预定收益、近邻保留及独立交付全部齐备，收件箱记录一次采用。四张校准执行票中，只有 B 的一张处于试用范围。 | `trial-inbox/host.json`、`trial-inbox/judge.json`、`policy-usage.json`、`adoption-receipt.json` |

## 单事实分支

各分支从同一份试用前账本分开执行，保留同一业务票、产物、Gate、交付合格裁决和宿主请求。各判断的原文、参照分支和切换后的策略指针均保存在 `contrasts.json`。

| 相对于参照分支改变的一项 | 收件箱裁决 | 策略状态 |
| --- | --- | --- |
| 全部成立 → 指定动作未执行 | `not-executed` | 维持父版本 |
| 上一行 → 触发条件也未出现 | `not-triggered` | 维持父版本 |
| 全部成立 → 未触发，但仍执行干预 | `control-regression` | 维持父版本 |
| 全部成立 → 预登记收益未达到 | `no-gain` | 维持父版本 |
| 全部成立 → 暂缺收益原件 | `pending` | 补齐同一票、同一产物的效果证明后采用一次。新进程重读补证，版本与 epoch 保持相同 |
| 全部成立 → 原先通过的近邻发生退化 | `control-regression` | 维持父版本 |

## 撤回和后继请求

撤回的原始回放由测试直接填写两侧的通过值。本次改用 B 的原检查程序，在两臂上分别从同一份已通过的文件开始。脚本在候选臂注入丢失末尾换行的故障。采用后的下一笔校准请求确实载入候选，其独立检查退出 1，失败反馈绑定到该票实际检查的文件摘要。保留这份反例后，策略冻结。另行登记的监测对使用同一输入和同一检查器，父臂退出 0，候选臂退出 1，随后收件箱撤回候选。[检查程序、监测原件与撤回票](v23-step6-evolve.zip)

| 状态 | H 的 epoch | 策略指针 | 后继请求或账本原件 |
| --- | ---: | --- | --- |
| 采用 | 1 | 候选 `9ac4ee46…` | `verify-adopted.json`。首个业务请求的工具返回含候选 `_rsi` 帧，与票 `6df36272…` 匹配 |
| 冻结 | 2 | 候选已冻结 | `regression-inbox/feedback.json` 和 `monitor.json` 可查失败字节、检查器摘要和三次实测退出码 |
| 撤回 | 3 | 父版本 `efd7ecfb…` | `trial-inbox/withdraw.json`、`withdrawal-receipt.json`、`verify-restored.json`。恢复后的首张业务票 `ec4d158a…` 绑定空清单父版本，首个业务请求的工具返回不再携带候选帧 |

在新 Python 进程中再次投递旧宿主票、旧效果补证和撤回票，收件箱返回原裁决。重新读取数据库，采用和撤回仍各一条，epoch 仍为 3。两次“首个请求”也按账本时间和非评估执行票的创建顺序对过账。原事件身份和每次指针读数在 `transitions.json`。

## 复验范围与命令

两个入口、公共检查、原 Gate、评分 CLI、策略登记和收件箱均运行实际代码。回放脚本驱动工具动作、文件修改、候选提案回复、八组资格样本和 Messages 请求，校准配置使用测试裁决。两项交付的文件内容独立比较，监测退出码由真实子进程产生。候选臂的退化为故障注入。本轮没有向线上主模型发请求，真实策略使用次数、提速和收益均待业务原件验证。

在仓库根目录执行一条命令即可重走 A/B、各单事实分支、补证及撤回，并将新原件保存在单独目录。每次回放分配新的票据 ID。

```bash
evidence=$(mktemp -d) && GOAL_LOOP_REPLAY_EVIDENCE="$evidence" python3 -B -m unittest discover -s tests -p test_v23_loop.py -v
```

随包的 `replay-window.json` 与 `judgements.json` 可直接交给 `loop-score`，`sha256.json` 可用仓库的证据包校验工具核对。

```bash
python3 devtools/verify_evidence_bundle.py docs/evidence/v23-step6-evolve.zip
archive=$(mktemp -d)
unzip -q docs/evidence/v23-step6-evolve.zip -d "$archive"
python3 -B devtools/evaluate_delivery.py loop-score "$archive/replay-window.json" --labels "$archive/judgements.json"
```

运行包指纹为 `046da134d0ad4b120a30793c74e6d02b7d84204ebd39f9452a0ceeaa37582e31`。贯通回放 1 项、策略协议回归 40 项、评分回归 26 项均通过。包内 `build.json` 固定了本次实际测试和评估源码的摘要。

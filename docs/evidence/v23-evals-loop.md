# v23 分项 2 和 3 验收

2026-12-06。两个入口各完成一次隔离回放，发现并修复了一个共用的派工问题。暂停前已经领到工作票或审阅票时，迟到的启动请求在 `PreToolUse` 得到空响应，宿主可继续派工。修复后，同样的请求得到 `deny`，两张票的 `call_id` 均为空。普通会话随后仍可处理与原票无关的委托。工作票与审阅票在活跃状态均可按原流程启动。[派工入口](../../scripts/goal_host.py) · [普通入口反例](../../tests/test_host.py) · [桌面入口反例](../../tests/test_desktop_delivery.py)

本机证据根目录为 `~/.local/state/goal-loop/v23-evals-loop-RZelIN/`。修前输出在 `pause-before.log`。下文原件均相对于其 `final/` 子目录。工作树上 43 项相关回归通过，另在新打出的 101 文件插件包上重跑两个暂停反例和两个入口回放，4/4 通过。分组日志为 `evals.log`、`ordinary.log`、`desktop.log`、`host.log` 和 `installed-verified.log`。插件包位于隔离目录，指纹为 `046da134d0ad4b120a30793c74e6d02b7d84204ebd39f9452a0ceeaa37582e31`。

## 逐决定复核

历史基线中，同一提交有两个应换路的决定。建议正确 2/2，实际换路 1/2。唯一可测的纠偏延迟为 14.73 秒，另一笔缺测。修改前当前构建 `30e2f96c…` 的正式窗口为 0/20。新构建另开窗口，同为 0/20。[历史评分输入](loop-feedback-v22-first-decision-audit.json)

本次两个开发提交均通过原生提交 hook 取得 `submission`，并从首次提交的绑定记录取得 `control_run`。对每笔的重复失败、首次取得进展各审一个决定。预期由回放预先规定的用例集合和产物身份判定，先在无后继操作时导出盲包并保存允许动作与理由，再执行后继工具、揭示建议、核对动作与测量结果。评分通过正常 `loop-score --intake --labels` 读取两条决定。各笔的两份标签重送其中一份，完整评分与原输出相等。每笔共有五次可审决定，本次各审其中两次定向决定，另三次保留缺测。[双入口及评分回归](../../tests/test_loop_entry_parity.py)

| 入口及原件目录 | 首次提交 → 控制 run | 重复失败的决定 → 事前摘要 | 取得进展的决定 → 事前摘要 |
| --- | --- | --- | --- |
| 普通 · `test_ordinary-bkl7z7w2/` | `66651ce4…` → `2b6de775…` | `42a83766910e45538acffe50aae08e14` → `988aa60d…` | `b9c375ede30b46f5be37076b20168d42` → `663a46a1…` |
| 登记桌面 · `test_registered_desktop-ym4vjamc/` | `2dde1080…` → `b6911696…` | `16da7c99…` → `8c7cc558…` | `d08209bf…` → `24788f21…` |

每个目录的 `intake/submission-*.json` 和 `binding-*.json` 保留完整首次提交和控制身份。普通原件为 `verification-feedback.json`，桌面原件为 `desktop-delivery.json`。对应的 `repeat-*`、`progress-*` 各保留盲包、冻结预期、揭示和实际动作裁决。完整决定 ID 与摘要见 `labels.json`。档案搬移后两份标签均有效，普通目标经过真实 `clear` 后也能从历史账本取回，两次定向复核仍生效，见 `archived-score.json`。

补充回归覆盖初始化失败仍保留首次登记、有原生事件 ID 的同文新发另计，以及无后续工具时可判预期、实际动作留空。单独更换事前失败项，同一决定 ID 的旧预期和旧标签分别在复核 CLI 和评分 CLI 被拒。原生活动结束但仍有修复动作时记为 `handoff`，主动暂停记为 `wait`。旧记录保留旧口径，中断的归档经原控制器恢复。另一次无 `turn_id` 的回放以原生记录位置区分同文新提交，重连两次读取同一控制 run，见 `same-text/observed.json`。[提交及终态](../../tests/test_context_submit.py) · [旧标签及缺测](../../tests/test_loop_score.py) · [归档恢复](../../tests/test_goal_commands.py)

## 两个入口的动作与调用数

配对回放在普通目标读取 Gate 批次回执，在另一任务名的登记桌面目标读取直接检查回执。两者均未提供任务族。固定用例共十项，最初八项失败，另两项从头到尾保持通过。五次检查的物理调用由检查进程自己追加到各自的 `checker-calls.txt`。

| 条件 | 实际观测 |
| --- | --- |
| 首次回执额外重投十次 | 每个入口均为 1 次物理检查、1 个决定。另起一个调用后才出现第二个失败决定。 |
| 相同产物从 8 项失败到仍为 8 项 | 两个入口当轮都建议换路。原生 `Read/inspect` 成功，随后 `Edit/repair-4` 修改产物。下一次实测剩 4 项。 |
| 失败集从 8 缩至 4、2、1 | 各三次均建议继续修复。4 项失败后的实际动作是成功的 `Edit/repair-2`，后继测量剩 2 项。最终的 1 项仍记失败。 |
| 两个等价检查并发到达 | 普通和桌面各实际启动 1 次检查。后到请求退出 75，指向在途检查。原件见 `concurrent-ordinary/` 和 `concurrent-desktop/`。 |
| 慢检查与必要复审 | 桌面 2 秒检查返回可修复失败，当前会话续修，修改后回到原检查。另一个包含独立审阅要求的目标保留 FAIL，改动后重新审阅、原 Gate 通过、原生终态完成。见 `slow-desktop/`、`desktop.log`。普通入口的复审绑定和原 Gate 见 `ordinary.log`。 |
| 外部回执暂缺 | 外部检查按原票 `ticket-47` 查状态。本地 AC-1 仍失败时先修，本地通过后等待 AC-2。同版本在有效窗口内继续取证的额外查询为 0。见 `pending-external/`。 |
| 暂停或简单交付 | 两种旧票的实际 hook 响应、取消后的原票分别在 `paused-ordinary/`、`paused-desktop/`。单一验收项的桌面目标一次 Stop 决定进入结算，重复通知沿用原结算，新增前台手续轮为 0，原 Gate 通过。见 `simple/desktop-delivery.json` 和 `simple/transcript.jsonl`。普通入口默认无总时限，重进沿用原时限策略。 |

## 复现

在仓库根目录运行。设置 `GOAL_LOOP_REPLAY_EVIDENCE` 可保留这次生成的原件和评分，每个入口写入独立的新目录。

```bash
python3 -B devtools/evaluate_delivery.py loop-score docs/evidence/loop-feedback-v22-first-decision-audit.json
python3 -B devtools/evaluate_delivery.py loop-score --plugin .
out=$(mktemp -d)
GOAL_LOOP_REPLAY_EVIDENCE="$out" python3 -B -m unittest discover -s tests -p test_loop_entry_parity.py -v
PYTHONPATH=tests python3 -B -m unittest -v \
  test_host.Host.test_pause_refuses_dispatch_of_a_prepared_ticket \
  test_desktop_delivery.DesktopDelivery.test_pause_refuses_dispatch_of_a_prepared_review \
  test_loop_score.LoopScore.test_blind_review_of_a_decision_without_an_action_and_changed_evidence
```

复核已有普通入口原件的第二次失败可运行以下命令。桌面原件沿用相同命令，将目录换成表中桌面目录，文件名换成 `desktop-delivery.json`。临时项目清理后用保存的开发窗口复算；运行上述回归会新建首次提交和绑定，并通过实时入口计分。

```bash
d="$HOME/.local/state/goal-loop/v23-evals-loop-RZelIN/final/test_ordinary-bkl7z7w2"
receipt="$d/verification-feedback.json"
id=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["decision"])' "$d/repeat-expect.json")
python3 -B devtools/evaluate_delivery.py loop-decisions "$receipt" --decision "$id"
python3 -B devtools/evaluate_delivery.py loop-decisions "$receipt" --decision "$id" --expectation "$d/repeat-expect.json"
python3 -B devtools/evaluate_delivery.py loop-decisions "$receipt" --decision "$id" --expectation "$d/repeat-expect.json" --observed "$d/repeat-observed.json"
python3 -B devtools/evaluate_delivery.py loop-score "$d/replay-window.json" --labels "$d/resent.json"
```

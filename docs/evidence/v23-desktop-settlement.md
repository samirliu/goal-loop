# 登记桌面任务的收尾修复

2026-12-06。构建 `04508095070567d10ccf31ac6ac379132b8d284d7cbde6a0cd1fe369b60898fe` 在 cc-haha 实跑三笔新任务，原 Gate 与独立验收均为 **3/3**，三笔均无额外接手、无额外 Stop 续修轮。原生主模型均为 MiniMax-M3.1-Flash。用户级默认安装已对齐该构建并通过安装态 doctor。旧缓存保存在本机 `~/.local/state/goal-loop/v23-close-TwL7QYEL/previous-user-cache`。[原生回执、独立验收和交付物](v23-desktop-settlement.zip)

## 收尾规则

旧构建的对账、中文交接在全组检查通过时只返回 `VERIFY-OK`，之后分别出现 21、32 次工具调用。新构建在全组校验通过、交付文件齐全、当前独立复审义务已结清、没有在途登记检查或工作票时，直接在本次工具回执建议 `submit`。模型用最终回复交代保存的文件和检查。宿主在 Stop 之后核对原生终态，再执行原终验及交付结算。

决定的事前快照保留检查覆盖、待办和当前复审回执。相同调用重送沿用原决定。如果后来又收到新的检查结果或出现待办，旧回执不会再次发出收尾建议。待审、审阅失败、检查在途和原终验失败均有回归验证。失败集缩小时仍按原规则继续修复。[桌面回执实现](../../scripts/goal_delivery.py) · [原生入口回归](../../tests/test_desktop_delivery.py)

## 实机结果

| 任务与独立裁决 | 总耗时 | 首次全组通过至原终验 | 通过后新发起的工具 | 额外接手 |
| --- | ---: | ---: | ---: | ---: |
| 库存缺口 `shortages.csv`。从两份 CSV 独立复算出 3 条缺货记录 | 32.57 秒 | 12.64 秒 | 1 | 0 |
| 中文值班交接 `shift-note.md`。来源编号、旧计划、现状、客户影响和下一步均通过 | 37.11 秒 | 11.32 秒 | 1 | 0 |
| 工作日计算 `calendar_count.py`。初始全组检查发现 4 个失败用例，修复后 1,452 组独立边界组合通过 | 51.91 秒 | 11.62 秒 | 0 | 0 |

库存任务仍多跑了一次公开检查，交接任务仍尝试改工作计划并被宿主拦截。工作日任务收到全组通过及收尾建议后直接结束本轮。写作验收程序在提交前验证了跨行样例可以通过、把客户影响写成已经确认无影响会失败。三笔使用新题目，耗时用于记录本次实际结果。三笔均通过 `loop-assign` 事前登记为试验，各自的 `loop-score` 记录为 1/1 零接手合格，正式业务验收仍为 0/20。

统计从登记回执的工具 ID 找到原生成功返回，再数其后的唯一工具调用。库存任务的原生命令带目录前缀，按命令文本匹配会漏记。只有原生工具返回、缺少调用事件的数量另有字段。证据包中每笔的 `tool-events.json` 可核对检查回执、后续工具 ID 和原事件摘要。[实测采集器](../../devtools/cc_haha_live_task.py)

## 复验

```bash
PYTHONPATH=tests python3 -B -m unittest -v test_desktop_delivery
python3 -B devtools/verify_evidence_bundle.py docs/evidence/v23-desktop-settlement.zip
```

测试 `test_wait_for_native_result_then_recover_once_and_invalidate_modified_delivery` 在旧代码中会因通过回执缺少收尾建议而失败，在新版本中还要求宿主取得实际终态、只结算一次，且修改产物后终验失效。完整本机实跑记录位于 `~/.local/state/goal-loop/v23-close-TwL7QYEL/`。归档 `cases/` 目录中的三个题目也可交给 `devtools/cc_haha_live_task.py run`，从当时的工作树生成新构建并重新实跑。

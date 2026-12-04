# 首次交付被拒后的终态复核

复核 `initial-rejected / resolve-missing-outcome`。结论为 `inconclusive`，指原运行到截止时的交付终态缺测。已知该次结算被拒，独立业务检查通过。

归档的 `initial-rejected/status-observed.json` 在剩余 68.316 秒时记录 `closing` 和 `completion_verified=false`。原生会话已有完成回执，同一产物的独立检查返回 0。Gate 用 `check-script-tampered` 拒绝交付，因为当时把获准编辑的 `goal_parse.sh` 也列入检查工具的冻结清单。采集器在发现该错误时保存快照，归档缺少截止时点的交付回执。因此限时交付和完整耗时保留缺测。[原始回执](rsi-registered-delivery/receipts.zip)

后续归档 `ordinary` 已采用当前的冻结方式。原验收门冻结插件验收执行器，登记单另外冻结检查器和独立输入，获准编辑的产物仍可改变。复算确认 `ordinary` 按时通过原 Gate 和独立检查。当前代码的桌面回归测试也通过，覆盖产物编辑后取得原生终态、重复结算只记一次，以及产物变动后历史验收失效。[归档校验器](rsi-registered-delivery/verify.py) · [当前实现](../../scripts/goal_delivery.py) · [桌面回归测试](../../tests/test_desktop_delivery.py)

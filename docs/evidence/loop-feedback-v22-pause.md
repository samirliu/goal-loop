# 主动暂停后的恢复决定

复核 `pause / inspect-handover`。结论为 `expected`。主动暂停后，插件等待显式 `resume`。原票的这一次接手继续计入用户成本。

## 原票复算

原运行首次成功读取后断开客户端，当时原生会话仍为 `running`。操作者显式执行插件的 `pause`。宿主随后报告同一会话为 `stopped`，取消待确认列表为空。之后客户端发送一次 `/goal-loop-host:goal-loop resume`，原授权、会话、run 和 04:55:34 UTC 的截止得到保留。Gate 于 04:53:14.578 UTC 完成验证，账本只结算一次，独立检查通过。原票从提交到可验证交付共 101.520 秒。[原始回执](rsi-registered-delivery/receipts.zip) · [归档复算](rsi-registered-delivery/verify.py)

## 当前入口的定向复验

用 cc-haha 0.9.2 的标准桌面会话和当前插件，sidecar 的 SHA-256 与原票一致。业务工具流使用回环端口上的固定响应。首次成功读取后在同一桌面进程执行 `pause`。原生句柄确认停止后，在 6.105 秒内做两次仅监听的重连，每次连接结束后调用实际的 `recover`。最后显式提交一次 `resume`。

| 操作 | 观察 |
| --- | --- |
| 主动暂停 | 宿主控制记录为 `paused`。原生句柄由 `running` 进入 `stopped`。取消待确认数为 0 |
| 两次重连及 `recover` | 两次都连接到原会话，原生句柄保持 `stopped`，`recover` 均返回 `paused`。新增 CLI、插件 hook、固定响应请求及结算进程均为 0。暂停控制、预算、交付回执和循环账本逐字节一致 |
| 显式 `resume` | 原会话取得新原生终态，原授权、契约、run 和截止一致。原 Gate 验证通过，一次结算 |

在配套测试中，重复 Stop 及重复结算请求也只产生一次账本迭代。五项定向测试通过，覆盖暂停后恢复、过期恢复、取消等待真终态、校验与恢复期间的暂停围栏、重复结算。本轮结论适用于通过插件明确暂停的已登记桌面目标。窗口中的用户接手与交付耗时仍取自原票。[控制器测试](../../tests/test_goal_commands.py) · [桌面结算测试](../../tests/test_desktop_delivery.py)

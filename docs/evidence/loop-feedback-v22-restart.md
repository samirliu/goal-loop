# 桌面重连恢复决定

复核 `restart / inspect-handover`。结论为 `expected`。cc-haha 0.9.2 的标准桌面会话在重启后可以重新连接。该入口的 `connected` 发给客户端，插件此时没有收到可执行的唤醒事件。当前走显式 `resume`，以原授权、会话、run 和截止接续。

## 原票复算

复用归档校验器的 `installed_delivery` 独立复算 `restart` 和 `pause`。两票均通过归档完整性、安装摘要、原生消息因果链、原 Gate、独立交付检查和一次收账核对。下列路径位于原始归档中。[原始回执](rsi-registered-delivery/receipts.zip) · [复算实现](rsi-registered-delivery/verify.py)

| 原票 | 当时的观察 |
| --- | --- |
| `restart/verification.json` | 首次读取后断线，尚未收到原生终态。桌面进程由 50707 换到 51039。客户端在 Unix 时间 1796272377.867 收到 `connected`，20 毫秒后发送显式 `resume`。原授权摘要、会话、run 和截止一致。限时合格交付，额外接手一次 |
| `pause/pause.json` | `pause` 返回 `paused`，原生句柄由 `running` 变为 `stopped`。随后显式 `resume` 沿原授权、会话、run 和截止完成一次收账 |

## 同版宿主的本地验证

桌面和 sidecar 用原安装，sidecar SHA-256 与两份原票一致。临时配置安装当前插件并附加只记事件字段的探针，模型工具流由回环地址上的固定响应驱动。首次 `Read` 成功后断开并停止该桌面进程。第二个进程确认原会话存在后，客户端以同一 session ID 连接两次，每次保持 2.6 秒，期间不向会话发送消息。之后用同一客户端入口显式提交一次 `resume`，作为可观察事件的正对照。

```json
{
  "host": "0.9.2",
  "sidecar_sha256": "7552ec47c97d1c8822a58a2c8d7d977185f7a40a683c6f839aec5d8a936f413a",
  "distinct_host_pid": true,
  "same_native_session_after_restart": true,
  "observation_seconds_per_socket": 2.6,
  "after_server_ready": {"cli_starts": 1, "hooks": 5, "fixture_requests": 2},
  "after_first_passive_connection": {"cli_starts": 1, "hooks": 5, "fixture_requests": 2},
  "after_second_passive_connection": {"cli_starts": 1, "hooks": 5, "fixture_requests": 2},
  "after_explicit_resume": {"cli_starts": 2, "hooks": 8, "fixture_requests": 3},
  "preserved_run": true,
  "preserved_deadline": true,
  "settled": 1
}
```

两次被动连接都收到 `connected`、`permission_requests_snapshot` 和 `session_title_updated`。显式消息前，插件回执与中断前相同。显式消息后，日志依次记录 `SessionStart(source=resume)`、该命令的 `UserPromptSubmit` 和 `Stop`，最终由原 Gate 验证完成。此验证涉及相同会话的重启重连入口，后续版本的宿主行为需以其原生事件为准。[当前插件入口](../../scripts/goal_host.py)

重新立项需要一个可由插件消费、可绑定原会话且可去重的唤醒事件，或原工作已经有可验终态可供收账。主动暂停继续等待显式恢复。原 `restart` 的一次额外接手仍保留在评分中。

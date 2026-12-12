# 宿主预算与生命周期接入

`goal_host.py` 复用 runner 的同一个截止、crew 的生命周期和 runtime spans。
它不创建 agent、后台队列或新的完成判定。当前 Work 的 collaboration
没有可安装的全局 callback，使用下面的显式 bridge；Claude Code / Codex
原生 hooks 则在安装并信任配置后消费 stdin JSON。

## 最早入口

正常入口先用 `python3 -I "${GOAL_SKILL}/scripts/goal_host.py" enter PROJECT [SECONDS]`。
它只从本项目唯一真实 prompt 回执（或唯一活跃会话）取 backend/session，调用原 begin；
有歧义时拒绝并要求传真实身份，绝不猜 session。无 hook 的显式 bridge 仍用下面的 begin。
随后 `bash "${GOAL_SKILL}/scripts/goal_ctl.sh" context --project PROJECT` 输出当前状态和准确命令。
入口加 `--context` 会在同一调用中返回 `host` 与 `context`，省去单独取图。显式 `begin` 也支持；只有原来已授权自动批准时再加 `--auto`，默认保持手动批准标记。普通目标省略秒数，状态中的截止与剩余时间为 null。首次明确限时时传总秒数。已绑定会话重复取图使用原截止，显式缩短已有预算使用不带 `--context` 的 `begin PROJECT BACKEND SESSION SECONDS`。
普通任务的手工入口用 `enter PROJECT --context --brief`。简版保留首次业务动作、契约模板、计划任务行和当前可执行命令，省略内部绑定哈希和重复的收账字段。宿主仍按完整绑定核对 revision。需要查看绑定详情时用完整地图。
只有会话已授权自动批准时才加 `--auto`；默认不添加自动批准标记。授权选项也是版本绑定的一部分。
首次 hook 建立账本后会给出契约与计划模板。保存其中一份后，回执提示补齐另一份。两份齐备后使用返回的盖戳命令。每条 AC 的检查命令写在同一行，多行检查放入文件。业务验收、批准和文件范围沿用原请求。
首次进入使用 `--request-stdin` 从 stdin 传用户原始任务文本；显式 `/goal-loop 目标` hook 已捕获原文时以该原文为准。原任务文本只保存在本地 goal 宿主回执，用于契约覆盖检查；普通对话、后续提示与 worker 正文仍不捕获。续跑保留原文，更换原目标应先走契约修订，不能覆盖回执。
每条 action 带账本/产物/工作计划/接口/策略版本；run 消费时在目录锁内重算，过期拒绝后重新派生。
它只是派生地图，不是新账本或完成权威。完整 status 和原始错误仍可读取。

地图覆盖未初始化、契约/冒烟、实施/派工、未收账、恢复及终验。每个 action 给出参数、证据来源、准确 `command` 和底层 `executes`；必要输入未知时 `command` 为 null。把 `close_input.template` 写到返回的 `.goal/proposals/close-iteration.json`，依据实际 verify 输出和复审补齐 null，然后重新取地图。work-plan 只提供任务/文件域，不能提供检查计数或批准。图任务另用 `execution_input` 补实际 mode 和原生 launch/terminal 回执路径；plan/begin/prepare/attach/reconcile/validate/adopt/finish 仍调用原入口，不启动宿主客户端。

新请求优先使用 `submissions`：契约写好后执行 `submissions.stamp.command`，一次完成原 smoke 与 stamp。初始业务 FAIL 是修复工作的有效起点；只有完整、未变更树或账本且没有 BROKEN 的观测才能继续盖戳，原批准语义不变。

启用递归改进后仍通过同一地图执行 verify、submissions.close 和 receipt。控制器持有排他锁时，改进状态和检查点只读派生复用该锁，不另开读锁，也不降低原来的写入排他性；无需删除改进声明或改用另一套收尾协议。

完成实际工作与复审后取新地图，将 `submissions.close.template` 填为真实 JSON，并直接作为其 `command` 的 stdin。程序在原排他锁内先核对地图版本，再推导固定 operation_id、单任务文件域、符合条件的检查数与 claim 终验，校验字段并原子保存标准 proposal，随后同 PID 交给原 controller。模型无需先写 proposal 再取一次新地图。业务判断、复审、特殊契约观测仍由调用者提供；缺失不会从 PASS 猜出 clear。

旧地图的 contract/artifact/plan/evidence/input/crew/policy/budget/implementation 绑定全部保留，scripts/ 中全部 Python、Bash、awk 文件的版本也参与绑定。输入只允许覆盖实际判断字段，不能替换程序派生的 operation_id、checks_source 或 receipt。提交被打断后，仍用原 pending/recover；提交前恢复沿用保存的 proposal，提交后重放沿用原 journal argv，当前终验仍由原 audit/Gate 执行。

输入文件只是调用参数，不是新账本。动作绑定它们的字节、相关回执、产物、策略及工具版本；消费前在原锁下重核，过期或变化后拒绝。context 直接持有读锁，所以 pending 期间也能只读展示 recover。新的原事务 journal 与提交回执保留精确 argv；恢复后 `retry-close` 沿用原请求，只返回历史结果。地图读取有界；到期只提供结算路径，调用各原入口既有的有限验收窗口，不额外改写整次收账预算，更短继承截止仍优先。

`python3 -I "${GOAL_SKILL}/scripts/goal_context.py" receipt PROJECT` 在同一截止执行原 audit/Gate，
返回原输出、策略消费版本、单元复用来源与未解决项。只有两者实际通过才有 completion_verified=true。
到期后只使用原有限结算，不能借状态查看开新预算。

普通 Claude 会话使用宿主返回的 `deliver` 命令成功交付后，收尾状态限于同一原生会话和本轮。失败或中断的提交可以按当前地图继续。审阅、交付及只读收尾的使用方式见[普通入口的审阅与交付](commands.md#普通入口的审阅与交付)。

原生 PreToolUse 对控制器保留 Read/Grep/Glob、询问和精确的 context/status、收账、恢复、取消与 end 命令；新工作与 worker 仍受原截止限制。shell 必须复制地图的规范命令，不能附加其他命令、重定向或 wrapper。close 的 stdin 可用单个有引号的 JSON heredoc；程序仍核对原 revision、实际证据及有限结算窗口。

停止目标用地图 `actions.end.command`，或 `python3 -I "${GOAL_SKILL}/scripts/goal_host.py" end PROJECT --session SESSION --backend BACKEND`。它保留全部回执及原预算，向所属未终态 worker 请求取消，释放控制器以继续普通对话；不能代替宿主 interrupt/真实终态，也不授予 GO。重复 end 幂等；已 end 的会话不能用 begin 续期。普通 Stop 记录回合，SessionEnd 释放会话。已登记的桌面目标还会在 Stop 核对检查，等待原生结束回执后结算。[登记与恢复](commands.md#登记可自动验收的桌面目标)

地图 `instruments` 在盖戳后提前检查原冻结校验脚本：发现变化则列出路径并停止建议新派工。还原原字节或走已授权的契约修订，不能改冻结记录。这个检查不代替最终 Gate。

显式 `/goal-loop …目标` 或插件 `/goal-loop-host:goal-loop …目标` 的 UserPromptSubmit hook 记录 prompt 起点；普通
对话与管理命令不创建目标。无参数查看 status；七个管理子命令、help 及兼容别名先分流到
`goal_commands.py`，hook 返回绑定实际 backend/session 的准确命令，见[管理命令](commands.md)。之后在开始执行时调用：

下文 `${GOAL_SKILL}` 代表已安装 skill 的绝对目录；PROJECT 使用实际项目路径。

```sh
python3 -I "${GOAL_SKILL}/scripts/goal_host.py" begin PROJECT BACKEND SESSION
```

无 prompt hook 的首次手动入口（例如通过 Skill 工具加载后执行）可写为：

```sh
python3 -I "${GOAL_SKILL}/scripts/goal_host.py" begin PROJECT BACKEND SESSION --request-stdin --context <<'GOAL_REQUEST'
<用户原始任务文本>
GOAL_REQUEST
```

地图的 `quality` 给出已捕获原请求、视觉质量 AC、机位范围与复审记录模板。只有实际执行了冷席判读后才填写 findings/summary 并绑定质量判词；普通确定性任务保持原四项提交判断。
请求输入须 UTF-8 并关闭 stdin；读取最多占用 10 秒且受本次/继承截止约束，输入上限 2 MiB。手动入口在读 stdin 前记录工具起点，读取时间也计入原预算；管道一直不关闭时拒绝进入，不重新起表。

没有 prompt hook 的宿主记录 `host-tool-entry`，不能回填更早的思考时间。
重复 begin、resume、较大的新预算都不能延长原截止。它可以先于契约初始化；
后续 stamp 只能进一步收紧预算。会话标识来自真实宿主；不要伪造厂商来源。

## 真实 worker

先冻结 crew graph 的接口、文件域、依赖、命名检查及输入，再 `goal_crew.py begin`。
派发前 `goal_host.py prepare PROJECT WAVE TASK`，将返回的 `worker_prefix`
原样放入 worker 简报。它含随机 nonce、所属文件域、同一截止以及首个工具命令。

- 真正调用宿主 spawn。把实际 JSON 回执存为文件，调用 `attach PROJECT TICKET RECEIPT`；
  启动确认只建立身份关系，不表示工作完成。
- worker 首个工具运行 `worker_prefix` 的 `First tool command`。Claude 新 ticket
  使用 `launcher_command`：prepare 原子写入含完整 owned READY 参数的脚本，
  hook 在绑定 agent 前验证其 SHA；模型只复制短脚本入口。缺失、篡改和
  符号链接替换均拒绝，不重新生成或延长预算。原 `owned_ready_command`
  及 Work/Codex 简报保持兼容。新 ticket 固定 prepare 时的解释器和脚本路径，
  marketplace 目录加载的 hook 也能识别安装缓存生成的原命令。
  它是 first-tool-ready，
  不是首 token，也不是 first-valid。禁止 worker 直接编辑 `.goal/`；仅由
  这个固定适配命令记录观测。后续 shell 沿用 `tool_prefix`，整个所属进程组
  同时受 ticket 的取消文件和当前 runner 的最早截止约束。
- worker 的聚焦自检优先使用返回的 `check_command`：它直接运行冻结图中的
  命名检查，在项目 cwd 执行，记录 measurement，不授予 first-valid 或采用。
  这样不必为自检生成内联 shell 或 heredoc。父控制器仍在宿主终态后重跑
  validate/adopt 和最终集成验收。
- 用真实 list/turn/item 回执 `reconcile PROJECT RECEIPT`。支持 Work 的结构化
  `agent_name/agent_status` 与 app-server 的 `agentsStates/turn.status`。
  报告正文不参与判定；失败和取消也形成保留的尝试。
- 完成后 `validate PROJECT TICKET`，通过再 `adopt PROJECT TICKET`。
  独立检查及文件摘要决定 first-valid/采用；Start/Stop 事件不能代替成功结果。
- validate 的 exit=0 仅表示图中命名检查通过；报告格式正确不能清除报告中的缺陷或替代质量 AC。每波如实 close 后才准备下一波；未完成用 exit_signal=no。已完成 ticket 不再接受工作，证据变化后的冷审使用新 ticket 和全新审查者，保留旧证据。
- 协调、join、恢复仍用 crew 的 `stage`。`finish` 重跑集成检查；最后照常
  `close-iteration` / audit / gate。telemetry 不授予 GO。

原生 worker 的首次工具 hook 可凭**完整匹配的 ready ticket 命令**补关联
agent_id，避免把并发 Start 按到达顺序猜给任务。没有可靠关系的事件保留
unknown。上下文、原始推理和 prompt 不写入 runtime 元数据；只记内容摘要。
缺失 tokens/费用保持 null。

已注册 Claude worker 的 `Write/Edit` 按实际解析后的 `file_path` 核对冻结
文件域，拒绝 `.goal`、其他任务路径和 symlink 逃逸；合法请求保留宿主正常
权限，拒绝后仍可修正重试。该检查覆盖这两个结构化工具；任意 shell 写入
不属于此路径检查，也不能把它当作 OS 文件隔离。

## 取消

原生 hook 在放行派发前登记调用编号。`end`、`pause`、`clear` 会在同一把锁下区分未派发的票和可能已运行的任务。
确认未派发时只在本地注销票，记录 `review-never-dispatched` 或 `worker-never-dispatched`，释放 crew 名额。旧票不能再启动，历史取消文件仍保留。
只要已登记调用、收到启动或 READY 回执，或使用了可能先启动后回执的外部入口，就必须等待真实宿主终态。单凭 `prepared` 或缺少 agent_id 无法判断是否已派发。

`cancel PROJECT TICKET` 同样先核对派发状态。对可能已启动的任务，先写入该尝试的取消标记，再由控制器调用真实宿主的
interrupt。必须再读取 interrupted/cancelled 终态；取消请求的确认不能
充当 worker 已停止。工具 wrapper 在宿主进程仍存活时也清理所属子孙组。
它不终止共享 daemon、不按进程名杀人；主动脱离所属进程组或监督器自身
被 SIGKILL 不在当前保证内。

宿主没有自动取消 API 回调时，控制器必须继续观测截止并调用 interrupt；
本地 wrapper 只能停止工具计算，不能证明模型服务端也已停止推理。

配置了路由策略的波次在 prepare、原生派工 hook、READY 和 owned command 再核对当前指针。
撤回或切换待恢复时拒绝继续旧派工；取消/终态回收仍可进行。已经执行过的服务端推理不追认撤销。

真实 Work 试跑发现权限等待可能耗尽整场预算。已知需要提权的环境，应
在派发前完成 ticket 精确前缀的实际权限预检；不要把等待审批当作 READY。
新增的复杂 shell/重定向仍可能触发新的审核，已批准前缀不会解除已经挂起
的请求。只需命名自检时用 check_command，并分别确认其精确调用权限。
未获得真实授权时保留 pending/unknown，不通过更宽的许可或伪造启动时间绕过。

## 原生配置

Claude Code 可按次加载 adapter，不修改全局配置：

```sh
claude --plugin-dir /ABS/goal-loop
claude plugin validate /ABS/goal-loop
```

插件从固定 `skills/goal-loop` 入口加载由根 SKILL.md 生成的完整正文；
`${CLAUDE_PLUGIN_ROOT}` 是脚本、参考和资源的实施目录，缓存目录名不参与 skill 名称。
插件同时加载 hooks、5 个带命名空间的 agents，以及可选 companion 的调用入口。
按次加载后使用 `/goal-loop-host:goal-loop …目标`，可明确选择当前仓库版本，
避免同名旧全局 skill 的装载顺序影响。普通 `/goal-loop` 仍使用 README 的安装入口。
保留旧的全局 agent 安装时，不要把同一波当成两套 worker。此适配器和旧
`goal_hook.sh` 的完成阻挡作用不同；最终 GO 仍由原 gate 决定。

持久安装可先 `claude plugin marketplace add /ABS/goal-loop`，再
`claude plugin install goal-loop-host@goal-loop`。隔离构建及 skill 安装见 README。
仅安装 skill 不会注册原生 hooks；使用显式 bridge，或选择完整插件启用自动事件。
安装后应通过宿主的 `agents` 命令核对角色；本机 cc-haha 源码版需要
`CLAUDE_CODE_USE_NATIVE_FILE_SEARCH=1` 才能发现全局角色，完整插件不需要此变通。
本地 marketplace 的源目录需要保留，不能把版本缓存存在等同于宿主脱离源目录可用。

本地 Codex 的普通目标使用单独安装的 `goal-loop@goal-loop-local`。命名空间入口为 `$goal-loop:goal-loop`，常用简写为 `$goal-loop`。执行脚本和宿主事件来自同一份固定构建。安装完成后，在业务项目输入 `$goal-loop help` 即可验证命令回执。[Codex 安装与用法](../README.zh-CN.md#在本地-codex-中使用)

需要手工接入旧版显式 bridge 的项目，可以单独使用下面的配置生成器。它只向 stdout 输出。每个项目选择一种注册方式，重复注册会让同一原生事件被处理两次。

```sh
python3 -I "${GOAL_SKILL}/scripts/goal_host_config.py" codex > /tmp/goal-loop-hooks.json
```

将其合并进项目 `.codex/hooks.json`，按正常 `/hooks` 流程 review/trust。
更新后重新 review；不能以 trust bypass 代替安装验证。项目配置不等于
已拦截当前 Work 的 collaboration。两个宿主支持的事件不同，勿混用文件。

Claude 的 shell 重写只返回 updatedInput，保留原权限流程。Codex 的重写
要求显式 allow；本适配器改为拒绝未包装的 worker shell 并返回可重试的
规范 wrapper 命令，让宿主照常检查权限。worker 从简报起使用 prefix 可
避免这次重试。其余未受 hook 覆盖的工具必须明确列为未知覆盖。

接口依据：[Claude hooks](https://code.claude.com/docs/en/hooks)、
[Codex hooks](https://learn.chatgpt.com/docs/hooks)、
[Codex app-server](https://learn.chatgpt.com/docs/app-server)。原生 hook 失败
可能放行工具；它不是针对恶意同用户代码的 OS 权限隔离。

## 目标执行观察

登记目标在当前产物的整组检查通过、没有未决工作且仍需审阅时，立即返回既有的 `prepare-review … --auto` 命令。主线程直接用返回的角色与票头派发前台审阅员，审阅员自己领取任务。旧版本文件、暂停状态或旧控制器不能使用这张票。Stop 仍承担兜底与最终结算。普通目标只会为已识别的本项目操作去掉重复的同目录切换，权限仍由宿主判断。建约前，模型首次探查无关的插件内部目录或命令帮助时，控制器会提示当前项目的契约模板。确需诊断时可重试原命令。路径疑似抄错时仅提示存在的项目路径，不代为读写。普通目标同一版本仍有未通过的确定性检查时，暂缓仅负责最终覆盖的审阅，独立判断项仍可审阅。

同一固定检查集能确认一条有唯一编号的行已修复，并且同一文件还至少有四条同构待修复行时，可建议在下一次获准的交付内合并修改。单次原生 Edit 或 Write 的前后版本、相同变换和实际修复集合必须吻合，其他通过项必须保留。首次采用后再次验证复用才计深度一。修改缺证或无益时停止该建议，退化时回到原方法并复验受影响的产物。若已证实的最大批次为 k，且至少还剩 2 × (k + 1) 条同构待修复行，可尝试第二代合并。每批至少 k + 1 条，须再次独立复用才计深度二。以父方法每批 k 条估算相同工作量所需调用差，首代用 k = 1。估算值不代表实测耗时。无增益则关闭子方法，回归后须重新验证原有通过项才能再推荐父方法。不得越过用户指定的分批、顺序和逐项验收。

在源码仓库运行 `python3 -B devtools/evaluate_delivery.py loop-history 项目目录 [更多项目目录]` 只读汇总当前及已归档账本。按启动时的宿主和构建分组，缺失证据单列。Gate 通过与独立业务验收分开。使用 `--intake 目录` 可汇总已登记的原生提交，包括没有成功绑定的提交。正式 `loop-score` 仍只接受单一构建、指定窗口和独立证据。

原生提交登记需主动启用。可给两个宿主指定同一个项目外的 `GOAL_LOOP_RELEASE_INTAKE` 目录，或在各自的 CLAUDE_CONFIG_DIR 和 CODEX_HOME 下放置 `goal-loop-release-intake.json`，内容如 `{"version":1,"intake":"/absolute/path/to/intake"}`。没有该配置时只保留项目内回执。Codex 的原生终态取证要求主线程 rollout、原请求、轮次、提交命令、对应工具结果和最终回答可关联。不能核实时留空。

### 普通目标的合约保护与交接

草稿和计划就绪时，首次尝试单独调用合约中相同的内联命令，控制器可以获得当前地图的提交命令。该命令在批准前运行整组草稿检查。用户明确指定的命令、非完全匹配的检查和主动重试仍走原生权限。这个提示本身不会运行检查、批准合约或将草稿当作验收证据。只有用户已授权自动批准时才能使用 `--auto`。

已批准的合约使用原 Gate 的冻结范围。宿主会在结构化 Write、Edit 或 MultiEdit 之前检查预期结果。改变已冻结的条件、命令或期望值会被拒绝。若原检查确有问题，保留原目标，说明具体反例和修订建议。外部写入和 Shell 写入仍由账本和 Gate 核对。

普通目标的控制器在批准前保存计划内产物时，可收到基于当前版本的批准命令。过期的提交以退出码 4 拒绝，并给出只读刷新命令，须核对当前地图后重新提交。cc-haha 派审前发现过程证据变化时，只退役尚未派出的旧票并提示重新准备。补充审阅包含需要回答的编号。原检查及独立审阅都通过且文件版本一致时，符合条件的重复检查会提示提交原 Gate。确需再次运行时可按原生权限重试。[验收及适用范围](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/ordinary-handoffs.md)

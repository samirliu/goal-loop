# 跨目标策略与递归提案

RSI 在项目级显式启用。普通新目标从项目内的 `Read`、`Glob`、`Grep`、`Write` 或 `Edit` 启动时，主会话在该工具的成功回执中取得适用的非空 H。显式 `enter --context` 和登记桌面对当前登记文件的首次成功 `Read` 也可选版。一笔目标最多一张执行票，同一普通工具回执的重投复用原票。后继业务请求中的原生调用、成功结果和策略帧共同证明送达。未注册项目使用原来的目标命令、会话和 Gate。

插件要求已有 Python 3.10+。macOS 宿主的 `python3` 指向旧系统版本时，现有入口会查找可用的较新解释器，保证 hook、入口、上下文命令和 Gate 子进程使用可比较的时钟。

## 查看和停用

在加载插件的目录之外，可用其安装根路径查看状态。

```sh
rsi_plugin=/ABS/goal-loop
python3 -I "${rsi_plugin}/scripts/goal_policy.py" status /ABS/project
python3 -I "${rsi_plugin}/scripts/goal_policy_evidence.py" verify PROJECT_UUID TICKET
python3 -I "${rsi_plugin}/scripts/goal_policy_evidence.py" lineage PROJECT_UUID PROPOSAL
python3 -I "${rsi_plugin}/scripts/goal_policy.py" disable /ABS/project
```

`status` 显示执行策略 H、提案方法 P、已采用开发检查、试用版本、待核验的票据和学习额度。`verify` 重算一次交付的送达、业务终态、原 Gate、计量和谱系。只有可信请求及响应能证明送达。缺证据时报告未知。停用保留档案，新目标使用原流程，当前后台进程在发现停用后退出。要验证撤回，先结束旧受管目标，再在干净会话中启动新目标。按宿主原插件更新流程恢复旧包，也可回到旧版行为。

## 注册项目

由维护者在隔离项目登记 profile。使用 `goal_policy.py register PROJECT PROFILE.json`。配置字段如下。

| 字段 | 内容 |
|---|---|
| `v`、`adapter`、`backend` | 契约版本、插件内适配器和现有 goal 后端。入口、证据和研究进程按 profile 的 `adapter` 分派，`backend` 用于核对原生目标身份。原版 cc-haha 使用 `1`、`cc-haha-messages`、`claude` |
| `build`、`route`、`model`、`permissions`、`family` | 受控启动器 SHA-256、登记的研究端点或已核验路由标识、实际模型名、已核验权限配置 SHA-256、允许复用的任务族 |
| `capabilities` | 对 `entry`、`executor`、`proposer`、`wire`、`raw_output`、`terminal`、`usage`、`cancel` 分别标记 `supported`、`unverified` 或 `unsupported` |
| `mode`、`witnesses` | `calibration` 用于已标记的夹具。真实证据用 `live`，`host` 和 `judge` 分别登记独立见证的公钥 PEM |

注册返回项目 UUID 和 profile 摘要。用 `register PROJECT PROFILE.json --project-id PROJECT_UUID` 在同一账本登记另一适配环境，可以沿用原提案 ID、作者、内容和曝光记录。新环境从空 H 和固定 P0 开始，用当地票据重新准入、试用和采用。注册文件和策略账本位于当前用户的 `~/.goal-loop/rsi/`。改变插件构建会要求重新注册，旧 profile 的票据继续可查。

异机迁移先对项目 SQLite 账本作一致性备份，保留原 `PROJECT_UUID`，并随同带摘要的原始证据归档一起转移。目标机器的账本目录由运营者控制。核验文件摘要、SQLite `integrity_check`、`foreign_key_check` 和可用提案的 `lineage`。以目标宿主的实际构建、路由及权限创建新 profile，用 `--project-id` 把授权工作副本登记到这份账本。确认 H0/P0 和空的新票据列表，再按普通八组资格及真实试用逐代采用。

### 登记小规模真实试点

用新工作副本和专用 UUID 登记 `live` profile。请独立裁判在启动 A 前签署 `pilot-plan` 正文。`v` 取 `1`，`kind` 取 `pilot-plan`，`project` 为预分配的 32 位十六进制 UUID，`root` 为试点工作副本的解析后绝对路径，`base` 为 `fingerprint` 输出的基础摘要，`until` 为 UNIX epoch。`limits` 按阶段填写 `seconds` 与 `tokens` 整数上限。`positions` 的每项包含 `stage`、`group`、`arm`、`attempt`、`source`、`request`。`group` 与 `source` 均为独立登记的 SHA-256 摘要。

| 阶段 | 名额与输入摘要 |
|---|---|
| `delivery`、`trial` | `attempt=0`。交付用 `active`，H 试用用 `H`，P 联合试用用 `P`。`request` 取原生 hook 捕获的完整任务 UTF-8 字节摘要。每条原任务只绑定一次试点位置。 |
| `generation` | 沿用对应交付的 `group`、`source`、`request`。`attempt=0`，`arm` 指定 `H`、`P` 或开发检查 `E`。归档合格终态后再接收独立签名的反馈。 |
| `gate`、`monitor` | `group=source`，`attempt=0`。H 资格为 `parent`、`candidate`，监测为 `baseline`、`candidate`。同组两臂使用同一原任务摘要和额度。 |
| `search` | `request` 取冻结的开发事实 `{check,contract,input,expected,actual}` 的规范 JSON 摘要。独立方从实际失败归档这些字段。每臂预留 `attempt=0,1`。原始模型请求另行封存。 |
| `selection`、`test` | 两个 V 各为共同 H 起点与两个候选预留选择名额，`attempt=0,1,2`。每个 T 用 `attempt=0`。P 准入使用 `parent`、`candidate`。父子小试使用 `P1`、`P2`，并为 `reference` 预留 T 位置。每个来源的原任务摘要在所有位置一致。 |

```sh
python3 -I "${rsi_plugin}/scripts/goal_policy.py" fingerprint "$rsi_profile"
python3 -B devtools/sign_rsi_evidence.py "$rsi_plan_body" --key "$rsi_judge_key" > "$rsi_plan"
python3 -I "${rsi_plugin}/scripts/goal_policy.py" register "$rsi_project" "$rsi_profile" --pilot "$rsi_plan"
```

`allow` 登记的试点总提案次数和总预算受 `generation` 与 `search` 的已签位置总额约束。采集时使用相应 `limits` 的 token 上限，采集截止取原目标截止、试点截止和资格截止中的最早值。两组正确性资格须一胜或以上、零负、无关键回归且证据完整。资格与试用在登记的作用域内结算。

前一试点的在途票都已结算或到期时，原裁判可在新计划中签入 `previous`（旧 scope 摘要），沿用原项目 UUID 与账本。新 scope 从基线开始，原候选可保留作者及原始回复，在新题上重新取资格。账本保留旧票、扣额和已曝光来源。

合格试用或指标采用入账时，安装包以基础配置摘要为生产作用域，原子更新与现行父版匹配的 H、P 或 E。H 与 P 联合采用时两者一并生效。`status` 的 `production` 给出生产作用域、版本和近期票。未占用的签名位置按各自计划运行，普通业务在计划到期或接续后仍加载同配置的生产版本。等待结算的原票沿用自己绑定的见证者。

日常后台学习可通过 `allow --production` 和 `configure --production` 使用生产作用域，签名回执的 `profile` 取该作用域摘要。研究与日常预算各自登记，共享项目的前台工作优先级。

## 受控学习和回滚

试用、提案及采用均基于已登记项目的实际证据。见证者分别管理私钥和冻结裁判，签名文件的外层为 `body` 与 `signature`。签名覆盖去空白、键排序的 UTF-8 JSON，由独立进程运行 OpenSSL 的 SHA-256 签名及验签。业务工作副本应无法读取私钥、改写封存记录或访问留出素材。

| 插件入口 | 作用 |
|---|---|
| `goal_policy_learning.py feedback PROJECT FILE` | 导入带原 run 的可复现失败及后续正式结算。单轮停止与暂停不足以入队。 |
| `goal_policy_learning.py allow PROJECT --seconds S --tokens T --attempts N --until UNIX_EPOCH` | 登记研究额度。重复设置保留已预占额度。 |
| `goal_policy_service.py configure PROJECT --launcher PROGRAM --inbox DIRECTORY --credential-file FILE --launchd` | 一次性安装并启动本项目的 macOS 用户服务。程序须匹配登记构建，凭证文件权限为 `0600`，收件箱由独立观察者管理。 |
| `goal_policy_worker.py PROJECT PROGRAM ENDPOINT` | 经 profile 登记的原生启动器执行一个后台提案。进程使用受限工具配置、独立临时目录和已授权的端点凭据。每次预留 120 秒与 6,000 token。调用结束后独立核对实际请求和原始响应。 |
| `goal_policy_learning.py finish PROJECT TICKET FILE` | 从签名见证还原原始结果，验证父代、作者和额度后归档。 |
| `goal_policy_learning.py plan PROJECT FILE` | 用 `gate-plan` 封存候选、父代、裁判协议摘要和八个新组。 |
| `goal_policy_learning.py grant PROJECT FILE` | 用 `evaluation-grant` 为每个配对位置登记一次隔离交付。 |
| `goal_policy_learning.py qualify PROJECT FILE` | 用 `gate-result` 引用父代和候选的已结算票据，重算八组结果。至少两次独有成功、零独有损失且无关键退化才能进入试用。 |
| `goal_policy_evidence.py settle PROJECT TICKET HOST --judge JUDGE` | 用真实终态、实际策略请求及独立业务判决结算试用。 |
| `goal_policy_learning.py activate PROJECT TICKET` | 核定试用结果，按父代与资格原子采用。 |
| `goal_policy_learning.py regression-plan PROJECT FILE` | 绑定已冻结的生产反例与一个新的监测来源，冻结当前 H 及最近仍合格的祖先。 |
| `goal_policy_learning.py rollback PROJECT FILE` | 用 `withdraw` 引用监测计划及 `baseline`、`candidate` 的结算票据。祖先通过且在用策略失败时恢复祖先。 |

研究端点须能用存在的配置停止超额请求并提供覆盖全部尝试的独立记录。账户日常直连若只有终态或本地回执，普通目标仍可按原 Gate 使用，真实送达及 RSI 结论保持待验。

### 失败反馈的暂存和恢复

对已授权的单文件 CLI 用例，独立裁判在原任务截止前运行 `capture`。`CASE.json` 预先冻结 `source`、`program`、`argv`、`environment`、`exit`、`stdout`、`check`、`contract` 和 `regression`。工作树外的观察者目录保存原程序字节、预期与实际输出、原执行票据和当时的账本位置。

待原账本提交最终 GO 或由 `goal_host.py end` 明确结束原目标后，`recover` 生成一次签名并放入证据收件箱。暂停、关闭宿主会话、单轮结束、仍在等待原生 worker 退场，以及仅作 `--no-gate` 的记账操作会保留等待状态。`clear` 归档后，恢复仍按原 run 查找结算。反复执行会复用首份已封存的签名和观察时间。收件箱可重建，暂存目录由观察者保留。

```sh
python3 -B devtools/capture_rsi_feedback.py capture "$rsi_project" "$rsi_executor_ticket" "$rsi_case" \
  --outbox "$rsi_observer_outbox"
python3 -B devtools/capture_rsi_feedback.py recover "$rsi_project" "$rsi_observer_outbox" \
  "$rsi_evidence_inbox" --key "$rsi_judge_key"
```

项目授权时登记研究额度和本地后台服务。正常业务结算后，观察者把 `host`、`business` 与 `feedback` 签名文件原子发布到收件箱。安装包会等齐依赖、验证并去重，然后派发一次无工具提案。观察者用同样方式发布提案的原生回执，由服务验算并归档。试用回执齐备后由服务依据预登记资格提交采用。应先启动与额度一致的观察端点，再发布可触发提案的反馈。macOS 的 `--launchd` 使用当前图形登录域。已有其他 POSIX 用户服务管理器时，配置一次后由它运行 `serve PROJECT --scope SCOPE`。

```sh
python3 -I "${rsi_plugin}/scripts/goal_policy_service.py" configure "$rsi_project" \
  --launcher "$rsi_native_launcher" --inbox "$rsi_evidence_inbox" \
  --credential-file "$rsi_local_credential" --launchd
```

### 开发检查和指标

新的桌面资格计划预先绑定公开检查脚本和执行产物的 Python 解释器摘要。Bash 启动检查器后，检查器调用清单中的绝对路径。入口基线、交付后公开检查和独立验收沿用该配置。已经登记的旧格式保留原清单和解释器语义。原版回放见源码的 `docs/evidence/rsi-public-check-runtime/README.md`。

受控 CLI 观察者可在签名 `feedback` 中附 `observations`。观察项是已授权的用例角色、编译结果、退出码和标准输出及其预期值。安装版按业务入口绑定的检查版本计算结果。`E0` 只检查能否编译。独立裁判先把另一批真实正确与缺陷产物的标签和摘要签入 `metric-plan`。已预留 `E` 时，漏报触发当前合格 P 提议一份 `development.check`。规则用等值比较检查授权观察项，并报告实测值。可用 `stdout.json["state"]` 读标量，或用 `stdout.json["items"].length` 读数组长度。路径支持 `expected_stdout` 及最多四个具名字段或数组索引。字段缺失、无效 JSON 或与选择器不符的值记为缺测。

裁判对封存材料运行新旧检查并签发 `metric-result`。安装版在有修复后的漏报、正确对照保持、无新增缺测且在预定耗时上限内时采用。私有用例和原始测量留在裁判侧。采用后启动的开发业务锁定该版本。后续真实失败的检查版本、结果及实测值写入下一笔提案的请求和谱系。业务 Gate 与独立验收标准沿用预登记版本。

原版隔离 E worker 在票据中锁定输出上限，取登记提案总额度的一半，最多 5,000 token。启动和原生回执核验读取同一上限。无此字段的旧票按当时的 3,000 token 上限复算。总额度、时限和实际请求仍按签名计划结算。

### 对隔离研究会话限额并采集

独立观察者可在源码仓库运行 `devtools/rsi_messages_relay.py serve`。一次运行对应一个预登记位置，采集目录须为该位置的新目录，并由观察者控制。原版宿主使用正常的研究端点配置连接工具报告的回环地址。实际研究配对使用预登记的端点、模型、权限和独立观察方式。

`GOAL_RSI_RELAY_CLIENT_KEY` 是本地会话凭证。隔离 worker 可用 `ANTHROPIC_API_KEY`，原版桌面自定义 provider 可用同一凭证的 Bearer 头。两种请求头同时出现时，各自须匹配该凭证。`GOAL_RSI_RELAY_UPSTREAM_KEY` 是已授权上游的凭证，只放在观察者进程。两者设为不同值。实际请求只转发到指定的 Messages 地址。

`--tokens`、`--attempts`、`--until` 分别取预登记的 token 上限、物理发送次数上限和最晚 UNIX 时间。最后的 `--upper-bound` 接受独立方批准的计数程序及参数。计数程序从标准输入读取拟发送的完整 JSON，输出该路由的输入 token 上界，覆盖缓存计数与服务端约定的额外输入开销。观察者须先核验上界在该路由和模型上成立。转发前为该上界和请求中的 `max_tokens` 占额，额度不足时在本地拒绝。缺少回执、模型不一致或实耗超出上界都会停止下一笔发送。上游是否确认取消须另行取证。

```sh
python3 -B devtools/rsi_messages_relay.py serve "$rsi_capture_dir" \
  --upstream "$rsi_authorized_messages_url" --port "$rsi_capture_port" --model "$rsi_model" \
  --tokens "$rsi_ticket_tokens" --attempts "$rsi_physical_attempt_limit" --until "$rsi_ticket_cutoff" \
  --upper-bound "$rsi_input_bound_program"
```

观察者核对原生终态后结束采集。工具保留每次转发的原始字节、HTTP 状态、预占额、已知用量及本地拒绝原因。用独立观察到的会话元数据生成下面的导入索引。文件包含 `v`、`profile`、`ticket`、`run`、`session`、`coverage`、`terminal` 和以尝试 ID 为键的 `kinds`，预登记了运行配置时同时加入 `settings`。只有观察者确认完整覆盖才填 `coverage=true`。原始归档和 `transport.json` 保留给独立复核。

已校准的单跳端点若以响应正文中的消息 ID 标识每次完整调用，可为该路由显式加 `--message-id-fallback`。采集器从同一次完整响应提取原生 ID，标记来源。缺 ID、Header ID 冲突或跨尝试 ID 重复时停止后续派发。

```sh
python3 -B devtools/rsi_messages_relay.py index "$rsi_capture_dir" "$rsi_observed_session" \
  --project "$rsi_project" > "$rsi_capture_dir/index.json"
```

隔离提案可直接使用观察者运行 worker 或监督器时保存的完整 JSON。归档关闭后，`index-proposal` 从策略账本核对原生终态、项目、票据、会话、模型及额度。提案器的采集上限取票据规定的 token 数和一次物理发送，采集截止取等于或早于票据截止的时刻。启动、业务请求内的原生会话字段另由 Messages 适配器验算。观察者确认完整覆盖后加 `--complete-coverage`，研究已冻结运行配置时用 `--observed-settings` 提供实际观测摘要。

```sh
python3 -B devtools/rsi_messages_relay.py index-proposal "$rsi_capture_dir" "$rsi_project" \
  "$rsi_worker_observation" --complete-coverage > "$rsi_capture_dir/index.json"
```

### 导入研究端点的原始回执

见证者在隔离的采集目录保存每次物理发送的请求体、响应体和索引。索引填写 `v`、`profile`、`ticket`、`run`、`session`、`coverage`、`terminal`、`attempts`。需要固定环境的评测同时填写 `settings`。`terminal` 由独立观测到的宿主结果填写 `id`、`status`、`observed`、`result`，缺失时填 `null`。

`attempts` 中每项填写 `id`、`kind`、`sent`、`done`、`upstream`、`request_file`、`response_file`、`response_type`。将失败和重试分别登记。发送及完成时间使用 UNIX epoch，尚未观测的完成时间与上游 ID 填 `null`。正文文件使用采集目录内的相对路径，缺失填 `null`。响应格式可为 `sse`、`json`、`opaque`，无响应文件时为 `null`。缺少完整物理尝试记录时将 `coverage` 设为 `false`。

```sh
python3 -B devtools/rsi_messages_receipt.py "$rsi_capture_dir/index.json" > "$rsi_capture_dir/body.json"
python3 -B devtools/sign_rsi_evidence.py "$rsi_capture_dir/body.json" --key "$rsi_observer_key" > "$rsi_inbox/host.json"
```

导入工具离线重组完整的 `message_stop` 流，保留实际文本、工具输入和最终累计用量。已收集的原始请求与响应分别计算 SHA-256，摘要随见证签名入库。完整总用量要求每次尝试都具备上游关联 ID、完成时间和用量。证据不足时保留每次尝试可见的数值，合计保持未知。采集端观测到限额被实际用量突破时保留可核对的数值和原生终态，并标记该项违反预算。复核者可用保留的采集目录重新生成签名正文，从谱系中的回执和摘要找回原始字节。此格式由包含原始摘要字段的插件构建验签。

H 准入和撤回共用隔离执行票据。独立裁判先签 `evaluation-grant`，登记 `plan`、`group`、`arm`、`stage`、`source`、`attempt`、`proposal`、工作副本绝对路径 `project`、原任务 UTF-8 字节的 SHA-256 `request`、额度 `seconds` / `tokens` 及最晚 UNIX epoch `until`。H 准入的两臂为 `parent` 和 `candidate`，撤回监测为 `baseline` 和 `candidate`。两臂在自己的会话和工作副本运行同一任务。用各自副本路径调用 `settle`，用研究项目路径调用 `grant`、`qualify` 或 `rollback`。撤回后用干净会话确认首笔新目标取得恢复版本。

P 准入在 `gate-plan` 中附加共同起点 `reference` 和 `groups`。每组两臂读取同一张签名的 `search-feedback`，从同一 H 起点各提两次。先登记研究额度，再用 `goal_policy_worker.py PROJECT PROGRAM ENDPOINT --search FILE --arm ARM --attempt N` 派发。两臂提案都结算后，用 `grant` 在两个验证用例评估 H 起点及有效草稿。`search-seal PROJECT FILE` 重算选优并冻结两臂，随后才为留出任务发票。`qualify` 从这两张留出票、先前的选优和原始提案回执重算效果。仍需随后在真实目标完成 P 生成的 H 的试用，才能采用 P。

试点 P 准入的 `search-seal` 正文另含 `change`。观察到新增行为时填写选中 H 的 `proposal`、行为检查摘要 `behavior`，以及包含 `trigger`、`action`、`result` 的 `difference`。裁判在 T 打开前完成签名。两臂随后各自将预设行为写入业务见证的 `behavior_checks`。候选独有通过且行为只在候选臂出现才记资格胜出。没有可封存的新增行为时将 `change` 置为 `null`。

## 试点评测

`pilot-parent-pair` 在原签名试点 scope 登记两组全新 D/V/T。登记读取 P1 的真实采用和 P2 的原始生成谱系。P2 通过专用评估票参加搜索。每组两个 T，采用 `open-search`、`freeze-search`、`review-search`、`seal-search`、`grant` 和 `score` 复用正式盲审与原始回执计分。与共同 H 相比，至少一个独有合格、有预设新增行为的胜例、零反向损失且无关键回归才计一次试点发现。报告两臂逐组结果与方向。正式结论使用常规当地资格和另行登记的新来源，见源码中的历史协议 `docs/rsi-harness-design-v20.md` §7。

在源码仓库用 `devtools/rsi_experiment.py` 的 `register`、`grant`、`choose-retry`、`grade-retry`、`score` 命令，参数均为项目路径和相应见证文件。`delivery-pilot` 先登记一至四组独立交付任务，C/D 可部署策略在登记时冻结。缺 P2 时 D 冻结为 H0。每组各臂使用相同原任务摘要和 `original_seconds`。B 每次使用新副本和原生 run，共用该臂的原业务时限与试点额度。公开选择记录全部尝试，之后私有裁判只检查选中的产物。`study-reveal` 关闭试跑位置，重算已结算证据并列出失败、未结算和已知开销。试点只用于校准与描述。

`score` 返回 `pending_receipts` 时，原生票已有绑定，仍待导入原始回执。沿原票结算后，同一份签名可再次提交。原始记录缺失时，独立见证按实际覆盖情况签发并保留缺测。全部已绑定的票结算后，签名揭示与统计结果一次提交。仍未发出的预留位置计入缺测。

## 交付实验的配对研发

正式交付实验先用 `devtools/rsi_experiment.py` 冻结 C/D 的研发步骤。`delivery-pilot` 可复用同一流程。各操作接收 `PROJECT FILE`，文件由已登记的独立裁判签名。

1. `register-deployment` 读取 `deployment-plan`。`group` 是配对研发组摘要，`feedback` 关联已结算的开发失败。`validation` 登记两个同组验证用例，`rounds` 依次登记两个互相独立的 `{gates, trial}`，每轮有八个 Gate 来源及一个授权试用来源。`tests` 只登记未来 T 的来源摘要，内容留在独立方。`method` 固定已采用的 P2，试点阶段可为 `null`。`settings` 绑定实际运行配置，`until` 为绝对截止，`human_seconds` 为两臂共同的各自人工秒数上限。`prior.C` 和 `prior.D` 列出各臂此前的原始主机回执摘要。D 的已采用谱系所需回执由程序反查，操作员补齐此前失败、撤回、提前停止及人工成本。
2. `open-deployment` 读取 `study-search-open`，其中 `development` 指向与原失败字段逐项相符的 `search-feedback`，`decoy` 为 `null`。用 `goal_policy_worker.py` 各预留两次 `--arm C` 或 `--arm D`，读取同一反馈及 H0，独立导入原始回执。随后用 `grant` 为 V 发 `selection` 票，`freeze-deployment` 用 `deployment-freeze` 重算排名。
3. 用 `grant` 为每轮的 `reference` 和本轮候选分配隔离 `gate` 票，`qualify-deployment` 用 `deployment-gate-result` 的 `plan`、`arm`、`attempt` 重算八组配对。胜出至少两组、零输且无关键退化的候选进入本轮已登记的授权试用。试用用独立的 `test` 票，`attempt` 沿用轮次。失败可在下一轮用新来源检验后备候选，两臂共用的 H0 回执列入各自预算，实际支付只计一次。所有试跑使用评测票，生产策略指针沿独立操作维护。
4. `seal-deployment` 用 `deployment-seal` 重算候选、试用及实耗。无合格候选或完成已知用量结算但到期的臂锁定 H0。缺证据和中止的样本保留已观测成本及未结算位置。正式 `study-plan` 的 `training` 填此研发计划 ID，`deployment` 逐项引用 seal，按原顺序领用同一批已密封的 T。只有通过完整证据核验的 seal 才能供正式登记。

## 提案器效果实验

源码仓库的 `devtools/rsi_experiment.py` 支持 `screen`、`parent-pair` 和 `formal` 三个预登记规模。正式登记需提供同一 profile 中已采用的 P1/P2、完整 H 内容摘要档案、合格 H 的失败签名索引 `history`、两名独立盲审者的公钥 `reviewers` 及实际运行配置摘要 `settings`。每组预留开发来源 D、验证来源 V 和八个密封的 T。完整批次还需为 Q 预留错配反馈，固定 P2 与其余环境，保持反馈类别和长度相近。

`parent-pair` 的 `screen` 字段引用同一 profile、同一 P0/P1/P2 和同一 `settings` 的 29 组预筛票。计分须沿预筛的签名揭示回执确认至少一组 P2 发现，且无停发事件。主检验登记时，预筛和此前已消费的来源均不可再用。

1. `open-search PROJECT FILE` 读取签名的 `study-search-open`，用 D 的失败签名和既有准入回执选共同起点。实际使用的 D 或 Q 反馈是各自独立的 `search-feedback`。实验员可用 `review-archive PROJECT FILE` 导出冻结前的 H 字节给盲审者。
2. 用安装包内的 `goal_policy_worker.py` 和 `--search FILE --arm ARM --attempt N` 执行每臂预留的两次无工具提案，两次分别调用 `finish` 导入实际请求和响应。`grant` 为两个 V 用例分配 H 起点和有效候选的交付票据。主机见证写入独立观测的 `settings`，每次交付仍沿用原 Gate 和原期限。
3. `freeze-search PROJECT FILE` 从已结算的 V 回执重新选优，输出只含内容和摘要的材料。两名盲审者用 `review-search` 登记带签名的触发条件、动作、可检查结果和预先冻结的行为检查 ID。`seal-search` 封存选择与审核，再按该组和来源派发 T。相同内容共用一张物理 T 票，每个生成事件继续独立追溯。
4. 独立业务裁判在 `business` 里登记 `behavior_checks`，键为封存的检查摘要，值为实际布尔结果。`score` 重算每组五次以上可归因的独有胜出、反向损失及实际开销。`stop` 接受裁判签名的停发事件；已派出的工作仍可结算。正式 profile 的用量缺失、运行配置漂移、超预算或连续两次已核验的基础设施故障也会触发停发。

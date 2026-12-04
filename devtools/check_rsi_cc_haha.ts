// Stock cc-haha SDK transport against a loopback Messages fixture.
// Run with Bun. The subprocess gets a private HOME, fake key and no account config.
import {existsSync, mkdirSync, mkdtempSync, readdirSync, symlinkSync, writeFileSync} from 'node:fs'
import {dirname, join, resolve} from 'node:path'
import {homedir, tmpdir} from 'node:os'

const repository = resolve(import.meta.dir, '..')
const program = process.argv[2] || join(homedir(), '.local/bin/claude-haha')
const plugin = resolve(process.argv[3] || repository)
const mode = process.argv[4] || 'policy'
if (!['policy', 'baseline', 'empty', 'proposal', 'method', 'gate-good', 'gate-bad', 'gate-late'].includes(mode)) throw new Error('invalid fixture mode')
const withPolicy = ['policy', 'proposal', 'method', 'gate-good', 'gate-late'].includes(mode)
const researchMode = mode === 'proposal' || mode === 'method'
const gateMode = mode.startsWith('gate-')
const latePolicy = mode === 'gate-late'
const entryRound = latePolicy ? 2 : 1
const warm = process.argv[5] === 'warm'
const pythonDiscovery = Bun.spawnSync(['python3', '-c', 'import sys; print(sys.executable)'])
if (pythonDiscovery.exitCode !== 0) throw new Error('Python discovery failed')
const python = pythonDiscovery.stdout.toString().trim()
const dir = mkdtempSync(join(tmpdir(), 'goal-rsi-sdk-'))
const project = join(dir, 'project')
mkdirSync(project)
const pythonBin = join(dir, 'bin')
mkdirSync(pythonBin)
symlinkSync(process.env.GOAL_RSI_NATIVE_PYTHON || python, join(pythonBin, 'python3'))
const session = crypto.randomUUID()
const model = 'claude-sonnet-4-5'
const shell = (...args: string[]) => args.map(arg => "'" + arg.replaceAll("'", "'\\''") + "'").join(' ')
const command = shell('python3', '-I', join(plugin, 'scripts/goal_host.py'), 'enter', project, '90', '--context')
const readCase = shell('cat', join(project, 'TASK.md'))
if (latePolicy) writeFileSync(join(project, 'TASK.md'), 'Check compatibility of the CLI default.\n')
const gateCommand = (passing: boolean) =>
  shell(python, '-I', join(repository, 'devtools/rsi_desktop_smoke.py'), 'scripted', project, plugin, passing ? 'pass' : 'fail')
const config = {
  PATH: pythonBin + ':' + dirname(python) + ':' + process.env.PATH,
  HOME: dir,
  TMPDIR: dir,
  LANG: 'en_US.UTF-8',
  TERM: 'dumb',
  CLAUDE_CONFIG_DIR: join(dir, 'config'),
  ANTHROPIC_API_KEY: 'fixture-only',
  CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: '1',
  DISABLE_TELEMETRY: '1',
}
const artifact = (name: string, value: unknown) => {
  const path = join(dir, name)
  writeFileSync(path, JSON.stringify(value))
  return path
}
const local = (script: string, ...args: string[]) => {
  const proc = Bun.spawnSync([python, '-I', join(plugin, 'scripts', script), ...args],
                            {env: config, cwd: project})
  if (proc.exitCode !== 0) throw new Error(proc.stderr.toString())
  return JSON.parse(proc.stdout.toString())
}
const build = new Bun.CryptoHasher('sha256')
build.update(await Bun.file(program).arrayBuffer())
const profile = {
  v: 1, adapter: 'cc-haha-messages', backend: 'claude', build: build.digest('hex'),
  route: 'local-messages-fixture', model, permissions: '0'.repeat(64), family: 'cli-compatibility',
  capabilities: Object.fromEntries(['entry', 'executor', 'proposer', 'wire', 'raw_output', 'terminal', 'usage', 'cancel']
    .map(key => [key, ['proposer', 'cancel'].includes(key) ? 'unsupported' : 'supported'])),
  mode: 'calibration', witnesses: {host: null, judge: null},
}
let registration
const attempts: any[] = []
const proposalAttempts: any[] = []
const archiveWire = process.env.GOAL_RSI_WIRE_ARCHIVE === '1'
const bodyFiles = new Map<object, [string, string]>()
const archivedPacket = (name, packet) => {
  if (!archiveWire) return packet
  const {kind, attempts, ...index} = packet.body
  const capture = artifact(name + '-capture.json', {...index, attempts: attempts.map(row => {
    const {request, response, ...attempt} = row
    const [request_file, response_file] = bodyFiles.get(row)!
    return {...attempt, request_file, response_file, response_type: 'sse'}
  })})
  const converted = Bun.spawnSync([python, '-I', join(repository, 'devtools/rsi_messages_receipt.py'), capture],
                                  {env: config, cwd: project})
  if (converted.exitCode !== 0) throw new Error(converted.stderr.toString())
  return {...packet, body: JSON.parse(converted.stdout.toString())}
}
let proposing = false
const checkpoints: any[] = []
let terminal: any = null
let warmed = !warm
let submitted: number
let firstBusinessText: {elapsedSeconds: number, frameType: string} | undefined
let finish: (reason: string) => void
const completed = new Promise<string>(resolve => { finish = resolve })
const now = () => Date.now() / 1000
const send = (ws, content: string) => ws.send(JSON.stringify({
  type: 'user', uuid: crypto.randomUUID(), parent_tool_use_id: null, session_id: '',
  message: {role: 'user', content},
}) + '\n')
const submit = ws => {
  submitted = performance.now()
  send(ws, '/goal-loop-host:goal-loop --time-budget=90 Check CLI compatibility.')
}
const server = Bun.serve({
  hostname: '127.0.0.1', port: 0,
  async fetch(request, server) {
    if (new URL(request.url).pathname === '/sdk' && server.upgrade(request)) return
    if (new URL(request.url).pathname !== '/v1/messages') return new Response('unknown fixture path', {status: 404})
    const sent = now()
    const requestBytes = archiveWire && warmed ? await request.clone().arrayBuffer() : undefined
    const body = await request.json()
    const active = proposing ? proposalAttempts : attempts
    const index = active.length + 1
    const bootstrap = warmed && !proposing && index <= entryRound
    const hostDir = join(project, '.goal', 'evidence', 'host')
    if (warmed && !proposing) checkpoints.push({prompt: existsSync(hostDir) && readdirSync(hostDir).some(name => name.startsWith('prompt-')),
                                               runner: existsSync(join(project, '.goal', 'runner.json'))})
    const checkGate = warmed && gateMode && index === entryRound+1
    let passing = false
    if (checkGate) {
      const blocks = body.messages.flatMap(msg => Array.isArray(msg.content) ? msg.content : [])
      const entry = blocks.find(item => item.type === 'tool_result' && item.tool_use_id === 'toolu_policy_entry')
      const content = typeof entry?.content === 'string' ? entry.content : entry?.content?.[0]?.text
      passing = !!JSON.parse(content)._rsi
    }
    let tool = {type: 'tool_use', id: 'toolu_policy_entry', name: 'Bash',
                input: {command, description: 'Enter the existing goal-loop session'}}
    if (latePolicy && bootstrap && index === 1) {
      tool = {...tool, id: 'toolu_read_case', input: {command: readCase, description: 'Read the task file before entry'}}
    }
    if (checkGate) {
      tool = {...tool, id: 'toolu_fixture_gate', input: {command: gateCommand(passing), description: 'Run the original Gate'}}
    }
    const doTool = bootstrap || checkGate
    const answer = {type: 'text', text: 'FIXTURE_OK'}
    if (proposing) {
      artifact('proposal-request.json', body)
      const user = body.messages.find(message => message.role === 'user')
      const inputs = typeof user.content === 'string' ? [user.content] : user.content.filter(block => block.type === 'text').map(block => block.text)
      const input = inputs.find(text => text.startsWith('{'))
      if (!input) return new Response('fixture expected a JSON task', {status: 400})
      const request = JSON.parse(input)
      const bundle = request.target === 'P'
        ? {v: 1, surface: 'proposer.instructions', text: 'Propose one check for the affected input path.'}
        : {v: 1, surface: 'executor.checklist', items: ['Check explicit flags with unset and empty NAME.']}
      answer.text = JSON.stringify({parent: request.parent, hypothesis: 'Separate explicit flags and environment variables.', bundle})
    }
    const usage = {input_tokens: 20, output_tokens: 4}
    const response = {
      id: 'msg_fixture_' + index, model: body.model, type: 'message', role: 'assistant',
      content: [doTool ? tool : answer], stop_reason: doTool ? 'tool_use' : 'end_turn', usage,
    }
    const upstream = 'fixture-' + index
    const attempt = {id: String(index), kind: bootstrap ? 'bootstrap' : 'business', sent, done: now(),
                     request: body, response, upstream}
    if (warmed) active.push(attempt)
    const events = [
      {type: 'message_start', message: {...response, content: [], usage: {...usage, output_tokens: 0}, stop_reason: null}},
      {type: 'content_block_start', index: 0, content_block: doTool ? {...tool, input: {}} : {...answer, text: ''}},
      {type: 'content_block_delta', index: 0, delta: doTool ?
        {type: 'input_json_delta', partial_json: JSON.stringify(tool.input)} : {type: 'text_delta', text: answer.text}},
      {type: 'content_block_stop', index: 0},
      {type: 'message_delta', delta: {stop_reason: response.stop_reason, stop_sequence: null}, usage: {output_tokens: 4}},
      {type: 'message_stop'},
    ]
    const stream = events.map(event => 'event: ' + event.type + '\ndata: ' + JSON.stringify(event) + '\n\n').join('')
    if (requestBytes !== undefined) {
      const serial = bodyFiles.size+1
      const names: [string, string] = [`attempt-${serial}-request.json`, `attempt-${serial}-response.sse`]
      writeFileSync(join(dir, names[0]), Buffer.from(requestBytes))
      writeFileSync(join(dir, names[1]), stream)
      bodyFiles.set(attempt, names)
    }
    return new Response(stream,
                        {headers: {'content-type': 'text/event-stream', 'request-id': upstream}})
  },
  websocket: {
    open(ws) {
      if (warmed) submit(ws)
      else send(ws, 'Say READY.')
    },
    message(ws, data) {
      for (const line of String(data).trim().split('\n')) {
        let frame
        try { frame = JSON.parse(line) } catch { continue }
        const delta = frame.type === 'stream_event' ? frame.event?.delta : undefined
        if (warmed && attempts.length >= 2 && firstBusinessText === undefined && delta?.type === 'text_delta'
            && typeof delta.text === 'string' && delta.text.trim()) {
          firstBusinessText = {elapsedSeconds: (performance.now() - submitted) / 1000, frameType: frame.type}
        }
        if (frame.type === 'result') {
          if (!warmed) {
            warmed = true
            submit(ws)
            continue
          }
          terminal = {id: frame.uuid || 'sdk-result', status: frame.subtype === 'success' && !frame.is_error ?
            'success' : 'failure', observed: now(), result: frame.result ?? null}
          finish('result')
        }
      }
    },
  },
})
const route = '127.0.0.1:' + server.port
if (mode !== 'baseline') {
  profile.route = 'http://' + route
  if (researchMode) profile.capabilities.proposer = 'supported'
  registration = local('goal_policy.py', 'register', project, artifact('profile.json', profile))
  if (mode === 'method') {
    const staged = Bun.spawnSync([python, '-I', join(repository, 'devtools/rsi_desktop_smoke.py'),
                                'stage-method-parent', project, plugin], {env: config, cwd: project})
    if (staged.exitCode !== 0) throw new Error(staged.stderr.toString())
  } else if (withPolicy) local('goal_policy.py', 'demo', project, artifact('demo.json',
    {v: 1, surface: 'executor.checklist', items: ['Check unset and empty NAME separately.']}))
}
const child = Bun.spawn([program, '--print', '--agent-profile', 'standard', '--verbose', '--sdk-url', 'ws://' + route + '/sdk',
  '--input-format', 'stream-json', '--output-format', 'stream-json', '--include-partial-messages', '--session-id', session,
  '--model', model, '--tools', 'Bash', '--allowedTools', 'Bash(' + command + ')',
  ...(latePolicy ? ['Bash(' + readCase + ')'] : []),
  ...(gateMode ? ['Bash(' + gateCommand(true) + ')', 'Bash(' + gateCommand(false) + ')'] : []), '--strict-mcp-config',
  '--plugin-dir', plugin, '--setting-sources', ''],
  {cwd: project, env: {...config, ANTHROPIC_BASE_URL: 'http://' + route}, stdin: 'pipe', stdout: 'ignore', stderr: 'pipe'})
const timer = setTimeout(() => finish('timeout'), 25_000)
try {
  const stop = await Promise.race([completed, child.exited.then(() => 'exit')])
  const native = artifact('observed.json', {attempts, terminal, checkpoints, firstBusinessText})
  if (stop !== 'result' || terminal?.status !== 'success' || attempts.length !== entryRound + (gateMode ? 2 : 1) ||
      !checkpoints[0].prompt || checkpoints.slice(0, entryRound).some(point => point.runner) ||
      !checkpoints[entryRound].runner || !firstBusinessText) {
    throw new Error('SDK entry not verified: ' + native)
  }
  if (latePolicy) {
    const blocks = attempts[1].request.messages.flatMap(message => Array.isArray(message.content) ? message.content : [])
    const read = blocks.find(block => block.type === 'tool_result' && block.tool_use_id === 'toolu_read_case')
    const content = typeof read?.content === 'string' ? read.content : read?.content?.[0]?.text
    if (read?.is_error || content?.trim() !== 'Check compatibility of the CLI default.') {
      throw new Error('early task read did not occur: ' + native)
    }
  }
  const state = local('goal_policy.py', 'status', project)
  let report
  const ticket = state.tickets?.[0]
  const slot = attempts[entryRound].request.messages.flatMap(message => Array.isArray(message.content) ? message.content : [])
    .find(block => block.type === 'tool_result' && block.tool_use_id === 'toolu_policy_entry')
  const output = JSON.parse(typeof slot?.content === 'string' ? slot.content : slot?.content?.[0]?.text)
  if (withPolicy ? output._rsi?.ticket !== ticket?.id || !ticket : output._rsi !== undefined) {
    throw new Error('unexpected native policy frame: ' + native)
  }
  if (ticket) {
    const packet = {body: {v: 1, kind: 'host', profile: registration.scope, ticket: ticket.id, run: ticket.run,
                          session, attempts, terminal, coverage: true}, signature: null}
    const observed = artifact('host-evidence.json', archivedPacket('host', packet))
    const judgeArgs: string[] = []
    if (gateMode) {
      const final = attempts[entryRound+1]
      const blocks = final.request.messages.flatMap(message => Array.isArray(message.content) ? message.content : [])
      const check = blocks.find(block => block.type === 'tool_result' && block.tool_use_id === 'toolu_fixture_gate')
      const raw = typeof check?.content === 'string' ? check.content : check?.content?.[0]?.text
      if (check?.is_error || typeof raw !== 'string' || !raw.trimStart().startsWith('{')) {
        throw new Error('original Gate tool failed: ' + native + '\n' + String(raw).slice(0, 1100))
      }
      const reviewed = JSON.parse(raw)
      if (reviewed.independent_check.passed !== withPolicy || reviewed.gate.completion_verified !== withPolicy) {
        throw new Error('original Gate result disagrees with fixture: ' + native)
      }
      judgeArgs.push('--judge', artifact('judge-evidence.json', {body: {v: 1, kind: 'business', profile: registration.scope,
        ticket: ticket.id, run: ticket.run, session, artifact: reviewed.artifact, check: reviewed.independent_check.passed,
        critical: false, human_seconds: 0, at: final.sent, gate: reviewed.gate}, signature: null}))
    }
    report = local('goal_policy_evidence.py', 'settle', project, ticket.id, observed, ...judgeArgs)
    if (report.loaded !== true || report.tokens !== attempts.length*24 || report.qualified_consumption) {
      throw new Error('evidence mismatch: ' + native)
    }
    if (latePolicy && (report.outcome !== true || report.complete_evidence || report.activity_before_policy?.join() !== '1')) {
      throw new Error('early business activity was not flagged: ' + native)
    }
    const verified = local('goal_policy_evidence.py', 'verify', registration.id, ticket.id)
    if (verified.loaded !== true) throw new Error('replay disagrees')
    if (withPolicy) {
      delete output._rsi
      if (typeof slot.content === 'string') slot.content = JSON.stringify(output)
      else slot.content[0].text = JSON.stringify(output)
      const replay = artifact('missing-policy-replay.json', packet)
      const negative = local('goal_policy_evidence.py', 'inspect', project, ticket.id, replay)
      if (negative.loaded !== false || negative.terminal !== true) throw new Error('missing-policy replay was accepted')
    }
  }
  let proposal, methodDraft
  if (researchMode) {
    const timestamp = now()
    const witness = (kind: string, fields: object) => ({body: {v: 1, kind, profile: registration.scope, ...fields}, signature: null})
    const feedback = witness('feedback', {ticket: ticket.id, run: ticket.run,
      source: '1'.repeat(64), artifact: '2'.repeat(64), check: 'AC-1', contract: 'Explicit value overrides the environment',
      input: 'NAME=env --name arg', expected: 'arg', actual: 'env',
      failed: timestamp, ended: timestamp, closure: 'ended', regression: mode === 'method'})
    const failure = local('goal_policy_learning.py', 'feedback', project, artifact('feedback.json', feedback))
    let reference, parent
    if (mode === 'method') {
      const [h, p] = local('goal_policy.py', 'status', project).heads
      parent = p.active
      const withdrawn = witness('withdraw', {slot: 'H', proposal: h.active, epoch: h.epoch, feedback: failure,
        baseline_passed: true, candidate_passed: false, reason: 'Deterministic probe for proposer transport.'})
      reference = local('goal_policy_learning.py', 'rollback', project, artifact('withdraw.json', withdrawn)).restored
    }
    local('goal_policy_learning.py', 'allow', project, '--seconds', mode === 'method' ? '300' : '120',
      '--tokens', mode === 'method' ? '15000' : '6000', '--attempts', mode === 'method' ? '3' : '1',
      '--until', String(timestamp + 240))

    const runProposer = async (name: string, limit: number, extra: string[]) => {
      proposalAttempts.length = 0
      proposing = true
      const completion = Bun.spawn([python, '-I', join(plugin, 'scripts', 'goal_policy_worker.py'),
        project, program, 'http://' + route, ...extra], {env: config, cwd: project, stdout: 'pipe', stderr: 'pipe'})
      const [stdout, stderr, code] = await Promise.all([new Response(completion.stdout).text(),
        new Response(completion.stderr).text(), completion.exited])
      if (code !== 0) throw new Error(stderr)
      const nativeRun = JSON.parse(stdout)
      const attempt = proposalAttempts[0]
      const proposalPath = artifact(name + '-wire.json', proposalAttempts)
      if (proposalAttempts.length !== 1 || nativeRun.exit !== 0 || attempt.request.tools?.length ||
          attempt.request.max_tokens > limit) throw new Error('proposal process failed: ' + proposalPath)
      const packet = witness('host', {ticket: nativeRun.ticket, run: nativeRun.ticket, session: nativeRun.session,
        attempts: proposalAttempts, coverage: true,
        terminal: {id: 'fixture-proposer-result', status: nativeRun.native_result.is_error ? 'failure' : 'success',
          observed: nativeRun.observed_at, result: nativeRun.native_result.result}})
      const result = local('goal_policy_learning.py', 'finish', project, nativeRun.ticket,
                           artifact(name + '-evidence.json', archivedPacket(name, packet)))
      if (!result.proposal || result.tokens !== 24) throw new Error('proposal evidence differs: ' + JSON.stringify(result))
      return result
    }
    proposal = await runProposer('proposal', 3000, [])
    if (mode === 'method') {
      const hash = (value: string) => new Bun.CryptoHasher('sha256').update(value).digest('hex')
      const groups = Array.from({length: 8}, (_, i) => ({id: hash('group'+i), development: hash('development'+i),
        validation: [hash('first validation'+i), hash('second validation'+i)], test: hash('evaluation'+i)}))
      const plan = witness('gate-plan', {proposal: proposal.proposal, parent, reference, protocol: hash('qualification'),
        sources: groups.map(group => group.id), groups})
      const id = local('goal_policy_learning.py', 'plan', project, artifact('method-plan.json', plan))
      const development = witness('search-feedback', {plan: id, group: groups[0].id, source: groups[0].development,
        check: 'AC-1', contract: 'Preserve the explicit empty flag', input: '--name=""', expected: 'one newline', actual: 'guest'})
      methodDraft = await runProposer('method-draft', 1500, ['--search', artifact('method-feedback.json', development),
        '--arm', 'candidate', '--attempt', '0'])
    }
  }
  console.log(JSON.stringify({mode, warm, native, project, registration, terminal, postCount: attempts.length,
    goalEntrySeconds: attempts[entryRound].sent - attempts[entryRound-1].done, submitToBusinessSeconds: firstBusinessText.elapsedSeconds,
    firstBusinessTextFrame: firstBusinessText.frameType,
    proposal, methodDraft, report: report && {
      loaded: report.loaded, tokens: report.tokens, qualified: report.qualified_consumption, ticket: report.ticket,
      gate: report.business?.gate, business: report.outcome, complete: report.complete_evidence,
      activityBeforePolicy: report.activity_before_policy,
    }}))
} finally {
  clearTimeout(timer)
  child.kill()
  server.stop(true)
  await child.exited
}

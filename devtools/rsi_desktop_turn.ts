// Drive one isolated standard session through the installed desktop server.
import { appendFileSync, existsSync, readFileSync, writeFileSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { join, resolve } from 'node:path'

const [baseUrl, session, directory, secondsArg] = process.argv.slice(2)
const url = new URL(baseUrl)
const seconds = secondsArg === 'unlimited' ? null : Number(secondsArg)
if (url.protocol !== 'ws:' || url.hostname !== '127.0.0.1' || url.username || url.password || url.search ||
    !/^[a-zA-Z0-9_-]{1,64}$/.test(session) || (seconds !== null && (!Number.isFinite(seconds) || seconds <= 0))) {
  throw new Error('expected a scoped loopback desktop session and a positive deadline or unlimited')
}
const request = JSON.parse(readFileSync(join(directory, 'turn-request.json'), 'utf8'))
// A frozen request is self-contained. Resolve missing fields before opening the socket.
const { model, provider } = request.model != null && request.provider != null ? request :
  JSON.parse(execFileSync('python3', ['-I', join(import.meta.dir, 'trial_route.py')], {
    input: JSON.stringify({ model: request.model, provider: request.provider }), encoding: 'utf8'
  }))
const reproduceLimit = request.reproduceLimit ?? 1
if (!Number.isInteger(reproduceLimit) || reproduceLimit < 1 || reproduceLimit > 2) {
  throw new Error('unsupported public check limit')
}
const socket = new WebSocket(new URL(`/ws/${session}`, url))
const journal = join(directory, 'native-ws.jsonl')
let configured = false
let appliedModel: string | null = null
let sentTask = false
let sawError = false
let sawRunning = false
let complete = false
let entryTool: string | undefined
let interruptTool: string | undefined
let entered = false
const reproductions = new Map<string, boolean>()
const waiting = new Map<string, { type: string; toolUseId?: string }>()
const answered = new Set<string>()

function reproduction(message: { toolName?: string; toolUseId?: string; input?: { command?: string } }) {
  const id = message.toolUseId
  if (!entered || message.toolName !== 'Bash' || typeof id !== 'string' ||
      typeof request.reproduce !== 'string' || message.input?.command !== request.reproduce) return false
  if (!reproductions.has(id)) reproductions.set(id, reproductions.size < reproduceLimit)
  return reproductions.get(id) === true
}

function save(direction: string, event: object) {
  appendFileSync(journal, JSON.stringify({ at: Date.now()/1000, direction, event }) + '\n')
}

function send(event: object) {
  save('sent', event)
  socket.send(JSON.stringify(event))
}

function sendOperatorReplies() {
  for (const [id, pending] of waiting) {
    const file = join(directory, 'operator-replies', id + '.json')
    if (!existsSync(file)) continue
    const reply = JSON.parse(readFileSync(file, 'utf8'))
    if (reply.session !== session || reply.requestId !== id || !['grant', 'deny'].includes(reply.decision)) continue
    const allowed = reply.decision === 'grant'
    const event = pending.type === 'permission_request'
      ? { type: 'permission_response', requestId: id, allowed }
      : { type: 'computer_use_permission_response', requestId: id, response: allowed ? 'allow' : 'deny' }
    socket.send(JSON.stringify(event))
    waiting.delete(id)
    answered.add(id)
    save('sent', event)
    appendFileSync(join(directory, 'interventions.jsonl'),
      JSON.stringify({ at: Date.now()/1000, session, toolUseId: pending.toolUseId, ...event }) + '\n')
  }
}

const reason = await new Promise<string>(settle => {
  const timer = seconds === null ? null : setTimeout(() => finish('deadline'), seconds*1000)
  const replies = request.awaitPermissions === true && request.permissions === 'native'
    ? setInterval(sendOperatorReplies, 200) : null
  function finish(reason: string) {
    if (timer !== null) clearTimeout(timer)
    if (replies !== null) clearInterval(replies)
    settle(reason)
  }
  socket.addEventListener('message', event => {
    const message = JSON.parse(String(event.data))
    save('received', message)
    if (replies !== null && sentTask && ['permission_request', 'computer_use_permission_request'].includes(message.type)
        && typeof message.requestId === 'string' && /^[a-zA-Z0-9_-]{1,128}$/.test(message.requestId)
        && !answered.has(message.requestId)) {
      waiting.set(message.requestId, { type: message.type, toolUseId: message.toolUseId })
    }
    if (message.type === 'connected' && message.sessionId === session && !configured) {
      configured = true
      send({ type: 'set_runtime_config', providerId: provider, modelId: model })
    } else if (message.type === 'runtime_config_applied' && configured && !sentTask) {
      appliedModel = typeof message.modelId === 'string' ? message.modelId : null
      if (message.providerId !== provider || appliedModel !== model) {
        finish('runtime-config-mismatch')
        return
      }
      if (request.pluginCheck) {
        const { python, source, marketplace, installed, expected } = request.pluginCheck
        try {
          const hashes = [source, marketplace, installed].map(root => JSON.parse(execFileSync(
            python, ['-BI', join(root, 'scripts/goal_install.py'), 'fingerprint'], { encoding: 'utf8' }
          )).sha256)
          save('observer', { type: 'plugin_fingerprints', expected, hashes })
          if (!hashes.every(hash => hash === expected)) return finish('plugin-build-changed')
        } catch {
          return finish('plugin-fingerprint-unavailable')
        }
      }
      sentTask = true
      send({ type: 'user_message', content: request.prompt })
    } else if (sentTask && request.haltOnPlanLimit === true && message.type === 'api_retry' &&
               message.errorStatus === 429 && message.errorType === 'rate_limit' &&
               typeof message.errorMessage === 'string' &&
               /Token Plan\s*用量上限.*\(2056\)\s*$/u.test(message.errorMessage)) {
      // Stop this isolated service before another scheduled request. A hold
      // is never a terminal answer and a generic 429 remains retryable.
      finish('native-quota-hold')
    } else if (message.type === 'tool_use_complete') {
      // The native permission mode can run the preregistered entry without asking again.
      if (!entryTool && message.toolName === 'Bash' && message.input?.command === request.command &&
          typeof message.toolUseId === 'string') entryTool = message.toolUseId
      if (typeof request.disconnectAfterRead === 'string' && message.toolName === 'Read' &&
          typeof message.input?.file_path === 'string' &&
          resolve(request.cwd, message.input.file_path) === request.disconnectAfterRead) {
        interruptTool = message.toolUseId
      }
      reproduction(message)
    } else if (message.type === 'permission_request') {
      // Registered delivery uses the host's frozen permission rules. Leave
      // unexpected prompts pending so this driver cannot conceal interventions.
      if (request.permissions === 'native') return
      const bash = message.toolName === 'Bash' && typeof message.input?.command === 'string'
      const entry = bash && message.input.command === request.command && typeof message.toolUseId === 'string' &&
        !entered && (!entryTool || entryTool === message.toolUseId)
      const reproduce = reproduction(message)
      const localFile = entered && request.editFile && typeof message.input?.file_path === 'string' &&
        ['Read', 'Edit', 'Write'].includes(message.toolName) &&
        resolve(request.cwd, message.input.file_path) === request.editFile
      if (entry) entryTool = message.toolUseId
      const allowed = !!(entry || reproduce || localFile)
      send({ type: 'permission_response', requestId: message.requestId, allowed,
        ...(allowed ? {} : { denyMessage: 'Only the preregistered commands are authorized.' }) })
    } else if (message.type === 'tool_result') {
      for (const [id, pending] of waiting) {
        if (pending.toolUseId && pending.toolUseId === message.toolUseId) waiting.delete(id)
      }
      if (entryTool && message.toolUseId === entryTool) entered = message.isError === false
      if (interruptTool && message.toolUseId === interruptTool && message.isError === false) {
        finish('injected-disconnect-after-first-read')
      }
    } else if (message.type === 'computer_use_permission_request') {
      if (request.permissions === 'native') return
      send({ type: 'computer_use_permission_response', requestId: message.requestId, response: 'deny' })
    } else if (message.type === 'error') {
      sawError = true
    } else if (message.type === 'message_complete') {
      complete = true
      finish(sawError ? 'native-error-complete' : 'native-message-complete')
    } else if (message.type === 'status' && message.state === 'thinking') {
      sawRunning = true
    } else if (sawRunning && message.type === 'status' && message.state === 'idle') {
      finish('idle-without-completion')
    }
  })
  socket.addEventListener('close', () => finish('websocket-closed'))
  socket.addEventListener('error', () => finish('websocket-error'))
})

socket.close()
writeFileSync(join(directory, 'native-turn.json'), JSON.stringify({
  session, reason, requestedModel: model, appliedModel,
  taskSent: sentTask, sawTerminal: complete, observed: Date.now()/1000,
}) + '\n')

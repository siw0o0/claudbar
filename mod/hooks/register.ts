import type { EngineInterface, Register, SessionRateLimit, Timer } from 'claude-code'

// Claudbar's data side: each session writes its state to ~/.cache/claudbar/sessions/<id>.json
// and the plan's rate limits to ~/.cache/claudbar/usage.json. The Plasma widget reads them.
// Nothing here calls the model, so the mod costs no tokens.

// pending: the turn is over, but background work (a shell, a subagent, a scheduled wake-up) will
// start the next one by itself. failed: an API error or a refusal ended the turn.
type State = 'idle' | 'working' | 'waiting' | 'pending' | 'failed' | 'ended'

type Session = {
  id: string
  project: string
  // The session's working folder, for the widget's folder and terminal buttons.
  cwd?: string
  title: string | null
  model: string
  state: State
  tool: string | null
  // What the tool is doing, in a few words: a command's description, a file name, a pattern.
  detail: string | null
  since: number
  at: number
  // Rewritten every minute while the session is not idle: a process that died without an end
  // event stops beating, and the widget drops it.
  beat: number
  // Subagents running now, a workflow's left out.
  agents: number
  // Agents of the session's workflow runs working now.
  wfAgents?: number
  // Background tasks and wake-ups a pending session waits for.
  tasks: number
  // The same, by kind, for the widget to say what runs instead of "waiting for a task".
  bg?: Background | null
  context: number | null
  cost: number | null
  // Output speed of the current (or last) main-loop turn, in tokens per second, tool runs left out.
  // `tpsWall`: output tokens over the time from sending each request to the end of its response,
  // the widget's figure. `tps`: over the time from the first streamed piece only; hidden thinking
  // counts in the tokens but streams nothing, so this one reads high. Null until measured.
  tps?: number | null
  tpsWall?: number | null
  tpsTokens?: number | null
}

type Background = { agents: number; workflows: number; shells: number; monitors: number; other: number; wakes: number }

// Reset on a module reload; the next event fills it in again.
let session: Session | null = null

// The turn put a question to the user (the desktop app's wrap-up box asks one), so when it ends
// the session waits for an answer rather than being done.
let asking = false

// What the turn left running when it stopped: its description and how many there are.
let held: { detail: string | null; tasks: number; bg: Background } | null = null

// Subagents with a turn in progress, a workflow's agents included.
const agents = new Set<string>()

// The agents workflow runs started: `$.agent.list()` names none of them, so they are known from their spawn.
const workflowAgents = new Set<string>()

let beat: Timer | null = null

// The main-loop turn's responses so far: output tokens, ms spent streaming, ms from each send.
let speed = { tokens: 0, streamMs: 0, wallMs: 0 }

// Tools that stop the turn until the user answers.
const questions = new Set(['AskUserQuestion', 'ExitPlanMode'])

const cache = async ($: EngineInterface) => `${(await $.env.get('HOME')) ?? '/tmp'}/.cache/claudbar`

type Limit = { kind: string; percent: number; resetsAt: string | null }

// Every session writes the one file, and a session just started or reloaded only knows the reading
// of its own last response, which may be hours old. Within a window usage only grows, so such a
// reading lower than the saved one for the same window is left out; a later reset means a new
// window, which starts over.
const newer = (saved: Limit | undefined, read: Limit) => {
  if (!saved) return read
  const was = saved.resetsAt ? Date.parse(saved.resetsAt) : 0
  const is = read.resetsAt ? Date.parse(read.resetsAt) : 0
  if (Math.abs(is - was) < 60000) return read.percent >= saved.percent ? read : saved
  return is > was ? read : saved
}

// The reading of each window this session last passed on; null until the first one (and again
// after a module reload). A reading that differs from it came with a new response, so it is the
// latest there is and replaces the saved one even when lower: a limit reset by hand drops the
// usage without moving the window, or leaves the window without a reset time until it starts.
let seen: Record<string, string> | null = null
const key = (l: Limit) => `${l.percent}|${l.resetsAt}`

const saveLimits = async ($: EngineInterface, limits: readonly SessionRateLimit[]) => {
  const read = limits.map(l => ({ kind: l.kind, percent: l.percentUsed, resetsAt: l.resetsAt ?? null }))
  const before = seen
  seen = Object.fromEntries(read.map(l => [l.kind, key(l)]))
  // No reading yet (outside a subscription, or before the first response): keep the last file.
  if (read.length === 0) return

  const path = `${await cache($)}/usage.json`
  try {
    // A response may report only some of the windows: the rest stay as saved.
    const known: Record<string, Limit> = {}
    try {
      for (const l of (JSON.parse(await $.fs.read(path)) as { limits: Limit[] }).limits) known[l.kind] = l
    } catch {
      // No earlier file: start from this reading.
    }
    for (const l of read) known[l.kind] = before && before[l.kind] !== key(l) ? l : newer(known[l.kind], l)
    // A window whose reset has passed starts over; drop it until a response reports it again.
    const now = await $.clock.now()
    const current = Object.values(known).filter(l => !l.resetsAt || Date.parse(l.resetsAt) > now)
    await $.fs.write(path, JSON.stringify({ at: now, limits: current }))
  } catch {
    // The widget keeps showing the last saved reading.
  }
}

const fileOf = async ($: EngineInterface, id: string) => `${await cache($)}/sessions/${id}.json`

const base = async ($: EngineInterface): Promise<Session> => {
  if (session) return session
  const now = await $.clock.now()
  const cwd = await $.session.cwd()
  const id = await $.session.id()
  let restored: string | null = null
  // A module reload starts over mid-session: the file carries on, so a finished session does not
  // look freshly finished. Work in progress carries on only from a file this process was beating
  // into moments ago; an older one is from an earlier process (a resume), whose state is history.
  try {
    const saved = JSON.parse(await $.fs.read(await fileOf($, id))) as Session
    const fresh = now - (saved.beat ?? saved.at) < 120000 && saved.state !== 'ended'
    if (saved.id === id && (fresh || saved.state === 'idle'))
      return (session = { ...saved, cwd: saved.cwd ?? cwd, agents: 0, tasks: saved.tasks ?? 0, beat: now })
    // The conversation keeps its title across a resume, until the app sends it again.
    if (saved.id === id) restored = saved.title ?? null
  } catch {
    // No file yet: a new session.
  }
  session = {
    id,
    project: cwd.split('/').filter(Boolean).pop() ?? cwd,
    cwd,
    title: restored,
    model: await $.session.model(),
    state: 'idle',
    tool: null,
    detail: null,
    since: now,
    at: now,
    beat: now,
    agents: 0,
    tasks: 0,
    context: null,
    cost: null,
  }
  return session
}

// A short, readable line about a tool call; the widget shows as much as fits.
const describe = (args: Record<string, unknown>): string | null => {
  const text = (v: unknown) => (typeof v === 'string' && v.trim() ? v.trim().split('\n')[0] : null)
  const file = text(args.file_path) ?? text(args.notebook_path) ?? text(args.path)
  const found =
    text(args.description) ??
    (file && file.split('/').filter(Boolean).pop()) ??
    text(args.pattern) ??
    text(args.query) ??
    text(args.url) ??
    text(args.command) ??
    text(args.prompt)
  return found ? found.slice(0, 120) : null
}

const mark = async ($: EngineInterface, change: Partial<Session>) => {
  try {
    const s = await base($)
    const now = await $.clock.now()
    if (change.state && change.state !== s.state) s.since = now
    if ('tool' in change && !('detail' in change)) change = { ...change, detail: null }
    if (change.state && change.state !== 'pending') change = { ...change, tasks: 0, bg: null }
    // `at` is the last thing the session did; a new reading of its context or cost is not one.
    const acted = 'state' in change || 'tool' in change || 'title' in change || 'agents' in change
    Object.assign(s, change, acted ? { at: now, beat: now } : { beat: now })
    await $.fs.write(await fileOf($, s.id), JSON.stringify(s))
    pulse($)
  } catch {
    // The widget keeps showing the previous state.
  }
}

// The heartbeat: only `beat` moves, so the widget's "active X ago" stays true.
const pulse = ($: EngineInterface) => {
  beat ??= $.clock.every(60000, async () => {
    const s = session
    if (!s || s.state === 'idle' || s.state === 'ended') return
    try {
      s.beat = await $.clock.now()
      await $.fs.write(await fileOf($, s.id), JSON.stringify(s))
    } catch {
      // The next beat tries again.
    }
  })
}

const text = (v: unknown) => (typeof v === 'string' && v.trim() ? (v.trim().split('\n')[0] ?? '').slice(0, 120) : null)

// Background work still in flight when the turn stops, and wake-ups scheduled for later.
type Stopped = {
  background_tasks?: { type: string; status: string; description: string; command?: string; name?: string; agent_type?: string }[]
  session_crons?: { prompt: string }[]
}
const over = new Set(['completed', 'failed', 'killed', 'stopped', 'cancelled'])
const leftRunning = (e: Stopped) => {
  const tasks = (e.background_tasks ?? []).filter(t => !over.has(t.status))
  const crons = e.session_crons ?? []
  if (tasks.length + crons.length === 0) return null
  const of = (type: string) => tasks.filter(t => t.type === type).length
  const bg: Background = {
    agents: of('subagent'),
    workflows: of('workflow'),
    shells: of('shell'),
    monitors: of('monitor'),
    other: tasks.filter(t => !['subagent', 'workflow', 'shell', 'monitor'].includes(t.type)).length,
    wakes: crons.length,
  }
  const first = tasks[0]
  const detail = first
    ? (text(first.description) ?? text(first.name) ?? text(first.agent_type) ?? text(first.command))
    : text(crons[0]?.prompt)
  return { detail, tasks: tasks.length + crons.length, bg }
}

// A subagent's turn started or ended: the count changes only then.
const count = async ($: EngineInterface) => {
  const wf = [...agents].filter(id => workflowAgents.has(id)).length
  if (session && (session.agents !== agents.size - wf || (session.wfAgents ?? 0) !== wf))
    await mark($, { agents: agents.size - wf, wfAgents: wf })
}

const measure = async ($: EngineInterface) => {
  const usage = await $.session.usage()
  await mark($, { context: usage.context.percent ?? null, cost: usage.cost?.usd ?? null, model: await $.session.model() })
}

// After the permission decision the tool either ran or was refused: the session works again.
// A question at the end of a turn names no tool and waits past it.
// Sessions often start in one general folder and work in a project beneath it. The folder and
// terminal buttons follow the work: the repository (else the folder) of the last file edited or
// written, or the place a shell `cd` took the session.
const edits = new Set(['Edit', 'Write', 'MultiEdit', 'NotebookEdit'])
let shellCwd: string | null = null
const repoOf = async ($: EngineInterface, dir: string) => {
  const home = (await $.env.get('HOME')) ?? ''
  for (let d = dir; d.length > 1 && d !== home; d = d.slice(0, d.lastIndexOf('/')) || '/') {
    try {
      if (await $.fs.exists(`${d}/.git`)) return d
    } catch {
      return dir
    }
  }
  return dir
}
// A place the session went to replaces the project unless it lies above it: a shell sent back to
// the session's general folder keeps the project it was in.
const follow = async ($: EngineInterface, place: string) => {
  const cwd = await repoOf($, place)
  const was = session?.cwd ?? ''
  if (!cwd || cwd === was || was.startsWith(`${cwd}/`)) return
  await mark($, { cwd, project: cwd.split('/').filter(Boolean).pop() ?? cwd })
}
// The folder a command's own `cd` goes to, absolute or under ~; a relative one is left out.
const cdOf = (command: string, home: string) => {
  const m = /(?:^|[;&|(]\s*)cd\s+(["']?)([~/][^\s;&|"')]*)\1/.exec(command)
  const to = m?.[2]
  if (!to) return null
  return (to.startsWith('~') ? home + to.slice(1) : to).replace(/\/+$/, '') || '/'
}
const track = async ($: EngineInterface, e: Record<string, unknown>) => {
  try {
    const file = typeof e.file_path === 'string' ? e.file_path : typeof e.notebook_path === 'string' ? e.notebook_path : null
    if (edits.has(e.tool as string) && file?.startsWith('/')) return await follow($, file.slice(0, file.lastIndexOf('/')) || '/')
    if (e.tool === 'Bash' && typeof e.command === 'string') {
      const to = cdOf(e.command, (await $.env.get('HOME')) ?? '')
      if (to) return await follow($, to)
    }
    const now = await $.session.cwd()
    if (now !== shellCwd) {
      shellCwd = now
      await follow($, now)
    }
  } catch {
    // The buttons keep the folder they had.
  }
}

const resume = async ($: EngineInterface) => {
  if (session?.state === 'waiting' && session.tool) await mark($, { state: 'working' })
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    const started = await next(e)
    await saveLimits($, (await $.session.usage()).rateLimits)
    // /clear or a resume changes the id; a title already set for this session stays.
    if (session && session.id !== (await $.session.id())) session = null
    await measure($)

    return started
  })

  on('session.measure', async ($, e, next) => {
    const measured = await next(e)
    if (e.changed.includes('rateLimits')) await saveLimits($, e.rateLimits)
    await measure($)

    return measured
  })

  // Only the main loop drives the state; subagents do not.
  on('turn.start', async ($, e, next) => {
    if (e.agentId === undefined) {
      asking = false
      held = null
      // Subagents of the turn before that never reported an end: start counting from those running.
      try {
        const running = new Set((await $.agent.list()).filter(a => a.status === 'running').map(a => a.id))
        for (const id of agents) if (!running.has(id) && !workflowAgents.has(id)) agents.delete(id)
      } catch {
        for (const id of agents) if (!workflowAgents.has(id)) agents.delete(id)
      }
      speed = { tokens: 0, streamMs: 0, wallMs: 0 }
      const wf = [...agents].filter(id => workflowAgents.has(id)).length
      await mark($, { state: 'working', tool: null, agents: agents.size - wf, wfAgents: wf })
    } else {
      agents.add(e.agentId)
      await count($)
    }
    return next(e)
  })

  // A workflow's agent: remember it, so its turns count as the workflow's. Its turn may start first.
  on('agent.spawn', async ($, e, next) => {
    const spawned = await next(e)
    if (e.workflow && 'agentId' in spawned && spawned.agentId) {
      workflowAgents.add(spawned.agentId)
      await count($)
    }
    return spawned
  })

  // Each request of the main loop: time its stream and take its output tokens from the stop chunk.
  on('turn.step', async function* ($, e, next) {
    if (e.agentId !== undefined) return yield* next(e)
    const sent = await $.clock.now()
    let first: number | null = null
    let ended: number | null = null
    let out: number | null = null
    for await (const chunk of next(e)) {
      if (chunk.kind === 'stop') {
        ended = await $.clock.now()
        out = chunk.usage?.output_tokens ?? null
      } else if (first === null && chunk.kind !== 'engine') first = await $.clock.now()
      yield chunk
    }
    if (out && first !== null && ended !== null && ended > first) {
      speed.tokens += out
      speed.streamMs += ended - first
      speed.wallMs += ended - sent
      await mark($, {
        tps: Math.round((speed.tokens * 1000) / speed.streamMs),
        tpsWall: Math.round((speed.tokens * 1000) / speed.wallMs),
        tpsTokens: speed.tokens,
      })
    }
  })

  on('turn.complete', async ($, e, next) => {
    const done = await next(e)
    if (e.agentId === undefined) {
      const question = e.reason === 'answer' && (asking || /\?\s*$/.test(e.answer))
      if (question) await mark($, { state: 'waiting', tool: null })
      else if (e.reason === 'error' || e.reason === 'refusal') await mark($, { state: 'failed', tool: null })
      else if (held) await mark($, { state: 'pending', tool: null, ...held })
      else await mark($, { state: 'idle', tool: null })
    } else {
      agents.delete(e.agentId)
      workflowAgents.delete(e.agentId)
      await count($)
    }
    return done
  })

  // The Stop event lists what the turn left in flight; it and turn.complete arrive in either
  // order. A question to the user and a failed turn come before background work.
  on('classic.Stop', async ($, e, next) => {
    // Only the main loop's stop decides the session's state.
    if ((e as { agent_id?: string }).agent_id) return next(e)
    held = leftRunning(e)
    // No workflow left running: its agents that never reported an end are gone with it.
    if (!held?.bg.workflows && workflowAgents.size) {
      for (const id of workflowAgents) agents.delete(id)
      workflowAgents.clear()
      await count($)
    }
    if (held && session?.state === 'idle') await mark($, { state: 'pending', tool: null, ...held })
    return next(e)
  })

  on('tool.call', async ($, e, next) => {
    if (e.agentId === undefined) {
      // The app shows the wrap-up question as soon as it is asked, while the closing text still streams.
      if ((e.tool as string) === 'mcp__ccd_turn__wrap_up' && (e as { ask?: unknown }).ask) {
        asking = true
        await mark($, { state: 'waiting', tool: null })
      } else {
        await mark($, {
          state: questions.has(e.tool) ? 'waiting' : 'working',
          tool: e.tool,
          detail: describe(e as unknown as Record<string, unknown>),
        })
      }
      const done = await next(e)
      await track($, e as unknown as Record<string, unknown>)
      return done
    }
    return next(e)
  })

  // The conversation's title (its name in the sidebar) arrives with these two classic events.
  on('classic.SessionStart', async ($, e, next) => {
    if (e.session_title) await mark($, { title: e.session_title })
    return next(e)
  })

  on('classic.UserPromptSubmit', async ($, e, next) => {
    if (e.session_title && e.session_title !== session?.title) await mark($, { title: e.session_title })
    return next(e)
  })

  on('classic.PermissionRequest', async ($, e, next) => {
    await mark($, { state: 'waiting', tool: e.tool_name, detail: describe((e.tool_input ?? {}) as Record<string, unknown>) })
    return next(e)
  })

  on('classic.PostToolUse', async ($, e, next) => (await resume($), next(e)))
  on('classic.PostToolUseFailure', async ($, e, next) => (await resume($), next(e)))
  on('classic.PermissionDenied', async ($, e, next) => (await resume($), next(e)))

  on('session.end', async ($, e, next) => {
    await mark($, { state: 'ended', tool: null })
    return next(e)
  })
}

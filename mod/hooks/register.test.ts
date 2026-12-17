import { expect, mock, test } from 'claude-code/testing'

type On = Parameters<typeof mock.clock>[0]

// The hooks below stand for the engine: files are kept in memory, and the test reads the
// session's state file as the widget would.
const ID = '00000000-0000-4000-8000-000000000000'
const FILE = `/home/test/.cache/claudbar/sessions/${ID}.json`

// The session's directory; a test may move it, as a shell cd would.
let place = '/work/project'

const engine = (on: On, rateLimits: { kind: string; percentUsed: number; resetsAt?: string }[] = []) => {
  const files = new Map<string, string>()
  const clock = mock.clock(on)
  on('env.get', () => ({ value: '/home/test' }))
  on('fs.write', (_, e) => (files.set(e.path, e.text), { value: undefined }))
  on('fs.read', (_, e) => {
    const text = files.get(e.path)
    if (text === undefined) throw new Error('missing')
    return { value: text }
  })
  on('session.id', () => ({ value: ID }))
  on('session.cwd', () => ({ value: place }))
  on('session.root', () => ({ value: '/work' }))
  on('session.model', () => ({ value: 'claude-test' }))
  on('session.usage', () => ({ value: { startedAt: 0, context: { percent: 5, window: 200000 }, rateLimits } }))
  on('agent.list', () => ({ value: [] }))
  on('turn.start', (_, e) => ({ turnId: e.turnId }))
  on('turn.complete', (_, e) => ({ text: e.answer }))
  on('classic.Stop', () => ({}))
  const state = () => JSON.parse(files.get(FILE) ?? '{}')
  return Object.assign(state, { files, clock })
}

test('a turn that leaves a background task waits for it', async ($, on) => {
  const state = engine(on)
  await $.turn.start({ text: 'run the tests', turnId: 't1' })
  expect(state()).toMatchObject({ state: 'working', project: 'project', cwd: '/work/project' })

  await $.turn.complete({ turnId: 't1', reason: 'answer', answer: 'Started the tests.', durationMs: 0, isAborted: false })
  expect(state().state).toBe('idle')
  await $.classic.Stop({
    stop_hook_active: false,
    background_tasks: [
      { id: 'b0', type: 'shell', status: 'completed', description: 'Lint', command: 'lint' },
      { id: 'b1', type: 'shell', status: 'running', description: 'Run the tests', command: 'make test' },
      { id: 'b2', type: 'subagent', status: 'running', description: 'Review', agent_type: 'general-purpose' },
      { id: 'b3', type: 'subagent', status: 'running', description: 'Explore', agent_type: 'Explore' },
      { id: 'b4', type: 'workflow', status: 'running', description: 'Build', name: 'build' },
    ],
    session_crons: [],
  })
  expect(state()).toMatchObject({
    state: 'pending',
    detail: 'Run the tests',
    tasks: 4,
    bg: { agents: 2, workflows: 1, shells: 1, monitors: 0, other: 0, wakes: 0 },
  })

  // The task's notification starts the next turn.
  await $.turn.start({ text: '', turnId: 't2' })
  expect(state()).toMatchObject({ state: 'working', tasks: 0, bg: null })
})

test('the Stop event may come before the end of the turn', async ($, on) => {
  const state = engine(on)
  await $.turn.start({ text: 'wake me later', turnId: 't1' })
  await $.classic.Stop({ stop_hook_active: false, background_tasks: [], session_crons: [{ id: 'c1', schedule: '0 9 * * *', recurring: false, prompt: 'Check the deploy' }] })
  expect(state().state).toBe('working')
  await $.turn.complete({ turnId: 't1', reason: 'answer', answer: 'Scheduled.', durationMs: 0, isAborted: false })
  expect(state()).toMatchObject({ state: 'pending', detail: 'Check the deploy', tasks: 1 })
})

test('a question comes before background work, and nothing left means done', async ($, on) => {
  const state = engine(on)
  await $.turn.start({ text: 'go', turnId: 't1' })
  await $.turn.complete({ turnId: 't1', reason: 'answer', answer: 'Which one?', durationMs: 0, isAborted: false })
  await $.classic.Stop({ stop_hook_active: false, background_tasks: [{ id: 'b1', type: 'shell', status: 'running', description: 'Build' }], session_crons: [] })
  expect(state().state).toBe('waiting')

  await $.turn.start({ text: 'the first', turnId: 't2' })
  await $.turn.complete({ turnId: 't2', reason: 'answer', answer: 'Done.', durationMs: 0, isAborted: false })
  await $.classic.Stop({ stop_hook_active: false, background_tasks: [], session_crons: [] })
  expect(state().state).toBe('idle')
})

test('an API error shows as failed, and subagents are counted', async ($, on) => {
  const state = engine(on)
  await $.turn.start({ text: 'go', turnId: 't1' })
  await $.turn.start({ text: 'explore', turnId: 's1', agentId: 'a1' })
  expect(state().agents).toBe(1)
  await $.turn.complete({ turnId: 's1', agentId: 'a1', reason: 'answer', answer: 'found', durationMs: 0, isAborted: false })
  expect(state().agents).toBe(0)
  await $.turn.complete({ turnId: 't1', reason: 'error', answer: '', durationMs: 0, isAborted: false })
  expect(state().state).toBe('failed')
})

test('an idle session\'s old reading does not undo a newer one', async ($, on) => {
  const path = '/home/test/.cache/claudbar/usage.json'
  const week = '2099-01-07T12:00:00.000Z'
  const limit = (percentUsed: number, resetsAt = week) => ({ kind: 'seven_day', percentUsed, resetsAt })
  // This session's last response was hours ago.
  const { files } = engine(on, [limit(6)])
  const saved = () => JSON.parse(files.get(path) ?? '{}').limits[0].percent
  const measure = (rateLimits: ReturnType<typeof limit>[]) =>
    $.session.measure({ changed: ['rateLimits'], rateLimits } as unknown as Parameters<typeof $.session.measure>[0])
  on('session.measure', (_, e) => ({ changed: e.changed }))
  on('session.start', () => ({ cwd: '/work/project' }))
  // Another session already saved a newer reading.
  files.set(path, JSON.stringify({ at: 0, limits: [{ kind: 'seven_day', percent: 9, resetsAt: week }] }))

  await $.session.start({ source: 'resume' } as unknown as Parameters<typeof $.session.start>[0])
  expect(saved()).toBe(9)
  await measure([limit(6)])
  expect(saved()).toBe(9)
  // Its next response is the latest reading.
  await measure([limit(10)])
  expect(saved()).toBe(10)
  // A limit reset by hand: usage drops in the same window.
  await measure([limit(0)])
  expect(saved()).toBe(0)
  // The window reset: usage starts over.
  await measure([limit(1, '2099-01-14T12:00:00.000Z')])
  expect(saved()).toBe(1)
})

test('a reading after a reset without a reset time replaces the old window', async ($, on) => {
  const { files } = engine(on)
  const path = '/home/test/.cache/claudbar/usage.json'
  const measure = (rateLimits: { kind: string; percentUsed: number; resetsAt?: string }[]) =>
    $.session.measure({ changed: ['rateLimits'], rateLimits } as unknown as Parameters<typeof $.session.measure>[0])
  on('session.measure', (_, e) => ({ changed: e.changed }))

  await measure([{ kind: 'seven_day', percentUsed: 60, resetsAt: '2099-01-07T12:00:00.000Z' }])
  await measure([{ kind: 'seven_day', percentUsed: 0 }])
  expect(JSON.parse(files.get(path) ?? '{}').limits).toEqual([{ kind: 'seven_day', percent: 0, resetsAt: null }])
})

test('output speed counts only the time the model spends streaming, summed over the turn', async ($, on) => {
  const state = engine(on)
  // Each response: 2 s until its first piece, then `ms` streaming `tokens` output tokens.
  const steps = [
    { tokens: 100, ms: 1000 },
    { tokens: 300, ms: 3000 },
  ]
  on('turn.step', async function* (_, e) {
    const { tokens, ms } = steps[e.index]!
    await state.clock.advance(2000)
    yield { kind: 'text', index: 0, text: 'Hi' }
    await state.clock.advance(ms)
    const usage = { model: 'claude-test', input_tokens: 1, output_tokens: tokens, cache_read_input_tokens: 0, cache_creation_input_tokens: 0 }
    yield { kind: 'stop', stopReason: 'end_turn', usage }
    return { turnId: e.turnId, index: e.index, answer: 'Hi', toolUses: [], stopReason: 'end_turn', usage }
  })
  const step = async (index: number) => {
    for await (const _ of $.turn.step({ turnId: 't1', index, model: 'claude-test', messageCount: 1 })) void _
  }
  await $.turn.start({ text: 'go', turnId: 't1' })
  await step(0)
  expect(state()).toMatchObject({ tps: 100, tpsWall: 33, tpsTokens: 100 })
  await step(1)
  expect(state()).toMatchObject({ tps: 100, tpsWall: 50, tpsTokens: 400 })
  // A subagent's responses leave the main loop's figure alone.
  await $.turn.start({ text: 'look', turnId: 's1', agentId: 'a1' })
  for await (const _ of $.turn.step({ turnId: 's1', index: 0, model: 'claude-test', messageCount: 1, agentId: 'a1' })) void _
  expect(state().tpsTokens).toBe(400)
  // The next turn starts counting again.
  await $.turn.start({ text: 'again', turnId: 't2' })
  steps[0] = { tokens: 50, ms: 1000 }
  for await (const _ of $.turn.step({ turnId: 't2', index: 0, model: 'claude-test', messageCount: 1 })) void _
  expect(state()).toMatchObject({ tps: 50, tpsTokens: 50 })
})

test("a workflow's agents are counted apart from subagents, while the workflow runs", async ($, on) => {
  const state = engine(on)
  let n = 0
  on('agent.spawn', () => ({ model: 'claude-test', agentId: `w${++n}` }))
  const spawn = (agentIndex: number) =>
    $.agent.spawn({ tool_use_id: 'call1', prompt: 'review', description: '', workflow: { runId: 'wf_1', agentIndex } } as never)
  await $.turn.start({ text: 'run the workflow', turnId: 't1' })
  // The agent's turn may start before its spawn settles.
  await $.turn.start({ text: 'review', turnId: 'a', agentId: 'w1' })
  await spawn(1)
  await spawn(2)
  await $.turn.start({ text: 'review', turnId: 'b', agentId: 'w2' })
  await $.turn.start({ text: 'explore', turnId: 's', agentId: 'sub1' })
  expect(state()).toMatchObject({ agents: 1, wfAgents: 2 })

  await $.turn.complete({ turnId: 't1', reason: 'answer', answer: 'Started.', durationMs: 0, isAborted: false })
  const running = { type: 'workflow', status: 'running', description: 'Review', name: 'review' }
  await $.classic.Stop({ stop_hook_active: false, background_tasks: [{ id: 'b1', ...running }], session_crons: [] })
  expect(state()).toMatchObject({ state: 'pending', bg: { workflows: 1 }, wfAgents: 2 })

  // A new main turn keeps the workflow's agents, which the agent list does not name.
  await $.turn.start({ text: '', turnId: 't2' })
  expect(state()).toMatchObject({ wfAgents: 2 })
  await $.turn.complete({ turnId: 'a', agentId: 'w1', reason: 'answer', answer: '', durationMs: 0, isAborted: false })
  expect(state()).toMatchObject({ wfAgents: 1 })

  // The workflow is over: an agent that never reported its end goes with it.
  await $.turn.complete({ turnId: 't2', reason: 'answer', answer: 'Done.', durationMs: 0, isAborted: false })
  await $.classic.Stop({ stop_hook_active: false, background_tasks: [], session_crons: [] })
  expect(state()).toMatchObject({ state: 'idle', wfAgents: 0 })
})

test('the folder buttons follow the repository of the files edited and a shell cd', async ($, on) => {
  place = '/work'
  const state = engine(on)
  on('fs.exists', (_, e) => ({ value: e.path === '/work/app/.git' || e.path === '/work/lib/.git' }))
  on('tool.call', () => ({ result: 'ok' }))
  await $.turn.start({ text: 'fix it', turnId: 't1' })
  expect(state()).toMatchObject({ cwd: '/work', project: 'work' })

  // Reading a file elsewhere moves nothing; editing one inside a repository moves to its root.
  await $.tool.call({ tool: 'Read', tool_use_id: 'u1', file_path: '/work/lib/notes.md' })
  expect(state().cwd).toBe('/work')
  await $.tool.call({ tool: 'Edit', tool_use_id: 'u2', file_path: '/work/app/src/main.ts', old_string: 'a', new_string: 'b' })
  expect(state()).toMatchObject({ cwd: '/work/app', project: 'app' })

  // A shell cd into another project follows it, read from the command itself.
  await $.tool.call({ tool: 'Bash', tool_use_id: 'u3', command: 'cd "/work/lib/src" && make' })
  expect(state()).toMatchObject({ cwd: '/work/lib', project: 'lib' })

  // A shell sent back to the general folder keeps the project.
  place = '/work'
  await $.tool.call({ tool: 'Bash', tool_use_id: 'u4', command: 'ls' })
  expect(state().cwd).toBe('/work/lib')
  await $.tool.call({ tool: 'Bash', tool_use_id: 'u5', command: 'cd ~/notes; ls' })
  expect(state().cwd).toBe('/home/test/notes')
  place = '/work/project'
})

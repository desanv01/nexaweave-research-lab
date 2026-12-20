import service from './index'

/**
 * 生成本体（上传文档和模拟需求）
 * @param {Object} data - 包含files, simulation_requirement, project_name等
 * @returns {Promise}
 */
export function generateOntology(formData) {
  return service({
    url: '/api/graph/ontology/generate',
    method: 'post',
    data: formData,
    headers: {
      'Content-Type': 'multipart/form-data'
    }
  })
}

/**
 * 构建图谱
 * @param {Object} data - 包含project_id, graph_name等
 * @returns {Promise}
 */
export function buildGraph(data) {
  return service({
    url: '/api/graph/build',
    method: 'post',
    data
  })
}

/**
 * 查询任务状态
 * @param {String} taskId - 任务ID
 * @returns {Promise}
 */
export function getTaskStatus(taskId) {
  return service({
    url: `/api/graph/task/${taskId}`,
    method: 'get'
  })
}

/**
 * 获取图谱数据
 * @param {String} graphId - 图谱ID
 * @returns {Promise}
 */
export function getGraphData(graphId) {
  return service({
    url: `/api/graph/data/${graphId}`,
    method: 'get'
  })
}

/**
 * 获取项目信息
 * @param {String} projectId - 项目ID
 * @returns {Promise}
 */
export function getProject(projectId) {
  return service({
    url: `/api/graph/project/${projectId}`,
    method: 'get'
  })
}

// Graph identity is read from the project envelope, never inferred from the
// last graph that happened to render. A retained draft is not a published graph.
const validId = value => typeof value === 'string' && /^[A-Za-z0-9_-]{1,256}$/.test(value)
const nullableId = value => value === null || validId(value)
const count = value => Number.isSafeInteger(value) && value >= 0
const sha = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)
const phases = ['planned', 'creating_graph', 'graph_created', 'setting_ontology', 'initialized', 'creating_batch', 'draft', 'adding', 'processing', 'verified']
function requireGraph(ok) {
  if (!ok) throw new Error('invalid_graph_receipt')
}

export function graphSnapshot(reply, projectId) {
  const project = reply?.data, state = reply?.graph_recovery
  requireGraph(reply?.success === true && validId(projectId) && project?.project_id === projectId &&
    ['created', 'ontology_generated', 'graph_building', 'graph_completed', 'failed'].includes(project.status) &&
    count(state?.generation) && state.graph_id === project.graph_id && nullableId(state.graph_id) &&
    nullableId(state.draft_id) && nullableId(state.operation_id) && nullableId(state.batch_id) &&
    nullableId(project.graph_build_task_id) && Array.isArray(state.history))
  if (state.draft_id) {
    requireGraph(validId(state.operation_id) && phases.includes(state.phase) && count(state.verified) &&
      count(state.expected) && state.expected > 0 && state.verified <= state.expected)
  } else {
    requireGraph(state.phase === null && state.verified === null && state.expected === null &&
      state.operation_id === project.zep_batch_operation_id && state.batch_id === project.zep_batch_id)
  }
  if (project.status === 'graph_completed') requireGraph(state.graph_id && !state.draft_id)
  const history = state.history.map(item => {
    requireGraph(count(item.generation) && item.generation <= state.generation && validId(item.graph_id) &&
      typeof item.draft === 'boolean' && typeof item.deleted === 'boolean')
    return Object.freeze({ ...item })
  })
  const pin = JSON.stringify([projectId, state.generation, state.graph_id, state.draft_id, state.operation_id,
    state.batch_id, state.phase, state.verified, state.expected, project.graph_build_task_id, project.status, project.updated_at])
  return Object.freeze({ project: Object.freeze({ ...project }), state: Object.freeze({ ...state, history: Object.freeze(history) }), pin })
}

export function graphEvidence(reply, snapshot) {
  const value = reply?.data, state = snapshot.state
  requireGraph(reply?.success === true && value?.generation === state.generation && validId(value.operation_id) &&
    value.operation_id === state.operation_id && value.graph_id === (state.draft_id || state.graph_id) &&
    validId(value.batch_id) && (!state.batch_id || state.batch_id === value.batch_id) &&
    ['draft', 'queued', 'processing', 'succeeded'].includes(value.phase) &&
    [value.expected, value.verified, value.unconfirmed, value.unsent].every(count) && value.expected > 0 &&
    (state.expected === null || state.expected === value.expected) && value.verified >= (state.verified ?? 0) &&
    value.verified + value.unconfirmed + value.unsent === value.expected &&
    (value.phase === 'draft' || value.verified === value.expected) &&
    Array.isArray(value.receipts) && value.receipts.length === value.verified)
  const items = new Set(), episodes = new Set()
  const receipts = value.receipts.map((row, index) => {
    requireGraph(row?.chunk_index === index && row.mirofish_operation_id === state.operation_id &&
      sha(row.chunk_sha256) && validId(row.item_id) && validId(row.episode_uuid) &&
      !items.has(row.item_id) && !episodes.has(row.episode_uuid))
    items.add(row.item_id); episodes.add(row.episode_uuid)
    return Object.freeze({ ...row })
  })
  return Object.freeze({ ...value, receipts: Object.freeze(receipts) })
}

function graphPayload(snapshot, action) {
  const { project, state } = snapshot
  if (action === 'build') return Object.freeze({ project_id: project.project_id })
  const reviewed = action === 'replace' || action === 'reset'
  const operation_id = reviewed ? globalThis.crypto.randomUUID() : state.operation_id
  requireGraph(validId(operation_id) && (!reviewed || operation_id !== state.operation_id))
  return Object.freeze({
    ...(action === 'reset' ? {} : { project_id: project.project_id, action }),
    operation_id, expected_generation: state.generation, expected_graph_id: state.graph_id, expected_draft_id: state.draft_id,
  })
}

function accepted(reply, review) {
  const data = reply?.data, { action, payload, snapshot } = review
  const { project, state } = snapshot
  requireGraph(reply?.success === true && data)
  if (action === 'reset' || action === 'replace') {
    requireGraph(data.mode === action && data.operation_id === payload.operation_id && sha(data.fingerprint) &&
      data.previous_graph_id === state.graph_id && data.previous_draft_id === state.draft_id &&
      data.expected_generation === state.generation && data.generation === state.generation + 1)
    if (action === 'reset') {
      requireGraph(data.retained === true && data.graph_id === null && data.state === 'completed')
      return
    }
    requireGraph(data.graph_id === data.draft_id && data.graph_id !== state.graph_id &&
      data.graph_id !== state.draft_id && validId(data.batch_operation_id))
  } else {
    requireGraph(data.generation === state.generation + (action === 'build' ? 1 : 0))
    if (data.reused === true) {
      requireGraph(data.project_id === project.project_id && nullableId(data.graph_id) &&
        (data.state === 'running' && validId(data.task_id) ||
          data.state === 'completed' && validId(data.graph_id) && nullableId(data.task_id)))
      if (action === 'recover') requireGraph(data.state === 'completed' &&
        data.graph_id === (state.draft_id || state.graph_id))
      // A running replacement can still carry the old graph ID. Only the
      // following project read can promote a completed, published graph.
      return
    }
    if (action === 'build') requireGraph(data.resumed === false && validId(data.operation_id))
    if (action === 'recover') requireGraph(data.resumed === true && data.operation_id === state.operation_id &&
      data.draft_id === (state.draft_id || state.graph_id))
  }
  requireGraph(data.project_id === project.project_id && validId(data.task_id) && validId(data.draft_id))
}

const submissions = new Map()
export function createGraphRecovery(publish, api = { getProject, getTaskStatus, getGraphData, buildGraph,
  reset: (id, data) => service({ url: '/api/graph/project/' + id + '/reset', method: 'post', data }) }) {
  let projectId, epoch = 0, timer, snapshot, evidence, review, active, pending, notice, progress, graph, stale, last
  const send = () => {
    const s = snapshot?.state, p = snapshot?.project
    const interrupted = p && ['failed', 'graph_building'].includes(p.status)
    const blocked = !s || pending || active || stale || submissions.has(snapshot.pin)
    const beforeBatch = s?.draft_id && ['planned', 'creating_graph', 'graph_created', 'initialized'].includes(s.phase)
    const canVerify = !!(s?.operation_id && (s.draft_id || s.graph_id) && !pending && !active && !stale &&
      !beforeBatch && s.phase !== 'setting_ontology')
    const verified = evidence && !evidence.unconfirmed &&
      (evidence.phase !== 'draft' || ['draft', 'adding', 'creating_batch'].includes(s?.phase))
    const initial = p?.status === 'ontology_generated' && s.generation === 0 && !s.graph_id && !s.draft_id &&
      !s.operation_id && !s.batch_id && !p.graph_build_task_id && !s.history.length
    last = { snapshot, evidence, review, pending, active, progress, graph, notice, stale, canVerify,
      canBuild: !!(!blocked && initial), canRecover: !!(!blocked && interrupted &&
        (beforeBatch || (canVerify && verified))),
      canReplace: !!(!blocked && !initial && p.ontology),
      canReset: !!(!blocked && (s.graph_id || s.draft_id || interrupted)),
      uncertain: submissions.get(snapshot?.pin) || null }
    publish(last)
  }
  const stop = () => { clearTimeout(timer); epoch++ }
  const current = life => life === epoch
  async function read() {
    const id = projectId
    requireGraph(validId(id))
    return graphSnapshot(await api.getProject(id), id)
  }
  async function refresh(ack, checked) {
    if (pending) return
    stop()
    const life = epoch
    pending = true; review = null; evidence = null; notice = 'checking'
    send()
    try {
      const next = checked || await read()
      if (!current(life)) return
      if (ack) {
        requireGraph(next.state.generation === ack.generation)
        if (ack.mode === 'reset') requireGraph(!next.state.graph_id && !next.state.draft_id)
        else {
          requireGraph(next.project.graph_build_task_id === ack.task_id)
          if (ack.draft_id) requireGraph((next.state.draft_id || next.state.graph_id) === ack.draft_id)
          if (ack.draft_id) requireGraph(next.state.operation_id ===
            (ack.mode === 'replace' ? ack.batch_operation_id : ack.operation_id))
          if (ack.state === 'completed') requireGraph(next.project.status === 'graph_completed' &&
            next.state.graph_id === ack.graph_id)
          if (ack.state === 'running' && ack.graph_id && next.project.status === 'graph_completed') {
            requireGraph(next.state.graph_id !== ack.graph_id)
          }
        }
      }
      if (next.state.graph_id !== snapshot?.state.graph_id) graph = null
      if (snapshot && next.pin !== snapshot.pin) submissions.delete(snapshot.pin)
      snapshot = next; stale = false; progress = null
      const { project, state } = next
      active = project.status === 'graph_building' && !!project.graph_build_task_id
      notice = active ? 'running' : project.status === 'graph_completed' ? 'completed'
        : project.status === 'failed' || state.draft_id ? 'interrupted' : 'waiting'
      if (state.graph_id) {
        try {
          const result = await api.getGraphData(state.graph_id)
          if (!current(life)) return
          requireGraph(result?.success === true && result.data?.graph_id === state.graph_id)
          graph = result.data
        } catch { if (current(life) && !active) notice = 'graphUnavailable' }
      }
    } catch {
      if (current(life)) { stale = true; active = false; notice = 'stale' }
    } finally {
      if (current(life)) {
        pending = false; send()
        if (active) void poll(life, snapshot.project.graph_build_task_id)
      }
    }
  }
  async function poll(life, taskId) {
    try {
      const result = await api.getTaskStatus(taskId)
      if (!current(life)) return
      const task = result?.data
      requireGraph(result?.success === true && task?.task_id === taskId)
      if (task.status === 'completed' || task.status === 'failed') {
        if (task.status === 'completed') requireGraph(task.result?.project_id === projectId &&
          task.result.graph_id === (snapshot.state.draft_id || snapshot.state.graph_id))
        // Read the authoritative project once. A retained task alone never publishes a graph.
        return refreshAfterTask(life, taskId, task.status)
      }
      requireGraph(['pending', 'processing'].includes(task.status))
      progress = Math.min(100, Math.max(0, Number(task.progress) || 0))
      send()
      timer = setTimeout(() => poll(life, taskId), 2000)
    } catch (error) {
      if (!current(life)) return
      if (error?.response?.status === 404) return refreshAfterTask(life, taskId, 'missing')
      active = false; stale = true; notice = 'stale'; send()
    }
  }
  async function refreshAfterTask(life, taskId, status) {
    try {
      const next = await read()
      if (!current(life)) return
      requireGraph(next.project.graph_build_task_id === taskId)
      if (status === 'completed') requireGraph(next.project.status === 'graph_completed' &&
        next.state.generation === snapshot.state.generation &&
        next.state.operation_id === snapshot.state.operation_id &&
        next.state.graph_id === (snapshot.state.draft_id || snapshot.state.graph_id))
      if (next.project.status === 'graph_building') {
        requireGraph(status !== 'completed' && next.pin === snapshot.pin)
        active = false; notice = 'interrupted'; send()
        return
      }
      await refresh(null, next)
    } catch {
      if (current(life)) { active = false; stale = true; notice = 'stale'; send() }
    }
  }
  async function verify() {
    if (!last.canVerify || review) return
    const life = epoch, original = snapshot
    pending = true; evidence = null; notice = 'checking'; send()
    try {
      const reply = await api.buildGraph(graphPayload(original, 'verify'))
      if (!current(life)) return
      const proof = graphEvidence(reply, original)
      const fresh = await read()
      if (!current(life)) return
      requireGraph(fresh.pin === original.pin)
      evidence = proof
      notice = proof.unconfirmed || (proof.phase === 'draft' &&
        !['draft', 'adding', 'creating_batch'].includes(original.state.phase)) ? 'blocked' : 'verified'
    } catch {
      if (current(life)) { stale = true; notice = 'verifyFailed' }
    } finally { if (current(life)) { pending = false; send() } }
  }
  function propose(action) {
    if (review || !['build', 'recover', 'replace', 'reset'].includes(action) ||
      !({ build: last.canBuild, recover: last.canRecover, replace: last.canReplace, reset: last.canReset })[action]) return
    try {
      review = Object.freeze({ action, snapshot, payload: graphPayload(snapshot, action) })
      notice = 'review'
    } catch { notice = 'stale'; stale = true }
    send()
  }
  async function confirm() {
    if (!review || pending || active || stale || submissions.has(review.snapshot.pin)) return
    const life = epoch, intent = review
    pending = true; review = null; notice = 'checking'; send()
    let sent = false
    try {
      const fresh = await read()
      if (!current(life)) return
      requireGraph(fresh.pin === intent.snapshot.pin && !submissions.has(fresh.pin))
      submissions.set(fresh.pin, intent.payload.operation_id || projectId)
      sent = true
      const result = await (intent.action === 'reset' ? api.reset(projectId, intent.payload) : api.buildGraph(intent.payload))
      if (!current(life)) return
      accepted(result, intent)
      pending = false
      await refresh(result.data)
    } catch (err) {
      if (!current(life)) return
      const refused = err?.response?.status === 409
      if (sent && refused) submissions.delete(intent.snapshot.pin)
      stale = true; pending = false
      notice = sent && !refused ? 'lost' : 'stale'
      send()
    }
  }
  return {
    open(id) {
      stop(); projectId = id; snapshot = evidence = review = graph = progress = null
      active = pending = stale = false
      return refresh()
    },
    refresh: () => refresh(), verify, propose, confirm,
    dismiss() { if (!pending && review) { review = null; notice = 'dismissed'; send() } },
    dispose: stop,
  }
}

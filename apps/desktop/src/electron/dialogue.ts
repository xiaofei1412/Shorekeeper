import {
  isAssetId, maxDialogueCharacters, speechLength, speechText,
  type DialogueEvent, type DialogueHistory, type DialogueSubmission, type DialogueUpdate,
} from '../shared.js'
import { authenticatedConnection, json, readResponse, record, requestLoopback, WorkbenchError } from './api.js'

// Electron main uses Node's WebSocket, whose constructor accepts request headers without a browser Origin.
const LocalWebSocket = WebSocket as unknown as new (
  url: string, options: { headers: { Authorization: string } },
) => WebSocket

const pageSize = 20
const requestTimeout = 2_500
const maxStreamCharacters = 1024 * 1024
const invalidData = '后端返回的聊天数据无效。'
const unknownSubmission = '尚未确认消息是否已接收。请重试确认这条消息。'
const disconnectMessage = '回答连接已断开。可以续接当前回答或请求停止。'

type Connection = Awaited<ReturnType<typeof authenticatedConnection>>
type ActiveReply = {
  update: DialogueUpdate
  scopeId: string
  eventId: string
  responseId?: string
  segmentId?: string
  retries: number
  cleanup?: () => void
  retryTimer?: ReturnType<typeof setTimeout>
}

function isSequence(value: unknown, minimum: number): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum
}

function validScope(value: unknown): value is string {
  return typeof value === 'string' && value.startsWith('desktop:') && isAssetId(value.slice(8))
}

function historyEvent(value: unknown, scope: string): DialogueEvent {
  const data = record(value)
  const { event_id: eventId, scope_seq: scopeSeq, reply_to_event_id: replyToEventId, role, status, parts } = data
  if (!isAssetId(eventId) || !isSequence(scopeSeq, 1) || data.scope_id !== scope ||
      (role !== 'user' && role !== 'assistant') ||
      (replyToEventId !== null && !isAssetId(replyToEventId)) ||
      (role === 'user') !== (replyToEventId === null) ||
      (status !== 'queued' && status !== 'running' && status !== 'cancelling' &&
       status !== 'succeeded' && status !== 'cancelled' && status !== 'failed') ||
      !Array.isArray(parts) || parts.length !== 1) throw new WorkbenchError(invalidData)
  const part = record(parts[0])
  if (part.type !== 'text' || typeof part.text !== 'string') throw new WorkbenchError(invalidData)
  return { eventId, scopeSeq, replyToEventId, role, text: part.text, jobStatus: status }
}

function rejection(status: number) {
  switch (status) {
    case 401: return '本机会话鉴权失败。请核对工作台与后端使用的令牌文件。'
    case 403: return '工作台无法访问此本机会话。'
    case 404: return '本地服务找不到此聊天接口或任务。'
    case 409: return '此消息的提交标识已用于另一条消息。'
    case 422: return '本地服务拒绝了聊天参数。'
    case 429: return '聊天队列已满。请稍后重试。'
    case 503: return '本地聊天或主模型未就绪。请查看主模型状态。'
    default: return '本地聊天服务响应异常。'
  }
}

function failure(error: unknown) {
  const data = record(error)
  const details = data.details
  const reason = details === undefined ? undefined : record(details).reason
  if (reason === 'CANCEL_UNCONFIRMED') return '主模型未确认停止。请查看主模型状态。'
  if (reason === 'RESTARTED') return '核心服务在回答完成前重启。'
  switch (data.code) {
    case 'BUDGET_EXCEEDED': return '这条消息超出了主模型可用的上下文。'
    case 'INVALID_ARGUMENT': return '主模型无法处理这条消息。'
    case 'DEPENDENCY_UNAVAILABLE': return '主模型暂不可用。'
    case 'TIMEOUT': return '主模型回答超时。'
    default: return '主模型未能完成回答。'
  }
}

export class DialogueClient {
  private readonly lifetime = new AbortController()
  private scopeId?: string
  private active?: ActiveReply
  private submitting = false

  constructor(
    private readonly configFile: string | undefined,
    private readonly notify: (update: DialogueUpdate) => void,
  ) {}

  private bindScope(scope: string) {
    if (this.scopeId !== undefined && this.scopeId !== scope) {
      throw new WorkbenchError('本地会话已变化。重新打开工作台以读取新会话。')
    }
    this.scopeId = scope
  }

  private request(connection: Connection, path: string, method: 'GET' | 'POST', body?: string) {
    return requestLoopback(connection, path, method, 'application/json',
      AbortSignal.any([this.lifetime.signal, AbortSignal.timeout(requestTimeout)]), body)
  }

  async history(afterSeq: unknown): Promise<DialogueHistory> {
    if (!isSequence(afterSeq, 0)) throw new WorkbenchError('聊天历史游标无效。')
    const connection = await authenticatedConnection(this.configFile)
    return await this.readHistory(connection, afterSeq, pageSize)
  }

  private async readHistory(connection: Connection, afterSeq: number, limit: number): Promise<DialogueHistory> {
    const query = new URLSearchParams({ after_seq: String(afterSeq), limit: String(limit) })
    if (this.scopeId !== undefined) query.set('scope_id', this.scopeId)
    try {
      const response = await this.request(connection, `/api/v1/events?${query}`, 'GET')
      if (response.statusCode !== 200) {
        response.destroy()
        throw new WorkbenchError(rejection(response.statusCode ?? 0))
      }
      const data = json(await readResponse(response, 'application/json', 8 * 1024 * 1024))
      const scope = data.scope_id
      if (!validScope(scope) || !Array.isArray(data.events) || data.events.length > limit) {
        throw new WorkbenchError(invalidData)
      }
      let nextSeq = afterSeq
      const ids = new Set<string>()
      const events = data.events.map(value => {
        const event = historyEvent(value, scope)
        if (event.scopeSeq <= nextSeq || ids.has(event.eventId)) throw new WorkbenchError(invalidData)
        ids.add(event.eventId)
        nextSeq = event.scopeSeq
        return event
      })
      if (nextSeq !== data.next_seq) throw new WorkbenchError(invalidData)
      this.bindScope(scope)
      return { events, nextSeq, hasMore: events.length === limit }
    } catch (error) {
      if (error instanceof WorkbenchError) throw error
      throw new WorkbenchError('无法读取聊天历史。请检查本地服务后重试。')
    }
  }

  async submit(input: unknown, key: unknown): Promise<DialogueSubmission> {
    const text = typeof input === 'string' ? speechText(input) : ''
    if (!text || !text.isWellFormed() || speechLength(text) > maxDialogueCharacters || !isAssetId(key)) {
      throw new WorkbenchError('聊天文字或提交标识无效。')
    }
    if (this.submitting || this.active) throw new WorkbenchError('请等待本窗口当前的回答结束。')

    this.submitting = true
    try {
      const connection = await authenticatedConnection(this.configFile)
      // Bind the visible conversation before sending text, including after a token rotation.
      await this.readHistory(connection, Number.MAX_SAFE_INTEGER, 1)
      try {
        const response = await this.request(connection, '/api/v1/events', 'POST',
          JSON.stringify({ text, idempotency_key: key }))
        const status = response.statusCode ?? 0
        if (status !== 202) {
          response.destroy()
          return [401, 403, 404, 409, 422, 429, 503].includes(status)
            ? { status: 'rejected', message: rejection(status) }
            : { status: 'unknown', message: unknownSubmission }
        }
        const data = json(await readResponse(response, 'application/json', 64 * 1024))
        const { job_id: jobId, event_id: eventId, scope_seq: scopeSeq, scope_id: scopeId,
          response_id: responseId, segment_id: segmentId } = data
        if (!isAssetId(jobId) || !isAssetId(eventId) || !isSequence(scopeSeq, 1) || !validScope(scopeId)) {
          throw new WorkbenchError(invalidData)
        }
        this.bindScope(scopeId)
        this.lifetime.signal.throwIfAborted()
        this.active = {
          update: { jobId, seq: 0, status: 'queued', text: '' }, scopeId, eventId, retries: 0,
          responseId: isAssetId(responseId) ? responseId : undefined,
          segmentId: isAssetId(segmentId) ? segmentId : undefined,
        }
        return { status: 'accepted', jobId, eventId, scopeSeq }
      } catch {
        return { status: 'unknown', message: unknownSubmission }
      }
    } finally {
      this.submitting = false
    }
  }

  private current(jobId: unknown) {
    if (!isAssetId(jobId) || this.active?.update.jobId !== jobId) {
      throw new WorkbenchError('聊天任务不属于此窗口的当前回答。')
    }
    return this.active
  }

  async watch(jobId: unknown) {
    const job = this.current(jobId)
    if (job.cleanup || job.retryTimer) return
    job.retries = 0
    this.connect(job)
  }

  async cancel(jobId: unknown) {
    const job = this.current(jobId)
    const connection = await authenticatedConnection(this.configFile)
    if (this.active !== job) return
    try {
      const response = await this.request(connection, `/api/v1/jobs/${job.update.jobId}/cancel`, 'POST')
      if (response.statusCode !== 200) {
        response.destroy()
        throw new WorkbenchError(rejection(response.statusCode ?? 0))
      }
      const data = json(await readResponse(response, 'application/json', 64 * 1024))
      if (data.job_id !== jobId || !['cancelling', 'cancelled', 'succeeded', 'failed'].includes(String(data.status))) {
        throw new WorkbenchError(invalidData)
      }
    } catch (error) {
      if (this.active !== job) return
      if (error instanceof WorkbenchError) throw error
      throw new WorkbenchError('停止请求的结果尚未确认。可通过回答状态确认或再次请求停止。')
    }
    if (this.active === job) await this.watch(jobId)
  }

  private connect(job: ActiveReply) {
    const listeners = new AbortController()
    let socket: WebSocket | undefined
    const timeout = setTimeout(() => this.reconnect(job), requestTimeout)
    job.cleanup = () => {
      clearTimeout(timeout)
      listeners.abort()
      socket?.close()
      job.cleanup = undefined
    }
    void authenticatedConnection(this.configFile).then(({ port, token }) => {
      if (listeners.signal.aborted) return
      const { jobId, seq } = job.update
      const url = `ws://127.0.0.1:${port}/api/v1/stream?job_id=${jobId}&after_seq=${seq}`
      socket = new LocalWebSocket(url, { headers: { Authorization: `Bearer ${token}` } })
      const options = { signal: listeners.signal }
      socket.addEventListener('open', () => {
        clearTimeout(timeout)
        this.notify(job.update)
      }, options)
      socket.addEventListener('message', event => {
        try {
          this.consume(job, event.data)
        } catch {
          this.reconnect(job)
        }
      }, options)
      socket.addEventListener('error', () => this.reconnect(job), options)
      socket.addEventListener('close', () => this.reconnect(job), options)
    }).catch(() => {
      if (!listeners.signal.aborted) this.reconnect(job)
    })
  }

  private consume(job: ActiveReply, raw: unknown) {
    if (this.active !== job) return
    if (typeof raw !== 'string' || raw.length > maxStreamCharacters * 6) throw new WorkbenchError(invalidData)
    const frame = record(JSON.parse(raw))
    if (frame.job_id !== job.update.jobId || (isSequence(frame.seq, 1) && frame.seq <= job.update.seq)) return
    if (!isSequence(frame.seq, 1) || frame.seq !== job.update.seq + 1 ||
        frame.scope_id !== job.scopeId || frame.reply_to_event_id !== job.eventId) throw new WorkbenchError(invalidData)

    const update: DialogueUpdate = { ...job.update, seq: frame.seq }
    switch (frame.type) {
      case 'queued':
      case 'running':
      case 'cancelling':
        update.status = frame.type
        break
      case 'started':
        update.status = 'running'
        break
      case 'text_delta':
        if (typeof frame.text !== 'string' || update.text.length + frame.text.length > maxStreamCharacters) {
          throw new WorkbenchError(invalidData)
        }
        update.status = 'running'
        update.text += frame.text
        break
      case 'completed':
        if (!isAssetId(frame.event_id) || !isSequence(frame.scope_seq, 1) ||
            typeof frame.text !== 'string' || !frame.text.trim() || frame.text !== update.text) {
          throw new WorkbenchError(invalidData)
        }
        update.status = 'completed'
        update.replyEventId = frame.event_id
        update.replyScopeSeq = frame.scope_seq
        // The existing text path also accepts older responses without speech association.
        if (job.responseId && job.segmentId &&
            frame.response_id === job.responseId && frame.segment_id === job.segmentId) {
          update.responseId = job.responseId
          update.segmentId = job.segmentId
        }
        break
      case 'failed':
        update.message = failure(frame.error)
        update.status = 'failed'
        update.text = ''
        break
      case 'cancelled':
        update.status = 'cancelled'
        update.text = ''
        break
      default: throw new WorkbenchError(invalidData)
    }
    job.update = update
    job.retries = 0
    if (update.status === 'completed' || update.status === 'cancelled' || update.status === 'failed') {
      this.release()
    }
    this.notify(update)
  }

  private reconnect(job: ActiveReply) {
    if (this.active !== job) return
    job.cleanup?.()
    if (job.retries >= 5) {
      this.notify({ ...job.update, status: 'disconnected', message: disconnectMessage })
      return
    }
    this.notify({ ...job.update, status: 'reconnecting' })
    job.retryTimer = setTimeout(() => {
      job.retryTimer = undefined
      this.connect(job)
    }, 250 * 2 ** job.retries++)
  }

  private release() {
    const job = this.active
    this.active = undefined
    clearTimeout(job?.retryTimer)
    job?.cleanup?.()
  }

  dispose() {
    this.lifetime.abort()
    this.release()
  }
}

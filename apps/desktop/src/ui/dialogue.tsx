import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import {
  maxDialogueCharacters, speechLength, speechText,
  type DialogueEvent, type DialogueUpdate, type RuntimeStatus,
} from '../shared.js'
import type { useReadout } from './readout.js'
import { useVoiceInput } from './voice-input.js'

type Attempt = { text: string; key: string }
type Feedback = {
  status: DialogueUpdate['status'] | 'submitting' | 'unknown' | 'rejected'
  message?: string
}
type ActiveJob = DialogueUpdate & { userEventId: string; cancelRequested: boolean }

const labels: Record<Feedback['status'], string> = {
  submitting: '正在提交…',
  unknown: '发送结果未确认。',
  rejected: '消息提交失败。',
  queued: '已排队',
  running: '正在生成…',
  cancelling: '取消中…',
  completed: '回复已保存',
  cancelled: '已取消回答',
  failed: '回答失败',
  reconnecting: '正在重连回答…',
  disconnected: '回答连接已断开。',
}

function mergeEvents(current: DialogueEvent[], incoming: DialogueEvent[]) {
  const byId = new Map(current.map(event => [event.eventId, event]))
  for (const event of incoming) {
    const existing = byId.get(event.eventId)
    // An in-flight history read can predate a terminal frame we've already processed.
    if (existing && ['succeeded', 'failed', 'cancelled'].includes(existing.jobStatus)) continue
    byId.set(event.eventId, event)
  }
  return Array.from(byId.values()).sort((a, b) => a.scopeSeq - b.scopeSeq)
}

export function Dialogue({ status, visible, readout }: {
  status?: RuntimeStatus
  visible: boolean
  readout: ReturnType<typeof useReadout>
}) {
  const [input, setInput] = useState('')
  const inputRevision = useRef(0)
  const voice = useVoiceInput(visible, inputRevision, transcript => {
    inputRevision.current++
    setInput(current => current ? `${current}\n${transcript}` : transcript)
  })
  const [events, setEvents] = useState<DialogueEvent[]>([])
  const [historyLoading, setHistoryLoading] = useState(false)
  const [historyError, setHistoryError] = useState('')
  const history = useRef({ cursor: 0, reading: false, refreshAgain: false })
  const timeline = useRef<HTMLDivElement>(null)
  const followLatest = useRef(true)
  const activeJob = useRef<ActiveJob | undefined>(undefined)
  const [job, setJob] = useState<ActiveJob>()
  const sending = useRef(false)
  const pending = useRef<Attempt | undefined>(undefined)
  const [retry, setRetry] = useState<Attempt>()
  const [feedback, setFeedback] = useState<Feedback>()

  const identityReady = status?.connected && status.components.identity === 'ready'
  const inference = status?.connected ? status.components.inference : undefined
  const text = speechText(input)
  const invalidText = speechLength(text) > maxDialogueCharacters || !text.isWellFormed()
  const submitting = feedback?.status === 'submitting'
  const ready = identityReady && inference === 'ready'
  const canSend = ready && !job && !submitting && !retry && !!text && !invalidText
  const draft = job?.text && !events.some(event => event.replyToEventId === job.userEventId) ? job : undefined

  const refreshHistory = useCallback(async () => {
    const feed = history.current
    if (feed.reading) {
      feed.refreshAgain = true
      return
    }
    feed.reading = true
    setHistoryLoading(true)
    setHistoryError('')
    try {
      do {
        feed.refreshAgain = false
        let hasMore: boolean
        do {
          const result = await window.workbench.getDialogueHistory(feed.cursor)
          if (!result.ok) {
            setHistoryError(result.message)
            return
          }
          const page = result.value
          if (page.events.length) setEvents(current => mergeEvents(current, page.events))
          hasMore = page.hasMore
          feed.cursor = page.nextSeq
        } while (hasMore)
      } while (feed.refreshAgain)
    } catch {
      setHistoryError('无法读取已保存的聊天。')
    } finally {
      feed.reading = false
      setHistoryLoading(false)
    }
  }, [])

  useEffect(() => {
    if (identityReady) void refreshHistory()
  }, [identityReady, refreshHistory])

  useEffect(() => {
    if (visible && followLatest.current && timeline.current) timeline.current.scrollTop = timeline.current.scrollHeight
  }, [events, job?.text, visible])

  useEffect(() => window.workbench.onDialogueUpdate(update => {
    const previous = activeJob.current
    const updateStatus = update.status
    const connectionUpdate = updateStatus === 'reconnecting' || updateStatus === 'disconnected'
    const recovering = previous?.status === 'reconnecting' || previous?.status === 'disconnected'
    const terminal = updateStatus === 'completed' || updateStatus === 'cancelled' || updateStatus === 'failed'
    if (!previous || update.jobId !== previous.jobId || update.seq < previous.seq ||
        (update.seq === previous.seq && !connectionUpdate && (!recovering || terminal))) return

    if (terminal) {
      const finalStatus = updateStatus === 'completed' ? 'succeeded' : updateStatus
      activeJob.current = undefined
      setJob(undefined)
      setFeedback({ status: updateStatus, message: update.message })
      setEvents(current => {
        const revised = current.map<DialogueEvent>(event => event.eventId === previous.userEventId
          ? { ...event, jobStatus: finalStatus } : event)
        if (updateStatus !== 'completed' || !update.replyEventId || update.replyScopeSeq === undefined) {
          return revised
        }
        return mergeEvents(revised, [{
          eventId: update.replyEventId,
          scopeSeq: update.replyScopeSeq,
          role: 'assistant',
          text: update.text,
          replyToEventId: previous.userEventId,
          jobStatus: finalStatus,
        }])
      })
      void refreshHistory()
      return
    }

    const next = { ...previous, ...update }
    activeJob.current = next
    setJob(next)
    setFeedback({ status: next.cancelRequested && !connectionUpdate ? 'cancelling' : updateStatus, message: update.message })
  }), [refreshHistory])

  async function watch(jobId: string) {
    let message: string | undefined
    try {
      const result = await window.workbench.watchDialogue(jobId)
      if (result.ok) return
      message = result.message
    } catch {
      message = '无法连接回答。请检查本地服务。'
    }
    if (activeJob.current?.jobId !== jobId) return
    const next = { ...activeJob.current, status: 'disconnected' } as const
    activeJob.current = next
    setJob(next)
    setFeedback({ status: next.status, message })
  }

  async function send(attempt: Attempt) {
    if (activeJob.current || sending.current) return
    voice.clear()
    sending.current = true
    pending.current = attempt
    followLatest.current = true
    setFeedback({ status: 'submitting' })
    try {
      const result = await readout.interruptUntil(() => window.workbench.submitDialogue(attempt.text, attempt.key))
      const submission = result.ok ? result.value : {
        status: retry ? 'unknown' : 'rejected', message: result.message,
      } as const
      if (submission.status !== 'accepted') {
        if (submission.status === 'unknown') setRetry(attempt)
        else {
          pending.current = undefined
          setRetry(undefined)
          if (retry) void refreshHistory()
        }
        setFeedback(submission)
        return
      }

      pending.current = undefined
      setRetry(undefined)
      const { jobId, eventId, scopeSeq } = submission
      const active: ActiveJob = {
        jobId, userEventId: eventId, seq: 0, text: '', status: 'queued', cancelRequested: false,
      }
      activeJob.current = active
      setJob(active)
      inputRevision.current++
      setInput('')
      setEvents(current => mergeEvents(current, [{
        eventId, scopeSeq, role: 'user', text: attempt.text, replyToEventId: null, jobStatus: 'queued',
      }]))
      setFeedback({ status: 'queued' })
      void watch(jobId)
    } catch {
      setRetry(attempt)
      setFeedback({ status: 'unknown' })
    } finally {
      sending.current = false
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    if (!canSend || sending.current || pending.current || activeJob.current) return
    void send({ text, key: crypto.randomUUID() })
  }

  async function cancel() {
    const previous = activeJob.current
    if (!previous || previous.cancelRequested || previous.status === 'cancelling') return
    activeJob.current = { ...previous, cancelRequested: true }
    setJob(activeJob.current)
    setFeedback({ status: 'cancelling' })
    let message: string
    try {
      const result = await window.workbench.cancelDialogue(previous.jobId)
      if (result.ok) return
      message = result.message
    } catch {
      message = '无法确认停止请求。'
    }
    if (activeJob.current?.jobId !== previous.jobId) return
    const next = { ...activeJob.current, cancelRequested: false }
    activeJob.current = next
    setJob(next)
    setFeedback({ status: next.status, message })
  }

  const availability = status?.connected === false ? '等待本地服务连接'
    : inference === 'not_configured' ? '主模型未配置'
    : inference === 'failed' ? '主模型暂不可用'
    : inference === 'loading' ? '主模型加载中…'
    : !identityReady && status?.connected ? '本地聊天未配置'
    : !status ? '正在检查主模型…' : ''
  const errorState = feedback && ['failed', 'rejected', 'unknown', 'disconnected'].includes(feedback.status)

  return (
    <section className="card chat" aria-labelledby="chat-title">
      <h2 id="chat-title">文字聊天</h2>
      <div
        className="chat-history" ref={timeline} tabIndex={0} aria-label="聊天记录"
        onScroll={event => {
          const { scrollHeight, clientHeight, scrollTop } = event.currentTarget
          followLatest.current = scrollHeight - clientHeight - scrollTop <= 24
        }}
      >
        {events.length === 0 && !job && (
          <p className="empty">{historyLoading ? '正在读取聊天记录…' : '暂无聊天记录'}</p>
        )}
        {events.map(event => (
          <article
            key={event.eventId} className="chat-entry"
            data-event-id={event.eventId} data-role={event.role}
            data-reply-to={event.replyToEventId ?? undefined}
          >
            <p className="chat-sender">{event.role === 'user' ? '你' : '守岸人'}</p>
            <p className="chat-text">{event.text}</p>
            {event.role === 'user' && (event.jobStatus === 'cancelled' || event.jobStatus === 'failed') && (
              <p className="subtext">{labels[event.jobStatus]}</p>
            )}
          </article>
        ))}
        {draft && <article className="chat-entry chat-draft" data-role="assistant" data-job-id={draft.jobId}>
          <p className="chat-sender">守岸人</p>
          <p className="chat-text">{draft.text}</p>
        </article>}
      </div>
      {historyError && <div className="chat-notice">
        <p className="error" role="status">{historyError}</p>
        <button type="button" className="secondary" disabled={!identityReady} onClick={() => void refreshHistory()}>
          重试读取历史
        </button>
      </div>}
      <form className="chat-compose" onSubmit={submit}>
        <label className="chat-label" htmlFor="chat-text">消息</label>
        <textarea
          id="chat-text" value={input} onChange={event => {
            inputRevision.current++
            setInput(event.target.value)
          }}
          placeholder="输入消息…" readOnly={submitting || !!retry} aria-invalid={invalidText}
          aria-describedby={invalidText ? 'chat-limit' : undefined}
        />
        {invalidText && <p className="error" id="chat-limit">请输入不超过 {maxDialogueCharacters} 个有效字符。</p>}
        <div className="actions">
          {retry
            ? <button type="button" id="chat-retry" onClick={() => void send(retry)} disabled={submitting}>核实发送</button>
            : <button type="submit" id="chat-send" disabled={!canSend}>发送</button>}
          {voice.status?.state === 'recording'
            ? <button type="button" id="chat-record-stop" onClick={voice.end}>结束录音</button>
            : <button type="button" className="secondary" id="chat-record"
              onClick={event => void voice.start(event, () => readout.interruptUntil(window.workbench.voiceInput.begin))}
              disabled={submitting || !!retry || voice.status?.state === 'opening'}>开始录音</button>}
          {voice.status?.state === 'review' && <button
            type="button" className="secondary" id="chat-transcript-insert" onClick={voice.insertPending}
          >插入转写</button>}
          {voice.status && ['opening', 'recording', 'transcribing', 'review'].includes(voice.status.state) && <button
            type="button" className="secondary" id="chat-record-cancel" onClick={voice.cancel}
          >{voice.status.state === 'opening' || voice.status.state === 'recording' ? '取消录音' : '取消转写'}</button>}
          <button type="button" className="secondary" id="chat-readout-toggle"
            aria-pressed={readout.enabled} disabled={readout.changing} onClick={() => void readout.toggle()}
          >自动朗读</button>
          {['synthesizing', 'starting', 'playing'].includes(readout.status.state) && <button
            type="button" className="secondary" id="chat-readout-stop" onClick={() => void readout.stop()}
          >停止朗读</button>}
          {job && <button
            type="button" className="secondary" id="chat-cancel" onClick={() => void cancel()}
            disabled={job.cancelRequested || job.status === 'cancelling'}
          >停止回答</button>}
          {job && (job.status === 'disconnected' || feedback?.status === 'disconnected') && <button
            type="button" className="secondary" onClick={() => void watch(job.jobId)}
          >重新连接回答</button>}
        </div>
        {voice.status && <p id="chat-voice-status" data-state={voice.status.state}
          className={voice.status.state === 'error' ? 'error' : 'subtext'} role="status"
        >{voice.status.message}</p>}
        <p id="chat-readout-status" data-state={readout.status.state}
          className={readout.status.state === 'failed' ? 'error' : 'subtext'} role="status"
        >{readout.status.message}</p>
        <p id="chat-status" className={errorState ? 'error' : 'subtext'}
          role="status" data-state={feedback?.status ?? inference}
        >
          {feedback ? feedback.message || labels[feedback.status] : availability}
        </p>
      </form>
    </section>
  )
}

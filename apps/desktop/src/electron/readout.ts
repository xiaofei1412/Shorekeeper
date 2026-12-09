import {
  maxSpeechCharacters, speechLength, speechText, type DialogueUpdate, type ReadoutUpdate,
} from '../shared.js'
import { generateSpeech, readAudio, WorkbenchError } from './api.js'

export class ReplyReadout {
  private enabled = false
  private epoch = 0
  private jobId?: string
  private readonly handled = new Set<string>()
  private current?: { controller: AbortController; synthesizing: boolean }

  constructor(private readonly configFile: string | undefined,
    private readonly notify: (update: ReadoutUpdate) => void) {}

  setEnabled(enabled: boolean) {
    this.enabled = enabled
    if (!enabled) this.stop()
  }

  stop(notify = true) {
    this.epoch++
    this.jobId = undefined
    const current = this.current
    this.current = undefined
    if (current) {
      current.controller.abort()
      if (notify) this.notify({ state: 'stopped', message: current.synthesizing
        ? '已停止朗读等待。已提交的合成可能仍占用语音服务。'
        : '朗读已停止。' })
    }
    return this.epoch
  }

  track(jobId: string, epoch: number) {
    if (epoch === this.epoch) this.jobId = jobId
  }

  observe(update: DialogueUpdate) {
    if (update.status === 'cancelled' || update.status === 'failed') {
      if (this.jobId === update.jobId) this.jobId = undefined
      return
    }
    const { replyEventId } = update
    if (update.status !== 'completed' || !replyEventId || this.handled.has(replyEventId)) return
    this.handled.add(replyEventId)
    if (this.jobId !== update.jobId) return
    this.jobId = undefined
    if (this.enabled) void this.play(replyEventId, update)
  }

  private async play(playbackId: string, { jobId, responseId, segmentId, text }: DialogueUpdate) {
    if (!responseId || !segmentId) {
      this.notify({ state: 'failed', message: '无法关联此回复的朗读，文字回复可正常阅读。' })
      return
    }
    const spokenText = speechText(text)
    if (speechLength(spokenText) > maxSpeechCharacters) {
      this.notify({ state: 'failed', message: '回复超过朗读的 1000 字符上限，请阅读完整文字。' })
      return
    }
    if (!spokenText || !spokenText.isWellFormed()) {
      this.notify({ state: 'failed', message: '这条回复无法朗读，请阅读完整文字。' })
      return
    }

    const current = { controller: new AbortController(), synthesizing: true }
    this.current = current
    this.notify({ state: 'synthesizing', playbackId })
    try {
      const signal = current.controller.signal
      const { speech, connection } = await generateSpeech(this.configFile, spokenText, { jobId, responseId, segmentId }, signal)
      if (this.current !== current) return
      current.synthesizing = false
      const bytes = await readAudio(connection, speech, signal)
      if (this.current === current) this.notify({ state: 'audio', playbackId, bytes })
    } catch (error) {
      if (this.current !== current) return
      this.current = undefined
      const message = error instanceof WorkbenchError ? error.message : '本地语音处理异常。'
      this.notify({ state: 'failed', message: `朗读失败。${message} 可继续阅读文字回复。` })
    }
  }

  reset() {
    this.enabled = false
    this.stop(false)
    this.handled.clear()
  }
}

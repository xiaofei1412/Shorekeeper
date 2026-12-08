import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { isAbsolute } from 'node:path'
import { isAssetId, maxRecordingBytes, voiceSampleRate, type VoiceInputFailure,
  type VoiceRecordingResult, type VoiceTranscriptResult } from '../shared.js'

const permissionMs = 8_000
const recordingSessionMs = 45_000
const loadTimeoutMs = 60_000
const recognitionTimeoutMs = 20_000
const maxReplyCharacters = 8_192

const messages = {
  NOT_CONFIGURED: '本地转写尚未配置。请按工作台说明设置 ASR 环境，或继续打字。',
  PERMISSION: '录音授权已失效。请重新点击「开始录音」。',
  INVALID_AUDIO: '没有可用的录音。请重新录制，最长 30 秒。',
  SILENCE: '没有检测到可转写的语音。请检查麦克风和输入音量，靠近后再试。',
  ASR_FAILED: '本地转写不可用。请检查 ASR 环境和模型目录，或继续打字。',
  ASR_TIMEOUT: '本地转写等待超时。可以重录或继续打字。',
  CANCELLED: '已取消本次录音或转写。',
} as const
type ErrorCode = keyof typeof messages
class VoiceInputError extends Error {
  constructor(readonly code: ErrorCode) {
    super(messages[code])
  }
}

function failure(code: ErrorCode): VoiceInputFailure {
  return { ok: false, error: { code, message: messages[code] } }
}

function recordingBytes(wav: unknown) {
  if (!(wav instanceof ArrayBuffer) || wav.byteLength <= 44 ||
      wav.byteLength > maxRecordingBytes || wav.byteLength % 2 !== 0) {
    throw new VoiceInputError('INVALID_AUDIO')
  }
  const bytes = Buffer.from(wav)
  if (bytes.toString('ascii', 0, 4) !== 'RIFF' || bytes.readUInt32LE(4) !== bytes.length - 8 ||
      bytes.toString('ascii', 8, 16) !== 'WAVEfmt ' || bytes.readUInt32LE(16) !== 16 ||
      bytes.readUInt16LE(20) !== 1 || bytes.readUInt16LE(22) !== 1 ||
      bytes.readUInt32LE(24) !== voiceSampleRate || bytes.readUInt32LE(28) !== voiceSampleRate * 2 ||
      bytes.readUInt16LE(32) !== 2 || bytes.readUInt16LE(34) !== 16 ||
      bytes.toString('ascii', 36, 40) !== 'data' || bytes.readUInt32LE(40) !== bytes.length - 44) {
    throw new VoiceInputError('INVALID_AUDIO')
  }
  return bytes
}

class AsrProcess {
  private readonly child: ChildProcessWithoutNullStreams
  private ready = false
  private stoppedWith?: VoiceInputError
  private line = ''
  private pending?: (error: VoiceInputError | null, reply?: Record<string, unknown>) => void

  constructor(python: string, script: string, modelDir: string) {
    this.child = spawn(python, ['-I', '-B', '-u', script, '--model-dir', modelDir], { windowsHide: true })
    this.child.stderr.resume() // Third-party logs may contain private data.
    this.child.once('error', () => this.stop('ASR_FAILED'))
    this.child.once('exit', () => this.stop('ASR_FAILED'))
    this.child.stdin.on('error', () => this.stop('ASR_FAILED'))
    this.child.stdout.on('error', () => this.stop('ASR_FAILED'))
    this.child.stdout.setEncoding('utf8').on('data', (chunk: string) => this.onOutput(chunk))
  }

  get stopped() {
    return this.stoppedWith !== undefined
  }

  stop(code: ErrorCode) {
    if (this.stopped) return
    const error = new VoiceInputError(code)
    this.stoppedWith = error
    this.line = ''
    this.pending?.(error)
    this.child.kill()
    this.child.stdin.destroy()
    this.child.stdout.destroy()
    this.child.stderr.destroy()
  }

  private onOutput(chunk: string) {
    const line = this.line + chunk
    if (!this.pending || line.length > maxReplyCharacters) {
      this.stop('ASR_FAILED')
      return
    }
    const newline = line.indexOf('\n')
    if (newline < 0) {
      this.line = line
      return
    }
    this.line = ''
    try {
      const reply: unknown = JSON.parse(line.slice(0, newline))
      if (newline !== line.length - 1 || !reply || typeof reply !== 'object' || Array.isArray(reply)) {
        throw new VoiceInputError('ASR_FAILED')
      }
      this.pending(null, reply as Record<string, unknown>)
    } catch {
      this.stop('ASR_FAILED')
    }
  }

  private receive(timeoutMs: number, request?: string) {
    if (this.stoppedWith) return Promise.reject(this.stoppedWith)
    return new Promise<Record<string, unknown>>((resolve, reject) => {
      const timer = setTimeout(() => this.stop('ASR_TIMEOUT'), timeoutMs)
      this.pending = (error, reply) => {
        clearTimeout(timer)
        this.pending = undefined
        if (error || !reply) reject(error ?? new VoiceInputError('ASR_FAILED'))
        else resolve(reply)
      }
      if (request !== undefined) this.child.stdin.write(request)
    })
  }

  async transcribe(id: string, bytes: Buffer) {
    if (!this.ready) {
      const loaded = await this.receive(loadTimeoutMs)
      if (loaded.ready !== true) {
        this.stop('ASR_FAILED')
        throw new VoiceInputError('ASR_FAILED')
      }
      this.ready = true
    }
    const reply = await this.receive(recognitionTimeoutMs, JSON.stringify({ id, audio: bytes.toString('base64') }) + '\n')
    if (reply.id === id) {
      if (reply.error === 'SILENCE' || reply.error === 'INVALID_AUDIO' || reply.error === 'ASR_FAILED') {
        throw new VoiceInputError(reply.error)
      }
      if (typeof reply.text === 'string' && reply.text.trim()) return reply.text.trim()
    }
    this.stop('ASR_FAILED')
    throw new VoiceInputError('ASR_FAILED')
  }
}

export class VoiceInputSession {
  private recording?: { id: string; started: number; granted: boolean; submitted: boolean }
  private worker?: AsrProcess

  constructor(private readonly script: string, private readonly python?: string, private readonly modelDir?: string) {}

  begin(): VoiceRecordingResult {
    this.cancelCurrent()
    if (!this.python || !isAbsolute(this.python) || !this.modelDir || !isAbsolute(this.modelDir)) {
      return failure('NOT_CONFIGURED')
    }
    const id = randomUUID()
    this.recording = { id, started: performance.now(), granted: false, submitted: false }
    return { ok: true, recordingId: id }
  }

  takeMicrophonePermission() {
    const recording = this.recording
    if (!recording || recording.granted || performance.now() - recording.started > permissionMs) return false
    recording.granted = true
    return true
  }

  async transcribe(id: unknown, wav: unknown): Promise<VoiceTranscriptResult> {
    const recording = this.recording
    if (!recording || id !== recording.id || !recording.granted || recording.submitted ||
        performance.now() - recording.started > recordingSessionMs) return failure('PERMISSION')
    recording.submitted = true
    try {
      const bytes = recordingBytes(wav)
      // These paths were checked when this recording session was opened.
      if (!this.worker || this.worker.stopped) this.worker = new AsrProcess(this.python!, this.script, this.modelDir!)
      const text = await this.worker.transcribe(recording.id, bytes)
      if (this.recording !== recording) return failure('CANCELLED')
      return { ok: true, recordingId: recording.id, text }
    } catch (error) {
      return failure(error instanceof VoiceInputError ? error.code : 'ASR_FAILED')
    } finally {
      if (this.recording === recording) this.recording = undefined
    }
  }

  cancel(id: unknown) {
    if (isAssetId(id) && id === this.recording?.id) this.cancelCurrent()
  }

  private cancelCurrent() {
    if (this.recording?.submitted) this.worker?.stop('CANCELLED')
    this.recording = undefined
  }

  reset() {
    this.recording = undefined
    this.worker?.stop('CANCELLED')
    this.worker = undefined
  }
}

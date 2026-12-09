export const voiceProfile = 'shorekeeper-r1-v1'
export const maxSpeechCharacters = 1000

// Pydantic's strip_whitespace uses Unicode White_Space, including U+0085 and excluding BOM.
export function speechText(value: string) {
  return value.replace(/^\p{White_Space}+|\p{White_Space}+$/gu, '')
}

export function speechLength(value: string) {
  return Array.from(value).length
}

export const isAssetId = (value: unknown): value is string =>
  typeof value === 'string' &&
  /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/i.test(value)

export const componentNames = {
  tts: '语音合成',
  inference: '主模型',
  memory: '记忆',
  qq: 'QQ',
  identity: '身份',
  tools: '工具',
} as const

export type Component = keyof typeof componentNames
export type ComponentState = 'not_configured' | 'loading' | 'ready' | 'failed'

export type RuntimeStatus =
  | { connected: false; processHealthy: boolean; message: string }
  | { connected: true; processHealthy: true; productReady: boolean; components: Record<Component, ComponentState> }

export type Speech = { assetId: string; duration: number }
export type Result<T> = { ok: true; value: T } | { ok: false; message: string }

export const voiceSampleRate = 16_000
export const maxRecordingSeconds = 30
export const maxRecordingBytes = 44 + voiceSampleRate * maxRecordingSeconds * 2

export type VoiceInputFailure = { ok: false; error: { code: string; message: string } }
export type VoiceRecordingResult = { ok: true; recordingId: string } | VoiceInputFailure
export type VoiceTranscriptResult = { ok: true; recordingId: string; text: string } | VoiceInputFailure

export interface VoiceInput {
  begin(): Promise<VoiceRecordingResult>
  transcribe(recordingId: string, wav: ArrayBuffer): Promise<VoiceTranscriptResult>
  cancel(recordingId: string): Promise<void>
}

export const voiceInputChannels = {
  begin: 'workbench:voice-input-begin',
  transcribe: 'workbench:voice-input-transcribe',
  cancel: 'workbench:voice-input-cancel',
} as const

export const maxDialogueCharacters = 65_536
export const dialogueUpdateChannel = 'workbench:dialogue-update'

export type ReadoutUpdate =
  | { state: 'synthesizing'; playbackId: string }
  | { state: 'audio'; playbackId: string; bytes: Uint8Array<ArrayBuffer> }
  | { state: 'failed' | 'stopped'; message: string }

export interface Readout {
  setEnabled(enabled: boolean): Promise<Result<void>>
  stop(): Promise<Result<void>>
  onUpdate(listener: (update: ReadoutUpdate) => void): () => void
}

export const readoutChannels = {
  setEnabled: 'workbench:readout-enabled',
  stop: 'workbench:readout-stop',
  update: 'workbench:readout-update',
} as const

export type DialogueEvent = {
  eventId: string
  scopeSeq: number
  role: 'user' | 'assistant'
  text: string
  replyToEventId: string | null
  jobStatus: 'queued' | 'running' | 'cancelling' | 'succeeded' | 'cancelled' | 'failed'
}
export type DialogueHistory = { events: DialogueEvent[]; nextSeq: number; hasMore: boolean }
export type DialogueSubmission =
  | { status: 'accepted'; jobId: string; eventId: string; scopeSeq: number }
  | { status: 'unknown' | 'rejected'; message: string }

export type DialogueUpdate = {
  jobId: string
  seq: number
  status: 'queued' | 'running' | 'cancelling' | 'completed' | 'cancelled' | 'failed' | 'reconnecting' | 'disconnected'
  text: string
  replyEventId?: string
  replyScopeSeq?: number
  responseId?: string
  segmentId?: string
  message?: string
}

export interface Workbench {
  voiceInput: VoiceInput
  readout: Readout
  getRuntimeStatus(): Promise<Result<RuntimeStatus>>
  generateSpeech(text: string): Promise<Result<Speech>>
  readAudio(assetId: string): Promise<Result<Uint8Array<ArrayBuffer>>>
  saveAudio(assetId: string): Promise<Result<'saved' | 'cancelled'>>
  getDialogueHistory(afterSeq: number): Promise<Result<DialogueHistory>>
  submitDialogue(text: string, key: string): Promise<Result<DialogueSubmission>>
  watchDialogue(jobId: string): Promise<Result<void>>
  cancelDialogue(jobId: string): Promise<Result<void>>
  onDialogueUpdate(listener: (update: DialogueUpdate) => void): () => void
}

export const channels: Record<Exclude<keyof Workbench, 'onDialogueUpdate' | 'voiceInput' | 'readout'>, string> = {
  getRuntimeStatus: 'workbench:status',
  generateSpeech: 'workbench:speech',
  readAudio: 'workbench:audio',
  saveAudio: 'workbench:save',
  getDialogueHistory: 'workbench:dialogue-history',
  submitDialogue: 'workbench:dialogue-submit',
  watchDialogue: 'workbench:dialogue-watch',
  cancelDialogue: 'workbench:dialogue-cancel',
}

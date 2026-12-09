import { useEffect, useRef, useState, type MouseEvent, type RefObject } from 'react'
import { maxRecordingBytes, maxRecordingSeconds, voiceSampleRate, type VoiceRecordingResult } from '../shared.js'
import captureModule from './pcm-capture.js?url&no-inline'

type VoiceStatus = {
  state: 'opening' | 'recording' | 'transcribing' | 'ready' | 'review' | 'error' | 'cancelled'
  message: string
}

type Recording = {
  revision: number
  phase: 'opening' | 'recording' | 'finishing' | 'transcribing'
  id?: string
  timer?: number
  context?: AudioContext
  stream?: MediaStream
  capture?: AudioWorkletNode
}

function stopMicrophone(recording: Recording) {
  for (const track of recording.stream?.getTracks() ?? []) {
    track.onended = null
    track.stop()
  }
  recording.stream = undefined
}

function releaseCapture(recording: Recording) {
  window.clearTimeout(recording.timer)
  stopMicrophone(recording)
  recording.capture?.port.close()
  recording.capture?.disconnect()
  recording.capture = undefined
  if (recording.context) void recording.context.close().catch(() => {})
  recording.context = undefined
}

function micError(error: unknown) {
  if (error instanceof DOMException) {
    if (error.name === 'NotFoundError' || error.name === 'OverconstrainedError') {
      return '找不到可用的麦克风。请连接设备后重试。'
    }
    if (error.name === 'NotAllowedError' || error.name === 'SecurityError') {
      return '麦克风权限被拒绝。请在 Windows 麦克风隐私设置中允许桌面应用访问后重试。'
    }
    if (error.name === 'NotReadableError' || error.name === 'AbortError') {
      return '无法读取麦克风。请检查设备连接或关闭正在独占设备的程序后重试。'
    }
  }
  return '无法开始录音。请检查麦克风后重试，也可以直接输入文字。'
}

function cancelGrant(id: string) {
  void window.workbench.voiceInput.cancel(id).catch(() => {})
}

export function useVoiceInput(visible: boolean, revision: RefObject<number>, insert: (text: string) => void) {
  const active = useRef<Recording | undefined>(undefined)
  const [status, setStatus] = useState<VoiceStatus>()
  const [pending, setPending] = useState('')

  function discard(recording: Recording) {
    if (active.current !== recording) return
    active.current = undefined
    releaseCapture(recording)
    if (recording.id) cancelGrant(recording.id)
  }

  useEffect(() => {
    function release() {
      if (active.current) discard(active.current)
    }
    function leave() {
      release()
      setStatus(undefined)
      setPending('')
    }
    function onVisibility() {
      if (document.hidden) leave()
    }
    if (!visible) leave()
    window.addEventListener('pagehide', release)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      release()
      window.removeEventListener('pagehide', release)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [visible])

  function fail(recording: Recording, message: string) {
    if (active.current !== recording) return
    discard(recording)
    setStatus({ state: 'error', message })
  }

  function stop(recording: Recording, full = false) {
    if (active.current !== recording || recording.phase !== 'recording') return
    recording.phase = 'finishing'
    stopMicrophone(recording)
    window.clearTimeout(recording.timer)
    setStatus({
      state: 'transcribing',
      message: full ? `已达到 ${maxRecordingSeconds} 秒上限，正在转写…` : '正在转写…',
    })
    recording.capture?.port.postMessage('finish')
    recording.timer = window.setTimeout(() => fail(recording, '无法取得录音。请重新录制。'), 1500)
  }

  async function transcribe(recording: Recording, id: string, wav: ArrayBuffer, full: boolean) {
    if (active.current !== recording ||
        (recording.phase !== 'recording' && recording.phase !== 'finishing')) return
    if (recording.phase === 'recording') {
      setStatus({
        state: 'transcribing',
        message: full ? `已达到 ${maxRecordingSeconds} 秒上限，正在转写…` : '正在转写…',
      })
    }
    recording.phase = 'transcribing'
    releaseCapture(recording)
    if (!(wav instanceof ArrayBuffer) || wav.byteLength <= 44 || wav.byteLength > maxRecordingBytes) {
      fail(recording, '没有可用的录音。请开始录音后说一句话再结束。')
      return
    }
    try {
      const result = await window.workbench.voiceInput.transcribe(id, wav)
      if (active.current !== recording) return
      if (!result.ok) {
        fail(recording, result.error.message)
        return
      }
      if (result.recordingId !== id) {
        fail(recording, '转写已失效。请重新录制。')
        return
      }
      active.current = undefined
      if (recording.revision === revision.current) {
        insert(result.text)
        setStatus({ state: 'ready', message: '转写已填入消息。可编辑后发送。' })
      } else {
        setPending(result.text)
        setStatus({ state: 'review', message: '消息已修改。可以手动插入这次转写。' })
      }
    } catch {
      fail(recording, '转写未完成。请重新录制，也可以直接输入文字。')
    }
  }

  async function start(event: MouseEvent<HTMLButtonElement>, begin: () => Promise<VoiceRecordingResult>) {
    if (!visible || document.hidden || !event.nativeEvent.isTrusted ||
        active.current?.phase === 'opening' || active.current?.phase === 'recording') return
    if (active.current) discard(active.current)
    setPending('')
    if (!navigator.mediaDevices?.getUserMedia) {
      setStatus({ state: 'error', message: '此窗口无法访问麦克风。请重新打开工作台。' })
      return
    }
    const recording: Recording = { revision: revision.current, phase: 'opening' }
    active.current = recording
    setStatus({ state: 'opening', message: '正在打开麦克风…' })
    recording.timer = window.setTimeout(
      () => fail(recording, '打开麦克风超时。请检查权限和设备后重试。'), 15_000,
    )
    try {
      const result = await begin()
      if (active.current !== recording) {
        if (result.ok) cancelGrant(result.recordingId)
        return
      }
      if (!result.ok) {
        fail(recording, result.error.message)
        return
      }
      const id = recording.id = result.recordingId
      const context = recording.context = new AudioContext({ sampleRate: voiceSampleRate })
      await context.audioWorklet.addModule(captureModule)
      if (active.current !== recording) return
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 }, video: false })
      if (active.current !== recording) {
        for (const track of stream.getTracks()) track.stop()
        return
      }
      recording.stream = stream
      for (const track of stream.getAudioTracks()) {
        track.onended = () => fail(recording, '麦克风已断开。请检查设备后重新录制。')
      }
      await context.resume()
      if (active.current !== recording) return
      const capture = recording.capture = new AudioWorkletNode(context, 'pcm-capture', {
        channelCount: 1,
        channelCountMode: 'explicit',
        outputChannelCount: [1],
        processorOptions: { maxSamples: voiceSampleRate * maxRecordingSeconds },
      })
      capture.onprocessorerror = () => fail(recording, '录音已中断。请重新录制。')
      capture.port.onmessage = event => void transcribe(recording, id, event.data.wav, event.data.full)
      // The processor outputs silence. The destination connection keeps the graph rendering.
      const source = context.createMediaStreamSource(stream)
      source.connect(capture).connect(context.destination)
      recording.phase = 'recording'
      setStatus({ state: 'recording', message: `录音中 · 最长 ${maxRecordingSeconds} 秒` })
      window.clearTimeout(recording.timer)
      recording.timer = window.setTimeout(() => stop(recording, true), maxRecordingSeconds * 1000)
    } catch (error) {
      fail(recording, micError(error))
    }
  }

  function clear() {
    if (active.current) discard(active.current)
    setPending('')
    setStatus(undefined)
  }

  function cancel() {
    clear()
    setStatus({ state: 'cancelled', message: '已取消录音或转写。' })
  }

  function end() {
    if (active.current) stop(active.current)
  }

  function insertPending() {
    if (!pending) return
    insert(pending)
    setPending('')
    setStatus({ state: 'ready', message: '转写已填入消息。可编辑后发送。' })
  }

  return { status, start, cancel, clear, end, insertPending }
}

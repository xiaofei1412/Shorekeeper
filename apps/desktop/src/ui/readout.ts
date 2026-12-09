import { useEffect, useRef, useState } from 'react'
import type { ReadoutUpdate } from '../shared.js'

type Status = {
  state: 'off' | 'idle' | 'synthesizing' | 'starting' | 'playing' | 'stopped' | 'failed' | 'finished'
  message?: string
}
type Playback = { id: string; media?: { element: HTMLAudioElement; url: string } }

const backgroundSynthesis = '已发出的语音合成可能仍在后台进行。'

export function useReadout() {
  const allowed = useRef({ enabled: false, chatVisible: true, interruptions: 0, changing: false })
  const active = useRef<Playback | undefined>(undefined)
  const [enabled, setEnabled] = useState(false)
  const [changing, setChanging] = useState(false)
  const [speaking, setSpeaking] = useState(false)
  const [status, setStatus] = useState<Status>({ state: 'off' })

  function acceptsUpdate() {
    const { enabled, chatVisible, interruptions } = allowed.current
    return enabled && chatVisible && !document.hidden && interruptions === 0
  }

  function releasePlayback() {
    const playback = active.current
    active.current = undefined
    if (playback?.media) {
      const { element, url } = playback.media
      element.pause()
      element.removeAttribute('src')
      element.load()
      URL.revokeObjectURL(url)
    }
    setSpeaking(false)
    return playback
  }

  async function interruptUntil<T>(request: () => Promise<T>) {
    allowed.current.interruptions++
    const previous = releasePlayback()
    if (previous) {
      setStatus({ state: 'stopped', message: `已停止朗读。${previous.media ? '' : backgroundSynthesis}` })
    }
    try {
      return await request()
    } finally {
      allowed.current.interruptions--
    }
  }

  async function stop() {
    try {
      const result = await interruptUntil(() => window.workbench.readout.stop())
      if (!result.ok && acceptsUpdate()) setStatus({ state: 'failed', message: result.message })
    } catch {
      if (acceptsUpdate()) setStatus({ state: 'failed', message: '播放已停止。无法确认后台朗读状态。' })
    }
  }

  function setChatVisible(visible: boolean) {
    if (visible === allowed.current.chatVisible) return
    allowed.current.chatVisible = visible
    if (!visible && allowed.current.enabled) void stop()
  }

  async function toggle() {
    if (allowed.current.changing) return
    const next = !allowed.current.enabled
    allowed.current.enabled = next
    allowed.current.changing = true
    setEnabled(next)
    setChanging(true)
    const previous = releasePlayback()
    setStatus(next ? { state: 'idle', message: '回复完成后将自动朗读。' } : {
      state: 'off',
      message: previous && !previous.media ? `自动朗读已关闭。${backgroundSynthesis}` : undefined,
    })
    let message: string | undefined
    try {
      const result = await window.workbench.readout.setEnabled(next)
      if (!result.ok) message = result.message
    } catch {
      message = '无法切换自动朗读。请重试。'
    } finally {
      if (message !== undefined) {
        allowed.current.enabled = false
        setEnabled(false)
        releasePlayback()
        setStatus({ state: 'failed', message })
      }
      allowed.current.changing = false
      setChanging(false)
    }
  }

  useEffect(() => {
    async function play(playback: Playback, bytes: Uint8Array<ArrayBuffer>) {
      const isCurrent = () => active.current === playback && acceptsUpdate()
      function fail() {
        if (!isCurrent()) return
        releasePlayback()
        setStatus({ state: 'failed', message: '播放器无法朗读这条回复。可以继续聊天。' })
      }
      try {
        const element = new Audio()
        const url = URL.createObjectURL(new Blob([bytes], { type: 'audio/wav' }))
        playback.media = { element, url }
        element.onplaying = () => {
          if (!isCurrent()) {
            element.pause()
            return
          }
          setSpeaking(true)
          setStatus({ state: 'playing', message: '正在朗读回复…' })
        }
        element.onwaiting = () => {
          if (!isCurrent()) return
          setSpeaking(false)
          setStatus({ state: 'starting', message: '正在准备播放回复…' })
        }
        element.onpause = () => { if (isCurrent()) setSpeaking(false) }
        element.onended = () => {
          if (!isCurrent()) return
          releasePlayback()
          setStatus({ state: 'finished', message: '朗读结束。' })
        }
        element.onerror = fail
        element.src = url
        setStatus({ state: 'starting', message: '正在准备播放回复…' })
        if (!isCurrent()) return
        await element.play()
        if (!isCurrent()) element.pause()
      } catch {
        fail()
      }
    }

    const unsubscribe = window.workbench.readout.onUpdate((update: ReadoutUpdate) => {
      if (!acceptsUpdate()) return
      if (update.state === 'synthesizing') {
        releasePlayback()
        active.current = { id: update.playbackId }
        setStatus({ state: 'synthesizing', message: '正在合成回复语音…' })
      } else if (update.state === 'audio') {
        const playback = active.current
        if (playback?.id === update.playbackId && !playback.media) void play(playback, update.bytes)
      } else {
        releasePlayback()
        setStatus({ state: update.state, message: update.message })
      }
    })
    function onVisibility() {
      if (document.hidden && allowed.current.chatVisible && allowed.current.enabled) void stop()
    }
    window.addEventListener('pagehide', releasePlayback)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      unsubscribe()
      window.removeEventListener('pagehide', releasePlayback)
      document.removeEventListener('visibilitychange', onVisibility)
      releasePlayback()
    }
  }, [])

  return { enabled, changing, status, speaking, toggle, stop, setChatVisible, interruptUntil }
}

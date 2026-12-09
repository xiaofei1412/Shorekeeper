import type { DialogueUpdate, ReadoutUpdate, Workbench } from '../shared.js'

const { contextBridge, ipcRenderer } = require('electron') as typeof import('electron')

let recordClick: Event | undefined
window.addEventListener('click', event => {
  if (event.isTrusted && event.target instanceof Element && event.target.closest('button#chat-record')) {
    recordClick = event
  }
}, { capture: true })

// This preload runs in Electron's sandbox, where local runtime imports are unavailable.
const workbench: Workbench = {
  readout: {
    setEnabled: enabled => ipcRenderer.invoke('workbench:readout-enabled', enabled),
    stop: () => ipcRenderer.invoke('workbench:readout-stop'),
    onUpdate: listener => {
      const channel = 'workbench:readout-update'
      const receive = (_event: Electron.IpcRendererEvent, update: ReadoutUpdate) => listener(update)
      ipcRenderer.on(channel, receive)
      return () => { ipcRenderer.off(channel, receive) }
    },
  },
  voiceInput: {
    begin: async () => {
      if (!recordClick || recordClick.eventPhase === Event.NONE || !navigator.userActivation.isActive) {
        return { ok: false, error: { code: 'PERMISSION', message: '请点击「开始录音」以使用麦克风。' } }
      }
      recordClick = undefined
      return ipcRenderer.invoke('workbench:voice-input-begin')
    },
    transcribe: async (recordingId, wav) => {
      // Bound the transfer before sending it to Electron main (30 s mono PCM16 WAV at 16 kHz).
      if (typeof recordingId !== 'string' || recordingId.length !== 36 ||
          !(wav instanceof ArrayBuffer) || wav.byteLength > 960_044) {
        return { ok: false, error: { code: 'INVALID_AUDIO', message: '录音格式或大小不符合要求，请重新录制。' } }
      }
      return ipcRenderer.invoke('workbench:voice-input-transcribe', recordingId, wav)
    },
    cancel: async recordingId => {
      if (typeof recordingId === 'string' && recordingId.length === 36) {
        await ipcRenderer.invoke('workbench:voice-input-cancel', recordingId)
      }
    },
  },
  getRuntimeStatus: (...args) => ipcRenderer.invoke('workbench:status', ...args),
  generateSpeech: (...args) => ipcRenderer.invoke('workbench:speech', ...args),
  readAudio: (...args) => ipcRenderer.invoke('workbench:audio', ...args),
  saveAudio: (...args) => ipcRenderer.invoke('workbench:save', ...args),
  getDialogueHistory: (...args) => ipcRenderer.invoke('workbench:dialogue-history', ...args),
  submitDialogue: (...args) => ipcRenderer.invoke('workbench:dialogue-submit', ...args),
  watchDialogue: (...args) => ipcRenderer.invoke('workbench:dialogue-watch', ...args),
  cancelDialogue: (...args) => ipcRenderer.invoke('workbench:dialogue-cancel', ...args),
  onDialogueUpdate: listener => {
    const channel = 'workbench:dialogue-update'
    const receive = (_event: Electron.IpcRendererEvent, update: DialogueUpdate) => listener(update)
    ipcRenderer.on(channel, receive)
    return () => { ipcRenderer.off(channel, receive) }
  },
}
contextBridge.exposeInMainWorld('workbench', workbench)

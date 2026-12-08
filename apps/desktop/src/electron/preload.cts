import type { DialogueUpdate, Workbench } from '../shared.js'

const { contextBridge, ipcRenderer } = require('electron') as typeof import('electron')

// This preload runs in Electron's sandbox, where local runtime imports are unavailable.
const workbench: Workbench = {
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

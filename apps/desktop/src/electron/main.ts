import { app, BrowserWindow, dialog, ipcMain, Menu, net, protocol, session } from 'electron'
import { open, unlink } from 'node:fs/promises'
import { join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import {
  channels, dialogueUpdateChannel, isAssetId, readoutChannels, voiceInputChannels,
  type Result, type Workbench,
} from '../shared.js'
import { generateSpeech, getRuntimeStatus, readAudio, validateSpeech, WorkbenchError } from './api.js'
import { isWorkbenchSender, pageUrl, workbenchAsset } from './boundary.js'
import { DialogueClient } from './dialogue.js'
import { ReplyReadout } from './readout.js'
import { VoiceInputSession } from './voice-input.js'

const configFile = process.env.SHOREKEEPER_DESKTOP_CONFIG
const appFiles = fileURLToPath(new URL('../ui/', import.meta.url))
const preload = fileURLToPath(new URL('./preload.cjs', import.meta.url))

protocol.registerSchemesAsPrivileged([{
  scheme: 'workbench',
  privileges: { standard: true, secure: true, supportFetchAPI: true },
}])

async function saveWav(path: string, bytes: Uint8Array) {
  const output = await open(path, 'wx').catch((error: NodeJS.ErrnoException) => {
    if (error.code === 'EEXIST') throw new WorkbenchError('已有同名文件。请选择新的文件名。')
    throw new WorkbenchError('无法保存音频。请检查目标目录和写入权限。')
  })
  try {
    await output.writeFile(bytes)
    await output.close()
  } catch {
    await output.close().catch(() => undefined)
    await unlink(path).catch(() => undefined)
    throw new WorkbenchError('写入音频失败。请检查目标磁盘和写入权限。')
  }
}

async function launch() {
  const workbenchSession = session.fromPartition('workbench')
  // Always ask the request handler. It consumes exactly one grant for the current recording.
  workbenchSession.setPermissionCheckHandler(() => false)
  workbenchSession.on('will-download', event => event.preventDefault())
  workbenchSession.webRequest.onBeforeRequest((details, callback) => {
    const local = details.url.startsWith('workbench://local/') || details.url.startsWith('blob:workbench://local/')
    callback({ cancel: !local })
  })
  workbenchSession.protocol.handle('workbench', request => {
    const asset = workbenchAsset(request.url)
    if (request.method !== 'GET' || !asset) return new Response(null, { status: 404 })
    return net.fetch(pathToFileURL(join(appFiles, asset)).href)
  })

  Menu.setApplicationMenu(null)
  const window = new BrowserWindow({
    title: '守岸人工作台',
    width: 1120,
    height: 810,
    minWidth: 600,
    minHeight: 560,
    backgroundColor: '#f2f7f6',
    webPreferences: {
      preload,
      session: workbenchSession,
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      webviewTag: false,
    },
  })
  const contents = window.webContents
  const voiceInput = new VoiceInputSession(
    fileURLToPath(new URL('../../../../tools/asr_worker/worker.py', import.meta.url)),
    process.env.SHOREKEEPER_ASR_PYTHON,
    process.env.SHOREKEEPER_ASR_MODEL_DIR,
  )
  workbenchSession.setPermissionRequestHandler((sender, permission, callback, details) => {
    callback(sender === contents && !contents.isDestroyed() && contents.mainFrame.url === pageUrl &&
      permission === 'media' && details.isMainFrame && details.requestingUrl === pageUrl &&
      'mediaTypes' in details && details.mediaTypes?.length === 1 && details.mediaTypes[0] === 'audio' &&
      voiceInput.takeMicrophonePermission())
  })
  contents.on('will-navigate', event => event.preventDefault())
  contents.on('will-frame-navigate', event => event.preventDefault())
  contents.on('will-redirect', event => event.preventDefault())
  contents.on('will-attach-webview', event => event.preventDefault())
  contents.setWindowOpenHandler(() => ({ action: 'deny' }))
  const readout = new ReplyReadout(configFile, update => {
    if (!contents.isDestroyed() && contents.mainFrame.url === pageUrl) {
      contents.send(readoutChannels.update, update)
    }
  })
  const dialogue = new DialogueClient(configFile, update => {
    if (!contents.isDestroyed() && contents.mainFrame.url === pageUrl) {
      contents.send(dialogueUpdateChannel, update)
      readout.observe(update)
    }
  })
  contents.on('render-process-gone', () => {
    dialogue.dispose()
    voiceInput.reset()
    readout.reset()
  })
  contents.on('did-start-navigation', details => {
    if (details.isMainFrame && !details.isSameDocument) {
      voiceInput.reset()
      readout.reset()
    }
  })

  const rejectedCall = { ok: false, message: '工作台拒绝了此调用。' }
  ipcMain.handle(readoutChannels.setEnabled, (event, ...args: unknown[]) => {
    if (!isWorkbenchSender(event, contents) || args.length !== 1 || typeof args[0] !== 'boolean') return rejectedCall
    readout.setEnabled(args[0])
    return { ok: true, value: undefined }
  })
  ipcMain.handle(readoutChannels.stop, (event, ...args: unknown[]) => {
    if (!isWorkbenchSender(event, contents) || args.length !== 0) return rejectedCall
    readout.stop()
    return { ok: true, value: undefined }
  })
  const rejectedVoiceCall = {
    ok: false, error: { code: 'PERMISSION', message: '工作台拒绝了此录音调用。' },
  }
  ipcMain.handle(voiceInputChannels.begin, (event, ...args: unknown[]) => {
    if (!isWorkbenchSender(event, contents) || args.length !== 0) return rejectedVoiceCall
    readout.stop()
    return voiceInput.begin()
  })
  ipcMain.handle(voiceInputChannels.transcribe, (event, ...args: unknown[]) =>
    isWorkbenchSender(event, contents) && args.length === 2
      ? voiceInput.transcribe(args[0], args[1]) : rejectedVoiceCall)
  ipcMain.handle(voiceInputChannels.cancel, (event, ...args: unknown[]) => {
    if (isWorkbenchSender(event, contents) && args.length === 1) voiceInput.cancel(args[0])
  })

  type Generated = Awaited<ReturnType<typeof generateSpeech>> & {
    download?: Promise<Uint8Array<ArrayBuffer>>
    bytes?: Uint8Array<ArrayBuffer>
  }
  let current: Generated | undefined
  let generating = false
  let saving = false

  function currentAudio(assetId: unknown) {
    if (!isAssetId(assetId)) throw new WorkbenchError('音频标识无效。')
    if (!current || assetId !== current.speech.assetId) {
      throw new WorkbenchError('音频不属于此窗口的当前生成结果。')
    }
    return current
  }

  function handle<K extends keyof typeof channels>(
    name: K,
    arity: number,
    run: (...args: unknown[]) => Promise<Awaited<ReturnType<Workbench[K]>> extends Result<infer T> ? T : never>,
  ) {
    ipcMain.handle(channels[name], async (event, ...args: unknown[]) => {
      if (window.isDestroyed() || !isWorkbenchSender(event, contents) || args.length !== arity) {
        return { ok: false, message: '工作台拒绝了此调用。' }
      }
      try {
        return { ok: true, value: await run(...args) }
      } catch (error) {
        return { ok: false, message: error instanceof WorkbenchError ? error.message : '工作台处理失败。' }
      }
    })
  }

  handle('getRuntimeStatus', 0, () => getRuntimeStatus(configFile))
  handle('getDialogueHistory', 1, afterSeq => dialogue.history(afterSeq))
  handle('submitDialogue', 2, async (text, key) => {
    const epoch = readout.stop()
    const result = await dialogue.submit(text, key)
    if (result.status === 'accepted') readout.track(result.jobId, epoch)
    return result
  })
  handle('watchDialogue', 1, jobId => dialogue.watch(jobId))
  handle('cancelDialogue', 1, jobId => {
    readout.stop()
    return dialogue.cancel(jobId)
  })
  handle('generateSpeech', 1, async input => {
    const text = validateSpeech(input)
    if (generating || saving) throw new WorkbenchError('请等待此窗口的当前操作结束。')
    readout.stop()
    generating = true
    current = undefined
    try {
      current = await generateSpeech(configFile, text)
      return current.speech
    } finally {
      generating = false
    }
  })
  handle('readAudio', 1, async assetId => {
    const result = currentAudio(assetId)
    result.download ??= readAudio(result.connection, result.speech)
    try {
      const bytes = await result.download
      if (current !== result) throw new WorkbenchError('当前生成结果已更换。')
      result.bytes = bytes
      return bytes
    } catch (error) {
      result.download = undefined
      throw error
    }
  })
  handle('saveAudio', 1, async assetId => {
    const { speech, bytes } = currentAudio(assetId)
    if (!bytes) throw new WorkbenchError('请等待音频下载完成。')
    if (saving) throw new WorkbenchError('保存对话框已打开。')
    saving = true
    try {
      const choice = await dialog.showSaveDialog(window, {
        title: '保存生成的语音',
        defaultPath: `shorekeeper-${speech.assetId}.wav`,
        filters: [{ name: 'WAV 音频', extensions: ['wav'] }],
      })
      if (choice.canceled || !choice.filePath) return 'cancelled'
      await saveWav(choice.filePath, bytes)
      return 'saved'
    } finally {
      saving = false
    }
  })
  window.once('closed', () => {
    dialogue.dispose()
    voiceInput.reset()
    readout.reset()
    for (const channel of Object.values(channels)) ipcMain.removeHandler(channel)
    for (const channel of Object.values(voiceInputChannels)) ipcMain.removeHandler(channel)
    ipcMain.removeHandler(readoutChannels.setEnabled)
    ipcMain.removeHandler(readoutChannels.stop)
  })
  await window.loadURL(pageUrl)
}

app.once('window-all-closed', () => app.quit())
app.whenReady().then(launch).catch(() => {
  dialog.showErrorBox('守岸人工作台', '无法打开工作台。请检查本地构建是否完整。')
  app.exit(1)
})

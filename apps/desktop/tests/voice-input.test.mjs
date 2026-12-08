import assert from 'node:assert/strict'
import { resolve } from 'node:path'
import test from 'node:test'
import { VoiceInputSession } from '../dist/electron/voice-input.js'
import { maxRecordingBytes } from '../dist/shared.js'

function session() {
  return new VoiceInputSession(resolve('worker.py'), resolve('python.exe'), resolve('models'))
}

test('microphone grant is opt-in, single-use and revoked with its recording', async () => {
  const voice = session()
  assert.equal(voice.takeMicrophonePermission(), false)
  const first = voice.begin()
  assert.equal(first.ok, true)
  assert.equal(voice.takeMicrophonePermission(), true)
  assert.equal(voice.takeMicrophonePermission(), false)
  const second = voice.begin()
  assert.notEqual(second.recordingId, first.recordingId)
  voice.cancel(first.recordingId)
  const stale = await voice.transcribe(first.recordingId, new ArrayBuffer(46))
  assert.equal(stale.error.code, 'PERMISSION')
  assert.equal(voice.takeMicrophonePermission(), true)
  voice.cancel(second.recordingId)
  const cancelled = await voice.transcribe(second.recordingId, new ArrayBuffer(46))
  assert.equal(cancelled.error.code, 'PERMISSION')
  assert.equal(voice.takeMicrophonePermission(), false)
})

test('unconfigured voice input leaves microphone permission closed', () => {
  const voice = new VoiceInputSession(resolve('worker.py'), 'python', resolve('models'))
  assert.equal(voice.begin().error.code, 'NOT_CONFIGURED')
  assert.equal(voice.takeMicrophonePermission(), false)
})

test('invalid WAV sizes and headers are rejected and consumed without launching ASR', async () => {
  const voice = session()
  for (const buffer of [new ArrayBuffer(44), new ArrayBuffer(46), new ArrayBuffer(maxRecordingBytes + 2)]) {
    const { recordingId } = voice.begin()
    assert.equal(voice.takeMicrophonePermission(), true)
    const invalid = await voice.transcribe(recordingId, buffer)
    assert.equal(invalid.error.code, 'INVALID_AUDIO')
    const replay = await voice.transcribe(recordingId, buffer)
    assert.equal(replay.error.code, 'PERMISSION')
  }
})

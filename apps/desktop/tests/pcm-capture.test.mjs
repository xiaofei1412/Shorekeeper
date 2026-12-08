import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const moduleSource = readFileSync(new URL('../src/ui/pcm-capture.js', import.meta.url), 'utf8')

function createCapture(maxSamples) {
  const messages = []
  class AudioWorkletProcessor {
    port = { postMessage: value => messages.push(value) }
  }
  let Capture
  runInNewContext(moduleSource, {
    AudioWorkletProcessor, sampleRate: 16_000,
    registerProcessor: (name, processor) => {
      assert.equal(name, 'pcm-capture')
      Capture = processor
    },
  })
  return { processor: new Capture({ processorOptions: { maxSamples } }), messages }
}

test('manual stop flushes only recorded frames as mono 16 kHz PCM WAV', () => {
  const { processor, messages } = createCapture(480_000)
  assert.equal(processor.process([[Float32Array.of(-2, -0.5, 0, 0.5, 2)]]), true)
  assert.equal(messages.length, 0)
  processor.port.onmessage({ data: 'finish' })
  processor.port.onmessage({ data: 'finish' })
  assert.equal(messages.length, 1)
  assert.equal(messages[0].full, false)

  const wav = Buffer.from(messages[0].wav)
  assert.equal(wav.length, 54)
  assert.equal(wav.toString('ascii', 0, 4), 'RIFF')
  assert.equal(wav.readUInt32LE(4), 46)
  assert.equal(wav.toString('ascii', 8, 16), 'WAVEfmt ')
  assert.equal(wav.readUInt32LE(16), 16)
  assert.equal(wav.readUInt16LE(20), 1)
  assert.equal(wav.readUInt16LE(22), 1)
  assert.equal(wav.readUInt32LE(24), 16_000)
  assert.equal(wav.readUInt32LE(28), 32_000)
  assert.equal(wav.readUInt16LE(32), 2)
  assert.equal(wav.readUInt16LE(34), 16)
  assert.equal(wav.toString('ascii', 36, 40), 'data')
  assert.equal(wav.readUInt32LE(40), 10)
  assert.deepEqual([44, 46, 48, 50, 52].map(offset => wav.readInt16LE(offset)), [-32768, -16384, 0, 16383, 32767])
})

test('recording ends at exactly 30 seconds and never emits a second buffer', () => {
  const { processor, messages } = createCapture(480_000)
  const block = [Float32Array.of(...Array(128).fill(0.5))]
  processor.process([])
  for (let index = 0; index < 3749; index++) assert.equal(processor.process([block]), true)
  assert.equal(messages.length, 0)
  assert.equal(processor.process([[new Float32Array(256)]]), false)
  assert.equal(processor.process([block]), false)
  processor.port.onmessage({ data: 'finish' })
  assert.equal(messages.length, 1)
  assert.equal(messages[0].full, true)
  assert.equal(messages[0].wav.byteLength, 960_044)
  assert.equal(Buffer.from(messages[0].wav).readUInt32LE(40), 960_000)
})

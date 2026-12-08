const headerBytes = 44

class PcmCapture extends AudioWorkletProcessor {
  constructor({ processorOptions: { maxSamples } }) {
    super()
    this.buffer = new ArrayBuffer(headerBytes + maxSamples * 2)
    this.view = new DataView(this.buffer)
    this.maxSamples = maxSamples
    this.samples = 0
    this.port.onmessage = event => {
      if (event.data === 'finish') this.finish(false)
    }
  }

  process(inputs) {
    if (!this.view) return false
    const frames = inputs[0]?.[0]
    if (!frames) return true
    const count = Math.min(frames.length, this.maxSamples - this.samples)
    for (let i = 0; i < count; i++) {
      const sample = Math.max(-1, Math.min(1, frames[i]))
      this.view.setInt16(headerBytes + this.samples++ * 2, sample < 0 ? sample * 32768 : sample * 32767, true)
    }
    if (this.samples < this.maxSamples) return true
    this.finish(true)
    return false
  }

  finish(full) {
    const view = this.view
    if (!view) return
    const dataBytes = this.samples * 2
    view.setUint32(0, 0x52494646) // RIFF
    view.setUint32(4, 36 + dataBytes, true)
    view.setUint32(8, 0x57415645) // WAVE
    view.setUint32(12, 0x666d7420) // fmt
    view.setUint32(16, 16, true)
    view.setUint16(20, 1, true)
    view.setUint16(22, 1, true)
    view.setUint32(24, sampleRate, true)
    view.setUint32(28, sampleRate * 2, true)
    view.setUint16(32, 2, true)
    view.setUint16(34, 16, true)
    view.setUint32(36, 0x64617461) // data
    view.setUint32(40, dataBytes, true)
    const wav = full ? this.buffer : this.buffer.slice(0, headerBytes + dataBytes)
    this.buffer = null
    this.view = null
    this.port.postMessage({ wav, full }, [wav])
  }
}

registerProcessor('pcm-capture', PcmCapture)

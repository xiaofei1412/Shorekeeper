import { writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { join } from 'node:path'

const [desktop, playwright, config, output, ready, seconds] = process.argv.slice(2)
const { _electron } = createRequire(import.meta.url)(playwright)
const app = await _electron.launch({
  executablePath: join(desktop, 'node_modules', 'electron', 'dist', 'electron.exe'),
  args: ['.'],
  cwd: desktop,
  env: { ...process.env, SHOREKEEPER_DESKTOP_CONFIG: config },
})
try {
  const page = await app.firstWindow()
  const preview = page.getByRole('img', { name: '测试模型的三维视图' })
  const nod = page.getByRole('button', { name: '点头' })
  await preview.waitFor({ state: 'visible' })
  await nod.waitFor({ state: 'visible' })
  const startedUtc = new Date().toISOString()
  const frameTask = page.evaluate(duration => new Promise((resolve, reject) => {
    const canvas = document.querySelector('canvas')
    if (!canvas) return reject(new Error('M10A canvas missing'))
    const deltas = []
    let started, previous
    function sample(now) {
      started ??= now
      if (previous !== undefined) deltas.push(now - previous)
      previous = now
      if (now - started < duration) requestAnimationFrame(sample)
      else resolve({
        deltasMs: deltas,
        viewport: [innerWidth, innerHeight],
        canvas: [canvas.width, canvas.height],
        visible: document.visibilityState === 'visible',
        durationMs: now - started,
        firstFrameUtcMs: performance.timeOrigin + started,
      })
    }
    requestAnimationFrame(sample)
  }), Number(seconds) * 1000)
  await writeFile(ready, startedUtc)
  for (let elapsed = 0; elapsed < Number(seconds); elapsed += 4) {
    await nod.click()
    await new Promise(resolve => setTimeout(resolve, 4000))
  }
  const evidence = await frameTask
  const sorted = [...evidence.deltasMs].sort((a, b) => a - b)
  await writeFile(output, JSON.stringify({
    ...evidence, startedUtc, endedUtc: new Date().toISOString(),
    frameCount: sorted.length, p95Ms: sorted[Math.ceil(sorted.length * 0.95) - 1],
    over33Ms: sorted.filter(ms => ms > 33.4).length,
  }))
} finally {
  await app.close()
}

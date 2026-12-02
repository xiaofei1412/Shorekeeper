import { useEffect, useRef, useState } from 'react'
import {
  AnimationMixer, Color, DirectionalLight, HemisphereLight, LoopOnce, Mesh, MeshStandardMaterial, PerspectiveCamera,
  Scene, WebGLRenderer, type Object3D,
} from 'three'
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'

type PreviewState = 'loading' | 'ready' | 'failed'

function disposeModel(model: Object3D) {
  model.traverse(node => {
    if (!(node instanceof Mesh)) return
    node.geometry.dispose()
    const materials = Array.isArray(node.material) ? node.material : [node.material]
    for (const material of materials) material.dispose()
  })
}

export function AvatarPreview({ speaking }: { speaking: boolean }) {
  const [state, setState] = useState<PreviewState>('loading')
  const viewport = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const speakingRef = useRef(speaking)
  const playNod = useRef<() => void>(null)

  useEffect(() => { speakingRef.current = speaking }, [speaking])

  useEffect(() => {
    const frame = viewport.current!
    const surface = canvas.current!
    let renderer: WebGLRenderer
    try {
      renderer = new WebGLRenderer({ canvas: surface, antialias: true, alpha: true })
    } catch {
      setState('failed')
      return
    }

    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.5))
    const scene = new Scene()
    const camera = new PerspectiveCamera(34, 1, 0.1, 25)
    camera.position.set(0.4, 1.95, 5.5)
    const controls = new OrbitControls(camera, surface)
    controls.target.set(0, 1.13, 0)
    controls.enablePan = false
    controls.minDistance = 3.6
    controls.maxDistance = 7.5
    controls.minPolarAngle = 0.45
    controls.maxPolarAngle = 1.58
    controls.update()

    scene.add(new HemisphereLight(0xf1fffc, 0x739089, 2.3))
    const key = new DirectionalLight(0xfff5e6, 2.4)
    key.position.set(2, 5, 3)
    scene.add(key)
    const rim = new DirectionalLight(0xacffeb, 1.5)
    rim.position.set(-3, 2, -4)
    scene.add(rim)

    const abort = new AbortController()
    let model: Object3D | undefined
    let mixer: AnimationMixer | undefined
    let animation = 0
    const resize = new ResizeObserver(() => {
      const { clientWidth: width, clientHeight: height } = frame
      if (!width || !height) return
      camera.aspect = width / height
      camera.updateProjectionMatrix()
      renderer.setSize(width, height, false)
    })
    resize.observe(frame)

    function release() {
      if (abort.signal.aborted) return
      abort.abort()
      window.cancelAnimationFrame(animation)
      resize.disconnect()
      playNod.current = null
      surface.removeEventListener('webglcontextlost', fail)
      controls.dispose()
      mixer?.stopAllAction()
      if (model) disposeModel(model)
      renderer.dispose()
    }

    function fail() {
      release()
      setState('failed')
    }

    surface.addEventListener('webglcontextlost', fail)

    async function load() {
      try {
        const response = await fetch('/assets/avatar-preview.glb', { signal: abort.signal })
        if (!response.ok) throw new Error('Preview model unavailable')
        const asset = await new GLTFLoader().parseAsync(await response.arrayBuffer(), '')
        if (abort.signal.aborted) {
          disposeModel(asset.scene)
          return
        }
        model = asset.scene
        scene.add(model)
        const signal = model.getObjectByName('Signal')
        const clip = asset.animations.find(candidate => candidate.name === 'Nod')
        if (!(signal instanceof Mesh) || !(signal.material instanceof MeshStandardMaterial) || !clip) {
          throw new Error('Incomplete preview model')
        }
        const restingScale = signal.scale.clone()
        const activeTint = new Color(0xa8fff0)
        const dimTint = new Color(0x317f69)
        const material = signal.material
        mixer = new AnimationMixer(model)
        const nod = mixer.clipAction(clip).setLoop(LoopOnce, 1)
        playNod.current = () => { nod.reset().play() }
        let previous = performance.now()
        let speakingElapsed = 0
        const render = (now: number) => {
          const delta = Math.min((now - previous) / 1000, 0.05)
          previous = now
          mixer?.update(delta)
          speakingElapsed = speakingRef.current ? speakingElapsed + delta : 0
          const intensity = speakingRef.current ? 0.65 + 0.35 * Math.sin(speakingElapsed * 12) : 0
          signal.scale.copy(restingScale).multiplyScalar(1 + intensity * 0.38)
          material.emissive.copy(dimTint).lerp(activeTint, intensity)
          renderer.render(scene, camera)
          animation = window.requestAnimationFrame(render)
        }
        renderer.render(scene, camera)
        animation = window.requestAnimationFrame(render)
        setState('ready')
      } catch {
        if (!abort.signal.aborted) fail()
      }
    }

    void load()
    return release
  }, [])

  return (
    <section className="card avatar" aria-labelledby="avatar-title">
      <div className="avatar-heading">
        <h2 id="avatar-title">形象预览</h2>
        <span className="avatar-status" data-speaking={speaking} role="status">
          <span aria-hidden="true" className="dot" />
          {speaking ? '发声中' : '待机'}
        </span>
      </div>
      <div className="avatar-viewport" ref={viewport}>
        <canvas hidden={state !== 'ready'} ref={canvas} role="img" aria-label="测试模型的三维视图" />
        {state !== 'ready' && <p className="avatar-fallback" role="status">
          {state === 'loading' ? '正在加载形象…' : '形象预览暂不可用'}
        </p>}
      </div>
      {state === 'ready' && <div className="avatar-footer">
        <p className="subtext">拖动环绕 · 滚轮缩放</p>
        <button type="button" className="secondary" onClick={() => playNod.current?.()}>点头</button>
      </div>}
    </section>
  )
}

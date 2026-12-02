import { mkdir, writeFile } from 'node:fs/promises'
import {
  AnimationClip, CylinderGeometry, Group, Mesh, MeshStandardMaterial,
  Quaternion, QuaternionKeyframeTrack, Scene, SphereGeometry, TorusGeometry, Vector3,
} from 'three'
import { GLTFExporter } from 'three/addons/exporters/GLTFExporter.js'
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js'

// This texture-free export uses only the ArrayBuffer operation from FileReader.
globalThis.FileReader = class {
  async readAsArrayBuffer(blob) {
    this.result = await blob.arrayBuffer()
    this.onloadend()
  }
}

const scene = new Scene()
const ceramic = new MeshStandardMaterial({ color: 0xf0f6f2, roughness: 0.42 })
const slate = new MeshStandardMaterial({ color: 0x163a42, roughness: 0.54 })
const teal = new MeshStandardMaterial({ color: 0x237f75, roughness: 0.45 })
const glow = new MeshStandardMaterial({ color: 0x55e8bc, emissive: 0x317f69, roughness: 0.6 })
const sphere = new SphereGeometry(1, 24, 16)

function part(parent, geometry, material, position, scale = [1, 1, 1]) {
  const mesh = new Mesh(geometry, material)
  mesh.position.set(...position)
  mesh.scale.set(...scale)
  parent.add(mesh)
  return mesh
}

function channel(parent, radius, thickness, material, position) {
  const ring = part(parent, new TorusGeometry(radius, thickness, 8, 48), material, position)
  ring.rotation.x = Math.PI / 2
  return ring
}

part(scene, new CylinderGeometry(0.89, 0.95, 0.10, 64), slate, [0, 0.05, 0])
part(scene, new CylinderGeometry(0.83, 0.89, 0.07, 64), teal, [0, 0.13, 0])
channel(scene, 0.7, 0.012, ceramic, [0, 0.17, 0])
channel(scene, 1.15, 0.008, teal, [0, 0.025, 0])
channel(scene, 0.33, 0.035, slate, [0, 0.57, 0])
part(scene, sphere, ceramic, [0, 0.93, 0], [0.45, 0.42, 0.32])
part(scene, sphere, teal, [0, 0.90, -0.29], [0.24, 0.26, 0.12])
part(scene, sphere, slate, [0, 0.95, 0.295], [0.14, 0.14, 0.047])
const signal = part(scene, sphere, glow, [0, 0.95, 0.335], [0.084, 0.084, 0.038])
signal.name = 'Signal'
for (const side of [-1, 1]) {
  const fin = part(scene, sphere, teal, [side * 0.46, 0.93, -0.015], [0.12, 0.28, 0.135])
  fin.rotation.z = side * 0.28
  part(scene, sphere, ceramic, [side * 0.42, 0.96, 0.085], [0.07, 0.18, 0.065])
}

const head = new Group()
head.name = 'Head'
head.position.y = 1.38
scene.add(head)
part(head, new RoundedBoxGeometry(1.2, 0.78, 0.75, 4, 0.21), ceramic, [0, 0.36, 0])
part(head, new RoundedBoxGeometry(1.00, 0.49, 0.16, 4, 0.075), slate, [0, 0.34, 0.36])
for (const side of [-1, 1]) {
  part(head, sphere, glow, [side * 0.22, 0.355, 0.438], [0.055, 0.08, 0.018])
  part(head, sphere, teal, [side * 0.60, 0.34, 0], [0.105, 0.16, 0.15])
}
for (const y of [0.3, 0.41, 0.52]) {
  part(head, new RoundedBoxGeometry(0.35, 0.045, 0.055, 2, 0.02), teal, [0, y, -0.378])
}
part(head, new CylinderGeometry(0.026, 0.041, 0.16, 16), slate, [0.24, 0.79, 0])
part(head, sphere, glow, [0.24, 0.88, 0], [0.062, 0.062, 0.062])

const axis = new Vector3(1, 0, 0)
const rotations = [0, 0.29, -0.10, 0].flatMap(angle => new Quaternion().setFromAxisAngle(axis, angle).toArray())
const nod = new AnimationClip('Nod', 0.9, [new QuaternionKeyframeTrack('Head.quaternion', [0, 0.31, 0.61, 0.9], rotations)])
const glb = await new GLTFExporter().parseAsync(scene, { binary: true, animations: [nod] })
const assets = new URL('../dist/ui/assets/', import.meta.url)
await mkdir(assets, { recursive: true })
await writeFile(new URL('avatar-preview.glb', assets), new Uint8Array(glb))

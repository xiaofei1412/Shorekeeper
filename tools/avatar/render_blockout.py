"""Render Blender review images without changing the saved gray model."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

import bpy
from mathutils import Vector


FULL_VIEWS = {
    "front": (0, -1, 0),
    "side": (1, 0, 0),
    "back": (0, 1, 0),
}
DETAIL_VIEWS = {
    "face": ((0, -0.10, 1.615), (0, -1, 0), 0.24),
    "hand": ((0.407, -0.023, 0.945), (-0.65, -1, 0.12), 0.23),
    "portrait": ((0, -0.01, 1.53), (-0.74, -1, 0.10), 0.52),
}
TORSO_VIEWS = {"torso-front": FULL_VIEWS["front"], "torso-side": FULL_VIEWS["side"]}
DEFAULT_VIEWS = (*FULL_VIEWS, "face", "hand")
UP = Vector((0, 0, 1))


def framing(scene, view):
    if view in DETAIL_VIEWS:
        target, direction, scale = DETAIL_VIEWS[view]
        return Vector(target), Vector(direction).normalized(), scale, (960, 960)

    if view in TORSO_VIEWS:
        torso = scene.objects["Torso_Base"]
        points = [torso.matrix_world @ Vector(point) for point in torso.bound_box]
        bottom = min(point.z for point in points)
        top = max(point.z for point in points)
        target = Vector((0, 0, (bottom + top) / 2))
        return target, Vector(TORSO_VIEWS[view]), 1.18 * (top - bottom), (960, 960)

    vertices = [
        obj.matrix_world @ Vector(point)
        for obj in scene.objects
        if obj.type == "MESH" and not obj.hide_render
        for point in obj.bound_box
    ]
    floor = min(point.z for point in vertices)
    top = max(point.z for point in vertices)
    # All three projections use the same fit, so their proportions compare directly.
    half_width = max(max(abs(point.x), abs(point.y)) for point in vertices)
    scale = max((top - floor) * 1.17, 2 * half_width * 1.17 * 1200 / 1000)
    target = Vector((0, 0, (top + floor) / 2))
    return target, Vector(FULL_VIEWS[view]), scale, (1000, 1200)


def at_subject(obj, target):
    obj.rotation_euler = (target - obj.location).to_track_quat("-Z", "Y").to_euler()


def make_object(scene, disposable, name, data, location):
    obj = bpy.data.objects.new(name, data)
    disposable.extend((obj, data))
    scene.collection.objects.link(obj)
    obj.location = location
    return obj


def make_sweep(scene, disposable, target, toward, across):
    # Continue the background below the soles in the level orthos.
    origin = Vector((target.x, target.y, -0.32))
    away = -toward
    sweep = [(-8.0, 0.0)]
    for step in range(25):
        angle = step * math.pi / 48
        sweep.append((1.1 + 1.7 * math.sin(angle), 1.7 * (1 - math.cos(angle))))
    sweep.append((2.8, 12.0))
    vertices = [
        origin + away * depth + UP * height + across * offset
        for depth, height in sweep
        for offset in (-8, 8)
    ]
    faces = [
        (2 * i + 1, 2 * i, 2 * i + 2, 2 * i + 3) for i in range(len(sweep) - 1)
    ]
    mesh = bpy.data.meshes.new("Backdrop")
    backdrop = make_object(scene, disposable, "Backdrop", mesh, (0, 0, 0))
    mesh.from_pydata(vertices, [], faces)
    for face in mesh.polygons:
        face.use_smooth = True

    material = bpy.data.materials.new("Slate")
    disposable.append(material)
    shader = material.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = (0.092, 0.138, 0.185, 1.0)
    shader.inputs["Roughness"].default_value = 0.85
    mesh.materials.append(material)
    return backdrop


def make_lights(scene, disposable, target, toward, across):
    for name, side, depth, height, power, size, color in (
        ("Key", -1.5, 2.0, 1.6, 325, 1.6, (1.00, 0.97, 0.94)),
        ("Fill", 1.5, 1.1, 0.75, 80, 2.2, (0.83, 0.92, 1.00)),
        ("Rim", 0.5, -1.55, 1.55, 335, 1.7, (0.80, 0.91, 1.00)),
    ):
        light = bpy.data.lights.new(name, "AREA")
        light.energy = power
        light.size = size
        light.color = color
        position = target + across * side + toward * depth + UP * height
        obj = make_object(scene, disposable, name, light, position)
        at_subject(obj, target)


def render_evidence(
    output_path: Path, view: str, saved_frame: dict | None = None, *, transparent: bool = False
) -> dict:
    """Capture the current scene's current pose in a fixed review view."""
    output_path = Path(output_path).resolve()
    if output_path.exists():
        raise FileExistsError(output_path)
    if not output_path.parent.is_dir():
        raise NotADirectoryError(output_path.parent)

    source = bpy.context.scene
    if saved_frame is None:
        target, direction, scale, resolution = framing(source, view)
    else:
        target = Vector(saved_frame["target_m"])
        direction = Vector(saved_frame["toward_camera"])
        scale = saved_frame["ortho_scale_m"]
        resolution = saved_frame["pixels"]
    toward = Vector((direction.x, direction.y, 0)).normalized()
    across = toward.cross(UP).normalized()
    studio = bpy.data.scenes.new("M13A Studio")
    disposable = [studio]
    try:
        objects = (source.objects["Torso_Base"],) if view in TORSO_VIEWS else source.objects
        for obj in objects:
            if obj.type in {"MESH", "ARMATURE", "EMPTY"}:
                studio.collection.objects.link(obj)

        world = bpy.data.worlds.new("Studio Ambience")
        disposable.append(world)
        ambient = world.node_tree.nodes.get("Background")
        ambient.inputs["Color"].default_value = (0.35, 0.42, 0.52, 1.0)
        ambient.inputs["Strength"].default_value = 0.26
        studio.world = world
        backdrop = make_sweep(studio, disposable, target, toward, across)
        make_lights(studio, disposable, target, toward, across)

        lens = bpy.data.cameras.new("Orthographic review")
        lens.type = "ORTHO"
        lens.ortho_scale = scale
        camera = make_object(studio, disposable, "Review camera", lens, target + direction * 4)
        at_subject(camera, target)
        studio.camera = camera
        studio.render.engine = "CYCLES"
        studio.cycles.samples = 24
        studio.cycles.use_denoising = True
        studio.view_settings.view_transform = "AgX"
        studio.view_settings.look = "AgX - Medium High Contrast"
        studio.render.resolution_x, studio.render.resolution_y = resolution
        studio.render.resolution_percentage = 100
        studio.render.fps = source.render.fps
        studio.render.fps_base = source.render.fps_base
        studio.render.image_settings.file_format = "PNG"
        if transparent:
            backdrop.visible_camera = False
            studio.render.film_transparent = True
            studio.render.image_settings.color_mode = "RGBA"
        studio.render.filepath = str(output_path)
        studio.frame_set(source.frame_current, subframe=source.frame_subframe)
        bpy.ops.render.render(write_still=True, scene=studio.name)
    finally:
        bpy.data.batch_remove(ids=disposable)

    return {
        "view": view,
        "file": output_path.name,
        "pixels": list(resolution),
        "ortho_scale_m": scale,
        "target_m": list(target),
        "toward_camera": list(direction),
        "sha256": hashlib.sha256(output_path.read_bytes()).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--report-dir", required=True, type=Path)
    parser.add_argument(
        "--framing-from", type=Path,
        help="Replay cameras from an existing renders.json, with the portrait preset if missing",
    )
    parser.add_argument("--transparent", action="store_true", help="Preserve the subject's alpha mask")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--views", nargs="+", choices=(*FULL_VIEWS, *DETAIL_VIEWS))
    selection.add_argument("--torso-only", action="store_true", help="Render front and side of Torso_Base")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else [])
    views = tuple(TORSO_VIEWS) if args.torso_only else tuple(args.views or DEFAULT_VIEWS)
    if len(set(views)) != len(views):
        parser.error("each view can only be requested once")
    paths = {view: args.output_dir / f"{view}.png" for view in views}
    report_path = args.report_dir / "renders.json"
    for path in (*paths.values(), report_path):
        if path.exists():
            raise FileExistsError(path)
        if not path.parent.is_dir():
            raise NotADirectoryError(path.parent)

    saved_frames = {}
    provenance = {}
    if args.framing_from:
        raw_frames = args.framing_from.read_bytes()
        frames = json.loads(raw_frames)["renders"]
        saved_frames = {frame["view"]: frame for frame in frames}
        missing = set(views) - set(saved_frames) - {"portrait"}
        if len(saved_frames) != len(frames) or missing:
            parser.error("framing file has duplicate or missing frames for the selected views")
        provenance["framing_source_sha256"] = hashlib.sha256(raw_frames).hexdigest()

    bpy.ops.wm.open_mainfile(filepath=str(args.source.resolve()))
    bpy.context.scene.frame_set(1)
    renders = [
        render_evidence(path, view, saved_frames.get(view), transparent=args.transparent)
        for view, path in paths.items()
    ]
    with report_path.open("x", encoding="utf-8") as report:
        json.dump(
            {
                "blender": bpy.app.version_string,
                "source": args.source.name,
                "frame": bpy.context.scene.frame_current,
                "transparent_background": args.transparent,
                **provenance,
                "renders": renders,
            },
            report,
            indent=2,
        )
        report.write("\n")


if __name__ == "__main__":
    main()

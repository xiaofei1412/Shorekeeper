"""Reopen the B2 facial and hand study, check its assets, and render locked comparison views."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_b2_study import B1_SHA, DIGITS, material, place_camera


VIEWS = {
    "face-front": ((.00, -.022, 1.623), (0., -1., .012), .278, (900, 1000)),
    "face-quarter": ((.012, -.024, 1.623), (.63, -1., .025), .283, (900, 1000)),
    "ear-profile": ((.034, -.004, 1.622), (1., -.18, .016), .259, (900, 1000)),
    "hand-L": ((.401, -.021, .981), (.17, 1., .09), .180, (820, 1000)),
    "hand-R": ((-.401, -.021, .981), (-.17, 1., .09), .180, (820, 1000)),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def bone_data(rig):
    return {b.name: (b.parent.name if b.parent else None, [list(row) for row in b.matrix_local])
            for b in rig.data.bones}


def vertices(obj):
    return [v.co.copy() for v in obj.data.vertices]


def difference(a, b):
    return max((p-q).length for p, q in zip(a, b, strict=True))


def snapshot(path):
    bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False)
    scene = bpy.context.scene
    return {
        "rig": bone_data(scene.objects["Body_Rig"]),
        "body": vertices(scene.objects["Body_Surface"]),
        "ear": {side: vertices(scene.objects["Ear"+side]) for side in (".L", ".R")},
        "lip": {name: vertices(scene.objects[name]) for name in ("Upper_Lip", "Lower_Lip")},
    }


def evaluation(obj):
    source = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = source.to_mesh()
    try:
        mesh.calc_loop_triangles()
        geometry = [source.matrix_world @ v.co for v in mesh.vertices]
        return geometry, [tuple(t.vertices) for t in mesh.loop_triangles]
    finally:
        source.to_mesh_clear()


def tree_from(geometry):
    return BVHTree.FromPolygons(*geometry, all_triangles=True)


def check_lips(scene, baseline):
    upper, lower = (vertices(scene.objects[name]) for name in ("Upper_Lip", "Lower_Lip"))
    # Each column starts at the same rest lip contact line.
    seam = difference(upper[::4], lower[::4])
    require(seam < 1e-6, "The rest lip contacts separate")
    return {
        "seam_m": seam, "upper_sculpt_m": difference(baseline["lip"]["Upper_Lip"], upper),
        "lower_sculpt_m": difference(baseline["lip"]["Lower_Lip"], lower),
    }


def check_blink(scene):
    lids = scene.objects["Eyes_Lids"]
    keys = lids.data.shape_keys.key_blocks
    require(list(keys.keys()) == ["Basis", "Blink"], "Blink shape key changed")
    shape = keys["Blink"]
    lashes = scene.objects["Upper lash strands"]
    open_lashes = evaluation(lashes)[0]
    shape.value = 1.
    bpy.context.view_layer.update()
    lash_motion = difference(open_lashes, evaluation(lashes)[0])
    require(lash_motion > .003, "The upper lashes do not follow the lid shape key")
    shape.value = 0.
    bpy.context.view_layer.update()
    body = tree_from(evaluation(scene.objects["Body_Surface"]))
    figures = {}
    for suffix in (".L", ".R"):
        eye = [evaluation(scene.objects[name+suffix]) for name in ("Sclera", "Iris", "Pupil")]
        eye_trees = [tree_from(geometry) for geometry in eye]
        probes = [sum((cloud[i] for i in face), Vector())/3
                  for cloud, triangles in eye for face in triangles]
        seen = {}
        for name, angle in (("front", 0.), ("quarter", .60 if suffix == ".L" else -.60)):
            direction = Vector((-angle, 1., 0.)).normalized()

            def visible(lid, points):
                winner = []
                for point in points:
                    start = point-direction*.32
                    hit = [tree.ray_cast(start, direction, .45)[3] for tree in (body, lid, *eye_trees)]
                    closest = min(((distance, index) for index, distance in enumerate(hit)
                                   if distance is not None), default=(0., -1))[1]
                    if closest >= 2:
                        winner.append(point)
                return winner

            shape.value = 0.
            bpy.context.view_layer.update()
            open_points = visible(tree_from(evaluation(lids)), probes)
            require(len(open_points) > 35, f"{suffix} {name}: insufficient visible eye surface in open pose")
            shape.value = 1.
            bpy.context.view_layer.update()
            exposed = visible(tree_from(evaluation(lids)), open_points)
            require(not exposed, f"{suffix} {name}: {len(exposed)} ocular samples remain visible at full blink")
            shape.value = 0.
            bpy.context.view_layer.update()
            reopens = len(visible(tree_from(evaluation(lids)), open_points))
            require(reopens == len(open_points), f"{suffix} {name}: blink did not return to open")
            seen[name] = {"open_visible": len(open_points), "closed_visible": len(exposed), "reopened": reopens}
        figures[suffix] = seen
    return {"eyelid_occlusion": figures, "lash_motion_m": lash_motion}


def check_hands(scene, baseline):
    rig, body = scene.objects["Body_Rig"], scene.objects["Body_Surface"]
    current = vertices(body)
    require(len(current) == len(baseline["body"]), "The original vertex correspondences changed")
    moved = [(i, (v-old).length) for i, (v, old) in enumerate(zip(current, baseline["body"], strict=True))
             if (v-old).length > .000001]
    require(all(abs(current[i].x) > .338 and .90 < current[i].z < 1.084 for i, _ in moved),
            "The body sculpt moved vertices outside the hand study")
    touched = {side: [i for i, _ in moved if current[i].x*sign > 0.]
               for side, sign in ((".L", 1), (".R", -1))}
    require(all(len(ids) > 100 for ids in touched.values()), "Both hands must contain modeled relief")
    nails = [scene.objects["Nail."+digit+side] for side in (".L", ".R") for digit in DIGITS]
    for obj in nails:
        require(obj.parent == rig and len(obj.modifiers) == 1 and obj.modifiers[0].object == rig,
                "Nail must use the B1 armature")
        require(all(0 < len(v.groups) <= 4 and abs(sum(g.weight for g in v.groups)-1) < 1e-5
                    for v in obj.data.vertices), f"Bad nail weights on {obj.name}")
    rest, poses = {}, {}
    for name, frame in (("rest", 1), ("curl", 91), ("deep_curl", 101), ("return", 111)):
        scene.frame_set(frame)
        skin = evaluation(body)
        tree = tree_from(skin)
        samples = {**{side: [skin[0][i] for i in ids] for side, ids in touched.items()},
                   **{obj.name: evaluation(obj)[0] for obj in nails}}
        if not rest:
            rest = samples
        motion = {part: difference(rest[part], cloud) for part, cloud in samples.items()}
        attachment = {}
        for obj in nails:
            gaps, depth = [], []
            for point in samples[obj.name]:
                nearest, normal, _, distance = tree.find_nearest(point)
                gaps.append(distance)
                if (point-nearest).dot(normal) < 0.:
                    depth.append(distance)
            attachment[obj.name] = dict(gap_m=max(gaps), max_inside_m=max(depth, default=0.))
            require(max(gaps) < .0025, f"{obj.name} floats off the underlying skin at {name}")
            require(max(depth, default=0.) < .001, f"{obj.name} penetrates the skin at {name}")
        if name == "return":
            require(max(motion.values()) < .0001, "Hand or nail failed to return")
        if name in ("curl", "deep_curl"):
            require(min(motion.values()) > .004, "A hand or nail failed to move")
        poses[name] = {"frame": frame, "vertex_motion_m": motion, "nail_clearance": attachment}
    scene.frame_set(1)
    return {"max_sculpt_m": max(distance for _, distance in moved),
            "vertices_sculpted": {side: len(ids) for side, ids in touched.items()}, "poses": poses}


def render_state(scene):
    cam, render = scene.camera, scene.render
    bpy.context.view_layer.update()
    return {
        "camera": [list(row) for row in cam.matrix_world],
        "orthographic_m": cam.data.ortho_scale,
        "shift": [cam.data.shift_x, cam.data.shift_y],
        "resolution": [render.resolution_x, render.resolution_y, render.resolution_percentage],
        "pixel_aspect": [render.pixel_aspect_x, render.pixel_aspect_y],
        "frame": scene.frame_current,
        "lights": {o.name: {"position": [list(row) for row in o.matrix_world], "watt": o.data.energy}
                   for o in scene.objects if o.type == "LIGHT"},
        "view_transform": scene.view_settings.view_transform,
    }


def render_studies(scene, output):
    output.mkdir(parents=True, exist_ok=True)
    require(not any(output.iterdir()), "Use an empty render output")
    cam = scene.camera
    grey = material("Review override | neutral matte clay", (.38, .38, .38), .66)
    view = bpy.context.view_layer
    blink = scene.objects["Eyes_Lids"].data.shape_keys.key_blocks["Blink"]
    views = {}

    def take(name, config, frame, closure, pairs):
        scene.frame_set(frame)
        blink.value = closure
        target, direction, scale, resolution = config
        place_camera(cam, target, direction, scale)
        scene.render.resolution_x, scene.render.resolution_y = resolution
        state = render_state(scene)
        rendered = []
        for variant in (("gray", "color") if pairs else ("color",)):
            view.material_override = grey if variant == "gray" else None
            require(render_state(scene) == state, f"Framing changed for {name}")
            filename = f"{name}-{variant}.png"
            scene.render.filepath = str(output/filename)
            bpy.ops.render.render(write_still=True)
            require((output/filename).stat().st_size > 4096, f"Render missing for {name}")
            rendered.append(filename)
        views[name] = {"settings": state, "blink": closure, "images": rendered}

    for name, config in VIEWS.items():
        take(name, config, 1, 0., True)
    take("face-blink-half", VIEWS["face-front"], 1, .5, False)
    take("face-blink-closed", VIEWS["face-front"], 1, 1., False)
    take("face-quarter-closed", VIEWS["face-quarter"], 1, 1., False)
    take("hand-L-curl", VIEWS["hand-L"], 91, 0., False)
    take("hand-L-deep", VIEWS["hand-L"], 101, 0., False)
    take("hand-R-deep", VIEWS["hand-R"], 101, 0., False)
    palm = ((.395, -.028, .984), (.60, -.85, .025), .180, (820, 1000))
    take("hand-L-palm", palm, 1, 0., False)
    take("hand-L-palm-deep", palm, 101, 0., False)
    take("hand-L-return", VIEWS["hand-L"], 111, 0., False)
    scene.frame_set(1)
    blink.value = 0.
    view.material_override = None
    return views


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    parser.add_argument("--render-dir", type=Path)
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:])
    args.report_dir.mkdir(parents=True, exist_ok=True)
    output = args.report_dir/"study-validation.json"
    require(not output.exists(), "Use a new report directory")
    study = args.study.resolve()
    baseline_path = args.baseline.resolve()
    require(hashlib.sha256(baseline_path.read_bytes()).hexdigest() == B1_SHA, "B1 input hash differs")
    baseline = snapshot(baseline_path)
    bpy.ops.wm.open_mainfile(filepath=str(study), load_ui=False)
    scene = bpy.context.scene
    require(scene.frame_current == 1 and scene.unit_settings.system == "METRIC"
            and scene.unit_settings.scale_length == 1., "Expected B1 meter units at frame 1")
    require(bone_data(scene.objects["Body_Rig"]) == baseline["rig"], "B1 bone hierarchy or poses changed")
    require(len(baseline["rig"]) == 50, "Expected original fifty bones")
    ears = {side: difference(vertices(scene.objects["Ear"+side]), original)
            for side, original in baseline["ear"].items()}
    require(all(.001 < delta < .010 for delta in ears.values()), f"Ear relief delta outside expected range: {ears}")
    for side, original in baseline["ear"].items():
        sculpted = vertices(scene.objects["Ear"+side])
        require(all(a.y == b.y and a.z == b.z for a, b in zip(original, sculpted, strict=True)),
                f"{side} ear profile drifted outside its original side silhouette")
    hairs = {name: len(scene.objects["Silhouette fibres "+name].data.vertices)
             for name in ("Sweep.Main", "Sweep.Tuck")}
    require(min(hairs.values()) > 300, "Missing editable hair fibres")
    report = {
        "blender": bpy.app.version_string,
        "input_sha256": B1_SHA,
        "study_sha256": hashlib.sha256(study.read_bytes()).hexdigest(),
        "unchanged_rest_bones": len(baseline["rig"]),
        "ear_max_change_m": ears,
        "front_hair_relief_vertices": hairs,
        "lips": check_lips(scene, baseline),
        "blink": check_blink(scene),
        "hands": check_hands(scene, baseline),
    }
    if args.render_dir:
        report["views"] = render_studies(scene, args.render_dir.resolve())
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    print(f"Verified B2 face and hand study: {output}")


if __name__ == "__main__":
    main()

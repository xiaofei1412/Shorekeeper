"""Reopen B1, measure the body, check both fits, and import each GLB into an empty scene."""

import argparse
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import sys

import bmesh
import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_b1 import BODY, FRAMES, GARMENTS, RETURNS, RIG, SOURCE_SHA, show_garment


def require(condition, message):
    if not condition:
        raise ValueError(message)


def topology(obj):
    mesh = bmesh.new()
    mesh.from_mesh(obj.data)
    unseen = set(mesh.verts)
    components = 0
    while unseen:
        stack = [unseen.pop()]
        components += 1
        while stack:
            for edge in stack.pop().link_edges:
                for vertex in edge.verts:
                    if vertex in unseen:
                        unseen.remove(vertex)
                        stack.append(vertex)
    result = {
        "vertices": len(mesh.verts), "faces": len(mesh.faces), "components": components,
        "nonmanifold_edges": sum(not edge.is_manifold for edge in mesh.edges),
        "degenerate_faces": sum(face.calc_area() < 1e-13 for face in mesh.faces),
    }
    mesh.free()
    return result


def evaluated(obj):
    view = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = view.to_mesh()
    try:
        mesh.calc_loop_triangles()
        return ([view.matrix_world @ v.co for v in mesh.vertices],
                [tuple(tri.vertices) for tri in mesh.loop_triangles])
    finally:
        view.to_mesh_clear()


def bones(rig):
    return {bone.name: {
        "parent": bone.parent.name if bone.parent else None,
        "head_m": list(bone.head_local), "tail_m": list(bone.tail_local),
        "deform": bone.use_deform,
    } for bone in rig.data.bones}


def check_skin(obj, rig):
    armatures = [m for m in obj.modifiers if m.type == "ARMATURE"]
    require(len(armatures) == 1 and armatures[0].object == rig,
            f"{obj.name}: expected the common armature")
    sizes = []
    for vertex in obj.data.vertices:
        sizes.append(len(vertex.groups))
        require(0 < sizes[-1] <= 4 and abs(sum(g.weight for g in vertex.groups)-1) < 1e-5,
                f"{obj.name}: invalid skin weights")
        require(all(obj.vertex_groups[g.group].name in rig.data.bones for g in vertex.groups),
                f"{obj.name}: vertex group does not resolve to a bone")
    return max(sizes)


def measure(body, previous, section_tool):
    spec = importlib.util.spec_from_file_location("m13a3_sections", section_tool)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    scene = bpy.context.scene
    planes = tool.section_planes(scene)
    geometry = tool.mesh_geometry(body, bpy.context.evaluated_depsgraph_get())
    report = {}
    for name, height in planes.items():
        earlier = previous["source"]["sections"][name]
        require(abs(height-earlier["z_m"]) < 1e-6, f"Section plane drifted for {name}")
        loops = tool.section_loops(geometry, height)
        core = [loop for loop in loops if tool.inside((0., .015), loop)]
        require(len(core) == 1 and all(tool.simple_outline(loop) for loop in loops),
                f"Expected one simple torso outline and disjoint simple limb cuts for {name}")
        outline = core[0]
        require(not any(tool.loops_overlap(outline, loop) for loop in loops if loop is not outline),
                f"Limb overlaps the core section: {name}")
        perimeter = math.fsum(math.dist(a, b) for a, b in tool.polygon_edges(outline))
        delta = perimeter-earlier["target_m"]
        require(abs(delta) <= tool.TOLERANCE_M, f"{name}: perimeter tolerance exceeded ({delta:g} m)")
        x, y = zip(*outline, strict=True)
        report[name] = dict(z_m=height, target_m=earlier["target_m"], perimeter_m=perimeter,
                            delta_m=delta, delta_from_v05_m=perimeter-earlier["perimeter_m"],
                            width_m=max(x)-min(x), depth_m=max(y)-min(y), total_loops=len(loops))
    return report


def displacement(origin, posed):
    return max((a-b).length for a, b in zip(origin, posed, strict=True))


def cloud_distance(source, imported):
    def maximum_nearest(query, target):
        tree = KDTree(len(target))
        for i, point in enumerate(target):
            tree.insert(point, i)
        tree.balance()
        return max(tree.find(point)[2] for point in query)
    return max(maximum_nearest(source, imported), maximum_nearest(imported, source))


def skin_contact(body, garment):
    body_vertices, body_faces = body
    cloth_vertices, cloth_faces = garment
    body_tree = BVHTree.FromPolygons(body_vertices, body_faces, all_triangles=True)
    cloth_tree = BVHTree.FromPolygons(cloth_vertices, cloth_faces, all_triangles=True)
    pairs = body_tree.overlap(cloth_tree)
    samples = {i for _, face in pairs for i in cloth_faces[face]}
    penetrations = []
    for i in samples:
        point = cloth_vertices[i]
        nearest, normal, _, distance = body_tree.find_nearest(point)
        if distance > .001 and (point-nearest).dot(normal) < 0:
            penetrations.append((distance, list(point)))
    penetrations.sort(reverse=True)
    return dict(overlap_pairs=len(pairs), inside_vertices_over_1mm=len(penetrations),
                deepest_m=penetrations[0][0] if penetrations else 0,
                samples=penetrations[:5])


def camera(scene):
    data = bpy.data.cameras.new("Review")
    obj = bpy.data.objects.new("Review", data)
    scene.collection.objects.link(obj)
    scene.camera = obj
    data.type = "ORTHO"
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.render.image_settings.file_format = "PNG"
    shading = scene.display.shading
    shading.light = "STUDIO"
    shading.color_type = "MATERIAL"
    shading.show_shadows = True
    shading.show_cavity = True
    shading.cavity_type = "BOTH"
    shading.background_type = "WORLD"
    if scene.world is None:
        scene.world = bpy.data.worlds.new("Review world")
    scene.world.color = (.14, .14, .14)
    scene.render.film_transparent = False
    return obj


def render(scene, cam, path, target, direction, scale, resolution):
    delta = Vector(direction).normalized()
    cam.location = Vector(target) + 3*delta
    cam.rotation_euler = (-delta).to_track_quat("-Z", "Y").to_euler()
    cam.data.ortho_scale = scale
    scene.render.resolution_x, scene.render.resolution_y = resolution
    scene.render.resolution_percentage = 100
    scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)


def images(scene, out, index, body_only=False):
    cam = camera(scene)
    label = "surface" if body_only else f"fit-{index+1}"
    # Use the same full-frame orthographic scale for corresponding silhouettes.
    overall = {"front": (0, -1, 0), "side": (1, 0, 0), "back": (0, 1, 0)}
    scene.frame_set(1)
    for name, direction in overall.items():
        render(scene, cam, out/f"{label}-rest-{name}.png", (0, 0, .88),
               direction, 1.89, (500, 660))

    if body_only:
        views = {
            "head-neck": ((0, 0, 1.53), (.38, -1, .05), .48),
            "shoulder-axilla": ((.105, 0, 1.31), (.52, -1, .03), .51),
            "hips-knees": ((0, .012, .72), (.45, -1, .05), .64),
            "hand-L": ((.398, -.02, .998), (.12, -1, .12), .23),
            "hand-R": ((-.398, -.02, .998), (-.12, -1, .12), .23),
        }
        for name, (target, direction, scale) in views.items():
            render(scene, cam, out/f"{label}-{name}.png", target, direction, scale, (540, 540))
        return

    poses = {
        "turn": ((0, 0, 1.32), (.48, -1, .14), .62),
        "raise": ((0, 0, 1.40), (.12, -1, .03), 1.02),
        "elbow": ((.29, -.045, 1.24), (.80, -.82, .12), .51),
        "knee": ((.04, -.08, .51), (.95, -.38, .05), .80),
        "fingers": ((.399, -.040, 1.00), (.40, -1, -.05), .20),
        "deep_fingers": ((.394, -.037, 1.01), (.55, -1, -.05), .22),
    }
    for pose, (target, direction, scale) in poses.items():
        scene.frame_set(FRAMES[pose])
        render(scene, cam, out/f"{label}-{pose}.png", target, direction, scale, (540, 540))
    scene.frame_set(RETURNS[-1])
    render(scene, cam, out/f"{label}-return.png", (.07, 0, .88), (.43, -1, .08), 1.89, (500, 660))
    scene.frame_set(1)


def snapshot(scene, body, shirt, first, inspect_contacts=False):
    rest, frames, report = {}, {}, {}
    for name, frame in (*FRAMES.items(), *((f"return-{i}", f) for i, f in enumerate(RETURNS, 1))):
        scene.frame_set(first+frame-1)
        a, b = evaluated(body), evaluated(shirt)
        current = [a[0], b[0]]
        if name == "rest":
            rest = current
        frames[name] = current
        metrics = {"body_motion_m": displacement(rest[0], current[0]),
                   "garment_motion_m": displacement(rest[1], current[1])}
        if name.startswith("return"):
            require(max(metrics.values()) < .00025, f"{shirt.name} {name} failed to return")
        elif name != "rest":
            require(metrics["body_motion_m"] > .005, f"No body deformation in {name}")
            if name == "turn" or (shirt.name == GARMENTS[1] and name in ("raise", "elbow", "knee")):
                require(metrics["garment_motion_m"] > .005, f"No garment deformation in {name}")
        if inspect_contacts:
            metrics["contact"] = skin_contact(a, b)
        report[name] = metrics
    scene.frame_set(first)
    return frames, report


def action_bounds(rig):
    data = rig.animation_data
    require(data is not None, "Imported rig has no animation")
    if data.action:
        return tuple(data.action.frame_range)
    strips = [strip for track in data.nla_tracks for strip in track.strips]
    require(len(strips) == 1, "Expected a single imported fitting action")
    return strips[0].frame_start, strips[0].frame_end


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset-dir", type=Path, required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    parser.add_argument("--v05-sections", type=Path, required=True)
    parser.add_argument("--section-tool", type=Path, required=True)
    parser.add_argument("--render-dir", type=Path)
    parser.add_argument("--skip-import", action="store_true", help="Review a candidate before publishing GLBs")
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:])
    args.report_dir.mkdir(parents=True, exist_ok=True)
    if args.render_dir:
        args.render_dir = args.render_dir.resolve()
        args.render_dir.mkdir(parents=True, exist_ok=True)
    path = (args.asset_dir/"shore-avatar-b1.blend").resolve()
    report_path = args.report_dir/"validation.json"
    require(not report_path.exists(), "Use a new report directory")
    prior = json.loads(args.v05_sections.read_text(encoding="utf-8"))
    require(prior["source"]["sha256"] == SOURCE_SHA, "Section report does not match the approved source")
    bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False)
    scene = bpy.context.scene
    require(scene.frame_current == 1 and scene.unit_settings.system == "METRIC"
            and scene.unit_settings.scale_length == 1., "Expected frame 1 and meter units")
    rig, body = scene.objects[RIG], scene.objects[BODY]
    source_bones = bones(rig)
    require(len(source_bones) == 50 and source_bones["root"]["parent"] is None, "Invalid bone hierarchy")
    body_topology = topology(body)
    require(body_topology["components"] == 1 and body_topology["nonmanifold_edges"] == 0
            and body_topology["degenerate_faces"] == 0, "Expected one closed, non-degenerate body")
    lids = scene.objects["Eyes_Lids"].data.shape_keys
    require(lids and "Blink" in lids.key_blocks, "Missing original blink shape")
    skin = {obj.name: check_skin(obj, rig) for obj in scene.objects if obj.type == "MESH"}
    z_min = min((obj.matrix_world @ Vector(v)).z for obj in scene.objects if obj.type == "MESH"
                for v in obj.bound_box)
    require(abs(z_min) < .00001, f"Rest foot support drifted to Z={z_min:g}")
    report = dict(blender=bpy.app.version_string, input_v05_sha256=SOURCE_SHA,
                  ground_z_m=z_min, topology=body_topology, bones=source_bones,
                  skin_max_influences=skin, source_fits={}, imports={},
                  files={p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in
                         (path, args.asset_dir/"fit-1.glb", args.asset_dir/"fit-2.glb")})
    source_frames = []
    if args.render_dir:
        for name in GARMENTS:
            obj = scene.objects[name]
            obj.hide_set(True)
            obj.hide_render = True
        for name in ("Boot.L", "Boot.R", "Sole.L", "Sole.R"):
            scene.objects[name].hide_render = True
        images(scene, args.render_dir, 0, body_only=True)
        for name in ("Boot.L", "Boot.R", "Sole.L", "Sole.R"):
            scene.objects[name].hide_render = False

    for i, name in enumerate(GARMENTS):
        show_garment(i)
        frames, poses = snapshot(scene, body, scene.objects[name], 1, inspect_contacts=True)
        source_frames.append(frames)
        report["source_fits"][name] = dict(sections=measure(body, prior, args.section_tool), poses=poses)
        if args.render_dir:
            images(scene, args.render_dir, i)

    if not args.skip_import:
        for i, name in enumerate(GARMENTS):
            bpy.ops.wm.read_factory_settings(use_empty=True)
            scene = bpy.context.scene
            scene.render.fps = 24
            require(not scene.objects, "Round trip must use an empty scene")
            bpy.ops.import_scene.gltf(filepath=str((args.asset_dir/f"fit-{i+1}.glb").resolve()))
            rig = next(obj for obj in scene.objects if obj.type == "ARMATURE")
            imported = bones(rig)
            require({key: item["parent"] for key, item in imported.items()} ==
                    {key: item["parent"] for key, item in source_bones.items()}, "Import bone hierarchy differs")
            require(len([obj for obj in scene.objects if obj.type == "ARMATURE"]) == 1, "Expected one rig")
            require(GARMENTS[1-i] not in scene.objects, "The other trial garment was exported")
            body, shirt = scene.objects[BODY], scene.objects[name]
            check_skin(body, rig)
            check_skin(shirt, rig)
            start, end = action_bounds(rig)
            require(abs(end-start-(RETURNS[-1]-1)) < .1, "Import animation duration differs")
            frames, poses = snapshot(scene, body, shirt, round(start))
            for pose, clouds in frames.items():
                errors = [cloud_distance(before, after) for before, after in
                          zip(source_frames[i][pose], clouds, strict=True)]
                require(max(errors) < .00025, f"{name} imported {pose} diverges from source: {errors}")
                poses[pose]["source_vs_import_m"] = errors
            report["imports"][name] = dict(action_range=[start, end], poses=poses)

    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    print(f"Verified B1: {report_path}")


if __name__ == "__main__":
    main()

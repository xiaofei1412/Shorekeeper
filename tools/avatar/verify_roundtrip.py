"""Export the M13A gray model and measure both GLB imports in empty scenes."""

import argparse
import hashlib
import json
import math
import struct
import sys
from pathlib import Path

import bpy
from mathutils.kdtree import KDTree


REST, CURL, RETURN = 1, 13, 25
ACTION = "FingerCurl"
BONES = ("index.01.L", "index.02.L")
HAND, FACE, LIDS = "Hand.L", "Face", "Eyes_Lids"
POSITION_TOLERANCE_M = 0.00025
SHOTS = {
    "import-hand-rest.png": ("hand", REST, 0),
    "import-hand-curl.png": ("hand", CURL, 0),
    "import-eyes-open.png": ("face", REST, 0),
    "import-eyes-closed.png": ("face", REST, 1),
    "import-hand-modified-curl.png": ("hand", CURL, 0),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def operator_finished(result, operation):
    require(result == {"FINISHED"}, f"{operation} returned {result}")


def rig_action():
    rig = bpy.context.scene.objects["Rig"]
    require(rig.type == "ARMATURE", "Rig is not an armature")
    first, second = (rig.pose.bones[name] for name in BONES)
    require(second.parent == first, "Index-finger bones no longer form a chain")
    action = rig.animation_data.action if rig.animation_data else None
    require(action is not None and action.name == ACTION, f"Missing active {ACTION} action")
    return rig, action


def set_pose(frame, blink):
    whole_frame = math.floor(frame)
    bpy.context.scene.frame_set(whole_frame, subframe=frame - whole_frame)
    keys = bpy.context.scene.objects[LIDS].data.shape_keys
    require(keys is not None and list(keys.key_blocks.keys()) == ["Basis", "Blink"],
            f"{LIDS} must have one relative morph named Blink")
    require(keys.use_relative, "Blink must be a relative shape key")
    keys.key_blocks["Blink"].value = blink
    bpy.context.view_layer.update()


def vertices(obj):
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.to_mesh()
    try:
        points = [evaluated.matrix_world @ vertex.co for vertex in mesh.vertices]
        require(points, f"{obj.name} has no evaluated vertices")
        return points
    finally:
        evaluated.to_mesh_clear()


def capture(start):
    scene = bpy.context.scene
    set_pose(start, 0)
    rest = {obj.name: vertices(obj) for obj in scene.objects if obj.type == "MESH"}
    set_pose(start + CURL - REST, 0)
    curl = vertices(scene.objects[HAND])
    set_pose(start + RETURN - REST, 0)
    hand_return = vertices(scene.objects[HAND])
    set_pose(start, 1)
    closed = vertices(scene.objects[LIDS])
    set_pose(start, 0)
    return {"rest": rest, "curl": curl, "closed": closed, "return": hand_return}


def paired_displacement(points, other):
    return max((a - b).length for a, b in zip(points, other, strict=True))


def cloud_distance(points, other):
    # glTF can duplicate vertices at a material/normal boundary and change their order.
    def farthest_nearest(source, target):
        tree = KDTree(len(target))
        for index, point in enumerate(target):
            tree.insert(point, index)
        tree.balance()
        return max(tree.find(point)[2] for point in source)

    return max(farthest_nearest(points, other), farthest_nearest(other, points))


def bounds(points):
    axes = tuple(zip(*points, strict=True))
    return [min(axis) for axis in axes], [max(axis) for axis in axes]


def layout(meshes):
    low, high = bounds(point for points in meshes.values() for point in points)
    face_low, face_high = bounds(meshes[FACE])
    lids_low, lids_high = bounds(meshes[LIDS])
    hand_low, hand_high = bounds(meshes[HAND])
    height = high[2] - low[2]
    lid_forward_offset = (face_low[1] + face_high[1] - lids_low[1] - lids_high[1]) / 2
    hand_center_x = (hand_low[0] + hand_high[0]) / 2
    require(abs(low[2]) <= 0.005 and 1.50 <= height <= 2.10,
            f"Expected a grounded, human-scale figure, got ground {low[2]:.6f}, height {height:.6f} m")
    require(lid_forward_offset > 0.01 and hand_center_x > 0,
            "Eye or left-hand positions do not match front -Y and left +X")
    return {"minimum_m": low, "maximum_m": high, "height_m": height,
            "lid_forward_of_face_m": lid_forward_offset, "left_hand_center_x_m": hand_center_x}


def verify_states(source, imported):
    rest = imported["rest"]
    different_names = source["rest"].keys() ^ rest.keys()
    require(not different_names, f"Export changed the set of mesh objects: {sorted(different_names)}")
    rest_error, rest_error_object = max(
        (cloud_distance(points, rest[name]), name) for name, points in source["rest"].items()
    )
    errors = {
        "rest_all_meshes_m": rest_error,
        "curl_hand_m": cloud_distance(source["curl"], imported["curl"]),
        "return_hand_m": cloud_distance(source["return"], imported["return"]),
        "closed_lids_m": cloud_distance(source["closed"], imported["closed"]),
    }
    require(max(errors.values()) <= POSITION_TOLERANCE_M,
            f"GLB vertex positions diverged: {errors}; largest rest error on {rest_error_object}")
    curl = paired_displacement(rest[HAND], imported["curl"])
    hand_return = paired_displacement(rest[HAND], imported["return"])
    blink = paired_displacement(rest[LIDS], imported["closed"])
    require(curl >= 0.005, f"Finger curl is under 5 mm ({curl} m)")
    require(hand_return <= POSITION_TOLERANCE_M, f"Hand did not return to its starting pose ({hand_return} m)")
    require(blink >= 0.001, f"Blink moves the lid mesh by under 1 mm ({blink} m)")
    return {"source_to_import_max_distance_m": errors,
            "finger_curl_max_vertex_motion_m": curl,
            "hand_return_max_vertex_motion_m": hand_return,
            "blink_max_vertex_motion_m": blink}


def glb_metadata(path):
    raw = path.read_bytes()
    magic, version, length = struct.unpack_from("<4sII", raw)
    json_length, json_type = struct.unpack_from("<I4s", raw, 12)
    bin_offset = 20 + json_length
    bin_length, bin_type = struct.unpack_from("<I4s", raw, bin_offset)
    require((magic, version, length, json_type, bin_type) == (b"glTF", 2, len(raw), b"JSON", b"BIN\0")
            and bin_offset + 8 + bin_length == len(raw), "Expected a glTF 2 binary with JSON and BIN chunks")
    model = json.loads(raw[20:bin_offset])
    buffers = model["buffers"]
    require(len(buffers) == 1 and 0 <= bin_length - buffers[0]["byteLength"] <= 3
            and "uri" not in buffers[0], "Expected a single embedded buffer matching the BIN chunk")
    images = model.get("images", [])
    require(all("uri" not in image and "bufferView" in image for image in images),
            "GLB contains an image without embedded data")

    triangles = 0
    morphs = {}
    for mesh in model["meshes"]:
        primitives = mesh["primitives"]
        names = mesh.get("extras", {}).get("targetNames", [])
        if names:
            morphs[mesh["name"]] = names
        for primitive in primitives:
            require(primitive.get("mode", 4) == 4, "Expected triangle primitives")
            accessor = primitive.get("indices", primitive["attributes"]["POSITION"])
            count = model["accessors"][accessor]["count"]
            require(count % 3 == 0, "Triangle index/vertex count is not a multiple of three")
            triangles += count // 3
            require(len(primitive.get("targets", [])) == len(names), "Morph target count does not match names")
    require(list(morphs.values()) == [["Blink"]], "Expected exactly one morph target named Blink in GLB")

    animations = model.get("animations", [])
    names = [animation.get("name") for animation in animations]
    require(names == [ACTION], f"Expected one exported animation named {ACTION}, found {names}")
    nodes = model["nodes"]
    hand_node = next(node for node in nodes if node.get("name") == HAND)
    joints = model["skins"][hand_node["skin"]]["joints"]
    rotation_nodes = {channel["target"]["node"] for channel in animations[0]["channels"]
                      if channel["target"]["path"] == "rotation"}
    rotating_joints = {nodes[index].get("name") for index in rotation_nodes.intersection(joints)}
    require(set(BONES).issubset(rotating_joints), "Finger joints must be skinned and animated in the GLB")
    require(triangles > 0, "GLB contains no triangles")
    return {"file": path.name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
            "triangles": triangles, "animation_count": len(animations), "animation_names": names,
            "morph_target_count": sum(len(names) for names in morphs.values()), "morph_targets": morphs,
            "embedded_image_count": len(images), "self_contained": True}


def export_glb(path):
    set_pose(REST, 0)
    operator_finished(bpy.ops.export_scene.gltf(
        filepath=str(path), export_format="GLB", export_yup=True,
        export_cameras=False, export_lights=False, export_animations=True,
        export_animation_mode="ACTIVE_ACTIONS", export_nla_strips_merged_animation_name=ACTION,
        export_frame_range=True, export_force_sampling=True, export_morph=True,
        # Bake the coat's Solidify in the export only; Eyes_Lids has no modifiers.
        export_apply=True,
    ), f"Export {path.name}")
    return glb_metadata(path)


def import_glb(path, fps, fps_base):
    operator_finished(bpy.ops.wm.read_factory_settings(use_empty=True), "Open empty Blender scene")
    scene = bpy.context.scene
    require(len(scene.objects) == 0, "Import destination is not empty")
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0
    scene.render.fps = fps
    scene.render.fps_base = fps_base
    operator_finished(bpy.ops.import_scene.gltf(
        filepath=str(path), bone_heuristic="BLENDER", disable_bone_shape=True,
    ),
                      f"Import {path.name}")
    _, action = rig_action()
    start, end = action.curve_frame_range
    require(abs((end - start) - (RETURN - REST)) <= 0.001,
            f"Imported {ACTION} duration changed: {start:g}–{end:g} at {fps / fps_base:g} fps")
    return start


def evidence(report_dir, names, start):
    # Blender starts --python scripts without adding their directory to the import path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from render_blockout import render_evidence

    for name in names:
        view, frame, blink = SHOTS[name]
        set_pose(start + frame - REST, blink)
        path = report_dir / name
        render_evidence(path, view)
        require(path.is_file() and path.stat().st_size > 1024
                and path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"), f"Invalid evidence image: {name}")


def run(source, output_dir, report_dir):
    original = output_dir / "shore-avatar.glb"
    modified = output_dir / "shore-avatar-modified.glb"
    report_path = report_dir / "roundtrip.json"
    for path in (original, modified, report_path, *(report_dir / name for name in SHOTS)):
        if path.exists():
            raise FileExistsError(f"Refusing to overwrite an existing output: {path}")
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    operator_finished(bpy.ops.wm.open_mainfile(filepath=str(source), load_ui=False), "Open saved source")
    scene = bpy.context.scene
    require(scene.unit_settings.system == "METRIC" and scene.unit_settings.scale_length == 1.0,
            "The source must use meters")
    require((scene.frame_start, scene.frame_end) == (REST, RETURN), "Source playback range must be 1–25")
    fps, fps_base = scene.render.fps, scene.render.fps_base
    rig, _ = rig_action()

    source_base = capture(REST)
    source_layout = layout(source_base["rest"])
    base_info = export_glb(original)

    set_pose(CURL, 0)
    bone = rig.pose.bones[BONES[1]]
    require(bone.rotation_mode == "XYZ", "Expected XYZ Euler rotation on the second index finger bone")
    previous = bone.rotation_euler.x
    changed = previous + math.copysign(0.40, previous)
    bone.rotation_euler.x = changed
    require(bone.keyframe_insert(data_path="rotation_euler", index=0, frame=CURL), "Could not edit curl pose")
    source_modified = capture(REST)
    modified_info = export_glb(modified)

    baseline_start = import_glb(original, fps, fps_base)
    baseline = capture(baseline_start)
    base_info.update(verify_states(source_base, baseline), layout=layout(baseline["rest"]),
                     frames=[baseline_start + frame - REST for frame in (REST, CURL, RETURN)])
    baseline_shots = tuple(SHOTS)[:-1]
    evidence(report_dir, baseline_shots, baseline_start)

    modified_start = import_glb(modified, fps, fps_base)
    variant = capture(modified_start)
    modified_info.update(verify_states(source_modified, variant), layout=layout(variant["rest"]),
                         frames=[modified_start + frame - REST for frame in (REST, CURL, RETURN)])
    modified_shot = tuple(SHOTS)[-1]
    evidence(report_dir, [modified_shot], modified_start)

    rest_difference = cloud_distance(baseline["rest"][HAND], variant["rest"][HAND])
    curl_difference = cloud_distance(baseline["curl"], variant["curl"])
    require(rest_difference <= POSITION_TOLERANCE_M and curl_difference >= 0.002,
            f"Expected edited pose to move by at least 2 mm while preserving rest: {rest_difference=}, {curl_difference=}")
    require(base_info["sha256"] != modified_info["sha256"], "Modified GLB is byte-identical to the base")
    require(hashlib.sha256(source.read_bytes()).hexdigest() == source_hash, "Source .blend was changed on disk")
    result = {
        "status": "pass", "blender": bpy.app.version_string,
        "blender_build_hash": bpy.app.build_hash.decode(),
        "source_file": source.name, "source_sha256": source_hash, "source_layout": source_layout,
        "source_frames": [REST, CURL, RETURN], "fps": fps / fps_base,
        "blender_front": "-Y", "blender_up": "+Z", "glb_up": "+Y", "length_unit": "m",
        "position_tolerance_m": POSITION_TOLERANCE_M, "baseline": base_info, "modified": modified_info,
        "edit": {"bone": BONES[1], "frame": CURL, "axis": "local X", "before_rad": previous,
                 "after_rad": changed, "rest_max_distance_m": rest_difference,
                 "curl_max_distance_m": curl_difference},
        "evidence": {name: hashlib.sha256((report_dir / name).read_bytes()).hexdigest() for name in SHOTS},
    }
    report_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"GLB round trip passed: {report_path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--report-dir", required=True, type=Path)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    source = args.source.resolve(strict=True)
    output_dir = args.output_dir.resolve(strict=True)
    report_dir = args.report_dir.resolve(strict=True)
    run(source, output_dir, report_dir)


if __name__ == "__main__":
    main()

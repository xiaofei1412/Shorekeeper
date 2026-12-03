"""Calibrate the saved M13A v03 clay model as a separate v04 source."""

import argparse
import hashlib
import json
import math
from pathlib import Path
from statistics import median
import sys

import bpy
from mathutils import Matrix


# Profiles are expressed in meters in the source's undeformed rest position.
HEIGHT_PROFILE = (
    (0., 0.), (.245, .245), (.526, .543), (.896, .915),
    (1.086, 1.111), (1.308, 1.309), (1.414, 1.406),
    (1.487, 1.483), (1.504, 1.502), (1.608, 1.613),
    (1.727, 1.732), (1.756, 1.755),
)
BODY_WIDTH = (
    (0., 1.), (.240, 1.), (.745, .99), (.940, .98), (1.105, .969),
    (1.226, .97), (1.358, .921), (1.411, .917), (1.485, 1.),
)
FACE_WIDTH = (
    (1.480, 1.), (1.512, 1.055), (1.540, 1.083), (1.572, 1.063),
    (1.621, 1.049), (1.679, 1.043), (1.734, 1.025), (1.756, 1.),
)
PALM_PROFILE = ((.850, .849), (.880, .879), (.923, .922), (.963, .954),
                (1.004, 1.000), (1.041, 1.041), (1.065, 1.065))
FACE_OBJECTS = (
    "Face", "Eyes_Lids", "Sclera.", "Iris.", "Pupil.", "Brow.", "Ear.", "Nostril.",
    "Upper_Lip", "Lower_Lip",
)


def sample(profile, x):
    if x < profile[0][0]:
        return profile[0][1]
    for (left, a), (right, b) in zip(profile, profile[1:]):
        if x <= right:
            return a + (b-a)*(x-left)/(right-left)
    return profile[-1][1]


def ramp(t):
    t = min(1., max(0., t))
    return t*t*(3-2*t)


def body_shape(x, y, z):
    return x*sample(BODY_WIDTH, z), y, sample(HEIGHT_PROFILE, z)


def hand_shape(x, y, z):
    lateral = math.copysign(.409, x)
    amount = .095 * ramp((1.034-z)/.071)
    x -= (x-lateral) * amount
    z = sample(PALM_PROFILE, z)
    return body_shape(x, y, z)


def face_shape(x, y, z):
    width = sample(FACE_WIDTH, z)
    eye_alignment = (abs(x)-.033)/.019
    eye_line = 1.608 + .0027 * eye_alignment
    eye_zone = math.exp(-((z-eye_line)/.022)**4 - (eye_alignment/1.4)**4)
    forward = ramp((-.028-y)/.019)
    relax = (-.145*(z-eye_line) - .00135*eye_alignment) * eye_zone * forward
    nose = .0024*math.exp(-(x/.026)**2 - ((z-1.580)/.018)**2)*forward
    return x*width, y+nose, sample(HEIGHT_PROFILE, z)+relax


def hair_shape(name, x, y, z):
    lateral = sample(FACE_WIDTH, z)
    y *= .981
    change = 0.
    if name == "Scalp":
        change += .006 * ramp((-.041-y)/.026) * ramp((1.707-z)/.047)
    elif name == "Sweep.Temple":
        tuck = ramp((1.674-z)/.123)
        y += .023*tuck
        change += .025*tuck
    elif name == "Sweep.Main":
        sweep = ramp((1.653-z)/.128)
        x += .009*sweep
        y += .005*sweep
        change -= .010*sweep
    elif name.startswith("Nape."):
        change += .010*ramp((1.590-z)/.117)
    return x*lateral, y, sample(HEIGHT_PROFILE, z)+change


def coat_shape(name, x, y, z):
    x_next, y_next, z_next = body_shape(x, y, z)
    ease = min(1., max(0., (1.086-z)/.655))
    shortening = .091 if name.endswith(".L") else .126
    taper = ramp((.91-z)/.36)
    return x_next*(1-.055*taper), y_next+.011*taper, z_next+shortening*ease


def mapping(obj):
    if obj.name.startswith(FACE_OBJECTS):
        return face_shape
    if obj.name.startswith("Hand."):
        return hand_shape
    if obj.name.startswith("Storm_Coat_Tail."):
        return lambda x, y, z: coat_shape(obj.name, x, y, z)
    if any(group.name == "02 Hair" for group in obj.users_collection):
        return lambda x, y, z: hair_shape(obj.name, x, y, z)
    return body_shape


def deform_mesh(obj):
    # Keep the source objects, materials, topology, modifiers and shape-key channels.
    geometry = obj.data
    transform = mapping(obj)
    base = [tuple(vertex.co) for vertex in geometry.vertices]
    if geometry.shape_keys:
        for key in geometry.shape_keys.key_blocks:
            for vertex in key.data:
                vertex.co = transform(*vertex.co)
    for vertex, co in zip(geometry.vertices, base, strict=True):
        vertex.co = transform(*co)
    geometry.update()


def deform_rig(rig):
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    changes = [(bone, hand_shape(*bone.head), hand_shape(*bone.tail))
               for bone in rig.data.edit_bones if bone.name != "root"]
    for bone, head, tail in changes:
        bone.head, bone.tail = head, tail
    bpy.ops.object.mode_set(mode="OBJECT")
    rig.select_set(False)


def points(obj):
    return [obj.matrix_world @ vertex.co for vertex in obj.data.vertices]


def width_at(obj, level):
    cloud = points(obj)
    span = []
    for edge in obj.data.edges:
        a, b = (cloud[i] for i in edge.vertices)
        if min(a.z, b.z) < level <= max(a.z, b.z):
            span.append(a.x + (level-a.z)*(b.x-a.x)/(b.z-a.z))
    return max(span)-min(span)


def measures(scene):
    objects = scene.objects
    visible = [point for obj in objects if obj.type == "MESH" for point in points(obj)]
    ground = min(p.z for p in visible)
    stature = max(p.z for p in visible)-ground
    face = points(objects["Face"])
    chin, crown = min(p.z for p in face), max(p.z for p in face)
    head = crown-chin
    head_width = max(p.x for p in face)-min(p.x for p in face)
    arm_top = max(p.z for p in points(objects["Sleeve.L"]))
    shoulders = [p.x for name in ("Sleeve.L", "Sleeve.R") for p in points(objects[name])
                 if p.z >= arm_top-.034]
    shoulder_span = max(shoulders)-min(shoulders)
    belt = points(objects["Utility_Belt"])
    waist = (min(p.z for p in belt)+max(p.z for p in belt))/2
    trousers = points(objects["Trousers"])
    groin = min(p.z for p in trousers if abs(p.x) < .003)
    # Sample the outer seat above the branches to avoid using a thigh as the hip.
    pelvis = [p for p in trousers if groin+.130 < p.z < waist-.045]
    half_hip = max(p.x for p in pelvis)
    hip = median(p.z for p in pelvis if p.x >= .975*half_hip)
    iris = [p.z for suffix in ("L", "R") for p in points(objects["Pupil."+suffix])]
    eye = (min(iris)+max(iris))/2
    bones = objects["Rig"].data.bones
    index = [bones[f"index.{i:02d}.L"] for i in range(1, 4)]
    palm = (bones["hand.L"].head_local-index[0].head_local).length
    finger = (index[-1].tail_local-index[0].head_local).length
    hems = {suffix: min(p.z for p in points(objects["Storm_Coat_Tail."+suffix]))
            for suffix in ("L", "R")}
    return {
        "stature_m_with_hair_and_boots": stature,
        "head_m_chin_to_skull": head,
        "head_count_stature_over_head": stature / head,
        "shoulder_outline_m_top_band": shoulder_span,
        "shoulder_outline_over_max_head_width": shoulder_span/head_width,
        "belt_center_m": waist,
        "belt_center_over_stature": (waist-ground)/stature,
        "trouser_hip_m_near_widest": hip,
        "trouser_hip_over_stature": (hip-ground)/stature,
        "low_center_trouser_m": groin,
        "low_center_trouser_over_stature": (groin-ground)/stature,
        "eye_over_chin_to_skull": (eye-chin)/head,
        "jaw_width_at_16_percent_over_max_head_width": width_at(objects["Face"], chin+.16*head)/head_width,
        "palm_span_m_wrist_to_index_knuckle": palm,
        "index_span_m_knuckle_to_distal_joint_end": finger,
        "index_over_palm": finger/palm,
        "coat_tail_minimum_z_m": hems,
    }


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:] if "--" in sys.argv else [])
    source = args.source.resolve(strict=True)
    output = args.output_dir.resolve()
    report = args.report_dir.resolve(strict=True)/"calibration.json"
    if report.exists():
        raise FileExistsError(report)
    if output.exists():
        raise FileExistsError(output)
    source_hash = file_hash(source)
    if bpy.ops.wm.open_mainfile(filepath=str(source)) != {"FINISHED"}:
        raise RuntimeError("Could not open v03 source")
    scene = bpy.context.scene
    meshes = [obj for obj in scene.objects if obj.type == "MESH"]
    if any(obj.matrix_world != Matrix.Identity(4) for obj in (*meshes, scene.objects["Rig"])):
        raise ValueError("Expected the original v03 global coordinates for all parts")
    before = measures(scene)
    for obj in meshes:
        deform_mesh(obj)
    deform_rig(scene.objects["Rig"])
    scene.frame_set(1)
    scene.objects["Eyes_Lids"].data.shape_keys.key_blocks["Blink"].value = 0
    bpy.context.view_layer.update()
    scene["Blockout version"] = "M13A2 gray-v04"
    scene["Calibration source SHA-256"] = source_hash
    after = measures(scene)
    output.mkdir(parents=True, exist_ok=False)
    target = output/"shore-avatar.blend"
    if bpy.ops.wm.save_as_mainfile(filepath=str(target)) != {"FINISHED"}:
        raise RuntimeError("Could not save v04 source")
    if file_hash(source) != source_hash:
        raise RuntimeError("Input v03 source has changed")
    with report.open("x", encoding="utf-8") as stream:
        json.dump({
            "blender": bpy.app.version_string,
            "blender_build_hash": bpy.app.build_hash.decode(),
            "source_sha256": source_hash,
            "v04_sha256": file_hash(target),
            "source_morph": "Eyes_Lids/Blink, default 0",
            "rest": {"frame": 1, "unit": "m", "up": "+Z", "front": "-Y", "pose": "A-pose"},
            "before": before,
            "after": after,
        }, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()

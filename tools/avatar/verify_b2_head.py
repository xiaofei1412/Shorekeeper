"""Verify the saved head sample and render stills or the 72-frame performance."""

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import sys

import bpy
from mathutils import Vector

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_b2_head import FRONT, MOTION, QUARTER, SOURCE_SHA, STILL_SCALE, TARGET, neck_boundary, place_camera
from verify_b1 import skin_contact, topology
from verify_b2_study import bone_data, difference, evaluation, render_state, require, tree_from


def visibility_at(scene, suffix, direction, points):
    names = ["Body_Surface", "Eyes_Lids", "Upper lash strands"] + [
        f"{part}{suffix}" for part in ("Sclera", "Iris", "Pupil")
    ]
    trees = [tree_from(evaluation(scene.objects[name])) for name in names]
    seen = []
    for point in points:
        start = point-direction*.34
        hits = [tree.ray_cast(start, direction, .50)[3] for tree in trees]
        closest = min(((d, i) for i, d in enumerate(hits) if d is not None), default=(0., -1))[1]
        if closest >= 3:
            seen.append(point)
    return seen


def check_blink_motion(scene):
    report = {}
    lids = scene.objects["Eyes_Lids"].data.shape_keys.key_blocks["Blink"]
    lash = scene.objects["Upper lash strands"]
    scene.frame_set(MOTION["neutral"])
    lash_open = evaluation(lash)[0]
    for suffix, sign in ((".L", 1), (".R", -1)):
        scene.frame_set(MOTION["neutral"])
        probes = []
        for type_name in ("Sclera", "Iris", "Pupil"):
            points, triangles = evaluation(scene.objects[type_name+suffix])
            probes.extend(sum((points[i] for i in t), Vector())/3 for t in triangles)
        report[suffix] = {}
        for name, angle in (("front", 0.), ("quarter", .60*sign)):
            direction = Vector((-angle, 1., 0.)).normalized()
            scene.frame_set(MOTION["neutral"])
            open_points = visibility_at(scene, suffix, direction, probes)
            require(len(open_points) > 600, f"{suffix} {name} lost too much eye visibility")
            scene.frame_set(MOTION["blink"])
            require(lids.value > .999, "The saved blink did not animate to closure")
            closed = visibility_at(scene, suffix, direction, open_points)
            require(not closed, f"{suffix} {name} has {len(closed)} visible eye patches at full blink")
            scene.frame_set(MOTION["reopen"])
            reopened = visibility_at(scene, suffix, direction, open_points)
            require(len(reopened) == len(open_points), f"{suffix} {name} eye did not reopen")
            report[suffix][name] = {"open": len(open_points), "closed": len(closed), "reopened": len(reopened)}
    scene.frame_set(MOTION["blink"])
    lash_delta = difference(lash_open, evaluation(lash)[0])
    require(lash_delta > .004, "The lashes are detached from the blink action")
    scene.frame_set(MOTION["reopen"])
    require(difference(lash_open, evaluation(lash)[0]) < 1e-6, "The lashes did not return")
    return {"rays": report, "max_lash_motion_m": lash_delta}


def lip_rim(scene):
    return [evaluation(scene.objects[name])[0][::13] for name in ("Upper_Lip", "Lower_Lip")]


def mouth_depth(scene, seam):
    names = ("Body_Surface", "Upper_Lip", "Lower_Lip", "Tongue")
    trees = {name: tree_from(evaluation(scene.objects[name])) for name in names}
    depths = []
    for t in (-.010, -.006, -.003, 0., .003, .006, .010):
        point = Vector((t, -.24, seam.z))
        hits = []
        for name, tree in trees.items():
            hit, _, _, distance = tree.ray_cast(point, Vector((0., 1., 0.)), .30)
            if hit is not None:
                hits.append((distance, name, hit.y))
        if hits:
            _, name, depth = min(hits)
            depths.append({"x_m": t, "first": name, "y_m": depth})
    return depths


def check_mouth_motion(scene):
    scene.frame_set(MOTION["neutral"])
    neutral = lip_rim(scene)
    require(difference(*neutral) < .000005, "The neutral lip contact line is open")
    middle = len(neutral[0])//2
    before = mouth_depth(scene, neutral[0][middle])
    require(len(before) == 7 and all(hit["first"].endswith("_Lip") for hit in before),
            "A neutral mouth sample sees the oral pocket through the lips")
    scene.frame_set(MOTION["mouth"])
    opened = lip_rim(scene)
    gap = opened[0][middle].z-opened[1][middle].z
    require(.006 < gap < .017, f"Open mouth gap outside the sample range: {gap:g}")
    between = (opened[0][middle]+opened[1][middle])/2
    after = mouth_depth(scene, between)
    depth = next(row["y_m"] for row in after if row["x_m"] == 0.)-between.y
    require(depth > .008, f"Center of open mouth has no visible recess: {depth:g}")
    scene.frame_set(MOTION["mouth_return"])
    back = max(difference(a, b) for a, b in zip(neutral, lip_rim(scene), strict=True))
    require(back < .000005, "The lip geometry failed to return")
    return {"neutral_contact_m": difference(*neutral), "opening_m": gap, "central_recess_m": depth,
            "return_m": back, "closed_rays": before, "open_rays": after}


def level_rows(obj):
    return Counter((tuple(v.co), tuple(sorted((obj.vertex_groups[g.group].name, g.weight) for g in v.groups)))
                   for v in obj.data.vertices if v.co.z < 1.504)


def turn_angle(rig, original):
    delta = rig.pose.bones["head"].matrix.to_3x3() @ original.inverted()
    forward = delta @ Vector((0., -1., 0.))
    return math.degrees(math.atan2(forward.x, -forward.y))


def check_turn(scene):
    rig = scene.objects["Body_Rig"]
    collar = scene.objects["Stand collar | bound cloth"]
    suit = scene.objects["Fit_B_Long_Sleeve"]
    names = ("Bound upper sleeve.L", "Bound upper sleeve.R")
    outline = neck_boundary(suit)
    image_frames = (MOTION["neutral"], 52, MOTION["turn"], 66, MOTION["return"])
    scene.frame_set(MOTION["neutral"])
    surface = scene.objects["Body_Surface"]
    rest_points = evaluation(surface)[0]
    patch = {v.index for v in surface.data.vertices if
             abs(v.co.x) < .030 and v.co.y < -.024 and 1.524 < v.co.z < 1.596}
    edges = [(a, b, (rest_points[a]-rest_points[b]).length) for a, b in
             (e.vertices for e in surface.data.edges) if a in patch and b in patch]
    original = rig.pose.bones["head"].matrix.to_3x3().copy()
    hair_rest = evaluation(scene.objects["Fine temple hairline"])[0]
    report = {}
    for frame in image_frames:
        scene.frame_set(frame)
        body = evaluation(surface)
        delta = max(abs((body[0][a]-body[0][b]).length-rest) for a, b, rest in edges)
        require(delta < .004, f"Facial edges stretch during turn, frame {frame}: {delta:g}")
        fit = {ob.name: skin_contact(body, evaluation(ob)) for ob in
               (collar, *(scene.objects[name] for name in names))}
        require(all(row["overlap_pairs"] == 0 for row in fit.values()),
                f"Cloth intersects the skin in frame {frame}: {fit}")
        solid = collar.modifiers[-1]
        solid.show_viewport = False
        bpy.context.view_layer.update()
        rim = evaluation(collar)[0][:len(outline)]
        sleeve = evaluation(suit)[0]
        error = difference(rim, [sleeve[i] for i in outline])
        solid.show_viewport = True
        require(error < .00005, f"Collar has a neckline gap at frame {frame}: {error:g}")
        report[str(frame)] = {
            "head_yaw_degrees": turn_angle(rig, original), "neckline_max_gap_m": error,
            "max_nose_lip_edge_length_delta_m": delta,
            "head_hair_displacement_m": difference(hair_rest, evaluation(scene.objects["Fine temple hairline"])[0]),
            "skin_contact": fit,
        }
    require(20. < report[str(MOTION["turn"])]["head_yaw_degrees"] < 25.,
            "The saved head turn did not reach its target orientation")
    require(report[str(MOTION["turn"])]["head_hair_displacement_m"] > .018,
            "The hair is not following the head")
    back = report[str(MOTION["return"])]
    require(abs(back["head_yaw_degrees"]) < .001 and back["head_hair_displacement_m"] < .000005,
            "The head or hair did not return")
    org = bpy.data.actions.get("B1_Fit_Check")
    require(org is not None and org.use_fake_user and tuple(org.frame_range) == (1., 111.),
            "The original B1 action is missing")
    anim = rig.animation_data
    actual, slot = anim.action, anim.action_slot
    anim.action = org
    anim.action_slot = org.slots[0]
    scene.frame_set(31)
    old_raise = math.degrees(rig.pose.bones["upper_arm.L"].rotation_quaternion.angle)
    require(abs(old_raise-72.) < .01, "The original arm action no longer plays")
    anim.action = actual
    anim.action_slot = slot
    scene.frame_set(MOTION["neutral"])
    return {"frames": report, "original_B1_action_raise_degrees": old_raise}


def stills(scene, out):
    poses = {
        "front": (MOTION["neutral"], FRONT),
        "quarter": (MOTION["neutral"], QUARTER),
        "blink-peak": (MOTION["blink"], FRONT),
        "mouth-peak": (MOTION["mouth"], FRONT),
        "turn-peak": (MOTION["turn"], FRONT),
    }
    states = {}
    for name, (frame, view) in poses.items():
        scene.frame_set(frame)
        place_camera(scene.camera, TARGET, view, STILL_SCALE)
        path = out/(name+".png")
        scene.render.filepath = str(path)
        state = render_state(scene)
        bpy.ops.render.render(write_still=True)
        require(path.stat().st_size > 10000, f"Missing still for {name}")
        states[name] = {**state, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    for key in states["front"]:
        if key not in ("camera", "sha256"):
            require(states["front"][key] == states["quarter"][key], f"Mismatched still settings: {key}")
    return states


def motion(scene, out):
    place_camera(scene.camera, TARGET, (.20, -1., .022), STILL_SCALE)
    scene.render.resolution_x, scene.render.resolution_y = 720, 580
    scene.cycles.samples = 10
    scene.render.filepath = str(out/"frame-")
    bpy.ops.render.render(animation=True)
    paths = sorted(out.glob("frame-*.png"))
    require(len(paths) == 72, "Expected 72 individually rendered animation frames")
    require(all(path.stat().st_size > 10000 for path in paths), "A motion frame is empty")
    return {"fps": scene.render.fps, "frames": len(paths), "camera": render_state(scene)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--study", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--report-dir", required=True, type=Path)
    parser.add_argument("--render", choices=("stills", "motion", "none"), default="stills")
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:])
    baseline, project = args.baseline.resolve(), args.study.resolve()
    require(hashlib.sha256(baseline.read_bytes()).hexdigest() == SOURCE_SHA, "Unexpected original direction")
    for path in (args.output_dir, args.report_dir):
        path.mkdir(parents=True, exist_ok=True)
        require(not any(path.iterdir()), f"Use an empty directory: {path}")
    bpy.ops.wm.open_mainfile(filepath=str(baseline), load_ui=False)
    original = bpy.context.scene
    before = level_rows(original.objects["Body_Surface"])
    rig = bone_data(original.objects["Body_Rig"])
    bpy.ops.wm.open_mainfile(filepath=str(project), load_ui=False)
    scene = bpy.context.scene
    require(scene.frame_current == 1 and scene.unit_settings.scale_length == 1.,
            "Unexpected saved neutral pose or unit")
    require(bone_data(scene.objects["Body_Rig"]) == rig and len(rig) == 50,
            "The saved rig or its rest transforms changed")
    require(level_rows(scene.objects["Body_Surface"]) == before, "Existing body geometry or weights changed")
    mesh = topology(scene.objects["Body_Surface"])
    require(mesh["components"] == 1 and mesh["nonmanifold_edges"] == 0 and mesh["degenerate_faces"] == 0,
            f"The modified body is not a clean closed mesh: {mesh}")
    report = {
        "blender": bpy.app.version_string, "baseline_sha256": SOURCE_SHA,
        "study_sha256": hashlib.sha256(project.read_bytes()).hexdigest(),
        "rest_bones": len(rig), "unchanged_body_vertices_below_z_1_504": sum(before.values()),
        "body_topology": mesh, "blink": check_blink_motion(scene),
        "mouth": check_mouth_motion(scene), "turn": check_turn(scene),
    }
    print("Verified actual saved head geometry and motion", flush=True)
    # The legacy fitting action keys the arms. A fresh file clears inactive channels
    # after the test and makes the evidence reflect the exact delivered scene.
    if args.render != "none":
        bpy.ops.wm.open_mainfile(filepath=str(project), load_ui=False)
        scene = bpy.context.scene
        rig = scene.objects["Body_Rig"]
        for frame in (MOTION["neutral"], MOTION["blink"], MOTION["mouth"], MOTION["turn"], MOTION["return"]):
            scene.frame_set(frame)
            for name in ("upper_arm.L", "upper_arm.R", "forearm.L", "forearm.R"):
                require(rig.pose.bones[name].matrix_basis.to_quaternion().angle < .00001,
                        f"An arm is outside the saved A-pose in render frame {frame}")
        scene.frame_set(MOTION["neutral"])
        report["render_arms_checked"] = True
    if args.render == "stills":
        report["stills"] = stills(scene, args.output_dir.resolve())
    if args.render == "motion":
        report["motion"] = motion(scene, args.output_dir.resolve())
    path = args.report_dir/"head-validation.json"
    path.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    print(f"Verified head and shoulders: {path}")


if __name__ == "__main__":
    main()

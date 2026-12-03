"""Build the M13B1 fitting source and two animated test GLBs from approved v05."""

import argparse
import hashlib
import math
from pathlib import Path
import sys

import bmesh
import bpy
from mathutils import Quaternion, Vector


SOURCE_SHA = "3c403daba163714f1e5457c866a6abaef1aaf0e6238129ebd40601e272344aa1"
BODY = "Body_Surface"
RIG = "Body_Rig"
GARMENTS = ("Fit_A_Sleeveless", "Fit_B_Long_Sleeve")
FRAMES = {"rest": 1, "turn": 11, "raise": 31, "elbow": 51, "knee": 71, "fingers": 91, "deep_fingers": 101}
RETURNS = (21, 41, 61, 81, 111)
PARTS = ("Torso_Base", "Arm.L", "Arm.R", "Leg_and_Foot_Base.L",
         "Leg_and_Foot_Base.R", "Hand.L", "Hand.R", "Face")
DIGITS = {
    "index": ((.381831, -.028, .974832), (.380652, -.030, .948423), (.380150, -.033, .928411), (.380468, -.038, .911984)),
    "middle": ((.402276, -.025, .972356), (.402035, -.029, .944297), (.402506, -.033, .921189), (.402016, -.041, .901930)),
    "ring": ((.421644, -.023, .977146), (.423214, -.026, .950074), (.423634, -.031, .930474), (.423055, -.038, .916032)),
    "pinky": ((.433084, -.020, .982933), (.439808, -.023, .961627), (.441885, -.027, .948423), (.442172, -.033, .935632)),
    "thumb": ((.378497, -.029, 1.022284), (.364754, -.040, .981776), (.354692, -.043, .960802), (.354029, -.049, .948423)),
}


def activate(obj):
    bpy.ops.object.select_all(action="DESELECT")
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)


def smooth(t):
    t = min(1.0, max(0.0, t))
    return t*t*(3 - 2*t)


def make_surface(scene):
    original = [scene.objects[name] for name in PARTS]
    parts = []
    for obj in original:
        data = obj.data.copy()
        bm = bmesh.new()
        bm.from_mesh(data)
        if bm.calc_volume(signed=True) < 0:
            bmesh.ops.reverse_faces(bm, faces=list(bm.faces))
        bm.to_mesh(data)
        bm.free()
        clone = bpy.data.objects.new(obj.name + "_union", data)
        obj.users_collection[0].objects.link(clone)
        parts.append(clone)
    body = parts[0]
    face = parts[-1]
    joins = parts[1:-1]
    for side in (-1, 1):
        for x, y, z, width, depth, height in (
            (.145, .009, 1.393, .054, .036, .028),
            (.393, -.017, 1.047, .023, .020, .027),
        ):
            bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=16)
            bridge = bpy.context.object
            for v in bridge.data.vertices:
                a, b, c = v.co
                v.co = (side*x+a*width, y+b*depth, z+c*height)
            joins.append(bridge)

    def union(part):
        modifier = body.modifiers.new("Join surface", "BOOLEAN")
        modifier.operation, modifier.solver, modifier.object = "UNION", "EXACT", part
        bpy.ops.object.modifier_apply(modifier=modifier.name)
        bpy.data.objects.remove(part, do_unlink=True)

    activate(body)
    for part in joins:
        union(part)
    # Uniform quads allow the small shoulder, hip and wrist overlaps to relax.
    # The face is joined after this pass so its v05 vertices are retained.
    body.data.remesh_voxel_size = .00265
    body.data.use_remesh_preserve_volume = True
    bpy.ops.object.voxel_remesh()
    bm = bmesh.new()
    bm.from_mesh(body.data)
    region = []
    for v in bm.verts:
        x, y, z = v.co
        ax = abs(x)
        shoulder = ((ax-.152)/.095)**2 + ((z-1.387)/.082)**2
        wrist = ((ax-.390)/.045)**2 + ((z-1.047)/.060)**2
        hip = ((ax-.071)/.095)**2 + ((z-.875)/.080)**2
        factor = .64*(1-smooth((min(shoulder, wrist, hip)-.22)/.78))
        if factor > 0.:
            neighbors = [edge.other_vert(v) for edge in v.link_edges]
            region.append((v, neighbors, factor/len(neighbors)))
    for _ in range(39):
        positions = [v.co + sum((n.co-v.co for n in neighbors), Vector())*factor
                     for v, neighbors, factor in region]
        for (v, _, _), co in zip(region, positions, strict=True):
            v.co = co
    bm.to_mesh(body.data)
    bm.free()
    union(face)
    bm = bmesh.new()
    bm.from_mesh(body.data)
    ngons = [f for f in bm.faces if len(f.verts) > 4]
    bmesh.ops.triangulate(bm, faces=ngons)
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    if any(not edge.is_manifold for edge in bm.edges):
        raise RuntimeError("The joined body is not manifold")
    bm.to_mesh(body.data)
    bm.free()
    for polygon in body.data.polygons:
        polygon.use_smooth = True
    for obj in original:
        bpy.data.objects.remove(obj, do_unlink=True)
    body.name = BODY
    body.data.name = BODY
    body["TopologyNotes"] = ("v05 body form with uniformly spaced quads and the original face. "
                             "Local cleanup and UV seams for sculpting remain editable.")
    return body


def make_rig(scene):
    old = scene.objects["Rig"]
    bpy.data.objects.remove(old, do_unlink=True)
    data = bpy.data.armatures.new(RIG)
    rig = bpy.data.objects.new(RIG, data)
    scene.collection.objects.link(rig)
    rig.show_in_front = True
    data.display_type = "OCTAHEDRAL"
    activate(rig)
    bpy.ops.object.mode_set(mode="EDIT")

    def add(name, head, tail, parent=None, deform=True):
        bone = data.edit_bones.new(name)
        bone.head, bone.tail, bone.use_deform = head, tail, deform
        if parent:
            bone.parent = data.edit_bones[parent]
            bone.use_connect = (bone.head-bone.parent.tail).length < 1e-5

    add("root", (0, 0, 0), (0, 0, .15), deform=False)
    add("pelvis", (0, .025, .91), (0, .015, 1.06), "root")
    add("spine", (0, .015, 1.06), (0, .014, 1.215), "pelvis")
    add("chest", (0, .014, 1.215), (0, .010, 1.377), "spine")
    add("neck", (0, .010, 1.377), (0, .001, 1.536), "chest")
    add("head", (0, .001, 1.536), (0, .001, 1.711), "neck")
    tracks = {}
    for side, suffix in ((1, ".L"), (-1, ".R")):
        def mirror(point):
            return Vector((side*point[0], *point[1:]))

        def limb(name, head, tail, parent):
            add(name + suffix, mirror(head), mirror(tail), parent)

        shoulder = (.156, .009, 1.395)
        elbow = (.301, .024, 1.237)
        wrist = (.391757, -.018, 1.046289)
        hip, knee, ankle = (.066, .015, .907), (.085, -.004, .520), (.104, .009, .124)
        limb("clavicle", (.035, .010, 1.395), shoulder, "chest")
        limb("upper_arm", shoulder, elbow, "clavicle" + suffix)
        limb("forearm", elbow, wrist, "upper_arm" + suffix)
        limb("hand", wrist, DIGITS["middle"][0], "forearm" + suffix)
        limb("thigh", hip, knee, "pelvis")
        limb("shin", knee, ankle, "thigh" + suffix)
        limb("foot", ankle, (.108, -.097, .056), "shin" + suffix)
        tracks[suffix] = []
        for digit, joints in DIGITS.items():
            parent = "hand" + suffix
            names, points = [], [mirror(point) for point in joints]
            for index, (head, tail) in enumerate(zip(points, points[1:]), 1):
                name = f"{digit}.{index:02}{suffix}"
                add(name, head, tail, parent)
                names.append(name)
                parent = name
            tracks[suffix].append((names, points))
    bpy.ops.object.mode_set(mode="OBJECT")
    return rig, tracks


def distribute(vertex, tracks):
    x, y, z = vertex
    ax = abs(x)
    suffix = ".L" if x >= 0 else ".R"
    hip = 1-smooth((z-.852)/.135)
    mid_x = smooth((x+.027)/.054)
    knee = 1-smooth((z-.459)/.122)
    ankle = 1-smooth((z-.085)/.095)
    spine = smooth((z-1.013)/.12)
    chest = smooth((z-1.163)/.13)
    neck = smooth((z-1.425)/.085)
    head = smooth((z-1.495)/.062)
    cap = smooth((z-1.304)/.105)
    arm_edge = .107 - .014*cap + .106*(1-smooth((z-1.062)/.174))
    arm = smooth((ax-arm_edge)/(.076+.021*cap)) if z > .88 else 0
    forearm = 1-smooth((z-1.170)/.142)
    # Project the wrist onto its local bend axis to follow the slanted A-pose.
    hand = 1-smooth((z-1.012 - .36*(ax-.392))/.067)
    trunk = (1-arm)*(1-hip)
    weights = {
        "pelvis": trunk*(1-spine), "spine": trunk*(spine-chest),
        "chest": trunk*(chest-neck), "neck": trunk*(neck-head), "head": trunk*head,
    }
    for leg_suffix, side_weight in ((".L", mid_x), (".R", 1-mid_x)):
        blend = (1-arm)*hip*side_weight
        weights.update({"thigh"+leg_suffix: blend*(1-knee), "shin"+leg_suffix: blend*(knee-ankle),
                        "foot"+leg_suffix: blend*ankle})
    clavicle = .34*math.sin(math.pi*arm)
    weights["clavicle"+suffix] = arm*clavicle
    weights["upper_arm"+suffix] = arm*(1-forearm-clavicle)
    weights["forearm"+suffix] = arm*(forearm-hand)
    palm = arm*hand
    if palm > 0 and z < 1.033:
        closest = (math.inf, None, None)
        for names, joints in tracks[suffix]:
            lengths = [(tail-head).length for head, tail in zip(joints, joints[1:])]
            for i, (start, end) in enumerate(zip(joints, joints[1:])):
                direction = (end-start).normalized()
                along = (vertex-start).dot(direction)
                on_segment = max(0, min(lengths[i], along))
                distance = (vertex-start-on_segment*direction).length
                if distance < closest[0]:
                    position = along if i == 0 and along < 0 else sum(lengths[:i])+on_segment
                    closest = distance, names, (position, lengths)
        distance, names, (position, lengths) = closest
        first = smooth((position+.009)/.024) * (1-smooth((distance-.009)/.008))
        second = smooth((position-lengths[0]+.007)/.014)*first
        third = smooth((position-sum(lengths[:2])+.006)/.012)*first
        for name, weight in zip(names, (first-second, second-third, third)):
            weights[name] = palm*weight
        palm *= 1-first
    weights["hand"+suffix] = palm
    return normalize(weights)


def normalize(weights):
    strongest = sorted(((name, weight) for name, weight in weights.items() if weight > 1e-5),
                       key=lambda pair: pair[1], reverse=True)[:4]
    total = sum(weight for _, weight in strongest)
    return {name: weight/total for name, weight in strongest}


def smooth_finger_roots(mesh, weights):
    region = {}
    for v in mesh.vertices:
        x, _, z = v.co
        if abs(x) > .343 and .937 < z < 1.032:
            region[v.index] = []
    for edge in mesh.edges:
        a, b = edge.vertices
        if a in region:
            region[a].append(b)
        if b in region:
            region[b].append(a)
    for _ in range(5):
        changed = {}
        for index, neighbors in region.items():
            z = mesh.vertices[index].co.z
            mix = .56*smooth((z-.937)/.019)*smooth((1.032-z)/.020)
            row = {name: (1-mix)*weight for name, weight in weights[index].items()}
            for i in neighbors:
                for name, weight in weights[i].items():
                    row[name] = row.get(name, 0.) + mix*weight/len(neighbors)
            changed[index] = normalize(row)
        for index, row in changed.items():
            weights[index] = row


def bind(obj, rig, weights):
    obj.vertex_groups.clear()
    groups = {}
    for i, row in enumerate(weights):
        for name, weight in row.items():
            if name not in groups:
                groups[name] = obj.vertex_groups.new(name=name)
            groups[name].add([i], weight, "REPLACE")
    obj.parent = rig
    modifier = obj.modifiers.new("Shared linear skin", "ARMATURE")
    modifier.object = rig


def clothing_distance(vertex, long):
    x, y, z = vertex
    if long:
        # One continuous shell through the shoulder and sleeve. These are open hem lines.
        wrist_opening = max(.270-abs(x), z-1.057-.36*(abs(x)-.390))
        return min(z-.218, 1.475-z-.029*smooth((-y-.011)/.046), wrist_opening)
    armhole = .121 + .140*smooth((1.390-z)/.200)
    neckline = 1.448-.087*smooth((-y+.012)/.085)
    return min(z-.747, neckline-z, armhole-abs(x))


def make_clothing(body, rig, weights, name, long):
    data = body.data
    data.calc_loop_triangles()
    coordinates = [v.co.copy() for v in data.vertices]
    normals = [v.normal.copy() for v in data.vertices]
    distance = [clothing_distance(co, long) for co in coordinates]
    positions, skin, faces, lookup = [], [], [], {}

    def shell_vertex(a, b):
        key = tuple(sorted((a, b)))
        if key not in lookup:
            blend = 0 if a == b else distance[a]/(distance[a]-distance[b])
            co = coordinates[a].lerp(coordinates[b], blend)
            norm = normals[a].lerp(normals[b], blend).normalized()
            lookup[key] = len(positions)
            positions.append(co + norm*(.012 if long else .009))
            mixed = {bone: (1-blend)*weights[a].get(bone, 0)+blend*weights[b].get(bone, 0)
                     for bone in weights[a].keys() | weights[b].keys()}
            skin.append(normalize(mixed))
        return lookup[key]

    for tri in data.loop_triangles:
        polygon = []
        a = tri.vertices[-1]
        for b in tri.vertices:
            if (distance[a] > 0) != (distance[b] > 0):
                polygon.append(shell_vertex(a, b))
            if distance[b] > 0:
                polygon.append(shell_vertex(b, b))
            a = b
        if len(polygon) >= 3:
            faces.append(polygon)
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(positions, [], faces)
    mesh.update()
    scene = bpy.context.scene
    collection = bpy.data.collections.new(name)
    scene.collection.children.link(collection)
    garment = bpy.data.objects.new(name, mesh)
    collection.objects.link(garment)
    shade = bpy.data.materials.new(name)
    shade.diffuse_color = (.14, .28, .32, 1) if long else (.34, .20, .13, 1)
    mesh.materials.append(shade)
    for polygon in mesh.polygons:
        polygon.use_smooth = True
    bind(garment, rig, skin)
    return garment


def animate(rig):
    poses = {frame: {} for frame in (1, *RETURNS, *FRAMES.values())}

    def rotate(frame, name, axis, degrees):
        bone = rig.data.bones[name]
        local = bone.matrix_local.to_3x3().inverted() @ Vector(axis)
        poses[frame][name] = Quaternion(local.normalized(), math.radians(degrees))

    for bone, amount in (("root", 26), ("pelvis", 8), ("spine", 10), ("chest", 10), ("neck", 4), ("head", 6)):
        rotate(FRAMES["turn"], bone, (0, 0, 1), amount)
    for side, suffix in ((1, ".L"), (-1, ".R")):
        rotate(FRAMES["raise"], "clavicle"+suffix, (0, 1, 0), -side*9)
        rotate(FRAMES["raise"], "upper_arm"+suffix, (0, 1, 0), -side*72)
        elbow = rig.data.bones["forearm"+suffix]
        axis = (elbow.tail_local-elbow.head_local).cross(Vector((0, -1, 0)))
        rotate(FRAMES["elbow"], elbow.name, axis, 83)
        rotate(FRAMES["knee"], "thigh"+suffix, (1, 0, 0), -28)
        rotate(FRAMES["knee"], "shin"+suffix, (1, 0, 0), 76)
        for digit in DIGITS:
            for joint, amount in enumerate((33, 59, 38), 1):
                name = f"{digit}.{joint:02}{suffix}"
                bone = rig.data.bones[name]
                axis = (bone.tail_local-bone.head_local).cross(Vector((0, -1, 0)))
                degrees = amount*(.55 if digit == "thumb" else 1)
                rotate(FRAMES["fingers"], name, axis, degrees*.62)
                rotate(FRAMES["deep_fingers"], name, axis, degrees)
    for frame, rotations in sorted(poses.items()):
        for bone in rig.pose.bones:
            bone.rotation_mode = "QUATERNION"
            bone.rotation_quaternion = rotations.get(bone.name, Quaternion())
            bone.keyframe_insert(data_path="rotation_quaternion", frame=frame, group=bone.name)
    rig.animation_data.action.name = "B1_Fit_Check"


def show_garment(index):
    for i, name in enumerate(GARMENTS):
        obj = bpy.data.objects[name]
        obj.hide_set(i != index)
        obj.hide_render = i != index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:])
    source = args.source.resolve()
    output = args.output_dir.resolve()
    if hashlib.sha256(source.read_bytes()).hexdigest() != SOURCE_SHA:
        raise ValueError("Input does not match the approved v05 source")
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise FileExistsError(f"Use an empty output directory: {output}")
    bpy.ops.wm.open_mainfile(filepath=str(source))
    scene = bpy.context.scene
    scene.frame_set(1)
    body = make_surface(scene)
    rig, tracks = make_rig(scene)
    weights = [distribute(v.co, tracks) for v in body.data.vertices]
    smooth_finger_roots(body.data, weights)
    bind(body, rig, weights)
    anatomy = bpy.data.collections["01 Body"]
    hair = bpy.data.collections["02 Hair"]
    outfit = bpy.data.collections["03 Outfit"]
    for obj in [*anatomy.objects, *hair.objects]:
        if obj.type == "MESH" and obj != body:
            bind(obj, rig, [{"head": 1.0}]*len(obj.data.vertices))
    footwear = []
    for obj in list(outfit.objects):
        if obj.name.startswith(("Boot.", "Sole.")):
            bind(obj, rig, [{"foot."+obj.name[-1]: 1.0}]*len(obj.data.vertices))
            footwear.append(obj)
        else:
            bpy.data.objects.remove(obj, do_unlink=True)
    garments = [make_clothing(body, rig, weights, name, index == 1)
                for index, name in enumerate(GARMENTS)]
    animate(rig)
    scene.frame_start, scene.frame_end = 1, RETURNS[-1]
    for name, frame in FRAMES.items():
        scene.timeline_markers.new(name, frame=frame)
    for frame in RETURNS:
        scene.timeline_markers.new("return", frame=frame)
    scene.frame_set(1)
    bpy.context.preferences.filepaths.save_version = 0
    show_garment(0)
    activate(body)
    bpy.ops.wm.save_as_mainfile(filepath=str(output / "shore-avatar-b1.blend"))
    for index, garment in enumerate(garments):
        show_garment(index)
        activate(rig)
        for obj in [*anatomy.objects, *hair.objects, *footwear, garment]:
            if obj.type == "MESH":
                obj.select_set(True)
        bpy.ops.export_scene.gltf(filepath=str(output / f"fit-{index+1}.glb"),
                                 use_selection=True, export_format="GLB",
                                 export_animation_mode="ACTIVE_ACTIONS", export_frame_range=True,
                                 export_force_sampling=True)


if __name__ == "__main__":
    main()

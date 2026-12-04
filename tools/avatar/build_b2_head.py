"""Make the editable M13B2 head/shoulder sample and its short performance."""

import argparse
from collections import Counter, defaultdict
import hashlib
import math
from pathlib import Path
import sys

import bmesh
import bpy
from mathutils import Quaternion, Vector
from mathutils.geometry import barycentric_transform

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_b2_study import (
    SKIN_COLOR, assign, bind, color_attribute, falloff, grow_tube, lashes, light,
    material, mesh_object, noise, painted_color, place_camera, rows_faces,
    skin_color, smooth, surface, surface_y,
)


SOURCE_SHA = "6e9751200da3794c7f9392d909770fa6776efce554865f7f0143c5bcad581153"
PROJECT = "shore-avatar-head-shoulders.blend"
STILL_SCALE = .542
TARGET = (0., -.015, 1.557)
FRONT = (0., -1., .020)
QUARTER = (.68, -1., .035)
MOTION = {"neutral": 1, "blink": 12, "reopen": 18, "mouth": 34, "mouth_return": 43,
          "turn": 57, "return": 72}


def active(obj):
    bpy.ops.object.select_all(action="DESELECT")
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)


def mix(a, b, t):
    return tuple(x+(y-x)*t for x, y in zip(a, b, strict=True))


def recalc(obj):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    bm.to_mesh(obj.data)
    bm.free()


def fitting_weights(obj, coordinates, indices, face, point):
    ids = indices[face]
    a, b, c = (coordinates[k] for k in ids)
    factors = barycentric_transform(point, a, b, c, Vector((1, 0, 0)),
                                    Vector((0, 1, 0)), Vector((0, 0, 1)))
    weights = defaultdict(float)
    for index, weight in zip(ids, factors, strict=True):
        for entry in obj.data.vertices[index].groups:
            weights[obj.vertex_groups[entry.group].name] += max(0., weight)*entry.weight
    top = sorted(weights, key=weights.get, reverse=True)[:4]
    total = sum(weights[name] for name in top)
    if total <= 0.:
        raise ValueError(f"Missing local weight on {obj.name}")
    return {key: weights[key]/total for key in top if weights[key] > 1e-6}


def head_bind(obj, rig):
    bind(obj, rig, [{"head": 1.}]*len(obj.data.vertices))


def drive_key(key, owner, name):
    driver = key.driver_add("value").driver
    var = driver.variables.new()
    var.name, var.type = "activity", "SINGLE_PROP"
    var.targets[0].id_type = "KEY"
    var.targets[0].id = owner
    var.targets[0].data_path = f'key_blocks["{name}"].value'
    driver.expression = "activity"


def eyelids(scene, collection, rig, body):
    obj = scene.objects["Eyes_Lids"]
    shifts = {
        ("Basis", 0): (0., .00025, .00115, .00075, 0., 0.),
        ("Basis", 1): (0., .00020, .00075, .00080, 0., 0.),
        ("Blink", 0): (0., 0., 0., .00120, .00180, 0.),
        ("Blink", 1): (0., 0., 0., .00040, .00165, 0.),
    }
    for key in obj.data.shape_keys.key_blocks:
        for i, node in enumerate(key.data):
            patch, offset = divmod(i, 246)
            col, row = divmod(offset, 6)
            window = 1-((col-20)/20)**2
            node.co.y += 1.47*window*shifts[key.name, patch%2][row]
    bpy.data.objects.remove(scene.objects["Upper lash strands"], do_unlink=True)
    lashes(obj, collection, rig, material("Lash | muted carbon", (.021, .013, .016), .67))
    rim_color = material("Lid edge | smoke rose", (.074, .031, .031), .63)
    obj.data.materials[1] = rim_color
    tree = body[0]
    brush = material("Brow fibres | umber and graphite", (.038, .028, .026), .69)
    shade = material("Brow roots | softened umber", (.125, .081, .069), .80)
    for suffix in (".L", ".R"):
        sclera = scene.objects["Sclera"+suffix].data.materials[0].node_tree.nodes.get("Principled BSDF")
        sclera.inputs["Base Color"].default_value = (.454, .408, .372, 1.)
    for suffix, side in ((".L", 1), (".R", -1)):
        brow = scene.objects["Brow"+suffix]
        points, faces = [], []
        for j in range(48):
            t = j/47
            x = side*(.014+.039*t)
            z = 1.635 + .0034*math.sin(math.pi*t*.94)-.003*t
            z += .00055*math.sin(j*2.617)
            length = .0015+.0028*(1-t)*math.sin(.25+math.pi*t*.91)
            path = []
            for i in range(6):
                f = i/5
                co = Vector((x+side*length*f, -.05, z+length*(.62-.76*t)*math.sin(f*1.28)))
                co.y = surface_y(tree, co)-.00028
                path.append(co)
            grow_tube(path, .000121, points, faces)
        assign(brow, shade)
        for i in range(0, len(brow.data.vertices), 2):
            a, b = brow.data.vertices[i:i+2]
            middle = (a.co+b.co)*.5
            a.co = middle.lerp(a.co, .70)
            b.co = middle.lerp(b.co, .70)
        brow.hide_render = False
        brow.hide_set(False)
        new = mesh_object("Brow fibres"+suffix, collection, points, faces, brush)
        head_bind(new, rig)


def seam_z(x):
    t = min(1., abs(x)/.0235)
    return 1.5496+.00184*t*t-.00084*falloff(t, .23)


def jaw_delta(point, bank=None):
    x, y, z = point
    offset = z-seam_z(x)
    lateral = 1-smooth(.012, .028, abs(x))
    towards_front = 1-smooth(-.043, -.019, y)
    if bank is None:
        bank = -1 if offset < 0 else 1
    if bank < 0:
        amount = lateral*towards_front*(1-smooth(.006, .039, max(0., -offset)))
        return Vector((0., .0019*amount, -.0078*amount))
    amount = lateral*towards_front*(1-smooth(.002, .015, max(0., offset)))
    return Vector((0., -.00023*amount, .00155*amount))


def brush_nose(obj):
    for v in obj.data.vertices:
        x, y, z = v.co
        if y >= -.054 or abs(x) > .027 or not 1.558 < z < 1.610:
            continue
        alar = falloff(abs(x)-.0104, .0051)*falloff(z-1.576, .0056)
        bridge = falloff(x, .0088)*falloff(z-1.596, .012)
        tip = falloff(x, .012)*falloff(z-1.579, .0057)
        amount = (.00155*alar+.00060*bridge-.00063*tip)*smooth(-.054, -.076, y)
        v.co.y -= amount
    obj.data.update()


def oral_cutter(collection, mat):
    points = []
    sides = 72
    for y, width, height, offset in (
        (-.109, .0198, .00148, 0.),
        (-.068, .0200, .00160, -.00005),
        (-.055, .0204, .0057, -.0014),
        (-.044, .0187, .0071, -.0027),
        (-.036, .012, .0045, -.0035),
    ):
        for j in range(sides):
            theta = math.tau*j/sides
            x = width*math.cos(theta)
            points.append((x, y, seam_z(x)+offset+height*math.sin(theta)))
    faces = [(i*sides+j, i*sides+(j+1)%sides, (i+1)*sides+(j+1)%sides, (i+1)*sides+j)
             for i in range(4) for j in range(sides)]
    faces.extend((tuple(reversed(range(sides))), tuple(range(4*sides, 5*sides))))
    obj = mesh_object("Oral pocket cutter", collection, points, faces, mat)
    recalc(obj)
    return obj


def cut(obj, cutter):
    active(obj)
    modifier = obj.modifiers.new("Inset anatomy", "BOOLEAN")
    modifier.operation, modifier.solver, modifier.object = "DIFFERENCE", "EXACT", cutter
    modifier.material_mode = "TRANSFER"
    obj.modifiers.move(len(obj.modifiers)-1, 0)
    bpy.ops.object.modifier_apply(modifier=modifier.name)
    bpy.data.objects.remove(cutter, do_unlink=True)


def ellipsoid(name, collection, center, radii, shade):
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=28, v_segments=16, radius=1.)
    bm.verts.index_update()
    points = [tuple(c+r*d for c, r, d in zip(center, radii, v.co, strict=True)) for v in bm.verts]
    faces = [tuple(v.index for v in face.verts) for face in bm.faces]
    bm.free()
    return mesh_object(name, collection, points, faces, shade)


def tooth_shell(name, collection, center, radii, shade):
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=2.)
    bmesh.ops.bevel(bm, geom=list(bm.edges), offset=.54, segments=5, profile=.56, affect="EDGES")
    bm.verts.index_update()
    points = [tuple(c+r*d for c, r, d in zip(center, radii, v.co, strict=True)) for v in bm.verts]
    faces = [tuple(v.index for v in face.verts) for face in bm.faces]
    bm.free()
    return mesh_object(name, collection, points, faces, shade)


def make_lips(scene, rig, body, old, collection):
    result = []
    for upper, name in ((True, "Upper_Lip"), (False, "Lower_Lip")):
        bpy.data.objects.remove(scene.objects[name], do_unlink=True)
        inner = (.348, .106, .091, 1.) if upper else (.404, .154, .137, 1.)
        shade = material("Lip | soft warm rose" if upper else "Lip | lower satin",
                         inner[:3], .54 if upper else .49, scatter=.068)
        painted_color(shade, "Perioral Tone")
        noise(shade, 2200, 2, .000088, .13)
        points, weights, colors = [], [], []
        rows, columns = 73, 13
        for i in range(rows):
            t = i/(rows-1)*2-1
            x = .0235*t
            arc = max(.016, 1-t*t)**.56
            seam = seam_z(x)
            for j in range(columns):
                f = j/(columns-1)
                bow = .0011*falloff(abs(t)-.34, .19) if upper else .00045
                reach = (.0081 if upper else .0093)+bow
                z = seam + (1 if upper else -1)*f*reach*arc
                co = Vector((x, -.07, z))
                co.y = surface_y(old[0], co)
                lift = ((.00109+.00122*math.sin(math.pi*f))*(1-smooth(.62, 1., f)))*arc
                co.y += .00064*smooth(.82, 1., f)-lift
                points.append(co)
                color = skin_color(co)
                pigment = arc*(1-smooth(.48, .85, f))*.83
                colors.append(mix(color, inner, pigment))
                ray, _, index, _ = old[0].ray_cast(Vector((x, -.27, z)), Vector((0., 1., 0.)), .30)
                if ray is None:
                    raise ValueError("The lip patch misses the head surface")
                weights.append(fitting_weights(body, old[1], old[2], index, ray))
        faces = list(rows_faces(rows, columns))
        if upper:
            faces = [face[::-1] for face in faces]
        part = mesh_object(name, collection, points, faces, shade)
        color_attribute(part, "Perioral Tone", colors)
        part.shape_key_add(name="Basis")
        key = part.shape_key_add(name="MouthOpen")
        for v in key.data:
            v.co += jaw_delta(v.co, 1 if upper else -1)
        bind(part, rig, weights)
        result.append(key)

    return result


def make_mouth(scene, rig, body, collection):
    old = surface(body, triangles=True)
    lip_keys = make_lips(scene, rig, body, old, collection)
    oral = material("Oral cavity | deep muted rose", (.068, .012, .018), .57)
    nasal = material("Nasal wall | warm occlusion", (.264, .103, .091), .73)
    for side in (-1, 1):
        point = Vector((side*.0081, -.08, 1.5745))
        point.y = surface_y(old[0], point)+.00123
        cut(body, ellipsoid("Nasal pocket cutter", collection, point,
                           (.00236, .0025, .00113), nasal))
        name = "Nostril.L" if side == 1 else "Nostril.R"
        bpy.data.objects.remove(scene.objects[name], do_unlink=True)
    cut(body, oral_cutter(collection, oral))
    # Exact Boolean blends cutter data into boundary points. Match the original
    # head/neck weight profile across both ends of every new facial edge.
    fitted = [v for v in body.data.vertices if abs(v.co.x) < .029
              and 1.522 < v.co.z < 1.594 and v.co.y < -.022]
    indices = [v.index for v in fitted]
    for group in body.vertex_groups:
        group.remove(indices)
    head, neck = (body.vertex_groups[name] for name in ("head", "neck"))
    for v in fitted:
        pick = smooth(1.495, 1.557, v.co.z)
        head.add([v.index], pick, "REPLACE")
        if pick < 1.:
            neck.add([v.index], 1.-pick, "REPLACE")
    for v in body.data.vertices:
        if not v.groups:
            raise ValueError("The facial inset produced an unweighted vertex")

    body.shape_key_add(name="Basis")
    opening = body.shape_key_add(name="MouthOpen")
    for v in opening.data:
        x, y, z = v.co
        if abs(x) < .028 and y < -.019 and 1.504 < z < 1.571:
            v.co += jaw_delta(v.co)
    owner = body.data.shape_keys

    for key in lip_keys:
        drive_key(key, owner, "MouthOpen")

    enamel = material("Enamel | warm pearl", (.51, .443, .344), .44, coat=.06)
    for i, x in enumerate((-.0132, -.0098, -.00625, -.00220, .00220, .00625, .0098, .0132)):
        co = Vector((x, -.075, seam_z(x)+.0020))
        co.y = surface_y(old[0], co)+.0079+.004*(abs(x)/.014)**1.4
        tooth = tooth_shell(f"Upper enamel {i+1}", collection, co,
                            (.00211 if abs(x)<.007 else .00170, .00178, .00285), enamel)
        head_bind(tooth, rig)
    tongue = ellipsoid("Tongue", collection, (0., -.0548, 1.5446), (.0115, .012, .0037),
                       material("Tongue | soft warm rose", (.305, .058, .068), .52, scatter=.08))
    tongue.shape_key_add(name="Basis")
    key = tongue.shape_key_add(name="MouthOpen")
    for v in key.data:
        v.co.z -= .0048
    drive_key(key, owner, "MouthOpen")
    head_bind(tongue, rig)
    return opening


def strand_field(scene, collection, rig):
    for label in ("Silhouette fibres Sweep.Main", "Silhouette fibres Sweep.Tuck"):
        bpy.data.objects.remove(scene.objects[label], do_unlink=True)
    toe = material("Hair | graphite roots", (.017, .032, .042), .58)
    mid = material("Hair | grey blue body", (.025, .050, .068), .55)
    shine = material("Hair | cool individual strands", (.032, .060, .075), .56)
    dark = material("Hair | cool shadow strands", (.021, .041, .055), .58)
    for shade in (toe, mid, shine, dark):
        shade.node_tree.nodes.get("Principled BSDF").inputs["Specular IOR Level"].default_value = .26
    noise(mid, 1900, 2, .000071, .19)
    group = bpy.data.collections["02 Hair"]
    for obj in group.objects:
        if obj.name != "Low_Tie":
            assign(obj, toe if obj.name in ("Scalp", "Gathered_Nape") else mid)
    names = ("Scalp", "Sweep.Main", "Sweep.Tuck", "Face_Lock.L", "Face_Lock.R",
             "Gathered_Nape", "Low_Tail", "Low_Tail.Ridge")
    for name in names:
        obj = scene.objects[name]
        tree, vert, _ = surface(obj)
        z_min, z_max = min(v.z for v in vert), max(v.z for v in vert)
        x_min, x_max = min(v.x for v in vert), max(v.x for v in vert)
        y_min, y_max = min(v.y for v in vert), max(v.y for v in vert)
        center = Vector(((x_min+x_max)/2, (y_min+y_max)/2, 0.))
        points, faces = [], []
        crown = name == "Scalp"
        count = 122 if crown else 65 if name.startswith("Sweep") else 32
        for j in range(count):
            u = (j+.45*math.sin(j*2.399))/(count-1)
            path = []
            for i in range(54):
                f = i/53
                z = z_max-(z_max-z_min)*(.055+(.87+.04*math.sin(j*.71))*f)
                if crown or name.startswith("Low_") or name == "Gathered_Nape":
                    angle = math.tau*u+(f-.23)*(.80+.26*math.sin(u*math.tau))
                    direction = Vector((math.sin(angle), -math.cos(angle), 0.))
                    point, normal, _, _ = tree.ray_cast(Vector((center.x, center.y, z))+direction*.18,
                                                         -direction, .27)
                else:
                    side = -1 if x_max < .009 or name.endswith(".R") else 1
                    if name.startswith("Sweep"):
                        start, end = (.006, .087) if side > 0 else (-.041, -.082)
                        x = start+(end-start)*f+(u-.5)*(.018+.022*f)
                    else:
                        x = x_min+(x_max-x_min)*(u*.64+.18+.20*math.sin(f*2.3))
                    x += .00110*math.sin(j*.54+f*8.)*math.sin(math.pi*f)
                    point, normal, _, _ = tree.ray_cast(Vector((x, -.25, z)), Vector((0., 1., 0.)), .32)
                if point is None:
                    if len(path) >= 7:
                        grow_tube(path, .000075+.000027*(j%4==1), points, faces)
                    path = []
                else:
                    path.append(point+normal*(.000035+.000060*math.sin(math.pi*f)))
            if len(path) >= 7:
                grow_tube(path, .000075+.000027*(j%4==1), points, faces)
        if not points:
            raise ValueError(f"No strands project to {name}")
        fibres = mesh_object("Hair flow "+name, collection, points, faces,
                             dark if name == "Scalp" else shine)
        head_bind(fibres, rig)

    # Short wisps grow across the existing visible hairline and lie against the temple.
    scalp = surface(scene.objects["Scalp"])[0]
    face = surface(scene.objects["Body_Surface"])[0]
    points, faces = [], []
    for side in (-1, 1):
        for j in range(22):
            x = side*(.023+.00172*j)
            root = None
            for k in range(82):
                z = 1.613+.0011*k
                ray = Vector((x, -.24, z))
                direction = Vector((0., 1., 0.))
                hair, _, _, _ = scalp.ray_cast(ray, direction, .30)
                skin, _, _, _ = face.ray_cast(ray, direction, .30)
                if hair and skin and hair.y < skin.y-.00022:
                    root = hair
                    break
            if root is None:
                continue
            path = []
            length = .00165+.0020*(.5+.5*math.cos(j*1.9))
            for i in range(9):
                t = i/8
                co = root+Vector((side*.0019*t, 0., -length*t))
                co.y = (1-t)*root.y+t*(surface_y(face, co)-.00032)
                path.append(co)
            grow_tube(path, .000095, points, faces)
    if not points:
        raise ValueError("Could not find a visible scalp boundary")
    ws = mesh_object("Fine temple hairline", collection, points, faces, mid)
    head_bind(ws, rig)


def neck_boundary(suit):
    edge_counts = Counter(edge for polygon in suit.data.polygons for edge in polygon.edge_keys)
    linked = defaultdict(list)
    for (a, b), n in edge_counts.items():
        if n == 1 and min(suit.data.vertices[i].co.z for i in (a, b)) > 1.4:
            linked[a].append(b)
            linked[b].append(a)
    if not linked or any(len(adjacent) != 2 for adjacent in linked.values()):
        raise ValueError("The upper outfit needs a single closed neckline")
    start = min(linked)
    ordered = [start]
    previous = None
    while True:
        following = next(i for i in linked[ordered[-1]] if i != previous)
        if following == start:
            break
        previous = ordered[-1]
        ordered.append(following)
    if len(ordered) != len(linked):
        raise ValueError("Multiple upper garment boundaries")
    return ordered


def neck_and_sleeves(scene, collection, rig):
    suit = scene.objects["Fit_B_Long_Sleeve"]
    tree, coord, tri = surface(suit, triangles=True)
    lapel = material("Collar | cool grey woven shell", (.175, .255, .280), .76)
    facing = material("Collar | interior storm weave", (.042, .095, .114), .72)
    edge = material("Bound edges | pale slate fibre", (.305, .417, .435), .76)
    panels = material("Shoulder | reinforced cool weave", (.169, .239, .261), .81)
    for shade in (lapel, facing, edge, panels):
        noise(shade, 1420, 2, .00021, .27)
    outline = neck_boundary(suit)
    points, rows = [], []
    rings = 8
    for j in range(rings):
        t = j/(rings-1)
        for i in outline:
            v = suit.data.vertices[i]
            point = v.co.copy()
            radial = Vector((point.x, point.y-.003, 0.)).normalized()
            front = smooth(.003, -.044, point.y)
            height = (1.492-.0080*front-point.z)*t
            point += radial*(-.0054*t)+Vector((0., 0., height))
            points.append(point)
            rows.append({suit.vertex_groups[g.group].name: g.weight for g in v.groups})
    n = len(outline)
    faces = [(i*n+j, i*n+(j+1)%n, (i+1)*n+(j+1)%n, (i+1)*n+j)
             for i in range(rings-1) for j in range(n)]
    obj = mesh_object("Stand collar | bound cloth", collection, points, faces, lapel)
    obj.data.materials.append(edge)
    obj.data.materials.append(facing)
    for polygon in obj.data.polygons:
        if polygon.index//n == rings-2:
            polygon.material_index = 1
    bind(obj, rig, rows)
    trim = obj.modifiers.new("Collar shell and lining", "SOLIDIFY")
    trim.thickness, trim.offset, trim.material_offset = .0016, 0., 2
    for suffix in (".L", ".R"):
        upper = rig.data.bones["upper_arm"+suffix]
        axis = (upper.tail_local-upper.head_local).normalized()
        crest = (Vector((0., 0., 1.))-axis*axis.z).normalized()
        forward = crest.cross(axis)
        if forward.y > 0.:
            forward.negate()
        points, weights = [], []
        rows, columns = 10, 103
        for i in range(rows):
            k = i/(rows-1)
            for j in range(columns):
                t = j/(columns-1)
                theta = -1.83+3.66*t
                direction = crest*math.cos(theta)+forward*math.sin(theta)
                center = upper.head_local.lerp(upper.tail_local, .282+.132*k+.019*math.cos(theta))
                point, normal, face, _ = tree.ray_cast(center+direction*.085, -direction, .10)
                if point is None:
                    raise ValueError(f"No sleeve fit for shoulder {suffix}")
                fold = .00070*math.sin(math.pi*k)**2
                points.append(point+normal*(.00075+fold))
                weights.append(fitting_weights(suit, coord, tri, face, point))
        band = mesh_object("Bound upper sleeve"+suffix, collection, points,
                           list(rows_faces(rows, columns)), panels)
        band.data.materials.append(edge)
        for f in band.data.polygons:
            if f.index//(columns-1) in (0, rows-2):
                f.material_index = 1
        bind(band, rig, weights)
    return obj


def keep_action(rig):
    anim = rig.animation_data
    current = anim.action
    if current is None or current.name != "B1_Fit_Check":
        raise ValueError("Expected the original B1 fit action")
    current.use_fake_user = True
    anim.action = None
    return current


def animate(scene, rig, open_key):
    keep_action(rig)
    blink = scene.objects["Eyes_Lids"].data.shape_keys.key_blocks["Blink"]
    for key, points in (
        (blink, ((1, 0.), (7, 0.), (12, 1.), (13, 1.), (18, 0.), (72, 0.))),
        (open_key, ((1, 0.), (23, 0.), (34, 1.), (36, 1.), (43, 0.), (72, 0.))),
    ):
        for frame, value in points:
            key.value = value
            key.keyframe_insert(data_path="value", frame=frame, group=key.name)
        key.id_data.animation_data.action.name = "Head sample | "+key.name
    for name, peak in (("neck", 6.), ("head", 17.)):
        rest = rig.data.bones[name].matrix_local.to_3x3()
        yaw = rest.inverted() @ Vector((0., 0., 1.))
        bone = rig.pose.bones[name]
        bone.rotation_mode = "QUATERNION"
        for frame, angle in ((1, 0.), (46, 0.), (57, peak), (60, peak), (72, 0.)):
            bone.rotation_quaternion = Quaternion(yaw, math.radians(angle))
            bone.keyframe_insert(data_path="rotation_quaternion", frame=frame, group=name)
    rig.animation_data.action.name = "Head sample | controlled turn"
    for name, frame in MOTION.items():
        scene.timeline_markers.new("Head sample "+name, frame=frame)
    scene.frame_start, scene.frame_end = 1, 72
    scene.render.fps = 24
    scene.frame_set(1)


def studio(scene):
    lights = bpy.data.collections["B2 Neutral Studio"]
    for obj in lights.objects:
        if obj.type == "LIGHT":
            obj.hide_render = True
    aim = (0., -.018, 1.59)
    light(lights, "Head key softbox", aim, (-.47, -.89, .44), 34, .88)
    light(lights, "Head fill softbox", aim, (.52, -.73, .15), 21, .83)
    light(lights, "Head rim softbox", aim, (.26, .46, .42), 16, .66)
    scene.render.film_transparent = False
    background = scene.world.node_tree.nodes.get("Background")
    background.inputs["Color"].default_value = (.116, .116, .116, 1.)
    background.inputs["Strength"].default_value = .53
    scene.cycles.samples = 36
    scene.cycles.use_denoising = True
    scene.render.use_persistent_data = True
    scene.render.resolution_x, scene.render.resolution_y = 1440, 1160
    place_camera(scene.camera, TARGET, QUARTER, STILL_SCALE)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:])
    path, output = args.source.resolve(), args.output_dir.resolve()
    if hashlib.sha256(path.read_bytes()).hexdigest() != SOURCE_SHA:
        raise ValueError("Expected the delivered coastal direction")
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise FileExistsError(f"Use an empty directory: {output}")
    bpy.ops.wm.open_mainfile(filepath=str(path))
    scene = bpy.context.scene
    scene.frame_set(1)
    rig, body = scene.objects["Body_Rig"], scene.objects["Body_Surface"]
    group = bpy.data.collections.new("M13B2 Head and shoulders | editable")
    scene.collection.children.link(group)
    brush_nose(body)
    eyelids(scene, group, rig, surface(body))
    mouth = make_mouth(scene, rig, body, group)
    strand_field(scene, group, rig)
    neck_and_sleeves(scene, group, rig)
    animate(scene, rig, mouth)
    studio(scene)
    scene["M13B2 Stage"] = "Head and shoulders approval sample"
    bpy.context.preferences.filepaths.save_version = 0
    active(rig)
    bpy.ops.wm.save_as_mainfile(filepath=str(output/PROJECT))


if __name__ == "__main__":
    main()

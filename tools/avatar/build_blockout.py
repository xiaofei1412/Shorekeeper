"""Build the editable M13A blockout using Blender's bundled Python."""

import argparse
import math
import sys
from pathlib import Path

import bmesh
import bpy
from mathutils import Vector


TAU = math.tau
HEAD = (
    # height, half width, depth center, front radius, back radius
    (1.504, .014, -.029, .018, .021),
    (1.514, .031, -.025, .035, .033),
    (1.532, .052, -.012, .055, .046),
    (1.553, .061, -.001, .067, .063),
    (1.578, .068, .003, .073, .073),
    (1.603, .072, .005, .074, .078),
    (1.625, .072, .007, .072, .080),
    (1.648, .074, .008, .075, .083),
    (1.673, .070, .010, .068, .080),
    (1.698, .056, .013, .052, .062),
    (1.718, .032, .014, .033, .036),
    (1.727, .004, .014, .005, .005),
)
EYE_Z = 1.608
EYE_X = .033
EYE_WIDTH = .019
INDEX = ((.388, -.028, .963), (.386, -.030, .931),
         (.385, -.033, .910), (.385, -.038, .894))


def smooth_samples(points, subdivisions):
    """Sample a sequence of control rows with Catmull–Rom interpolation."""
    for i in range(len(points) - 1):
        a, b = points[max(0, i - 1)], points[i]
        c, d = points[i + 1], points[min(len(points) - 1, i + 2)]
        for step in range(subdivisions):
            t = step / subdivisions
            yield tuple(.5 * (2 * q + (r - p) * t
                              + (2 * p - 5 * q + 4 * r - s) * t**2
                              + (3 * q - p - 3 * r + s) * t**3)
                        for p, q, r, s in zip(a, b, c, d))
    yield points[-1]


def ring_mesh(rows, cap=True):
    width = len(rows[0])
    vertices = [vertex for row in rows for vertex in row]
    faces = [(i * width + j, i * width + (j + 1) % width,
              (i + 1) * width + (j + 1) % width, (i + 1) * width + j)
             for i in range(len(rows) - 1) for j in range(width)]
    if cap:
        faces.extend([tuple(reversed(range(width))),
                      tuple(range(len(vertices) - width, len(vertices)))])
    return vertices, faces


def material(name, color, roughness=.76, metallic=0):
    result = bpy.data.materials.new(name)
    result.diffuse_color = (*color, 1)
    shader = result.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = result.diffuse_color
    shader.inputs["Roughness"].default_value = roughness
    shader.inputs["Metallic"].default_value = metallic
    return result


def collection(name):
    result = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(result)
    return result


def mesh(name, group, shade, geometry):
    vertices, faces = geometry
    data = bpy.data.meshes.new(name)
    data.from_pydata(vertices, [], faces)
    editing = bmesh.new()
    editing.from_mesh(data)
    bmesh.ops.recalc_face_normals(editing, faces=editing.faces)
    editing.to_mesh(data)
    editing.free()
    obj = bpy.data.objects.new(name, data)
    group.objects.link(obj)
    data.materials.append(shade)
    for polygon in data.polygons:
        polygon.use_smooth = True
    return obj


def sweep(points, sections=16, steps=4, depth=(0, 1, 0)):
    """Loft oval sections along a path with independent width and depth."""
    samples = list(smooth_samples(points, steps))
    depth_axis = Vector(depth)
    rows = []
    for i, (x, y, z, width, thickness) in enumerate(samples):
        here = Vector((x, y, z))
        tangent = (Vector(samples[min(i + 1, len(samples) - 1)][:3])
                   - Vector(samples[max(i - 1, 0)][:3])).normalized()
        across = tangent.cross(depth_axis).normalized()
        normal = across.cross(tangent)
        rows.append([tuple(here + across * (width * math.cos(TAU * j / sections))
                           + normal * (thickness * math.sin(TAU * j / sections)))
                     for j in range(sections)])
    return ring_mesh(rows)


def vertical(points, sections=40, steps=4):
    return ring_mesh([[(x + width * math.sin(TAU * j / sections),
                        y - depth * math.cos(TAU * j / sections), z)
                       for j in range(sections)]
                      for z, x, y, width, depth in smooth_samples(points, steps)])


def ball(name, group, shade, center, radii):
    x, y, z = center
    rx, ry, rz = radii
    rows = [[(x + rx * math.sin(phi) * math.sin(TAU*j/24),
              y - ry * math.sin(phi) * math.cos(TAU*j/24), z - rz * math.cos(phi))
             for j in range(24)]
            for phi in [math.pi * i / 16 for i in range(1, 16)]]
    return mesh(name, group, shade, ring_mesh(rows))


def facial_relief(x, z):
    def feature(cx, cz, rx, rz, amount):
        return amount * math.exp(-((x-cx)/rx)**2 - ((z-cz)/rz)**2)

    side = abs(x)
    return (feature(0, 1.594, .016, .036, .013)
            + feature(0, 1.580, .016, .012, .019)
            + feature(.010, 1.577, .007, .007, .006)
            + feature(-.010, 1.577, .007, .007, .006)
            + feature(0, 1.554, .027, .014, .009)
            + feature(0, 1.525, .026, .010, .007)
            + .006 * math.exp(-((side-.047)/.019)**2 - ((z-1.584)/.018)**2)
            - .008 * math.exp(-((side-.031)/.020)**2 - ((z-EYE_Z)/.011)**2))


HEAD_SAMPLES = list(smooth_samples(HEAD, 8))


def face_y(x, z):
    for left, right in zip(HEAD_SAMPLES, HEAD_SAMPLES[1:]):
        if left[0] <= z <= right[0]:
            t = (z-left[0])/(right[0]-left[0])
            width, center, front = (a + (b-a)*t for a, b in zip(left[1:4], right[1:4]))
            cos = math.sqrt(max(0, 1-(x/width)**2))
            return center - front*cos - facial_relief(x, z)*cos**4
    raise ValueError(f"Feature outside face profile at z={z}")


def face_geometry():
    rows = []
    for z, width, center, front, back in HEAD_SAMPLES:
        row = []
        for j in range(96):
            sin, cos = math.sin(TAU*j/96), math.cos(TAU*j/96)
            x = width * sin
            y = center - (front if cos >= 0 else back) * cos
            if cos > 0:
                y -= facial_relief(x, z)*cos**4
            row.append((x, y, z))
        rows.append(row)
    return ring_mesh(rows)


def patch(columns):
    width = len(columns[0])
    faces = [(i*width+j, (i+1)*width+j, (i+1)*width+j+1, i*width+j+1)
             for i in range(len(columns)-1) for j in range(width-1)]
    return [vertex for column in columns for vertex in column], faces


def merge(parts):
    vertices, faces = [], []
    for points, polygons in parts:
        offset = len(vertices)
        vertices.extend(points)
        faces.extend(tuple(offset + i for i in face) for face in polygons)
    return vertices, faces


def almond(t):
    arc = max(.01, 1 - t*t)
    line = EYE_Z + .0027*t
    return line - .0038*arc, line + .0064*arc


def eye_point(side, t, z, depth=0):
    x = side * (EYE_X + EYE_WIDTH*t)
    return (x, face_y(x, z) - .0014 - .0037*max(0, 1-t*t) + depth, z)


def lids(side, upper, closed):
    columns = []
    for i in range(41):
        t = i/20 - 1
        low, high = almond(t)
        join = low + (high-low)*.36
        edge = high if upper else low
        step = (.009 if upper else -.008) * max(.006, 1-t*t)
        rim = join - (.00045 if upper else -.00045) * (1-t*t) if closed else edge
        column = []
        for s in (0, .073, .18, .42, .69, 1):
            z = rim + (edge+step-rim)*s
            outside = max(0, (z-edge)/step)
            depth = (-.00165 if upper else -.00115) + .0092*outside**2
            column.append(eye_point(side, t, z, depth))
        columns.append(column)
    return patch(columns)


def eye_color(side, center_t, rz, half_width, bias):
    columns = []
    for i in range(25):
        u = i/12 - 1
        t = center_t + half_width*u
        low, high = almond(t)
        center = EYE_Z + .0012
        reach = rz * math.sqrt(max(.0001, 1-u*u))
        bottom, top = max(low, center-reach), min(high, center+reach)
        columns.append([eye_point(side, t, bottom + (top-bottom)*j/4, bias)
                        for j in range(5)])
    return patch(columns)


def make_face(group, skin, accent, eye_white, iris, pupil, lips_color):
    mesh("Face", group, skin, face_geometry())
    open_lids = merge(lids(side, upper, False) for side in (-1, 1) for upper in (False, True))
    closed_lids = merge(lids(side, upper, True) for side in (-1, 1) for upper in (False, True))
    obj = mesh("Eyes_Lids", group, skin, open_lids)
    obj.data.materials.append(accent)
    # The narrow upper rim remains attached to the lid as it closes.
    polygons_per_lid = len(obj.data.polygons) // 4
    for start in (polygons_per_lid, 3 * polygons_per_lid):
        for polygon_index in range(start, start + polygons_per_lid, 5):
            obj.data.polygons[polygon_index].material_index = 1
    obj.shape_key_add(name="Basis")
    blink = obj.shape_key_add(name="Blink")
    for vertex, co in zip(blink.data, closed_lids[0]):
        vertex.co = co
    blink.value = 0

    for side, suffix in ((-1, "R"), (1, "L")):
        columns = []
        for i in range(41):
            t = i/20-1
            low, high = almond(t)
            columns.append([eye_point(side, t, low+(high-low)*j/6, .00035) for j in range(7)])
        mesh("Sclera."+suffix, group, eye_white, patch(columns))
        mesh("Iris."+suffix, group, iris, eye_color(side, -.03, .0059, .36, -.00008))
        mesh("Pupil."+suffix, group, pupil, eye_color(side, -.03, .0036, .17, -.00025))
        brows = []
        for i in range(29):
            t = i/14-1
            f = 1-t*t
            z = 1.630 + .0032*t + .0036*f
            x = side * (EYE_X + .021*t)
            brows.append([(x, face_y(x, z+h)-.0016, z+h)
                          for h in (-.0016*f-.0003, .0019*f+.0003)])
        mesh("Brow."+suffix, group, accent, patch(brows))
        ball("Ear."+suffix, group, skin, (side*.071, .007, 1.586), (.012, .014, .024))
        x, z = side*.008, 1.574
        ball("Nostril."+suffix, group, lips_color,
             (x, face_y(x, z)+.00033, z), (.0030, .0007, .0007))


    for upper in (False, True):
        columns = []
        for i in range(33):
            t = i/16-1
            arc = 1-t*t
            x = .021*t
            seam = 1.5487 + .0017*t*t - .0010*math.exp(-(t/.21)**2)
            fullness = .0025 + (.002*math.exp(-((abs(t)-.34)/.26)**2) if upper else .0019)
            outer = seam + (1 if upper else -1)*fullness*arc
            columns.append([(x, face_y(x, z)-.0004-.0015*arc*math.sin(math.pi*s), z)
                            for s in (0, .35, .7, 1)
                            for z in [seam + (outer-seam)*s]])
        mesh("Upper_Lip" if upper else "Lower_Lip", group, lips_color, patch(columns))


def make_hair(group, base, lit, shadow):
    rows = []
    for ring in range(1, 29):
        row = []
        for j in range(100):
            t = TAU*j/100
            front = math.cos(t)
            limit = (2.05 - .80*front + .09*math.sin(t)
                     + .065*math.sin(3*t+.4) * max(0, front))
            p = limit * ring/28
            x = .087*math.sin(p)*math.sin(t)
            y = .012 - (.093 if front > 0 else .102)*math.sin(p)*front
            z = 1.631 + .117*math.cos(p)
            row.append((x, y, z))
        rows.append(row)
    vertices, faces = ring_mesh(rows, cap=False)
    faces.append(tuple(reversed(range(len(rows[0])))))
    mesh("Scalp", group, base, (vertices, faces))
    locks = (
        ("Sweep.Main", lit, [
            (-.035, -.022, 1.737, .003, .002),
            (-.011, -.051, 1.726, .029, .011),
            (.025, -.061, 1.700, .038, .013),
            (.065, -.059, 1.654, .027, .017),
            (.083, -.036, 1.607, .025, .018),
            (.080, -.017, 1.557, .019, .018),
            (.065, -.017, 1.511, .011, .011),
            (.048, -.030, 1.490, .0018, .0020),
        ]),
        ("Sweep.Temple", base, [
            (-.040, -.030, 1.730, .002, .002),
            (-.058, -.053, 1.701, .015, .012),
            (-.069, -.052, 1.664, .019, .013),
            (-.078, -.020, 1.617, .020, .014),
            (-.083, .026, 1.575, .018, .015),
            (-.073, .035, 1.522, .013, .017),
            (-.056, .020, 1.489, .0018, .002),
        ]),
        ("Nape.L", shadow, [
            (.048, .063, 1.677, .005, .006), (.072, .058, 1.612, .025, .024),
            (.076, .050, 1.552, .026, .024), (.064, .057, 1.503, .019, .023),
            (.052, .046, 1.468, .012, .013), (.030, .028, 1.462, .002, .002),
        ]),
        ("Nape.R", base, [
            (-.053, .054, 1.688, .004, .006), (-.073, .057, 1.615, .024, .023),
            (-.065, .068, 1.559, .028, .026), (-.050, .066, 1.515, .023, .025),
            (-.033, .057, 1.481, .018, .015), (-.016, .044, 1.472, .002, .002),
        ]),
        ("Nape.Center", lit, [
            (.009, .096, 1.652, .008, .006), (.013, .104, 1.601, .035, .017),
            (.013, .093, 1.551, .035, .022), (.007, .077, 1.505, .029, .020),
            (.022, .065, 1.480, .003, .003),
        ]),
    )
    for name, shade, points in locks:
        mesh(name, group, shade, sweep(points, 28, 7))


def coat_tail(side, group, fabric, lining):
    columns = []
    for i in range(49):
        t = i/48
        angle = 1.10 + 1.87*t
        hem = .430 + .155*(1-t)**2 + (.050 if side < 0 else 0)*math.sin(math.pi*t)
        column = []
        for j in range(29):
            s = j/28
            z = 1.086 + (hem-1.086)*s
            ease = math.exp(-((z-.949)/.105)**2)
            radius = .130 + .044*math.sin(s*math.pi*.8) + .026*ease
            depth = .083 + .057*s + .042*ease
            ripple = .009*math.sin(5*angle+.55)*s*s
            x = side*(radius+ripple)*math.sin(angle+.036*s)
            y = .008 - (depth+ripple)*math.cos(angle+.036*s)
            column.append((x, y, z))
        columns.append(column)
    obj = mesh("Storm_Coat_Tail."+("L" if side > 0 else "R"), group, fabric, patch(columns))
    obj.data.materials.append(lining)
    thickness = obj.modifiers.new("Cloth Thickness", "SOLIDIFY")
    thickness.thickness = .004
    thickness.material_offset = 1
    thickness.material_offset_rim = 1


def fuse(obj, spacing, smoothing=4):
    """Fuse overlapping clay forms before adding any deformation weights."""
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    obj.data.remesh_voxel_size = spacing
    obj.data.use_remesh_preserve_volume = True
    bpy.ops.object.voxel_remesh()
    modifier = obj.modifiers.new("Soften clay transitions", "SMOOTH")
    modifier.iterations = smoothing
    modifier.factor = .72
    bpy.ops.object.modifier_apply(modifier=modifier.name)
    for polygon in obj.data.polygons:
        polygon.use_smooth = True
    obj.select_set(False)


def make_body(body, clothing, skin, suit, fabric, trim, lining, hardware):
    mesh("Torso_Base", body, skin, vertical([
        (.882, 0, .011, .061, .029), (.929, 0, .011, .116, .052),
        (1.008, 0, .010, .113, .059), (1.100, 0, .005, .088, .055),
        (1.215, 0, .007, .104, .066), (1.324, 0, .010, .122, .074),
        (1.390, 0, .012, .132, .061), (1.434, 0, .009, .081, .050),
        (1.468, 0, .005, .043, .045), (1.534, 0, .000, .034, .035),
    ]))
    mesh("Storm_Jacket", clothing, fabric, vertical([
        (1.018, 0, .008, .135, .083), (1.069, 0, .004, .119, .079),
        (1.118, 0, .005, .111, .071), (1.200, 0, .006, .121, .082),
        (1.287, 0, .001, .139, .098), (1.375, 0, .009, .162, .082),
        (1.419, 0, .011, .142, .068), (1.444, 0, .008, .084, .059),
        (1.457, 0, .006, .051, .050),
    ]))
    mesh("Storm_Collar", clothing, trim, vertical([
        (1.444, 0, .006, .057, .049), (1.458, 0, .003, .052, .048),
        (1.488, 0, .002, .047, .045),
    ]))
    mesh("Utility_Belt", clothing, trim, vertical([
        (1.059, 0, .004, .122, .082), (1.069, 0, .004, .123, .082),
        (1.092, 0, .005, .117, .078), (1.097, 0, .005, .114, .077),
    ]))
    mesh("Wrap_Seam", clothing, trim, sweep([
        (-.038, -.033, 1.473, .004, .003),
        (-.058, -.050, 1.427, .005, .003),
        (-.033, -.074, 1.384, .007, .004),
        (.018, -.089, 1.337, .007, .005),
        (.053, -.087, 1.278, .006, .005),
        (.067, -.067, 1.201, .005, .004),
        (.054, -.062, 1.116, .004, .003),
        (.044, -.073, 1.089, .003, .002),
    ]))
    mesh("Belt_Clasp", clothing, hardware, vertical([
        (1.065, .031, -.078, .021, .004),
        (1.073, .031, -.078, .024, .007),
        (1.090, .031, -.074, .021, .006),
        (1.096, .031, -.073, .016, .003),
    ], 20))
    trousers = [vertical([
        (.878, 0, .007, .070, .046), (.901, 0, .012, .122, .065),
        (.951, 0, .013, .142, .083), (1.003, 0, .009, .133, .081),
        (1.044, 0, .007, .117, .072),
    ])]
    for side, suffix in ((-1, "R"), (1, "L")):
        def mirrored(rows):
            return [(z, side*x, y, w, d) for z, x, y, w, d in rows]

        arm = [
            (1.031, .401, -.017, .023, .019), (1.044, .389, -.015, .029, .025),
            (1.111, .359, .002, .037, .033), (1.179, .329, .020, .043, .039),
            (1.237, .301, .024, .047, .043), (1.299, .269, .014, .047, .044),
            (1.362, .221, .008, .052, .052), (1.396, .190, .009, .049, .053),
            (1.419, .154, .009, .038, .045), (1.431, .124, .009, .027, .038),
        ]
        mesh("Arm."+suffix, body, skin, vertical(mirrored(arm)))
        sleeve = [(z, x, y, w+.008, d+.007) for z, x, y, w, d in arm[1:]]
        mesh("Sleeve."+suffix, clothing, fabric, vertical(mirrored(sleeve)))
        mesh("Cuff."+suffix, clothing, trim, vertical(mirrored([
            (1.032, .395, -.015, .031, .028), (1.047, .388, -.014, .039, .035),
            (1.073, .375, -.008, .042, .038), (1.082, .372, -.005, .041, .039),
        ])))
        mesh("Leg_and_Foot_Base."+suffix, body, skin, vertical(mirrored([
            (.027, .108, -.036, .035, .078), (.055, .106, -.031, .037, .076),
            (.084, .106, -.009, .035, .058), (.135, .103, .011, .031, .032),
            (.235, .101, .021, .034, .034), (.358, .097, .026, .045, .042),
            (.467, .089, .010, .042, .038), (.520, .085, -.004, .045, .045),
            (.628, .082, .006, .053, .053), (.801, .074, .011, .064, .062),
            (.926, .061, .012, .061, .057), (.974, .060, .012, .043, .043),
        ]), 28))
        trousers.append(vertical(mirrored([
            (.170, .104, .015, .041, .041), (.290, .099, .025, .045, .045),
            (.381, .092, .030, .055, .055), (.468, .087, .010, .050, .048),
            (.529, .085, -.006, .055, .055), (.592, .084, .001, .063, .061),
            (.731, .079, .012, .068, .075), (.840, .073, .013, .074, .081),
            (.938, .061, .013, .068, .072), (.998, .062, .011, .054, .063),
        ])))
        boot = [
            (.019, .108, -.053, .049, .113), (.034, .107, -.053, .047, .112),
            (.055, .106, -.046, .047, .107), (.088, .106, -.018, .043, .078),
            (.125, .105, .009, .043, .051), (.187, .102, .016, .045, .049),
            (.248, .099, .019, .048, .050),
        ]
        mesh("Boot."+suffix, clothing, trim, vertical(mirrored(boot)))
        mesh("Sole."+suffix, clothing, lining, vertical(mirrored([
            (0, .108, -.052, .048, .110), (.009, .108, -.053, .051, .115),
            (.025, .108, -.053, .050, .114), (.031, .108, -.053, .048, .112),
        ])))
        coat_tail(side, clothing, fabric, lining)
    fuse(mesh("Trousers", clothing, suit, merge(trousers)), .0068)


def make_hand(side, group, skin):
    suffix = "L" if side > 0 else "R"
    parts = [vertical([
        (.950, side*.416, -.023, .029, .007), (.966, side*.416, -.025, .040, .013),
        (.988, side*.410, -.020, .039, .017), (1.013, side*.407, -.018, .029, .019),
        (1.041, side*.393, -.016, .021, .019),
    ], 28)]
    digits = (
        (INDEX, .0090),
        (((.411, -.025, .960), (.410, -.029, .926),
          (.410, -.033, .903), (.409, -.041, .884)), .0093),
        (((.433, -.023, .965), (.434, -.026, .933),
          (.434, -.031, .912), (.433, -.038, .898)), .0085),
        (((.446, -.020, .970), (.453, -.023, .947),
          (.455, -.027, .931), (.455, -.033, .917)), .0073),
        (((.387, -.029, 1.004), (.369, -.040, .969),
          (.357, -.043, .946), (.356, -.049, .931)), .011),
    )
    for (base, p1, p2, tip), radius in digits:
        inside = (base[0], base[1], base[2] + .014)
        points = [(inside, .85), (base, 1.04), (p1, .86), (p2, .73), (tip, .52),
                  ((tip[0], tip[1]-.001, tip[2]-.003), .20)]
        profile = [(side*x, y, z, radius*r, radius*r*.84) for (x, y, z), r in points]
        parts.append(sweep(profile, 20, 6))
    hand = mesh("Hand."+suffix, group, skin, merge(parts))
    fuse(hand, .00185, smoothing=7)
    return hand


def make_rig(group, hand):
    data = bpy.data.armatures.new("Rig")
    rig = bpy.data.objects.new("Rig", data)
    group.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    root = data.edit_bones.new("root")
    root.head, root.tail = (0, 0, 0), (0, 0, .15)
    wrist = data.edit_bones.new("hand.L")
    wrist.head, wrist.tail = (.402, -.018, 1.025), INDEX[0]
    wrist.parent = root
    parent = wrist
    names = ["hand.L"]
    for i, (head, tail) in enumerate(zip(INDEX, INDEX[1:]), 1):
        names.append(f"index.{i:02d}.L")
        bone = data.edit_bones.new(names[-1])
        bone.head, bone.tail = head, tail
        bone.parent, bone.use_connect = parent, True
        parent = bone
    bpy.ops.object.mode_set(mode="OBJECT")
    rig.select_set(False)
    groups = [hand.vertex_groups.new(name=name) for name in names]
    for vertex in hand.data.vertices:
        x, _, z = vertex.co
        if not .376 < x < .399:
            groups[0].add([vertex.index], 1., "REPLACE")
            continue
        blend = .007
        weights = [max(0, min(1, (point[2]+blend-z)/(2*blend))) for point in INDEX[:3]]
        for group, weight in zip(groups, (1-weights[0], weights[0]-weights[1],
                                           weights[1]-weights[2], weights[2])):
            if weight > 1e-6:
                group.add([vertex.index], weight, "REPLACE")
    modifier = hand.modifiers.new("Finger Skin", "ARMATURE")
    modifier.object = rig
    hand.parent = rig
    for name, angle in zip(names[1:], (-.25, -.62, -.24)):
        bone = rig.pose.bones[name]
        bone.rotation_mode = "XYZ"
        for frame, rotation in ((1, 0), (13, angle), (25, 0)):
            bone.rotation_euler.x = rotation
            bone.keyframe_insert(data_path="rotation_euler", index=0, frame=frame, group=name)
    rig.animation_data.action.name = "FingerCurl"
    rig.display_type = "WIRE"


def build():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.length_unit = "METERS"
    scene.frame_start, scene.frame_end = 1, 25
    scene.render.fps = 24
    scene["Rest pose"] = "A-pose, ground Z=0 m, up +Z, front -Y"
    body, hair, clothing, rig_group = (collection(name) for name in
                                       ("01 Body", "02 Hair", "03 Outfit", "04 Rig"))
    skin = material("Porcelain Clay", (.51, .52, .54))
    eye_white = material("Eye Clay", (.54, .59, .62), .54)
    iris = material("Iris Slate", (.112, .17, .20), .52)
    detail = material("Graphite", (.047, .054, .063))
    lips = material("Warm Clay", (.31, .285, .29))
    make_face(body, skin, detail, eye_white, iris, detail, lips)
    make_hair(hair, material("Hair Graphite", (.078, .100, .13)),
              material("Hair Top Slate", (.095, .122, .151)),
              material("Hair Nape Slate", (.068, .087, .106)))
    make_body(body, clothing, skin, material("Trouser Twill", (.16, .176, .191)),
              material("Storm Fabric", (.265, .313, .351)),
              material("Storm Cuff", (.105, .125, .143)),
              material("Coat Lining", (.14, .176, .196)),
              material("Matte Clasp", (.38, .42, .44), .52, .25))
    make_hand(-1, body, skin)
    hand = make_hand(1, body, skin)
    make_rig(rig_group, hand)
    scene.frame_set(1)
    # Put the complete model in view when the source opens in the editing workspace.
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == "VIEW_3D":
                region = area.spaces.active.region_3d
                region.view_location = (0, 0, .87)
                region.view_rotation = (math.cos(math.pi/4), math.sin(math.pi/4), 0, 0)
                region.view_distance = 2.55
                region.view_perspective = "ORTHO"
                area.spaces.active.overlay.show_floor = False
                area.spaces.active.overlay.show_axis_x = False
                area.spaces.active.overlay.show_axis_y = False
                area.spaces.active.shading.color_type = "MATERIAL"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:])
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=False)
    build()
    bpy.ops.wm.save_as_mainfile(filepath=str(output/"shore-avatar.blend"))


if __name__ == "__main__":
    main()

"""Build the first editable M13B2 face and hand study from the approved B1 source."""

import argparse
import hashlib
import math
from pathlib import Path
import sys

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.geometry import barycentric_transform


B1_SHA = "83408dda407d762f8a6eeca52ba1046700e74367107b9dbe935198628c7c7c61"
SOURCE_NAME = "shore-avatar-b2-study.blend"
DIGITS = ("thumb", "index", "middle", "ring", "pinky")
NAIL_WIDTHS = (.0038, .0030, .0031, .0027, .0023)
SKIN_COLOR = "B2 Skin Tone"
DETAIL_COLOR = "B2 Detail Tone"


def smooth(a, b, value):
    t = min(1., max(0., (value-a)/(b-a)))
    return t*t*(3-2*t)


def falloff(value, width):
    return math.exp(-(value/width)**2)


def material(name, rgb, roughness, *, coat=0., scatter=0.):
    mat = bpy.data.materials.new(name)
    mat.diffuse_color = (*rgb, 1)
    mat.use_nodes = True
    shader = mat.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = mat.diffuse_color
    shader.inputs["Roughness"].default_value = roughness
    shader.inputs["Coat Weight"].default_value = coat
    shader.inputs["Coat Roughness"].default_value = .23
    shader.inputs["Subsurface Weight"].default_value = scatter
    shader.inputs["Subsurface Radius"].default_value = (.85, .38, .20)
    shader.inputs["Subsurface Scale"].default_value = .008
    return mat


def shader_input(mat, name, output):
    shader = mat.node_tree.nodes.get("Principled BSDF")
    mat.node_tree.links.new(output, shader.inputs[name])


def noise(mat, scale, detail, distance, strength):
    nodes = mat.node_tree.nodes
    texture = nodes.new("ShaderNodeTexNoise")
    texture.inputs["Scale"].default_value = scale
    texture.inputs["Detail"].default_value = detail
    coord = nodes.new("ShaderNodeTexCoord")
    mat.node_tree.links.new(coord.outputs["Object"], texture.inputs["Vector"])
    bump = nodes.new("ShaderNodeBump")
    bump.inputs["Distance"].default_value = distance
    bump.inputs["Strength"].default_value = strength
    mat.node_tree.links.new(texture.outputs["Fac"], bump.inputs["Height"])
    shader_input(mat, "Normal", bump.outputs["Normal"])
    return texture


def math_node(mat, operation, a, b=0.):
    node = mat.node_tree.nodes.new("ShaderNodeMath")
    node.operation = operation
    for i, item in enumerate((a, b)):
        if isinstance(item, (float, int)):
            node.inputs[i].default_value = item
        else:
            mat.node_tree.links.new(item, node.inputs[i])
    return node.outputs[0]


def ramp(mat, input_socket, stops):
    node = mat.node_tree.nodes.new("ShaderNodeValToRGB")
    mat.node_tree.links.new(input_socket, node.inputs["Fac"])
    elements = node.color_ramp.elements
    rest = [elements[0], *[elements.new(p) for p, _ in stops[1:-1]], elements[-1]]
    for element, (position, rgb) in zip(rest, stops, strict=True):
        element.position, element.color = position, (*rgb, 1.)
    return node.outputs["Color"]


def iris_material():
    mat = material("Iris | petrol, mineral radial fibres", (.035, .122, .132), .35, coat=.16)
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    coords = nodes.new("ShaderNodeTexCoord")
    separate = nodes.new("ShaderNodeSeparateXYZ")
    links.new(coords.outputs["Generated"], separate.inputs[0])
    x = math_node(mat, "SUBTRACT", separate.outputs["X"], .50)
    z = math_node(mat, "SUBTRACT", separate.outputs["Z"], .49)
    xx = math_node(mat, "MULTIPLY", x, x)
    zz = math_node(mat, "MULTIPLY", z, z)
    angle = math_node(mat, "ARCTAN2", z, x)
    radius = math_node(mat, "SQRT", math_node(mat, "ADD", xx, zz))
    input_vector = nodes.new("ShaderNodeCombineXYZ")
    links.new(math_node(mat, "MULTIPLY", angle, 12.), input_vector.inputs["X"])
    links.new(math_node(mat, "MULTIPLY", radius, 5.), input_vector.inputs["Y"])
    texture = nodes.new("ShaderNodeTexNoise")
    texture.inputs["Scale"].default_value = 4.
    texture.inputs["Detail"].default_value = 3.
    links.new(input_vector.outputs[0], texture.inputs["Vector"])
    fibres = math_node(mat, "MULTIPLY", texture.outputs["Fac"], .13)
    shade = math_node(mat, "ADD", radius, fibres)
    shader_input(mat, "Base Color", ramp(mat, shade, (
        (.05, (.009, .019, .019)), (.23, (.028, .107, .112)),
        (.36, (.060, .175, .19)), (.49, (.019, .071, .087)),
        (.59, (.008, .019, .027)))))
    return mat


def assign(obj, mat):
    obj.data.materials.clear()
    obj.data.materials.append(mat)


def painted_color(mat, attr_name):
    node = mat.node_tree.nodes.new("ShaderNodeVertexColor")
    node.layer_name = attr_name
    shader_input(mat, "Base Color", node.outputs["Color"])


def color_attribute(obj, name, colors):
    attr = obj.data.color_attributes.new(name=name, type="FLOAT_COLOR", domain="POINT")
    attr.data.foreach_set("color", [channel for color in colors for channel in color])


def surface_y(tree, point):
    ray = Vector((point.x, -.27, point.z))
    hit, _, _, _ = tree.ray_cast(ray, Vector((0., 1., 0.)), .36)
    return hit.y if hit else point.y


def skin_color(point, ear=False):
    x, y, z = point
    ax = abs(x)
    if ear:
        shadow = .17*falloff(y-.002, .005)*falloff(z-1.591, .009)
        return (.58-.12*shadow, .263-.095*shadow, .204-.080*shadow, 1.)
    elif z > 1.51:
        cheek = falloff(ax-.037, .021)*falloff(z-1.590, .021)
        bridge = falloff(ax, .014)*falloff(z-1.579, .010)
        warmth = (.46*cheek+.53*bridge)*smooth(-.019, -.065, y)
    elif ax > .335 and .88 < z < 1.078:
        warmth = .46*falloff(z-.976, .012)+.22*smooth(1.025, .910, z)
        warmth += .15*falloff(z-.945, .006)+.12*falloff(z-.926, .006)
    else:
        warmth = .13
    return (.525+.085*warmth, .295-.070*warmth, .224-.047*warmth, 1.)


def color_skin(obj, ear=False):
    color_attribute(obj, SKIN_COLOR, (skin_color(vertex.co, ear) for vertex in obj.data.vertices))


def face_details(scene, skin, liner, materials):
    lids = scene.objects["Eyes_Lids"]
    tree, _, _ = surface(scene.objects["Body_Surface"])
    hair_trees = [surface(obj)[0] for obj in bpy.data.collections["02 Hair"].objects]
    lids.data.materials.clear()
    lids.data.materials.append(skin)
    lids.data.materials.append(liner)
    color_skin(lids)
    lid_faces = len(lids.data.polygons)//4
    for patch in (1, 3):
        for index in range(lid_faces*patch, lid_faces*(patch+1), 5):
            lids.data.polygons[index].material_index = 1
    # Add definition above the eye opening without moving the closing edge.
    for key in lids.data.shape_keys.key_blocks:
        for i, vertex in enumerate(key.data):
            patch, j = divmod(i, 246)
            col, row = divmod(j, 6)
            wing = 1-((col-20)/20)**2
            co = vertex.co
            if key.name == "Blink":
                center = math.copysign(.0345, co.x)
                co.x += .032*(co.x-center)
                co.y -= .00022*wing
            if row:
                embedded = surface_y(tree, co)+.00070
                soft_edge = smooth(1.0 if patch in (0, 2) else 1.9, 5., row)
                if key.name == "Basis":
                    co.y += (embedded-co.y)*soft_edge
                if patch in (1, 3):
                    co.y -= .00049*wing*falloff(row-1.5, 1.3)
    assign(scene.objects["Upper_Lip"], materials["lip_upper"])
    assign(scene.objects["Lower_Lip"], materials["lip_lower"])
    for upper in (False, True):
        obj = scene.objects["Upper_Lip" if upper else "Lower_Lip"]
        colors = []
        tint = (.337, .106, .092, 1.) if upper else (.393, .141, .120, 1.)
        for vertex in obj.data.vertices:
            col, row = divmod(vertex.index, 4)
            p = (col-16)/16
            co = vertex.co
            interior = math.sin(math.pi*row/3)
            if row:
                skin_y = surface_y(tree, co)
                lift = (.00166 if upper else .00199)*(1-p*p)*interior
                co.y += .72*((skin_y+.00036-lift)-co.y)
            co.z += (.00027 if upper else -.00020)*interior*falloff(abs(p)-.34, .24)
            shade = .86*(1-p*p)**.55*(1-.91*(row/3)**2)
            skin_tone = skin_color(co)
            colors.append(tuple(a+(b-a)*shade for a, b in zip(skin_tone, tint, strict=True)))
        color_attribute(obj, DETAIL_COLOR, colors)
        painted_color(obj.data.materials[0], DETAIL_COLOR)
        modifier = obj.modifiers.new("Smooth lip micro-contour", "SUBSURF")
        modifier.levels, modifier.render_levels = 1, 2
    for suffix, side in ((".L", 1), (".R", -1)):
        for part, key in (("Sclera", "white"), ("Iris", "iris"), ("Pupil", "pupil"), ("Brow", "brow"), ("Nostril", "nostril")):
            assign(scene.objects[part+suffix], materials[key])
        brow = scene.objects["Brow"+suffix]
        for i in range(0, len(brow.data.vertices), 2):
            a, b = brow.data.vertices[i:i+2]
            middle = (a.co+b.co)*.5
            a.co = middle.lerp(a.co, .67)
            b.co = middle.lerp(b.co, .67)
        ear = scene.objects["Ear"+suffix]
        for vertex in ear.data.vertices:
            x, y, z = vertex.co
            u, v = (y-.007)/.014, (z-1.587)/.025
            radius = math.hypot(u, v)
            facing = smooth(.071, .081, side*x)*(1-smooth(.77, .985, radius))
            helix = .0042*falloff(radius-.71, .14)*smooth(-.89, -.55, v)
            bowl = .0049*falloff(u+.29, .53)*falloff(v-.04, .55)
            inner_ridge = .0025*falloff(u-.10+.20*v, .17)*falloff(v-.25, .53)
            tragus = .0028*falloff(u+.56, .17)*falloff(v+.06, .21)
            contour = .0824+helix+inner_ridge+tragus-bowl
            before = side*x
            after = before+facing*(contour-before)
            if after < before:
                ray = Vector((side*.14, y, z))
                toward_head = Vector((-side, 0., 0.))
                hits = [tree.ray_cast(ray, toward_head, .11)[0] for tree in hair_trees]
                cover = max((side*hit.x for hit in hits if hit is not None), default=0.)
                # Preserve skin that was exposed in B1 when sculpting toward the hair.
                if before > cover:
                    after = max(after, min(before, cover+.00055))
            vertex.co.x = side*after
        assign(ear, skin)
        ear.data.update()
        color_skin(ear)


def bind(obj, rig, rows):
    groups = {}
    for i, weights in enumerate(rows):
        for name, weight in weights.items():
            if name not in groups:
                groups[name] = obj.vertex_groups.new(name=name)
            groups[name].add([i], weight, "REPLACE")
    obj.parent = rig
    mod = obj.modifiers.new("B1 linear skin", "ARMATURE")
    mod.object = rig


def surface(obj, triangles=False):
    mesh = obj.data
    positions = [v.co.copy() for v in mesh.vertices]
    if triangles:
        mesh.calc_loop_triangles()
        faces = [tuple(t.vertices) for t in mesh.loop_triangles]
    else:
        faces = [tuple(f.vertices) for f in mesh.polygons]
    return BVHTree.FromPolygons(positions, faces, all_triangles=triangles), positions, faces


def mesh_object(name, group, points, faces, mat):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(points, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    group.objects.link(obj)
    assign(obj, mat)
    for face in obj.data.polygons:
        face.use_smooth = True
    return obj


def rows_faces(rows, columns):
    for i in range(rows-1):
        for j in range(columns-1):
            a = i*columns+j
            yield a, a+1, a+columns+1, a+columns


def grow_tube(path, radius, points, faces):
    offset = len(points)
    for i, point in enumerate(path):
        tangent = (path[min(i+1, len(path)-1)]-path[max(i-1, 0)]).normalized()
        normal = tangent.cross(Vector((0., 1., 0.))).normalized()
        across = tangent.cross(normal)
        taper = max(.07, max(0., math.sin(math.pi*i/(len(path)-1)))**.65)
        points.extend(point+radius*taper*(normal*math.cos(j*math.tau/5)
                     + across*math.sin(j*math.tau/5)) for j in range(5))
        if i:
            for j in range(5):
                a, b = offset+(i-1)*5+j, offset+(i-1)*5+(j+1)%5
                faces.append((a, b, b+5, a+5))


def lashes(lids, collection, rig, mat):
    # Each tapered lash follows the same upper lid rim vertex in both key shapes.
    shapes = []
    for lid_key in lids.data.shape_keys.key_blocks:
        points, faces = [], []
        for patch, side in ((1, -1), (3, 1)):
            for col in range(8, 37, 2):
                t = (col-8)/28
                root = lid_key.data[patch*246+col*6].co
                path = [root+Vector((side*(.0004+.0019*t)*f, -.00062*f,
                                      (.00072+.00145*t)*f+.00049*f*f))
                        for f in (0., .22, .45, .68, 1.)]
                grow_tube(path, .00013+.000046*t, points, faces)
        shapes.append((points, faces))
    (points, faces), (closed, _) = shapes
    obj = mesh_object("Upper lash strands", collection, points, faces, mat)
    obj.shape_key_add(name="Basis")
    blink = obj.shape_key_add(name="Blink")
    for vertex, co in zip(blink.data, closed, strict=True):
        vertex.co = co
    curve = blink.driver_add("value")
    variable = curve.driver.variables.new()
    variable.name, variable.type = "closure", "SINGLE_PROP"
    variable.targets[0].id_type = "KEY"
    variable.targets[0].id = lids.data.shape_keys
    variable.targets[0].data_path = 'key_blocks["Blink"].value'
    curve.driver.expression = "closure"
    bind(obj, rig, [{"head": 1.}]*len(points))


def front_hair(scene, collection, rig, dark, mid, highlight):
    for obj in bpy.data.collections["02 Hair"].objects:
        assign(obj, dark if obj.name in ("Scalp", "Gathered_Nape") else mid)
    tie = scene.objects["Low_Tie"]
    assign(tie, material("Tie | satin slate", (.050, .123, .135), .44))
    for name, side, base in (("Sweep.Main", 1, .007), ("Sweep.Tuck", -1, -.038)):
        tree, _, _ = surface(scene.objects[name])
        points, faces = [], []
        for index in range(27):
            path, segments = [], []
            shift = (index-13)/13
            for i in range(61):
                t = i/60
                x = base+side*(.063*t**.92+shift*(.013+.009*t)+.0013*math.sin(t*3.1+index*.51)*math.sin(math.pi*t))
                z = 1.728-.105*t**1.65+.009*shift
                hit, _, _, _ = tree.ray_cast(Vector((x, -.32, z)), Vector((0., 1., 0.)), .4)
                if hit is None:
                    if len(path) >= 7:
                        segments.append(path)
                    path = []
                else:
                    path.append(hit+Vector((0., -.000071, 0.)))
            if len(path) >= 7:
                segments.append(path)
            for path in segments:
                grow_tube(path, (.000085 if index % 4 == 1 else .000060), points, faces)
        obj = mesh_object("Silhouette fibres "+name, collection, points, faces, highlight)
        bind(obj, rig, [{"head": 1.}]*len(points))


def sculpt_hands(body, rig):
    anchors = {}
    for suffix in (".L", ".R"):
        chains = [[rig.data.bones[f"{digit}.{i:02}{suffix}"].head_local.copy()
                  for i in (1, 2, 3)] for digit in DIGITS]
        anchors[suffix] = rig.data.bones["hand"+suffix].head_local.copy(), chains
    for v in body.data.vertices:
        x, y, z = v.co
        if abs(x) < .338 or z < .900 or z > 1.084:
            continue
        wrist, chains = anchors[".L" if x > 0 else ".R"]
        dorsal = smooth(.27, .83, v.normal.y)
        relief = 0.
        for j, (mcp, pip, dip) in enumerate(chains):
            relief += .00125*falloff(x-mcp.x, .0052)*falloff(z-mcp.z, .0062)
            relief += .00072*falloff(x-pip.x, .0046)*falloff(z-pip.z-.0010, .0031)
            relief -= .00024*falloff(x-pip.x, .0046)*falloff(z-pip.z+.0022, .00125)
            relief += .00037*falloff(x-dip.x, .0035)*falloff(z-dip.z, .0027)
            if j and mcp.z < z < wrist.z:
                t = (z-mcp.z)/(wrist.z-mcp.z)
                line = mcp.x+(wrist.x-mcp.x)*(.64*t)
                relief += .00037*falloff(x-line, .0027)*math.sin(math.pi*t)
        v.co.y = y+dorsal*relief
    body.data.update()


def make_nails(body, rig, collection, mat):
    tree, vertices, triangles = surface(body, triangles=True)
    painted_color(mat, DETAIL_COLOR)
    for suffix in (".L", ".R"):
        for digit, width in zip(DIGITS, NAIL_WIDTHS, strict=True):
            bone = rig.data.bones[digit+".03"+suffix]
            length = (bone.tail_local-bone.head_local).length
            center = bone.head_local.lerp(bone.tail_local, .56)
            along = (bone.tail_local-bone.head_local).copy()
            along.y = 0.
            along.normalize()
            cross = Vector((-along.z, 0., along.x))
            points, rows, colors = [], [], []
            for i in range(11):
                t = (i-5)/5
                span = width*math.sqrt(max(.10, 1-.90*abs(t)**3.4))
                for j in range(9):
                    q = (j-4)/4
                    target = center+along*(t*length*.35)+cross*(q*span)
                    start = Vector((target.x, .018, target.z))
                    point, normal, face, _ = tree.ray_cast(start, Vector((0., -1., 0.)), .10)
                    if point is None:
                        raise RuntimeError(f"No dorsal projection for {bone.name}")
                    edge = max(abs(t), abs(q))
                    free_edge = .58*smooth(.60, .98, t)
                    base = (.62, .291, .261, 1.)
                    tip = (.78, .59, .53, 1.)
                    colors.append(tuple(a+(b-a)*free_edge for a, b in zip(base, tip, strict=True)))
                    clear = .00016+.00065*(1-edge**2)
                    points.append(point+normal*clear)
                    ids = triangles[face]
                    a, b, c = [vertices[k] for k in ids]
                    coords = barycentric_transform(point, a, b, c, Vector((1, 0, 0)),
                                                   Vector((0, 1, 0)), Vector((0, 0, 1)))
                    weights = {}
                    for index, fraction in zip(ids, coords, strict=True):
                        for group in body.data.vertices[index].groups:
                            name = body.vertex_groups[group.group].name
                            weights[name] = weights.get(name, 0.)+max(0., fraction)*group.weight
                    strongest = sorted(weights, key=weights.get, reverse=True)[:4]
                    total = sum(weights[key] for key in strongest)
                    rows.append({key: weights[key]/total for key in strongest if weights[key] > 0.})
            indices = list(rows_faces(11, 9))
            obj = mesh_object("Nail."+digit+suffix, collection, points, indices, mat)
            color_attribute(obj, DETAIL_COLOR, colors)
            bind(obj, rig, rows)


def light(collection, name, target, offset, strength, size):
    data = bpy.data.lights.new(name, "AREA")
    data.energy, data.shape, data.size = strength, "DISK", size
    obj = bpy.data.objects.new(name, data)
    collection.objects.link(obj)
    delta = Vector(offset)
    obj.location = Vector(target)+delta
    obj.rotation_euler = (-delta).to_track_quat("-Z", "Y").to_euler()


def place_camera(cam, target, direction, scale):
    delta = Vector(direction).normalized()
    cam.location = Vector(target)+delta*1.15
    cam.rotation_euler = (-delta).to_track_quat("-Z", "Y").to_euler()
    cam.data.ortho_scale = scale


def setup_studio(scene):
    collection = bpy.data.collections.new("B2 Neutral Studio")
    scene.collection.children.link(collection)
    cam = bpy.data.objects.new("B2 Review Camera", bpy.data.cameras.new("B2 Review Camera"))
    collection.objects.link(cam)
    scene.camera = cam
    cam.data.type = "ORTHO"
    place_camera(cam, (0., -.020, 1.622), (.28, -1., .035), .280)
    scene.render.resolution_x, scene.render.resolution_y = 900, 920
    target = (0., -.015, 1.38)
    light(collection, "Neutral key", target, (-.70, -1.07, .89), 42, 1.05)
    light(collection, "Neutral fill", target, (.66, -.82, .28), 15, .92)
    light(collection, "Neutral rim", target, (.18, .72, .60), 15, .77)
    light(collection, "Neutral dorsal fill", (0., .005, 1.08), (-.63, .67, .28), 19, .67)
    world = bpy.data.worlds.new("B2 Neutral World")
    world.use_nodes = True
    background = world.node_tree.nodes.get("Background")
    background.inputs["Color"].default_value = (.105, .105, .105, 1.)
    background.inputs["Strength"].default_value = .32
    scene.world = world
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 24
    scene.cycles.use_denoising = True
    scene.cycles.max_bounces = 6
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.film_transparent = True
    scene.view_settings.view_transform = "AgX"
    scene.render.resolution_percentage = 100


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:])
    source, out = args.source.resolve(), args.output_dir.resolve()
    if hashlib.sha256(source.read_bytes()).hexdigest() != B1_SHA:
        raise ValueError("Input does not match the approved B1 delivery")
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise FileExistsError(f"Use an empty output directory: {out}")
    bpy.ops.wm.open_mainfile(filepath=str(source))
    scene = bpy.context.scene
    scene.frame_set(1)
    rig, body = scene.objects["Body_Rig"], scene.objects["Body_Surface"]
    group = bpy.data.collections.new("B2 Editable Detail")
    scene.collection.children.link(group)
    skin = material("Skin | neutral peach, fine pore relief", (.62, .38, .30), .52, scatter=.092)
    painted_color(skin, SKIN_COLOR)
    noise(skin, 2150, 2, .00013, .15)
    materials = {
        "white": material("Sclera | warm alabaster", (.53, .482, .441), .36, coat=.15, scatter=.025),
        "iris": iris_material(),
        "pupil": material("Pupil | near black", (.0018, .0037, .0045), .43, coat=.035),
        "brow": material("Brow | soft coal", (.037, .025, .024), .72),
        "nostril": material("Nostril | warm occlusion", (.218, .089, .073), .64),
        "lip_upper": material("Upper lip | muted rose", (.386, .172, .146), .48, coat=.06, scatter=.065),
        "lip_lower": material("Lower lip | muted rose", (.443, .227, .192), .47, coat=.08, scatter=.065),
    }
    liner = material("Lid margin | muted plum", (.105, .047, .044), .65)
    materials["pupil"].node_tree.nodes.get("Principled BSDF").inputs["Specular IOR Level"].default_value = .11
    face_details(scene, skin, liner, materials)
    lashes(scene.objects["Eyes_Lids"], group, rig, material("Upper lashes | charcoal brown", (.022, .014, .018), .62))
    sculpt_hands(body, rig)
    assign(body, skin)
    color_skin(body)
    nail = material("Nails | translucent blush", (.55, .324, .283), .33, coat=.25, scatter=.06)
    make_nails(body, rig, group, nail)
    dark = material("Hair | charcoal blue, roots", (.014, .028, .039), .51, coat=.035)
    mid = material("Hair | oxidized slate blue", (.028, .060, .078), .48, coat=.045)
    accent = material("Hair | subtle edge fibres", (.034, .068, .082), .51, coat=.055)
    front_hair(scene, group, rig, dark, mid, accent)
    fabric = material("Study garment | woven grey blue", (.109, .166, .181), .75)
    noise(fabric, 1050, 2, .00018, .28)
    for name in ("Fit_A_Sleeveless", "Fit_B_Long_Sleeve"):
        assign(scene.objects[name], fabric)
    setup_studio(scene)
    scene["M13B2 Input SHA256"] = B1_SHA
    scene["M13B2 Stage"] = "Face and hand direction study"
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(out/SOURCE_NAME))


if __name__ == "__main__":
    main()

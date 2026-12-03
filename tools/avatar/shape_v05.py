"""Shape M13A3's private v05 clay model from the editable v04 source."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_blockout import fuse, merge, mesh, patch, ring_mesh, smooth_samples, sweep, vertical
from measure_sections import read_targets
from shape_v05_hair import revise_hair


SECTION_HEIGHTS = {
    "bust": 1.287,
    "underbust": 1.208,
    "waist": 1.110,
    "hip": .967,
}
# z, lateral radius, y center, front radius, back radius. The four fitting
# sections retain artist-chosen width/depth ratios while matching actual perimeter.
TORSO = (
    (.856, .049, .017, .043, .047),
    (.875, .091, .014, .059, .069),
    (.912, .131, .014, .073, .098),
    (.943, .143, .012, .081, .106),
    (.967, .146, .012, .084, .109),
    (.989, .139, .013, .077, .104),
    (1.023, .117, .012, .068, .086),
    (1.061, .100, .010, .064, .073),
    (1.087, .094, .008, .061, .072),
    (1.110, .089, .006, .061, .069),
    (1.138, .093, .008, .065, .073),
    (1.172, .094, .010, .064, .073),
    (1.208, .097, .011, .069, .074),
    (1.226, .101, .011, .078, .074),
    (1.246, .107, .011, .090, .073),
    (1.270, .112, .010, .100, .073),
    (1.287, .115, .010, .103, .073),
    (1.305, .114, .010, .097, .072),
    (1.326, .114, .012, .081, .070),
    (1.353, .119, .013, .071, .067),
    (1.378, .135, .011, .063, .065),
    (1.402, .139, .009, .055, .059),
    (1.425, .106, .007, .050, .051),
    (1.449, .067, .005, .043, .046),
    (1.479, .042, .003, .035, .039),
    (1.512, .033, .002, .033, .034),
    (1.539, .031, .000, .030, .031),
)
SIDES = 96
PANEL_DRAPE = (
    (.633, .167, .014, .091, .127),
    (.716, .167, .014, .094, .123),
    (.807, .168, .013, .093, .120),
    (.889, .169, .013, .095, .120),
    (.947, .169, .013, .096, .132),
    (.985, .165, .013, .092, .129),
    (1.040, .127, .011, .080, .101),
    (1.087, .112, .008, .076, .090),
    (1.112, .110, .007, .076, .089),
)


def smoothstep(u):
    u = max(0., min(1., u))
    return u*u*(3-2*u)


def torso_point(row, angle):
    z, width, center, front, back = row
    sine, cosine = math.sin(angle), math.cos(angle)
    radius = front if cosine >= 0 else back
    if cosine >= 0:
        chest = math.exp(-((z-SECTION_HEIGHTS["bust"])/.049)**2)
        contour = .125*math.exp(-((abs(sine)-.44)/.31)**2) - .045*math.exp(-(sine/.2)**2)
        radius *= 1 + contour*chest
    return width*sine, center-radius*cosine, z


def fitted_profile(targets):
    anchors = {height: targets[name] for name, height in SECTION_HEIGHTS.items()}
    rows = []
    for row in TORSO:
        z, width, center, front, back = row
        if z in anchors:
            ring = [torso_point(row, math.tau*j/SIDES) for j in range(SIDES)]
            perimeter = sum(math.dist(p, q) for p, q in zip(ring, ring[1:]+ring[:1]))
            ratio = anchors[z]/perimeter
            row = z, width*ratio, center, front*ratio, back*ratio
        rows.append(row)
    return list(smooth_samples(rows, 5))


def body_at(rows, z, angle):
    for earlier, later in zip(rows, rows[1:]):
        if earlier[0] <= z <= later[0]:
            t = (z-earlier[0])/(later[0]-earlier[0])
            row = tuple(a + (b-a)*t for a, b in zip(earlier, later))
            return torso_point(row, angle)
    return torso_point(rows[0] if z < rows[0][0] else rows[-1], angle)


def rewrite(name, data):
    obj = bpy.context.scene.objects[name]
    previous = obj.data
    mesh = bpy.data.meshes.new(name+" v05")
    mesh.from_pydata(data[0], [], data[1])
    mesh.update()
    for material in previous.materials:
        mesh.materials.append(material)
    for face in mesh.polygons:
        face.use_smooth = True
    obj.data = mesh
    if previous.users == 0:
        bpy.data.meshes.remove(previous)
    return obj


def shell(rows, angle, z, clearance):
    x, y, _ = body_at(rows, z, angle)
    return x+math.sin(angle)*clearance, y-math.cos(angle)*clearance, z


def cross_section(rows, z, clearance):
    return [shell(rows, math.tau*j/SIDES, z, clearance) for j in range(SIDES)]


def neckline(angle):
    front = max(0., math.cos(angle))
    back = max(0., -math.cos(angle))
    return 1.419 - .047*front**3 - .018*back**3


def shoulder_ease(angle, height_fraction):
    return .017 * math.sin(angle)**8 * height_fraction**4


def jacket_shell(rows):
    grid = []
    for i in range(41):
        t = i/40
        ring = []
        for j in range(SIDES):
            angle = math.tau*j/SIDES
            bottom = 1.052 - .020*max(0., -math.cos(angle))
            z = bottom + (neckline(angle)-bottom)*t
            ring.append(shell(rows, angle, z, .010 + shoulder_ease(angle, t)))
        grid.append(ring)
    obj = rewrite("Storm_Jacket", ring_mesh(grid, cap=False))
    obj.modifiers.new("Shell thickness", "SOLIDIFY").thickness = .0028
    binding = [[shell(rows, angle, neckline(angle)-drop, .0118 + shoulder_ease(angle, 1-drop/.35))
                for angle in [math.tau*j/SIDES for j in range(SIDES)]]
               for drop in (.010, .0065, .000, -.001)]
    collar = rewrite("Storm_Collar", ring_mesh(binding, cap=False))
    collar.modifiers.new("Binding thickness", "SOLIDIFY").thickness = .0015
    path = (
        (-.38, 1.380, .0035), (-.33, 1.351, .0044), (-.01, 1.309, .0050),
        (.34, 1.273, .0051), (.54, 1.211, .0050), (.50, 1.158, .0038),
        (.40, 1.112, .0029), (.38, 1.098, .0014),
    )
    seam = [(*shell(rows, angle, z, .0120), width, .0016) for angle, z, width in path]
    rewrite("Wrap_Seam", sweep(seam, sections=12))
    belt_rows = ((1.100, .0156), (1.103, .0174), (1.117, .0178), (1.120, .0156))
    rewrite("Utility_Belt", ring_mesh([cross_section(rows, z, ease) for z, ease in belt_rows]))
    x, y, _ = shell(rows, .40, 1.110, .0168)
    rewrite("Belt_Clasp", vertical([
        (1.103, x, y-.001, .016, .003),
        (1.105, x, y-.002, .017, .004),
        (1.115, x, y-.001, .0165, .004),
        (1.117, x, y, .013, .003),
    ], 24))


def coat_panels():
    drape = list(smooth_samples(PANEL_DRAPE, 5))
    for side, suffix in ((1, "L"), (-1, "R")):
        columns = []
        for i in range(45):
            u = i/44
            angle = side*(1.095 + 1.925*u)
            hem = (.643 if side == 1 else .665) + .273*(1-u)**1.62
            top = 1.107 - .007*math.sin(math.pi*u)
            column = []
            for j in range(37):
                s = j/36
                z = top + (hem-top)*s
                clearance = .0015*math.sin(math.pi*s)
                column.append(shell(drape, angle, z, clearance))
            columns.append(column)
        # Mirror orientation so solidification is inward on both panels.
        if side < 0:
            columns.reverse()
        obj = rewrite("Storm_Coat_Tail."+suffix, patch(columns))
        obj.modifiers[0].thickness = .0022


def pants_over_pelvis(rows):
    obj = bpy.context.scene.objects["Trousers"]
    original = ([tuple(vertex.co) for vertex in obj.data.vertices],
                [tuple(face.vertices) for face in obj.data.polygons])
    upper = ring_mesh([cross_section(rows, z, .0115)
                       for z in [row[0] for row in rows if row[0] < 1.059] + [1.059]])
    shaped = rewrite("Trousers", merge((original, upper)))
    fuse(shaped, .0045, smoothing=5)


def shape_existing_limbs():
    scene = bpy.context.scene
    outfit = bpy.data.collections["03 Outfit"]
    for suffix in ("L", "R"):
        side = 1 if suffix == "L" else -1
        for part in ("Sleeve.", "Arm."):
            data = scene.objects[part+suffix].data
            for vertex in data.vertices:
                x, y, z = vertex.co
                ease = smoothstep((z-1.278)/.126)
                center = side*(.31 - .95*max(0., z-1.260))
                vertex.co = (x-.175*ease*(x-center), y-.135*ease*(y-.011), z-.006*ease)
            data.update()
        leg = scene.objects["Leg_and_Foot_Base."+suffix].data
        for vertex in leg.vertices:
            x, y, z = vertex.co
            t = smoothstep((z-.877)/.118)
            vertex.co = (x, y, z-.039*t)
        leg.update()
        # A narrow sewn shoulder panel bridges the clay sleeve-to-bodice joint.
        shoulder = [
            (side*.100, .010, 1.398, .005, .034),
            (side*.126, .010, 1.407, .016, .048),
            (side*.154, .010, 1.403, .017, .049),
            (side*.180, .010, 1.394, .014, .046),
            (side*.209, .010, 1.374, .010, .040),
            (side*.226, .013, 1.356, .004, .027),
        ]
        mesh("Shoulder_Binding."+suffix, outfit, scene.objects["Sleeve."+suffix].data.materials[0],
             sweep(shoulder, sections=24))


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--targets", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--report-dir", required=True, type=Path)
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:] if "--" in sys.argv else [])
    source = args.source.resolve(strict=True)
    output = args.output_dir.resolve()
    report = args.report_dir.resolve(strict=True)/"shape.json"
    if output.exists():
        raise FileExistsError(output)
    if report.exists():
        raise FileExistsError(report)
    digest = file_hash(source)
    if bpy.ops.wm.open_mainfile(filepath=str(source)) != {"FINISHED"}:
        raise RuntimeError("Cannot open input clay model")
    scene = bpy.context.scene
    if scene.unit_settings.system != "METRIC" or scene.unit_settings.scale_length != 1:
        raise ValueError("Source must use meters")
    rows = fitted_profile(read_targets(args.targets))
    rewrite("Torso_Base", ring_mesh([[torso_point(row, math.tau*j/SIDES)
                                    for j in range(SIDES)] for row in rows]))
    shape_existing_limbs()
    pants_over_pelvis(rows)
    jacket_shell(rows)
    coat_panels()
    revise_hair()
    for name, value in SECTION_HEIGHTS.items():
        scene[f"m13a3_section_{name}_z_m"] = value
    scene["Blockout version"] = "M13A3 gray-v05"
    scene["Calibration source SHA-256"] = digest
    scene.frame_set(1)
    scene.objects["Eyes_Lids"].data.shape_keys.key_blocks["Blink"].value = 0
    bpy.context.view_layer.update()

    output.mkdir(parents=True, exist_ok=False)
    destination = output/"shore-avatar.blend"
    if bpy.ops.wm.save_as_mainfile(filepath=str(destination)) != {"FINISHED"}:
        raise RuntimeError("Cannot save v05 clay model")
    if digest != file_hash(source):
        raise RuntimeError("v04 input was changed")
    with report.open("x", encoding="utf-8") as stream:
        json.dump({
            "blender": bpy.app.version_string,
            "blender_build_hash": bpy.app.build_hash.decode(),
            "input_sha256": digest,
            "v05_sha256": file_hash(destination),
            "section_z_m": SECTION_HEIGHTS,
            "rest": {"frame": 1, "unit": "m", "up": "+Z", "forward": "-Y", "pose": "A-pose"},
        }, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()

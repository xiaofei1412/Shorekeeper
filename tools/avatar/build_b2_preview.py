"""Build and render the static M13B2 coastal outfit direction from the face/hand study."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

import bpy
from mathutils import Vector

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_b2_study import (
    assign, color_attribute, grow_tube, light, material, mesh_object, noise,
    painted_color, place_camera, rows_faces, smooth, surface,
)
from verify_b1 import evaluated, skin_contact
from verify_b2_study import bone_data, render_state


STUDY_SHA = "f322d2de3dc4cb3a7397968916fee9bb48caba0239cc1a76fc333d415e460747"
TONE = "Preview Cloth Color"
VIEW_SCALE = 1.885
VIEWS = {
    "front": (0., -1., 0.),
    "side": (1., 0., 0.),
    "back": (0., 1., 0.),
    "quarter": (.78, -1., 0.),
}


def mix(a, b, t):
    return tuple(x+(y-x)*t for x, y in zip(a, b, strict=True))


def cloth(name, rgb, roughness=.76):
    result = material(name, rgb, roughness)
    noise(result, 1050, 2, .00017, .21)
    return result


def suit_tone(point):
    x, y, z = point
    side = abs(x)
    ink = (.046, .078, .100)
    slate = (.102, .162, .190)
    fog = (.48, .565, .58)
    chest = smooth(1.002, 1.11, z)
    front = smooth(-.005, -.054, y)
    sleeve = smooth(.115, .181, side)
    color = mix(ink, slate, chest)
    torso = 1-smooth(.098+.026*smooth(1.12, 1.38, z),
                     .124+.026*smooth(1.12, 1.38, z), side)
    collar = 1-smooth(1.413, 1.457, z)
    panel = torso*collar*chest
    line = -.058+.61*(1.395-z)
    facing = smooth(-.020, .036, x-line)
    pale = mix((.31, .395, .42), fog, .48+.36*facing*front)
    color = mix(color, pale, panel)
    yoke = (1-front)*smooth(1.325, 1.375, z)*torso
    color = mix(color, (.159, .225, .247), yoke*.67)
    cuff = sleeve*smooth(1.114, 1.085, z)*smooth(1.025, 1.054, z)
    return (*mix(color, (.064, .128, .149), cuff*.85), 1.)


def radial(tree, theta, z):
    direction = Vector((math.sin(theta), -math.cos(theta), 0.))
    center = Vector((0., .013, z))
    point, _, _, _ = tree.ray_cast(center+direction*.215, -direction, .212)
    return center, direction, (point-center).dot(direction) if point is not None else None


def skirt_panel(collection, tree, side, face, lip):
    points, colors = [], []
    rows, cols = 37, 67
    for i in range(rows):
        t = i/(rows-1)
        for j in range(cols):
            u = j/(cols-1)
            opening = -.18 if side == 1 else .43
            theta = side*(opening+(2.99-opening)*u+.093*t*(1-u))
            # Wrap across the front and vent at the back. Keep the hem above the knee.
            hem = .929-.114*math.sin(math.pi*.85*u)-.034*u+(.020 if side == -1 else 0.)*(1-u)
            z = 1.123+(hem-1.123)*t
            center, direction, fitted = radial(tree, theta, z)
            _, _, hip = radial(tree, theta, 1.004)
            _, _, waist = radial(tree, theta, 1.123)
            if hip is None or waist is None:
                raise ValueError("Missing fitting profile for wind panel")
            wall = waist+(hip-waist)*smooth(1.135, 1.004, z)
            folds = .0032*t*(.5+.5*math.cos(u*math.tau*4.1+.8*t))
            radius = max(fitted or 0., wall)+.0048+.0138*t+folds
            points.append(center+direction*radius)
            body = mix((.43, .531, .557), (.22, .351, .402), smooth(.35, 1., t)*.58)
            edge = max(smooth(.947, .995, t), smooth(.040, 0., u), smooth(.961, .999, u))
            colors.append((*mix(body, (.10, .198, .23), edge*.83), 1.))
    faces = list(rows_faces(rows, cols))
    if side == 1:
        faces = [f[::-1] for f in faces]
    obj = mesh_object("Wind panel " + ("L" if side == 1 else "R"), collection, points, faces, face)
    color_attribute(obj, TONE, colors)
    thickness = obj.modifiers.new("Light shell thickness", "SOLIDIFY")
    thickness.thickness = .00115
    thickness.offset = .1
    obj.data.materials.append(lip)
    thickness.material_offset_rim = 1
    return obj


def waist_band(collection, tree, shade):
    rows, cols = 7, 180
    points = []
    for i in range(rows):
        t = i/(rows-1)
        for j in range(cols):
            theta = math.tau*j/cols
            z = 1.099+.031*t+.004*math.cos(theta)
            center, direction, radius = radial(tree, theta, z)
            if radius is None:
                raise ValueError("Missing fitting profile for waistband")
            points.append(center+direction*(radius+.011+.0010*math.sin(math.pi*t)))
    faces = [(i*cols+j, i*cols+(j+1)%cols, (i+1)*cols+(j+1)%cols, (i+1)*cols+j)
             for i in range(rows-1) for j in range(cols)]
    band = mesh_object("Flat storm waist binding", collection, points, faces, shade)
    shell = band.modifiers.new("Bound edge", "SOLIDIFY")
    shell.thickness = .0014
    return band


def projected_lines(collection, tree, finish):
    points, faces = [], []
    for path, front in (
        ([(-.056+.138*t/64, 1.386-.233*t/64) for t in range(65)], True),
        ([(-.067+.134*t/64, 1.380-.226*t/64) for t in range(65)], True),
        ([(.111*(2*t/56-1), 1.335+.011*math.sin(math.pi*t/56)) for t in range(57)], False),
    ):
        locations = []
        sign = -1 if front else 1
        for x, z in path:
            point, normal, _, _ = tree.ray_cast(Vector((x, sign*.19, z)), Vector((0., -sign, 0.)), .175)
            if point is None:
                raise ValueError("A proposed bound seam missed the suit")
            locations.append(point+normal*.00135)
        grow_tube(locations, .00105, points, faces)
    return mesh_object("Bound facing seams", collection, points, faces, finish)


def make_outfit(scene):
    suit = scene.objects["Fit_B_Long_Sleeve"]
    suit.hide_set(False)
    suit.hide_render = False
    sample = scene.objects["Fit_A_Sleeveless"]
    sample.hide_set(True)
    sample.hide_render = True

    shade = cloth("Coastal weave | slate and pale mineral", (.31, .39, .42))
    painted_color(shade, TONE)
    assign(suit, shade)
    color_attribute(suit, TONE, (suit_tone(v.co) for v in suit.data.vertices))
    collection = bpy.data.collections.new("Coastal outfit direction | static panels")
    scene.collection.children.link(collection)
    tree, _, _ = surface(suit)
    panel_tone = cloth("Wind panels | mineral blue ripstop", (.36, .46, .49), .80)
    painted_color(panel_tone, TONE)
    band = cloth("Waist and hem facing | graphite teal", (.037, .108, .13), .65)
    panels = [skirt_panel(collection, tree, side, panel_tone, band) for side in (1, -1)]
    belt = waist_band(collection, tree, band)
    lines = projected_lines(collection, tree, material("Seam binding | washed teal", (.081, .181, .199), .67))
    uppers = material("Footwear | tidal slate", (.047, .075, .085), .63)
    soles = material("Footwear | charcoal rubber", (.022, .030, .035), .78)
    for side in (".L", ".R"):
        assign(scene.objects["Boot"+side], uppers)
        assign(scene.objects["Sole"+side], soles)
    return suit, panels, belt, lines


def fit_report(scene, suit, panels, belt):
    body = evaluated(scene.objects["Body_Surface"])
    fitted = evaluated(suit)
    checks = {"base_to_body": skin_contact(body, fitted)}
    for obj in [*panels, belt]:
        patch = evaluated(obj)
        checks[obj.name] = {
            "body": skin_contact(body, patch),
            "under_layer": skin_contact(fitted, patch),
        }
    for name, result in checks.items():
        if any(item["overlap_pairs"] for item in (result.values() if name != "base_to_body" else (result,))):
            raise ValueError(f"Intersecting garment in the preview rest position: {name} {result}")
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:])
    out, report_dir = args.output_dir.resolve(), args.report_dir.resolve()
    source = args.study.resolve()
    if hashlib.sha256(source.read_bytes()).hexdigest() != STUDY_SHA:
        raise ValueError("The input differs from the delivered B2 study")
    for folder in (out, report_dir):
        folder.mkdir(parents=True, exist_ok=True)
        if any(folder.iterdir()):
            raise FileExistsError(f"Use an empty directory: {folder}")

    bpy.ops.wm.open_mainfile(filepath=str(source))
    scene = bpy.context.scene
    scene.frame_set(1)
    rig = scene.objects["Body_Rig"]
    rest = bone_data(rig)
    if len(rest) != 50 or scene.unit_settings.scale_length != 1.:
        raise ValueError("Expected the original B1 skeleton and meter scale")
    suit, panels, band, _ = make_outfit(scene)
    checks = fit_report(scene, suit, panels, band)
    if bone_data(rig) != rest:
        raise ValueError("The preview changed a bone or parent")
    if min(v.co.z for side in (".L", ".R") for v in scene.objects["Sole"+side].data.vertices) != 0.:
        raise ValueError("The boot support plane moved")

    studio = bpy.data.collections["B2 Neutral Studio"]
    lighting = (
        ("Full body soft key", (-.94, -1.45, 1.18), 93, 1.25),
        ("Full body fill", (1.29, -.34, .45), 44, 1.25),
        ("Full body rear fill", (-.47, 1.07, .58), 51, 1.20),
    )
    for obj in studio.objects:
        if obj.type == "LIGHT":
            obj.hide_render = True
    for name, delta, energy, size in lighting:
        light(studio, name, (0., 0., .94), delta, energy, size)
    cam = scene.camera
    scene.render.resolution_x, scene.render.resolution_y = 680, 1040
    scene.cycles.samples = 26
    scene.render.film_transparent = True
    scene["M13B2 Stage"] = "Original costume direction, rest-pose preview"
    place_camera(cam, (0., .0, .875), VIEWS["quarter"], VIEW_SCALE)
    project = out/"coastal-preview.blend"
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(project))

    # Reopen the exact deliverable before capturing the contact sheet inputs.
    bpy.ops.wm.open_mainfile(filepath=str(project), load_ui=False)
    scene = bpy.context.scene
    if bone_data(scene.objects["Body_Rig"]) != rest or scene.frame_current != 1:
        raise ValueError("Reopened preview changed the rig or pose")
    views = {}
    for name, direction in VIEWS.items():
        place_camera(scene.camera, (0., .0, .875), direction, VIEW_SCALE)
        state = render_state(scene)
        path = out/(name+".png")
        scene.render.filepath = str(path)
        bpy.ops.render.render(write_still=True)
        if path.stat().st_size < 4096:
            raise ValueError(f"No rendered character in {name}")
        views[name] = {**state, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    paired = [{k: v for k, v in row.items() if k not in ("camera", "sha256")} for row in views.values()]
    if any(row != paired[0] for row in paired):
        raise ValueError("Images differ in pose, framing scale, lighting or color management")
    report = {
        "blender": bpy.app.version_string,
        "source_sha256": STUDY_SHA,
        "preview_sha256": hashlib.sha256(project.read_bytes()).hexdigest(),
        "reopened_bones": len(rest), "ground_z_m": 0., "views": views, "static_clearance": checks,
    }
    (report_dir/"preview-validation.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")


if __name__ == "__main__":
    main()

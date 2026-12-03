"""Measure the M13A3 horizontal torso sections directly on Blender meshes."""

import argparse
import hashlib
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path


SECTION_LABELS = {"bust": "上胸围", "underbust": "下胸围", "waist": "腰围", "hip": "臀围"}
TOLERANCE_M = .01
EPSILON_M = 1e-7
TORSO = "Torso_Base"
BASELINE_LEGS = ("Leg_and_Foot_Base.L", "Leg_and_Foot_Base.R")


class InvalidSection(ValueError):
    """The mesh does not yield an unambiguous perimeter at the selected height."""


def read_targets(path: Path) -> dict[str, float]:
    """Read positive integer centimeter targets from the private Markdown table."""
    labels = {label: name for name, label in SECTION_LABELS.items()}
    rows: dict[str, float] = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        match = re.match(r"^\s*\|\s*([^|]+?)\s*\|\s*(\d+)\s*\|", line)
        if match is None or match[1] not in labels:
            continue
        name = labels[match[1]]
        if name in rows or int(match[2]) <= 0:
            raise ValueError(f"Invalid or repeated section target: {name}")
        rows[name] = int(match[2]) / 100
    if rows.keys() != SECTION_LABELS.keys():
        raise ValueError(f"Missing integer cm targets: {', '.join(SECTION_LABELS.keys() - rows.keys())}")
    return {name: rows[name] for name in SECTION_LABELS}


def mesh_geometry(obj, depsgraph):
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        mesh.calc_loop_triangles()
        points = [tuple(evaluated.matrix_world @ vertex.co) for vertex in mesh.vertices]
        triangles = [tuple(triangle.vertices) for triangle in mesh.loop_triangles]
        return points, triangles
    finally:
        evaluated.to_mesh_clear()


def polygon_edges(indices):
    return zip(indices, (*indices[1:], indices[0]))


def section_loops(geometry, z):
    """Intersect Blender's triangulated surface and walk cycles in its edge topology."""
    points, triangles = geometry
    dz = [point[2] - z for point in points]
    sides = [0 if abs(height) <= EPSILON_M else (1 if height > 0 else -1) for height in dz]
    positions = {}
    segments = set()
    for triangle in triangles:
        if all(sides[index] == 0 for index in triangle):
            raise InvalidSection("The plane overlaps a face across an area")
        nodes = []
        for a, b in polygon_edges(triangle):
            if sides[a] == 0:
                node = (a, a)
                positions[node] = points[a][:2]
                nodes.append(node)
            if sides[a] * sides[b] < 0:
                # A shared mesh edge yields the same intersection node in both triangles.
                node = tuple(sorted((a, b)))
                fraction = dz[a] / (dz[a] - dz[b])
                positions[node] = tuple(points[a][axis] + fraction * (points[b][axis] - points[a][axis])
                                        for axis in range(2))
                nodes.append(node)
        if len(nodes) == 2:
            segments.add(tuple(sorted(nodes)))

    neighbors = defaultdict(set)
    for a, b in segments:
        neighbors[a].add(b)
        neighbors[b].add(a)
    if any(len(adjacent) != 2 for adjacent in neighbors.values()):
        raise InvalidSection("The plane intersects an open or branched mesh path")
    remaining = set(neighbors)
    loops = []
    while remaining:
        first = current = min(remaining)
        previous = None
        boundary = []
        while current in remaining:
            remaining.remove(current)
            boundary.append(positions[current])
            previous, current = current, min(neighbors[current] - {previous})
        if current != first or len(boundary) < 3:
            raise InvalidSection("The intersected mesh path does not close as a polygon")
        loops.append(boundary)
    return loops


def inside(point, loop):
    """Test a point against a simple section polygon by counting ray crossings."""
    x, y = point
    return sum((a[1] > y) != (b[1] > y)
               and x < a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1])
               for a, b in polygon_edges(loop)) % 2 == 1


def edge_intersects(a, b, c, d):
    for axis in range(2):
        if max(min(a[axis], b[axis]), min(c[axis], d[axis])) > min(max(a[axis], b[axis]), max(c[axis], d[axis])):
            return False

    def cross(u, v, w):
        return (v[0] - u[0]) * (w[1] - u[1]) - (v[1] - u[1]) * (w[0] - u[0])

    return cross(a, b, c) * cross(a, b, d) <= 0 and cross(c, d, a) * cross(c, d, b) <= 0


def simple_outline(loop):
    edges = list(polygon_edges(loop))
    if any(math.dist(a, b) <= EPSILON_M for a, b in edges):
        return False
    return not any(edge_intersects(*edges[i], *edges[j]) for i in range(len(edges))
                   for j in range(i + 2, len(edges)) if not (i == 0 and j == len(edges) - 1))


def loops_overlap(first, second):
    return (inside(first[0], second) or inside(second[0], first)
            or any(edge_intersects(a, b, c, d) for a, b in polygon_edges(first)
                   for c, d in polygon_edges(second)))


def measure_sections(body, legs, planes, targets):
    sections = {}
    for name, z in planes.items():
        result = {"status": "unmeasurable", "z_m": z, "target_m": targets[name]}
        sections[name] = result
        try:
            loops = section_loops(body, z)
            result["loop_count"] = len(loops)
            if len(loops) != 1 or not simple_outline(loops[0]):
                raise InvalidSection("Expected one simple closed outer loop on the torso mesh")
            loop = loops[0]
            x, y = zip(*loop, strict=True)
            x_span, y_span = [min(x), max(x)], [min(y), max(y)]
            if not inside((0., sum(y_span) / 2), loop):
                raise InvalidSection("The closed outline does not enclose the torso centerline")
            if name == "hip" and legs:
                leg_cuts = {part: section_loops(geometry, z) for part, geometry in legs.items()}
                result["separate_upper_leg_loops"] = {part: len(cuts) for part, cuts in leg_cuts.items()}
                overlap = [part for part, cuts in leg_cuts.items() if any(loops_overlap(loop, cut) for cut in cuts)]
                if overlap:
                    result["overlapping_meshes"] = overlap
                    raise InvalidSection("The torso loop overlaps separate upper-leg loops at the hip plane")
            perimeter = math.fsum(math.dist(a, b) for a, b in polygon_edges(loop))
            delta = perimeter - targets[name]
            result.update(status="measured", perimeter_m=perimeter, delta_m=delta,
                          width_m=x_span[1] - x_span[0], depth_m=y_span[1] - y_span[0],
                          bounds_m={"x": x_span, "y": y_span}, within_tolerance=abs(delta) <= TOLERANCE_M)
        except InvalidSection as exc:
            result["reason"] = str(exc)
    return sections


def section_planes(scene):
    heights = {name: float(scene[f"m13a3_section_{name}_z_m"]) for name in SECTION_LABELS}
    ordered = list(heights.values())
    if not (all(math.isfinite(z) and z > 0 for z in ordered)
            and all(upper > lower for upper, lower in zip(ordered, ordered[1:]))):
        raise ValueError("Expected four positive section heights in descending anatomical order")
    return heights


def read_model(path, targets, planes=None):
    import bpy
    from mathutils import Vector

    if bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False) != {"FINISHED"}:
        raise RuntimeError(f"Could not open {path}")
    scene = bpy.context.scene
    if scene.frame_current != 1 or scene.unit_settings.system != "METRIC" or scene.unit_settings.scale_length != 1.:
        raise ValueError(f"Expected the saved frame 1 in meter units: {path}")
    baseline = planes is not None
    if not baseline:
        planes = section_planes(scene)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated_meshes = (obj.evaluated_get(depsgraph) for obj in scene.objects if obj.type == "MESH")
    ground = min((mesh.matrix_world @ Vector(point)).z for mesh in evaluated_meshes for point in mesh.bound_box)
    if abs(ground) > EPSILON_M:
        raise ValueError(f"Expected the model support plane at Z=0, found {ground:g} m: {path}")
    torso = mesh_geometry(scene.objects[TORSO], depsgraph)
    legs = {name: mesh_geometry(scene.objects[name], depsgraph) for name in BASELINE_LEGS} if baseline else {}
    edge_uses = Counter(tuple(sorted(edge)) for triangle in torso[1] for edge in polygon_edges(triangle))
    nonmanifold_edges = sum(uses != 2 for uses in edge_uses.values())
    report = {"file": path.name, "ground_z_m": ground, "torso_mesh": TORSO, "nonmanifold_torso_edges": nonmanifold_edges,
              "sections": measure_sections(torso, legs, planes, targets)}
    return planes, report


def main():
    import bpy

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--targets", type=Path, required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    baseline, source, targets_file = (path.resolve(strict=True) for path in (args.baseline, args.source, args.targets))
    report_path = args.report_dir.resolve(strict=True) / "sections.json"
    if report_path.exists():
        raise FileExistsError(report_path)
    if baseline == source:
        raise ValueError("Provide distinct baseline and calibrated local Blender files")
    digests = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (baseline, source, targets_file)}
    targets = read_targets(targets_file)
    planes, calibrated_report = read_model(source, targets)
    _, baseline_report = read_model(baseline, targets, planes)
    for path in digests:
        if hashlib.sha256(path.read_bytes()).hexdigest() != digests[path]:
            raise RuntimeError(f"Input changed while measuring: {path}")
    calibrated_report["sha256"] = digests[source]
    baseline_report["sha256"] = digests[baseline]
    failed = [name for name, result in calibrated_report["sections"].items()
              if not result.get("within_tolerance", False)]
    passed = not failed and calibrated_report["nonmanifold_torso_edges"] == 0
    report = {"schema_version": 1, "status": "pass" if passed else "fail",
              "blender": bpy.app.version_string, "blender_build_hash": bpy.app.build_hash.decode(),
              "rest_frame": 1, "tolerance_m": TOLERANCE_M, "ground_z_m": 0.,
              "targets_sha256": digests[targets_file], "baseline": baseline_report, "source": calibrated_report}
    with report_path.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    if not passed:
        raise RuntimeError(f"Source section validation failed for {failed}. See {report_path}")
    print(f"Section validation passed: {report_path}")


if __name__ == "__main__":
    main()

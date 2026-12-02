"""Run the frozen Local V1 trees against checksum-verified historical inputs."""
import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import rasterio
from affine import Affine
from pyproj import Geod
from rasterio.warp import transform as project
from shapely.geometry import shape
from shapely.geometry.polygon import orient
from shapely.geometry import MultiPolygon

from .areas import cell_areas
from .exports import report_pdf, write_products
from .recipes import FEATURES, GEE_FEATURES
from .trees import parse_tree

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads(Path(__file__).with_name("local_sources.json").read_bytes())
MODEL_SHA = MANIFEST["model_sha256"]


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def reference():
    return json.loads(Path(__file__).with_name("rf-niger-reference.geojson").read_bytes())


def zone_geometry(raw):
    if raw.get("type") == "FeatureCollection" and len(raw.get("features", [])) == 1:
        raw = raw["features"][0]
    geometry = raw.get("geometry", raw) if raw.get("type") == "Feature" else raw
    polygon = shape(geometry)
    if polygon.geom_type not in ("Polygon", "MultiPolygon") or polygon.is_empty or not polygon.is_valid:
        raise ValueError("Fournir un Polygon ou MultiPolygon GeoJSON valide (WGS84).")
    if not shape(reference()["geometry"]).covers(polygon):
        raise ValueError("Choisir une zone entièrement dans le périmètre RF Niger.")
    return geometry, polygon


def model():
    path = ROOT / "model" / "forest.json"
    if sha256(path) != MODEL_SHA:
        raise ValueError("Empreinte du modèle RF Local V1 incorrecte.")
    artifact = json.loads(path.read_bytes())
    if (artifact["format"] != "SLM-FROZEN-SMILE-1.0"
            or artifact["feature_order"] != GEE_FEATURES
            or set(artifact["predictor_ranges"]) != set(FEATURES)
            or set(artifact["classes"]) != set("12345")
            or len(artifact["trees"]) != 200
            or not artifact["packaging_check"]["verified"]):
        raise ValueError("Contrat RF Local V1 incompatible.")
    return artifact


def historical_paths(root, progress=lambda *_: None):
    paths = {}
    for index, name in enumerate(FEATURES):
        expected = MANIFEST["rasters"][name]
        path = root / expected["filename"]
        if not path.is_file() or sha256(path) != expected["sha256"]:
            raise ValueError(f"Raster historique absent ou empreinte incorrecte : {path.name}")
        with rasterio.open(path) as src:
            if (src.count != 1 or src.crs != rasterio.crs.CRS.from_epsg(4326)
                    or list(src.shape) != expected["shape"]
                    or list(src.transform)[:6] != expected["transform"]
                    or src.nodata != expected["nodata"]):
                raise ValueError(f"Grille, projection ou NoData incompatibles : {path.name}")
        paths[name] = path
        progress(5 + 3 * index, f"Référence vérifiée : {name}")
    return paths


def predict(trees, values):
    votes = [0] * 5
    for tree in trees:
        index = 1
        while not tree[index]["leaf"]:
            node = tree[index]
            index = 2 * index + int(values[node["feature"]] > node["threshold"])
        votes[tree[index]["prediction"]] += 1
    return votes.index(max(votes)) + 1


def samples(src, xs, ys):
    values = []
    for (x, y), sample in zip(zip(xs, ys), src.sample(zip(xs, ys), masked=True), strict=True):
        row, col = src.index(x, y)
        value = sample[0]
        valid = (0 <= row < src.height and 0 <= col < src.width
                 and not np.ma.is_masked(value) and np.isfinite(value))
        values.append(float(value) if valid else np.nan)
    return np.asarray(values)


def run(raw, raster_dir, output, progress=lambda *_: None):
    return classify(raw, historical_paths(raster_dir, progress), output, progress)


def classify(raw, paths, output, progress=lambda *_: None, *, annual=False):
    """Sample inputs on the model grid and run the frozen model."""
    geometry, aoi = zone_geometry(raw)
    parts = aoi.geoms if isinstance(aoi, MultiPolygon) else [aoi]
    geod = Geod(ellps="WGS84")
    area = sum(abs(geod.geometry_area_perimeter(orient(part))[0]) / 1e6 for part in parts)
    native = Affine(*MANIFEST["grid"]["transform"])
    left, bottom, right, top = aoi.bounds
    x0, y0 = (~native) * (left, top)
    x1, y1 = (~native) * (right, bottom)
    col, row = math.floor(x0), math.floor(y0)
    width, height = math.ceil(x1) - col, math.ceil(y1) - row
    if width * height > 4096 or area > 2000:
        raise ValueError("Zone limitée à 2 000 km² et 4 096 cellules d’emprise.")
    grid = native * Affine.translation(col, row)
    areas = cell_areas(aoi, grid, width, height)
    indices = list(zip(*np.nonzero(areas > 0)))
    if not indices:
        raise ValueError("La zone ne couvre aucune cellule de la grille RF.")
    artifact = model()
    trees = [parse_tree(tree) for tree in artifact["trees"]]
    xs, ys = zip(*(grid * (c + .5, r + .5) for r, c in indices))
    values = {}
    for key, path in paths.items():
        with rasterio.open(path) as src:
            x, y = project("EPSG:4326", src.crs, xs, ys)
            values[key] = samples(src, x, y)
    classes = np.zeros((height, width), dtype="uint8")
    extra = np.zeros_like(classes)
    progress(98 if annual else 65, "Inférence RF Local V1")
    for index, (row, col) in enumerate(indices):
        inputs = {name: band[index] for name, band in values.items()}
        if all(np.isfinite(value) for value in inputs.values()):
            classes[row, col] = predict(trees, inputs)
            extra[row, col] = any(not low <= inputs[name] <= high
                                  for name, (low, high) in artifact["predictor_ranges"].items())
    output.mkdir(parents=True, exist_ok=annual)
    stats = write_products(output, classes, extra, areas, grid)
    sources = {key: {"asset": path.name,
                     "sha256": sha256(path) if annual else MANIFEST["rasters"][key]["sha256"]}
               for key, path in paths.items()}
    fingerprint = hashlib.sha256(json.dumps(
        {"geometry": geometry, "model": MODEL_SHA, "sources": sources}, sort_keys=True
    ).encode()).hexdigest()
    metadata = {
        "result_origin": "annual_rf_local" if annual else "slm_original_rf_local",
        "scientific_validation": "experimental_no_independent_field_validation",
        "limitations": [
            "Inférence Python sur les arbres Smile exportés avec seuils arrondis.",
            *artifact["profile"]["limitations"],
        ],
        "model_version_id": artifact["model_id"],
        "model_artifact_sha256": MODEL_SHA,
        "training_performed_for_analysis": False,
        "execution_evidence": {"expression_sha256": fingerprint},
        "grid": {"crs": "EPSG:4326", "transform": list(grid)[:6], "width": width, "height": height},
        "preview_bounds": [[grid.f + grid.e * height, grid.c], [grid.f, grid.c + grid.a * width]],
        "sources": sources,
    }
    for filename, content in [("statistics.json", stats), ("metadata.json", metadata)]:
        (output / filename).write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf8")
    report_pdf(output, stats, metadata)
    progress(100, "Inférence annuelle terminée" if annual else "Reproduction historique terminée")
    return stats


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--zone", type=Path, required=True)
    cli.add_argument("--rasters", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    stats = run(json.loads(args.zone.read_text(encoding="utf-8-sig")), args.rasters, args.output, print)
    print(json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main()

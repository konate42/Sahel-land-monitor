
"""Compare the three published national maps without running a geoprocessing job."""
import argparse
import csv
import json
from contextlib import ExitStack
from pathlib import Path

import numpy as np
import rasterio as rio
from PIL import Image
from rasterio.features import geometry_mask
from rasterio.transform import array_bounds
from rasterio.warp import calculate_default_transform, reproject, Resampling, transform_bounds
from shapely.geometry import shape

from .annual_raw import requirements
from .experimental_map import equal_area_cells
from .historical import ROOT, sha256
from .recipes import CLASSES
from .operational import geometry_and_grid

YEARS = (2024, 2025, 2026)
PAIRS = ((2024, 2025), (2025, 2026))
CHANGE = {
    -1: ("Classe inférieure", "#2166ac"),
    0: ("Classe stable", "#e9e1c9"),
    1: ("Classe supérieure", "#b2182b"),
}
MISSING = "#777e87"


def read(path):
    return json.loads(path.read_bytes())


def verify_season(year, manifest, source_manifest):
    if manifest["year"] != year or source_manifest["year"] != year or manifest["ndvi_period"] != "may-oct":
        raise ValueError(f"Millésime ou période incompatible pour {year}.")
    expected = requirements(year)
    for key in ("ndvi", "cumul", "inten"):
        record = manifest["factors"][key]
        recognized = record["recognized"]
        normalized = [name.removesuffix("m.tif") + ".tif" if name.endswith("m.tif") else name for name in recognized]
        if (len(normalized) != len(expected[key]) or set(normalized) != set(expected[key])
                or record["period"]["start"] != f"{year}-05-01" or record["period"]["end"] != f"{year}-10-31"):
            raise ValueError(f"Série {key} incompatible pour {year}.")
    provisional, binary = [], []
    hashes = {}
    for name in expected["ndvi"] + expected["cumul"]:
        record = source_manifest["source_provenance"][name]
        variants = {name}
        if name.startswith("wa"):
            variants.add(name.replace(".tif", "m.tif"))
        if record["asset"] not in variants or len(record["sha256"]) != 64:
            raise ValueError(f"Source incompatible pour {name}.")
        hashes[name] = record["sha256"]
        if record["asset"].endswith("m.tif"):
            provisional.append(record["asset"])
        if record.get("binary_asset"):
            binary.append(record["binary_asset"])
    return {"season_start": f"{year}-05-01", "season_end": f"{year}-10-31",
            "ndvi": len(expected["ndvi"]), "rain": len(expected["cumul"]),
            "provisional": provisional, "binary": binary, "source_sha256": hashes}


def main(output):
    evidence = ROOT / "evidence"
    published = evidence / "webgis-jobs"
    jobs = read(published / "national-maps.json")
    ref = evidence / "niger-complet-2025-revise"
    base25 = evidence / "niger-complet-2025"
    folders = {year: published / jobs[str(year)] / "products" for year in (2024, 2026)}
    folders[2025] = ref / "carte-experimentale"
    manifests = {year: read((ref if year == 2025 else folders[year]) / "manifest.json") for year in YEARS}
    if manifests[2025]["baseline_manifest_sha256"] != sha256(base25 / "manifest.json"):
        raise ValueError("La filiation de la carte révisée 2025 a changé.")
    season25 = read(base25 / "manifest-facteurs.json")
    yearly = {year: verify_season(year, manifests[year], season25 if year == 2025 else manifests[year])
              for year in YEARS}
    geometry, projected, grid = geometry_and_grid(manifests[2025]["study_area"])
    with ExitStack() as stack:
        rasters = {year: stack.enter_context(rio.open(folders[year] / "prediction.tif")) for year in YEARS}
        first = rasters[2025]
        model = first.tags()["model_sha256"]
        data = {}
        for year, ds in rasters.items():
            if (ds.shape != first.shape or ds.transform != first.transform or ds.crs != first.crs
                    or ds.nodata != 0 or ds.tags()["model_sha256"] != model
                    or ds.tags()["recipe"] != manifests[2025]["recipe"] or ds.tags()["analysis_year"] != str(year)
                    or manifests[year]["study_sha256"] != manifests[2025]["study_sha256"]
                    or not shape(manifests[year]["study_area"]).equals(shape(geometry))):
                raise ValueError(f"Carte {year} incompatible avec la grille, le modèle ou le périmètre.")
            band = ds.read(1)
            if not np.isin(band, [0, 1, 2, 3, 4, 5]).all():
                raise ValueError(f"Codes inconnus pour {year}.")
            predictors = (ref if year == 2025 else folders[year]) / "predictors.tif"
            expected = (read(ref / "modele" / "validation-rf.json") if year == 2025 else manifests[year])["stack_sha256"]
            if sha256(predictors) != expected:
                raise ValueError(f"Empreinte de pile différente pour {year}.")
            with rio.open(predictors) as src:
                if (src.transform, src.crs, src.shape) != (ds.transform, ds.crs, ds.shape):
                    raise ValueError(f"Grille de pile différente pour {year}.")
                if not np.array_equal(np.isfinite(src.read()).all(0), band > 0):
                    raise ValueError(f"Masque carte/pile différent pour {year}.")
            yearly[year].update(prediction_sha256=sha256(folders[year] / "prediction.tif"),
                                stack_sha256=expected)
            data[year] = band
        profile = first.profile
        affine, crs = first.transform, first.crs
        web, width, height = calculate_default_transform(crs, "EPSG:3857", first.width, first.height,
                                                        *first.bounds, resolution=1000)

    areas = equal_area_cells(shape(projected), affine, data[2025].shape)
    zone = geometry_mask([projected], areas.shape, grid["transform"], invert=True)
    valid = {year: band > 0 for year, band in data.items()}
    common = np.logical_and.reduce(list(valid.values()))
    common_area = float(areas[common].sum())
    if not common_area or any(np.any(mask & ~zone) for mask in valid.values()):
        raise ValueError("Masque de comparaison invalide.")
    left, bottom, right, top = transform_bounds("EPSG:3857", "EPSG:4326", *array_bounds(height, width, web))
    output.mkdir(parents=True, exist_ok=True)

    def render(name, pixels, palette):
        preview = np.zeros((height, width), dtype="uint8")
        reproject(pixels, preview, src_transform=affine, src_crs=crs,
                  dst_transform=web, dst_crs="EPSG:3857", resampling=Resampling.nearest)
        lookup = np.zeros((256, 4), dtype="uint8")
        for value, color in palette.items():
            lookup[value] = (*bytes.fromhex(color.lstrip("#")), 255)
        Image.fromarray(lookup[preview]).save(output / name)

    for year, band in data.items():
        preview = np.where((areas > 0) & ~valid[year], 6, band).astype("uint8")
        render(f"niger-{year}.png", preview, {code: color for code, (_, color) in CLASSES.items()} | {6: MISSING})
        yearly[year].update(cells=int(valid[year].sum()), coverage_km2=float(areas[valid[year]].sum()))

    pairs = {}
    for earlier, later in PAIRS:
        before, after = data[earlier], data[later]
        code = np.where(common, 10 * before + after, 0).astype("uint8")
        prefix = f"niger-{earlier}-{later}-emprise-commune"
        raster = prefix + ".tif"
        table = prefix + ".csv"
        colors = {10*i+j: CHANGE[int(np.sign(j-i))][1] for i in CLASSES for j in CLASSES}
        with rio.open(output / raster, "w", **profile) as dst:
            dst.write(code, 1)
            dst.write_colormap(1, {0: (0, 0, 0, 0)} | {
                key: (*bytes.fromhex(color[1:]), 255) for key, color in colors.items()})
            dst.update_tags(year_from=earlier, year_to=later, legend="10 × classe initiale + classe finale",
                            comparison_mask="Intersection des classes valides 2024, 2025 et 2026",
                            scientific_status="Carte expérimentale — validation terrain incomplète")
        render(prefix + ".png", np.where((areas > 0) & ~common, 99, code).astype("uint8"), colors | {99: MISSING})
        counts = np.bincount(code.ravel(), minlength=56)
        surfaces = np.bincount(code.ravel(), weights=areas.ravel(), minlength=56)
        rows = [{"from": i, "to": j, "cells": int(counts[10*i+j]), "area_km2": float(surfaces[10*i+j]),
                 "percent": float(100*surfaces[10*i+j]/common_area)} for i in CLASSES for j in CLASSES]
        if sum(row["cells"] for row in rows) != int(common.sum()) or not np.isclose(sum(row["area_km2"] for row in rows), common_area):
            raise ValueError("Le total de la matrice ne ferme pas.")
        with (output / table).open("w", encoding="utf8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("classe_initiale", "classe_finale", "cellules", "surface_km2", "part_emprise_commune_pct"))
            writer.writerows(row.values() for row in rows)
        pairs[f"{earlier}-{later}"] = {"rows": rows, "raster": raster, "table": table, "preview": prefix + ".png",
                                      "changed_km2": float(areas[common & (before != after)].sum()),
                                      "changed_cells": int((common & (before != after)).sum())}
    report = {"years": yearly, "pairs": pairs, "bounds": [[bottom, left], [top, right]],
              "common_cells": int(common.sum()), "common_km2": common_area, "total_km2": float(areas.sum()),
              "identical_all_years_cells": int((common & (data[2024] == data[2025]) & (data[2025] == data[2026])).sum()),
              "classes": CLASSES, "change": CHANGE, "missing_color": MISSING, "model_sha256": model}
    report["assets"] = {item.name: sha256(item) for item in output.iterdir()
                        if item.suffix in (".tif", ".png", ".csv")}
    (output / "catalog.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print(report["common_cells"], report["common_km2"], {key: pair["changed_km2"] for key, pair in pairs.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    main(parser.parse_args().output)


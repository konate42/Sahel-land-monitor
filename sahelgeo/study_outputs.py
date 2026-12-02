"""Assemble the eleven national factors, retrain the hybrid RF and export the study map."""
import argparse
import csv
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_STORED

import numpy as np
import rasterio
from rasterio.features import geometry_mask
from rasterio.transform import Affine
from rasterio.warp import transform_geom

from .agrhymet_classes import classify_factors
from .annual_raw import NDVI_PERIOD, RECIPE
from .experimental_map import create_map
from .historical import sha256
from .hybrid_class1 import fit, read_csv
from .recipes import GEE_FEATURES
from .study_factors import save_json


def assemble(output, tiles):
    manifest = json.loads((output / "manifest-facteurs.json").read_bytes())
    hydro = json.loads((output / "manifest-d8.json").read_bytes())
    if manifest["study_sha256"] != hydro["study_sha256"] or manifest["recipe"] != hydro["recipe"]:
        raise ValueError("La zone et la recette des facteurs et du D8 doivent correspondre.")
    grid = manifest["grid"]
    transform = Affine(*grid["transform"])
    profile = {"driver": "GTiff", "width": grid["width"], "height": grid["height"],
               "crs": grid["crs"], "transform": transform, "dtype": "float32",
               "nodata": np.nan, "compress": "deflate", "tiled": True, "blockxsize": 256, "blockysize": 256}
    data = []
    for feature in GEE_FEATURES:
        path = output / f"{feature.lower()}.tif"
        with rasterio.open(path) as raster:
            if (raster.transform != transform or raster.crs.to_string() != grid["crs"]
                    or raster.shape != (grid["height"], grid["width"]) or raster.tags().get("recipe") != RECIPE):
                raise ValueError(f"Le facteur {feature} ne correspond pas à la grille et à la recette nationales.")
            data.append(raster.read(1))
    values = np.asarray(data)
    complete = np.isfinite(values).all(axis=0)
    if not complete.any():
        raise ValueError("Aucune cellule de la zone ne réunit les onze facteurs.")
    valid = int(complete.sum())
    flow = values[GEE_FEATURES.index("flow")]
    count = int(np.isfinite(flow).sum())
    inside = geometry_mask([transform_geom("EPSG:4326", grid["crs"], manifest["study_area"])],
                           complete.shape, transform, invert=True)
    if int(inside.sum()) != manifest["zone_cells"] or (complete & ~inside).any():
        raise ValueError("Le masque des prédicteurs doit suivre les centres dans le polygone original.")
    flags = np.zeros(complete.shape, dtype="uint16")
    for index, raster in enumerate(values):
        flags |= (~np.isfinite(raster)).astype("uint16") << index
    codes, occurrences = np.unique(flags[inside & ~complete], return_counts=True)
    gaps = [{"missing_features": [name for index, name in enumerate(GEE_FEATURES) if int(code) & (1 << index)],
             "cells": int(cells)} for code, cells in zip(codes, occurrences, strict=True)]
    manifest["factors"]["flow"].update(valid_cells=count, zone_cells=manifest["zone_cells"],
                                      calculation_status="computed" if count else "unavailable",
                                      spatial_coverage_percent=100 * count / manifest["zone_cells"],
                                      min_max=[float(np.nanmin(flow)), float(np.nanmax(flow))],
                                      storage="float32 ; dénombrement natif entier avant export")
    supplement_names = {name for domain in hydro["domains"] for name in domain.get("supplement_tiles", {})}
    hydro["tile_provenance"] = {name: json.loads((tiles / name).with_suffix(".json").read_bytes())
                                for name in sorted(supplement_names)}
    save_json(output / "manifest-d8.json", hydro)
    with rasterio.open(output / "predictors.partial.tif", "w", **profile, count=len(GEE_FEATURES)) as stack:
        stack.update_tags(recipe=RECIPE, ndvi_period=NDVI_PERIOD, analysis_year=str(manifest["year"]),
                          complete_cells=str(valid), study_sha256=manifest["study_sha256"])
        for index, feature in enumerate(GEE_FEATURES, 1):
            stack.write(np.where(complete, values[index - 1], np.nan), index)
            stack.set_band_description(index, feature)
            stack.update_tags(index, unit=manifest["factors"][feature.lower()]["unit"])
    (output / "predictors.partial.tif").replace(output / "predictors.tif")
    manifest.update(original_study="Limite_Niger.shp.zip", common_valid_cells=valid,
                    missing_center_cells=manifest["zone_cells"] - valid,
                    valid_cell_percent=100 * valid / manifest["zone_cells"],
                    missing_patterns=sorted(gaps, key=lambda entry: -entry["cells"]),
                    hydrology_manifest="manifest-d8.json", publication_allowed=False)
    manifest["files"].extend(["flow.tif", "predictors.tif", "manifest-d8.json", "limite-originale.geojson"])
    classify_factors(output, manifest)
    save_json(output / "manifest.json", manifest)
    return manifest


def recover_class1(source, flow, output):
    rows = read_csv(source)
    source_sha = sha256(flow)
    with rasterio.open(flow) as raster:
        data = raster.read(1)
        for row in rows:
            missing = [name for name in GEE_FEATURES if row[name] == ""]
            if missing != ["flow"]:
                continue
            col, ordinate = int(row["pixel_x"]), int(row["pixel_y"])
            rr, cc = raster.index((col + .5) * 1000, (ordinate + .5) * 1000)
            if 0 <= rr < raster.height and 0 <= cc < raster.width and np.isfinite(data[rr, cc]):
                row.update(flow=float(data[rr, cc]), recovery="recovered_full_study_d8",
                           flow_domain=f"study-flow-sha256:{source_sha}",
                           missing_factors="", complete_factors="True")
    with output.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    return sum(not row["missing_factors"] for row in rows)


def package(output, products, manifest):
    files = [*dict.fromkeys([*manifest["files"], "manifest.json"])]
    with ZipFile(products / "facteurs-agrhymet.partial.zip", "w", compression=ZIP_STORED) as archive:
        for name in files:
            archive.write(output / name, arcname=name)
    (products / "facteurs-agrhymet.partial.zip").replace(products / "facteurs-agrhymet.zip")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tiles", type=Path, required=True)
    parser.add_argument("--existing", type=Path, required=True)
    parser.add_argument("--previous-hybrid", type=Path, required=True)
    parser.add_argument("--reconciliation", type=Path, required=True)
    parser.add_argument("--skip-pdf", action="store_true")
    args = parser.parse_args()
    manifest = assemble(args.output, args.tiles)
    training = args.output / "modele"
    training.mkdir(exist_ok=True)
    recovery = training / "recuperation-classe1.csv"
    recovered = recover_class1(args.previous_hybrid / "recuperation-classe1.csv",
                               args.output / "flow.tif", recovery)
    report = fit(args.existing / "apprentissage.csv", args.existing / "validation-terrain.csv",
                 recovery, args.reconciliation, training,
                 extension=args.previous_hybrid / "terrain-extension.csv")
    print(f"{recovered}/87 observations de classe 1 complètes ; {report['training_n']} pixels d’apprentissage.",
          flush=True)
    products = args.output / "carte-experimentale"
    create_map(training, args.output, products, include_pdf=not args.skip_pdf)
    package(args.output, products, manifest)


if __name__ == "__main__":
    main()

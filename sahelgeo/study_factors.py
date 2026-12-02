"""Prepare the original Niger study polygon on one aligned, resumable AGRHYMET grid."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
from pathlib import Path

import numpy as np
import rasterio
from rasterio.features import geometry_mask
from rasterio.transform import from_origin
from rasterio.windows import Window, transform as window_transform, bounds
from pyproj import Transformer
from shapely.geometry import mapping, box, shape
from shapely.ops import transform as reproject_shape, unary_union

from .acquisition import acquire
from .annual_raw import (RECIPE, TARGET, NDVI_PERIOD, factor_group, requirements, inspect_inputs,
                         read_window, slopes, write_band)
from .historical import sha256
from .annual_checks import document_methods

GROUPS = ("ndvi", "cumul", "pop", "chep", "texture", "lulc", "slope")
MEMBERS = {"cumul": ("cumul", "inten"), "texture": ("texture", "granulo", "awc")}
BLOCK = 48


def load_study(archive):
    from pyogrio import read_dataframe

    if archive.name != "Limite_Niger.shp.zip" or not archive.is_file():
        raise ValueError("L’archive originale Limite_Niger.shp.zip est obligatoire.")
    frame = read_dataframe("zip://" + archive.resolve().as_posix())
    if frame.crs is None or frame.empty:
        raise ValueError("La limite originale doit être géoréférencée.")
    geometry = unary_union(frame.geometry)
    if not geometry.is_valid or geometry.geom_type not in ("Polygon", "MultiPolygon"):
        raise ValueError("Le polygone original n’est pas valide.")
    source = reproject_shape(Transformer.from_crs(frame.crs, 4326, always_xy=True).transform, geometry)
    projected = reproject_shape(Transformer.from_crs(frame.crs, TARGET, always_xy=True).transform, geometry)
    x0, y0, x1, y1 = projected.bounds
    left, bottom, right, top = np.asarray([np.floor(x0 / 1000), np.floor(y0 / 1000),
                                          np.ceil(x1 / 1000), np.ceil(y1 / 1000)], dtype=int) * 1000
    grid = {"width": int((right - left) // 1000), "height": int((top - bottom) // 1000), "crs": TARGET,
            "transform": from_origin(left, top, 1000, 1000)}
    zone = geometry_mask([mapping(projected)], (grid["height"], grid["width"]), grid["transform"], invert=True)
    return source, projected, grid, zone


def save_json(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    temporary.replace(path)


def calculate_block(group, files, year, grid, window, cache):
    subgrid = {**grid, "width": int(window.width), "height": int(window.height),
               "transform": window_transform(window, grid["transform"])}
    west, south, east, north = bounds(window, grid["transform"])
    area = mapping(reproject_shape(Transformer.from_crs(TARGET, 4326, always_xy=True).transform,
                                   box(west, south, east, north)))
    required = requirements(year, area)[group]
    if not required or any(key not in files for key in required):
        return None, [key for key in required if key not in files]
    data = factor_group(group, [files[key] for key in required], subgrid)
    temporary = cache.with_suffix(".tmp")
    with temporary.open("wb") as stream:
        np.savez_compressed(stream, **{key: values.astype("float32") for key, values in data.items()})
    temporary.replace(cache)
    return cache, []


def prepare(archive, year, archives, cache, output, workers):
    source, projected, grid, zone = load_study(archive)
    output.mkdir(parents=True, exist_ok=True)
    geometry = mapping(source)
    request = {"recipe": RECIPE, "year": year, "study_sha256": sha256(archive),
               "archives_sha256": sha256(archives), "block_cells": BLOCK}
    checkpoints = output / "checkpoints"
    checkpoints.mkdir(exist_ok=True)
    request_path = checkpoints / "request.json"
    if request_path.is_file() and json.loads(request_path.read_bytes()) != request:
        raise ValueError("Paramètres différents du calcul enregistré. Choisir un nouveau dossier.")
    save_json(request_path, request)
    save_json(output / "limite-originale.geojson", geometry)
    print(f"Grille {grid['width']} × {grid['height']} ; {int(zone.sum())} centres dans la limite.", flush=True)
    files, provenance, errors = acquire(year, cache, archives, geometry=geometry, online=False)
    fingerprints = {name: sha256(path) for name, path in sorted(files.items())}
    fingerprint_path = checkpoints / "sources.json"
    if fingerprint_path.is_file() and json.loads(fingerprint_path.read_bytes()) != fingerprints:
        raise ValueError("Les sources brutes ont changé depuis le calcul enregistré.")
    save_json(fingerprint_path, fingerprints)
    records = inspect_inputs(files, year, geometry)
    for key, record in records.items():
        if key == "flow":
            continue
        record["valid_cells"] = 0
    size = (grid["height"], grid["width"])
    whole = Window(0, 0, grid["width"], grid["height"])
    tiles = [Window(col, row, min(BLOCK, grid["width"] - col), min(BLOCK, grid["height"] - row))
             for row in range(0, grid["height"], BLOCK) for col in range(0, grid["width"], BLOCK)
             if zone[row:row + BLOCK, col:col + BLOCK].any()]
    products = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for group in GROUPS:
            names = MEMBERS.get(group, (group,))
            arrays = {name: np.full(size, np.nan, dtype="float32") for name in names}
            windows = tiles if group in ("lulc", "slope") else [whole]
            futures = {}
            saved = []
            missing = set()
            for window in windows:
                path = checkpoints / f"{group}-{int(window.row_off)}-{int(window.col_off)}.npz"
                if path.is_file():
                    saved.append((window, path))
                else:
                    task = pool.submit(calculate_block, group, files, year, grid, window, path)
                    futures[task] = window
            for index, task in enumerate(as_completed(futures), 1):
                path, absent = task.result()
                missing.update(absent)
                if path:
                    saved.append((futures[task], path))
                if index % 30 == 0:
                    print(f"{group}: {index}/{len(futures)} blocs calculés", flush=True)
            for window, path in saved:
                target = window.toslices()
                with np.load(path) as data:
                    for name in names:
                        arrays[name][target] = data[name]
            for name in names:
                values = np.where(zone, arrays[name], np.nan)
                valid = np.isfinite(values)
                count = int(valid.sum())
                records[name].update(valid_cells=count, zone_cells=int(zone.sum()),
                                     spatial_coverage_percent=100 * count / zone.sum(),
                                     calculation_status="computed" if count else "unavailable")
                if count:
                    records[name]["min_max"] = [float(values[valid].min()), float(values[valid].max())]
                if missing:
                    records[name]["missing_in_blocks"] = sorted(missing)
                destination = output / f"{name}.tif"
                temp = destination.with_name(destination.stem + ".partial.tif")
                write_band(temp, values, grid, name, year, records[name]["calculation_status"])
                temp.replace(destination)
                products.append(destination.name)
                print(f"{name}: {count} cellules valides", flush=True)
    for name, info in provenance.items():
        info["sha256"] = fingerprints[name]
    manifest = {**request, "analysis_year": year, "ndvi_period": NDVI_PERIOD,
                "study_area": geometry, "study_area_km2": projected.area / 1e6,
                "grid": {**grid, "transform": list(grid["transform"])[:6]},
                "zone_cells": int(zone.sum()), "factors": records, "source_provenance": provenance,
                "sources_sha256": fingerprints, "source_errors": errors, "files": products}
    document_methods(manifest)
    save_json(output / "manifest-facteurs.json", manifest)
    return manifest


def complete_slopes(archive, archives, tiles, output):
    """Use native elevation tiles only where the original slope grid lacks coverage."""
    from tempfile import TemporaryDirectory
    from .hydrology import extend_elevation
    from .study_flow import get_tile, tile_names

    _, _, grid, zone = load_study(archive)
    manifest = json.loads((output / "manifest-facteurs.json").read_bytes())
    config = json.loads(archives.read_bytes())
    dem = (archives.parent / config["dem-30m.tif"]).resolve()
    with rasterio.open(output / "slope.tif") as dataset:
        slope = dataset.read(1)
    missing = zone & ~np.isfinite(slope)
    audit = []
    for row in range(0, grid["height"], BLOCK):
        for col in range(0, grid["width"], BLOCK):
            window = Window(col, row, min(BLOCK, grid["width"] - col), min(BLOCK, grid["height"] - row))
            target = window.toslices()
            mask = missing[target]
            if not mask.any():
                continue
            local = {**grid, "width": int(window.width), "height": int(window.height),
                     "transform": window_transform(window, grid["transform"])}
            values, native = read_window(dem, local, pad=12)
            values = values.astype("float32")
            from rasterio.transform import array_bounds
            candidates = []
            for _, _, name in tile_names(box(*array_bounds(*values.shape, native[1]))):
                try:
                    candidates.append(get_tile(tiles, name))
                except ValueError:
                    continue
            added = extend_elevation(values, native, np.ones(values.shape, dtype=bool), candidates)
            if not any(source["filled_cells"] for source in added):
                continue
            with TemporaryDirectory() as temp:
                source = Path(temp) / "elevation.tif"
                with rasterio.open(source, "w", driver="GTiff", count=1, dtype="float32", nodata=np.nan,
                                   width=values.shape[1], height=values.shape[0],
                                   crs=native[0], transform=native[1]) as dataset:
                    dataset.write(values, 1)
                calculated = slopes(source, local)
            recover = mask & np.isfinite(calculated)
            slope[target][recover] = calculated[recover]
            audit.append({"column": col, "row": row, "recovered_cells": int(recover.sum()), "tiles": added})
    before, after = int(missing.sum()), int((zone & ~np.isfinite(slope)).sum())
    count = int(np.isfinite(slope).sum())
    temp = output / "slope.partial.tif"
    write_band(temp, slope, grid, "slope", manifest["year"], "computed")
    temp.replace(output / "slope.tif")
    tile_names_used = {source["asset"] for block in audit for source in block["tiles"] if source["filled_cells"]}
    manifest["factors"]["slope"].update(valid_cells=count, spatial_coverage_percent=100 * count / zone.sum(),
                                        min_max=[float(np.nanmin(slope)), float(np.nanmax(slope))],
                                        supplementary_elevation={"recovered_cells": before - after,
                                                                 "remaining_missing_cells": after,
                                                                 "tile_provenance": {
                                            name: json.loads((tiles / name).with_suffix(".json").read_bytes())
                                            for name in sorted(tile_names_used)}, "blocks": audit})
    save_json(output / "manifest-facteurs.json", manifest)
    print(f"Pente : {before - after} cellules supplémentaires, {after} sans données.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--archives", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--slope-tiles", type=Path)
    args = parser.parse_args()
    if args.slope_tiles is not None:
        complete_slopes(args.study, args.archives, args.slope_tiles, args.output)
    else:
        prepare(args.study, args.year, args.archives, args.cache, args.output, args.workers)


if __name__ == "__main__":
    main()

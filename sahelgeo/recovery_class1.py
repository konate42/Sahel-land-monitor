"""Recalculate incomplete AGRHYMET inputs for the original 87 class-1 observations."""
import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.transform import from_origin
from shapely.geometry import box, mapping
from shapely.ops import transform, unary_union

from .acquisition import acquire
from .annual_raw import (MAX_FLOW_CELLS, RECIPE, TARGET, factor_group, flow_accumulation,
                         read_window, requirements, slopes)
from .historical import sha256
from .hydrology import BASINS_ASSET, basin_index, extend_elevation
from .recipes import GEE_FEATURES

SOIL = ("texture", "granulo", "Awc")


def has_value(row, key):
    return row.get(key) not in (None, "")


def cell_grid(col, row, width=1, height=1):
    return {"width": width, "height": height, "crs": TARGET,
            "transform": from_origin(col * 1000, (row + height) * 1000, 1000, 1000)}


def route_group(dem, basins, tiles, area, cells, max_cells):
    left = min(col for col, _ in cells)
    bottom = min(row for _, row in cells)
    right = max(col for col, _ in cells)
    top = max(row for _, row in cells)
    grid = cell_grid(left, bottom, right - left + 1, top - bottom + 1)
    evidence = {}
    try:
        result = flow_accumulation(dem, basins, area, grid, evidence,
                                   supplements=tiles, max_cells=max_cells)
    except (ValueError, OSError, rasterio.errors.RasterioError, MemoryError) as error:
        return {}, evidence, str(error)
    return {(col, row): float(result[top - row, col - left]) for col, row in cells
            if np.isfinite(result[top - row, col - left])}, evidence, None


def slope_with_elevation_tiles(dem, grid, tiles):
    values, native = read_window(dem, grid, pad=12)
    values = values.astype("float32")
    evidence = extend_elevation(values, native, np.ones(values.shape, dtype=bool), tiles)
    if not any(tile["filled_cells"] for tile in evidence):
        return np.nan, evidence
    with TemporaryDirectory() as directory:
        patch = Path(directory) / "raw-elevation.tif"
        with rasterio.open(patch, "w", driver="GTiff", width=values.shape[1], height=values.shape[0],
                           count=1, dtype="float32", nodata=np.nan,
                           crs=native[0], transform=native[1]) as raster:
            raster.write(values, 1)
        return slopes(patch, grid)[0, 0], evidence


def restore(source, archives, cache, tiles, output, max_cells, workers):
    with source.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames
        rows = [row for row in reader if row["class"] == "1" and row["label_type"] == "cartographique"]
    if len(rows) != 87 or len({r["id"] for r in rows}) != 87:
        raise ValueError("La base doit contenir les 87 identifiants cartographiques de classe 1.")
    inverse = Transformer.from_crs(TARGET, 4326, always_xy=True).transform
    by_cell = defaultdict(list)
    for row in rows:
        by_cell[(int(row["pixel_x"]), int(row["pixel_y"]))].append(row)
    cells = {cell: max(group, key=lambda row: sum(has_value(row, key) for key in GEE_FEATURES))
             for cell, group in by_cell.items()}
    polygons = {cell: transform(inverse, box(cell[0] * 1000, cell[1] * 1000,
                                             (cell[0] + 1) * 1000, (cell[1] + 1) * 1000))
                for cell in cells}
    footprint = mapping(unary_union(list(polygons.values())))
    files, sources, errors = acquire(2025, cache, archives, geometry=footprint, online=False)
    dem, basins = files["hydro-dem-30m.tif"], files[BASINS_ASSET]
    source_ids = {"source_sha256": sha256(source), "dem_sha256": sha256(dem), "basins_sha256": sha256(basins)}
    tile_hashes = {path.name: sha256(path) for path in tiles}
    report_path = output / "recuperation-classe1.json"
    previous = json.loads(report_path.read_bytes()) if report_path.is_file() else {}
    prior_rows = {}
    if (all(previous.get(key) == value for key, value in source_ids.items())
            and all(tile_hashes.get(tile["name"]) == tile["sha256"] for tile in previous["supplements"])):
        with (output / "recuperation-classe1.csv").open(encoding="utf-8-sig", newline="") as stream:
            prior_rows = {row["id"]: row for row in csv.DictReader(stream)
                          if all(has_value(row, key) for key in GEE_FEATURES)}
    tree, identifiers, _, _ = basin_index(basins, basins.stat().st_mtime_ns)
    groups = defaultdict(list)
    wanted = ("ndvi", "cumul", "lulc", "pop", "chep", "texture", "slope")
    members = {"cumul": ("cumul", "inten"), "texture": SOIL}
    soil_codes = {}
    slope_records = previous.get("slope_supplements", []) if prior_rows else []
    with rasterio.open(files["hwsd12-units.tif"], driver="EHdr") as soil:
        for (col, row), value in zip(cells, soil.sample([inverse((x + .5) * 1000, (y + .5) * 1000)
                                                       for x, y in cells]), strict=True):
            soil_codes[col, row] = int(value[0])
    for cell, record in cells.items():
        grid = cell_grid(*cell)
        area = mapping(polygons[cell])
        expected = requirements(2025, area)
        record["hwsd_unit"] = soil_codes[cell]
        record["recovery"] = "already_complete" if all(has_value(record, key) for key in GEE_FEATURES) else ""
        if not record["recovery"] and record["id"] in prior_rows:
            prior = prior_rows[record["id"]]
            record.update({key: prior[key] for key in (*GEE_FEATURES, "recovery", "flow_domain")})
        for key in wanted:
            if (all(has_value(record, k) for k in members.get(key, (key,))) or not expected[key]
                    or any(name not in files for name in expected[key])):
                continue
            paths = [files[name] for name in expected[key]]
            try:
                values = factor_group(key, paths, grid)
            except (ValueError, OSError, rasterio.errors.RasterioError):
                continue
            for name, raster in values.items():
                field = "Awc" if name == "awc" else name
                if not has_value(record, field) and np.isfinite(raster[0, 0]):
                    record[field] = float(raster[0, 0])
        if not has_value(record, "slope") and all(has_value(record, key) for key in SOIL) and tiles:
            slope, evidence = slope_with_elevation_tiles(files["dem-30m.tif"], grid, tiles)
            if np.isfinite(slope):
                record["slope"] = float(slope)
                slope_records.append({"id": record["id"], "tiles": evidence})
        if not has_value(record, "flow") and all(has_value(record, k) for k in GEE_FEATURES if k != "flow"):
            seeds = tuple(sorted(int(identifiers[i]) for i in tree.query(polygons[cell], predicate="intersects")))
            groups[seeds].append(cell)
        elif not record["recovery"]:
            record["recovery"] = ("hwsd_1972_non_soil" if soil_codes[cell] == 1972
                                  else "missing_non_hydrological_factors")

    jobs = [(seeds, mapping(unary_union([polygons[cell] for cell in members])), members)
            for seeds, members in groups.items()]
    records = {tuple(record["seeds"]): record for record in previous.get("groups", [])} if prior_rows else {}
    print(f"D8 à recalculer pour {sum(map(len, groups.values()))} points sur {len(jobs)} domaines.", flush=True)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(route_group, dem, basins, tiles, area, members, max_cells): (seeds, members)
                   for seeds, area, members in jobs}
        for future in as_completed(futures):
            seeds, members = futures[future]
            values, evidence, error = future.result()
            for cell in members:
                record = cells[cell]
                record["recovery"] = error or "no_valid_d8_at_cell"
                if cell in values:
                    record.update(flow=values[cell], recovery="recovered",
                                  flow_domain="+".join(map(str, seeds)))
            records[seeds] = {"seeds": seeds, "cells": members, "recovered": len(values),
                              "error": error, "domain": evidence.get("domain")}
            print(seeds, len(values), error or "", flush=True)
    for cell, group in by_cell.items():
        computed = cells[cell]
        for row in group:
            for key in (*GEE_FEATURES, "hwsd_unit", "recovery", "flow_domain"):
                if has_value(computed, key) and not has_value(row, key):
                    row[key] = computed[key]
    for row in rows:
        row["missing_factors"] = " | ".join(key for key in GEE_FEATURES if not has_value(row, key))
        row["complete_factors"] = str(not row["missing_factors"])
    output.mkdir(exist_ok=True, parents=True)
    with (output / "recuperation-classe1.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=[*fields, "hwsd_unit", "recovery", "missing_factors"])
        writer.writeheader()
        writer.writerows(rows)
    summary = {"recipe": RECIPE, "year": 2025, **source_ids, "max_native_window_cells": max_cells,
               "supplements": [{"name": p.name, "sha256": tile_hashes[p.name],
                                **(json.loads(p.with_suffix(".json").read_bytes())
                                   if p.with_suffix(".json").is_file() else {})} for p in tiles],
               "sources": sources, "source_errors": errors, "groups": list(records.values()),
               "slope_supplements": slope_records,
               "class1_total": len(rows), "class1_complete": sum(not r["missing_factors"] for r in rows)}
    report_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf8")
    return summary


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--archives", type=Path, required=True)
    cli.add_argument("--cache", type=Path, required=True)
    cli.add_argument("--tiles", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--max-cells", type=int, default=MAX_FLOW_CELLS)
    cli.add_argument("--workers", type=int, default=2)
    args = cli.parse_args()
    summary = restore(args.source, args.archives, args.cache, sorted(args.tiles.glob("*.hgt")),
                      args.output, args.max_cells, args.workers)
    print("Classe 1 complète", summary["class1_complete"], "/", summary["class1_total"])


if __name__ == "__main__":
    main()

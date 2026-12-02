"""Route complete HydroBASINS domains on the native grid with disk-backed D8."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import gzip
import json
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
import rasterio
from filelock import FileLock
from rasterio.features import geometry_mask, rasterize
from rasterio.transform import array_bounds
from rasterio.windows import Window, from_bounds
from pyproj import Transformer
from shapely.geometry import box, mapping
from shapely.ops import transform, unary_union

from .annual_raw import RECIPE, TARGET, write_band
from .historical import sha256
from .hydrology import basin_index, extend_elevation, upstream_ids
from .study_factors import load_study, save_json

SKADI = "https://s3.amazonaws.com/elevation-tiles-prod/skadi"
NODATA = -32768
NO_INDEX = np.iinfo("uint32").max
STAGE_BLOCK = 2700


def tile_names(geometry):
    a, b, c, d = geometry.bounds
    for lat in range(math.floor(b), math.ceil(d)):
        for lon in range(math.floor(a), math.ceil(c)):
            if geometry.intersects(box(lon, lat, lon + 1, lat + 1)):
                yield lat, lon, f"{'N' if lat >= 0 else 'S'}{abs(lat):02}{'E' if lon >= 0 else 'W'}{abs(lon):03}"


def get_tile(cache, name):
    import requests

    cache.mkdir(exist_ok=True, parents=True)
    path = cache / f"{name}.hgt"
    record = path.with_suffix(".json")
    with FileLock(str(path) + ".lock", timeout=300):
        if path.is_file() and record.is_file() and path.stat().st_size == 3601 ** 2 * 2:
            return path
        url = f"{SKADI}/{name[:3]}/{name}.hgt.gz"
        for attempt in range(3):
            try:
                response = requests.get(url, timeout=(15, 90))
                response.raise_for_status()
                raw = gzip.decompress(response.content)
                if len(raw) != 3601 ** 2 * 2:
                    raise ValueError("Le fichier n’est pas une tuile à une seconde d’arc.")
                temporary = path.with_suffix(".tmp")
                temporary.write_bytes(raw)
                temporary.replace(path)
                save_json(record, {"url": url, "sha256": sha256(path)})
                return path
            except (OSError, ValueError, requests.RequestException) as error:
                if attempt == 2:
                    raise ValueError(f"{name}: {error}") from error


def basin_plan(study, basins):
    study_geometry, _, grid, zone = load_study(study)
    return plan_geometry(study_geometry, grid, zone, basins)


def plan_geometry(study_geometry, grid, zone, basins):
    tree, ids, downstream, shapes = basin_index(basins, basins.stat().st_mtime_ns)
    project = Transformer.from_crs(4326, TARGET, always_xy=True).transform
    intersecting = ids[tree.query(study_geometry, predicate="intersects")]
    if not len(intersecting):
        raise ValueError("Aucun bassin HydroBASINS Afrique ne couvre la zone.")
    owner = rasterize([(transform(project, shapes[i]), int(i)) for i in sorted(intersecting)],
                      out_shape=zone.shape, transform=grid["transform"], dtype="int32")
    owner[~zone] = 0
    selected = set(np.unique(owner)) - {0}
    roots, children = [], defaultdict(list)
    for value in sorted(selected):
        target, seen = downstream.get(value, 0), {value}
        while target and target not in selected and target not in seen:
            seen.add(target)
            target = downstream.get(target, 0)
        if target in selected and target != value:
            children[target].append(value)
        else:
            roots.append(value)
    return grid, zone, owner, roots, children, downstream, shapes


def native_window(domain, transform):
    window = from_bounds(*domain.bounds, transform=transform)
    col, row = math.floor(window.col_off), math.floor(window.row_off)
    right = math.ceil(window.col_off + window.width)
    bottom = math.ceil(window.row_off + window.height)
    return Window(col, row, right - col, bottom - row)


def stage_elevation(domain, dem, window, directory, cache):
    source_transform = dem.window_transform(window)
    width, height = int(window.width), int(window.height)
    data = np.memmap(directory / "elevation.i16", dtype="<i2", mode="w+", shape=(height, width))
    used = {}
    errors = {}
    expected = valid = 0
    for row in range(0, height, STAGE_BLOCK):
        for col in range(0, width, STAGE_BLOCK):
            block = Window(col, row, min(STAGE_BLOCK, width - col), min(STAGE_BLOCK, height - row))
            native = rasterio.windows.transform(block, source_transform)
            shape = (int(block.height), int(block.width))
            outline = box(*array_bounds(*shape, native))
            part = domain.intersection(outline)
            if part.is_empty or part.area == 0:
                data[block.toslices()] = NODATA
                continue
            inside = geometry_mask([mapping(part)], shape, native, invert=True)
            expected += int(inside.sum())
            base = Window(window.col_off + col, window.row_off + row, block.width, block.height)
            elevation = dem.read(1, window=base, masked=True, boundless=True, out_dtype="float32").filled(np.nan)
            if np.any(inside & ~np.isfinite(elevation)):
                tiles = []
                for _, _, name in tile_names(part):
                    try:
                        tiles.append(get_tile(cache, name))
                    except ValueError as error:
                        errors[name] = str(error)
                for tile in extend_elevation(elevation, (dem.crs, native), inside, tiles):
                    if not tile["filled_cells"]:
                        continue
                    key = tile["asset"]
                    entry = used.setdefault(key, {"filled_cells": 0, "overlap_cells": 0, "max_block_p95_m": None})
                    entry["filled_cells"] += tile["filled_cells"]
                    entry["overlap_cells"] += tile["overlap_cells"]
                    if tile["p95_abs_difference_m"] is not None:
                        entry["max_block_p95_m"] = max(entry["max_block_p95_m"] or 0,
                                                       tile["p95_abs_difference_m"])
            usable = inside & np.isfinite(elevation)
            vals = elevation[usable]
            if np.any((vals != np.rint(vals)) | (vals <= NODATA) | (vals > 32767)):
                raise ValueError("Le moteur D8 disque exige des altitudes natives entières en mètres.")
            native_data = np.full(shape, NODATA, dtype="<i2")
            native_data[usable] = vals
            data[block.toslices()] = native_data
            valid += len(vals)
        if height >= 20_000:
            print(f"  MNT {min(row + STAGE_BLOCK, height)}/{height} lignes préparées", flush=True)
    data.flush()
    del data
    return source_transform, {"domain_native_cells": expected, "dem_valid_cells": valid,
                              "dem_missing_cells": expected - valid, "supplement_tiles": used,
                              "tile_errors": errors}


def prefetch(study, dem_path, basins, cache):
    _, _, _, roots, _, downstream, shapes = basin_plan(study, basins)
    upstream = upstream_ids(downstream, roots)
    domain = unary_union([shapes[i] for i in sorted(upstream)])
    needed = []
    with rasterio.open(dem_path) as dem:
        extent = box(*dem.bounds)
        for lat, lon, name in tile_names(domain):
            part = domain.intersection(box(lon, lat, lon + 1, lat + 1))
            if part.area == 0 or (cache / f"{name}.hgt").is_file():
                continue
            if extent.covers(part):
                window = from_bounds(*part.bounds, transform=dem.transform)
                values = dem.read(1, window=window, out_shape=(32, 32), masked=True)
                mask = geometry_mask([mapping(part)], (32, 32), dem.window_transform(window) *
                                     rasterio.Affine.scale(window.width / 32, window.height / 32), invert=True)
                if not (np.ma.getmaskarray(values) & mask).any():
                    continue
            needed.append(name)
    print(f"{len(needed)} tuiles MNT complémentaires à mettre en cache", flush=True)
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = {pool.submit(get_tile, cache, name): name for name in needed}
        for index, future in enumerate(as_completed(futures), 1):
            try:
                future.result()
            except ValueError as error:
                print(error, flush=True)
            if index % 20 == 0 or index == len(needed):
                print(f"MNT {index}/{len(needed)} tuiles vérifiées", flush=True)


def route(study, dem_path, basins, cache, output, scratch, engine, cap):
    grid, zone, owner, roots, children, downstream, shapes = basin_plan(study, basins)
    checkpoints = output / "checkpoints" / "d8"
    checkpoints.mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    request = {"study_sha256": sha256(study), "dem_sha256": sha256(dem_path),
               "basins_sha256": sha256(basins), "engine_sha256": sha256(engine), "recipe": RECIPE}
    config = checkpoints / "request.json"
    if config.is_file() and json.loads(config.read_bytes()) != request:
        raise ValueError("Le moteur ou les sources de routage diffèrent du calcul enregistré.")
    save_json(config, request)
    flow = np.full(zone.shape, np.nan, dtype="float32")
    inverse = Transformer.from_crs(TARGET, 4326, always_xy=True)
    records = []
    closure = {}

    def publish():
        destination = output / "flow.tif"
        temporary = destination.with_name("flow.partial.tif")
        write_band(temporary, flow, grid, "flow", 2025, "computed" if np.isfinite(flow).any() else "unavailable")
        temporary.replace(destination)
        save_json(output / "manifest-d8.json", {**request, "domains": records,
                                                 "valid_cells": int(np.isfinite(flow).sum()),
                                                 "zone_cells": int(zone.sum()), "max_window_cells": cap})

    def compute(seed, dem):
        selected = closure.setdefault(seed, upstream_ids(downstream, [seed]))
        checkpoint = checkpoints / f"{seed}.npz"
        detail_path = checkpoint.with_suffix(".json")
        domain = unary_union([shapes[i] for i in sorted(selected)])
        window = native_window(domain, dem.transform)
        width, height = int(window.width), int(window.height)
        record = {"outlet_basin": int(seed), "upstream_basins": len(selected),
                  "domain_bounds_wgs84": list(domain.bounds), "window_cells": width * height}
        if checkpoint.is_file() and detail_path.is_file():
            record = json.loads(detail_path.read_bytes())
            with np.load(checkpoint) as saved:
                flow.ravel()[saved["positions"]] = saved["values"]
            records.append(record)
            return
        if width * height > cap or width * height >= NO_INDEX:
            record["reason"] = "fenetre_native_superieure_a_la_capacite"
        else:
            positions = np.flatnonzero(np.isin(owner.ravel(), list(selected)))
            print(f"D8 {seed}: {len(positions)} cellules cibles, fenêtre native {width * height:,}", flush=True)
            try:
                with TemporaryDirectory(dir=scratch) as directory:
                    folder = Path(directory)
                    native, evidence = stage_elevation(domain, dem, window, folder, cache)
                    record.update(evidence)
                    if evidence["dem_missing_cells"]:
                        raise ValueError("Le MNT ne couvre pas tout le domaine amont.")
                    rows, cols = np.unravel_index(positions, owner.shape)
                    x, y = grid["transform"] * (cols + .5, rows + .5)
                    lon, lat = inverse.transform(x, y)
                    nc, nr = (~native) * (lon, lat)
                    nc, nr = np.floor(nc).astype("int64"), np.floor(nr).astype("int64")
                    inside = (nc >= 0) & (nr >= 0) & (nc < width) & (nr < height)
                    indices = np.where(inside, nr * width + nc, NO_INDEX).astype("<u4")
                    indices.tofile(folder / "targets.i32")
                    process = subprocess.run([str(engine.resolve()), str(folder.resolve()), str(width), str(height)],
                                             capture_output=True, text=True)
                    if process.returncode:
                        raise ValueError(process.stderr.strip() or "Le moteur D8 sur disque a échoué.")
                    samples = np.fromfile(folder / "sampled.i32", dtype="<u4")
                    if len(samples) != len(indices):
                        raise ValueError("Les résultats D8 ne correspondent pas à la grille cible.")
                    values = np.where(samples == NO_INDEX, np.nan, samples).astype("float32")
                    record.update(valid_target_cells=int(np.isfinite(values).sum()),
                                  outlet_balance=process.stdout.strip(), target_cells=len(values))
                with checkpoint.with_suffix(".tmp").open("wb") as stream:
                    np.savez_compressed(stream, positions=positions, values=values)
                checkpoint.with_suffix(".tmp").replace(checkpoint)
                save_json(detail_path, record)
                flow.ravel()[positions] = values
                records.append(record)
                print(f"D8 {seed}: {record['valid_target_cells']} cellules calculées", flush=True)
                publish()
                return
            except (ValueError, OSError, rasterio.errors.RasterioError) as error:
                record["reason"] = str(error)
        records.append(record)
        publish()
        print(f"D8 {seed}: {record['reason']}", flush=True)
        for child in sorted(children[seed]):
            compute(child, dem)

    with rasterio.open(dem_path) as dem:
        sort = lambda seed: sum(1 for i in upstream_ids(downstream, [seed]))
        for seed in sorted(roots, key=sort):
            compute(seed, dem)
    publish()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--dem", type=Path, required=True)
    parser.add_argument("--basins", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--engine", type=Path)
    parser.add_argument("--max-cells", type=int, default=4_200_000_000)
    parser.add_argument("--prefetch-only", action="store_true")
    args = parser.parse_args()
    if args.prefetch_only:
        prefetch(args.study, args.dem, args.basins, args.cache)
    else:
        if not all((args.output, args.scratch, args.engine)):
            parser.error("--output, --scratch et --engine sont nécessaires pour le routage.")
        route(args.study, args.dem, args.basins, args.cache, args.output, args.scratch, args.engine, args.max_cells)


if __name__ == "__main__":
    main()

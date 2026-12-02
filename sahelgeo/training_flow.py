"""Recover point D8 values from complete upstream domains of individual raster cells."""
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
import json

import numpy as np
from pyproj import Transformer
from rasterio.transform import rowcol
from shapely.geometry import box, mapping, shape
from shapely.ops import transform, unary_union

from .annual_raw import RECIPE, TARGET, flow_accumulation, grid_for
from .historical import reference, sha256
from .hydrology import BASINS_ASSET, basin_index


def compute_group(dem, basins, geometry, pixels):
    record = {}
    try:
        grid, _ = grid_for(geometry)
        flow = flow_accumulation(dem, basins, geometry, grid, record)
    except (ValueError, OSError) as error:
        return {}, record.get("domain", {}), str(error)
    values = {}
    for col, row in pixels:
        i, j = rowcol(grid["transform"], (col + .5) * 1000, (row + .5) * 1000)
        if 0 <= i < flow.shape[0] and 0 <= j < flow.shape[1] and np.isfinite(flow[i, j]):
            values[(col, row)] = float(flow[i, j])
    return values, record.get("domain", {}), None


def refine(pixels, archives, cache, output, workers):
    """Group cells only when their intersections with HydroBASINS are identical."""
    from .acquisition import HYDROBASINS, download, verify_basins
    from .annual_raw import MAX_FLOW_CELLS
    import rasterio
    from rasterio.windows import from_bounds
    from .hydrology import upstream_ids

    if not pixels:
        return {}, {"requested_cells": 0, "recovered_cells": 0}
    sources = json.loads(archives.read_text(encoding="utf-8-sig"))
    dem = (archives.parent / sources.get("hydro-dem-30m.tif", sources.get("dem-30m.tif"))).resolve()
    basins = (archives.parent / sources[BASINS_ASSET]).resolve() if BASINS_ASSET in sources else (
        cache / "hydrobasins" / BASINS_ASSET).resolve()
    if BASINS_ASSET not in sources:
        download(f"{HYDROBASINS}/{BASINS_ASSET}", basins, product="HydroBASINS",
                 check_file=verify_basins, online=False)
    index, ids, downstream, lookup = basin_index(basins, basins.stat().st_mtime_ns)
    inverse = Transformer.from_crs(TARGET, 4326, always_xy=True).transform
    boundary = shape(reference()["geometry"])
    inset = boundary.buffer(-1e-9)
    groups = defaultdict(list)
    for col, row in sorted(pixels):
        cell = box(col * 1000, row * 1000, (col + 1) * 1000, (row + 1) * 1000)
        geographic_cell = transform(inverse, cell)
        zone = geographic_cell.intersection(boundary)
        if not boundary.covers(zone):
            zone = geographic_cell.intersection(inset)
        seeds = tuple(sorted(int(ids[i]) for i in index.query(zone, predicate="intersects")))
        groups[(col // 60, row // 60, seeds)].append(((col, row), zone))
    with rasterio.open(dem) as raster:
        dem_extent, native_transform = box(*raster.bounds), raster.transform
    report_path = output / "d8-points.json"
    source_ids = {"dem_sha256": sha256(dem), "basins_sha256": sha256(basins), "recipe": RECIPE}
    previous = json.loads(report_path.read_bytes()) if report_path.is_file() else {}
    cached = {record["group"]: record for record in previous.get("groups", [])
              if all(previous.get(key) == value for key, value in source_ids.items())}
    results, records = {}, []
    jobs = []
    bounds_by_seeds = {}
    for (column, row, seeds), group in groups.items():
        if seeds not in bounds_by_seeds:
            upstream = [lookup[key].bounds for key in upstream_ids(downstream, seeds)]
            bounds_by_seeds[seeds] = (min(x[0] for x in upstream), min(x[1] for x in upstream),
                                      max(x[2] for x in upstream), max(x[3] for x in upstream)) if upstream else None
        bounds = bounds_by_seeds[seeds]
        error = None
        if not bounds or not dem_extent.covers(box(*bounds)):
            error = "emprise_amont_hors_mnt"
        else:
            window = from_bounds(*bounds, transform=native_transform)
            if window.width * window.height > MAX_FLOW_CELLS:
                error = "fenetre_native_au_dela_de_la_capacite"
        cells, geometries = zip(*group)
        identifier = f"{column}-{row}:" + "+".join(map(str, seeds))
        prior = cached.get(identifier, {})
        if prior.get("cells") == [list(cell) for cell in cells]:
            records.append(prior)
            results.update({(col, row): (value, identifier) for col, row, value in prior.get("values", [])})
        elif error:
            records.append({"group": identifier, "error": error, "bounds": bounds, "cells": cells})
        else:
            geometry = mapping(unary_union(geometries))
            jobs.append((identifier, geometry, cells))
    def collect(identifier, cells, result):
        values, domain, error = result
        records.append({"group": identifier, "error": error, "domain": domain, "cells": cells,
                        "recovered_cells": len(values),
                        "values": [[col, row, value] for (col, row), value in values.items()]})
        results.update({pixel: (value, identifier) for pixel, value in values.items()})
    print(f"D8 individuel : {len(jobs)} groupes à calculer, {len(records)} repris ou écartés au précontrôle.",
          flush=True)
    if workers == 1:
        for identifier, geometry, cells in jobs:
            collect(identifier, cells, compute_group(dem, basins, geometry, cells))
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(compute_group, dem, basins, geometry, cells): (identifier, cells)
                       for identifier, geometry, cells in jobs}
            for index, task in enumerate(as_completed(futures), 1):
                collect(*futures[task], task.result())
                if index % 10 == 0 or index == len(jobs):
                    print(f"D8 individuel : {index}/{len(jobs)} groupes traités.", flush=True)
    summary = {"requested_cells": len(pixels), "recovered_cells": len(results),
               "group_failures": dict(Counter(r["error"] for r in records if r["error"])),
               **source_ids}
    report_path.write_text(json.dumps({**summary, "groups": records}, indent=2,
                                      ensure_ascii=False), encoding="utf8")
    return results, summary

"""HydroBASINS upstream domains and D8 contributing-cell counts from elevation."""
from collections import defaultdict
from functools import lru_cache
from heapq import heapify, heappop, heappush
import math

import numpy as np
from scipy.ndimage import binary_erosion
from shapely import from_wkb, union_all
from shapely.strtree import STRtree

OFFSETS = ((0, 1), (1, 1), (1, 0), (1, -1),
           (0, -1), (-1, -1), (-1, 0), (-1, 1))

BASINS_ASSET = 'hybas_af_lev08_v1c.zip'
BASINS_LAYER = 'hybas_af_lev08_v1c.shp'


def extend_elevation(values, native, inside, supplements):
    """Fill holes on the native routing grid with separately documented elevation tiles."""
    import rasterio
    from rasterio.transform import array_bounds
    from rasterio.warp import reproject, Resampling
    from rasterio.windows import from_bounds, Window
    from shapely.geometry import box

    crs, transform = native
    bounds = array_bounds(*values.shape, transform)
    source_evidence = []
    for path in supplements:
        with rasterio.open(path) as source:
            if (source.count != 1 or source.crs != crs or not source.transform.is_rectilinear
                    or any(abs(step - 1 / 3600) > 1e-7 for step in source.res)):
                raise ValueError(f'Tuile MNT complémentaire incompatible : {path.name}.')
            intersection = box(*bounds).intersection(box(*source.bounds))
            if intersection.area == 0:
                continue
            window = from_bounds(*intersection.bounds, transform=transform)
            col = max(0, math.floor(window.col_off))
            row = max(0, math.floor(window.row_off))
            right = min(values.shape[1], math.ceil(window.col_off + window.width))
            bottom = min(values.shape[0], math.ceil(window.row_off + window.height))
            target = values[row:bottom, col:right]
            domain = inside[row:bottom, col:right]
            missing = domain & ~np.isfinite(target)
            if not missing.any():
                continue
            addition = np.full(target.shape, np.nan, dtype='float32')
            reproject(rasterio.band(source, 1), addition,
                      dst_crs=crs, dst_transform=rasterio.windows.transform(
                          Window(col, row, right - col, bottom - row), transform),
                      dst_nodata=np.nan, resampling=Resampling.nearest)
            valid = domain & np.isfinite(addition)
            overlap = valid & ~missing
            differences = np.abs(addition[overlap] - target[overlap])
            take = valid & missing
            source_evidence.append({'asset': path.name, 'filled_cells': int(take.sum()),
                                    'overlap_cells': int(overlap.sum()),
                                    'median_abs_difference_m': float(np.median(differences)) if differences.size else None,
                                    'p95_abs_difference_m': float(np.percentile(differences, 95)) if differences.size else None})
            target[take] = addition[take]
    return source_evidence


def upstream_ids(downstream, seeds):
    """Find all ancestors of the sub-basins intersecting the study area."""
    upstream = defaultdict(list)
    for identifier, outlet in downstream.items():
        if outlet:
            upstream[outlet].append(identifier)
    selected = set(seeds)
    queue = list(seeds)
    while queue:
        for identifier in upstream[queue.pop()]:
            if identifier not in selected:
                selected.add(identifier)
                queue.append(identifier)
    return selected


@lru_cache(maxsize=2)
def basin_index(archive, archive_mtime):
    from pyogrio.raw import read

    path = f'/vsizip/{archive.resolve().as_posix()}/{BASINS_LAYER}'
    meta, _, wkb, fields = read(path, columns=['HYBAS_ID', 'NEXT_DOWN'])
    if meta['crs'] != 'EPSG:4326':
        raise ValueError('HydroBASINS Afrique v1c doit être en WGS84.')
    ids, outlets = (fields[list(meta['fields']).index(field)] for field in ('HYBAS_ID', 'NEXT_DOWN'))
    geometries = from_wkb(wkb)
    return (STRtree(geometries), ids, dict(zip(ids.tolist(), outlets.tolist(), strict=True)),
            dict(zip(ids.tolist(), geometries, strict=True)))


def upstream_domain(archive, zone):
    index, ids, downstream, geometries = basin_index(archive, archive.stat().st_mtime_ns)
    seeds = ids[index.query(zone, predicate="intersects")].tolist()
    if not seeds:
        raise ValueError('Aucun sous-bassin HydroBASINS ne couvre la zone.')
    selected = upstream_ids(downstream, seeds)
    domain = union_all([geometry for identifier, geometry in geometries.items() if identifier in selected])
    if not domain.covers(zone):
        raise ValueError('La zone n’est pas entièrement couverte par le réseau HydroBASINS.')
    return domain, {'reference': 'HydroBASINS Afrique v1c, niveau 8',
                    'intersecting_basin_ids': sorted(seeds),
                    'upstream_basin_count_including_intersections': len(selected),
                    'upstream_bounds_wgs84': list(domain.bounds)}


def upstream_counts(elevation):
    """Fill depressions, route toward steepest descent and accumulate upstream cells.

    The priority-flood parent drains filled flats. Domain edges and NoData-adjacent
    cells drain out of the modeled window. Counts exclude the destination cell.
    """
    valid = np.isfinite(elevation)
    interior = binary_erosion(valid, structure=np.ones((3, 3), dtype=bool))
    height, width = valid.shape
    filled = elevation.ravel().copy()
    parent = np.full(filled.shape, -1, dtype=np.int32)
    seen = (~interior).ravel().copy()
    boundary = np.flatnonzero((valid & ~interior).ravel())
    heap = [(float(filled[index]), int(index)) for index in boundary]
    heapify(heap)
    order = np.empty(np.count_nonzero(valid), dtype=np.int32)
    filled_view = memoryview(filled) if filled.dtype in (np.dtype("float32"), np.dtype("float64")) else filled
    parent_view, seen_view, order_view = map(memoryview, (parent, seen, order))
    linear_offsets = [dr * width + dc for dr, dc in OFFSETS]
    position = 0
    while heap:
        level, index = heappop(heap)
        order_view[position] = index
        position += 1
        row, col = divmod(index, width)
        if 0 < row < height - 1 and 0 < col < width - 1:
            offsets = linear_offsets
        else:
            offsets = [offset for offset, (dr, dc) in zip(linear_offsets, OFFSETS)
                       if 0 <= row + dr < height and 0 <= col + dc < width]
        for offset in offsets:
            neighbor = index + offset
            if not seen_view[neighbor]:
                seen_view[neighbor] = True
                parent_view[neighbor] = index
                filled_view[neighbor] = max(level, filled_view[neighbor])
                heappush(heap, (filled_view[neighbor], neighbor))
    # Only the interior has all eight neighbors. Preserve deterministic ties.
    centers = np.flatnonzero(interior.ravel())
    downstream = parent.copy()
    steepest = np.zeros(centers.size)
    for dr, dc in OFFSETS:
        neighbors = centers + dr * width + dc
        slope = (filled[centers] - filled[neighbors]) / math.hypot(dr, dc)
        better = slope > steepest
        downstream[centers[better]] = neighbors[better]
        steepest[better] = slope[better]
    counts = np.zeros(filled.size, dtype=np.int64)
    counts_view, downstream_view = map(memoryview, (counts, downstream))
    for index in reversed(order_view):
        target = downstream_view[index]
        if target >= 0:
            counts_view[target] += counts_view[index] + 1
    outlets = boundary.size
    if outlets + counts[boundary].sum() != position:
        raise ValueError('Le bilan D8 aux exutoires ne couvre pas toutes les cellules du bassin.')
    return np.where(valid, counts.reshape(valid.shape), np.nan)

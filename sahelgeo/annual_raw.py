"""Local, experimental preparation of the annual predictors. No cloud or legacy inference."""
import argparse
from datetime import date, timedelta
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import rasterio as rio
from rasterio.features import geometry_mask
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import reproject, Resampling, transform_bounds, transform_geom
from rasterio.windows import from_bounds, Window
from pyproj import Transformer
from scipy.ndimage import correlate
from shapely.geometry import box, mapping, shape
from shapely.ops import transform as transform_shape

from .hydrology import BASINS_ASSET, upstream_counts, upstream_domain
from .recipes import GEE_FEATURES

RECIPE = 'agrhymet-niger/3'
NDVI_PERIOD = 'may-oct'
TARGET = 'EPSG:6933'
LULC_YEAR = 2024
LULC_CODES = (1, 2, 4, 5, 7, 8, 9, 11)
MAX_FLOW_CELLS = 40_000_000
LABELS = {
    'ndvi': ('NDVI', '1'), 'cumul': ('Cumul pluviométrique', 'mm'),
    'inten': ('Jours de pluie intense', 'jours'), 'lulc': ('Occupation du sol', 'codes Sentinel-2 Esri/IO'),
    'pop': ('Population', 'personnes/km²'), 'chep': ('Cheptel', 'UBT/km²'),
    'texture': ('Texture du sol', 'classe texturale USDA HWSD'), 'granulo': ('Fragments grossiers', '% volume'),
    'awc': ('Réserve en eau', 'classe AWC HWSD'), 'slope': ('Pente', 'degrés'),
    'flow': ('Accumulation D8', 'cellules amont du MNT natif (~30 m)'),
}


def land_cover_tiles(geometry):
    zone = shape(geometry)
    return [f'{utm}{band}_{LULC_YEAR}0101-{LULC_YEAR}1231.tif'
            for utm in (31, 32, 33) for band, south in (('P', 8), ('Q', 16))
            if zone.intersects(box(utm * 6 - 186, south, utm * 6 - 180, south + 8))]


def ndvi_indices():
    # Even FEWS periods end on the three dekad boundaries each month.
    return range(26, 61, 2)


def requirements(year, geometry=None):
    start = date(year, 5, 1)
    daily = [(start + timedelta(days=day)).strftime('africa_rfe.%Y%m%d.tif')
             for day in range(184)]
    ndvi = [f'wa{year % 100:02}{i:02}.tif' for i in ndvi_indices()]
    soils = ['hwsd12-units.tif', 'hwsd12-components.csv']
    return {'ndvi': ndvi, 'cumul': daily, 'inten': daily,
            'lulc': land_cover_tiles(geometry) if geometry is not None else [],
            'pop': ['landscan-global-2024.tif'],
            'chep': [f'glw4-2020-{kind}.tif' for kind in ('cattle', 'sheep', 'goat')],
            'texture': soils, 'granulo': soils, 'awc': soils,
            'slope': ['dem-30m.tif'], 'flow': ['hydro-dem-30m.tif', BASINS_ASSET]}


def inspect_inputs(files, year, geometry):
    return {key: {'name': LABELS[key][0], 'unit': LABELS[key][1],
                  'recognized': [name for name in names if name in files],
                  'missing': [name for name in names if name not in files]}
            for key, names in requirements(year, geometry).items()}


def grid_for(geometry):
    from .historical import reference

    polygon = shape(geometry)
    if (polygon.is_empty or not polygon.is_valid or polygon.geom_type not in ('Polygon', 'MultiPolygon')
            or not shape(reference()['geometry']).covers(polygon)):
        raise ValueError('Choisissez une zone entièrement dans le périmètre RF Niger.')
    projected = transform_geom('EPSG:4326', TARGET, geometry)
    left, bottom, right, top = shape(projected).bounds
    x, y = math.floor(left / 1000), math.ceil(top / 1000)
    width, height = math.ceil(right / 1000) - x, y - math.floor(bottom / 1000)
    if width * height > 4096:
        raise ValueError('Choisissez une zone plus petite (emprise de 4 096 cellules maximum).')
    grid = {'crs': TARGET, 'transform': from_origin(x * 1000, y * 1000, 1000, 1000),
            'width': width, 'height': height}
    mask = geometry_mask([projected], (height, width), grid['transform'], invert=True)
    if not mask.any():
        raise ValueError('La zone doit contenir au moins un centre de cellule de 1 km.')
    return grid, mask


def source_window(grid, crs, transform, pad=3):
    bounds = rio.transform.array_bounds(grid['height'], grid['width'], grid['transform'])
    window = from_bounds(*transform_bounds(grid['crs'], crs, *bounds), transform)
    col, row = math.floor(window.col_off) - pad, math.floor(window.row_off) - pad
    width = math.ceil(window.col_off + window.width) + pad - col
    height = math.ceil(window.row_off + window.height) + pad - row
    return Window(col, row, width, height)


def read_window(path, grid, pad=3, *, hwsd=False, rainfall=False):
    with rio.open(path, driver='EHdr' if hwsd and path.suffix.lower() == '.bil' else 'GTiff') as src:
        if rainfall and src.dtypes[0] not in ("float32", "float64"):
            raise ValueError(f"{path.name} : pluie brute attendue en millimètres, raster entier refusé.")
        crs = src.crs
        if hwsd and not crs and src.shape == (21600, 43200) and np.allclose(
                list(src.transform)[:6], [1 / 120, 0, -180, 0, -1 / 120, 90], rtol=0, atol=1e-8):
            crs = rio.crs.CRS.from_epsg(4326)
        if src.count != 1 or not crs or not src.transform.is_rectilinear:
            raise ValueError(f'{path.name} : un GeoTIFF monobande géoréférencé est requis.')
        window = source_window(grid, crs, src.transform, pad)
        if window.width * window.height > 12_000_000:
            raise ValueError('Résolution source trop fine pour cette emprise. Réduisez la zone.')
        data = src.read(1, window=window, masked=True, boundless=True).astype('float64').filled(np.nan)
        return data, (crs, src.window_transform(window))


def temporal(paths, grid, ndvi):
    count = total = intense = None
    for path in paths:
        values, source = read_window(path, grid, rainfall=not ndvi)
        if count is None:
            native = source
            total = np.zeros(values.shape)
            count = np.zeros(values.shape, dtype='uint16')
            intense = np.zeros_like(count)
        if (native[0] != source[0] or not np.allclose(native[1], source[1], rtol=0, atol=1e-8)
                or total.shape != values.shape):
            raise ValueError(f'{path.name} : grille différente dans la série.')
        valid = np.isfinite(values) & ((values >= 0) & (values <= 200) if ndvi else values >= 0)
        if ndvi and path.stem.endswith('m'):
            # Interim FEWS images use zero on masked land and 255 as GeoTIFF NoData.
            valid &= values != 0
        count += valid
        total += np.where(valid, values, 0)
        if not ndvi:
            intense += valid & (values > 40)
    if ndvi:
        mean = np.divide(total, count, out=np.full_like(total, np.nan), where=count == len(paths))
        return {'ndvi': (mean - 100) / 100}, native
    complete = count == len(paths)
    return {'cumul': np.where(complete, total, np.nan),
            'inten': np.where(complete, intense, np.nan)}, native


def warp(data, source, grid, resampling, *, missing=np.nan):
    target = np.full((grid['height'], grid['width']), np.nan)
    reproject(data, target, src_crs=source[0], src_transform=source[1], src_nodata=missing,
              dst_crs=grid['crs'], dst_transform=grid['transform'], dst_nodata=np.nan,
              resampling=resampling)
    return target


def aggregate(data, source, grid, operator=Resampling.average):
    coverage = warp(np.isfinite(data).astype('float64'), source, grid, Resampling.average, missing=None)
    if operator == Resampling.mode:
        # Warp class indicators by area. Retain the smallest code in a tie.
        result = np.full(coverage.shape, np.nan)
        best = np.zeros(coverage.shape)
        for code in np.unique(data[np.isfinite(data)]):
            fraction = warp((data == code).astype('float64'), source, grid, Resampling.average, missing=None)
            better = fraction > best + 1e-12
            result[better], best[better] = code, fraction[better]
    else:
        result = warp(data, source, grid, operator)
    return np.where(coverage >= .8, result, np.nan)


def aligned_source(path, grid, key):
    values, native = read_window(path, grid)
    if key == 'pop':
        # A target cell is exactly 1 km². Preserve the summed population count.
        return aggregate(np.where(values >= 0, values, np.nan), native, grid, Resampling.sum)
    return values, native


def slopes(path, grid):
    bounds = rio.transform.array_bounds(grid['height'], grid['width'], grid['transform'])
    left, bottom, right, top = transform_bounds(grid['crs'], 'EPSG:32632', *bounds)
    left, top = math.floor(left / 30) * 30 - 60, math.ceil(top / 30) * 30 + 60
    metric = dict(crs='EPSG:32632', transform=from_origin(left, top, 30, 30),
                  width=math.ceil((right - left) / 30) + 2, height=math.ceil((top - bottom) / 30) + 2)
    if metric['width'] * metric['height'] > 12_000_000:
        raise ValueError('Emprise trop grande pour calculer la pente à 30 m.')
    dem, native = read_window(path, metric)
    values = warp(dem, native, metric, Resampling.bilinear)
    kernel = np.array([[-1, 0, 1], [-2, 0, 2], [-1, 0, 1]]) / 240
    valid = correlate(np.isfinite(values).astype(int), np.ones((3, 3), dtype=int), mode='constant') == 9
    filled = np.nan_to_num(values)
    degrees = np.degrees(np.arctan(np.hypot(correlate(filled, kernel), correlate(filled, kernel.T))))
    return aggregate(np.where(valid, degrees, np.nan), (metric['crs'], metric['transform']), grid)


def flow_accumulation(dem, archive, geometry, grid, record, *, supplements=(), max_cells=MAX_FLOW_CELLS):
    from pyogrio.errors import DataSourceError

    try:
        domain, evidence = upstream_domain(archive, shape(geometry))
    except DataSourceError as error:
        raise ValueError('HydroBASINS Afrique v1c illisible.') from error
    record['domain'] = evidence
    to_equal_area = Transformer.from_crs('EPSG:4326', TARGET, always_xy=True).transform
    evidence['upstream_area_km2'] = transform_shape(to_equal_area, domain).area / 1e6
    with rio.open(dem) as src:
        if src.count != 1 or src.crs != rio.crs.CRS.from_epsg(4326) or not src.transform.is_rectilinear:
            raise ValueError('Le MNT hydrologique doit être monobande sur une grille WGS84.')
        dx, dy = src.res
        if not np.isclose(dx, dy, rtol=1e-3) or not np.isclose(dx, 1 / 3600, rtol=.02):
            raise ValueError('Le MNT hydrologique doit être à environ une seconde d’arc.')
        evidence.update(dem_resolution_degrees=[dx, dy], dem_bounds=list(src.bounds),
                        complete_dem_coverage=False, routing_grid='native_dem')
        if not supplements and not box(*src.bounds).covers(domain):
            raise ValueError('Le MNT hydrologique ne couvre pas les limites du bassin amont.')
        win = from_bounds(*domain.bounds, transform=src.transform)
        col, row = math.floor(win.col_off), math.floor(win.row_off)
        width = math.ceil(win.col_off + win.width) - col
        height = math.ceil(win.row_off + win.height) - row
        evidence['window_pixels'] = width * height
        if width * height > max_cells:
            raise ValueError('Bassin trop grand pour le moteur D8 en mémoire. Un routage sur disque est requis.')
        window = Window(col, row, width, height)
        native = (src.crs, src.window_transform(window))
        inside = geometry_mask([mapping(domain)], (height, width), native[1], invert=True)
        values = src.read(1, window=window, boundless=True, masked=True, out_dtype='float32').filled(np.nan)
    if supplements:
        from .hydrology import extend_elevation
        evidence['supplements'] = extend_elevation(values, native, inside, supplements)
    missing = int(np.count_nonzero(inside & ~np.isfinite(values)))
    evidence.update(upstream_cells=int(inside.sum()), missing_dem_cells=missing,
                    complete_dem_coverage=missing == 0)
    if missing:
        raise ValueError(f'MNT incomplet sur le bassin amont : {missing:,} cellules manquantes.')
    values[~inside] = np.nan
    return warp(upstream_counts(values), native, grid, Resampling.nearest)


def land_cover(paths, grid):
    if not paths:
        raise ValueError('Aucune tuile Sentinel-2 2024 pour cette zone.')
    fine = dict(grid, width=grid['width'] * 100, height=grid['height'] * 100,
                transform=grid['transform'] * rio.Affine.scale(.01))
    mosaic = np.zeros((fine['height'], fine['width']), dtype='uint8')
    for path in paths:
        with rio.open(path, driver='GTiff') as src:
            if src.count != 1 or src.dtypes[0] != 'uint8' or not src.crs or src.res != (10, 10):
                raise ValueError(f'{path.name} : tuile d’occupation du sol 10 m non conforme.')
            with WarpedVRT(src, **fine, nodata=0, resampling=Resampling.nearest) as vrt:
                tile = vrt.read(1)
            unknown = (tile != 0) & ~np.isin(tile, (*LULC_CODES, 10))
            if unknown.any():
                raise ValueError(f'{path.name} : code d’occupation inconnu.')
            valid = np.isin(tile, LULC_CODES)
            mosaic[(mosaic == 0) & valid] = tile[(mosaic == 0) & valid]
    blocks = mosaic.reshape(grid['height'], 100, grid['width'], 100)
    result = np.full((grid['height'], grid['width']), np.nan)
    best = np.zeros(result.shape, dtype='int32')
    for code in LULC_CODES:
        votes = np.count_nonzero(blocks == code, axis=(1, 3))
        better = votes > best
        result[better], best[better] = code, votes[better]
    return np.where(np.count_nonzero(blocks, axis=(1, 3)) >= 8000, result, np.nan)


def soil_factors(paths, grid):
    import csv

    units, native = read_window(paths[0], grid, hwsd=True)
    soil = {}
    attributes = {'texture': ('T_USDA_TEX_CLASS', 1, 13), 'granulo': ('T_GRAVEL', 0, 100),
                  'awc': ('AWC_CLASS', 1, 7)}
    with paths[1].open(encoding='utf-8-sig', newline='') as file:
        header = file.readline()
        file.seek(0)
        for row in csv.DictReader(file, delimiter=';' if ';' in header else ','):
            if not row['MU_GLOBAL']:
                continue
            if row.get('ISSOIL') != '1':
                continue
            key = int(row['MU_GLOBAL'])
            rank = int(row['SEQ'])
            if key in soil and rank == soil[key][0]:
                raise ValueError(f'Composantes HWSD ambiguës pour {key}.')
            if key not in soil or rank < soil[key][0]:
                soil[key] = rank, row
    valid = np.isfinite(units) & (units > 0)
    ids, inverse = np.unique(units[valid], return_inverse=True)
    result = {}
    for key, (attribute, low, high) in attributes.items():
        mapped = []
        for unit in ids:
            row = soil.get(unit, (None, {}))[1]
            value = row.get(attribute, '').strip()
            number = float(value.replace(',', '.')) if value else np.nan
            mapped.append(number if low <= number <= high else np.nan)
        values = np.full(units.shape, np.nan)
        values[valid] = np.array(mapped)[inverse]
        result[key] = warp(values, native, grid, Resampling.nearest)
    return result


def align_temporal(values, native, grid):
    return {name: (warp(value, native, grid, Resampling.nearest) if name == 'inten'
                   else aggregate(value, native, grid)) for name, value in values.items()}


def factor_group(key, paths, grid):
    if key in ('ndvi', 'cumul'):
        values, native = temporal(paths, grid, key == 'ndvi')
        return align_temporal(values, native, grid)
    if key == 'texture':
        return soil_factors(paths, grid)
    if key == 'slope':
        return {key: slopes(paths[0], grid)}
    if key == 'chep':
        parts = [aligned_source(path, grid, key) for path in paths]
        values = [aggregate(np.where(data >= 0, data, np.nan), source, grid) for data, source in parts]
        return {key: .8 * values[0] + .15 * values[1] + .15 * values[2]}
    if key == 'lulc':
        return {key: land_cover(paths, grid)}
    return {key: aligned_source(paths[0], grid, key)}


def write_band(path, values, grid, key, year, status):
    with rio.open(path, 'w', driver='GTiff', count=1, dtype='float32', nodata=np.nan,
                  compress='deflate', **grid) as raster:
        raster.write(values.astype('float32'), 1)
        raster.update_tags(recipe=RECIPE, factor=key, units=LABELS[key][1], analysis_year=str(year),
                           computation_status=status)


def reusable_group(previous, manifest, paths, names, fingerprints, grid, records):
    if not previous or any(manifest["sources_sha256"].get(name) != fingerprints[name] for name in paths):
        return None
    if any(manifest["factors"][name]["calculation_status"] != "computed"
           or not (previous / f"{name}.tif").is_file() for name in names):
        return None
    values = {}
    for name in names:
        with rio.open(previous / f"{name}.tif") as raster:
            tags = raster.tags()
            if (tags.get("recipe") != RECIPE or tags.get("factor") != name
                    or tags.get("analysis_year") != str(manifest["year"])
                    or raster.crs.to_string() != grid["crs"] or raster.transform != grid["transform"]
                    or raster.shape != (grid["height"], grid["width"])):
                return None
            values[name] = raster.read(1)
    for name in names:
        record = records[name]
        record["reused_factor_sha256"] = hashlib.sha256(
            (previous / f"{name}.tif").read_bytes()).hexdigest()
        if "domain" in manifest["factors"][name]:
            record["domain"] = manifest["factors"][name]["domain"]
    return values


def prepare(files, year, geometry, output, progress=lambda *_: None, *, source_hashes=None, previous=None):
    from .historical import MANIFEST

    grid, zone = grid_for(geometry)
    previous_manifest = json.loads((previous / 'manifest.json').read_bytes()) if previous else {}
    if previous and (previous_manifest.get('recipe') != RECIPE or previous_manifest.get('year') != year
                     or not shape(previous_manifest['study_area']).equals(shape(geometry))):
        raise ValueError('La reprise exige la même recette, la même année et la même zone.')
    records = inspect_inputs(files, year, geometry)
    expected = requirements(year, geometry)
    output.mkdir(parents=True, exist_ok=True)
    common = zone.copy()
    artifacts = []
    bands = {}
    fingerprints = {}
    if source_hashes is None:
        source_hashes = {}
    historical_hashes = {source['sha256'] for source in MANIFEST['rasters'].values()}
    groups = ('ndvi', 'cumul', 'lulc', 'pop', 'chep', 'texture', 'slope', 'flow')
    members = {'cumul': ('cumul', 'inten'), 'texture': ('texture', 'granulo', 'awc')}
    for index, key in enumerate(groups):
        progress(round(100 * index / len(groups)), LABELS[key][0])
        if records[key]['missing'] or not expected[key]:
            if not expected[key]:
                records[key]['error'] = 'Aucune source configurée pour cette zone.'
            common[:] = False
            continue
        paths = [files[name] for name in expected[key]]
        try:
            for name, path in zip(expected[key], paths, strict=True):
                if path not in source_hashes:
                    with path.open('rb') as raw:
                        source_hashes[path] = hashlib.file_digest(raw, 'sha256').hexdigest()
                fingerprints[name] = source_hashes[path]
                if fingerprints[name] in historical_hashes:
                    raise ValueError(f'{name} : raster de référence RF interdit comme source brute.')
            values = reusable_group(previous, previous_manifest, expected[key], members.get(key, (key,)),
                                    fingerprints, grid, records)
            if values is None:
                values = ({key: flow_accumulation(*paths, geometry, grid, records[key])}
                          if key == 'flow' else factor_group(key, paths, grid))
        except (ValueError, OSError, KeyError, rio.errors.RasterioError) as exc:
            for name in members.get(key, (key,)):
                records[name]['error'] = (str(exc) if isinstance(exc, ValueError) else
                                          'Source illisible ou non conforme au format attendu.')
            common[:] = False
            continue
        for name, data in values.items():
            data = np.where(zone, data, np.nan)
            valid = np.isfinite(data)
            common &= valid
            bands[name] = data
    empty = np.full(zone.shape, np.nan)
    zone_cells = int(zone.sum())
    for name, record in records.items():
        values = bands.get(name, empty)
        valid = values[np.isfinite(values)]
        record.update(valid_cells=int(valid.size), zone_cells=zone_cells,
                      spatial_coverage_percent=100 * valid.size / zone_cells,
                      calculation_status=('computed' if valid.size else 'unavailable'))
        if valid.size:
            record['min_max'] = [float(valid.min()), float(valid.max())]
        filename = f'{name}.tif'
        write_band(output / filename, values, grid, name, year, record['calculation_status'])
        artifacts.append(filename)
    complete = all(record['valid_cells'] > 0 for record in records.values()) and bool(common.any())
    with rio.open(output / 'predictors.tif', 'w', driver='GTiff', count=len(LABELS),
                  dtype='float32', nodata=np.nan, compress='deflate', **grid) as stack:
        stack.update_tags(recipe=RECIPE, analysis_year=str(year), ndvi_period=NDVI_PERIOD,
                          stack_complete=str(complete).lower())
        for index, feature in enumerate(GEE_FEATURES, 1):
            name = 'awc' if feature == 'Awc' else feature
            stack.write(np.where(common, bands.get(name, empty), np.nan).astype('float32'), index)
            stack.set_band_description(index, feature)
            stack.update_tags(index, units=LABELS[name][1], computation_status=records[name]['calculation_status'])
    artifacts.append('predictors.tif')
    result = {'recipe': RECIPE, 'year': year, 'ndvi_period': NDVI_PERIOD, 'factors': records, 'files': artifacts,
              'zone_cells': int(zone.sum()), 'common_land_cells': int(common.sum()),
              'feature_order': GEE_FEATURES, 'stack_complete': complete,
              'sources_sha256': fingerprints, 'grid': {**grid, 'transform': list(grid['transform'])[:6]},
              'classification': 'en attente de validation pour cette recette'}
    (output / 'manifest.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
    result['files'] = [*artifacts, 'manifest.json']
    progress(100, 'Préparation terminée')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--year', type=int, required=True, choices=range(2012, 2101))
    parser.add_argument('--zone', type=Path, required=True)
    parser.add_argument('--inputs', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--ndvi-period', choices=(NDVI_PERIOD,), default=NDVI_PERIOD)
    args = parser.parse_args()
    raw = json.loads(args.zone.read_text(encoding='utf-8-sig'))
    geometry = raw.get('geometry', raw)
    names = set().union(*requirements(args.year, geometry).values())
    files = {name: args.inputs / name for name in names if (args.inputs / name).is_file()}
    if args.output.exists():
        parser.error('Choisir un dossier de sortie inédit.')
    result = prepare(files, args.year, geometry, args.output, lambda p, n: print(p, n, flush=True))
    print('Facteurs produits :', len(result['files']) - 1)


if __name__ == '__main__':
    main()






"""Resumable seasonal jobs for the revised AGRHYMET recipe."""
import argparse
from contextlib import ExitStack
from datetime import date, timedelta
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import shutil
from zipfile import BadZipFile, ZipFile

from filelock import FileLock
import numpy as np
import rasterio as rio
from rasterio.features import geometry_mask
from rasterio.transform import from_origin
from rasterio.warp import transform_geom
from rasterio.windows import Window, transform as window_transform
from shapely.geometry import mapping, shape
from shapely.ops import unary_union

from . import acquisition, annual_raw, rf_contract
from .annual_checks import document_methods
from .experimental_map import create_map
from .historical import sha256
from .hydrology import BASINS_ASSET, upstream_ids
from .revised_annual import GROUPS, SPECIAL, load_reference, validated_ls
from .study_factors import save_json
from .study_flow import plan_geometry
from .study_revision import aligned_cover, ordered_classes, reclassify_awc
from .topography90 import VERSION as LS_VERSION, compute

FEATURES = rf_contract.FEATURES
RECIPE = rf_contract.RECIPE
BLOCK = 48
RASTER_OPTIONS = dict(driver="GTiff", dtype="float32", nodata=np.nan, compress="deflate",
                      tiled=True, blockxsize=64, blockysize=64, BIGTIFF="IF_SAFER")


def season_ready(year, today=None):
    if year < 2012 or year > 2100:
        raise ValueError("Année hors plage du catalogue FEWS.")
    if (today or date.today()) <= date(year, 10, 31):
        raise ValueError("La saison du 1er mai au 31 octobre de cette année n’est pas terminée.")


def cached_seasons(cache, archives=None):
    """List complete local archive inventories. The worker verifies their contents."""
    spec = json.loads(archives.read_text(encoding="utf-8-sig")) if archives else {}
    local = archives.parent / spec["ndvi_dir"] if "ndvi_dir" in spec else None
    years = []
    for rain in sorted((cache / "rfe2").glob("[0-9][0-9][0-9][0-9]")):
        year = int(rain.name)
        try:
            season_ready(year)
        except ValueError:
            continue
        start = date(year, 5, 1)
        daily = [(start + timedelta(days=i)).strftime("africa_rfe.%Y%m%d.tif") for i in range(184)]
        composites = [f"wa{year % 100:02}{index:02}" for index in annual_raw.ndvi_indices()]
        folder = cache / "fews-ndvi" / rain.name
        ndvi_available = all((folder / (name + ".zip")).is_file() or
                             (local is not None and (local / (name + ".tif")).is_file())
                             for name in composites)
        rain_available = all((rain / (name + ".zip")).is_file()
                             or (rain / "binary" / name).with_suffix(".binary.json").is_file()
                             for name in daily)
        if ndvi_available and rain_available:
            years.append(year)
    return years


def inventory(geometry, year, cache, archives, config):
    """Inspect local availability. Acquisition verifies contents before processing."""
    expected = annual_raw.requirements(year, geometry)
    paths = json.loads(archives.read_text(encoding="utf-8-sig")) if archives and archives.is_file() else {}
    archive = {name: (archives.parent / value).resolve() for name, value in paths.items()}
    fews = cache / "fews-ndvi" / str(year)
    rain = cache / "rfe2" / str(year)

    def cached(path, record=None):
        return path.is_file() and (record or path.with_suffix(".json")).is_file()

    def direct(name, group):
        path = archive.get(name)
        if path is None and group in archive:
            path = archive[group] / name
        return path is not None and path.is_file()

    ndvi_count, rain_count, provisional = 0, 0, []
    for name in expected["ndvi"]:
        path = fews / (Path(name).stem + ".zip")
        if direct(name, "ndvi_dir") or cached(path):
            ndvi_count += 1
        marker = (fews / name).with_suffix(".tif.json")
        interim = fews / (Path(name).stem + "m.tif.json")
        if cached(path) and interim.is_file() and not marker.is_file():
            provisional.append(name)
        elif cached(path) and interim.is_file():
            data = json.loads(interim.read_bytes())
            ordinary = json.loads(marker.read_bytes())
            if data.get("archive_sha256") == json.loads(path.with_suffix(".json").read_bytes()).get("sha256") != ordinary.get("archive_sha256"):
                provisional.append(name)
    for name in expected["cumul"]:
        binary = rain / "binary" / name
        if direct(name, "rfe_dir") or cached(rain / (name + ".zip")) or cached(binary, binary.with_suffix(".binary.json")):
            rain_count += 1

    reference, cover, cover_proof = load_reference(config)
    study = json.loads((reference / "manifest.json").read_bytes())
    inside = shape(study["study_area"]).covers(shape(geometry))
    spec = json.loads(config.read_text(encoding="utf-8-sig"))
    warnings = []
    for name, label in (("landscan-global-2024.tif", "Population LandScan 2024"),
                        ("hwsd12-units.tif", "Grille pédologique HWSD"),
                        ("hwsd12-components.csv", "Table pédologique HWSD"),
                        ("dem-30m.tif", "MNT de pente")):
        if not direct(name, ""):
            warnings.append(label + " absent des archives du serveur.")
    if not cover.is_file() or not cover_proof.is_file():
        warnings.append("Occupation du sol CILSS ou preuve de nomenclature absente.")
    if not inside and (not spec.get("engine") or not (config.parent / spec["engine"]).is_file()):
        warnings.append("Zone hors référence LS90. L’exécutable D8 doit être configuré pour cette zone.")
    return {"season_in_cache": ndvi_count == 18 and rain_count == 184,
            "ndvi_local": ndvi_count, "ndvi_expected": 18, "rain_local": rain_count, "rain_expected": 184,
            "provisional": provisional, "inside_static_ls": inside, "warnings": warnings,
            "availability": "Inventaire local indicatif. L’acquisition vérifie l’intégrité et la couverture."}


def geometry_and_grid(raw):
    if raw.get("type") == "FeatureCollection":
        geometries = [shape(feature["geometry"]) for feature in raw["features"]]
        if not geometries or any(g.geom_type not in ("Polygon", "MultiPolygon") or not g.is_valid
                                 for g in geometries):
            raise ValueError("La collection doit contenir des polygones valides.")
        raw = mapping(unary_union(geometries))
    elif raw.get("type") == "Feature":
        raw = raw["geometry"]
    polygon = shape(raw)
    if polygon.is_empty or polygon.geom_type not in ("Polygon", "MultiPolygon") or not polygon.is_valid:
        raise ValueError("Fournir une géométrie Polygon ou MultiPolygon WGS84 valide.")
    minx, miny, maxx, maxy = polygon.bounds
    if not (-180 <= minx < maxx <= 180 and -86 <= miny < maxy <= 86 and maxx-minx < 180):
        raise ValueError("Emprise hors des limites de la grille EPSG:6933.")
    projected = transform_geom("EPSG:4326", annual_raw.TARGET, mapping(polygon))
    left, bottom, right, top = shape(projected).bounds
    x0, y1 = math.floor(left/1000), math.ceil(top/1000)
    width, height = math.ceil(right/1000)-x0, y1-math.floor(bottom/1000)
    grid = dict(crs=annual_raw.TARGET, width=width, height=height,
                transform=from_origin(x0*1000, y1*1000, 1000, 1000))
    return mapping(polygon), projected, grid


@lru_cache(maxsize=1024)
def digest_version(path, size, mtime_ns):
    return sha256(path)


def fingerprint(path):
    stat = path.stat()
    return digest_version(path.resolve(), stat.st_size, stat.st_mtime_ns)


def windows(grid):
    for row in range(0, grid["height"], BLOCK):
        for col in range(0, grid["width"], BLOCK):
            yield Window(col,row,min(BLOCK,grid["width"]-col),min(BLOCK,grid["height"]-row))


def subgrid(grid, window):
    return {**grid,"transform":window_transform(window,grid["transform"]),
            "width":int(window.width),"height":int(window.height)}


def atomic_npz(path, **arrays):
    tmp = path.with_suffix(".partial")
    with tmp.open("wb") as stream:
        np.savez_compressed(stream, **arrays)
    tmp.replace(path)


def hydro_layer(geometry, projected, grid, reference, config, files, cache, checkpoints, online, update):
    ref = json.loads((reference/"manifest.json").read_bytes())
    if shape(ref["study_area"]).covers(shape(geometry)):
        # Static derived cache. validated_ls checks the checksum and original coverage.
        return validated_ls(reference, grid)
    spec = json.loads(config.read_text(encoding="utf-8-sig"))
    if "engine" not in spec:
        raise ValueError("Zone hors support LS90 : configurer le moteur D8 pour router ses bassins amont.")
    engine = (config.parent/spec["engine"]).resolve()
    if not engine.is_file() or spec.get("engine_sha256") != fingerprint(engine):
        raise ValueError("Moteur D8 90 m absent ou différent de l’exécutable validé.")
    if BASINS_ASSET not in files or "hydro-dem-30m.tif" not in files:
        raise ValueError("HydroBASINS Afrique ou MNT hydrologique absent pour cette zone.")
    zone = geometry_mask([projected],(grid["height"],grid["width"]),grid["transform"],invert=True)
    _, _, owner, roots, _, downstream, shapes = plan_geometry(shape(geometry),grid,zone,files[BASINS_ASSET])
    if np.any(zone & (owner == 0)):
        raise ValueError("HydroBASINS ne couvre pas tous les centres de cette zone.")
    folder = checkpoints/"ls90"
    folder.mkdir(exist_ok=True)
    result = np.full(zone.shape,np.nan,dtype="float32")
    assigned = np.zeros(zone.size,dtype=bool)
    domains = []
    with rio.open(files["hydro-dem-30m.tif"]) as dem:
        for seed in sorted(roots):
            selected = upstream_ids(downstream,[seed])
            indices = np.flatnonzero(np.isin(owner.ravel(),list(selected)))
            path = folder/f"{seed}.npz"
            detail = path.with_suffix(".json")
            if path.is_file() and detail.is_file():
                with np.load(path) as saved:
                    np.testing.assert_array_equal(saved["positions"],indices)
                    values = saved["ls"]
                record = json.loads(detail.read_bytes())
                for tile, info in record["tile_provenance"].items():
                    if fingerprint(cache/"skadi-1arcsec"/tile) != info["sha256"]:
                        raise ValueError(f"Tuile modifiée depuis la reprise LS : {tile}.")
            else:
                update(52, f"Routage LS90 : domaine amont {seed}")
                domain = unary_union([shapes[key] for key in sorted(selected)])
                _, _, values, record = compute(seed,domain,indices,grid,dem,cache/"skadi-1arcsec",folder,engine,
                                               online=online)
                record["tile_provenance"] = {}
                for name in record["tile_fill"]:
                    tile = cache/"skadi-1arcsec"/name
                    info = json.loads(tile.with_suffix(".json").read_bytes())
                    if fingerprint(tile) != info["sha256"]:
                        raise ValueError(f"Tuile MNT altérée : {name}.")
                    record["tile_provenance"][name] = info
                atomic_npz(path,positions=indices,ls=values)
                save_json(detail,record)
            if assigned[indices].any():
                raise ValueError("Des cellules appartiennent à plusieurs fermetures amont.")
            assigned[indices] = True
            result.ravel()[indices] = values
            domains.append(record)
    if not np.array_equal(assigned,zone.ravel()):
        raise ValueError("Le plan de routage amont est incomplet.")
    return result,dict(routing="domaines amont complets",resolution_m=90,version=LS_VERSION,
                       engine_sha256=fingerprint(engine),domains=domains)


def validated_static_slope(reference, baseline, grid, dem, cache, revised):
    """Reuse the national, gap-filled slope only with its full static provenance."""
    original = json.loads((baseline / "manifest-facteurs.json").read_bytes())
    slope = reference / "slope.tif"
    proof = revised["factors"]["slope"]
    supplementary = proof["supplementary_elevation"]
    dem_sha = fingerprint(dem)
    if (fingerprint(baseline / "manifest.json") != revised["baseline_manifest_sha256"]
            or original["study_sha256"] != revised["study_sha256"]
            or original["sources_sha256"]["dem-30m.tif"] != dem_sha
            or proof["period"] != {"type": "static"}
            or original["factors"]["slope"] != proof):
        raise ValueError("La provenance de la pente statique ne correspond pas à la référence.")
    for name, tile in supplementary["tile_provenance"].items():
        if fingerprint(cache / "skadi-1arcsec" / name) != tile["sha256"]:
            raise ValueError(f"Tuile de complément MNT modifiée : {name}.")
    digest = fingerprint(slope)
    with ZipFile(reference / "carte-experimentale/facteurs-agrhymet.zip") as archive:
        if (json.loads(archive.read("manifest.json")) != revised
                or hashlib.sha256(archive.read("slope.tif")).hexdigest() != digest
                or fingerprint(baseline / "slope.tif") != digest):
            raise ValueError("Empreinte de la pente nationale non reconnue.")
    with rio.open(slope) as ds:
        if (ds.crs.to_string() != grid["crs"] or ds.transform != grid["transform"]
                or ds.shape != (grid["height"], grid["width"])):
            raise ValueError("La pente statique ne partage pas la grille nationale.")
        values = ds.read(1, masked=True).filled(np.nan)
    if np.isfinite(values).sum() != proof["valid_cells"]:
        raise ValueError("Le masque de pente statique ne correspond pas à sa provenance.")
    return values, {"asset": slope.name, "sha256": digest, "dem_sha256": dem_sha,
                    "study_sha256": revised["study_sha256"], "type": "statique",
                    "supplementary_elevation": supplementary}


def get_sources(year, geometry, cache, archives, online, update, outside):
    requested = annual_raw.requirements(year,geometry)
    requested["lulc"] = []
    if not outside:
        requested["flow"] = []
    files, provenance, errors = acquisition.acquire(
        year,cache,archives,geometry=geometry,online=online,expected=requested,
        progress=lambda percent,msg: update(min(percent,50),msg))
    for key in requested["ndvi"]:
        if key not in files:
            continue
        path = files[key]
        with rio.open(path) as ds:
            valid = (ds.count==1 and ds.dtypes[0]=="uint8" and ds.crs.to_epsg()==4326
                     and all(abs(x-.003619)<.000005 for x in ds.res))
        if not valid:
            errors[key] = "Grille ou encodage FEWS incompatible."
            files.pop(key)
            provenance.pop(key,None)
    for key in requested["chep"]:
        if key not in files:
            continue
        with rio.open(files[key]) as ds:
            valid = (ds.units[0] or "").lower() in ("head/km2","head/km²")
        if not valid:
            errors[key] = "Unité GLW4 différente de têtes/km²."
            files.pop(key)
            provenance.pop(key,None)
    for key,path in files.items():
        record = provenance[key]
        record["sha256"] = fingerprint(path)
        if path.suffix.lower()==".bil":
            record["header_sha256"] = fingerprint(path.with_suffix(".hdr"))
    return requested,files,provenance,errors


def prepare_seasons(requested, files, grid, update, groups=("ndvi", "cumul")):
    """Accumulate each native series once, keeping the original per-tile warp."""
    seasons = {}
    for group in groups:
        paths = [files[name] for name in requested[group] if name in files]
        if not paths or len(paths) != len(requested[group]):
            continue
        with rio.open(paths[0]) as src:
            window = annual_raw.source_window(grid, src.crs, src.transform)
        if window.width * window.height > 12_000_000:
            continue
        update(53, f"Agrégation de {len(paths)} rasters {group} sur la grille native")
        seasons[group] = annual_raw.temporal(paths, grid, group == "ndvi")
    return seasons


def seasonal_tile(season, grid):
    values, (crs, affine) = season
    window = annual_raw.source_window(grid, crs, affine)
    height, width = next(iter(values.values())).shape
    if (window.col_off < 0 or window.row_off < 0 or window.col_off + window.width > width
            or window.row_off + window.height > height):
        return None
    subset = {key: array[window.toslices()] for key, array in values.items()}
    return annual_raw.align_temporal(subset, (crs, window_transform(window, affine)), grid)


def calculate_tile(zone, grid, requested, files, cover, ls, slope=None, seasons=None):
    values = {"ls":ls}
    if slope is not None:
        values["slope"] = slope
    for group in GROUPS:
        if group in values:
            continue
        if seasons and group in seasons:
            aligned = seasonal_tile(seasons[group], grid)
            if aligned is not None:
                values.update(aligned)
                continue
        if all(name in files for name in requested[group]):
            values.update(annual_raw.factor_group(group,[files[key] for key in requested[group]],grid))
    if "awc" in values:
        _, classes = reclassify_awc(values["awc"])
        values["awc"] = np.where(classes > 0, classes, np.nan)
    if cover is not None:
        values["lulc"] = aligned_cover(cover,grid,zone)
    return np.stack([np.where(zone,values.get(key.lower(),np.nan),np.nan) for key in FEATURES]).astype("float32")


def snapshot_token(snapshot):
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()[:24]


def previous_rain_checkpoints(output, requested, snapshot, current_ls):
    """A completed partial run can retain all bands except the newly available rain."""
    manifest = output / "manifest.json"
    if not manifest.is_file():
        return None
    old = json.loads(manifest.read_bytes())
    if old.get("status") != "factors_incomplete" or old.get("recipe") != RECIPE:
        return None
    old_sources = dict(old["source_provenance"])
    if old_sources.pop("ls90_statique", None) != current_ls:
        return None
    sources = snapshot["inputs"]
    new = set(sources) - set(old_sources)
    if (not new or not new.issubset(requested["cumul"])
            or not all(name in sources for name in requested["cumul"])
            or any(sources.get(name) != record for name, record in old_sources.items())
            or any(old["factors"][key]["valid_cells"] for key in ("cumul", "inten"))):
        return None
    token = snapshot_token({**snapshot, "inputs": old_sources})
    previous = output / "checkpoints" / token / ("avec-ls" if current_ls else "sans-ls")
    return previous if previous.is_dir() else None


def complete_rain_tile(previous, zone, local, seasons, requested, files):
    with np.load(previous) as cached:
        values = cached["values"]
    indexes = {name: FEATURES.index(name) for name in ("cumul", "inten")}
    if (values.shape != (len(FEATURES), *zone.shape)
            or any(np.isfinite(values[index]).any() for index in indexes.values())):
        raise ValueError("Point de reprise pluviométrique non reconnu.")
    rain = seasonal_tile(seasons["cumul"], local) if "cumul" in seasons else None
    if rain is None:
        rain = annual_raw.factor_group("cumul", [files[key] for key in requested["cumul"]], local)
    for key, index in indexes.items():
        values[index] = np.where(zone, rain[key], np.nan)
    return values


def write_products(output, checkpoints, geometry, projected, grid, requested, files, cover, ls, year, update, slope=None, previous=None):
    names = [key.lower() for key in FEATURES]
    raster_names = names + ["predictors","indice-vegetation","classes-vegetation"]
    profile = {**grid,**RASTER_OPTIONS}
    records = {key:{"valid_cells":0,"min":math.inf,"max":-math.inf} for key in names}
    common_count = zone_count = restored = completed_rain = total_blocks = 0
    tiles = list(windows(grid))
    seasons = None
    with ExitStack() as writers:
        datasets = {}
        for name in raster_names:
            options = {**profile,"count":len(FEATURES) if name=="predictors" else 1}
            if name=="classes-vegetation":
                options.update(dtype="uint8",nodata=0)
            raster = writers.enter_context(rio.open(output/f"{name}.partial.tif","w",**options))
            raster.update_tags(recipe=RECIPE,analysis_year=str(year),ndvi_period=annual_raw.NDVI_PERIOD)
            datasets[name] = raster
        stack = datasets["predictors"]
        for i,feature in enumerate(rf_contract.schema(),1):
            stack.set_band_description(i,feature["name"])
            stack.update_tags(i,unit=feature["unit"],definition=feature["definition"])
            datasets[feature["name"].lower()].update_tags(unit=feature["unit"],definition=feature["definition"])
        for index,window in enumerate(tiles,1):
            local = subgrid(grid,window)
            zone = geometry_mask([projected],(local["height"],local["width"]),local["transform"],invert=True)
            path = checkpoints/f"block-{int(window.row_off)}-{int(window.col_off)}.npz"
            if not zone.any():
                values = np.full((len(names),*zone.shape),np.nan,dtype="float32")
            elif path.is_file():
                with np.load(path) as cached:
                    values = cached["values"]
                restored += 1
            else:
                if seasons is None:
                    groups = ("cumul",) if previous is not None else ("ndvi", "cumul")
                    seasons = prepare_seasons(requested, files, grid, update, groups) if len(tiles) > 4 else {}
                older = previous / path.name if previous is not None else None
                if older is not None and older.is_file():
                    values = complete_rain_tile(older, zone, local, seasons, requested, files)
                    completed_rain += 1
                else:
                    local_ls = ls[window.toslices()] if ls is not None else np.nan
                    local_slope = slope[window.toslices()] if slope is not None else None
                    values = calculate_tile(zone,local,requested,files,cover,local_ls,local_slope,seasons)
                atomic_npz(path,values=values)
            if zone.any():
                total_blocks += 1
            common = np.isfinite(values).all(0)
            common_count += int(common.sum())
            zone_count += int(zone.sum())
            stack.write(np.where(common,values,np.nan),window=window)
            for name,data in zip(names,values,strict=True):
                datasets[name].write(data,1,window=window)
                finite = data[np.isfinite(data)]
                if finite.size:
                    row=records[name]
                    row["valid_cells"] += int(finite.size)
                    row["min"] = min(row["min"],float(finite.min()))
                    row["max"] = max(row["max"],float(finite.max()))
            ndvi,lulc = values[0],values[FEATURES.index("lulc")]
            vegetation = np.where(np.isfinite(lulc)&(ndvi>=-.03)&(ndvi<=1),
                                  6-ordered_classes(ndvi,np.array([.15,.30,.45,.65],dtype="float32"))+lulc,np.nan)
            datasets["indice-vegetation"].write(vegetation.astype("float32"),1,window=window)
            datasets["classes-vegetation"].write(ordered_classes(vegetation,[2,4,6,8]),1,window=window)
            if zone.any() or index==len(tiles):
                update(55 + round(30*index/len(tiles)),f"Bloc {index}/{len(tiles)} · {restored} repris · {completed_rain} complétés en pluie")
    if not zone_count:
        raise ValueError("Aucun centre de cellule de 1 km dans la zone.")
    for name in raster_names:
        (output/f"{name}.partial.tif").replace(output/f"{name}.tif")
    return records,zone_count,common_count,total_blocks,restored,completed_rain


def run(raw,year,output,cache,*,config,archives=None,model=None,online=True,progress=lambda *_:None,resume=False):
    season_ready(year)
    geometry,projected,grid = geometry_and_grid(raw)
    output.mkdir(parents=True,exist_ok=resume)
    if shutil.disk_usage(output).free < grid["width"]*grid["height"]*120:
        raise ValueError("Espace disque insuffisant pour la pile, les facteurs et leurs points de reprise.")
    with FileLock(str(output/"job.lock"),timeout=0), (output/"execution.log").open("a",encoding="utf8") as log:
        def update(percent,message):
            print(f"{percent:3d} % {message}",file=log,flush=True)
            progress(percent,message)
        request = {"geometry":json.loads(json.dumps(geometry)),"year":year,"recipe":RECIPE,
                   "config_sha256":fingerprint(config)}
        stamp = output/"request.json"
        if stamp.exists() and json.loads(stamp.read_bytes()) != request:
            raise ValueError("La reprise exige la même zone, année et configuration.")
        save_json(stamp,request)
        try:
            return execute(geometry,projected,grid,year,output,cache,config,archives,model,online,update)
        except Exception as error:
            update(100,f"Analyse interrompue : {error}")
            raise


def execute(geometry,projected,grid,year,output,cache,config,archives,model,online,update):
    reference,cover,cover_proof = load_reference(config)
    revised = json.loads((reference/"manifest.json").read_bytes())
    reference_geometry = revised["study_area"]
    original_study = shape(reference_geometry).equals(shape(geometry))
    outside = not shape(reference_geometry).covers(shape(geometry))
    update(1,"Vérification des archives et du cache")
    requested,files,provenance,errors = get_sources(year,geometry,cache,archives,online,update,outside)
    try:
        proof = json.loads(cover_proof.read_bytes())
        digest = fingerprint(cover)
        if digest!=proof["archive_sha256"]:
            raise ValueError("Archive CILSS différente de la légende attestée.")
        provenance["occupation_cilss"] = {"asset":cover.name,"sha256":digest,"year":proof["source_year"]}
    except (OSError,ValueError,KeyError) as error:
        cover = None
        errors["lulc"] = str(error)
    spec = json.loads(config.read_text(encoding="utf-8-sig"))
    slope = None
    if original_study and "slope_baseline" in spec and "dem-30m.tif" in files:
        update(51, "Contrôle de la pente statique nationale et de ses tuiles MNT")
        try:
            baseline = (config.parent / spec["slope_baseline"]).resolve()
            slope, provenance["pente_statique"] = validated_static_slope(
                reference, baseline, grid, files["dem-30m.tif"], cache, revised)
        except (OSError, ValueError, KeyError, BadZipFile) as error:
            errors["reference_pente"] = f"Recalcul depuis le MNT d’archive : {error}"
    snapshot = {"inputs":dict(provenance),"engine":spec.get("engine_sha256"),"ls_version":LS_VERSION,
                "reference_sha256":fingerprint(reference/"ls.tif") if not outside else None}
    token = snapshot_token(snapshot)
    root = output/"checkpoints"/token
    root.mkdir(parents=True,exist_ok=True)
    try:
        ls,provenance["ls90_statique"] = hydro_layer(geometry,projected,grid,reference,config,files,cache,root,online,update)
    except (OSError,ValueError,KeyError,BadZipFile) as error:
        ls = None
        errors["ls"] = str(error)
    # A previously missing topographic source must never make a NoData checkpoint reusable.
    blocks = root/("avec-ls" if ls is not None else "sans-ls")
    blocks.mkdir(exist_ok=True)
    previous = previous_rain_checkpoints(output, requested, snapshot, provenance.get("ls90_statique"))
    summary,total,complete,used,reused,completed_rain = write_products(
        output,blocks,geometry,projected,grid,requested,files,cover,ls,year,update,slope,previous)
    records = annual_raw.inspect_inputs(files,year,geometry)
    result = {"factors":records,"year":year,"source_provenance":provenance}
    document_methods(result)
    records["ls"] = records.pop("flow")
    for name, (label, _) in SPECIAL.items():
        records[name]["name"] = label
    records["lulc"].update(period={"type":"static"},source_dataset="Archive CILSS, millésime non attesté")
    records["ls"].update(period={"type":"static"},source_dataset="LS90, MNT et domaines HydroBASINS")
    for feature in rf_contract.schema():
        name = feature["name"].lower()
        record = records[name]
        row = summary[name]
        record.update(unit=feature["unit"],method=feature["definition"],zone_cells=total,valid_cells=row["valid_cells"])
        if row["valid_cells"]:
            record["min_max"] = [row["min"],row["max"]]
        else:
            record["error"] = errors.get(name,"Source absente ou hors couverture.")
    for name,key in (("lulc","occupation_cilss"),("ls","ls90_statique")):
        records[name]["input_coverage"] = {"available":int(key in provenance),"expected":1}
    result.update(recipe=RECIPE,ndvi_period=annual_raw.NDVI_PERIOD,study_area=geometry,
                  grid={**grid,"transform":list(grid["transform"])[:6]},zone_cells=total,common_land_cells=complete,
                  feature_order=FEATURES,feature_contract=rf_contract.schema(),stack_complete=bool(complete),
                  source_errors=errors,blocks=used,blocks_resumed=reused,blocks_rain_completed=completed_rain,
                  rf_inference_executed=False,operational_publication=False)
    if original_study:
        result.update(original_study=revised["original_study"], study_sha256=revised["study_sha256"],
                      study_area_km2=revised["study_area_km2"])
    update(88,"Contrôle scientifique de la pile et du RF")
    compatible=False
    reason="Sources incomplètes ou absence de cellules communes aux onze facteurs."
    if complete:
        try:
            rf_contract.verify(model,result,output/"predictors.tif")
            compatible=True
            reason="Carte expérimentale — validation terrain incomplète."
        except (ValueError,OSError,KeyError,TypeError) as error:
            reason=str(error)
    result.update(status="blocked_compatibility" if complete else "factors_incomplete",classification=reason,
                  rf_compatibility={"compatible":compatible,"reason":reason,"training_year":2025,
                                    "transfer_validation":"non validée"},
                  stack_sha256=sha256(output/"predictors.tif"))
    save_json(output/"rf-compatibility.json",result["rf_compatibility"])
    save_json(output/"manifest.json",result)
    if compatible:
        update(91,"Inférence expérimentale par blocs")
        # A distinct staging directory keeps published outputs out of interrupted attempts.
        from tempfile import TemporaryDirectory
        with TemporaryDirectory(dir=output) as staging:
            map_dir=Path(staging)/"map"
            create_map(model,output,map_dir,transfer=True)
            for artifact in map_dir.iterdir():
                artifact.replace(output/artifact.name)
        result.update(status="complete",rf_inference_executed=True)
    map_files = {"prediction.tif", "statistics.csv", "statistics.json", "metadata.json", "report.pdf",
                 "preview.png", "nodata.png"}
    result["files"] = sorted(path.name for path in output.iterdir() if path.is_file()
                             and path.suffix in (".json",".log",".tif",".csv",".pdf",".png")
                             and path.name!="request.json" and (compatible or path.name not in map_files))
    save_json(output/"manifest.json",result)
    update(100,reason)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year",type=int,required=True)
    for key in ("zone","output","cache","config"):
        parser.add_argument(f"--{key}",type=Path,required=True)
    for key in ("archives","model"):
        parser.add_argument(f"--{key}",type=Path)
    parser.add_argument("--offline",action="store_true")
    parser.add_argument("--resume",action="store_true")
    args=parser.parse_args()
    run(json.loads(args.zone.read_text(encoding="utf-8-sig")),args.year,args.output,args.cache,
        config=args.config,archives=args.archives,model=args.model,online=not args.offline,
        progress=print,resume=args.resume)


if __name__=="__main__":
    main()




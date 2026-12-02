"""Resolve server-side archives and retrieve daily RFE 2.0 and FEWS NDVI."""
import gzip
import json
import os
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import numpy as np
import rasterio
import requests
from filelock import FileLock, Timeout

from .annual_raw import requirements
from .historical import sha256
from .hydrology import BASINS_ASSET, BASINS_LAYER

RFE = "https://ftp.cpc.ncep.noaa.gov/fews/fewsdata/africa/rfe2/geotiff"
RFE_BINARY = "https://ftp.cpc.ncep.noaa.gov/fews/fewsdata/africa/rfe2/bin"
RFE_BINARY_DOC = "https://ftp.cpc.ncep.noaa.gov/fews/fewsdata/africa/rfe2/RFE_readme.txt"
RFE_SHAPE = (801, 751)
# Use the same GeoTIFF keys and float32-derived affine as the NOAA archive.
RFE_CRS_WKT = ('GEOGCS["Unknown datum based upon the Authalic Sphere",'
               'DATUM["Not_specified_based_on_Authalic_Sphere",'
               'SPHEROID["Sphere",6371000,0,AUTHORITY["EPSG","7035"]],AUTHORITY["EPSG","6035"]],'
               'PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433,AUTHORITY["EPSG","9122"]],'
               'AXIS["Latitude",NORTH],AXIS["Longitude",EAST],AUTHORITY["EPSG","4035"]]')
RFE_TRANSFORM = rasterio.transform.from_origin(-20.049999237060547, 40.04999923706055,
                                               0.10000000149011612, 0.10000000149011612)
GLW = "https://digital-atlas.s3.amazonaws.com/cdh/data/glw4-2020/cog"
HYDROBASINS = "https://data.hydrosheds.org/file/hydrobasins/standard"
FEWS = ("https://edcintl.cr.usgs.gov/downloads/sciweb1/shared/fews/web/africa/west/"
        "pentadal/eviirs/ndvi/temporallysmoothedndvi/downloads/pentadal")
TIFF = {b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"}
MAX_BYTES = 150 * 1024 * 1024


def verify(path, resolution=.05):
    with path.open("rb") as stream:
        if stream.read(4) not in TIFF:
            raise ValueError("Signature GeoTIFF absente")
    with rasterio.open(path) as src:
        if (src.count != 1 or src.crs != rasterio.crs.CRS.from_epsg(4326)
                or src.dtypes[0] not in ("float32", "float64") or src.width < 1 or src.height < 1
                or any(abs(step - resolution) > 1e-6 for step in src.res)):
            raise ValueError(f"GeoTIFF flottant WGS84 attendu à {resolution:g}°")
        src.read(1, window=rasterio.windows.Window(src.width - 1, src.height - 1, 1, 1))


def verify_basins(path):
    try:
        with ZipFile(path) as archive:
            stem = BASINS_LAYER.removesuffix('.shp')
            if not {stem + ext for ext in ('.shp', '.shx', '.dbf', '.prj')} <= set(archive.namelist()):
                raise ValueError("Composants du shapefile HydroBASINS manquants")
            if archive.testzip() is not None:
                raise ValueError("Archive HydroBASINS corrompue")
    except BadZipFile as error:
        raise ValueError("Archive HydroBASINS illisible") from error


def fetch_ndvi(name, folder, online):
    def verify_ndvi(candidate):
        with rasterio.open(candidate) as src:
            if (src.count != 1 or src.dtypes[0] != "uint8"
                    or src.crs != rasterio.crs.CRS.from_epsg(4326)
                    or any(abs(step - .003619) > .000005 for step in src.res)):
                raise ValueError("Grille ou encodage du NDVI FEWS inattendu")

    provisional = Path(name).stem + "m.tif"
    return fetch_raster_zip(name, folder / (Path(name).stem + ".zip"), online, FEWS,
                            "FEWS NDVI", verify_ndvi, provisional=provisional)


def verify_rfe(candidate):
    with rasterio.open(candidate) as src:
        if (src.count != 1 or src.dtypes[0] != "float32" or src.shape != (801, 751)
                or src.crs is None or src.crs.to_epsg() != 4035
                or any(abs(step - .1) > 1e-6 for step in src.res)
                or abs(src.bounds.left + 20.05) > 1e-5 or abs(src.bounds.top - 40.05) > 1e-5
                or src.scales != (1.0,) or src.offsets != (0.0,)):
            raise ValueError("Grille native ou encodage du RFE 2.0 inattendu")


def read_rfe_binary(path):
    expected = RFE_SHAPE[0] * RFE_SHAPE[1] * 4
    with gzip.open(path, "rb") as stream:
        raw = stream.read(expected + 1)
    if len(raw) != expected:
        raise ValueError("Taille inattendue du binaire NOAA RFE 2.0.")
    # The official binary is big-endian with rows ordered south to north.
    values = np.frombuffer(raw, dtype=">f4").reshape(RFE_SHAPE)[::-1]
    if not np.isfinite(values).all() or np.any((values < 0) & (values != -999)) or not np.any(values >= 0):
        raise ValueError("Valeurs inattendues dans le binaire NOAA RFE 2.0.")
    return values


def fetch_rfe_binary(name, folder, online, geotiff_error=None):
    day = name.split(".")[1]
    archive = folder / f"all_products.bin.{day}.gz"
    source = download(f"{RFE_BINARY}/{archive.name}", archive, online=online,
                      product="NOAA RFE 2.0 binaire", check_file=read_rfe_binary)
    target = folder / name
    marker = target.with_suffix(".binary.json")
    with FileLock(str(target) + ".lock", timeout=180):
        saved = json.loads(marker.read_bytes()) if marker.is_file() else {}
        if (target.is_file() and saved.get("url") == source["url"] and
                saved.get("binary_sha256") == source["sha256"] and saved.get("sha256") == sha256(target)):
            verify_rfe(target)
            return name, target, saved, None
        temporary = target.with_suffix(".partial.tif")
        values = read_rfe_binary(archive)
        with rasterio.open(temporary, "w", driver="GTiff", count=1, dtype="float32", nodata=-999,
                           height=RFE_SHAPE[0], width=RFE_SHAPE[1], crs=rasterio.crs.CRS.from_wkt(RFE_CRS_WKT),
                           transform=RFE_TRANSFORM,
                           compress="deflate") as raster:
            raster.write(values.astype("float32"), 1)
            raster.update_tags(source=source["url"], source_date=day, unit="mm")
        verify_rfe(temporary)
        temporary.replace(target)
        saved = {"url": source["url"], "asset": target.name, "binary_asset": archive.name,
                 "binary_sha256": source["sha256"], "sha256": sha256(target), "documentation": RFE_BINARY_DOC,
                 "format": "NOAA RFE 2.0 binaire quotidien converti sans rééchantillonnage",
                 "conversion": "float32 big-endian, 751 × 801, inversion sud-nord, NoData −999"}
        if geotiff_error:
            saved["geotiff_initial_error"] = geotiff_error
        pending = marker.with_suffix(".tmp")
        pending.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf8")
        pending.replace(marker)
    return name, target, saved, None


def fetch_rfe_day(name, folder, online):
    alternate = folder / "binary"
    if (alternate / name).with_suffix(".binary.json").is_file():
        try:
            return fetch_rfe_binary(name, alternate, online)
        except (OSError, ValueError, KeyError, Timeout, rasterio.errors.RasterioError):
            pass
    archive = folder / (name + ".zip")
    result = fetch_raster_zip(name, archive, online, RFE, "NOAA RFE 2.0", verify_rfe)
    if result[1] is not None:
        return result
    try:
        return fetch_rfe_binary(name, alternate, online, geotiff_error=result[3])
    except (OSError, ValueError, KeyError, Timeout, rasterio.errors.RasterioError) as error:
        return name, None, None, f"{result[3]} · Archive binaire : {error}"


def fetch_raster_zip(name, archive, online, endpoint, product, verify_raster, *, provisional=None):
    """Cache the provider ZIP and its named raster with separate digests."""
    url = f"{endpoint}/{archive.name}"

    def raster_member(bundle):
        if name in bundle.namelist():
            return name
        if provisional and provisional in bundle.namelist():
            return provisional
        raise ValueError(f"Raster attendu absent de l’archive : {name}")

    def check_zip(candidate):
        with ZipFile(candidate) as bundle:
            member = bundle.getinfo(raster_member(bundle))
            if member.file_size > MAX_BYTES or bundle.testzip() is not None:
                raise ValueError("Archive raster invalide ou trop grande")

    try:
        source = download(url, archive, online=online, product=product, check_file=check_zip)
        with ZipFile(archive) as bundle:
            asset = raster_member(bundle)
        if online and asset == provisional and time.time() - archive.stat().st_mtime > 86400:
            try:
                source = download(url, archive, online=True, product=product, check_file=check_zip, refresh=True)
            except (ValueError, Timeout):
                if sha256(archive) != source["sha256"]:
                    raise
            else:
                with ZipFile(archive) as bundle:
                    asset = raster_member(bundle)
        path = archive.with_name(asset)
        record = path.with_suffix(".extracted.json" if archive.stem == name else ".tif.json")
        with FileLock(str(path) + ".lock", timeout=180):
            digest = source["sha256"]
            cached = json.loads(record.read_bytes()) if record.is_file() else {}
            if not (path.is_file() and cached.get("archive_sha256") == digest
                    and cached.get("sha256") == sha256(path)):
                part = path.with_suffix(".tif.part")
                with ZipFile(archive) as bundle, bundle.open(asset) as src, part.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                verify_raster(part)
                os.replace(part, path)
                cached = {"archive_sha256": digest, "sha256": sha256(path), "url": url, "asset": asset}
                if provisional:
                    cached["edition"] = "provisoire_masquée" if asset == provisional else "corrigée"
                record.write_text(json.dumps(cached), encoding="utf8")
        return name, path, cached, None
    except (OSError, ValueError, KeyError, BadZipFile, Timeout, rasterio.errors.RasterioError) as error:
        return name, None, None, f"{name} : {error}"


def download(url, target, *, resolution=.05, product, check_file=None, online=True, refresh=False):
    target.parent.mkdir(parents=True, exist_ok=True)
    record = target.with_suffix(".json")
    part = target.with_suffix(".partial")
    validator = target.with_suffix(".etag")
    with FileLock(str(target) + ".lock", timeout=180):
        if target.is_file() and record.is_file():
            try:
                cached = json.loads(record.read_text(encoding="utf8"))
            except (OSError, ValueError):
                cached = {}
            if cached.get("url") == url and cached.get("sha256") == sha256(target) and not refresh:
                return cached
        if not online:
            raise ValueError(f"{product} absent du cache vérifié : {target.name}")
        for attempt in range(3):
            try:
                offset = part.stat().st_size if part.exists() and validator.exists() else 0
                headers = {"Accept-Encoding": "identity"}
                if offset:
                    headers.update({"Range": f"bytes={offset}-", "If-Range": validator.read_text()})
                with requests.get(url, stream=True, timeout=(8, 30), headers=headers) as response:
                    if response.status_code == 416 and offset:
                        part.unlink(missing_ok=True)
                        validator.unlink(missing_ok=True)
                        continue
                    response.raise_for_status()
                    etag = response.headers.get("ETag", "")
                    if response.status_code == 206:
                        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                        if (not offset or not match or int(match[1]) != offset
                                or int(match[2]) + 1 != int(match[3])
                                or etag != validator.read_text()):
                            part.unlink(missing_ok=True)
                            validator.unlink(missing_ok=True)
                            raise ValueError("Réponse partielle incohérente")
                        size = int(match[3])
                    else:
                        offset = 0
                        size = int(response.headers.get("Content-Length", "0"))
                    if size > MAX_BYTES:
                        raise ValueError("Fichier au-delà de la taille autorisée")
                    # A strong validator is required before appending across attempts.
                    validator.unlink(missing_ok=True)
                    with part.open("ab" if offset else "wb") as stream:
                        if etag.startswith('"') and etag.endswith('"'):
                            validator.write_text(etag, encoding="ascii")
                        count = offset
                        for chunk in response.iter_content(256 * 1024):
                            count += len(chunk)
                            if count > MAX_BYTES:
                                raise ValueError("Fichier au-delà de la taille autorisée")
                            stream.write(chunk)
                    if size and count != size:
                        raise ValueError("Téléchargement incomplet")
                if check_file:
                    check_file(part)
                else:
                    verify(part, resolution)
                metadata = {"url": url, "sha256": sha256(part), "etag": etag, "bytes": count}
                os.replace(part, target)
                temporary = record.with_suffix(".json.tmp")
                temporary.write_text(json.dumps(metadata), encoding="utf8")
                os.replace(temporary, record)
                validator.unlink(missing_ok=True)
                return metadata
            except (requests.RequestException, ValueError, OSError, rasterio.errors.RasterioError) as error:
                if isinstance(error, requests.HTTPError) and error.response.status_code in (403, 404, 429):
                    raise ValueError(f"{product} HTTP {error.response.status_code} pour {target.name}") from error
                if attempt == 2:
                    raise ValueError(f"{product} inaccessible pour {target.name} : {error}") from error
                time.sleep(2 ** attempt)
        raise ValueError(f"Téléchargement {product} incomplet : {target.name}")


def acquire(year, cache, archives=None, *, geometry=None, online=True, progress=lambda *_: None,
            expected=None):
    expected = requirements(year, geometry) if expected is None else expected
    files, provenance = {}, {}
    archive_paths = {}
    if archives:
        for pattern, value in json.loads(archives.read_text(encoding="utf-8-sig")).items():
            archive_paths[pattern] = (archives.parent / value).resolve()
    errors = {}
    for name in sorted(set().union(*expected.values())):
        local = archive_paths.get(name)
        if name == "hydro-dem-30m.tif" and local is None:
            local = archive_paths.get("dem-30m.tif")
        family = next((folder for key, folder in (("cumul", "rfe_dir"), ("ndvi", "ndvi_dir"),
                                                   ("lulc", "lulc_dir")) if name in expected[key]), None)
        if local is None and family in archive_paths:
            local = archive_paths[family] / name
        if local and local.is_file():
            if name in expected["cumul"] or name in expected["chep"]:
                try:
                    if name in expected["cumul"]:
                        verify_rfe(local)
                    else:
                        verify(local, 1 / 12)
                except (OSError, ValueError, rasterio.errors.RasterioError) as error:
                    errors[f"archive:{name}"] = str(error)
                    continue
            files[name] = local
            provenance[name] = {"origin": "archive_serveur", "asset": local.name}
    if any(BASINS_ASSET in names for names in expected.values()) and BASINS_ASSET not in files:
        progress(2, "Acquisition HydroBASINS Afrique niveau 8")
        target = cache / "hydrobasins" / BASINS_ASSET
        try:
            provenance[BASINS_ASSET] = download(f"{HYDROBASINS}/{BASINS_ASSET}", target,
                                               product="HydroBASINS", check_file=verify_basins, online=online)
            files[BASINS_ASSET] = target
        except ValueError as error:
            errors["HydroBASINS"] = str(error)
    for name in expected["chep"]:
        if name in files:
            continue
        progress(2, f"Acquisition GLW4 {name}")
        target = cache / "glw4-2020" / name
        try:
            provenance[name] = download(f"{GLW}/{name}", target, resolution=1 / 12,
                                        product="GLW4", online=online)
            files[name] = target
        except ValueError as error:
            errors[f"GLW4:{name}"] = str(error)
    missing_rfe = [name for name in reversed(expected["cumul"]) if name not in files]
    if missing_rfe:
        def fetch_rfe(name):
            return fetch_rfe_day(name, cache / "rfe2" / str(year), online)

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = pool.map(fetch_rfe, missing_rfe)
            for index, (name, path, source, error) in enumerate(results, 1):
                progress(2 + round(index * 47 / len(missing_rfe)), f"Acquisition RFE {name}")
                if error:
                    errors[f"RFE:{name}"] = error
                else:
                    files[name], provenance[name] = path, source
    missing_ndvi = [name for name in expected["ndvi"] if name not in files]
    if missing_ndvi:
        progress(50, f"Acquisition de {len(missing_ndvi)} composites NDVI FEWS")
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = pool.map(lambda name: fetch_ndvi(name, cache / "fews-ndvi" / str(year), online), missing_ndvi)
            for name, path, source, error in results:
                if error:
                    errors[f"FEWS:{name}"] = error
                else:
                    files[name], provenance[name] = path, source
    return files, provenance, errors



"""Prepare the revised AGRHYMET predictors for a requested season and sector."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import numpy as np
import rasterio as rio
from rasterio.windows import Window

from . import acquisition, annual_raw
from .annual_checks import document_methods
from .experimental_map import create_map
from .historical import sha256, zone_geometry
from .recipes import REVISED_STUDY_FEATURES as FEATURES, REVISED_STUDY_RECIPE as RECIPE
from .study_factors import save_json
from .study_revision import aligned_cover, ordered_classes, reclassify_awc, write_layer

GROUPS = {
    "ndvi": ("ndvi",), "cumul": ("cumul", "inten"), "pop": ("pop",), "chep": ("chep",),
    "texture": ("texture", "granulo", "awc"), "slope": ("slope",),
}
SPECIAL = {
    "lulc": ("Occupation du sol", "strate AGRHYMET CILSS 1–5"),
    "awc": ("Réserve en eau", "classe 1 élevée, 2 moyenne, 3 faible"),
    "ls": ("Facteur topographique LS", "1"),
}


def load_reference(config):
    spec = json.loads(config.read_text(encoding="utf-8-sig"))
    path = lambda name: (config.parent / spec[name]).resolve()
    reference = path("reference")
    return reference, path("cover"), path("cover_evidence")


def validated_ls(reference, grid):
    """Read a subwindow from the integrity-checked static study LS on the same grid."""
    topography = reference / "ls.tif"
    with ZipFile(reference / "carte-experimentale/facteurs-agrhymet.zip") as archive:
        header = json.loads(archive.read("manifest.json"))
        hydro = json.loads(archive.read("manifest-ls90.json"))
        digest = hashlib.sha256(archive.read("ls.tif")).hexdigest()
    if (header["recipe"] != RECIPE or header["study_sha256"] != hydro["study_sha256"]
            or hydro["resolution_m"] != 90 or sha256(topography) != digest):
        raise ValueError("La référence LS90 n’est pas compatible avec la recette ou son empreinte.")
    target = grid["transform"]
    with rio.open(topography) as ds:
        col, row = (~ds.transform) * (target.c, target.f)
        if (ds.crs.to_string() != grid["crs"] or ds.res != (1000, 1000)
                or abs(round(col)-col) > 1e-9 or abs(round(row)-row) > 1e-9):
            raise ValueError("La référence LS90 ne correspond pas à la grille de 1 km.")
        window = Window(round(col), round(row), grid["width"], grid["height"])
        values = ds.read(1, window=window, boundless=True, masked=True).filled(np.nan)
    return values, {"asset": topography.name, "sha256": digest, "resolution_m": 90,
                    "routing": "référence statique validée, découpe alignée",
                    "study_sha256": header["study_sha256"]}


def run(raw, year, output, cache, *, config, archives=None, model=None, online=True, progress=lambda *_: None):
    if not 2012 <= year <= 2100:
        raise ValueError("Année hors plage de la recette annuelle.")
    geometry, _ = zone_geometry(raw)
    grid, zone = annual_raw.grid_for(geometry)
    output.mkdir(parents=True, exist_ok=False)
    with (output / "execution.log").open("w", encoding="utf8") as log:
        def update(percent, message):
            print(f"{percent:3d} % {message}", file=log, flush=True)
            progress(percent, message)
        try:
            return prepare(geometry, year, output, cache, grid, zone, config, archives, model, online, update)
        except Exception as error:
            update(100, f"Exécution interrompue : {error}")
            raise


def prepare(geometry, year, output, cache, grid, zone, config, archives, model, online, update):
    reference, cover, cover_evidence = load_reference(config)
    requested = annual_raw.requirements(year, geometry)
    requested.update(lulc=[], flow=[])
    update(1, "Recherche des sources de la recette révisée")
    files, provenance, errors = acquisition.acquire(
        year, cache, archives, geometry=geometry, online=online, expected=requested,
        progress=lambda percent, message: update(min(percent, 53), message))
    provenance = {name: {**data, "sha256": sha256(files[name])} for name, data in provenance.items()}
    records = annual_raw.inspect_inputs(files, year, geometry)
    result = {"year": year, "factors": records, "source_provenance": provenance}
    document_methods(result)
    records["ls"] = records.pop("flow")
    values = {}
    for index, (group, names) in enumerate(GROUPS.items()):
        update(56 + 4 * index, records[group]["name"])
        try:
            missing = [name for name in requested[group] if name not in files]
            if missing:
                raise ValueError(f"Sources manquantes : {len(missing)} ({', '.join(missing[:4])}).")
            values.update(annual_raw.factor_group(group, [files[key] for key in requested[group]], grid))
        except (OSError, ValueError) as error:
            for name in names:
                records[name]["error"] = str(error)
    if "awc" in values:
        _, classes = reclassify_awc(values["awc"])
        values["awc"] = np.where(classes, classes, np.nan)
    try:
        proof = json.loads(cover_evidence.read_bytes())
        digest = sha256(cover)
        if proof["archive_sha256"] != digest:
            raise ValueError("L’empreinte de l’archive CILSS ne correspond pas à la légende contrôlée.")
        values["lulc"] = aligned_cover(cover, grid, zone)
        provenance["occupation_cilss"] = {"asset": cover.name, "sha256": digest, "year": proof["source_year"]}
    except (OSError, ValueError) as error:
        records["lulc"]["error"] = str(error)
    try:
        values["ls"], provenance["ls90_statique"] = validated_ls(reference, grid)
    except (OSError, ValueError, KeyError, BadZipFile) as error:
        records["ls"]["error"] = str(error)
    for key, (name, unit) in SPECIAL.items():
        records[key].update(name=name, unit=unit)
    records["lulc"].update(source_dataset="Archive CILSS cinq strates, millésime non attesté",
                           recognized=[cover.name] if "lulc" in values else [],
                           missing=[] if "lulc" in values else [cover.name], period={"type": "static"},
                           input_coverage={"expected": 1, "available": int("lulc" in values)},
                           method="Plus proche voisin à 1 km. Codes 1–5 ; code 0 masqué.",
                           agrhymet={"status": "adaptation", "detail": "Strates documentées, date de la source inconnue."})
    records["awc"].update(method="Jointure HWSD puis classes nominales 100–150, 50 à moins de 100, moins de 50.",
                          agrhymet={"status": "adaptation", "detail": "Diapositive 47 : groupes de codes 1/2/3, 4/5 et 6/7."})
    records["ls"].update(source_dataset="LS90 statique validé sur la zone d’étude originale",
                         recognized=["ls.tif"] if "ls" in values else [],
                         missing=[] if "ls" in values else ["ls.tif"],
                         input_coverage={"expected": 1, "available": int("ls" in values)},
                         method="Découpe alignée sans recalcul. NoData au-delà du support validé.",
                         agrhymet={"status": "adaptation", "detail": "Fac90 et pente90 selon la formule en degrés de la diapositive 74."})
    profile = {**grid, "driver": "GTiff", "compress": "deflate"}
    zone_cells = int(zone.sum())
    arrays = []
    for feature in FEATURES:
        key = feature.lower()
        data = np.where(zone, values.get(key, np.nan), np.nan).astype("float32")
        finite = np.isfinite(data)
        record = records[key]
        record.update(zone_cells=zone_cells, valid_cells=int(finite.sum()),
                      calculation_status="computed" if finite.any() else "unavailable")
        if finite.any():
            record["min_max"] = [float(data[finite].min()), float(data[finite].max())]
        elif "error" not in record:
            record["error"] = "La source ne couvre aucune cellule de la zone demandée."
        write_layer(output / f"{key}.tif", data, profile, record["unit"], year=year)
        arrays.append(data)
    ndvi = arrays[FEATURES.index("ndvi")]
    strata = arrays[FEATURES.index("lulc")]
    valid_vegetation = np.isfinite(strata) & (ndvi >= -.03) & (ndvi <= 1)
    ndvi_class = 6 - ordered_classes(ndvi, np.array([.15, .30, .45, .65], dtype="float32"))
    vegetation = np.where(valid_vegetation, ndvi_class + strata, np.nan).astype("float32")
    write_layer(output / "indice-vegetation.tif", vegetation, profile, "somme des classes", year=year)
    write_layer(output / "classes-vegetation.tif", ordered_classes(vegetation, [2,4,6,8]),
                profile, "classes 1–5", year=year, nodata=0)
    common = np.isfinite(arrays).all(axis=0)
    with rio.open(output / "predictors.tif", "w", **profile, count=len(FEATURES),
                  dtype="float32", nodata=np.nan) as stack:
        stack.update_tags(recipe=RECIPE, analysis_year=str(year), ndvi_period=annual_raw.NDVI_PERIOD)
        for index, (key, values) in enumerate(zip(FEATURES, arrays, strict=True), 1):
            stack.write(np.where(common, values, np.nan), index)
            stack.set_band_description(index, key)
            stack.update_tags(index, unit=records[key.lower()]["unit"])
    update(88, "Contrôle de la pile et de la compatibilité du modèle")
    digest = sha256(output / "predictors.tif")
    compatible, reason = model_compatibility(model, year, digest, bool(common.any()))
    compatibility = {"compatible": compatible, "reason": reason, "requested_year": year, "stack_sha256": digest}
    result.update(recipe=RECIPE, ndvi_period=annual_raw.NDVI_PERIOD, study_area=geometry,
                  grid={**grid, "transform": list(grid["transform"])[:6]}, source_errors=errors,
                  zone_cells=zone_cells, common_land_cells=int(common.sum()), feature_order=FEATURES,
                  stack_complete=bool(common.any()), rf_compatibility=compatibility, rf_inference_executed=False,
                  operational_publication=False, classification=reason,
                  status="blocked_compatibility" if common.any() else "factors_incomplete")
    save_json(output / "rf-compatibility.json", compatibility)
    save_json(output / "manifest.json", result)
    if compatible:
        # create_map checks the artifact hashes again before prediction.
        products = output / "map"
        create_map(model, output, products)
        for file in products.iterdir():
            file.replace(output / file.name)
        products.rmdir()
        result.update(rf_inference_executed=True, status="complete")
    result["files"] = sorted(file.name for file in output.iterdir() if file.is_file())
    save_json(output / "manifest.json", result)
    update(100, reason)
    return result


def model_compatibility(model, year, digest, complete):
    if not complete:
        return False, "Facteurs incomplets : aucune cellule ne possède les onze prédicteurs."
    if model is None:
        return False, "Aucun modèle RF compatible configuré."
    try:
        report = json.loads((model / "validation-rf.json").read_bytes())
        if report["recipe"] != RECIPE or report["features"] != FEATURES:
            return False, "Recette ou ordre des variables incompatibles avec le RF."
        if report["training_year"] != year:
            return False, f"Modèle RF {report['training_year']} incompatible avec la saison {year}."
        if report["stack_sha256"] != digest:
            return False, "L’empreinte de la pile de cette zone ne figure pas dans le rapport du RF."
        if (report["status"] != "exploratory_hybrid" or report["class_order"] != [1,2,3,4,5]
                or sha256(model / "rf-hybride-classe1.joblib") != report["model_sha256"]):
            return False, "Le modèle RF ou son empreinte ne correspond pas au rapport."
    except (OSError, ValueError, KeyError, TypeError):
        return False, "Rapport ou fichier du modèle RF incomplet ou illisible."
    return True, "Carte expérimentale — validation terrain incomplète."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", required=True, type=int)
    for name in ("zone","output","cache","config"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    for name in ("archives","model"):
        parser.add_argument(f"--{name}", type=Path)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    run(json.loads(args.zone.read_text(encoding="utf-8-sig")), args.year, args.output, args.cache,
        config=args.config, archives=args.archives, model=args.model, online=not args.offline,
        progress=print)


if __name__ == "__main__":
    main()


"""Reconcile two AGRHYMET map-label exports and evaluate against reserved field observations."""
import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
from shutil import copy2
from xml.etree import ElementTree

import numpy as np
import rasterio
from pyogrio import read_dataframe, read_info
from pyproj import Transformer
from scipy.spatial import cKDTree

from .annual_raw import NDVI_PERIOD, RECIPE, TARGET
from .historical import sha256
from .recipes import GEE_FEATURES
from .training import BLOCK_SIZE_M, CLASSES, prepare_coordinates, read_runs, sample_factors

DJIBO = "Data_djibo.csv"
STRATIFIED = "Dataset_Stratifie_Final_Sahel.csv"
FIELD = "Base_de_donnée_F.csv"
MAP_YEAR = 2025
FIELD_YEAR = 2026
BUFFER_M = 20_000
COLUMNS = ["id", "longitude", "latitude", "class", "source", "source_row", "label_type", "date",
           "date_status", "label_period", "factor_year", "grndtruth", "grndtruth_status", "pixel_x",
           "pixel_y", "block", "pixel_duplicate", "map_pixel_conflict", "terrain_disagreement",
           "complete_factors", "flow_domain", "status", *GEE_FEATURES]


def read_table(path, delimiter=";"):
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        text = path.read_text(encoding="cp1252")
    reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
    return list(reader), reader.fieldnames


def coordinates(row, x, y):
    return tuple(float(row[key].replace(",", ".")) for key in (x, y))


def lineage(path):
    return [{"date": node.get("Date"), "operation": node.text}
            for node in ElementTree.parse(path).iter("Process")]


def map_rows(source, gps_path, vector, label_map, label_lineage):
    map_history = lineage(label_lineage)
    if not any("Indice_vegetation_Cilss_reclass_2025" in (step["operation"] or "") for step in map_history):
        raise ValueError("La trace ne rattache pas la carte à l’indice de végétation 2025.")
    gps, _ = read_table(gps_path)
    timestamps = defaultdict(set)
    for row in gps:
        key = (*coordinates(row, "LONG", "LAT"), row["Name"].lstrip("0"))
        timestamps[key].add(row["DateTimeS"])

    vector_info = read_info(vector)
    if vector_info["crs"] != "EPSG:4326":
        raise ValueError("Le shapefile Djibo doit attester WGS 84.")
    shape_rows = read_dataframe(vector, read_geometry=False).to_dict("records")
    records = []
    audit = {}
    for name, x, y, key in ((DJIBO, "LONG", "LAT", "Classified"),
                            (STRATIFIED, "longitude", "latitude", "classification")):
        path = source / name
        rows, fields = read_table(path)
        audit[name] = {"sha256": sha256(path), "variables": fields,
                       "missing": {field: sum(not (r[field] or "").strip() for r in rows) for field in fields}}
        subset = []
        for index, row in enumerate(rows, 1):
            lon, lat = coordinates(row, x, y)
            label = int(row[key])
            if label not in CLASSES or not (-180 <= lon <= 180 and -90 <= lat <= 90):
                raise ValueError(f"Ligne hors domaine : {path.name}:{index + 1}")
            record = {"id": f"{path.stem}:{index:04d}", "longitude": lon, "latitude": lat, "class": label,
                      "source": name, "source_row": index + 1, "label_type": "cartographique",
                      "label_period": "Carte multicritère avec indice de végétation 2025",
                      "factor_year": MAP_YEAR, "date_status": "date_individuelle_absente"}
            if name == DJIBO:
                linked = shape_rows[int(row["FID"])]
                if not (np.allclose((lon, lat), (linked["LONG"], linked["LAT"]), rtol=0, atol=5e-7)
                        and linked["Classified"] == linked["Classifiel"] == label):
                    raise ValueError(f"Jointure Djibo incompatible à la ligne {index + 1}.")
                record["grndtruth"] = linked["GrndTruth"]
                record["grndtruth_status"] = ("discordance_origine_non_attestee" if linked["GrndTruth"] != label
                                             else "concorde_avec_la_carte")
                candidates = timestamps[(lon, lat, str(linked["Name"]).lstrip("0"))]
                if len(candidates) == 1:
                    record.update(date=next(iter(candidates)), date_status="date_gps_seulement")
                elif candidates:
                    record["date_status"] = "plusieurs_horodatages_gps"
            subset.append(record)
        with rasterio.open(label_map) as raster:
            project = Transformer.from_crs(4326, raster.crs, always_xy=True).transform
            points = (project(r["longitude"], r["latitude"]) for r in subset)
            matches = sum(int(value[0]) == r["class"]
                          for r, value in zip(subset, raster.sample(points), strict=True))
        if matches != len(subset):
            raise ValueError(f"L’équivalence des classes de {name} avec la carte n’est pas établie.")
        audit[name].update(records=len(subset), crs="EPSG:4326", map_label_matches=matches,
                           unique_coordinates=len({(r["longitude"], r["latitude"]) for r in subset}),
                           class_counts=dict(Counter(r["class"] for r in subset)),
                           dated_gps=sum(bool(r.get("date")) for r in subset),
                           bounds=[min(r["longitude"] for r in subset), min(r["latitude"] for r in subset),
                                   max(r["longitude"] for r in subset), max(r["latitude"] for r in subset)])
        audit[name]["duplicate_coordinate_rows"] = len(subset) - audit[name]["unique_coordinates"]
        if name == STRATIFIED:
            audit[name]["legacy_factor_zeros"] = {field: sum(float(row[field]) == 0 for row in rows
                                                               if row[field].strip()) for field in GEE_FEATURES}
        records.extend(subset)
    audit["provenance"] = {"gps_crs": vector_info["crs"], "djibo_lineage": lineage(vector.with_suffix(".shp.xml")),
                           "label_map_lineage": map_history, "label_map_sha256": sha256(label_map),
                           "grndtruth_disagreements": sum(r.get("grndtruth_status") == "discordance_origine_non_attestee"
                                                         for r in records),
                           "gps_date_link": "Jointure par coordonnées et identifiant de waypoint du shapefile.",
                           "map_year_basis": "Indice_vegetation_Cilss_reclass_2025 dans le calcul de la carte. "
                                             "Année des prédicteurs retenue pour l’expérience. Dates individuelles non attestées.",
                           "label_map_use": "Vérification des cibles uniquement. Les anciens prédicteurs sont exclus."}
    return records, audit


def terrain_rows(path):
    rows, _ = read_table(path, ",")
    return [{"id": f"terrain:{index:04d}", "longitude": float(r["longitude"]), "latitude": float(r["latitude"]),
             "class": int(r["class"]), "source": FIELD, "source_row": index + 1, "label_type": "terrain",
             "date": r["date"], "date_status": "date_observation", "label_period": "Campagne septembre 2026",
             "factor_year": FIELD_YEAR, "field_status": r["status"]} for index, r in enumerate(rows, 1)]


def harmonize(records, map_zones, field_zones, *, refine_flow=None):
    project = Transformer.from_crs(4326, TARGET, always_xy=True).transform
    groups = defaultdict(list)
    for row in records:
        x, y = project(row["longitude"], row["latitude"])
        pixel = int(x // 1000), int(y // 1000)
        row.update(pixel_x=pixel[0], pixel_y=pixel[1], block=f"{int(x // BLOCK_SIZE_M)}/{int(y // BLOCK_SIZE_M)}")
        groups[pixel].append(row)
    complete = set()
    covered = set()
    for folder, year in ((map_zones, MAP_YEAR), (field_zones, FIELD_YEAR)):
        runs, actual_year = read_runs(sorted(p.parent for p in folder.glob("*/manifest.json")))
        if actual_year != year:
            raise ValueError("Millésime des facteurs incompatible.")
        season = [r for r in records if r["factor_year"] == year]
        available, within = sample_factors(runs, season, year)
        complete.update(available)
        covered.update(within)

    terrain = [r for r in records if r.get("field_status") == "admitted" and id(r) in complete]
    if not terrain:
        raise ValueError("Aucun relevé terrain complet pour le jeu de validation.")
    xy = lambda row: project(row["longitude"], row["latitude"])
    distances = cKDTree([xy(r) for r in terrain])
    recovery = {}
    if refine_flow is not None:
        other_factors = set(GEE_FEATURES) - {"flow"}
        candidates = {pixel for pixel, rows in groups.items()
                      if len({r["class"] for r in rows if r["label_type"] == "cartographique"}) == 1
                      and any(r["label_type"] == "cartographique" and "flow" not in r
                              and other_factors.issubset(r) and distances.query(xy(r))[0] >= BUFFER_M
                              for r in rows)}
        values, recovery = refine_flow(candidates)
        for pixel, (value, domain) in values.items():
            for row in groups[pixel]:
                if row["label_type"] == "cartographique" and "flow" not in row and other_factors.issubset(row):
                    row.update(flow=value, flow_domain=domain)
                    complete.add(id(row))
    train = []
    conflicts = overlap_pixels = 0
    for rows in groups.values():
        maps = [r for r in rows if r["label_type"] == "cartographique"]
        fields = [r for r in rows if r["label_type"] == "terrain"]
        map_labels = {r["class"] for r in maps}
        field_labels = {r["class"] for r in fields}
        conflict = len(map_labels) > 1
        conflicts += conflict
        overlap_pixels += len({r["source"] for r in maps}) > 1
        chosen = False
        for row in sorted(rows, key=lambda r: (r["source"] != STRATIFIED, r["id"])):
            row.update(pixel_duplicate=len(rows) > 1, map_pixel_conflict=conflict,
                       terrain_disagreement=bool(map_labels and field_labels and len(map_labels | field_labels) > 1),
                       complete_factors=id(row) in complete)
            if row["label_type"] == "terrain":
                row["status"] = "validation_terrain_reservee" if row in terrain else row["field_status"]
            elif conflict:
                row["status"] = "conflit_cartographique_pixel"
            elif id(row) not in covered:
                row["status"] = "hors_emprise_calculee"
            elif id(row) not in complete:
                row["status"] = "facteurs_incomplets"
            elif distances.query(xy(row))[0] < BUFFER_M:
                row["status"] = "tampon_validation_terrain"
            elif chosen:
                row["status"] = "doublon_pixel_cartographique"
            else:
                row["status"] = "apprentissage_cartographique"
                train.append(row)
                chosen = True
    map_records = [r for r in records if r["label_type"] == "cartographique"]
    djibo = [r for r in map_records if r["source"] == DJIBO]
    stratified = [r for r in map_records if r["source"] == STRATIFIED]
    near = cKDTree([xy(r) for r in stratified]).query_ball_point([xy(r) for r in djibo], r=1000)
    stats = {"map_conflict_pixels": conflicts, "shared_map_pixels": overlap_pixels,
             "cross_source_pairs_within_1km_epsg6933": sum(map(len, near)),
             "cross_source_discordant_pairs_within_1km": sum(djibo[index]["class"] != stratified[match]["class"]
                                                            for index, neighbors in enumerate(near)
                                                            for match in neighbors),
             "map_terrain_disagreement_pixels": sum(any(r["terrain_disagreement"] for r in v) for v in groups.values()),
             "cartographic_complete_before_exclusions": sum(r["complete_factors"] for r in map_records),
             "validation_buffer_epsg6933_m": BUFFER_M,
             "flow_refinement": recovery,
             "minimum_validation_distance_epsg6933_m": min((float(distances.query(xy(r))[0])
                                                           for r in train), default=None),
             "factor_coverage_by_source": {name: {key: sum(key in r for r in records if r["source"] == name)
                                                   for key in GEE_FEATURES}
                                           for name in (DJIBO, STRATIFIED, FIELD)},
             "status_by_source": {name: dict(Counter(r["status"] for r in records if r["source"] == name))
                                  for name in (DJIBO, STRATIFIED, FIELD)}}
    return train, terrain, stats


def write_csv(path, records):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)


def fit_models(cartographic, terrain, output):
    from joblib import dump
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.metrics import accuracy_score, classification_report, confusion_matrix, f1_score
    from sklearn.model_selection import GroupKFold

    def scores(actual, prediction):
        return {"accuracy": float(accuracy_score(actual, prediction)),
                "macro_f1_observed_classes": float(f1_score(actual, prediction, labels=np.unique(actual),
                                                            average="macro", zero_division=0)),
                "confusion_matrix": confusion_matrix(actual, prediction, labels=CLASSES).tolist(),
                "scores": classification_report(actual, prediction, labels=CLASSES, output_dict=True, zero_division=0),
                "support_by_class": {str(code): int(np.count_nonzero(actual == code)) for code in CLASSES}}

    def features(rows):
        return np.array([[r[key] for key in GEE_FEATURES] for r in rows])

    x = features(cartographic)
    y = np.array([r["class"] for r in cartographic])
    groups = np.array([r["block"] for r in cartographic])
    stratified = np.array([r["source"] == STRATIFIED for r in cartographic])
    observed_classes = sorted(set(y.tolist()))
    if len(observed_classes) < 2 or len(set(groups)) < 3:
        return {"status": "insufficient_cartographic_support", "publication_allowed": False}
    weights = np.where(stratified, 1.0, .5)
    folds = list(GroupKFold(n_splits=min(5, len(set(groups)))).split(x, y, groups))
    report = {"status": "exploratory_cartographic", "publication_allowed": False,
              "class_order": observed_classes, "metric_class_order": CLASSES,
              "unsupported_classes": sorted(set(CLASSES) - set(observed_classes)),
              "classes_without_field_validation": sorted(set(CLASSES) - {r["class"] for r in terrain}),
              "features": GEE_FEATURES, "recipe": RECIPE, "ndvi_period": NDVI_PERIOD,
              "training_year": MAP_YEAR, "field_factor_year": FIELD_YEAR,
              "cartographic_folds": len(folds), "strategies": {}, "field_validation_buffer_m": BUFFER_M,
              "cartographic_source_weights": {STRATIFIED: 1.0, DJIBO: .5},
              "cartographic_test_scope": "Mêmes points hors pli dans les deux essais, toutes sources cartographiques.",
              "field_test_scope": "Relevés réservés à ce modèle, variables de 2026 et classes de terrain.",
              "chosen_strategy": "deux_sources_ponderees" if stratified.any() and (~stratified).any()
              else "source_disponible"}
    strategies = {report["chosen_strategy"]: np.ones(len(x), bool)}
    if report["chosen_strategy"] == "deux_sources_ponderees":
        strategies["stratifie_seul"] = stratified
    for name, include in strategies.items():
        prediction = np.empty_like(y)
        forest = RandomForestClassifier(n_estimators=200, class_weight="balanced", random_state=42, n_jobs=2)
        for learning, test in folds:
            learning = learning[include[learning]]
            if not learning.size:
                raise ValueError("Pli cartographique sans observations d’apprentissage.")
            forest.fit(x[learning], y[learning], sample_weight=weights[learning])
            prediction[test] = forest.predict(x[test])
        report["strategies"][name] = scores(y, prediction)
        if name == report["chosen_strategy"]:
            forest.fit(x, y, sample_weight=weights)
            field_y = np.array([r["class"] for r in terrain])
            field_prediction = forest.predict(features(terrain))
            report["field_validation"] = scores(field_y, field_prediction)
            report["field_validation"]["sample_predictions"] = [
                {"id": r["id"], "actual": int(actual), "prediction": int(predicted)}
                for r, actual, predicted in zip(terrain, field_y, field_prediction, strict=True)]
            model = output / "rf-cartographique-experimental.joblib"
            dump(forest, model)
            report["model_sha256"] = sha256(model)
            report["training_minmax"] = dict(zip(GEE_FEATURES, np.stack((x.min(0), x.max(0)), axis=1).tolist()))
            report["training_categories"] = {key: np.unique(x[:, GEE_FEATURES.index(key)]).tolist()
                                             for key in ("lulc", "Awc", "texture")}
    return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--gps", type=Path, required=True)
    cli.add_argument("--label-map", type=Path, required=True)
    cli.add_argument("--label-lineage", type=Path, required=True)
    cli.add_argument("--field", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--cache", type=Path, required=True)
    cli.add_argument("--archives", type=Path, required=True)
    cli.add_argument("--workers", type=int, default=1, choices=range(1, 9))
    cli.add_argument("--offline", action="store_true")
    cli.add_argument("--audit-only", action="store_true")
    cli.add_argument("--refine-flow", action="store_true")
    args = cli.parse_args()
    records, audit = map_rows(args.source, args.gps, args.source / "GPS_Nig.shp", args.label_map, args.label_lineage)
    originals = args.output / "sources"
    originals.mkdir(parents=True, exist_ok=True)
    for name in (DJIBO, STRATIFIED):
        copy2(args.source / name, originals / name)
    (args.output / "audit-sources.json").write_text(json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf8")
    if args.audit_only:
        return
    zones = args.output / "zones"
    prepare_coordinates([(r["longitude"], r["latitude"]) for r in records], MAP_YEAR,
                        zones, args.cache, args.archives, not args.offline, workers=args.workers)
    records.extend(terrain_rows(args.field))
    refine_flow = None
    if args.refine_flow:
        from functools import partial
        from .training_flow import refine
        refine_flow = partial(refine, archives=args.archives, cache=args.cache,
                              output=args.output, workers=args.workers)
    train, terrain, diagnostics = harmonize(records, zones, args.field.parent / "zones",
                                            refine_flow=refine_flow)
    write_csv(args.output / "base-harmonisee.csv", records)
    write_csv(args.output / "apprentissage.csv", train)
    write_csv(args.output / "validation-terrain.csv", terrain)
    report = fit_models(train, terrain, args.output)
    report["harmonisation"] = diagnostics
    report["source_audit_sha256"] = sha256(args.output / "audit-sources.json")
    report["field_extraction_sha256"] = sha256(args.field)
    report["retained_by_source_and_class"] = {
        name: {str(code): sum(r["source"] == name and r["class"] == code for r in train + terrain) for code in CLASSES}
        for name in (DJIBO, STRATIFIED, FIELD)
    }
    (args.output / "validation-rf.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print(report["status"],flush=True)


if __name__ == "__main__":
    main()

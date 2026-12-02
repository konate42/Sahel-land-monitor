"""Fit and evaluate the five-class hybrid RF with a spatially reserved terrain subset."""
import argparse
from itertools import combinations
import json
from pathlib import Path

from joblib import dump
import numpy as np
from pyproj import Transformer
from scipy.spatial import cKDTree
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix, f1_score
from sklearn.model_selection import GroupKFold, StratifiedGroupKFold

from .annual_raw import NDVI_PERIOD, RECIPE, TARGET
from .harmonize import BUFFER_M, DJIBO, MAP_YEAR, FIELD_YEAR, read_table, write_csv
from .historical import sha256
from .recipes import GEE_FEATURES
from .training import CLASSES


def read_csv(path):
    return read_table(path, ",")[0]


def select_field(rows, reconciliation):
    def site(row, date_key):
        return (round(float(row["longitude"]), 6), round(float(row["latitude"]), 6), row[date_key][:10])

    documents = {site(row, "date_utc"): row for row in read_table(reconciliation)[0]}
    selected = []
    for row in rows:
        document = documents.get(site(row, "date"), {})
        if (document.get("niveau_fiabilite") == "CONCORDANT_DOCUMENTAIRE_NON_CERTIFIE"
                and document.get("classe_documentaire_concordante") == row["class"]):
            selected.append(row)
    return selected


def projected(rows):
    converter = Transformer.from_crs(4326, TARGET, always_xy=True)
    return np.asarray([converter.transform(float(row["longitude"]), float(row["latitude"])) for row in rows])


def reserve_terrain(rows):
    """Choose by class support and spatial distance before using any model predictions."""
    coords = projected(rows)
    groups = sorted({row["block"] for row in rows})
    candidates = []
    counts = {row["class"]: sum(r["class"] == row["class"] for r in rows) for row in rows}
    supported = set(counts)
    replicated = {label for label, count in counts.items() if count >= 2}
    for count in range(1, len(groups)):
        for reserved in combinations(groups, count):
            test = [i for i, row in enumerate(rows) if row["block"] in reserved]
            if {rows[i]["class"] for i in test} != replicated:
                continue
            distances = cKDTree(coords[test]).query(coords)[0]
            learn = [i for i, distance in enumerate(distances) if distance >= BUFFER_M]
            if {rows[i]["class"] for i in learn} != supported:
                continue
            candidates.append((abs(len(test) - len(rows) / 3), -(len(learn) + len(test)), reserved, learn, test))
    if not candidates:
        raise ValueError("Aucune séparation terrain avec les classes documentées de part et d’autre du tampon.")
    _, _, groups, learn, test = min(candidates)
    return [rows[i] for i in learn], [rows[i] for i in test], groups


def scores(actual, prediction):
    if not len(actual):
        return None
    observed = np.unique(actual)
    return {"accuracy": float(accuracy_score(actual, prediction)),
            "macro_f1_observed_classes": float(f1_score(actual, prediction, labels=observed,
                                                        average="macro", zero_division=0)),
            "confusion_matrix": confusion_matrix(actual, prediction, labels=CLASSES).tolist(),
            "scores": classification_report(actual, prediction, labels=CLASSES, output_dict=True, zero_division=0),
            "support_by_class": {str(code): int(np.count_nonzero(actual == code)) for code in CLASSES}}


def features(rows):
    result = np.asarray([[float(row[key]) for key in GEE_FEATURES] for row in rows])
    if not np.isfinite(result).all():
        raise ValueError("Prédicteurs non finis dans le jeu retenu.")
    return result


def fit(cartography, terrain, recovery, reconciliation, output, extension=None):
    incoming = read_csv(recovery)
    complete = [r for r in incoming if not r["missing_factors"]]
    recovered = list({(r["pixel_x"], r["pixel_y"]): r for r in reversed(complete)}.values())
    original = [r for r in read_csv(cartography) if r["class"] != "1"]
    field_rows = read_csv(terrain)
    if extension:
        field_rows.extend(read_csv(extension))
    eligible_field = select_field(field_rows, reconciliation)
    learn_field, test_field, test_blocks = reserve_terrain(eligible_field)
    reference = cKDTree(projected(test_field))
    maps = original + recovered
    distances = reference.query(projected(maps))[0]
    field_pixels = {(r["pixel_x"], r["pixel_y"]) for r in learn_field}
    map_rows = [r for r, distance in zip(maps, distances, strict=True)
                if distance >= BUFFER_M and (r["pixel_x"], r["pixel_y"]) not in field_pixels]
    training = map_rows + learn_field
    pixels = [(r["pixel_x"], r["pixel_y"]) for r in training]
    if len(pixels) != len(set(pixels)):
        raise ValueError("Un même pixel figure plusieurs fois dans le jeu hybride.")
    for row in training:
        row["status"] = ("apprentissage_terrain_concordant" if row["label_type"] == "terrain"
                         else "apprentissage_cartographique")
    for row in test_field:
        row["status"] = "test_terrain_documentaire_reserve"

    x = features(training)
    y = np.asarray([int(r["class"]) for r in training])
    groups = np.asarray([r["block"] for r in training])
    if sorted(set(y.tolist())) != CLASSES:
        raise ValueError("Au moins une des cinq classes est absente du jeu hybride.")
    weights = np.asarray([2.0 if r["label_type"] == "terrain" else .5 if r["source"] == DJIBO else 1.0
                          for r in training])
    is_field = np.asarray([r["label_type"] == "terrain" for r in training])
    fold_count = min(5, len(set(groups)))
    min_count = min(np.count_nonzero(y == code) for code in CLASSES)
    splitter = (StratifiedGroupKFold(n_splits=fold_count, shuffle=True, random_state=42)
                if min_count >= fold_count else GroupKFold(n_splits=fold_count))
    predicted = np.empty_like(y)
    folds = []
    forest = RandomForestClassifier(n_estimators=200, class_weight="balanced", random_state=42, n_jobs=2)
    for learn, test in splitter.split(x, y, groups):
        forest.fit(x[learn], y[learn], sample_weight=weights[learn])
        predicted[test] = forest.predict(x[test])
        folds.append({"test_count": int(test.size), "test_blocks": sorted(set(groups[test])),
                      "missing_training_classes": sorted(set(CLASSES) - set(y[learn].tolist()))})
    forest.fit(x, y, sample_weight=weights)
    field_y = np.asarray([int(r["class"]) for r in test_field])
    field_prediction = forest.predict(features(test_field))
    evaluation = scores(field_y, field_prediction)
    evaluation["predictions"] = [{"id": r["id"], "observed": int(label), "predicted": int(pred)}
                                 for r, label, pred in zip(test_field, field_y, field_prediction, strict=True)]

    output.mkdir(parents=True, exist_ok=True)
    model = output / "rf-hybride-classe1.joblib"
    dump(forest, model)
    write_csv(output / "base-hybride.csv", training)
    write_csv(output / "terrain-reserve.csv", test_field)
    counts = {source: {str(code): sum(r["class"] == str(code) and r["source"] == source for r in training)
                       for code in CLASSES} for source in sorted({r["source"] for r in training})}
    result = {"status": "exploratory_hybrid", "publication_allowed": False, "class_order": CLASSES,
              "features": GEE_FEATURES, "recipe": RECIPE, "ndvi_period": NDVI_PERIOD,
              "training_year": MAP_YEAR, "field_factor_year": FIELD_YEAR, "model_sha256": sha256(model),
              "training_minmax": dict(zip(GEE_FEATURES, np.stack((x.min(0), x.max(0)), axis=1).tolist())),
              "training_categories": {key: np.unique(x[:, GEE_FEATURES.index(key)]).tolist()
                                       for key in ("lulc", "Awc", "texture")},
              "training_counts": counts, "training_n": len(training),
              "source_weights": {"terrain_documentary": 2.0, "cartography_djibo": .5, "cartography_stratified": 1.0},
              "class_weight": "balanced", "class1_total": len(incoming), "class1_complete": len(complete),
              "class1_complete_unique_cells": len(recovered),
              "cartographic_cv": scores(y[~is_field], predicted[~is_field]),
              "terrain_cv_documentary": scores(y[is_field], predicted[is_field]),
              "spatial_folds": folds, "field_validation": evaluation,
              "field_reference_status": "concordance documentaire, provenance individuelle non certifiée",
              "certified_field_validation": None, "field_eligible": len(eligible_field),
              "reserved_blocks": test_blocks, "buffer_epsg6933_m": BUFFER_M,
              "minimum_distance_to_reserved_m": float(reference.query(projected(training))[0].min()),
              "input_sha256": {p.name: sha256(p) for p in (cartography, terrain, recovery, reconciliation, extension)
                               if p is not None}}
    (output / "validation-rf.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--cartography", type=Path, required=True)
    cli.add_argument("--terrain", type=Path, required=True)
    cli.add_argument("--field-extension", type=Path)
    cli.add_argument("--recovery", type=Path, required=True)
    cli.add_argument("--reconciliation", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    report = fit(args.cartography, args.terrain, args.recovery, args.reconciliation, args.output,
                 extension=args.field_extension)
    print(report["training_counts"], report["field_validation"]["accuracy"])


if __name__ == "__main__":
    main()

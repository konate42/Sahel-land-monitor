"""Extract dated labels and evaluate a Random Forest with spatially held-out blocks."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import date
from io import StringIO
import json
from pathlib import Path

import numpy as np
import rasterio
from pyproj import Transformer
from shapely.geometry import Point, box, mapping, shape
from shapely.ops import transform, unary_union

from .annual_raw import NDVI_PERIOD, RECIPE, TARGET
from .historical import reference, sha256
from .recipes import GEE_FEATURES

CLASSES = [1, 2, 3, 4, 5]
BLOCK_SIZE_M = 20_000
TILE_SIZE_M = 60_000


def observations(path):
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    with StringIO(text, newline="") as stream:
        dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t")
        reader = csv.DictReader(stream, dialect=dialect)
        if not {"Longitude", "Latitude", "Classe", "time"} <= set(reader.fieldnames or []):
            raise ValueError("Colonnes requises : Longitude, Latitude, Classe et time.")
        for row in reader:
            try:
                lon = float(row["Longitude"].replace(",", "."))
                lat = float(row["Latitude"].replace(",", "."))
                label = int(row["Classe"])
                observed = date.fromisoformat(row["time"][:10].replace("/", "-"))
                if label in CLASSES and -180 <= lon <= 180 and -90 <= lat <= 90:
                    yield lon, lat, label, observed
                    continue
            except (ValueError, TypeError, AttributeError):
                pass
            yield None


def prepare_zones(labels_path, year, output, cache, archives, online, previous=None):
    coordinates = [(lon, lat) for lon, lat, _, observed in filter(None, observations(labels_path))
                   if observed.year == year]
    return prepare_coordinates(coordinates, year, output, cache, archives, online, previous)


def coordinate_zones(coordinates):
    project = Transformer.from_crs(4326, TARGET, always_xy=True).transform
    inverse = Transformer.from_crs(TARGET, 4326, always_xy=True).transform
    boundary = shape(reference()["geometry"])
    tiles = defaultdict(list)
    for lon, lat in coordinates:
        if not boundary.covers(Point(lon, lat)):
            continue
        x, y = project(lon, lat)
        col, row = int(x // 1000), int(y // 1000)
        tile = int(x // TILE_SIZE_M), int(y // TILE_SIZE_M)
        cell = box(col * 1000, row * 1000, (col + 1) * 1000, (row + 1) * 1000)
        if boundary.covers(Point(*inverse(*cell.centroid.coords[0]))):
            tiles[tile].append(cell)
    zones = {}
    for tile, cells in sorted(tiles.items()):
        footprint = transform(inverse, unary_union(cells))
        zone = footprint.intersection(boundary)
        if not boundary.covers(zone):
            # GEOS can round a clipped boundary vertex fractionally outside the polygon.
            zone = footprint.intersection(boundary.buffer(-1e-9))
        zones[tile] = zone
    return zones


def prepare_coordinates(coordinates, year, output, cache, archives, online, previous=None, *, workers=1):
    from concurrent.futures import ProcessPoolExecutor
    from functools import partial

    from .acquisition import acquire
    from .pipeline import run

    zones = coordinate_zones(coordinates)
    if not zones:
        raise ValueError("Aucune observation de l’année dans le périmètre Niger.")
    footprint = mapping(unary_union(list(zones.values())))

    def progress(percent, message):
        print(percent, message, flush=True)

    source_bundle = acquire(year, cache, archives, geometry=footprint, online=online, progress=progress)
    hashes = {path: sha256(path) for path in set(source_bundle[0].values())} if workers > 1 else {}
    execute = partial(run, year=year, cache=cache, source_bundle=source_bundle, source_hashes=hashes)
    paths = []
    jobs = []
    for (col, row), zone in zones.items():
        path = output / f"{col}-{row}"
        prior_run = previous / path.name if previous else None
        if prior_run and not (prior_run / "manifest.json").is_file():
            prior_run = None
        if (path / "manifest.json").is_file():
            manifest = json.loads((path / "manifest.json").read_bytes())
            if (manifest.get("status") not in ("factors_ready", "factors_incomplete")
                    or manifest["recipe"] != RECIPE or manifest["year"] != year
                    or not shape(manifest["study_area"]).equals(zone)):
                raise ValueError(f"Zone existante incompatible : {path.name}")
        else:
            jobs.append((mapping(zone), path, prior_run))
        paths.append(path)
    if workers == 1:
        for area, path, prior in jobs:
            print(f"Zone {path.name}", flush=True)
            execute(area, output=path, previous=prior)
    else:
        from concurrent.futures import as_completed
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(execute, area, output=path, previous=prior): path
                       for area, path, prior in jobs}
            for index, future in enumerate(as_completed(futures), 1):
                future.result()
                print(f"Zone {futures[future].name} ({index}/{len(jobs)})", flush=True)
    return paths


def read_runs(run_dirs):
    runs = []
    for path in run_dirs:
        manifest = json.loads((path / "manifest.json").read_bytes())
        if manifest["recipe"] != RECIPE or manifest["ndvi_period"] != NDVI_PERIOD:
            raise ValueError("Utiliser les facteurs de la recette AGRHYMET courante.")
        runs.append((path, manifest, shape(manifest["study_area"])))
    years = {manifest["year"] for _, manifest, _ in runs}
    if len(years) != 1:
        raise ValueError("Les zones d’une base doivent porter sur une seule année.")
    return runs, years.pop()


def sample_factors(runs, records, year):
    """Fill features and return IDs of records complete in at least one stack."""
    matched = defaultdict(list)
    complete_rows = set()
    project = Transformer.from_crs(4326, TARGET, always_xy=True).transform
    for row in records:
        lon, lat = row["longitude"], row["latitude"]
        point = Point(lon, lat)
        x, y = project(lon, lat)
        for path, _, area in runs:
            if area.covers(point):
                matched[path].append((row, x, y))

    for path, manifest, _ in runs:
        samples = matched[path]
        if not samples:
            continue
        available = np.zeros(len(samples), dtype=int)
        coordinates = [(x, y) for _, x, y in samples]
        grid = manifest["grid"]
        for feature in GEE_FEATURES:
            name = feature.lower()
            with rasterio.open(path / f"{name}.tif") as dataset:
                tags = dataset.tags()
                if (tags.get("recipe") != RECIPE or tags.get("analysis_year") != str(year)
                        or tags.get("factor") != name or dataset.crs.to_string() != TARGET
                        or list(dataset.transform)[:6] != grid["transform"]
                        or (dataset.width, dataset.height) != (grid["width"], grid["height"])):
                    raise ValueError(f"Facteur incompatible avec le manifeste : {dataset.name}")
                for index, value in enumerate(dataset.sample(coordinates)):
                    value = float(value[0])
                    if np.isfinite(value):
                        row = samples[index][0]
                        if feature in row and row[feature] != value:
                            raise ValueError(f"Valeurs divergentes sur des zones superposées : {feature}")
                        row[feature] = value
                        available[index] += 1
        complete_rows.update(id(samples[index][0]) for index in np.flatnonzero(available == len(GEE_FEATURES)))
    return complete_rows, {id(row) for samples in matched.values() for row, _, _ in samples}


def sample_runs(run_dirs, labels_path):
    runs, year = read_runs(run_dirs)
    counters = Counter()
    records = []
    eligible = []
    cells = defaultdict(list)
    project = Transformer.from_crs(4326, TARGET, always_xy=True).transform
    for observation in observations(labels_path):
        counters["records"] += 1
        if observation is None:
            counters["invalid"] += 1
            continue
        lon, lat, label, observed = observation
        row = {"longitude": lon, "latitude": lat, "class": label, "date": observed.isoformat()}
        records.append(row)
        if observed.year != year:
            row["status"] = "year_mismatch"
            counters[row["status"]] += 1
        else:
            eligible.append(row)
    complete_rows, covered_rows = sample_factors(runs, eligible, year)
    for row in eligible:
        if id(row) not in covered_rows:
            row["status"] = "outside_study_area"
            counters[row["status"]] += 1
            continue
        x, y = project(row["longitude"], row["latitude"])
        pixel = int(x // 1000), int(y // 1000)
        row.update(pixel_x=pixel[0], pixel_y=pixel[1],
                   block=f"{int(x // BLOCK_SIZE_M)}/{int(y // BLOCK_SIZE_M)}")
        cells[pixel].append(row)

    admitted = []
    for pixel_rows in cells.values():
        conflicting = len({row["class"] for row in pixel_rows}) > 1
        chosen = False
        for row in pixel_rows:
            if conflicting:
                status = "conflicting_pixel"
            elif id(row) not in complete_rows:
                status = "incomplete_factors"
            elif chosen:
                status = "duplicate_pixel"
            else:
                status = "admitted"
                admitted.append(row)
                chosen = True
            row["status"] = status
            counters[status] += 1
    return records, admitted, counters, year, runs


def train(run_dirs, labels_path, origin, provenance, output):
    if isinstance(run_dirs, Path):
        run_dirs = [run_dirs]
    records, admitted, audit, year, runs = sample_runs(run_dirs, labels_path)
    x = np.asarray([[row[feature] for feature in GEE_FEATURES] for row in admitted])
    y = np.asarray([row["class"] for row in admitted], dtype=int)
    groups = np.asarray([row["block"] for row in admitted])
    observed_classes = sorted(set(y.tolist()))
    output.mkdir(parents=True, exist_ok=True)
    columns = ["longitude", "latitude", "class", "date", "pixel_x", "pixel_y", "block", "status", *GEE_FEATURES]
    for filename, rows in (("training-samples.csv", records), ("training-admitted.csv", admitted)):
        with (output / filename).open("x", encoding="utf8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows)
    report = {
        "status": "insufficient_training_data", "publication_allowed": False,
        "publication_blockers": ["Aucune validation indépendante sur le terrain pour cette recette."],
        "label_origin": origin, "label_provenance": provenance, "label_sha256": sha256(labels_path),
        "zones": [{"zone": path.name, "manifest_sha256": sha256(path / "manifest.json"),
                   "stack_sha256": sha256(path / "predictors.tif"),
                   "common_cells": manifest["common_land_cells"],
                   "factor_errors": {key: factor["error"] for key, factor in manifest["factors"].items()
                                     if factor.get("error")}}
                  for path, manifest, _ in runs],
        "recipe": RECIPE, "analysis_year": year, "ndvi_period": NDVI_PERIOD,
        "features": GEE_FEATURES, "audit": dict(audit),
        "observed_class_counts": {str(c): sum(row["class"] == c for row in records) for c in CLASSES},
        "class_counts": {str(c): int((y == c).sum()) for c in CLASSES},
        "factor_coverage": {feature: sum(feature in row for row in records) for feature in GEE_FEATURES},
        "blocks_per_class": {str(c): len(set(groups[y == c])) for c in CLASSES},
        "block_size_m": BLOCK_SIZE_M,
        "unsupported_classes": sorted(set(CLASSES) - set(observed_classes)),
        "provisional_ndvi_assets": sorted({source["asset"] for _, manifest, _ in runs
                                          for source in manifest["source_provenance"].values()
                                          if source.get("edition") == "provisoire_masquée"}),
    }
    if report["unsupported_classes"]:
        report["publication_blockers"].append(
            "Classes sans observation admissible : " + ", ".join(map(str, report["unsupported_classes"])))
    if report["provisional_ndvi_assets"]:
        report["publication_blockers"].append("La saison NDVI comprend des composites provisoires masqués.")
    if not admitted:
        report["reason"] = "Aucune observation n’a les onze facteurs valides pour son année."
    elif len(observed_classes) < 2 or min(report["blocks_per_class"][str(c)] for c in observed_classes) < 2:
        report["reason"] = "Il faut au moins deux classes avec chacune deux blocs spatiaux."
    else:
        fit_exploratory(x, y, groups, observed_classes, report, output)
    (output / "training-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    return report


def fit_exploratory(x, y, groups, classes, report, output):
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.metrics import accuracy_score, classification_report, confusion_matrix
    from sklearn.model_selection import StratifiedGroupKFold
    from joblib import dump

    # Try reproducible allocations when rare classes are concentrated in a few blocks.
    for n_splits in range(min(3, len(set(groups)), min(Counter(y).values())), 1, -1):
        for seed in range(42, 52):
            splitter = StratifiedGroupKFold(n_splits=n_splits, shuffle=True, random_state=seed)
            folds = list(splitter.split(x, y, groups))
            if all(test.size and set(y[learn]) == set(classes) for learn, test in folds):
                break
        else:
            continue
        break
    else:
        report["reason"] = "Aucune partition spatiale testée ne conserve chaque classe dans les plis d’apprentissage."
        return

    forest = RandomForestClassifier(n_estimators=200, class_weight="balanced", random_state=42)
    predictions = np.empty_like(y)
    baseline = np.empty_like(y)
    fold_results = []
    for learn, test in folds:
        forest.fit(x[learn], y[learn])
        predictions[test] = forest.predict(x[test])
        baseline[test] = Counter(y[learn]).most_common(1)[0][0]
        fold_results.append({"test_blocks": sorted(set(groups[test])),
                             "test_count": int(test.size),
                             "accuracy": float(accuracy_score(y[test], predictions[test]))})
    report.update(status="exploratory", accuracy=float(accuracy_score(y, predictions)),
                  majority_baseline_accuracy=float(accuracy_score(y, baseline)),
                  confusion_matrix=confusion_matrix(y, predictions, labels=classes).tolist(),
                  scores=classification_report(y, predictions, labels=classes, output_dict=True, zero_division=0),
                  folds=len(folds), fold_results=fold_results, spatial_seed=seed, class_order=classes)
    undetected = [label for label in classes if report["scores"][str(label)]["recall"] == 0]
    if undetected:
        report["publication_blockers"].append(
            "Classes jamais détectées dans les plis spatiaux : " + ", ".join(map(str, undetected)))
    forest.fit(x, y)
    model = output / "exploratory-rf.joblib"
    dump(forest, model)
    report["model_sha256"] = sha256(model)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--run", type=Path, action="append")
    source.add_argument("--prepare-year", type=int, choices=range(2012, 2101))
    parser.add_argument("--archives", type=Path)
    parser.add_argument("--resume-zones", type=Path)
    parser.add_argument("--cache", type=Path, default=Path("data/cache"))
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--label-origin", choices=("field", "multicriteria"), required=True)
    parser.add_argument("--provenance", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.resume_zones and args.prepare_year is None:
        parser.error("--resume-zones nécessite --prepare-year.")
    args.output.mkdir(parents=True, exist_ok=False)
    runs = args.run or prepare_zones(args.labels, args.prepare_year, args.output / "zones",
                                     args.cache, args.archives, not args.offline, args.resume_zones)
    result = train(runs, args.labels, args.label_origin, args.provenance, args.output)
    print(result["status"])


if __name__ == "__main__":
    main()

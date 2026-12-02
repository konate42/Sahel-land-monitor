"""Predict the 2025 pilot with the cartographic RF and export an explicitly experimental map."""
import argparse
import json
from pathlib import Path

from joblib import load
import numpy as np
import rasterio
from rasterio.transform import array_bounds
from rasterio.features import rasterize
from rasterio.warp import calculate_default_transform, reproject, Resampling, transform_bounds
from shapely.geometry import shape
from shapely.ops import transform as transform_geometry
from pyproj import Transformer

from .annual_raw import NDVI_PERIOD, RECIPE, TARGET
from .exports import write_products
from .historical import sha256
from .recipes import CLASSES, GEE_FEATURES, REVISED_STUDY_FEATURES, REVISED_STUDY_RECIPE


def equal_area_cells(area, transform, size):
    """Clip boundary cells to the exact projected study polygon."""
    import shapely

    boundary = rasterize([(area.boundary, 1)], out_shape=size, transform=transform,
                         all_touched=True, dtype="uint8")
    interior = rasterize([(area, 1)], out_shape=size, transform=transform, dtype="uint8")
    areas = interior.astype("float64") * abs(transform.a * transform.e) / 1e6
    rows, cols = np.where(boundary)
    x0, y0 = transform * (cols, rows)
    x1, y1 = transform * (cols + 1, rows + 1)
    border_cells = shapely.box(x0, y1, x1, y0)
    areas[rows, cols] = shapely.area(shapely.intersection(area, border_cells)) / 1e6
    if not np.isclose(areas.sum(), area.area / 1e6, rtol=0, atol=.001):
        raise ValueError("Les superficies des cellules ne ferment pas le bilan de la limite originale.")
    return areas


def create_map(training, pilot, output, *, include_pdf=True, transfer=False):
    report = json.loads((training / "validation-rf.json").read_bytes())
    manifest = json.loads((pilot / "manifest.json").read_bytes())
    recipe = manifest["recipe"]
    revised = recipe == REVISED_STUDY_RECIPE
    features = REVISED_STUDY_FEATURES if revised else GEE_FEATURES
    stack_path = pilot / "predictors.tif"
    stack_hash = sha256(stack_path)
    hybrid = report["status"] == "exploratory_hybrid"
    model_path = training / ("rf-hybride-classe1.joblib" if hybrid else "rf-cartographique-experimental.joblib")
    if transfer:
        from .rf_contract import verify
        verify(training, manifest, stack_path)
    elif (report["status"] not in ("exploratory_cartographic", "exploratory_hybrid")
            or report["model_sha256"] != sha256(model_path)
            or recipe not in (RECIPE, REVISED_STUDY_RECIPE) or report["recipe"] != recipe
            or manifest["ndvi_period"] != NDVI_PERIOD or manifest["year"] != report["training_year"]
            or report["features"] != features
            or (revised and report.get("stack_sha256") != stack_hash)):
        raise ValueError("Le modèle et la pile pilote doivent correspondre à la recette expérimentale.")
    model = load(model_path)
    if list(model.classes_) != report["class_order"]:
        raise ValueError("Classes du modèle incompatibles avec le rapport.")
    with rasterio.open(stack_path) as raster:
        if (list(raster.descriptions) != features or raster.crs.to_string() != TARGET
                or raster.tags().get("recipe") != recipe):
            raise ValueError("Pile pilote invalide.")
        transform, crs, bounds = raster.transform, raster.crs, raster.bounds
        height, width = raster.shape
        classes = np.zeros(raster.shape, dtype="uint8")
        extra = np.zeros_like(classes)
        for _, window in raster.block_windows(1):
            values = np.moveaxis(raster.read(window=window), 0, -1)
            valid = np.isfinite(values).all(axis=-1)
            if not valid.any():
                continue
            predictors = values[valid]
            outside = np.zeros(len(predictors), dtype=bool)
            for index, key in enumerate(features):
                low, high = report["training_minmax"][key]
                outside |= (predictors[:, index] < low) | (predictors[:, index] > high)
                if key in report["training_categories"]:
                    outside |= ~np.isin(predictors[:, index], report["training_categories"][key])
            classes[window.toslices()][valid] = model.predict(predictors)
            extra[window.toslices()][valid] = outside
    valid = classes > 0
    if not valid.any():
        raise ValueError("Aucun pixel pilote complet.")

    area = transform_geometry(Transformer.from_crs(4326, crs, always_xy=True).transform,
                              shape(manifest["study_area"]))
    areas = equal_area_cells(area, transform, valid.shape)
    web_crs = "EPSG:3857"
    preview_transform, preview_width, preview_height = calculate_default_transform(
        crs, web_crs, width, height, *bounds, resolution=max(1000, (bounds.right-bounds.left)/2400, (bounds.top-bounds.bottom)/2400)
        if transfer else 1000 if manifest.get("original_study") else 100)
    preview = np.zeros((preview_height, preview_width), dtype="uint8")
    reproject(classes, preview, src_transform=transform, src_crs=crs, src_nodata=0,
              dst_transform=preview_transform, dst_crs=web_crs, dst_nodata=0, resampling=Resampling.nearest)
    left, bottom, right, top = transform_bounds(
        web_crs, "EPSG:4326", *array_bounds(preview_height, preview_width, preview_transform))
    output.mkdir(parents=True, exist_ok=False)
    stats = write_products(output, classes, extra, areas, transform, crs=crs, preview_classes=preview)
    field_metrics = {key: report["field_validation"][key] for key in ("accuracy", "support_by_class")}
    stats["documentary_field_metrics" if hybrid else "field_validation_metrics"] = field_metrics
    metadata = {"status": "experimental", "publication_allowed": False, "analysis_year": manifest["year"],
                "title": f"Carte expérimentale {manifest['year']} · non validée sur le terrain",
                "limitations": ["Le modèle apprend les classes d’une carte multicritère.",
                                "La vérification terrain réservée utilise des facteurs de 2026.",
                                "Aucune observation terrain de classe 1 n’est disponible."],
                "preview_bounds": [[bottom, left], [top, right]], "model_sha256": report["model_sha256"],
                "model_classes": report["class_order"],
                "stack_sha256": stack_hash, "outside_training_cells": int(extra.sum()),
                "prediction_cells": int(valid.sum())}
    if hybrid:
        metadata.update(title=f"Carte hybride expérimentale {manifest['year']} · non validée sur le terrain pour la classe 1",
                        limitations=["Classe 1 issue de la carte multicritère AGRHYMET.",
                                     "Les étiquettes terrain utilisées sont concordantes dans les documents.",
                                     "Le contrôle terrain réservé ne dispose pas de certification individuelle.",
                                     f"Les facteurs dynamiques terrain datent de {report.get('field_factor_year', 2026)} et ceux de la carte de {manifest['year']}."])
    if manifest.get("original_study"):
        metadata.update(title="Carte expérimentale — validation terrain incomplète",
                        subtitle=f"Zone d’étude originale du Niger · mai à octobre {manifest['year']}",
                        original_study=manifest["original_study"],
                        original_study_sha256=manifest["study_sha256"],
                        study_area_km2=manifest["study_area_km2"],
                        center_cells_in_study=manifest["zone_cells"],
                        uncovered_cells=manifest["zone_cells"] - int(valid.sum()),
                        complete_coverage=bool(valid.sum() == manifest["zone_cells"]
                                               and stats["unknown_area_km2"] < .001),
                        factor_coverage={key: value["valid_cells"]
                                         for key, value in manifest["factors"].items()})
    if revised:
        label = "Zone d’étude originale du Niger" if manifest.get("original_study") else "Secteur d’étude"
        metadata.update(revision="AGRHYMET révisé · LULC, AWC, LS à 90 m",
                        title="Carte expérimentale — validation terrain incomplète",
                        subtitle=f"{label} · mai à octobre {manifest['year']} · recette révisée",
                        features=features, recipe=recipe)
        metadata["limitations"].append("Occupation du sol issue d’une archive CILSS de millésime non attesté.")
    if transfer:
        from PIL import Image
        missing = ((areas > 0) & ~valid).astype("uint8")
        displayed = np.zeros(preview.shape, dtype="uint8")
        reproject(missing, displayed, src_transform=transform, src_crs=crs,
                  dst_transform=preview_transform, dst_crs=web_crs, resampling=Resampling.nearest)
        rgba = np.zeros((*preview.shape,4), dtype="uint8")
        rgba[displayed == 1] = [95, 100, 111, 150]
        Image.fromarray(rgba).save(output / "nodata.png")
        metadata.update(transfer_experimental=True, training_year=report["training_year"],
                        nodata_preview="nodata.png")
        metadata["limitations"].append("Transférabilité temporelle et géographique non validée.")
    for name, value in (("metadata.json", metadata), ("statistics.json", stats)):
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf8")
    with rasterio.open(output / "prediction.tif", "r+") as raster:
        raster.write_colormap(1, {0: (0, 0, 0, 0), **{
            code: (*bytes.fromhex(color.lstrip("#")), 255) for code, (_, color) in CLASSES.items()}})
        raster.update_tags(scientific_status="experimental_non_valide_terrain", recipe=recipe,
                           model_sha256=report["model_sha256"], analysis_year=str(manifest["year"]))
    if hybrid and include_pdf:
        from .exports import hybrid_report_pdf
        hybrid_report_pdf(output, stats, metadata, report)
    return metadata


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--training", type=Path, required=True)
    cli.add_argument("--pilot", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    print(create_map(args.training, args.pilot, args.output)["title"])


if __name__ == "__main__":
    main()

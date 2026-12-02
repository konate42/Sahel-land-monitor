"""Apply only the thematic classifications that can be documented."""
import numpy as np
import rasterio


def classify_factors(output, result):
    """Write thematic classes with 0 as NoData. They are not degradation labels."""
    rules = {
        "ndvi": ([.15, .30, .45, .65], -.03, 1, "Tableau NDVI du guide Togo"),
        "cumul": ([350, 500, 700, 900], 0, np.inf, "Isohyètes du guide Togo, en mm"),
        "pop": ([2, 10, 40, 100], 0, np.inf, "Seuils de densité humaine du guide Togo"),
        "chep": ([2, 10, 40, 100], 0, np.inf, "Seuils du guide Togo, appliqués au produit GLW4 adapté"),
        "granulo": ([1, 10], 0, 100, "Classes HWSD du guide Togo : <1, 1–10, >10 %"),
        "slope": ([2, 5, 15, 30], 0, np.inf, "Classes de pente du guide Togo, en degrés"),
    }
    texture_groups = ((1, 2, 3, 4, 5, 8), (6, 7, 9, 10), (11, 12, 13))
    # HWSD nominal capacity codes with unambiguous membership in the guide table.
    awc_groups = ((1, 2), (5,), (6, 7))
    categorical = {"texture": texture_groups, "awc": awc_groups}
    records = {}
    for name in result["factors"]:
        record = {"status": "non_implementee",
                  "reason": "Règle complète, paramètres locaux ou transfert de la légende non établis."}
        records[name] = record
        if name == "lulc":
            record["guide_legend"] = {"1": "Forêt", "2": "Agriculture", "3": "Savane et pâturages",
                                      "4": "Végétation éparse", "5": "Sol nu"}
        if name == "flow":
            record["reason"] = "Le facteur LS du guide emploie un Fac à 90 m. Le D8 Niger est natif à ~30 m."
        if name not in rules and name not in categorical and name != "inten":
            continue
        with rasterio.open(output / f"{name}.tif") as src:
            values = src.read(1, masked=True).filled(np.nan)
            profile = src.profile
        valid = np.isfinite(values)
        if not valid.any():
            record.update(status="indisponible", reason="Facteur source sans valeur valide.")
            continue
        classified = np.zeros(values.shape, dtype="uint8")
        if name in categorical:
            groups = categorical[name]
            for code, input_codes in enumerate(groups, 1):
                classified[np.isin(values, input_codes)] = code
            record.update(source="Table de regroupement HWSD du guide Togo", groups=groups,
                          reason=("Codes HWSD 3 et 4 non classés : le guide ne couvre pas 75 et 100 mm."
                                  if name == "awc" else "Codes 1, 2 et 3 d’érodibilité croissante."))
        elif name == "inten":
            low, high = float(values[valid].min()), float(values[valid].max())
            if low == high:
                record.update(status="indisponible", reason="Série constante : cinq intervalles distincts impossibles.")
                continue
            cuts = np.linspace(low, high, 6)[1:-1].tolist()
            source = "Cinq intervalles égaux sur l’étendue observée de la zone (guide Togo)"
        else:
            cuts, low, high, source = rules[name]
        if name not in categorical:
            valid &= (values >= low) & (values <= high)
            # The guide explicitly puts 1 in the middle gravel class.
            codes = np.searchsorted(np.asarray(cuts, dtype=values.dtype), values[valid], side="left") + 1
            if name == "granulo":
                codes[values[valid] == 1] = 2
            if name == "ndvi":
                codes = 6 - codes
            classified[valid] = codes
            record.update(thresholds=cuts, source=source,
                          reason=("Classes inversées selon le guide : 1 très dense, 5 très faible."
                                  if name == "ndvi"
                                  else "Ordre croissant. Bornes supérieures incluses sauf seuil 1 des graviers."))
        classified_cells = int(np.count_nonzero(classified))
        if not classified_cells:
            record.update(status="indisponible", classified_cells=0)
            continue
        filename = f"classes-{name}.tif"
        profile.update(dtype="uint8", nodata=0)
        with rasterio.open(output / filename, "w", **profile) as dst:
            dst.write(classified, 1)
            dst.update_tags(product="classes_thématiques", factor=name)
        record.update(status="produite", file=filename, classified_cells=classified_cells)
        result["files"].append(filename)
    result["thematic_classes"] = records
    result["thematic_indices"] = {}
    for index, weights in {
        "fse": {"chep": .6, "pop": .4},
        "re": {"cumul": .4, "inten": .6},
        "vegetation": {"ndvi": 1, "lulc": 1},
    }.items():
        missing = [name for name in weights if records[name]["status"] != "produite"]
        entry = {"weights": weights, "missing_classifications": missing,
                 "status": "indisponible" if missing else "produit"}
        result["thematic_indices"][index] = entry
        if missing:
            continue
        weighted = None
        for name, weight in weights.items():
            with rasterio.open(output / records[name]["file"]) as src:
                contribution = src.read(1, masked=True).astype("float32").filled(np.nan) * weight
                profile = src.profile
            weighted = contribution if weighted is None else weighted + contribution
        filename = f"indice-{index}.tif"
        profile.update(dtype="float32", nodata=np.nan)
        with rasterio.open(output / filename, "w", **profile) as dst:
            dst.write(weighted, 1)
            dst.update_tags(product="indice_thématique", method="somme pondérée des classes")
        entry.update(file=filename, valid_cells=int(np.count_nonzero(np.isfinite(weighted))))
        result["files"].append(filename)

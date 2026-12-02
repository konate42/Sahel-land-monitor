"""Scientific compatibility of the experimental 2025 hybrid forest."""
import json

import numpy as np
import rasterio

from .annual_raw import NDVI_PERIOD, TARGET
from .historical import sha256
from .recipes import REVISED_STUDY_FEATURES as FEATURES, REVISED_STUDY_RECIPE as RECIPE

SCHEMA = {
    "ndvi": ("1", "FEWS eVIIRS, moyenne complète de 18 composites mai–octobre, décodage (CN-100)/100"),
    "chep": ("UBT/km²", "GLW4, densités 0,8 bovins + 0,15 ovins + 0,15 caprins"),
    "Awc": ("classe HWSD 1–3", "HWSD v1.2, premier composant pédologique, groupes 1/2/3, 4/5, 6/7"),
    "granulo": ("% volume", "HWSD v1.2, T_GRAVEL du premier composant pédologique"),
    "inten": ("jours", "NOAA RFE 2.0, compte journalier strictement supérieur à 40 mm, mai–octobre"),
    "lulc": ("strate CILSS 1–5", "CILSS, cinq strates AGRHYMET documentées, plus proche voisin"),
    "pop": ("personnes/km²", "LandScan Global, somme des comptes dans une cellule de 1 km²"),
    "slope": ("degrés", "Horn UTM 32N 30 m sur MNT non comblé, moyenne à 1 km"),
    "texture": ("classe USDA HWSD", "HWSD v1.2, T_USDA_TEX_CLASS du premier composant pédologique"),
    "cumul": ("mm", "NOAA RFE 2.0, somme des 184 jours complets de mai–octobre"),
    "ls": ("1", "LS sans dimension, Fac90 D8 et pente Horn non classée, centre de cellule"),
}
CODES = {"Awc": (1, 2, 3), "lulc": (1, 2, 3, 4, 5), "texture": tuple(range(1, 14))}
MODEL_FILE = "rf-hybride-classe1.joblib"
# The original training report predates this contract. Bind the registration to its
# verified artifact and to the exact report that documents its predictor definitions.
MODEL_SHA = "c4069808bf2c5f0cab632d1796f1549f91f1bf58886eaae864ffc3948c165524"
REPORT_SHA = "9b502adab23fe8ddd30169ed6beacfe4b93aa4a62c03f0d01b77dbbdb1ce4d9a"


def schema():
    return [{"name": key, "unit": SCHEMA[key][0], "definition": SCHEMA[key][1], "dtype": "float32",
             "categories": list(CODES.get(key, ()))}
            for key in FEATURES]


def verify(model, manifest, stack):
    if model is None:
        raise ValueError("Aucun modèle RF enregistré.")
    if (sha256(model / MODEL_FILE) != MODEL_SHA
            or sha256(model / "validation-rf.json") != REPORT_SHA):
        raise ValueError("Modèle ou rapport différent du RF hybride 2025 enregistré.")
    report = json.loads((model / "validation-rf.json").read_bytes())
    if report["features"] != FEATURES or report["recipe"] != RECIPE or report["class_order"] != [1,2,3,4,5]:
        raise ValueError("Le rapport du modèle ne correspond pas au contrat.")
    if (manifest.get("recipe") != RECIPE or manifest.get("ndvi_period") != NDVI_PERIOD
            or manifest.get("feature_contract") != schema()):
        raise ValueError("Définition, unité, type ou nomenclature des prédicteurs incompatible.")
    year = int(manifest["year"])
    for key in ("ndvi", "cumul", "inten"):
        factor = manifest["factors"][key]
        period = factor.get("period", {})
        expected = 18 if key == "ndvi" else 184
        if (period.get("start") != f"{year}-05-01" or period.get("end") != f"{year}-10-31"
                or factor["input_coverage"]["available"] != expected):
            raise ValueError(f"Série saisonnière incompatible ou incomplète : {key}.")
    with rasterio.open(stack) as raster:
        tags = raster.tags()
        grid = manifest["grid"]
        if (list(raster.descriptions) != FEATURES or raster.crs.to_string() != TARGET
                or list(raster.transform)[:6] != grid["transform"]
                or raster.shape != (grid["height"], grid["width"]) or raster.res != (1000,1000)
                or tags.get("recipe") != RECIPE or tags.get("analysis_year") != str(year)
                or tags.get("ndvi_period") != NDVI_PERIOD or raster.nodata is None or not np.isnan(raster.nodata)):
            raise ValueError("Grille, année, ordre des bandes ou masque de la pile incompatible.")
        for index, feature in enumerate(schema(), 1):
            info = raster.tags(index)
            if (raster.dtypes[index-1] != feature["dtype"] or info.get("unit") != feature["unit"]
                    or info.get("definition") != feature["definition"]):
                raise ValueError(f"Contrat de bande incompatible : {feature['name']}.")
        for _, window in raster.block_windows(1):
            data = raster.read(window=window)
            complete = np.isfinite(data).all(0)
            if not np.array_equal(complete, np.isfinite(data).any(0)):
                raise ValueError("Les bandes de la pile ne partagent pas le même masque.")
            for key, codes in CODES.items():
                if not np.isin(data[FEATURES.index(key)][complete], codes).all():
                    raise ValueError(f"Nomenclature hors contrat : {key}.")
    return report


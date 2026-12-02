"""Documented methods and the scope of the AGRHYMET factor calculations."""
from datetime import date

from .annual_raw import LULC_YEAR, ndvi_indices


# The guide is the local "Guide_formation_degradationterres2015_Togo (2).ppt".
# Threshold >40 mm is documented separately in the Niger adaptation.
METHODS = {
    "ndvi": ("Composites FEWS waYY*.tif (édition exacte non attestée)",
             "Prendre les 18 composites aux indices pairs du 1er mai au 31 octobre, conserver les codes FEWS 0 à 200 et calculer (moyenne − 100)/100 sur une série complète. Dans un composite provisoire masqué, les codes 0 et 255 sont exclus. Moyenne spatiale avec couverture ≥80 %.",
             "partielle", "Le guide Togo utilise janvier–décembre, des composites E-station à 1 km et NDVI = CN × 0,004 − 0,1. Le décodage FEWS suit le fournisseur. La sélection d’un composite FEWS sur deux et la fenêtre mai–octobre imposée pour ce projet sont des adaptations."),
    "cumul": ("NOAA CPC RFE 2.0 quotidien, 0,1°, grille native EPSG:4035",
              "Somme des 184 jours du 1er mai au 31 octobre. Rejeter les valeurs négatives et les séries incomplètes, puis calculer la moyenne spatiale (couverture ≥80 %).",
              "partielle", "RFE à 0,1° et le cumul sont conformes au guide. La fenêtre mai–octobre et l’harmonisation à 1 km sont les adaptations Niger."),
    "inten": ("NOAA CPC RFE 2.0 quotidien, 0,1°, grille native EPSG:4035",
              "Sommer les indicatrices pluie >40 mm sur les 184 jours valides. Rééchantillonner au plus proche pour conserver un nombre entier de jours.",
              "partielle", "Le guide Togo et le mémoire Niger attestent le seuil strict de 40 mm. Le choix du plus proche voisin sur la grille annuelle est une adaptation."),
    "lulc": ("Sentinel-2 Esri/Impact Observatory 10 m, millésime fixe 2024",
             "Projeter au plus proche sur une sous-grille 10 m, exclure NoData et nuages (codes 0 et 10), puis prendre le mode sur 1 km avec ≥80 % de couverture. Les égalités privilégient le plus petit code.",
             "partielle", "Le guide agrège une carte GIZ/CRA du Togo en cinq strates à 1 km. La légende Esri/IO est conservée : la correspondance à la carte d’origine manque."),
    "pop": ("LandScan Global 2024, 30 secondes d’arc",
            "Masquer les comptes négatifs et sommer spatialement les comptes sur des cellules de 1 km², couverture ≥80 %.",
            "partielle", "Le guide cite LandScan 2015 à 1 km. Le millésime 2024 est une adaptation."),
    "chep": ("GLW4 2020, densités bovins, ovins et caprins, 5 minutes d’arc",
             "Masquer les valeurs négatives, moyenner spatialement chaque densité (couverture ≥80 %), puis calculer 0,8 × bovins + 0,15 × ovins + 0,15 × caprins.",
             "partielle", "La diapositive 81 atteste les coefficients ; la diapositive 82 donne les seuils 2, 10, 40 et 100 sans unité surfacique explicite pour le cheptel. Le guide cite GLiPHA 2008. Le mémoire Niger p. 23 mentionne des UBT/ha ; la recette convertit des têtes/km² en UBT/km². FAO GLEAM3-ALL-LU est une référence agrégée en LSU/km², avec une méthode distincte du calcul en UBT/km²."),
    "texture": ("HWSD 1.2, raster d’unités et table d’attributs",
                "Joindre MU_GLOBAL, sélectionner le plus petit SEQ parmi les sols, puis extraire T_USDA_TEX_CLASS. Rééchantillonnage au plus proche.",
                "partielle", "Champ et trois regroupements par érodibilité du guide confirmés. Le choix du premier composant valide est documenté comme adaptation."),
    "granulo": ("HWSD 1.2, raster d’unités et table d’attributs",
                "Joindre MU_GLOBAL, sélectionner le plus petit SEQ parmi les sols, puis extraire T_GRAVEL. Rééchantillonnage au plus proche.",
                "partielle", "Champ du guide confirmé. La sortie garde le pourcentage volumique HWSD."),
    "awc": ("HWSD 1.2, raster d’unités et table d’attributs",
            "Joindre MU_GLOBAL, sélectionner le plus petit SEQ parmi les sols, puis extraire AWC_CLASS. Rééchantillonnage au plus proche.",
            "partielle", "La sortie garde les codes FAO 1–7 (150, 125, 100, 75, 50, 15 et 0 mm/m ; mm si REF_DEPTH <100 cm). Les capacités de 75 et 100 ne rentrent dans aucun intervalle publié du guide."),
    "slope": ("MNT d’archive MNTpar2_Clip1.tif à environ une seconde d’arc",
              "Reprojeter par interpolation bilinéaire en UTM 32N à 30 m. Calculer atan(hypot(dz/dx, dz/dy)) en degrés avec le noyau de Horn 3×3 complet, puis moyenner (couverture ≥80 %).",
              "partielle", "Le MNT et la pente en degrés sont documentés. La projection et l’agrégation sont propres à la recette."),
    "flow": ("MNT d’archive MNT-par-2.tif et HydroBASINS Afrique v1c niveau 8",
             "Suivre NEXT_DOWN en amont des bassins intersectés. Vérifier la couverture du MNT, combler les dépressions, router par D8 (plus forte pente, puis drainage des plats), compter les cellules contributrices hors cellule courante. Vérifier le bilan aux exutoires et échantillonner au plus proche.",
             "partielle", "Fill et D8 sont documentés dans les traces ArcGIS du Niger. HydroBASINS délimite le domaine du calcul. La sortie compte des cellules natives, sans conversion en km² ou en débit."),
}

def document_methods(result):
    year = result["year"]
    provisional_ndvi = [source["asset"] for name, source in result["source_provenance"].items()
                        if name in result["factors"]["ndvi"]["recognized"]
                        and source["asset"].endswith("m.tif")]
    periods = {
        "ndvi": {"type": "season", "start": date(year, 5, 1).isoformat(), "end": date(year, 10, 31).isoformat(),
                 "composite_indices": list(ndvi_indices()), "provisional_composites": sorted(provisional_ndvi)},
        "cumul": {"type": "season", "start": date(year, 5, 1).isoformat(), "end": date(year, 10, 31).isoformat()},
        "lulc": {"type": "fixed", "year": LULC_YEAR},
        "pop": {"type": "fixed", "year": 2024},
        "chep": {"type": "fixed", "year": 2020},
    }
    periods["inten"] = periods["cumul"]
    for name, factor in result["factors"].items():
        source, operations, status, note = METHODS[name]
        expected = len(factor["recognized"]) + len(factor["missing"])
        factor.update(source_dataset=source, method=operations, period=periods.get(name, {"type": "static"}),
                      input_coverage={"expected": expected, "available": len(factor["recognized"])},
                      agrhymet={"status": status, "detail": note})

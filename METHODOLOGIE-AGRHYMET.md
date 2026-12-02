# Mise en œuvre AGRHYMET dans Sahel GeoDegradation

La commande annuelle utilise la recette `agrhymet-niger/3`. Elle produit les facteurs à 1 km, les reclassements thématiques documentés, les indices intermédiaires calculables et le manifeste. Le NDVI et les deux facteurs de pluie couvrent obligatoirement le 1er mai au 31 octobre. Le RF Local V1 appartient au parcours historique.

Le guide examiné est `Guide_formation_degradationterres2015_Togo (2).ppt`, complété par le mémoire de Konate Zayed pour le Niger. La recette utilise 18 composites NDVI FEWS et 184 rasters quotidiens NOAA RFE 2.0. Le manifeste donne les sources, les empreintes, les périodes, les unités, la couverture et les contrôles par facteur. [Manifeste du recalcul Niger 2025](evidence/niger-rfe-mai-octobre-2025/manifest.json) · [Essai saisonnier CHIRPS archivé](evidence/niger-mai-octobre-2025/manifest.json)

| Facteur | Calcul exécuté sur le pilote Niger | Prescription vérifiée et limites |
|---|---|---|
| NDVI | Moyenne de 18 composites FEWS de mai à octobre décodés par `(CN − 100)/100`, avec série complète par pixel, masque et moyenne spatiale. | Le guide emploie des composites décadaires E-station à 1 km de janvier à décembre, avec `CN × 0,004 − 0,1`. La fenêtre demandée pour le Niger et le décodage FEWS sont des adaptations. Les indices pairs FEWS échantillonnent les composites de 10 jours à cadence pentadaire. Le guide donne les seuils −0,03, 0,15, 0,30, 0,45, 0,65 et 1. [Documentation USGS](https://earlywarning.usgs.gov/fews/product/903/) |
| Cumul | Somme des 184 jours RFE 2.0 valides, puis moyenne spatiale en mm. Grille native 0,1° EPSG:4035. | RFE à 0,1° et cumul du guide. Fenêtre mai–octobre imposée au Niger et seuils du guide 350, 500, 700, 900 mm. Le transfert de ces seuils reste une adaptation. [Archive NOAA CPC](https://www.cpc.ncep.noaa.gov/products/international/data.shtml) |
| Jours de pluie intense | Comptage des jours RFE 2.0 strictement supérieurs à 40 mm, puis plus proche voisin pour conserver un nombre entier. Le pilote compte trois jours sur chacune des 63 cellules. | Seuil du guide appliqué. Les cinq intervalles égaux du reclassement thématique exigent une distribution non constante. |
| Occupation du sol | Tuile Sentinel‑2 Esri/Impact Observatory 2024, masque des nuages et NoData, agrégation modale à 1 km. | Le guide regroupe une carte GIZ/CRA du Togo en forêt, agriculture, savane/pâturages, végétation éparse et sol nu. La correspondance avec cette carte source manque au Niger. La légende Sentinel‑2 est conservée et l’indice de végétation reste indisponible. |
| Population | Comptes LandScan 2024 agrégés par somme sur 1 km². | Les seuils 2, 10, 40 et 100 du guide sont appliqués à la densité. Le guide cite LandScan 2015. |
| Cheptel | Densités GLW4 2020 : 0,8 × bovins + 0,15 × ovins + 0,15 × caprins. | Formule et seuils 2, 10, 40 et 100 du guide appliqués. Le guide utilise GLiPHA 2008. L’agrégat FAO GLEAM3 en LSU/km² sert de référence documentaire. |
| Texture | Extraction du champ HWSD `T_USDA_TEX_CLASS` au premier composant pédologique valide de l’unité. | Le guide regroupe 1/2/3/4/5/8, 6/7/9/10, et 11/12/13. Ces trois groupes sont appliqués dans un GeoTIFF thématique. Le choix du composant est une adaptation documentée. [HWSD 1.2](https://www.fao.org/soils-portal/data-hub/soil-maps-and-databases/harmonized-world-soil-database-v12) |
| Granulométrie | Extraction de `T_GRAVEL` en pourcentage volumique. | Seuils du guide <1 %, 1–10 %, >10 %. Les recodages du RF historique ont été retirés du parcours annuel. |
| Réserve en eau | Extraction du code natif `AWC_CLASS` (1–7) et légende des capacités HWSD. | Les classes du guide couvrent <50, 50–70 et >100 mm. Elles laissent 75 et 100 mm sans règle. Le pilote est à 100 sur l’ensemble de la zone, donc son reclassement reste indisponible. [Documentation HWSD](https://pure.iiasa.ac.at/17595/2/HWSD_Documentation.pdf) |
| Pente | MNT d’archive, bilinéaire vers UTM à 30 m, Horn en degrés et moyenne spatiale. | Seuils 2°, 5°, 15° et 30° du guide appliqués. L’implémentation Horn et la reprojection sont documentées comme choix du pilote. |
| Accumulation | Comblement des dépressions, D8 sur les bassins amont et comptage des cellules contributrices. Bilan aux exutoires contrôlé. | La chaîne de comblement, direction et accumulation correspond aux étapes du guide. Le guide donne un facteur LS qui utilise une taille de maille de 90 m. Le D8 du pilote reste à ~30 m et aucun LS conforme n’est déduit de ce raster. [HydroBASINS](https://www.hydrosheds.org/products/hydrobasins) |

Les intervalles contigus sont fermés à droite, sauf bornes explicitement indiquées par le guide. Les indices thématiques utilisent la combinaison documentée des classes. L’occupation du sol, la classe d’intensité et la réserve reclassée empêchent l’intégration complète sur ce pilote. Le support présente aussi deux jeux de poids pour l’indice potentiel et n’atteste pas les seuils numériques de la classification manuelle finale. La chaîne ne choisit pas une pondération ou une classification finale par défaut.

| Ressource d’apprentissage | Vérification |
|---|---|
| `Base_de_donnée_F.csv` | 166 points terrain datés de septembre 2026, 51 en classe 2, 67 en classe 3, 30 en classe 4, 18 en classe 5. Classe 1 absente et aucun point dans le pilote. |
| `Data_djibo.csv` | 538 lignes pour 530 coordonnées, classes 2 à 5. Le champ `Classified` concorde avec la carte multicritère sur les 538 lignes. Les 538 horodatages GPS de septembre 2026 sont retrouvés par coordonnées et identifiant du waypoint. Le champ `GrndTruth` du shapefile associé diffère sur 53 lignes. La provenance de ces différences reste indéterminée. |
| `Djibo/Synthèse.csv` | 538 lignes GPS de septembre 2026 et 530 coordonnées, sans étiquette de dégradation. |
| `Dataset_Stratifie_Final_Sahel.csv` | 687 points stratifiés et cinq classes. Les étiquettes viennent de la carte multicritère selon le mémoire. Date absente et aucun point dans le pilote. |

[Inventaire des sources et empreintes](evidence/agrhymet-training-sources.json)

La préparation des relevés 2026 calcule les facteurs sur les cellules de 1 km qui contiennent les observations, regroupées par emprises maximales de 60 km. L’extraction conserve les valeurs disponibles par facteur et exige les onze valeurs pour admettre une ligne. Elle écarte les pixels aux étiquettes contradictoires et conserve une observation par pixel. Quand les classes observées couvrent assez de blocs spatiaux, elle évalue un RF exploratoire sur des prédictions hors pli et rapporte la matrice de confusion, l’accuracy, la précision, le rappel et le F1.

## Résultats Niger 2025 et apprentissage 2026

Les onze GeoTIFF et la pile du pilote RFE 2025 ont 63 cellules valides communes. Le NDVI varie de 0,143 à 0,319 et le cumul de 552,3 à 555,7 mm. Les couches thématiques et le manifeste décrivent les reclassements effectivement calculés. [Pile de onze bandes](evidence/niger-rfe-mai-octobre-2025/predictors.tif)

La saison 2026 emploie les 184 jours RFE et 18 composites FEWS, dont deux éditions provisoires masquées en octobre. Le pipeline exclut les codes masqués 0 et 255 des éditions provisoires, maintient l’exigence de série complète par pixel et consigne les éditions dans la provenance. La fenêtre mai–octobre s’applique aux dates des composites sélectionnés. Le lissage temporel effectué en amont par l’USGS utilise des périodes voisines. [Documentation USGS sur le lissage et les éditions intermédiaires](https://earlywarning.usgs.gov/fews/product/903/)

Sur les 166 relevés des 21 zones, dix facteurs sont valides aux 166 points. Le D8 est disponible à 37 points. Cinq zones dépassent l’emprise du MNT, six nécessitent un routage de plus de 40 millions de cellules et deux ont des cellules manquantes dans le MNT amont. Quatre relevés appartiennent à des pixels aux étiquettes contradictoires. Les 35 observations admises se répartissent en 12, 11, 8 et 4 pour les classes 2 à 5. [Extraction complète](evidence/apprentissage-rfe-niger-2026/training-samples.csv) · [Base utilisée pour l’apprentissage](evidence/apprentissage-rfe-niger-2026/training-admitted.csv)

Le RF exploratoire de 200 arbres atteint 42,9 % d’exactitude et un F1 macro de 0,341 sur trois plis de blocs spatiaux de 20 km. Aucun relevé de classe 5 n’a été correctement classé hors pli. La classe 1 est absente des observations terrain. La publication cartographique reste bloquée. [Modèle](evidence/apprentissage-rfe-niger-2026/exploratory-rf.joblib) · [Matrice de confusion, précision, rappel et F1](evidence/apprentissage-rfe-niger-2026/training-report.json)

## Apprentissage à partir des deux exports cartographiques

Les classes des deux CSV correspondent exactement aux 1 225 valeurs échantillonnées dans le raster multicritère. La trace rattache ce raster à un indice de végétation 2025. Les facteurs d’apprentissage sont donc recalculés pour mai–octobre 2025 sur 136 emprises. Le millésime de tous les intrants de la carte source reste incomplet dans la documentation. Les anciens prédicteurs des CSV sont écartés. [Audit et traces](evidence/harmonisation-2025-2026/audit-sources.json)

Le D8 par domaine amont a récupéré 255 cellules supplémentaires. Après filtrage des conflits, des doublons et du tampon terrain, 521 pixels ont servi à l’apprentissage, dont 127 de Djibo et 394 du stratifié. Le seul pixel de classe 1 provient du stratifié. Les 35 relevés terrain complets de septembre 2026 sont réservés au test de ce modèle, à au moins 20 km projetés des points d’apprentissage. Ils avaient déjà servi dans l’expérience terrain antérieure. [Base harmonisée](evidence/harmonisation-2025-2026/base-harmonisee.csv)

Les deux sources pondérées obtiennent 68,7 % d’exactitude en cinq plis cartographiques spatiaux. Le stratifié seul atteint 65,6 % sur les mêmes points test. L’évaluation terrain donne 40,0 % d’exactitude et un F1 macro de 0,386 sur les quatre classes observées. Ce test combine un changement de source d’étiquette et un changement de millésime des facteurs. Sur les 63 cellules du pilote, la carte expérimentale prédit 4 cellules en classe 3, 11 en classe 4 et 48 en classe 5. [Validation détaillée](evidence/harmonisation-2025-2026/validation-rf.json) · [GeoTIFF expérimental](evidence/harmonisation-2025-2026/carte-experimentale/prediction.tif)

Le composite de recouvrement `wa2526.tif` téléchargé chez l’USGS a la même grille, la même valeur NoData et les mêmes pixels que l’archive locale. Le fichier encodé a une empreinte différente. [Comparaison des sources NDVI](evidence/agrhymet-ndvi-source-check.json)

## RF hybride avec récupération de la classe 1

Les 87 identifiants viennent du stratifié et restent dans l’inventaire. Les tuiles d’altitude Skadi à une seconde d’arc comblent uniquement les lacunes du MNT natif. Le 95e percentile des écarts absolus sur les recouvrements D8 mesurés est nul. Le comblement des dépressions et le comptage des cellules amont utilisent les domaines HydroBASINS complets. Les fenêtres sont plafonnées à 60 millions de cellules. Les facteurs climatiques de référence sont ceux de mai–octobre 2025. [Traçabilité de la récupération](evidence/rf-hybride-classe1/recuperation-classe1.json) · [Terrain Tiles AWS](https://registry.opendata.aws/terrain-tiles/)

Les onze facteurs sont disponibles pour 32 points de classe 1 sur 87. Deux points complets partagent une cellule et 31 pixels sont retenus. L’unité HWSD 1972 correspond à `WR`, une unité d’eau intérieure sans sol. Elle exclut 54 candidats. Le dernier point dépend d’une fenêtre amont de 378,6 millions de cellules. [Inventaire des 87 points](evidence/rf-hybride-classe1/recuperation-classe1.csv) · [Documentation HWSD 1.2](https://pure.iiasa.ac.at/17595/2/HWSD_Documentation.pdf)

Le modèle combine 551 pixels cartographiques et huit points terrain de concordance documentaire. Quatre relevés documentaires sont réservés au contrôle, à 21,4 km projetés au minimum de l’apprentissage. Le contrôle terrain couvre les classes 2 et 3 et sa certification individuelle reste à établir. Deux composites NDVI terrain 2026 sont provisoires. L’exactitude atteint 70,8 % sur les étiquettes cartographiques hors pli et 25,0 % sur les quatre relevés réservés. La carte expérimentale du pilote porte la mention « non validée sur le terrain pour la classe 1 ». [Validation](evidence/rf-hybride-classe1/validation-rf.json) · [Carte expérimentale](evidence/rf-hybride-classe1/carte-experimentale/prediction.tif)

Depuis le dossier du projet, après [configuration](README.md) :

```powershell
python -m sahelgeo.pipeline --zone examples/annual-pilot.geojson --year 2025 --archives examples/archives-niger-2025.json
```

Ajouter `--offline` pour utiliser les archives et le cache vérifiés. Le WebGIS applique la même fenêtre saisonnière lorsque la zone et l’année sont sélectionnées.


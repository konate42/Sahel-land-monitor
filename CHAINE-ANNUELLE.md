# Chaîne annuelle du pilote Niger 2025

Le [manifeste consolidé](evidence/annual-consolidated-2025/manifest.json) et le [rapport RF](evidence/annual-consolidated-2025/rf-compatibility.json) présentent la recette annuelle et les contrôles utilisés par le WebGIS. Les valeurs ci-dessous décrivent la comparaison historique réalisée avant cette consolidation.

Le [pilote près de Niamey](examples/annual-pilot.geojson) a produit onze facteurs sur 63 cellules communes de 1 km² en EPSG:6933. La [pile GeoTIFF](evidence/annual-eleven-2025/predictors.tif) utilise l’ordre des variables de l’artefact RF Local V1 et porte le tag `rf_compatible=unverified`. Le [manifeste](evidence/annual-eleven-2025/manifest.json) contient les unités, périodes, empreintes des sources, contrôles NoData, distributions et écarts. Le [journal](evidence/annual-eleven-2025/execution.log) trace l’exécution.

La chaîne lit les onze rasters historiques uniquement pour contrôler la compatibilité. Les empreintes des rasters de référence sont refusées en entrée de préparation. Aucun RF annuel n’a été exécuté. La tâche annuelle expose les facteurs et les diagnostics. La carte finale, les superficies par classe et les exports de classification dépendent d’une validation RF encore bloquée.

## Données, calculs et résultats

La colonne RF décrit 64 paires aux centres de la grille native du modèle. Les facteurs calculés sur EPSG:6933 sont échantillonnés au plus proche à ces centres. Les valeurs « écart moyen » sont des écarts absolus moyens. Les comparaisons sur les 63 centres de la grille de calcul sont également dans le manifeste.

| GeoTIFF | Entrée brute et période | Traitement exécuté et vérification méthodologique | Comparaison RF Local V1 |
| --- | --- | --- | --- |
| [NDVI](evidence/annual-eleven-2025/ndvi.tif) | 18 composites d’archive `wa25*.tif`, mai–octobre 2025. Révision du produit non attestée par l’archive. | Masque de validité, minimum 15 composites valides, moyenne temporelle et conversion `(valeur − 100) / 100`, puis moyenne spatiale. La moyenne de composites est documentée dans le mémoire. La fenêtre du guide et l’export RF exact restent à rapprocher. | 0/64 égales. Écart moyen 0,02387, NDVI sans unité. |
| [Cumul](evidence/annual-eleven-2025/cumul.tif) | CHIRPS v3 SAT 0,05°, 184 jours du 1er mai au 31 octobre 2025. 183 fichiers d’archive et un GeoTIFF final acquis en ligne. | Rejet des masques binaires et des précipitations négatives. Somme en mm seulement sur saison complète, puis moyenne spatiale. Le cumul saisonnier est documenté. L’édition exacte des fichiers d’archive et le rééchantillonnage RF restent à confirmer. | 14/64 égales. Écart moyen 3,193 mm. |
| [Pluie intense](evidence/annual-eleven-2025/inten.tif) | Même série CHIRPS. | Somme des indicatrices `pluie > 40 mm` sur saison complète. Seuil strict confirmé dans le mémoire Niger. La reprojection par moyenne peut fractionner les comptes en bordure des pixels CHIRPS. | 64/64 égales, un jour partout. Vérifier sur des zones où le nombre varie. |
| [Occupation du sol](evidence/annual-eleven-2025/lulc.tif) | Tuile d’archive Sentinel-2 10 m Esri/Impact Observatory `31P_20240101-20241231.tif`. Référence fixe 2024. | Reprojection au plus proche sur la sous-grille 10 m, masque des nuages et NoData, mode par cellule de 1 km à partir de 80 % de couverture. L’agrégation à 1 km est cohérente avec le support de formation. La légende Niger exacte reste à retrouver. | Code 11 partout, hors plage sur 64/64. Le RF attend ici des codes 1 à 5. Un intermédiaire historique en cinq classes concorde à 39/64 par échantillonnage direct. |
| [Population](evidence/annual-eleven-2025/pop.tif) | LandScan Global 2024, grille native 30 secondes d’arc. Référence fixe. | Valeurs non négatives, somme spatiale vers cellules de 1 km². Le support cite LandScan 2015 à 1 km. Version 2024 et agrégation de ce pilote à distinguer du traitement historique. | 11/64 égales. Écart moyen 21,982 entre la densité produite et la valeur historique échantillonnée. |
| [Cheptel](evidence/annual-eleven-2025/chep.tif) | COG GLW4 2020 bovins, ovins, caprins, 5 minutes d’arc, téléchargés depuis le catalogue CGIAR. | Densités positives ou nulles par espèce, moyenne spatiale en projection équivalente, puis `0,8 × bovins + 0,15 × ovins + 0,15 × caprins`, en UBT/km². Formule confirmée dans le support. Le support cite GLiPHA 2008, avec un autre millésime et une autre résolution. | 0/64 égales. Écart numérique moyen 33,885. La couche d’archive `GLW4-2020.D-DA.GLEAM3-ALL-LU.tif` reproduit les **14 511/14 511** valeurs historiques sur leur grille native. Le calcul à trois espèces ne reproduit pas cette entrée. |
| [Texture](evidence/annual-eleven-2025/texture.tif) | HWSD, raster global `hwsd.bil` et table `HWSD_DATA.csv`, statiques. | Jointure `MU_GLOBAL`, sélection du premier `SEQ`, champ `T_USDA_TEX_CLASS` documenté. Recodage RF vérifié, puis plus proche voisin. Une valeur brute 13 devient 2. | 64/64 égales sur le pilote. 1 451 248/1 451 248 sur la grille historique des sols. |
| [Granulométrie](evidence/annual-eleven-2025/granulo.tif) | Même HWSD. | Champ `T_GRAVEL` documenté, recodage RF vérifié. Une valeur brute 4 devient 2. | 64/64 sur le pilote. 1 451 248/1 451 248 sur la grille des sols. |
| [Réserve en eau](evidence/annual-eleven-2025/awc.tif) | Même HWSD. | Champ `AWC_CLASS` documenté, recodage RF vérifié. La sortie est un code RF. Exemple, le code HWSD 6 devient 1. | 64/64 sur le pilote. 1 451 248/1 451 248 sur la grille des sols. |
| [Pente](evidence/annual-eleven-2025/slope.tif) | MNT natif ~30 m `MNTpar2_Clip1.tif`, statique, fichier retrouvé dans la trace ArcGIS. Version amont non attestée. | Rééchantillonnage bilinéaire vers la grille métrique 30 m en UTM 32N, opérateur de Horn sur voisinage valide et agrégation par moyenne. Les degrés et le MNT sont confirmés par la trace `Slope … DEGREE 1 PLANAR METER`. La projection et l’agrégation exactes du RF restent à reproduire. | 0/64 égales. Écart moyen 0,916°. |
| [Accumulation](evidence/annual-eleven-2025/flow.tif) | Même MNT. | Comblement des dépressions, direction D8 au plus fort gradient, routage des plats et comptage des cellules amont hors cellule courante sur la grille native du MNT. Plus proche voisin vers la grille cible. Les métadonnées `fill.tif.xml` et `flowd_tif/metadata.xml` attestent Fill et FlowDirection D8 avec sorties forcées aux bords. Le tampon de 25 km est une fenêtre de calcul du pilote. Les bassins amont complets et la chaîne de rééchantillonnage historique restent à reproduire. | 11/64 égales. Maximum calculé 410 cellules amont, contre 650 635 dans le raster RF. Écart moyen 20 385. |

Les contrôles de source rejettent les valeurs ou codes non reconnus, conservent le NoData et masquent les cellules de couverture insuffisante. Le contrôle HWSD a recomposé les trois grilles directement à partir du BIL et du CSV avant de comparer chaque cellule valide historique. Les règles de codage sont dans [soil_rf_codes.json](sahelgeo/soil_rf_codes.json), les comptes dans [soil-encoding-verification.json](evidence/soil-encoding-verification.json) et la vérification de la provenance du cheptel dans [livestock-source-verification.json](evidence/livestock-source-verification.json).

## Sources méthodologiques

Support local `Guide_formation_degradationterres2015_Togo (2).ppt`, mémoire Niger de Konate Zayed et historiques ArcGIS du Niger. Le support vise le Togo et contient des versions de source et des reclassements multicritères propres à cet exercice. L’implémentation réutilise les opérations attestées et documente les adaptations du pilote. Les tables multicritères du Niger retrouvées dans les XML ArcGIS restent distinctes des tables vérifiées pour le RF. La conformité intégrale de la recette annuelle au guide et à l’entrée du RF n’est pas établie.

- [Documentation CHIRPS v3](https://www.chc.ucsb.edu/data/chirps3)
- [USGS FEWS NET et conversion NDVI eVIIRS](https://earlywarning.usgs.gov/fews/product/904/)
- [Série Sentinel-2 10 m Esri / Impact Observatory](https://www.esri.com/arcgis-blog/products/arcgis-living-atlas/imagery/global-land-cover-updates)
- [Densités GLW4 2020 FAO, distribution CGIAR](https://cgiar-climate-data-hub.github.io/catalog/glw4-2020/)
- [Routage D8 ArcGIS](https://doc.arcgis.com/en/arcgis-online/analyze/how-flow-direction-works.htm) et [accumulation amont](https://doc.arcgis.com/en/arcgis-online/analyze/flow-accumulation-mv-ra.htm)

## Lancer le calcul

Configurer les archives côté serveur une fois, selon le [README](README.md). La zone et l’année suffisent ensuite.

```powershell
& .\.venv\Scripts\python.exe -m sahelgeo.pipeline --zone examples/annual-pilot.geojson --year 2025
```

Les archives servent automatiquement pour le NDVI, les tuiles d’occupation du sol 2024, LandScan, HWSD, le MNT et les jours CHIRPS déjà présents. CHIRPS et les COG GLW4 requis sont téléchargés à la demande ou relus depuis le cache vérifié. La chaîne testée suppose ces archives serveur. Les résultats vont sous `data/runs/`, avec possibilité d’indiquer `--output`.

## Points bloquants avant la carte

1. Récupérer la règle Niger de passage des tuiles Sentinel-2 à l’occupation du sol du RF, avec son rééchantillonnage exact. Tester une zone qui contient plusieurs classes.
2. Résoudre la divergence de définition du cheptel. La formule du support et la couche effectivement lue par le RF donnent deux variables différentes sur les données vérifiées.
3. Traiter le domaine hydrologique amont, puis comparer les valeurs aux étapes ArcGIS natives et à 150 m avant le passage à la grille RF. Vérifier également les différences de NDVI, population et pente et confirmer les résultats pluviométriques sur des zones contrastées.

Aucun fichier, modèle, volume ou service de Sahel Land Monitor n’a été modifié. Le modèle Local V1 livré est celui déjà copié dans le projet indépendant.

## Tests exécutés

- Commande annuelle sur les données réelles du pilote, avec les archives configurées et la comparaison aux onze références. Onze GeoTIFF individuels, pile à onze bandes, manifeste et journal produits.
- Quatre tests Python réussis avec `python -m unittest discover -s tests -v`, dont le contrôle de la pile annuelle et deux cas unitaires du calcul D8.
- Test réel dans Chrome sur le service local de test au port 8093. Sélection du pilote, soumission HTTP 202, suivi, onze facteurs affichés, douze GeoTIFF exposés (facteurs et pile) et téléchargement effectif de la pile. L’API a renvoyé HTTP 404 pour la carte de prédiction annuelle. Le fond de carte externe était neutralisé pendant ce test.

# Sahel GeoDegradation

WebGIS local d’analyse multiannuelle et multizone. La chaîne révisée calcule onze facteurs sur la grille AGRHYMET de 1 km et applique le RF hybride expérimental de 2025 quand les prédicteurs satisfont son contrat. Le RF Local V1 reste accessible par la reproduction historique.

Voir [la notice multiannuelle et multizone](AUTOMATISATION-MULTIZONE.md) et [le bilan AGRHYMET](METHODOLOGIE-AGRHYMET.md).

## Démarrer sous Windows

Depuis ce dossier, avec Python 3.11 et PowerShell.

```powershell
python -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r requirements.txt
$env:SAHELGEO_ARCHIVES = (Resolve-Path .\examples\archives-niger-2025.json).Path
$env:SAHELGEO_HISTORICAL = 'D:\STAGE_AGRHYMET\ESSAIE-AGRHYMET\CRASTE_LF'
& $py -m uvicorn sahelgeo.api:app --host 127.0.0.1 --port 8092
```

Ouvrir [le WebGIS local](http://127.0.0.1:8092/). Tracer un rectangle, sélectionner une zone ou importer un shapefile ZIP ou un GeoJSON WGS84, puis choisir l’année. La chaîne révisée travaille par blocs et reprend les points de contrôle après interruption. La couverture des sources et le stockage disponible déterminent l’emprise exploitable. L’API est documentée dans [Swagger](http://127.0.0.1:8092/docs).

Les archives du pilote se trouvent sur le disque D: de ce poste. Adapter leurs chemins sur un autre poste. Le serveur récupère les sources distantes disponibles et vérifie les fichiers mis en cache. Le bouton de reproduction historique dépend de `SAHELGEO_HISTORICAL`.

Si Windows transmet un ancien `PROJ_LIB` provenant de PostGIS, fixer PROJ pour ce terminal avant de lancer la commande.

```powershell
$env:PROJ_DATA = & $py -c "from pathlib import Path; import rasterio; print(Path(rasterio.__file__).parent / 'proj_data')"
$env:PROJ_LIB = $env:PROJ_DATA
```

## Rejouer les pilotes historiques en ligne de commande

Les chemins `--output` désignent de nouveaux dossiers. La commande annuelle s’utilise avec `--zone` et `--year` après configuration des archives côté serveur. Pour le pilote sur ce poste, la commande complète est la suivante.

```powershell
& $py -m sahelgeo.pipeline --zone examples/annual-pilot.geojson --year 2025 --archives examples/archives-niger-2025.json
```

Le NDVI moyen utilise 18 composites du 1er mai au 31 octobre. Le cumul et les jours de pluie intense utilisent les 184 rasters RFE 2.0 quotidiens de la même fenêtre. Le cache conserve les fichiers, leurs empreintes et la provenance des téléchargements. Les résultats CLI sont placés dans `data/runs/`. L’option `--offline`, ou `SAHELGEO_OFFLINE=1` dans le WebGIS, utilise les archives et le cache vérifié. Un dossier contenant les GeoTIFF natifs RFE peut être fourni sous la clé d’archive `rfe_dir`.

Chaque traitement annuel livre onze GeoTIFF, `predictors.tif`, `manifest.json` et le journal. Un facteur indisponible est représenté par un GeoTIFF entièrement NoData, marqué comme tel. Les fichiers `classes-*.tif` correspondent aux reclassements thématiques applicables. Le manifeste détaille les sources, les paramètres, les unités, la période, la couverture et les écarts avec le guide.

Pour préparer les zones des relevés de 2026 et extraire les facteurs de la même année, définir `$labels` sur le chemin de `Base_de_donnée_F.csv`, puis exécuter la commande suivante.

```powershell
& $py -m sahelgeo.training --prepare-year 2026 --labels $labels --label-origin field --provenance "Campagne Niger de septembre 2026" --archives examples/archives-niger-2025.json --output data/terrain-2026
```

La commande écrit `training-samples.csv`, `training-admitted.csv` et `training-report.json`. Les champs vides indiquent les facteurs indisponibles. Si les données suffisent, elle écrit le modèle exploratoire `exploratory-rf.joblib`. Fournir `--run` pour chaque dossier de facteurs de la même année afin de relancer l’apprentissage seul. Pour compléter les facteurs après la publication de nouvelles sources, fournir `--resume-zones` avec l’ancien dossier `zones` et un nouveau dossier de sortie. La reprise vérifie la recette, la géométrie, l’année et les empreintes des sources avant de réutiliser un facteur.

## Rejouer l’harmonisation des deux sources

Depuis le dossier du projet, définir `$stage` sur la racine des archives et `$cache` sur le cache des sources brutes. Les CSV cartographiques sont contrôlés contre leur raster d’origine. Seuls leurs codes cibles sont utilisés. Les facteurs 2025 sont recalculés et les relevés 2026 servent de validation réservée.

```powershell
$stage = 'D:/STAGE_AGRHYMET'
$resultats = 'evidence/harmonisation-2025-2026'
& $py -m sahelgeo.harmonize `
  --source "$stage/Terrain_validation/GPS_Niger" `
  --gps "$stage/Terrain_validation/Djibo/Synthèse.csv" `
  --label-map "$stage/ESSAIE-AGRHYMET/CILSS1/Niger/Indice_de_degradation_reclass_Nige_limit_Cilss.tif" `
  --label-lineage "$stage/ESSAIE-AGRHYMET/CILSS1/Indice_deg/Indice_de_degradation_Cilss.tif.xml" `
  --field evidence/apprentissage-rfe-niger-2026/training-samples.csv `
  --archives examples/archives-niger-2025.json --cache $cache --output $resultats `
  --workers 4 --refine-flow
```

Ajouter `--offline` si les sources ont déjà été mises en cache. Le GeoTIFF pilote peut être produit avec la commande suivante après entraînement. Le WebGIS affiche le bouton de la carte expérimentale lorsque les produits sont présents dans le dossier attendu.

```powershell
& $py -m sahelgeo.experimental_map --training $resultats `
  --pilot evidence/niger-rfe-mai-octobre-2025 --output "$resultats/carte-experimentale"
```

## Exécuter la zone d’étude originale du Niger

La commande nationale lit directement `Limite_Niger.shp.zip`. Elle utilise la grille équivalente de 1 km et reprend les calculs terminés dans `checkpoints`. Les facteurs LULC et pente sont calculés par blocs. Le D8 emploie le MNT natif et un fichier mappé sur disque pour chaque domaine amont complet.

Depuis le dossier du projet, définir `$cache` sur le cache contenant les sources brutes et `$reconciliation` sur le CSV documentaire des 166 relevés.

```powershell
$study = 'D:/STAGE_AGRHYMET/ESSAIE-AGRHYMET/Limite_Niger.shp.zip'
$archives = 'examples/archives-niger-2025.json'
$out = 'evidence/niger-complet-2025'
$dem = 'D:/STAGE_AGRHYMET/ESSAIE-AGRHYMET/Niger/Input/MNT/MNT-par-2.tif'
$basins = Join-Path $cache 'hydrobasins/hybas_af_lev08_v1c.zip'
$tiles = Join-Path $cache 'skadi-1arcsec'
$scratch = Join-Path $cache 'niger-d8-scratch'
$engine = Join-Path (Resolve-Path $cache).Path 'D8Disk.exe'
$source = (Resolve-Path 'sahelgeo/D8Disk.cs').Path
& 'C:/Windows/Microsoft.NET/Framework64/v4.0.30319/csc.exe' /nologo /optimize /unsafe /platform:x64 "/out:$engine" $source

& $py -m sahelgeo.study_factors --study $study --archives $archives --cache $cache --output $out
& $py -m sahelgeo.study_flow --study $study --dem $dem --basins $basins --cache $tiles --prefetch-only
& $py -m sahelgeo.study_factors --study $study --archives $archives --cache $cache --output $out --slope-tiles $tiles
& $py -m sahelgeo.study_flow --study $study --dem $dem --basins $basins --cache $tiles --output $out --scratch $scratch --engine $engine
& $py -m sahelgeo.study_outputs --output $out --tiles $tiles --existing evidence/harmonisation-2025-2026 --previous-hybrid evidence/rf-hybride-classe1 --reconciliation $reconciliation
```

Conserver le même exécutable lors d’une reprise du D8. Le manifeste consigne les domaines calculés, les limites de couverture du MNT et l’origine des tuiles complémentaires. La carte et les exports sont disponibles dans le WebGIS via **Afficher la carte de la zone d’étude 2025** lorsque le rapport et l’archive des facteurs sont présents.

## Docker

```powershell
docker compose up --build
```

Le service `geodegradation` écoute sur `127.0.0.1:8092` et utilise le volume `sahel-geodegradation-data`. Pour activer les archives dans Docker, monter les sources en lecture seule dans le conteneur et fournir un JSON dont les chemins correspondent à ces montages, puis définir `SAHELGEO_ARCHIVES` et `SAHELGEO_HISTORICAL` dans une surcharge Compose. Cette installation locale utilise un seul processus Uvicorn et un seul worker de traitement. Les états et résultats restent sur disque. Le service marque les tâches inachevées comme interrompues au redémarrage.

## Modules

- `historical.py`, `trees.py`, `recipes.py`, `areas.py`, `exports.py` et `local_sources.json` adaptent l’inférence historique et ses exports. Le modèle, l’ordre de ses variables, les codes de sortie, la grille native et les onze SHA-256 attendus sont vérifiés. Échantillonnage natif au plus proche, aucune mise à l’échelle ni imputation. Les superficies sont calculées par intersection géodésique.
- `acquisition.py` résout les archives administrées et télécharge le RFE 2.0 quotidien, les composites FEWS, HydroBASINS et les trois couches de densité GLW4 2020. Cache sous verrou, reprise HTTP sur ETag fort et vérification des GeoTIFF. Une saison incomplète bloque le calcul pluviométrique.
- `annual_raw.py` extrait les attributs HWSD, agrège les tuiles Sentinel-2 et assemble les onze facteurs à 1 km. `hydrology.py` recalcule les cellules amont par D8 à partir du MNT natif.
- `pipeline.py`, `annual_checks.py` et `agrhymet_classes.py` coordonnent le calcul, les reclassements documentés et le manifeste.
- `training.py` prépare les cellules des observations, extrait les facteurs de la même année et évalue un RF exploratoire sur les classes disponibles par blocs spatiaux si les données suffisent.
- `api.py` et `web/` fournissent FastAPI, le suivi des tâches et les fiches téléchargeables. Leaflet est servi localement et le fond OpenStreetMap dépend du réseau.

Le traitement D8 utilise les sous-bassins amont HydroBASINS Afrique v1c, niveau 8. Le ZIP est acquis et mis en cache par le pipeline. Le paramètre d’archive `hydro-dem-30m.tif` désigne le MNT WGS84 à une seconde d’arc qui couvre tout le domaine calculé. Le pipeline refuse une emprise hors du MNT, des pixels NoData dans le domaine ou une fenêtre native supérieure à 40 millions de cellules. Le MNT de pente est configuré séparément sous `dem-30m.tif`.

Voir [le bilan AGRHYMET](METHODOLOGIE-AGRHYMET.md) et [les essais historiques](VALIDATION.md).

## Rejouer la révision AGRHYMET de la zone d’étude

La recette versionnée agrhymet-niger/4-etude réutilise les huit facteurs vérifiés du dossier initial. L’occupation du sol provient de l’archive CILSS à cinq strates attestée par la carte et la trace ArcGIS, avec un millésime non attesté. Le code 0 reste NoData. La réserve disponible exploite les capacités nominales HWSD : 100 à 150 → élevée, 50 à moins de 100 → moyenne, moins de 50 → faible. Les codes HWSD 3 (100) et 4 (75) suivent les groupes explicites de la diapositive 47. Les libellés d’intervalles du guide restent contradictoires.

Le D8 natif à environ 30 m est conservé. Le LS nécessite un Fac et une pente calculés sur la même grille métrique de 90 m. Le module topography90 réutilise le moteur sur disque et crée des points de reprise par domaine distincts du D8 natif. Sa sortie flow90.tif contient les comptages de 90 m échantillonnés sur la grille cible, et ls.tif le facteur sans dimension. Il n’y a pas de conversion du D8 à 30 m par changement d’échelle.

Depuis le projet, renseigner les chemins de la section précédente, puis exécuter :

    $baseline = 'evidence/niger-complet-2025'
    $lsOutput = Join-Path $cache 'ls90'
    $lsScratch = Join-Path $cache 'ls90-scratch'
    $cover = 'D:/STAGE_AGRHYMET/ESSAIE-AGRHYMET/CILSS1/Occupation_Sol_CILSS_New_1km_Pays.tif'
    & $py -m sahelgeo.topography90 --study $study --dem $dem --basins $basins --cache $tiles --scratch $lsScratch --engine $engine --baseline $baseline --output $lsOutput
    & $py -m sahelgeo.study_revision --baseline $baseline --hydro $lsOutput --cover $cover --cover-evidence examples/strates-cilss-etude-2025.json --previous-model evidence/rf-hybride-classe1 --cache $cache --output evidence/niger-complet-2025-revise

Le RF révisé emploie onze bandes, dont LS, les strates CILSS et la classe AWC révisée. Les étiquettes du jeu hybride précédent sont conservées. Les valeurs de chaque point sont réextraites et les exclusions sont consignées. La saison 2026 est recalculée pour les points terrain. L’inférence vérifie la recette, l’ordre des bandes et l’empreinte de la pile d’étude. Le WebGIS propose la révision lorsque tous ses exports sont présents. Le dossier initial reste disponible pour la comparaison.



## Automatiser un secteur avec la recette révisée

La configuration examples/automatisation-revisee.json référence l’archive LULC et la production de référence LS90. Le parcours annuel révisé recalcule les facteurs du secteur depuis les sources disponibles. Il reprend le LS90 statique sur la grille validée par son empreinte, sans relancer de routage. L’emprise est limitée à 4 096 cellules et la disponibilité de LS reste limitée au support vérifié.

    & $py -m sahelgeo.revised_annual --year 2026 --zone chemin/secteur.geojson --config examples/automatisation-revisee.json --archives examples/archives-niger-2025.json --cache $cache --model evidence/niger-complet-2025-revise/modele --output chemin/test-2026 --offline

Pour utiliser cette recette dans le WebGIS, régler SAHELGEO_REVISED_CONFIG, SAHELGEO_ARCHIVES et, si utile, SAHELGEO_CACHE et SAHELGEO_REVISED_MODEL avant le démarrage. Le statut bloque la carte si le modèle, la saison, l’ordre des variables ou l’empreinte de la pile diffèrent du rapport RF. Les facteurs restent téléchargeables. Le modèle existant est approuvé pour la pile expérimentale 2025 de la zone originale. Les résultats historiques et révisés 2025 restent archivés.

Les diapositives 81–82 du guide attestent les coefficients 0,8/0,15/0,15 et les seuils 2/10/40/100 du cheptel. Elles ne donnent pas d’unité surfacique explicite pour ces seuils. Les COG GLW4 sont en têtes/km² et le calcul est en UBT/km². Le mémoire Niger p. 23 mentionne UBT/ha. La conversion divise simultanément densité et seuils par 100. Le prédicteur et les classes 2025 n’ont pas changé.

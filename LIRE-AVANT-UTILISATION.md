# Sahel GeoDegradation — Version finale

Cette archive provient du dossier de travail actuel. Elle conserve le code, les tests, les configurations, les modèles, les facteurs et les produits historiques du projet. Elle inclut les exports et comparaisons nationaux 2024–2026, les analyses locales enregistrées dans data/jobs et leurs points de reprise. Les métadonnées et les rapports conservent la mention scientifique « Carte expérimentale — validation terrain incomplète ».

## Démarrer après extraction sous Windows

Extraire entièrement le ZIP dans un dossier accessible en écriture. Depuis la racine du projet, avec Python 3.11, installer les dépendances une fois, puis utiliser le lanceur Windows :

~~~powershell
py -3.11 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\windows\WebGIS.ps1 -Action Start
~~~

Ouvrir http://127.0.0.1:8092/. Le tableau de bord, le comparateur et les exports publiés s'appuient sur evidence/. Le fond OpenStreetMap dépend d'Internet. Pour arrêter :

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\windows\WebGIS.ps1 -Action Stop
~~~

Pour le double-clic, créer deux raccourcis Windows vers powershell.exe avec les arguments ci-dessus, en indiquant le chemin absolu du script extrait. Les raccourcis .lnk de la machine d'origine pointent vers son dossier actif et ne sont pas inclus. La référence de la zone standard est embarquée dans sahelgeo/rf-niger-reference.geojson. Importer un GeoJSON WGS84 ou un Shapefile ZIP pour changer de zone. Le bouton « Revenir à la zone standard » restaure la limite du Niger. Les instructions historiques du README d'origine qui mentionnent le dessin d'un rectangle décrivent une ancienne interface.

## Données et emplacements pour reproduire les calculs

Les cartes et produits archivés sont consultables sans reconstituer les archives brutes. Pour lancer de nouvelles analyses ou reproduire les anciens traitements sur une autre machine, adapter une copie de examples/archives-niger-2025.json et de examples/automatisation-revisee.json. Définir SAHELGEO_ARCHIVES, SAHELGEO_REVISED_CONFIG et, au besoin, SAHELGEO_CACHE avant le démarrage. Pour un serveur, voir deploy/SERVEUR.md et les montages de compose.server.yaml. Le Compose local simple ne monte pas evidence/ par défaut.

- Le Shapefile original, le raster des strates CILSS et le CSV HWSD sont fournis dans reproduction/. Le sous-dossier contient aussi D8Disk.exe, dont le SHA-256 est indiqué dans examples/automatisation-revisee.json. Pour utiliser ces copies, réorienter les chemins de configuration correspondants. Le code source du moteur D8 est dans sahelgeo/D8Disk.cs. Les chemins du modèle, de la référence LS et de la pente peuvent pointer vers les dossiers evidence/ inclus.
- Les sources brutes lourdes restent sur le poste d'origine sous D:/STAGE_AGRHYMET/ESSAIE-AGRHYMET. Les chemins exacts sont dans examples/archives-niger-2025.json. Cela comprend Niger/Input/HWSD_RASTER/hwsd.bil (1,87 Go) avec ses fichiers .hdr et .blw, Niger/Input/MNT/MNTpar2_Clip1.tif (4,87 Go), Niger/Input/MNT/MNT-par-2.tif (5,06 Go), LandScan 2024, les archives d'occupation du sol et les composites NDVI locaux. La reproduction Local V1 utilise D:/STAGE_AGRHYMET/ESSAIE-AGRHYMET/CRASTE_LF via SAHELGEO_HISTORICAL ; les noms et empreintes des onze rasters attendus figurent dans sahelgeo/local_sources.json.
- Le cache d'acquisition principal est C:/Users/issam/Documents/Codex/2026-11-11/files-pasted-by-the-user-codex/work/cache. Il contient les sous-dossiers chirps-v3-final-sat, fews-ndvi, glw4-2020, hydrobasins, rfe2 et skadi-1arcsec. Le cache secondaire est data/cache dans le dossier d'origine. Les caches sont exclus. Rétablir les fichiers utiles avec leur provenance, ou laisser le moteur télécharger les sources distantes accessibles. Les dossiers de travail raster/D8 non publiés restent hors ZIP, notamment niger-d8-scratch dans l'ancien work/ et ls90, ls90-scratch dans le work/ de la discussion actuelle. Les sorties et manifestes du projet restent dans evidence/.
- Les relevés et références cartographiques nécessaires à certains scénarios historiques de réentraînement sont décrits dans README.md et CHAINE-ANNUELLE.md, notamment sous D:/STAGE_AGRHYMET/Terrain_validation et D:/STAGE_AGRHYMET/ESSAIE-AGRHYMET/CILSS1. Les modèles entraînés et la documentation d'évaluation présents dans le projet sont inclus.
- Les installations Python, caches temporaires, verrous et journaux d'exécution du service sont exclus. Les traces scientifiques et les journaux des analyses archivées sont conservés. Les identifiants du serveur sont à configurer localement.

Consulter METHODOLOGIE-AGRHYMET.md, TROIS-FACTEURS.md, VALIDATION.md et documentation/ pour la méthode, les adaptations et les limites de validation.

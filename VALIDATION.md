# Essais et limites scientifiques

Cette page conserve les essais initiaux. Le [pilote annuel à onze facteurs](CHAINE-ANNUELLE.md) remplace le premier essai annuel à huit facteurs décrit ci-dessous.

## Reproduction RF Local V1

Le fichier `model/forest.json` a été copié depuis l’archive `Sahel_Land_Monitor_RF_CLEAN/data/v1`. Son SHA-256 correspond au modèle exigé par le manifeste de Sahel Land Monitor.

```text
529edfb4bdd6d207d529fd62fcda6823cdfccc71b05f5470a91a1f49533927f4
```

Le test a ouvert les onze rasters historiques réels, validé leurs empreintes, grilles et NoData, puis appliqué les 200 arbres. Sur le pilote archivé près de Niamey, le GeoTIFF produit reproduit les quatre pixels de `rf-clean-pilot/prediction.tif` à l’identique, avec le même CRS, la même transformation et le même NoData. Matrice obtenue `[[3,5],[5,3]]`. Superficie classée de 1,19728 km², dont 0,61236 km² en classe 3 et 0,58492 km² en classe 5.

- [GeoTIFF](evidence/local-v1/prediction.tif)
- [Statistiques](evidence/local-v1/statistics.csv)
- [Rapport](evidence/local-v1/report.pdf)
- [Métadonnées et empreintes](evidence/local-v1/metadata.json)

Les résultats vérifient la reproduction locale sur le pilote archivé. Les arbres Smile sont exportés avec seuils arrondis. Le modèle apprend à reproduire des classes issues d’une carte multicritère. Le paquet historique mentionne un contrôle de matérialisation sur 687 lignes et aucune validation terrain indépendante. Aucun entraînement n’a été exécuté.

## Pilote annuel 2025

Le [manifeste](evidence/annual-niger-2025/manifest.json) et le [journal](evidence/annual-niger-2025/execution.log) contiennent les résultats, les empreintes et les chemins logiques des sources. Huit facteurs couvrent les 63 cellules du pilote sur la grille candidate. Les statistiques ci-dessous décrivent des paires de valeurs aux centres de cette grille. Les écarts observés combinent potentiellement des différences de source, de recette et d’alignement.

| Facteur | Source utilisée ou état | Résultat sur le pilote et point à résoudre |
| --- | --- | --- |
| NDVI | 18 composites ouest-africains archivés `wa25*.tif` | Écart absolu moyen 0,02409. Confirmer le produit, le filtre qualité et la méthode d’export du raster historique. |
| Cumul | 184 jours CHIRPS v3 SAT, mai à octobre | Écart absolu moyen 1,803 mm. Vérifier l’édition de l’archive et la reproduction du rééchantillonnage historique. |
| Pluie intense | Même série, jours strictement supérieurs à 40 mm | 63/63 identiques, un jour partout. Tester des zones et saisons où le nombre de jours varie. |
| Occupation du sol | Recette MODIS IGBP + QC disponible, fichiers absents | Le raster RF contient les codes observés 0 à 5, avec NoData 15. Les tuiles historiques 2024 contiennent un autre jeu de codes. Retrouver la table et l’agrégation historiques. |
| Population | LandScan Global 2024, référence fixe | Écart absolu moyen 15,208 entre le total agrégé du candidat et la valeur historique échantillonnée. Établir le traitement historique compte/densité. |
| Cheptel | Recette GLW4 2020, référence fixe, fichiers attendus absents | L’archive contient une couche GLW4 isolée. Il faut retrouver la combinaison d’espèces, la conversion UBT et l’unité du raster historique. |
| Texture | HWSD statique, composante dominante | Code USDA 13 contre 2 dans l’historique. Les 63 cellules sont hors plage d’entraînement. Retrouver l’encodage. |
| Granulométrie | HWSD statique, fragments grossiers de l’horizon supérieur | Valeur 4 contre 2 sur le pilote. Vérifier l’horizon et une éventuelle codification. |
| Réserve en eau | HWSD statique, conversion de classe vers mm/m | 100 mm/m contre valeur historique 3. Les 63 cellules sont hors plage. Vérifier si V1 consomme directement les codes AWC. |
| Pente | MNT 30 m archivé `MNT-par-2.tif`, statique | Écart absolu moyen 0,894°. La recette reprend Horn et le calcul en UTM 32N. Le produit exact du MNT et la chaîne historique restent à confirmer. |
| Accumulation | Recette MERIT Hydro UPA, statique, source absente | L’aire amont en km² a une autre unité possible que l’accumulation historique. Établir l’algorithme et l’unité à partir du MNT et du réseau de drainage. |

Le téléchargement en ligne a été vérifié pour le GeoTIFF CHIRPS final SAT du 31 octobre 2025 (12 498 056 octets, SHA-256 `a6af0181c59d5c573d52ff5e36c09b43576aa97882f79924d79c54cf3db826ac`), puis le même fichier a été relu depuis le cache. Le fournisseur a répondu HTTP 429 lors d’une autre requête d’essai sur le 1er mai. Une saison intégralement téléchargée depuis le réseau reste à tester. [Documentation CHIRPS v3](https://www.chc.ucsb.edu/data/chirps3)

## Références de méthode et suite

La recette annuelle de Sahel Land Monitor et le mémoire local de Konate Zayed ont été consultés. Les sections 3.2 et 4.2 du mémoire décrivent les sources et la méthode multicritère, dont le seuil de pluie stricte supérieur à 40 mm, la pente en degrés, les facteurs HWSD et la charge pastorale en UBT. La version complète du guide AGRHYMET applicable et les tables de codage exactes des rasters RF restent à identifier. Les reclassements multicritères du mémoire ne sont pas appliqués automatiquement aux entrées RF.

Prochaine étape scientifique et technique. Extraire les tables de codes de `AWC.tif`, `Texture.tif` et `Occupation_du_sol_niger.tif`, les confronter aux attributs des sources et comparer les candidats sur la grille native RF avec plusieurs zones de référence. Étendre le pilote pluviométrique à plusieurs régimes pour mesurer les écarts quand le nombre de jours intenses varie.

## Vérifications d’intégration

- HTTP sur le port 8092. Page et ressources servies, zone invalide rejetée (422), reproduction historique terminée avec exports, analyse annuelle terminée avec huit facteurs et téléchargement de la prédiction annuelle refusé (404).
- `docker compose config --quiet` a validé la configuration. Le démon Docker Desktop a refusé l’accès au pipe dans cette session, donc l’image et le conteneur restent à tester.
- Les deux pages du PDF exporté ont été rendues et inspectées. Les sorties expérimentales sont conservées dans `evidence/`. 

- `python -m unittest discover -s tests -v` a validé les deux jeux de preuves fournis. Vérification séparée sur des fichiers réels du rejet des masques pluviométriques binaires.
- Le JavaScript a passé `node --check` et les ressources Leaflet locales ont été servies par HTTP. Le test visuel interactif reste à faire. Le processus Edge de test s’est fermé au démarrage et la session de contrôle du navigateur n’a pas répondu.

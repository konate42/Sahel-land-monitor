# Vérification des trois facteurs RF Local V1

Pilote Niger 2025. Le guide AGRHYMET reste la référence de méthode. La concordance avec les variables historiques du modèle est évaluée séparément. Les rasters d’entraînement et les intermédiaires classés servent aux comparaisons.

## Occupation du sol

`Correction_memoire.mxd` contient la commande ArcGIS `ExtractByMask Occupation_Sol_CILSS_1km_Pays.tif SHP.Niger …`. Le XML du raster CILSS confirme le rééchantillonnage au plus proche à 0,0089° de `Occupation_Sol_Sahel_Nigeria_7_Pays.tif`, déjà classé à 0,00269494585° (environ 300 m). En échantillonnant ces deux intermédiaires au plus proche sur la grille historique, chacun reproduit les **1 271 113 cellules valides sur 1 271 113**. La dernière étape spatiale est donc établie.

L’étape qui a produit les classes de la mosaïque à 300 m reste inconnue. Sur douze fenêtres couvrant des situations différentes, les pixels Sentinel‑2 de code 11 correspondent à **chacun des codes 1, 2, 3, 4 et 5** de l’intermédiaire Niger à 100 m, aussi bien par plus proche voisin que par mode. Cet intermédiaire à 100 m concorde à **1 192 367 / 1 271 113** avec le facteur RF par plus proche voisin. Le candidat calculé depuis les tuiles Sentinel‑2 donne toujours le code 11 sur les 64 points du pilote. Aucun recodage de ces tuiles n’a été appliqué. Pour lever le blocage, il faut la source originale et la règle de classification de la mosaïque CILSS à 300 m.

## Cheptel

`Projet_memoire.mxd` trace un `ExtractByMask` de `GLW4-2020.D-DA.GLEAM3-ALL-LU.tif`. L’objet public de la FAO et l’archive locale ont le même SHA-256, `4cdade3d2485bc21e7647901701091c45e199137cb67d624d7982ead54434e56`. Ce produit reproduit exactement les **14 511 / 14 511** valeurs valides du facteur historique. La dimension FAO l’identifie comme *All GLEAM3 LU* et sa légende spécifique exprime des **LSU/km²**, à 5 minutes d’arc. Le conteneur est intitulé GLW4‑2020, tandis que sa description générique mentionne 2015. La date effective de l’agrégat et sa chaîne de production restent à confirmer auprès du fournisseur. [Métadonnées du produit](https://storage.googleapis.com/fao-gismgr-glw4-2020-data/DATA/GLW4-2020/MAPSET/D-DA/GLW4-2020.D-DA.GLEAM3-ALL-LU.json) · [Légende FAO](https://storage.googleapis.com/fao-gismgr-glw4-2020-data/DATA/GLW4-2020/STYLE/GLW4-2020.D-DA-ALL.json) · [Description du conteneur](https://storage.googleapis.com/fao-gismgr-glw4-2020-data/DATA/GLW4-2020/MAPSET/D-DA/GLW4-2020.D-DA.json)

La FAO documente un agrégat toutes espèces en LSU dans GLEAM3. Les métadonnées retrouvées ne fournissent pas les densités d’entrée, coefficients et règles de masque qui reconstruisent cet objet exact. La chaîne conserve la formule AGRHYMET appliquée aux densités de bovins, ovins et caprins. Aucun agrégat GLEAM3 précalculé n’est injecté. [Documentation GLEAM3](https://www.fao.org/fileadmin/user_upload/gleam/docs/GLEAM_3.0_Model_description.pdf) · [Preuve de provenance et comparaison](evidence/gleam-lineage-verification.json)

Appliquée sur la grille native du raster de cheptel historique, la formule AGRHYMET donne **6 856 égalités sur 14 510 cellules comparables**, toutes sur des zéros. Les **7 654** cellules de référence non nulles comparables diffèrent toutes. Une cellule historique valide manque dans les sources de densité utilisées.


## Accumulation des écoulements

Le tampon a été remplacé par la fermeture amont du réseau `NEXT_DOWN` HydroBASINS Afrique v1c niveau 8. Les deux sous-bassins qui intersectent le pilote et leurs tributaires forment un domaine de **24 sous-bassins** et **17 379 km²**. Le MNT `MNT-par-2.tif` fournit **18 901 992 cellules de bassin à une seconde d’arc**, sans NoData dans ce domaine. Le pipeline contrôle la couverture avant de remplir les dépressions, router en D8, compter les cellules amont hors cellule courante et découper le résultat sur le pilote. Cette emprise couvre le réseau amont cartographié par HydroBASINS. La délimitation peut différer de celle d’ArcGIS sur le MNT historique. [HydroBASINS](https://www.hydrosheds.org/products/hydrobasins) · [Méthode D8](https://doc.arcgis.com/en/arcgis-online/analyze/how-flow-direction-works.htm)

La comparaison sur la grille native du RF donne **11 égalités sur 64**, un maximum candidat de **410** contre **650 635** et un écart absolu moyen de **20 384,83 cellules**. L’élargissement du domaine reproduit les valeurs du calcul précédent aux points comparés. La couverture amont seule ne résout donc pas l’écart. Le plus proche voisin depuis l’intermédiaire historique à **0,00134747°** (environ 150 m) vers le raster RF à **0,0089°** reproduit exactement **1 271 082 / 1 271 082** cellules. Il reste à identifier l’étape entre le calcul D8 natif et cet intermédiaire à 150 m, ainsi que les réglages ArcGIS de routage des plats et de grille. [Vérification du rééchantillonnage](evidence/flow-resampling-verification.json) · [Nouveau facteur D8](evidence/annual-upstream-2025/flow.tif)

Les cellules de l’intermédiaire historique à l’origine des deux plus fortes valeurs du pilote (650 635 et 649 690) se trouvent toutes deux à l’intérieur du domaine HydroBASINS sélectionné.

## Statut de la pile et de la carte

| Facteurs | Statut |
| --- | --- |
| Texture, granulométrie, réserve en eau | Recodages compatibles démontrés sur les grilles historiques lors de la vérification précédente. |
| Jours de pluie intense | Concordance sur le pilote, avec une seule valeur observée. |
| NDVI, cumul des pluies, population, pente | Calculs conservés. Comparaisons précédentes avec écarts et sans validation générale de compatibilité. |
| Occupation du sol, cheptel, accumulation | Calculs disponibles, incompatibilités observées avec le RF. |

La commande annuelle réelle a reconstruit les onze bandes sur 63 cellules communes. Le test ciblé de sélection transitive des sous-bassins a réussi. Le RF n’a pas été exécuté sur la nouvelle pile. Aucune carte annuelle, superficie par classe ou export de classification n’a été produit. Le parcours WebGIS avec une classification annuelle reste conditionné par la levée des blocages. [Pile annuelle](evidence/annual-upstream-2025/predictors.tif) · [Manifeste du calcul](evidence/annual-upstream-2025/manifest.json) · [Journal](evidence/annual-upstream-2025/execution.log)

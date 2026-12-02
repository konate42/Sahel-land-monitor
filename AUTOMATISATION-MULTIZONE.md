
# WebGIS AGRHYMET multiannuel et multizone

Depuis le dossier du projet, activer l’environnement Python et installer les
dépendances de requirements.txt. Sous PowerShell :

    $env:SAHELGEO_DATA = "$PWD/data"
    python -m uvicorn sahelgeo.api:app --host 127.0.0.1 --port 8092

Ouvrir http://127.0.0.1:8092/, tracer ou importer la zone, choisir l’année
et lancer l’analyse. Un ZIP doit contenir un shapefile polygonal unique avec
SHP, SHX, DBF et PRJ. Le GeoJSON polygonal doit être en WGS84.

Le catalogue indique les saisons complètes dans les archives locales. Pour une
autre année le moteur recherche les sources saisonnières FEWS et NOAA.
L’analyse refuse une saison encore ouverte et bloque l’inférence si une source
essentielle manque ou si le contrat RF échoue. Le résultat expose les onze
GeoTIFF, la pile et les diagnostics, puis la carte et ses exports si elle aboutit.

Utiliser **Reprendre l’analyse** après une interruption ou après la résolution
d’un manque de données. Le service garde le même identifiant et les blocs
validés correspondant à la zone, à l’année, à la recette et aux sources.
L’installation utilise un seul processus de service et un seul travailleur.

## Configuration

Les chemins de examples/automatisation-revisee.json et
examples/archives-niger-2025.json correspondent à l’installation Windows.
SAHELGEO_REVISED_CONFIG, SAHELGEO_CACHE, SAHELGEO_ARCHIVES et
SAHELGEO_REVISED_MODEL permettent de déplacer ces ressources.
SAHELGEO_OFFLINE=1 limite la recherche au cache et aux archives locales.

Les séries de mai à octobre comprennent 18 composites FEWS eVIIRS et 184
jours NOAA RFE 2.0. Le LandScan Global 2024, le CILSS de millésime non attesté,
le GLW4 2020, le HWSD v1.2 et les MNT sont des références fixes. Renseigner
les copies autorisées des archives sous licence. Le CILSS doit correspondre
à la légende et à l’empreinte attestées.

Le LS90 est réutilisé dans la zone de référence. Au-delà, le service vérifie
le moteur D8 et route les fermetures amont HydroBASINS à 90 m. La couverture
des sources et le disque disponible déterminent l’emprise exploitable.
**Carte expérimentale — validation terrain incomplète.** La classe 1
provient d’une interprétation cartographique. La transférabilité temporelle
et géographique reste à valider.

## Rejeu en ligne de commande

    python -m sahelgeo.operational --year 2026 --zone secteur.geojson --output data/rejeu-2026 --cache CHEMIN_CACHE --config examples/automatisation-revisee.json --archives examples/archives-niger-2025.json --model evidence/niger-complet-2025-revise/modele

Ajouter --resume pour reprendre dans le même dossier et --offline pour
travailler avec les archives locales. Le contrat des onze prédicteurs
est dans sahelgeo/rf_contract.py.


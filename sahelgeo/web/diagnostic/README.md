# Diagnostic des zones non classées

Le calque couvre le contour NoData oriental de la carte publiée de 2024.
Source eau : EC JRC/Google, Global Surface Water v1.5 Monthly History, tuile
10E_20N, janvier à décembre 2024. Codes mensuels : 0 sans observation,
1 sans eau détectée, 2 eau détectée.

Les unités HWSD v1.2 sont WR (1972), NI (794) et DS (36).
Les superficies de légende sont calculées sur la grille JRC à l’intérieur
des cellules NoData, découpées par le polygone d’étude. L’affichage utilise
une image EPSG:3857 à 50 m, reprojetée au plus proche voisin.

Format du PNG de données : rouge = catégorie + 16 si LS manquant ;
vert = nombre de mois d’eau + 16 × code interne HWSD (1 WR, 2 NI, 3 DS) ;
bleu = nombre de mois observés. La catégorie 0 est transparente à l’écran.
L’interface rend les couleurs et lit les attributs du même pixel.

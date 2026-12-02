# Utiliser Sahel GeoDegradation sous Windows

1. Dans le dossier de livraison, double-cliquer sur **Démarrer Sahel GeoDegradation.lnk**. Le navigateur s’ouvre sur http://127.0.0.1:8092/.
2. Importer le GeoJSON ou le shapefile ZIP, choisir une année, cliquer sur **Vérifier les sources**, puis sur **Lancer l’analyse**.
3. Le panneau **Analyses enregistrées** retrouve les tâches conservées sur disque. Une tâche interrompue peut être rouverte avec **Reprendre l’analyse**.
4. Double-cliquer sur **Arrêter Sahel GeoDegradation.lnk** pour arrêter le service. Les résultats et points de reprise restent dans le dossier data du projet. Après ouverture d’une nouvelle session Windows, utiliser à nouveau le raccourci de démarrage.

Pour lancer sans les raccourcis, ouvrir PowerShell dans le dossier Sahel GeoDegradation et exécuter :

    powershell -NoProfile -ExecutionPolicy Bypass -File .\windows\WebGIS.ps1 -Action Start
    powershell -NoProfile -ExecutionPolicy Bypass -File .\windows\WebGIS.ps1 -Action Stop

Les raccourcis ciblent le dossier actuel du projet. Si celui-ci est déplacé, utiliser les commandes ci-dessus. Les journaux Windows sont dans data\logs et chaque analyse dispose de son journal de traitement dans data\jobs.

Le lancement Windows utilise Python 3.11 et le cache déjà installé. Une installation déplacée peut créer un environnement .venv avec Python 3.11 et installer requirements.txt. Les chemins des archives et du cache sont configurables. L’adresse est locale à ce PC.

Les trois cartes nationales publiées et le comparateur sont accessibles depuis l’accueil. L’analyse de vérification a repris deux blocs après l’arrêt réel du service et ses GeoTIFF, CSV et PDF ont été téléchargés dans Chrome. L’historique a retrouvé cette analyse après un deuxième arrêt et démarrage, dans un navigateur dont le stockage local avait été effacé.

Carte expérimentale — validation terrain incomplète. Les sources disponibles et leur couverture déterminent les emprises et années calculables.


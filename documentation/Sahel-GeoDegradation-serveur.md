# Sahel GeoDegradation sur un serveur privé

Le profil serveur est indépendant du lancement Windows. L’API géographique est sur le réseau Docker. Caddy est le seul service avec un port hôte, sur 127.0.0.1:8443 par défaut. L’accès distant passe par un tunnel SSH ou un VPN privé. Chaque utilisateur possède un compte Caddy et retrouve ses propres analyses. Les cartes expérimentales publiées sont communes.

## Préparer le serveur Linux

Depuis le dossier Sahel GeoDegradation, avec Docker Engine et Docker Compose :

    export SAHEL_STATE=/srv/sahel/state
    export SAHEL_ARCHIVES=/srv/sahel/archives
    export SAHEL_HOST=localhost
    export SAHEL_BIND=127.0.0.1
    sudo install -d -m 0750 -o 10001 -g 10001 "$SAHEL_STATE/data" "$SAHEL_STATE/cache"

Copier les sources autorisées dans SAHEL_ARCHIVES, selon deploy/archives.json et deploy/recette.json. Inclure hwsd.bil et hwsd.hdr. Conserver les dossiers evidence et examples du projet, y compris les produits WebGIS publiés, le comparateur, le modèle et les preuves topographiques. Réutiliser le cache des années validées et les tuiles MNT complémentaires pour bénéficier de la pente nationale vérifiée.

L’instance exécute un seul travailleur. Les réglages SAHEL_CPUS, SAHEL_RAM, SAHEL_MAX_ACTIVE et SAHEL_MIN_FREE_GIB valent par défaut 4 CPU, 8 Gio, huit analyses actives ou en attente, et 15 Gio libres. Prévoir un volume dédié dimensionné pour les archives, le cache, les sauvegardes et l’emprise. Un domaine hydrologique à 90 m peut dépasser largement 15 Gio. Le moteur vérifie aussi l’espace requis par le domaine.

Le LS90 national publié est directement utilisable. Pour des zones hors de cette référence, fournir un exécutable Linux du moteur D8, compilé depuis sahelgeo/D8Disk.cs, validé sur un domaine témoin. Déclarer engine et engine_sha256 dans deploy/recette.json. Le fichier Windows .exe ne s’exécute pas dans le conteneur Linux.

## Comptes, démarrage et arrêt

Générer un hash par utilisateur avec la commande suivante. Elle demande le mot de passe au terminal.

    docker run --rm -it caddy:2.10 caddy hash-password

Créer le fichier $SAHEL_STATE/users.caddy avec une ligne par utilisateur, sous la forme nom puis hash bcrypt. Les identifiants utilisent lettres, chiffres, point, tiret, tiret bas ou arobase. Donner au fichier les permissions adaptées au service, par exemple 0600 avec un conteneur Caddy démarré en root. Pour révoquer un utilisateur, retirer sa ligne et recréer la passerelle.

    docker compose -f compose.server.yaml config --quiet
    docker compose -f compose.server.yaml up -d --build
    docker compose -f compose.server.yaml ps
    docker compose -f compose.server.yaml logs --tail=100 -f
    docker compose -f compose.server.yaml stop
    docker compose -f compose.server.yaml start

Pour appliquer une modification des comptes :

    docker compose -f compose.server.yaml up -d --force-recreate gateway

Depuis le poste client, créer un tunnel vers le serveur et ouvrir https://localhost:8443 :

    ssh -N -L 8443:127.0.0.1:8443 UTILISATEUR@SERVEUR

La passerelle utilise une autorité de certification privée. Exporter son certificat public et l’ajouter au magasin de confiance des postes autorisés, après vérification de son empreinte :

    docker compose -f compose.server.yaml cp gateway:/data/caddy/pki/authorities/local/root.crt ./sahel-ca.crt

## Sauvegarde et restauration

Arrêter les services avant une sauvegarde cohérente des tâches et des points de reprise. Sauvegarder SAHEL_STATE, les archives sources, deploy, examples, evidence et le volume Caddy contenant l’autorité privée. Protéger les archives de sauvegarde, qui comprennent les analyses et les secrets du serveur. Exemple pour l’état et les comptes :

    docker compose -f compose.server.yaml stop
    sudo tar -C "$SAHEL_STATE" -czf "/chemin/sauvegardes/sahel-etat-$(date +%F).tar.gz" data cache users.caddy
    docker compose -f compose.server.yaml start

Pour sauvegarder l’autorité et la configuration Caddy, archiver aussi les volumes caddy-data et caddy-config. Pour restaurer, arrêter les services, extraire dans un dossier d’état vide, vérifier les droits UID 10001 sur data et cache, puis démarrer avec le chemin restauré. Le panneau Analyses enregistrées doit retrouver les résultats de l’utilisateur. Vérifier les archives et les empreintes avant de remettre le service en accès privé.

Références : Docker Compose et Caddy. La configuration serveur est destinée à une mise en service privée.


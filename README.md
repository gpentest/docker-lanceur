# Docker Lanceur

Application de bureau pour voir ses conteneurs Docker, par projet, et choisir quoi lancer.

- Ouvrir : menu des applications, « Docker Lanceur », ou `python3 docker_lanceur.py`.
- Elle utilise `docker compose start/stop` et `docker update --restart`. Elle ne supprime et ne recrée rien.
- « Démarrage auto » règle les conteneurs existants. Si un projet est recréé avec
  `docker compose up`, la valeur `restart:` de son fichier compose s'applique à nouveau.
- Fichiers : `moteur.py` (commandes Docker), `docker_lanceur.py` (interface GTK 4).
- Désinstaller : supprimer ce dossier et
  `~/.local/share/applications/local.gpentest.DockerLanceur.desktop`.

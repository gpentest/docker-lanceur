"""Dialogue avec Docker. Aucune fonction ne supprime ni ne recrée quoi que ce soit."""
import json
import os
import re
import subprocess
from dataclasses import dataclass, field

SANS_PROJET = "Sans projet"
# Ports de conteneur qui ne sont pas des pages web (bases de données, SMTP...).
PORTS_NON_WEB = {"22", "25", "1025", "1110", "3306", "5432", "6379", "27017", "33060"}
UNITES = {"B": 1 / 1048576, "KIB": 1 / 1024, "MIB": 1, "GIB": 1024, "KB": 1 / 1048.576, "MB": 1 / 1.048576, "GB": 953.674}

# On ne demande que les champs utiles : jamais les variables d'environnement.
FORMAT = (
    '{"id":{{json .Id}},"nom":{{json .Name}},"etat":{{json .State}},'
    '"relances":{{json .RestartCount}},"politique":{{json .HostConfig.RestartPolicy.Name}},'
    '"ports":{{json .HostConfig.PortBindings}},"labels":{{json .Config.Labels}}}'
)


class ErreurDocker(Exception):
    pass


@dataclass
class Conteneur:
    id: str
    nom: str
    service: str
    projet: str
    etat: str
    code: int = 0
    erreur: str = ""
    sante: str = ""
    relances: int = 0
    politique: str = "no"
    urls: list = field(default_factory=list)
    dependances: str = ""
    ponctuel: bool = False  # tâche qui s'exécute une fois puis s'arrête (ex. migration)

    @property
    def actif(self):
        return self.etat in ("running", "restarting", "paused")

    @property
    def en_panne(self):
        if self.etat in ("restarting", "dead") or (self.etat == "running" and self.sante == "unhealthy"):
            return True
        return self.etat != "running" and bool(self.erreur)

    @property
    def description(self):
        if self.etat == "restarting":
            return f"Redémarre en boucle ({self.relances} fois)"
        if self.etat == "running":
            return {"healthy": "En marche", "starting": "Démarrage en cours",
                    "unhealthy": "En marche, mais ne répond pas bien"}.get(self.sante, "En marche")
        if self.etat == "paused":
            return "En pause"
        if self.erreur:
            return "N'a pas pu démarrer"
        if self.ponctuel and self.etat == "exited" and self.code == 0:
            return "Tâche terminée"
        return "Arrêté"


@dataclass
class Projet:
    nom: str
    conteneurs: list

    @property
    def permanents(self):
        return [c for c in self.conteneurs if not c.ponctuel]

    @property
    def nb_actifs(self):
        return sum(c.actif for c in self.permanents)

    @property
    def complet(self):
        return self.nb_actifs == len(self.permanents)

    @property
    def un_actif(self):
        return any(c.actif for c in self.conteneurs)

    @property
    def en_panne(self):
        return any(c.en_panne for c in self.conteneurs)

    @property
    def demarrage_auto(self):
        return any(c.politique not in ("", "no") for c in self.conteneurs)


def executer(args, delai=30):
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    try:
        # cwd="/" : sinon compose pourrait lire un compose.yaml du dossier courant.
        r = subprocess.run(["docker", *args], capture_output=True, text=True,
                           errors="replace", timeout=delai, cwd="/", env=env)
    except FileNotFoundError:
        raise ErreurDocker("La commande « docker » est introuvable.")
    except subprocess.TimeoutExpired:
        raise ErreurDocker(f"Docker n'a pas répondu en {delai} secondes.")
    if r.returncode:
        lignes = (r.stderr or r.stdout).strip().splitlines()
        raise ErreurDocker("\n".join(lignes[-6:]) or "Erreur Docker inconnue.")
    return r.stdout


def _urls(ports):
    urls = []
    for interne, liaisons in (ports or {}).items():
        port, _, proto = interne.partition("/")
        if proto != "tcp" or port in PORTS_NON_WEB:
            continue
        for l in liaisons or []:
            if not l.get("HostPort"):
                continue
            hote = l.get("HostIp") or ""
            if hote in ("", "0.0.0.0", "::"):
                hote = "127.0.0.1"
            elif ":" in hote:
                hote = f"[{hote}]"
            urls.append(f"{'https' if port == '443' else 'http'}://{hote}:{l['HostPort']}")
    return urls


def analyser(texte):
    """Transforme la sortie de « docker inspect » en liste de projets."""
    conteneurs = []
    for ligne in texte.splitlines():
        if not ligne.strip():
            continue
        d = json.loads(ligne)
        labels, etat = d["labels"] or {}, d["etat"]
        nom = d["nom"].lstrip("/")
        conteneurs.append(Conteneur(
            id=d["id"], nom=nom,
            service=labels.get("com.docker.compose.service") or nom,
            projet=labels.get("com.docker.compose.project") or SANS_PROJET,
            etat=etat["Status"], code=etat.get("ExitCode", 0), erreur=etat.get("Error", ""),
            sante=(etat.get("Health") or {}).get("Status", ""),
            relances=d["relances"], politique=d["politique"], urls=_urls(d["ports"]),
            dependances=labels.get("com.docker.compose.depends_on", "")))
    projets = {}
    for c in conteneurs:
        projets.setdefault(c.projet, []).append(c)
    for liste in projets.values():
        ponctuels = {m for c in liste
                     for m in re.findall(r"([^,:]+):service_completed_successfully", c.dependances)}
        for c in liste:
            c.ponctuel = c.service in ponctuels
        liste.sort(key=lambda c: c.service)
    return [Projet(n, projets[n]) for n in sorted(projets, key=lambda n: (n == SANS_PROJET, n.lower()))]


def lister():
    ids = executer(["ps", "-aq", "--no-trunc"]).split()
    return analyser(executer(["inspect", "--type", "container", "--format", FORMAT, *ids])) if ids else []


def en_mo(texte):
    m = re.match(r"\s*([\d.]+)\s*([A-Za-z]+)", texte)
    return float(m[1]) * UNITES.get(m[2].upper(), 0) if m else 0.0


def memoire():
    """RAM utilisée par conteneur actif, en Mio : {id: valeur}."""
    sortie = executer(["stats", "--no-stream", "--no-trunc", "--format", "{{.ID}}|{{.MemUsage}}"], 60)
    return {i: en_mo(m) for i, _, m in (l.partition("|") for l in sortie.splitlines()) if i}


def demarrer_projet(p):
    if p.nom == SANS_PROJET:
        executer(["start", *[c.id for c in p.conteneurs]], 300)
    else:
        executer(["compose", "-p", p.nom, "start"], 600)


def arreter_projet(p):
    if p.nom == SANS_PROJET:
        executer(["stop", *[c.id for c in p.conteneurs if c.actif]], 300)
    else:
        executer(["compose", "-p", p.nom, "stop"], 300)


def basculer_conteneur(c, marche):
    executer(["start" if marche else "stop", c.id], 120)


def regler_demarrage_auto(p, actif):
    cibles = p.permanents if actif else p.conteneurs
    executer(["update", "--restart", "unless-stopped" if actif else "no", *[c.id for c in cibles]], 60)


def journal(c, lignes=200):
    r = subprocess.run(["docker", "logs", "--tail", str(lignes), c.id], text=True, errors="replace",
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
    texte = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", r.stdout).replace("\0", "")
    return (f"Erreur de démarrage :\n{c.erreur}\n\n" if c.erreur else "") + (texte or "(journal vide)")

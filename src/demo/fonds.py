"""
Fonds d'exemple : des cartes déjà numérisées, où le visiteur peut piocher.

Un visiteur n'a pas toujours une carte postale sous la main. La page Essayer
propose donc de piocher dans notre banc d'essai : 84 cartes postales des
Archives départementales de Vaucluse annotées à la main, publiées en jeu de
données sur Hugging Face. Seules celles qui se prêtent à une démonstration sont
proposées (`est_proposee`) : une légende imprimée qui nomme un lieu, une vue
d'extérieur, un lieu dans une commune. Rien n'est copié dans ce dépôt : la liste
et les images sont lues en ligne, à la demande.

La variable d'environnement DEMO_FONDS_DIR désigne à la place un dossier local,
pour une démonstration sans réseau ou sur un autre fonds :

    <dossier>/
      notices.csv       export du catalogue (voir notices.py), facultatif
      images/*.jpg      ou les images directement à la racine

DEMO_FONDS_DATASET change de jeu de données ; vide, elle désactive le fonds.
"""

import os
import threading
import time
import unicodedata
from pathlib import Path

import requests

from . import notices as lecture_notices

EXTENSIONS = {".jpg", ".jpeg", ".png"}

JEU_PAR_DEFAUT = "icimathieu/cartes-benchmark-vaucluse"
TITRE_DU_JEU = "cartes postales des Archives départementales de Vaucluse"
DEPARTEMENT_DU_JEU = "Vaucluse"
LONGUEUR_MIN_LEGENDE = 12
DELAI = 15  # secondes accordées à Hugging Face
REESSAI = 60  # secondes avant de redemander une liste qui n'a pas pu être lue

_liste = {"jeu": None, "noms": [], "instant": 0.0, "ok": False}
_verrou = threading.Lock()


def dossier():
    """Dossier local désigné par DEMO_FONDS_DIR, ou None."""
    chemin = os.environ.get("DEMO_FONDS_DIR", "").strip()
    return Path(chemin).expanduser() if chemin else None


def jeu():
    """Jeu de données Hugging Face servant de fonds, ou None s'il est désactivé."""
    if dossier():
        return None
    return os.environ.get("DEMO_FONDS_DATASET", JEU_PAR_DEFAUT).strip() or None


def presentation():
    """Phrase décrivant le fonds au visiteur (DEMO_FONDS_TITRE)."""
    titre = os.environ.get("DEMO_FONDS_TITRE", "").strip()
    if titre:
        return titre
    return "cartes d'un fonds d'exemple" if dossier() else TITRE_DU_JEU


def departement():
    """Département des cartes du fonds, s'il est connu (DEMO_FONDS_DEPARTEMENT).

    Sert à préremplir le menu de la page quand le visiteur pioche dans le fonds.
    """
    nom = os.environ.get("DEMO_FONDS_DEPARTEMENT", "").strip()
    return nom or (None if dossier() else DEPARTEMENT_DU_JEU)


def _sans_accent(texte):
    texte = unicodedata.normalize("NFD", texte.lower()).replace("saint", "st")
    return "".join(c for c in texte if c.isalnum())


def a_une_legende(entree):
    """Cette carte du banc d'essai porte-t-elle une légende qui nomme un lieu ?

    La transcription de référence doit faire au moins 12 signes et contenir le
    début d'un des lieux annotés (commune, lieu-dit ou monument). Sont écartées
    les cartes muettes et celles dont le seul texte est un timbre, une enseigne
    ou un nom d'éditeur.
    """
    texte = entree.get("ocr_reference") or ""
    lieux = [v for v in (entree.get("gold") or {}).values()
             if v and not v.startswith("Aucun")]
    return len(texte) >= LONGUEUR_MIN_LEGENDE and any(
        _sans_accent(v)[:5] in _sans_accent(texte) for v in lieux
    )


# Cartes du banc d'essai écartées à l'œil (27/11/2026) : des intérieurs et des
# objets de musée, où il n'y a pas de lieu à reconnaître dans l'image.
INTERIEURS = frozenset({
    "FRAD084_07FI003_0073.jpg",  # Apt, crypte de la cathédrale
    "FRAD084_07FI007_0504.jpg",  # Avignon, maître-autel de Notre-Dame des Doms
    "FRAD084_07FI007_0513.jpg",  # Avignon, tombeau de Jean XXII
    "FRAD084_07FI007_0586.jpg",  # Avignon, statuaire au musée
    "FRAD084_07FI007_0590.jpg",  # Avignon, buste au musée
    "FRAD084_07FI007_0827.jpg",  # Avignon, siège des papes dans la cathédrale
    "FRAD084_07FI042_0002.jpg",  # Entraigues, portrait d'un orchestre
})


def est_proposee(entree):
    """Cette carte du banc d'essai est-elle proposée au visiteur ?

    Il faut une légende qui nomme un lieu, une vue d'extérieur, et un lieu qui
    tienne dans une commune : les vues du Mont Ventoux, massif à cheval sur
    plusieurs communes, sont un cas à part que la démonstration n'aborde pas.
    """
    gold = entree.get("gold") or {}
    if (gold.get("commune") or "Aucune").startswith("Aucun"):
        return False
    if "ventoux" in _sans_accent(" ".join(str(v) for v in gold.values())):
        return False
    return entree.get("file_name") not in INTERIEURS and a_une_legende(entree)


def _adresse(depot, chemin):
    return f"https://huggingface.co/datasets/{depot}/resolve/main/{chemin}"


def _noms_du_jeu(depot):
    """Noms des cartes proposées du jeu de données, gardés en mémoire.

    Une liste illisible (réseau, jeu privé) vaut liste vide : la page fonctionne
    alors avec les seules cartes téléversées, et redemande une minute plus tard.
    """
    with _verrou:
        frais = _liste["ok"] or time.monotonic() - _liste["instant"] < REESSAI
        if _liste["jeu"] == depot and frais:
            return _liste["noms"]
        try:
            reponse = requests.get(_adresse(depot, "gold/gold_84.json"), timeout=DELAI)
            reponse.raise_for_status()
            noms = sorted(e["file_name"] for e in reponse.json() if est_proposee(e))
            ok = True
        except (requests.RequestException, ValueError, KeyError, TypeError):
            noms, ok = [], False
        _liste.update(jeu=depot, noms=noms, instant=time.monotonic(), ok=ok)
        return noms


def images(racine=None):
    """Images d'un dossier local, triées par nom. Liste vide sans dossier."""
    racine = racine or dossier()
    if not racine or not racine.is_dir():
        return []
    sous_dossier = racine / "images"
    source = sous_dossier if sous_dossier.is_dir() else racine
    return sorted(p for p in source.iterdir() if p.suffix.lower() in EXTENSIONS)


def cartes():
    """Noms des cartes proposées au visiteur : dossier local, sinon jeu de données."""
    if dossier():
        return [p.name for p in images()]
    depot = jeu()
    return _noms_du_jeu(depot) if depot else []


def lire(nom):
    """Octets d'une carte du fonds. ValueError si elle n'est pas (ou plus) lisible."""
    if nom not in cartes():
        raise ValueError("Cette carte ne fait pas partie du fonds d'exemple.")
    if dossier():
        return next(p for p in images() if p.name == nom).read_bytes()
    try:
        reponse = requests.get(_adresse(jeu(), f"images/{nom}"), timeout=DELAI)
        reponse.raise_for_status()
    except requests.RequestException as exc:
        raise ValueError("Le fonds d'exemple ne répond pas pour le moment.") from exc
    return reponse.content


def notices(racine=None):
    """Notices d'un dossier local, rangées par nom de fichier. Dict vide s'il n'y en a pas."""
    racine = racine or dossier()
    if not racine:
        return {}
    for nom in ("notices.csv", "notices.json"):
        chemin = racine / nom
        if chemin.is_file():
            try:
                return lecture_notices.lire(chemin.read_bytes(), nom)
            except ValueError:
                return {}
    return {}

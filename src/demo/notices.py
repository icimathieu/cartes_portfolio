"""
Notices du catalogue : ce que l'institution sait déjà de ses cartes.

La démo « image seule » ne voit que la carte. La prestation, elle, part aussi
du catalogue du service d'archives — la commune, l'édifice, parfois le quartier
et la date, saisis par des archivistes. Ce module lit ces métadonnées dans un
tableau (CSV ou JSON) et les associe aux images par leur nom de fichier.

Les en-têtes acceptés sont ceux de l'étape d'ingestion de la pipeline
(`pipeline/scripts/s01_ingest.py` du dépôt de travail) : un export de catalogue
qui alimente la chaîne complète alimente aussi la démo.

Deux usages d'une notice, et deux formes :
  - le modèle reçoit le texte du catalogue tel quel (`contexte_modele`), comme
    dans la condition « image + catalogue » du banc d'essai ;
  - le géocodage reçoit des noms nettoyés (« Apt (Vaucluse, France) --
    Cathédrale » → commune « Apt », édifice « Cathédrale »).
"""

import csv
import io
import json
import re
from pathlib import Path

ALIAS = {
    "fichier": ["file name", "file_name", "filename", "fichier", "image", "image_name"],
    "commune": ["nom géographique", "nom_geographique", "ville", "city", "commune"],
    "edifice": ["édifice", "edifice", "building"],
    "quartier": ["quartier", "quarter", "neighborhood"],
    "dates": ["dates", "date", "période"],
}
VIDES = {"", "nan", "null", "none", "inconnu", "n/a"}


def _vide(valeur):
    return valeur is None or str(valeur).strip().lower() in VIDES


def nettoyer_commune(brut):
    """« Ansouis (Vaucluse, France) » → « Ansouis »."""
    if _vide(brut):
        return None
    return re.sub(r"\s*\([^)]*\)", "", str(brut)).strip() or None


def nettoyer_edifice(brut):
    """« Apt (Vaucluse, France) -- Cathédrale » → « Cathédrale »."""
    if _vide(brut):
        return None
    partie = str(brut).split("--")[-1].strip()
    return re.sub(r"\s*\([^)]*\)", "", partie).strip(" .;") or None


def cle_fichier(nom):
    """« Dossier/FRAD084_07FI003_0027.JPG » et « frad084_07fi003_0027 » se rejoignent."""
    return Path(str(nom).strip().replace("\\", "/")).stem.lower()


def _notice(ligne, colonnes):
    def champ(cle):
        colonne = colonnes.get(cle)
        valeur = ligne.get(colonne) if colonne else None
        return None if _vide(valeur) else str(valeur).strip()

    commune, edifice = champ("commune"), champ("edifice")
    notice = {
        "commune": nettoyer_commune(commune),
        "edifice": nettoyer_edifice(edifice),
        "quartier": champ("quartier"),
        "dates": champ("dates"),
        "brut": {"commune": commune, "edifice": edifice},
    }
    return notice if any(notice[c] for c in ("commune", "edifice", "quartier")) else None


def lire(donnees, nom_fichier="notices.csv"):
    """Lit un tableau de notices et le range par nom de fichier d'image.

    donnees : bytes ou str. CSV (séparateur virgule, point-virgule ou
    tabulation, détecté) ou JSON (liste d'objets).

    Raises:
        ValueError: tableau illisible, ou sans colonne désignant l'image.
    """
    if isinstance(donnees, bytes):
        donnees = donnees.decode("utf-8-sig", errors="replace")

    if str(nom_fichier).lower().endswith(".json"):
        try:
            lignes = json.loads(donnees)
        except ValueError as exc:
            raise ValueError("Fichier JSON illisible.") from exc
        if not isinstance(lignes, list):
            raise ValueError("Le JSON doit être une liste de notices.")
    else:
        try:
            dialecte = csv.Sniffer().sniff(donnees[:4096], delimiters=",;\t")
        except csv.Error:
            dialecte = csv.excel
        lignes = list(csv.DictReader(io.StringIO(donnees), dialect=dialecte))

    lignes = [l for l in lignes if isinstance(l, dict)]
    if not lignes:
        raise ValueError("Le tableau de notices est vide.")

    entetes = {str(e).lower().strip(): e for e in lignes[0]}
    colonnes = {
        cle: next((entetes[a] for a in alias if a in entetes), None)
        for cle, alias in ALIAS.items()
    }
    if not colonnes["fichier"]:
        raise ValueError(
            "Aucune colonne ne désigne l'image : attendu « file_name », "
            "« fichier » ou « image »."
        )

    notices = {}
    for ligne in lignes:
        nom = ligne.get(colonnes["fichier"])
        notice = _notice(ligne, colonnes)
        if not _vide(nom) and notice:
            notices[cle_fichier(nom)] = notice
    return notices


def pour(nom_image, notices):
    """La notice de cette image, ou None."""
    return (notices or {}).get(cle_fichier(nom_image))


def contexte_modele(notice):
    """Ce que le modèle reçoit du catalogue, mot pour mot (voir `vlm.build_prompt`)."""
    if not notice:
        return None
    brut = notice.get("brut") or {}
    contexte = {
        "commune du catalogue": brut.get("commune") or notice.get("commune"),
        "édifice du catalogue": brut.get("edifice") or notice.get("edifice"),
        "quartier du catalogue": notice.get("quartier"),
    }
    return {cle: valeur for cle, valeur in contexte.items() if valeur} or None

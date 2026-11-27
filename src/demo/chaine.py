"""
La chaîne complète pour une carte postale, étape par étape, et son fichier d'état.

    1. lecture    : le modèle lit l'image et propose des noms de lieux (vlm.py)
    2. géocodage  : ces noms sont vérifiés sur le référentiel des communes
                    (lieux.py) puis convertis en coordonnées par l'API Nominatim
                    d'OpenStreetMap (geocode.py)
    3. carte      : la carte postale devient un point sur la carte (carte.py)

Chaque carte postale est un dict qui garde le résultat de chaque étape franchie :

    fichier, empreinte, vignette, notice
    lecture   : {modele, latence_s, champs, resultat}            — après l'étape 1
    geocodage : {departement_declare, resultat, corrections,
                 niveau, source, lat, lon, adresse, requete,
                 rejets}                                          — après l'étape 2

Ce dict est aussi, tel quel, ce que la démo exporte en JSON et sait réimporter :
on reprend alors chaque carte là où elle en était — après la lecture (il reste à
géocoder), après le géocodage, ou une fois placée sur la carte. Le format est
fermé : un fichier qui s'en écarte est refusé en bloc, avec la raison.
"""

import base64
import binascii
import datetime
import hashlib
import io
import json
import re

from PIL import Image

from . import geocode, images, lieux, notices, vlm

FORMAT = "cartadata-cartes-postales"
VERSION = 1
ETAPES = ("lecture", "geocodage", "carte")
NIVEAUX_PLACES = ("monument", "lieu_dit", "commune", "departement")

MAX_CARTES = 200
MAX_TEXTE = 4000
MAX_VIGNETTE = 200_000  # octets, une fois décodée

ABSENTS = {cle: spec["absent"] for cle, spec in vlm.FIELDS.items()}


# --- Étapes -------------------------------------------------------------------


def etape(carte):
    """Dernière étape franchie par une carte : « lecture », « geocodage » ou « carte »."""
    geo = carte.get("geocodage")
    if not geo:
        return "lecture"
    return "carte" if geo.get("niveau") in NIVEAUX_PLACES else "geocodage"


def resultat(carte):
    """Les noms retenus : ceux du géocodage s'il a eu lieu, sinon ceux du modèle."""
    geo = carte.get("geocodage") or {}
    return geo.get("resultat") or (carte.get("lecture") or {}).get("resultat") or {}


def lire(donnees, nom, champs, modele, api_key=None, notice=None, proxies=None,
         **reglages):
    """Étape 1 — le modèle lit l'image. Renvoie (carte, réponse brute du modèle).

    modele : entrée de `modeles.proposes()` (slug, titre, et url pour un serveur à nous).

    Raises:
        ValueError: image illisible.
        vlm.VLMError: le modèle n'a pas répondu, ou pas de façon exploitable.
    """
    image, _ = images.preparer_image(donnees)
    reponse = vlm.analyser_carte(
        image_bytes=image,
        fields=champs,
        model=modele["slug"],
        api_key=api_key,
        contexte=notices.contexte_modele(notice),
        api_url=modele.get("url") or None,
        proxies=proxies,
        **reglages,
    )
    connus = set(vlm.FIELDS) | {"indices"}
    carte = {
        "fichier": nom,
        "empreinte": hashlib.sha1(image).hexdigest(),
        "vignette": images.vignette(image),
        "notice": _notice_exportable(notice),
        "lecture": {
            "modele": modele["titre"],
            "latence_s": reponse.get("latence_s"),
            "champs": [c for c in champs if c not in vlm.CHAMPS_CACHES],
            "resultat": {c: str(v) for c, v in (reponse["resultat"] or {}).items()
                         if c in connus and v is not None},
        },
        "geocodage": None,
    }
    return carte, reponse


def geocoder(carte, departement_declare):
    """Étape 2 — vérifie les noms lus, puis les géocode. Complète et renvoie la carte."""
    notice = carte.get("notice") or {}

    # Le modèle confond parfois les niveaux (un département donné pour une
    # commune) : le référentiel officiel des communes remet les noms à leur
    # place avant le géocodage.
    corrige, corrections = lieux.corriger(
        dict(carte["lecture"]["resultat"]), ABSENTS, departement_declare
    )
    corrections = list(corrections)
    departement = corrige.get("departement")

    # La commune du catalogue, saisie par un archiviste, prime sur celle que
    # lit le modèle — comme dans la chaîne complète.
    commune = corrige.get("commune")
    if notice.get("commune"):
        officielle = lieux.nom_officiel(notice["commune"], departement)
        # Le modèle recopie parfois la forme du catalogue (« Apt (Vaucluse,
        # France) ») : on compare les noms, pas leur habillage.
        lue = lieux.nom_officiel(notices.nettoyer_commune(commune) or "", departement)
        if lieux.normaliser(officielle) != lieux.normaliser(lue):
            corrections.append(
                f"le catalogue indique « {officielle} » : c'est cette commune qui a "
                "été retenue."
            )
        corrige["commune"] = officielle
        commune = officielle

    geo = geocode.geocoder_cascade(
        commune=commune,
        lieu_dit=corrige.get("lieu_dit"),
        monument=corrige.get("monument"),
        departement=departement,
        ancre=lieux.coordonnees(commune, departement),
        notice=notice,
    )
    carte["geocodage"] = {
        "departement_declare": departement_declare,
        "resultat": corrige,
        "corrections": corrections,
        "niveau": geo["niveau"],
        "source": geo["source"],
        "lat": geo["lat"],
        "lon": geo["lon"],
        "adresse": geo["adresse"],
        "requete": geo["requete"],
        "rejets": geo["rejets"],
    }
    return carte


def _notice_exportable(notice):
    if not notice:
        return None
    propre = {c: notice.get(c) for c in ("commune", "edifice", "quartier", "dates")
              if notice.get(c)}
    return propre or None


# --- Fichier d'état : export --------------------------------------------------


def exporter(cartes, departement=None):
    """Toutes les cartes de la visite, chacune avec les étapes qu'elle a franchies."""
    sortie = []
    for carte in cartes:
        copie = {
            "fichier": carte["fichier"],
            "empreinte": carte["empreinte"],
            "etape": etape(carte),
            "vignette": base64.b64encode(carte["vignette"]).decode()
            if carte.get("vignette") else None,
            "notice": carte.get("notice"),
            "lecture": carte["lecture"],
            "geocodage": carte.get("geocodage"),
        }
        sortie.append(copie)
    return json.dumps(
        {
            "format": FORMAT,
            "version": VERSION,
            "exporte_le": datetime.datetime.now(datetime.timezone.utc)
            .replace(microsecond=0).isoformat(),
            "departement": departement,
            "attribution": geocode.ATTRIBUTION,
            "cartes": sortie,
        },
        ensure_ascii=False,
        indent=1,
    )


# --- Fichier d'état : import, strict ------------------------------------------


class FormatInvalide(ValueError):
    """Le fichier n'est pas un export de la démo. Le message dit pourquoi."""


def _exiger(condition, message):
    if not condition:
        raise FormatInvalide(message)


def _cles(objet, attendues, facultatives, ou):
    _exiger(isinstance(objet, dict), f"{ou} : un objet est attendu.")
    inconnues = sorted(set(objet) - set(attendues) - set(facultatives))
    if inconnues:
        raise FormatInvalide(f"{ou} : clé inconnue « {inconnues[0]} ».")
    manquantes = sorted(set(attendues) - set(objet))
    if manquantes:
        raise FormatInvalide(f"{ou} : clé manquante « {manquantes[0]} ».")


def _texte(valeur, ou, maximum=MAX_TEXTE, vide_permis=True):
    _exiger(isinstance(valeur, str), f"{ou} : du texte est attendu.")
    _exiger(len(valeur) <= maximum, f"{ou} : texte trop long.")
    _exiger(vide_permis or valeur.strip(), f"{ou} : valeur vide.")
    return valeur


def _texte_ou_rien(valeur, ou, maximum=MAX_TEXTE):
    return None if valeur is None else _texte(valeur, ou, maximum)


def _nombre(valeur, ou, mini, maxi):
    _exiger(isinstance(valeur, (int, float)) and not isinstance(valeur, bool),
            f"{ou} : un nombre est attendu.")
    _exiger(mini <= valeur <= maxi, f"{ou} : valeur hors limites.")
    return float(valeur)


def _noms(valeur, ou):
    """Dict {champ: texte}, limité aux champs que la démo connaît."""
    _exiger(isinstance(valeur, dict), f"{ou} : un objet est attendu.")
    connus = set(vlm.FIELDS) | {"indices"}
    for cle, texte in valeur.items():
        _exiger(cle in connus, f"{ou} : champ inconnu « {cle} ».")
        _texte(texte, f"{ou}.{cle}")
    return dict(valeur)


def _vignette(valeur, ou):
    """Décode, vérifie que c'est une image, et la réencode : rien d'autre n'entre."""
    if valeur is None:
        return None
    _texte(valeur, ou, maximum=MAX_VIGNETTE * 2)
    try:
        octets = base64.b64decode(valeur, validate=True)
    except (binascii.Error, ValueError):
        raise FormatInvalide(f"{ou} : encodage base64 invalide.")
    _exiger(len(octets) <= MAX_VIGNETTE, f"{ou} : image trop lourde.")
    try:
        image = Image.open(io.BytesIO(octets))
        image.load()
    except Exception:
        raise FormatInvalide(f"{ou} : ce n'est pas une image.")
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    image.thumbnail((images.COTE_VIGNETTE * 2, images.COTE_VIGNETTE * 2))
    tampon = io.BytesIO()
    image.save(tampon, format="JPEG", quality=70)
    return tampon.getvalue()


def _lecture(valeur, ou):
    _cles(valeur, ("modele", "resultat"), ("latence_s", "champs"), ou)
    champs = valeur.get("champs")
    if champs is None:
        champs = [c for c in vlm.DEFAULT_FIELDS if c not in vlm.CHAMPS_CACHES]
    _exiger(isinstance(champs, list) and all(c in vlm.FIELDS for c in champs),
            f"{ou}.champs : liste de champs connus attendue.")
    latence = valeur.get("latence_s")
    return {
        "modele": _texte(valeur["modele"], f"{ou}.modele", 200),
        "latence_s": None if latence is None else _nombre(latence, f"{ou}.latence_s", 0, 3600),
        "champs": list(champs),
        "resultat": _noms(valeur["resultat"], f"{ou}.resultat"),
    }


def _geocodage(valeur, ou):
    if valeur is None:
        return None
    _cles(valeur, ("resultat", "niveau", "source"),
          ("departement_declare", "corrections", "lat", "lon", "adresse", "requete", "rejets"),
          ou)
    niveau, source = valeur["niveau"], valeur["source"]
    _exiger(niveau in geocode.NIVEAUX, f"{ou}.niveau : valeur inconnue.")
    _exiger(source in geocode.SOURCES, f"{ou}.source : valeur inconnue.")
    lat, lon = valeur.get("lat"), valeur.get("lon")
    if niveau in NIVEAUX_PLACES:
        lat = _nombre(lat, f"{ou}.lat", -90, 90)
        lon = _nombre(lon, f"{ou}.lon", -180, 180)
    else:
        _exiger(lat is None and lon is None,
                f"{ou} : une carte sans position ne peut pas avoir de coordonnées.")

    corrections = valeur.get("corrections") or []
    _exiger(isinstance(corrections, list), f"{ou}.corrections : une liste est attendue.")
    rejets = valeur.get("rejets") or []
    _exiger(isinstance(rejets, list) and len(rejets) <= 50,
            f"{ou}.rejets : une liste est attendue.")
    propres = []
    for i, rejet in enumerate(rejets):
        _cles(rejet, ("requete", "raison"), (), f"{ou}.rejets[{i}]")
        propres.append({"requete": _texte(rejet["requete"], f"{ou}.rejets[{i}].requete", 500),
                        "raison": _texte(rejet["raison"], f"{ou}.rejets[{i}].raison", 500)})
    return {
        "departement_declare": _texte_ou_rien(valeur.get("departement_declare"),
                                              f"{ou}.departement_declare", 100),
        "resultat": _noms(valeur["resultat"], f"{ou}.resultat"),
        "corrections": [_texte(c, f"{ou}.corrections", 1000) for c in corrections],
        "niveau": niveau,
        "source": source,
        "lat": lat,
        "lon": lon,
        "adresse": _texte_ou_rien(valeur.get("adresse"), f"{ou}.adresse", 1000),
        "requete": _texte_ou_rien(valeur.get("requete"), f"{ou}.requete", 500),
        "rejets": propres,
    }


def _notice(valeur, ou):
    if valeur is None:
        return None
    _cles(valeur, (), ("commune", "edifice", "quartier", "dates"), ou)
    return {c: _texte(v, f"{ou}.{c}", 300) for c, v in valeur.items() if v is not None} or None


def importer(donnees):
    """Relit un export de la démo. Renvoie (cartes, département déclaré ou None).

    Raises:
        FormatInvalide: le fichier n'a pas exactement le format attendu.
    """
    if isinstance(donnees, bytes):
        try:
            donnees = donnees.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise FormatInvalide("Le fichier n'est pas du texte UTF-8.")
    try:
        document = json.loads(donnees)
    except ValueError:
        raise FormatInvalide("Le fichier n'est pas un JSON lisible.")

    _cles(document, ("format", "version", "cartes"),
          ("exporte_le", "departement", "attribution"), "Fichier")
    _exiger(document["format"] == FORMAT,
            f"Ce fichier n'est pas un export de cette démo (format « {FORMAT} » attendu).")
    _exiger(document["version"] == VERSION,
            f"Version {document['version']!r} non reconnue (version {VERSION} attendue).")
    departement = _texte_ou_rien(document.get("departement"), "departement", 100)
    if departement is not None:
        _exiger(lieux.est_departement(departement),
                f"departement : « {departement} » n'est pas un département connu.")
        departement = lieux.nom_departement(departement)

    brutes = document["cartes"]
    _exiger(isinstance(brutes, list), "cartes : une liste est attendue.")
    _exiger(len(brutes) <= MAX_CARTES, f"cartes : {MAX_CARTES} cartes au maximum.")

    cartes = []
    for i, brute in enumerate(brutes):
        ou = f"cartes[{i}]"
        _cles(brute, ("fichier", "empreinte", "lecture"),
              ("etape", "vignette", "notice", "geocodage"), ou)
        empreinte = _texte(brute["empreinte"], f"{ou}.empreinte", 64, vide_permis=False)
        _exiger(re.fullmatch(r"[0-9a-f]{40}", empreinte),
                f"{ou}.empreinte : 40 chiffres hexadécimaux attendus.")
        carte = {
            "fichier": _texte(brute["fichier"], f"{ou}.fichier", 300, vide_permis=False),
            "empreinte": empreinte,
            "vignette": _vignette(brute.get("vignette"), f"{ou}.vignette"),
            "notice": _notice(brute.get("notice"), f"{ou}.notice"),
            "lecture": _lecture(brute["lecture"], f"{ou}.lecture"),
            "geocodage": _geocodage(brute.get("geocodage"), f"{ou}.geocodage"),
        }
        annoncee = brute.get("etape")
        _exiger(annoncee is None or annoncee == etape(carte),
                f"{ou}.etape : « {annoncee} » ne correspond pas au contenu de la carte "
                f"(« {etape(carte)} »).")
        cartes.append(carte)
    return cartes, departement


def fusionner(existantes, nouvelles):
    """Ajoute des cartes à la visite ; une carte déjà présente est remplacée."""
    arrivees = {c["empreinte"] for c in nouvelles}
    return [c for c in existantes if c["empreinte"] not in arrivees] + list(nouvelles)

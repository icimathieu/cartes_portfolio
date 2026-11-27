"""
Géocodage en cascade via Nominatim, sans base de connaissances externe.

Reprise de la logique de la pipeline (`pipeline/lib/nominatim.py` du dépôt de
travail). Sans notice du catalogue, la cascade se réduit à ce que le modèle a lu :

  1. monument + commune
  2. lieu-dit + commune
  3. commune seule

Avec une notice du catalogue (commune, édifice, quartier saisis par les
archivistes), chaque niveau est validé de façon croisée, comme dans la chaîne
complète :

  - le monument lu par le modèle et l'édifice du catalogue sont géocodés tous
    les deux ; à moins de CROSS_KM l'un de l'autre, le modèle est confirmé et
    il l'emporte (il est plus détaillé) ; sinon c'est le catalogue, source
    humaine, qui l'emporte ;
  - même logique pour le lieu-dit du modèle et le quartier du catalogue ;
  - la commune du catalogue prime sur celle du modèle.

Un résultat situé à plus de FILTRE_KM du centre de la commune est rejeté :
c'est le garde-fou contre les homonymes d'un bout à l'autre de la France.

Politique d'usage Nominatim : une requête par seconde au maximum pour toute
l'application, un User-Agent identifiable, et attribution OpenStreetMap
affichée à côté du résultat.
"""

import math
import re
import threading
import time

import requests

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = (
    "cartes-postales-demo/1.0 (CartaData, École nationale des chartes - PSL; "
    "mathieu.riviere@chartes.psl.eu)"
)
ATTRIBUTION = "© Contributeurs OpenStreetMap — géocodage Nominatim"
DELAI_ENTRE_APPELS = 1.1
FILTRE_KM = 20.0
CROSS_KM = 2.0  # seuil de concordance modèle ↔ catalogue, comme dans la pipeline

NIVEAUX = {
    "monument": "monument ou édifice",
    "lieu_dit": "lieu-dit ou quartier",
    "commune": "commune (point posé au centre du village)",
    "departement": "département (point posé au centre)",
    "echec": "aucun lieu trouvé",
}

# D'où vient le point retenu. Mêmes étiquettes que la colonne `geo_source` des
# livrables de la pipeline, pour que l'export de la démo se lise pareil.
SOURCES = {
    "monument_valide": "monument lu par le modèle, confirmé par le catalogue",
    "edifice": "édifice du catalogue",
    "monument": "monument lu par le modèle",
    "hamlet_valide": "lieu-dit lu par le modèle, confirmé par le catalogue",
    "quartier": "quartier du catalogue",
    "hamlet": "lieu-dit lu par le modèle",
    "commune_referentiel": "centre de la commune (référentiel officiel)",
    "commune_geocodee": "centre de la commune (OpenStreetMap)",
    "departement": "centre du département",
    "echec": "aucune localisation",
}

_verrou = threading.Lock()
_dernier_appel = [0.0]
_cache = {}


def _absent(valeur):
    if not valeur or not str(valeur).strip():
        return True
    return str(valeur).strip().lower().startswith("aucun")


def _candidats(valeur):
    """Termes à essayer pour un même niveau, du plus complet au plus simple.

    Les modèles renvoient souvent plusieurs lieux d'un coup (« Palais des Papes et
    les Remparts »), introuvables tels quels dans OpenStreetMap : on retente alors
    chaque partie séparément.
    """
    terme = str(valeur).strip()
    essais = [terme]
    for separateur in (" et ", " & ", ", "):
        if separateur in terme.lower():
            morceaux = re.split(separateur, terme, flags=re.IGNORECASE)
            essais += [m.strip() for m in morceaux if len(m.strip()) > 3]
            break
    vus, propres = set(), []
    for essai in essais:
        cle = essai.lower()
        if essai and cle not in vus:
            vus.add(cle)
            propres.append(essai)
    return propres


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def interroger_nominatim(requete, timeout=15):
    """Un appel Nominatim, mis en cache et limité à une requête par seconde."""
    if not requete or not requete.strip():
        return None
    cle = requete.strip().lower()
    if cle in _cache:
        return _cache[cle]

    with _verrou:
        attente = DELAI_ENTRE_APPELS - (time.monotonic() - _dernier_appel[0])
        if attente > 0:
            time.sleep(attente)
        try:
            resp = requests.get(
                NOMINATIM_URL,
                params={
                    "q": requete,
                    "format": "json",
                    "limit": 1,
                    "addressdetails": 1,
                    "countrycodes": "fr",
                },
                headers={"User-Agent": USER_AGENT},
                timeout=timeout,
            )
            donnees = resp.json() if resp.status_code == 200 else []
        except (requests.RequestException, ValueError):
            donnees = []
        finally:
            _dernier_appel[0] = time.monotonic()

    resultat = None
    if donnees:
        resultat = {
            "lat": float(donnees[0]["lat"]),
            "lon": float(donnees[0]["lon"]),
            "adresse": donnees[0].get("display_name", ""),
        }
    _cache[cle] = resultat
    return resultat


def _chercher(valeur, cadre, ancre, commune, rejets):
    """Premier candidat d'un terme que Nominatim trouve à distance plausible."""
    if _absent(valeur):
        return None
    for terme in _candidats(valeur):
        requete = f"{terme}{cadre}"
        trouve = interroger_nominatim(requete)
        if not trouve:
            rejets.append({"requete": requete, "raison": "introuvable dans OpenStreetMap"})
            continue
        distance = None
        if ancre:
            distance = haversine_km(trouve["lat"], trouve["lon"], ancre["lat"], ancre["lon"])
            if distance > FILTRE_KM:
                rejets.append({
                    "requete": requete,
                    "raison": f"écarté : à {distance:.0f} km de {commune}",
                })
                continue
        return {**trouve, "requete": requete, "distance": distance}
    return None


def _departager(du_modele, du_catalogue, etiquettes):
    """Validation croisée d'un niveau : (résultat retenu, étiquette de source).

    etiquettes : (modèle confirmé, catalogue, modèle seul).
    """
    confirme, catalogue, seul = etiquettes
    if du_modele and du_catalogue:
        ecart = haversine_km(du_modele["lat"], du_modele["lon"],
                             du_catalogue["lat"], du_catalogue["lon"])
        if ecart <= CROSS_KM:
            return du_modele, confirme
        return du_catalogue, catalogue
    if du_modele:
        return du_modele, seul
    if du_catalogue:
        return du_catalogue, catalogue
    return None, None


def geocoder_cascade(commune=None, lieu_dit=None, monument=None, ancre=None,
                     departement=None, notice=None):
    """Géocode le lieu le plus précis possible.

    ancre : coordonnées de la commune déjà connues (référentiel officiel). Elles
    évitent un appel à Nominatim et, surtout, une commune homonyme à l'autre
    bout de la France.

    notice : métadonnées du catalogue pour cette carte, si l'institution les
    fournit — dict aux clés facultatives `edifice` et `quartier` (la commune du
    catalogue, elle, doit déjà être passée dans `commune`). Chaque niveau est
    alors validé de façon croisée, voir l'en-tête du module.

    Returns:
        dict : niveau, libelle_niveau, source, libelle_source, lat, lon, adresse,
        requete, distance_commune_km, rejets (liste des requêtes écartées et
        pourquoi). Le niveau vaut "echec" si rien n'a pu être géocodé.
    """
    rejets = []
    notice = notice or {}
    commune_propre = None if _absent(commune) else str(commune).strip()
    dept = None if _absent(departement) else str(departement).strip()
    # Le département imprimé sur la carte lève les homonymes de communes.
    suffixe = f", {dept}, France" if dept else ", France"

    source_commune = "commune_referentiel"
    if ancre is None and commune_propre:
        ancre = interroger_nominatim(f"{commune_propre}{suffixe}")
        source_commune = "commune_geocodee"

    def resultat(niveau, source, trouve, requete, distance):
        return {
            "niveau": niveau,
            "libelle_niveau": NIVEAUX[niveau],
            "source": source,
            "libelle_source": SOURCES[source],
            "lat": trouve["lat"] if trouve else None,
            "lon": trouve["lon"] if trouve else None,
            "adresse": trouve["adresse"] if trouve else None,
            "requete": requete,
            "distance_commune_km": None if distance is None else round(distance, 1),
            "rejets": rejets,
        }

    paliers = (
        ("monument", monument, notice.get("edifice"),
         ("monument_valide", "edifice", "monument")),
        ("lieu_dit", lieu_dit, notice.get("quartier"),
         ("hamlet_valide", "quartier", "hamlet")),
    )
    # Sans commune, le département suffit à borner la recherche : une carte
    # du mont Ventoux ne relève d'aucune commune dans les catalogues, et
    # mieux vaut la poser sur l'observatoire que sur le département entier.
    if commune_propre or dept:
        cadre = f", {commune_propre}{suffixe}" if commune_propre else suffixe
        for niveau, du_modele, du_catalogue, etiquettes in paliers:
            trouve, source = _departager(
                _chercher(du_modele, cadre, ancre, commune_propre, rejets),
                _chercher(du_catalogue, cadre, ancre, commune_propre, rejets),
                etiquettes,
            )
            if trouve:
                return resultat(niveau, source, trouve, trouve["requete"],
                                trouve["distance"])

    if ancre:
        return resultat("commune", source_commune, ancre,
                        f"{commune_propre}{suffixe}", 0.0)

    # Dernier recours : la carte nomme un département mais aucune commune
    # identifiable. Mieux vaut un point à cette échelle qu'aucun point.
    if dept:
        trouve = interroger_nominatim(f"{dept}, France")
        if trouve:
            return resultat("departement", "departement", trouve, f"{dept}, France", None)

    return resultat("echec", "echec", None, None, None)

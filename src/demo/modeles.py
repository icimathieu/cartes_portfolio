"""
Modèles proposés au visiteur de la démo.

Choisis d'après le benchmark des 84 cartes du Vaucluse (repo privé
`cartes_benchmark`, `RAPPORT.md` du 2026-09-17). Le propos de la page est la
comparaison : de petits modèles à poids ouverts, sans aucune aide, face à un
modèle frontière parmi les plus puissants du marché.

Le coût par image n'est volontairement pas affiché : ce n'est que le prix de
calcul chez un intermédiaire, sans rapport avec la valeur de la prestation,
qui est surtout du travail humain.

Pas de repli automatique : si un modèle disparaît (les versions « preview »
peuvent être retirées), le visiteur doit le voir plutôt que recevoir en douce
les résultats d'un autre modèle. Tout modèle listé doit avoir un fournisseur
sans conservation des données (ZDR) acceptant un schéma JSON strict.

Trois modèles, toujours proposés dans cet ordre :
  - le nôtre : un petit modèle ouvert servi par une machine à nous (adresse dans
    la variable d'environnement DEMO_LOCAL_URL, serveur compatible OpenAI tel que
    llama-server). L'image ne quitte alors pas nos machines. Il reste dans la
    liste même quand le serveur est éteint ou non déclaré : la page l'indique et
    renvoie vers les deux autres ;
  - un modèle ouvert de même famille, appelé en ligne ;
  - un gros modèle fermé du commerce, appelé en ligne.
"""

import os
import threading
import time

import requests

MODELES = {
    "pipeline": {
        "slug": "qwen/qwen3-vl-8b-instruct",
        "titre": "Le modèle ouvert utilisé sur le Vaucluse, en ligne",
        "detail": "Qwen3-VL 8B, à poids ouverts, appelé chez un hébergeur.",
    },
    "frontiere": {
        "slug": "google/gemini-3.1-pro-preview",
        "titre": "Un gros modèle fermé, en ligne (type ChatGPT ou Gemini)",
        "detail": "Gemini 3.1 Pro : poids fermés, environ quinze fois plus cher par image.",
    },
}

DEFAUT = "pipeline"

# Petits modèles servis en local, par nom de modèle déclaré au serveur
# (DEMO_LOCAL_MODEL). Les chiffres viennent du banc d'essai des 84 cartes.
LOCAUX = {
    "qwen3.5-4b": "Qwen3.5-4B, 4 milliards de paramètres",
    "qwen3.5-2b": "Qwen3.5-2B, 2 milliards de paramètres",
    "qwen3.5-9b": "Qwen3.5-9B, 9 milliards de paramètres",
    "bonsai2-9b": "Bonsai 2, 9 milliards de paramètres compressés à 2 bits",
    "gemma-4-e2b": "Gemma 4 E2B, 2 milliards de paramètres",
    "gemma-4-e4b": "Gemma 4 E4B, 4 milliards de paramètres",
    "qwen3-vl-4b": "Qwen3-VL-4B, 4 milliards de paramètres",
}
NOM_LOCAL_PAR_DEFAUT = "qwen3.5-4b"

# Une légende de carte postale tient en une centaine de tokens. Plafonner la
# réponse borne le pire cas : un petit modèle qui s'emballe sur une carte sans
# légende écrirait sinon jusqu'à la limite, soit plus d'une minute d'attente.
MAX_TOKENS_LOCAL = 500

DUREE_CACHE_SANTE = 10  # secondes entre deux vérifications du serveur local
_sante = {"instant": 0.0, "url": None, "ok": False}
_verrou_sante = threading.Lock()


def url_locale():
    return os.environ.get("DEMO_LOCAL_URL", "").strip()


def cle_locale():
    """Clé du serveur local, s'il en exige une (DEMO_LOCAL_KEY)."""
    return os.environ.get("DEMO_LOCAL_KEY", "").strip() or None


def relais_local():
    """Relais HTTP par lequel joindre le serveur local (DEMO_LOCAL_PROXY), ou None.

    Sert quand le serveur du modèle n'est joignable qu'à travers un relais
    (réseau privé). En local, aucun relais.
    """
    relais = os.environ.get("DEMO_LOCAL_PROXY", "").strip()
    return {"http": relais, "https": relais} if relais else None


def local_disponible(force=False):
    """Notre serveur répond-il ? Vérifié au plus toutes les DUREE_CACHE_SANTE secondes.

    Sans adresse déclarée (DEMO_LOCAL_URL), ou si le serveur est éteint, la
    réponse est non : la page le dit et renvoie vers les modèles en ligne.
    """
    url = url_locale()
    if not url:
        return False
    with _verrou_sante:
        frais = time.monotonic() - _sante["instant"] < DUREE_CACHE_SANTE
        if frais and not force and _sante["url"] == url:
            return _sante["ok"]
        racine = url.split("/v1/")[0]
        try:
            ok = requests.get(f"{racine}/health", timeout=4,
                              proxies=relais_local()).status_code == 200
        except requests.RequestException:
            ok = False
        _sante.update(instant=time.monotonic(), url=url, ok=ok)
        return ok


def proposes():
    """Les trois modèles offerts au visiteur, le nôtre en tête.

    Le modèle local figure toujours dans la liste, même éteint : c'est la
    page qui signale son indisponibilité (`local_disponible`).
    """
    nom = os.environ.get("DEMO_LOCAL_MODEL", "").strip() or NOM_LOCAL_PAR_DEFAUT
    lieu = os.environ.get("DEMO_LOCAL_LIEU", "").strip() or "sur notre propre serveur"
    local = {
        "slug": nom,
        "url": url_locale(),
        "local": True,
        "titre": f"Un petit modèle ouvert, {lieu}",
        "detail": f"{LOCAUX.get(nom, nom)}. L'image ne quitte pas nos machines.",
    }
    return {"local": local, **MODELES}


def defaut():
    """Le nôtre s'il répond, sinon le modèle ouvert en ligne."""
    return "local" if local_disponible() else DEFAUT

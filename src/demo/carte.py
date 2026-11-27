"""
Carte cumulée des cartes postales analysées, et ses exports.

C'est la fin de la chaîne : chaque carte analysée devient un point, coloré selon
la précision atteinte, avec sa vignette et ce qui a été lu — la même logique
que la carte livrée aux Archives départementales de Vaucluse
(`pipeline/scripts/s05_carte.py` du dépôt de travail).

Les cartes postales sont les dicts décrits dans `chaine.py` : seules celles dont
le géocodage a abouti deviennent des points.

Les exports reprennent les noms de colonnes des livrables de la pipeline
(`vlm_*` pour ce que lit le modèle, `scrape_*` pour le catalogue, `geo_*` pour
le géocodage) : un fichier sorti de la démo se lit comme un fichier livré.
"""

import base64
import csv
import html
import io
import json

import folium
from folium.plugins import MarkerCluster

from . import chaine, geocode

# Précision atteinte → couleur du point (noms de couleurs imposés par Leaflet)
# et teinte de la légende. Vert, or, rouge : les couleurs de la carte livrée.
PRECISIONS = {
    "monument": {"epingle": "green", "teinte": "#046B58", "libelle": "Bâtiment ou monument"},
    "lieu_dit": {"epingle": "orange", "teinte": "#E49B0F", "libelle": "Lieu-dit ou quartier"},
    "commune": {"epingle": "red", "teinte": "#E45955", "libelle": "Commune (centre)"},
    "departement": {"epingle": "gray", "teinte": "#8A8A8A", "libelle": "Département (centre)"},
}
NIVEAUX_PLACES = tuple(PRECISIONS)

COLONNES = [
    "file_name", "vlm_city", "vlm_hamlet", "vlm_monument", "vlm_ocr_text",
    "scrape_ville", "scrape_edifice", "scrape_quartier", "scrape_dates",
    "geo_lat", "geo_lon", "geo_adresse", "geo_source", "modele",
]


def est_placee(analyse):
    return chaine.etape(analyse) == "carte"


def bilan(analyses):
    """Nombre de cartes par précision atteinte, sans position, ou pas encore géocodées."""
    compte = {niveau: 0 for niveau in NIVEAUX_PLACES}
    compte["echec"] = 0
    compte["a_geocoder"] = 0
    for analyse in analyses:
        geo = analyse.get("geocodage")
        if not geo:
            compte["a_geocoder"] += 1
        else:
            compte[geo["niveau"] if geo["niveau"] in NIVEAUX_PLACES else "echec"] += 1
    return compte


def _texte(valeur):
    """Tout ce qui vient du modèle ou d'une image est du texte, jamais du HTML."""
    return html.escape(str(valeur or "").strip())


def _present(valeur):
    return bool(valeur) and not str(valeur).strip().lower().startswith("aucun")


def _fenetre(analyse):
    """Contenu de la fenêtre qui s'ouvre au clic sur un point."""
    resultat = chaine.resultat(analyse)
    notice = analyse.get("notice") or {}
    geo = analyse["geocodage"]
    teinte = PRECISIONS[geo["niveau"]]["teinte"]

    image = ""
    if analyse.get("vignette"):
        encodee = base64.b64encode(analyse["vignette"]).decode()
        image = (
            '<div style="text-align:center;margin-bottom:8px;">'
            f'<img src="data:image/jpeg;base64,{encodee}" alt="Carte postale" '
            'style="max-width:100%;border:1px solid #ccc;border-radius:4px;"></div>'
        )

    legende = ""
    if resultat.get("texte_imprime"):
        legende = (
            '<div style="font-family:Georgia,serif;font-style:italic;font-size:14px;'
            f'margin-bottom:10px;line-height:1.25;border-left:3px solid {teinte};'
            f'padding-left:8px;white-space:pre-line;">{_texte(resultat["texte_imprime"])}</div>'
        )

    lignes = []
    for libelle, valeur in (
        ("Commune", resultat.get("commune")),
        ("Lieu-dit", resultat.get("lieu_dit")),
        ("Monument", resultat.get("monument")),
        ("Édifice (catalogue)", notice.get("edifice")),
        ("Quartier (catalogue)", notice.get("quartier")),
        ("Date (catalogue)", notice.get("dates")),
    ):
        if _present(valeur):
            lignes.append(f'<b style="color:{teinte};">{libelle} :</b> {_texte(valeur)}')

    return (
        '<div style="width:280px;font-family:\'Segoe UI\',Helvetica,sans-serif;color:#333;">'
        f'<h4 style="color:{teinte};margin:0 0 8px 0;font-size:13px;">{_texte(analyse.get("fichier"))}</h4>'
        f"{image}{legende}"
        f'<div style="font-size:12px;line-height:1.6;">{"<br>".join(lignes)}'
        '<hr style="border:0;border-top:1px solid #ddd;margin:8px 0;">'
        '<div style="font-size:11px;color:#555;"><b>Précision du placement :</b><br>'
        f'{_texte(PRECISIONS[geo["niveau"]]["libelle"])} — {_texte(geocode.SOURCES.get(geo["source"], ""))}'
        "</div></div></div>"
    )


# Fond de carte : le Plan IGN de la Géoplateforme (service public, licence
# ouverte, sans clé). Les tuiles d'openstreetmap.org exigent un en-tête Referer :
# une carte ouverte depuis un fichier, comme notre export HTML, n'en envoie pas
# et n'affiche alors que des pavés « Access blocked ».
FOND_TUILES = (
    "https://data.geopf.fr/wmts?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0"
    "&LAYER=GEOGRAPHICALGRIDSYSTEMS.PLANIGNV2&STYLE=normal&FORMAT=image/png"
    "&TILEMATRIXSET=PM&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}"
)
FOND_ATTRIBUTION = "Fond de carte © IGN – Géoplateforme"
FOND = {"tiles": FOND_TUILES, "attr": FOND_ATTRIBUTION, "max_zoom": 19}


def carte_seule(analyse):
    """Petite carte d'une seule carte postale, centrée sur son point."""
    if not est_placee(analyse):
        return None
    geo = analyse["geocodage"]
    zoom = {"monument": 16, "lieu_dit": 15, "commune": 13, "departement": 9}[geo["niveau"]]
    vue = folium.Map(location=[geo["lat"], geo["lon"]], zoom_start=zoom, **FOND)
    folium.Marker(
        [geo["lat"], geo["lon"]],
        tooltip=_texte(geo.get("requete")),
        icon=folium.Icon(color=PRECISIONS[geo["niveau"]]["epingle"], icon="image", prefix="fa"),
    ).add_to(vue)
    return vue


def _legende(compte):
    lignes = "".join(
        f'<div><span style="display:inline-block;width:11px;height:11px;border-radius:50%;'
        f'background:{spec["teinte"]};margin-right:6px;"></span>{spec["libelle"]} '
        f'<b>{compte[niveau]}</b></div>'
        for niveau, spec in PRECISIONS.items()
        if compte[niveau]
    )
    return (
        '<div style="position:fixed;bottom:18px;left:12px;z-index:9999;background:white;'
        'padding:8px 12px;border-radius:6px;box-shadow:0 1px 5px rgba(0,0,0,.35);'
        f'font:12px/1.7 \'Segoe UI\',Helvetica,sans-serif;color:#333;">{lignes}</div>'
    )


def construire(analyses):
    """Carte Folium de toutes les cartes placées, ou None s'il n'y en a aucune."""
    placees = [a for a in analyses if est_placee(a)]
    if not placees:
        return None

    points = [(a["geocodage"]["lat"], a["geocodage"]["lon"]) for a in placees]
    carte = folium.Map(location=points[-1], zoom_start=14, **FOND)
    # Plusieurs cartes tombent souvent sur le même point (le centre d'une
    # commune) : le regroupement les écarte en étoile au clic.
    groupe = MarkerCluster(options={"maxClusterRadius": 35}).add_to(carte)
    for analyse in placees:
        geo = analyse["geocodage"]
        folium.Marker(
            [geo["lat"], geo["lon"]],
            popup=folium.Popup(_fenetre(analyse), max_width=300),
            tooltip=_texte(analyse.get("fichier")),
            icon=folium.Icon(color=PRECISIONS[geo["niveau"]]["epingle"],
                             icon="image", prefix="fa"),
        ).add_to(groupe)

    if len(set(points)) > 1:
        lats, lons = [p[0] for p in points], [p[1] for p in points]
        carte.fit_bounds([[min(lats), min(lons)], [max(lats), max(lons)]],
                         padding=(40, 40), max_zoom=15)
    carte.get_root().html.add_child(folium.Element(_legende(bilan(placees))))
    return carte


def en_html(analyses):
    """La carte seule, dans un fichier HTML autonome à ouvrir ou à intégrer."""
    carte = construire(analyses)
    return carte.get_root().render() if carte else ""


def _ligne(analyse):
    resultat = chaine.resultat(analyse)
    notice = analyse.get("notice") or {}
    geo = analyse.get("geocodage") or {}
    return {
        "file_name": analyse.get("fichier", ""),
        "vlm_city": resultat.get("commune", ""),
        "vlm_hamlet": resultat.get("lieu_dit", ""),
        "vlm_monument": resultat.get("monument", ""),
        "vlm_ocr_text": resultat.get("texte_imprime", ""),
        "scrape_ville": notice.get("commune", ""),
        "scrape_edifice": notice.get("edifice", ""),
        "scrape_quartier": notice.get("quartier", ""),
        "scrape_dates": notice.get("dates", ""),
        "geo_lat": geo.get("lat") if geo.get("lat") is not None else "",
        "geo_lon": geo.get("lon") if geo.get("lon") is not None else "",
        "geo_adresse": geo.get("adresse") or "",
        "geo_source": geo.get("source", ""),
        "modele": (analyse.get("lecture") or {}).get("modele", ""),
    }


def en_csv(analyses):
    """Tableau de toutes les cartes analysées, placées ou non (UTF-8, lisible par Excel)."""
    tampon = io.StringIO()
    ecrivain = csv.DictWriter(tampon, fieldnames=COLONNES)
    ecrivain.writeheader()
    for analyse in analyses:
        ecrivain.writerow(_ligne(analyse))
    return "﻿" + tampon.getvalue()


def en_geojson(analyses):
    """Les cartes placées en GeoJSON, à ouvrir dans QGIS ou tout autre SIG."""
    entites = []
    for analyse in analyses:
        if not est_placee(analyse):
            continue
        proprietes = _ligne(analyse)
        lon, lat = proprietes.pop("geo_lon"), proprietes.pop("geo_lat")
        entites.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": proprietes,
        })
    return json.dumps(
        {
            "type": "FeatureCollection",
            "attribution": geocode.ATTRIBUTION,
            "features": entites,
        },
        ensure_ascii=False,
        indent=1,
    )

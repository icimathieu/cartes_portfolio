import os
import random
import sys
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

sys.path.insert(0, str(Path(__file__).parent.parent))
from demo import (  # noqa: E402
    carte,
    chaine,
    fonds,
    geocode,
    images,
    lieux,
    modeles,
    navigateur,
    quota,
    vlm,
)
from footer import render_footer  # noqa: E402

MAX_IMAGES_PAR_ESSAI = 5
TIRAGE_FONDS = 4  # cartes proposées à chaque tirage dans le fonds d'exemple
PAS_AFFICHAGE = 10  # cartes détaillées d'un coup (chacune porte sa petite carte)
CHAINE_COMPLETE = "Toute la chaîne : lecture, géocodage, carte"
LECTURE_SEULE = "La lecture seulement (géocodage ensuite, à la demande)"

st.title("🔧 Essayer sur vos cartes")

st.markdown(
    "Téléversez vos cartes postales et indiquez le département de votre service "
    "d'archives. Chaque carte suit alors toute la chaîne, en trois étapes :\n\n"
    "1. **Lecture** — un modèle de vision lit l'image et propose une commune, un "
    "lieu-dit et un monument.\n"
    "2. **Géocodage** — ces noms sont vérifiés contre les communes du département, "
    "puis convertis en coordonnées en interrogeant OpenStreetMap.\n"
    "3. **Carte** — la carte postale devient un point sur une carte interactive, "
    "que vous pouvez télécharger."
)

# --- État de la visite ------------------------------------------------------

etat = st.session_state
etat.setdefault("cartes", [])  # toutes les cartes de la visite, voir demo/chaine.py
etat.setdefault("images_utilisees", 0)
etat.setdefault("tirage", [])
etat.setdefault("affichees", PAS_AFFICHAGE)

# --- Reprise d'un travail exporté -------------------------------------------
# Traitée avant tout le reste : le département du fichier doit être posé avant
# que le menu des départements ne soit dessiné.

with st.expander("Reprendre un travail déjà exporté (fichier JSON de cette démo)"):
    st.caption(
        "Le fichier « État de la visite » téléchargeable en bas de page se réimporte "
        "ici. Chaque carte reprend là où elle en était : lue par le modèle mais pas "
        "encore géocodée, géocodée, ou déjà placée sur la carte. Seul ce format est "
        "accepté ; un fichier modifié à la main est relu, tant qu'il le respecte."
    )
    fichier_etat = st.file_uploader("Fichier JSON", type=["json"],
                                    label_visibility="collapsed", key="fichier_etat")
    if st.button("Importer", disabled=fichier_etat is None):
        try:
            importees, departement_importe = chaine.importer(fichier_etat.getvalue())
        except chaine.FormatInvalide as exc:
            st.error(f"Fichier refusé. {exc}")
        else:
            etat.cartes = chaine.fusionner(etat.cartes, importees)
            if departement_importe and not etat.get("departement_declare"):
                etat["departement_declare"] = departement_importe
            compte_import = {e: sum(chaine.etape(c) == e for c in importees)
                             for e in chaine.ETAPES}
            etat["message_import"] = (
                f"{len(importees)} carte(s) reprise(s) : {compte_import['lecture']} à "
                f"géocoder, {compte_import['geocodage']} géocodée(s) sans position, "
                f"{compte_import['carte']} placée(s) sur la carte."
            )
            st.rerun()
    if etat.get("message_import"):
        st.success(etat.pop("message_import"))

# --- Budget du jour et quota du visiteur (modèles appelés chez un tiers) -----

api_key = os.environ.get("OPENROUTER_API_KEY", "")
depense = st.cache_resource(lambda: quota.Depense())()
modeles_proposes = modeles.proposes()

# Le quota par visite vaut pour les trois modèles : le nôtre ne coûte rien à
# l'appel, mais c'est une seule petite machine. DEMO_SANS_QUOTA le lève pour une
# démonstration tenue par nous.
sans_quota = bool(os.environ.get("DEMO_SANS_QUOTA", "").strip())
quota_total = quota.quota_images(None)
restantes = max(quota_total - etat.images_utilisees, 0)
local_ok = local_ok_serveur = modeles.local_disponible()
if not sans_quota and restantes <= 0:
    local_ok = False

ouverte, message_budget = True, None
if api_key:
    ouverte, message_budget, _ = quota.etat_budget(api_key, depense)
en_ligne_dispo = bool(api_key) and ouverte and restantes > 0

if not sans_quota and not local_ok_serveur:
    if not ouverte:
        st.warning(message_budget, icon="⏳")
    elif not api_key:
        st.warning(
            "La démo est momentanément indisponible. Écrivez-nous et nous vous "
            "montrons la chaîne de traitement sur vos propres cartes.",
            icon="⏳",
        )


def _agent_utilisateur():
    """Signature du navigateur, vide si l'hôte ne la transmet pas."""
    try:
        return st.context.headers.get("User-Agent", "")
    except Exception:
        return ""


@st.cache_data(show_spinner=False, max_entries=120)
def _carte_du_fonds(nom, source):
    """Une carte du fonds d'exemple, réduite comme le serait une carte téléversée.

    `source` (dossier ou jeu de données) ne sert qu'à distinguer les fonds en mémoire.
    """
    return images.preparer_image(fonds.lire(nom))[0]


@st.cache_data(show_spinner=False, max_entries=120)
def _apercu(nom, source):
    """Vignette d'une carte du fonds d'exemple."""
    return images.vignette(_carte_du_fonds(nom, source), 320)


# --- Réglages de l'essai ----------------------------------------------------

cartes_du_fonds = fonds.cartes()
source_du_fonds = str(fonds.dossier() or fonds.jeu())

col_gauche, col_droite = st.columns([3, 2])

with col_gauche:
    fichiers = st.file_uploader(
        "Vos cartes postales (JPG ou PNG)",
        type=["jpg", "jpeg", "png"],
        accept_multiple_files=True,
        help=f"{MAX_IMAGES_PAR_ESSAI} images au maximum par essai.",
        disabled=not (local_ok or en_ligne_dispo),
    )

    if navigateur.refuse_les_cookies_tiers(_agent_utilisateur()):
        st.caption(
            "Téléversement refusé dans Safari ? Ouvrez la démo "
            "[en pleine page](https://icimathieu-cartes-portfolio.hf.space/essayer)."
        )

    selection_fonds = []
    if cartes_du_fonds:
        st.markdown(f"**Ou piochez parmi {len(cartes_du_fonds)} {fonds.presentation()}**")
        if (st.button(f"🎲 Tirer {TIRAGE_FONDS} cartes au hasard")
                or not set(etat.tirage) <= set(cartes_du_fonds) or not etat.tirage):
            etat.tirage = random.sample(
                cartes_du_fonds, min(TIRAGE_FONDS, len(cartes_du_fonds))
            )
        colonnes = st.columns(TIRAGE_FONDS)
        for colonne, nom_carte in zip(colonnes, etat.tirage):
            with colonne:
                try:
                    st.image(_apercu(nom_carte, source_du_fonds), use_container_width=True)
                except ValueError:
                    st.caption("Image indisponible pour le moment.")
                    continue
                if st.checkbox("Analyser", key=f"fonds_{nom_carte}"):
                    selection_fonds.append(nom_carte)

    # Les cartes du fonds viennent d'un département connu : le menu est prérempli
    # (avant qu'il ne soit dessiné, dans la colonne de droite).
    if selection_fonds and fonds.departement() and not etat.get("departement_declare"):
        etat["departement_declare"] = fonds.departement()

with col_droite:
    st.markdown("**De quel service d'archives viennent ces cartes ?** *(obligatoire)*")
    departement_declare = st.selectbox(
        "Département du service d'archives",
        options=lieux.liste_departements(),
        index=None,
        placeholder="Choisissez un département",
        label_visibility="collapsed",
        key="departement_declare",
        help="Notre chaîne de traitement restreint alors la recherche aux communes "
             "de ce département. Sans cette indication, une carte peut atterrir à "
             "900 km : « Pernes » existe dans le Pas-de-Calais et en Vaucluse.",
    )

    st.markdown("**Quel modèle lit l'image ?**")
    choix = st.radio(
        "Modèle",
        options=list(modeles_proposes),
        index=list(modeles_proposes).index(modeles.defaut()),
        format_func=lambda c: modeles_proposes[c]["titre"],
        label_visibility="collapsed",
    )
    modele = modeles_proposes[choix]
    en_local = bool(modele.get("local"))
    st.caption(modele["detail"])
    if en_local and local_ok_serveur and not local_ok:
        st.warning("Vous avez utilisé toutes vos images pour cette visite.", icon="\u23f3")
    elif en_local and not local_ok:
        st.warning(
            "**Notre serveur n'est pas allumé en ce moment.** Choisissez l'un des "
            "deux modèles en ligne ci-dessus : la suite de la chaîne (géocodage, "
            "carte, exports) est exactement la même.",
            icon="\N{ELECTRIC PLUG}",
        )
    elif not en_local and not en_ligne_dispo:
        st.warning(
            "Ce modèle en ligne n'est pas disponible pour le moment"
            + (" : choisissez notre modèle, ci-dessus." if local_ok else "."),
            icon="⏳",
        )
    modele_utilisable = (en_local and local_ok) or (not en_local and en_ligne_dispo)

    st.markdown("**Jusqu'où aller ?**")
    portee = st.radio("Portée", [CHAINE_COMPLETE, LECTURE_SEULE],
                      label_visibility="collapsed")

# Cartes à analyser : celles du visiteur, puis celles piochées dans le fonds.
champs = list(dict.fromkeys(vlm.CHAMPS_CACHES + vlm.DEFAULT_FIELDS))
a_analyser = [(f.name, f.getvalue()) for f in (fichiers or [])]
a_analyser += [(nom, _carte_du_fonds(nom, source_du_fonds)) for nom in selection_fonds]

# Le bouton reste cliquable sans département : mieux vaut une réponse au clic
# qu'un bouton gris dont on ne devine pas ce qui le bloque.
lancer = st.button(
    "Lancer l'analyse",
    type="primary",
    disabled=not (a_analyser and modele_utilisable),
    use_container_width=True,
)
compteur = st.empty()  # rempli après l'analyse, pour afficher le reste à jour

MESSAGE_DEPARTEMENT = (
    "**Choisissez le département du service d'archives** (menu « De quel "
    "service d'archives viennent ces cartes ? », à droite). Il est obligatoire : "
    "c'est lui qui restreint la recherche aux communes de ce département, sans "
    "quoi une carte peut atterrir à 900 km."
)

if lancer and not departement_declare and portee == CHAINE_COMPLETE:
    st.error(MESSAGE_DEPARTEMENT, icon="\N{ROUND PUSHPIN}")
    lancer = False

# --- Étape 1 (lecture), puis étape 2 (géocodage) si toute la chaîne est demandée

if lancer and a_analyser:
    if len(a_analyser) > MAX_IMAGES_PAR_ESSAI:
        st.error(f"{MAX_IMAGES_PAR_ESSAI} images au maximum par essai.")
    elif not (en_local and sans_quota) and len(a_analyser) > restantes:
        st.error(
            f"Il ne vous reste que {restantes} image(s). Écrivez-nous pour un essai "
            "sur votre fonds."
        )
    else:
        for nom, donnees in a_analyser:
            with st.spinner(f"{nom} — étape 1, lecture par le modèle…"):
                try:
                    nouvelle, reponse = chaine.lire(
                        donnees, nom, champs, modele,
                        api_key=modeles.cle_locale() if en_local else api_key,
                        proxies=modeles.relais_local() if en_local else None,
                        **({"max_tokens": modeles.MAX_TOKENS_LOCAL, "timeout": 180}
                           if en_local else {}),
                    )
                except ValueError as exc:  # fichier illisible
                    st.error(f"{nom} : {exc}")
                    continue
                except vlm.VLMError as exc:
                    st.error(f"{nom} : {exc}")
                    if getattr(exc, "status", None) == 402:
                        quota.notifier("Budget de la démo épuisé (402 OpenRouter)")
                        depense.usage_du_jour(api_key, force=True)
                    if getattr(exc, "status", None) == 503:
                        modeles.local_disponible(force=True)
                    continue
            if not (en_local and sans_quota):
                etat.images_utilisees += 1
            if not en_local:
                depense.ajouter(reponse.get("cout_usd"))
            if portee == CHAINE_COMPLETE:
                with st.spinner(f"{nom} — étape 2, géocodage par OpenStreetMap…"):
                    chaine.geocoder(nouvelle, departement_declare)
            # Une carte déjà analysée est remplacée : la relancer avec un autre
            # modèle déplace son point au lieu de le doubler.
            etat.cartes = chaine.fusionner(etat.cartes, [nouvelle])

if not sans_quota:
    compteur.caption(
        f"Il vous reste **{max(quota_total - etat.images_utilisees, 0)}** images "
        f"sur {quota_total} pour cette visite."
    )

# --- Étape 2 à la demande : les cartes lues qui attendent leur géocodage -----

st.info(
    "**Cette démo ne voit que l’image et le département que vous indiquez.** "
    "Notre chaîne de traitement complète y ajoute les métadonnées de votre "
    "catalogue, un géocodage en cascade qui croise ces sources et une "
    "vérification. Mesuré sur notre benchmark, l’écart porte surtout sur **la "
    "précision du point posé sur la carte** : la chaîne complète situe **trois "
    "fois plus** de cartes sur le bâtiment exact, **divise par deux** le nombre de "
    "celles qui n’arrivent pas plus loin que la commune, et **par près de trois** "
    "le nombre de cartes mal placées. Les chiffres sont sur la page Benchmark.\n\n"
    "\U0001f6a7 En cours de développement, donc absent de la chaîne mesurée : une "
    "recherche automatisée sur le web et sur les bases patrimoniales (Mérimée, "
    "POP, Wikidata) pour identifier les édifices que le catalogue ne nomme pas.",
    icon="ℹ️",
)

en_attente = [c for c in etat.cartes if chaine.etape(c) == "lecture"]
if en_attente:
    st.markdown(
        f"**{len(en_attente)} carte(s) lue(s) par le modèle attendent leur géocodage** "
        "(étape 2)."
    )
    if st.button(f"Géocoder ces {len(en_attente)} carte(s)", type="primary"):
        if not departement_declare:
            st.error(MESSAGE_DEPARTEMENT, icon="\N{ROUND PUSHPIN}")
        else:
            for attente in en_attente:
                with st.spinner(f"{attente['fichier']} — étape 2, géocodage…"):
                    chaine.geocoder(attente, departement_declare)
            st.rerun()

# --- Résultats ----------------------------------------------------------------


def afficher_carte(c):
    """Une carte postale et les étapes qu'elle a franchies."""
    lecture, geo = c["lecture"], c.get("geocodage")
    colonnes = st.columns([2, 3, 3, 4])

    with colonnes[0]:
        if c.get("vignette"):
            st.image(c["vignette"], use_container_width=True)
        st.caption(c["fichier"])

    with colonnes[1]:
        st.markdown("**① Lecture par le modèle**")
        for cle in lecture["champs"]:
            valeur = lecture["resultat"].get(cle)
            if not valeur:
                continue
            libelle = vlm.FIELDS[cle]["label"]
            if cle == "texte_imprime":
                with st.expander(libelle):
                    st.text(valeur)
            else:
                st.markdown(f"{libelle} — {valeur}")
        notice = c.get("notice")
        if notice:
            connus = [f"{libelle} « {notice[cle]} »" for cle, libelle in
                      (("commune", "commune"), ("edifice", "édifice"),
                       ("quartier", "quartier"), ("dates", "date"))
                      if notice.get(cle)]
            st.caption("Notice du catalogue jointe : " + ", ".join(connus) + ".")
        duree = f"en {lecture['latence_s']:.0f} s " if lecture.get("latence_s") else ""
        st.caption(f"Lue {duree}par : {lecture['modele']}.")

    with colonnes[2]:
        st.markdown("**② Géocodage**")
        if not geo:
            st.caption("En attente : cette carte a été lue, pas encore géocodée.")
        else:
            for correction in geo["corrections"]:
                st.caption("Vérifié : " + correction)
            if geo["niveau"] == "echec":
                st.warning("Aucun lieu n'a pu être placé sur la carte pour cette image.")
            else:
                st.markdown(
                    f"📍 **{geocode.NIVEAUX[geo['niveau']].capitalize()}** — "
                    f"{geocode.SOURCES[geo['source']]}  \n{geo['adresse']}"
                )
                st.caption(f"Coordonnées : {geo['lat']:.5f}, {geo['lon']:.5f}")
            with st.expander("Requêtes envoyées à OpenStreetMap"):
                if geo["source"] == "commune_referentiel":
                    st.caption(
                        "Position de la commune lue dans le référentiel officiel, "
                        "sans requête."
                    )
                elif geo.get("requete"):
                    st.markdown(f"✅ retenue : `{geo['requete']}`")
                for rejet in geo["rejets"]:
                    st.markdown(f"✖️ `{rejet['requete']}` — {rejet['raison']}")
                if not geo["rejets"] and geo["source"] == "commune_referentiel":
                    st.caption("Aucun lieu plus précis que la commune n'était à chercher.")

    with colonnes[3]:
        st.markdown("**③ Sur la carte**")
        vue_seule = carte.carte_seule(c)
        if vue_seule is None:
            st.caption("Pas encore de point : le géocodage n'a pas (encore) abouti.")
        else:
            components.html(vue_seule.get_root().render(), height=300)
            st.caption(geocode.ATTRIBUTION)


if etat.cartes:
    st.subheader("La chaîne, carte par carte")
    recentes = list(reversed(etat.cartes))  # la dernière analysée en tête
    for une_carte in recentes[: etat.affichees]:
        with st.container(border=True):
            afficher_carte(une_carte)
    if len(recentes) > etat.affichees:
        suivantes = min(PAS_AFFICHAGE, len(recentes) - etat.affichees)
        if st.button(f"Afficher les {suivantes} carte(s) suivante(s) "
                     f"({len(recentes) - etat.affichees} restent)"):
            etat.affichees += PAS_AFFICHAGE
            st.rerun()

    st.subheader("Toutes vos cartes, sur une même carte")
    compte = carte.bilan(etat.cartes)
    cases = st.columns(6)
    cases[0].metric("Cartes lues", len(etat.cartes))
    cases[1].metric("🟢 Bâtiment", compte["monument"])
    cases[2].metric("🟡 Lieu-dit", compte["lieu_dit"])
    cases[3].metric("🔴 Commune", compte["commune"] + compte["departement"])
    cases[4].metric("Non placées", compte["echec"])
    cases[5].metric("À géocoder", compte["a_geocoder"])

    vue = carte.construire(etat.cartes)
    if vue is not None:
        components.html(vue.get_root().render(), height=520)
        st.caption(geocode.ATTRIBUTION + " — cliquez sur un point pour voir la carte postale.")

    st.markdown(
        "**Emportez le résultat.** L'état de la visite se réimporte en haut de cette "
        "page pour reprendre plus tard ; les trois autres fichiers sont ceux que nous "
        "livrons, lisibles sans nous et sans logiciel particulier."
    )
    boutons = st.columns(5)
    boutons[0].download_button(
        "État de la visite (JSON)", chaine.exporter(etat.cartes, departement_declare),
        file_name="cartes_postales_etat.json", mime="application/json",
        use_container_width=True,
    )
    boutons[1].download_button(
        "Carte interactive (HTML)", carte.en_html(etat.cartes),
        file_name="cartes_postales_carte.html", mime="text/html",
        disabled=vue is None, use_container_width=True,
    )
    boutons[2].download_button(
        "Points pour un SIG (GeoJSON)", carte.en_geojson(etat.cartes),
        file_name="cartes_postales.geojson", mime="application/geo+json",
        disabled=vue is None, use_container_width=True,
    )
    boutons[3].download_button(
        "Tableau (CSV)", carte.en_csv(etat.cartes),
        file_name="cartes_postales.csv", mime="text/csv",
        use_container_width=True,
    )
    if boutons[4].button("Tout effacer", use_container_width=True):
        etat.cartes = []
        etat.affichees = PAS_AFFICHAGE
        st.rerun()

# --- Mentions ---------------------------------------------------------------

st.markdown("---")

if en_local:
    trajet_image = """
- Elle est lue par **un modèle à poids ouverts qui tourne sur notre propre machine** :
  aucune image, aucun texte ne part vers un service en ligne pour cette étape.
"""
else:
    trajet_image = """
- Elle est transmise à un modèle via **OpenRouter**, qui ne conserve ni les requêtes
  ni les réponses. Chaque appel **impose des fournisseurs qui s'engagent à ne rien
  conserver** et exclut ceux qui collectent les données pour entraîner leurs modèles.
"""

with st.expander("Ce que deviennent vos images"):
    st.markdown(
        """
- Votre image est réduite à 1024 pixels et **ses métadonnées EXIF sont retirées**
  (elles peuvent contenir les coordonnées GPS de l'appareil)."""
        + trajet_image
        + """- **Nous ne gardons rien** : ni image, ni résultat, ni adresse, ni compte, ni le
  département que vous indiquez. Les vignettes et les résultats ne vivent que le
  temps de votre visite, pour composer la carte : rien n'est écrit sur un disque, et
  recharger la page efface tout. Le fichier « État de la visite » que vous
  téléchargez reste chez vous ; il contient une vignette de chaque carte.
- Les noms de communes sont vérifiés contre le **référentiel officiel des communes
  françaises**, embarqué dans l'application et restreint au département que vous
  indiquez : rien n'est envoyé nulle part pour ça.
- Les coordonnées viennent de **Nominatim / OpenStreetMap**, interrogé avec les seuls
  noms de lieux détectés, jamais avec votre image.
- Pour votre fonds, la chaîne peut tourner **entièrement sur nos machines ou sur un
  serveur français**, avec un modèle à poids ouverts : dans ce cas aucune donnée ne
  sort de l'infrastructure choisie.
        """
    )

st.info(
    "📄 **Code source et données** : "
    "[github.com/icimathieu/cartes_portfolio](https://github.com/icimathieu/cartes_portfolio)"
    "\n\n"
    "✉️ **Contact** : "
    "[mathieu.riviere@chartes.psl.eu](mailto:mathieu.riviere@chartes.psl.eu) · "
    "[maxime.letoffe@chartes.psl.eu](mailto:maxime.letoffe@chartes.psl.eu)"
)

render_footer()

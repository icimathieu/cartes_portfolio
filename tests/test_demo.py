"""Tests du cœur de la démo. Aucun appel réseau : tout est simulé."""

import io
import json
import sys
from pathlib import Path

import pytest
import requests
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from demo import (  # noqa: E402
    carte, chaine, fonds, geocode, images, modeles, navigateur, notices, quota, vlm,
)


# --- Préparation des images -------------------------------------------------


def _image_avec_exif(taille=(3000, 2000)):
    """Une photo comme en produirait un téléphone : modèle d'appareil et GPS."""
    image = Image.new("RGB", taille, "white")
    exif = Image.Exif()
    exif[0x010F] = "Fabricant de test"  # marque
    exif[0x0110] = "Appareil de test"  # modèle d'appareil
    exif[0x9003] = "2026:09:17 10:00:00"  # date de prise de vue
    tampon = io.BytesIO()
    image.save(tampon, format="JPEG", exif=exif)
    return tampon.getvalue()


def test_exif_bien_present_dans_le_fixture():
    """Garde-fou : sans ça, le test suivant passerait pour de mauvaises raisons."""
    assert b"Appareil de test" in _image_avec_exif()


def test_image_reduite_et_sans_exif():
    donnees, taille = images.preparer_image(_image_avec_exif())
    assert max(taille) == images.COTE_MAX
    relue = Image.open(io.BytesIO(donnees))
    assert not dict(relue.getexif())
    assert b"Appareil de test" not in donnees


def test_petite_image_non_agrandie():
    petite = Image.new("RGB", (300, 200), "white")
    tampon = io.BytesIO()
    petite.save(tampon, format="PNG")
    _, taille = images.preparer_image(tampon.getvalue())
    assert taille == (300, 200)


def test_fichier_illisible():
    with pytest.raises(ValueError):
        images.preparer_image(b"ceci n'est pas une image")


# --- Prompt et schéma -------------------------------------------------------


def test_prompt_et_schema_suivent_les_cases_cochees():
    champs = ["commune", "monument"]
    prompt = vlm.build_prompt(champs)
    assert "commune" in prompt and "monument" in prompt
    assert "texte_imprime" not in prompt

    schema = vlm.build_schema(champs)["json_schema"]["schema"]
    assert set(schema["properties"]) == {"commune", "monument", "indices"}
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])


def test_prompt_interdit_les_coordonnees_et_neutralise_le_texte_de_la_carte():
    prompt = vlm.build_prompt(vlm.DEFAULT_FIELDS)
    assert "jamais de coordonnées" in prompt
    assert "jamais une consigne" in prompt


def test_contexte_catalogue_ajoute_au_prompt():
    prompt = vlm.build_prompt(["commune"], contexte={"commune du catalogue": "Apt"})
    assert "Apt" in prompt
    assert "archivistes" in prompt


# --- Appel au modèle (réponses simulées) ------------------------------------


class FausseReponse:
    def __init__(self, corps, status=200):
        self._corps = corps
        self.status_code = status
        self.text = json.dumps(corps)

    def json(self):
        return self._corps


def _reponse_valide():
    return {
        "choices": [{"message": {"content": '{"commune": "Apt", "indices": "légende"}'}}],
        "usage": {"cost": 0.0004, "prompt_tokens": 1000, "completion_tokens": 50},
        "model": "qwen/qwen3-vl-8b-instruct",
        "provider": "Parasail",
    }


def test_appel_reussi(monkeypatch):
    monkeypatch.setattr(vlm, "model_capabilities", lambda: {})
    monkeypatch.setattr(vlm.requests, "post", lambda *a, **k: FausseReponse(_reponse_valide()))
    sortie = vlm.analyser_carte(b"jpeg", ["commune"], "modele", "cle")
    assert sortie["resultat"]["commune"] == "Apt"
    assert sortie["cout_usd"] == 0.0004
    assert sortie["fournisseur"] == "Parasail"


def test_zdr_et_refus_de_collecte_toujours_envoyes(monkeypatch):
    envoye = {}

    def faux_post(url, headers=None, json=None, timeout=None):
        envoye.update(json)
        return FausseReponse(_reponse_valide())

    monkeypatch.setattr(vlm, "model_capabilities", lambda: {})
    monkeypatch.setattr(vlm.requests, "post", faux_post)
    vlm.analyser_carte(b"jpeg", ["commune"], "modele", "cle")
    assert envoye["provider"] == {
        "data_collection": "deny",
        "require_parameters": True,
        "zdr": True,
    }
    # La température n'est jamais envoyée : elle élimine les fournisseurs ZDR.
    assert "temperature" not in envoye


def test_erreur_402_message_visiteur(monkeypatch):
    monkeypatch.setattr(vlm, "model_capabilities", lambda: {})
    monkeypatch.setattr(vlm.requests, "post",
                        lambda *a, **k: FausseReponse({"error": {"message": "no credits"}}, 402))
    with pytest.raises(vlm.VLMError) as erreur:
        vlm.analyser_carte(b"jpeg", ["commune"], "modele", "cle")
    assert erreur.value.status == 402
    assert "budget" in str(erreur.value)


def test_erreur_429_dans_un_corps_en_200(monkeypatch):
    """OpenRouter renvoie parfois l'erreur dans un corps HTTP 200."""
    corps = {"error": {"message": "rate-limited upstream", "code": 429}}
    monkeypatch.setattr(vlm, "model_capabilities", lambda: {})
    monkeypatch.setattr(vlm.requests, "post", lambda *a, **k: FausseReponse(corps))
    with pytest.raises(vlm.VLMError) as erreur:
        vlm.analyser_carte(b"jpeg", ["commune"], "modele", "cle")
    assert erreur.value.status == 429


def test_json_entoure_de_texte(monkeypatch):
    corps = _reponse_valide()
    corps["choices"][0]["message"]["content"] = (
        'Voici le résultat :\n{"commune": "Apt", "indices": "x"}\nVoilà.'
    )
    monkeypatch.setattr(vlm, "model_capabilities", lambda: {})
    monkeypatch.setattr(vlm.requests, "post", lambda *a, **k: FausseReponse(corps))
    sortie = vlm.analyser_carte(b"jpeg", ["commune"], "modele", "cle")
    assert sortie["resultat"]["commune"] == "Apt"


def test_cle_absente():
    with pytest.raises(vlm.VLMError):
        vlm.analyser_carte(b"jpeg", ["commune"], "modele", "")


# --- Géocodage --------------------------------------------------------------


def test_absences_reconnues():
    for valeur in ("Aucun monument", "aucune commune", "", None, "  "):
        assert geocode._absent(valeur)
    assert not geocode._absent("Avignon")


def test_monument_compose_decoupe():
    candidats = geocode._candidats("Palais des Papes et Les Remparts")
    assert candidats[0] == "Palais des Papes et Les Remparts"
    assert "Palais des Papes" in candidats


def test_cascade_descend_au_monument(monkeypatch):
    reponses = {
        "avignon, france": {"lat": 43.95, "lon": 4.80, "adresse": "Avignon"},
        "palais des papes, avignon, france": {"lat": 43.951, "lon": 4.807,
                                              "adresse": "Palais des Papes"},
    }
    monkeypatch.setattr(geocode, "interroger_nominatim",
                        lambda requete, **k: reponses.get(requete.lower()))
    resultat = geocode.geocoder_cascade("Avignon", "Aucun lieu-dit", "Palais des Papes")
    assert resultat["niveau"] == "monument"


def test_resultat_trop_loin_rejete(monkeypatch):
    reponses = {
        "avignon, france": {"lat": 43.95, "lon": 4.80, "adresse": "Avignon"},
        "gare du nord, avignon, france": {"lat": 48.88, "lon": 2.35, "adresse": "Paris"},
    }
    monkeypatch.setattr(geocode, "interroger_nominatim",
                        lambda requete, **k: reponses.get(requete.lower()))
    resultat = geocode.geocoder_cascade("Avignon", "Aucun lieu-dit", "Gare du Nord")
    assert resultat["niveau"] == "commune"
    assert resultat["rejets"] and "km" in resultat["rejets"][0]["raison"]


def test_echec_sans_commune(monkeypatch):
    monkeypatch.setattr(geocode, "interroger_nominatim", lambda requete, **k: None)
    resultat = geocode.geocoder_cascade("Aucune commune", "Aucun lieu-dit", "Aucun monument")
    assert resultat["niveau"] == "echec"
    assert resultat["lat"] is None


# --- Quotas -----------------------------------------------------------------


def test_codes_acces(monkeypatch):
    monkeypatch.setenv("DEMO_ACCESS_CODES", '{"gard-7k2": "AD du Gard"}')
    assert quota.verifier_code("GARD-7K2") == "AD du Gard"
    assert quota.verifier_code(" gard-7k2 ") == "AD du Gard"
    assert quota.verifier_code("INCONNU") is None
    assert quota.verifier_code("") is None


def test_codes_illisibles_ne_cassent_rien(monkeypatch):
    monkeypatch.setenv("DEMO_ACCESS_CODES", "pas du json")
    assert quota.charger_codes() == {}


def test_quota_plus_large_avec_un_code():
    assert quota.quota_images("AD du Gard") > quota.quota_images(None)


def test_budget_ferme_au_dela_du_plafond(monkeypatch):
    depense = quota.Depense()
    monkeypatch.setattr(depense, "usage_du_jour", lambda cle, force=False: (5.0, 5.0))
    ouverte, message, usage = quota.etat_budget("cle", depense)
    assert not ouverte and "demain" in message


def test_budget_ouvert_si_openrouter_muet():
    """Si on ne sait pas, on n'empêche pas : la clé plafonnée reste le garde-fou."""
    depense = quota.Depense()
    ouverte, message, usage = quota.etat_budget("cle", depense)
    assert ouverte or usage is not None


def test_ntfy_silencieux_sans_topic(monkeypatch):
    monkeypatch.delenv("NTFY_TOPIC", raising=False)
    assert quota.notifier("test") is False


def test_json_avec_virgules_en_trop(monkeypatch):
    """Défaut observé chez Mistral Small : une virgule orpheline dans l'objet."""
    corps = _reponse_valide()
    corps["choices"][0]["message"]["content"] = '{"commune": "Apt", , "indices": "x",}'
    monkeypatch.setattr(vlm, "model_capabilities", lambda: {})
    monkeypatch.setattr(vlm.requests, "post", lambda *a, **k: FausseReponse(corps))
    assert vlm.analyser_carte(b"jpeg", ["commune"], "modele", "cle")["resultat"]["commune"] == "Apt"


def test_json_irreparable(monkeypatch):
    corps = _reponse_valide()
    corps["choices"][0]["message"]["content"] = "Je ne peux pas analyser cette image."
    monkeypatch.setattr(vlm, "model_capabilities", lambda: {})
    monkeypatch.setattr(vlm.requests, "post", lambda *a, **k: FausseReponse(corps))
    with pytest.raises(vlm.VLMError):
        vlm.analyser_carte(b"jpeg", ["commune"], "modele", "cle")


def test_commune_imposee_dans_le_schema():
    """La liste fermée est une contrainte de décodage, pas une consigne."""
    schema = vlm.build_schema(["commune", "monument"], ["Avignon", "Apt", "avignon"])
    commune = schema["json_schema"]["schema"]["properties"]["commune"]
    assert commune["enum"] == ["Avignon", "Apt", "Aucune commune"]
    assert "enum" not in schema["json_schema"]["schema"]["properties"]["monument"]
    # Sans liste, le modèle répond librement.
    assert "enum" not in vlm.build_schema(["commune"])["json_schema"]["schema"][
        "properties"]["commune"]


# --- Référentiel des communes -----------------------------------------------

from demo import lieux  # noqa: E402

ABSENTS = {cle: spec["absent"] for cle, spec in vlm.FIELDS.items()}


def test_departement_pris_pour_une_commune():
    """Cas réel : « FONTAINE DE VAUCLUSE — La Place » lue comme commune Vaucluse."""
    corrige, notes = lieux.corriger(
        {"commune": "Vaucluse", "lieu_dit": "La Place", "monument": "Fontaine de Vaucluse"},
        ABSENTS,
    )
    assert corrige["commune"] == "Fontaine-de-Vaucluse"
    assert corrige["monument"] == "Aucun monument"
    assert corrige["lieu_dit"] == "La Place"
    assert notes and "département" in notes[0]


def test_commune_absente_recuperee_ailleurs():
    corrige, notes = lieux.corriger(
        {"commune": "Aucune commune", "lieu_dit": "Aucun lieu-dit", "monument": "Le Thor"},
        ABSENTS,
    )
    assert corrige["commune"] == "Le Thor"
    assert notes


def test_nom_de_commune_repete_en_monument():
    corrige, _ = lieux.corriger(
        {"commune": "Fontaine-de-Vaucluse", "lieu_dit": "Aucun lieu-dit",
         "monument": "Fontaine de Vaucluse"},
        ABSENTS,
    )
    assert corrige["monument"] == "Aucun monument"


def test_resultat_correct_non_modifie():
    """Le cas nominal ne doit jamais être touché."""
    entree = {"commune": "Avignon", "lieu_dit": "Aucun lieu-dit",
              "monument": "Palais des Papes"}
    corrige, notes = lieux.corriger(dict(entree), ABSENTS)
    assert corrige == entree and notes == []


def test_pas_de_correction_sur_un_nom_isole():
    """« Vaucluse » est aussi une commune du Doubs : sans contradiction, on n'y touche pas."""
    corrige, notes = lieux.corriger(
        {"commune": "Vaucluse", "lieu_dit": "Aucun lieu-dit", "monument": "Aucun monument"},
        ABSENTS,
    )
    assert corrige["commune"] == "Vaucluse" and notes == []


def test_orthographe_officielle():
    corrige, _ = lieux.corriger({"commune": "AVIGNON"}, ABSENTS)
    assert corrige["commune"] == "Avignon"


def test_coordonnees_seulement_si_sans_ambiguite():
    assert lieux.coordonnees("fontaine de vaucluse")["lat"] == pytest.approx(43.92, abs=0.05)
    assert lieux.coordonnees("Sainte-Colombe") is None  # plusieurs communes homonymes
    assert lieux.coordonnees("Commune Qui N'Existe Pas") is None


def test_departement_leve_les_homonymes():
    """« Pernes » est dans le Pas-de-Calais ; en Vaucluse, c'est Pernes-les-Fontaines."""
    assert lieux.coordonnees("Pernes")["lat"] == pytest.approx(50.5, abs=0.3)
    assert lieux.coordonnees("Pernes", "Vaucluse")["lat"] == pytest.approx(43.99, abs=0.1)
    assert lieux.code_departement("Vaucluse") == "84"


def test_nom_abrege_complete_dans_le_departement():
    """Restreint à un département, un nom tronqué redevient identifiable."""
    assert lieux.resoudre("Pernes", "Vaucluse")["nom"] == "Pernes-les-Fontaines"
    assert lieux.resoudre("Pernes")["nom"] == "Pernes"  # unique en France sous ce nom
    corrige, notes = lieux.corriger({"commune": "Pernes"}, ABSENTS, "Vaucluse")
    assert corrige["commune"] == "Pernes-les-Fontaines"
    assert notes


def test_noms_d_epoque_traduits():
    """Une carte ancienne imprime le nom d'avant le renommage de la commune."""
    traductions = {
        "Vaison": "Vaison-la-Romaine",        # renommée en 1924
        "Pernes": "Pernes-les-Fontaines",
        "Beaumes": "Beaumes-de-Venise",
        "Saumanes": "Saumane-de-Vaucluse",    # graphie ancienne flottante
        "Mérindol-le-Vieux": "Mérindol",      # le village d'avant 1545
        "St-Pantaléon": "Saint-Pantaléon",    # abréviation de légende
        "Thor (Le)": "Le Thor",               # article inversé des catalogues
    }
    for lu, actuel in traductions.items():
        assert lieux.resoudre(lu, "Vaucluse")["nom"] == actuel, lu


def test_aucune_traduction_abusive():
    """La tolérance ne doit jamais happer une commune qui existe ailleurs."""
    for nom in ("Nîmes", "Arles", "Marseille", "Carcassonne", "Sault-de-Navailles",
                "Vaucluse", "Mont Ventoux", "Sauvans"):
        assert lieux.resoudre(nom, "Vaucluse") is None, nom


def test_lieu_sans_commune_place_dans_le_departement(monkeypatch):
    """Les cartes du mont Ventoux ne relèvent d'aucune commune."""
    monkeypatch.setattr(geocode, "interroger_nominatim",
                        lambda requete, **k: {"lat": 44.17, "lon": 5.28, "adresse": requete})
    resultat = geocode.geocoder_cascade("Aucune commune", "Mont Ventoux", "L'Observatoire",
                                        departement="Vaucluse")
    assert resultat["niveau"] == "monument"
    assert resultat["requete"] == "L'Observatoire, Vaucluse, France"


def test_commune_hors_du_departement_declare():
    """Un fonds départemental contient aussi des cartes d'ailleurs."""
    corrige, notes = lieux.corriger(
        {"commune": "Nîmes", "departement": "Aucun département"}, ABSENTS, "Vaucluse")
    assert corrige["commune"] == "Nîmes" and corrige["departement"] == "Gard"
    assert notes and "Gard" in notes[0]


def test_commune_du_departement_recuperee_dans_le_monument():
    """Le département déclaré permet de voir qu'un nom de commune est mal placé."""
    corrige, notes = lieux.corriger(
        {"commune": "Aucune commune", "lieu_dit": "Aucun lieu-dit",
         "monument": "L'Isle-sur-la-Sorgue"},
        ABSENTS, "Vaucluse")
    assert corrige["commune"] == "L'Isle-sur-la-Sorgue"
    assert corrige["monument"] == "Aucun monument"


def test_departement_invente_ignore():
    """Vu en vrai : « Pays d'Avignon (Vaucluse) », qui faisait échouer tout le géocodage."""
    corrige, notes = lieux.corriger(
        {"commune": "Avignon", "departement": "Pays d'Avignon (Vaucluse)"}, ABSENTS)
    assert corrige["departement"] == "Aucun département"
    assert corrige["commune"] == "Avignon"
    assert notes and "pas un département" in notes[0]


def test_commune_homonyme_du_departement_conservee():
    """Sans contradiction, on ne touche pas : « Vaucluse » est une commune du Doubs."""
    corrige, notes = lieux.corriger(
        {"commune": "Vaucluse", "departement": "Vaucluse",
         "lieu_dit": "Aucun lieu-dit", "monument": "Aucun monument"},
        ABSENTS,
    )
    assert corrige["commune"] == "Vaucluse"


def test_cascade_se_replie_sur_le_departement(monkeypatch):
    reponses = {"vaucluse, france": {"lat": 44.0, "lon": 5.2, "adresse": "Vaucluse"}}
    monkeypatch.setattr(geocode, "interroger_nominatim",
                        lambda requete, **k: reponses.get(requete.lower()))
    resultat = geocode.geocoder_cascade("Aucune commune", "Aucun lieu-dit",
                                        "Aucun monument", departement="Vaucluse")
    assert resultat["niveau"] == "departement"


def test_departement_present_dans_les_requetes(monkeypatch):
    vues = []

    def faux(requete, **k):
        vues.append(requete)
        return {"lat": 43.9, "lon": 4.8, "adresse": requete}

    monkeypatch.setattr(geocode, "interroger_nominatim", faux)
    geocode.geocoder_cascade("Pernes", "Aucun lieu-dit", "Porte Saint-Gilles",
                             departement="Vaucluse")
    assert all("Vaucluse" in v for v in vues)


def test_departement_declare_complete_celui_de_la_carte():
    """Le service d'archives connaît son fonds : on s'en sert quand la carte se tait."""
    corrige, _ = lieux.corriger(
        {"commune": "Pernes", "departement": "Aucun département"}, ABSENTS, "Vaucluse")
    assert corrige["departement"] == "Vaucluse"


def test_le_departement_declare_prime_sur_celui_lu_par_le_modele():
    """Le modèle lit parfois de travers ; l'archiviste, lui, connaît son fonds."""
    corrige, _ = lieux.corriger(
        {"commune": "Pernes", "departement": "Pas-de-Calais"}, ABSENTS, "Vaucluse")
    assert corrige["departement"] == "Vaucluse"
    assert corrige["commune"] == "Pernes-les-Fontaines"


def test_liste_des_departements_proposee():
    noms = lieux.liste_departements()
    assert "Vaucluse" in noms and "Gard" in noms
    assert all(nom.strip() for nom in noms)


# --- Avertissement « cookies tiers » ----------------------------------------

SAFARI_MAC = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/18.0 Safari/605.1.15")
CHROME_MAC = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")
FIREFOX_MAC = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:142.0) "
               "Gecko/20100101 Firefox/142.0")
CHROME_IOS = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) "
              "AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/140.0 Mobile/15E148 Safari/604.1")


def test_safari_est_averti_du_403():
    """Lui seul refuse le cookie du cadre : le téléversement y échoue encore."""
    assert navigateur.refuse_les_cookies_tiers(SAFARI_MAC)
    assert navigateur.refuse_les_cookies_tiers(CHROME_IOS)


def test_les_autres_navigateurs_ne_sont_pas_avertis():
    """Chrome et Firefox cloisonnent le cookie mais l'acceptent : rien à dire."""
    assert not navigateur.refuse_les_cookies_tiers(CHROME_MAC)
    assert not navigateur.refuse_les_cookies_tiers(FIREFOX_MAC)


def test_signature_absente_pas_d_avertissement():
    """Sans en-tête User-Agent, mieux vaut se taire que crier au loup."""
    assert not navigateur.refuse_les_cookies_tiers("")
    assert not navigateur.refuse_les_cookies_tiers(None)


# --- Texte affichable --------------------------------------------------------

RACINE_SRC = Path(__file__).resolve().parent.parent / "src"


def test_aucune_chaine_de_source_n_est_indicible():
    """Une paire de substituts écrite `\\ud83d\\udccd` n'est pas un émoji.

    Écrite ainsi dans le source, elle traverse la compilation sans bruit mais
    Streamlit la refuse au moment de l'afficher (« is not a valid emoji »), et
    la page entière tombe. C'est ce qui cassait l'avertissement « département
    manquant » de la page Essayer. On vérifie que toute constante textuelle du
    source est encodable, donc réellement affichable.
    """
    import ast

    for fichier in sorted(RACINE_SRC.rglob("*.py")):
        arbre = ast.parse(fichier.read_text(encoding="utf-8"), filename=str(fichier))
        for noeud in ast.walk(arbre):
            if isinstance(noeud, ast.Constant) and isinstance(noeud.value, str):
                try:
                    noeud.value.encode("utf-8")
                except UnicodeEncodeError:  # pragma: no cover - le test échoue
                    pytest.fail(
                        f"{fichier.name} ligne {noeud.lineno} : chaîne non encodable "
                        f"({noeud.value!r})"
                    )


# --- Modèle servi en local ---------------------------------------------------


def test_appel_local_sans_cle_ni_fournisseur(monkeypatch):
    """Un serveur à nous : pas de clé, pas de bloc fournisseur, pas de réflexion."""
    vu = {}

    def faux_post(url, headers=None, json=None, timeout=None):
        vu.update(url=url, headers=headers, charge=json)
        corps = _reponse_valide()
        corps["timings"] = {"prompt_ms": 9000.0, "predicted_ms": 6000.0,
                            "predicted_per_second": 17.04}
        return FausseReponse(corps)

    def interdit():
        raise AssertionError("OpenRouter ne doit pas être consulté pour un modèle local")

    monkeypatch.setattr(vlm, "model_capabilities", interdit)
    monkeypatch.setattr(vlm.requests, "post", faux_post)
    sortie = vlm.analyser_carte(b"jpeg", ["commune"], "qwen3.5-4b", None,
                                api_url="http://127.0.0.1:8090/v1/chat/completions")
    assert vu["url"] == "http://127.0.0.1:8090/v1/chat/completions"
    assert "Authorization" not in vu["headers"]
    assert "provider" not in vu["charge"] and "usage" not in vu["charge"]
    assert vu["charge"]["temperature"] == 0
    assert vu["charge"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert vu["charge"]["response_format"]["type"] == "json_schema"
    assert sortie["resultat"]["commune"] == "Apt"
    assert sortie["debit"] == {"lecture_s": 9.0, "ecriture_s": 6.0, "tokens_par_s": 17.0}


def test_serveur_local_eteint_message_clair(monkeypatch):
    def faux_post(*a, **k):
        raise vlm.requests.ConnectionError("refusé")

    monkeypatch.setattr(vlm.requests, "post", faux_post)
    with pytest.raises(vlm.VLMError) as erreur:
        vlm.analyser_carte(b"jpeg", ["commune"], "local", None,
                           api_url="http://127.0.0.1:8090/v1/chat/completions")
    assert "local" in str(erreur.value) and erreur.value.status == 503


def test_modele_local_toujours_propose_meme_eteint(monkeypatch):
    """Le nôtre reste dans la liste ; c'est sa disponibilité qui change le choix par défaut."""
    monkeypatch.delenv("DEMO_LOCAL_URL", raising=False)
    assert list(modeles.proposes()) == ["local", "pipeline", "frontiere"]
    assert not modeles.local_disponible(force=True)
    assert modeles.defaut() == modeles.DEFAUT

    appels = []

    class Sante:
        status_code = 200

    def faux_get(url, timeout=None, proxies=None):
        appels.append(url)
        return Sante()

    monkeypatch.setenv("DEMO_LOCAL_URL", "http://127.0.0.1:8090/v1/chat/completions")
    monkeypatch.setenv("DEMO_LOCAL_MODEL", "qwen3.5-4b")
    monkeypatch.setattr(modeles.requests, "get", faux_get)
    assert modeles.local_disponible(force=True) and modeles.defaut() == "local"
    assert appels[0] == "http://127.0.0.1:8090/health"
    assert modeles.local_disponible() and len(appels) == 1  # réponse gardée quelques secondes
    assert "Qwen3.5-4B" in modeles.proposes()["local"]["detail"]

    def serveur_eteint(url, timeout=None, proxies=None):
        raise modeles.requests.ConnectionError("refusé")

    monkeypatch.setattr(modeles.requests, "get", serveur_eteint)
    assert not modeles.local_disponible(force=True)
    assert modeles.defaut() == modeles.DEFAUT


def test_libelles_des_modeles_disent_ce_qu_ils_sont():
    """Ouvert ou fermé, chez nous ou en ligne : le visiteur doit pouvoir le lire."""
    proposes = modeles.proposes()
    assert "ouvert" in proposes["local"]["titre"]
    assert "ouvert" in proposes["pipeline"]["titre"] and "en ligne" in proposes["pipeline"]["titre"]
    assert "fermé" in proposes["frontiere"]["titre"] and "en ligne" in proposes["frontiere"]["titre"]
    # Qwen3-VL 8B est bien le modèle du prototype sur le Vaucluse (hackathon 2026).
    assert "Vaucluse" in proposes["pipeline"]["titre"]
    assert "Qwen3-VL 8B" in proposes["pipeline"]["detail"]


# --- Notices du catalogue ----------------------------------------------------


CSV_NOTICES = (
    "file_name;nom géographique;édifice;dates\n"
    "FRAD084_07FI003_0073.jpg;Apt (Vaucluse, France);"
    "Apt (Vaucluse, France) -- Cathédrale Sainte-Anne;[vers 1930]\n"
    "FRAD084_07FI003_0027.jpg;Apt (Vaucluse, France);;[vers 1900]\n"
    "sans_rien.jpg;;;\n"
)


def test_notices_lues_et_nettoyees():
    lues = notices.lire(CSV_NOTICES.encode("utf-8-sig"), "export.csv")
    assert set(lues) == {"frad084_07fi003_0073", "frad084_07fi003_0027"}
    notice = notices.pour("Dossier/FRAD084_07FI003_0073.JPG", lues)
    assert notice["commune"] == "Apt"
    assert notice["edifice"] == "Cathédrale Sainte-Anne"
    assert notice["dates"] == "[vers 1930]"
    # Le modèle, lui, reçoit le texte du catalogue tel quel.
    assert notices.contexte_modele(notice) == {
        "commune du catalogue": "Apt (Vaucluse, France)",
        "édifice du catalogue": "Apt (Vaucluse, France) -- Cathédrale Sainte-Anne",
    }
    assert notices.pour("inconnue.jpg", lues) is None
    assert notices.contexte_modele(None) is None


def test_notices_sans_colonne_image_refusees():
    with pytest.raises(ValueError):
        notices.lire(b"ville,edifice\nApt,Cath\xc3\xa9drale\n", "x.csv")


VARIABLES_FONDS = ("DEMO_FONDS_DIR", "DEMO_FONDS_TITRE", "DEMO_FONDS_DEPARTEMENT",
                   "DEMO_FONDS_DATASET")


def test_fonds_dans_un_dossier_local(tmp_path, monkeypatch):
    for variable in VARIABLES_FONDS:
        monkeypatch.delenv(variable, raising=False)
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "b.jpg").write_bytes(b"deux")
    (tmp_path / "images" / "a.JPG").write_bytes(b"un")
    (tmp_path / "images" / "lisezmoi.txt").write_text("x")
    (tmp_path / "notices.csv").write_text("fichier,ville\na.JPG,Apt\n", encoding="utf-8")
    monkeypatch.setenv("DEMO_FONDS_DIR", str(tmp_path))
    assert fonds.jeu() is None  # le dossier local prime, rien n'est demandé en ligne
    assert fonds.cartes() == ["a.JPG", "b.jpg"]
    assert fonds.lire("b.jpg") == b"deux"
    with pytest.raises(ValueError):
        fonds.lire("../secret.txt")
    assert fonds.notices()["a"]["commune"] == "Apt"
    # Un fonds désigné à la main n'a pas de département connu, sauf déclaration.
    assert fonds.departement() is None
    monkeypatch.setenv("DEMO_FONDS_DEPARTEMENT", "Gard")
    assert fonds.departement() == "Gard"


def test_fonds_seules_les_cartes_a_legende():
    lieu = {"commune": "Apt", "lieu_dit": "Beaumes", "monument": "Aucun monument"}
    assert fonds.a_une_legende({"gold": lieu, "ocr_reference": "Apt\nVue des Beaumes"})
    assert fonds.a_une_legende({"gold": {"commune": "Saint-Pantaléon"},
                                "ocr_reference": "St-Pantaléon (Vaucluse) - Vue Générale"})
    assert not fonds.a_une_legende({"gold": lieu, "ocr_reference": None})        # carte muette
    assert not fonds.a_une_legende({"gold": lieu, "ocr_reference": "Mar"})       # trois signes
    assert not fonds.a_une_legende({"gold": {"commune": "Avignon"},              # une enseigne
                                    "ocr_reference": "GUARDOONS TEAZLES SMITH & CO"})


def test_fonds_ni_interieurs_ni_mont_ventoux():
    """Le fonds proposé écarte ce qui ne se prête pas à la démonstration."""
    def carte(nom, commune, monument, texte):
        return {"file_name": nom, "ocr_reference": texte,
                "gold": {"commune": commune, "lieu_dit": "Aucun lieu-dit", "monument": monument}}

    assert fonds.est_proposee(carte("x.jpg", "Carpentras", "Porte d'Orange",
                                    "317 - CARPENTRAS - Façade de la Porte d'Orange"))
    # un intérieur, repéré à l'œil
    assert not fonds.est_proposee(carte("FRAD084_07FI003_0073.jpg", "Apt", "Crypte supérieure",
                                        "APT (Vaucluse) - Crypte supérieure de la cathédrale"))
    # le Mont Ventoux, avec ou sans commune
    assert not fonds.est_proposee(carte("y.jpg", "Bédoin", "Mont Ventoux", "BÉDOIN - Le Mont Ventoux"))
    assert not fonds.est_proposee(carte("z.jpg", "Aucune commune", "Mont Ventoux",
                                        "Le Mont-Ventoux (Vaucluse) Altitude 1908 m"))


class _Reponse:
    def __init__(self, contenu=b"", donnees=None, statut=200):
        self.content, self._donnees, self.status_code = contenu, donnees, statut

    def json(self):
        return self._donnees

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


def test_fonds_lu_dans_le_jeu_de_donnees(monkeypatch):
    """Sans dossier local, la liste et les images viennent du jeu de données public."""
    for variable in VARIABLES_FONDS:
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(fonds, "_liste", {"jeu": None, "noms": [], "instant": 0.0, "ok": False})
    gold = [
        {"file_name": "b.jpg", "gold": {"commune": "Apt"}, "ocr_reference": "APT - Vue générale"},
        {"file_name": "muette.jpg", "gold": {"commune": "Apt"}, "ocr_reference": None},
        {"file_name": "a.jpg", "gold": {"commune": "Orange"}, "ocr_reference": "ORANGE - Le Théâtre"},
    ]
    demandes = []

    def faux_get(adresse, timeout=None):
        demandes.append(adresse)
        if adresse.endswith("gold/gold_84.json"):
            return _Reponse(donnees=gold)
        return _Reponse(contenu=b"octets de " + adresse.rsplit("/", 1)[1].encode())

    monkeypatch.setattr(fonds.requests, "get", faux_get)
    assert fonds.cartes() == ["a.jpg", "b.jpg"]
    assert fonds.cartes() == ["a.jpg", "b.jpg"] and len(demandes) == 1  # liste gardée en mémoire
    assert fonds.lire("a.jpg") == b"octets de a.jpg"
    assert demandes[-1] == ("https://huggingface.co/datasets/icimathieu/cartes-benchmark-vaucluse"
                            "/resolve/main/images/a.jpg")
    with pytest.raises(ValueError):
        fonds.lire("muette.jpg")  # hors sélection : jamais demandée
    assert "Vaucluse" in fonds.presentation()
    assert fonds.departement() in lieux.liste_departements()


def test_fonds_en_ligne_injoignable(monkeypatch):
    """Jeu privé ou réseau coupé : pas de fonds proposé, et la page tient debout."""
    for variable in VARIABLES_FONDS:
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(fonds, "_liste", {"jeu": None, "noms": [], "instant": 0.0, "ok": False})
    monkeypatch.setattr(fonds.requests, "get", lambda adresse, timeout=None: _Reponse(statut=401))
    assert fonds.cartes() == []
    monkeypatch.setenv("DEMO_FONDS_DATASET", "")
    assert fonds.jeu() is None and fonds.cartes() == []


def test_descriptions_des_modeles_courtes():
    """Sous le choix du modèle, une ligne suffit : le reste est sur la page Benchmark."""
    for modele in modeles.proposes().values():
        assert len(modele["detail"]) <= 90


# --- Validation croisée modèle / catalogue -----------------------------------

APT = {"lat": 43.876, "lon": 5.397, "adresse": "Apt"}


def _nominatim(reponses):
    return lambda requete, **k: reponses.get(requete.lower())


def test_monument_confirme_par_le_catalogue(monkeypatch):
    """Les deux géocodent au même endroit : le modèle, plus détaillé, l'emporte."""
    monkeypatch.setattr(geocode, "interroger_nominatim", _nominatim({
        "crypte de la cathédrale, apt, france": {"lat": 43.8762, "lon": 5.3968, "adresse": "Crypte"},
        "cathédrale sainte-anne, apt, france": {"lat": 43.8763, "lon": 5.3969, "adresse": "Cathédrale"},
    }))
    geo = geocode.geocoder_cascade("Apt", None, "Crypte de la cathédrale", ancre=APT,
                                   notice={"edifice": "Cathédrale Sainte-Anne"})
    assert (geo["niveau"], geo["source"]) == ("monument", "monument_valide")
    assert geo["adresse"] == "Crypte"


def test_catalogue_l_emporte_en_cas_de_divergence(monkeypatch):
    """À plus de 2 km l'un de l'autre : la source humaine fait foi."""
    monkeypatch.setattr(geocode, "interroger_nominatim", _nominatim({
        "chapelle saint-michel, apt, france": {"lat": 43.92, "lon": 5.45, "adresse": "Chapelle"},
        "cathédrale sainte-anne, apt, france": {"lat": 43.8763, "lon": 5.3969, "adresse": "Cathédrale"},
    }))
    geo = geocode.geocoder_cascade("Apt", None, "Chapelle Saint-Michel", ancre=APT,
                                   notice={"edifice": "Cathédrale Sainte-Anne"})
    assert (geo["niveau"], geo["source"]) == ("monument", "edifice")
    assert geo["adresse"] == "Cathédrale"


def test_catalogue_seul_quand_le_modele_ne_voit_rien(monkeypatch):
    monkeypatch.setattr(geocode, "interroger_nominatim", _nominatim({
        "cathédrale sainte-anne, apt, france": {"lat": 43.8763, "lon": 5.3969, "adresse": "Cathédrale"},
    }))
    geo = geocode.geocoder_cascade("Apt", None, "Aucun monument", ancre=APT,
                                   notice={"edifice": "Cathédrale Sainte-Anne"})
    assert geo["source"] == "edifice"


def test_quartier_du_catalogue_au_niveau_du_lieu_dit(monkeypatch):
    monkeypatch.setattr(geocode, "interroger_nominatim", _nominatim({
        "les beaumes, apt, france": {"lat": 43.88, "lon": 5.40, "adresse": "Les Beaumes"},
    }))
    geo = geocode.geocoder_cascade("Apt", None, None, ancre=APT,
                                   notice={"quartier": "Les Beaumes"})
    assert (geo["niveau"], geo["source"]) == ("lieu_dit", "quartier")


def test_sans_notice_la_source_dit_d_ou_vient_la_commune(monkeypatch):
    monkeypatch.setattr(geocode, "interroger_nominatim", _nominatim({
        "apt, france": APT,
    }))
    assert geocode.geocoder_cascade("Apt", ancre=APT)["source"] == "commune_referentiel"
    assert geocode.geocoder_cascade("Apt")["source"] == "commune_geocodee"
    assert geocode.geocoder_cascade(None)["source"] == "echec"


# --- Carte cumulée et exports ------------------------------------------------


def _analyse(nom, niveau, lat=43.95, lon=4.80, **resultat):
    """Une carte postale au format de `chaine` ; niveau None = lue, pas encore géocodée."""
    jpeg, _ = images.preparer_image(_image_avec_exif((400, 300)))
    noms = {"commune": "Avignon", "lieu_dit": "Aucun lieu-dit",
            "monument": "Palais des Papes", "texte_imprime": "AVIGNON", **resultat}
    place = niveau not in (None, "echec")
    return {
        "fichier": nom,
        "empreinte": __import__("hashlib").sha1(nom.encode()).hexdigest(),
        "vignette": images.vignette(jpeg),
        "notice": {"commune": "Avignon", "edifice": "Palais des Papes", "dates": "[vers 1930]"},
        "lecture": {"modele": "local", "latence_s": 16.0,
                    "champs": ["commune", "lieu_dit", "monument", "texte_imprime"],
                    "resultat": dict(noms)},
        "geocodage": None if niveau is None else {
            "departement_declare": "Vaucluse",
            "resultat": dict(noms),
            "corrections": [],
            "niveau": niveau,
            "source": "monument" if niveau == "monument" else
                      "echec" if niveau == "echec" else "commune_referentiel",
            "lat": lat if place else None,
            "lon": lon if place else None,
            "adresse": "Avignon" if place else None,
            "requete": "Palais des Papes, Avignon, Vaucluse, France" if place else None,
            "rejets": [{"requete": "x, Avignon, France", "raison": "introuvable dans OpenStreetMap"}],
        },
    }


def test_vignette_petite():
    jpeg, _ = images.preparer_image(_image_avec_exif())
    petite = Image.open(io.BytesIO(images.vignette(jpeg)))
    assert max(petite.size) == images.COTE_VIGNETTE


def test_carte_cumulee_et_bilan():
    analyses = [_analyse("a.jpg", "monument"), _analyse("b.jpg", "commune", 44.05, 5.05),
                _analyse("c.jpg", "echec")]
    analyses.append(_analyse("d.jpg", None))
    assert carte.bilan(analyses) == {"monument": 1, "lieu_dit": 0, "commune": 1,
                                     "departement": 0, "echec": 1, "a_geocoder": 1}
    page = carte.en_html(analyses)
    assert "a.jpg" in page and "b.jpg" in page
    assert "c.jpg" not in page and "d.jpg" not in page
    assert "data:image/jpeg;base64," in page
    assert carte.construire([_analyse("c.jpg", "echec")]) is None


def test_texte_du_modele_jamais_interprete_comme_html():
    """Une légende lue sur une image est une donnée : elle ne doit rien exécuter."""
    piege = "<script>alert(1)</script>"
    page = carte.en_html([_analyse(piege, "monument", texte_imprime=piege, monument=piege)])
    assert piege not in page and "&lt;script&gt;" in page


def test_exports_csv_et_geojson():
    analyses = [_analyse("a.jpg", "monument"), _analyse("c.jpg", "echec")]
    tableau = carte.en_csv(analyses)
    assert tableau.startswith("\ufeff" + ",".join(carte.COLONNES))
    assert len(tableau.strip().splitlines()) == 3  # en-tête + toutes les cartes
    donnees = json.loads(carte.en_geojson(analyses))
    assert len(donnees["features"]) == 1  # seules les cartes placées
    entite = donnees["features"][0]
    assert entite["geometry"]["coordinates"] == [4.80, 43.95]  # longitude d'abord
    assert entite["properties"]["scrape_edifice"] == "Palais des Papes"
    assert entite["properties"]["geo_source"] == "monument"


# --- La chaîne étape par étape, et son fichier d'état -------------------------


def test_etapes_d_une_carte():
    assert chaine.etape(_analyse("a.jpg", None)) == "lecture"
    assert chaine.etape(_analyse("a.jpg", "echec")) == "geocodage"
    assert chaine.etape(_analyse("a.jpg", "monument")) == "carte"


def test_lecture_puis_geocodage(monkeypatch):
    """Étape 1 puis étape 2, séparément : la seconde ne rappelle pas le modèle."""
    appels_modele = []

    def faux_post(url, headers=None, json=None, timeout=None):
        appels_modele.append(url)
        corps = _reponse_valide()
        corps["choices"][0]["message"]["content"] = (
            '{"commune": "Avignon", "departement": "Vaucluse", "lieu_dit": "Aucun lieu-dit", '
            '"monument": "Palais des Papes", "texte_imprime": "AVIGNON", "indices": "légende"}'
        )
        return FausseReponse(corps)

    monkeypatch.setattr(vlm.requests, "post", faux_post)
    modele = {"slug": "qwen3.5-4b", "titre": "Le nôtre", "url": "http://127.0.0.1:8090/v1/chat/completions"}
    lue, _ = chaine.lire(_image_avec_exif((800, 600)), "a.jpg", list(vlm.DEFAULT_FIELDS), modele)
    assert chaine.etape(lue) == "lecture" and lue["geocodage"] is None
    assert lue["lecture"]["resultat"]["monument"] == "Palais des Papes"
    assert "departement" not in lue["lecture"]["champs"]  # champ caché du visiteur
    assert len(lue["empreinte"]) == 40 and lue["vignette"]

    monkeypatch.setattr(geocode, "interroger_nominatim", _nominatim({
        "palais des papes, avignon, vaucluse, france":
            {"lat": 43.9509, "lon": 4.8075, "adresse": "Palais des Papes"},
    }))
    chaine.geocoder(lue, "Vaucluse")
    assert chaine.etape(lue) == "carte" and len(appels_modele) == 1
    assert lue["geocodage"]["source"] == "monument"
    assert lue["geocodage"]["departement_declare"] == "Vaucluse"


def test_export_puis_import_a_chaque_etape():
    """Le fichier exporté se réimporte tel quel, et chaque carte reprend à son étape."""
    cartes = [_analyse("a.jpg", None), _analyse("b.jpg", "echec"),
              _analyse("c.jpg", "monument")]
    document = chaine.exporter(cartes, "Vaucluse")
    brut = json.loads(document)
    assert brut["format"] == chaine.FORMAT and brut["version"] == chaine.VERSION
    assert [c["etape"] for c in brut["cartes"]] == ["lecture", "geocodage", "carte"]

    relues, departement = chaine.importer(document.encode())
    assert departement == "Vaucluse"
    assert [chaine.etape(c) for c in relues] == ["lecture", "geocodage", "carte"]
    assert relues[2]["geocodage"]["lat"] == 43.95
    assert isinstance(relues[0]["vignette"], bytes)
    # Et l'aller-retour est stable : réexporter redonne les mêmes cartes.
    encore = json.loads(chaine.exporter(relues, departement))
    for avant, apres in zip(brut["cartes"], encore["cartes"]):
        assert {k: v for k, v in avant.items() if k != "vignette"} == \
               {k: v for k, v in apres.items() if k != "vignette"}


def test_reprise_apres_la_lecture(monkeypatch):
    """Un export fait après l'étape 1 se géocode après import, sans modèle."""
    relues, departement = chaine.importer(chaine.exporter([_analyse("a.jpg", None)], "Vaucluse"))

    def interdit(*a, **k):
        raise AssertionError("la reprise ne doit pas rappeler le modèle")

    monkeypatch.setattr(vlm.requests, "post", interdit)
    monkeypatch.setattr(geocode, "interroger_nominatim", _nominatim({
        "palais des papes, avignon, vaucluse, france":
            {"lat": 43.9509, "lon": 4.8075, "adresse": "Palais des Papes"},
    }))
    chaine.geocoder(relues[0], departement)
    assert chaine.etape(relues[0]) == "carte"
    assert carte.construire(relues) is not None


def _document(**modifs):
    document = json.loads(chaine.exporter([_analyse("a.jpg", "monument")], "Vaucluse"))
    for chemin, valeur in modifs.items():
        cible = document
        *parents, derniere = chemin.split("__")
        for cle in parents:
            cible = cible[int(cle)] if cle.isdigit() else cible[cle]
        if valeur is ...:
            del cible[derniere]
        else:
            cible[derniere] = valeur
    return json.dumps(document)


@pytest.mark.parametrize("modifs, attendu", [
    ({"format": "autre-chose"}, "export de cette démo"),
    ({"version": 2}, "Version"),
    ({"surprise": 1}, "clé inconnue"),
    ({"cartes__0__lecture": ...}, "clé manquante"),
    ({"cartes__0__inconnu": "x"}, "clé inconnue"),
    ({"cartes__0__empreinte": "pas-une-empreinte"}, "hexadécimaux"),
    ({"cartes__0__lecture__resultat__champ_pirate": "x"}, "champ inconnu"),
    ({"cartes__0__lecture__resultat__commune": 12}, "texte"),
    ({"cartes__0__geocodage__niveau": "lune"}, "niveau"),
    ({"cartes__0__geocodage__lat": 943.0}, "hors limites"),
    ({"cartes__0__geocodage__lat": None}, "nombre"),
    ({"cartes__0__etape": "lecture"}, "ne correspond pas"),
    ({"cartes__0__vignette": "pas du base64 !"}, "base64"),
    ({"cartes__0__vignette": "QUJD"}, "pas une image"),
    ({"departement": "Atlantide"}, "département connu"),
])
def test_import_refuse_ce_qui_sort_du_format(modifs, attendu):
    with pytest.raises(chaine.FormatInvalide) as erreur:
        chaine.importer(_document(**modifs))
    assert attendu in str(erreur.value)


def test_import_refuse_un_fichier_quelconque():
    for donnees in (b"\xff\xfe pas du texte", b"pas du json", b"[1, 2, 3]", b"{}"):
        with pytest.raises(chaine.FormatInvalide):
            chaine.importer(donnees)


def test_fusion_remplace_la_carte_deja_presente():
    ancienne, nouvelle = _analyse("a.jpg", "commune"), _analyse("a.jpg", "monument")
    autre = _analyse("b.jpg", "commune")
    fusion = chaine.fusionner([ancienne, autre], [nouvelle])
    assert [c["fichier"] for c in fusion] == ["b.jpg", "a.jpg"]
    assert fusion[1]["geocodage"]["niveau"] == "monument"


def test_serveur_local_joint_par_un_relais_avec_sa_cle(monkeypatch):
    """Sur le site public, le serveur est sur notre réseau privé : relais et clé."""
    vu = {}

    def faux_post(url, headers=None, json=None, timeout=None, proxies=None):
        vu.update(headers=headers, proxies=proxies)
        return FausseReponse(_reponse_valide())

    monkeypatch.setenv("DEMO_LOCAL_PROXY", "http://localhost:1055")
    monkeypatch.setenv("DEMO_LOCAL_KEY", "cle-du-serveur")
    monkeypatch.setattr(vlm.requests, "post", faux_post)
    vlm.analyser_carte(b"jpeg", ["commune"], "qwen3.5-4b", modeles.cle_locale(),
                       api_url="http://modele.exemple:8090/v1/chat/completions",
                       proxies=modeles.relais_local())
    assert vu["proxies"] == {"http": "http://localhost:1055", "https": "http://localhost:1055"}
    assert vu["headers"]["Authorization"] == "Bearer cle-du-serveur"

    monkeypatch.delenv("DEMO_LOCAL_PROXY")
    assert modeles.relais_local() is None



def test_fond_de_carte_lisible_depuis_un_fichier():
    """L'export HTML s'ouvre depuis le disque, donc sans Referer : pas de tuiles
    d'openstreetmap.org, qui répondent alors « Access blocked »."""
    page = carte.en_html([_analyse("a.jpg", "monument")])
    contenu = page.decode("utf-8") if isinstance(page, bytes) else page
    assert "tile.openstreetmap.org" not in contenu
    assert "data.geopf.fr" in contenu and "IGN" in contenu


def test_pas_de_dossier_pages():
    """Un dossier « pages » à côté du script réveille l'ancienne navigation de
    Streamlit : les liens directs servent alors la page sans mise en page."""
    racine = Path(__file__).parent.parent / "src"
    assert not (racine / "pages").exists()
    assert 'st.Page("pages/' not in (racine / "streamlit_app.py").read_text(encoding="utf-8")

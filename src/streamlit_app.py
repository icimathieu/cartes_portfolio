import streamlit as st

st.set_page_config(
    page_title="Cartes Postales du Vaucluse",
    page_icon="🗺️",
    layout="wide",
)

# Les pages vivent dans vues/, pas dans pages/ : un dossier nommé « pages »
# déclenche la navigation automatique de Streamlit, et un visiteur arrivant par
# un lien direct (/essayer, /carte) recevait alors la page sans ce fichier, donc
# sans mise en page large ni menu.
accueil = st.Page("vues/accueil.py", title="Accueil", icon="🏠", default=True)
carte = st.Page("vues/carte.py", title="Carte interactive", icon="🗺️")
exemples = st.Page("vues/exemples.py", title="Exemples", icon="🖼️")
benchmark = st.Page("vues/benchmark.py", title="Benchmark", icon="📊")
offre = st.Page("vues/offre.py", title="Notre offre", icon="🤝")
essayer = st.Page("vues/essayer.py", title="Essayer sur vos cartes", icon="🔧")

nav = st.navigation([accueil, carte, essayer, exemples, benchmark, offre])
nav.run()

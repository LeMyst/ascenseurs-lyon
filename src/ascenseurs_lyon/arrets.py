"""Lignes des stations absentes du référentiel, d'après les points d'arrêt du réseau.

Le flux « Alerte accessibilité » donne le nom de la station, mais pas ses lignes. Le jeu de
données « Points d'arrêt du réseau Transports en Commun Lyonnais » (SYTRAL Mobilités,
data.grandlyon.com, Licence Ouverte, sans identifiants) liste, pour chaque point d'arrêt et
chaque sens, les lignes qui le desservent (champ ``desserte`` : ``"D:A,D:R"``).

Les deux jeux n'ont pas d'identifiant commun : le rapprochement se fait par le nom
(identique, ou l'un commençant par l'autre : « Flachet » / « Flachet - Alain Gilles »).

Seules les lignes déclarées dans ``[lignes]`` de ``stations.toml`` sont retenues (ni bus, ni
navette aéroport). Quand un arrêt de métro ou de funiculaire porte le même nom qu'un arrêt de
tramway, on garde le métro et le funiculaire : les équipements du flux sont dans la station.

Les lignes trouvées sont enregistrées dans ``data/stations_auto.json``, fichier généré.
``stations.toml`` reste prioritaire : il suffit d'y décrire la station pour remplacer ce
résultat (et pour lui donner un nom vérifié).
"""

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .source import DELAI, TENTATIVES, lire_pages
from .stations import StationRef, cle_ligne, normaliser

URL_ARRETS = (
    "https://download.data.grandlyon.com/ws/rdata/tcl_sytral.tclarret/all.json?maxfeatures=20000"
)
URL_FICHE_ARRETS = (
    "https://data.grandlyon.com/portail/fr/jeux-de-donnees/"
    "points-arret-reseau-transports-commun-lyonnais/info"
)
URL_LICENCE_OUVERTE = (
    "https://www.etalab.gouv.fr/wp-content/uploads/2017/04/ETALAB-Licence-Ouverte-v2.0.pdf"
)

FICHIER_AUTO = "stations_auto.json"


@dataclass(frozen=True, slots=True)
class StationAuto:
    nom: str  # nom donné par le flux d'alertes (non vérifié)
    lignes: list[str]
    maj: str  # date du rapprochement, ISO 8601


def telecharger(
    url: str = URL_ARRETS, delai: float = DELAI, tentatives: int = TENTATIVES
) -> list[dict]:
    """Points d'arrêt du réseau (jeu ouvert : pas d'authentification)."""
    return lire_pages(url, delai=delai, tentatives=tentatives)


def index_lignes(arrets: list[dict], lignes_connues: set[str]) -> dict[str, set[str]]:
    """Nom normalisé du point d'arrêt -> lignes connues qui le desservent."""
    index: dict[str, set[str]] = {}
    for arret in arrets:
        nom, desserte = arret.get("nom"), arret.get("desserte")
        if not isinstance(nom, str) or not isinstance(desserte, str):
            continue
        lignes = {element.split(":")[0].strip() for element in desserte.split(",")}
        lignes &= lignes_connues
        if lignes:
            index.setdefault(normaliser(nom), set()).update(lignes)
    return index


def _est_lourde(ligne: str) -> bool:
    return ligne[:1] in "ABCDF"


def rapprocher(nom_station: str, index: dict[str, set[str]]) -> list[str]:
    """Lignes de la station, d'après son nom ; liste vide si aucun point d'arrêt ne correspond."""
    nom = normaliser(nom_station)
    if not nom:
        return []
    trouvees = set(index.get(nom, set()))
    if not trouvees:
        for cle, lignes in index.items():
            if cle.startswith(nom + " ") or nom.startswith(cle + " "):
                trouvees |= lignes
    if any(_est_lourde(ligne) for ligne in trouvees):
        trouvees = {ligne for ligne in trouvees if _est_lourde(ligne)}
    return sorted(trouvees, key=cle_ligne)


def completer(
    stations: dict[int, str], index: dict[str, set[str]], maintenant: datetime
) -> dict[int, StationAuto]:
    """Rapproche les stations ``{code: nom}`` ; renvoie seulement celles qui ont été trouvées."""
    horodatage = maintenant.isoformat(timespec="minutes")
    trouvees = {}
    for code, nom in sorted(stations.items()):
        if lignes := rapprocher(nom, index):
            trouvees[code] = StationAuto(nom, lignes, horodatage)
    return trouvees


# --- fichier généré ---------------------------------------------------------------------------
def charger(dossier: Path) -> dict[int, StationAuto]:
    chemin = Path(dossier) / FICHIER_AUTO
    if not chemin.exists():
        return {}
    contenu = json.loads(chemin.read_text(encoding="utf-8"))
    return {
        int(code): StationAuto(
            nom=valeurs.get("nom") or f"Station {code}",
            lignes=list(valeurs.get("lignes") or []),
            maj=valeurs.get("maj") or "",
        )
        for code, valeurs in (contenu.get("stations") or {}).items()
    }


def enregistrer(stations: dict[int, StationAuto], dossier: Path) -> None:
    contenu = {
        "description": (
            "Fichier généré par la collecte : lignes des stations absentes de stations.toml, "
            "déduites du jeu « Points d'arrêt du réseau Transports en Commun Lyonnais » "
            "(SYTRAL Mobilités), disponible sous Licence Ouverte. stations.toml est prioritaire."
        ),
        "source": URL_FICHE_ARRETS,
        "licence": URL_LICENCE_OUVERTE,
        "stations": {
            str(code): {"nom": s.nom, "lignes": s.lignes, "maj": s.maj}
            for code, s in sorted(stations.items())
        },
    }
    chemin = Path(dossier) / FICHIER_AUTO
    chemin.write_text(json.dumps(contenu, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def completer_referentiel(
    referentiel: dict[int, StationRef], auto: dict[int, StationAuto]
) -> dict[int, StationRef]:
    """Référentiel manuel, complété par les lignes trouvées automatiquement."""
    complet = dict(referentiel)
    for code, station in auto.items():
        if not station.lignes:
            continue
        ref = complet.get(code)
        if ref is None:
            complet[code] = StationRef(code=code, nom=station.nom, lignes=list(station.lignes))
        elif not ref.lignes:
            complet[code] = StationRef(
                code=code, nom=ref.nom, lignes=list(station.lignes), quais=ref.quais
            )
    return complet

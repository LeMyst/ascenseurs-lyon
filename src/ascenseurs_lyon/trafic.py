"""Alertes trafic de l'exploitant : lignes arrêtées, annoncées à l'avance ou en cours.

Jeu « Alertes trafic du réseau des Transports en Commun Lyonnais (v2) » de SYTRAL Mobilités
(data.grandlyon.com, Licence Mobilités), servi par la même API que le flux des ascenseurs et
avec le même compte. Comme lui, il ne montre que les alertes du moment (et celles annoncées) :
on les relève à chaque collecte, pour les lignes de ``stations.toml``, et on les garde dans
``data/alertes_trafic.json`` (fichier généré).

Ce que le relevé du 10/12/2026 a appris :
- une ligne arrêtée s'y lit en toutes lettres (« La ligne C ne circule pas ») ;
- les champs ne décrivent ni un tronçon ni une récurrence (« les lundis et mardis à partir de
  21 h 20, la ligne D circule uniquement de Gare de Vaise à Vieux-Lyon ») : seul le texte le
  dit. Une telle alerte ne crée pas d'interruption ; elle donne son motif à une fermeture en
  bloc détectée sur la même ligne (``detection.py``) ;
- ``typeseverite`` vaut ``SIGNIFICANT_DELAYS`` même pour une ligne qui ne circule pas, et ``n``
  n'est qu'un rang : une alerte est reconnue à sa ligne, sa cause, son début et son titre ;
- la cause, le titre et le message peuvent contenir des marques : seul un motif neutre tiré de
  la cause (``motif_neutre``) est affiché.

Le 11/12/2026, une manifestation a fermé la station Debourg : « Station Debourg non desservie »,
sur la ligne B (``typeobjet = line``), de 20 h 34 à 22 h 30. Une telle alerte crée une
interruption limitée à la station (``stations_fermees``), retrouvée par son nom dans le
référentiel. Les tronçons (« les stations de Debourg à ENS Lyon ne sont plus desservies »)
ne sont pas lus : l'ordre des stations n'est pas connu.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from .historique import URL_LICENCE, Prevision, _ecrire, _iso
from .interruptions import ANNONCEE, Interruption
from .source import ErreurSource, authentification, lire_date, lire_pages
from .stations import normaliser

URL_TRAFIC = (
    "https://download.data.grandlyon.com/ws/rdata/"
    "tcl_sytral.tclalertetrafic_2/all.json?maxfeatures=1000"
)
URL_FICHE_TRAFIC = (
    "https://data.grandlyon.com/portail/fr/jeux-de-donnees/"
    "alertes-trafic-reseau-transports-commun-lyonnais-v2/info"
)
FICHIER_TRAFIC = "alertes_trafic.json"

#: Motifs affichés, choisis d'après la cause de l'alerte (premier mot-clé trouvé).
MOTIFS = (
    ("mouvement social", "Mouvement social"),
    ("greve", "Mouvement social"),
    ("manifestation", "Manifestation"),
    ("travaux", "Travaux"),
    ("maintenance", "Maintenance"),
    ("incident", "Incident"),
    ("panne", "Incident"),
    ("accident", "Incident"),
    ("malaise", "Incident"),
    ("intemperie", "Intempéries"),
    ("neige", "Intempéries"),
    ("inondation", "Intempéries"),
    ("evenement", "Événement"),
    ("match", "Événement"),
    ("concert", "Événement"),
)
MOTIF_PAR_DEFAUT = "Perturbation"

_ARRET = re.compile(
    r"\bne (?:circule|circulera|circulent|circuleront) (?:pas|plus)\b"
    r"|\binterromp|\bsuspendue?s?\b|\baucun (?:metro|tram|tramway|funiculaire)\b"
    r"|\bpas de (?:service|circulation)\b"
)
_PARTIEL = re.compile(
    r"\buniquement\b|\bseulement\b|\bpartiel|\bentre\b.+\bet\b"
    r"|\b(?:un|une|\d+) (?:metro|rame|tram|tramway|funiculaire)s? sur\b"
)
_FIN_PHRASE = re.compile(r"(?<=[.!?])\s")

# Fermeture de station, sur le texte normalisé (``normaliser`` : sans accents ni apostrophes).
_LIEU = re.compile(r"\b(?:station|arret)s?\b")
_FERMETURE = re.compile(
    r"\bnon desservie?s?\b"
    r"|\b(?:n est|ne sera|ne seront|ne sont) (?:plus |pas )?desservie?s?\b"
    r"|\bne s arrete(?:nt|ra|ront)? (?:plus|pas)\b"
    r"|\bfermee?s?\b|\bfermeture\b"
)
#: Ce qui empêche de lire la fermeture d'une station entière : plusieurs stations ou un
#: tronçon (« entre » suivi d'un chiffre donne des heures), un seul sens, un accès ou un
#: équipement.
_PLUSIEURS = re.compile(r"\b(?:stations|arrets)\b|\bentre (?!\d)")
_RESTRICTION = re.compile(
    r"\b(?:acces|sorties?|entrees?|ascenseurs?|escaliers?|quais?|direction|sens)\b"
)
_DEUX_SENS = re.compile(r"\b(?:les )?(?:deux|2) sens\b")


@dataclass(slots=True)
class AlerteTrafic:
    """Une alerte, suivie d'un relevé à l'autre."""

    ligne: str  # code client (« A », « F1 », « T2 »)
    cause: str
    debut: datetime
    titre: str
    premiere_observation: datetime
    derniere_observation: datetime
    message: str = ""
    mode: str = ""
    type: str = ""  # « Perturbation », « Information »…
    typeobjet: str = ""  # « line » ou « stop_point »
    listeobjet: str = ""
    #: Fins annoncées successivement (une reprise repoussée y laisse une trace).
    fins: list[Prevision] = field(default_factory=list)
    #: Première collecte où l'alerte ne figurait plus dans le jeu.
    disparue_le: datetime | None = None

    @property
    def cle(self) -> tuple[str, str, datetime, str]:
        return self.ligne, self.cause, self.debut, self.titre

    @property
    def fin(self) -> datetime | None:
        return self.fins[-1].fin_prevue if self.fins else None

    @property
    def fin_effective(self) -> datetime | None:
        """Fin annoncée, ou disparition de l'alerte si elle a eu lieu avant."""
        if self.disparue_le is None:
            return self.fin
        return self.disparue_le if self.fin is None else min(self.fin, self.disparue_le)

    @property
    def est_perturbation(self) -> bool:
        return normaliser(self.type).startswith("perturbation")

    def en_dict(self) -> dict:
        return {
            "ligne": self.ligne,
            "mode": self.mode,
            "type": self.type,
            "cause": self.cause,
            "debut": _iso(self.debut),
            "fins": [
                {"fin": _iso(p.fin_prevue), "observee_le": _iso(p.observee_le)} for p in self.fins
            ],
            "titre": self.titre,
            "message": self.message,
            "typeobjet": self.typeobjet,
            "listeobjet": self.listeobjet,
            "premiere_observation": _iso(self.premiere_observation),
            "derniere_observation": _iso(self.derniere_observation),
            "disparue_le": _iso(self.disparue_le),
        }

    @classmethod
    def depuis_dict(cls, d: dict) -> AlerteTrafic:
        return cls(
            ligne=d["ligne"],
            cause=d.get("cause") or "",
            debut=lire_date(d["debut"]),
            titre=d.get("titre") or "",
            premiere_observation=lire_date(d["premiere_observation"]),
            derniere_observation=lire_date(d["derniere_observation"]),
            message=d.get("message") or "",
            mode=d.get("mode") or "",
            type=d.get("type") or "",
            typeobjet=d.get("typeobjet") or "",
            listeobjet=d.get("listeobjet") or "",
            fins=[
                Prevision(lire_date(f.get("fin")), lire_date(f["observee_le"]))
                for f in d.get("fins") or []
            ],
            disparue_le=lire_date(d.get("disparue_le")),
        )


# --- relevé -----------------------------------------------------------------------------------
def telecharger(identifiant: str, mot_de_passe: str, url: str = URL_TRAFIC) -> list[dict]:
    """Toutes les alertes du moment (tous modes), avec le compte plateforme data.grandlyon."""
    return _non_vide(lire_pages(url, authentification(identifiant, mot_de_passe)))


def lire_fichier(chemin: Path) -> list[dict]:
    """Relevé enregistré (réponse JSON de l'API, ou liste d'alertes)."""
    try:
        donnees = json.loads(Path(chemin).read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as erreur:
        raise ErreurSource(f"JSON illisible : {erreur}") from erreur
    if isinstance(donnees, dict):
        donnees = donnees.get("values")
    if not isinstance(donnees, list):
        raise ErreurSource("Relevé des alertes trafic inattendu : aucune liste d'alertes.")
    return _non_vide(donnees)


def _non_vide(valeurs: list[dict]) -> list[dict]:
    # Le réseau a toujours des alertes en cours (déviations de bus…) : un relevé vide est un
    # incident du jeu, qui ferait croire que toutes les alertes ont disparu.
    if not valeurs:
        raise ErreurSource("Relevé des alertes trafic vide.")
    return valeurs


def _texte(valeur) -> str:
    return " ".join(str(valeur or "").split())


def appliquer(
    alertes: list[AlerteTrafic],
    releve: list[dict],
    maintenant: datetime,
    lignes_suivies: set[str],
) -> int:
    """Met à jour ``alertes`` avec un relevé ; renvoie le nombre d'alertes nouvelles."""
    par_cle = {a.cle: a for a in alertes}
    vues: set[tuple] = set()
    nouvelles = 0
    for brut in releve:
        ligne = _texte(brut.get("ligne_cli"))
        debut = lire_date(brut.get("debut"))
        if ligne not in lignes_suivies or debut is None:
            continue
        cle = (ligne, _texte(brut.get("cause")), debut, _texte(brut.get("titre")))
        alerte = par_cle.get(cle)
        if alerte is None:
            alerte = AlerteTrafic(
                ligne=ligne,
                cause=cle[1],
                debut=debut,
                titre=cle[3],
                premiere_observation=maintenant,
                derniere_observation=maintenant,
            )
            alertes.append(alerte)
            par_cle[cle] = alerte
            nouvelles += 1
        alerte.derniere_observation = maintenant
        alerte.disparue_le = None
        alerte.message = _texte(brut.get("message"))
        alerte.mode = _texte(brut.get("mode"))
        alerte.type = _texte(brut.get("type"))
        alerte.typeobjet = _texte(brut.get("typeobjet"))
        alerte.listeobjet = _texte(brut.get("listeobjet"))
        fin = lire_date(brut.get("fin"))
        if not alerte.fins or alerte.fins[-1].fin_prevue != fin:
            alerte.fins.append(Prevision(fin, maintenant))
        vues.add(cle)
    for alerte in alertes:
        if alerte.cle not in vues and alerte.disparue_le is None:
            alerte.disparue_le = maintenant
    alertes.sort(key=lambda a: (a.debut, a.ligne, a.titre))
    return nouvelles


# --- lecture / écriture -----------------------------------------------------------------------
def charger(dossier: Path) -> list[AlerteTrafic]:
    chemin = Path(dossier) / FICHIER_TRAFIC
    if not chemin.exists():
        return []
    contenu = json.loads(chemin.read_text(encoding="utf-8"))
    return [AlerteTrafic.depuis_dict(d) for d in contenu.get("alertes") or []]


def enregistrer(alertes: list[AlerteTrafic], dossier: Path) -> None:
    contenu = {
        "description": (
            "Fichier généré par la collecte : alertes trafic des lignes de métro, de "
            "funiculaire et de tramway, relevées à chaque collecte et conservées après leur "
            "disparition. Contient des informations de la base de données « Alertes trafic du "
            "réseau des Transports en Commun Lyonnais (v2) » (SYTRAL Mobilités, "
            "data.grandlyon.com), disponible sous Licence Mobilités."
        ),
        "source": URL_FICHE_TRAFIC,
        "licence": URL_LICENCE,
        "alertes": [a.en_dict() for a in alertes],
    }
    _ecrire(Path(dossier) / FICHIER_TRAFIC, json.dumps(contenu, ensure_ascii=False, indent=1))


# --- interprétation ---------------------------------------------------------------------------
def motif_neutre(cause: str) -> str:
    """Motif affichable, sans nom de marque (« match Groupama Stadium » -> « Événement »)."""
    texte = normaliser(cause or "")
    for mot, motif in MOTIFS:
        if mot in texte:
            return motif
    return MOTIF_PAR_DEFAUT


def _texte_principal(alerte: AlerteTrafic) -> str:
    """Titre et première phrase du message, normalisés : la suite ne parle que de la reprise,
    des bus relais ou des autres lignes."""
    premiere_phrase = _FIN_PHRASE.split(alerte.message, maxsplit=1)[0]
    return f"{normaliser(alerte.titre)} {normaliser(premiere_phrase)}"


def est_arret_complet(alerte: AlerteTrafic) -> bool:
    """La ligne entière ne circule pas : « La ligne C ne circule pas ». Une alerte qui limite
    l'arrêt à une partie de la ligne ou du service (« circule uniquement de… à… », « entre…
    et… », « 1 métro sur 2 ») ne l'est pas."""
    if alerte.typeobjet and alerte.typeobjet != "line":
        return False
    texte = _texte_principal(alerte)
    return bool(_ARRET.search(texte)) and not _PARTIEL.search(texte)


def annonce_fermeture(alerte: AlerteTrafic) -> bool:
    """L'alerte dit-elle qu'une station (ou plusieurs) n'est pas desservie ? (« Station
    Debourg non desservie », « La station X est fermée », « Les métros ne s'arrêtent pas à
    la station X »)."""
    texte = _texte_principal(alerte)
    return bool(_LIEU.search(texte) and _FERMETURE.search(texte)) and not est_arret_complet(alerte)


def stations_fermees(alerte: AlerteTrafic, referentiel: Mapping) -> frozenset[int]:
    """Code de la station fermée annoncée par l'alerte, retrouvée par son nom parmi celles de
    la ligne de l'alerte dans ``referentiel`` (code -> ``StationRef``).

    Vide si l'alerte n'annonce pas de fermeture, ou si elle ne se lit pas avec certitude :
    plusieurs stations ou un tronçon, un seul sens de circulation (« dans les deux sens »
    convient), un accès ou un équipement fermé, ou un nom absent du référentiel.
    """
    if not annonce_fermeture(alerte):
        return frozenset()
    texte = _texte_principal(alerte)
    if _PLUSIEURS.search(texte) or _RESTRICTION.search(_DEUX_SENS.sub(" ", texte)):
        return frozenset()
    trouvees = []  # (début, fin, code) de chaque nom de station cité
    for code, station in referentiel.items():
        nom = normaliser(station.nom or "")
        if nom and alerte.ligne in (station.lignes or []):
            motif = rf"\b{re.escape(nom)}\b"
            trouvees += [(m.start(), m.end(), code) for m in re.finditer(motif, texte)]
    # Un nom contenu dans un nom plus long cité au même endroit ne compte pas.
    codes = {
        code
        for debut, fin, code in trouvees
        if not any(d <= debut and fin <= f and f - d > fin - debut for d, f, _ in trouvees)
    }
    return frozenset(codes) if len(codes) == 1 else frozenset()


def interruptions(
    alertes: list[AlerteTrafic], referentiel: Mapping | None = None
) -> list[Interruption]:
    """Une interruption par alerte annonçant que toute la ligne ne circule pas, ou qu'une
    station n'est plus desservie (avec ``referentiel`` seulement : il faut la retrouver)."""
    resultat = []
    for alerte in alertes:
        stations = frozenset()
        if not est_arret_complet(alerte):
            stations = stations_fermees(alerte, referentiel) if referentiel else frozenset()
            if not stations:
                continue
        resultat.append(
            Interruption(
                lignes=(alerte.ligne,),
                debut=alerte.debut,
                fin=alerte.fin_effective,
                motif=motif_neutre(alerte.cause),
                stations=stations,
                origine=ANNONCEE,
                noms_stations=tuple(referentiel[code].nom for code in sorted(stations)),
            )
        )
    return resultat


def motiver(detectees: list[Interruption], alertes: list[AlerteTrafic]) -> list[Interruption]:
    """Donne à chaque arrêt détecté le motif de la perturbation annoncée sur sa ligne au même
    moment (la plus récente, si plusieurs se chevauchent)."""
    perturbations = [a for a in alertes if a.est_perturbation]
    resultat = []
    for interruption in detectees:
        candidates = [
            a
            for a in perturbations
            if a.ligne in interruption.lignes
            and (interruption.fin is None or a.debut < interruption.fin)
            and (a.fin_effective is None or interruption.debut < a.fin_effective)
        ]
        if candidates and not interruption.motif:
            plus_recente = max(candidates, key=lambda a: a.debut)
            interruption = replace(interruption, motif=motif_neutre(plus_recente.cause))
        resultat.append(interruption)
    return resultat

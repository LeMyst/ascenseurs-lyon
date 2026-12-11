"""Interruptions de ligne : équipements fermés parce qu'aucune rame ne circule.

Quand une ligne est arrêtée (grève, travaux de la ligne C, maintenance annuelle des
funiculaires…), ses ascenseurs et escaliers mécaniques figurent dans le flux comme
indisponibles. Ce ne sont pas des pannes : sans circulation, il est normal qu'ils soient
fermés. Les interruptions ont trois origines, par ordre de priorité (``fusionner``) :

1. **déclarées** à la main dans ``stations.toml`` :

       [[interruptions]]
       lignes = ["C"]
       debut = 2026-11-05T16:35:00+01:00
       fin = 2027-03-31          # facultative
       motif = "Travaux"
       stations = [47]           # facultatif : fermeture de ces stations seulement

2. **annoncées** par l'exploitant dans le jeu « Alertes trafic » (``trafic.py``), quand l'alerte
   dit que la ligne entière ne circule pas, ou qu'une station n'est plus desservie ;
3. **détectées** dans le flux des ascenseurs (``detection.py``) : beaucoup d'équipements d'une
   ligne fermés en même temps. L'interruption se limite alors aux stations touchées.

Une interruption déclarée ou annoncée limitée à des stations est une **fermeture de station**
(manifestation, incident) : ``fermeture``.

Un épisode est **écarté** (ni compté, ni pris en compte pour les stations sans accès) quand :
- toutes les lignes de l'équipement sont interrompues (à Hôtel de Ville, un ascenseur qui
  sert aussi la ligne A reste compté). Plusieurs interruptions peuvent se cumuler : lors
  d'une grève qui arrête les lignes A et B, un ascenseur de Charpennes (A et B) est écarté ;
- l'épisode a commencé pendant l'interruption (une panne antérieure reste une panne), et
  l'équipement a été vu hors service avant sa fin (un équipement apparu après la reprise
  est en panne, même si l'exploitant date le début au matin). Pour une fermeture de station
  ou un arrêt détecté, seule compte la première observation (``pendant``).

Un épisode écarté encore en cours 48 h après la fin déclarée redevient une panne, comptée à
partir de la fin de l'interruption (``tronquer``).

``indisponibilites.json`` n'est jamais modifié : l'écart est calculé à la lecture.
"""

import tomllib
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path

from . import FUSEAU
from .historique import (
    DELAI_REPRISE,
    DebutAnnonce,
    Historique,
    Indisponibilite,
    Prevision,
)
from .stations import GENE, ORDRE_NIVEAUX, EtatStation, etats_stations, normaliser

#: L'exploitant date souvent le début d'une fermeture à minuit, avant l'heure réelle.
MARGE_DEBUT = timedelta(days=1)
#: Fermeture de station : les équipements arrêtés peu avant l'heure annoncée en font partie
#: (l'arrêt des équipements et l'annonce ne sont pas synchronisés). Plus tôt, c'est une panne.
MARGE_FERMETURE = timedelta(hours=1)

#: Origines d'une interruption, de la plus sûre à la moins sûre.
DECLAREE = "declaree"  # stations.toml
ANNONCEE = "annoncee"  # alerte trafic de l'exploitant
DETECTEE = "detectee"  # fermeture en bloc dans le flux des ascenseurs


@dataclass(frozen=True, slots=True)
class Interruption:
    lignes: tuple[str, ...]
    debut: datetime
    fin: datetime | None = None
    motif: str = ""
    #: Interruptions déclarées dont celle-ci est le cumul (équipement de correspondance).
    parties: tuple[Interruption, ...] = ()
    #: Codes des stations concernées ; vide pour toute la ligne.
    stations: frozenset[int] = frozenset()
    origine: str = DECLAREE
    #: Arrêt détecté : équipements fermés en même temps, et dernière collecte où ils l'étaient.
    nb_equipements: int = 0
    constate_jusqu_a: datetime | None = None
    #: Fermeture de station : noms des stations fermées, pour l'affichage.
    noms_stations: tuple[str, ...] = ()

    def comprend(self, declaree: Interruption) -> bool:
        """Vrai si ``declaree`` est cette interruption, ou l'une de celles qu'elle cumule."""
        return self == declaree or declaree in self.parties

    def active(self, instant: datetime) -> bool:
        return self.debut <= instant and (self.fin is None or instant < self.fin)

    def dessert(self, code_station: int) -> bool:
        """La station est-elle concernée (toute la ligne, ou station du tronçon) ?"""
        return not self.stations or code_station in self.stations

    @property
    def detectee(self) -> bool:
        """Vrai si l'interruption, ou l'une de celles qu'elle cumule, a été détectée."""
        return any(p.origine == DETECTEE for p in self.parties or (self,))

    @property
    def fermeture(self) -> bool:
        """Fermeture de station(s) déclarée ou annoncée (pas un tronçon détecté), ou cumul
        qui en comprend une."""
        return any(p.stations and p.origine != DETECTEE for p in self.parties or (self,))

    @property
    def designation(self) -> str:
        """« l'interruption de la ligne C », « la fermeture de la station Debourg »."""
        if self.parties and self.fermeture:
            return " et ".join(dict.fromkeys(p.designation for p in self.parties))
        if self.fermeture:
            return "la fermeture " + self._des_stations
        return f"l'interruption {self.de_lignes}"

    @property
    def _noms(self) -> list[str]:
        return list(self.noms_stations) or [f"n°{code}" for code in sorted(self.stations)]

    @property
    def _des_stations(self) -> str:
        """« de la station Debourg », « des stations Debourg et Jean Macé »."""
        noms = self._noms
        if len(noms) == 1:
            return f"de la station {noms[0]}"
        return "des stations " + ", ".join(noms[:-1]) + " et " + noms[-1]

    @property
    def retour_compte(self) -> datetime | None:
        """Instant à partir duquel un équipement encore fermé est de nouveau compté."""
        return None if self.fin is None else self.fin + DELAI_REPRISE

    @property
    def nom_lignes(self) -> str:
        """« ligne C », « lignes F1 et F2 »."""
        if len(self.lignes) == 1:
            return f"ligne {self.lignes[0]}"
        return "lignes " + ", ".join(self.lignes[:-1]) + " et " + self.lignes[-1]

    @property
    def de_lignes(self) -> str:
        """« de la ligne C », « des lignes A et B »."""
        return ("de la " if len(self.lignes) == 1 else "des ") + self.nom_lignes

    def libelle(self, maintenant: datetime | None = None) -> str:
        """« Ligne C interrompue depuis le … jusqu'au … », « Station Debourg non desservie par
        la ligne B depuis le … », ou « … du … au … » une fois l'interruption terminée à
        ``maintenant``."""
        from .site import date_longue  # import tardif : site importe ce module

        if self.parties:
            textes = [p.libelle(maintenant) for p in self.parties]
            return " ; ".join([textes[0]] + [t[0].lower() + t[1:] for t in textes[1:]])
        if self.origine == DETECTEE:
            return self._libelle_detection(maintenant)
        if self.fermeture:
            noms = self._noms
            stations = noms[0] if len(noms) == 1 else ", ".join(noms[:-1]) + " et " + noms[-1]
            par = "par la" if len(self.lignes) == 1 else "par les"
            texte = (
                f"Station {stations} non desservie {par} {self.nom_lignes}"
                if len(noms) == 1
                else f"Stations {stations} non desservies {par} {self.nom_lignes}"
            )
        else:
            accord = "interrompue" if len(self.lignes) == 1 else "interrompues"
            nom = self.nom_lignes
            texte = f"{nom[0].upper()}{nom[1:]} {accord}"
        if self.fin is not None and maintenant is not None and self.fin <= maintenant:
            debut, fin = date_longue(self.debut), date_longue(self.fin)
            if self.debut.date() == self.fin.date() and " à " in debut and " à " in fin:
                jour, heure_debut = debut.rsplit(" à ", 1)
                return f"{texte} le {jour}, de {heure_debut} à {fin.rsplit(' à ', 1)[1]}"
            return f"{texte} du {debut} au {fin}"
        texte += f" depuis le {date_longue(self.debut)}"
        if self.fin is not None:
            texte += f", jusqu'au {date_longue(self.fin)} selon l'annonce actuelle"
        return texte

    def _libelle_detection(self, maintenant: datetime | None) -> str:
        """« Arrêt de la ligne D constaté le mardi 1er décembre 2026, de 22 h 00 à 23 h 30,
        sur 10 stations » : les heures sont celles des collectes."""
        from .site import date_longue

        texte = f"Arrêt {self.de_lignes} constaté"
        fini = self.fin is not None and maintenant is not None and self.fin <= maintenant
        if fini and self.constate_jusqu_a is not None:
            debut, fin = date_longue(self.debut), date_longue(self.constate_jusqu_a)
            if self.constate_jusqu_a == self.debut:
                texte += f" le {debut}"  # une seule collecte
            elif self.debut.date() == self.constate_jusqu_a.date() and " à " in fin:
                jour, heure_debut = debut.rsplit(" à ", 1)
                texte += f" le {jour}, de {heure_debut} à {fin.rsplit(' à ', 1)[1]}"
            else:
                texte += f" du {debut} au {fin}"
        else:
            texte += f" depuis le {date_longue(self.debut)}"
        if self.stations:
            texte += f", sur {len(self.stations)} station" + ("s" if len(self.stations) > 1 else "")
        return texte


LignesDe = Callable[[Indisponibilite], list[str]]


# --- lecture ----------------------------------------------------------------------------------
def _instant(valeur) -> datetime | None:
    if valeur is None:
        return None
    if isinstance(valeur, datetime):
        return valeur.replace(tzinfo=FUSEAU) if valeur.tzinfo is None else valeur.astimezone(FUSEAU)
    if isinstance(valeur, date):
        return datetime(valeur.year, valeur.month, valeur.day, tzinfo=FUSEAU)
    raise ValueError(f"Date d'interruption invalide : {valeur!r}")


def charger(chemin: Path) -> list[Interruption]:
    """Interruptions déclarées dans la section ``[[interruptions]]`` du référentiel."""
    chemin = Path(chemin)
    if not chemin.exists():
        return []
    contenu = tomllib.loads(chemin.read_text(encoding="utf-8"))
    referentiel = contenu.get("stations") or {}
    interruptions = []
    for valeurs in contenu.get("interruptions") or []:
        lignes = valeurs.get("lignes") or [valeurs["ligne"]]
        # Fermeture de station : codes des sections [stations.N].
        stations = frozenset(int(code) for code in valeurs.get("stations") or [])
        noms = sorted(
            (
                str((referentiel.get(str(code)) or {}).get("nom") or f"n°{code}")
                for code in stations
            ),
            key=normaliser,
        )
        interruptions.append(
            Interruption(
                lignes=tuple(str(ligne) for ligne in lignes),
                debut=_instant(valeurs["debut"]),
                fin=_instant(valeurs.get("fin")),
                motif=valeurs.get("motif", ""),
                stations=stations,
                noms_stations=tuple(noms),
            )
        )
    return interruptions


def charger_ignorees(chemin: Path) -> set[tuple[str, datetime]]:
    """Détections à ne pas retenir (``[[detections_ignorees]]`` : ``ligne`` et ``debut``)."""
    chemin = Path(chemin)
    if not chemin.exists():
        return set()
    contenu = tomllib.loads(chemin.read_text(encoding="utf-8"))
    return {
        (str(valeurs["ligne"]), _instant(valeurs["debut"]))
        for valeurs in contenu.get("detections_ignorees") or []
    }


# --- sources ----------------------------------------------------------------------------------
def _chevauchent(a: Interruption, b: Interruption) -> bool:
    return (a.fin is None or b.debut < a.fin) and (b.fin is None or a.debut < b.fin)


def _couvre(autre: Interruption, interruption: Interruption) -> bool:
    """``autre`` rend-elle ``interruption`` inutile : même ligne, même période, et toutes ses
    stations ? Une fermeture de station ne couvre pas un tronçon plus large."""
    if not (set(interruption.lignes) & set(autre.lignes) and _chevauchent(interruption, autre)):
        return False
    return (
        not autre.stations
        or bool(interruption.stations)
        and interruption.stations <= autre.stations
    )


def fusionner(
    declarees: list[Interruption],
    annoncees: list[Interruption],
    detectees: list[Interruption],
) -> list[Interruption]:
    """Réunit les trois sources. Sur une même ligne, une même période et les mêmes stations,
    une déclaration l'emporte sur une alerte de l'exploitant, et une alerte sur une
    détection. Des fermetures de stations différentes se cumulent."""
    retenues = list(declarees)
    for candidates in (annoncees, detectees):
        for interruption in candidates:
            if not any(_couvre(autre, interruption) for autre in retenues):
                retenues.append(interruption)
    return retenues


def toutes(
    chemin: Path,
    historique: Historique,
    lignes_de: LignesDe,
    alertes: Iterable = (),
    referentiel: Mapping | None = None,
) -> list[Interruption]:
    """Interruptions déclarées (``chemin`` : ``stations.toml``), annoncées dans ``alertes``
    (``trafic.AlerteTrafic``) et détectées dans ``historique``.

    ``referentiel`` (code -> ``StationRef``) sert à retrouver une station fermée annoncée ;
    sans lui, seules les lignes entières arrêtées sont lues dans les alertes.
    """
    from . import detection, trafic  # import tardif : ces modules importent celui-ci

    alertes = list(alertes)
    # Une ligne sans ascenseur ni escalier connu (tramway T7…) n'a rien à écarter.
    suivies = {ligne for i in historique.indisponibilites for ligne in lignes_de(i)}
    annoncees = [i for i in trafic.interruptions(alertes, referentiel) if set(i.lignes) <= suivies]
    detectees = trafic.motiver(
        detection.detecter(historique, lignes_de, charger_ignorees(chemin)), alertes
    )
    return fusionner(charger(chemin), annoncees, detectees)


# --- épisodes ---------------------------------------------------------------------------------
def concerne(lignes_equipement: Iterable[str], interruption: Interruption) -> bool:
    """Vrai si toutes les lignes de l'équipement sont interrompues."""
    lignes = set(lignes_equipement)
    return bool(lignes) and "?" not in lignes and lignes <= set(interruption.lignes)


def pendant(indispo: Indisponibilite, interruption: Interruption) -> bool:
    """L'épisode a-t-il commencé pendant l'interruption ?"""
    fin = interruption.fin
    if interruption.fermeture:
        # Station fermée quelques heures : une panne signalée plus tôt dans la journée reste une
        # panne, même si l'exploitant date son début à minuit comme la fermeture.
        vu = indispo.premiere_observation
        return interruption.debut - MARGE_FERMETURE <= vu and (fin is None or vu <= fin)
    if interruption.origine == DETECTEE:
        # Les heures d'un arrêt détecté sont celles des collectes : la première observation
        # suffit (une panne vue avant le début reste une panne).
        vu = indispo.premiere_observation
        return interruption.debut <= vu and (fin is None or vu < fin)
    if indispo.debut < interruption.debut - MARGE_DEBUT:
        return False  # panne antérieure à l'interruption
    # La date de début annoncée est souvent minuit : la première observation départage.
    return fin is None or (indispo.debut <= fin and indispo.premiere_observation <= fin)


def cumuler(interruptions: list[Interruption], lignes: list[str]) -> Interruption:
    """Interruption cumulée qui couvre ``lignes`` : elle commence quand la dernière ligne
    s'arrête et finit dès que la première reprend."""
    fins = [i.fin for i in interruptions if i.fin is not None]
    origines = [i.origine for i in interruptions]
    return Interruption(
        lignes=tuple(dict.fromkeys(lignes)),
        debut=max(i.debut for i in interruptions),
        fin=min(fins) if len(fins) == len(interruptions) else None,
        motif=" ; ".join(dict.fromkeys(i.motif for i in interruptions if i.motif)),
        parties=tuple(interruptions),
        origine=max(origines, key=[DECLAREE, ANNONCEE, DETECTEE].index),
    )


def interruption_de(
    indispo: Indisponibilite, lignes_equipement: list[str], interruptions: list[Interruption]
) -> Interruption | None:
    """Interruption pendant laquelle l'épisode a commencé, si l'équipement ne sert aucune
    ligne en circulation.

    Quand aucune interruption ne couvre seule toutes les lignes de l'équipement, celles qui
    le couvrent ensemble sont cumulées (``cumuler``).
    """
    lignes = set(lignes_equipement)
    if not lignes or "?" in lignes:
        return None
    touchees = [
        i
        for i in interruptions
        if lignes & set(i.lignes) and i.dessert(indispo.code_station) and pendant(indispo, i)
    ]
    for interruption in touchees:
        if concerne(lignes, interruption):
            return interruption
    if not lignes <= {ligne for i in touchees for ligne in i.lignes}:
        return None
    return cumuler(touchees, lignes_equipement)


def ecartee(indispo: Indisponibilite, interruption: Interruption, instant: datetime) -> bool:
    """L'épisode est-il encore écarté à ``instant`` ?"""
    if interruption.retour_compte is None:
        return True
    fin = indispo.fin_estimee
    vu_jusqu_a = instant if fin is None else min(fin, instant)
    return vu_jusqu_a <= interruption.retour_compte


def tronquer(indispo: Indisponibilite, depuis: datetime) -> Indisponibilite:
    """Copie de l'épisode qui ne commence qu'à ``depuis`` (fin de l'interruption).

    Les annonces faites pendant l'interruption ne comptent pas : seule la dernière d'entre
    elles est gardée, comme point de départ.
    """

    def a_partir(elements, instant_de, refaire):
        avant = [e for e in elements if instant_de(e) < depuis]
        apres = [e for e in elements if instant_de(e) >= depuis]
        return ([refaire(avant[-1])] if avant else []) + apres

    return replace(
        indispo,
        debut_indispo=depuis,
        premiere_observation=max(indispo.premiere_observation, depuis),
        causes=list(indispo.causes),
        previsions=a_partir(
            indispo.previsions, lambda p: p.observee_le, lambda p: Prevision(p.fin_prevue, depuis)
        ),
        debuts=a_partir(
            indispo.debuts, lambda d: d.observe_le, lambda d: DebutAnnonce(d.debut, depuis)
        ),
    )


def separer(
    indispos: Iterable[Indisponibilite],
    interruptions: list[Interruption],
    lignes_de: LignesDe,
    instant: datetime,
) -> tuple[list[Indisponibilite], list[tuple[Indisponibilite, Interruption]]]:
    """Épisodes comptés, et épisodes écartés avec leur interruption.

    Un épisode écarté qui a dépassé la réouverture est compté, tronqué à la fin de
    l'interruption.
    """
    comptees: list[Indisponibilite] = []
    ecartees: list[tuple[Indisponibilite, Interruption]] = []
    for indispo in indispos:
        interruption = (
            interruption_de(indispo, lignes_de(indispo), interruptions) if interruptions else None
        )
        if interruption is None:
            comptees.append(indispo)
        elif ecartee(indispo, interruption, instant):
            ecartees.append((indispo, interruption))
        else:
            comptees.append(tronquer(indispo, interruption.fin))
    return comptees, ecartees


def alertes_reouverture(
    en_cours: Iterable[Indisponibilite],
    interruptions: list[Interruption],
    lignes_de: LignesDe,
    instant: datetime,
) -> list[str]:
    """Équipements encore fermés après la fin déclarée d'une interruption."""
    from .site import date_longue

    messages = []
    for indispo in en_cours:
        interruption = interruption_de(indispo, lignes_de(indispo), interruptions)
        # Seule une déclaration de stations.toml se corrige à la main.
        if interruption is None or interruption.fin is None or interruption.origine != DECLAREE:
            continue
        if interruption.fin <= instant <= interruption.retour_compte:
            messages.append(
                f"Équipement n°{indispo.code_equipement} ({indispo.nom_station}) toujours "
                f"hors service après la fin annoncée de {interruption.designation} : "
                "il sera compté comme une panne à partir du "
                f"{date_longue(interruption.retour_compte)}. Si l'interruption est prolongée, "
                "modifier sa date de fin dans stations.toml."
            )
    return messages


# --- stations ---------------------------------------------------------------------------------
def neutraliser_stations(
    etats: list[EtatStation], interruptions: list[Interruption], instant: datetime
) -> list[EtatStation]:
    """Une station dont toutes les lignes sont interrompues n'est ni « sans accès » ni
    « demi-tour » : aucune rame ne la dessert."""
    actives = [i for i in interruptions if i.active(instant)]
    if not actives:
        return etats
    for etat in etats:
        lignes = set(etat.lignes)
        if not lignes or "?" in lignes:
            continue
        couvrantes = [i for i in actives if lignes & set(i.lignes) and i.dessert(etat.code)]
        if couvrantes and lignes <= {ligne for i in couvrantes for ligne in i.lignes}:
            etat.niveau = GENE
            etat.raisons = [
                f"{i.libelle(instant)} : aucune rame ne dessert la station." for i in couvrantes
            ]
    etats.sort(key=lambda e: (ORDRE_NIVEAUX[e.niveau], normaliser(e.nom)))
    return etats


def etats_comptes(
    en_cours: list[Indisponibilite],
    referentiel: dict,
    quais: dict,
    interruptions: list[Interruption],
    instant: datetime,
) -> list[EtatStation]:
    """``etats_stations`` sur les épisodes comptés, puis neutralisation des lignes arrêtées."""
    return neutraliser_stations(
        etats_stations(en_cours, referentiel, quais), interruptions, instant
    )


# --- collectes déjà enregistrées --------------------------------------------------------------
def recompter_collectes(
    historique: Historique,
    interruptions: list[Interruption],
    lignes_de: LignesDe,
    referentiel: dict,
    quais: dict,
    releves: Mapping[datetime, Collection[int]],
) -> tuple[int, int]:
    """Recalcule les collectes déjà écrites avec les interruptions (déclarées, annoncées ou
    détectées, voir ``toutes``) et les détours à pied (``detours`` dans ``stations.toml``) :
    une déclaration ajoutée ou retirée après coup s'applique aux collectes de sa période.

    Les équipements comptés à chaque collecte sont ceux de son relevé (``releves``, voir
    ``historique.releves_enregistres``), et non tous ceux dont l'épisode couvre l'instant : un
    épisode repris sous 48 h a pu disparaître du flux entre-temps. Une collecte sans relevé, ou
    dont le relevé contredit l'historique, ne change pas. Les autres sont recalculées en
    entier, avec le référentiel actuel ; seules celles dont le résultat diffère sont modifiées,
    et relancer la commande ne change rien.

    Renvoie le nombre de collectes modifiées et celui des collectes laissées faute de relevé.
    """
    from .stations import SANS_ACCES

    modifiees = sans_releve = 0
    for collecte in historique.collectes:
        instant = collecte.horodatage
        presents = _presents(historique, instant, releves.get(instant))
        if presents is None:
            sans_releve += 1
            continue
        comptees, _ = separer(presents, interruptions, lignes_de, instant)
        valeurs = (
            sum(1 for i in comptees if i.est_ascenseur),
            sum(1 for i in comptees if not i.est_ascenseur),
            sum(
                1
                for e in etats_comptes(comptees, referentiel, quais, interruptions, instant)
                if e.niveau == SANS_ACCES
            ),
        )
        if valeurs != (collecte.ascenseurs, collecte.escaliers, collecte.stations_sans_acces):
            collecte.ascenseurs, collecte.escaliers, collecte.stations_sans_acces = valeurs
            modifiees += 1
    return modifiees, sans_releve


def _presents(
    historique: Historique, instant: datetime, codes: Collection[int] | None
) -> list[Indisponibilite] | None:
    """Épisodes des équipements du relevé de ``instant``.

    ``None`` sans relevé, ou si le relevé cite un équipement sans épisode à cet instant : il
    ne correspond pas à cette collecte.
    """
    if codes is None:
        return None
    presents = [
        i
        for i in historique.indisponibilites
        if i.premiere_observation <= instant <= i.derniere_observation
        and i.code_equipement in codes
    ]
    return presents if {i.code_equipement for i in presents} == set(codes) else None

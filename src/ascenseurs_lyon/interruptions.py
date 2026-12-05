"""Interruptions de ligne : équipements fermés parce qu'aucune rame ne circule.

Quand une ligne est arrêtée pour longtemps (travaux de la ligne C, maintenance annuelle des
funiculaires…), ses ascenseurs et escaliers mécaniques figurent dans le flux comme
indisponibles. Ce ne sont pas des pannes : sans circulation, il est normal qu'ils soient
fermés. Les interruptions sont déclarées à la main dans ``stations.toml`` :

    [[interruptions]]
    lignes = ["C"]
    debut = 2026-11-05T16:35:00+01:00
    fin = 2027-03-31          # facultative
    motif = "Ligne interrompue pour travaux"

Un épisode est **écarté** (ni compté, ni pris en compte pour les stations sans accès) quand :
- toutes les lignes de l'équipement sont interrompues (à Hôtel de Ville, un ascenseur qui
  sert aussi la ligne A reste compté). Plusieurs interruptions peuvent se cumuler : lors
  d'une grève qui arrête les lignes A et B, un ascenseur de Charpennes (A et B) est écarté ;
- l'épisode a commencé pendant l'interruption (une panne antérieure reste une panne), et
  l'équipement a été vu hors service avant sa fin (un équipement apparu après la reprise
  est en panne, même si l'exploitant date le début au matin).

Un épisode écarté encore en cours 48 h après la fin déclarée redevient une panne, comptée à
partir de la fin de l'interruption (``tronquer``).

``indisponibilites.json`` n'est jamais modifié : l'écart est calculé à la lecture.
"""

import tomllib
from collections.abc import Callable, Iterable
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


@dataclass(frozen=True, slots=True)
class Interruption:
    lignes: tuple[str, ...]
    debut: datetime
    fin: datetime | None = None
    motif: str = ""
    #: Interruptions déclarées dont celle-ci est le cumul (équipement de correspondance).
    parties: tuple[Interruption, ...] = ()

    def comprend(self, declaree: Interruption) -> bool:
        """Vrai si ``declaree`` est cette interruption, ou l'une de celles qu'elle cumule."""
        return self == declaree or declaree in self.parties

    def active(self, instant: datetime) -> bool:
        return self.debut <= instant and (self.fin is None or instant < self.fin)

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
        """« Ligne C interrompue depuis le … jusqu'au … », ou « … du … au … » une fois
        l'interruption terminée à ``maintenant``."""
        from .site import date_longue  # import tardif : site importe ce module

        if self.parties:
            textes = [p.libelle(maintenant) for p in self.parties]
            return " ; ".join([textes[0]] + [t[0].lower() + t[1:] for t in textes[1:]])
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
    interruptions = []
    for valeurs in contenu.get("interruptions") or []:
        lignes = valeurs.get("lignes") or [valeurs["ligne"]]
        interruptions.append(
            Interruption(
                lignes=tuple(str(ligne) for ligne in lignes),
                debut=_instant(valeurs["debut"]),
                fin=_instant(valeurs.get("fin")),
                motif=valeurs.get("motif", ""),
            )
        )
    return interruptions


# --- épisodes ---------------------------------------------------------------------------------
def concerne(lignes_equipement: Iterable[str], interruption: Interruption) -> bool:
    """Vrai si toutes les lignes de l'équipement sont interrompues."""
    lignes = set(lignes_equipement)
    return bool(lignes) and "?" not in lignes and lignes <= set(interruption.lignes)


def pendant(indispo: Indisponibilite, interruption: Interruption) -> bool:
    """L'épisode a-t-il commencé pendant l'interruption ?"""
    if indispo.debut < interruption.debut - MARGE_DEBUT:
        return False  # panne antérieure à l'interruption
    fin = interruption.fin
    # La date de début annoncée est souvent minuit : la première observation départage.
    return fin is None or (indispo.debut <= fin and indispo.premiere_observation <= fin)


def cumuler(interruptions: list[Interruption], lignes: list[str]) -> Interruption:
    """Interruption cumulée qui couvre ``lignes`` : elle commence quand la dernière ligne
    s'arrête et finit dès que la première reprend."""
    fins = [i.fin for i in interruptions if i.fin is not None]
    return Interruption(
        lignes=tuple(dict.fromkeys(lignes)),
        debut=max(i.debut for i in interruptions),
        fin=min(fins) if len(fins) == len(interruptions) else None,
        motif=" ; ".join(dict.fromkeys(i.motif for i in interruptions if i.motif)),
        parties=tuple(interruptions),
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
    touchees = [i for i in interruptions if lignes & set(i.lignes) and pendant(indispo, i)]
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
        if interruption is None or interruption.fin is None:
            continue
        if interruption.fin <= instant <= interruption.retour_compte:
            messages.append(
                f"Équipement n°{indispo.code_equipement} ({indispo.nom_station}) toujours "
                f"hors service après la fin annoncée de l'interruption "
                f"{interruption.de_lignes} : il sera compté comme une panne à partir du "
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
        couvrantes = [i for i in actives if lignes & set(i.lignes)]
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
) -> int:
    """Recalcule les collectes pendant lesquelles un épisode écarté, ou un ascenseur doublé
    d'un détour à pied (``detours`` dans ``stations.toml``), était en cours.

    Les autres collectes ne changent pas. Tout est recalculé depuis l'historique : relancer
    la commande donne le même résultat. Renvoie le nombre de collectes modifiées.
    """
    from .stations import SANS_ACCES

    modifiees = 0
    for collecte in historique.collectes:
        instant = collecte.horodatage
        actifs = [
            i
            for i in historique.indisponibilites
            if i.premiere_observation <= instant <= i.derniere_observation
        ]
        comptees, ecartees = separer(actifs, interruptions, lignes_de, instant)
        if not ecartees and not any(_a_un_detour(i, referentiel) for i in comptees):
            continue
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
    return modifiees


def _a_un_detour(indispo: Indisponibilite, referentiel: dict) -> bool:
    ref = referentiel.get(indispo.code_station)
    return bool(ref and indispo.est_ascenseur and indispo.code_equipement in ref.detours)

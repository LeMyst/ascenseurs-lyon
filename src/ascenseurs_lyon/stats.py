"""Statistiques sur l'historique : durées, reports de date, fiabilité des annonces."""

import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .historique import Historique, Indisponibilite

TYPES = {"ASCENSEUR": "Ascenseurs", "ESCALIER": "Escaliers mécaniques"}


@dataclass(slots=True)
class StatsType:
    libelle: str
    total: int = 0
    en_cours: int = 0
    terminees: int = 0
    duree_mediane: timedelta | None = None
    duree_moyenne: timedelta | None = None
    duree_max: timedelta | None = None


@dataclass(slots=True)
class StatsStation:
    code: int
    nom: str
    episodes: int
    duree_cumulee: timedelta


@dataclass(slots=True)
class Statistiques:
    debut_collecte: datetime | None
    nb_collectes: int
    total: int
    en_cours: int
    terminees: int
    par_type: list[StatsType]
    # reports de la date de remise en service
    avec_report: int
    pct_avec_report: float | None
    reports_total: int
    reports_max: int
    # dates de début modifiées alors que l'équipement restait en panne
    avec_debut_modifie: int
    debuts_modifies_total: int
    # fiabilité des annonces (épisodes terminés, suivis depuis le début)
    fiabilite_base: int
    fiabilite_dans_les_temps: int
    pct_dans_les_temps: float | None
    retard_median: timedelta | None
    # classements
    plus_longues: list[Indisponibilite] = field(default_factory=list)
    plus_reportees: list[Indisponibilite] = field(default_factory=list)
    stations_ascenseurs: list[StatsStation] = field(default_factory=list)
    causes: list[tuple[str, int]] = field(default_factory=list)


def _mediane(valeurs: list[timedelta]) -> timedelta | None:
    if not valeurs:
        return None
    return timedelta(seconds=statistics.median(v.total_seconds() for v in valeurs))


def _moyenne(valeurs: list[timedelta]) -> timedelta | None:
    if not valeurs:
        return None
    return timedelta(seconds=statistics.fmean(v.total_seconds() for v in valeurs))


def calculer(historique: Historique, maintenant: datetime, taille_top: int = 10) -> Statistiques:
    indispos = historique.indisponibilites
    terminees = [i for i in indispos if not i.en_cours]

    par_type = []
    for code, libelle in TYPES.items():
        du_type = [i for i in indispos if i.type_equipement == code]
        durees = [i.duree(maintenant) for i in du_type if not i.en_cours]
        par_type.append(
            StatsType(
                libelle=libelle,
                total=len(du_type),
                en_cours=sum(1 for i in du_type if i.en_cours),
                terminees=len(durees),
                duree_mediane=_mediane(durees),
                duree_moyenne=_moyenne(durees),
                duree_max=max(durees, default=None),
            )
        )

    avec_previsions = [i for i in indispos if i.fin_prevue_initiale is not None]
    avec_report = [i for i in avec_previsions if i.nb_reports > 0]

    # Fiabilité : uniquement les épisodes terminés dont on a vu la première annonce.
    base_fiabilite = [
        i for i in terminees if i.suivi_complet and i.retard_sur_annonce_initiale is not None
    ]
    dans_les_temps = [i for i in base_fiabilite if i.retard_sur_annonce_initiale <= timedelta(0)]
    retards = [i.retard_sur_annonce_initiale for i in base_fiabilite]

    stations: dict[int, StatsStation] = {}
    for indispo in indispos:
        if not indispo.est_ascenseur:
            continue
        stat = stations.setdefault(
            indispo.code_station,
            StatsStation(indispo.code_station, indispo.nom_station, 0, timedelta(0)),
        )
        stat.episodes += 1
        stat.duree_cumulee += indispo.duree(maintenant)

    causes = Counter(i.cause or "Non précisée" for i in indispos)

    return Statistiques(
        debut_collecte=historique.collectes[0].horodatage if historique.collectes else None,
        nb_collectes=len(historique.collectes),
        total=len(indispos),
        en_cours=len(indispos) - len(terminees),
        terminees=len(terminees),
        par_type=par_type,
        avec_report=len(avec_report),
        pct_avec_report=(
            100 * len(avec_report) / len(avec_previsions) if avec_previsions else None
        ),
        reports_total=sum(i.nb_reports for i in indispos),
        reports_max=max((i.nb_reports for i in indispos), default=0),
        avec_debut_modifie=sum(1 for i in indispos if i.nb_debuts_modifies),
        debuts_modifies_total=sum(i.nb_debuts_modifies for i in indispos),
        fiabilite_base=len(base_fiabilite),
        fiabilite_dans_les_temps=len(dans_les_temps),
        pct_dans_les_temps=(
            100 * len(dans_les_temps) / len(base_fiabilite) if base_fiabilite else None
        ),
        retard_median=_mediane(retards),
        plus_longues=sorted(indispos, key=lambda i: i.duree(maintenant), reverse=True)[:taille_top],
        plus_reportees=sorted(
            (i for i in indispos if i.nb_reports > 0 or i.nb_debuts_modifies > 0),
            key=lambda i: (
                i.nb_reports,
                i.decalage_total or timedelta(0),
                i.nb_debuts_modifies,
            ),
            reverse=True,
        )[:taille_top],
        stations_ascenseurs=sorted(stations.values(), key=lambda s: s.duree_cumulee, reverse=True)[
            :taille_top
        ],
        causes=causes.most_common(),
    )

"""Arrêts de ligne détectés dans le flux des ascenseurs : les fermetures en bloc.

Quand une ligne ne circule pas (grève, incident, fermeture anticipée pour travaux),
l'exploitant ferme d'un coup ses ascenseurs et escaliers mécaniques. Ils apparaissent dans le
flux à la même collecte, avec la cause « Panne », la même date de début et **la même date de
remise en service** (10 h pour toute la ligne B lors de la grève du 05/12/2026). Un jour
normal, une collecte ne fait apparaître que quelques équipements d'une ligne, à des dates
différentes.

Une **grappe** est le plus grand groupe d'équipements d'une ligne apparus à la même collecte
avec les mêmes dates annoncées. Au-delà de ``seuil`` (15 pour une ligne de métro, 4 pour un
funiculaire), la ligne est considérée comme arrêtée :

- début : la collecte où la grappe apparaît ;
- fin : quand la moitié de la grappe a disparu du flux. On retient la collecte suivante, au
  plus une demi-heure après la dernière où la grappe était là (pas de collecte la nuit) ;
- stations : celles de la grappe (« tronçon »), ou toute la ligne si toutes sont touchées.

Les équipements de correspondance comptent pour chacune de leurs lignes. Une ligne dont la
grappe ne contient que des équipements partagés avec une autre ligne arrêtée (Hôtel de Ville,
A et C) n'est pas retenue, et la reprise se date sur les équipements propres à la ligne
(Vieux Lyon, D, F1 et F2 : les funiculaires reprennent avant le métro).

Le calcul est refait à chaque lecture à partir de l'historique : rien n'est enregistré.
"""

from collections import Counter
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta

from .historique import Historique, Indisponibilite
from .interruptions import DETECTEE, Interruption

#: Taille de grappe au-delà de laquelle une ligne est considérée comme arrêtée.
SEUIL_MAX = 15
SEUIL_MIN = 4
#: Délai entre deux collectes : fin d'un arrêt quand la collecte suivante est le lendemain.
PAS_COLLECTE = timedelta(minutes=30)

LignesDe = Callable[[Indisponibilite], list[str]]


def seuil(nb_equipements_connus: int) -> int:
    """Taille de grappe qui signale un arrêt, selon le nombre d'équipements connus de la ligne :
    15 pour une ligne de métro, 4 pour un funiculaire."""
    return min(SEUIL_MAX, max(SEUIL_MIN, nb_equipements_connus // 4))


def _cle(indispo: Indisponibilite) -> tuple:
    """Dates annoncées à la première observation : identiques dans une fermeture en bloc."""
    debut = indispo.debuts[0].debut if indispo.debuts else indispo.debut_indispo
    fin = indispo.previsions[0].fin_prevue if indispo.previsions else None
    return debut, fin


def _present(indispo: Indisponibilite, instant: datetime) -> bool:
    return indispo.premiere_observation <= instant <= indispo.derniere_observation


def detecter(
    historique: Historique,
    lignes_de: LignesDe,
    ignorees: Iterable[tuple[str, datetime]] = (),
) -> list[Interruption]:
    """Arrêts de ligne déduits des fermetures en bloc, du plus ancien au plus récent.

    ``ignorees`` : couples (ligne, début) à ne pas retenir (``detections_ignorees`` dans
    ``stations.toml``).
    """
    ignorees = set(ignorees)
    episodes = historique.indisponibilites
    lignes = {id(i): [ligne for ligne in lignes_de(i) if ligne != "?"] for i in episodes}
    connus: dict[str, set[int]] = {}
    stations_ligne: dict[str, set[int]] = {}
    nouveaux: dict[datetime, list[Indisponibilite]] = {}
    instants: set[datetime] = {c.horodatage for c in historique.collectes}
    for indispo in episodes:
        for ligne in lignes[id(indispo)]:
            connus.setdefault(ligne, set()).add(indispo.code_equipement)
            stations_ligne.setdefault(ligne, set()).add(indispo.code_station)
        nouveaux.setdefault(indispo.premiere_observation, []).append(indispo)
        instants.update((indispo.premiere_observation, indispo.derniere_observation))
        if indispo.fin_constatee is not None:
            instants.add(indispo.fin_constatee)
    chronologie = sorted(instants)

    detectees: list[Interruption] = []
    fin_en_cours: dict[str, datetime | None] = {}  # ligne -> fin du dernier arrêt détecté
    for rang, instant in enumerate(chronologie):
        apparus = nouveaux.get(instant)
        if not apparus or rang == 0:
            continue  # à la première collecte, tout équipement en panne paraît nouveau
        membres: dict[str, list[Indisponibilite]] = {}
        for indispo in apparus:
            for ligne in lignes[id(indispo)]:
                membres.setdefault(ligne, []).append(indispo)
        grappes = {
            ligne: Counter(_cle(i) for i in groupe).most_common(1)[0]
            for ligne, groupe in membres.items()
        }
        arretees = {
            ligne
            for ligne, (_, taille) in grappes.items()
            if taille >= seuil(len(connus[ligne]))
            and not _deja_arretee(fin_en_cours, ligne, instant)
        }
        arretees = _sans_lignes_dependantes(arretees, membres, lignes)
        for ligne in sorted(arretees):
            cle = grappes[ligne][0]
            grappe = [i for i in membres[ligne] if _cle(i) == cle]
            propres = [i for i in grappe if set(lignes[id(i)]) & arretees == {ligne}] or grappe
            vu_jusqu_a, fin = _reprise(propres, chronologie, rang)
            fin_en_cours[ligne] = fin
            if (ligne, instant) in ignorees:
                continue  # les vagues suivantes du même arrêt sont ignorées avec lui
            touchees = {i.code_station for i in membres[ligne]}
            detectees.append(
                Interruption(
                    lignes=(ligne,),
                    debut=instant,
                    fin=fin,
                    stations=frozenset()
                    if touchees >= stations_ligne[ligne]
                    else frozenset(touchees),
                    origine=DETECTEE,
                    nb_equipements=len(membres[ligne]),
                    constate_jusqu_a=vu_jusqu_a,
                )
            )
    return detectees


def _deja_arretee(fin_en_cours: dict[str, datetime | None], ligne: str, instant: datetime) -> bool:
    """Une nouvelle vague de fermetures pendant un arrêt déjà détecté ne compte pas à part."""
    if ligne not in fin_en_cours:
        return False
    fin = fin_en_cours[ligne]
    return fin is None or instant < fin


def _sans_lignes_dependantes(
    arretees: set[str], membres: dict[str, list[Indisponibilite]], lignes: dict[int, list[str]]
) -> set[str]:
    """Retire une ligne dont toute la grappe sert aussi une ligne arrêtée « ancrée » (qui a
    des équipements propres) : à Hôtel de Ville, la grève de la ligne A ferme les
    ascenseurs A et C sans que la ligne C soit concernée."""

    def autres(indispo: Indisponibilite, ligne: str) -> set[str]:
        return set(lignes[id(indispo)]) & arretees - {ligne}

    ancrees = {ligne for ligne in arretees if any(not autres(i, ligne) for i in membres[ligne])}
    return {
        ligne
        for ligne in arretees
        if ligne in ancrees or not all(autres(i, ligne) & ancrees for i in membres[ligne])
    }


def _reprise(
    grappe: list[Indisponibilite], chronologie: list[datetime], rang: int
) -> tuple[datetime, datetime | None]:
    """Dernière collecte où au moins la moitié de la grappe était fermée, et fin de l'arrêt
    (``None`` s'il dure encore à la dernière collecte)."""
    dernier = rang
    for suivant in range(rang, len(chronologie)):
        presents = sum(1 for i in grappe if _present(i, chronologie[suivant]))
        if presents * 2 < len(grappe):
            break
        dernier = suivant
    vu_jusqu_a = chronologie[dernier]
    if dernier == len(chronologie) - 1:
        return vu_jusqu_a, None
    return vu_jusqu_a, min(chronologie[dernier + 1], vu_jusqu_a + PAS_COLLECTE)

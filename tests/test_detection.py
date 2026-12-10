"""Arrêts de ligne détectés dans le flux des ascenseurs (fermetures en bloc)."""

from datetime import timedelta

from ascenseurs_lyon.detection import detecter, seuil
from ascenseurs_lyon.historique import Historique, ajouter_collecte, appliquer_releve
from ascenseurs_lyon.interruptions import DETECTEE, separer
from ascenseurs_lyon.source import Alerte

from .conftest import heure

# Réseau fictif : code d'équipement -> lignes.
LIGNES: dict[int, list[str]] = {}


def _equipements(lignes, stations, par_station, premier_code):
    """Codes de ``par_station`` équipements dans chacune des ``stations``."""
    codes = {}
    for rang, station in enumerate(stations):
        for k in range(par_station):
            code = premier_code + rang * par_station + k
            LIGNES[code] = list(lignes)
            codes[code] = station
    return codes


# Ligne A : 10 stations, 6 équipements chacune (seuil de 15, comme une ligne de métro).
A = _equipements(["A"], range(1, 11), 6, 1000)
FOND = _equipements(["A"], [1], 1, 9000)  # en panne depuis septembre, toujours là
APRES = _equipements(["A"], [3], 1, 1100)  # tombé en panne après la grève
HOTEL_DE_VILLE = _equipements(["A", "C"], [20], 5, 2000)
C = _equipements(["C"], [30], 2, 3000)
# Ligne D : 15 stations, dont Vieux Lyon (45), commune avec les funiculaires.
D = _equipements(["D"], range(40, 55), 2, 4000)
HORS_TRONCON = _equipements(["D"], [41], 1, 4100)
DANS_TRONCON = _equipements(["D"], [50], 1, 4101)
VIEUX_LYON = _equipements(["D", "F1", "F2"], [45], 3, 4500)
F1 = _equipements(["F1"], [60, 61], 3, 6000)
F2 = _equipements(["F2"], [70, 71], 3, 7000)


def lignes_de(indispo):
    return LIGNES.get(indispo.code_equipement, ["?"])


def _alertes(codes, debut="2026-12-05T00:00", fin="2026-12-05T10:00"):
    return [
        Alerte(
            code_equipement=code,
            type_equipement="ASCENSEUR" if code % 2 else "ESCALIER",
            code_station=station,
            nom_station=f"Station {station}",
            equipement=f"accès {code}",
            cause="Panne",
            consequence=None,
            debut_indispo=heure(debut),
            fin_indispo=heure(fin) if fin else None,
            date_maj=None,
        )
        for code, station in codes.items()
    ]


FOND_ALERTES = _alertes(FOND, debut="2026-09-01T00:00", fin="2027-01-15T00:00")


def _toutes_les_30_min(premiere, derniere):
    instant, fin = heure(premiere), heure(derniere)
    while instant <= fin:
        yield instant
        instant += timedelta(minutes=30)


def _historique(etapes):
    """``etapes`` : (instant, alertes) dans l'ordre. L'équipement du fond est toujours là."""
    h = Historique()
    for instant, alertes in etapes:
        instant = heure(instant) if isinstance(instant, str) else instant
        appliquer_releve(h, FOND_ALERTES + alertes, instant)
        ajouter_collecte(h, instant, 0)
    return h


def _espaces(texte):
    return texte.replace("\xa0", " ")


def _sous(codes, stations):
    return {code: station for code, station in codes.items() if station in stations}


# --- seuil ------------------------------------------------------------------------------------
def test_seuil():
    assert seuil(80) == seuil(60) == 15  # ligne de métro
    assert seuil(20) == 5
    assert seuil(9) == seuil(3) == 4  # funiculaire


# --- grève d'une journée ----------------------------------------------------------------------
def _greve(ignorees=()):
    premiere_vague = {c: s for c, s in A.items() if (c - 1000) % 6 < 4}  # 40 équipements
    seconde_vague = {c: s for c, s in A.items() if c not in premiere_vague}  # 20
    etapes = [("2026-12-05T08:00", [])]
    etapes.append(("2026-12-05T08:30", _alertes(premiere_vague)))
    for instant in _toutes_les_30_min("2026-12-05T09:00", "2026-12-05T13:30"):
        # Seconde vague, à d'autres dates, pendant l'arrêt : elle ne compte pas à part.
        etapes.append(
            (instant, _alertes(premiere_vague) + _alertes(seconde_vague, fin="2026-12-05T12:00"))
        )
    etapes.append(("2026-12-05T14:00", []))
    # Vu pour la première fois après la reprise : une panne, même datée de minuit.
    etapes.append(("2026-12-05T14:30", _alertes(APRES)))
    return _historique(etapes)


def test_greve():
    h = _greve()
    (arret,) = detecter(h, lignes_de)
    assert arret.lignes == ("A",) and arret.origine == DETECTEE and arret.detectee
    assert arret.debut == heure("2026-12-05T08:30")
    assert arret.constate_jusqu_a == heure("2026-12-05T13:30")
    assert arret.fin == heure("2026-12-05T14:00")
    assert arret.stations == frozenset()  # toute la ligne
    assert arret.nb_equipements == 40 and arret.motif == ""
    assert _espaces(arret.libelle(heure("2026-12-05T15:00"))) == (
        "Arrêt de la ligne A constaté le samedi 5 décembre 2026, de 8 h 30 à 13 h 30"
    )
    assert _espaces(arret.libelle(heure("2026-12-05T10:00"))) == (
        "Arrêt de la ligne A constaté depuis le samedi 5 décembre 2026 à 8 h 30"
    )

    comptees, ecartees = separer(h.indisponibilites, [arret], lignes_de, heure("2026-12-05T15:00"))
    assert len(ecartees) == 60  # les deux vagues
    # La panne de septembre et celle vue après la reprise restent comptées.
    assert sorted(i.code_equipement for i in comptees) == [1100, 9000]


def test_detection_ignoree():
    assert detecter(_greve(), lignes_de, {("A", heure("2026-12-05T08:30"))}) == []


def test_premiere_collecte():
    # À la première collecte, tous les équipements en panne paraissent nouveaux.
    h = _historique([("2026-12-05T08:00", _alertes(A)), ("2026-12-05T08:30", _alertes(A))])
    assert detecter(h, lignes_de) == []


def test_pannes_ordinaires():
    # Ligne connue (61 équipements, seuil de 15) : 6 pannes datées pareil ne font pas un arrêt.
    h = _historique(
        [
            ("2026-11-20T08:00", _alertes(A, debut="2026-11-01T00:00")),
            ("2026-11-20T08:30", []),
            ("2026-11-21T08:00", _alertes(_sous(A, {1}), fin=None)),
        ]
    )
    assert detecter(h, lignes_de) == []


def test_arret_en_cours():
    etapes = [("2026-12-08T08:00", [])]
    etapes += [(t, _alertes(A)) for t in _toutes_les_30_min("2026-12-08T08:30", "2026-12-08T10:00")]
    (arret,) = detecter(_historique(etapes), lignes_de)
    assert arret.fin is None and arret.active(heure("2026-12-08T23:00"))
    assert arret.constate_jusqu_a == heure("2026-12-08T10:00")


# --- correspondances --------------------------------------------------------------------------
def test_correspondance_ligne_arretee_seule():
    """Hôtel de Ville : la grève de la ligne A ferme les ascenseurs A et C, pas la ligne C."""
    greve = _alertes(A) + _alertes(HOTEL_DE_VILLE)
    etapes = [("2026-12-05T08:00", _alertes(C, debut="2026-11-05T00:00", fin=None))]
    etapes += [
        (t, greve + _alertes(C, debut="2026-11-05T00:00", fin=None))
        for t in _toutes_les_30_min("2026-12-05T08:30", "2026-12-05T10:00")
    ]
    assert seuil(7) == 4 and len(HOTEL_DE_VILLE) == 5  # la grappe C passerait le seuil
    (arret,) = detecter(_historique(etapes), lignes_de)
    assert arret.lignes == ("A",) and arret.nb_equipements == 65


def test_correspondance_reprises_differentes():
    """Vieux Lyon : les funiculaires reprennent avant le métro, dont la fermeture dure."""
    metro = _alertes(D) + _alertes(VIEUX_LYON) + _alertes(F2)
    etapes = [("2026-12-08T08:00", [])]
    etapes += [
        (t, metro + _alertes(F1))
        for t in _toutes_les_30_min("2026-12-08T08:30", "2026-12-08T13:30")
    ]
    etapes += [(t, metro) for t in _toutes_les_30_min("2026-12-08T14:00", "2026-12-08T17:00")]
    etapes.append(("2026-12-08T17:30", []))
    arrets = {i.lignes[0]: i for i in detecter(_historique(etapes), lignes_de)}
    assert set(arrets) == {"D", "F1", "F2"}
    assert arrets["F1"].fin == heure("2026-12-08T14:00")
    assert arrets["F2"].fin == arrets["D"].fin == heure("2026-12-08T17:30")
    assert all(i.stations == frozenset() for i in arrets.values())


# --- tronçon, fin de nuit ---------------------------------------------------------------------
def test_troncon_et_fin_de_nuit():
    """Ligne D le soir du 01/12 : fermée de Bellecour à Gare de Vénissieux (10 stations)."""
    nord = _sous(D, range(40, 45))  # pannes déjà connues, hors du tronçon
    troncon = _sous(D, range(45, 55))
    connues = _alertes(nord, debut="2026-11-15T00:00", fin=None)
    fermees = _alertes(troncon, debut="2026-12-01T00:00", fin="2026-12-02T05:00")
    etapes = [("2026-12-01T21:30", connues)]
    etapes.append(("2026-12-01T22:00", connues + fermees))
    hors_troncon = _alertes(HORS_TRONCON, debut="2026-12-01T00:00", fin=None)
    dans_troncon = _alertes(DANS_TRONCON, debut="2026-12-01T00:00", fin=None)
    for t in _toutes_les_30_min("2026-12-01T22:30", "2026-12-01T23:30"):
        etapes.append((t, connues + fermees + hors_troncon + dans_troncon))
    etapes.append(("2026-12-02T08:00", connues + hors_troncon))
    h = _historique(etapes)

    (arret,) = detecter(h, lignes_de)
    assert arret.debut == heure("2026-12-01T22:00")
    assert arret.constate_jusqu_a == heure("2026-12-01T23:30")
    assert arret.fin == heure("2026-12-02T00:00")  # pas de collecte la nuit
    assert arret.stations == frozenset(range(45, 55))
    assert _espaces(arret.libelle(heure("2026-12-02T10:00"))) == (
        "Arrêt de la ligne D constaté le mardi 1er décembre 2026, de 22 h 00 à 23 h 30, "
        "sur 10 stations"
    )

    comptees, ecartees = separer(h.indisponibilites, [arret], lignes_de, heure("2026-12-02T10:00"))
    assert {i.code_equipement for i, _ in ecartees} == set(troncon) | {4101}
    # Hors du tronçon, une fermeture pendant l'arrêt reste une panne.
    assert 4100 in {i.code_equipement for i in comptees}

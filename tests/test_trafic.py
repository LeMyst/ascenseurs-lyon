"""Alertes trafic de l'exploitant : lignes arrêtées annoncées."""

import json
import shutil
from dataclasses import replace

import pytest

from ascenseurs_lyon import trafic
from ascenseurs_lyon.__main__ import _messages_fermetures, main
from ascenseurs_lyon.interruptions import ANNONCEE, DETECTEE, Interruption, fusionner
from ascenseurs_lyon.source import ErreurSource
from ascenseurs_lyon.stations import charger_lignes, charger_referentiel

from .conftest import FIXTURES, RACINE, heure

#: Extrait du relevé du 10/12/2026 à 16 h 30 : lignes C, D, T5, T7 (deux alertes) et bus 217.
EXTRAIT = FIXTURES / "alertes_trafic_extrait.json"
RELEVE = heure("2026-12-10T16:30")
LIGNES = set(charger_lignes(RACINE / "data" / "stations.toml"))
#: Relevé du 11/12/2026 à 21 h : station Debourg fermée (manifestation), tronçons de T1 et T6.
FERMETURE = FIXTURES / "alertes_trafic_fermeture.json"
SOIR = heure("2026-12-11T21:00")
REFERENTIEL = charger_referentiel(RACINE / "data" / "stations.toml")


@pytest.fixture
def alertes():
    alertes = []
    assert trafic.appliquer(alertes, trafic.lire_fichier(EXTRAIT), RELEVE, LIGNES) == 5
    return alertes


def _alerte(alertes, ligne, mot):
    (alerte,) = [a for a in alertes if a.ligne == ligne and mot in a.titre]
    return alerte


# --- relevé -----------------------------------------------------------------------------------
def test_lecture(alertes, tmp_path):
    assert {a.ligne for a in alertes} == {"C", "D", "T5", "T7"}  # pas le bus 217
    c = _alerte(alertes, "C", "Travaux")
    assert c.debut == heure("2026-11-05T16:35") and c.fin == heure("2027-03-31T01:30")
    assert c.cause == "travaux sur les voies" and c.typeobjet == "line"
    assert c.premiere_observation == c.derniere_observation == RELEVE

    # Liste seule, relevé vide, JSON illisible.
    valeurs = json.loads(EXTRAIT.read_text(encoding="utf-8"))["values"]
    (tmp_path / "liste.json").write_text(json.dumps(valeurs), encoding="utf-8")
    assert len(trafic.lire_fichier(tmp_path / "liste.json")) == 6
    for contenu in ('{"values": []}', "{pas du json", '{"detail": "refusé"}'):
        (tmp_path / "mauvais.json").write_text(contenu, encoding="utf-8")
        with pytest.raises(ErreurSource):
            trafic.lire_fichier(tmp_path / "mauvais.json")


def test_historisation(alertes, tmp_path):
    releve = trafic.lire_fichier(EXTRAIT)
    assert trafic.appliquer(alertes, releve, heure("2026-12-10T17:00"), LIGNES) == 0
    assert all(a.derniere_observation == heure("2026-12-10T17:00") for a in alertes)

    # La reprise de la ligne C est repoussée, l'alerte T7 du soir disparaît.
    plus_tard = heure("2026-12-10T17:30")
    suite = [
        {**v, "fin": "2027-04-30 01:30:00"} if v["ligne_cli"] == "C" else v
        for v in releve
        if not v["titre"].startswith("Ne circulera pas")
    ]
    assert trafic.appliquer(alertes, suite, plus_tard, LIGNES) == 0
    c = _alerte(alertes, "C", "Travaux")
    assert [p.fin_prevue for p in c.fins] == [heure("2027-03-31T01:30"), heure("2027-04-30T01:30")]
    t7 = _alerte(alertes, "T7", "Ne circulera pas")
    assert t7.disparue_le == plus_tard and t7.fin_effective == plus_tard

    # Réapparue : de nouveau en cours.
    trafic.appliquer(alertes, releve, heure("2026-12-10T18:00"), LIGNES)
    assert t7.disparue_le is None and t7.fin_effective == heure("2026-12-11T01:30")

    trafic.enregistrer(alertes, tmp_path)
    contenu = json.loads((tmp_path / trafic.FICHIER_TRAFIC).read_text(encoding="utf-8"))
    assert "Licence Mobilités" in contenu["description"]
    relues = trafic.charger(tmp_path)
    assert [a.en_dict() for a in relues] == [a.en_dict() for a in alertes]
    assert trafic.charger(tmp_path / "absent") == []


# --- interprétation ---------------------------------------------------------------------------
def test_arret_complet(alertes):
    assert trafic.est_arret_complet(_alerte(alertes, "C", "Travaux"))
    assert trafic.est_arret_complet(_alerte(alertes, "T7", "Ne circulera pas"))
    # D : « circule uniquement de Gare de Vaise à Vieux-Lyon », les lundis et mardis soir.
    assert not trafic.est_arret_complet(_alerte(alertes, "D", "modernisation"))
    assert not trafic.est_arret_complet(_alerte(alertes, "T5", "Ev"))  # ligne renforcée
    assert not trafic.est_arret_complet(_alerte(alertes, "T7", "Arena"))


def test_motif_neutre(alertes):
    assert trafic.motif_neutre("match Groupama Stadium") == "Événement"
    assert trafic.motif_neutre("événement") == "Événement"
    assert trafic.motif_neutre("travaux sur les voies") == "Travaux"
    assert trafic.motif_neutre("mouvement social localisé") == "Mouvement social"
    assert trafic.motif_neutre("Grève") == "Mouvement social"
    assert trafic.motif_neutre("") == trafic.motif_neutre("autre") == "Perturbation"
    # Seuls des motifs d'une liste fermée sont affichés, jamais la cause de l'alerte.
    affiches = {trafic.motif_neutre(a.cause) for a in alertes}
    assert affiches == {"Travaux", "Événement"}


def test_interruptions_annoncees(alertes):
    c, t7 = trafic.interruptions(alertes)
    assert c.lignes == ("C",) and c.origine == ANNONCEE and c.motif == "Travaux"
    assert c.debut == heure("2026-11-05T16:35") and c.fin == heure("2027-03-31T01:30")
    assert t7.lignes == ("T7",) and t7.motif == "Événement"
    assert t7.fin == heure("2026-12-11T01:30")


def test_motif_d_un_arret_detecte(alertes):
    """Les fermetures en bloc de la ligne D, le soir du 01/12, prennent le motif de l'alerte
    sur les travaux de modernisation, qui ne dit pas que la ligne est arrêtée."""
    detectee = Interruption(
        ("D",),
        heure("2026-12-01T22:00"),
        heure("2026-12-02T00:00"),
        stations=frozenset(range(10)),
        origine=DETECTEE,
        nb_equipements=21,
    )
    hors_periode = Interruption(
        ("D",), heure("2026-11-20T22:00"), heure("2026-11-21T00:00"), origine=DETECTEE
    )
    autre_ligne = Interruption(
        ("B",), heure("2026-12-01T22:00"), heure("2026-12-02T00:00"), origine=DETECTEE
    )
    motivees = trafic.motiver([detectee, hors_periode, autre_ligne], alertes)
    assert [i.motif for i in motivees] == ["Travaux", "", ""]
    assert motivees[0].stations == detectee.stations


@pytest.fixture
def fermetures():
    alertes = []
    assert trafic.appliquer(alertes, trafic.lire_fichier(FERMETURE), SOIR, LIGNES) == 3
    return alertes


def _espaces(texte):
    return texte.replace("\xa0", " ")


def test_fermeture_de_station(fermetures):
    debourg = _alerte(fermetures, "B", "Debourg")
    assert trafic.annonce_fermeture(debourg) and not trafic.est_arret_complet(debourg)
    assert trafic.stations_fermees(debourg, REFERENTIEL) == {47}
    # T1 et T6 : « circule uniquement de… à… » ; le tronçon fermé n'est que dans la suite.
    for ligne in ("T1", "T6"):
        (alerte,) = [a for a in fermetures if a.ligne == ligne]
        assert not trafic.annonce_fermeture(alerte) and not trafic.est_arret_complet(alerte)

    assert trafic.interruptions(fermetures) == []  # sans référentiel, pas de station
    (fermeture,) = trafic.interruptions(fermetures, REFERENTIEL)
    assert fermeture.lignes == ("B",) and fermeture.stations == {47}
    assert fermeture.noms_stations == ("Debourg",) and fermeture.fermeture
    assert fermeture.origine == ANNONCEE and fermeture.motif == "Manifestation"
    assert fermeture.debut == heure("2026-12-11T20:34")
    assert fermeture.fin == heure("2026-12-11T22:30")
    assert fermeture.designation == "la fermeture de la station Debourg"
    assert _espaces(fermeture.libelle(SOIR)) == (
        "Station Debourg non desservie par la ligne B depuis le vendredi 11 décembre 2026 à "
        "20 h 34, jusqu'au vendredi 11 décembre 2026 à 22 h 30 selon l'annonce actuelle"
    )
    assert _espaces(fermeture.libelle(heure("2026-12-11T23:00"))) == (
        "Station Debourg non desservie par la ligne B le vendredi 11 décembre 2026, "
        "de 20 h 34 à 22 h 30"
    )


@pytest.mark.parametrize(
    ("titre", "message", "station"),
    [
        ("Station Jean Macé fermée", "Une manifestation est en cours.", 45),
        ("Arrêt", "Les métros ne s'arrêtent pas à la station Place Jean Jaurès.", 46),
        ("Perturbation", "La station Charpennes n'est plus desservie dans les 2 sens.", 21),
        ("Fermeture", "La station Debourg n'est pas desservie entre 20 h et 22 h.", 47),
        ("Fermeture", "La station Debourg est fermée jusqu'à nouvel ordre.", 47),
        # Un seul sens, un tronçon, un accès : la station reste desservie, ou on ne sait pas
        # lesquelles le sont.
        ("Fermeture", "La station Debourg n'est plus desservie direction Charpennes.", None),
        ("Fermeture", "Les stations de Debourg à Stade de Gerland ne sont plus desservies.", None),
        ("Fermeture", "Station fermée entre Jean Macé et Stade de Gerland.", None),
        ("Accès fermé", "L'accès avenue Jean Jaurès de la station Debourg est fermé.", None),
        ("Station fermée", "La station Vieux Port n'est plus desservie.", None),  # inconnue
        ("La ligne B ne circule pas", "Station Debourg fermée.", None),  # toute la ligne
    ],
)
def test_lecture_des_fermetures(fermetures, titre, message, station):
    alerte = replace(_alerte(fermetures, "B", "Debourg"), titre=titre, message=message)
    attendu = frozenset() if station is None else frozenset({station})
    assert trafic.stations_fermees(alerte, REFERENTIEL) == attendu


def test_message_de_collecte(fermetures):
    (message,) = _messages_fermetures(fermetures, REFERENTIEL, SOIR)
    assert message.startswith("Fermeture de station annoncée : Debourg, ligne B (manifestation).")
    assert _messages_fermetures(fermetures, REFERENTIEL, heure("2026-12-11T21:30")) == []

    debourg = _alerte(fermetures, "B", "Debourg")
    debourg.message = "Les stations de Debourg à Stade de Gerland ne sont plus desservies."
    debourg.titre = "Stations non desservies"
    (message,) = _messages_fermetures(fermetures, REFERENTIEL, SOIR)
    assert "mais pas reconnue : « Stations non desservies »" in message
    assert "stations = [...]" in message


def test_priorites(alertes):
    declaree = Interruption(("C",), heure("2026-11-05T16:35"), heure("2027-03-31T00:00"), "Travaux")
    annoncees = trafic.interruptions(alertes)
    detectees = [
        Interruption(("C",), heure("2026-11-28T15:55"), None, origine=DETECTEE),
        Interruption(("T7",), heure("2026-12-10T19:00"), None, origine=DETECTEE),
        Interruption(
            ("B",), heure("2026-12-07T12:00"), heure("2026-12-07T13:00"), origine=DETECTEE
        ),
    ]
    retenues = fusionner([declaree], annoncees, detectees)
    assert retenues == [declaree, annoncees[1], detectees[2]]


# --- collecte ---------------------------------------------------------------------------------
def test_collecte(tmp_path, capsys):
    shutil.copy(RACINE / "data" / "stations.toml", tmp_path / "stations.toml")
    commun = ["--donnees", str(tmp_path), "--maintenant", "2026-12-10T16:30"]
    fichier = ["--fichier", str(FIXTURES / "releve_2026-11-28.csv"), "--sans-arrets"]

    # Sans --fichier-trafic, une collecte depuis un fichier ne relève pas les alertes.
    assert main([*commun, "collecter", *fichier]) == 0
    assert not (tmp_path / trafic.FICHIER_TRAFIC).exists()

    assert (
        main(
            [
                *commun[:-1],
                "2026-12-10T17:00",
                "collecter",
                *fichier,
                "--fichier-trafic",
                str(EXTRAIT),
            ]
        )
        == 0
    )
    assert "5 nouvelle(s) alerte(s) trafic." in capsys.readouterr().out
    assert len(trafic.charger(tmp_path)) == 5

    # Un relevé illisible n'empêche pas la collecte et garde les alertes connues.
    (tmp_path / "refus.json").write_text('{"detail": "refusé"}', encoding="utf-8")
    argv = [*commun[:-1], "2026-12-10T17:30", "collecter", *fichier]
    assert main([*argv, "--fichier-trafic", str(tmp_path / "refus.json")]) == 0
    assert "Alertes trafic indisponibles" in capsys.readouterr().out
    assert all(a.disparue_le is None for a in trafic.charger(tmp_path))

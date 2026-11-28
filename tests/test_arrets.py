"""Lignes des stations absentes du référentiel, d'après le jeu des points d'arrêt."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from ascenseurs_lyon import arrets
from ascenseurs_lyon.__main__ import main
from ascenseurs_lyon.stations import StationRef, charger_lignes, charger_referentiel

from .conftest import FIXTURES, RACINE, heure

EXTRAIT = FIXTURES / "arrets_extrait.json"
STATIONS = RACINE / "data" / "stations.toml"


@pytest.fixture
def index():
    points = json.loads(EXTRAIT.read_text(encoding="utf-8"))["values"]
    return arrets.index_lignes(points, set(charger_lignes(STATIONS)))


@pytest.mark.parametrize(
    ("nom", "attendu"),
    [
        ("Valmy", ["D"]),  # « Valmy - Place Ferber » (bus) n'est pas retenu
        ("République Villeurbanne", ["A"]),
        ("Flachet", ["A"]),  # « Flachet - Alain Gilles »
        ("Vieux Lyon", ["D", "F1", "F2"]),  # « Vieux Lyon Cat. St-Jean »
        ("Gratte Ciel", ["A"]),  # le T6 dessert un arrêt du même nom
        ("Jean Macé", ["B"]),  # idem pour le T2
        ("Debourg", ["B"]),
        ("IUT Feyssine", ["T1", "T4"]),  # station de tramway seulement
        ("Parilly", ["D"]),  # la ligne T36 n'est pas déclarée dans stations.toml
        ("Station imaginaire", []),
        ("", []),
    ],
)
def test_rapprochement_par_le_nom(index, nom, attendu):
    assert arrets.rapprocher(nom, index) == attendu


def test_lignes_non_declarees_ignorees(index):
    toutes = set().union(*index.values())
    assert "RX" not in toutes and "T36" not in toutes
    assert toutes <= set(charger_lignes(STATIONS))


def test_fichier_genere_relisible(tmp_path):
    assert arrets.charger(tmp_path) == {}
    stations = {83: arrets.StationAuto("Valmy", ["D"], "2026-11-28T23:01+01:00")}
    arrets.enregistrer(stations, tmp_path)
    assert arrets.charger(tmp_path) == stations
    contenu = json.loads((tmp_path / arrets.FICHIER_AUTO).read_text(encoding="utf-8"))
    assert contenu["licence"] == arrets.URL_LICENCE_OUVERTE


def test_referentiel_manuel_prioritaire():
    manuel = {
        58: StationRef(58, "Hénon", ["C"]),
        82: StationRef(82, "Gorge de Loup", [], quais={"direction Gare de Vaise": [[821]]}),
    }
    auto = {
        58: arrets.StationAuto("Hénon", ["Z"], ""),
        82: arrets.StationAuto("Gorge de Loup", ["D"], ""),
        83: arrets.StationAuto("Valmy", ["D"], ""),
        99: arrets.StationAuto("Sans ligne", [], ""),
    }
    complet = arrets.completer_referentiel(manuel, auto)
    assert complet[58].lignes == ["C"]
    assert complet[82].lignes == ["D"] and complet[82].quais == manuel[82].quais
    assert (complet[83].nom, complet[83].lignes) == ("Valmy", ["D"])
    assert 99 not in complet
    assert 83 not in manuel  # le référentiel manuel n'est pas modifié


# --- collecte de bout en bout, avec un faux serveur -------------------------------------------
class _Gestionnaire(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requetes += 1
        if self.server.en_panne:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(EXTRAIT.read_bytes())

    def log_message(self, *args):
        pass


@pytest.fixture
def serveur():
    httpd = HTTPServer(("127.0.0.1", 0), _Gestionnaire)
    httpd.requetes, httpd.en_panne = 0, False
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()


@pytest.fixture
def donnees(tmp_path):
    """Dossier de données dont le référentiel ne connaît que deux stations."""
    lignes = STATIONS.read_text(encoding="utf-8").split("# --- Stations")[0]
    stations = '[stations.58]\nnom = "Hénon"\nlignes = ["C"]\n\n[stations.47]\nnom = "Debourg"\n'
    (tmp_path / "stations.toml").write_text(lignes + stations, encoding="utf-8")
    return tmp_path


def _collecter(donnees: Path, serveur, *options, maintenant="2026-11-28T18:00"):
    url = f"http://127.0.0.1:{serveur.server_address[1]}/all.json"
    return main(
        ["--donnees", str(donnees), "--maintenant", maintenant]
        + ["collecter", "--fichier", str(FIXTURES / "releve_2026-11-28.csv")]
        + ["--url-arrets", url, *options]
    )


def test_collecte_complete_les_lignes(donnees, serveur, capsys):
    assert _collecter(donnees, serveur) == 0
    auto = arrets.charger(donnees)
    assert auto[18] == arrets.StationAuto("Flachet", ["A"], "2026-11-28T18:00+01:00")
    assert auto[47].lignes == ["B"]  # décrite dans stations.toml, mais sans lignes
    assert 58 not in auto  # décrite avec ses lignes : rien à chercher
    assert 26 not in auto  # Bellecour est absente de l'extrait
    sortie = capsys.readouterr().out
    assert "Lignes trouvées pour la station 18 (Flachet) : A" in sortie
    assert "Aucun point d'arrêt trouvé pour la station 26 (Bellecour)" in sortie

    complet = arrets.completer_referentiel(charger_referentiel(donnees / "stations.toml"), auto)
    assert complet[47].nom == "Debourg" and complet[47].lignes == ["B"]


def test_stations_deja_trouvees_non_recherchees(donnees, serveur):
    _collecter(donnees, serveur)
    premier = arrets.charger(donnees)
    serveur.requetes = 0
    assert _collecter(donnees, serveur, maintenant="2026-11-28T23:00") == 0
    assert serveur.requetes == 1  # seulement pour les stations encore introuvables
    assert arrets.charger(donnees) == premier


def test_station_decrite_ensuite_retiree_du_fichier(donnees, serveur):
    _collecter(donnees, serveur)
    assert 18 in arrets.charger(donnees)
    with (donnees / "stations.toml").open("a", encoding="utf-8") as fichier:
        fichier.write('\n[stations.18]\nnom = "Flachet"\nlignes = ["A"]\n')
    assert _collecter(donnees, serveur, "--sans-arrets", maintenant="2026-11-28T23:00") == 0
    assert 18 not in arrets.charger(donnees)


def test_points_d_arret_indisponibles(donnees, serveur, capsys):
    serveur.en_panne = True
    assert _collecter(donnees, serveur) == 0  # la collecte n'échoue pas
    assert arrets.charger(donnees) == {}
    assert "Points d'arrêt indisponibles" in capsys.readouterr().out
    assert (donnees / "indisponibilites.json").exists()


def test_sans_arrets(donnees, serveur):
    _collecter(donnees, serveur, "--sans-arrets")
    assert serveur.requetes == 0
    assert not (donnees / arrets.FICHIER_AUTO).exists()


def test_horodatage_du_rapprochement(index):
    trouvees = arrets.completer({83: "Valmy", 1: "Inconnue"}, index, heure("2026-11-28T18:00"))
    assert list(trouvees) == [83]
    assert trouvees[83].maj == "2026-11-28T18:00+01:00"

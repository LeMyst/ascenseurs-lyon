"""Téléchargement via un faux serveur imitant l'API data.grandlyon.com (Basic Auth, pagination)."""

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

import pytest

from ascenseurs_lyon import source
from ascenseurs_lyon.__main__ import CODE_FLUX_INJOIGNABLE, main
from ascenseurs_lyon.source import ErreurReseau, ErreurSource, telecharger

ATTENDU = "Basic " + base64.b64encode(b"compte:secret").decode()


def _ligne(code):
    return {
        "code_equipement": code,
        "type_equipement": "ASCENSEUR",
        "code_station": 58,
        "nom_station": "Hénon",
        "equipement": "direction Cuire",
        "cause": "Panne",
        "consequence": ".",
        "debut_indispo": "2026-11-28 00:00:00",
        "fin_indispo": "2026-12-01 18:00:00",
        "date_maj": "2026-11-28 15:54:00",
    }


class _Gestionnaire(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Authorization") != ATTENDU:
            self.send_response(401)
            self.end_headers()
            return
        port = self.server.server_address[1]
        if "start=2" in self.path:
            corps = {"values": [_ligne(582)], "next": None}
        else:
            suivant = f"http://127.0.0.1:{port}/all.json?start=2"
            corps = {"values": [_ligne(581)], "next": suivant}
        donnees = json.dumps(corps).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(donnees)

    def log_message(self, *args):
        pass


@pytest.fixture
def serveur():
    httpd = HTTPServer(("127.0.0.1", 0), _Gestionnaire)
    fil = threading.Thread(target=httpd.serve_forever, daemon=True)
    fil.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/all.json"
    httpd.shutdown()


def test_telechargement_avec_pagination(serveur):
    alertes = telecharger("compte", "secret", url=serveur, tentatives=1)
    assert [a.code_equipement for a in alertes] == [581, 582]
    assert alertes[0].consequence is None


def test_mauvais_mot_de_passe(serveur):
    with pytest.raises(ErreurSource, match="plateforme") as erreur:
        telecharger("compte", "faux", url=serveur, tentatives=1)
    # Pas d'erreur réseau : relancer la collecte ailleurs ne servirait à rien.
    assert not isinstance(erreur.value, ErreurReseau)


# --- serveur lent ou en erreur : nouvelles tentatives ---------------------------------------
class _GestionnaireInstable(BaseHTTPRequestHandler):
    """Répond avec les codes de ``server.statuts`` (le dernier se répète), après ``attente``."""

    def do_GET(self):
        time.sleep(self.server.attente)
        statuts = self.server.statuts
        statut = statuts.pop(0) if len(statuts) > 1 else statuts[0]
        self.send_response(statut)
        self.end_headers()
        if statut == 200:
            self.wfile.write(json.dumps({"values": [_ligne(581)], "next": None}).encode())

    def log_message(self, *args):
        pass


class _ServeurInstable(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # client parti avant la réponse (délai dépassé)


@pytest.fixture
def instable(monkeypatch):
    """Serveur réglable ; les pauses entre deux tentatives sont supprimées."""
    monkeypatch.setattr(source, "PAUSE", 0)
    httpd = _ServeurInstable(("127.0.0.1", 0), _GestionnaireInstable)
    httpd.statuts, httpd.attente = [200], 0
    httpd.url = f"http://127.0.0.1:{httpd.server_address[1]}/all.json"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()


def test_delai_depasse(instable, capsys):
    instable.attente = 0.5
    with pytest.raises(ErreurReseau, match="Connexion impossible"):
        telecharger("compte", "secret", url=instable.url, delai=0.1, tentatives=2)
    erreurs = capsys.readouterr().err
    assert "Tentative 1/2 : délai dépassé (0.1 s) (127.0.0.1), nouvel essai dans 0 s." in erreurs
    assert "Tentative 2/2" not in erreurs  # la dernière tentative lève l'erreur


def test_erreur_serveur_passagere(instable, capsys):
    instable.statuts = [503, 200]
    alertes = telecharger("compte", "secret", url=instable.url, tentatives=2)
    assert [a.code_equipement for a in alertes] == [581]
    assert "Tentative 1/2 : erreur HTTP 503 (127.0.0.1)" in capsys.readouterr().err


def test_erreur_serveur_persistante(instable):
    instable.statuts = [503]
    with pytest.raises(ErreurReseau, match="HTTP 503"):
        telecharger("compte", "secret", url=instable.url, tentatives=3)


def test_erreur_client_sans_nouvel_essai(instable, capsys):
    instable.statuts = [404, 200]
    with pytest.raises(ErreurSource, match="HTTP 404") as erreur:
        telecharger("compte", "secret", url=instable.url, tentatives=3)
    assert not isinstance(erreur.value, ErreurReseau)
    assert "Tentative" not in capsys.readouterr().err


def test_collecte_flux_injoignable(instable, tmp_path, monkeypatch):
    """Code de sortie distinct (le workflow relance la collecte), aucune donnée écrite."""
    instable.statuts = [503]
    monkeypatch.setenv("DATAGRANDLYON_IDENTIFIANT", "compte")
    monkeypatch.setenv("DATAGRANDLYON_MOT_DE_PASSE", "secret")
    code = main(["--donnees", str(tmp_path), "collecter", "--url", instable.url])
    assert code == CODE_FLUX_INJOIGNABLE == 3
    assert list(tmp_path.iterdir()) == []

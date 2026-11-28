"""Téléchargement via un faux serveur imitant l'API data.grandlyon.com (Basic Auth, pagination)."""

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from ascenseurs_lyon.source import ErreurSource, telecharger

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
    with pytest.raises(ErreurSource, match="plateforme"):
        telecharger("compte", "faux", url=serveur, tentatives=1)

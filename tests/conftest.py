from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from ascenseurs_lyon import FUSEAU
from ascenseurs_lyon.source import lire_fichier

FIXTURES = Path(__file__).parent / "fixtures"
RACINE = Path(__file__).parent.parent


def heure(texte: str) -> datetime:
    return datetime.fromisoformat(texte).replace(tzinfo=FUSEAU)


@pytest.fixture
def releve():
    """Relevé réel du 28/11/2026 (38 équipements)."""
    return lire_fichier(FIXTURES / "releve_2026-11-28.csv")


@pytest.fixture
def referentiel():
    from ascenseurs_lyon.stations import charger_referentiel

    return charger_referentiel(RACINE / "data" / "stations.toml")


def modifier(alertes, code, **champs):
    return [replace(a, **champs) if a.code_equipement == code else a for a in alertes]


def sans(alertes, *codes):
    return [a for a in alertes if a.code_equipement not in codes]


def decaler(alerte_fin, jours):
    return alerte_fin + timedelta(days=jours)

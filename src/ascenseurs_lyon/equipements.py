"""Inventaire des équipements déjà observés, reconstitué à partir de l'historique des pannes.

Le flux ne donne pas la liste des ascenseurs d'une station, seulement ceux qui sont en panne.
Mais chaque panne révèle un équipement (numéro, localisation), et ces informations changent
rarement : au fil des collectes, on apprend donc l'équipement de chaque station.

Pour les ascenseurs de quai (« direction Cuire, accès… »), l'inventaire sert à la détection
automatique des stations sans accès : si deux ascenseurs différents ont déjà été vus pour un
même quai, la panne de l'un ne bloque pas ce quai.

L'inventaire est écrit dans ``data/equipements.json`` (fichier généré, à consulter pour
compléter ``stations.toml``) ; il est recalculé à partir de l'historique à chaque collecte.
"""

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .historique import Indisponibilite
from .stations import cle_quai, direction_quai

FICHIER_EQUIPEMENTS = "equipements.json"


@dataclass(slots=True)
class EquipementConnu:
    code: int
    type_equipement: str
    code_station: int
    nom_station: str
    libelle: str  # localisation la plus récente indiquée par le flux
    nb_pannes: int
    premiere_panne: datetime
    derniere_observation: datetime

    @property
    def est_ascenseur(self) -> bool:
        return self.type_equipement == "ASCENSEUR"

    @property
    def quai(self) -> str | None:
        """Terminus du quai desservi (« Cuire »), ou None pour un accès, une mezzanine…"""
        return direction_quai(self.libelle)


def inventaire(indisponibilites: list[Indisponibilite]) -> dict[int, EquipementConnu]:
    """Équipements vus au moins une fois, par numéro."""
    connus: dict[int, EquipementConnu] = {}
    for indispo in sorted(indisponibilites, key=lambda i: i.derniere_observation):
        equipement = connus.get(indispo.code_equipement)
        if equipement is None:
            connus[indispo.code_equipement] = EquipementConnu(
                code=indispo.code_equipement,
                type_equipement=indispo.type_equipement,
                code_station=indispo.code_station,
                nom_station=indispo.nom_station,
                libelle=indispo.equipement,
                nb_pannes=1,
                premiere_panne=indispo.debut,
                derniere_observation=indispo.derniere_observation,
            )
            continue
        equipement.nb_pannes += 1
        equipement.premiere_panne = min(equipement.premiere_panne, indispo.debut)
        # Données les plus récentes (tri par dernière observation).
        equipement.libelle = indispo.equipement or equipement.libelle
        equipement.nom_station = indispo.nom_station or equipement.nom_station
        equipement.code_station = indispo.code_station
        equipement.derniere_observation = indispo.derniere_observation
    return connus


def quais_connus(connus: dict[int, EquipementConnu]) -> dict[int, dict[str, set[int]]]:
    """Station -> quai (``stations.cle_quai``) -> numéros des ascenseurs déjà vus sur ce quai."""
    quais: dict[int, dict[str, set[int]]] = {}
    for equipement in connus.values():
        if equipement.est_ascenseur and (quai := cle_quai(equipement.libelle)):
            station = quais.setdefault(equipement.code_station, {})
            station.setdefault(quai, set()).add(equipement.code)
    return quais


def _iso(date: datetime) -> str:
    return date.isoformat(timespec="minutes")


def enregistrer(connus: dict[int, EquipementConnu], dossier: Path) -> None:
    stations: dict[int, dict] = {}
    for equipement in sorted(connus.values(), key=lambda e: (e.code_station, e.code)):
        station = stations.setdefault(
            equipement.code_station, {"nom": equipement.nom_station, "equipements": []}
        )
        station["nom"] = equipement.nom_station
        station["equipements"].append(
            {
                "code": equipement.code,
                "type": equipement.type_equipement,
                "libelle": equipement.libelle,
                "quai": equipement.quai,
                "nb_pannes": equipement.nb_pannes,
                "premiere_panne": _iso(equipement.premiere_panne),
                "derniere_observation": _iso(equipement.derniere_observation),
            }
        )
    contenu = {
        "description": (
            "Fichier généré par la collecte à partir de l'historique : équipements déjà vus en "
            "panne, par station, avec le quai déduit de leur localisation. Sert à compléter "
            "l'inventaire des quais dans stations.toml."
        ),
        "stations": {str(code): s for code, s in stations.items()},
    }
    chemin = Path(dossier) / FICHIER_EQUIPEMENTS
    chemin.write_text(json.dumps(contenu, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

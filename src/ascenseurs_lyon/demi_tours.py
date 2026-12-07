"""Alternatives de l'exploitant compromises par une autre panne.

Quand l'ascenseur d'un quai est hors service, l'exploitant propose souvent de changer de quai
dans une autre station : « Pour accéder au quai : B direction Saint-Genis-Laval, changement de
quai à Place Guichard. Pour sortir, poursuivre jusqu'à Brotteaux, faire demi-tour et utiliser
l'ascenseur du quai opposé ». Ce texte ne tient pas compte des autres pannes.

Changer de quai demande en général deux ascenseurs : monter depuis le quai d'arrivée, puis
redescendre sur le quai opposé. La panne de l'un ou de l'autre, dans la station citée,
empêche donc ce changement de quai. Mêmes règles que pour les stations sans accès :

- avec un inventaire des quais (``stations.toml``), le calcul est exact ;
- sinon, un ascenseur de quai de la ligne est bloquant, sauf si un autre ascenseur déjà vu
  sur le même quai est en service (``equipements.quais_connus``) ;
- un ascenseur qui ne mène pas à un quai (mezzanine -> rue…) ne gêne pas ;
- sur un quai central (``quai_central`` ou ``quai_unique``), on change de sens sans ascenseur.

Seul le métro (et les autres lignes de la station) est pris en compte, pas les alternatives
par les bus.
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from .historique import Indisponibilite
from .stations import (
    StationRef,
    direction_quai,
    ligne_du_terminus,
    lignes_equipement,
    normaliser,
)

#: Station où l'exploitant propose de changer de quai ou de faire demi-tour.
_RE_STATION_CITEE = re.compile(
    r"(?:changement(?: de \w+)? (?:à|a)|poursuivre\s+jus+qu\s*['’]?\s*(?:à|a)"
    r"|(?:faire|faites) demi-tour (?:à|a))\s+"
    r"(?P<nom>[^,.;:()]+?)\s*(?=[,.;:()]|\s+(?:faire|faites|revenir|puis|et)\b|$)",
    re.IGNORECASE,
)
#: Mots ignorés pour comparer les noms (« Stade Gerland » = « Stade de Gerland »).
_MOTS_VIDES = {"de", "du", "des", "la", "le", "les", "l", "d"}

LignesDe = Callable[[Indisponibilite], list[str]]


@dataclass(frozen=True, slots=True)
class ChangementBloque:
    """Station citée dans l'alternative, où l'on ne peut plus changer de quai en ascenseur."""

    code_station: int
    nom: str  # nom affiché (référentiel, sinon flux)
    ligne: str
    ascenseurs: tuple[Indisponibilite, ...]  # ascenseurs hors service qui l'empêchent
    verifie: bool  # True si fondé sur l'inventaire des quais du référentiel


def stations_citees(consequence: str | None) -> list[str]:
    """Noms des stations où l'alternative fait changer de quai, dans l'ordre du texte."""
    if not consequence:
        return []
    noms = [m.group("nom").strip() for m in _RE_STATION_CITEE.finditer(consequence)]
    return [nom for nom in dict.fromkeys(noms) if normaliser(nom) not in {"terminus", ""}]


def _mots(nom: str) -> list[str]:
    return [m for m in normaliser(nom).split() if m not in _MOTS_VIDES]


def _correspond(cite: str, candidat: str) -> bool:
    """Chaque mot du nom cité commence un mot du candidat, ou l'inverse (« V. Merle »)."""
    mots_candidat = _mots(candidat)
    return bool(mots_candidat) and all(
        any(m.startswith(c) or c.startswith(m) for c in mots_candidat) for m in _mots(cite)
    )


def trouver_station(
    cite: str, noms: dict[int, set[str]], admises: Iterable[int] | None = None
) -> int | None:
    """Code de la station désignée par ``cite``, s'il n'y en a qu'une possible."""
    codes = noms.keys() if admises is None else [c for c in admises if c in noms]
    exacts = [c for c in codes if any(normaliser(n) == normaliser(cite) for n in noms[c])]
    if len(exacts) == 1:
        return exacts[0]
    proches = [c for c in codes if any(_correspond(cite, n) for n in noms[c])]
    return proches[0] if len(proches) == 1 else None


def _quai_de_la_ligne(cle: str, ligne: str) -> bool:
    """Le quai de l'inventaire (« direction Perrache (ligne A) ») sert-il ``ligne`` ?"""
    if re.search(rf"\bligne {re.escape(ligne)}\b", cle, re.IGNORECASE):
        return True
    terminus = re.search(r"direction (.+?)(?=\s*\(|$)", cle, re.IGNORECASE)
    return bool(terminus and ligne_du_terminus(terminus.group(1)) == ligne)


def _ascenseur_de_quai(indispo: Indisponibilite, ligne: str, lignes_station: list[str]) -> bool:
    """L'ascenseur dessert-il un quai de ``ligne`` ?"""
    if terminus := direction_quai(indispo.equipement):
        trouvee = ligne_du_terminus(terminus)
        return trouvee == ligne or (trouvee is None and lignes_station == [ligne])
    libelle = normaliser(indispo.equipement)
    return "quai" in libelle.split() and ligne in lignes_equipement(
        indispo.equipement, lignes_station
    )


def bloquants(
    ref: StationRef | None,
    ligne: str,
    hors_service: list[Indisponibilite],
    connus: dict[str, set[int]] | None,
    lignes_station: list[str],
) -> tuple[list[Indisponibilite], bool]:
    """Ascenseurs hors service qui empêchent de changer de quai sur ``ligne`` dans la station,
    et si le résultat vient de l'inventaire vérifié."""
    if ref is not None and ref.quai_central(ligne):
        return [], True
    ascenseurs = [
        i
        for i in hors_service
        if i.est_ascenseur and not (ref and i.code_equipement in ref.detours)
    ]
    codes = {i.code_equipement for i in ascenseurs}
    if ref is not None and ref.inventaire_verifie:
        quais = [
            itineraires
            for cle, itineraires in ref.quais.items()
            if _quai_de_la_ligne(cle, ligne) and cle not in ref.quais_sans_demi_tour
        ]
        en_cause = {
            code
            for itineraires in quais
            if not any(all(c not in codes for c in it) for it in itineraires)
            for it in itineraires
            for code in it
            if code in codes
        }
        return [i for i in ascenseurs if i.code_equipement in en_cause], True
    connus = connus or {}
    resultat = []
    for indispo in ascenseurs:
        if not _ascenseur_de_quai(indispo, ligne, lignes_station):
            continue
        terminus = direction_quai(indispo.equipement)
        autres = connus.get(normaliser(terminus), set()) - codes if terminus else set()
        if not autres:
            resultat.append(indispo)
    return resultat, False


class Verificateur:
    """Cherche, pour chaque panne en cours, les changements de quai devenus impossibles."""

    def __init__(
        self,
        en_cours: list[Indisponibilite],
        referentiel: dict[int, StationRef],
        quais_connus: dict[int, dict[str, set[int]]],
        tous: Iterable[Indisponibilite],
        lignes_de: LignesDe,
    ):
        self.referentiel = referentiel
        self.quais_connus = quais_connus
        self.lignes_de = lignes_de
        self.hors_service: dict[int, list[Indisponibilite]] = {}
        for indispo in en_cours:
            self.hors_service.setdefault(indispo.code_station, []).append(indispo)
        # Noms connus de chaque station : référentiel, puis toutes les graphies du flux.
        self.noms: dict[int, set[str]] = {code: {ref.nom} for code, ref in referentiel.items()}
        self.lignes: dict[int, set[str]] = {
            code: set(ref.lignes) for code, ref in referentiel.items() if ref.lignes
        }
        deduites: dict[int, set[str]] = {}
        for indispo in tous:
            self.noms.setdefault(indispo.code_station, set()).add(indispo.nom_station)
            deduites.setdefault(indispo.code_station, set()).update(lignes_de(indispo))
        for code, lignes in deduites.items():
            self.lignes.setdefault(code, lignes - {"?"})

    def nom(self, code: int) -> str:
        if code in self.referentiel:
            return self.referentiel[code].nom
        return sorted(self.noms[code])[0]

    def changements_bloques(self, indispo: Indisponibilite) -> list[ChangementBloque]:
        if not indispo.est_ascenseur:
            return []
        resultat = []
        lignes = [ligne for ligne in self.lignes_de(indispo) if ligne != "?"]
        for cite in stations_citees(indispo.consequence):
            for ligne in lignes:
                admises = [c for c, ls in self.lignes.items() if ligne in ls]
                code = trouver_station(cite, self.noms, admises)
                if code is None or code == indispo.code_station:
                    continue
                ref = self.referentiel.get(code)
                en_cause, verifie = bloquants(
                    ref,
                    ligne,
                    self.hors_service.get(code, []),
                    self.quais_connus.get(code),
                    sorted(self.lignes.get(code, set())),
                )
                if en_cause:
                    resultat.append(
                        ChangementBloque(
                            code_station=code,
                            nom=self.nom(code),
                            ligne=ligne,
                            ascenseurs=tuple(sorted(en_cause, key=lambda i: i.code_equipement)),
                            verifie=verifie,
                        )
                    )
                break
        return resultat

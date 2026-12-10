"""Historique des indisponibilités, reconstitué à partir de relevés successifs du flux.

Le flux SYTRAL ne donne que l'état courant. À chaque collecte, on compare ce relevé à
l'historique pour :
- ouvrir une indisponibilité quand un équipement apparaît ;
- noter chaque changement de la date de remise en service annoncée (``fin_indispo``) ;
- clore l'indisponibilité quand l'équipement disparaît du flux.
"""

import csv
import json
import os
import subprocess
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from . import FUSEAU
from .source import TYPE_ASCENSEUR, Alerte

URL_FICHE_SOURCE = (
    "https://data.grandlyon.com/portail/fr/jeux-de-donnees/"
    "alerte-accessibilite-reseau-transports-commun-lyonnais/info"
)
URL_LICENCE = (
    "https://data.grandlyon.com/portail/fr/assets/licences/Licence_mobilit%C3%A9s_V_02_2021.pdf"
)

FICHIER_HISTORIQUE = "indisponibilites.json"
FICHIER_COLLECTES = "collectes.csv"
FICHIER_DERNIER_RELEVE = "dernier_releve.json"

#: En dessous de ce nombre d'indisponibilités en cours, un relevé vide est jugé plausible.
SEUIL_RELEVE_VIDE = 5
#: Un équipement qui réapparaît avec la même date de début dans ce délai reprend l'épisode.
DELAI_REPRISE = timedelta(hours=48)
#: Écart maximal entre le début réel et la première collecte pour considérer le suivi complet.
MARGE_SUIVI_COMPLET = timedelta(days=1)


class ErreurHistorique(Exception):
    """Relevé incohérent : l'historique n'est pas modifié."""


@dataclass(slots=True)
class Prevision:
    """Date de remise en service annoncée, telle qu'observée lors d'une collecte."""

    fin_prevue: datetime | None
    observee_le: datetime


@dataclass(slots=True)
class DebutAnnonce:
    """Date de début annoncée par l'exploitant, telle qu'observée lors d'une collecte."""

    debut: datetime | None
    observe_le: datetime


@dataclass(slots=True)
class Indisponibilite:
    """Un épisode continu pendant lequel un équipement figure dans le flux."""

    id: str
    code_equipement: int
    type_equipement: str
    code_station: int
    nom_station: str
    equipement: str
    debut_indispo: datetime | None  # date de début la plus ancienne annoncée
    premiere_observation: datetime
    derniere_observation: datetime
    fin_constatee: datetime | None = None  # première collecte où l'équipement n'apparaît plus
    causes: list[str] = field(default_factory=list)
    consequence: str | None = None
    previsions: list[Prevision] = field(default_factory=list)
    #: Dates de début successives annoncées pendant l'épisode, sans remise en service entre-temps.
    debuts: list[DebutAnnonce] = field(default_factory=list)

    # --- état -----------------------------------------------------------------------------
    @property
    def en_cours(self) -> bool:
        return self.fin_constatee is None

    @property
    def est_ascenseur(self) -> bool:
        return self.type_equipement == TYPE_ASCENSEUR

    @property
    def cause(self) -> str | None:
        return self.causes[-1] if self.causes else None

    @property
    def debut(self) -> datetime:
        """Début retenu : date annoncée par l'exploitant, ou à défaut première collecte."""
        if self.debut_indispo is None:
            return self.premiere_observation
        return min(self.debut_indispo, self.premiere_observation)

    @property
    def suivi_complet(self) -> bool:
        """Vrai si la collecte suivait déjà l'équipement au début de la panne."""
        return self.premiere_observation - self.debut <= MARGE_SUIVI_COMPLET

    @property
    def fin_estimee(self) -> datetime | None:
        """Fin de l'épisode, estimée entre la dernière collecte où il figurait et la suivante."""
        if self.fin_constatee is None:
            return None
        prevue = self.fin_prevue
        if prevue is not None and self.derniere_observation <= prevue <= self.fin_constatee:
            return prevue
        milieu = self.derniere_observation + (self.fin_constatee - self.derniere_observation) / 2
        return milieu.replace(second=0, microsecond=0)

    def duree(self, maintenant: datetime) -> timedelta:
        return max((self.fin_estimee or maintenant) - self.debut, timedelta(0))

    # --- dates annoncées ------------------------------------------------------------------
    @property
    def nb_debuts_modifies(self) -> int:
        """Nombre de fois où la date de début a changé alors que l'équipement restait en panne."""
        return max(len(self.debuts) - 1, 0)

    @property
    def debut_annonce(self) -> datetime | None:
        """Date de début telle qu'annoncée lors de la dernière collecte."""
        return self.debuts[-1].debut if self.debuts else self.debut_indispo

    @property
    def fin_prevue(self) -> datetime | None:
        return self.previsions[-1].fin_prevue if self.previsions else None

    @property
    def fin_prevue_initiale(self) -> datetime | None:
        for prevision in self.previsions:
            if prevision.fin_prevue is not None:
                return prevision.fin_prevue
        return None

    @property
    def changements(self) -> list[tuple[Prevision, Prevision]]:
        """Paires (ancienne, nouvelle) pour chaque modification de la date annoncée."""
        return list(zip(self.previsions, self.previsions[1:], strict=False))

    @property
    def nb_reports(self) -> int:
        """Nombre de fois où la date de remise en service a été repoussée."""
        return sum(
            1
            for avant, apres in self.changements
            if avant.fin_prevue and apres.fin_prevue and apres.fin_prevue > avant.fin_prevue
        )

    @property
    def nb_avancees(self) -> int:
        return sum(
            1
            for avant, apres in self.changements
            if avant.fin_prevue and apres.fin_prevue and apres.fin_prevue < avant.fin_prevue
        )

    @property
    def decalage_total(self) -> timedelta | None:
        """Écart entre la dernière date annoncée et la première."""
        initiale, derniere = self.fin_prevue_initiale, self.fin_prevue
        if initiale is None or derniere is None:
            return None
        return derniere - initiale

    @property
    def retard_sur_annonce_initiale(self) -> timedelta | None:
        """Pour un épisode terminé : fin estimée moins première date annoncée."""
        fin, initiale = self.fin_estimee, self.fin_prevue_initiale
        if fin is None or initiale is None:
            return None
        return fin - initiale

    # --- sérialisation --------------------------------------------------------------------
    def en_dict(self) -> dict:
        return {
            "id": self.id,
            "code_equipement": self.code_equipement,
            "type_equipement": self.type_equipement,
            "code_station": self.code_station,
            "nom_station": self.nom_station,
            "equipement": self.equipement,
            "debut_indispo": _iso(self.debut_indispo),
            "premiere_observation": _iso(self.premiere_observation),
            "derniere_observation": _iso(self.derniere_observation),
            "fin_constatee": _iso(self.fin_constatee),
            "causes": self.causes,
            "consequence": self.consequence,
            "previsions": [
                {"fin_prevue": _iso(p.fin_prevue), "observee_le": _iso(p.observee_le)}
                for p in self.previsions
            ],
            "debuts": [
                {"debut": _iso(d.debut), "observe_le": _iso(d.observe_le)} for d in self.debuts
            ],
        }

    @classmethod
    def depuis_dict(cls, d: dict) -> Indisponibilite:
        return cls(
            id=d["id"],
            code_equipement=int(d["code_equipement"]),
            type_equipement=d["type_equipement"],
            code_station=int(d["code_station"]),
            nom_station=d["nom_station"],
            equipement=d["equipement"],
            debut_indispo=_date(d.get("debut_indispo")),
            premiere_observation=_date(d["premiere_observation"]),
            derniere_observation=_date(d["derniere_observation"]),
            fin_constatee=_date(d.get("fin_constatee")),
            causes=list(d.get("causes") or []),
            consequence=d.get("consequence"),
            previsions=[
                Prevision(_date(p.get("fin_prevue")), _date(p["observee_le"]))
                for p in d.get("previsions") or []
            ],
            debuts=[
                DebutAnnonce(_date(x.get("debut")), _date(x["observe_le"]))
                for x in d.get("debuts") or []
            ]
            # Données antérieures à l'historisation des débuts : une seule date connue.
            or [DebutAnnonce(_date(d.get("debut_indispo")), _date(d["premiere_observation"]))],
        )


@dataclass(slots=True)
class Collecte:
    horodatage: datetime
    ascenseurs: int
    escaliers: int
    stations_sans_acces: int


@dataclass(slots=True)
class Historique:
    indisponibilites: list[Indisponibilite] = field(default_factory=list)
    collectes: list[Collecte] = field(default_factory=list)

    @property
    def en_cours(self) -> list[Indisponibilite]:
        return [i for i in self.indisponibilites if i.en_cours]

    @property
    def derniere_collecte(self) -> datetime | None:
        return self.collectes[-1].horodatage if self.collectes else None

    def par_equipement(self) -> dict[int, list[Indisponibilite]]:
        resultat: dict[int, list[Indisponibilite]] = {}
        for indispo in self.indisponibilites:
            resultat.setdefault(indispo.code_equipement, []).append(indispo)
        return resultat


@dataclass(slots=True)
class Bilan:
    """Ce qui a changé lors d'une collecte."""

    nouvelles: list[Indisponibilite] = field(default_factory=list)
    terminees: list[Indisponibilite] = field(default_factory=list)
    reprises: list[Indisponibilite] = field(default_factory=list)
    dates_modifiees: list[tuple[Indisponibilite, Prevision, Prevision]] = field(
        default_factory=list
    )
    debuts_modifies: list[tuple[Indisponibilite, DebutAnnonce, DebutAnnonce]] = field(
        default_factory=list
    )
    avertissements: list[str] = field(default_factory=list)

    def resume(self) -> str:
        lignes = [
            f"{len(self.nouvelles)} nouvelle(s) indisponibilité(s), "
            f"{len(self.terminees)} terminée(s), {len(self.reprises)} reprise(s), "
            f"{len(self.dates_modifiees)} date(s) de remise en service modifiée(s), "
            f"{len(self.debuts_modifies)} date(s) de début modifiée(s) sans remise en service."
        ]
        for indispo, avant, apres in self.dates_modifiees:
            lignes.append(
                f"  - n°{indispo.code_equipement} ({indispo.nom_station}) : "
                f"{_iso(avant.fin_prevue)} -> {_iso(apres.fin_prevue)}"
            )
        for indispo, avant, apres in self.debuts_modifies:
            lignes.append(
                f"  - n°{indispo.code_equipement} ({indispo.nom_station}) : début "
                f"{_iso(avant.debut)} -> {_iso(apres.debut)}"
            )
        lignes.extend(f"Attention : {message}" for message in self.avertissements)
        return "\n".join(lignes)


# --- application d'un relevé ------------------------------------------------------------------
def appliquer_releve(
    historique: Historique, alertes: Iterable[Alerte], maintenant: datetime
) -> Bilan:
    """Met à jour l'historique avec un relevé du flux pris à l'instant ``maintenant``."""
    alertes = list(alertes)
    derniere = historique.derniere_collecte
    if derniere is not None and maintenant <= derniere:
        raise ErreurHistorique(
            f"Relevé daté du {_iso(maintenant)}, antérieur ou égal à la dernière collecte "
            f"({_iso(derniere)})."
        )
    ouvertes = {i.code_equipement: i for i in historique.en_cours}
    if not alertes and len(ouvertes) >= SEUIL_RELEVE_VIDE:
        raise ErreurHistorique(
            f"Relevé vide alors que {len(ouvertes)} indisponibilités sont en cours : "
            "probable incident du flux, collecte ignorée."
        )

    bilan = Bilan()
    vus: set[int] = set()
    for alerte in alertes:
        if alerte.code_equipement in vus:
            bilan.avertissements.append(
                f"Équipement n°{alerte.code_equipement} présent plusieurs fois : doublon ignoré."
            )
            continue
        vus.add(alerte.code_equipement)
        indispo = ouvertes.get(alerte.code_equipement)
        if indispo is None:
            indispo = _reprise_possible(historique, alerte, maintenant)
            if indispo is not None:
                indispo.fin_constatee = None
                bilan.reprises.append(indispo)
            else:
                indispo = _nouvelle(alerte, maintenant)
                historique.indisponibilites.append(indispo)
                bilan.nouvelles.append(indispo)
            ouvertes[alerte.code_equipement] = indispo
        _mettre_a_jour(indispo, alerte, maintenant, bilan)

    for code, indispo in ouvertes.items():
        if code not in vus:
            indispo.fin_constatee = maintenant
            bilan.terminees.append(indispo)

    historique.indisponibilites.sort(key=lambda i: (i.premiere_observation, i.code_equipement))
    return bilan


def ajouter_collecte(
    historique: Historique,
    maintenant: datetime,
    stations_sans_acces: int,
    en_cours: list[Indisponibilite] | None = None,
):
    """Ajoute une collecte. ``en_cours`` : épisodes à compter (par défaut, tous ceux en cours)."""
    en_cours = historique.en_cours if en_cours is None else en_cours
    historique.collectes.append(
        Collecte(
            horodatage=maintenant,
            ascenseurs=sum(1 for i in en_cours if i.est_ascenseur),
            escaliers=sum(1 for i in en_cours if not i.est_ascenseur),
            stations_sans_acces=stations_sans_acces,
        )
    )


def _nouvelle(alerte: Alerte, maintenant: datetime) -> Indisponibilite:
    return Indisponibilite(
        id=f"{alerte.code_equipement}-{maintenant:%Y%m%dT%H%M}",
        code_equipement=alerte.code_equipement,
        type_equipement=alerte.type_equipement,
        code_station=alerte.code_station,
        nom_station=alerte.nom_station,
        equipement=alerte.equipement,
        debut_indispo=alerte.debut_indispo,
        premiere_observation=maintenant,
        derniere_observation=maintenant,
    )


def _reprise_possible(
    historique: Historique, alerte: Alerte, maintenant: datetime
) -> Indisponibilite | None:
    """Épisode clos récemment avec la même date de début : disparition passagère du flux."""
    candidates = [
        i
        for i in historique.indisponibilites
        if i.code_equipement == alerte.code_equipement
        and i.fin_constatee is not None
        and maintenant - i.fin_constatee <= DELAI_REPRISE
        and alerte.debut_indispo is not None
        and i.debut_indispo == alerte.debut_indispo
    ]
    return max(candidates, key=lambda i: i.fin_constatee, default=None)


def _mettre_a_jour(indispo: Indisponibilite, alerte: Alerte, maintenant: datetime, bilan: Bilan):
    indispo.type_equipement = alerte.type_equipement
    indispo.code_station = alerte.code_station
    indispo.nom_station = alerte.nom_station
    indispo.equipement = alerte.equipement
    indispo.consequence = alerte.consequence
    indispo.derniere_observation = maintenant
    # On garde la date de début la plus ancienne : un équipement resté dans le flux n'a pas été
    # remis en service, même si l'exploitant a modifié sa date de début. La modification est
    # conservée dans ``debuts`` pour être montrée.
    if alerte.debut_indispo is not None and (
        indispo.debut_indispo is None or alerte.debut_indispo < indispo.debut_indispo
    ):
        indispo.debut_indispo = alerte.debut_indispo
    if not indispo.debuts or indispo.debuts[-1].debut != alerte.debut_indispo:
        nouveau = DebutAnnonce(alerte.debut_indispo, maintenant)
        if indispo.debuts:
            bilan.debuts_modifies.append((indispo, indispo.debuts[-1], nouveau))
        indispo.debuts.append(nouveau)
    if alerte.cause and (not indispo.causes or indispo.causes[-1] != alerte.cause):
        indispo.causes.append(alerte.cause)
    if not indispo.previsions or indispo.previsions[-1].fin_prevue != alerte.fin_indispo:
        nouvelle = Prevision(alerte.fin_indispo, maintenant)
        if indispo.previsions:
            bilan.dates_modifiees.append((indispo, indispo.previsions[-1], nouvelle))
        indispo.previsions.append(nouvelle)


# --- lecture / écriture -----------------------------------------------------------------------
def charger(dossier: Path) -> Historique:
    dossier = Path(dossier)
    historique = Historique()
    chemin = dossier / FICHIER_HISTORIQUE
    if chemin.exists():
        contenu = json.loads(chemin.read_text(encoding="utf-8"))
        historique.indisponibilites = [
            Indisponibilite.depuis_dict(d) for d in contenu.get("indisponibilites", [])
        ]
    chemin = dossier / FICHIER_COLLECTES
    if chemin.exists():
        with chemin.open(encoding="utf-8", newline="") as fichier:
            for ligne in csv.DictReader(fichier, delimiter=";"):
                historique.collectes.append(
                    Collecte(
                        horodatage=_date(ligne["horodatage"]),
                        ascenseurs=int(ligne["ascenseurs"]),
                        escaliers=int(ligne["escaliers"]),
                        stations_sans_acces=int(ligne["stations_sans_acces"]),
                    )
                )
    return historique


def enregistrer(historique: Historique, dossier: Path, alertes: list[Alerte] | None = None):
    dossier = Path(dossier)
    dossier.mkdir(parents=True, exist_ok=True)
    contenu = {
        "description": (
            "Historique des indisponibilités d'ascenseurs et d'escaliers mécaniques des "
            "transports en commun lyonnais, reconstitué à partir de relevés successifs. "
            "Contient des informations de la base de données « Alerte accessibilité du réseau "
            "des Transports en Commun Lyonnais » (SYTRAL Mobilités, data.grandlyon.com), "
            "disponible sous Licence Mobilités."
        ),
        "source": URL_FICHE_SOURCE,
        "licence": URL_LICENCE,
        "version": 1,
        "indisponibilites": [i.en_dict() for i in historique.indisponibilites],
    }
    _ecrire(dossier / FICHIER_HISTORIQUE, json.dumps(contenu, ensure_ascii=False, indent=1))

    tampon = [["horodatage", "ascenseurs", "escaliers", "stations_sans_acces"]]
    tampon += [
        [_iso(c.horodatage), c.ascenseurs, c.escaliers, c.stations_sans_acces]
        for c in historique.collectes
    ]
    texte = "\n".join(";".join(str(v) for v in ligne) for ligne in tampon) + "\n"
    _ecrire(dossier / FICHIER_COLLECTES, texte)

    if alertes is not None:
        releve = [
            {
                "code_equipement": a.code_equipement,
                "type_equipement": a.type_equipement,
                "code_station": a.code_station,
                "nom_station": a.nom_station,
                "equipement": a.equipement,
                "cause": a.cause,
                "consequence": a.consequence,
                "debut_indispo": _iso(a.debut_indispo),
                "fin_indispo": _iso(a.fin_indispo),
                "date_maj": _iso(a.date_maj),
            }
            for a in sorted(alertes, key=lambda a: a.code_equipement)
        ]
        _ecrire(dossier / FICHIER_DERNIER_RELEVE, json.dumps(releve, ensure_ascii=False, indent=1))


def releves_enregistres(dossier: Path) -> dict[datetime, frozenset[int]]:
    """Codes des équipements de chaque relevé conservé dans l'historique git, par collecte.

    L'historique ne dit pas qu'un épisode repris sous 48 h a disparu du flux entre-temps ;
    les relevés, si. Chaque collecte committe la ligne qu'elle ajoute à la fin de
    ``collectes.csv`` avec ``dernier_releve.json`` (inchangé si le relevé est identique au
    précédent) : dans ce commit, la dernière ligne date le relevé (pour un même instant, le
    plus ancien commit l'emporte). Sans git, hors d'un dépôt ou dans un clone partiel, il
    manque des relevés.
    """

    def git(*arguments: str, entree: bytes | None = None) -> bytes:
        return subprocess.run(
            ["git", "-C", str(dossier), *arguments], input=entree, capture_output=True, check=True
        ).stdout

    try:
        prefixe = git("rev-parse", "--show-prefix").decode().strip()
        commits = git(
            "log", "--reverse", "--format=%H", "--", FICHIER_COLLECTES, FICHIER_DERNIER_RELEVE
        ).split()
        demandes = "".join(
            f"{commit.decode()}:{prefixe}{fichier}\n"
            for commit in commits
            for fichier in (FICHIER_DERNIER_RELEVE, FICHIER_COLLECTES)
        )
        sortie = git("cat-file", "--batch", entree=demandes.encode()) if demandes else b""
    except OSError, subprocess.CalledProcessError:
        return {}
    contenus = _objets_git(sortie)
    releves: dict[datetime, frozenset[int]] = {}
    for releve, collectes in zip(contenus[::2], contenus[1::2], strict=True):
        if releve is None or collectes is None:
            continue
        lignes = [ligne for ligne in collectes.decode("utf-8").splitlines() if ligne.strip()]
        if len(lignes) < 2:  # en-tête seul
            continue
        try:
            instant = _date(lignes[-1].split(";")[0])
            codes = frozenset(int(alerte["code_equipement"]) for alerte in json.loads(releve))
        except ValueError, KeyError, TypeError:
            continue
        releves.setdefault(instant, codes)
    return releves


def _objets_git(sortie: bytes) -> list[bytes | None]:
    """Contenus lus dans la sortie de ``git cat-file --batch`` (``None`` : objet absent)."""
    contenus: list[bytes | None] = []
    position = 0
    while position < len(sortie):
        fin_entete = sortie.index(b"\n", position)
        entete = sortie[position:fin_entete].split()
        position = fin_entete + 1
        if len(entete) == 3 and entete[2].isdigit():  # « <oid> <type> <taille> »
            taille = int(entete[2])
            contenus.append(sortie[position : position + taille])
            position += taille + 1
        else:  # « <nom> missing »
            contenus.append(None)
    return contenus


def _ecrire(chemin: Path, texte: str):
    """Écriture atomique : le fichier n'est jamais laissé à moitié écrit."""
    descripteur, temporaire = tempfile.mkstemp(dir=chemin.parent, prefix=".tmp-")
    try:
        with os.fdopen(descripteur, "w", encoding="utf-8", newline="\n") as fichier:
            fichier.write(texte if texte.endswith("\n") else texte + "\n")
        os.replace(temporaire, chemin)
    except BaseException:
        Path(temporaire).unlink(missing_ok=True)
        raise


def _iso(date: datetime | None) -> str | None:
    return date.isoformat(timespec="minutes") if date else None


def _date(texte: str | None) -> datetime | None:
    if not texte:
        return None
    date = datetime.fromisoformat(texte)
    return date.replace(tzinfo=FUSEAU) if date.tzinfo is None else date.astimezone(FUSEAU)

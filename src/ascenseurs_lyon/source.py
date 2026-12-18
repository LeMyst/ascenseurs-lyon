"""Lecture du flux « Alerte accessibilité » de SYTRAL Mobilités (data.grandlyon.com).

Le flux ne liste que les équipements *actuellement* indisponibles. Il est servi :
- par l'API JSON de data.grandlyon.com (authentification Basic Auth avec le mot de passe
  « plateforme », distinct du mot de passe GrandLyon Connect) ;
- ou sous forme d'export CSV depuis le portail (utile pour les tests et les essais locaux).
"""

import base64
import csv
import http.client
import io
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import FUSEAU, __version__

URL_FLUX = (
    "https://download.data.grandlyon.com/ws/rdata/"
    "tcl_sytral.tclalerteaccessibilite/all.json?maxfeatures=1000"
)

#: Délai d'attente de chaque opération réseau (connexion, lecture), en secondes. Une collecte
#: complète (flux, alertes trafic) prend de 2 à 9 s.
DELAI = 20
#: Tentatives par adresse, séparées de PAUSE, puis 2 × PAUSE secondes. Un serveur injoignable
#: depuis une machine l'est en général pendant toutes ses tentatives : la collecte est alors
#: relancée sur une autre machine (voir .github/workflows/collecte.yml).
TENTATIVES = 3
PAUSE = 10

TYPE_ASCENSEUR = "ASCENSEUR"
TYPE_ESCALIER = "ESCALIER"

_FORMATS_DATE = (
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y",
)
_VALEURS_VIDES = {"", ".", "-", "null", "none"}


class ErreurSource(Exception):
    """Le flux est inaccessible ou son contenu est illisible."""


class ErreurReseau(ErreurSource):
    """Flux injoignable (délai dépassé, connexion impossible, erreur 5xx du serveur).

    Contrairement à un refus d'accès ou à un contenu illisible, une nouvelle tentative depuis
    une autre machine peut réussir : la collecte la signale par un code de sortie distinct.
    """


@dataclass(frozen=True, slots=True)
class Alerte:
    """Une ligne du flux : un équipement indisponible au moment du relevé."""

    code_equipement: int
    type_equipement: str  # "ASCENSEUR" ou "ESCALIER"
    code_station: int
    nom_station: str
    equipement: str  # localisation en clair (« direction Charpennes et accès… »)
    cause: str | None
    consequence: str | None  # alternative proposée par l'exploitant, None si « . »
    debut_indispo: datetime | None
    fin_indispo: datetime | None  # date de remise en service annoncée
    date_maj: datetime | None

    @property
    def est_ascenseur(self) -> bool:
        return self.type_equipement == TYPE_ASCENSEUR


def lire_date(valeur: object) -> datetime | None:
    """Convertit une date du flux (« 28/11/2026 15:54 » ou ISO 8601) en date avec fuseau."""
    if valeur is None:
        return None
    texte = str(valeur).strip()
    if texte.lower() in _VALEURS_VIDES:
        return None
    try:
        date = datetime.fromisoformat(texte)
    except ValueError:
        for fmt in _FORMATS_DATE:
            try:
                date = datetime.strptime(texte, fmt)
                break
            except ValueError:
                continue
        else:
            raise ErreurSource(f"Date illisible : {texte!r}") from None
    if date.tzinfo is None:
        return date.replace(tzinfo=FUSEAU)
    return date.astimezone(FUSEAU)


def _texte(valeur: object) -> str | None:
    if valeur is None:
        return None
    texte = " ".join(str(valeur).split())
    return None if texte.lower() in _VALEURS_VIDES else texte


def _entier(valeur: object, champ: str) -> int:
    try:
        return int(str(valeur).strip())
    except TypeError, ValueError:
        raise ErreurSource(f"Champ {champ} invalide : {valeur!r}") from None


def alerte_depuis_dict(ligne: dict) -> Alerte:
    champs = {str(cle).strip().lower(): valeur for cle, valeur in ligne.items()}
    return Alerte(
        code_equipement=_entier(champs.get("code_equipement"), "code_equipement"),
        type_equipement=(_texte(champs.get("type_equipement")) or "INCONNU").upper(),
        code_station=_entier(champs.get("code_station"), "code_station"),
        nom_station=_texte(champs.get("nom_station")) or "Station inconnue",
        equipement=_texte(champs.get("equipement")) or "",
        cause=_texte(champs.get("cause")),
        consequence=_texte(champs.get("consequence")),
        debut_indispo=lire_date(champs.get("debut_indispo")),
        fin_indispo=lire_date(champs.get("fin_indispo")),
        date_maj=lire_date(champs.get("date_maj")),
    )


def _extraire_lignes(donnees: object) -> tuple[list[dict], str | None]:
    """Renvoie les enregistrements d'une réponse JSON et l'URL de la page suivante éventuelle."""
    if isinstance(donnees, list):
        return donnees, None
    if not isinstance(donnees, dict):
        raise ErreurSource("Réponse JSON inattendue.")
    for cle in ("values", "results", "features"):
        if isinstance(donnees.get(cle), list):
            lignes = donnees[cle]
            break
    else:
        raise ErreurSource("Réponse JSON inattendue : aucune liste d'enregistrements trouvée.")
    lignes = [
        ligne["properties"] if isinstance(ligne, dict) and "properties" in ligne else ligne
        for ligne in lignes
    ]
    suivant = donnees.get("next")
    return lignes, suivant if isinstance(suivant, str) and suivant else None


def lire_json(contenu: str | bytes) -> list[Alerte]:
    try:
        donnees = json.loads(contenu)
    except json.JSONDecodeError as erreur:
        raise ErreurSource(f"JSON illisible : {erreur}") from erreur
    lignes, _ = _extraire_lignes(donnees)
    return [alerte_depuis_dict(ligne) for ligne in lignes]


def lire_tableau(contenu: str) -> list[Alerte]:
    """Lit un export tabulaire (séparateur point-virgule, tabulation ou virgule)."""
    entete = contenu.splitlines()[0] if contenu else ""
    separateur = max(("\t", ";", ","), key=entete.count)
    lecteur = csv.DictReader(io.StringIO(contenu), delimiter=separateur)
    return [
        alerte_depuis_dict(ligne)
        for ligne in lecteur
        if any((valeur or "").strip() for valeur in ligne.values() if isinstance(valeur, str))
    ]


def lire_fichier(chemin: Path) -> list[Alerte]:
    texte = Path(chemin).read_text(encoding="utf-8-sig")
    if texte.lstrip().startswith(("{", "[")):
        return lire_json(texte)
    return lire_tableau(texte)


def telecharger(
    identifiant: str,
    mot_de_passe: str,
    url: str = URL_FLUX,
    delai: float = DELAI,
    tentatives: int = TENTATIVES,
) -> list[Alerte]:
    """Télécharge le flux complet (pagination comprise) avec le compte plateforme data.grandlyon."""
    lignes = lire_pages(url, authentification(identifiant, mot_de_passe), delai, tentatives)
    return [alerte_depuis_dict(ligne) for ligne in lignes]


def authentification(identifiant: str, mot_de_passe: str) -> dict:
    """En-tête Basic Auth du compte « plateforme » data.grandlyon.com."""
    jeton = base64.b64encode(f"{identifiant}:{mot_de_passe}".encode()).decode("ascii")
    return {"Authorization": f"Basic {jeton}"}


def lire_pages(
    url: str, entetes: dict | None = None, delai: float = DELAI, tentatives: int = TENTATIVES
) -> list[dict]:
    """Lit tous les enregistrements d'une API data.grandlyon.com, en suivant la pagination."""
    entetes = {
        "Accept": "application/json",
        "User-Agent": f"ascenseurs-lyon/{__version__} (historique citoyen des pannes)",
        **(entetes or {}),
    }
    lignes: list[dict] = []
    pages_lues = 0
    suivant: str | None = url
    while suivant:
        pages_lues += 1
        if pages_lues > 50:
            raise ErreurSource("Trop de pages : arrêt par sécurité.")
        contenu = _lire_url(suivant, entetes, delai, tentatives)
        try:
            donnees = json.loads(contenu)
        except json.JSONDecodeError as erreur:
            raise ErreurSource(f"JSON illisible : {erreur}") from erreur
        page, suivant = _extraire_lignes(donnees)
        lignes.extend(page)
    return lignes


def _lire_url(url: str, entetes: dict, delai: float, tentatives: int) -> bytes:
    """Lit une adresse, avec de nouvelles tentatives si le serveur ne répond pas.

    Chaque échec est écrit sur la sortie d'erreur : les journaux de la collecte montrent ainsi
    si une tentative suivante a réussi.
    """
    requete = urllib.request.Request(url, headers=entetes)
    hote = urllib.parse.urlsplit(url).hostname or url
    for essai in range(1, tentatives + 1):
        try:
            with urllib.request.urlopen(requete, timeout=delai) as reponse:
                return reponse.read()
        except urllib.error.HTTPError as erreur:
            if erreur.code in (401, 403):
                raise ErreurSource(
                    f"Accès refusé (HTTP {erreur.code}). Vérifiez l'identifiant et le mot de "
                    "passe « plateforme » data.grandlyon.com (différent du mot de passe "
                    "GrandLyon Connect)."
                ) from erreur
            if erreur.code < 500:
                raise ErreurSource(f"Erreur HTTP {erreur.code} sur {url}") from erreur
            if essai == tentatives:
                raise ErreurReseau(f"Erreur HTTP {erreur.code} sur {url}") from erreur
            cause = f"erreur HTTP {erreur.code}"
        except (OSError, http.client.HTTPException) as erreur:
            # URLError (connexion), TimeoutError (lecture), connexion coupée, réponse tronquée.
            if essai == tentatives:
                raise ErreurReseau(f"Connexion impossible : {erreur}") from erreur
            cause = _cause(erreur, delai)
        pause = PAUSE * essai
        print(
            f"Tentative {essai}/{tentatives} : {cause} ({hote}), nouvel essai dans {pause:g} s.",
            file=sys.stderr,
        )
        time.sleep(pause)
    raise ErreurReseau("Téléchargement impossible.")


def _cause(erreur: BaseException, delai: float) -> str:
    """Cause lisible d'un échec réseau (« délai dépassé (20 s) », « connexion impossible »)."""
    raison = erreur.reason if isinstance(erreur, urllib.error.URLError) else erreur
    if isinstance(raison, TimeoutError):
        return f"délai dépassé ({delai:g} s)"
    return f"connexion impossible ({raison})"

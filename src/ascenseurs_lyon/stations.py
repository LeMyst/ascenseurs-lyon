"""Accessibilité des stations : peut-on encore sortir en ascenseur ?

Le flux ne liste que les équipements en panne, pas l'inventaire complet des ascenseurs.
Deux niveaux de certitude :

1. **Inventaire vérifié** : si ``data/stations.toml`` décrit, pour une station, les ascenseurs
   permettant de quitter chaque quai, le calcul est exact.
2. **Détection automatique** (« probable ») sinon, sur l'hypothèse qu'une station de métro a
   un ascenseur par quai :
   - les ascenseurs des *deux* quais (directions opposées) sont hors service : faire demi-tour
     à la station suivante ne permet plus de sortir ;
   - un seul quai est touché : demi-tour, même si l'exploitant propose un bus ;
   - un ascenseur hors des quais (mezzanine -> rue…) est hors service et l'alternative
     indiquée renvoie vers une autre station (bus) ou est « impossible ».
   Si l'historique a déjà montré deux ascenseurs sur un même quai (``equipements.py``), ce
   quai n'est bloqué que lorsque tous deux sont hors service.
   Une ligne à quai central (``quai_central``, comme la ligne D à Bellecour) : ce quai dessert
   les deux sens ; il est bloqué quand tous ses ascenseurs connus sont hors service, et la
   station est alors sans accès.

Un ascenseur peut avoir un **détour à pied** déclaré dans ``stations.toml`` (``detours``) :
sa panne n'empêche pas d'entrer ni de sortir, elle allonge le trajet. La station est alors
classée « détour » plutôt que « sans accès » (sauf si d'autres ascenseurs la bloquent).

Seuls les ascenseurs comptent : un escalier mécanique ne permet pas un accès en fauteuil.
"""

import re
import tomllib
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .historique import Indisponibilite

SANS_ACCES = "sans_acces"
DEMI_TOUR = "demi_tour"
DETOUR = "detour"
GENE = "gene"

ORDRE_NIVEAUX = {SANS_ACCES: 0, DEMI_TOUR: 1, DETOUR: 2, GENE: 3}

#: Terminus -> ligne, pour déduire la ligne quand une station manque au référentiel.
LIGNES_PAR_TERMINUS = {
    "perrache": "A",
    "vaulx en velin la soie": "A",
    "charpennes": "B",
    "saint genis laval": "B",
    "gare d oullins": "B",
    "cuire": "C",
    "hotel de ville": "C",
    "gare de vaise": "D",
    "gare de venissieux": "D",
    "saint just": "F1",
    "fourviere": "F2",
}

_RE_DIRECTION = re.compile(
    r"^(?:du quai )?direction (?P<terminus>.+?)(?=,| et | jusqu|\s*\(|$)", re.IGNORECASE
)
#: Alternative qui fait sortir de la station : bus, autre station, ou liaison impossible.
_RE_SANS_ALTERNATIVE = re.compile(
    r"impossible|\bprene?z (?:le|les) (?:bus|C\d+|\d+)\b|\bbus\b", re.IGNORECASE
)


def normaliser(texte: str) -> str:
    sans_accents = "".join(
        c for c in unicodedata.normalize("NFKD", texte) if not unicodedata.combining(c)
    ).lower()
    sans_accents = re.sub(r"[-'’.]", " ", sans_accents)
    sans_accents = re.sub(r"\bst\b", "saint", sans_accents)
    return " ".join(sans_accents.split())


def direction_quai(libelle: str) -> str | None:
    """Terminus du quai desservi par un ascenseur (« direction Cuire, accès… » -> « Cuire »)."""
    correspondance = _RE_DIRECTION.match(libelle.strip())
    return correspondance.group("terminus").strip() if correspondance else None


_RE_QUAI_LIGNE = re.compile(r"\bquai (?:de la )?ligne ([A-D]|F[12])\b", re.IGNORECASE)


def cle_quai(libelle: str) -> str | None:
    """Quai desservi par un ascenseur, normalisé : « cuire » (direction), « quai central »,
    « quai ligne d » ; None pour un accès, une mezzanine…"""
    if terminus := direction_quai(libelle):
        return normaliser(terminus)
    if "quai central" in normaliser(libelle):
        return "quai central"
    if correspondance := _RE_QUAI_LIGNE.search(libelle):
        return f"quai ligne {correspondance.group(1).lower()}"
    return None


def ligne_du_terminus(terminus: str) -> str | None:
    cle = normaliser(terminus)
    for debut, ligne in LIGNES_PAR_TERMINUS.items():
        if cle.startswith(debut):
            return ligne
    return None


def quai_de_la_ligne(cle: str, ligne: str) -> bool:
    """Le quai de l'inventaire (« direction Perrache (ligne A) ») sert-il ``ligne`` ?"""
    if re.search(rf"\bligne {re.escape(ligne)}\b", cle, re.IGNORECASE):
        return True
    terminus = re.search(r"direction (.+?)(?=\s*\(|$)", cle, re.IGNORECASE)
    return bool(terminus and ligne_du_terminus(terminus.group(1)) == ligne)


def alternative_hors_station(consequence: str | None) -> bool:
    return bool(consequence and _RE_SANS_ALTERNATIVE.search(consequence))


# --- lignes -----------------------------------------------------------------------------------
_RE_DIRECTION_PARTOUT = re.compile(
    r"direction (?P<terminus>.+?)(?=,| et | ou | jusqu|\s*\(|$)", re.IGNORECASE
)
_RE_LIGNE_NOMMEE = re.compile(r"(?i:\bligne|\bmétro|\bmetro)\s+([A-D])\b")
_RE_TRAMWAY = re.compile(r"\bT(\d{1,2})\b")
_RE_FUNICULAIRE = re.compile(r"\bF([12])\b")


def cle_ligne(ligne: str) -> tuple:
    """Ordre d'affichage : métros, funiculaires, tramways, puis le reste."""
    familles = {"A": 0, "B": 0, "C": 0, "D": 0, "F": 1, "T": 2}
    return (familles.get(ligne[:1], 3), len(ligne), ligne)


def lignes_equipement(libelle: str, lignes_station: list[str]) -> list[str]:
    """Lignes concernées par un équipement, d'après sa localisation.

    Exemples : « direction Cuire » -> C ; « mezzanine sur quai ligne D » -> D ;
    « correspondance … tramway T2 » dans une station du D -> D et T2. Sans indice dans le
    libellé, ce sont toutes les lignes de la station.
    """
    trouvees: set[str] = set()
    for correspondance in _RE_DIRECTION_PARTOUT.finditer(libelle):
        if ligne := ligne_du_terminus(correspondance.group("terminus")):
            trouvees.add(ligne)
    trouvees.update(m.group(1) for m in _RE_LIGNE_NOMMEE.finditer(libelle))
    trouvees.update(f"T{m.group(1)}" for m in _RE_TRAMWAY.finditer(libelle))
    trouvees.update(f"F{m.group(1)}" for m in _RE_FUNICULAIRE.finditer(libelle))
    texte = normaliser(libelle)
    if "funiculaire" in texte:
        trouvees.update(ligne for ligne in lignes_station if ligne.startswith("F"))
    if not trouvees:
        return list(lignes_station)
    if "correspondance" in texte:
        trouvees.update(lignes_station)
    trouvees.discard("?")
    return sorted(trouvees, key=cle_ligne) or list(lignes_station)


@dataclass(frozen=True, slots=True)
class Ligne:
    code: str
    nom: str
    couleur: str  # couleur de repérage, hexadécimale

    @property
    def couleur_texte(self) -> str:
        """Noir ou blanc, selon ce qui contraste le plus avec la couleur de fond."""
        return couleur_texte(self.couleur)


def _luminance(couleur: str) -> float:
    valeur = couleur.lstrip("#")
    if len(valeur) == 3:
        valeur = "".join(c * 2 for c in valeur)
    canaux = [int(valeur[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    lineaires = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in canaux]
    return 0.2126 * lineaires[0] + 0.7152 * lineaires[1] + 0.0722 * lineaires[2]


def contraste(couleur_a: str, couleur_b: str) -> float:
    clair, fonce = sorted((_luminance(couleur_a), _luminance(couleur_b)), reverse=True)
    return (clair + 0.05) / (fonce + 0.05)


def couleur_texte(fond: str) -> str:
    return max(("#000000", "#ffffff"), key=lambda texte: contraste(fond, texte))


def nom_par_defaut(ligne: str) -> str:
    if ligne.startswith("F"):
        return f"Funiculaire {ligne}"
    if ligne.startswith("T"):
        return f"Tramway {ligne}"
    if ligne == "?":
        return "Ligne non renseignée"
    return f"Métro {ligne}"


COULEUR_NEUTRE = "#575757"


def charger_lignes(chemin: Path) -> dict[str, Ligne]:
    """Lignes déclarées dans la section ``[lignes]`` du référentiel."""
    chemin = Path(chemin)
    if not chemin.exists():
        return {}
    contenu = tomllib.loads(chemin.read_text(encoding="utf-8"))
    return {
        str(code): Ligne(
            code=str(code),
            nom=valeurs.get("nom") or nom_par_defaut(str(code)),
            couleur=valeurs.get("couleur") or COULEUR_NEUTRE,
        )
        for code, valeurs in (contenu.get("lignes") or {}).items()
    }


def ligne_affichee(code: str, lignes: dict[str, Ligne]) -> Ligne:
    return lignes.get(code) or Ligne(code, nom_par_defaut(code), COULEUR_NEUTRE)


# --- référentiel ------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Detour:
    """Chemin de plain-pied qui remplace un ascenseur, au prix d'un détour à pied."""

    ascenseur: int
    distance: int  # en mètres, trajet complet sans l'ascenseur
    itineraire: str  # texte affiché, après « Itinéraire : »

    def raison(self) -> str:
        return (
            f"L'ascenseur n°{self.ascenseur} est hors service, mais un chemin sans marches "
            f"le remplace, au prix d'un détour à pied d'environ {self.distance}\u00a0m. "
            f"Itinéraire : {self.itineraire}"
        )


@dataclass(slots=True)
class StationRef:
    code: int
    nom: str
    lignes: list[str]
    #: quai -> itinéraires possibles ; un itinéraire = ascenseurs tous nécessaires (en série).
    quais: dict[str, list[list[int]]] = field(default_factory=dict)
    #: Un seul quai (central) pour les deux sens : faire demi-tour ne sert à rien.
    quai_unique: bool = False
    #: Lignes dont les deux sens partagent un quai dans la station : on y fait demi-tour
    #: sans ascenseur (voir ``demi_tours``). ``quai_unique`` vaut pour toutes les lignes.
    quais_centraux: tuple[str, ...] = ()
    #: Quais de l'inventaire d'où faire demi-tour ne mène à aucun autre quai de la même ligne
    #: (terminus à quai unique, comme la ligne B à Charpennes) : leur blocage rend la station
    #: sans accès pour les voyageurs de cette ligne.
    quais_sans_demi_tour: tuple[str, ...] = ()
    #: Ascenseurs dont la panne n'impose qu'un détour à pied, par numéro.
    detours: dict[int, Detour] = field(default_factory=dict)

    @property
    def inventaire_verifie(self) -> bool:
        return bool(self.quais)

    def quai_central(self, ligne: str) -> bool:
        """Les deux sens de ``ligne`` partagent-ils un quai dans cette station ?"""
        return self.quai_unique or ligne in self.quais_centraux


def charger_referentiel(chemin: Path) -> dict[int, StationRef]:
    chemin = Path(chemin)
    if not chemin.exists():
        return {}
    contenu = tomllib.loads(chemin.read_text(encoding="utf-8"))
    referentiel: dict[int, StationRef] = {}
    for code, valeurs in (contenu.get("stations") or {}).items():
        quais = {
            quai: [[r] if isinstance(r, int) else [int(x) for x in r] for r in itineraires]
            for quai, itineraires in (valeurs.get("quais") or {}).items()
        }
        sans_demi_tour = tuple(valeurs.get("quais_sans_demi_tour") or ())
        if inconnus := [q for q in sans_demi_tour if q not in quais]:
            raise ValueError(
                f"stations.{code}.quais_sans_demi_tour : quai absent de l'inventaire : "
                + ", ".join(inconnus)
            )
        referentiel[int(code)] = StationRef(
            code=int(code),
            nom=valeurs.get("nom", f"Station {code}"),
            lignes=list(valeurs.get("lignes") or []),
            quais=quais,
            quai_unique=bool(valeurs.get("quai_unique", False)),
            quais_centraux=tuple(str(ligne) for ligne in valeurs.get("quai_central") or ()),
            quais_sans_demi_tour=sans_demi_tour,
            detours={
                int(d["ascenseur"]): Detour(
                    ascenseur=int(d["ascenseur"]),
                    distance=int(d["distance"]),
                    itineraire=str(d["itineraire"]),
                )
                for d in valeurs.get("detours") or []
            },
        )
    return referentiel


# --- état des stations ------------------------------------------------------------------------
@dataclass(slots=True)
class EtatStation:
    code: int
    nom: str
    lignes: list[str]
    niveau: str  # SANS_ACCES, DEMI_TOUR ou GENE
    verifie: bool  # True si fondé sur l'inventaire complet du référentiel
    raisons: list[str]
    ascenseurs: list[Indisponibilite]
    escaliers: list[Indisponibilite]

    @property
    def equipements(self) -> list[Indisponibilite]:
        return self.ascenseurs + self.escaliers


def lignes_indispo(indispo: Indisponibilite, referentiel: dict[int, StationRef]) -> list[str]:
    """Lignes concernées par l'équipement (« ? » si rien ne permet de le savoir)."""
    ref = referentiel.get(indispo.code_station)
    lignes_station = list(ref.lignes) if ref and ref.lignes else []
    return lignes_equipement(indispo.equipement, lignes_station) or ["?"]


def lignes_de(code: int, indispos: list[Indisponibilite], referentiel: dict[int, StationRef]):
    if code in referentiel and referentiel[code].lignes:
        return referentiel[code].lignes
    deduites = {ligne for i in indispos for ligne in lignes_equipement(i.equipement, [])}
    return sorted(deduites, key=cle_ligne) or ["?"]


def etats_stations(
    en_cours: list[Indisponibilite],
    referentiel: dict[int, StationRef],
    quais_connus: dict[int, dict[str, set[int]]] | None = None,
) -> list[EtatStation]:
    """État de chaque station ayant au moins un équipement hors service.

    ``quais_connus`` (voir ``equipements.quais_connus``) : ascenseurs déjà vus par quai.
    """
    quais_connus = quais_connus or {}
    par_station: dict[int, list[Indisponibilite]] = {}
    for indispo in en_cours:
        par_station.setdefault(indispo.code_station, []).append(indispo)

    etats = []
    for code, indispos in par_station.items():
        ascenseurs = sorted(
            (i for i in indispos if i.est_ascenseur), key=lambda i: i.code_equipement
        )
        escaliers = sorted(
            (i for i in indispos if not i.est_ascenseur), key=lambda i: i.code_equipement
        )
        ref = referentiel.get(code)
        # Un ascenseur doublé d'un détour à pied ne bloque pas la station.
        detours = [
            ref.detours[i.code_equipement]
            for i in ascenseurs
            if ref is not None and i.code_equipement in ref.detours
        ]
        bloquants = [i for i in ascenseurs if not ref or i.code_equipement not in ref.detours]
        if ref is not None and ref.inventaire_verifie:
            niveau, raisons = _selon_inventaire(ref, {i.code_equipement for i in bloquants})
            verifie = True
        elif ref is not None and ref.quais_centraux and not ref.quai_unique:
            niveau, raisons = _avec_quais_centraux(
                bloquants, quais_connus.get(code), ref.quais_centraux
            )
            verifie = False
        else:
            niveau, raisons = _selon_signaux(
                bloquants, quais_connus.get(code), quai_unique=bool(ref and ref.quai_unique)
            )
            verifie = False
        if detours:
            if niveau == GENE:
                niveau = DETOUR
                raisons = [d.raison() for d in detours] + raisons
            else:
                raisons += [d.raison() for d in detours]
        if not ascenseurs and escaliers:
            raisons.append("Seuls des escaliers mécaniques sont hors service.")
        etats.append(
            EtatStation(
                code=code,
                nom=ref.nom if ref else indispos[0].nom_station,
                lignes=lignes_de(code, indispos, referentiel),
                niveau=niveau,
                verifie=verifie,
                raisons=raisons,
                ascenseurs=ascenseurs,
                escaliers=escaliers,
            )
        )
    etats.sort(key=lambda e: (ORDRE_NIVEAUX[e.niveau], normaliser(e.nom)))
    return etats


def _selon_inventaire(ref: StationRef, hors_service: set[int]) -> tuple[str, list[str]]:
    bloques = [
        quai
        for quai, itineraires in ref.quais.items()
        if not any(all(code not in hors_service for code in it) for it in itineraires)
    ]
    if bloques and len(bloques) == len(ref.quais):
        return SANS_ACCES, ["Aucun quai ne permet de rejoindre la surface en ascenseur."]
    if impasses := [quai for quai in bloques if quai in ref.quais_sans_demi_tour]:
        return SANS_ACCES, [
            f"Pas de sortie en ascenseur depuis le quai {quai}, seul quai de sa ligne dans la "
            "station : faire demi-tour ne permet pas de sortir."
            for quai in impasses
        ]
    # Tous les quais d'une ligne bloqués : faire demi-tour ramène sur un quai bloqué.
    lignes_bloquees = []
    for ligne in ref.lignes:
        quais_ligne = [quai for quai in ref.quais if quai_de_la_ligne(quai, ligne)]
        if len(quais_ligne) >= 2 and all(quai in bloques for quai in quais_ligne):
            lignes_bloquees.append((ligne, quais_ligne))
    if lignes_bloquees:
        return SANS_ACCES, [
            f"Aucun quai de la ligne {ligne} ne permet de rejoindre la surface en ascenseur "
            f"({', '.join(quais)}) : faire demi-tour ne permet pas de sortir."
            for ligne, quais in lignes_bloquees
        ]
    if bloques:
        return DEMI_TOUR, [
            f"Pas de sortie en ascenseur depuis le quai {quai} : il faut faire demi-tour "
            "à la station suivante pour sortir par l'autre quai."
            for quai in bloques
        ]
    return GENE, (
        ["Un autre ascenseur permet encore de sortir de chaque quai."] if hors_service else []
    )


def _selon_signaux(
    ascenseurs: list[Indisponibilite],
    connus: dict[str, set[int]] | None = None,
    quai_unique: bool = False,
) -> tuple[str, list[str]]:
    """Détection automatique, sur l'hypothèse « un ascenseur par quai ».

    ``connus`` : quai (nom normalisé) -> ascenseurs déjà vus sur ce quai dans l'historique.
    Un quai n'est bloqué que si tous ses ascenseurs connus sont hors service.
    ``quai_unique`` : les deux sens partagent un quai central (déclaré dans stations.toml).
    """
    if not ascenseurs:
        return GENE, []
    connus = connus or {}
    if quai_unique:
        return _quai_unique(ascenseurs, connus)
    hors_service = {i.code_equipement for i in ascenseurs}
    quais: dict[str, str] = {}  # quai normalisé -> terminus tel qu'affiché
    en_panne_par_quai: dict[str, set[int]] = {}
    hors_quai: list[Indisponibilite] = []
    for indispo in ascenseurs:
        if terminus := direction_quai(indispo.equipement):
            cle = normaliser(terminus)
            quais.setdefault(cle, terminus)
            en_panne_par_quai.setdefault(cle, set()).add(indispo.code_equipement)
        else:
            hors_quai.append(indispo)
    bloques = []
    desservis = []  # (terminus, autres ascenseurs connus en service)
    for cle, terminus in quais.items():
        autres = sorted((connus.get(cle, set()) | en_panne_par_quai[cle]) - hors_service)
        if autres:
            desservis.append((terminus, autres))
        else:
            bloques.append(terminus)

    raisons = []
    if len(bloques) >= 2:
        noms = " et ".join(f"direction {t}" for t in bloques)
        raisons.append(
            f"Les ascenseurs des deux quais ({noms}) sont hors service : faire demi-tour "
            "à la station suivante ne permet pas de sortir."
        )
    # Un ascenseur hors des quais (mezzanine -> rue…) sans solution dans la station.
    for indispo in hors_quai:
        if alternative_hors_station(indispo.consequence):
            raisons.append(
                f"Pour l'ascenseur n°{indispo.code_equipement}, l'exploitant n'indique pas "
                f"d'alternative dans la station : « {indispo.consequence} »"
            )
    if raisons:
        return SANS_ACCES, raisons
    autres_raisons = [
        f"Le quai direction {terminus} reste desservi par "
        + ("l'ascenseur" if len(autres) == 1 else "les ascenseurs")
        + " n°"
        + ", ".join(map(str, autres))
        + ", déjà vu sur ce quai."
        for terminus, autres in desservis
    ]
    if bloques:
        return DEMI_TOUR, [
            f"Pas d'ascenseur depuis le quai direction {bloques[0]} : il faut aller à la "
            "station suivante et revenir pour sortir par le quai opposé."
        ] + autres_raisons
    if autres_raisons:
        return GENE, autres_raisons
    return GENE, [
        "Ascenseur hors service sur un accès, une correspondance ou un parc relais, "
        "et non sur un quai."
    ]


def _ligne_centrale(cle: str, centrales: tuple[str, ...]) -> str | None:
    """Ligne à quai central dont ``cle`` (voir ``cle_quai``) désigne le quai."""
    if cle == "quai central":
        return centrales[0] if len(centrales) == 1 else None
    if cle.startswith("quai ligne "):
        ligne = cle.removeprefix("quai ligne ").upper()
    else:
        ligne = ligne_du_terminus(cle)
    return ligne if ligne in centrales else None


def _avec_quais_centraux(
    ascenseurs: list[Indisponibilite],
    connus: dict[str, set[int]] | None,
    centrales: tuple[str, ...],
) -> tuple[str, list[str]]:
    """Station où certaines lignes ont un quai central (Bellecour, ligne D) et d'autres des
    quais latéraux : chaque quai central est évalué à part, le reste par ``_selon_signaux``.

    Un quai central dessert les deux sens : bloqué, faire demi-tour ne sert à rien et la
    station est sans accès pour cette ligne.
    """
    connus = connus or {}
    hors_service = {i.code_equipement for i in ascenseurs}
    par_ligne: dict[str, set[int]] = {}
    autres: list[Indisponibilite] = []
    for indispo in ascenseurs:
        cle = cle_quai(indispo.equipement)
        if cle and (ligne := _ligne_centrale(cle, centrales)):
            par_ligne.setdefault(ligne, set()).add(indispo.code_equipement)
        else:
            autres.append(indispo)
    niveau, raisons = _selon_signaux(autres, connus)
    bloques, desservis = [], []
    for ligne in sorted(par_ligne, key=cle_ligne):
        quai = set(par_ligne[ligne])
        for cle, codes in connus.items():
            if _ligne_centrale(cle, centrales) == ligne:
                quai |= codes
        if restants := sorted(quai - hors_service):
            desservis.append(
                f"Le quai central de la ligne {ligne} reste desservi par "
                + ("l'ascenseur" if len(restants) == 1 else "les ascenseurs")
                + " n°"
                + ", ".join(map(str, restants))
                + ", déjà vu sur ce quai."
            )
        else:
            bloques.append(
                f"Pas d'ascenseur en service depuis le quai central de la ligne {ligne}, qui "
                "dessert les deux sens : faire demi-tour ne permet pas de sortir."
            )
    if bloques:
        return SANS_ACCES, bloques + (raisons if niveau == SANS_ACCES else []) + desservis
    if not autres and desservis:
        return GENE, desservis
    return niveau, raisons + desservis


def _quai_unique(
    ascenseurs: list[Indisponibilite], connus: dict[str, set[int]]
) -> tuple[str, list[str]]:
    """Station à quai central : tous les ascenseurs de quai desservent le même quai."""
    hors_service = {i.code_equipement for i in ascenseurs}
    de_quai = {i.code_equipement for i in ascenseurs if direction_quai(i.equipement)}
    hors_quai = [i for i in ascenseurs if not direction_quai(i.equipement)]
    raisons = [
        f"Pour l'ascenseur n°{i.code_equipement}, l'exploitant n'indique pas "
        f"d'alternative dans la station : « {i.consequence} »"
        for i in hors_quai
        if alternative_hors_station(i.consequence)
    ]
    if de_quai:
        autres = sorted(set().union(*connus.values(), de_quai) - hors_service)
        if not autres:
            raisons.insert(
                0,
                "L'ascenseur du quai est hors service, et ce quai unique dessert les deux sens : "
                "faire demi-tour ne permet pas de sortir.",
            )
        else:
            return (
                (SANS_ACCES, raisons)
                if raisons
                else (
                    GENE,
                    [f"Le quai reste desservi par l'ascenseur n°{', '.join(map(str, autres))}."],
                )
            )
    if raisons:
        return SANS_ACCES, raisons
    return GENE, [
        "Ascenseur hors service sur un accès, une correspondance ou un parc relais, "
        "et non sur le quai."
    ]

"""Génération du site statique (GitHub Pages)."""

import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta
from importlib import resources
from pathlib import Path

from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape
from markupsafe import Markup, escape

from . import FUSEAU, demi_tours, equipements, interruptions, stats
from .arrets import URL_FICHE_ARRETS, URL_LICENCE_OUVERTE
from .historique import URL_FICHE_SOURCE, URL_LICENCE, Collecte, Historique, Indisponibilite
from .interruptions import Interruption
from .stations import (
    DEMI_TOUR,
    DETOUR,
    SANS_ACCES,
    EtatStation,
    Ligne,
    StationRef,
    cle_ligne,
    ligne_affichee,
    lignes_de,
    lignes_indispo,
)
from .trafic import URL_FICHE_TRAFIC

#: Nom du site : volontairement neutre, sans marque.
NOM_SITE = "Ascenseurs en panne à Lyon"
#: Au-delà, le graphique et le tableau ne gardent qu'une collecte par jour.
DUREE_COLLECTES_DETAILLEES = timedelta(days=7)
#: État en temps réel publié par l'exploitant (lien simple, sans reprise de contenu).
URL_TEMPS_REEL = (
    "https://www.tcl.fr/se-deplacer/disponibilite-des-ascenseurs-et-escaliers-mecaniques"
)
#: Numéro du service client du réseau, menu « ascenseurs et escaliers mécaniques ».
TELEPHONE_RESEAU = "04 26 10 12 12"

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]  # fmt: skip
MOIS_ABREGES = [
    "janv.", "févr.", "mars", "avr.", "mai", "juin",
    "juil.", "août", "sept.", "oct.", "nov.", "déc.",
]  # fmt: skip

#: Sur l'accueil, nombre de pannes repoussées listées avant le lien vers le tableau complet.
NB_REPORTEES_ACCUEIL = 5

NAVIGATION = [
    ("accueil", "index.html", "Accueil"),
    ("en_cours", "en-cours.html", "Pannes en cours"),
    ("historique", "historique.html", "Historique"),
    ("statistiques", "statistiques.html", "Statistiques"),
    ("methode", "methode.html", "Méthode"),
]


# --- mise en forme ----------------------------------------------------------------------------
def _jour(d: datetime) -> str:
    return "1er" if d.day == 1 else str(d.day)


def _a_minuit(d: datetime) -> bool:
    return d.hour == 0 and d.minute == 0


def date_longue(d: datetime | None) -> str:
    if d is None:
        return "non communiquée"
    d = d.astimezone(FUSEAU)
    texte = f"{JOURS[d.weekday()]} {_jour(d)} {MOIS[d.month - 1]} {d.year}"
    return texte if _a_minuit(d) else f"{texte} à {d.hour}\u00a0h\u00a0{d.minute:02d}"


def date_courte(d: datetime | None) -> str:
    if d is None:
        return "—"
    d = d.astimezone(FUSEAU)
    texte = f"{_jour(d)}\u00a0{MOIS_ABREGES[d.month - 1]}\u00a0{d.year}"
    return texte if _a_minuit(d) else f"{texte}, {d.hour}\u00a0h\u00a0{d.minute:02d}"


def iso(d: datetime | None) -> str:
    return d.isoformat(timespec="minutes") if d else ""


def duree(td: timedelta | None) -> str:
    if td is None:
        return "—"
    secondes = abs(int(td.total_seconds()))
    jours, reste = divmod(secondes, 86400)
    heures, reste = divmod(reste, 3600)
    minutes = reste // 60
    # Espaces insécables : un nombre n'est jamais séparé de son unité en fin de ligne.
    if jours >= 2:
        return f"{jours}\u00a0jours"
    if jours == 1:
        return f"1\u00a0jour et {heures}\u00a0h" if heures else "1\u00a0jour"
    if heures:
        return f"{heures}\u00a0h\u00a0{minutes:02d}" if minutes else f"{heures}\u00a0h"
    return f"{minutes}\u00a0min"


def ecart(td: timedelta | None) -> str:
    """Écart signé : « +12 jours », « −3 h »."""
    if td is None:
        return "—"
    if td == timedelta(0):
        return "inchangée"
    return ("+" if td > timedelta(0) else "−") + duree(td)


def pluriel(n: int, singulier: str, pluriel_: str | None = None) -> str:
    return f"{n} {singulier if n < 2 else (pluriel_ or singulier + 's')}"


def type_libelle(indispo: Indisponibilite) -> str:
    return "Ascenseur" if indispo.est_ascenseur else "Escalier mécanique"


def pourcentage(valeur: float | None) -> str:
    return "—" if valeur is None else f"{valeur:.0f} %".replace(".", ",")


# --- graphique --------------------------------------------------------------------------------
def collectes_affichees(collectes: list[Collecte], maintenant: datetime) -> list[Collecte]:
    """Toutes les collectes récentes, puis la dernière de chaque jour au-delà.

    Sans ce tri, la page des statistiques grossirait de plus de 10 000 collectes par an.
    """
    limite = maintenant - DUREE_COLLECTES_DETAILLEES
    anciennes = {c.horodatage.date(): c for c in collectes if c.horodatage < limite}
    return [*anciennes.values(), *(c for c in collectes if c.horodatage >= limite)]


def graphique_collectes(collectes: list[Collecte]) -> Markup | None:
    """Courbes en escalier du nombre d'équipements hors service à chaque collecte (SVG)."""
    if len(collectes) < 2:
        return None
    largeur, hauteur = 720, 280
    gauche, droite, haut, bas = 44, 110, 16, 36
    debut, fin = collectes[0].horodatage, collectes[-1].horodatage
    etendue = max((fin - debut).total_seconds(), 1)
    maximum = max(max(c.ascenseurs, c.escaliers) for c in collectes)
    pas = next(p for p in (1, 2, 5, 10, 20, 25, 50, 100) if maximum / p <= 6)
    plafond = max(pas, -(-maximum // pas) * pas)

    def x(d: datetime) -> float:
        return gauche + (d - debut).total_seconds() / etendue * (largeur - gauche - droite)

    def y(v: int) -> float:
        return haut + (1 - v / plafond) * (hauteur - haut - bas)

    def escalier(valeurs: list[int]) -> str:
        points = [f"M{x(collectes[0].horodatage):.1f},{y(valeurs[0]):.1f}"]
        for collecte, avant, valeur in zip(collectes[1:], valeurs, valeurs[1:], strict=False):
            abscisse = x(collecte.horodatage)
            points.append(f"H{abscisse:.1f}")
            if valeur != avant:
                points.append(f"V{y(valeur):.1f}")
        return " ".join(points)

    series = [
        ("ascenseurs", "Ascenseurs", [c.ascenseurs for c in collectes]),
        ("escaliers", "Escaliers mécaniques", [c.escaliers for c in collectes]),
    ]
    morceaux = [
        f'<svg class="graphique" viewBox="0 0 {largeur} {hauteur}" role="img" '
        f'aria-labelledby="graphique-titre graphique-desc" preserveAspectRatio="xMidYMid meet">',
        '<title id="graphique-titre">Équipements hors service à chaque collecte</title>',
        f'<desc id="graphique-desc">Du {date_courte(debut)} au {date_courte(fin)}. '
        "Une seule collecte par jour au-delà de 7 jours. "
        "Les valeurs détaillées figurent dans le tableau qui suit.</desc>",
    ]
    for valeur in range(0, plafond + 1, pas):
        ordonnee = y(valeur)
        morceaux.append(
            f'<line class="grille" x1="{gauche}" x2="{largeur - droite}" '
            f'y1="{ordonnee:.1f}" y2="{ordonnee:.1f}"/>'
            f'<text class="axe" x="{gauche - 8}" y="{ordonnee + 4:.1f}" '
            f'text-anchor="end">{valeur}</text>'
        )
    graduations = [debut, debut + (fin - debut) / 2, fin]
    for position, date in zip(("start", "middle", "end"), graduations, strict=True):
        morceaux.append(
            f'<text class="axe" x="{x(date):.1f}" y="{hauteur - 12}" '
            f'text-anchor="{position}">{escape(date_courte(date.replace(hour=0, minute=0)))}</text>'
        )
    # Étiquettes directes en bout de courbe, écartées si elles se chevauchent.
    positions = [y(valeurs[-1]) for _, _, valeurs in series]
    if abs(positions[0] - positions[1]) < 16:
        haute = 0 if positions[0] <= positions[1] else 1
        milieu = (positions[0] + positions[1]) / 2
        positions[haute], positions[1 - haute] = milieu - 8, milieu + 8
    dernier_x = x(fin)
    for (classe, libelle, valeurs), position in zip(series, positions, strict=True):
        morceaux.append(f'<path class="serie serie-{classe}" d="{escalier(valeurs)}"/>')
        morceaux.append(
            f'<circle class="point serie-{classe}" cx="{dernier_x:.1f}" '
            f'cy="{y(valeurs[-1]):.1f}" r="4"/>'
            f'<text class="etiquette-serie" x="{dernier_x + 8:.1f}" y="{position + 4:.1f}">'
            f"{escape(libelle.split()[0])} : {valeurs[-1]}</text>"
        )
    # Zones de survol (une par collecte) pour l'infobulle.
    bornes = [x(c.horodatage) for c in collectes]
    for index, collecte in enumerate(collectes):
        gauche_zone = gauche if index == 0 else (bornes[index - 1] + bornes[index]) / 2
        droite_zone = (
            largeur - droite
            if index == len(collectes) - 1
            else (bornes[index] + bornes[index + 1]) / 2
        )
        morceaux.append(
            f'<rect class="zone" x="{gauche_zone:.1f}" y="{haut}" '
            f'width="{max(droite_zone - gauche_zone, 1):.1f}" height="{hauteur - haut - bas}" '
            f'data-x="{bornes[index]:.1f}" data-date="{escape(date_longue(collecte.horodatage))}" '
            f'data-ascenseurs="{collecte.ascenseurs}" data-escaliers="{collecte.escaliers}"/>'
        )
    morceaux.append(
        f'<line class="reticule" x1="0" x2="0" y1="{haut}" y2="{hauteur - bas}" '
        'style="display:none"/></svg>'
    )
    return Markup("".join(morceaux))


# --- préparation des pages --------------------------------------------------------------------
class Contexte:
    """Ce que les gabarits doivent savoir des lignes et des stations."""

    def __init__(self, referentiel: dict[int, StationRef], lignes: dict[str, Ligne]):
        self.referentiel = referentiel
        self.lignes = lignes

    def ligne(self, code: str) -> Ligne:
        return ligne_affichee(code, self.lignes)

    def lignes_texte(self, codes: list[str]) -> str:
        noms = [self.ligne(code).nom for code in codes]
        if not noms:
            return ""
        return noms[0] if len(noms) == 1 else ", ".join(noms[:-1]) + " et " + noms[-1]

    def lignes_station(self, code_station: int) -> list[str]:
        ref = self.referentiel.get(code_station)
        return list(ref.lignes) if ref and ref.lignes else []

    def lignes_de(self, indispo: Indisponibilite) -> list[str]:
        """Lignes concernées par l'équipement (« ? » si rien ne permet de le savoir)."""
        return lignes_indispo(indispo, self.referentiel)

    def nom_station(self, indispo: Indisponibilite) -> str:
        ref = self.referentiel.get(indispo.code_station)
        return ref.nom if ref else indispo.nom_station


def _par_ligne(etats: list[EtatStation], contexte: Contexte) -> list[tuple[str, list[tuple]]]:
    """Ligne -> [(état de la station, équipements de la station concernant cette ligne)]."""
    groupes: dict[str, dict[int, tuple[EtatStation, list[Indisponibilite]]]] = {}
    for etat in etats:
        for indispo in etat.equipements:
            for ligne in contexte.lignes_de(indispo):
                stations = groupes.setdefault(ligne, {})
                stations.setdefault(etat.code, (etat, []))[1].append(indispo)
    return [
        (ligne, sorted(groupes[ligne].values(), key=lambda paire: paire[0].nom))
        for ligne in sorted(groupes, key=cle_ligne)
    ]


def _sections_lignes(
    par_ligne: list[tuple[str, list[tuple]]],
    interruptions_actives: list[tuple[Interruption, list[Indisponibilite]]],
    contexte: Contexte,
) -> list[tuple[str, list[tuple], list[tuple[Interruption, list[Indisponibilite]]]]]:
    """Sections de la page des pannes en cours : (ligne, stations, interruptions de la ligne
    avec ses équipements fermés). Une ligne arrêtée sans autre panne a aussi sa section."""
    stations = dict(par_ligne)
    arrets: dict[str, list[tuple[Interruption, list[Indisponibilite]]]] = {}
    for interruption, fermes in interruptions_actives:
        for ligne in interruption.lignes:
            fermes_ligne = [i for i in fermes if ligne in contexte.lignes_de(i)]
            arrets.setdefault(ligne, []).append((interruption, fermes_ligne))
    return [
        (ligne, stations.get(ligne, []), arrets.get(ligne, []))
        for ligne in sorted(stations.keys() | arrets.keys(), key=cle_ligne)
    ]


def _resume_lignes(par_ligne: list[tuple[str, list[tuple]]]) -> list[tuple[str, int, int]]:
    """Ligne -> (ascenseurs, escaliers hors service) ; une correspondance compte pour chacune."""
    resume = []
    for ligne, stations in par_ligne:
        indispos = [i for _, equipements in stations for i in equipements]
        ascenseurs = sum(1 for i in indispos if i.est_ascenseur)
        resume.append((ligne, ascenseurs, len(indispos) - ascenseurs))
    return resume


def _lignes_des_equipements(indispos: list[Indisponibilite], contexte: Contexte) -> list[str]:
    codes = {ligne for i in indispos for ligne in contexte.lignes_de(i)}
    return sorted(codes, key=cle_ligne)


@dataclass(slots=True)
class Etape:
    """Une ligne de la chronologie des annonces d'un épisode."""

    observee_le: datetime
    debut: datetime | None  # date de début annoncée à ce moment
    fin: datetime | None  # date de remise en service annoncée à ce moment
    premiere: bool
    fin_modifiee: bool
    changement_fin: timedelta | None  # écart signé avec l'annonce précédente
    debut_modifie: bool
    ancien_debut: datetime | None
    largeur: int = 0  # longueur relative du décalage, pour la barre visuelle (0 à 100)


def chronologie(indispo: Indisponibilite) -> list[Etape]:
    """Annonces successives (début et remise en service), une étape par changement."""
    instants = sorted(
        {p.observee_le for p in indispo.previsions} | {d.observe_le for d in indispo.debuts}
    )
    etapes: list[Etape] = []
    fin_precedente = debut_precedent = None
    for rang, instant in enumerate(instants):
        fins = [p.fin_prevue for p in indispo.previsions if p.observee_le <= instant]
        debuts = [d.debut for d in indispo.debuts if d.observe_le <= instant]
        fin = fins[-1] if fins else None
        debut = debuts[-1] if debuts else indispo.debut_indispo
        fin_modifiee = rang > 0 and fin != fin_precedente
        debut_modifie = rang > 0 and debut != debut_precedent
        changement = fin - fin_precedente if fin_modifiee and fin and fin_precedente else None
        etapes.append(
            Etape(
                observee_le=instant,
                debut=debut,
                fin=fin,
                premiere=rang == 0,
                fin_modifiee=fin_modifiee,
                changement_fin=changement,
                debut_modifie=debut_modifie,
                ancien_debut=debut_precedent if debut_modifie else None,
            )
        )
        fin_precedente, debut_precedent = fin, debut
    plus_grand = max(
        (abs(e.changement_fin.total_seconds()) for e in etapes if e.changement_fin), default=0
    )
    for etape in etapes:
        if etape.changement_fin and plus_grand:
            etape.largeur = max(
                4, round(abs(etape.changement_fin.total_seconds()) / plus_grand * 100)
            )
    return etapes


def _cle_decalages(indispo: Indisponibilite) -> tuple:
    return (indispo.nb_reports, indispo.decalage_total or timedelta(0), indispo.nb_debuts_modifies)


def environnement(contexte: Contexte | None = None) -> Environment:
    contexte = contexte or Contexte({}, {})
    env = Environment(
        loader=PackageLoader("ascenseurs_lyon", "gabarits"),
        autoescape=select_autoescape(["html"]),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters.update(
        date_longue=date_longue,
        date_courte=date_courte,
        iso=iso,
        duree=duree,
        ecart=ecart,
        lignes_texte=contexte.lignes_texte,
        type_libelle=type_libelle,
        pourcentage=pourcentage,
    )
    env.globals.update(
        pluriel=pluriel,
        NAVIGATION=NAVIGATION,
        NOM_SITE=NOM_SITE,
        URL_TEMPS_REEL=URL_TEMPS_REEL,
        URL_LICENCE=URL_LICENCE,
        URL_SOURCE=URL_FICHE_SOURCE,
        URL_SOURCE_ARRETS=URL_FICHE_ARRETS,
        URL_SOURCE_TRAFIC=URL_FICHE_TRAFIC,
        URL_LICENCE_OUVERTE=URL_LICENCE_OUVERTE,
        TELEPHONE_RESEAU=TELEPHONE_RESEAU,
        ligne=contexte.ligne,
        lignes_de=contexte.lignes_de,
        lignes_des_equipements=lambda indispos: _lignes_des_equipements(indispos, contexte),
        nom_station=contexte.nom_station,
        changements_bloques=lambda indispo: [],
    )
    return env


def generer(
    historique: Historique,
    referentiel: dict[int, StationRef],
    sortie: Path,
    maintenant: datetime,
    lignes: dict[str, Ligne] | None = None,
    arrets_lignes: list[Interruption] | None = None,
) -> list[Path]:
    """Écrit le site complet dans ``sortie`` et renvoie la liste des fichiers produits.

    ``arrets_lignes`` : interruptions de ligne ; les équipements fermés pendant l'une d'elles
    sont écartés des chiffres, des stations sans accès et des statistiques.
    """
    arrets_lignes = arrets_lignes or []
    sortie = Path(sortie)
    if sortie.exists():
        shutil.rmtree(sortie)
    (sortie / "equipements").mkdir(parents=True)
    contexte = Contexte(referentiel, lignes or {})
    env = environnement(contexte)
    fichiers: list[Path] = []

    quais = equipements.quais_connus(equipements.inventaire(historique.indisponibilites))
    comptees, ecartees = interruptions.separer(
        historique.indisponibilites, arrets_lignes, contexte.lignes_de, maintenant
    )
    # Vue des épisodes comptés : accueil, historique et statistiques n'utilisent qu'elle.
    vue = Historique(comptees, historique.collectes)
    en_cours = vue.en_cours
    etats = interruptions.etats_comptes(en_cours, referentiel, quais, arrets_lignes, maintenant)
    # Alternatives de l'exploitant qui font changer de quai là où un ascenseur est en panne.
    verificateur = demi_tours.Verificateur(
        en_cours, referentiel, quais, historique.indisponibilites, contexte.lignes_de
    )
    bloques = {i.id: verificateur.changements_bloques(i) for i in en_cours}
    env.globals["changements_bloques"] = lambda indispo: bloques.get(indispo.id, [])
    ecarte = {indispo.id: interruption for indispo, interruption in ecartees}
    comptes = {i.id: i for i in comptees}  # copies tronquées comprises
    tronque = {
        i.id: interruption
        for i in historique.indisponibilites
        if i.id not in ecarte
        and (interruption := interruptions.interruption_de(i, contexte.lignes_de(i), arrets_lignes))
    }
    commun = {
        "maintenant": maintenant,
        "genere_le": maintenant,
        "derniere_collecte": historique.derniere_collecte,
    }

    def ecrire(chemin: str, gabarit: str, racine: str = "", **contexte_page):
        page = env.get_template(gabarit).render(racine=racine, **commun, **contexte_page)
        cible = sortie / chemin
        cible.write_text(page, encoding="utf-8")
        fichiers.append(cible)

    # Partagés par l'accueil (l'essentiel) et la page des pannes en cours (le détail).
    reportees = sorted(
        (i for i in en_cours if i.nb_reports or i.nb_debuts_modifies),
        key=_cle_decalages,
        reverse=True,
    )
    par_ligne = _par_ligne(etats, contexte)
    interruptions_actives = [
        (
            interruption,
            sorted(
                (i for i, x in ecartees if x.comprend(interruption) and i.en_cours),
                key=lambda i: (contexte.nom_station(i), i.code_equipement),
            ),
        )
        for interruption in arrets_lignes
        if interruption.active(maintenant)
        or any(x.comprend(interruption) and i.en_cours for i, x in ecartees)
    ]
    sans_acces = [e for e in etats if e.niveau == SANS_ACCES]
    # Stations sans accès comprises : le bloc se lit seul, même si leur carte le dit déjà.
    alternatives = sorted(
        ((i, bloques[i.id]) for i in en_cours if bloques[i.id]),
        key=lambda paire: (
            min(cle_ligne(ligne) for ligne in contexte.lignes_de(paire[0])),
            contexte.nom_station(paire[0]),
            paire[0].code_equipement,
        ),
    )
    ecrire(
        "index.html",
        "index.html",
        page="accueil",
        nb_ascenseurs=sum(1 for i in en_cours if i.est_ascenseur),
        nb_escaliers=sum(1 for i in en_cours if not i.est_ascenseur),
        sans_acces=sans_acces,
        demi_tour=[e for e in etats if e.niveau in (DEMI_TOUR, DETOUR)],
        alternatives=alternatives,
        ids_compromis={i.id for i, _ in alternatives},
        reportees=reportees,
        nb_reportees_accueil=NB_REPORTEES_ACCUEIL,
        resume_lignes=_resume_lignes(par_ligne),
    )
    ecrire(
        "en-cours.html",
        "en_cours.html",
        page="en_cours",
        reportees=reportees,
        sections=_sections_lignes(par_ligne, interruptions_actives, contexte),
    )
    ecrire(
        "historique.html",
        "historique.html",
        page="historique",
        indisponibilites=sorted(
            vue.indisponibilites, key=lambda i: (i.debut, i.code_equipement), reverse=True
        ),
        nb_ecartees=len(ecartees),
    )
    statistiques = stats.calculer(vue, maintenant)
    for station in statistiques.stations_ascenseurs:
        if station.code in referentiel:
            station.nom = referentiel[station.code].nom
    affichees = collectes_affichees(historique.collectes, maintenant)
    ecrire(
        "statistiques.html",
        "statistiques.html",
        page="statistiques",
        stats=statistiques,
        graphique=graphique_collectes(affichees),
        collectes=affichees,
    )
    ecrire("methode.html", "methode.html", page="methode")

    for code, episodes in historique.par_equipement().items():
        episodes = sorted(episodes, key=lambda i: i.premiere_observation, reverse=True)
        recent = episodes[0]
        ecrire(
            f"equipements/{code}.html",
            "equipement.html",
            racine="../",
            page="",
            recent=recent,
            lignes_station=lignes_de(recent.code_station, episodes, referentiel),
            episodes=[
                (
                    i,
                    chronologie(i),
                    episodes[rang + 1] if rang + 1 < len(episodes) else None,
                    ecarte.get(i.id),
                    tronque.get(i.id),
                )
                for rang, i in enumerate(episodes)
            ],
            nb_ecartes=sum(1 for i in episodes if i.id in ecarte),
            avec_interruption=any(i.id in ecarte or i.id in tronque for i in episodes),
            duree_cumulee=sum(
                (comptes[i.id].duree(maintenant) for i in episodes if i.id in comptes),
                timedelta(0),
            ),
        )

    for nom in ("style.css", "graphique.js", "theme.js"):
        cible = sortie / nom
        cible.write_bytes(resources.files("ascenseurs_lyon").joinpath("statique", nom).read_bytes())
        fichiers.append(cible)
    (sortie / ".nojekyll").write_text("", encoding="utf-8")
    return fichiers

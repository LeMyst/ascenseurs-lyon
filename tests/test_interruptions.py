import shutil
import subprocess
from dataclasses import replace
from datetime import timedelta

import pytest

from ascenseurs_lyon import historique as hist_module
from ascenseurs_lyon.__main__ import main
from ascenseurs_lyon.historique import (
    Historique,
    Prevision,
    ajouter_collecte,
    appliquer_releve,
)
from ascenseurs_lyon.interruptions import (
    ANNONCEE,
    DECLAREE,
    DETECTEE,
    Interruption,
    alertes_reouverture,
    charger,
    etats_comptes,
    fusionner,
    neutraliser_stations,
    recompter_collectes,
    separer,
)
from ascenseurs_lyon.site import generer
from ascenseurs_lyon.source import Alerte
from ascenseurs_lyon.stations import (
    DEMI_TOUR,
    GENE,
    SANS_ACCES,
    charger_lignes,
    etats_stations,
    lignes_indispo,
)

from .conftest import FIXTURES, RACINE, heure, sans

T1 = heure("2026-11-28T18:17")
LIGNE_C = Interruption(("C",), heure("2026-11-05T16:35"), heure("2027-03-31T00:00"), "Travaux")
FERMES_C = {571, 572, 581, 5701, 5702, 5801}


def _hotel_de_ville(releve):
    """Équipements d'Hôtel de Ville (lignes A et C), absents de l'extrait du 28/11."""
    modele = next(a for a in releve if a.code_equipement == 582)
    libelles = {
        242: "direction Vaulx-en-Velin La Soie, correspondance ligne A / ligne C direction "
        "Cuire, accès Mairie Annexe",
        2401: "du quai direction Perrache jusqu'à la sortie Opéra",
        2403: "du quai de montée ligne C jusqu'au quai ligne A direction Vaulx-en-Velin La Soie",
    }
    return [
        replace(
            modele,
            code_equipement=code,
            type_equipement="ASCENSEUR" if code < 1000 else "ESCALIER",
            code_station=24,
            nom_station="Hôtel de Ville L. Pradel",
            equipement=libelle,
            cause="Panne",
            debut_indispo=heure("2026-11-28T00:00"),
        )
        for code, libelle in libelles.items()
    ]


@pytest.fixture
def lignes_de(referentiel):
    return lambda indispo: lignes_indispo(indispo, referentiel)


@pytest.fixture
def h(releve):
    h = Historique()
    appliquer_releve(h, releve + _hotel_de_ville(releve), T1)
    return h


def _episode(h, code):
    (indispo,) = [i for i in h.indisponibilites if i.code_equipement == code]
    return indispo


# --- lecture ----------------------------------------------------------------------------------
def test_charger_le_referentiel():
    interruption, *greve = charger(RACINE / "data" / "stations.toml")
    assert {i.motif for i in greve} == {"Mouvement social"}
    assert {ligne for i in greve for ligne in i.lignes} == {"A", "B", "D", "F1", "F2"}
    assert interruption.lignes == ("C",)
    assert interruption.debut == heure("2026-11-05T16:35")
    assert interruption.fin == heure("2027-03-31T00:00")
    assert interruption.active(T1)
    assert not interruption.active(heure("2027-04-01T08:00"))


def test_charger_sans_fin(tmp_path):
    chemin = tmp_path / "stations.toml"
    chemin.write_text(
        '[[interruptions]]\nligne = "F1"\ndebut = 2027-06-01\n\n'
        '[[interruptions]]\nlignes = ["F1", "F2"]\ndebut = 2027-07-01T06:00:00\nfin = 2027-07-20\n',
        encoding="utf-8",
    )
    premiere, seconde = charger(chemin)
    assert premiere.lignes == ("F1",) and premiere.fin is None
    assert premiere.debut == heure("2027-06-01T00:00")
    assert seconde.debut == heure("2027-07-01T06:00") and seconde.nom_lignes == "lignes F1 et F2"
    assert charger(tmp_path / "absent.toml") == []


# --- épisodes ---------------------------------------------------------------------------------
def test_equipements_de_la_ligne_c_ecartes(h, lignes_de):
    comptees, ecartees = separer(h.en_cours, [LIGNE_C], lignes_de, T1)
    assert {i.code_equipement for i, _ in ecartees} == FERMES_C
    codes = {i.code_equipement for i in comptees}
    assert 582 in codes  # en panne depuis le 09/09, avant l'interruption
    assert {242, 2401, 2403} <= codes  # Hôtel de Ville : servent aussi la ligne A
    assert len(comptees) + len(ecartees) == len(h.en_cours)
    assert separer(h.en_cours, [], lignes_de, T1) == (h.en_cours, [])


def test_episode_commence_apres_la_reprise(h, lignes_de):
    indispo = replace(_episode(h, 571), debut_indispo=heure("2027-04-05T00:00"))
    indispo.premiere_observation = heure("2027-04-05T08:00")
    comptees, ecartees = separer([indispo], [LIGNE_C], lignes_de, heure("2027-04-05T10:00"))
    assert comptees == [indispo] and ecartees == []


def test_reouverture(h, lignes_de):
    fin = LIGNE_C.fin
    indispo = _episode(h, 571)
    indispo.previsions = [
        Prevision(heure("2027-01-31T20:30"), T1),
        Prevision(heure("2027-03-30T20:30"), T1 + timedelta(days=1)),  # report pendant l'arrêt
        Prevision(heure("2027-04-10T17:30"), fin + timedelta(hours=1)),  # report après
    ]
    assert indispo.nb_reports == 2

    avant = fin + timedelta(hours=47)
    comptees, ecartees = separer([indispo], [LIGNE_C], lignes_de, avant)
    assert comptees == [] and len(ecartees) == 1
    (message,) = alertes_reouverture([indispo], [LIGNE_C], lignes_de, avant)
    assert "n°571" in message and "stations.toml" in message
    assert alertes_reouverture([indispo], [LIGNE_C], lignes_de, fin - timedelta(hours=1)) == []

    apres = fin + timedelta(hours=49)
    (compte,), ecartees = separer([indispo], [LIGNE_C], lignes_de, apres)
    assert ecartees == []
    assert compte.debut == fin and compte.duree(apres) == timedelta(hours=49)
    assert compte.nb_reports == 1  # seul le report après la reprise compte
    assert compte.fin_prevue == heure("2027-04-10T17:30")
    assert indispo.debut == heure("2026-11-28T00:00")  # l'original n'est pas modifié
    assert len(indispo.previsions) == 3
    assert alertes_reouverture([indispo], [LIGNE_C], lignes_de, apres) == []

    # Terminé avant la fin des 48 h : reste écarté.
    indispo.fin_constatee = fin + timedelta(hours=10)
    indispo.derniere_observation = fin + timedelta(hours=9)
    assert separer([indispo], [LIGNE_C], lignes_de, apres)[0] == []


GREVE_B = Interruption(
    ("B",), heure("2026-12-05T04:30"), heure("2026-12-06T02:30"), "Mouvement social"
)
GREVE_A = Interruption(
    ("A", "F1"), heure("2026-12-05T04:30"), heure("2026-12-05T14:00"), "Mouvement social"
)
SOIR_GREVE = heure("2026-12-05T21:30")


def _pendant_la_greve(h, lignes, premiere="2026-12-05T08:00", debut="2026-12-05T00:00"):
    """Épisode encore en cours le soir de la grève, sur un équipement des ``lignes``."""
    indispo = replace(
        _episode(h, 571),
        debut_indispo=heure(debut),
        premiere_observation=heure(premiere),
        derniere_observation=SOIR_GREVE,
        previsions=[],
        debuts=[],
    )
    return indispo, lambda _: list(lignes)


def test_greve_lignes_cumulees(h):
    """Charpennes (A et B) : écarté tant que les deux lignes sont arrêtées ensemble."""
    indispo, lignes_de = _pendant_la_greve(h, ["A", "B"])
    greves = [GREVE_B, GREVE_A]
    comptees, ((ecarte, interruption),) = separer([indispo], greves, lignes_de, SOIR_GREVE)
    assert comptees == [] and ecarte is indispo
    assert interruption.lignes == ("A", "B") and interruption.de_lignes == "des lignes A et B"
    assert interruption.fin == GREVE_A.fin  # la ligne A circule de nouveau
    assert interruption.comprend(GREVE_A) and interruption.comprend(GREVE_B)
    assert not interruption.comprend(LIGNE_C)
    assert interruption.libelle(SOIR_GREVE) == (
        "Ligne B interrompue depuis le samedi 5 décembre 2026 à 4 h 30, jusqu'au "
        "dimanche 6 décembre 2026 à 2 h 30 selon l'annonce actuelle ; lignes A et F1 "
        "interrompues le samedi 5 décembre 2026, de 4 h 30 à 14 h 00"
    )

    # Une seule des deux lignes arrêtée : compté.
    assert separer([indispo], [GREVE_B], lignes_de, SOIR_GREVE) == ([indispo], [])
    # Ligne A et C (Hôtel de Ville) : les deux interruptions se cumulent aussi.
    indispo_c, lignes_c = _pendant_la_greve(h, ["A", "C"])
    ((_, cumul),) = separer([indispo_c], [LIGNE_C, GREVE_A], lignes_c, SOIR_GREVE)[1]
    assert cumul.parties == (LIGNE_C, GREVE_A) and cumul.fin == GREVE_A.fin

    # Encore fermé 48 h après la reprise de la ligne A : compté depuis cette reprise.
    plus_tard = heure("2026-12-07T15:00")
    indispo.derniere_observation = plus_tard
    (compte,), ecartees = separer([indispo], greves, lignes_de, plus_tard)
    assert ecartees == [] and compte.debut == GREVE_A.fin


def test_greve_panne_apres_la_reprise(h):
    """Vu pour la première fois après la reprise : c'est une panne, même daté de minuit."""
    apres, lignes_de = _pendant_la_greve(h, ["A"], premiere="2026-12-05T15:00")
    pendant, _ = _pendant_la_greve(h, ["A"])
    comptees, ecartees = separer([apres, pendant], [GREVE_A], lignes_de, SOIR_GREVE)
    assert comptees == [apres] and [i for i, _ in ecartees] == [pendant]
    assert ecartees[0][1].libelle(SOIR_GREVE).endswith("de 4 h 30 à 14 h 00")

    # Panne de la veille, avant la grève : comptée.
    veille, lignes_b = _pendant_la_greve(
        h, ["B"], premiere="2026-12-04T12:00", debut="2026-12-04T00:00"
    )
    assert separer([veille], [GREVE_B], lignes_b, SOIR_GREVE) == ([veille], [])


# --- stations ---------------------------------------------------------------------------------
def test_stations_de_la_ligne_c(h, referentiel, lignes_de):
    comptees, _ = separer(h.en_cours, [LIGNE_C], lignes_de, T1)
    brut = {e.nom: e for e in etats_stations(comptees, referentiel)}
    assert "Croix-Rousse" not in brut  # tous ses équipements sont écartés
    assert brut["Hénon"].niveau == DEMI_TOUR  # 582 seul

    etats = {e.nom: e for e in etats_comptes(comptees, referentiel, {}, [LIGNE_C], T1)}
    assert etats["Hénon"].niveau == GENE
    assert "aucune rame ne dessert la station" in etats["Hénon"].raisons[0]
    hotel_de_ville = etats["Hôtel de Ville Louis Pradel"]
    assert not any("aucune rame" in r for r in hotel_de_ville.raisons)

    # Une fois la ligne rouverte, la station est de nouveau évaluée.
    apres = neutraliser_stations(
        etats_stations(comptees, referentiel), [LIGNE_C], heure("2027-04-01T08:00")
    )
    assert {e.nom: e for e in apres}["Hénon"].niveau == DEMI_TOUR


# --- collectes --------------------------------------------------------------------------------
def _collecter(h, alertes, instant, referentiel, lignes_de, interruptions=(LIGNE_C,)):
    """Collecte comme ``__main__.collecter`` ; renvoie les codes du relevé."""
    appliquer_releve(h, alertes, instant)
    comptees, _ = separer(h.en_cours, list(interruptions), lignes_de, instant)
    etats = etats_comptes(comptees, referentiel, {}, list(interruptions), instant)
    sans_acces = sum(1 for e in etats if e.niveau == SANS_ACCES)
    ajouter_collecte(h, instant, sans_acces, en_cours=comptees)
    return frozenset(a.code_equipement for a in alertes)


def _valeurs(h):
    return [(c.ascenseurs, c.escaliers, c.stations_sans_acces) for c in h.collectes]


def test_recompter_collectes(releve, referentiel, lignes_de):
    """Ligne C déclarée après coup : seule la collecte où elle écarte des équipements change."""
    h = Historique()
    t0 = heure("2026-11-28T12:00")
    releves = {  # 961 : détour déclaré
        t0: _collecter(h, sans(releve, *FERMES_C, 961), t0, referentiel, lignes_de, ()),
        T1: _collecter(h, releve, T1, referentiel, lignes_de, ()),
    }
    avant = _valeurs(h)

    assert recompter_collectes(h, [LIGNE_C], lignes_de, referentiel, {}, releves) == (1, 0)
    apres = _valeurs(h)
    assert apres[0] == avant[0]
    assert apres[1][0] == avant[1][0] - 3 and apres[1][1] == avant[1][1] - 3
    assert apres[1][2] < avant[1][2]  # Croix-Rousse n'est plus sans accès

    assert recompter_collectes(h, [LIGNE_C], lignes_de, referentiel, {}, releves) == (0, 0)
    assert _valeurs(h) == apres
    # Déclaration retirée : la collecte retrouve sa valeur.
    assert recompter_collectes(h, [], lignes_de, referentiel, {}, releves) == (1, 0)
    assert _valeurs(h) == avant


def test_recompter_collectes_avec_detour(releve, referentiel, lignes_de):
    # IUT Feyssine : le 961 a un détour déclaré, la station n'est plus sans accès.
    h = Historique()
    t0 = heure("2026-11-28T12:00")
    # Valeurs enregistrées avant la déclaration du détour.
    sans_detour = {**referentiel, 96: replace(referentiel[96], detours={})}
    releves = {
        t0: _collecter(h, sans(releve, *FERMES_C, 961), t0, sans_detour, lignes_de),
        T1: _collecter(h, sans(releve, *FERMES_C), T1, sans_detour, lignes_de),
    }
    avant = [c.stations_sans_acces for c in h.collectes]

    assert recompter_collectes(h, [LIGNE_C], lignes_de, referentiel, {}, releves) == (1, 0)
    assert [c.stations_sans_acces for c in h.collectes] == [avant[0], avant[1] - 1]
    assert recompter_collectes(h, [LIGNE_C], lignes_de, referentiel, {}, releves) == (0, 0)


def test_recompter_episode_repris_sous_48_h(releve, referentiel, lignes_de):
    """Le 821 (Gorge de Loup) et le 4207 (Part-Dieu) disparaissent du flux, puis reviennent
    avec la même date de début : leur épisode reprend et couvre la collecte où ils étaient
    absents, mais ils n'y étaient pas comptés. Rien n'est à recalculer."""
    h = Historique()
    t0, t1 = heure("2026-11-28T12:00"), heure("2026-11-28T15:00")
    releves = {
        t0: _collecter(h, releve, t0, referentiel, lignes_de),
        t1: _collecter(h, sans(releve, 821, 4207), t1, referentiel, lignes_de),
        T1: _collecter(h, releve, T1, referentiel, lignes_de),
    }
    for code in (821, 4207):
        episode = _episode(h, code)
        assert episode.en_cours and episode.premiere_observation == t0  # repris à T1
    enregistrees = _valeurs(h)
    assert enregistrees[1][:2] == (enregistrees[0][0] - 1, enregistrees[0][1] - 1)

    assert recompter_collectes(h, [LIGNE_C], lignes_de, referentiel, {}, releves) == (0, 0)
    assert _valeurs(h) == enregistrees


def test_recompter_sans_releve_utilisable(releve, referentiel, lignes_de):
    h = Historique()
    codes = _collecter(h, releve, T1, referentiel, lignes_de, ())
    h.collectes[0].escaliers = 99
    for releves in ({}, {T1: codes | {9999}}):  # relevé absent, ou d'une autre collecte
        assert recompter_collectes(h, [LIGNE_C], lignes_de, referentiel, {}, releves) == (0, 1)
        assert h.collectes[0].escaliers == 99


@pytest.mark.skipif(shutil.which("git") is None, reason="git absent")
def test_recompter_avec_les_releves_de_git(tmp_path, capsys):
    """Collectes commitées comme par le robot. Le 821 disparaît du flux à 19 h et revient à
    20 h (épisode repris) ; à 21 h, le relevé est identique (``dernier_releve.json``
    inchangé)."""

    def git(*arguments):
        identite = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
        commande = ["git", "-C", str(tmp_path), *identite, *arguments]
        subprocess.run(commande, check=True, capture_output=True)

    donnees = tmp_path / "data"
    donnees.mkdir()
    shutil.copy(RACINE / "data" / "stations.toml", donnees / "stations.toml")
    complet = FIXTURES / "releve_2026-11-28.csv"
    lignes = complet.read_text(encoding="utf-8").splitlines(keepends=True)
    sans_821 = tmp_path / "sans_821.csv"
    sans_821.write_text("".join(ligne for ligne in lignes if ";821;" not in ligne), "utf-8")
    git("init", "--quiet")
    collectes = [("18:00", complet), ("19:00", sans_821), ("20:00", complet), ("21:00", complet)]
    for instant, fichier in collectes:
        commun = ["--donnees", str(donnees), "--maintenant", f"2026-11-28T{instant}"]
        assert main([*commun, "collecter", "--fichier", str(fichier), "--sans-arrets"]) == 0
        git("add", "data")
        git("commit", "--quiet", "--no-gpg-sign", "-m", f"Collecte de {instant}")
    capsys.readouterr()
    (episode,) = hist_module.charger(donnees).par_equipement()[821]
    assert episode.en_cours and episode.premiere_observation == heure("2026-11-28T18:00")
    releves = hist_module.releves_enregistres(donnees)
    assert [len(codes) for codes in releves.values()] == [38, 37, 38, 38]
    assert 821 not in releves[heure("2026-11-28T19:00")]

    assert main(["--donnees", str(donnees), "recompter-collectes"]) == 0
    assert capsys.readouterr().out == "0 collecte(s) recalculée(s) sur 4.\n"


def test_ligne_de_commande(tmp_path, capsys):
    shutil.copy(RACINE / "data" / "stations.toml", tmp_path / "stations.toml")
    commun = ["--donnees", str(tmp_path), "--maintenant", "2026-11-28T18:00"]
    fichier = ["--fichier", str(FIXTURES / "releve_2026-11-28.csv"), "--sans-arrets"]
    assert main([*commun, "collecter", *fichier]) == 0
    assert "6 équipement(s) fermé(s)" in capsys.readouterr().out
    (collecte,) = hist_module.charger(tmp_path).collectes
    assert (
        len(hist_module.charger(tmp_path).en_cours) == collecte.ascenseurs + collecte.escaliers + 6
    )

    assert main([*commun, "recompter-collectes"]) == 0
    sortie = capsys.readouterr().out
    assert "0 collecte(s) recalculée(s) sur 1" in sortie
    # Hors d'un dépôt git : pas de relevé.
    assert "1 collecte(s) inchangée(s) faute de relevé dans l'historique git" in sortie


# --- site -------------------------------------------------------------------------------------
def test_section_d_une_ligne_arretee_sans_autre_panne():
    from ascenseurs_lyon.site import Contexte, _sections_lignes

    sections = _sections_lignes([("A", ["station"])], [(LIGNE_C, [])], Contexte({}, {}))
    assert sections == [("A", ["station"], []), ("C", [], [(LIGNE_C, [])])]


def test_site_avec_interruption(h, referentiel, tmp_path):
    lignes = charger_lignes(RACINE / "data" / "stations.toml")
    ajouter_collecte(h, T1, 0)
    generer(h, referentiel, tmp_path, T1, lignes, [LIGNE_C])

    accueil = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "titre-interruptions" not in accueil  # hors sujet sur l'accueil
    assert "interrompue" not in accueil
    en_cours = (tmp_path / "en-cours.html").read_text(encoding="utf-8")
    section_c = en_cours.split('id="ligne-C"')[1].split('<section class="ligne"')[0]
    encart = section_c.split('class="interruption-ligne"')[1].split("</details>")[0]
    assert "Ligne C interrompue depuis le jeudi 5 novembre 2026" in encart
    assert f"{len(FERMES_C)} équipements fermés pendant l'interruption" in encart
    for code in FERMES_C:
        assert f"equipements/{code}.html" in encart
    assert "equipements/582.html" not in encart
    assert "equipements/582.html" in section_c  # en panne avant l'interruption : listé
    sans_acces = accueil.split('id="titre-sans-acces"')[1].split('id="titre-alternatives"')[0]
    assert "Croix-Rousse" not in sans_acces and "Hénon" not in sans_acces
    demi_tour = accueil.split('id="titre-demi-tour"')[1].split('id="titre-reportees"')[0]
    assert "Hénon" not in demi_tour
    chiffre = accueil.split('class="chiffres"')[1].split("</ul>")[0]
    nb_ascenseurs = sum(1 for i in h.en_cours if i.est_ascenseur) - 3
    assert f'<span class="chiffre">{nb_ascenseurs}</span>' in chiffre

    croix_rousse = (tmp_path / "equipements" / "571.html").read_text(encoding="utf-8")
    assert "Fermé pendant l'interruption de la ligne C" in croix_rousse
    henon = (tmp_path / "equipements" / "582.html").read_text(encoding="utf-8")
    assert "interruption" not in henon

    historique = (tmp_path / "historique.html").read_text(encoding="utf-8")
    assert "6 fermetures ne sont pas listées" in historique or (
        "6 fermetures ne sont pas listées" in historique
    )
    assert "equipements/571.html" not in historique

    for page in tmp_path.rglob("*.html"):
        texte = page.read_text(encoding="utf-8")
        assert "TCL" not in texte.replace("tcl.fr", ""), page.name


def test_site_avec_arret_detecte(releve, referentiel, tmp_path):
    """Arrêt détecté sur un tronçon, avec le motif d'une alerte de l'exploitant."""
    h = Historique()
    t0 = heure("2026-11-28T12:00")
    appliquer_releve(h, sans(releve, *FERMES_C), t0)  # 582 (Hénon) déjà en panne
    ajouter_collecte(h, t0, 0)
    appliquer_releve(h, releve, T1)
    ajouter_collecte(h, T1, 0)
    stations = frozenset(i.code_station for i in h.en_cours if i.code_equipement in FERMES_C)
    detecte = Interruption(
        ("C",), T1, None, "Travaux", stations=stations, origine=DETECTEE, nb_equipements=6
    )
    generer(
        h, referentiel, tmp_path, T1, charger_lignes(RACINE / "data" / "stations.toml"), [detecte]
    )

    en_cours = (tmp_path / "en-cours.html").read_text(encoding="utf-8").replace("\xa0", " ")
    section_c = en_cours.split('id="ligne-C"')[1].split('<section class="ligne"')[0]
    encart = section_c.split('class="interruption-ligne"')[1].split("</details>")[0]
    assert "Arrêt de la ligne C constaté depuis le samedi 28 novembre 2026 à 18 h 17" in encart
    assert f"sur {len(stations)} station" in encart
    assert (
        "Détection automatique : 6 ascenseurs et escaliers mécaniques signalés hors service "
        "en même temps. Motif annoncé par l'exploitant : travaux." in encart
    )
    for code in FERMES_C:
        assert f"equipements/{code}.html" in encart
    accueil = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "Alertes trafic du réseau des Transports en Commun Lyonnais (v2)" in accueil

    croix_rousse = (tmp_path / "equipements" / "571.html").read_text(encoding="utf-8")
    assert "(arrêt détecté automatiquement)" in croix_rousse
    henon = (tmp_path / "equipements" / "582.html").read_text(encoding="utf-8")
    assert "interruption" not in henon  # panne antérieure


# --- fermeture d'une station ------------------------------------------------------------------
#: Manifestation du 11/12/2026 : station Debourg (ligne B) non desservie de 20 h 34 à 22 h 30.
FERMETURE_DEBOURG = Interruption(
    ("B",),
    heure("2026-12-11T20:34"),
    heure("2026-12-11T22:30"),
    "Manifestation",
    stations=frozenset({47}),
    origine=ANNONCEE,
    noms_stations=("Debourg",),
)
SOIR_DEBOURG = heure("2026-12-11T21:00")
#: Équipements de Debourg : (type, localisation).
DEBOURG = {
    471: ("ASCENSEUR", "direction St-Genis-Laval Hôpital Lyon Sud et accès avenue Jean Jaurès"),
    472: ("ASCENSEUR", "direction Charpennes et accès avenue Jean Jaurès"),
    4701: ("ESCALIER", "du quai direction St-Genis-Laval jusqu'à la sortie avenue Jean Jaures"),
    4702: ("ESCALIER", "du quai direction Charpennes jusqu'à la sortie avenue Jean Jaures"),
}


def _debourg(*codes):
    return [
        Alerte(
            code_equipement=code,
            type_equipement=DEBOURG[code][0],
            code_station=47,
            nom_station="Debourg",
            equipement=DEBOURG[code][1],
            cause="Panne",
            consequence=None,
            debut_indispo=heure("2026-12-11T00:00"),
            fin_indispo=heure("2026-12-11T23:00"),
            date_maj=None,
        )
        for code in codes
    ]


def _soiree_debourg():
    """Comme le 11/12 : 4702 en panne dès 14 h et 472 dès 18 h 30, tous deux datés de minuit
    comme la fermeture ; 4701 arrêté à 20 h, peu avant l'heure annoncée ; 471 à 21 h."""
    h = Historique()
    for instant, codes in (
        ("2026-12-11T14:00", (4702,)),
        ("2026-12-11T18:30", (4702, 472)),
        ("2026-12-11T20:00", (4702, 472, 4701)),
        ("2026-12-11T21:00", (4702, 472, 4701, 471)),
    ):
        appliquer_releve(h, _debourg(*codes), heure(instant))
        ajouter_collecte(h, heure(instant), 0)
    return h


def test_fermeture_de_station(referentiel, lignes_de):
    h = _soiree_debourg()
    comptees, ecartees = separer(h.en_cours, [FERMETURE_DEBOURG], lignes_de, SOIR_DEBOURG)
    # Vus à partir d'une heure avant la fermeture annoncée : écartés. Avant : des pannes.
    assert sorted(i.code_equipement for i, _ in ecartees) == [471, 4701]
    assert sorted(i.code_equipement for i in comptees) == [472, 4702]

    # Pendant la fermeture, la station n'est ni « sans accès » ni « demi-tour ».
    (etat,) = etats_comptes(comptees, referentiel, {}, [FERMETURE_DEBOURG], SOIR_DEBOURG)
    assert etat.niveau == GENE
    assert etat.raisons[0].startswith("Station Debourg non desservie par la ligne B depuis")
    # Rouverte : le 472, en panne avant la fermeture, oblige à faire demi-tour.
    apres = heure("2026-12-11T22:45")
    (etat,) = etats_comptes(comptees, referentiel, {}, [FERMETURE_DEBOURG], apres)
    assert etat.niveau == DEMI_TOUR
    # Sans la fermeture, les deux quais sont bloqués.
    (etat,) = etats_comptes(h.en_cours, referentiel, {}, [], SOIR_DEBOURG)
    assert etat.niveau == SANS_ACCES


def test_fusion_des_fermetures():
    jean_jaures = replace(FERMETURE_DEBOURG, stations=frozenset({46}), noms_stations=("Place",))
    troncon = Interruption(
        ("B",), heure("2026-12-11T20:30"), None, stations=frozenset({45, 46, 47}), origine=DETECTEE
    )
    # Des stations différentes se cumulent ; une fermeture ne couvre pas un tronçon plus large.
    assert fusionner([], [FERMETURE_DEBOURG, jean_jaures], [troncon]) == [
        FERMETURE_DEBOURG,
        jean_jaures,
        troncon,
    ]
    # Une grève de toute la ligne les couvre ; une déclaration l'emporte sur l'annonce.
    greve = Interruption(("B",), heure("2026-12-11T04:30"), heure("2026-12-12T02:30"))
    assert fusionner([greve], [FERMETURE_DEBOURG], [troncon]) == [greve]
    declaree = replace(FERMETURE_DEBOURG, debut=heure("2026-12-11T20:00"), origine=DECLAREE)
    assert fusionner([declaree], [FERMETURE_DEBOURG], []) == [declaree]


def test_charger_une_fermeture_declaree(tmp_path):
    chemin = tmp_path / "stations.toml"
    chemin.write_text(
        "[[interruptions]]\n"
        'lignes = ["B"]\n'
        "debut = 2026-12-11T20:00:00+01:00\n"
        "fin = 2026-12-11T22:30:00+01:00\n"
        'motif = "Manifestation"\n'
        "stations = [47, 46]\n\n"
        "[stations.46]\n"
        'nom = "Place Jean Jaurès"\n'
        'lignes = ["B"]\n\n'
        "[stations.47]\n"
        'nom = "Debourg"\n'
        'lignes = ["B"]\n',
        encoding="utf-8",
    )
    (fermeture,) = charger(chemin)
    assert fermeture.stations == {46, 47} and fermeture.origine == DECLAREE
    assert fermeture.noms_stations == ("Debourg", "Place Jean Jaurès") and fermeture.fermeture
    assert fermeture.designation == "la fermeture des stations Debourg et Place Jean Jaurès"
    assert fermeture.libelle(heure("2026-12-11T23:00")).startswith(
        "Stations Debourg et Place Jean Jaurès non desservies par la ligne B le "
    )


def test_site_avec_fermeture(referentiel, tmp_path):
    h = _soiree_debourg()
    lignes = charger_lignes(RACINE / "data" / "stations.toml")
    generer(h, referentiel, tmp_path, SOIR_DEBOURG, lignes, [FERMETURE_DEBOURG])

    en_cours = (tmp_path / "en-cours.html").read_text(encoding="utf-8").replace("\xa0", " ")
    section_b = en_cours.split('id="ligne-B"')[1].split('<section class="ligne"')[0]
    encart, stations = section_b.split('class="interruption-ligne"')[1].split("</details>")
    assert (
        "Station Debourg non desservie par la ligne B depuis le vendredi 11 décembre 2026 à "
        "20 h 34" in encart
    )
    assert (
        "Fermeture annoncée par l'exploitant. Motif annoncé par l'exploitant : manifestation."
        in encart
    )
    assert "2 équipements arrêtés pendant la fermeture" in encart
    assert "equipements/471.html" in encart and "equipements/4701.html" in encart
    # Les pannes antérieures restent listées dans la section de la station.
    assert "equipements/472.html" in stations and "equipements/4702.html" in stations

    accueil = (tmp_path / "index.html").read_text(encoding="utf-8")
    sans_acces = accueil.split('id="titre-sans-acces"')[1].split("</section>")[0]
    demi_tour = accueil.split('id="titre-demi-tour"')[1].split("</section>")[0]
    assert "Debourg" not in sans_acces and "Debourg" not in demi_tour

    page = (tmp_path / "equipements" / "471.html").read_text(encoding="utf-8")
    assert "Arrêté pendant la fermeture de la station Debourg" in page
    assert "fermeture de la station" not in (tmp_path / "equipements" / "472.html").read_text(
        encoding="utf-8"
    )

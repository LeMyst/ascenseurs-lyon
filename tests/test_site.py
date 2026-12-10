import re
from datetime import timedelta

from ascenseurs_lyon.historique import Collecte, Historique, ajouter_collecte, appliquer_releve
from ascenseurs_lyon.site import collectes_affichees, date_longue, duree, ecart, generer
from ascenseurs_lyon.stations import charger_lignes
from ascenseurs_lyon.stats import calculer

from .conftest import RACINE, heure, modifier, sans

T1, T2, T3 = heure("2026-11-28T18:17"), heure("2026-11-29T00:17"), heure("2026-11-29T06:17")


def _historique(releve):
    h = Historique()
    appliquer_releve(h, releve, T1)
    ajouter_collecte(h, T1, 5)
    deux = modifier(releve, 821, fin_indispo=heure("2026-11-29T18:00"))
    appliquer_releve(h, sans(deux, 961), T2)
    ajouter_collecte(h, T2, 4)
    trois = modifier(deux, 821, fin_indispo=heure("2026-12-02T18:00"))
    appliquer_releve(h, sans(trois, 961), T3)
    ajouter_collecte(h, T3, 4)
    return h


def test_mise_en_forme():
    assert date_longue(heure("2026-12-01T00:00")) == "mardi 1er décembre 2026"
    assert date_longue(heure("2027-01-31T20:30")) == "dimanche 31 janvier 2027 à 20\u00a0h\u00a030"
    assert duree(timedelta(days=80, hours=5)) == "80\u00a0jours"
    assert duree(timedelta(hours=2, minutes=5)) == "2\u00a0h\u00a005"
    assert ecart(timedelta(days=3)) == "+3\u00a0jours"
    assert ecart(-timedelta(hours=6)) == "−6\u00a0h"


def test_statistiques(releve):
    h = _historique(releve)
    s = calculer(h, T3)
    assert s.total == 38
    assert s.terminees == 1
    assert s.reports_total == 2
    assert s.plus_reportees[0].code_equipement == 821
    assert s.plus_longues[0].code_equipement == 7302  # Laennec, depuis le 9 janvier 2026


def test_collectes_affichees():
    maintenant = heure("2026-12-20T12:00")
    # Toutes les 30 minutes, de 8 h à 23 h 30, sur 20 jours.
    toutes = [
        Collecte(heure(f"2026-12-{jour:02d}T{h:02d}:{minute:02d}"), 1, 2, 0)
        for jour in range(1, 21)
        for h in range(8, 24)
        for minute in (0, 30)
        if (jour, h, minute) <= (20, 12, 0)
    ]
    affichees = collectes_affichees(toutes, maintenant)
    limite = maintenant - timedelta(days=7)
    recentes = [c for c in affichees if c.horodatage >= limite]
    anciennes = [c for c in affichees if c.horodatage < limite]
    assert recentes == [c for c in toutes if c.horodatage >= limite]
    assert len(anciennes) == 13  # du 1er au 13 décembre
    assert anciennes[0].horodatage == heure("2026-12-01T23:30")  # la dernière du jour
    assert anciennes[-1].horodatage == heure("2026-12-13T11:30")
    assert affichees == sorted(affichees, key=lambda c: c.horodatage)
    assert collectes_affichees([], maintenant) == []
    # Après une longue interruption, il reste une collecte par jour.
    assert collectes_affichees(toutes, heure("2027-12-01T00:00"))[-1] == toutes[-1]


def test_generation_du_site(releve, referentiel, tmp_path):
    h = _historique(releve)
    lignes = charger_lignes(RACINE / "data" / "stations.toml")
    fichiers = generer(h, referentiel, tmp_path, T3, lignes)
    noms = {f.relative_to(tmp_path).as_posix() for f in fichiers}
    assert {
        "index.html",
        "en-cours.html",
        "historique.html",
        "statistiques.html",
        "methode.html",
    } <= noms
    assert "equipements/582.html" in noms

    accueil = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert '<html lang="fr">' in accueil
    assert '<meta name="color-scheme" content="dark">' in accueil  # thème sombre par défaut
    assert 'class="bouton-theme" role="switch" aria-checked="true" hidden' in accueil
    assert "theme.js" in noms
    fiche = (tmp_path / "equipements" / "582.html").read_text(encoding="utf-8")
    assert 'src="../theme.js"' in fiche
    section = accueil.split('id="titre-sans-acces"')[1].split('id="titre-alternatives"')[0]
    assert "Brotteaux" not in section  # un seul quai touché : demi-tour
    for station in ("Hénon", "Croix-Rousse", "Guillotière Gabriel Péri"):
        assert station in section
    assert "IUT Feyssine" not in section  # réparé à la deuxième collecte

    gorge = (tmp_path / "equipements" / "821.html").read_text(encoding="utf-8")
    assert "Remise en service repoussée 2 fois" in gorge
    assert gorge.count('class="ligne-report"') == 2  # deux reports dans la chronologie
    assert "repoussée de 1\u00a0jour" in gorge

    section = accueil.split('id="titre-reportees"')[1].split('id="titre-par-ligne"')[0]
    assert "n°821</a>, Gorge de Loup : remise en service repoussée 2 fois" in section
    assert "<table" not in accueil  # les tableaux sont sur les autres pages
    assert 'class="equipement"' not in accueil  # le détail est sur la page des pannes en cours
    en_cours = (tmp_path / "en-cours.html").read_text(encoding="utf-8")
    section = en_cours.split('id="titre-reportees"')[1]
    assert "n°821" in section and "<table" in section
    assert 'aria-current="page">Pannes en cours' in en_cours
    # Chaque renvoi de l'accueil vers la page des pannes en cours y trouve son ancre.
    ancres = re.findall(r'href="en-cours\.html#([^"]+)"', accueil)
    assert any(a.startswith("station-") for a in ancres)
    for ancre in ancres:
        assert f'id="{ancre}"' in en_cours, ancre

    stats_page = (tmp_path / "statistiques.html").read_text(encoding="utf-8")
    assert "<svg" in stats_page
    # Date de dernière mise à jour des données (CGU data.grandlyon.com, art. 6.1), sur chaque
    # page : la date de génération n'est pas celle des données.
    for page in ("statistiques.html", "historique.html", "methode.html", "equipements/821.html"):
        pied = (tmp_path / page).read_text(encoding="utf-8").split('class="pied"')[1]
        assert "dernier relevé le <time datetime=" in pied, page
        assert date_longue(T3) in pied, page
    for page in ("index.html", "methode.html"):
        texte = (tmp_path / page).read_text(encoding="utf-8")
        assert "toutes les 30&nbsp;minutes, de 8&nbsp;h à minuit" in texte
        assert "quatre fois par jour, vers" not in texte


def _texte_visible(html: str) -> str:
    """Texte affiché, sans les balises ni les adresses des liens."""
    import re

    return re.sub(r"<[^>]+>", " ", html)


def test_aucune_marque_dans_le_texte_affiche(releve, referentiel, tmp_path):
    h = _historique(releve)
    generer(h, referentiel, tmp_path, T3, charger_lignes(RACINE / "data" / "stations.toml"))
    for page in tmp_path.rglob("*.html"):
        texte = _texte_visible(page.read_text(encoding="utf-8"))
        assert "TCL" not in texte, page.name
        assert "Allô" not in texte, page.name
        assert "LOU" not in texte, page.name  # nom commercial retiré du nom de station


def test_tableaux_dans_une_region_defilante(releve, referentiel, tmp_path):
    """Reflow à 320 px (WCAG 1.4.10) : chaque tableau défile dans sa propre région,
    nommée par sa légende ; les noms des régions sont uniques sur la page."""
    import re

    h = _historique(releve)
    generer(h, referentiel, tmp_path, T3, charger_lignes(RACINE / "data" / "stations.toml"))
    for page in tmp_path.rglob("*.html"):
        html = page.read_text(encoding="utf-8")
        regions = re.findall(
            r'<div class="tableau-defilant" role="region" aria-labelledby="([^"]+)" tabindex="0">'
            r'\s*<table[^>]*>\s*<caption id="([^"]+)">',
            html,
        )
        assert len(regions) == html.count("<table"), page.name
        assert all(region == legende for region, legende in regions), page.name
        assert len({region for region, _ in regions}) == len(regions), page.name


def test_lignes_affichees(releve, referentiel, tmp_path):
    h = _historique(releve)
    generer(h, referentiel, tmp_path, T3, charger_lignes(RACINE / "data" / "stations.toml"))
    accueil = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert 'href="en-cours.html#ligne-T2"' in accueil  # correspondance tramway à Grange Blanche
    assert "--fond-ligne: #009e3d" in accueil  # couleur du métro D
    en_cours = (tmp_path / "en-cours.html").read_text(encoding="utf-8")
    assert 'id="ligne-T2"' in en_cours
    bellecour = (tmp_path / "equipements" / "265.html").read_text(encoding="utf-8")
    assert "Ligne concernée" in bellecour and "Métro D" in bellecour
    historique = (tmp_path / "historique.html").read_text(encoding="utf-8")
    assert '<th scope="col">Ligne</th>' in historique


def test_chronologie_debut_modifie_et_reports(releve):
    from ascenseurs_lyon.site import chronologie

    h = Historique()
    appliquer_releve(h, releve, T1)
    deux = modifier(
        releve,
        582,
        debut_indispo=heure("2026-11-29T00:00"),
        fin_indispo=heure("2027-02-28T20:30"),
    )
    appliquer_releve(h, deux, T2)
    appliquer_releve(h, modifier(deux, 582, fin_indispo=heure("2027-03-15T20:30")), T3)
    (henon,) = [i for i in h.indisponibilites if i.code_equipement == 582]

    etapes = chronologie(henon)
    assert [e.observee_le for e in etapes] == [T1, T2, T3]
    assert etapes[0].premiere and not etapes[0].fin_modifiee
    assert etapes[1].debut_modifie and etapes[1].ancien_debut == heure("2026-09-09T00:00")
    assert etapes[1].changement_fin == timedelta(days=28)
    assert etapes[2].changement_fin == timedelta(days=15) and not etapes[2].debut_modifie
    assert etapes[1].largeur == 100 and 0 < etapes[2].largeur < 100

from datetime import timedelta

from ascenseurs_lyon.historique import Historique, ajouter_collecte, appliquer_releve
from ascenseurs_lyon.site import date_longue, duree, ecart, generer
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


def test_generation_du_site(releve, referentiel, tmp_path):
    h = _historique(releve)
    lignes = charger_lignes(RACINE / "data" / "stations.toml")
    fichiers = generer(h, referentiel, tmp_path, T3, lignes)
    noms = {f.relative_to(tmp_path).as_posix() for f in fichiers}
    assert {"index.html", "historique.html", "statistiques.html", "methode.html"} <= noms
    assert "equipements/582.html" in noms

    accueil = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert '<html lang="fr">' in accueil
    section = accueil.split('id="titre-sans-acces"')[1].split('id="titre-demi-tour"')[0]
    assert "Brotteaux" not in section  # un seul quai touché : demi-tour
    for station in ("Hénon", "Croix-Rousse", "Guillotière Gabriel Péri"):
        assert station in section
    assert "IUT Feyssine" not in section  # réparé à la deuxième collecte

    gorge = (tmp_path / "equipements" / "821.html").read_text(encoding="utf-8")
    assert "Remise en service repoussée 2 fois" in gorge
    assert gorge.count('class="ligne-report"') == 2  # deux reports dans la chronologie
    assert "repoussée de 1\u00a0jour" in gorge

    section = accueil.split('id="titre-reportees"')[1].split('id="titre-par-ligne"')[0]
    assert "n°821" in section

    stats_page = (tmp_path / "statistiques.html").read_text(encoding="utf-8")
    assert "<svg" in stats_page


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


def test_lignes_affichees(releve, referentiel, tmp_path):
    h = _historique(releve)
    generer(h, referentiel, tmp_path, T3, charger_lignes(RACINE / "data" / "stations.toml"))
    accueil = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert 'id="ligne-T2"' in accueil  # correspondance tramway à Grange Blanche
    assert "--fond-ligne: #009e3d" in accueil  # couleur du métro D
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

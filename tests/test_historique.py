from datetime import timedelta

import pytest

from ascenseurs_lyon.historique import (
    ErreurHistorique,
    Historique,
    ajouter_collecte,
    appliquer_releve,
    charger,
    enregistrer,
)

from .conftest import heure, modifier, sans

T1 = heure("2026-11-28T18:17")
T2 = heure("2026-11-29T00:17")
T3 = heure("2026-11-29T06:17")
T4 = heure("2026-11-29T12:17")


def _par_code(historique, code):
    return [i for i in historique.indisponibilites if i.code_equipement == code]


def test_premier_releve_ouvre_une_indisponibilite_par_equipement(releve):
    h = Historique()
    bilan = appliquer_releve(h, releve, T1)
    assert len(bilan.nouvelles) == 38
    assert len(h.en_cours) == 38
    henon = _par_code(h, 582)[0]
    assert henon.debut == heure("2026-09-09T00:00")
    assert henon.fin_prevue == heure("2027-01-31T20:30")
    assert henon.nb_reports == 0
    assert not henon.suivi_complet  # panne bien antérieure au début de la collecte


def test_reports_successifs_de_la_date_annoncee(releve):
    h = Historique()
    appliquer_releve(h, releve, T1)
    fin = heure("2026-11-28T18:00")  # Gorge de Loup n°821
    appliquer_releve(h, modifier(releve, 821, fin_indispo=fin + timedelta(days=1)), T2)
    bilan = appliquer_releve(h, modifier(releve, 821, fin_indispo=fin + timedelta(days=3)), T3)

    (gorge,) = _par_code(h, 821)
    assert gorge.nb_reports == 2
    assert gorge.decalage_total == timedelta(days=3)
    assert [p.observee_le for p in gorge.previsions] == [T1, T2, T3]
    assert len(bilan.dates_modifiees) == 1


def test_date_avancee_n_est_pas_un_report(releve):
    h = Historique()
    appliquer_releve(h, releve, T1)
    appliquer_releve(h, modifier(releve, 582, fin_indispo=heure("2027-01-15T20:30")), T2)
    (henon,) = _par_code(h, 582)
    assert henon.nb_reports == 0
    assert henon.nb_avancees == 1


def test_meme_date_ne_cree_pas_de_nouvelle_prevision(releve):
    h = Historique()
    appliquer_releve(h, releve, T1)
    bilan = appliquer_releve(h, releve, T2)
    assert not bilan.dates_modifiees
    assert all(len(i.previsions) == 1 for i in h.indisponibilites)
    assert all(i.derniere_observation == T2 for i in h.indisponibilites)


def test_fin_d_indisponibilite(releve):
    h = Historique()
    appliquer_releve(h, releve, T1)
    bilan = appliquer_releve(h, sans(releve, 961), T2)  # IUT Feyssine réparé
    (iut,) = _par_code(h, 961)
    assert bilan.terminees == [iut]
    assert not iut.en_cours
    assert iut.fin_constatee == T2
    # La date annoncée (28/11 18:00) tombe avant la dernière observation : on prend le milieu.
    assert iut.fin_estimee == T1 + (T2 - T1) / 2


def test_fin_estimee_sur_la_date_annoncee_si_plausible(releve):
    h = Historique()
    annonce = heure("2026-11-28T22:00")
    appliquer_releve(h, modifier(releve, 961, fin_indispo=annonce), T1)
    appliquer_releve(h, sans(releve, 961), T2)
    (iut,) = _par_code(h, 961)
    assert iut.fin_estimee == annonce
    assert iut.retard_sur_annonce_initiale == timedelta(0)


def test_disparition_passagere_reprend_le_meme_episode(releve):
    h = Historique()
    appliquer_releve(h, releve, T1)
    appliquer_releve(h, sans(releve, 412), T2)
    bilan = appliquer_releve(h, releve, T3)
    episodes = _par_code(h, 412)
    assert len(episodes) == 1
    assert episodes[0].en_cours
    assert bilan.reprises == episodes


def test_nouvelle_panne_apres_reparation(releve):
    h = Historique()
    appliquer_releve(h, releve, T1)
    appliquer_releve(h, sans(releve, 412), T2)
    nouvelle_panne = modifier(releve, 412, debut_indispo=heure("2026-11-29T00:00"))
    appliquer_releve(h, nouvelle_panne, T4)
    assert len(_par_code(h, 412)) == 2


def test_releve_vide_suspect_ignore(releve):
    h = Historique()
    appliquer_releve(h, releve, T1)
    with pytest.raises(ErreurHistorique):
        appliquer_releve(h, [], T2)
    assert len(h.en_cours) == 38


def test_releve_plus_ancien_refuse(releve):
    h = Historique()
    appliquer_releve(h, releve, T2)
    ajouter_collecte(h, T2, 0)
    with pytest.raises(ErreurHistorique):
        appliquer_releve(h, releve, T1)


def test_doublon_signale(releve):
    h = Historique()
    bilan = appliquer_releve(h, releve + releve[:1], T1)
    assert len(h.indisponibilites) == 38
    assert bilan.avertissements


def test_enregistrement_et_relecture(releve, tmp_path):
    h = Historique()
    appliquer_releve(h, releve, T1)
    ajouter_collecte(h, T1, 5)
    appliquer_releve(h, modifier(sans(releve, 961), 821, fin_indispo=heure("2026-11-30T18:00")), T2)
    ajouter_collecte(h, T2, 4)
    enregistrer(h, tmp_path, releve)

    relu = charger(tmp_path)
    assert [i.en_dict() for i in relu.indisponibilites] == [i.en_dict() for i in h.indisponibilites]
    assert [c.horodatage for c in relu.collectes] == [T1, T2]
    assert relu.collectes[-1].stations_sans_acces == 4
    assert (tmp_path / "dernier_releve.json").exists()


def test_date_de_debut_modifiee_sans_reparation(releve):
    """L'exploitant remet la date de début à jour alors que l'équipement reste en panne."""
    h = Historique()
    appliquer_releve(h, releve, T1)  # Hénon n°582 : début annoncé le 09/09/2026
    nouveau_debut = heure("2026-11-29T00:00")
    redeclare = modifier(
        releve, 582, debut_indispo=nouveau_debut, fin_indispo=heure("2027-02-28T20:30")
    )
    bilan = appliquer_releve(h, redeclare, T2)

    (henon,) = _par_code(h, 582)  # toujours le même épisode
    assert henon.debut == heure("2026-09-09T00:00")  # la durée n'est pas remise à zéro
    assert henon.debut_annonce == nouveau_debut
    assert henon.nb_debuts_modifies == 1
    assert henon.nb_reports == 1
    assert len(bilan.debuts_modifies) == 1
    assert "début" in bilan.resume()


def test_debuts_relus_et_compatibilite_anciennes_donnees(releve, tmp_path):
    import json

    h = Historique()
    appliquer_releve(h, releve, T1)
    appliquer_releve(h, modifier(releve, 582, debut_indispo=heure("2026-11-29T00:00")), T2)
    enregistrer(h, tmp_path)
    relu = charger(tmp_path)
    (henon,) = _par_code(relu, 582)
    assert henon.nb_debuts_modifies == 1

    # Fichier écrit avant l'ajout du champ « debuts » : une seule date de début connue.
    contenu = json.loads((tmp_path / "indisponibilites.json").read_text(encoding="utf-8"))
    for episode in contenu["indisponibilites"]:
        del episode["debuts"]
    (tmp_path / "indisponibilites.json").write_text(json.dumps(contenu), encoding="utf-8")
    (ancien,) = _par_code(charger(tmp_path), 582)
    assert ancien.nb_debuts_modifies == 0
    assert ancien.debut_annonce == heure("2026-09-09T00:00")

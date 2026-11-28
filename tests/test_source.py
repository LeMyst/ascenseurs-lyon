import json

import pytest

from ascenseurs_lyon.source import ErreurSource, lire_date, lire_json, lire_tableau

from .conftest import heure


def test_lecture_du_releve_reel(releve):
    assert len(releve) == 38
    brotteaux = releve[0]
    assert brotteaux.code_equipement == 412
    assert brotteaux.est_ascenseur
    assert brotteaux.nom_station == "Brotteaux"
    assert brotteaux.debut_indispo == heure("2026-03-03T00:00")
    assert brotteaux.fin_indispo == heure("2026-12-04T17:30")
    assert brotteaux.consequence.startswith("Pour accéder à la station")


def test_point_signifie_absence_d_alternative(releve):
    escalier = next(a for a in releve if a.code_equipement == 4701)
    assert escalier.consequence is None
    assert escalier.type_equipement == "ESCALIER"


def test_espaces_multiples_normalises(releve):
    debourg = next(a for a in releve if a.code_equipement == 472)
    assert "  " not in debourg.consequence


@pytest.mark.parametrize(
    "texte",
    ["28/11/2026 15:54", "2026-11-28 15:54:00", "2026-11-28T15:54", "2026-11-28T14:54:00+00:00"],
)
def test_formats_de_date(texte):
    assert lire_date(texte) == heure("2026-11-28T15:54")


def test_date_vide():
    assert lire_date(".") is None
    assert lire_date("") is None
    assert lire_date(None) is None


def test_date_illisible():
    with pytest.raises(ErreurSource):
        lire_date("demain")


def test_json_au_format_data_grandlyon(releve):
    valeurs = [
        {
            "code_equipement": str(a.code_equipement),
            "type_equipement": a.type_equipement,
            "code_station": a.code_station,
            "nom_station": a.nom_station,
            "equipement": a.equipement,
            "cause": a.cause,
            "consequence": a.consequence or ".",
            "debut_indispo": a.debut_indispo.strftime("%Y-%m-%d %H:%M:%S"),
            "fin_indispo": a.fin_indispo.strftime("%Y-%m-%d %H:%M:%S"),
            "date_maj": None,
        }
        for a in releve
    ]
    contenu = json.dumps({"fields": [], "nb_results": len(valeurs), "values": valeurs})
    relu = lire_json(contenu)
    assert [a.code_equipement for a in relu] == [a.code_equipement for a in releve]
    assert relu[0].fin_indispo == releve[0].fin_indispo


def test_json_inattendu():
    with pytest.raises(ErreurSource):
        lire_json('{"erreur": "oups"}')


def test_tableau_separe_par_tabulations():
    contenu = (
        "code_station\tnom_station\tcode_equipement\ttype_equipement\tequipement\t"
        "debut_indispo\tcause\tconsequence\tfin_indispo\n"
        "58\tHénon\t582\tASCENSEUR\tdirection Hôtel de Ville, accès rue Hénon\t"
        "09/09/2026 00:00\tPanne\t.\t31/01/2027 20:30\n"
    )
    (alerte,) = lire_tableau(contenu)
    assert alerte.code_equipement == 582
    assert alerte.consequence is None

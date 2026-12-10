import pytest

from ascenseurs_lyon.demi_tours import Verificateur, stations_citees, trouver_station
from ascenseurs_lyon.equipements import inventaire, quais_connus
from ascenseurs_lyon.historique import Historique, Indisponibilite
from ascenseurs_lyon.site import generer
from ascenseurs_lyon.stations import charger_lignes, lignes_indispo

from .conftest import RACINE, heure

DEBUT, MAINTENANT = heure("2026-12-06T08:00"), heure("2026-12-07T10:00")

PART_DIEU_422 = (
    "Pour accéder au quai :B direction Saint-Genis-Laval, changement de quai à Place Guichard. "
    "Pour sortir, poursuivre jusqu'à Brotteaux, faire demi-tour et utiliser l'ascenseur du "
    "quai opposé"
)


def asc(code, station, nom, libelle, consequence=None, fin=None):
    return Indisponibilite(
        id=f"{code}-1",
        code_equipement=code,
        type_equipement="ASCENSEUR",
        code_station=station,
        nom_station=nom,
        equipement=libelle,
        debut_indispo=DEBUT,
        premiere_observation=DEBUT,
        derniere_observation=MAINTENANT,
        fin_constatee=fin,
        consequence=consequence,
    )


def part_dieu():
    return asc(
        422,
        42,
        "Gare Part-Dieu V.Merle",
        "direction Charpennes, accès Bd Vivier Merle",
        PART_DIEU_422,
    )


def brotteaux(code=412, libelle="du quai direction Charpennes, accès mezzanine de correspondance"):
    return asc(code, 41, "Brotteaux", libelle)


def verifier(referentiel, en_cours, connus=()):
    """Changements bloqués pour la première panne de ``en_cours``."""
    tous = [*en_cours, *connus]
    v = Verificateur(
        en_cours,
        referentiel,
        quais_connus(inventaire(tous)),
        tous,
        lambda i: lignes_indispo(i, referentiel),
    )
    return v.changements_bloques(en_cours[0])


# --- lecture du texte -------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("texte", "attendu"),
    [
        (PART_DIEU_422, ["Place Guichard", "Brotteaux"]),
        (
            "Pour accéder : métro D direction Gare de Vénissieux, changement de quai à Sans "
            "Souci. Pour sortir, poursuivre jussqu'à Saxe-Gambetta, faire demi-tour et utiliser",
            ["Sans Souci", "Saxe-Gambetta"],
        ),
        ("changement de cas à Sans souci. Pour sortir", ["Sans souci"]),
        (
            "changement à Hôtel de ville. Pour sortir, poursuivre jusqu'à Bellecour, revenir "
            "direction Vaulx-en-Velin",
            ["Hôtel de ville", "Bellecour"],
        ),
        (
            "changement de quai au terminus. Pour sortir, poursuivre jusqu'à Mermoz Pinel",
            ["Mermoz Pinel"],
        ),
        ("poursuivre jusqu'à Saxe-Gambetta , faire demi-tour", ["Saxe-Gambetta"]),
        ("prenez le métro B direction Charpennes et faites demi-tour à Charpennes", ["Charpennes"]),
        ("Contacter un agent via une borne d'appel pour faire demi-tour avec la rame", []),
        (None, []),
    ],
)
def test_stations_citees(texte, attendu):
    assert stations_citees(texte) == attendu


def test_trouver_station():
    noms = {
        42: {"Gare Part-Dieu Vivier Merle", "Gare Part-Dieu V.Merle"},
        48: {"Stade de Gerland"},
        70: {"Gare de Vénissieux"},
        84: {"Gare de Vaise"},
    }
    assert trouver_station("Gare Part-dieu Viver-Merle", noms) == 42
    assert trouver_station("Gare Part-dieu", noms) == 42
    assert trouver_station("Stade Gerland", noms) == 48
    assert trouver_station("Gare", noms) is None  # ambigu
    assert trouver_station("Gare", noms, admises=[84]) == 84


# --- changements de quai ----------------------------------------------------------------------
def test_ascenseur_du_quai_d_arrivee_en_panne(referentiel):
    (bloque,) = verifier(referentiel, [part_dieu(), brotteaux()])
    assert (bloque.code_station, bloque.nom, bloque.ligne) == (41, "Brotteaux", "B")
    assert [a.code_equipement for a in bloque.ascenseurs] == [412]
    assert not bloque.verifie


def test_ascenseur_du_quai_oppose_en_panne(referentiel):
    """Changer de quai demande les deux ascenseurs : la panne de l'un ou l'autre suffit."""
    quai_oppose = brotteaux(411, "direction St-Genis-Laval Hôpital Lyon Sud, accès mezzanine")
    (bloque,) = verifier(referentiel, [part_dieu(), quai_oppose])
    assert [a.code_equipement for a in bloque.ascenseurs] == [411]


def test_sans_autre_panne_ou_hors_des_quais(referentiel):
    assert verifier(referentiel, [part_dieu()]) == []
    rue = brotteaux(413, "correspondance entre la mezzanine et la place Jules Ferry")
    assert verifier(referentiel, [part_dieu(), rue]) == []


def test_autre_ascenseur_connu_sur_le_quai(referentiel):
    deuxieme = brotteaux(414, "du quai direction Charpennes, accès place Jules Ferry")
    deuxieme = asc(414, 41, "Brotteaux", deuxieme.equipement, fin=heure("2026-12-01T10:00"))
    assert verifier(referentiel, [part_dieu(), brotteaux()], connus=[deuxieme]) == []


def test_panne_terminee_ignoree(referentiel):
    """Seules les pannes en cours de la station citée comptent (``en_cours``)."""
    assert verifier(referentiel, [part_dieu()], connus=[brotteaux()]) == []


def test_quai_central_de_la_ligne(referentiel):
    """Bellecour : quai central pour la ligne D, quais latéraux pour la ligne A."""
    assert referentiel[26].quais_centraux == ("D",)
    quai_d = asc(263, 26, "Bellecour", "direction Gare de Vaise ou Gare de Vénissieux")
    quai_a = asc(262, 26, "Bellecour", "direction Perrache, correspondance ligne D")
    ligne_d = asc(
        791, 79, "Guillotière", "direction Gare de Vaise, accès place Gabriel Péri",
        "Pour accéder au quai: D direction Gare de Vaise, changement de quai à Bellecour.",
    )  # fmt: skip
    ligne_a = asc(
        271, 27, "Ampère Victor Hugo", "direction Perrache, accès place Ampère",
        "Pour accéder au quai : métro A direction Perrache, changement de quai à Bellecour.",
    )  # fmt: skip
    assert verifier(referentiel, [ligne_d, quai_d, quai_a]) == []
    (bloque,) = verifier(referentiel, [ligne_a, quai_d, quai_a])
    assert (bloque.ligne, [a.code_equipement for a in bloque.ascenseurs]) == ("A", [262])


def test_valmy_quai_central(referentiel):
    assert referentiel[83].quai_central("D")
    valmy = asc(831, 83, "Valmy", "direction Gare de Vaise ou Gare de Vénissieux")
    vieux_lyon = asc(
        811, 81, "Vieux Lyon", "direction Gare de Vaise, accès place Saint-Jean",
        "Pour accéder : D direction Gare de Vénissieux, changement de quai à Vieux Lyon. "
        "Pour sortir, poursuivre jusqu'à Valmy, faire demi-tour",
    )  # fmt: skip
    assert verifier(referentiel, [vieux_lyon, valmy]) == []


def test_inventaire_verifie(referentiel):
    """Charpennes : 212 et 213 desservent chacun le quai A direction Vaulx-en-Velin."""
    foch = asc(
        231, 23, "Foch", "direction Vaulx-en-Velin La Soie, accès avenue Foch",
        "Pour accéder au quai : métro A direction Perrache, changement de quai à Charpennes.",
    )  # fmt: skip
    a_212 = asc(212, 21, "Charpennes", "du quai direction Vaulx-en-Velin La Soie")
    a_211 = asc(211, 21, "Charpennes", "du quai direction Perrache")
    assert verifier(referentiel, [foch, a_212]) == []
    (bloque,) = verifier(referentiel, [foch, a_211])
    assert bloque.verifie and [a.code_equipement for a in bloque.ascenseurs] == [211]


def test_terminus_a_quai_unique(referentiel):
    """Ligne B à Charpennes : on fait demi-tour sur le même quai."""
    gerland = asc(
        481, 48, "Stade de Gerland", "direction Charpennes, accès allée Pierre de Coubertin",
        "Pour aller direction Saint-Genis-Laval, prenez le métro B direction Charpennes et "
        "faites demi-tour à Charpennes",
    )  # fmt: skip
    a_212 = asc(212, 21, "Charpennes", "du quai direction Vaulx-en-Velin La Soie")
    a_213 = asc(213, 21, "Charpennes", "du quai direction St-Genis-Laval Hôpital Lyon Sud")
    assert verifier(referentiel, [gerland, a_212, a_213]) == []


# --- site -------------------------------------------------------------------------------------
def test_site_signale_l_alternative_compromise(referentiel, tmp_path):
    h = Historique([part_dieu(), brotteaux()], [])
    lignes = charger_lignes(RACINE / "data" / "stations.toml")
    generer(h, referentiel, tmp_path, MAINTENANT, lignes)
    page = (tmp_path / "equipements" / "422.html").read_text(encoding="utf-8")
    assert "<strong>Alternative compromise</strong> : elle fait changer de quai à Brotteaux" in page
    assert '<a href="../equipements/412.html">412</a> est aussi hors service' in page
    accueil = (tmp_path / "index.html").read_text(encoding="utf-8")
    bloc = accueil.split('id="titre-alternatives"')[1].split('id="titre-demi-tour"')[0]
    assert "ascenseur n°422</a>" in bloc
    assert "l'alternative de l'exploitant fait changer de quai à Brotteaux" in bloc
    demi_tour = accueil.split('id="titre-demi-tour"')[1].split('id="titre-reportees"')[0]
    assert "Alternative compromise</a></strong> pour l'ascenseur n°422." in demi_tour
    en_cours = (tmp_path / "en-cours.html").read_text(encoding="utf-8")
    assert "<strong>Alternative compromise</strong> : elle fait changer de quai" in en_cours
    # Pas d'alerte sur la page de Brotteaux : son alternative ne cite pas Part-Dieu.
    page = (tmp_path / "equipements" / "412.html").read_text(encoding="utf-8")
    assert "Alternative compromise" not in page


def test_alternative_compromise_d_une_station_sans_acces(referentiel, tmp_path):
    """Sur l'accueil, elle figure dans la carte de la station et dans le bloc dédié."""
    autre_quai = asc(421, 42, "Gare Part-Dieu V.Merle", "direction Saint-Genis-Laval")
    h = Historique([part_dieu(), autre_quai, brotteaux()], [])
    generer(h, referentiel, tmp_path, MAINTENANT, charger_lignes(RACINE / "data" / "stations.toml"))
    accueil = (tmp_path / "index.html").read_text(encoding="utf-8")
    cartes = accueil.split('id="titre-sans-acces"')[1].split('id="titre-alternatives"')[0]
    assert "Gare Part-Dieu Vivier Merle" in cartes
    assert "(changer de quai à Brotteaux) est <strong>compromise</strong>" in cartes
    bloc = accueil.split('id="titre-alternatives"')[1].split('id="titre-demi-tour"')[0]
    assert "ascenseur n°422</a>" in bloc
    assert "l'alternative de l'exploitant fait changer de quai à Brotteaux" in bloc


def test_saxe_gambetta_selon_l_inventaire(referentiel):
    """Le 443 dessert les deux lignes, même si son libellé ne cite que la ligne D."""
    jean_mace = asc(
        452, 45, "Jean Macé", "direction Charpennes et accès place Jean Macé",
        "Pour accéder au quai : B direction Charpennes, changement de quai à Saxe-Gambetta.",
    )  # fmt: skip
    a_443 = asc(443, 44, "Saxe - Gambetta", "direction Gare de Vénissieux, correspondance B")
    (bloque,) = verifier(referentiel, [jean_mace, a_443])
    assert (bloque.ligne, bloque.verifie) == ("B", True)
    assert [a.code_equipement for a in bloque.ascenseurs] == [443]

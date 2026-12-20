from dataclasses import replace

import pytest

from ascenseurs_lyon.equipements import inventaire, quais_connus
from ascenseurs_lyon.historique import Historique, Indisponibilite, appliquer_releve
from ascenseurs_lyon.stations import (
    DEMI_TOUR,
    DETOUR,
    GENE,
    SANS_ACCES,
    Detour,
    StationRef,
    alternative_hors_station,
    charger_lignes,
    charger_referentiel,
    cle_quai,
    contraste,
    direction_quai,
    etats_stations,
    ligne_du_terminus,
    lignes_equipement,
)

from .conftest import RACINE, heure, sans


@pytest.mark.parametrize(
    ("libelle", "attendu"),
    [
        ("direction Cuire, accès Bd des Canuts", "Cuire"),
        ("direction Charpennes et accès avenue Jean Jaurès", "Charpennes"),
        ("du quai direction Charpennes, accès mezzanine de correspondance", "Charpennes"),
        (
            "direction Gare de Vénissieux, correspondance quai direction Gare de Vaise",
            "Gare de Vénissieux",
        ),
        (
            "du quai direction St-Genis-Laval Hôpital Lyon Sud jusqu'à la sortie",
            "St-Genis-Laval Hôpital Lyon Sud",
        ),
        ("Parc relais ascenseur gauche", None),
        ("mezzanine sur quai ligne D", None),
    ],
)
def test_direction_quai(libelle, attendu):
    assert direction_quai(libelle) == attendu


@pytest.mark.parametrize(
    ("terminus", "ligne"),
    [
        ("St-Genis-Laval Hôpital Lyon Sud", "B"),
        ("Hôtel de Ville", "C"),
        ("Gare de Vénissieux", "D"),
        ("Vaulx-en-Velin La Soie", "A"),
        ("Fourvière", "F2"),
        ("Bellecour", None),
    ],
)
def test_ligne_du_terminus(terminus, ligne):
    assert ligne_du_terminus(terminus) == ligne


@pytest.mark.parametrize(
    ("libelle", "lignes_station", "attendu"),
    [
        ("direction Cuire, accès Bd des Canuts", ["C"], ["C"]),
        ("mezzanine sur quai ligne D", ["A", "D"], ["D"]),
        ("correspondance entre la mezzanine et le tramway T2", ["D"], ["D", "T2"]),
        (
            "de la mezzanine niveau Point Contact, accès rue du Doyenné, jusqu'à la mezzanine "
            "niveau funiculaires direction St Just (par Minimes) ou Fourvière",
            ["D", "F1", "F2"],
            ["F1", "F2"],
        ),
        ("de la mezzanine sud jusqu'à la sortie avenue Jean Jaurès", ["B", "D"], ["B", "D"]),
        ("Parc Relais, ascenseur de gauche", [], []),
    ],
)
def test_lignes_equipement(libelle, lignes_station, attendu):
    assert lignes_equipement(libelle, lignes_station) == attendu


def test_couleur_du_texte_contrastee(referentiel):
    lignes = charger_lignes(RACINE / "data" / "stations.toml")
    assert {"A", "B", "C", "D", "F1", "F2", "T1"} <= set(lignes)
    for ligne in lignes.values():
        assert contraste(ligne.couleur, ligne.couleur_texte) >= 4.5, ligne


def test_alternative_hors_station():
    assert alternative_hors_station("Pour accéder à la station, prenez le C1, C2 ou bus 70")
    assert alternative_hors_station("Liaison impossible")
    assert not alternative_hors_station(
        "prenez le métro direction Hôtel de ville et changez de quai"
    )
    assert not alternative_hors_station(None)


def _etats(alertes, referentiel, quais=None):
    h = Historique()
    appliquer_releve(h, alertes, heure("2026-11-28T18:17"))
    return {e.nom: e for e in etats_stations(h.en_cours, referentiel, quais)}


def test_stations_sans_acces_du_28_novembre(releve, referentiel):
    # Le 263, vu en panne plus tard, dessert aussi le quai central D de Bellecour avec le 265.
    etats = _etats(releve, referentiel, {26: {"gare de vaise ou gare de venissieux": {263}}})
    sans_acces = {nom for nom, e in etats.items() if e.niveau == SANS_ACCES}
    assert sans_acces == {
        "Croix-Rousse",
        "Guillotière Gabriel Péri",
        "Hénon",
    }
    assert etats["Hénon"].lignes == ["C"]
    assert not etats["Hénon"].verifie
    assert etats["Debourg"].niveau == DEMI_TOUR
    # Un seul quai touché : demi-tour, même si l'exploitant propose un bus.
    assert etats["Brotteaux"].niveau == DEMI_TOUR
    assert etats["Bellecour"].niveau == GENE
    assert etats["Laennec"].niveau == GENE  # escaliers uniquement


def test_detour_a_pied_plutot_que_sans_acces(releve, referentiel):
    # IUT Feyssine : le 961 (quais <-> boulevard en hauteur) se contourne à pied.
    etat = _etats(releve, referentiel)["IUT Feyssine"]
    assert etat.niveau == DETOUR
    assert "détour à pied d'environ 470 m" in etat.raisons[0]
    assert "parc de la Feyssine" in etat.raisons[0]
    # Sans détour déclaré, la liaison « impossible » rend la station sans accès.
    referentiel = dict(referentiel)
    referentiel[96] = StationRef(96, "IUT Feyssine", ["T1"])
    assert _etats(releve, referentiel)["IUT Feyssine"].niveau == SANS_ACCES


def test_manufacture_montluc_detour(referentiel):
    # Le 971, seul ascenseur, dessert les deux quais ; la rue du Général Mouton-Duvernet y
    # mène aussi, une centaine de mètres plus loin.
    panne = _ascenseur(
        971, 97, "Liaison entre les quais d'arrivée et de départ", "Liaison impossible"
    )
    (etat,) = etats_stations([panne], referentiel, {})
    assert etat.niveau == DETOUR
    assert "détour à pied d'environ 100\u00a0m" in etat.raisons[0]
    assert "Mouton-Duvernet" in etat.raisons[0]
    sans_detour = {**referentiel, 97: replace(referentiel[97], detours={})}
    (etat,) = etats_stations([panne], sans_detour, {})
    assert etat.niveau == SANS_ACCES


def test_detour_n_efface_pas_les_autres_ascenseurs(releve, referentiel):
    referentiel = dict(referentiel)
    referentiel[58] = StationRef(58, "Hénon", ["C"], detours={581: Detour(581, 300, "test.")})
    etat = _etats(releve, referentiel)["Hénon"]
    assert etat.niveau == DEMI_TOUR  # le 582 reste bloquant
    assert any("n°581" in r and "300 m" in r for r in etat.raisons)


def test_un_seul_quai_touche_donne_un_demi_tour(releve, referentiel):
    etats = _etats(sans(releve, 581), referentiel)  # Hénon : seul le quai Hôtel de Ville reste HS
    assert etats["Hénon"].niveau == DEMI_TOUR


def test_inventaire_verifie_prioritaire(releve, referentiel):
    referentiel = dict(referentiel)
    # Hypothèse de test : un troisième ascenseur (n°583) dessert aussi le quai direction Cuire.
    referentiel[58] = StationRef(
        58,
        "Hénon",
        ["C"],
        quais={"direction Cuire": [[581], [583]], "direction Hôtel de Ville": [[582]]},
    )
    etats = _etats(releve, referentiel)
    assert etats["Hénon"].verifie
    assert etats["Hénon"].niveau == DEMI_TOUR  # le quai Cuire reste accessible par le 583


def test_inventaire_itineraire_en_serie(releve, referentiel):
    referentiel = dict(referentiel)
    referentiel[79] = StationRef(
        79,
        "Guillotière",
        ["D"],
        quais={
            "direction Gare de Vaise": [[790, 793]],
            "direction Gare de Vénissieux": [[792, 793]],
        },
    )
    etats = _etats(releve, referentiel)
    assert etats["Guillotière"].niveau == SANS_ACCES  # le 793 (mezzanine -> rue) bloque tout
    assert etats["Guillotière"].verifie


def _charpennes(releve, *codes):
    """Ascenseurs de Charpennes hors service, absents de l'extrait du 28/11."""
    modele = next(a for a in releve if a.code_equipement == 582)
    libelles = {
        211: "du quai direction Perrache, correspondance ligne B direction St-Genis-Laval "
        "Hôp. Sud et accès cours Emile Zola",
        212: "du quai direction Vaulx-en-Velin La Soie, correspondance ligne B direction "
        "Gare d'Oullins et accès cours Emile Zola",
        213: "du quai direction St-Genis-Laval Hôpital Lyon Sud, correspondance ligne A "
        "direction Perrache par le couloir de liaison, accès Place Charles Hernu.",
    }
    return [
        replace(
            modele,
            code_equipement=code,
            code_station=21,
            nom_station="Charpennes",
            equipement=libelles[code],
        )
        for code in codes
    ]


@pytest.mark.parametrize(
    ("codes", "niveau"),
    [
        ((213,), GENE),  # le 212 dessert les mêmes quais
        ((212,), GENE),
        # Quai A direction Perrache accessible par le 211, mais le quai de la ligne B
        # (terminus, seul quai de la ligne) est bloqué : pas de demi-tour possible.
        ((212, 213), SANS_ACCES),
        ((211,), DEMI_TOUR),
        ((211, 213), DEMI_TOUR),
        ((211, 212, 213), SANS_ACCES),
    ],
)
def test_charpennes_212_et_213_du_meme_cote(releve, referentiel, codes, niveau):
    etats = _etats(sans(releve, *range(211, 214)) + _charpennes(releve, *codes), referentiel)
    assert etats["Charpennes"].verifie
    assert etats["Charpennes"].niveau == niveau


def test_quai_sans_demi_tour_hors_inventaire(tmp_path):
    chemin = tmp_path / "stations.toml"
    chemin.write_text(
        '[stations.21]\nquais_sans_demi_tour = ["ligne B"]\n\n'
        '[stations.21.quais]\n"de la ligne B" = [212, 213]\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="ligne B"):
        charger_referentiel(chemin)


def test_station_absente_du_referentiel(releve):
    etats = _etats(releve, {})
    assert etats["Hénon"].lignes == ["C"]  # déduite des directions Cuire / Hôtel de Ville
    assert etats["Gare de Vaise"].lignes == ["?"]


def test_inventaire_des_equipements_vus(releve):
    h = Historique()
    appliquer_releve(h, releve, heure("2026-11-28T18:17"))
    connus = inventaire(h.indisponibilites)
    assert connus[412].quai == "Charpennes"
    assert connus[793].quai is None  # mezzanine -> rue
    quais = quais_connus(connus)
    assert quais[58] == {"cuire": {581}, "hotel de ville": {582}}
    assert 2002 not in connus or 20 not in quais  # les escaliers ne comptent pas


def test_deuxieme_ascenseur_connu_sur_le_quai(releve, referentiel):
    # L'historique a déjà vu un n°585 sur le quai direction Cuire de Hénon.
    h = Historique()
    appliquer_releve(h, releve, heure("2026-11-28T18:17"))
    quais = {58: {"cuire": {581, 585}, "hotel de ville": {582}}}
    etats = {e.nom: e for e in etats_stations(h.en_cours, referentiel, quais)}
    assert etats["Hénon"].niveau == DEMI_TOUR
    assert any("585" in r for r in etats["Hénon"].raisons)


def test_quai_unique_sans_demi_tour(releve, referentiel):
    referentiel = dict(referentiel)
    referentiel[47] = StationRef(47, "Debourg", ["B"], quai_unique=True)
    etats = _etats(releve, referentiel)
    assert etats["Debourg"].niveau == SANS_ACCES  # le 472 dessert le seul quai
    referentiel[74] = StationRef(74, "Grange Blanche", ["D"], quai_unique=True)
    etats = _etats(releve, referentiel)
    assert etats["Grange Blanche"].niveau == GENE  # 743 : mezzanine -> tramway


# --- quais centraux ---------------------------------------------------------------------------
def _ascenseur(code, station, libelle, consequence=None):
    debut = heure("2026-12-03T11:20")
    return Indisponibilite(
        id=f"{code}-1",
        code_equipement=code,
        type_equipement="ASCENSEUR",
        code_station=station,
        nom_station="",
        equipement=libelle,
        debut_indispo=debut,
        premiere_observation=debut,
        derniere_observation=debut,
        consequence=consequence,
    )


BELLECOUR = {
    261: "direction Vaulx-en-Velin La Soie, correspondance ligne A direction Perrache et ligne D",
    262: "direction Perrache, correspondance ligne D direction Gare de Vaise ou Gare de Vénissieux",
    263: "direction Gare de Vaise ou Gare de Vénissieux, correspondance Ligne A direction Perrache",
    264: "direction Vaulx-en-Velin La Soie, accès rue de la République",
    265: "mezzanine sur quai ligne D",
}


@pytest.mark.parametrize(
    ("libelle", "cle"),
    [
        ("direction Cuire, accès Bd des Canuts", "cuire"),
        ("mezzanine sur quai ligne D", "quai ligne d"),
        ("du quai central jusqu'à la mezzanine", "quai central"),
        ("correspondance entre la mezzanine et la place Valmy", None),
    ],
)
def test_cle_quai(libelle, cle):
    assert cle_quai(libelle) == cle


@pytest.mark.parametrize(
    ("en_panne", "niveau"),
    [
        ((265,), GENE),  # le 263 dessert encore le quai central D
        ((263,), GENE),  # le 265 aussi
        ((263, 265), SANS_ACCES),  # quai central bloqué : demi-tour inutile
        ((262,), DEMI_TOUR),  # quai latéral de la ligne A
        ((261, 264), DEMI_TOUR),
        ((264, 265), GENE),
    ],
)
def test_bellecour_quai_central_de_la_ligne_d(referentiel, en_panne, niveau):
    assert referentiel[26].quais_centraux == ("D",)
    tous = [_ascenseur(code, 26, libelle) for code, libelle in BELLECOUR.items()]
    en_cours = [i for i in tous if i.code_equipement in en_panne]
    (etat,) = etats_stations(en_cours, referentiel, quais_connus(inventaire(tous)))
    assert etat.niveau == niveau
    assert not etat.verifie


def test_valmy_quai_unique(referentiel):
    """831 : quai central <-> mezzanine ; 832 : mezzanine <-> place Valmy."""
    assert referentiel[83].quai_unique
    quai = _ascenseur(831, 83, "direction Gare de Vaise ou Gare de Vénissieux")
    (etat,) = etats_stations([quai], referentiel, quais_connus(inventaire([quai])))
    assert etat.niveau == SANS_ACCES
    rue = _ascenseur(
        832, 83, "correspondance entre la mezzanine et la place Valmy",
        "Pour accéder au métro D, prendre le bus C6 direction Campus Lyon Ouest",
    )  # fmt: skip
    (etat,) = etats_stations([rue], referentiel, {})
    assert etat.niveau == SANS_ACCES


SAXE_GAMBETTA = {
    441: "direction Charpennes, correspondance Ligne D Gare de Vaise ou Gare de Vénissieux",
    442: "direction Gare de Vaise ou Gare de Vénissieux, correspondance ligne B, accès avenue",
    443: "direction Gare de Vénissieux, correspondance Ligne B, accès place Victor Basch",
}


@pytest.mark.parametrize(
    ("en_panne", "niveau"),
    [
        ((443,), SANS_ACCES),  # les deux quais B passent par le 443
        ((441,), DEMI_TOUR),  # quai B direction Charpennes
        ((442,), DEMI_TOUR),  # quai D direction Gare de Vénissieux
        ((441, 442), DEMI_TOUR),  # un quai bloqué par ligne : demi-tour sur chacune
    ],
)
def test_saxe_gambetta_inventaire(referentiel, en_panne, niveau):
    en_cours = [_ascenseur(code, 44, SAXE_GAMBETTA[code]) for code in en_panne]
    (etat,) = etats_stations(en_cours, referentiel)
    assert etat.niveau == niveau
    assert etat.verifie


def test_saxe_gambetta_raison_par_ligne(referentiel):
    (etat,) = etats_stations([_ascenseur(443, 44, SAXE_GAMBETTA[443])], referentiel)
    assert etat.raisons == [
        "Aucun quai de la ligne B ne permet de rejoindre la surface en ascenseur (direction "
        "Charpennes (ligne B), direction Saint-Genis-Laval (ligne B)) : faire demi-tour ne "
        "permet pas de sortir."
    ]

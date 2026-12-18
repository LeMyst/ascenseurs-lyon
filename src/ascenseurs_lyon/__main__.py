"""Ligne de commande : ``python -m ascenseurs_lyon collecter``, puis ``generer``."""

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

from . import FUSEAU, arrets, equipements, historique, interruptions, site, source, trafic
from .stations import SANS_ACCES, charger_lignes, charger_referentiel, lignes_indispo

VAR_IDENTIFIANT = "DATAGRANDLYON_IDENTIFIANT"
VAR_MOT_DE_PASSE = "DATAGRANDLYON_MOT_DE_PASSE"
#: Code de sortie de « collecter » quand le flux ne répond pas (voir collecte.yml).
CODE_FLUX_INJOIGNABLE = 3


def _maintenant(texte: str | None) -> datetime:
    if texte:
        date = datetime.fromisoformat(texte)
        return date.replace(tzinfo=FUSEAU) if date.tzinfo is None else date.astimezone(FUSEAU)
    return datetime.now(FUSEAU).replace(second=0, microsecond=0)


def collecter(args) -> int:
    maintenant = _maintenant(args.maintenant)
    try:
        if args.fichier:
            alertes = source.lire_fichier(args.fichier)
        else:
            identifiant = os.environ.get(VAR_IDENTIFIANT)
            mot_de_passe = os.environ.get(VAR_MOT_DE_PASSE)
            if not identifiant or not mot_de_passe:
                print(
                    f"Variables {VAR_IDENTIFIANT} et {VAR_MOT_DE_PASSE} manquantes "
                    "(ou utilisez --fichier).",
                    file=sys.stderr,
                )
                return 2
            alertes = source.telecharger(identifiant, mot_de_passe, url=args.url)
    except source.ErreurReseau as erreur:
        # Code distinct : le workflow relance alors la collecte sur une autre machine.
        print(f"Erreur de lecture du flux : {erreur}", file=sys.stderr)
        return CODE_FLUX_INJOIGNABLE
    except source.ErreurSource as erreur:
        print(f"Erreur de lecture du flux : {erreur}", file=sys.stderr)
        return 1

    hist = historique.charger(args.donnees)
    try:
        bilan = historique.appliquer_releve(hist, alertes, maintenant)
    except historique.ErreurHistorique as erreur:
        print(f"Relevé ignoré : {erreur}", file=sys.stderr)
        return 1
    chemin = Path(args.donnees) / "stations.toml"
    manuel = charger_referentiel(chemin)
    auto, messages = _lignes_automatiques(args, alertes, manuel, maintenant)
    referentiel = arrets.completer_referentiel(manuel, auto)
    connus = equipements.inventaire(hist.indisponibilites)

    def lignes_de(indispo):
        return lignes_indispo(indispo, referentiel)

    alertes_trafic, messages_trafic = _alertes_trafic(args, chemin, maintenant)
    messages += messages_trafic
    messages += _messages_fermetures(alertes_trafic, referentiel, maintenant)
    arrets_lignes = interruptions.toutes(chemin, hist, lignes_de, alertes_trafic, referentiel)
    messages += [
        _message_detection(i)
        for i in arrets_lignes
        if i.origine == interruptions.DETECTEE and i.debut == maintenant
    ]

    comptees, ecartees = interruptions.separer(hist.en_cours, arrets_lignes, lignes_de, maintenant)
    etats = interruptions.etats_comptes(
        comptees, referentiel, equipements.quais_connus(connus), arrets_lignes, maintenant
    )
    sans_acces = sum(1 for e in etats if e.niveau == SANS_ACCES)
    historique.ajouter_collecte(hist, maintenant, sans_acces, en_cours=comptees)
    historique.enregistrer(hist, args.donnees, alertes)
    equipements.enregistrer(connus, args.donnees)

    print(f"Collecte du {maintenant:%d/%m/%Y %H:%M} : {len(alertes)} équipements hors service.")
    print(bilan.resume())
    if ecartees:
        print(
            f"{len(ecartees)} équipement(s) fermé(s) pendant une interruption de ligne, "
            "non comptés."
        )
    messages += interruptions.alertes_reouverture(
        hist.en_cours, arrets_lignes, lignes_de, maintenant
    )
    inconnues = sorted({a.code_station for a in alertes} - set(manuel))
    if inconnues:
        print(f"Stations absentes du référentiel : {', '.join(map(str, inconnues))}")
    for message in messages:
        print(message)
    return 0


def _alertes_trafic(args, chemin, maintenant):
    """Relève les alertes trafic et met à jour ``alertes_trafic.json``.

    Renvoie les alertes connues et les messages à afficher. Un échec n'empêche pas la
    collecte : les interruptions annoncées gardent alors leur dernier état connu.
    """
    alertes = trafic.charger(args.donnees)
    if args.sans_trafic or (args.fichier and not args.fichier_trafic):
        return alertes, []
    try:
        if args.fichier_trafic:
            releve = trafic.lire_fichier(args.fichier_trafic)
        else:
            releve = trafic.telecharger(
                os.environ[VAR_IDENTIFIANT], os.environ[VAR_MOT_DE_PASSE], url=args.url_trafic
            )
    except source.ErreurSource as erreur:
        return alertes, [f"Alertes trafic indisponibles, interruptions non mises à jour : {erreur}"]
    nouvelles = trafic.appliquer(alertes, releve, maintenant, set(charger_lignes(chemin)))
    trafic.enregistrer(alertes, args.donnees)
    return alertes, [f"{nouvelles} nouvelle(s) alerte(s) trafic."] if nouvelles else []


def _messages_fermetures(alertes_trafic, referentiel, maintenant) -> list[str]:
    """Fermetures de station annoncées à cette collecte : reconnues, ou à déclarer."""
    lignes_connues = {ligne for station in referentiel.values() for ligne in station.lignes or []}
    messages = []
    for alerte in alertes_trafic:
        if alerte.premiere_observation != maintenant or alerte.ligne not in lignes_connues:
            continue
        if not trafic.annonce_fermeture(alerte):
            continue
        motif = trafic.motif_neutre(alerte.cause).lower()
        codes = trafic.stations_fermees(alerte, referentiel)
        if codes:
            noms = ", ".join(sorted(referentiel[code].nom for code in codes))
            messages.append(
                f"Fermeture de station annoncée : {noms}, ligne {alerte.ligne} ({motif}). "
                "Ses équipements arrêtés pendant la fermeture ne seront pas comptés."
            )
        else:
            messages.append(
                f"Fermeture de station annoncée sur la ligne {alerte.ligne} ({motif}), mais "
                f"pas reconnue : « {alerte.titre} ». La déclarer dans stations.toml "
                "(interruption avec stations = [...]) si des équipements sont fermés."
            )
    return messages


def _message_detection(interruption) -> str:
    texte = (
        f"Arrêt détecté : {interruption.nom_lignes}, {interruption.nb_equipements} "
        "équipements fermés en même temps"
    )
    if interruption.stations:
        texte += f" dans {len(interruption.stations)} station(s)"
    if interruption.motif:
        texte += f" (motif annoncé : {interruption.motif.lower()})"
    return texte + ". Le déclarer dans stations.toml pour préciser le motif ou les heures."


def _lignes_automatiques(args, alertes, manuel, maintenant):
    """Complète ``stations_auto.json`` pour les stations sans lignes dans ``stations.toml``.

    Renvoie les stations automatiques et les messages à afficher. Un échec du téléchargement
    des points d'arrêt n'empêche pas la collecte.
    """
    auto = arrets.charger(args.donnees)
    # Une station décrite depuis dans stations.toml n'a plus besoin du résultat automatique.
    gardees = {c: s for c, s in auto.items() if not (c in manuel and manuel[c].lignes)}
    a_chercher = {
        a.code_station: a.nom_station
        for a in alertes
        if not (a.code_station in manuel and manuel[a.code_station].lignes)
        and not (a.code_station in gardees and gardees[a.code_station].lignes)
    }
    messages = []
    nouvelles = {}
    if a_chercher and not args.sans_arrets:
        try:
            points = arrets.telecharger(args.url_arrets)
        except source.ErreurSource as erreur:
            messages.append(f"Points d'arrêt indisponibles, lignes non complétées : {erreur}")
        else:
            lignes = set(charger_lignes(Path(args.donnees) / "stations.toml"))
            nouvelles = arrets.completer(
                a_chercher, arrets.index_lignes(points, lignes), maintenant
            )
            for code, nom in sorted(a_chercher.items()):
                if code in nouvelles:
                    trouvees = ", ".join(nouvelles[code].lignes)
                    messages.append(f"Lignes trouvées pour la station {code} ({nom}) : {trouvees}")
                else:
                    messages.append(f"Aucun point d'arrêt trouvé pour la station {code} ({nom})")
    gardees.update(nouvelles)
    if gardees != auto:
        arrets.enregistrer(gardees, args.donnees)
    return gardees, messages


def _referentiel(args):
    chemin = Path(args.donnees) / "stations.toml"
    referentiel = arrets.completer_referentiel(
        charger_referentiel(chemin), arrets.charger(args.donnees)
    )
    return chemin, referentiel


def _interruptions(args, hist, chemin, referentiel):
    """Interruptions déclarées, annoncées (alertes trafic relevées) et détectées."""

    def lignes_de(indispo):
        return lignes_indispo(indispo, referentiel)

    return interruptions.toutes(chemin, hist, lignes_de, trafic.charger(args.donnees), referentiel)


def recompter_collectes(args) -> int:
    """Applique les interruptions de ligne et les détours aux collectes déjà enregistrées.

    Les relevés de chaque collecte sont relus dans l'historique git du dossier des données.
    """
    hist = historique.charger(args.donnees)
    chemin, referentiel = _referentiel(args)
    quais = equipements.quais_connus(equipements.inventaire(hist.indisponibilites))
    modifiees, sans_releve = interruptions.recompter_collectes(
        hist,
        _interruptions(args, hist, chemin, referentiel),
        lambda indispo: lignes_indispo(indispo, referentiel),
        referentiel,
        quais,
        historique.releves_enregistres(args.donnees),
    )
    if modifiees:
        historique.enregistrer(hist, args.donnees)
    print(f"{modifiees} collecte(s) recalculée(s) sur {len(hist.collectes)}.")
    if sans_releve:
        print(
            f"{sans_releve} collecte(s) inchangée(s) faute de relevé dans l'historique git "
            "(clone partiel, ou données hors d'un dépôt ?)."
        )
    return 0


def generer(args) -> int:
    hist = historique.charger(args.donnees)
    chemin, referentiel = _referentiel(args)
    maintenant = _maintenant(args.maintenant)
    fichiers = site.generer(
        hist,
        referentiel,
        args.sortie,
        maintenant,
        charger_lignes(chemin),
        _interruptions(args, hist, chemin, referentiel),
    )
    print(f"{len(fichiers)} fichiers générés dans {args.sortie}/")
    return 0


def main(argv: list[str] | None = None) -> int:
    analyseur = argparse.ArgumentParser(
        prog="ascenseurs_lyon",
        description="Historique des pannes d'ascenseurs et d'escaliers mécaniques à Lyon.",
    )
    analyseur.add_argument("--donnees", type=Path, default=Path("data"), help="dossier des données")
    analyseur.add_argument(
        "--maintenant",
        help="date à utiliser au lieu de l'heure actuelle (ISO 8601, pour les tests)",
    )
    commandes = analyseur.add_subparsers(dest="commande", required=True)

    c = commandes.add_parser("collecter", help="relever le flux et mettre à jour l'historique")
    c.add_argument("--fichier", type=Path, help="lire un export CSV/JSON au lieu de l'API")
    c.add_argument("--url", default=source.URL_FLUX, help="adresse du flux JSON")
    c.add_argument(
        "--url-arrets", default=arrets.URL_ARRETS, help="adresse du jeu des points d'arrêt"
    )
    c.add_argument(
        "--sans-arrets",
        action="store_true",
        help="ne pas chercher les lignes des stations absentes du référentiel",
    )
    c.add_argument("--url-trafic", default=trafic.URL_TRAFIC, help="adresse des alertes trafic")
    c.add_argument(
        "--fichier-trafic",
        type=Path,
        help="lire un relevé JSON des alertes trafic au lieu de l'API",
    )
    c.add_argument(
        "--sans-trafic",
        action="store_true",
        help="ne pas relever les alertes trafic (interruptions annoncées par l'exploitant)",
    )
    c.set_defaults(fonction=collecter)

    g = commandes.add_parser("generer", help="générer le site statique")
    g.add_argument("--sortie", type=Path, default=Path("_site"), help="dossier de sortie")
    g.set_defaults(fonction=generer)

    r = commandes.add_parser(
        "recompter-collectes",
        help=(
            "appliquer les interruptions de ligne et les détours de stations.toml "
            "aux collectes enregistrées"
        ),
    )
    r.set_defaults(fonction=recompter_collectes)

    args = analyseur.parse_args(argv)
    return args.fonction(args)


if __name__ == "__main__":
    sys.exit(main())

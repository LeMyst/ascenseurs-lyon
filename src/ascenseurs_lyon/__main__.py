"""Ligne de commande : ``python -m ascenseurs_lyon collecter``, puis ``generer``."""

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

from . import FUSEAU, historique, site, source
from .stations import SANS_ACCES, charger_lignes, charger_referentiel, etats_stations

VAR_IDENTIFIANT = "DATAGRANDLYON_IDENTIFIANT"
VAR_MOT_DE_PASSE = "DATAGRANDLYON_MOT_DE_PASSE"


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
    except source.ErreurSource as erreur:
        print(f"Erreur de lecture du flux : {erreur}", file=sys.stderr)
        return 1

    hist = historique.charger(args.donnees)
    try:
        bilan = historique.appliquer_releve(hist, alertes, maintenant)
    except historique.ErreurHistorique as erreur:
        print(f"Relevé ignoré : {erreur}", file=sys.stderr)
        return 1
    referentiel = charger_referentiel(Path(args.donnees) / "stations.toml")
    sans_acces = sum(
        1 for e in etats_stations(hist.en_cours, referentiel) if e.niveau == SANS_ACCES
    )
    historique.ajouter_collecte(hist, maintenant, sans_acces)
    historique.enregistrer(hist, args.donnees, alertes)

    print(f"Collecte du {maintenant:%d/%m/%Y %H:%M} : {len(alertes)} équipements hors service.")
    print(bilan.resume())
    inconnues = sorted({a.code_station for a in alertes} - set(referentiel))
    if inconnues:
        print(f"Stations absentes du référentiel : {', '.join(map(str, inconnues))}")
    return 0


def generer(args) -> int:
    hist = historique.charger(args.donnees)
    chemin = Path(args.donnees) / "stations.toml"
    maintenant = _maintenant(args.maintenant)
    fichiers = site.generer(
        hist, charger_referentiel(chemin), args.sortie, maintenant, charger_lignes(chemin)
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
    c.set_defaults(fonction=collecter)

    g = commandes.add_parser("generer", help="générer le site statique")
    g.add_argument("--sortie", type=Path, default=Path("_site"), help="dossier de sortie")
    g.set_defaults(fonction=generer)

    args = analyseur.parse_args(argv)
    return args.fonction(args)


if __name__ == "__main__":
    sys.exit(main())

# Ascenseurs en panne à Lyon

Site statique (GitHub Pages) qui garde la mémoire des pannes d'ascenseurs et d'escaliers
mécaniques du métro, des funiculaires et du tramway lyonnais :

- **historique** de chaque indisponibilité, équipement par équipement ;
- **évolution de la date de remise en service annoncée**, avec le nombre de reports ;
- **statistiques** : durées, reports, fiabilité des dates annoncées, stations les plus touchées ;
- **stations sans accès en ascenseur**, où une personne en fauteuil ne peut pas sortir,
  même en faisant demi-tour pour arriver par l'autre quai.

Site indépendant et non officiel, sans lien avec SYTRAL Mobilités ni avec l'exploitant du réseau.

Contient des informations de la base de données « Alerte accessibilité du réseau des Transports
en Commun Lyonnais » (SYTRAL Mobilités, [data.grandlyon.com](https://data.grandlyon.com/portail/fr/jeux-de-donnees/alerte-accessibilite-reseau-transports-commun-lyonnais/info)),
disponible sous [Licence Mobilités](https://data.grandlyon.com/portail/fr/assets/licences/Licence_mobilit%C3%A9s_V_02_2021.pdf).

Contient des informations de la base de données « Alertes trafic du réseau des Transports en
Commun Lyonnais (v2) » (SYTRAL Mobilités, [data.grandlyon.com](https://data.grandlyon.com/portail/fr/jeux-de-donnees/alertes-trafic-reseau-transports-commun-lyonnais-v2/info)),
disponible sous [Licence Mobilités](https://data.grandlyon.com/portail/fr/assets/licences/Licence_mobilit%C3%A9s_V_02_2021.pdf) :
le site y lit les lignes arrêtées, pour ne pas compter comme des pannes les ascenseurs fermés
faute de circulation.

## Fonctionnement

```
Toutes les 30 minutes, de 8 h à minuit (GitHub Actions, déclencheur externe)
  └─ collecter : télécharge le flux SYTRAL (équipements hors service à cet instant)
                 compare avec l'historique et met à jour data/
                 enregistre les données dans le dépôt (commit)
  └─ generer   : produit le site HTML dans _site/
  └─ publication sur GitHub Pages
```

Le flux ne donne que l'état courant : c'est la comparaison des relevés successifs qui
reconstitue l'historique. L'historique complet est donc dans le dépôt (`data/`), et l'historique
git garde aussi chaque relevé brut (`data/dernier_releve.json`).

## Mise en place

1. **Créer le dépôt GitHub** et y pousser ce code (branche `main`). Avec un compte gratuit,
   GitHub Pages demande un dépôt public.
2. **Compte data.grandlyon.com.** L'API demande le mot de passe *plateforme*, distinct du mot de
   passe GrandLyon Connect (même identifiant). Pour le définir : se déconnecter, puis passer par
   <https://data.grandlyon.com/portail/fr/mot-de-passe-oublie>
   ([documentation](https://rdata-grandlyon.readthedocs.io/fr/latest/authentification.html)).
   Ces identifiants sont personnels : un compte dédié au projet est préférable.
   Test : `curl -u IDENTIFIANT:MOT_DE_PASSE "https://download.data.grandlyon.com/ws/rdata/tcl_sytral.tclalerteaccessibilite/all.json"`
   Le même compte doit avoir accès au jeu « Alertes trafic » :
   `curl -u IDENTIFIANT:MOT_DE_PASSE "https://download.data.grandlyon.com/ws/rdata/tcl_sytral.tclalertetrafic_2/all.json?maxfeatures=5"`.
   Sans cet accès, la collecte continue mais signale « Alertes trafic indisponibles » : les
   arrêts de ligne ne sont alors reconnus que par leurs fermetures en bloc.
3. **Secrets du dépôt** : *Settings → Secrets and variables → Actions → New repository secret* :
   - `DATAGRANDLYON_IDENTIFIANT`
   - `DATAGRANDLYON_MOT_DE_PASSE` (le mot de passe plateforme)
4. **GitHub Pages** : *Settings → Pages → Build and deployment → Source : GitHub Actions*.
5. **Première collecte** : onglet *Actions → Collecte et publication → Run workflow*.
   Le site est publié à l'adresse `https://<compte>.github.io/<dépôt>/`.
6. **Déclencheur externe** : voir la section suivante. Sans lui, il ne reste que les trois relevés
   de secours par jour.

Ensuite, tout est automatique. Si l'enregistrement des données échoue avec une erreur de droits,
vérifier *Settings → Actions → General → Workflow permissions* (« Read and write permissions »).

## Déclencheur externe (cron Debian)

GitHub retarde ou saute souvent ses tâches planifiées. Une machine Debian, allumée en permanence,
appelle donc le workflow toutes les 30 minutes. Le `cron` de Debian ne gère pas de fuseau par
crontab : il tourne jour et nuit, et le script vérifie l'heure de Lyon.

1. **Jeton GitHub** : *Settings → Developer settings → Personal access tokens → Fine-grained
   tokens*. Le limiter à ce seul dépôt (*Only select repositories*), permission *Actions : Read and
   write*, avec une date d'expiration à noter. Il peut lancer et annuler des workflows, mais pas
   modifier le code. Il ne doit jamais figurer dans le dépôt.
2. **Paquets** (sans `tzdata`, l'heure serait lue en UTC sans avertissement) :

   ```bash
   sudo apt install cron curl ca-certificates tzdata
   ```

3. **Enregistrer le jeton**, lisible par soi seul :

   ```bash
   install -d -m 700 ~/.config/ascenseurs-lyon ~/bin
   install -m 600 /dev/null ~/.config/ascenseurs-lyon/curl.conf
   nano ~/.config/ascenseurs-lyon/curl.conf
   ```

   Contenu, sur une seule ligne :

   ```text
   header = "Authorization: Bearer COLLER_LE_JETON_ICI"
   ```

4. **Script** `~/bin/declencher-collecte` (remplacer `<compte>/<dépôt>`), puis
   `chmod 700 ~/bin/declencher-collecte` :

   ```sh
   #!/bin/sh
   set -eu

   # Pas de collecte entre minuit et 8 h, heure de Lyon.
   heure=$(TZ=Europe/Paris date +%-H)
   if [ "$heure" -lt 8 ]; then
       exit 0
   fi

   curl -fsS --max-time 30 --retry 2 -o /dev/null \
       -K "$HOME/.config/ascenseurs-lyon/curl.conf" \
       -H "Accept: application/vnd.github+json" \
       -H "Content-Type: application/json" \
       -d '{"ref":"main"}' \
       "https://api.github.com/repos/<compte>/<dépôt>/actions/workflows/collecte.yml/dispatches"

   echo "Collecte demandée."
   ```

5. **Essai**, entre 8 h et minuit : `~/bin/declencher-collecte` affiche « Collecte demandée. » et une
   exécution apparaît dans l'onglet *Actions*. Erreur 401 : jeton faux ou expiré ; 403 : permission
   *Actions* manquante ; 404 : jeton sans accès au dépôt.
6. **Tâche planifiée**, avec `crontab -e` :

   ```text
   */30 * * * * $HOME/bin/declencher-collecte 2>&1 | logger -t ascenseurs-lyon
   ```

7. **Vérification** :

   ```bash
   sudo journalctl -t ascenseurs-lyon --since today
   ```

   Le journal montre seulement que GitHub a accepté la demande : le résultat de la collecte se lit
   dans l'onglet *Actions*. Les relevés manqués quand la machine est éteinte ne sont pas rattrapés.

Pour collecter à la main entre minuit et 8 h : *Actions → Collecte et publication → Run workflow*,
case *forcer* cochée.

## Utilisation locale

Python 3.15 et [uv](https://docs.astral.sh/uv/) :

```bash
uv sync
# à partir d'un export CSV ou JSON du portail :
uv run python -m ascenseurs_lyon collecter --fichier export.csv
# ou à partir de l'API :
export DATAGRANDLYON_IDENTIFIANT=... DATAGRANDLYON_MOT_DE_PASSE=...
uv run python -m ascenseurs_lyon collecter
# générer le site dans _site/ :
uv run python -m ascenseurs_lyon generer
# tests :
uv run pytest
```

L'option `--maintenant 2026-11-28T18:00` remplace l'heure actuelle (essais, rattrapage).

## Données produites (`data/`)

| Fichier | Contenu |
|---|---|
| `indisponibilites.json` | Chaque épisode : équipement, début, fin, causes successives, alternative indiquée, et toutes les dates de remise en service relevées |
| `collectes.csv` | Une ligne par collecte : nombre d'ascenseurs et d'escaliers hors service, stations sans accès |
| `dernier_releve.json` | Le dernier relevé brut (normalisé) ; l'historique git garde les précédents |
| `stations.toml` | Référentiel des stations (à compléter, voir ci-dessous) |
| `stations_auto.json` | Fichier généré : lignes des stations absentes de `stations.toml`, retrouvées par leur nom dans le jeu « Points d'arrêt » (Licence Ouverte). `stations.toml` reste prioritaire |
| `alertes_trafic.json` | Fichier généré : alertes trafic des lignes de métro, de funiculaire et de tramway, relevées à chaque collecte et gardées après leur disparition (fins annoncées successives) |

## Référentiel des stations

`data/stations.toml` associe le `code_station` du flux au nom et aux lignes de la station.
Une station inconnue reste affichée (ligne déduite des directions, sinon « ? ») et la collecte
la signale dans son journal : il suffit alors de l'ajouter.

Pour rendre exacte la détection des stations sans accès, on peut décrire l'**inventaire complet**
des ascenseurs d'une station, quai par quai (voir l'exemple en tête du fichier). Sans inventaire,
le site applique une détection automatique, signalée comme telle :

- les ascenseurs des deux quais (directions opposées) sont hors service en même temps ;
- ou l'alternative indiquée par l'exploitant renvoie vers une autre station (bus) ou est
  « impossible ».

Quand un chemin sans marches, plus long, remplace un ascenseur (IUT Feyssine : quais ->
boulevard Laurent Bonnevay ; Manufacture Montluc : rue du Général Mouton-Duvernet -> quais),
on le déclare dans `[[stations.N.detours]]` (ascenseur, distance,
itinéraire) : sa panne classe la station « détour à pied » et non « sans accès ».

Les plans des stations publiés par l'exploitant, ou une demande au producteur des données
(adresse de contact indiquée sur la fiche du jeu de données), permettent de compléter cet
inventaire.

La section `[lignes]` du même fichier donne le nom et la couleur de repérage de chaque ligne.
La ligne d'un équipement est déduite de sa localisation (direction du quai, ligne nommée,
accès aux funiculaires) ; à défaut, ce sont toutes les lignes de la station.

## Marques, droits et licence

- **Aucune marque ni élément protégé** : le nom du site est neutre, aucun logo, pictogramme,
  police ou charte graphique officiels n'est repris. Les lignes sont désignées par leur nom
  (« Métro A », « Tramway T1 ») et une simple couleur de repérage, modifiable dans
  `data/stations.toml`. La Licence Mobilités précise qu'elle ne s'applique pas aux marques
  associées à la base de données.
- **Mention de la source** (Licence Mobilités, art. 5.4) : présente en pied de chaque page, avec
  un lien vers le texte de la licence. Le fichier `data/indisponibilites.json` contient aussi la
  mention et l'adresse de la licence (art. 5.3).
- **Base dérivée** : l'historique publié dans `data/` est une base dérivée. La licence demande
  qu'elle reste sous la même licence (art. 5.5) et qu'une copie en soit accessible gratuitement
  (art. 5.8), ce que fait le dépôt public. L'article 5.6 d prévoit, dans certains cas, une
  republication sur le Point d'accès national (transport.data.gouv.fr) : à vérifier avec le
  producteur.
- Les noms de stations sont des noms de lieux ; les noms commerciaux associés à certaines
  stations ne sont pas repris (voir `data/stations.toml`).

Ces points relèvent d'une lecture attentive des textes, pas d'un avis juridique.

## Limites connues

- Pas de relevé entre minuit et 8 h : une panne de nuit n'est pas vue, et une fin de nuit n'est
  connue qu'à plusieurs heures près. En journée, la précision est de 30 minutes si le déclencheur
  externe fonctionne ; sinon, il ne reste que les trois relevés de secours de GitHub, souvent en
  retard.
- Le flux de data.grandlyon.com ne répond parfois pas à la machine de GitHub qui fait le
  relevé. La même exécution réessaie alors sur une autre machine (quatre fois au plus, de plus en
  plus espacées, sur moins de 30 minutes). Si tous les essais échouent, l'exécution est en échec dans
  l'onglet *Actions* : ce relevé manque et la précision tombe à 1 heure.
- Jusqu'à fin novembre 2026 : quatre relevés par jour au plus, donc des reports moins bien vus.
- Le nombre de reports est un minimum (plusieurs changements entre deux relevés comptent pour un).
- La date de début est fournie au jour près.
- Les noms des actions GitHub (`actions/checkout@v7`, `actions/setup-python@v7`,
  `actions/upload-pages-artifact@v5`, `actions/deploy-pages@v5`) sont à mettre à jour au fil
  de leurs nouvelles versions.

## Organisation du code

```
src/ascenseurs_lyon/
  source.py      lecture du flux (API Basic Auth, CSV, JSON)
  historique.py  épisodes, dates annoncées, reports, enregistrement
  stations.py    référentiel et détection des stations sans accès
  arrets.py      lignes des stations inconnues, d'après le jeu des points d'arrêt
  trafic.py      alertes trafic : lignes arrêtées annoncées par l'exploitant
  detection.py   arrêts de ligne déduits des fermetures en bloc
  interruptions.py  écart des équipements fermés pendant un arrêt de ligne
  stats.py       statistiques
  site.py        génération du site (Jinja2), graphique SVG
  gabarits/      pages HTML
  statique/      feuille de style, script du graphique
tests/           tests (pytest) sur le relevé réel du 28/11/2026
```

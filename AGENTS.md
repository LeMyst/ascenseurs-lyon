# Ascenseurs en panne à Lyon

Site statique (GitHub Pages) qui garde l'historique des pannes d'ascenseurs et d'escaliers
mécaniques du métro, des funiculaires et du tramway lyonnais. Objectif : un **historique** et des
**statistiques**, pas du temps réel. Le site met en avant :

- les **décalages successifs** : reports de la date de remise en service, dates de début
  modifiées sans réparation ;
- les **stations sans accès en ascenseur** (impossible de sortir, même en faisant demi-tour) ;
- les **lignes concernées** par chaque équipement (pastille de couleur et nom).

Langue du projet : français (textes du site, code, commentaires, messages de commit, PR).

Ce fichier est la seule source des consignes pour les agents ; `CLAUDE.md` ne fait que
l'importer.

## Commandes

```bash
uv sync                                   # environnement (Python 3.15)
uv run pytest                             # tests
uv run ruff check src tests && uv run ruff format src tests
uv run python -m ascenseurs_lyon collecter --fichier tests/fixtures/releve_2026-11-28.csv
uv run python -m ascenseurs_lyon generer  # site dans _site/
uv run python -m ascenseurs_lyon recompter-collectes   # voir « Déclarer une interruption »
```

`--maintenant 2026-11-28T18:00` (option globale, avant la sous-commande) remplace l'heure actuelle.
La collecte réelle lit `DATAGRANDLYON_IDENTIFIANT` et `DATAGRANDLYON_MOT_DE_PASSE` (flux des
ascenseurs et alertes trafic). Avec `--fichier`, les alertes trafic ne sont relevées que si
`--fichier-trafic` est donné ; `--sans-trafic` les ignore.

## Architecture

- `src/ascenseurs_lyon/source.py` : lecture du flux (API Basic Auth, CSV, JSON). Dates en
  `Europe/Paris`. Un « . » dans `consequence` signifie « pas d'alternative ».
- `historique.py` : épisodes d'indisponibilité, dates annoncées (`previsions`), dates de début
  (`debuts`), garde-fous, lecture et écriture de `data/`.
- `stations.py` : référentiel, lignes par équipement, couleurs (contraste calculé),
  détection des stations sans accès.
- `arrets.py` : à la collecte, lignes des stations sans lignes dans `stations.toml`, retrouvées
  par le nom dans le jeu « Points d'arrêt » (`tcl_sytral.tclarret`, ouvert, Licence Ouverte).
  Résultat dans `data/stations_auto.json` (généré). `stations.toml` reste prioritaire, et les
  noms affichés n'en viennent jamais (le jeu contient des noms commerciaux). Un échec du
  téléchargement n'arrête pas la collecte ; `--sans-arrets` le désactive.
- `interruptions.py` : lignes arrêtées et stations fermées, de trois origines réunies par
  `toutes` / `fusionner` (déclarées dans `stations.toml`, annoncées, détectées) ; écarte à la
  lecture les équipements fermés pendant l'arrêt (collecte, site, statistiques). `indisponibilites.json` n'est pas
  modifié. `recompter-collectes` (sous-commande ponctuelle) applique une interruption ou un
  détour nouvellement déclarés aux lignes déjà écrites de `collectes.csv`, avec les
  équipements de chaque relevé relus dans l'historique git (`historique.releves_enregistres`).
- `trafic.py` : jeu « Alertes trafic » (`tcl_sytral.tclalertetrafic_2`, même API et même
  compte que le flux, Licence Mobilités), relevé à chaque collecte pour les lignes de
  `stations.toml` et gardé dans `data/alertes_trafic.json` (généré : clé ligne + cause + début
  + titre, fins successives, disparition). Un échec n'arrête pas la collecte. Cause, titre et
  message contiennent des marques (« match Groupama Stadium ») : seul `motif_neutre` (liste
  fermée) est affiché. Y sont lues les lignes arrêtées (`est_arret_complet`) et les stations
  fermées (`stations_fermees`, avec le référentiel pour retrouver la station par son nom).
- `detection.py` : arrêts déduits des fermetures en bloc dans l'historique, recalculés à
  chaque lecture (rien n'est enregistré).
- `stats.py` : statistiques. `site.py` : génération Jinja2 (`gabarits/`, `statique/`),
  chronologie des annonces, graphique SVG.
- Pages : l'accueil (`index.html`) ne garde que l'essentiel (chiffres clés, stations sans
  accès, alternatives compromises (stations sans accès comprises, même si leur carte le dit
  déjà : le bloc doit se lire seul), demi-tours, les 5 remises en service les plus
  repoussées, nombre de pannes par ligne) et renvoie au détail. Les interruptions de ligne n'y
  figurent pas : ce n'est pas le sujet du site. « Pannes en cours » (`en-cours.html`) a la
  fiche de chaque équipement par ligne (ancres `ligne-X`, `station-X`) et le tableau complet
  des remises repoussées ; une interruption (ou une fermeture de station) s'affiche en tête de
  la section de sa ligne, avec ses équipements fermés (la ligne a sa section même sans autre
  panne). Une information
  retirée de l'accueil doit rester sur une autre page.
- `data/` : `indisponibilites.json` (source de vérité de l'historique), `stations_auto.json`, `collectes.csv`,
  `dernier_releve.json`, `alertes_trafic.json`, `stations.toml` (lignes, couleurs, stations,
  inventaires facultatifs, interruptions déclarées, détections ignorées).
- `.github/workflows/collecte.yml` : collecte toutes les 30 minutes de 8 h à minuit, lancée par un
  déclencheur externe (`workflow_dispatch`, voir `README.md`), commit de `data/`, publication. Le
  `schedule` de GitHub, souvent en retard de plusieurs heures, n'est qu'un secours. Chaque
  exécution enchaîne jusqu'à cinq essais (jobs `essai-1` à `essai-5`), qui appellent
  `releve.yml` (workflow réutilisable : contrôle de l'heure, collecte, commit, génération).
- Flux injoignable : `source._lire_url` fait 3 tentatives (délai de 20 s, chaque échec écrit
  sur la sortie d'erreur), puis `collecter` sort avec le code 3 (`ErreurReseau` ; 1 pour les
  autres erreurs). Une machine qui ne se connecte pas échoue en général à toutes ses
  tentatives alors que les collectes voisines réussissent : l'essai suivant a lieu sur une autre
  machine (chaque job a la sienne), après 1, 3, 5 puis 5 min d'attente (job `plage`) : les cinq
  essais tiennent dans les 30 minutes entre deux collectes. Un essai au flux injoignable ne donne
  qu'un avertissement ; l'exécution n'est en échec que si le cinquième échoue aussi (relevé
  perdu), ou tout de suite pour une autre erreur, sans nouvel essai. Les 19 et 20/12/2026,
  aucune nouvelle tentative sur la même machine n'a réussi, et 16 des 20 échecs venaient des
  régions `us-west-2` et `us-east-1` (ligne « Region » du journal) : c'est le changement de
  machine qui compte. L'envoi du commit
  (`git pull --rebase`, `git push`) est réessayé 3 fois.
- Pas de collecte entre minuit et 8 h (heure de Lyon), sauf entrée `forcer` : le flux est alors
  trompeur (équipements en panne qui disparaissent, escaliers à l'arrêt). Le job `plage` de
  `releve.yml` s'en charge, avant chaque essai. Ne pas élargir la plage sans revoir les règles
  d'épisode.
- Thème sombre par défaut ; interrupteur soleil / lune dans l'en-tête (`role="switch"`, nom
  « Thème sombre » ; `statique/theme.js`, choix retenu dans `localStorage`). Le thème est porté par `<meta name="color-scheme">` ; les
  couleurs sont des `light-dark(clair, sombre)` dans `style.css`. Impression en thème clair.
  Sans `light-dark()` (Safari < 17.5…), un bloc `@supports not` redonne les mêmes valeurs
  (sombres à l'écran, claires à l'impression) et l'interrupteur reste masqué ; toute couleur
  modifiée l'est aux deux endroits (`tests/test_style.py` le vérifie).
- Le graphique et le tableau des statistiques ne gardent qu'une collecte par jour au-delà de
  7 jours (`site.collectes_affichees`) ; `collectes.csv` reste complet.

## Règles métier (ne pas casser sans en discuter)

- Source : base « Alerte accessibilité » de SYTRAL Mobilités sur data.grandlyon.com. Elle ne
  liste que les équipements **actuellement** indisponibles ; l'historique vient de la
  comparaison des relevés.
- **Un épisode = la période où l'équipement figure dans la base sans interruption.**
- **Report** = la date de remise en service annoncée (`fin_indispo`) est repoussée pendant un
  même épisode. Une date avancée est comptée à part (`nb_avancees`).
- **Date de début modifiée sans réparation** : on garde la date la plus ancienne (la durée n'est
  pas remise à zéro) et on historise chaque valeur dans `debuts`.
- Un équipement qui réapparaît sous 48 h **avec la même date de début** reprend son épisode.
  Sinon, c'est un nouvel épisode (la page montre la panne précédente).
- Fin d'épisode : entre deux collectes. On retient la dernière date annoncée si elle tombe dans
  l'intervalle, sinon le milieu de l'intervalle.
- Garde-fous : relevé vide alors que plusieurs pannes sont en cours, relevé antérieur au
  précédent, doublons. Dans ces cas, l'historique n'est pas modifié.
- **Stations sans accès** :
  - calcul exact si `stations.toml` décrit l'inventaire des ascenseurs par quai : sans accès
    si tous les quais sont bloqués, ou tous ceux d'une même ligne (Saxe-Gambetta : le 443
    dessert les deux quais B), sinon demi-tour ;
  - sinon, détection automatique, affichée comme telle, sur l'hypothèse « un ascenseur par
    quai » : les ascenseurs des deux quais sont hors service, ou un ascenseur hors des quais
    (mezzanine -> rue) est hors service avec une alternative par une autre station (bus) ou
    « impossible ». Un seul quai touché = demi-tour, même si l'exploitant propose un bus ;
  - `quai_unique = true` (stations.toml) : quai central pour les deux sens (Grange Blanche,
    Valmy), sa panne rend la station sans accès ;
  - `quai_central = ["D"]` (stations.toml) : quai central pour une ligne seulement, les autres
    ayant des quais latéraux (Bellecour, ligne D). Sans inventaire, ce quai est bloqué quand
    tous ses ascenseurs connus (direction de la ligne, « quai central », « quai ligne D ») sont
    hors service : la station est alors sans accès ;
  - `quais_sans_demi_tour` (stations.toml, avec un inventaire `quais`) : quai seul de sa ligne
    dans la station (ligne B à Charpennes, terminus) ; bloqué, il rend la station sans accès
    même si les quais des autres lignes restent accessibles ;
  - `equipements.py` recalcule à chaque collecte l'inventaire des équipements déjà vus
    (`data/equipements.json`) : deux ascenseurs connus sur un même quai -> la panne de l'un
    ne bloque pas ce quai.
  - `[[stations.N.detours]]` (stations.toml) : un chemin sans marches remplace l'ascenseur,
    au prix d'un détour à pied (IUT Feyssine, 961 : environ 470 m par les boulevards Laurent
    Bonnevay et Niels Bohr ; Manufacture Montluc, 971, seul ascenseur, qui dessert les deux
    quais : environ 100 m par la rue du Général Mouton-Duvernet). Sa panne donne le niveau
    `detour` (« Détour à pied », listé avec les demi-tours), jamais « sans accès », même si la
    liaison est déclarée impossible.
  - Les escaliers mécaniques n'entrent pas dans ce calcul.
- **Alternatives compromises** (`demi_tours.py`) : l'alternative de l'exploitant fait changer
  de quai dans une autre station (« changement de quai à X », « poursuivre jusqu'à Y, faire
  demi-tour ») sans tenir compte des autres pannes. Changer de quai demande les ascenseurs
  des deux quais de la ligne : la panne de l'un ou de l'autre dans la station citée affiche
  « Alternative compromise » (pannes en cours seulement), avec les mêmes règles que les
  stations sans accès (inventaire, deux ascenseurs connus sur un quai, détours).
  Sur un quai central (`quai_unique`, `quai_central` : Bellecour D, Valmy, Charpennes B), on
  fait demi-tour sans ascenseur. Métro seulement, jamais d'itinéraire proposé par le site.
- **Interruptions de ligne** (ligne C du 05/11/2026 au 31/03/2027, maintenance des
  funiculaires, mouvement social du 05/12/2026 sur A, B, D, F1 et F2) et **fermetures de
  station** (Debourg, manifestation du 11/12/2026). Trois origines ; sur une même ligne, des
  périodes qui se chevauchent et les mêmes stations, la première l'emporte (des fermetures de
  stations différentes se cumulent ; une fermeture ne couvre pas un tronçon détecté) :
  1. **déclarée** dans `stations.toml` (procédure plus bas) ; `stations = [47]` en fait une
     fermeture de ces stations ;
  2. **annoncée** : alerte trafic sur toute la ligne (`typeobjet = line`) dont le titre ou la
     première phrase dit qu'elle ne circule pas (« ne circule pas », « ne circulera pas »,
     « interrompu », « aucun métro »), sans « uniquement », « entre … et … », « partiel » ni
     « 1 métro sur N ». La D des travaux de modernisation (« circule uniquement de Gare de
     Vaise à Vieux-Lyon » les lundis et mardis soir) n'en est pas une. Ligne sans équipement
     connu (T7) : ignorée.
     Ou alerte dont le titre ou la première phrase dit qu'une station n'est pas desservie
     (« Station Debourg non desservie », « est fermée », « ne s'arrêtent pas à la station… ») :
     fermeture de cette station, retrouvée par son nom parmi les stations de la ligne de
     l'alerte (`trafic.stations_fermees`). Seulement une station entière, dans les deux sens :
     ni « stations » au pluriel (tronçon), ni « entre X et Y », ni direction, sens, accès ou
     équipement, ni nom inconnu du référentiel. Sinon, la collecte affiche « Fermeture de
     station annoncée … mais pas reconnue » : la déclarer si des équipements sont fermés ;
  3. **détectée** (fermeture en bloc) : la *grappe* d'une ligne est le plus grand groupe de
     ses équipements apparus à une même collecte avec les mêmes dates annoncées (premier
     début, première fin). Arrêt si elle atteint `min(15, max(4, équipements connus // 4))`
     (15 pour le métro, 4 pour un funiculaire ; un jour normal, au plus 6 ; un arrêt, 19 à 46).
     Jamais à la première collecte de l'historique. Une ligne dont la grappe ne compte que des
     équipements partagés avec une autre ligne arrêtée n'est pas retenue (Hôtel de Ville A + C).
     Reprise datée sur les équipements propres à la ligne (Vieux Lyon : F1 et F2 avant D) :
     première collecte où moins de la moitié reste fermée, au plus 30 min après la dernière où
     elle l'était (pas de collecte la nuit). Stations : celles touchées (tronçon), ou toute la
     ligne. Un épisode n'est écarté que s'il est vu pour la première fois pendant l'arrêt, dans
     ces stations. Le motif vient de l'alerte « Perturbation » qui chevauche l'arrêt sur la même
     ligne (la plus récente), sinon il n'y en a pas. `[[detections_ignorees]]` (`ligne`,
     `debut` = instant de la collecte) retire un arrêt détecté, vagues suivantes comprises.

  Un épisode est écarté (chiffres,
  graphique, statistiques, stations sans accès) si **toutes** les lignes de l'équipement sont
  interrompues (Hôtel de Ville A + C reste compté quand seule C est arrêtée) et s'il a commencé
  pendant l'interruption (à un jour près ; une panne antérieure, comme le 582 à Hénon, reste
  comptée ; un équipement vu pour la première fois après la fin est compté, même daté de
  minuit). Pour une fermeture de station, pas de marge d'un jour : écarté seulement s'il est vu
  pour la première fois entre 1 h avant le début (`MARGE_FERMETURE` : l'arrêt des équipements
  et l'annonce ne sont pas synchronisés) et la fin. Le 11/12, le 471 (vu à 21 h) est écarté ; le
  472 (18 h 30) et l'escalier 4702 (14 h), datés de minuit comme la fermeture mais à la fin
  annoncée repoussée de 30 min à chaque collecte, restent des pannes.
  Plusieurs interruptions se cumulent pour un équipement de correspondance
  (Charpennes A + B le 05/12) : l'écart dure jusqu'à la première reprise.
  Encore en cours 48 h après la fin déclarée (ou détectée) : de nouveau compté, à partir de
  cette fin ; seule une déclaration donne le message « toujours hors service après la fin
  annoncée » à la collecte. Une
  station dont toutes les lignes sont interrompues, ou fermée, n'est ni « sans accès » ni
  « demi-tour » tant que dure l'arrêt.
  Un équipement dont la ligne est inconnue (« ? ») n'est jamais écarté.
- Compatibilité : `indisponibilites.json` doit rester relisible. Tout nouveau champ doit avoir
  une valeur par défaut au chargement (voir `debuts`). Ne jamais le modifier à la main.

## Contraintes impératives

- **Aucune marque ni élément protégé sur le site** :
  - jamais « TCL », « Allô TCL », ni noms commerciaux de stations (« Le LOU ») dans le texte
    affiché. Écrire « l'exploitant », « site officiel du réseau », « service client ». Cela
    vaut aussi pour les champs de `stations.toml` affichés tels quels (`motif` d'une
    interruption) ;
  - aucun logo, pictogramme, police ni charte officiels. Les pastilles de ligne restent dans
    notre style ; seules les couleurs de repérage viennent de `stations.toml` ;
  - le test `test_aucune_marque_dans_le_texte_affiche` doit passer.
- **Licence Mobilités** : garder en pied de page la mention « Contient des informations de la
  base de données … », avec un lien vers la licence, et l'adresse de la licence dans
  `indisponibilites.json`.
- **Accessibilité RGAA / WCAG 2.1 AA** :
  - une information n'est jamais portée par la seule couleur ;
  - les tableaux ont une `caption` et des `th scope` ;
  - les régions défilantes ont un nom unique ;
  - contraste AA en mode clair et en mode sombre ;
  - vérifier les pages avec axe-core après toute modification de gabarit.
- **Typographie française** : espace insécable entre un nombre et son unité (« 3 jours »,
  « 20 h 30 »). Dates longues : « mardi 1er décembre 2026 à 18 h 17 ».
- **Python 3.15, bibliothèque standard d'abord.** Seule dépendance d'exécution : Jinja2.
- **Secrets** : identifiants data.grandlyon (mot de passe « plateforme ») et jeton du
  déclencheur externe uniquement dans les secrets GitHub ou des variables d'environnement,
  jamais dans le dépôt.

## Travailler avec le dépôt

- Un robot (GitHub Actions) committe `data/` sur `main` toutes les 30 minutes (« Collecte du
  JJ/MM/AAAA à HH:MM »). Partir d'un `main` à jour, et s'attendre à des conflits sur
  `data/collectes.csv` si on le modifie.
- Travail sur une branche, puis PR vers `main` (fusion en squash, titre à l'infinitif :
  « Déclarer la grève du 8 décembre sur les lignes A, B, F1 et F2 »). Le message explique le
  pourquoi et l'effet chiffré quand il y en a un (« de 12 à 87 ascenseurs »).
- Un push sur `main` qui touche `src/`, `data/stations.toml` ou `data/collectes.csv` régénère
  et republie le site sans collecte.
- Changement visible (gabarits, CSS) : montrer le rendu (capture de `_site/`) avant d'ouvrir la
  PR.

## Déclarer une interruption de ligne

Quand une ligne ne circule pas (grève, travaux, maintenance des funiculaires), ses ascenseurs et
escaliers apparaissent dans le flux comme hors service. Ce ne sont pas des pannes : non
reconnus, ils gonflent les chiffres (le 05/12/2026, le relevé est passé de 12 à
87 ascenseurs et de 1 à 28 stations sans accès). Les règles d'écart sont dans « Règles
métier » ; l'écart est calculé à la lecture, donc retirer une déclaration rétablit les
chiffres.

La plupart des arrêts sont maintenant reconnus sans déclaration : alerte trafic « la ligne ne
circule pas » ou « station X non desservie » (la collecte affiche « Fermeture de station
annoncée : Debourg, ligne B (manifestation) »), ou fermeture en bloc (« Arrêt détecté :
ligne B, 46 équipements fermés en même temps… »). Déclarer encore :

- pour donner les heures exactes et le motif d'un arrêt connu à l'avance (grève annoncée) ou
  d'un arrêt détecté sans motif ;
- pour un arrêt qu'aucune ne voit, en particulier une fermeture de station annoncée mais
  « pas reconnue » (tronçon, nom écrit autrement) : `stations = [...]` (voir plus bas).

Une fausse détection (pannes sans rapport, apparues ensemble par hasard) se retire dans
`stations.toml`, avec l'instant de la collecte affiché par le message :

```toml
[[detections_ignorees]]
ligne = "A"
debut = 2026-12-07T12:00:00+01:00
```

### 1. Rassembler les informations

À partir du communiqué de l'exploitant, noter pour chaque ligne :

- l'heure d'arrêt (pour une grève : début de service, 4 h 30) ;
- l'heure de reprise annoncée (pour « toute la journée » : fin de service, 2 h 30 le
  lendemain) ;
- le motif, en termes neutres : « Mouvement social », « Travaux », « Maintenance annuelle ».

**Ne rien déclarer si l'arrêt finit avant 8 h** (premiers départs retardés) : aucune collecte
n'a lieu entre minuit et 8 h, la déclaration n'écarterait rien et la page « Pannes en cours »
ne la montrerait jamais. Les déclarations du 06/12/2026 dans `stations.toml` sont
de ce type ; elles restent pour l'historique mais ne servent pas de modèle. Le dire à
l'utilisateur au lieu de les ajouter.

### 2. Écrire la déclaration dans `data/stations.toml`

Dans la section « Interruptions de ligne », **à la suite** des déclarations existantes (avant
« --- Stations ») : la première entrée doit rester celle de la ligne C, que les tests lisent.
Un commentaire résume le communiqué ; les lignes qui s'arrêtent et reprennent aux mêmes heures
partagent une entrée.

```toml
# Mouvement social du 08/12/2026. Ligne B arrêtée toute la journée ; ligne A jusqu'à 12 h 30
# (premiers départs vers 12 h de Vaulx-en-Velin La Soie, 12 h 26 de Perrache) ; funiculaires
# F1 et F2 jusqu'à 14 h.
[[interruptions]]
lignes = ["B"]
debut = 2026-12-08T04:30:00+01:00
fin = 2026-12-09T02:30:00+01:00
motif = "Mouvement social"

[[interruptions]]
lignes = ["A"]
debut = 2026-12-08T04:30:00+01:00
fin = 2026-12-08T12:30:00+01:00
motif = "Mouvement social"

[[interruptions]]
lignes = ["F1", "F2"]
debut = 2026-12-08T04:30:00+01:00
fin = 2026-12-08T14:00:00+01:00
motif = "Mouvement social"
```

- `lignes` : codes des sections `[lignes.X]` du même fichier (« A », « F1 », « T3 »…).
- `debut` et `fin` : dates TOML avec décalage horaire, `+01:00` en hiver, `+02:00` en été
  (heure d'été à partir du 28/03/2027). Une date seule (`2027-03-31`) vaut minuit, heure de
  Lyon.
- `fin` est facultative (arrêt sans date de reprise) ; la renseigner dès qu'elle est connue.
- `stations` est facultative : codes des sections `[stations.N]` fermées, quand la ligne
  circule mais ne s'y arrête pas (manifestation). Seuls les équipements vus hors service pour
  la première fois à partir d'une heure avant `debut` sont écartés : avancer `debut` pour
  écarter un équipement arrêté plus tôt pour la même raison.

  ```toml
  # Manifestation du 11/12/2026 : station Debourg non desservie de 20 h 34 à 22 h 30.
  [[interruptions]]
  lignes = ["B"]
  stations = [47]
  debut = 2026-12-11T20:34:00+01:00
  fin = 2026-12-11T22:30:00+01:00
  motif = "Manifestation"
  ```
- Ne jamais supprimer une déclaration passée : les pages et les statistiques en ont besoin pour
  continuer à écarter les fermetures de cette période.

### 3. Collectes déjà enregistrées

- **Déclaration faite à l'avance** (cas normal) : rien d'autre à faire, la collecte applique
  l'écart dès que l'arrêt commence.
- **Déclaration faite après coup** : les lignes de `data/collectes.csv` écrites pendant l'arrêt
  comptent encore les équipements fermés. Les recalculer :

  ```bash
  uv run python -m ascenseurs_lyon recompter-collectes
  ```

  La commande affiche « N collecte(s) recalculée(s) » et donne le même résultat si on la
  relance. Elle relit dans l'historique git le relevé de chaque collecte (`dernier_releve.json`,
  commité avec elle), car un épisode repris sous 48 h n'était pas compté pendant son absence du
  flux : il faut un clone complet et un `main` à jour. Une collecte sans relevé n'est pas
  modifiée, et la commande le signale. Les autres sont recalculées avec les interruptions
  actuelles (déclarées, annoncées, détectées) et le référentiel actuel, et seules celles dont le
  résultat change sont réécrites : celles de l'arrêt, de la veille de son début (pannes « à un
  jour près », voir « Règles métier ») à 48 h après sa fin. Une collecte modifiée hors de cette
  période trahit un autre changement de `stations.toml` (détour, inventaire, lignes d'une
  station) : le vérifier avant de committer. Committer `data/collectes.csv` avec la déclaration.
  En cas de conflit avec une collecte du robot, reprendre la version de `main` puis relancer la
  commande.

### 4. Vérifier

```bash
uv run pytest
uv run python -m ascenseurs_lyon --maintenant 2026-12-08T10:00 generer
```

- `test_charger_le_referentiel` (`tests/test_interruptions.py`) vérifie les interruptions du
  référentiel réel : l'adapter si la nouvelle déclaration apporte un autre motif ou une autre
  ligne que celles déjà présentes.
- Générer le site à un instant pendant l'arrêt : les équipements de la ligne ont disparu des
  chiffres de l'accueil, la page « Pannes en cours » montre l'interruption avec le motif en
  tête de la section de la ligne et les y liste à part (« N équipements fermés pendant
  l'interruption »), et leur page indique « Fermé pendant l'interruption de la ligne … ».

### 5. Après la déclaration

- **Arrêt prolongé** : modifier `fin`. Après la fin déclarée, la collecte signale chaque
  équipement « toujours hors service après la fin annoncée de l'interruption » : c'est le
  moment de vérifier si la reprise a été repoussée.
- **Arrêt annulé** : retirer la déclaration et, si des collectes ont eu lieu, relancer
  `recompter-collectes`.
- Si le cas est nouveau (nouvelle règle, autre mode de transport), mettre à jour les règles
  métier ci-dessus et la page `methode.html`.

### Exemples dans l'historique du dépôt

- `66daa05` : mécanisme et interruption de la ligne C (travaux, 05/11/2026 – 31/03/2027) ;
  `1801ac9` : application de `recompter-collectes` aux collectes déjà écrites.
- `77acd24` : grèves des 5 et 6 décembre 2026, déclarées après coup (collectes recalculées,
  cumul des arrêts pour les correspondances).
- `b471e57` : grève du 8 décembre 2026, déclarée la veille (seul `stations.toml` change).
- Détection automatique et alertes trafic : arrêts de D les soirs de travaux (30/11, 01/12)
  et de A et B le 07/12 à midi, retirés des collectes déjà écrites.
- Fermeture de station annoncée : Debourg (ligne B), manifestation du 11/12 au soir, lue dans
  les alertes trafic sans déclaration.

## Reste à faire

1. Pousser sur GitHub (dépôt public `ascenseurs-lyon`), ajouter les deux secrets, choisir
   « GitHub Actions » comme source de GitHub Pages, lancer la première collecte.
2. Vérifier la première vraie réponse JSON de l'API (structure `values`, format des dates) et
   adapter `source.py` si besoin.
3. Compléter `data/stations.toml` : stations manquantes (signalées par la collecte) et
   inventaires des ascenseurs par quai.
4. Demander au producteur si l'art. 5.6 d de la Licence Mobilités (republication sur le Point
   d'accès national) s'applique à l'historique publié.

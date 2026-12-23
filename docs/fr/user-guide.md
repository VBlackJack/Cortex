# Guide d'utilisation

**Français** | [English](../en/user-guide.md)

[Retour au sommaire](index.md)

## Commandes

Les groupes de `cortex --help`. `cortex <commande> --help` liste les options.

| Groupe | Commande | Usage |
|---|---|---|
| Start | `cortex setup` | Choisir le dossier, connecter les outils d'IA, construire l'index. |
| Start | `cortex status` | Les documents sont-ils à jour ? |
| Start | `cortex sync` | Mettre à jour les documents. |
| Start | `cortex search` | Rechercher depuis la console. |
| Settings | `cortex sections` | Choisir les dossiers cherchés. |
| Settings | `cortex config` | Voir ou modifier les réglages. |
| Settings | `cortex register` / `cortex unregister` | Connecter ou déconnecter les outils d'IA. |
| Settings | `cortex confluence` | Jeton et téléchargement Confluence. |
| Settings | `cortex profile` | Réglages d'équipe. |
| Repair | `cortex doctor` | Ce qui ne va pas, et quoi lancer. |
| Repair | `cortex check` | Les outils d'IA sont-ils connectés ? |
| Repair | `cortex purge` | Supprimer les données Cortex. |
| Advanced | `cortex serve`, `cortex daemon`, `cortex ingestion`, `cortex bundle`, `cortex stats`, `cortex init` | Serveur, service partagé, diagnostic. |

```powershell
cortex setup [--clients all] [--no-index] [--reset] [--yes]
cortex status [--json]
cortex sync [section] [--json] [--verbose]
cortex search QUERY [--section SECTION] [--top-k N] [--verbose]
cortex sections [add NAME [--folder PATH] | remove NAME]
cortex config [get|set|roots|set-root|clear-root|server|set-server-mode]
cortex register [--clients all]
cortex confluence [--config FILE] [--ingestion-config FILE] {store-credential,sync}
cortex doctor [--json] [--all]
cortex check [--clients all]
cortex purge [--dry-run] [--yes]
cortex ingestion [--config FILE] {status,due} SOURCE_KIND
cortex stats [--days N | --all] [--json]
cortex init
```

## Mettre à jour les documents (sync)

Dans Companion : ouvrez `Synchronisation` et cliquez sur
`Mettre à jour mes documents`. `Accueil` montre le même bouton quand une mise à
jour est nécessaire.

En ligne de commande :

```powershell
cortex sync
```

`sync.bat` est l'équivalent pour un clone des sources (développement).

La mise à jour est incrémentale : seuls les fichiers nouveaux ou modifiés
(détectés par SHA-256 et version du contrat de chunking) sont relus. Les fichiers
supprimés, vidés ou devenus exclus sont retirés de l'index.

Une mise à jour complète réconcilie aussi le Markdown de la génération
d'ingestion publiée courante. Les générations pending ou incomplètes ne sont
jamais indexées ; une génération indisponible préserve les lignes `doc` déjà
indexées.

Sur une nouvelle installation Windows, la mise à jour couvre tout le dossier de
base de connaissances, récursivement. Les sections ci-dessous concernent
uniquement le mode avancé.

### Mise à jour automatique

1. Ouvrez `Planification` dans Companion.
2. Choisissez `Tous les jours` ou `Toutes les heures`, et l'heure de début (12:30 si vous ne la changez pas).
3. Cliquez sur `Activer la mise à jour automatique`.

Elle s'exécute quand votre session Windows est ouverte et ne demande aucun droit
administrateur. Sans Companion, lancez `cortex sync` dans une tâche planifiée.

### Depuis un outil d'IA

```
cortex_sync                       # toutes les sections
cortex_sync section="operations"  # une seule section
```

Une mise à jour longue ne bloque pas l'outil d'IA :

| L'outil d'IA reçoit | Sens |
|---|---|
| `Index update still running` | Après environ 40 secondes, la mise à jour continue tant que l'application reste ouverte. La recherche fonctionne. Un nouvel appel à `cortex_sync` dit comment elle s'est terminée. |
| `Index update not started` | Une autre mise à jour est en cours. Réessayer dans quelques minutes. |
| `Cortex is updating its index. Try again in a moment.` | Une recherche n'a pas pu ouvrir l'index à cet instant. |

### Sync d'une seule section

```powershell
cortex sync operations
```

### Une section a déménagé

Quand le dossier d'une section quitte `kb_path`, la sync conserve son contenu
indexé mais signale `section_unavailable` avec le chemin cherché, et
`cortex doctor` le relève. Montez la section là où elle vit désormais plutôt
que de reconstruire :

```powershell
cortex config roots --json                 # noter content_hash
cortex config set-root _memory "G:\_DATACRON\_memory" --json --expected-hash <content_hash>
cortex sync
```

Redémarrez les clients MCP après le changement. La sync ignore les fichiers
inchangés, puisque leurs chemins logiques et leurs identifiants de chunks ne
changent pas ; voir
[Monter une section hors de kb_path](configuration.md#monter-une-section-hors-de-kb_path).

### Repartir de zéro (modèle changé, index corrompu)

À faire seulement quand Cortex le demande, ou quand l'index est abîmé. Vos
documents et les pages Confluence téléchargées restent.

1. Quittez tous les outils d'IA connectés à Cortex, et Companion.
2. Si le service partagé est activé, arrêtez-le pour qu'il libère l'index :
   `cortex daemon stop --wait`.
3. Ouvrez le dossier de l'index : `%LOCALAPPDATA%\Cortex\chroma_db`, ou le
   dossier que `chroma_path` nomme si vous l'avez réglé.
4. Dedans, supprimez `chroma.sqlite3`, ainsi que `chroma.sqlite3-journal`,
   `chroma.sqlite3-wal` et `chroma.sqlite3-shm` s'ils sont là.
5. Dedans, supprimez les dossiers nommés comme
   `79280c2f-4bc7-46cc-86ad-1ab3869dd1b9` qui ne contiennent que des fichiers
   `.bin` et `.pickle`. Laissez tout le reste en place.
6. Remontez au dossier qui contient le dossier de l'index.
7. Supprimez `lexical.db`, ainsi que `lexical.db-journal`, `lexical.db-wal` et
   `lexical.db-shm` s'ils sont là.
8. Lancez `cortex sync`, ou ouvrez Companion et cliquez sur
   `Mettre à jour mes documents`.
9. Rouvrez vos outils d'IA.

Jusqu'à l'étape 8, `cortex status` répond que rien n'a été indexé. Peu après le
début de l'étape 8, il répond que des documents sont à mettre à jour et qu'une
mise à jour est en cours.

## L'index est-il à jour ?

```powershell
cortex status          # la réponse d'abord, puis le détail
cortex status --json   # le même rapport pour un programme
```

La commande compare le dossier avec l'index et prend environ une seconde. Elle ne
charge ni la base vectorielle ni le modèle (elle demande seulement au fichier de
la base s'il contient encore un passage), n'écrit rien et ne lance jamais de mise
à jour. Elle signale les fichiers nouveaux, modifiés ou supprimés depuis la
dernière mise à jour, les dossiers illisibles, une mise à jour interrompue ou en
échec, des réglages modifiés, des pages Confluence collectées qui restent à
indexer, et le cas où des documents doivent être réindexés ou l'index
reconstruit.

- Elle compare la taille et la date de chaque fichier avec celles que la dernière
  mise à jour a vues, pas le contenu : un fichier seulement touché compte comme
  modifié jusqu'à la mise à jour suivante.
- Un document devenu illisible est listé ; la recherche continue de donner son
  ancien texte.
- Quand elle ne peut pas conclure, elle le dit au lieu de répondre "à jour". Un
  index créé par une version précédente reste dans cet état jusqu'à sa prochaine
  mise à jour.

`cortex doctor` porte la même réponse dans son contrôle `index.up_to_date`.
Chaque réponse et quoi faire :
[Mes documents sont-ils à jour ?](faq.md#up-to-date)

## Recherche

### Depuis un client MCP

Le client peut appeler automatiquement `cortex_search` quand une question porte
sur la documentation interne. Il est aussi possible de le demander
explicitement, par exemple : "Cherche dans Cortex comment configurer les
alertes Zabbix".

### En ligne de commande (debug)

```powershell
# Recherche globale
cortex search "alertes zabbix"

# Recherche dans une section
cortex search "procedure de deploiement" --section knowledge

# Nombre de resultats
cortex search "OSCARE" --top-k 10

# Mode de recherche explicite (par defaut : hybrid)
cortex search "OSCARE" --retrieval-mode rerank
```

La console affiche pour chaque résultat son titre, puis son chemin, la page d'un PDF, la
partie et la date de dernière modification, l'adresse d'une page Confluence quand elle
peut être montrée sans risque, l'intertitre et le début du texte :

```text
2 results for "write lock"

1. Configuration
   docs/en/configuration.md - part 4 of 38 - modified 2026-12-01
   Locking
   The lock is released when the process that holds it ends. A second writer waits...

2. VPN manual
   manuals/vpn.pdf - page 4 - part 7 of 21 - modified 2026-03-02
   The client keeps a lock on its profile while it is connected.
```

`--top-k` rend 10 résultats au plus. Les noms de section sont acceptés quelle que soit
la casse. Une recherche sans résultat le dit, nomme le filtre à retirer s'il y en a un,
et se termine par `0` ; un index jamais rempli est signalé à part. Ce qu'il faut savoir
sur l'index s'affiche au-dessus des résultats : le dossier des documents est
inaccessible, l'index est ancien, le dossier d'une section manque, la recherche par mots-clés ou le classement fin n'était pas disponible. Une
section inconnue se termine par `6`, un index verrouillé par `2`, tout autre échec par
`1`, chacun avec une phrase sur stderr. `cortex sync --search` affiche la même chose et
rend les mêmes codes. Rien de cela ne concerne `--json`.

La recherche peut être filtrée par `section`, `source_kinds`, `authors`,
`occurred_at_from`, `occurred_at_to`, `updated_at_from` et `updated_at_to`. Les dates
s'écrivent `2026-12-22` ou en RFC 3339 avec un décalage. La réponse à un client MCP est
un texte court : pour chaque extrait, son document, la partie montrée et le texte. Le
client lit la suite avec `cortex_read`.

Un dossier ou une section retiré des réglages n'est plus montré, même avant la
prochaine mise à jour. Un outil d'IA déjà ouvert prend le changement en compte après
son redémarrage ; le service partagé suit de lui-même.

`retrieval_mode=vector` peut prendre jusqu'à environ une demi-seconde de plus
quand les réglages ont changé et qu'aucune mise à jour n'a eu lieu depuis.

## Les dossiers cherchés

```powershell
cortex sections                          # les lister
cortex sections add NAME                 # chercher un dossier de plus du dossier de documents
cortex sections add NAME --folder PATH   # chercher un dossier extérieur, sous NAME
cortex sections remove NAME              # ne plus le chercher ; ses fichiers ne sont pas touchés
```

Cela concerne le mode sections. Avec le dossier entier, il n'y a rien à ajouter
ni à retirer.

## Supprimer les données Cortex

Vos documents ne sont jamais supprimés. Regardez d'abord le plan. Rien n'est
supprimé :

```powershell
cortex purge --dry-run
```

`cortex purge` montre le même plan, puis demande de taper `purge`. Sans terminal,
il lui faut `--yes`. Fermez d'abord vos outils d'IA : un outil ouvert relance
Cortex et recrée le dossier de données (signalé par
`Created again by an open AI tool`). S'il affiche `Cannot be reached:`,
rebranchez ce lecteur, puis relancez la commande. Ce qui est conservé et les
étapes complètes :
[Désinstallation](installation-windows.md#désinstallation).

## Les cinq outils MCP

| Outil | Description |
|---|---|
| `cortex_search` | Recherche hybride bilingue (vectoriel + lexical RRF) par défaut ; `retrieval_mode` facultatif (`hybrid`, `vector`, `rerank`). Paramètres : `query`, `section`, `top_k` (1-10), filtres source/auteur et plages de dates de création/mise à jour. |
| `cortex_read` | Lit un document indexé, ou sa suite, à partir de la partie montrée par une recherche. Paramètres : `path`, `part`, `source_kind`, `max_chars`. N'ouvre aucun fichier. |
| `cortex_sync` | Déclenche un sync incrémental et inclut la génération documentaire courante sur un sync complet. Paramètre : `section` (optionnel). |
| `cortex_list_sections` | Liste les sections incluses et les dossiers "out of policy". |
| `cortex_freshness` | Fraîcheur du vault et de l'ingestion en deux étages, en lecture seule. Paramètres : `section` (optionnel), `include_entries` (`false` par défaut). |

Quand l'ingestion existe, `cortex_freshness` rapporte la santé remote-to-disk,
l'identifiant de génération courant et le statut disk-to-index. Le résumé dédié
`ingestion_index` est omis lorsqu'aucune génération documentaire n'est
disponible.

## Serveur partagé

Chaque client MCP lance normalement son propre serveur Cortex, qui charge pour
lui seul le modèle et l'index. Avec beaucoup d'éditeurs et d'agents ouverts, ces
copies s'additionnent. Le mode partagé fait tourner à la place un démon unique
par utilisateur ; chaque `cortex serve` lancé par un client devient un relais
léger vers lui. Rien ne change dans les clients : pas de réenregistrement, les
mêmes cinq outils, les mêmes résultats.

Le défaut de la configuration est `per-client`, mais l'installeur Windows
choisit le mode partagé sauf indication contraire (voir
[Installation Windows](installation-windows.md)). Pour choisir le mode
vous-même, utilisez le fichier de configuration,
`%APPDATA%\Cortex\config.toml` :

```toml
[server]
mode = "shared"
```

ou avec la commande machine, qui refuse d'écraser un fichier modifié depuis
votre lecture :

```powershell
cortex config server --json          # noter "content_hash"
cortex config set-server-mode shared --json --expected-hash <content_hash>
```

Le nouveau mode s'applique aux sessions MCP ouvertes ensuite : redémarrez les
clients, ou laissez-les ouvrir de nouvelles sessions. Le premier relais lance le
démon ; celui-ci s'arrête seul après 15 minutes sans session
(`idle_timeout_seconds`).

```powershell
cortex daemon status          # actif ou arrêté, pid, sessions, version
cortex daemon status --json   # la même chose, en document contract_version 1
cortex daemon stop --wait     # drainer et arrêter maintenant, avant une mise à jour par exemple
cortex daemon stop --json     # arrêter et afficher le résultat lisible par une machine
```

Le démon partagé préserve également les sessions actives et réinitialise son compteur d'inactivité après une mise en veille et un réveil du poste. Dans Companion, ouvrez `Réglages` et dépliez `Service partagé`. Pour l'activer, choisissez `Un seul Cortex partagé (recommandé)`, cliquez sur `Appliquer`, puis redémarrez vos outils d'IA. Pour l'arrêter, cliquez sur `Arrêter le service partagé` ; il redémarre dès qu'un outil d'IA ou une recherche en a besoin.

Pour revenir en arrière, mettez `mode = "per-client"` (ou supprimez la table
`[server]`), ou lancez
`cortex config set-server-mode per-client --json --expected-hash <empreinte>`,
puis redémarrez les clients et lancez `cortex daemon stop`. Les sessions déjà
rattachées au démon le gardent jusqu'à leur fermeture.

Une modification de `config.toml` qui se charge fait se drainer et s'arrêter le
démon ; la requête suivante en relance un neuf avec les nouveaux réglages. Un
fichier illisible ou invalide ne change rien pour les sessions ouvertes : le démon
garde ses réglages jusqu'à la réparation du fichier. `cortex doctor` nomme
l'erreur, et un outil d'IA lancé entre-temps n'a pas Cortex.

Une session repasse d'elle-même en mode par client quand le démon ne répond pas en
20 secondes au démarrage (45 à la reconnexion), ou quand le client résout d'autres
réglages que le service en cours. Détails :
[Configuration](configuration.md#serveur-partagé) et
[Architecture](architecture.md#mode-par-client-ou-mode-partagé).

## Opérations d'ingestion

Le CLI d'ingestion générique rapporte le dernier état de santé atomique de la
source et indique si un rattrapage est dû. L'adaptateur Confluence stocke son
PAT interactivement et passe par les mêmes moteur de verrou, reprise, expiration
et génération.

Dans Companion, aucun terminal n'est nécessaire : ouvrez `Mes sources`, cliquez
sur `Ajouter des pages Confluence`, collez le lien et cliquez sur
`Voir les documents à ajouter`. Companion demande ensuite le jeton d'accès et sa
date d'expiration, et écrit la configuration : voir
[Première configuration Confluence](installation-windows.md#première-configuration-confluence).
Pour changer le jeton plus tard, ouvrez `Réglages`, dépliez
`Jeton d'accès Confluence` et cliquez sur
`Changer le jeton et sa date d'expiration`. Le parcours en ligne de commande
reste disponible :

```powershell
cortex ingestion status doc
cortex ingestion due doc
cortex confluence store-credential   # demande le jeton, puis sa date d'expiration
cortex confluence sync
cortex confluence sync --force
```

Voir [Planification de l'ingestion](ingestion-scheduling.md) pour les codes de
sortie et les réglages, et [Writer Confluence](writer-confluence.md) pour la
liste blanche et le contrat du convertisseur.

## Cortex Doctor

Le premier outil à lancer quand quelque chose ne va pas. Il est strictement en
lecture seule : il ne répare, ne crée et n'écrit rien, pas même un log
applicatif.

```powershell
cortex doctor         # ce qui ne va pas, et quoi lancer
cortex doctor --all   # tous les contrôles
cortex doctor --json  # JSON stable (schema_version = 1)
```

Il commence par les problèmes et les avertissements, chacun avec sa correction :

```text
PROBLEM  No AI tool is connected to Cortex.
         Fix: cortex register
WARNING  1 document to update: 1 new.
         Fix: cortex sync

49 other checks passed or do not apply. Details: cortex doctor --all
```

- Un document ou un dossier illisible a sa propre ligne (`Cannot be read:`), avec
  ce qu'il faut faire avant `cortex sync`.
- Quand Claude Code ne répond pas dans le délai, le doctor le signale par un
  avertissement (code de sortie 0). Il ne déclare pas la connexion absente.
- `UNKNOWN` (avec `--all`) signifie "non vérifiable automatiquement" et donne
  l'action manuelle ; il n'est jamais présenté comme OK.

Le rapport complet couvre Python et les dépendances, la configuration et
`kb_path`, l'état de migration, le nombre de chunks, le fingerprint, la fraîcheur
en mode summary, le write lock, les dernières erreurs de sync, puis chaque client
par couches : binaire, extension VS Code éventuelle, entrée MCP, chemins et
authentification. L'index est inspecté via SQLite `mode=ro&immutable=1` plutôt
que par `PersistentClient`.

Un seul handshake global lance réellement `server.py`, envoie MCP `initialize`,
vérifie la réponse puis termine le processus avec un timeout de 20 secondes. Le
serveur utilise pour cette sonde un lifespan diagnostique qui n'ouvre pas Chroma
(`PersistentClient` modifierait SQLite à la simple ouverture) puisque l'index a
déjà été contrôlé séparément en lecture seule.

Le code de sortie vaut `0` lorsqu'il n'existe aucun `[FAIL]`. Les statuts
`[WARN]`, `[UNKNOWN]`, `[INFO]` et `[SKIP]` restent informatifs.

`cortex setup` enchaîne init, index et enregistrement des clients en un appel
(voir [Installation](setup.md#setup-en-une-commande)).

## Rapport de mise à jour et codes de sortie

`cortex sync --json` écrit exactement un document JSON versionné sur stdout,
tandis que les journaux opérationnels restent sur stderr. Son code de sortie
vaut `0` pour un sync réussi, `1` pour un sync partiel ou en échec, `2` lorsqu'un
verrou d'écriture est indisponible et `6` pour une entrée ou une configuration
invalide. La recherche n'est pas disponible en mode JSON. Sans `--json`, le
sync formule son résultat pour une personne et rend les mêmes codes de sortie :
un sync partiel ou en échec ne se termine plus par `0`. Pendant qu'il travaille,
un compteur s'écrit sur stderr ; le résultat part sur stdout, un échec ou un
verrou sur stderr. Les lignes de journal ne vont que dans le fichier de log, et
`--verbose` les affiche aussi. Une interruption par Ctrl+C rend `130`, sans
trace d'appel. `cortex sync --search` reste accepté comme alias de
`cortex search`.

```text
Updated 35 files, removed 2, nothing to do for 1410, in 12 s.
2 problems:
  procedures              its folder is missing. Older content from it is still searchable. (D:\Notes\procedures)
  operations/guide.pdf    could not be read. Its older version, if there is one, is still searchable.
Next: restore the folder, or run: cortex sections remove procedures
Details: C:\Users\me\AppData\Local\Cortex\logs\cortex.log
```

Le `status`, les `indexes` et la `recommendation` du rapport découlent de la
nature de chaque code d'erreur. Cette nature n'est pas un champ du rapport ; la
plus grave présente l'emporte, index avant configuration avant source :

| Nature d'erreur | Codes | Statut | Index | Recommandation |
|---|---|---|---|---|
| index | `chroma_publication_failed`, `inconsistent_generation`, `lexical_preparation_failed`, `lexical_publication_failed`, tout autre code | `failed` quand rien n'a été publié ni retiré, sinon `partial` | `degraded` ou `failed` | `repair_lexical` quand l'index lexical est en défaut, sinon `retry_sync` |
| configuration | `section_unavailable`, `vault_unavailable`, `invalid_section`, `invalid_configuration` | `partial` | `ok` | `fix_configuration` : corriger le chemin de la base, la racine de section ou le réglage cité dans les erreurs ; une nouvelle tentative ne peut pas réussir avant |
| source | `extraction_failed`, `folder_unreadable`, `vault_empty` | `partial` | `ok` | `check_sources` : les fichiers ou dossiers listés n'ont pas pu être lus, ou le dossier de la base est vide ; ce qui était déjà indexé est conservé |
| aucune erreur | aucun | `succeeded` | `ok` | `none` |

Pour vider volontairement un index, par exemple après avoir retiré tous les
documents du dossier de la base, fermez vos outils d'IA, puis lancez
`cortex purge --keep-config --keep-credentials`. La commande supprime aussi les
pages Confluence téléchargées et les journaux.

Sans `--json`, un passage qui se termine sur une recommandation autre que `none`
écrit, après la liste des problèmes, une ligne `Next:` qui dit quoi faire.

## Logs locaux bornés

Chaque processus Cortex écrit dans `%LOCALAPPDATA%\Cortex\logs\cortex.log` et
conserve la sortie stderr attendue par les clients MCP. La forme texte de
`cortex sync` et de `cortex search` fait exception : ses lignes de journal ne
vont que dans le fichier, sauf avec `--verbose`. La rotation est
bornée à 5 Mo par fichier et 5 sauvegardes. Les logs ne contiennent jamais le
texte des documents ou des chunks : uniquement chemins, statuts, erreurs et
compteurs opérationnels.

## Métriques locales d'adoption (`cortex stats`)

Cortex enregistre uniquement sur le poste des métriques opérationnelles sans
contenu ni donnée personnelle dans `%LOCALAPPDATA%\Cortex\metrics\usage.jsonl`
(rotation atomique au-delà de 2 Mio) : horodatage UTC, surface (`mcp`,
`desktop`, `cli`), mode de recherche, latence en millisecondes, nombre de
résultats, indicateur de réponse vide ou dégradée, présence de filtres et
compteurs de synchronisation. Aucune requête, aucun chemin de fichier, aucun
titre ni identifiant utilisateur n'est collecté ni transmis.

```powershell
cortex stats                  # Synthèse glissante sur 30 jours
cortex stats --days 7         # Synthèse sur 7 jours
cortex stats --all --json     # Contrat JSON sans coupure temporelle
cortex stats --reset --yes    # Suppression du fichier de métriques local
```

Définissez `CORTEX_METRICS_DISABLED=1` pour désactiver l'enregistrement des
événements tout en conservant la lecture et `--reset --yes`.

# Cortex - Contrat public du serveur MCP et de l'index

**Français** | [English](../en/spec.md)

> **Statut** : Spec v2.1 - normative, synchronisée avec `main`
> **Auteur** : Julien Bombled
> **Date** : 2026-08-05
> **Licence** : [Apache 2.0](../../LICENSE)
> **Portée** : Ce document définit les surfaces, formats et invariants observables de
> Cortex. Les choix de conception détaillés restent dans
> [architecture.md](architecture.md).

Les mots "doit", "ne doit pas" et "jamais" expriment des contrats de
l'implémentation actuelle. Ce document ne décrit aucun comportement futur ou
aspirationnel.

---

<!-- spec:identity -->
## 1. Identité du produit et frontière de lecture

Cortex est un serveur RAG local et multi-client exposé par MCP. Il indexe les
fichiers Markdown et PDF choisis par l'utilisateur ainsi que le Markdown de la
génération d'ingestion publiée courante, puis retourne aux clients les passages
jugés pertinents. Les fichiers sous `kb_path` restent l'autorité du domaine
`note` ; la génération immutable courante est l'autorité du domaine `doc`.
ChromaDB et l'index lexical sont des données dérivées reconstructibles.

| Surface | Contrat observable |
|---|---|
| Documents utilisateur | Lecture seule : aucun outil MCP ne crée, ne modifie, ne renomme ou ne supprime un fichier Markdown ou PDF sous `kb_path` |
| Documents générés | Les writers de sources publient des générations immuables hors de `kb_path` ; seul `current.json` choisit la génération servie |
| Index dérivé | `cortex_sync` peut créer et modifier les index vectoriel et lexical locaux depuis les deux domaines |
| Recherche | Lecture de l'index avec retour des chunks, repères de source et verdict de fraîcheur |
| Runtime | Traitement CPU local ; Cortex force `CUDA_VISIBLE_DEVICES` à une valeur vide |

La surface cliente MCP est donc en lecture seule vis-à-vis du corpus, mais pas
vis-à-vis des données dérivées : `cortex_sync` est une opération d'écriture sur
l'index. Cortex ne fournit aucun outil d'édition de contenu, aucun journal de
mutations documentaires et aucun mécanisme d'écriture dans `kb_path`. Le CLI
opérateur séparé peut publier du contenu source généré par un writer
explicitement configuré.

<!-- spec:mcp-tools -->
## 2. Transport et surface des cinq outils MCP

Le point d'entrée `cortex serve` lance FastMCP par `mcp.run()` sur stdio. Avec
`[server] mode = "shared"`, il relaie la même session stdio vers un démon unique
par utilisateur (`cortex daemon run`) par un point d'accès local réservé à cet
utilisateur, un named pipe Windows ou un socket Unix ; les tools, leurs
paramètres et leurs résultats sont les mêmes dans les deux modes. Le CLI
Cortex n'expose aucun transport HTTP ou WebSocket et n'ouvre aucun listener
réseau. Le code du serveur enregistre exactement cinq tools et aucun resource
ou prompt MCP propre à Cortex.

| Tool | Paramètres | Comportement | Format de réponse |
|---|---|---|---|
| `cortex_search` | `query: str`, `section`, `top_k`, `source_kinds`, `authors` et bornes RFC 3339 de création/mise à jour optionnels | Recherche hybride bilingue (vectoriel + lexical RRF) par défaut, `retrieval_mode` facultatif (`hybrid`, `vector`, `rerank`), filtres de métadonnées, fallback vectoriel et fraîcheur par domaine | Texte seul : pour chaque extrait, titre, chemin, partie, date, titre de section, adresse quand elle est sûre, fraîcheur quand il n'est pas à jour, et texte encadré |
| `cortex_read` | `path: str`, `part`, `source_kind` et `max_chars` optionnels (6000, borné à 500..20000) | Assemble les passages indexés d'un document à partir d'une partie, sans les recouvrements ; n'ouvre aucun fichier | Texte seul : titre, chemin, parties montrées, texte encadré, puis l'appel qui continue, `End of document.` ou, quand des parties manquent dans l'index, `Only N of M parts are in the index: an update is running or did not finish.` Un chemin contenant un caractère invisible ou un séparateur de ligne est affiché comme une chaîne entre guillemets |
| `cortex_sync` | `section: Optional[str] = None` | Réconciliation incrémentale d'une section ou de toute la portée configurée | Texte : un titre, le nombre de fichiers mis à jour, retirés et sans rien à faire, cinq problèmes nommés au plus et l'étape suivante ; `Index update still running` quand la mise à jour dure plus de 40 secondes (elle continue). Les compteurs sont seulement dans `cortex sync --json` |
| `cortex_list_sections` | aucun | Liste les sections incluses et les dossiers de premier niveau hors politique | Markdown : sections indexables puis dossiers `out of policy` |
| `cortex_freshness` | `section: Optional[str] = None`, `include_entries: bool = False` | Compare les sources vivantes aux métadonnées d'index sans les modifier | JSON envoyé en texte (pas d'objet structuré) ; la liste des champs est à la section 5. Un appel qui ne peut pas rendre de rapport renvoie seulement `error` |

Les noms de section sont résolus sans tenir compte de la casse. Une section
inconnue retourne une erreur avec les sections disponibles ; une section configurée
dont le dossier a disparu reste listée, marquée `(folder missing)`, et reste
interrogeable. Les erreurs de
configuration, de migration, de fingerprint et de verrou sont converties en
réponses explicites ; elles ne deviennent pas des traces brutes côté client.

La commande opérateur `cortex sync --json` déduit `status`, `indexes` et
`recommendation` d'une nature interne de chaque code d'erreur, qui n'est pas un
champ du rapport. La nature la plus grave présente l'emporte : index avant
configuration avant source.

- **index** (`chroma_publication_failed`, `inconsistent_generation`,
  `lexical_preparation_failed`, `lexical_publication_failed` et tout autre
  code) : `failed` sans aucune publication ni retrait, sinon `partial` ; index
  `degraded` ou `failed` ; `repair_lexical` si l'index lexical est en défaut,
  sinon `retry_sync`.
- **configuration rencontrée pendant la mise à jour** (`section_unavailable`,
  `vault_unavailable`, ou `invalid_configuration` quand seul `ingestion.toml` est
  refusé) : `partial`, les deux index à `ok`, `fix_configuration`.
- **refus avant la mise à jour** (`invalid_section`, `invalid_configuration`,
  `incompatible_index`, `data_migration_required`) : `failed`, les deux index à
  `failed`, `none` ; rien n'a été écrit.
- **index occupé** (`lock_unavailable`) : `locked`, les deux index à `ok`,
  `retry_sync`, code de sortie `2`.
- **source** (`extraction_failed`, `folder_unreadable`, `vault_empty`) :
  `partial`, les deux index à `ok`, `check_sources`. Ce qui était déjà indexé
  est conservé ; on vide volontairement un index avec
  `cortex purge --keep-config --keep-credentials`.
- **aucune erreur** : `succeeded`, les deux index à `ok`, `none`.

En dehors de l'index occupé, les codes de sortie ne dépendent pas de la nature : `1` pour `partial` ou
`failed`, `6` quand une erreur porte un code d'entrée invalide
(`invalid_configuration`, `invalid_section`, `invalid_arguments`,
`incompatible_index`).

<!-- spec:search -->
## 3. Contrat de recherche

`cortex_search` borne toujours `top_k` entre 1 et 10. En mode hybride, chaque
branche récupère au plus 40 candidats. Les résultats vectoriels ChromaDB et les
résultats lexicaux SQLite FTS5 sont fusionnés par Reciprocal Rank Fusion avec
`k = 60`, puis les 20 premiers candidats sont proposés au reranker ONNX
`jinaai/jina-reranker-v1-tiny-en` uniquement en mode explicite `rerank`.
Le mode par défaut est `hybrid` (vectoriel bilingue + FTS5 RRF) ; `vector` explicite n'utilise pas l'index lexical, et le reranker est
chargé à la demande. La CLI expose `--retrieval-mode` et MCP `retrieval_mode`.

| Mode retourné | Condition | Ordre final |
|---|---|---|
| `hybrid+rerank` | Mode explicite `rerank`, index lexical compatible et reranker disponible | Score du cross-encoder, avec ordre stable en cas d'égalité |
| `hybrid` | Défaut ou `hybrid` explicite, ou échec du reranker en mode `rerank` | Ordre RRF ; motif de dégradation uniquement en cas de panne |
| `vector-only` | Mode explicite `vector` (sans fallback) ; panne lexicale en mode par défaut ou facultatif | Distance cosinus ChromaDB ; motif de fallback uniquement en cas de panne |

L'index lexical neutralise la syntaxe FTS5 de la requête en ne gardant que les
tokens de mots, chacun entre guillemets. Il est dérivé exclusivement des chunks
ChromaDB. ChromaDB reste l'autorité : une panne lexicale dégrade la recherche
mais ne rend pas l'index vectoriel invalide.

La réponse de `cortex_search` est un texte. Chaque extrait montre son titre (le
premier titre de niveau 1 quand le titre enregistré n'est que le nom du fichier), son
chemin, sa partie et le nombre de parties, la date, les titres de son passage et,
quand il n'est pas à jour, ce que l'on sait du fichier. Ni score ni hash. Au-dessus
des extraits, une ligne chacun signale, quand c'est le cas, un index de plus de 7
jours ou de date inconnue, une section configurée sans dossier, une recherche par mots
indisponible, aucun document contenant les mots, ou un dossier de documents
inaccessible. Une réponse vide dit si rien n'est indexé, si les filtres ont tout
écarté, si ce qui a été trouvé n'est plus cherché, ou si rien ne correspond.

Un passage n'est montré que s'il vient d'un document collecté ou d'un fichier que les
réglages actuels indexeraient : sa section est incluse et aucune règle de dossier ou
de fichier ne l'exclut. La règle s'applique à chaque branche avant la fusion. Quand
elle laisse moins de `top_k` résultats, la recherche repart une fois avec 200
candidats par branche.

<!-- spec:indexing -->
## 4. Pipeline d'indexation et de synchronisation

| Étape | Contrat observable |
|---|---|
| Sélection vault | Seuls les `.md` et `.pdf` dans la portée `kb_path` configurée sont candidats ; les dossiers pointés et les denylist sont exclus |
| Sélection ingestion | Seuls les fichiers `.md` listés par le manifeste sous `documents/` dans la génération choisie par `current.json` sont candidats |
| Snapshot | Markdown est décodé en UTF-8 strict ; PDF est lu et extrait depuis le même snapshot binaire immutable |
| Chunking | H1-H3 pour Markdown, pages pour PDF, fenêtre de 512 caractères, overlap de 64 et fusion des petites queues sous 300 caractères |
| Identité | `{path}::{content_hash}::{chunking_contract_version}::{ordinal}` avec chemin POSIX relatif, SHA-256 des octets exacts et version `v4` |
| Publication vectorielle | Upsert ChromaDB par lots de 100, puis relecture et vérification de tous les IDs et métadonnées attendus |
| Suppression | Les anciens IDs ne sont supprimés qu'après publication vérifiée de la nouvelle version |
| Index lexical | SQLite FTS5 est mis à jour après ChromaDB et reconstruit depuis ChromaDB s'il est absent, incompatible ou désynchronisé, ou après un changement de réglages ou une mise à jour lexicale en échec ; un fichier abîmé est supprimé puis reconstruit |

Le chunk Markdown conserve le titre de frontmatter simple lorsqu'il existe,
sinon le stem du fichier. Le chunk PDF porte un titre dérivé du nom de fichier
et un heading `Page N`. Tous les chunks portent le schema de métadonnées v2,
dont `source_kind`, `source_system`, les IDs stables de source/conteneur, le
titre, l'auteur, les dates source, l'URI canonique, le chemin relatif, la
section, la date de capture, le `content_hash` logique et `chunk_index`. Les
métadonnées internes de l'index portent aussi le hash du fichier exact, le
nombre de chunks attendu, le contrat de fraîcheur et la version du contrat de
chunking.

Le sync est hash-aware. Une version déjà complète et cohérente est ignorée. Un
fichier devenu absent, exclu, vide ou trop grand est retiré des deux index.
Tout document dont le corps est vide ou trop grand à découper incrémente
`empty_files`, qu'il ait eu ou non du contenu indexé à retirer, et chacun est
journalisé en `file_not_indexable`. Un document sans contenu indexable n'est pas
une erreur : `errors` reste inchangé. Une erreur de lecture, de décodage,
d'extraction ou de publication incrémente `errors` et préserve l'ancienne
version vectorielle. La réconciliation reste
bornée à la section en cours ; en mode dossier entier, la section interne
réservée `.` représente tout `kb_path`. Un sync complet réconcilie aussi
`source_kind=doc` dans la section `sources`. Il lit uniquement la génération
courante complète et préserve les lignes documentaires existantes lorsque la
source, le pointeur, le manifeste ou le répertoire `documents` est indisponible
ou incomplet.

<!-- spec:freshness -->
## 5. Contrat de fraîcheur v1

Le contrat observable porte l'identifiant `freshness-contract-v1` et la version
de hash `v1`. Le `file_content_hash` interne est le SHA-256 minuscule des octets
exacts lus : aucune normalisation de fins de ligne, de BOM ou d'Unicode n'est
appliquée. Pour un document Markdown généré, le `content_hash` public peut
porter le hash de frontmatter valide du corps Markdown normalisé fourni par le
producteur ; l'identité fichier et la fraîcheur utilisent toujours
`file_content_hash`. Les octets PDF sont hashés tels quels ; Markdown doit en
plus être un UTF-8 valide.

| Statut | Signification |
|---|---|
| `fresh` | Tous les chunks indexés partagent le contrat courant et leur hash égale le snapshot vivant |
| `stale` | Le contrat est cohérent mais le hash vivant diffère |
| `unknown` | Métadonnées legacy, incomplètes, incohérentes ou hors contrat courant |
| `unindexed` | Source éligible sans chunk indexé qui n'est pas `no_chunks` ; un PDF n'est jamais extrait pour en décider, si bien qu'un PDF dont un sync ne peut pas lire le texte compte ici |
| `no_chunks` | Source présente sans chunk indexé, vide, au-dessus de la limite de taille, ou note dont le corps après le front matter est trop court pour être découpé |
| `missing` | Chemin indexé absent du corpus vivant |
| `excluded` | Source vivante ou chemin indexé maintenant exclu par la politique |
| `error` | Chemin indexé non fiable, lecture impossible ou UTF-8 invalide |

Le rapport contient toujours `contract_id`, `read_only: true`,
`freshness_is_not_completeness: true`, le scope, un résumé par statut et
`duration_ms`. Les entrées détaillées sont absentes par défaut dans l'outil MCP
et ajoutées seulement avec `include_entries=true`. Les dossiers hors politique
sont listés dans le scope, sans être présentés comme des sources indexables.

La fraîcheur est diagnostiquée, jamais réparée automatiquement. Cortex lui-même
n'installe pas de watcher et ne lance pas de sweep implicite avant une lecture ;
l'index ne change tout seul que lorsque la mise à jour automatique de Cortex
Companion est activée. Sinon, il faut exécuter `cortex sync`, `sync.bat` ou
`cortex_sync` après une modification du corpus. `cortex_search` rehash chaque chemin unique retourné dans son propre
domaine : `kb_path` pour les hits du vault et la racine `documents/` de la
génération courante pour les hits `doc`. Une racine indisponible préserve le hit
et marque sa fraîcheur `unavailable`.

Avec `include_entries=true`, l'outil MCP ne liste que les entrées qui demandent une
action (ni `fresh`, ni `excluded`, ni `no_chunks`), 50 au plus par liste, et
`entries_left_out` compte les autres.

Quand l'état d'ingestion existe, `cortex_freshness` retourne aussi une fraîcheur
en deux étages. L'étage source rapporte la santé remote-to-disk ; l'étage index
intègre une comparaison `ingestion_index` dédiée entre la génération courante
et les lignes `doc` indexées. Le rapport d'ingestion est omis lorsque ce domaine est absent.

Les autres champs de `cortex_freshness` sont `contract_id`, `read_only`,
`freshness_is_not_completeness`, `scope` (`index_whole_folder`,
`included_sections`, `excluded_dirs`, `out_of_policy_dirs`, `pdf`), `summary` (un
nombre par statut) et `duration_ms`. `entries` accompagne `include_entries=true`,
limité aux entrées qui demandent une action, 50 au plus par liste, le reste compté
dans `entries_left_out`. Quand un dossier de documents a disparu ou est vide,
`folders_gone` ou `folder_empty` s'accompagne d'une phrase `note`. Les deux étapes
sont dans `two_stage_freshness` (`schema_version`, `status`, `source_stage`,
`index_stage`, `carry_forward`), et `ingestion_index` contient `source_kind`,
`read_only`, `status`, `generation_id`, `summary` et, le cas échéant, `entries` et
`error`. Quand les pages collectées ne peuvent pas être vérifiées,
`ingestion_error` dit pourquoi et le résultat des documents locaux est conservé.

<!-- spec:integrity-concurrency -->
## 6. Intégrité de l'index et concurrence

La collection ChromaDB `cortex` utilise la distance cosinus et un fingerprint
composé du modèle d'embedding, de la version FastEmbed et du pooling `mean`.
Une divergence refuse la recherche et les écritures, car les espaces vectoriels
ne sont pas compatibles. Un index legacy sans fingerprint n'est estampillé que
si son contrat attesté correspond exactement au runtime courant.

| Opération | Verrou et comportement |
|---|---|
| Recherche et rapport de fraîcheur | Aucun verrou de sync sur les lectures en régime établi |
| Création ou estampillage de collection | Verrou exclusif avant toute mutation ChromaDB |
| Sync vectoriel et lexical | Un verrou exclusif couvre l'appel complet et se réutilise de façon réentrante dans le processus |
| Contention | Attente bornée à 30 secondes par défaut, puis `CortexWriteLockedError` sans écriture |
| Fin anormale du writer | Le verrou fichier de niveau OS est libéré automatiquement |

Plusieurs clients peuvent rechercher en parallèle. Une seule opération de sync
peut écrire à la fois ; les autres writers doivent attendre ou réessayer après
le timeout. Le chemin et le timeout du verrou sont configurables. Si la mise à
jour lexicale échoue après une publication vectorielle valide, ChromaDB reste
l'autorité et le prochain prepare lexical détecte l'écart d'IDs et reconstruit
FTS5. Il le reconstruit aussi après un changement de réglages, et il supprime un
fichier abîmé puis le reconstruit.

<!-- spec:clients -->
## 7. Neuf clients MCP au scope utilisateur

Le registre de setup contient exactement neuf IDs. Cortex ne définit aucune
cible de configuration au scope projet.

| ID CLI | Client | Cible utilisateur | Format |
|---|---|---|---|
| `claude-desktop` | Claude Desktop | `%APPDATA%\Claude\claude_desktop_config.json` | JSON `mcpServers.cortex` |
| `claude-code` | Claude Code | `claude mcp add --scope user` | CLI Claude, scope `user` |
| `codex` | Codex CLI et extension IDE | `~/.codex/config.toml` | TOML `[mcp_servers.cortex]` |
| `gemini` | Gemini CLI et Gemini Code Assist | `~/.gemini/settings.json` | JSON `mcpServers.cortex` |
| `antigravity` | Antigravity | `~/.gemini/config/mcp_config.json` | JSON `mcpServers.cortex` |
| `lmstudio` | LM Studio | `~/.lmstudio/mcp.json` | JSON `mcpServers.cortex` |
| `cursor` | Cursor | `~/.cursor/mcp.json` | JSON `mcpServers.cortex` |
| `windsurf` | Windsurf | `~/.codeium/windsurf/mcp_config.json` | JSON `mcpServers.cortex` |
| `vscode` | VS Code | `%APPDATA%\Code\User\mcp.json` | JSON `servers.cortex`, `type: stdio` |

Une installation Python enregistre l'interpréteur absolu avec `server.py`. Un
binaire autonome enregistre son propre chemin avec l'argument `serve`.
L'enregistrement et la désinstallation ne changent que l'entrée `cortex`,
préservent les autres serveurs et créent une sauvegarde avant la modification
d'un fichier existant. Un fichier JSON qui contient des commentaires n'est lu que pour Gemini et VS Code, comme ces outils le
lisent, et n'est jamais modifié : l'entrée à ajouter est affichée à la place. Pour
un autre outil, ce fichier est signalé comme JSON invalide. Pour désenregistrer
depuis un fichier avec commentaires, retirer l'entrée à la main. La détection est best-effort ; Antigravity exige son
profil live `~/.gemini/antigravity` pour éviter un faux positif Gemini.

<!-- spec:data-locations -->
## 8. Configuration et emplacements de données

| Donnée | Emplacement par défaut | Contrat |
|---|---|---|
| Base de connaissances | Chemin choisi dans `kb_path` | Source utilisateur, jamais supprimée par setup, reset ou purge ; reset et purge ne suppriment que ce que Cortex reconnaît comme sien |
| Sections montées | Table facultative `[section_roots]` : nom de section vers dossier absolu | Mode sections uniquement, clés issues de `included_sections`, aucune surcharge par l'environnement |
| Configuration | Windows : `%APPDATA%\Cortex\config.toml` ; autres : `~/.config/Cortex/config.toml` | TOML strict, `schema_version = 1`, clés inconnues refusées |
| Data home | Windows : `%LOCALAPPDATA%\Cortex` ; autres : `$XDG_DATA_HOME/Cortex` ou `~/.local/share/Cortex` | Racine des données générées propres au poste |
| Index vectoriel | `<data_home>/chroma_db` | Surchargeable par `chroma_path` |
| Index lexical | `<parent de chroma_path>/lexical.db` | SQLite FTS5 dérivé de ChromaDB |
| Verrou | `<data_home>/chroma_db.write.lock` | Surchargeable par config ou environnement |
| Modèles | `<data_home>/models` | Cache FastEmbed partagé par embedding et reranker |
| Logs | `<data_home>/logs/cortex.log` | 5 000 000 octets par fichier, cinq sauvegardes |

La précédence de configuration est environnement, puis TOML, puis défaut
produit. `CORTEX_KB_PATH` peut surcharger le corpus. Les limites par défaut sont
1 000 000 octets pour Markdown et 50 000 000 pour PDF. Les chemins indexés sont
stockés relativement à `kb_path` avec des séparateurs POSIX. Un fichier d'une
section montée garde le chemin logique `<section>/<chemin dans le montage>`,
celui qu'il aurait sous `kb_path` : monter une section déplacée ne change aucun
identifiant de chunk.

### Contrats CLI

Avec `--json`, les commandes de configuration émettent chacune un seul document
JSON. Sans cette option, elles affichent un texte lisible, qui n'est pas un
contrat. Chaque document est un enregistrement strict : un client doit
refuser les membres inconnus, donc un nouveau membre exige une nouvelle version
de contrat.

Ces cinq-là portent `contract_version: 1` :

- `cortex config get --json` : opération `config_get` ;
- `cortex config set --json --kb-path <chemin>` avec
  `--expected-hash <empreinte>` ou `--expect-absent` : opération `config_set` ;
  `<chemin>` doit être un chemin complet sans guillemet, sinon `invalid_argument`
  (code `6`) ;
- `cortex config roots --json` : opération `config_roots` ;
- `cortex config set-root <section> <chemin> --json --expected-hash <empreinte>` :
  opération `config_set_root` ;
- `cortex config clear-root <section> --json --expected-hash <empreinte>` :
  opération `config_clear_root`.

`config roots` liste chaque section de la configuration, ou la section racine
`.` en mode dossier entier, et sort toujours avec le code 0 ; un fichier
invalide est signalé par `valid: false` et une liste vide :

```json
{"contract_version": 1, "operation": "config_roots", "status": "succeeded",
 "present": true, "content_hash": "<sha256>", "valid": true, "error": null,
 "kb_path": "D:\\Knowledge", "index_whole_folder": false,
 "sections": [{"section": "_memory", "root": "G:\\_DATACRON\\_memory", "mounted": true, "exists": true},
              {"section": "knowledge", "root": "D:\\Knowledge\\knowledge", "mounted": false, "exists": true}]}
```

`config set-root` et `config clear-root` partagent un même document. `root` est
le montage normalisé enregistré après un succès, `null` après `clear-root` ou
un échec. Statuts, codes d'erreur et codes de sortie sont ceux de `config set` :
`invalid_argument` (6), `hash_mismatch` (9), `locked` (2), `validation_failed`
et `write_failed` (1), plus `invalid_configuration` (1) quand le fichier
existant est absent ou invalide, ce qu'un montage ne répare jamais :

```json
{"contract_version": 1, "operation": "config_set_root", "status": "succeeded",
 "section": "_memory", "root": "G:\\_DATACRON\\_memory", "changed": true,
 "previous_content_hash": "<sha256>", "content_hash": "<sha256>",
 "backup_written": true, "restart_required": true, "error": null}
```

Le serveur partagé ajoute trois documents, chacun contrat distinct avec
`contract_version: 1` :

- `cortex config server --json` : opération `config_server`, la table
  `[server]` résolue ; code de sortie toujours 0, un fichier invalide est
  signalé par `valid: false` et `values: null` ;
- `cortex config set-server-mode <per-client|shared> --json --expected-hash <empreinte>` :
  opération `config_set_server_mode`, avec les statuts, codes d'erreur et codes
  de sortie de `config set-root` ;
- `cortex daemon status --json` : opération `daemon_status` ; `state` vaut
  `running`, `stopped` (aucun démon, état valide, code de sortie 0) ou
  `unavailable` (le point d'accès a répondu mais refusé, avec `reason`) ; les
  membres vivants valent `null` sauf si le démon tourne.

```json
{"contract_version": 1, "operation": "config_server", "status": "succeeded",
 "present": true, "content_hash": "<sha256>", "valid": true, "error": null,
 "values": {"mode": "shared", "idle_timeout_seconds": 900}}
```

```json
{"contract_version": 1, "operation": "config_set_server_mode",
 "status": "succeeded", "changed": true, "previous_content_hash": "<sha256>",
 "content_hash": "<sha256>", "backup_written": true, "restart_required": true,
 "error": null, "values": {"mode": "shared", "idle_timeout_seconds": 900}}
```

```json
{"contract_version": 1, "operation": "daemon_status", "state": "running",
 "reason": null, "endpoint": "\\\\.\\pipe\\cortex-<SID>-v1",
 "configured_mode": "shared", "protocol_version": 1, "pid": 4242,
 "product_version": "<version>", "started_at": "<RFC 3339>",
 "uptime_seconds": 12.5, "sessions": 2, "in_flight": 0, "sync_running": false,
 "draining": false, "idle_timeout_seconds": 900}
```

`cortex daemon stop [--wait] [--json]` demande au démon de se drainer et de s'arrêter ;
la commande affiche une ligne lisible, ou un document JSON (opération
`daemon_stop`) avec `--json`, et sort avec 0, ou 1 si le point d'accès
refuse ou si `--wait` expire. `cortex daemon run` lance le démon au premier
plan ; les relais le démarrent d'eux-mêmes.

`cortex status --json` émet un document, opération `status`, avec
`contract_version: 1`. Le code de sortie 0 signifie qu'un rapport a été
produit, quel que soit l'état ; 6 signifie que la configuration est invalide ou
illisible, et le document est tout de même affiché.

```json
{"contract_version": 1, "operation": "status", "state": "outdated",
 "checked_at": "2026-12-22T18:04:05Z", "cortex_version": "<version>",
 "knowledge_base": {"path": "D:\\Docs", "exists": true, "origin": "config",
                    "mode": "whole_folder", "sections": []},
 "index": {"present": true, "documents": 3922, "passages": 165363},
 "last_update": {"started_at": "<RFC 3339>", "completed_at": "<RFC 3339>",
                 "result": "succeeded", "section": null, "recommendation": "none"},
 "last_usable_update_at": "<RFC 3339>", "update_in_progress": false,
 "changes": {"complete": true, "added": 12, "modified": 560, "removed": 3, "samples": ["a.md"]},
 "unreadable": {"count": 2, "samples": ["x.pdf"]}, "sections_missing": [],
 "configuration_changed": false,
 "rebuild": {"required": false, "reasons": [], "documents": 0},
 "confluence": {"published": "<generation>", "indexed": "<generation>", "pending": false},
 "service_configuration": "<sha256>",
 "notices": [{"code": "environment_override", "detail": "D:\\Other"}]}
```

`state` est le premier qui s'applique : `configuration_invalid`, `no_folder`,
`folder_missing`, `never` (aucun index, un index vectoriel vide ou supprimé, ou
aucun passage et aucune trace ; un index sur un lecteur ou un partage
injoignable n'est pas pris pour un index absent),
`rebuild_required` (`rebuild.reasons` parmi `chunking` et `embedding`),
`outdated` (un changement, une génération Confluence en attente, d'autres
réglages, une synchronisation interrompue, ou une dernière synchronisation qui
ne s'est pas terminée proprement), puis `current`, ou `unknown` quand l'index ne peut pas être lu, quand il n'y a aucune trace et que
rien ne diffère, quand le parcours s'est arrêté à sa limite
de 10 secondes (aucune étape suivante n'est alors conseillée), quand du contenu
indexé se trouve sous un dossier illisible, quand les pages Confluence collectées ne
peuvent pas être vérifiées, ou quand tout le dossier de documents est vide alors que
l'index ne l'est pas.
`last_update`, `last_usable_update_at`, `changes`, `confluence`,
`confluence.indexed`, `index.documents`, `index.passages`, `knowledge_base.path` et
`service_configuration` peuvent valoir `null` ; `samples` contient cinq noms au
plus. `service_configuration` est la valeur que le serveur partagé envoie dans
sa réponse d'ouverture : un client sait ainsi si un serveur en cours répondrait
avec ces réglages. Les codes de notification sont `environment_override`,
`private_config_copy`, `update_interrupted`, `folder_empty` (le dossier de
documents, nommé dans `detail`, ne contient aucun fichier et c'est le dossier de la
dernière mise à jour complète : une synchronisation conserve ce qui en avait été
indexé), `confluence_settings_unreadable` et `confluence_pages_unreadable` (l'état est alors `unknown`, ou `outdated` si autre
chose a changé), `index_unread` (l'index, nommé dans `detail`, ne peut pas être lu :
il n'a donc pas été vérifié) et `files_without_record` (des fichiers indexés du
dossier nommé dans `detail` n'ont jamais été enregistrés par une mise à jour :
lancez `cortex sync`) ; un lecteur doit ignorer un code qu'il ne connaît pas.

Chaque synchronisation laisse une trace dans l'index lexical : dans la table `meta`,
le début et la fin, le résultat, les sections couvertes et le dossier de documents ;
dans la table `seen_files`, une ligne par fichier vu, avec sa taille, sa date, son
résultat et sa version de découpage. Son écriture ne fait jamais échouer une
synchronisation.

Si un index legacy existe à côté du code, Cortex refuse de créer un second
index actif. La migration utilise un renommage atomique sans fallback copie ;
si la source legacy et la cible existent toutes les deux, Cortex refuse de
choisir ou de fusionner.

<!-- spec:distribution -->
## 9. Distribution, modèles et release

| Canal | Contenu et contrat |
|---|---|
| Sources Python | Python 3.11 à 3.13, pins directs dans `requirements.txt`, arbre transitif universel et hashé dans `requirements.lock` |
| Binaires autonomes | Windows x64, macOS arm64 et Linux x64 ; dossier d'exécutable `cortex/` embarquant CPython 3.13, CLI et serveur stdio sans Python, modèles non embarqués |
| Installeur Windows | `Cortex-Setup.exe`, x64 compatible, sans élévation, binaire plus payload de modèles dans `%LOCALAPPDATA%\Cortex\models` |
| Métadonnées de release | `SHA256SUMS` pour les artefacts et attestation GitHub de provenance du build |

La version du package suit le CalVer `YYYY.MMDD.XX` en date UTC ; le compteur
sur deux chiffres distingue plusieurs releases le même jour. Un tag `v*`
déclenche les builds des trois plateformes. Seul un run de tag atteint le job
de publication ; `workflow_dispatch` construit sans publier.

La chaîne Windows échoue fermée. Le payload modèle est acquis depuis les
révisions de `models.lock`, comparé au manifeste SHA-256 commité, matérialisé
avec les seuls fichiers déclarés, puis re-vérifié. Le wrapper de build refuse
un exécutable absent, une version binaire différente, un payload modèle absent
ou vide et toute compilation directe sans defines valides. Au runtime, la
présence de `manifest.json` impose la vérification de chaque fichier avant les
imports ML, puis active `HF_HUB_OFFLINE=1`.

Les binaires autonomes nus et les installations depuis les sources n'embarquent
pas les modèles. Si leur cache est vide, le premier usage peut les télécharger.
Le workflow release smoke-teste séparément l'installeur Windows avec le réseau
Hugging Face forcé hors ligne.

<!-- spec:limits-security -->
## 10. Sécurité et limites assumées

| Limite | Contrat actuel |
|---|---|
| Transport MCP | stdio uniquement ; aucun endpoint HTTP ou WebSocket Cortex |
| Écriture documentaire | Aucun tool MCP n'écrit de contenu source ; `cortex_sync` écrit les index dérivés, tandis que des CLI de sources explicites peuvent publier des générations immuables hors de `kb_path` |
| Scope client | Enregistrement utilisateur uniquement ; aucun scope projet |
| Formats source | Markdown UTF-8 et PDF natif uniquement, avec limites de taille configurées |
| Détection des changements | Aucun watcher ; une synchronisation explicite, ou la mise à jour automatique de Cortex Companion quand elle est activée |
| Chiffrement et authentification | Aucun chiffrement Cortex au repos et aucune authentification des clients MCP |
| Réseau | L'installeur vérifié fonctionne hors ligne ; source et binaire nu peuvent télécharger des modèles manquants ; le writer Confluence optionnel lit son origine HTTPS configurée |
| Secrets | Les PAT Confluence sont acceptés uniquement par une invite interactive et stockés dans Windows Credential Manager, jamais dans TOML, l'environnement, les arguments ou les logs |

ChromaDB est toujours ouvert par `chromadb.PersistentClient` avec
l'implémentation embarquée imposée, aucun fichier `.env` lu et
`anonymized_telemetry=False`. Cortex ne lance jamais le serveur HTTP ChromaDB,
n'utilise pas `HttpClient` et ne passe pas `trust_remote_code=true`. Le workflow
CI ignore temporairement des avis que cet usage n'atteint pas ; ils sont listés
dans [Vulnérabilités ignorées](security.md#vulnérabilités-ignorées).

Cortex n'envoie pas le contenu du corpus vers un service distant. Un client MCP
est toutefois un produit distinct : il peut transmettre au modèle les chunks
qu'il a demandés selon sa propre politique. La confidentialité du poste, le
chiffrement disque et l'autorisation du client restent hors de la frontière
Cortex. Voir [security.md](security.md) et [faq.md](faq.md).

<!-- spec:version-license -->
## 11. Version de la spec, frontière documentaire et licence

| Version de la spec | Date | Changement |
|---|---|---|
| 2.1 | 2026-08-05 | Filtres metadata v2, générations d'ingestion, writer Confluence et fraîcheur en deux étages |
| 2.0 | 2026-07-21 | Première spécification publique alignée sur l'implémentation de `main` |

Cette spec est la référence des contrats observables du serveur MCP, des index,
du setup et de la distribution. La topologie interne et les raisons des choix
techniques restent dans [architecture.md](architecture.md) ; les réglages
opérationnels restent dans [configuration.md](configuration.md) et le parcours
utilisateur dans le [guide](user-guide.md).

Cette spec et l'implémentation de référence [Cortex](../../README.fr.md) sont
publiées sous la [licence Apache, version 2.0](../../LICENSE).

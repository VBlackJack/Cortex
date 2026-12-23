# Configuration

**Français** | [English](../en/configuration.md)

[Retour au sommaire](index.md)

## Variables d'environnement

| Variable | Rôle | Défaut |
|---|---|---|
| `CORTEX_KB_PATH` | Surcharge optionnelle de `kb_path` (chemin complet) | aucune |
| `CORTEX_WRITE_LOCK_PATH` | Surcharge du chemin de verrou | `<data_home>/chroma_db.write.lock` |
| `CORTEX_WRITE_LOCK_TIMEOUT_SECONDS` | Surcharge du timeout de verrou | `30` |
| `CORTEX_MAX_MARKDOWN_FILE_SIZE_BYTES` | Surcharge de la limite Markdown | `1000000` |

La configuration utilisateur vit dans `%APPDATA%\Cortex\config.toml` avec
`schema_version = 1`. Elle ne contient jamais de secret. La précédence est
variable d'environnement > fichier TOML > défaut produit. Les variables
d'environnement historiques restent donc compatibles avec les installations
existantes. Les trois fichiers TOML de la section suivante peuvent commencer par
une marque d'ordre des octets.

`cortex config` affiche le fichier de réglages, le dossier de documents et
l'origine de ce dossier :

```powershell
cortex config
```

La ligne du dossier se termine par `(from the settings file)` ou
`(from the CORTEX_KB_PATH variable)`. Tant que cette variable est définie, elle
l'emporte : `cortex config set --kb-path` vous prévient que le nouveau dossier ne
sera pas utilisé tant que vous ne retirez pas la variable. La commande prévient
aussi quand le dossier n'existe pas encore, et elle refuse un chemin qui n'est pas
complet.

Un fichier de réglages présent mais illisible, par exemple parce que l'accès est
refusé, est traité comme invalide, pas comme absent. Une commande qui ne fait que
lire le dit et sort avec le code `6` ; une commande `cortex config` qui écrit sort
avec `1` (`invalid_configuration`). Les lectures `--json` de `cortex config`
sortent quand même avec `0`, avec `present: true` et `content_hash: null`.

Si le fichier de réglages est abîmé, `cortex config set --kb-path` en écrit un
nouveau qui ne garde que ce dossier, et conserve les octets abîmés à côté, sous un
nom qui se termine par `.invalid.bak`.

### Une copie privée des réglages

Une application installée depuis le Microsoft Store peut garder sa propre copie des
réglages sous `%LOCALAPPDATA%\Packages`. Cette copie peut différer de celle que
vous modifiez. `cortex status` indique alors son chemin, et `cortex doctor` vous
demande de garder un seul fichier de configuration et de supprimer l'autre copie.

Le schéma v1 accepte les clés optionnelles `chroma_path` et
`index_whole_folder`, donc tout fichier v1 existant reste valide. Par défaut,
la configuration légère reste roaming dans
`%APPDATA%\Cortex`, tandis que l'index, le verrou et les logs volumineux vivent
localement dans `%LOCALAPPDATA%\Cortex`.

## Configurations de sources séparées

Cortex garde trois surfaces TOML strictes et séparées. Une clé inconnue échoue
en mode fermé et aucun de ces fichiers n'accepte de secret :

| Fichier | Portée | Détails |
|---|---|---|
| `%APPDATA%\Cortex\config.toml` | Dossier Markdown/PDF choisi et index dérivés | Cette page |
| `%APPDATA%\Cortex\ingestion.toml` | Générations partagées, rétention, reprise, verrou, durée des credentials et cadence | [Planification de l'ingestion](ingestion-scheduling.md) |
| `%APPDATA%\Cortex\confluence.toml` | URL Confluence, console, expiration déclarée, limites et sélection par espace entier, par pages ou par sous-pages | [Writer Confluence](writer-confluence.md) |

Les variables d'environnement priment sur les valeurs TOML correspondantes. Le
PAT est stocké interactivement dans Windows Credential Manager, jamais dans un
fichier TOML ni une variable d'environnement. En l'absence de
`confluence.toml`, le stockage interactif utilise la cible Windows par défaut
`cortex-spike`, mais l'ajout de pages et la collecte restent désactivés jusqu'à
la création du fichier.

`confluence.toml` accepte les schémas v1, v2 et v3. Les fichiers v1 existants
restent des listes blanches d'espaces entiers et ne sont jamais réécrits au
chargement. Le schéma v2 impose `selection = "whole_space"` ou
`selection = "pages"` pour chaque espace ; le mode pages peut volontairement
porter une liste vide. Le schéma v3
ajoute `selection = "subtree"` (les pages listées et leurs sous-pages). Companion
l'écrit quand vous choisissez `Cette page et ses sous-pages`.

Les mises à jour programmatiques utilisent un lock de mutation dédié à côté de
`confluence.toml`, distinct du lock de sync d'ingestion et du lock Chroma. Le
writer compare le SHA-256 des octets exacts lus avant de remplacer le fichier.
Un hash périmé ou un lock occupé échoue en mode fermé et impose un rechargement.
Chaque update réussie conserve les octets précédents dans
`confluence.toml.bak`.

La surface Confluence lisible par une machine utilise les mêmes deux fichiers
de configuration :

```powershell
cortex confluence pages --json
cortex confluence resolve 379465380 --json
```

`pages --json` lit uniquement `confluence.toml`, la génération locale `doc`
courante et son état de santé. Cette commande ne lit aucun credential et ne
contacte pas Confluence. `resolve` exige `base_url`, `auth_expires_at`, le
credential Windows nommé et une requête REST Confluence authentifiée. Une
configuration incomplète est classée comme entrée invalide (code 6), pas comme
erreur générale. Une erreur d'usage de la ligne de commande, par exemple une
option inconnue, sort aussi avec le code 6, pour qu'un client machine ne la
confonde jamais avec un verrou pris (code 2). Voir le
[writer Confluence](writer-confluence.md#cli-lisible-par-une-machine) pour les
contrats JSON et les exit codes.

## Exemple de config.toml

```toml
schema_version = 1
kb_path = "D:\\Knowledge"
chroma_path = "C:\\Users\\me\\AppData\\Local\\Cortex\\chroma_db"
index_whole_folder = true
included_sections = ["knowledge", "projects", "notes"]
excluded_dirs = [".datacron", "_archive", "_trash", "_attachments", "zzz_Corbeille", "_inbox", "_journal"]
exclude_files = ["00_INDEX.md"]
max_markdown_file_size_bytes = 1000000
max_pdf_size_bytes = 50000000
write_lock_path = "C:\\Users\\me\\AppData\\Local\\Cortex\\chroma_db.write.lock"
write_lock_timeout_seconds = 30
```

Créer le fichier manuellement ou lancer `cortex init` (depuis un clone du dépôt :
`python setup_config.py --init`) :

```powershell
cortex init
```

`kb_path` est requis pour `cortex_sync` et `cortex_freshness`, sans valeur par
défaut. La recherche continue de fonctionner sur l'index existant lorsqu'il est
absent.

`chroma_path` et `write_lock_path` peuvent être omis pour utiliser le data home
local, ou définis explicitement pour un besoin d'exploitation particulier.

## Dossier entier ou sections

Avec `index_whole_folder = true`, Cortex indexe récursivement tout `kb_path`,
en respectant toujours `excluded_dirs` et `exclude_files`. C'est le défaut de
toute nouvelle configuration (`cortex setup`, l'installeur Windows et
`cortex config set --expect-absent`). Pour `cortex setup` et l'installeur,
`CORTEX_INDEX_MODE` peut en décider autrement ; `cortex config set` l'ignore. `included_sections` reste dans le fichier mais n'est pas utilisé dans
ce mode.

Un nouveau fichier exclut aussi `node_modules`, `venv`, `site-packages`,
`__pycache__`, `$RECYCLE.BIN` et `System Volume Information`. Un fichier qui ne
définit pas `excluded_dirs` garde l'ancienne liste, plus courte. Un fichier abîmé
reconstruit par `cortex config set` reste en mode sections : une réparation
n'élargit jamais l'index.

Une configuration existante sans `index_whole_folder` garde son comportement
historique : la valeur absente équivaut à `false` et active les sections.

Changer de mode ré-étiquette chaque fichier indexé à la synchronisation suivante,
qui republie une fois toute la base de connaissances et retire la génération
laissée par le mode précédent.

Pour changer proprement de mode sur une installation existante, sur la page
`Configuration Cortex existante` de l'installeur, choisir
`Réinitialiser la configuration et effacer l'index généré`, ou lancer :

```powershell
$env:CORTEX_KB_PATH = "D:\Knowledge"
$env:CORTEX_INDEX_MODE = "whole"
cortex setup --reset --yes
```

La remise à zéro vérifie d'abord les nouveaux choix et arrête le service
partagé, puis supprime `config.toml` et ce que Cortex reconnaît comme sien dans
son dossier de données avant de reconstruire l'index. Le dossier `models`
reste ; les fichiers de modèles que Cortex reconnaît dans les anciens dossiers
`models.retired*` sont supprimés. Elle ne supprime jamais `kb_path`. Tout le
reste est gardé et nommé (`Kept (not created by Cortex)`), sauf un fichier à
vous dans `models` : il est gardé mais n'est pas nommé. Un lien est retiré sans
y entrer, et la remise à zéro dit où se trouve son contenu. Un index conservé
hors du dossier de données n'est pas supprimé : la remise à zéro le nomme. Elle
est refusée quand un dossier de documents est à l'intérieur du dossier de
données de Cortex, quand les réglages ne disent pas où sont vos documents
(`config.toml` absent, abîmé ou sans dossier de documents) et que ce dossier
contient quelque chose que Cortex n'a pas créé, ou tant qu'une mise à jour tient
le verrou d'écriture. Elle est aussi refusée, avant toute suppression, quand
`config.toml` ne peut pas être modifié, quand le dossier de données ou le
dossier de réglages est un lien ou un volume monté, pendant un téléchargement de
pages et tant qu'un programme garde l'index ouvert.
Sans `--reset`, une configuration existante reste préservée. La procédure complète
est dans
[Réinstallation et remise à zéro](installation-windows.md#réinstallation-et-remise-à-zéro).

Les sections indexables sont définies par `included_sections` dans
`config.toml`. Un dossier de premier niveau absent de l'allowlist et de la
denylist n'est jamais indexé automatiquement : `cortex_list_sections` le signale
comme "out of policy" jusqu'à une décision explicite. La validation MCP est
insensible à la casse (`KNOWLEDGE` devient `knowledge`).

Depuis Claude, l'outil MCP `cortex_list_sections` liste toutes les sections
disponibles.

### Ajouter une nouvelle section

1. Placer le dossier directement sous le dossier des documents (`kb_path`).
2. Lancer `cortex sections add NOM`.
3. Lancer `cortex sync` (ou `cortex_sync` depuis Claude).

`cortex sections` liste les dossiers recherchés, les absents et ceux qui ne sont
pas recherchés. `cortex sections add NOM --folder CHEMIN` recherche dans un
dossier situé ailleurs, et `cortex sections remove NOM` cesse de chercher dans
un dossier sans toucher à ses fichiers. Le dernier dossier recherché ne peut pas
être retiré. La commande ne vaut qu'en mode sections.

Sans cet opt-in, le dossier reste visible comme "out of policy" mais n'est
jamais envoyé au modèle d'embedding.

### Monter une section hors de kb_path

Une section est normalement le dossier du même nom sous `kb_path`. Quand une
section part sur un autre disque ou dans un autre dossier, montez-la à son
nouvel emplacement avec la table facultative `[section_roots]`, plutôt que de
déplacer `kb_path` ou de reconstruire l'index :

```toml
[section_roots]
_memory = "G:\\_DATACRON\\_memory"
```

Règles, vérifiées au chargement du fichier :

- mode sections uniquement : la table est refusée avec
  `index_whole_folder = true` ;
- chaque clé doit déjà figurer dans `included_sections` ;
- chaque valeur doit être un dossier absolu ; elle est enregistrée normalisée ;
- aucune variable d'environnement ne surcharge cette table, et `CORTEX_KB_PATH`
  ne la modifie pas.

Seul l'emplacement sur disque change. Le chemin logique stocké dans l'index et
utilisé dans les identifiants de chunks reste `<section>/<chemin dans la racine
de la section>`, exactement comme si la section vivait encore sous `kb_path`.
Une section indexée sous `kb_path`, déplacée puis montée garde tous ses chunks :
la sync suivante ignore ses fichiers inchangés au lieu de les republier. La
sync, la fraîcheur, les verdicts de fraîcheur de la recherche et les cibles
d'ouverture des résultats passent tous par le montage.

Un dossier monté absent n'est jamais ignoré en silence : `cortex doctor`
affiche un contrôle `config.section_roots.<section>` par montage, en FAIL avec
le chemin quand le dossier manque, et une sync signale `section_unavailable`
avec le chemin du montage tout en conservant le contenu indexé.

À la main, `cortex config roots`, `cortex config set-root NOM CHEMIN` et
`cortex config clear-root NOM` ne demandent aucune option. Sans `--json`,
`cortex config` affiche les réglages et une modification lit elle-même le fichier
courant avant d'écrire.

Deux commandes machine lisent et modifient la table avec la même protection
compare-and-swap que `cortex config set` (code de sortie 0 en cas de succès, 9
pour une empreinte périmée, 2 si le verrou est pris, 6 pour une entrée
invalide, 1 sinon) :

```powershell
cortex config roots --json
cortex config set-root _memory "G:\_DATACRON\_memory" --json --expected-hash <hash>
cortex config clear-root _memory --json --expected-hash <hash>
```

`roots` liste chaque section avec sa racine résolue, indique si elle est montée
et si le dossier existe ; l'empreinte qu'elle renvoie est celle qu'attendent
`set-root` et `clear-root`. Leurs documents portent `contract_version: 1` et
sont décrits dans la [spécification](spec.md#contrats-cli).

Cortex Companion affiche et modifie aussi les montages, dans `Réglages > Sections`
(`Monter ailleurs`, `Utiliser l'emplacement par défaut`). Redémarrez les clients
MCP après un changement.

## Serveur partagé

La table facultative `[server]` choisit comment s'exécute `cortex serve`, la
commande que lance chaque client MCP :

```toml
[server]
mode = "shared"
idle_timeout_seconds = 900
```

| Clé | Valeurs | Défaut | Effet |
|---|---|---|---|
| `mode` | `"per-client"`, `"shared"` | `"per-client"` | `per-client` : chaque client MCP lance son propre serveur complet, comme avant. `shared` : `cortex serve` devient un relais léger vers un démon unique par utilisateur, qui héberge toutes les sessions. |
| `idle_timeout_seconds` | entier, 0 ou plus | `900` | Le démon s'arrête après ce nombre de secondes sans session ouverte ; `0` le garde actif. |

Toute autre clé de la table est refusée. La table n'est écrite que si elle
s'écarte des valeurs par défaut : un fichier qui n'a jamais choisi le mode
partagé reste lisible par une version plus ancienne de Cortex. Aucune variable d'environnement ne la change dans un fichier existant ;
`CORTEX_SERVER_MODE` (`shared` ou `per-client`) choisit seulement le mode tant
qu'aucun fichier de réglages n'existe.

Deux commandes machine la lisent et la modifient avec la même protection
compare-and-swap et les mêmes codes de sortie que `cortex config set-root` :

```powershell
cortex config server --json
cortex config set-server-mode shared --json --expected-hash <hash>
```

`server` renvoie l'empreinte qu'attend `set-server-mode`. Un nouveau mode
s'applique aux sessions MCP ouvertes ensuite ; les sessions déjà ouvertes gardent
le mode de leur démarrage. Les documents sont décrits dans la
[spécification](spec.md#contrats-cli), et le mode partagé lui-même dans
l'[architecture](architecture.md#mode-par-client-ou-mode-partagé).

## Profils d'équipe (`cortex profile`)

Les équipes peuvent partager des modèles de configuration sans secret
(`cortex-profile.toml`) entre Build et Run ou lors de déploiements silencieux,
sans embarquer de chemins locaux ni de PAT ni d'échéances personnelles :

```powershell
cortex profile validate team-profile.toml --json
cortex profile export --output team-profile.toml --name "Runbooks"
cortex profile apply team-profile.toml --dry-run --json
cortex profile apply team-profile.toml
```

Un profil `schema_version = 1` peut définir `[knowledge_base]`
(`index_whole_folder`, `included_sections`, `excluded_dirs`, `exclude_files`),
`[server]` (`mode`, `idle_timeout_seconds`) et `[confluence]` (`base_url`,
`credential_target`, `[[confluence.spaces]]`). Les chemins locaux (`kb_path`,
`chroma_path`, `section_roots`, `console_path`) ainsi que tout champ secret ou
d'expiration (`pat`, `token`, `auth_expires_at`) sont refusés strictement. Un
profil qui liste `included_sections` sans `index_whole_folder` choisit le mode
sections, et la simulation comme l'application le signalent.
L'application préserve les chemins locaux, les montages `[section_roots]`
(avec échec fermé en cas de conflit) et la date d'expiration personnelle, tout
en fusionnant les espaces par `space_key` sauf si `--replace-spaces` est passé.

Un profil qui modifierait un `base_url` ou un `credential_target` Confluence
déjà configuré est refusé (rien n'est écrit), car rediriger
une connexion existante pourrait envoyer le jeton stocké vers un autre serveur.
Examiner le changement, puis passer `--allow-connection-change` pour
l'accepter. Cette option est aussi exigée lorsqu'un profil définit un premier
`base_url` alors qu'un identifiant est déjà stocké sous la cible qui sera
utilisée (le jeton stocké suivrait le nouveau serveur), ou définit un
`credential_target` dont l'identifiant existe mais n'a pas été écrit par
Cortex (un secret étranger serait lu puis envoyé). Si l'identifiant stocké ne
peut pas être inspecté, le profil est aussi refusé. Sur un poste sans
identifiant stocké, les valeurs initiales s'appliquent sans cette option ; hors
Windows, où il n'y a pas de coffre à inspecter, seule la règle d'écrasement
s'applique. Ajouter `--include-connection-changes` au
rapport `--json` pour obtenir un objet `connection_changes` qui liste les
anciennes et nouvelles valeurs ; il est absent par défaut.

```powershell
cortex profile apply team-profile.toml --dry-run --json --include-connection-changes
cortex profile apply team-profile.toml --allow-connection-change
```

## Contrats d'index (non modifiables)

Les contrats d'index restent centralisés dans `config.py` et ne sont pas
modifiables par utilisateur :

```python
COLLECTION_NAME = "cortex"
EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
EMBEDDING_POOLING = "mean"
CHUNK_SIZE = 512
CHUNK_OVERLAP = 64
CHUNKING_CONTRACT_VERSION = "v4"
METADATA_SCHEMA_VERSION = 2
LEXICAL_INDEX_CONTRACT_VERSION = "v3"
SEARCH_TOP_K_MIN = 1
SEARCH_TOP_K_MAX = 10
SEARCH_HYBRID_CANDIDATES = 40
SEARCH_RERANK_CANDIDATES = 20
INGESTION_DOCUMENT_SOURCE_KIND = "doc"
INGESTION_DOCUMENT_SECTION = "sources"
```

`CHUNK_SIZE` est dimensionné pour rester sous la limite de 128 tokens du modèle
MiniLM avec une marge de sécurité. Voir "Pourquoi 512 caractères par chunk ?"
dans l'[architecture](architecture.md).

## Migration de l'ancien index

Si `chroma_db` existe encore à côté du code et que la cible du data home
n'existe pas, Cortex vous demande de le déplacer. Lancer
`cortex register --migrate-data` (depuis un clone :
`python setup_config.py --migrate-data`) :

```powershell
cortex register --migrate-data
```

Le déplacement utilise un renommage atomique et ne crée jamais de copie
silencieuse. Si source et cible sont sur des volumes différents, Cortex refuse
le fallback copie : fermer tous les clients, déplacer le dossier manuellement,
ou configurer temporairement `chroma_path` sur le volume source. Si l'ancien et
le nouvel index existent simultanément, Cortex refuse de choisir ou de les
fusionner. Le fingerprint est contenu dans le dossier déplacé ; le write lock
utilise le data home par défaut, tandis qu'une surcharge explicite existante
reste strictement respectée. Pour rollback, fermer les clients et redéplacer le
dossier dans l'autre sens.

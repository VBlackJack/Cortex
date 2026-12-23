# Installation

**Français** | [English](../en/setup.md)

[Retour au sommaire](index.md)

## Prérequis

| Outil | Version minimale |
|---|---|
| Runtime | Exécutable Cortex autonome, ou Python 3.11 à 3.13 |
| Client | Claude Desktop/Code, Codex, Gemini, Antigravity, LM Studio, Cursor, Windsurf ou VS Code |
| Espace disque | ~500 Mo (modèle + index) |

L'utilisateur final installe Cortex avec `Cortex-Setup.exe` sous Windows (voir
l'[installation Windows](installation-windows.md)) ou avec une archive autonome
sur toute plateforme (voir la [distribution autonome](distribution.md)). Le
chemin pip éditable ci-dessous sert à développer Cortex depuis les sources ; ce
n'est pas l'installation prise en charge pour l'utilisateur final.

## Installation de développement depuis un clone

```powershell
# Depuis le dossier ou vous avez clone Cortex
python -m pip install -e .
cortex setup
```

`cortex setup` initialise `%APPDATA%\Cortex\config.toml` sans écraser une
configuration existante, enregistre les clients MCP puis construit l'index.
Redémarrer les clients enregistrés après la configuration.

## Installation comme outil utilisateur

Pour vérifier une installation éditable et contrôler la configuration des
clients :

```powershell
python -m pip install -e .
cortex doctor
```

`sync.bat` sert au développement depuis un clone des sources et indexe le
dossier section par section sans les documents Confluence ; `cortex sync` couvre
les deux. Pour une installation verrouillée par hash (chaînes identiques à
l'octet près), voir [Installation reproductible](install-reproductible.md).

### Setup en une commande

Une fois le paquet installé, `cortex setup` enchaîne les trois étapes en un seul
appel : initialisation de la config, enregistrement des clients MCP, puis
construction de l'index. Un échec d'indexation différé n'annule pas
l'enregistrement des clients.

```powershell
# Config + index + enregistrement de tous les clients detectes
cortex setup

# Non-interactif (aucune question ; --kb-path ou CORTEX_KB_PATH cree la config)
cortex setup --yes --kb-path "D:\Documents"

# Sauter la construction de l'index (utile sur poste a RAM contrainte)
cortex setup --no-index

# Reinitialiser config + index genere, puis setup. La reinitialisation ne garde
# pas le dossier actuel : le redonner
cortex setup --reset --yes --kb-path "D:\Documents"

# Cibler des clients precis
cortex setup --clients claude-desktop,codex
```

Une réinitialisation ne supprime jamais vos documents. Ce qu'elle conserve
d'autre : [Réinstallation et remise à zéro](installation-windows.md#réinstallation-et-remise-à-zéro).

Le setup demande d'abord le dossier, puis les clients, puis s'il faut construire
l'index. Le dossier doit exister ; le setup enregistre son chemin complet. Un lecteur entier ou le profil utilisateur
entier demandent une confirmation (`--yes` se contente d'avertir). Une nouvelle
configuration indexe le dossier entier, quel que soit le nom des sous-dossiers.
Quand une configuration existe déjà, `--kb-path` n'est pas appliqué : le setup
indique le dossier réellement utilisé et comment le changer. Il avertit aussi
quand `CORTEX_KB_PATH` diffère de ce dossier, car la variable l'emporte pour tout
programme qui la voit. Un fichier valide qui ne nomme aucun dossier reçoit celui
qui est donné. Si le fichier est illisible, `setup --kb-path` s'arrête avec les
commandes de réparation (sortie 1) ; sans `--kb-path`, il connecte les outils d'IA
et se termine par `[WARN]`.

Avant d'indexer, le setup affiche le nombre de documents Markdown et PDF trouvés.
Un dossier vide est un succès : ajouter des documents, puis lancer `cortex sync`.
Les fichiers illisibles sont comptés et les cinq premiers nommés ; un index qui
n'a pas pu être construit se termine par `[FAIL]` et le code de sortie 1. Un
modèle pas encore disponible ou un index verrouillé ne font que différer
l'indexation.

`--clients` accepte `all` (défaut), `none`, `registered` (seulement les clients
qui ont déjà une entrée Cortex), ou une liste de noms. La construction de
l'index se fait en un seul process (pic RAM supérieur à `sync.bat` section par
section) ; `--no-index` permet de lancer `sync.bat` séparément ensuite.

Avec `all`, `registered` ou sans liste, un fichier client illisible, ou une
entrée Claude Code différente, est signalé `SKIP` avec la commande à lancer après
réparation, et les autres clients sont enregistrés. Avec des noms explicites, un
seul fichier illisible annule l'opération avant toute écriture. `cortex register`
sans clients nommés saute un client trop lent ou impossible à écrire, et ne laisse
aucune sauvegarde.

### Sources d'ingestion optionnelles

`cortex setup` configure le dossier documentaire choisi et les clients MCP. Il
ne crée pas de liste blanche Confluence, ne stocke pas de PAT et n'enregistre
pas de tâche dans le Planificateur de tâches Windows. Sous Windows, Companion
guide la création de la liste blanche depuis `Mes sources`. Ces surfaces
détenues par l'opérateur se configurent séparément :

- [Planification de l'ingestion](ingestion-scheduling.md) pour la cadence, les
  reprises, la santé et la racine de données d'ingestion.
- [Writer Confluence](writer-confluence.md) pour la liste blanche d'espaces,
  l'entrée Credential Manager et la console de conversion.

Quand cette commande tourne depuis l'exécutable autonome, elle enregistre cet
exécutable avec `serve` comme argument MCP. Depuis une installation pip ou les
sources, elle conserve l'entrée Python avec `server.py`.

L'installeur transmet `CORTEX_INDEX_MODE=whole` lors de la création d'une
nouvelle configuration. Le mode avancé utilise `CORTEX_INDEX_MODE=sections` et
`CORTEX_INDEX_SECTIONS=knowledge,projects,notes` ; Cortex crée alors ces
sous-dossiers. Ces variables d'onboarding ne remplacent jamais un choix déjà
persisté dans `config.toml`.

## Connecter Claude, Codex et Gemini

`setup_config.py` détecte les clients installés, affiche un récapitulatif puis
enregistre le serveur MCP `cortex`. Chaque fichier modifié reçoit une
sauvegarde horodatée et est remplacé atomiquement ; les autres réglages et
serveurs MCP sont conservés, de même que les clés ajoutées à l'entrée Cortex
(`env`, `timeout`, `disabled`...). L'entrée Codex reçoit
`startup_timeout_sec = 60` quand elle n'a pas de valeur propre. Un fichier TOML
avec une marque d'ordre des octets est accepté.

Un fichier de réglages JSON qui contient des commentaires n'est jamais modifié.
VS Code et Gemini sont lus avec leurs commentaires : `cortex register` affiche
l'entrée à ajouter à la main ou, quand une entrée `cortex` existe déjà, les
valeurs `command` et `args` à remplacer. Pour un autre outil, `cortex register`
et `cortex check` signalent que le fichier n'est pas un JSON valide, car cet
outil ne peut pas le lire non plus. `cortex unregister` demande de retirer
l'entrée à la main. `cortex unregister` retire directement l'entrée de Claude Code et
signale tout échec autre que "introuvable" ; chez Codex, il retire aussi les
sous-tables `[mcp_servers.cortex.*]`.

| Client | Configuration utilisateur | Entrée Cortex |
|---|---|---|
| Claude Desktop | `%APPDATA%\Claude\claude_desktop_config.json` | `mcpServers.cortex` |
| Claude Code | Gérée par `claude mcp add --scope user` | jamais écrite directement par Cortex |
| Codex CLI et extension IDE | `~/.codex/config.toml` | `[mcp_servers.cortex]` |
| Gemini CLI et Gemini Code Assist (mode agent VS Code) | `~/.gemini/settings.json` | `mcpServers.cortex` |
| Antigravity | `~/.gemini/config/mcp_config.json` | `mcpServers.cortex` |
| LM Studio | `~/.lmstudio/mcp.json` | `mcpServers.cortex` |
| Cursor | `%USERPROFILE%\.cursor\mcp.json` | `mcpServers.cortex` |
| Windsurf | `%USERPROFILE%\.codeium\windsurf\mcp_config.json` | `mcpServers.cortex` |
| VS Code | `%APPDATA%\Code\User\mcp.json` | `servers.cortex` (avec `type: stdio`) |

L'enregistrement se fait au scope user pour les neuf clients. Antigravity,
LM Studio, Cursor et Windsurf utilisent la même clé `mcpServers` que Claude ;
VS Code utilise la clé `servers` avec un champ `type: stdio` (format MCP natif
de VS Code). Antigravity est détecté par son répertoire de profil actif
(`~/.gemini/antigravity`) : une installation Gemini CLI seule n'est jamais
enregistrée comme Antigravity.

Ces emplacements et formats suivent les documentations officielles de
[Claude Code](https://docs.anthropic.com/en/docs/claude-code/mcp),
[Codex](https://developers.openai.com/codex/mcp/),
[Gemini CLI](https://google-gemini.github.io/gemini-cli/docs/tools/mcp-server.html)
et [Gemini Code Assist](https://docs.cloud.google.com/gemini/docs/codeassist/use-agentic-chat-pair-programmer).

```powershell
# Tous les clients detectes (comportement par defaut)
python setup_config.py

# Toutes les cibles connues ; les clients absents sont signales SKIP
python setup_config.py --clients all

# Selection explicite
python setup_config.py --clients claude-desktop,codex,gemini

# Seulement les clients qui ont deja une entree Cortex
cortex register --clients registered

# Validation sans ecriture : entree, commande serveur et arguments
python setup_config.py --check --clients all

# Non-interactif (aucune question) : enregistre les clients detectes
python setup_config.py --yes --clients all

# Enregistrement lisible par une machine depuis un binaire installe (utilise par Companion)
cortex register --yes --clients all --json
```

`cortex init`, `cortex register`, `cortex unregister` et `cortex check`
n'acceptent chacune que leurs propres options (`--help` les liste) ; une option
d'une autre commande est refusée avec le code de sortie 6.
`python setup_config.py` garde toutes les options. `cortex init` demande le
dossier : sans terminal, il lui faut `CORTEX_KB_PATH` ; un dossier qui n'existe
pas est refusé et rien n'est écrit. Sous Windows, les fichiers des clients dans
le profil utilisateur sont cherchés d'abord sous `USERPROFILE`, puis sous
`HOME`.

Dans Cortex Companion, ouvrez `Réglages` > `Outils d'IA` et cliquez sur
`Vérifier` (ou `Vérifier de nouveau`) pour voir quelles applications sont
connectées. Si `Connecter mes outils d'IA` est affiché, cliquez dessus.

Le mode `--yes` ne pose aucune question : il n'invite jamais à saisir un chemin
(`--init --yes` exige alors `CORTEX_KB_PATH`) et ne déplace jamais un index
existant (la migration reste explicite via `--migrate-data`).

Chaque client lance son propre processus serveur : `cortex serve` pour une
installation autonome, ou `python server.py` pour une installation depuis les
sources ou pip. Les lectures simultanées sont sûres. Toutes les écritures sur
l'index sont sérialisées entre processus par le write lock Cortex déjà testé en
conditions multi-processus (voir [Sécurité](security.md)).

## Validation post-installation

```powershell
python setup_config.py --check
```

Vérifie : dépendances runtime, configuration utilisateur, emplacement d'index
unique ou migration requise, présence de l'entrée `cortex` pour chaque client
sélectionné, commande serveur et arguments enregistrés. La sortie est qualifiée
par client avec `[OK]`, `[SKIP not installed]` ou `[FAIL]`.

Pour un diagnostic support complet, lancer ensuite le
[doctor](user-guide.md#cortex-doctor). `cortex doctor` commence par les
problèmes et les avertissements, chacun avec ce qu'il faut taper ou faire.
`cortex doctor --all` ajoute la liste complète des contrôles, dont les
connexions aux comptes, qui ne se vérifient qu'à la main.

## Tests

```powershell
python -m pytest tests/ -v
```

Les tests unitaires (`tests/test_chunker.py`) tournent toujours. Les tests
d'intégration (`tests/test_search.py`) sont automatiquement ignorés si le
`chroma_path` résolu n'existe pas encore.

### Barrière qualité locale

```powershell
python -m pip install -e ".[dev]"
python -m pre_commit run --all-files
```

Chaque commit passe Ruff, mypy en mode strict et la suite pytest complète. La CI
rejoue ces mêmes hooks, sans configuration qualité parallèle.

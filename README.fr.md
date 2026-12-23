# Cortex - RAG MCP pour base de connaissance

**Français** | [English](README.md)

Cortex est un serveur MCP (Model Context Protocol) qui expose une recherche
sémantique sur une base de connaissance locale. Il permet à Claude, Codex et
Gemini de retrouver le bon passage dans vos documents sans consommer inutilement
leur fenêtre de contexte. La recherche est hybride bilingue par défaut
(combinant sens sémantique et correspondance lexicale exacte), en français comme en anglais. Cortex traite et indexe la base en local
sans envoyer son contenu ; le client MCP peut toutefois transmettre au modèle
les passages qu'il a demandés, selon sa propre politique.
Le writer Confluence optionnel ne télécharge que les espaces explicitement
autorisés ; le Markdown généré, l'index vectoriel et l'index lexical restent
locaux.

Companion propose un accueil guidé, un historique des opérations, **Mes sources**
(documents locaux et pages ou espaces Confluence, ajoutés depuis un seul lien) et
une action unique `Mettre à jour mes documents` ; la collecte Confluence est
suivie de l'indexation. La recherche utilise le mode hybride bilingue (vectoriel
+ FTS5 lexical RRF) par défaut en CLI, en MCP et via le démon partagé ; les
clients peuvent choisir explicitement `vector` ou `rerank`. Utiliser l'installeur
combiné pour garder Cortex et Companion compatibles. Voir les
[contrats Confluence](docs/fr/writer-confluence.md) et les
[notes de version](docs/fr/notes-de-version.md) pour les changements de chaque
version.

## Installation

### Windows, sans Python (recommandé)

La voie la plus simple : un seul installeur pour Cortex, Cortex Companion, le
convertisseur Confluence console et les modèles hors ligne. Aucun Python ni
runtime .NET n'est à installer séparément.

1. Télécharger `Cortex-Setup.exe` et `SHA256SUMS` depuis la
   [dernière release](https://github.com/VBlackJack/Cortex/releases/latest).
2. Vérifier l'installeur non signé avant de le lancer. Dans PowerShell, exécuter
   `Get-FileHash "$HOME\Downloads\Cortex-Setup.exe" -Algorithm SHA256` (changer
   le dossier si le fichier est ailleurs). Ouvrir `SHA256SUMS` avec le Bloc-notes
   et trouver la ligne qui se termine par `Cortex-Setup.exe`. Les deux codes
   doivent être identiques ; majuscules ou minuscules, cela ne compte pas.
3. Double-cliquer seulement après cette vérification. Si SmartScreen affiche
   encore un avertissement, choisir `Informations complémentaires`, puis
   `Exécuter quand même`.
4. Choisir le dossier de vos documents, laisser
   `Personnaliser les options avancées (sections, mode de démarrage)` décoché,
   garder les autres pages telles quelles et terminer. Tout le dossier sera
   cherché. Cortex Companion s'ouvre. Rien n'est encore indexé.

Détails, mode silencieux et réinstallation : [Installation Windows](docs/fr/installation-windows.md).

### Archives autonomes (Windows x64, macOS Apple Silicon, Linux x64)

Chaque release fournit aussi une archive ZIP par plateforme. Elle se décompresse
dans un dossier `cortex/` qui contient l'exécutable `cortex` ou `cortex.exe`
(serveur MCP + CLI, sans Python), son runtime et les licences de toutes les
dépendances embarquées ; ce dossier se garde entier. Voir
[Distribution autonome](docs/fr/distribution.md).

### Depuis PyPI (Python, avancé)

```powershell
py -m pip install --upgrade cortex-local-rag
cortex setup
```

Cette voie installe la CLI et le serveur MCP, mais pas Cortex Companion. Le
modèle est téléchargé lors de sa première utilisation si son cache est vide.

### Depuis les sources (développement)

```powershell
py -m pip install -e .
cortex setup
```

`sync.bat` et l'installation éditable (`py -m pip install -e .`) sont le
chemin de développement d'un clone des sources, pas une installation prise en
charge pour l'utilisateur final. Pour utiliser Cortex sur un poste, installer
plutôt `Cortex-Setup.exe` ou une archive autonome. Détails :
[Installation](docs/fr/setup.md).

## Premiers pas

Dans Cortex Companion :

1. **Choisissez le dossier.** L'installeur l'a déjà demandé. Pour le changer :
   ouvrez `Réglages`, sous `Dossier de documents` cliquez sur `Parcourir`, choisissez
   un autre dossier, puis cliquez sur `Enregistrer le dossier`.
2. **Mettez à jour les documents.** Cliquez sur `Mettre à jour mes documents`
   depuis `Accueil` (ou ouvrez `Synchronisation` et cliquez sur
   `Mettre à jour mes documents`).
3. **Connectez les outils d'IA.** L'installeur a déjà connecté ceux qu'il a
   trouvés. Pour vérifier : ouvrez `Réglages`, trouvez `Outils d'IA`, cliquez sur
   `Vérifier` (ou `Vérifier de nouveau`). Si `Connecter mes outils d'IA` est
   affiché, cliquez dessus. S'il n'est pas affiché, il n'y a rien à connecter, ou
   le message dit quoi faire. Fermez ensuite vos outils d'IA et rouvrez-les.

Sans Companion, `cortex setup` fait les trois étapes d'un coup.

## Garder les documents à jour

- **Avec Companion :** ouvrez `Planification`, puis cliquez sur
  `Activer la mise à jour automatique`.
- **Sans Companion :** lancez `cortex sync` dans une tâche planifiée.

## Mise à jour de Cortex

Lancez le `Cortex-Setup.exe` plus récent sur votre installation : vos réglages,
votre index et vos documents restent. La première mise à jour des documents peut
ensuite tout relire, et la recherche continue de fonctionner pendant ce temps :
voir [Mise à jour](docs/fr/installation-windows.md#mise-à-jour).

## En cas de problème

- [J'ai installé un outil d'IA après Cortex](docs/fr/faq.md#connect-ai-tool)
- [Mes documents sont-ils à jour ?](docs/fr/faq.md#up-to-date)
- [Ma mise à jour a échoué](docs/fr/faq.md#update-failed)
- [La recherche ne trouve rien](docs/fr/faq.md#nothing-found)

## Fonctionnement en bref

```
Dossier de documents (.md, .pdf)   Writer Confluence optionnel (REST)
      |                                      |
      |                              generation Markdown courante
      +------------------+-------------------+
                         |
                         v
  cortex sync           <- Decoupe, hash, vectorise, met a jour FTS5
                         |
                         v
  %LOCALAPPDATA%\Cortex\  <- ChromaDB + lexical.db
      |
      v
  cortex serve          <- Serveur MCP (FastMCP)
      |
      v
  Clients MCP           <- Claude / Codex / Gemini / Antigravity / LM Studio / Cursor / Windsurf / VS Code
```

Le modèle d'embedding est le multilingue ONNX
`paraphrase-multilingual-MiniLM-L12-v2`. L'installeur Windows l'embarque ; une
installation depuis les sources ou un binaire autonome le télécharge si son
cache local est vide.

## Deux modes d'indexation

- **Tout le dossier** (défaut) : tout ce que vous placez dans le dossier
  choisi, à la racine ou dans n'importe quel sous-dossier, devient cherchable.
  Rien à configurer.
- **Sections** (avancé) : limite l'indexation à des sous-dossiers nommés que
  vous pouvez chercher séparément (défauts `knowledge`, `projects`, `notes`).

Ces modes gouvernent le dossier de documents choisi par l'utilisateur. Les
documents d'ingestion générés sont indexés séparément depuis la génération
publiée courante avec `source_kind=doc` et la section `sources`.

Détails : [Configuration](docs/fr/configuration.md).

## Commande `cortex`

Le paquet installé expose une commande unique :

| Sous-commande | Rôle |
|---|---|
| `cortex setup` | Choisit le dossier de documents, connecte les outils d'IA et construit l'index (`--kb-path`, `--clients`, `--yes`, `--no-index`, `--reset`). |
| `cortex status` | Dit si l'index est à jour et ce qui a changé (`--json` ; n'écrit rien). |
| `cortex sync` | Met l'index à jour avec les documents nouveaux, modifiés et supprimés. |
| `cortex search` | Recherche dans les documents depuis la console. |
| `cortex sections` | Liste, ajoute ou retire les dossiers dans lesquels la recherche porte. |
| `cortex config` | Affiche ou modifie les réglages ; avec `--json`, le contrat atomique utilisé par Companion. |
| `cortex register` / `cortex unregister` | Connecte Cortex aux outils d'IA, ou le déconnecte. |
| `cortex confluence` | Enregistre le jeton d'accès Confluence et sa date d'expiration, ou télécharge les pages choisies. |
| `cortex profile` | Vérifie, exporte ou applique des réglages d'équipe (sans secret). |
| `cortex doctor` | Vérifie l'installation et dit comment la réparer (lecture seule). |
| `cortex check` | Vérifie que les outils d'IA sont connectés à cette installation. |
| `cortex purge` | Supprime ce que Cortex reconnaît comme sien sur ce poste, jamais vos documents, après confirmation (`--dry-run` montre le plan). |
| `cortex serve` | Lance le serveur que les outils d'IA démarrent d'eux-mêmes. |
| `cortex daemon` | Lance, inspecte ou arrête le service partagé utilisé quand `[server] mode = "shared"` (défaut de la configuration `per-client` ; l'installeur Windows choisit `shared`). |
| `cortex ingestion` | Affiche l'état du téléchargement Confluence. |
| `cortex bundle` | Décrit ou vérifie une archive chiffrée. |
| `cortex stats` | Affiche les chiffres d'usage locaux (`--days`, `--all`, `--json`, `--reset`). |
| `cortex init` | Crée seulement le fichier de réglages. |

`cortex --help` décrit chaque sous-commande et `cortex <commande> --help` décrit
ses options. Une installation sans invite se scripte ainsi :

```powershell
cortex setup --yes --kb-path "D:\Documents\Connaissances"
```

## Outils MCP exposés

| Outil | Description |
|---|---|
| `cortex_search` | Recherche hybride bilingue (vectoriel + lexical RRF) par défaut ; `retrieval_mode` facultatif (`hybrid`, `vector`, `rerank`). Paramètres : `query`, `section`, `top_k` (1-10), filtres source/auteur et plages de dates de création/mise à jour. |
| `cortex_read` | Lit un document indexé, ou sa suite, partie par partie. Paramètres : `path`, `part`, `source_kind`, `max_chars`. |
| `cortex_sync` | Déclenche un sync incrémental du dossier choisi et, sur un sync complet, de la génération documentaire courante. |
| `cortex_list_sections` | Liste les sections incluses et les dossiers "out of policy". |
| `cortex_freshness` | Résumé en lecture seule de la fraîcheur du vault et de l'ingestion. Paramètres : `section` (optionnel), `include_entries` (`false` par défaut). |

## Documentation

- [Sommaire](docs/fr/index.md)
- [Installation Windows](docs/fr/installation-windows.md) : installateur unique
  Cortex + Companion + convertisseur Confluence + modèles, choix du corpus,
  mode silencieux, réinstallation.
- [Distribution autonome](docs/fr/distribution.md) : archives par plateforme et builds reproductibles.
- [Installation depuis les sources](docs/fr/setup.md) : prérequis, clients MCP.
- [Guide d'utilisation](docs/fr/user-guide.md) : commandes, mises à jour,
  recherche, outils, doctor, logs.
- [FAQ](docs/fr/faq.md) : outils d'IA, mises à jour en échec, recherche,
  données locales.
- [Notes de version](docs/fr/notes-de-version.md) : changements visibles par
  version et avis sur l'historique publié.
- [Journal technique](CHANGELOG.md) : détail complet des changements par version.
- [Configuration](docs/fr/configuration.md) : `config.toml`, modes d'indexation,
  sections, data home, migration.
- [Planification de l'ingestion](docs/fr/ingestion-scheduling.md) : santé des
  sources, rattrapage, reprises et Planificateur de tâches.
- [Migration metadata v2](docs/fr/metadata-v2-migration.md) : métadonnées de
  recherche structurées, sauvegarde, migration et restauration.
- [Writer Confluence](docs/fr/writer-confluence.md) : ingestion REST sur liste
  blanche, Windows Credential Manager, conversion et générations atomiques.
- [Installation reproductible](docs/fr/install-reproductible.md) :
  `requirements.lock`, `--require-hashes`, régénération du verrou.
- [Spécification publique](docs/fr/spec.md) : surface MCP, contrats de l'index,
  données, distribution et limites.
- [Architecture](docs/fr/architecture.md) : bout en bout et choix techniques.
- [Sécurité](docs/fr/security.md) : runtime local, télémétrie off,
  single-writer.

## Prérequis

| Voie | Prérequis |
|---|---|
| Installeur Windows | Aucun Python ni runtime .NET séparé. ~500 Mo d'espace minimum (applications, modèle + index). |
| Archive autonome | Aucun Python. ~500 Mo d'espace (modèle + index). |
| Depuis les sources | Python 3.11 à 3.13. ~500 Mo d'espace. |
| Client | Claude Desktop/Code, Codex, Gemini, Antigravity, LM Studio, Cursor, Windsurf ou VS Code (support MCP). |

## Licence

Apache 2.0. Voir [LICENSE](LICENSE).

## Validation de la recherche

Le contrat `cortex search --json`, le corpus FR/EN, les mesures de performance et la validation des deux SHA sont décrits dans [le guide de validation](docs/fr/validation-recherche.md).

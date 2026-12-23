# Dossier de sécurité entreprise

**Français** | [English](../en/enterprise-security-brief.md)

[Retour au sommaire](index.md)

Ce document synthétise l'architecture de sécurité, les frontières de données et
les contrôles opérationnels de **Cortex** et **Cortex Companion** pour une
revue RSSI et gouvernance IA en entreprise.

## 1. Architecture et matrice des flux de données

Cortex s'exécute uniquement sur le poste du collaborateur en tant que serveur
MCP local par utilisateur (`cortex serve`, et un service partagé par utilisateur, `cortex daemon`, qui est
le choix par défaut de l'installeur Windows ; pour l'éviter, choisir un serveur par
outil d'IA dans l'assistant, ou `/SERVERMODE=per-client`). Il n'utilise ni base centrale partagée, ni télémétrie, ni
port réseau en écoute.

| Flux | Protocole / Support | Source | Destination | Remarques |
|---|---|---|---|---|
| Indexation Markdown locale et recherche | E/S disque locales + ONNX CPU | `kb_path` / `[section_roots]` | `%LOCALAPPDATA%\Cortex` | Aucun flux réseau sortant. |
| Ingestion Confluence incrémentale (optionnelle) | HTTPS + `Authorization: Bearer` | Poste (`cortex confluence sync`) | `base_url` configurée + espaces autorisés uniquement | `http://` distant refusé ; redirections hors origine bloquées. |
| Poids du modèle (installeur Windows) | Fichiers locaux dans `%LOCALAPPDATA%\Cortex\models` | Lot local vérifié par SHA-256 | Runtime ONNX local | Fonctionne hors ligne : Cortex pose lui-même `HF_HUB_OFFLINE=1` une fois le lot vérifié, il n'y a rien à régler. Une installation depuis les sources télécharge depuis Hugging Face si le cache est vide. |
| Appels MCP du client | `stdio` ou tube nommé DACL (`\\.\pipe\cortex-<SID>-v1`) / socket Unix `0600` | Client MCP (Claude, Gemini, Codex, VS Code, etc.) | `cortex serve` / `cortex daemon` local | Le client MCP transmet ensuite les extraits demandés à son LLM selon la politique IA de l'entreprise. |
| Vérification des mises à jour par Companion (optionnelle) | HTTPS | Cortex Companion | `api.github.com` | Uniquement quand l'utilisateur clique sur `Vérifier les mises à jour`. Aucune installation automatique. |
| Télémétrie ChromaDB / PostHog | Désactivée | `chroma_client.py` | Aucune | `Settings(anonymized_telemetry=False)` imposé par le code et vérifié par test. |

## 2. Identité, droits d'accès et gestion des secrets

- **Héritage natif des ACL** : Cortex ne repose sur aucun compte de service
  partagé qui agrégerait les droits de plusieurs équipes. Chaque collaborateur
  n'indexe et n'interroge que les espaces Confluence et dossiers locaux lisibles
  avec son propre compte.
- **Coffre système uniquement** : les Personal Access Tokens (PAT) Confluence
  sont stockés dans le Gestionnaire d'identifiants génériques Windows de
  l'utilisateur courant (`CredWriteW` / `CredReadW` / `CredDeleteW`). Aucun
  secret n'apparaît dans `config.toml`, `confluence.toml`, les arguments CLI,
  les journaux ou les variables d'environnement.
- **Expiration et révocation** : `auth_expires_at` est contrôlé avant chaque
  tentative planifiée (échec fermé si expiré). Une révocation côté serveur bloque
  immédiatement les prochains appels REST ; les instantanés Markdown déjà
  synchronisés restent sur le poste jusqu'à la synchronisation suivante, l'oubli
  de rétention ou un `cortex purge`.

## 3. Défense contre l'injection indirecte de prompt

Les pages Confluence et notes d'équipe indexées sont traitées comme des données
non fiables :

- `cortex_search` et `cortex_read` répondent en texte simple. Le texte des documents
  est placé entre des balises `<cortex_document_excerpt>`, et la réponse dit que ce
  sont des données, jamais des instructions.
- Les tentatives d'évasion de balise (`</cortex_document_excerpt>` quelle que
  soit la casse ou les espaces internes), les caractères de contrôle C0 et C1, les
  contrôles bidirectionnels et les caractères de tag Unicode sont neutralisés. Les
  balises ne portent aucun attribut et les réponses ne construisent aucun lien
  Markdown : l'adresse d'une page n'est affichée que si c'est une adresse http ou
  https sûre.
- Détails techniques : [Sécurité](security.md).

## 4. Protection au repos, journalisation et offboarding vérifiable

- **Prérequis au repos** : les index SQLite/Chroma, l'index lexical `lexical.db`
  et les générations Markdown Confluence sont stockés en clair sur le disque
  local et s'appuient sur le chiffrement complet du disque (BitLocker).
- **Journaux sans contenu sensible** : `%LOCALAPPDATA%\Cortex\logs\cortex.log`
  ne journalise que les chemins, statuts, types d'erreurs et compteurs ; jamais
  le texte des documents ni de secret.
- **Métriques d'adoption locales sans PII (`cortex stats --json`)** :
  `%LOCALAPPDATA%\Cortex\metrics\usage.jsonl` enregistre uniquement horodatages,
  surface, mode, latence, indicateurs de réponse vide ou dégradée et compteurs
  numériques. Aucune requête, aucun chemin de fichier ni identifiant utilisateur
  n'est stocké ou restitué dans le rapport JSON (désactivable par
  `CORTEX_METRICS_DISABLED=1` et effaçable par `cortex stats --reset --yes` ou
  `cortex purge`).
- **Offboarding vérifiable (`cortex purge`)** :
  - `cortex purge --dry-run` liste toutes les cibles détectées (données, index
    personnalisés, config, identifiants) sans rien modifier.
  - `cortex purge --yes --json` arrête proprement le démon partagé, contrôle les
    verrous actifs en échec fermé (`EXIT_LOCKED = 2`), supprime les index,
    journaux, captures Confluence, PAT Windows et fichiers de réglages que Cortex reconnaît comme siens
    (tout en préservant `kb_path`, `[section_roots]`, et par défaut `models/`
    sauf `--include-models`), puis émet un rapport JSON avec `verified_clean`.
  - Sans `--yes`, `cortex purge` liste ce qu'il supprimerait et garderait, puis
    demande une confirmation ; avec `--json`, il refuse. Dans ses propres
    dossiers et dans ceux que les réglages nomment, seuls les fichiers que
    Cortex reconnaît sont supprimés ; les autres sont gardés et listés. Quelques
    dossiers techniques où seuls Cortex et ses bibliothèques écrivent partent en
    entier (caches de modèles et téléchargements inachevés). Un emplacement
    injoignable est listé dans `failed_paths` et l'exécution sort avec `1`. Un
    dossier de données qui contient un dossier de documents est gardé en entier,
    avec les réglages.
  - L'état de Cortex Companion et les tâches planifiées Windows associées sont
    supprimés séparément via `CortexCompanion.exe --uninstall-cleanup`.

## 5. Chaîne logicielle, contrôles CI et alignement réglementaire

- **Dépendances verrouillées par SHA-256** : `requirements.lock`,
  `requirements-dev.lock` et `requirements-model.lock` épinglent chaque paquet
  transitif par empreinte SHA-256 (`--require-hashes`), en miroir des verrous
  NuGet (`packages.lock.json` et `--locked-mode`) dans Cortex Companion.
- **Audit de vulnérabilités en continu** : `pip_audit` sur les trois arbres
  Python et `dotnet list package --vulnerable --include-transitive` + audit
  NuGet hebdomadaire en CI. Neuf avis que Cortex n'atteint pas restent
  ignorés explicitement (serveur HTTP ChromaDB, `orjson` et `ImageMath` de
  Pillow), avec des tests liés aux versions épinglées ; voir
  [Vulnérabilités ignorées](security.md#vulnérabilités-ignorées).
- **Positionnement réglementaire** :
  - **Hygiène ANSSI / NIS2** : moindre privilège par jeton personnel et liste
    blanche, frontière TLS stricte sans redirection hors origine, zéro télémétrie,
    effacement vérifiable sur le poste (`cortex purge`).
  - **EU AI Act (transparence et supervision humaine)** : utilisation d'un
    modèle local d'embeddings et de reranking uniquement pour le repérage
    documentaire (`paraphrase-multilingual-MiniLM-L12-v2`) ; chaque extrait
    restitué porte son titre et son chemin, sa date quand elle est connue, et un
    avertissement quand le fichier a changé depuis la dernière mise à jour, avec un
    cadrage de contenu non fiable soumis à la revue de l'utilisateur via son
    assistant.

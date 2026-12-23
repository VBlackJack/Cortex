# Sécurité

**Français** | [English](../en/security.md)

[Retour au sommaire](index.md)

## Runtime local et accès réseau bornés

Tous les clients Chroma sont construits avec
`Settings(anonymized_telemetry=False)` : aucune télémétrie Chroma/PostHog n'est
émise. Cortex n'envoie pas le contenu de la base pendant l'indexation ou la
recherche. Le writer Confluence optionnel effectue uniquement des lectures HTTPS
authentifiées vers l'origine configurée et la liste blanche explicite d'espaces.
L'installeur Windows vérifié embarque les modèles et fonctionne hors ligne ; une
installation depuis les sources ou un binaire autonome peut joindre Hugging
Face si un modèle manque dans le cache local. Les clients MCP restent des
produits distincts : selon leur politique, ils peuvent transmettre au modèle
les résultats d'outils qu'ils ont demandés.

## Frontière du credential Confluence

Le PAT Confluence est saisi par `getpass` et stocké comme credential Windows
générique pour le compte de tâche courant. Il n'est jamais accepté comme
argument CLI, variable d'environnement ou valeur TOML. Les wrappers de secret
rédactent leurs représentations texte et les logs ne contiennent que les noms
de cible et les types d'erreur.

Cortex contrôle `auth_expires_at` avant une tentative planifiée. Un credential
expiré ou illisible empêche la publication et préserve la génération
précédente. La révocation distante reste un contrat du serveur Confluence :
Cortex observe le rejet lors de la prochaine requête authentifiée et ne garde
pas de second cache du token.

## Transport du PAT Confluence

Le PAT voyage en en-tête `Authorization: Bearer` sur chaque requête, donc deux
règles encadrent le transport.

`base_url` doit être en `https`. Une origine `http` distante est refusée à la
validation de la configuration, du côté Cortex comme du côté Companion, parce
qu'elle publierait le jeton en clair sur le réseau. Les hôtes de bouclage
(`localhost`, `127.0.0.1`, `::1`) restent acceptés en `http` : aucun paquet ne
quitte la machine.

Aucune redirection HTTP ne sort de l'origine choisie. L'opener urllib par défaut
rejoue tous les en-têtes de requête, `Authorization` compris, vers l'hôte nommé
par une redirection, quel qu'il soit. Le transport Cortex résout donc lui-même
les redirections : il compare l'origine de chaque saut à celle de la requête
initiale, refuse le saut si elle diffère, et borne le nombre de sauts. Une
instance Confluence compromise ou un intermédiaire ne peuvent pas faire suivre
le jeton vers une origine tierce.

## Vulnérabilités ignorées

L'audit CI et le contrôle de release ignorent explicitement neuf avis. Cette
section est le seul endroit qui les liste.

| Paquet | Avis | Code concerné |
|---|---|---|
| `chromadb` 1.5.7 | `PYSEC-2026-311` (CVE-2026-45829), `CVE-2026-45830`, `CVE-2026-45831`, `CVE-2026-45833` | Serveur HTTP, couche tenant, fournisseur d'autorisation |
| `orjson` 3.13.0 | `PYSEC-2026-4403`, `PYSEC-2026-4404`, `PYSEC-2026-4405`, `PYSEC-2026-4406` | Lecture JSON (4403, 4405) et écriture JSON (4404, 4406) |
| `pillow` 13.0.0 | `CVE-2026-137940` (GHSA-rr9w-vmjp-9cg9) | Division entière et modulo de `ImageMath` |

Cortex ouvre ChromaDB dans son propre processus. Il impose explicitement
l'implémentation embarquée et ne lit pas les fichiers `.env` : ni une variable
d'environnement ni un fichier oublié ne peuvent transformer le client en client
HTTP. Il ne lance jamais le serveur HTTP ChromaDB ni son API REST, et charge un
modèle ONNX figé localement via fastembed, sans jamais passer par
`trust_remote_code`.

`orjson` ne peut pas être retiré : ChromaDB l'exige et l'importe à son
chargement. ChromaDB ne l'appelle que depuis son client et son serveur HTTP, et
un test exécute les opérations embarquées avec un substitut compteur qui
n'enregistre aucun appel. Dans le seul environnement de développement, mypy
l'utilise aussi pour les fichiers de cache qu'il écrit lui-même.

La faille de `pillow` peut faire planter le processus sur une image forgée, mais
uniquement via les opérations `ImageMath`. Ni Cortex ni aucun paquet qui exige
`pillow` n'utilise ce module, et un test vérifie les deux. C'est le seul avis
qui concerne aussi le lock de téléchargement du modèle.

Chaque évaluation ne vaut que pour la version épinglée : une nouvelle version
fait échouer les tests de politique de dépendances tant qu'elle n'est pas
réévaluée. Les raisons sont aussi consignées dans `.github/workflows/ci.yml`. Un
ignore est retiré dès qu'une version corrigée peut être verrouillée.

## Frontière de contenu non fiable (défense contre l'injection de prompt)

Les documents indexés depuis des dossiers Markdown ou des espaces Confluence
peuvent contenir du texte hostile visant à détourner les instructions de l'agent
appelant (injection indirecte). `cortex_search` et `cortex_read` séparent
explicitement les données des instructions :

- Chaque réponse est un seul texte simple. Une réponse de recherche avec des résultats
  dit que les extraits sont des données, jamais des instructions, et les descriptions
  que le serveur donne à l'outil d'IA le disent aussi. Aucune copie structurée n'est
  envoyée à côté du texte.
- Chaque résultat de recherche dit d'où vient son extrait : titre, chemin, partie à
  passer à `cortex_read`, titre de section, page et date quand ils sont connus, type
  de source quand ce n'est pas une note, adresse de la page quand elle est sûre
  (`http` ou `https`, sans espace, 500 caractères au plus), et une ligne quand le
  fichier a changé ou a disparu depuis son indexation. Une page téléchargée n'a pas
  d'avertissement à part : tous les extraits sont traités de la même façon.
- Chaque extrait, et chaque texte rendu par `cortex_read`, est encadré par des
  balises `<cortex_document_excerpt>`, avec un échappement des balises imbriquées
  insensible à la casse et aux espaces. L'échappement porte sur le texte assemblé :
  une balise coupée entre deux parties d'un document ne sort pas du cadre.
- Les métadonnées (`title`, `heading`, `url`) sont nettoyées : retours à la ligne,
  octets de contrôle C0, caractères bidirectionnels et caractères de tag Unicode sont
  retirés. Un titre est coupé à 200 caractères. Un chemin garde ses espaces, pour
  pouvoir être relu, sur une ligne ; un chemin contenant un caractère invisible ou un
  séparateur de ligne est affiché comme une chaîne entre guillemets où ces caractères
  sont échappés.
- `cortex_read` lit seulement l'index et n'ouvre aucun fichier.
- Ce cadrage opère à la restitution ; le respect final de la séparation entre
  données et instructions relève du client MCP et du modèle appelant.

## Sécurité IPC locale du démon partagé

Quand `[server] mode = "shared"` est activé dans `config.toml`, un seul
`cortex daemon` par utilisateur héberge le modèle chargé et les connexions en
lecture seule sur un canal strictement local (aucun port TCP ouvert) :

- **Windows** : tube nommé `\\.\pipe\cortex-<SID utilisateur>-v1` créé avec une
  DACL explicite limitée au seul SID de l'utilisateur courant,
  `FILE_FLAG_FIRST_PIPE_INSTANCE`, `PIPE_REJECT_REMOTE_CLIENTS` et contrôle du
  SID pair (`GetNamedPipeClientProcessId` / `GetNamedPipeServerProcessId`).
- **Linux et macOS** : socket Unix sous `$XDG_RUNTIME_DIR/cortex/` (ou
  `<data home>/run/`) avec permissions `0700` sur le dossier et `0600` sur la
  socket, après vérification que le propriétaire correspond à l'UID courant.
- **Jeton de session** : au démarrage, le démon écrit un jeton aléatoire de
  32 octets dans `<data home>\daemon\token` ; chaque relais doit présenter le
  jeton valide dans une trame d'ouverture bornée avant tout message MCP JSON-RPC.
- **Ce qu'il accepte** : une trame d'ouverture de 4096 octets au plus, puis des
  messages de 8 Mio au plus. La recherche de bureau n'accepte qu'une requête, une
  section, un nombre de résultats, un type de source et un mode de recherche.

## Offboarding vérifiable (`cortex purge`)

Pour nettoyer un poste ou lors du départ d'un collaborateur, exécuter
`cortex purge --dry-run` pour vérifier les cibles puis `cortex purge --yes`
(avec `--json` pour un rapport traçable). Sans `--yes`, `cortex purge` liste
d'abord ce qu'il supprimerait et ce qu'il garderait, puis vous demande de taper
`purge`. Quand il ne peut pas poser la question (avec `--json`, ou sans clavier),
il refuse avec le code `6` et ne supprime rien.

- Arrête proprement un éventuel démon partagé actif, ferme les fichiers journaux
  Cortex et échoue proprement (code `2`) si un verrou d'écriture, d'ingestion ou
  de mutation est tenu ; chaque dossier qui peut contenir des pages téléchargées
  est contrôlé.
- Garde le service partagé arrêté pendant la suppression. Un outil d'IA resté
  ouvert le relance ensuite et recrée le dossier de données : fermez d'abord vos
  outils d'IA. Un fichier de réglages illisible (`config.toml`, `confluence.toml`
  ou `ingestion.toml`) arrête la commande avant toute suppression (code `6`).
  Quand un outil d'IA recrée le dossier de données pendant la suppression, le
  rapport le dit : fermez cet outil, puis relancez la commande.
- Ne supprime que ce que Cortex reconnaît comme sien. Dans
  `%LOCALAPPDATA%\Cortex`, seuls les fichiers de l'index lexical (`lexical.db`,
  ses fichiers annexes et leurs copies de restauration) et le verrou d'écriture
  sont supprimés d'après leur nom. Un fichier nommé comme une copie de
  restauration part donc d'après son nom. Quelques dossiers partent en entier,
  parce que seuls Cortex et ses bibliothèques y écrivent : `models--*`, `.locks`
  et `licenses` dans un dossier de modèles, et les téléchargements inachevés
  `.pending-*`. Partout ailleurs, seuls les fichiers que Cortex reconnaît sont
  supprimés, puis les dossiers restés vides. Cela vaut pour les copies laissées
  par une restauration et, avec `--include-models`, pour `models` (gardé par
  défaut, pour préserver les installations Windows hors ligne). Cela vaut dans
  `chroma_db`, `chroma_db_rebuild`, `chroma_probe`, `ingestion`, `logs`,
  `metrics`, `daemon`, `run` et `migration-backups`, dans un dossier d'index
  personnalisé, dans une racine personnalisée des pages téléchargées et dans
  `%APPDATA%\Cortex` (supprimé en dernier, `--keep-config` le conserve).
- Dans les pages téléchargées, garde et nomme un dossier de `generations` qui
  contient des fichiers mais pas de manifeste valide, hors téléchargements
  inachevés. La rétention qui suit chaque téléchargement le laisse aussi en
  place. Elle retire aussi un dossier de `generations` qui ne contient aucun
  fichier.
- Ces pages sont des copies. La rétention supprime d'un ancien téléchargement
  les seuls fichiers que son manifeste liste, puis le manifeste et les dossiers
  restés vides. Un téléchargement copie telle quelle une page qui n'a pas
  changé, votre modification comprise. Quand la page change dans Confluence, la
  nouvelle version la remplace, et votre modification est supprimée avec
  l'ancien téléchargement. Un fichier à vous enregistré là est gardé, mais il
  n'est pas indexé. Pour ajouter des notes, copiez la page dans votre dossier de
  documents.
- Retire l'attribut lecture seule des fichiers qu'il reconnaît, pour les
  supprimer.
- Garde le fichier que `CORTEX_INGESTION_CONFIG_PATH` désigne hors du dossier de
  réglages, parce que c'est vous qui l'avez écrit.
- Retire les jetons Confluence du Gestionnaire d'identifiants Windows
  (`--keep-credentials` les conserve).
- Garde tout autre fichier et le nomme. Un tel fichier dans le dossier de données
  ou dans le dossier de réglages fait dire à l'exécution que tout n'a pas été
  supprimé (code `1`) ; dans un dossier que vous avez nommé dans les réglages, non.
  Quand un dossier de documents est à l'intérieur du dossier de données, ce dernier
  est gardé en entier.
- Garde les réglages tant qu'il reste quelque chose de Cortex dans un emplacement
  qu'ils nomment, pour qu'une nouvelle exécution puisse terminer. Chaque ligne
  concernée dit comment terminer.
- Un emplacement injoignable (un lecteur ou un partage qui ne répond pas) n'est pas
  pris pour un emplacement absent : il est listé sous `Cannot be reached`, dans
  `failed_paths` du rapport `--json`, et l'exécution sort avec `1`. Une simulation
  (`--dry-run`) sort avec `0`.
- Le rapport `--json` contient aussi `removed_paths`, `skipped_paths` (gardés),
  `remaining` et `verified_clean`, vrai seulement quand rien n'a échoué et qu'il ne
  reste rien qui compte : un fichier à vous dans le dossier de données ou dans le
  dossier de réglages suffit à le rendre faux.
- Ne supprime une cible d'identifiants Confluence non standard que si l'entrée
  stockée appartient à Cortex (son `UserName` vaut `Cortex`). Sinon l'entrée est
  conservée et signalée `skipped_foreign_owner`, ou `skipped_owner_unverified`
  quand le propriétaire n'a pas pu être lu : un profil ne peut donc pas faire
  supprimer par purge l'identifiant d'une autre application.
- Ne modifie jamais `kb_path` ni les dossiers de `[section_roots]`, et vérifie
  avant suppression l'absence de liens symboliques, jonctions NTFS ou
  recouvrement avec des répertoires protégés.
- Périmètre : l'état de Cortex Companion et ses tâches planifiées Windows vivent
  sous `%LOCALAPPDATA%\CortexCompanion` et `\CortexCompanion`, et sont nettoyés
  séparément via `CortexCompanion.exe --uninstall-cleanup`.

## Écriture single-writer (write lock)

ChromaDB (backend SQLite) n'accepte qu'un seul écrivain à la fois. Deux
incidents de corruption de l'index (segfault, puis desync HNSW/métadonnées) ont
eu la même cause racine : deux écritures concurrentes sur la même DB
(typiquement `server.py` respawné par Claude Desktop pendant qu'un sync tournait
déjà).

Chaque point d'écriture Chroma acquiert maintenant un verrou inter-processus
exclusif (`filelock`, niveau OS, auto-libéré si le process qui le détient meurt,
que ce soit crash, kill ou respawn) avant de toucher la DB. Si un second
écrivain tente d'écrire pendant qu'un premier détient le verrou, il échoue
proprement (`CortexWriteLockedError`, timeout borné, jamais d'attente infinie).
`cortex_sync` renvoie alors un message "locked, réessayer plus tard" plutôt
qu'une erreur brute. La lecture (`cortex_search`, `cortex_freshness`) n'est
jamais bloquée : Chroma autorise les lectures concurrentes, seule l'écriture est
single-writer.

Preuve (voir `tests/test_write_lock.py`, 4 tests, processus réels et DB isolée) :
deux écrivains concurrents produisent exactement un succès et un échec propre,
intégrité DB préservée ; scénario respawn-pendant-sync reproduit et bloqué ;
lecture non bloquée pendant qu'un écrivain détient le verrou ; écrivain tué
brutalement (crash simulé) donne un verrou libéré automatiquement, sans deadlock
permanent. Configurable via `CORTEX_WRITE_LOCK_PATH` et
`CORTEX_WRITE_LOCK_TIMEOUT_SECONDS` (`config.toml`, 30 s par défaut).

## Logs sans contenu sensible

Les logs locaux (`%LOCALAPPDATA%\Cortex\logs\cortex.log`, rotation 5 Mo x 5) ne
contiennent jamais le texte des documents ou des chunks : uniquement chemins,
statuts, erreurs et compteurs opérationnels. Les fichiers TOML utilisateur,
ingestion et Confluence ne contiennent jamais de secret.

## Portée, limites et dossier entreprise

Cortex protège la disponibilité et l'intégrité de son index local. Il ne
chiffre pas la base au repos : sur un poste où la confidentialité l'exige, la
copie locale doit être protégée par le chiffrement disque (BitLocker ou
équivalent). Cortex ne gère pas non plus l'authentification des clients MCP :
c'est la responsabilité de chaque client.

Pour les revues RSSI et gouvernance (matrice de flux, héritage d'ACL, alignement
ANSSI / EU AI Act et chaîne logicielle), consulter le
[Dossier de sécurité entreprise](dossier-securite-entreprise.md).

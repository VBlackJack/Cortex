# Questions fréquentes

**Français** | [English](../en/faq.md)

[Retour au sommaire](index.md)

Ces réponses décrivent le comportement actuel de Cortex. Pour les procédures
détaillées, voir l'[installation Windows](installation-windows.md),
l'[installation depuis les sources](setup.md), la
[configuration](configuration.md), le [guide d'utilisation](user-guide.md) et la
[sécurité](security.md).

<!-- faq:install-or-source -->
## Dois-je utiliser l'installeur Windows ou installer Cortex depuis les sources ?

Utilisez `Cortex-Setup.exe` pour une installation Windows standard. Il n'exige pas
Python, installe l'application dans `%LOCALAPPDATA%\Programs\Cortex`, ajoute les
raccourcis et le `PATH` utilisateur, et fournit le payload de modèles vérifié.
C'est la voie recommandée pour un poste utilisateur.

L'installation depuis les sources demande Python 3.11 à 3.13. Choisissez-la
seulement pour développer Cortex, modifier le code ou tester une révision qui
n'est pas encore publiée. Lancer `py -m pip install -e .` puis `cortex setup`
installe les dépendances en mode éditable, initialise la configuration et
enregistre les clients MCP ; c'est un chemin de développement, pas
l'installation prise en charge pour l'utilisateur final. Les binaires autonomes
macOS et Linux n'exigent pas Python non plus.

<!-- faq:connect-ai-tool -->
<a id="connect-ai-tool"></a>
## J'ai installé un outil d'IA après Cortex. Comment le connecter ?

1. Ouvrez Cortex Companion.
2. Ouvrez `Réglages`, puis trouvez `Outils d'IA`.
3. Cliquez sur `Vérifier` (ou `Vérifier de nouveau`).
4. Si `Connecter mes outils d'IA` est affiché, cliquez dessus. Sinon, lisez le
   message : tous les outils trouvés sont déjà connectés, aucun outil n'a été
   trouvé, ou un outil n'a pas répondu à temps (cliquez plus tard sur
   `Vérifier de nouveau`).
5. Fermez l'outil d'IA, puis rouvrez-le.

Sans Companion :

```powershell
cortex register
```

Cortex connecte Claude Desktop, Claude Code, Codex, Gemini, Antigravity, LM Studio, Cursor, Windsurf et VS Code.

**Un fichier de réglages JSON avec des commentaires** n'est jamais modifié :

- VS Code et Gemini : `cortex register` affiche l'entrée. Ajoutez-la à la main.
  S'il y a déjà une entrée `cortex`, remplacez ses valeurs `command` et `args`.
- Autres outils : `cortex register` et `cortex check` disent que le fichier n'est
  pas un JSON valide. L'outil ne peut pas le lire non plus.
- Pour déconnecter, `cortex unregister` vous demande de retirer l'entrée à la
  main.

<!-- faq:up-to-date -->
<a id="up-to-date"></a>
## Mes documents sont-ils à jour ?

1. Ouvrez Cortex Companion.
2. Lisez le premier message de `Accueil`.
3. S'il propose `Mettre à jour mes documents`, cliquez dessus.

Sans Companion (la commande n'écrit rien) :

```powershell
cortex status
```

| `cortex status` répond | Ce que cela veut dire | Que faire |
|---|---|---|
| `Up to date.` | La recherche contient vos documents. | Rien. |
| `... to update: ...` | Des fichiers sont nouveaux, modifiés ou supprimés. | Mettre à jour. |
| `The settings changed ...` | Les choix ont changé. | Mettre à jour. |
| `The last update was interrupted.` | Elle s'est arrêtée avant la fin. | Mettre à jour. |
| `The last update did not finish ...` | Un problème est survenu. | Mettre à jour, puis [lire pourquoi](#update-failed). |
| `Collected Confluence pages are waiting to be indexed.` | Les pages sont téléchargées, pas encore cherchables. | Mettre à jour. |
| `This version of Cortex must index ... again. Searches keep working meanwhile.` | Une seule fois, après certaines montées de version. | Mettre à jour. |
| `The index must be rebuilt: ...` | La recherche ne peut pas utiliser l'index. | [Repartir de zéro](user-guide.md#repartir-de-zéro-modèle-changé-index-corrompu). |
| `Cortex cannot tell whether the index is up to date: ...` | Une vérification n'a pas pu être faite. La raison suit. | Voir ci-dessous. |
| `Nothing has been indexed yet.` | Aucune mise à jour n'a eu lieu. | Mettre à jour. |
| `No folder is configured.` | Cortex n'a pas de dossier de documents. | [Le choisir](#change-kb). |
| `The configured folder cannot be reached.` | Un lecteur ou un partage est absent. | Le brancher, ou [choisir un autre dossier](#change-kb). |
| `The configuration is invalid.` | Le fichier de réglages est abîmé. | Lancer `cortex doctor`. |

"Mettre à jour" veut dire : `Mettre à jour mes documents` dans Companion, ou
`cortex sync`. Le bouton s'appelle `Relire mes documents` quand tout doit être
réindexé, et `Réessayer` après un échec.

Quand Cortex ne peut pas conclure :

- le dossier répond trop lentement : revérifiez plus tard ;
- le dossier est vide : branchez le lecteur ; ce qui était indexé est conservé ;
- des dossiers ne peuvent pas être lus : rétablissez vos droits d'accès. Si la
  réponse affiche aussi `Missing sections:`, remettez ce dossier en place, ou
  lancez `cortex sections` pour voir la liste ;
- les pages Confluence collectées ne peuvent pas être vérifiées : corrigez le fichier ou le dossier nommé sous la réponse ;
- aucune mise à jour complète n'est enregistrée : mettez à jour une fois. C'est normal juste après une montée depuis une version précédente.

<!-- faq:update-failed -->
<a id="update-failed"></a>
## Ma mise à jour a échoué. Que faire ?

1. Ouvrez `Historique` dans Companion.
2. Ouvrez `Ce qui s'est passé` sous la mise à jour.
3. Lisez quel fichier est nommé, et pourquoi.
4. Corrigez la cause.
5. Si `Historique` affiche un bouton, cliquez dessus. Sinon, ouvrez
   `Synchronisation` et cliquez sur `Mettre à jour mes documents`. Après un échec
   complet, le bouton s'appelle `Réessayer`.

`Historique` ne montre que les mises à jour faites par Companion. Pour une autre
(outil d'IA, `Cortex Sync`, ligne de commande), lancez `cortex sync` : son
résultat liste les problèmes.

Sans Companion, le résultat de cette commande liste les mêmes problèmes :

```powershell
cortex sync
```

| Cause fréquente | Que faire |
|---|---|
| Un fichier est ouvert dans un autre programme, l'accès est refusé, il est abîmé ou protégé par un mot de passe | Fermez-le ou réparez-le, puis mettez à jour. |
| Un fichier texte n'est pas enregistré en UTF-8 | Enregistrez-le en UTF-8, puis mettez à jour. |
| Un dossier est introuvable | Branchez le lecteur ou le partage, ou choisissez un autre dossier. |
| Une autre mise à jour est en cours | Attendez sa fin. |
| Le jeton d'accès Confluence est absent, expiré ou refusé | Enregistrez-en un nouveau dans `Mes sources`. |
| Confluence n'a pas répondu | Vérifiez votre réseau, puis mettez à jour. |
| L'index a été construit avec un autre modèle de recherche | [Repartez de zéro](user-guide.md#repartir-de-zéro-modèle-changé-index-corrompu). |

**Ce qui reste cherchable :**

- l'ancienne version d'un fichier qui n'a pas pu être lu ;
- le contenu d'un dossier absent ou illisible ;
- les pages Confluence téléchargées auparavant ;
- après une mise à jour arrêtée, ce qui était déjà ajouté. La suivante fait le reste.

Toujours en échec ? Lancez `cortex doctor`. Il dit ce qui ne va pas et quoi lancer.

<!-- faq:nothing-found -->
<a id="nothing-found"></a>
## La recherche ne trouve rien. Pourquoi ?

Vérifiez ces points dans l'ordre.

**1. Le document est-il indexé ?**

- Ouvrez `Accueil` dans Companion, ou lancez `cortex status`.
- Si une mise à jour est nécessaire, lancez-la.

**2. Cortex peut-il lire ce fichier ?**

- Cortex lit les fichiers Markdown (`.md`) et PDF.
- Un PDF numérisé contient des images, pas de texte : il n'est pas cherchable.
- Un fichier Markdown presque sans texte est laissé de côté.
- Par défaut, un Markdown de plus de 1 Mo ou un PDF de plus de 50 Mo est laissé de côté.
- Certains dossiers ne sont jamais lus, `_archive` ou `_trash` par exemple, ni le fichier `00_INDEX.md`. `cortex config` les liste. Un dossier dont le nom
  commence par un point n'est jamais lu non plus.

**3. Un filtre est-il actif ?**

- Dans Companion, retirez les filtres de `Recherche`.
- En ligne de commande, retirez `--section` et `--source-kind`.

**4. Est-ce le bon dossier ?**

- Regardez `Réglages` > `Dossier de documents`, ou lancez `cortex config`.
- Avec des sections, seuls les dossiers nommés sont cherchés. `cortex sections` les liste.

**5. L'outil d'IA était-il ouvert pendant que vous changiez les réglages ?**

- Fermez-le, puis rouvrez-le.

<!-- faq:data-locations -->
## Où vivent la configuration, l'index, les modèles et les logs, et quelle place prévoir ?

La configuration légère vit dans `%APPDATA%\Cortex\config.toml`. Par défaut, les
données locales générées vivent sous `%LOCALAPPDATA%\Cortex` :

- `chroma_db\` et `lexical.db` contiennent l'index de recherche ;
- `ingestion\` contient les pages Confluence téléchargées ;
- `models\` contient les modèles ONNX ;
- `logs\cortex.log` et ses rotations contiennent les journaux ;
- `chroma_db.write.lock` coordonne les écritures.

Le payload de modèles attesté contient 12 fichiers pour 386 522 634 octets
(368,62 MiB). La taille de l'index dépend du corpus. Chaque fichier de log est
borné à 5 000 000 octets, avec cinq sauvegardes au maximum. Les documents source
restent dans le dossier de base de connaissances choisi.

<!-- faq:change-kb -->
<a id="change-kb"></a>
## Comment changer le chemin de la base de connaissances après l'installation ?

1. Ouvrez `Réglages` dans Companion.
2. Sous `Dossier de documents`, cliquez sur `Parcourir` et choisissez le dossier.
3. Cliquez sur `Enregistrer le dossier`.
4. Ouvrez `Synchronisation` et cliquez sur `Mettre à jour mes documents`.
5. Fermez vos outils d'IA, puis rouvrez-les.

Sans Companion :

```powershell
cortex config set --kb-path "D:\NouvelleBase"
cortex sync
```

Donnez le chemin complet du dossier. La mise à jour ajoute les fichiers du nouveau dossier et retire de la recherche ceux qui n'y sont plus. Vos fichiers ne sont jamais supprimés.

La variable `CORTEX_KB_PATH`, quand elle existe, l'emporte sur ce choix pour tout programme qui la voit. Donnez-lui le chemin complet du dossier.

Pour repartir avec des réglages et un index neufs, voir [Réinstallation et remise à zéro](installation-windows.md#réinstallation-et-remise-à-zéro).

<!-- faq:sync-after-edits -->
<a id="sync-after-edits"></a>
## Dois-je réindexer après avoir ajouté, modifié ou supprimé des documents ?

Oui. Cortex ne surveille pas vos fichiers. Choisissez une voie :

- **Maintenant :** dans Companion, ouvrez `Synchronisation` et cliquez sur `Mettre à jour mes documents`.
- **Automatiquement :** ouvrez `Planification`, puis cliquez sur `Activer la mise à jour automatique`.
- **Commande :**

```powershell
cortex sync
```

Un outil d'IA peut aussi lancer la mise à jour avec `cortex_sync`.

Une mise à jour lit les fichiers nouveaux et modifiés, et retire de la recherche les fichiers supprimés, vidés ou exclus.

Pour reconstruire l'index après un changement de modèle ou une corruption, suivez [Repartir de zéro](user-guide.md#repartir-de-zéro-modèle-changé-index-corrompu).

<!-- faq:client-not-seeing-cortex -->
<a id="client-not-seeing-cortex"></a>
## Mon client ne voit pas Cortex. Que vérifier ?

1. Fermez complètement l'outil d'IA, puis rouvrez-le.
2. Dans Companion, ouvrez `Réglages` > `Outils d'IA` et cliquez sur `Vérifier` (ou `Vérifier de nouveau`).
3. Si l'outil n'est pas connecté, cliquez sur `Connecter mes outils d'IA`.

Sans Companion :

```powershell
cortex check --clients all
cortex doctor
```

`cortex check` vérifie les connexions des outils d'IA. `cortex doctor` ne modifie rien : il dit d'abord ce qui ne va pas, et quoi lancer pour chaque problème. `cortex doctor --all` liste tous les contrôles.

Quand Claude Code ne répond pas à temps, le doctor le signale par un avertissement (code de sortie 0). Il ne déclare pas la connexion absente.

Si l'entrée manque, lancez `cortex register`, puis redémarrez l'outil d'IA. Vos autres serveurs MCP sont conservés.

<!-- faq:uninstall -->
<a id="uninstall"></a>
## Que supprime la désinstallation Windows, et comment nettoyer complètement ?

Le désinstalleur retire le programme et conserve vos documents, vos réglages et l'index : voir [Désinstallation](installation-windows.md#désinstallation) pour ce qu'il supprime.

Pour supprimer aussi les données, lancez `cortex purge` avant de désinstaller.
Regardez d'abord avec `cortex purge --dry-run`. Vos documents ne sont jamais
supprimés.

<!-- faq:logs -->
## Où sont les logs et comment les lire ?

Le journal principal est `%LOCALAPPDATA%\Cortex\logs\cortex.log`. Cortex écrit
aussi les messages opérationnels sur stderr. Les logs tournent à 5 000 000
octets par fichier avec cinq sauvegardes, et ne contiennent jamais le texte des
documents ou des chunks : seulement chemins, statuts, erreurs et compteurs.

Sous PowerShell, affichez les dernières lignes avec :

```powershell
Get-Content "$env:LOCALAPPDATA\Cortex\logs\cortex.log" -Tail 100
```

Pour un diagnostic partageable, commencez par `cortex doctor` et joignez seulement
les lignes de log utiles.

<!-- faq:offline-models -->
## Cortex fonctionne-t-il hors ligne et comment les modèles sont-ils gérés ?

L'installeur Windows fournit le payload embedding et reranker sous
`%LOCALAPPDATA%\Cortex\models`. Au démarrage, Cortex vérifie chaque fichier avec
le manifeste SHA-256 embarqué, puis force `HF_HUB_OFFLINE=1`. Une installation
faite avec cet installeur peut donc indexer et rechercher sans accès Hugging Face.

Une installation depuis les sources ou un binaire autonome nu doit télécharger
les modèles lors du premier usage si son cache est vide. Les révisions et les
fichiers requis sont épinglés dans `models.lock`. L'installation des dépendances
et ce premier téléchargement utilisent le réseau, mais le contenu de la base de
connaissances n'est pas envoyé.

<!-- faq:pip-audit -->
## Pourquoi pip-audit ignore-t-il certaines vulnérabilités ?

Certains avis visant des paquets verrouillés n'ont pas de version corrigée
utilisable et concernent du code que Cortex n'exécute jamais : le serveur HTTP
ChromaDB, les fonctions `orjson` que ChromaDB n'appelle que pour HTTP, et le
module `ImageMath` de Pillow. La
liste et les raisons sont dans
[Vulnérabilités ignorées](security.md#vulnérabilités-ignorées).

L'audit porte toujours sur tout l'arbre transitif verrouillé et toute autre
vulnérabilité fait échouer le job. Un ignore est retiré dès qu'un correctif peut
être épinglé.

<!-- faq:parallel-clients -->
<a id="parallel-clients"></a>
## Puis-je utiliser plusieurs clients Cortex en parallèle ?

Oui. Les recherches se font côte à côte.

Une seule mise à jour écrit à la fois. Quand une deuxième démarre :

- elle attend au plus 30 secondes, puis s'arrête sans rien modifier ;
- Companion affiche `Une autre mise à jour est déjà en cours. Attendez sa fin.` ;
- `cortex sync` le dit et se termine avec le code 2 ;
- un outil d'IA apprend que la mise à jour n'a pas démarré, et qu'il faut réessayer.

Avec le service partagé, un outil d'IA qui demande une mise à jour déjà en cours reçoit le résultat de celle-ci.

Si un programme s'arrête ou plante, Windows libère son verrou : il n'y a rien à nettoyer.

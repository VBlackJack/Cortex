# Notes de version

**Français** | [English](../en/release-notes.md)

[Retour au sommaire](index.md)

Cette page résume les changements visibles pour les utilisateurs. Le
[journal technique](../../CHANGELOG.md) contient le détail complet.

Les commandes de l'interface sont nommées comme la version actuelle les affiche, y
compris dans les entrées des versions antérieures, afin qu'une commande citée ici se
retrouve à l'écran aujourd'hui.

<!-- release:2026-1223-00 -->
## 2026.1223.00 - 2026-12-23

- Une remise à zéro ou `cortex purge` ne supprime plus vos propres fichiers : la version précédente pouvait effacer des documents et d'autres fichiers placés dans les dossiers de Cortex. Les deux ne retirent que ce que Cortex reconnaît comme sien, et la purge liste ce qu'elle supprime et garde avant de demander. Après un téléchargement Confluence, seules les anciennes pages téléchargées par Cortex sont retirées, et non plus des dossiers entiers avec vos fichiers.
- Un dossier illisible, ou un dossier de documents trouvé vide, ne fait plus disparaître son contenu de l'index.
- `cortex status` dit si l'index est à jour, ce qui a changé, quels fichiers n'ont pas pu être lus et quoi faire ensuite.
- Un premier `cortex setup` sur un dossier ordinaire l'indexe maintenant : la commande demande le dossier, les outils d'IA, puis indexe.
- Les réponses de recherche sont plus courtes et lisibles, et les outils d'IA peuvent lire la suite d'un document avec `cortex_read`.
- Le serveur répond immédiatement et la recherche reste disponible pendant une mise à jour. Avec un serveur par outil d'IA, il utilise beaucoup moins de mémoire au repos.
- L'installeur met à jour avec les outils d'IA ouverts et remet la version précédente si quelque chose bloque.

Companion associé 2026.1223.00 :

- La mise à jour automatique met maintenant à jour vos documents, et pas seulement les pages Confluence, et fonctionne sans Confluence.
- L'accueil dit l'état de vos documents en une phrase, propose une action utile et liste ce qui mérite votre attention.
- La synchronisation montre les étapes d'une mise à jour, et l'historique dit en clair ce que chacune a fait et quels fichiers n'ont pas pu être lus.
- Mes sources demande d'abord le dossier et signale quand vos changements ne sont pas encore appliqués.
- La recherche garde vos résultats pendant que vous modifiez la question et affiche un extrait lisible.
- Une action en échec est maintenant signalée au lieu de rester silencieuse.

Cliquez sur "Mettre à jour mes documents" dans Companion après avoir installé avec l'installeur commun : l'index est conservé, mais l'installeur n'indexe rien. Tant que cette première mise à jour n'est pas terminée, Cortex ne peut pas confirmer que l'index est à jour. Redémarrez vos outils d'IA. Si Companion met à jour toutes les heures, chaque passage lit maintenant tout votre dossier de documents : avec un gros dossier, préférez une fois par jour (page Planification). Un script qui lit les réponses des outils MCP doit être adapté : elles sont maintenant en texte seul, et la mise à jour répond par des phrases.

Limite connue : un outil d'IA resté ouvert peut ne plus recevoir de réponse de Cortex quand le service partagé est perdu plusieurs fois en cinq minutes (par exemple après plusieurs changements de réglages à la suite), quand il ne peut pas redémarrer à temps ou quand une autre version de Cortex prend sa place. Vos documents et votre index ne sont pas touchés : fermez complètement l'outil d'IA et rouvrez-le. La version 2026.1205.00 a la même limite.

<!-- release:2026-1205-00 -->
## 2026.1205.00 - 2026-12-05

- Les sorties de Cortex envoyées vers un tube ou un fichier sont désormais toujours en UTF-8, dans l'exécutable installé comme dans une installation source : les chemins et titres Confluence accentués ne cassent plus les écrans de Companion sur un poste qui utilise une ancienne page de codes Windows.
- `cortex profile apply` refuse un profil d'équipe qui change le serveur Confluence (`base_url`) ou l'entrée d'identifiants Windows (`credential_target`) sans `--allow-connection-change`, et `--include-connection-changes` expose les anciennes et nouvelles valeurs dans `--json`. `cortex purge` ne supprime plus une entrée d'identifiants non par défaut que si Cortex l'a écrite.
- Les PDF du coffre sont signalés à jour et s'ouvrent depuis les résultats de recherche, et les notes qui déclarent `source_kind` à `doc` ou `message` restent gérées par la synchronisation du coffre. Aucune réindexation n'est nécessaire.
- Corrections de recherche et d'indexation : les requêtes sont normalisées en NFC, une borne `occurred_at_to` ou `updated_at_to` donnée en date seule inclut toute la journée, et la santé de l'index reflète tous les codes d'erreur rencontrés. Les horodatages de frontmatter sans fuseau sont lus en UTC et un BOM UTF-8 ne masque plus le frontmatter ; ces deux corrections s'appliquent aux notes indexées après cette version (modifier une note la réindexe).
- Le démon partagé et ses relais sont plus robustes : un drain planifié ne bascule plus les clients en mode intégré, la rotation des journaux est sûre entre processus concurrents, et `cortex doctor --json` limite chaque ligne d'erreur récente à 500 caractères.
- L'installeur Windows supprime les fichiers obsolètes de Companion et des convertisseurs lors d'une mise à jour, et la documentation utilisateur décrit l'option `/SERVERMODE=shared|per-client` ainsi que l'arrêt du service partagé avant une désinstallation ou une reconstruction.

Companion associé 2026.1205.00 :

- L'import d'un profil d'équipe affiche l'ancien et le nouveau serveur Confluence et l'entrée d'identifiants avant confirmation, avertit que l'identifiant stocké sera envoyé au nouveau serveur, et applique exactement le fichier prévisualisé.
- La carte `Outils IA et santé` ne signale plus un échec systématique, et une inscription réussie des outils IA n'est plus annoncée en échec quand le contrôle de santé qui suit échoue.
- L'annulation de synchronisation, le démarrage du worker et l'arrêt du service d'arrière-plan sont plus fiables ; les erreurs de profil et les messages de version et d'état du service sont traduits et formulés simplement ; les boutons de ligne et l'arbre des sources ont des noms accessibles, et les annonces de progression sont espacées pour les lecteurs d'écran.
- Met à jour le plancher de version CLI minimale appairée à `2026.1205.00`.

Mettre à jour Cortex et Companion ensemble avec l'installeur combiné : Companion 2026.1205.00 demande Cortex 2026.1205.00 ou plus récent.

<!-- release:2026-1204-00 -->
## 2026.1204.00 - 2026-12-04

- Le mode de recherche par défaut passe de `vector` à `hybrid` bilingue (fusion RRF vecteur + FTS5) dans `cortex_search`, `cortex search` et le démon partagé Cortex, suite au calibrage sur corpus réel mesurant +30 points sur `Recall@5` (`0.6000` à `0.9000`, aucune régression de rappel) pour une latence p50 à chaud de `137.81 ms`.
- Les modes explicites `vector` et `rerank` restent disponibles selon le besoin de latence ou de précision par reranker ; si l'index lexical local est absent ou incompatible, la recherche bascule automatiquement en `vector-only` avec un indicateur de dégradation structuré au lieu d'échouer.

Companion associé 2026.1204.00 :

- L'option `Auto (par défaut)` du `Mode de recherche` hérite automatiquement du nouveau mode `hybrid` par défaut de Cortex sans réglage supplémentaire, tandis que les modes explicites et `Hybride + Rerank` restent sélectionnables directement dans `Recherche`.
- Met à jour le plancher de version CLI minimale appairée à `2026.1204.00`.

Mettre à jour Cortex et Companion ensemble avec l'installeur combiné : Companion 2026.1204.00 demande Cortex 2026.1204.00 ou plus récent.

<!-- release:2026-1203-00 -->
## 2026.1203.00 - 2026-12-03

- `cortex doctor --json` et `cortex register --json` exposent les contrôles de santé en lecture seule et l'enregistrement des clients MCP en un clic pour le diagnostic et le déploiement poste.
- Les macros Confluence `children` sont désormais développées en liens directs vers les pages filles lors de l'export et de la conversion, afin que les pages de synthèse restent navigables et indexées avec leurs liens.
- L'installeur Windows (`Cortex-Setup.exe`) simplifie l'installation par défaut en trois clics (les écrans avancés de sections et de mode de démarrage sont masqués derrière une case optionnelle), recommande le mode serveur partagé et permet de charger un profil d'équipe dès l'assistant.
- Le démon partagé Cortex préserve les sessions MCP actives et la résilience du relais après mise en veille et réveil du poste, accélère les commandes `cortex config` et `cortex daemon`, ajoute `cortex daemon stop --json` et renforce `cortex purge` ainsi que l'encadrement des extraits de recherche non fiables.
- `eval/calibrate_retrieval.py` permet de calibrer en lecture seule les modes `vector`, `hybrid` et `rerank` sur des requêtes anonymisées contre un index local, tandis que l'ancien script `install.bat` est retiré au profit de l'installeur Windows et de l'installation éditable pour le développement.

Companion associé 2026.1203.00 :

- Les thèmes Clair, Sombre et `Suivre Windows` s'accompagnent d'une carte `Apparence et langue` en tête de `Réglages`, enregistrant les préférences immédiatement sans reconnecter la CLI.
- `Réglages` met en avant `Outils IA et santé` (enregistrement en un clic, diagnostic en lecture seule et rapport copiable) au-dessus des sections repliables pour les sections montées, `Profils d'équipe` (import/export), `Identifiants Confluence` et `Service d'IA en arrière-plan`.
- Le menu latéral est réordonné par fréquence d'usage et la terminologie est unifiée sur `Synchronisation` au lieu de `Base locale` ; `Recherche` devient plus compacte avec présélection automatique du premier résultat et ouverture au double-clic, `Accueil` ajoute une étape facultative de connexion aux outils IA et replie `Versions et mises à jour` sauf mise à jour disponible, `Historique` affiche les statistiques locales anonymisées et `Programmation Confluence` propose les raccourcis horaires `02:00`, `08:00`, `12:30` et `18:00`.

Mettre à jour Cortex et Companion ensemble avec l'installeur combiné : Companion 2026.1203.00 demande Cortex 2026.1203.00 ou plus récent.

<!-- release:2026-1202-01 -->
## 2026.1202.01 - 2026-12-02

La construction 2026.1202.00 s'est arrêtée dans le workflow Windows avant toute publication, le `.NET SDK 10.0.404` ayant refusé la génération du fichier solution du convertisseur Confluence via `dotnet sln add`. La version publiée est 2026.1202.01, au même contenu avec cette correction du workflow.

- Les extraits renvoyés par `cortex_search` sont désormais encadrés explicitement pour prévenir les injections de prompt et distinguer le contenu indexé des instructions d'outil, avec un dossier sécurité entreprise dédié.
- `cortex purge` supprime proprement l'index local, la configuration, l'état d'exécution et les identifiants Windows enregistrés avec un rapport vérifiable.
- Les profils d'équipe partageables sans secret arrivent via `cortex profile` et le paramètre `/PROFILE=` de l'installeur Windows, tandis que `cortex doctor` ajoute le contrôle `network.tls_proxy` ainsi que le diagnostic du serveur partagé et des migrations d'empreinte.
- Des métriques locales d'usage anonymisées sont consultables via `cortex stats --json`.
- Les recherches depuis Companion peuvent désormais passer par le canal JSON-RPC `desktop` du serveur partagé Cortex sur le point local, avec repli durci du relais, délai de drainage de 300 secondes, chemin rapide du lanceur et arrêt propre lors de l'installation Windows.
- `fastembed` passe à `0.9.1` avec une migration d'empreinte attestée bit à bit afin de préserver les index existants sans reconstruction inutile, et Pillow passe à `13.0.0`, levant les huit ignorances CVE précédentes.
- Les synchronisations complètes et incrémentales gagnent nettement en vitesse grâce au saut par empreinte avant le découpage Markdown/PDF, aux instantanés Chroma en passe unique, à l'isolation des PDF du vault, aux écritures lexicales groupées et à l'hydratation vectorielle prioritaire.
- L'index lexical passe en `v3` (pondération BM25 de `title` et `header`, mots vides bilingues français/anglais avec repliement des accents, recherche en deux phases et déduplication d'en-tête avant reranking), améliorant nettement le rappel hybride bilingue.
- Le découpage Markdown passe en `v4` sans perte et conscient des blocs de code CommonMark, avec normalisation des ligatures PDF et libération du cache par page. La prochaine commande `cortex sync` mettra automatiquement à jour l'index lexical local vers `v3` et les documents vers `v4`.

Companion associé 2026.1202.01 :

- Les recherches de l'application passent par le tube nommé Windows du serveur partagé Cortex quand il est disponible, avec repli automatique vers l'exécutable en ligne de commande.
- L'écran de recherche propose un sélecteur `Mode de recherche` (`Auto (par défaut)`, `Vectoriel`, `Hybride`, `Hybride + Rerank`) ainsi qu'un résumé localisé de la latence après chaque recherche.
- La progression du catalogue s'affiche en continu dans le dialogue de sélection des sources avec un guidage localisé en cas de dépassement du délai de 5 minutes.

Mettre à jour Cortex et Companion ensemble avec l'installeur combiné : Companion 2026.1202.01 demande Cortex 2026.1202.01 ou plus récent.

<!-- release:2026-1021-03 -->
## 2026.1021.03 - 2026-10-21

- Une section peut désormais se trouver hors du dossier de la base de connaissances. Quand le dossier d'une section déménage, il suffit de la monter là où il se trouve au lieu de reconstruire l'index : `cortex config roots --json` liste chaque section avec le dossier où Cortex la lit, `cortex config set-root <section> <chemin>` monte une section sur un autre dossier, et `cortex config clear-root <section>` la fait relire depuis le dossier de la base de connaissances (les deux prennent `--json` et l'empreinte rendue par la liste, comme le décrit le guide utilisateur). L'index reste valide après le déplacement : les documents gardent leur identité, et la synchronisation suivante saute les fichiers inchangés au lieu de les indexer à nouveau. `cortex doctor` signale une section montée dont le dossier manque. Les montages s'appliquent quand la base de connaissances est indexée par sections ; redémarrer les applications d'IA après un changement.
- Les statuts de synchronisation distinguent désormais un problème de configuration d'un index abîmé. Une synchronisation dont les seules erreurs viennent de la configuration, par exemple un dossier de section introuvable, est rapportée comme partielle avec les deux index sains et la nouvelle recommandation `fix_configuration`, au lieu d'un index abîmé et d'un `retry_sync` qu'aucune nouvelle tentative ne pouvait satisfaire. Une telle synchronisation partielle se lit ainsi : l'index est intact et interrogeable, le contenu déjà indexé de la section inaccessible est conservé, et rien ne s'améliore tant que le chemin de la base de connaissances, le dossier de section ou le réglage nommé dans les erreurs n'est pas corrigé. Chaque recommandation dit désormais une seule chose : `retry_sync` ou `repair_lexical`, l'index lui-même demande une intervention ; `fix_configuration`, corriger d'abord la configuration ; `check_sources`, certains fichiers n'ont pas pu être lus ; `none`, rien à faire. Sans `--json`, `cortex sync` se termine par une ligne qui dit quoi faire.
- `cortex doctor` s'exécute en une dizaine de secondes sur un gros index : 12 secondes sur 165 000 chunks, là où il fallait deux à six minutes. Il n'extrait plus les fichiers PDF pour juger de leur fraîcheur, et son rapport garde les mêmes catégories.
- Une session MCP ouverte depuis plusieurs jours voit désormais les documents indexés après son démarrage. Jusqu'ici, une application d'IA restée longtemps ouverte manquait tout ce qu'une synchronisation ultérieure, lancée depuis Companion, la tâche planifiée ou la console, avait ajouté, jusqu'au redémarrage de l'application ; le serveur rouvre maintenant son index quand celui-ci a changé.
- Un serveur partagé est disponible sur option. Chaque application d'IA démarre normalement son propre serveur Cortex, qui charge le modèle et l'index pour lui seul, et avec beaucoup d'applications et d'agents ouverts ces copies s'additionnent. En mode partagé, Cortex fait tourner un serveur par utilisateur au lieu d'un par application d'IA, et la configuration des applications d'IA ne change pas. Mesure sur le poste de l'auteur avec 30 sessions : environ 2 Go de mémoire et 2 secondes jusqu'au premier résultat de recherche, au lieu d'environ 35 Go et 23 secondes. Il s'active avec `cortex config set-server-mode shared` (avec `--json` et l'empreinte rendue par `cortex config server --json`) ou avec `mode = "shared"` dans la table `[server]` de `config.toml`, puis en redémarrant les applications d'IA ; `cortex daemon status` montre le serveur partagé. Le comportement par défaut ne change pas. Pour revenir en arrière, remettre le mode à `per-client`, redémarrer les applications d'IA et lancer `cortex daemon stop`. Une session qui ne peut pas joindre le serveur partagé fait tourner son propre serveur, comme avant. Limite connue : un serveur partagé démarré depuis certaines applications d'IA s'arrête quand cette application se ferme ; la session suivante, depuis n'importe quelle application, en démarre un nouveau en quelques secondes.
- La chaîne de construction de release s'exécute désormais à chaque push : les étapes qui ont arrêté les constructions 2026.1021.00 et 2026.1021.01 sont répétées avant qu'une version soit étiquetée, au lieu d'être découvertes après.

Companion associé 2026.1021.03 :

- Les réglages ont une nouvelle carte Sections qui liste chaque section indexée avec le dossier où Cortex la lit, signale les sections montées hors du dossier documentaire et avertit quand le dossier d'une section est introuvable, puisque cette section n'est alors plus indexée.
- Chaque section peut être montée sur un autre dossier avec `Monter ailleurs`, ou relue depuis le dossier documentaire avec `Utiliser l'emplacement par défaut`. Les deux actions demandent confirmation, puisqu'elles changent ce que la prochaine mise à jour indexe ; après un changement enregistré, redémarrer les applications qui utilisent Cortex.
- L'historique répond à la recommandation `fix_configuration` par `Corriger les dossiers de section configurés` au lieu de proposer une nouvelle tentative.
- Une mise à jour locale partielle uniquement parce qu'une section configurée était inaccessible, avec les deux index sains, compte comme un index utilisable, avec un avis sur le résultat de l'exécution et sur la vue d'ensemble.

Mettre à jour Cortex et Companion ensemble avec l'installeur combiné : Companion 2026.1021.03 demande Cortex 2026.1021.03 ou plus récent.

<!-- release:2026-1021-02 -->
## 2026.1021.02 - 2026-10-21

Les constructions 2026.1021.00 et 2026.1021.01 se sont arrêtées dans le workflow de release
avant toute publication : le verrou de dépendances régénéré avait porté la bibliothèque
`tokenizers` à 0.23.3 alors que la licence embarquée nommait encore 0.23.1, puis la
construction de la wheel a rencontré une version de `setuptools` différente de celle que le
projet déclarait. La version publiée est 2026.1021.02, au même contenu, avec ces deux
corrections et des tests qui gardent les fichiers alignés.

- L'exécutable Cortex est désormais livré sous forme de dossier au lieu d'un fichier unique auto-extractible. Il démarre en une à trois secondes au lieu de 13 à 18, ne se décompresse plus dans le dossier temporaire à chaque démarrage et ne laisse plus de dossiers `_MEI` orphelins quand une application d'IA ou Companion l'arrête. Les archives portables se décompressent maintenant dans un dossier `cortex/` qui contient l'exécutable, son runtime et ses licences ; ce dossier se garde entier.
- Cortex passe au SDK Python MCP 1.30.0 et à des dépendances mises à jour, ce qui lève les avis de sécurité signalés sur les versions précédentes.
- L'installation depuis les sources demande désormais Python 3.11 à 3.13 ; Python 3.10, arrivé en fin de vie, n'est plus pris en charge. Les exécutables autonomes embarquent CPython 3.13.
- `cortex doctor` fonctionne désormais sur un fichier de configuration abîmé : il signale la configuration comme invalide au lieu de s'arrêter sur une trace Python.
- `cortex setup` n'abîme plus la configuration d'une application d'IA qui contient des tableaux de tables, comme peut le faire Codex : il réécrivait l'entrée suivante ou, au retrait, supprimait tout ce qui suivait l'entrée Cortex.
- Un fichier source illisible donne maintenant une synchronisation partielle avec la recommandation `check_sources` et un index sain, au lieu d'un échec à chaque passage qu'aucune nouvelle tentative ne pouvait corriger.
- `cortex sync` rend les codes de sortie documentés aussi sans `--json`, avec un message d'erreur d'une ligne au lieu d'une trace.
- Un certificat refusé, un hôte Confluence inconnu ou une connexion refusée est désormais signalé comme un échec permanent au lieu d'être retenté comme un échec temporaire, et la cause est écrite dans le journal.
- `cortex setup --reset` conserve les fichiers de modèles posés par l'installateur Windows : la recherche continue de fonctionner hors ligne après une remise à zéro.
- Un dossier de base de connaissances dont le chemin contient un emoji est désormais écrit dans une configuration valide ; Cortex refuse d'enregistrer une configuration qu'il ne saurait pas relire.
- L'exécutable signale un payload de modèles embarqué refusé en une ligne claire au lieu d'une trace à chaque commande.
- `release.bat` valide désormais `server.json` avec la version, et les dépendances sont analysées chaque semaine à la recherche de nouveaux avis.

Companion associé 2026.1021.00 :

- Les lecteurs d'écran annoncent la portée confirmée lors de l'ajout d'une source, et l'écran de planification annonce ses résultats au fil de l'eau.
- Chaque contrôle affiche l'anneau de focus du thème, et les couleurs de sélection des résultats de recherche et de l'arbre des sources, ainsi que le sélecteur de date, suivent le thème.
- Une tâche planifiée reste conforme après un changement de langue de l'interface : sa description est désormais la même dans toutes les langues.
- Une configuration Confluence invalide, verrouillée ou illisible est expliquée dans la langue de l'interface, avec le chemin du profil.
- Le délai configuré pour la ligne de commande est respecté partout, y compris pour la vérification de configuration d'une mise à jour documentaire et pour la tâche planifiée.
- Une mise à jour documentaire dont les seules erreurs sont des sources illisibles compte les documents comme prêts et indique combien de sources n'ont pas pu être lues.
- Deux libellés français restés en anglais sont traduits.

Mettre à jour Cortex et Companion ensemble avec l'installeur combiné, qui remplace l'ancien exécutable en fichier unique par le nouveau dossier. Une installation portable se remplace par le nouveau dossier `cortex/` en entier.

<!-- release:2026-0909-04 -->
## 2026.0909.04 - 2026-09-09

L'installation Windows se termine désormais sans indexer les documents dans un processus caché. Après avoir cliqué sur Terminer, lancez la synchronisation dans Cortex Companion pour suivre son résultat. Les mises à jour et remises à zéro suivent aussi ce parcours. Les déploiements automatisés doivent remplacer l'ancienne option `/INDEX` par une commande `cortex sync` après la fin réussie de l'installation.

<!-- release:2026-0909-02 -->
## 2026.0909.02 - 2026-09-09

Publie les corrections d'ingestion et de recherche multilingue de 2026.0909.01 avec le bon ensemble de fichiers. La version précédente a atteint PyPI et le registre MCP ; la publication de ses binaires GitHub a été arrêtée par le contrôle des artefacts. Les rapports du benchmark restent des preuves CI.

<!-- release:2026-0909-01 -->
## 2026.0909.01 - 2026-09-09

- Les documents Confluence retirés sont réconciliés aussi pour les cibles personnalisées. Un sous-arbre illisible préserve la dernière génération publiée.
- Un changement de cible ou de classification régénère les éléments concernés. Une application partielle reste en attente au lieu d'annoncer la nouvelle configuration comme entièrement appliquée.
- La recherche utilise par défaut le vectoriel multilingue. Les modes hybride et rerank restent accessibles par `--retrieval-mode` en CLI et `retrieval_mode` en MCP. Les clients existants utilisent le nouveau défaut sans changer leurs commandes.
- Après mise à jour, la prochaine collecte réussie renouvelle une fois les anciennes révisions de publication ; la synchronisation d'index suivante retire les versions obsolètes accumulées. Aucune suppression manuelle d'index n'est nécessaire.

<!-- release:2026-0909-00 -->
## 2026.0909.00 - 2026-09-09

- Mes sources réunit les documents locaux et Confluence. Mettre à jour mes documents collecte les sources configurées puis les indexe, avec une prochaine action claire sur l'accueil.
- La recherche propose un aperçu redimensionnable et des actions de récupération sans résultat. Les paramètres mettent les documents et Confluence en premier et signalent les changements de dossier non enregistrés.
- Les catalogues volumineux sont lus intégralement dans leur limite de sécurité. L'arbre réalise les lignes visibles, conserve le résumé de sélection et ouvre les branches correspondantes pendant le filtrage.
- Annuler une lecture de pages ou la préparation de la confirmation conserve le brouillon sans enregistrer les changements. Un échec d'édition peut être repris tant que la configuration enregistrée n'a pas changé.
- Une mise à jour locale réussie indique désormais que les documents sont prêts sans exiger Confluence. Changer le dossier documentaire enregistré ou la configuration impose une nouvelle indexation, y compris après redémarrage de Companion.
- Les guides anglais et français utilisent désormais les libellés actuels de l'interface.

Mettre à jour Cortex et Companion ensemble avec l'installeur combiné. Lancer une mise à jour documentaire après la mise à niveau : les anciens historiques d'indexation ne contiennent pas la preuve de configuration nécessaire pour confirmer la disponibilité.

<!-- release:2026-0908-01 -->
## 2026.0908.01 - 2026-09-08

- Changer de mode d'indexation ne laisse plus de copies périmées dans l'index. Une note modifiée après le changement gardait sa version précédente à côté de la version courante, et une recherche pouvait rendre les deux ; la prochaine synchronisation retire ces copies et ne garde que la version courante.
- Cortex Doctor ne signale plus les documents Confluence comme des fichiers manquants. Ils vivent dans le magasin propre de Cortex, pas dans le dossier de la base de connaissances, et le résumé de fraîcheur les laisse désormais de côté.
- Cortex Doctor ne compte comme récentes que les erreurs de synchronisation des sept derniers jours, dit combien de lignes plus anciennes il a laissées de côté, et n'avertit plus pour du bruit ancien.
- La synchronisation que l'installateur lance après une mise à jour écrit désormais dans le journal comme une synchronisation manuelle.
- L'historique de Companion conserve une opération dont le rapport n'a pas de compteur. Il indique que les compteurs détaillés ne sont pas disponibles au lieu d'afficher une entrée illisible.

Mettez à jour Cortex et Companion ensemble avec l'installateur combiné.

<!-- release:2026-0908-00 -->
## 2026.0908.00 - 2026-09-08

- Coller une page qu'une source collecte déjà ne finit plus par un refus. La fenêtre de périmètre le dit d'emblée, et une fois le périmètre choisi Companion montre les deux façons de fusionner, côte à côte : élargir la source, ou remplacer sa sélection, chacune avec les documents qu'elle ajoute et retire. Une page située sous un sous-arbre suivi est reconnue aussi ; elle passait pour nouvelle et se faisait refuser plus tard.
- La recherche n'a plus d'exigence de version à elle. Elle suit la vérification de démarrage comme toutes les autres fonctions, et le message qui réclamait une version précise de Cortex a disparu.
- Le document de prévisualisation de la ligne de commande dit si l'espace configuré collecte déjà la page, et par quelle page listée.

Mettez Cortex et Companion à jour ensemble avec l'installeur combiné.

<!-- release:2026-0907-03 -->
## 2026.0907.03 - 2026-09-07

- Rien ne change à l'écran. Cette version porte les contrôles qui gardent Cortex et Companion en phase : chaque ligne de commande que Companion envoie à Cortex est désormais vérifiée contre Cortex lui-même avant une release, si bien qu'une commande renommée fait échouer la construction plutôt que le bureau.
- Deux tests qui dépendaient de la charge de la machine n'en dépendent plus.

Mettez Cortex et Companion à jour ensemble avec l'installeur combiné.

<!-- release:2026-0907-02 -->
## 2026.0907.02 - 2026-09-07

- Le chargement de l'arborescence d'un grand espace va maintenant jusqu'au bout au lieu de s'arrêter en chemin. Lire un espace entier demande environ deux minutes pour six mille pages, bien au-delà du délai par défaut et à quelques secondes près sous le plus élevé : cette lecture dispose donc de son propre budget, et si elle manque quand même de temps, le message indique combien de pages avaient été lues.
- La fenêtre de périmètre signale qu'une page est déjà suivie, pour que le choix se fasse en le sachant plutôt que d'être refusé ensuite.
- Companion refuse un Cortex plus ancien que celui qu'il embarque, et le dit, au lieu d'échouer plus tard sans explication.

Mettez Cortex et Companion à jour ensemble avec l'installeur combiné.

<!-- release:2026-0907-01 -->
## 2026.0907.01 - 2026-09-07

- Companion parle anglais. Son interface n'existait qu'en français, quelle que soit la langue de Windows ; elle suit désormais la langue de Windows et propose un choix explicite dans les Réglages, appliqué au prochain démarrage.
- Une langue que Companion ne fournit pas retombe sur l'anglais plutôt que sur le français.
- La documentation française nomme les commandes en français, accents compris, et la documentation anglaise les nomme en anglais, afin qu'une commande citée dans une page se retrouve à l'écran.

Mettez Cortex et Companion à jour ensemble avec l'installeur combiné.

<!-- release:2026-0907-00 -->
## 2026.0907.00 - 2026-09-07

- L'ajout d'une source Confluence répond en une seconde environ, quelle que soit la taille de l'espace. La mesure du périmètre ne parcourt plus l'espace page par page, ce qui prenait plus de trois minutes sur un grand espace et n'affichait rien du tout dans Companion.
- La fenêtre de périmètre est de nouveau lisible. Ses trois options s'affichaient dans la couleur de texte du système sur le fond sombre.
- Un délai dépassé le dit désormais. Le chargement d'une arborescence n'accuse plus la connexion réseau, et le conseil nomme le délai maximal réellement sélectionnable au lieu de suggérer une augmentation qui revient en arrière sans le dire.
- Les comptages de pages d'un espace entier peuvent varier de un. La page collée n'est plus comptée deux fois, et un espace où aucune page n'est visible affiche zéro au lieu de un.

Mettez Cortex et Companion à jour ensemble avec l'installeur combiné. Un déploiement Confluence dont la recherche ne renvoie pas de total ne peut pas mesurer un périmètre, et le dit maintenant au lieu de réessayer.

<!-- release:2026-0906-02 -->
## 2026.0906.02 - 2026-09-06

- Retrouvez et modifiez vos sources depuis Mes sources, avec recherche et arborescence.
- Vérifiez les pages et sous-pages concernées avant d'enregistrer ; mettez la recherche à jour maintenant ou plus tard.
- Annulez le dernier retrait pendant la session si la configuration est inchangée. Aucun original Confluence n'est supprimé.
- Suivez la disponibilité et reprenez une erreur avec Réessayer ou Reconnecter Confluence.

Mettez Cortex et Companion à jour ensemble avec l'installeur combiné. La recette utilisateur et les contrôles d'accessibilité natifs restent manuels.

<!-- release:2026-0906-01 -->
## 2026.0906.01 - 2026-09-06

- Companion propose un accueil guidé et un historique des opérations.
- Ajouter du contenu Confluence en collant un lien de page ou d'espace ; la connexion se fait dans le même écran si nécessaire.
- Vérifier le nombre de pages avant de confirmer le périmètre. Une annulation ou une erreur d'authentification préserve les sources configurées.
- La collecte guidée lance l'indexation seulement après une collecte réussie ; une fraîcheur inconnue reste explicite.
- Les aperçus de recherche permettent de copier les extraits et références ; la vérification des mises à jour est disponible à la demande.

Mettre Cortex et Companion à jour ensemble avec l'installeur combiné. Les essais avec compte Confluence réel, Narrator et DPI physique restent manuels.

<!-- release:2026-0906-00 -->
## 2026.0906.00 - 2026-09-06

- Companion propose un écran de recherche avec extraits, filtres et ouverture
  explicite de la source, via le nouveau contrat `cortex search --json`.
- La recherche peut être interrompue avec Échap et écarte les réponses aux critères
  modifiés. Les sources impossibles à ouvrir présentent une explication.
- Les saisies non enregistrées des réglages et de la programmation sont conservées
  au rechargement ; la fraîcheur et les actions de récupération sont accessibles.
- La génération publiée et la dernière indexation réussie observée sont
  distinguées dans Companion ; une preuve absente reste non confirmée.
- Les erreurs de journal ne bloquent plus les workers ; un défaut de purge
  après publication est signalé comme une maintenance dégradée.
- La recherche écarte les candidats lexicaux supprimés de Chroma et préserve
  les domaines locaux et collectés ayant des chemins identiques.
- Un corpus FR/EN, des benchmarks isolés et des tests de reprise complètent
  les validations. Le workflow `release-pair` vérifie deux SHA explicites.

Voir [le guide de validation](validation-recherche.md) pour les commandes et
les limites, notamment l'absence de validation manuelle Narrator/multi-écran.

<!-- release:2026-0904-03 -->
## 2026.0904.03 - 2026-09-04

- Lancer la suite de tests de Cortex sur un poste de développement n'écrit plus
  dans le vrai journal de Cortex, donc `cortex doctor` sur ce poste ne liste
  plus d'erreurs venues des fixtures de test.
- Cortex Companion : les deux preuves d'interopérabilité conservées sous
  `tests/interop` sont décrites dans le README, avec ce qu'elles vérifient et
  comment les lancer.

<!-- release:2026-0904-02 -->
## 2026.0904.02 - 2026-09-04

- `cortex sync` lancé depuis une console ou depuis `sync.bat` rend le même code
  de sortie que le mode `--json` : un sync partiel ou en échec ne se termine
  plus par `0` sans rien dire, et Ctrl+C arrête proprement avec le code `130`.
- Nouvelle commande `cortex search "votre question"` pour interroger l'index
  depuis la console, avec `--section` et `--top-k`. L'ancienne forme
  `cortex sync --search` reste acceptée.
- Chaque option de la ligne de commande est expliquée dans `--help`, et le
  message affiché quand aucun dossier n'est configuré renvoie vers
  `cortex setup`.
- Cortex Companion affiche un compteur de fichiers pendant la synchronisation
  locale au lieu d'une barre indéterminée ; il faut ce Cortex pour le voir.
- Companion : le PAT Confluence s'enregistre uniquement dans Réglages, les
  libellés de navigation et de boutons sont harmonisés, Entrée valide le champ
  en cours de saisie, un écran bloqué indique quel écran ouvrir, et un succès de
  programmation n'est plus affiché comme un avertissement.
- Les pages françaises de l'installeur retrouvent leurs accents.

<!-- release:2026-0904-01 -->
## 2026.0904.01 - 2026-09-04

- Le fichier de configuration Confluence écrit désormais les identifiants de
  page d'une seule façon. Ce sont des tables `[[spaces.pages]]`, et un espace
  configuré sans aucune page omet simplement la clef au lieu d'écrire une liste
  vide en ligne. Les fichiers écrits avant cette version continuent de
  fonctionner tels quels ; seul `selection = "subtree"` porte encore
  `pages = []`, parce que la clef y est obligatoire et que TOML ne sait pas
  écrire une liste de tables vide.

<!-- release:2026-0904-00 -->
## 2026.0904.00 - 2026-09-04

- Un espace Confluence qui ne collecte rien n'a plus l'air en bonne santé. Un
  espace dont la sélection de pages est vide est nommé dans le journal, compte
  à part des espaces qui ont produit des pages, et fait passer la santé de la
  source en dégradée. Auparavant il n'énumérait rien, ne journalisait rien,
  comptait comme un succès et laissait la santé à `ok` : un espace pouvait
  rester non indexé pendant des heures alors que tous les signaux disaient que
  la synchronisation s'était bien passée.
- Cortex Companion ne laisse plus un espace autorisé sans rien à collecter sans
  vous le dire. Autoriser un espace et ajouter sa page sont désormais un seul
  geste : si la page n'est pas ajoutée, Companion demande s'il faut garder un
  espace qui ne collectera rien, et le retire si vous refusez. Le premier
  lancement pose la même question, et retirer la dernière page d'une sélection
  aussi.
- Chaque carte d'espace indique ce que la dernière collecte a couvert : un
  espace à zéro page se lit comme tel, sans ouvrir un journal ni un fichier de
  configuration.

<!-- release:2026-0903-02 -->
## 2026.0903.02 - 2026-09-03

- Cortex Companion sait autoriser un nouvel espace Confluence depuis l'écran
  `Pages`. Collez l'URL de n'importe quelle page de l'espace, choisissez sa
  classification, confirmez : modifier `confluence.toml` à la main n'est plus
  le seul chemin. Seul l'écran de premier lancement en était capable, et il
  disparaît dès que le fichier existe.
- Ajouter une page d'un espace pas encore autorisé ne s'arrête plus sur une
  erreur. La carte est préremplie avec l'URL que vous venez de coller, elle
  nomme l'espace concerné, et la confirmer ajoute votre page dans la foulée.
- Les messages d'erreur ne se terminent plus par les lignes de journal écrites
  par Cortex pendant son travail. Seule la phrase qui vous est destinée reste.

<!-- release:2026-0903-01 -->
## 2026.0903.01 - 2026-09-03

- Le rapport de synchronisation compte désormais les documents sans corps
  indexable. Une page qui ne porte qu'une macro enfants de Confluence, ou aucun
  texte, était comptée comme ignorée avec les fichiers inchangés et n'était
  journalisée nulle part. Elle a maintenant son propre compteur et sa propre
  ligne de journal, donc elle est retrouvable.
- Cortex Companion arrête de suivre une synchronisation quand l'écran qui la
  suit est remplacé. L'écran abandonné continuait à lire l'état local en
  arrière-plan.
- Cortex Companion renomme trois couleurs de thème pour que chacune porte le
  nom du pinceau qui la lit. Aucun changement visible.

<!-- release:2026-0903-00 -->
## 2026.0903.00 - 2026-09-03

- Une erreur d'usage de la ligne de commande, par exemple une option mal
  tapée, sort désormais avec le code entrée invalide (6). Elle sortait avec 2,
  que Cortex Companion lit comme "une autre opération tient l'index".
- `cortex sync --search` ne s'arrête plus sur une console Windows incapable
  d'afficher un caractère de vos notes, par exemple un emoji. Le caractère est
  écrit sous forme de séquence d'échappement et la suite de la liste s'affiche.
- Cortex Companion retire neuf textes d'interface qu'aucun écran n'affichait.
  Aucun changement visible.

<!-- release:2026-0902-01 -->
## 2026.0902.01 - 2026-09-02

- Cortex Companion s'ouvre de nouveau normalement. La version `2026.0902.00`
  pouvait s'arrêter avant d'afficher sa fenêtre à cause d'une liaison invalide
  sur la barre de progression.
- En cas d'échec de démarrage inattendu, la boîte de dialogue indique maintenant
  le type et le message de l'exception, en plus du dossier local des journaux.
- La barrière de release ouvre désormais la fenêtre Companion complète afin de
  détecter cette catégorie d'échec WPF avant publication.

<!-- release:2026-0902-00 -->
## 2026.0902.00 - 2026-09-02

- Le jeton Confluence ne peut plus quitter l'instance que vous avez choisie. Une
  redirection HTTP vers un autre hôte est désormais refusée au lieu d'être suivie
  avec l'en-tête d'authentification.
- L'adresse Confluence doit maintenant être en `https`, sauf pour une instance
  locale de test. Une adresse en clair exposait le jeton sur le réseau. Companion
  le signale dès que vous collez l'URL de la première page.
- Companion permet enfin d'interrompre une collecte en cours. Le bouton
  `Interrompre` demande confirmation, annonce ce qui va se passer, puis arrête
  l'opération. La génération déjà publiée reste intacte.
- Fermer Companion pendant une opération demande maintenant confirmation, et
  rappelle que l'opération continue en arrière-plan.
- `Collecter Confluence` est remonté sur la carte principale de `Base locale`,
  à côté de la synchronisation locale, au lieu d'être caché sous les options
  avancées.
- `F5` recharge l'écran courant et `Ctrl+S` enregistre depuis les Réglages. Le
  raccourci est rappelé dans l'infobulle du bouton.
- Les bordures de Companion sont plus lisibles : leur contraste passait sous le
  seuil d'accessibilité sur les lignes mises en avant.
- `cortex --help` décrit maintenant chaque sous-commande, et `cortex sync --help`
  affiche une ligne d'usage que vous pouvez recopier telle quelle.
- `cortex setup --kb-path` permet une installation sans invite sans avoir à
  définir une variable d'environnement au préalable.

<!-- release:2026-0901-05 -->
## 2026.0901.05 - 2026-09-01

- Quand vous collez une URL de page, Companion compte maintenant la page seule,
  son arborescence et l'espace entier avant d'enregistrer le choix. Si la page a
  des descendants, l'arborescence est sélectionnée et recommandée par défaut.
- Chaque choix affiche le nombre de pages, une estimation du stockage, son
  emplacement physique et la rétention configurée. Le champ `target` est
  clairement présenté comme un préfixe logique, avec un bouton pour ouvrir la
  génération courante.
- Une collecte manuelle démarre toujours immédiatement. Une modification du
  périmètre invalide aussi la cadence des exécutions automatisées.
- Pendant une collecte longue, Companion affiche la phase et la progression
  chiffrée. Après la collecte, un périmètre trop étroit signale les descendants
  exclus et propose de passer à l'arborescence en un clic.
- Un rejet par `failure_threshold` explique maintenant le nombre et le taux
  d'échecs, le seuil appliqué et les actions possibles. Les anciens dossiers
  temporaires Confluence orphelins sont nettoyés prudemment au démarrage.

<!-- release:2026-0901-04 -->
## 2026.0901.04 - 2026-09-01

- Cette version de remplacement publie les correctifs Confluence de
  `2026.0901.03`, dont la construction avait été bloquée avant publication.
- L'installeur fournit automatiquement le convertisseur console et Companion
  répare les configurations existantes sans demander de chemin à l'utilisateur.
- La fabrication vérifie maintenant localement la source, les tests et la
  capacité `--probe` du convertisseur avant de l'inclure dans l'installeur.

<!-- release:2026-0901-03 -->
## 2026.0901.03 - 2026-09-01

- L'installeur fournit maintenant le vrai convertisseur Confluence console.
  Une installation standard ne demande plus aucun chemin de convertisseur.
- Companion vérifie le convertisseur en moins de cinq secondes avant de
  l'enregistrer. L'application graphique `ConfluenceRAGBuilder.exe` est refusée
  immédiatement au lieu d'ouvrir une fenêtre puis d'attendre sans résultat.
- Les fichiers `confluence.toml` schema v2 créés sans `console_path` sont
  réparés automatiquement et atomiquement au premier chargement.
- Les échecs indiquent le chemin effectif du convertisseur dans les journaux,
  et les dossiers temporaires `cortex-confluence-*` sont supprimés sur tous les
  chemins de sortie.

<!-- release:2026-0901-02 -->
## 2026.0901.02 - 2026-09-01

- Le délai choisi dans `Réglages` s'applique maintenant à toutes les commandes
  courtes lancées par Companion : connexion, lecture de la configuration Cortex
  et gestion des pages Confluence.
- Sur un poste lent, choisir 60 ou 120 secondes puis `Enregistrer et connecter`
  empêche Companion d'interrompre `cortex.exe` pendant son démarrage.
- Un vrai dépassement de délai est maintenant annoncé clairement avec l'action
  à effectuer. Il n'est plus masqué par le message trompeur `Le CLI a refuse la
  lecture`.
- Les réglages existants sont repris automatiquement ; aucun TOML ni PAT ne doit
  être ressaisi après la mise à jour.

<!-- release:2026-0901-01 -->
## 2026.0901.01 - 2026-09-01

- La première configuration Confluence se fait maintenant directement dans
  `Pages Confluence`. Collez l'URL d'une page, choisissez la date d'expiration
  du PAT et la classification, puis cliquez sur `Initialiser et ajouter la page`.
- Companion détecte l'adresse de l'instance et la clé d'espace dans les URL qui
  les exposent. Les anciennes URL `viewpage.action` et les liens courts restent
  acceptés ; il suffit alors de saisir la clé d'espace affichée dans Confluence.
- Le fichier `confluence.toml` est créé de façon verrouillée, validée et atomique.
  Le PAT reste uniquement dans le Gestionnaire d'identifiants Windows protégé
  par DPAPI ; il n'est jamais écrit dans ce fichier.
- Le convertisseur externe peut être sélectionné dans le même écran. Il est
  facultatif pour gérer les pages, mais reste requis pour lancer leur collecte.

<!-- release:2026-0901-00 -->
## 2026.0901.00 - 2026-09-01

- Le PAT Confluence peut maintenant être enregistré dès la première ouverture,
  même avant la création de `confluence.toml`. Companion utilise alors la même
  cible Windows par défaut que Cortex : `cortex-spike`.
- Tant que `confluence.toml` n'existe pas, l'ajout de pages reste désactivé et
  l'écran indique le prérequis au lieu de lancer une commande vouée à échouer.
  Une actualisation suffit à réactiver l'action après création du fichier.
- Une configuration incomplète est maintenant signalée comme invalide avec le
  détail utile (`base_url` ou `auth_expires_at` manquant), au lieu du message
  générique `La CLI a refuse la lecture`.

<!-- release:2026-0831-01 -->
## 2026.0831.01 - 2026-08-31

- `Réglages > Authentification Confluence` propose maintenant un champ masqué
  pour le Personal Access Token (PAT). Configurez d'abord Confluence, puis
  enregistrez le PAT avant la première collecte ou lors de son renouvellement.
- Companion lit le `credential_target` configuré et stocke le PAT pour le
  compte Windows courant dans le Gestionnaire d'identifiants Windows, protégé
  par DPAPI. Le secret n'est jamais écrit dans les réglages Companion, le
  fichier TOML Confluence ou les journaux.
- La commande `cortex confluence store-credential` reste disponible pour
  l'administration en ligne de commande et utilise la même entrée sécurisée.

<!-- release:2026-0831-00 -->
## 2026.0831.00 - 2026-08-31

- Sur un ordinateur lent, `Réglages` permet maintenant de choisir combien de
  temps Companion attend le démarrage de Cortex : 15, 30, 60 ou 120 secondes.
  La valeur par défaut est 30 secondes.
- La vérification de version de Cortex ne charge plus les modèles hors ligne.
  La connexion initiale est donc plus rapide, même si un délai plus long reste
  disponible pour les postes où Cortex met davantage de temps à démarrer.
- Si Cortex ne répond toujours pas avant la limite choisie, Companion reste en
  lecture seule et l'écran Pages ne lance pas Cortex une seconde fois.

<!-- release:2026-0827-03 -->
## 2026.0827.03 - 2026-08-27

- Correction : l'écran Pages affichait une erreur de réponse invalide dès qu'un
  espace passait en mode sous-arbre. Ses racines n'étaient pas transmises à
  l'interface. Mettez à jour avant d'utiliser le mode sous-arbre introduit en
  2026.0827.02.

<!-- release:2026-0827-02 -->
## 2026.0827.02 - 2026-08-27

- Un troisième mode de collecte arrive : le sous-arbre. Chaque page listée
  devient une racine, et Cortex collecte aussi toutes ses pages descendantes.
  Utile quand vous voulez une branche entière d'un espace sans prendre l'espace
  complet.
- L'arborescence est résolue à chaque collecte, pas figée dans le fichier : les
  pages ajoutées plus tard sous une racine sont reprises automatiquement.
- Dans Companion, le bouton de changement de mode fait maintenant le tour des
  trois modes : espace entier, puis pages explicites, puis sous-arbre. En
  passant de pages à sous-arbre, vos pages déjà listées deviennent les racines.
- Une racine de sous-arbre se retire comme n'importe quelle page explicite.

<!-- release:2026-0827-01 -->
## 2026.0827.01 - 2026-08-27

- Une case "Forcer la collecte" permet désormais de lancer une collecte
  Confluence sans attendre l'échéance planifiée par Cortex. Auparavant, une
  collecte déjà réussie dans l'intervalle bloquait le bouton jusqu'à
  l'échéance, sans recours depuis l'interface.
- Le message affiché dans ce cas explique ce qui se passe et indique la case à
  cocher, au lieu de présenter un code de sortie brut à côté des vraies
  erreurs.

<!-- release:2026-0827-00 -->
## 2026.0827.00 - 2026-08-27

- Ajouter une page Confluence accepte maintenant l'adresse que le navigateur
  affiche sur les versions récentes de Confluence, de la forme
  `/spaces/ESPACE/pages/ID/Titre`. Il n'est plus nécessaire de retrouver l'ID
  numérique à la main. Les autres formes déjà reconnues continuent de
  fonctionner.
- Coller l'adresse d'un accueil d'espace, et non d'une page, indique désormais
  ce qui est attendu au lieu d'un simple refus.
- Quand la page appartient à un espace absent du fichier de configuration,
  Companion explique que l'espace doit d'abord y être déclaré, et qu'il ne le
  crée pas lui-même.

<!-- release:2026-0808-00 -->
## 2026.0808.00 - 2026-08-08

- Un seul installeur Windows fournit maintenant Cortex, les modèles hors ligne
  et Cortex Companion. Aucun Python ni runtime .NET séparé n'est requis.
- Companion devient le parcours recommandé sans terminal : `Réglages` détecte
  Cortex et permet de choisir le dossier documentaire ; `Base locale` puis
  `Synchroniser les documents locaux` lancent et suivent une synchronisation.
- L'export, l'import et le retour arrière des bases sont reportés hors de cette
  release. L'index local peut être reconstruit depuis le Vault et les sources
  configurées en relançant une synchronisation.
- Les utilisateurs Python avancés peuvent installer le paquet public
  `cortex-local-rag` depuis PyPI. Les releases publient aussi la déclaration du
  serveur dans le registre MCP.
- La chaîne de release construit et teste l'installeur unifié avant de publier
  les paquets et artefacts.

<!-- release:notice-2026-08-06 -->
## Avis du 2026-08-06 - historique publié réécrit

L'historique publié de Cortex a été réécrit le 2026-08-06. Sept commits d'avril
exposaient une adresse email personnelle dans les champs auteur et committer,
et six trailers exposaient une seconde adresse. Les adresses ne sont pas
reproduites ici.

Tous les identifiants de commit ont changé. Un clone créé avant le 2026-08-06
diverge maintenant de `origin/main`. Le moyen le plus simple est de refaire un
clone. Sinon :

```console
git fetch origin
git reset --hard origin/main
```

Attention : `git reset --hard` détruit les modifications locales. Sauvegardez
d'abord tout travail à conserver.

Aucun octet de contenu n'a changé et cette réécriture ne modifie aucun
comportement. Les 121 arbres sont byte-identiques dans le même ordre, les dates
auteur et committer sont inchangées, et `git fsck` a rendu le code 0. Les cinq
tags ont été repointés. Les cinq Releases GitHub et leurs artefacts restent
téléchargeables.

<!-- release:2026-0805-00 -->
## 2026.0805.00 - 2026-08-05

- Cortex peut maintenant produire des générations documentaires atomiques,
  suivre leur fraîcheur et indexer les documents de la génération publiée.
- Le writer Confluence optionnel collecte seulement les espaces ou pages
  autorisés, conserve les artefacts source et publie le Markdown par génération.
- Le writer gère les pages vides, nettoie les noms de pièces jointes et regroupe
  les conversions en lots.
- La sélection de pages, les mutations atomiques de configuration et une
  surface CLI lisible par une interface externe sont disponibles.
- Les métadonnées de recherche v2 ajoutent des filtres structurés et une
  migration réversible avec sauvegarde et restauration.
- Antigravity et LM Studio rejoignent les clients MCP détectés par le setup.
- L'installeur ferme l'application avant remplacement et refuse de continuer si
  sa compilation échoue. Les invites du setup expliquent mieux leurs effets.
- Les dépendances MCP corrigent CVE-2026-52869, CVE-2026-52870 et
  CVE-2026-59950. Les releases fournissent des checksums et une attestation de
  provenance.
- Une FAQ, une spécification publique et les guides FR/EN couvrent ces nouveaux
  parcours.

<!-- release:2026-0716-01 -->
## 2026.0716.01 - 2026-07-16

- L'installeur Windows embarque un modèle hors ligne épinglé.
- Le runtime vérifie le manifeste du modèle avant de le charger.

<!-- release:2026-0716-00 -->
## 2026.0716.00 - 2026-07-16

- La documentation met en avant l'installeur Windows et les binaires autonomes.
- Le setup enregistre les clients MCP avant l'indexation initiale. Un échec de
  cette indexation n'annule plus l'enregistrement des clients.
- Le runtime package utilise le magasin de certificats du système, notamment
  pour les autorités d'entreprise.

<!-- release:2026-0715-01 -->
## 2026.0715.01 - 2026-07-15

- Un installeur Windows Inno Setup est disponible.
- L'indexation de tout le dossier devient le choix par défaut.
- Une réinstallation peut conserver ou réinitialiser l'état Cortex.
- `cortex unregister` retire les entrées Cortex des clients MCP.

<!-- release:2026-0715-00 -->
## 2026.0715.00 - 2026-07-15

Première version publique : recherche locale multilingue, indexation hybride
vectorielle et lexicale, synchronisation incrémentale, outils MCP, setup et
diagnostic, documentation FR/EN et binaires autonomes.

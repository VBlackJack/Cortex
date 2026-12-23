# Installation Windows

**Français** | [English](../en/windows-install.md)

[Retour au sommaire](index.md)

L'installeur Windows est la voie recommandée pour utiliser Cortex sans Python
et sans terminal. Le même fichier installe la CLI Cortex, les modèles hors
ligne et Cortex Companion, l'interface graphique. Il ajoute Cortex au PATH et
configure les clients MCP pris en charge.

## Installation guidée

1. Télécharger `Cortex-Setup.exe` et `SHA256SUMS` depuis la
   [GitHub Release](https://github.com/VBlackJack/Cortex/releases) souhaitée.
2. Dans PowerShell, exécuter
   `Get-FileHash .\Cortex-Setup.exe -Algorithm SHA256`, puis vérifier que
   l'empreinte correspond exactement à la ligne `Cortex-Setup.exe` de
   `SHA256SUMS`.
3. Double-cliquer seulement après cette vérification. Tant que le binaire
   n'est pas signé, SmartScreen peut encore afficher un avertissement d'éditeur
   inconnu ; choisir alors `Informations complémentaires`, puis
   `Exécuter quand même`.
4. Choisir le dossier de base de connaissances. Le défaut est
   `%USERPROFILE%\Documents\Cortex-KB` ; il peut rester vide au départ.
5. Par défaut, Cortex choisit `Tout indexer dans ce dossier` et le mode service
   partagé. Cocher `Personnaliser les options avancées` sur la page du dossier
   uniquement pour passer en `Organiser en sections` (`knowledge`,
   `projects`, `notes`) ou modifier le mode de démarrage.
6. Sur la page de fin, laisser `Lancer Cortex Companion` coché et cliquer sur
   `Terminer`. L'installation ne lance jamais l'indexation.
7. Dans Companion, cliquer sur `Mettre à jour mes documents` depuis l'écran
   `Accueil` au moment souhaité (ou ouvrir `Synchronisation`). La durée dépend
   du nombre et de la taille des documents ; suivre le résultat dans cet écran.
   Redémarrer ensuite les applications IA enregistrées.

L'installation ne demande pas de droits administrateur. Cortex est installé
dans `%LOCALAPPDATA%\Programs\Cortex`. Les nouveaux terminaux ouverts après
l'installation voient la commande `cortex` dans le PATH.

`cortex.exe` est construit sous forme de dossier : il est accompagné d'un
dossier `_internal` qui contient le moteur Python et ses bibliothèques, si bien
que rien n'est extrait dans `%TEMP%` au démarrage. L'archive portable
`cortex-windows-x64.zip` se décompresse de la même façon, dans un dossier
`cortex\` qui contient `cortex.exe`, `_internal\` et `licenses\`. Garder ces
éléments ensemble et lancer `cortex\cortex.exe`, ou ajouter le dossier `cortex`
au PATH ; copier `cortex.exe` seul ne fonctionne pas.

L'installeur embarque Cortex Companion, le convertisseur Confluence console et
les modèles FastEmbed/ONNX vérifiés par manifeste. La première synchronisation
fonctionne donc hors ligne et ne télécharge aucun modèle. Le corpus et l'index
restent locaux.

### Première configuration Confluence

Après la connexion de Companion à Cortex :

1. Dans `Réglages`, enregistrer le PAT Confluence masqué.
2. Dans `Mes sources`, choisir `Ajouter une source`, puis coller l'URL complète d'une page.
3. Choisir l'expiration du PAT et la classification, puis vérifier la clé
   d'espace détectée.
4. Cliquer sur `Voir les documents à ajouter`, puis confirmer la page.

Companion crée et valide `%APPDATA%\Cortex\confluence.toml`. Aucune édition
manuelle n'est nécessaire. Le PAT reste dans le Gestionnaire d'identifiants
Windows protégé par DPAPI et n'est pas copié dans le TOML.
Le convertisseur livré est sélectionné et validé automatiquement. Les options
avancées permettent uniquement aux développeurs de tester un autre binaire.

## Utilisation sans terminal

Cortex Companion est ajouté au menu Démarrer et s'ouvre après l'installation
guidée. Pour le premier usage :

1. Ouvrir `Réglages`. Companion détecte normalement le `cortex.exe` installé
   dans le dossier parent de la même installation Cortex. Si le chemin doit
   être corrigé, choisir
   `%LOCALAPPDATA%\Programs\Cortex\cortex.exe`, puis `Enregistrer et connecter`.
   Sur un poste lent, choisir aussi un délai maximal des commandes Cortex de
   15, 30, 60 ou 120 secondes ; le défaut est 30 secondes. Depuis
   `2026.0901.02`, cette valeur s'applique à la vérification de compatibilité,
   à la lecture des réglages Cortex et aux commandes `Mes sources`. Si le
   délai est dépassé, Companion garde les mutations désactivées et indique de
   revenir dans `Réglages` pour augmenter la valeur.
2. Vérifier le `Dossier de la base de connaissances`. Pour le changer, choisir
   un dossier existant, puis `Enregistrer le dossier`.
3. Ajouter les documents dans ce dossier.
4. Cliquer sur `Mettre à jour mes documents` depuis `Accueil` (ou ouvrir
   `Synchronisation` et choisir `Synchroniser les documents locaux`). L'écran
   reste utilisable pour suivre le résultat et consulter les détails en cas
   d'échec.

Companion suit la langue et le thème de Windows. Pour les modifier, ouvrir
`Apparence et langue` dans `Réglages` ; `Suivre Windows` rétablit le défaut. Un
changement de langue s'applique au prochain démarrage de Companion.

Deux raccourcis techniques restent disponibles dans le menu Démarrer :

- `Cortex Sync` indexe les nouveaux documents et garde la console ouverte pour
  afficher le résultat.
- `Cortex Doctor` vérifie l'installation et garde également le résultat visible.

## Installation silencieuse

Pour un déploiement automatisé par utilisateur :

```powershell
Cortex-Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /KBPATH="C:\Docs\Cortex-KB"
```

Le mode silencieux crée le dossier si nécessaire, installe Cortex et Companion,
et enregistre les clients, mais ne lance pas Companion et n'indexe aucun
document. L'ancienne option `/INDEX` est refusée avant l'installation. Lancer
la synchronisation séparément après la fin réussie de l'installeur :

```powershell
$installation = Start-Process .\Cortex-Setup.exe -ArgumentList '/VERYSILENT /SUPPRESSMSGBOXES /KBPATH="C:\Docs\Cortex-KB"' -Wait -PassThru -WindowStyle Hidden
if ($installation.ExitCode -ne 0) { throw "Cortex installation failed." }
& "$env:LOCALAPPDATA\Programs\Cortex\cortex.exe" sync
if ($LASTEXITCODE -ne 0) { throw "Cortex synchronization failed." }
```

Le défaut silencieux est `/INDEXMODE=whole`. Le serveur partagé est aussi le
défaut (`/SERVERMODE=shared` : un démon par utilisateur sert tous les clients
MCP). Passer `/SERVERMODE=per-client` pour garder un serveur par client. Toute
autre valeur arrête l'installation avec une erreur ; omettre le paramètre choisit
le mode partagé :

```powershell
Cortex-Setup.exe /VERYSILENT /KBPATH="C:\Docs\Cortex-KB" /SERVERMODE=per-client
```

L'assistant interactif propose le même choix dans ses options avancées. Ce
défaut de l'installeur diffère du défaut de la configuration (`per-client`) qui
s'applique quand aucun installeur n'a tourné. Pour le mode avancé :

```powershell
Cortex-Setup.exe /VERYSILENT /KBPATH="C:\Docs\Cortex-KB" /INDEXMODE=sections /SECTIONS="knowledge,projects,notes"
```

Pour appliquer un profil d'équipe partageable (sans secret) juste après la
configuration initiale, ajouter `/PROFILE` (l'installeur s'arrête avant toute
modification seulement si le fichier est absent ou si son chemin contient un
guillemet double ; le contenu du fichier est vérifié après la copie) :

```powershell
Cortex-Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /KBPATH="C:\Docs\Cortex-KB" /PROFILE="C:\Deploy\team-profile.toml"
```

L'installeur applique le profil avec `--allow-connection-change` :
l'administrateur qui fournit `/PROFILE` accepte explicitement tout `base_url` ou
`credential_target` Confluence qu'il définit, y compris le remplacement d'une
valeur existante.

Le processus retourne un code non nul si la configuration automatique échoue. Le
profil n'est alors pas appliqué : lancer `cortex profile apply "<fichier>"` après
correction du problème.

Chaque nom passé à `/SECTIONS` doit être le nom d'un seul dossier. L'installeur
retire les espaces autour des noms, ignore les éléments vides et refuse un nom
tel que `..` ou `docs/2026` avant toute modification.

## Mise à jour

Lancer un `Cortex-Setup.exe` plus récent sur une installation existante la met
à jour sur place. Avec le choix par défaut Garder (voir Réinstallation et
remise à zéro plus bas), elle conserve la configuration, l'index et le dossier
de documents.

Les applications IA peuvent rester ouvertes. L'installeur ferme Cortex, le
signale à la fin et dans son journal, et il faut alors redémarrer ces
applications pour utiliser de nouveau Cortex. Si un élément du dossier
d'installation bloque la mise à jour, l'installeur le nomme, remet la version
précédente en place et dit si cela a réussi.

L'installeur ne démarre pas pendant l'indexation des documents. Il ne voit que le
verrou d'index standard : avec `write_lock_path` ou `CORTEX_WRITE_LOCK_PATH`,
attendre soi-même la fin de la mise à jour.

Lancer l'installeur depuis l'Explorateur de fichiers, pas depuis une application
IA : il refuse de s'y exécuter, car Cortex serait installé à un endroit que les
autres programmes ne voient pas.

Les codes de sortie d'une mise à jour silencieuse :

- `7` : l'installeur a refusé avant toute modification, par exemple pendant
  l'indexation des documents ;
- `3` : un élément du dossier d'installation était en cours d'utilisation, ou une
  indexation a commencé entre-temps ; la version précédente est conservée et le
  journal dit pourquoi ;
- `20` : la nouvelle version est installée, mais la configuration automatique a
  échoué. Lancer Cortex Doctor.

## Réinstallation et remise à zéro

Si `%APPDATA%\Cortex\config.toml` existe déjà, l'assistant propose deux choix :

- `Garder ma configuration` est le défaut prudent. Le dossier, le mode et
  l'index existants sont conservés, et rien n'est indexé. Une mise à jour
  réenregistre les clients qui utilisent déjà Cortex ; une installation après
  une désinstallation les connecte tous de nouveau.
- `Reinitialiser` supprime uniquement la configuration Cortex et les données
  générées sous `%LOCALAPPDATA%\Cortex`, puis applique le dossier et le mode
  choisis dans l'assistant. Le dossier de documents n'est jamais supprimé.

Fermer les applications IA avant une réinitialisation : un serveur actif peut
tenir l'index ouvert et faire échouer proprement l'opération. En silencieux,
le défaut reste Keep ; `/RESETCONFIG` demande explicitement le reset :

```powershell
Cortex-Setup.exe /VERYSILENT /RESETCONFIG /KBPATH="C:\Docs\Cortex-KB" /INDEXMODE=whole
```

## Désinstallation

Après une mise à jour interrompue (coupure de courant, installeur arrêté à la
main), relancer l'installeur avant de désinstaller.

Désinstaller Cortex depuis `Parametres > Applications`. Pendant l'indexation des
documents, le désinstalleur demande s'il faut continuer ; une désinstallation
silencieuse attend quelques secondes puis continue. Le désinstalleur :

- supprime la tâche planifiée de Companion, seulement si son jeton
  d'appartenance correspond ; une tâche absente ou étrangère n'est jamais
  supprimée ;
- arrête le service partagé (`cortex daemon stop`) ;
- lance `cortex unregister --yes --clients all` avant de supprimer le binaire ;
- supprime les fichiers installés, dont les modèles hors ligne sous
  `%LOCALAPPDATA%\Cortex\models`, et le dossier du démon
  `%LOCALAPPDATA%\Cortex\daemon` ;
- retire uniquement sa propre entrée du PATH utilisateur.

La configuration Cortex, les réglages locaux de Companion, l'index et le
dossier de documents sont conservés afin de ne jamais détruire des données
utilisateur pendant une désinstallation. Lancer `cortex purge` avant la
désinstallation pour supprimer aussi la configuration Cortex et l'index.

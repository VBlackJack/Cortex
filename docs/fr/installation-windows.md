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
2. Vérifier le fichier avant de le lancer. Dans PowerShell, exécuter
   `Get-FileHash "$HOME\Downloads\Cortex-Setup.exe" -Algorithm SHA256` (changer
   le dossier si le fichier est ailleurs). Ouvrir `SHA256SUMS` avec le Bloc-notes
   et trouver la ligne qui se termine par `Cortex-Setup.exe`. Les deux codes
   doivent être identiques ; majuscules ou minuscules, cela ne compte pas.
3. Double-cliquer seulement après cette vérification. Tant que le binaire
   n'est pas signé, SmartScreen peut encore afficher un avertissement d'éditeur
   inconnu ; choisir alors `Informations complémentaires`, puis
   `Exécuter quand même`.
4. À la page `Dossier de base de connaissances`, choisir votre dossier. Le
   défaut est `%USERPROFILE%\Documents\Cortex-KB` ; il peut rester vide au
   départ.
5. Sur la même page, laisser
   `Personnaliser les options avancées (sections, mode de démarrage)` décoché :
   Cortex cherchera dans tout le dossier et utilisera un seul service partagé en
   arrière-plan. Le cocher seulement pour choisir, aux pages suivantes,
   `Organiser en sections (avancé)` (`knowledge`, `projects`, `notes`) ou
   `Instance séparée par outil d'IA`.
6. Si votre équipe vous a donné un fichier de profil, le choisir à la page
   `Profil d'équipe (facultatif)`. Sinon, laisser vide.
7. À la page `Dossier de destination`, ne rien changer : c'est le dossier du
   programme, pas celui de vos documents. Cliquer sur `Suivant`, puis sur
   `Installer`.
8. Sur la dernière page, laisser `Exécuter Cortex Companion` coché et cliquer sur
   `Terminer`. L'installation ne lance jamais l'indexation.
9. Dans Companion, cliquer sur `Mettre à jour mes documents` depuis `Accueil`
   (ou ouvrir `Synchronisation`). Fermer ensuite vos outils d'IA et les rouvrir.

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

Une seule voie, dans Companion :

1. Ouvrez `Mes sources`.
2. Cliquez sur `Ajouter des pages Confluence`.
3. Collez le lien d'une page ou d'un espace, vérifiez `Type de documents`
   (`Professionnel - confidentiel` ou `Personnel - non sensible`), puis cliquez
   sur `Voir les documents à ajouter`.
4. Saisissez votre jeton d'accès Confluence et sa date d'expiration, puis cliquez
   sur `Enregistrer et continuer`.
5. Choisissez ce qu'il faut ajouter, puis cliquez sur
   `Enregistrer et mettre à jour`. Companion télécharge les pages et met la
   recherche à jour.
6. Seulement si vous avez cliqué sur `Enregistrer pour plus tard` : cliquez sur
   `Mettre à jour mes documents` dans `Mes sources` quand vous êtes prêt.

Companion écrit lui-même les réglages. Windows protège le jeton ; Cortex ne
l'écrit dans aucun fichier.

## Utilisation sans terminal

Cortex Companion est dans le menu Démarrer.

1. L'installeur a déjà demandé votre dossier. Pour le changer : `Réglages` >
   `Dossier de documents` > `Parcourir`, choisissez un autre dossier, puis
   `Enregistrer le dossier` (ce bouton n'apparaît qu'après un changement).
2. Ajoutez-y vos documents.
3. Ouvrez `Synchronisation` et cliquez sur `Mettre à jour mes documents`.
4. Vérifiez vos outils d'IA : `Réglages` > `Outils d'IA` > `Vérifier` (ou
   `Vérifier de nouveau`). Si `Connecter mes outils d'IA` est affiché, cliquez
   dessus.

Si Companion ne trouve pas Cortex, choisissez
`%LOCALAPPDATA%\Programs\Cortex\cortex.exe` dans `Réglages`, puis cliquez sur
`Enregistrer et connecter`.

Le menu Démarrer contient aussi `Cortex Sync` (met à jour les documents) et
`Cortex Doctor` (vérifie l'installation). Les deux gardent leur résultat visible.

## Installation silencieuse

Pour un déploiement automatisé par utilisateur :

```powershell
Cortex-Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /KBPATH="C:\Docs\Cortex-KB"
```

Le mode silencieux crée le dossier si nécessaire, installe Cortex et Companion,
et enregistre les clients, mais ne lance pas Companion et n'indexe aucun
document. Quand une configuration existe déjà, `/KBPATH`, `/INDEXMODE`,
`/SECTIONS` et `/SERVERMODE` n'ont aucun effet : voir [Réinstallation et remise
à zéro](#réinstallation-et-remise-à-zéro). L'ancienne option `/INDEX` est
refusée avant l'installation. Lancer la synchronisation séparément après la fin
réussie de l'installeur :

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

La première mise à jour des documents après une montée de version peut tout
relire. C'est une seule fois, et la recherche continue de fonctionner pendant ce
temps. Sur un index créé par une version précédente, `cortex status` et Companion
ne peuvent pas confirmer que vos documents sont à jour avant cette mise à jour.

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

- `Garder ma configuration Cortex actuelle (recommandé)` est le défaut. Le
  dossier, le mode et l'index restent, et rien n'est indexé. Une mise à jour
  réenregistre les outils d'IA qui utilisent déjà Cortex ; une installation après
  une désinstallation les connecte tous de nouveau.
- `Réinitialiser la configuration et effacer l'index généré` supprime `config.toml`, l'index, les journaux, les chiffres d'usage et les
  pages Confluence téléchargées. Il dit quand des pages sont supprimées. Les
  réglages Confluence restent. Le dossier et le mode choisis dans l'assistant
  sont ensuite appliqués.

Ce qu'une réinitialisation ne touche jamais :

- vos documents ;
- les fichiers de modèles utilisés (`models`). Les anciennes copies de
  `models.retired*` sont supprimées ;
- les fichiers de `%LOCALAPPDATA%\Cortex` que Cortex ne reconnaît pas, même dans
  ses propres dossiers : ils sont conservés et nommés (`Kept (not created by Cortex)`). Un fichier à
  vous dans `models` reste aussi, mais n'est pas nommé ;
- un index ou des pages téléchargées que vous avez placés hors de ce dossier. La
  réinitialisation nomme un ancien index
  (`The previous index was not deleted`). Ce dossier peut aussi contenir vos
  documents. Pour retirer l'index, supprimez seulement les fichiers et dossiers
  listés entre les parenthèses, jamais le dossier lui-même.

Une réinitialisation est refusée, et rien n'est supprimé, quand :

- votre dossier de documents ou un dossier de section est dans
  `%LOCALAPPDATA%\Cortex` ;
- les réglages ne disent pas où sont vos documents (`config.toml` absent, abîmé
  ou sans dossier), et ce dossier contient quelque chose que Cortex n'a pas
  créé ;
- `config.toml` ne peut pas être modifié (lecture seule, ou tenu par un
  programme) ;
- `%LOCALAPPDATA%\Cortex` ou `%APPDATA%\Cortex` est un lien ou un volume monté ;
- un téléchargement de pages Confluence est en cours ;
- un outil d'IA a l'index ouvert.

Le message dit quoi faire.

Une réinitialisation arrête elle-même le service partagé Cortex. Si quelque chose
le retient encore, rien n'est supprimé : fermez vos outils d'IA, lancez
`cortex daemon stop --wait`, puis recommencez.

Si la réinitialisation ou la configuration échoue, une fenêtre de message dit
pourquoi avant la dernière page : lisez-la avant de la fermer. Le journal de
l'installeur contient la sortie de la configuration. Avec `/SUPPRESSMSGBOXES`,
seul le journal le dit.

Une installation silencieuse garde la configuration. `/RESETCONFIG` demande une
réinitialisation (avec une fenêtre, elle est seulement présélectionnée : votre
choix sur la page l'emporte) :

```powershell
Cortex-Setup.exe /VERYSILENT /RESETCONFIG /KBPATH="C:\Docs\Cortex-KB" /INDEXMODE=whole
```

Sans l'installeur :

```powershell
cortex setup --reset
```

## Désinstallation

Après une mise à jour interrompue (coupure de courant, installeur arrêté à la
main), relancez l'installeur avant de désinstaller.

**Pour retirer seulement le programme :**

1. Ouvrez `Paramètres > Applications` dans Windows.
2. Désinstallez Cortex.

Pendant l'indexation des documents, le désinstalleur demande s'il faut
continuer ; une désinstallation silencieuse attend quelques secondes puis
continue. Le désinstalleur :

- supprime la tâche planifiée de Companion, seulement si son jeton
  d'appartenance correspond ; une tâche absente ou étrangère n'est jamais
  supprimée ;
- arrête le service partagé (`cortex daemon stop`) ;
- lance `cortex unregister --yes --clients all` avant de supprimer le binaire ;
- supprime les fichiers installés, dont les modèles hors ligne sous
  `%LOCALAPPDATA%\Cortex\models`, et le dossier du démon
  `%LOCALAPPDATA%\Cortex\daemon` ;
- retire uniquement sa propre entrée du PATH utilisateur.

Vos documents, vos réglages et l'index sont conservés.

**Pour supprimer aussi les données**, faites ceci **avant** de désinstaller :

1. Fermez vos outils d'IA. Un outil ouvert relance Cortex et recrée son dossier.
2. Regardez ce qui serait supprimé :

```powershell
cortex purge --dry-run
```

3. Supprimez. Cortex affiche le plan et demande de taper `purge` :

```powershell
cortex purge
```

Vos documents ne sont jamais supprimés.

`cortex purge` supprime ce que Cortex a écrit : les réglages, l'index, les
journaux, les pages Confluence téléchargées et le jeton Confluence enregistré.

Il conserve les modèles téléchargés (`--include-models` les supprime) et vos
propres fichiers, où qu'ils soient, listés sous `Kept:`. Il ne supprime rien quand un fichier de
réglages est illisible.

Quelque chose de Cortex peut rester : un lecteur non branché
(`Cannot be reached:`), un index dans votre dossier de documents, un lien. Les
réglages restent alors aussi, et chaque ligne dit comment finir :

1. Faites ce que la ligne indique.
2. Relancez `cortex purge`.

Déjà désinstallé ? Réinstallez Cortex, puis lancez `cortex purge` : la commande
ne supprime que ce que Cortex a écrit.

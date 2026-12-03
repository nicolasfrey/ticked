# Ticked — note de conception

Nom provisoire. Client Microsoft To Do natif pour Linux (GNOME), open source (GPL-3.0-or-later).

## But (validé par le mainteneur le 01-02/12/2026)

Un client Microsoft To Do pour **compte Microsoft personnel**, **Linux seulement**, diffusé sur Flathub
(puis AUR, AppImage). Périmètre de la première version :

- listes, tâches, **étapes** (checklistItems) ;
- échéance, **rappel**, **répétition**, note, importance ;
- **Aujourd'hui** (vue calculée, à la place de « Ma journée » absente de l'API) ;
- rappels en notification **même fenêtre fermée** ;
- **saisie rapide** par raccourci clavier.

Hors périmètre de la première version : pièces jointes, Windows, comptes professionnels (techniquement possibles
si l'appli est déclarée « tout compte », mais non testés).

## Choix techniques

| Sujet | Choix | Raison |
|---|---|---|
| Interface | GTK4 + libadwaita, Python (PyGObject) | intégration GNOME, attendu par Flathub, contributeurs |
| API | Microsoft Graph v1.0 `/me/todo` | seule API officielle |
| Connexion | MSAL Python, client public, PKCE (navigateur) ; *device code* pour l'essai CLI | pas de secret dans une appli distribuée |
| Jetons | trousseau GNOME (libsecret) ; fichier 0600 pour l'essai | |
| HTTP | httpx | transport simulable dans les tests |
| Cache | SQLite local + file des modifications hors ligne | saisie sans réseau |
| Synchro | requêtes `delta` par liste | ne récupère que les changements |
| Rappels | l'appli tourne en fond (portail Background, démarrage auto) et lève des `GNotification` à actions | Graph stocke l'heure, n'envoie rien au poste |
| Saisie rapide | `ticked --add` lancé par un raccourci GNOME | Wayland interdit les raccourcis globaux d'appli |
| Tests | Docker (`docker/Dockerfile.test`) | rien installer sur le poste |

## Ce que l'API couvre — essai réel du 02/12/2026 (compte perso, 8 listes, 750 tâches)

Appli d'abord déclarée « comptes Microsoft personnels uniquement » (autorité `.../consumers`, `.../common`
refusé : AADSTS9002346). Depuis le 03/12, déclarée « tous comptes » (`AzureADandPersonalMicrosoftAccount`) pour les
comptes pro : autorité `.../common`. Réglable par `~/.config/ticked/authority` ou `TICKED_AUTHORITY`.

| Point | Résultat |
|---|---|
| Connexion *device code*, jeton rafraîchi, cache 0600 | ✔ |
| Pagination (`@odata.nextLink`) | ✔ 750 tâches lues |
| `$expand=checklistItems` sur la liste des tâches | ✔ les étapes arrivent avec les tâches |
| Création avec échéance, rappel, note, importance, étapes, répétition hebdo | ✔ en un seul POST |
| Cocher une étape (`PATCH checklistItems/{id}`) | ✔ |
| Terminer une tâche répétée | ✔ Graph crée lui-même l'occurrence suivante (2 tâches ensuite) ; le PATCH renvoie `notStarted` : relire par delta |
| `delta` : création, modification, suppression | ✔ suppression = `@removed` |
| Créer / supprimer une liste | ✔ |
| Tous les fuseaux renvoyés | `UTC` (aucun nom Windows vu) |
| Corps des notes | `text` partout |
| **« Ma journée »** | **✘ absente en v1.0 comme en bêta** |

**Échéances** : To Do stocke une *date*. Les tâches existantes reviennent en minuit Paris exprimé en UTC
(22:00 l'été, 23:00 l'hiver, la veille) ; une tâche qu'on vient de créer peut revenir en 00:00 UTC du jour même.
Règle : convertir dans le fuseau de l'utilisateur et garder la date (`models.local_due_date`, testé).

**« Ma journée »** : aucun moyen de la lire ni de l'écrire. **Décision de le mainteneur (02/12/2026) : vue
« Aujourd'hui » calculée seule** — tâches non terminées dues aujourd'hui ou en retard, ou dont le rappel tombe
aujourd'hui. Pas d'épinglage local.

## Déclaration de l'appli chez Microsoft

Faite une fois par le mainteneur (le mainteneur), voir `docs/DECLARATION-APPLI.md`. L'identifiant client est public
(client public, sans secret) et sera inscrit dans le code.

## Étapes

1. Essai de faisabilité (CLI `ticked-probe`) — **fait le 02/12/2026**
2. Moteur de synchro (SQLite, hors ligne, delta) + tests — **fait le 02/12/2026** (voir ci-dessous)
3. Interface GTK4/libadwaita — **première version le 02/12/2026** (voir ci-dessous)
4. Rappels en fond + notifications à actions
5. Saisie rapide + langage naturel FR/EN
6. Flatpak, CI GitHub Actions, Flathub, AUR, AppImage

## Moteur de synchro (étape 2, 02/12/2026)

- `store.py` : cache SQLite (`~/.local/share/ticked/ticked.db`, 0600). Les tâches sont gardées en JSON Graph brut
  (étapes comprises) + colonnes d'index (statut, échéance, rappel). File `outbox` des modifications locales.
- `sync.py` : toute modification s'applique d'abord en local et part dans la file (*local-first*). `sync()` envoie
  la file dans l'ordre, puis tire les changements liste par liste par `delta`.
  - tâche ou étape créée hors ligne : identifiant `local-…`, remplacé par celui du serveur à l'envoi (étapes appariées
    par position), y compris dans les modifications encore en file ;
  - tâche locale supprimée avant envoi : rien n'est envoyé ;
  - tant qu'une tâche a des modifications en file, la copie serveur ne l'écrase pas ; ensuite **le dernier qui écrit
    gagne** (pas de fusion champ par champ en v1) ;
  - réseau coupé, 429 ou 5xx : on s'arrête et on garde la file ; 404 sur une modification : la cible n'existe plus,
    on abandonne la modification ; autre refus : 3 essais puis état `failed` (à montrer dans l'interface) ;
  - jeton delta périmé (400 constaté) : resynchro complète de la liste.
- Constats réels : le delta renvoie les étapes sans `$expand` ; cocher ou ajouter une étape fait remonter la tâche.
- Vue « Aujourd'hui » : `Store.today()`.
- Mesures sur le vrai compte : première synchro 8 listes / 766 tâches en 10,5 s, synchro suivante 0,7 s.
- Tests : faux serveur en mémoire (`tests/fake_server.py`) qui reproduit ces comportements ; 30 tests.

## Interface (étape 3, 02/12/2026)

- Lancement en développement : `.venv` du projet créée avec `--system-site-packages` (GTK 4.22, libadwaita 1.9,
  PyGObject, libsecret du système) + `msal` et `httpx` seulement ; `PYTHONPATH=src .venv/bin/python -m ticked`.
  Choix de le mainteneur (02/12) plutôt qu'un Flatpak de dev (runtime ~1-2 Go) ou Docker + Wayland (thème, trousseau,
  navigateur absents). Les tests unitaires restent dans Docker.
- `ui/app.py` (Adw.Application `io.github.nicolasfrey.Ticked`), `ui/window.py` (NavigationSplitView listes | tâches,
  OverlaySplitView pour le détail, point de rupture à 760sp), `ui/detail.py`, `ui/rows.py`, `ui/sync_controller.py`
  (synchro dans un fil : démarrage, 1,5 s après une modification, toutes les 2 min ; Ctrl+R / F5).
- Jetons dans le trousseau GNOME (`secretcache.py`, schéma `io.github.nicolasfrey.Ticked.TokenCache`) ; le cache
  fichier du CLI d'essai est importé une fois. Client ID et autorité (`/common` depuis le 03/12) inscrits dans le code.
- Ajouter depuis « Aujourd'hui » : liste par défaut, échéance aujourd'hui. Répétitions simples éditables ; une
  répétition complexe (créée ailleurs) est affichée « personnalisée » et non modifiable.
- Retirer échéance, rappel, répétition par `null` : accepté par Graph (vérifié le 02/12), même échéance + répétition
  ensemble ; l'interface retire la répétition quand on retire l'échéance.
- Textes source en anglais ; **traduction française dès maintenant** (`src/ticked/po/fr.po`, lue directement par `ticked/i18n.py`,
  sans compilation : msgfmt absent du poste). Un test vérifie que chaque texte de l'interface est traduit.

### Retours de le mainteneur du 02/12 (lot 2)

- Échéance écrite comme **la date elle-même à 00:00 UTC** (minuit Paris en UTC était parfois rangé la veille par
  Graph) ; lecture : 00:00 UTC = cette date, sinon conversion dans le fuseau local. Testé dans 4 fuseaux.
- **Saisie comprise** (`when.parse_quick_add`, avance de l'étape 5) : « demain 9h », « dans 2h », « ce soir »,
  « demain matin », « lundi 10h », « 15/01 », « le 20 », « ce week-end », « semaine prochaine », `#liste`
  (préfixe sans accents), `!` important ; aperçu sous le champ pendant la frappe. Date seule = échéance, heure =
  rappel (+ échéance si une date est donnée).
- **Raccourcis** de rappel (plus tard aujourd'hui, ce soir, demain, ce week-end, la semaine prochaine) et
  d'échéance (aujourd'hui, demain, la semaine prochaine), puis calendrier.
- **Listes** : créer (+), renommer, supprimer (menu ⋮, confirmation ; listes spéciales protégées), en ligne seulement.
  « Flagged Emails » (e-mails marqués d'Outlook) masquée par défaut, option dans le menu (`~/.config/ticked/settings.json`).
- **Étapes** renommables (ligne éditable), suppression par corbeille avec **toast « Annuler »** (suppression réelle
  à la disparition du toast).
- **Détail** : fermeture à gauche (flèche), plus de boutons de fenêtre dans ce volet, suppression de la tâche en bas
  avec la date de création ; champ d'ajout et liste alignés sur la même colonne.

### Retours de le mainteneur du 02/12 soir (lot 3)

- Renommer / supprimer une liste : sur la liste elle-même (bouton ⋮ de la ligne, clic droit), plus dans l'en-tête.
- Raccourcis de rappel : dans 1 h, dans 3 h, à midi, cet après-midi, ce soir, demain, ce week-end, la semaine
  prochaine + **raccourcis personnels** ; heures matin/midi/après-midi/soir **réglables** (Préférences, Ctrl+,).
  Un même moment n'est jamais proposé deux fois. La saisie comprend aussi « à midi », « cet aprem », « demain midi ».
- Une tâche ajoutée s'ouvre aussitôt dans le détail (focus sur le titre) ; le détail suit la tâche quand son
  identifiant local est remplacé par celui du serveur (`SyncEngine.renamed`).
- **Étape 4 faite** : l'appli reste lancée fenêtre fermée (`hold`, fermeture = masquer, Ctrl+Q pour quitter),
  option `--background`, « Lancer à l'ouverture de session » (`~/.config/autostart`). Rappels vérifiés toutes les
  20 s : notification GNOME avec Terminé / Dans 10 minutes / Dans 1 heure, clic = ouvrir la tâche. Table `notified`
  pour ne jamais notifier deux fois le même rappel (un rappel repoussé sonne de nouveau) ; rappels de plus de 12 h
  ignorés. PyGObject n'expose pas `set_default_action_and_target_value` : noms d'action détaillés.
- **Icône près de l'horloge** : StatusNotifierItem écrit en D-Bus avec Gio (`ui/tray.py`), clic = ouvrir ; icône
  « attention » (pastille orange, non symbolique sinon GNOME la recolore) tant qu'un rappel du jour est passé et la
  tâche non terminée ; infobulle avec les rappels ou le nombre de tâches du jour. Pas de menu (dbusmenu) en v1.
- **Icône d'appli** `io.github.nicolasfrey.Ticked` (SVG) + `.desktop` posés dans `~/.local/share` par
  `tools/install-dev.sh` (`--remove` pour retirer).

### Lot 4 (02/12, d'après l'appli Android)

- « Ma journée » vérifiée sur une tâche que le téléphone marque « Ajoutées à Ma journée » : **aucun champ** en v1.0
  ni en bêta, aucune extension. Microsoft garde l'information côté serveur sans l'exposer.
- Vues calculées **Important, Planifié, Toutes** (+ Aujourd'hui) et **recherche** (titre, note, étapes, sans accents).
  Ajouter depuis Important = importante ; depuis Planifié = échéance aujourd'hui.
- Répétitions **Jours de semaine** et **personnalisées** (tous les N jours / semaines avec jours choisis / mois / ans).
- Étapes : menu ⋮ (Transformer en tâche, Supprimer). Note remontée sous le titre. « Créée il y a … ».
- **Pièces jointes** (en ligne seulement) : lister, ouvrir (copie dans `~/.cache/ticked/files`), ajouter, supprimer ;
  **limite 3 Mo** : les sessions d'envoi (`createUploadSession`) répondent 404 « UnknownError » pour un compte perso
  (02/12, avec ou sans jeton ; sans jeton 401, sans Content-Type 400).
- Barre latérale : nombres et ⋮ dans une colonne de largeur fixe.
- **Plusieurs comptes : pas encore fait.** Piste : MSAL garde déjà plusieurs comptes dans un même cache ; un fichier
  SQLite et un `SyncEngine` par compte (`ticked-<home_account_id>.db`), des rappels pour tous, un sélecteur de compte
  en haut de la barre latérale. Attention : l'appli est déclarée « comptes perso uniquement » (un compte pro exigerait
  de la redéclarer « tous comptes », autorité `/common`).

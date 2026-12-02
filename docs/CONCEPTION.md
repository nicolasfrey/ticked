# Coche — note de conception

Nom provisoire. Client Microsoft To Do natif pour Linux (GNOME), open source (GPL-3.0-or-later).

## But (validé par nfrey le 01-02/12/2026)

Un client Microsoft To Do pour **compte Microsoft personnel**, **Linux seulement**, diffusé sur Flathub
(puis AUR, AppImage). Périmètre de la première version :

- listes, tâches, **étapes** (checklistItems) ;
- échéance, **rappel**, **répétition**, note, importance ;
- **Ma journée** ;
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
| Saisie rapide | `coche --add` lancé par un raccourci GNOME | Wayland interdit les raccourcis globaux d'appli |
| Tests | Docker (`docker/Dockerfile.test`) | rien installer sur le poste |

## Ce que l'API couvre (à confirmer par l'essai, étape 1)

- `todoTaskList`, `todoTask`, `checklistItem` : lecture, création, modification, suppression.
- `reminderDateTime` + `isReminderOn`, `dueDateTime`, `recurrence` (patternedRecurrence), `importance`, `body`.
- **« Ma journée » : aucune propriété documentée sur `todoTask`** (référence v1.0 vérifiée le 02/12/2026).
  À vérifier sur les données brutes (`coche-probe raw`). Si absent : « Ma journée » sera locale au poste,
  ou une vue « Aujourd'hui » calculée (échéance du jour + en retard), synchronisée partout.
- Fuseaux : Graph renvoie des `dateTimeTimeZone` ; une échéance est une *date* stockée à minuit dans un fuseau.
  À vérifier : le jour affiché par l'appli officielle quand on écrit minuit UTC vs minuit Europe/Paris.
- `$expand=checklistItems` sur la liste des tâches : à vérifier.

## Déclaration de l'appli chez Microsoft

Faite une fois par le mainteneur (nfrey), voir `docs/DECLARATION-APPLI.md`. L'identifiant client est public
(client public, sans secret) et sera inscrit dans le code.

## Étapes

1. Essai de faisabilité (CLI `coche-probe`) — **en cours**
2. Moteur de synchro (SQLite, hors ligne, delta) + tests
3. Interface GTK4/libadwaita
4. Rappels en fond + notifications à actions
5. Saisie rapide + langage naturel FR/EN
6. Flatpak, CI GitHub Actions, Flathub, AUR, AppImage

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

## Ce que l'API couvre — essai réel du 02/12/2026 (compte perso, 8 listes, 750 tâches)

Appli déclarée « comptes Microsoft personnels uniquement » : l'autorité doit être `.../consumers`
(`.../common` est refusé, AADSTS9002346). Réglable par `~/.config/coche/authority` ou `COCHE_AUTHORITY`.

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

**« Ma journée »** : aucun moyen de la lire ni de l'écrire. Options à trancher avec nfrey :
1. « Ma journée » locale au poste (comme l'officielle, mais non synchronisée avec le téléphone) ;
2. vue « Aujourd'hui » calculée : échéance du jour, en retard, rappels du jour — synchronisée de fait ;
3. les deux : vue calculée + épinglage local.

## Déclaration de l'appli chez Microsoft

Faite une fois par le mainteneur (nfrey), voir `docs/DECLARATION-APPLI.md`. L'identifiant client est public
(client public, sans secret) et sera inscrit dans le code.

## Étapes

1. Essai de faisabilité (CLI `coche-probe`) — **fait le 02/12/2026**
2. Moteur de synchro (SQLite, hors ligne, delta) + tests
3. Interface GTK4/libadwaita
4. Rappels en fond + notifications à actions
5. Saisie rapide + langage naturel FR/EN
6. Flatpak, CI GitHub Actions, Flathub, AUR, AppImage

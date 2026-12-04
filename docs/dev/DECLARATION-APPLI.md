# Déclarer l'appli chez Microsoft (une seule fois)

Ticked est un *client public* : pas de secret, seulement un identifiant d'application (client ID).

1. Aller sur <https://entra.microsoft.com> (ou le portail Azure) avec le compte qui maintiendra l'appli.
   Avec un compte Microsoft personnel, le portail peut exiger un annuaire (tenant) : en créer un gratuitement
   (compte Azure gratuit), sans abonnement payant.
2. **Identité → Applications → Inscriptions d'applications → Nouvelle inscription**
   - Nom : `Ticked`
   - Types de comptes pris en charge : **« Comptes dans un annuaire organisationnel et comptes Microsoft
     personnels »** (le plus large ; l'appli vise d'abord les comptes personnels).
   - URI de redirection : plateforme **« Applications mobiles et de bureau »**, valeur `http://localhost`.
3. Dans l'inscription créée :
   - **Authentification → Paramètres avancés → Autoriser les flux de clients publics : Oui**
     (nécessaire pour la connexion par code de l'essai CLI).
   - **Autorisations d'API** : Microsoft Graph, déléguées, `Tasks.ReadWrite`, `User.Read`
     (`offline_access` est demandé automatiquement).
4. Copier **l'ID d'application (client)** dans `~/.config/ticked/client_id` (ou la variable `TICKED_CLIENT_ID`).

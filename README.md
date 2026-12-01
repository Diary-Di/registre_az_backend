# Registre AZ — backend

API Django REST Framework / PostgreSQL, avec stockage S3 compatible pour les pièces.

## Configuration

Le backend charge les variables du fichier `.env` (ne pas le committer). Définissez au minimum :

```dotenv
SECRET_KEY=<secret long et aléatoire>
DEBUG=1
ALLOWED_HOSTS=localhost,127.0.0.1,testserver
CORS_ORIGINS=http://localhost:5173
DB_NAME=registre_az
DB_USER=<rôle propriétaire pendant l'installation>
DB_PASSWORD=<secret>
DB_HOST=localhost
DB_PORT=5432
S3_ENDPOINT_URL=http://localhost:9000
S3_ACCESS_KEY=<identifiant>
S3_SECRET_KEY=<secret>
S3_BUCKET=pieces-justificatives
S3_RETENTION_JOURS=1
AZ_DEMO_PASSWORD=<mot de passe de démonstration>
```

En production, définissez `DEBUG=0`, un `ALLOWED_HOSTS` précis, des origines CORS explicites, et une durée `S3_RETENTION_JOURS` approuvée par le responsable juridique. Le démarrage échoue si `SECRET_KEY` ou la rétention de production manquent. HTTPS/HSTS et les cookies sécurisés sont activés lorsque `DEBUG=0`. La rétention d'un jour n'est qu'une valeur de développement.

Le bucket doit être créé avec **Object Lock** activé avant les premiers envois. Après configuration des accès S3, `python manage.py init_stockage` le crée avec Object Lock ou vérifie la configuration d'un bucket existant. L'API vérifie les empreintes des fichiers avant le stockage et avant toute remise au client. Les formats autorisés sont PDF, PNG, JPEG, GIF, TXT, CSV et LOG.

## Installation PostgreSQL

Exécutez les étapes avec un compte propriétaire distinct du rôle d'exécution de l'API :

1. `psql -v ON_ERROR_STOP=1 -d "$DB_NAME" -f schema.sql`
2. `psql -v ON_ERROR_STOP=1 -d "$DB_NAME" -f schema_security.sql`
3. `python manage.py migrate` — crée notamment les tables de révocation des refresh JWT.
4. En environnement de démonstration seulement (`DEBUG=1` et `AZ_DEMO_PASSWORD` défini) : `python manage.py seed_roles`, puis `python manage.py seed`.
5. Depuis `psql`, exécutez `\i provision_app_role.sql`, puis configurez `DB_USER=az_app` et son mot de passe dans le secret manager de l'application.

`az_app` ne doit être ni propriétaire des tables ni superutilisateur : ces comptes contournent les politiques RLS. Le script lui accorde les droits DML nécessaires, retire les droits de modification/suppression sur les tables append-only et active les politiques qui bornent les dossiers à l'organisme du JWT courant. Après toute nouvelle migration de schéma, réappliquez les droits sur les nouvelles tables.

Le contexte RLS est lié à la session PostgreSQL et nettoyé après chaque requête. Si PgBouncer est utilisé, configurez-le en mode `session`; le mode `transaction` n'est pas compatible avec ce contexte.

## Démarrage et validation

```powershell
python manage.py runserver
python -m pytest
python manage.py check --deploy
```

Les tests utilisent PostgreSQL et un faux client S3 en mémoire; ils ne modifient pas le bucket. Le test d'intégration de connexion bascule vers `SET ROLE az_app` si ce rôle est provisionné et accessible au compte PostgreSQL des tests; il est ignoré sinon. Une pièce reçoit d'abord une rétention `GOVERNANCE` d'un jour, puis la rétention finale `COMPLIANCE` est appliquée à sa version exacte **avant** l'insertion de la pièce et de son journal en base. Si cette étape échoue, l'API tente de supprimer la version temporaire avec `BypassGovernanceRetention` et son `VersionId`; accordez au rôle S3 `s3:BypassGovernanceRetention` et `s3:DeleteObjectVersion` pour que ce nettoyage réussisse. En cas d'échec de suppression, l'objet peut rester verrouillé jusqu'à l'expiration de sa rétention effective, et l'erreur est journalisée. Si l'enregistrement DB échoue après l'application de la rétention finale, un objet WORM orphelin peut rester jusqu'à la fin de sa rétention; cet échec est aussi journalisé. Dans ces cas, aucune pièce n'est enregistrée ni signalée comme créée.

## Authentification et MFA

L'access token JWT dure 15 minutes en mémoire navigateur uniquement. Le refresh token rotatif est placé dans un cookie `HttpOnly`, `SameSite=Strict`, et révoqué à la déconnexion. Les connexions sont limitées par défaut à 5 par minute et journalisées. Pour un utilisateur avec `mfa_actif`, l'API exige un code TOTP. Les secrets MFA sont chiffrés avec une clé dérivée de `SECRET_KEY` : une rotation de cette clé impose le ré-enrôlement MFA.

Pour les comptes de démonstration, activez le MFA depuis le tableau de bord après avoir ajouté la clé affichée à une application TOTP. Les comptes seedés sont volontairement créés avec MFA désactivé.

Consultez [SECURITY_POLICY.md](./SECURITY_POLICY.md) pour les décisions métier, les règles de consultation et les limites opérationnelles.

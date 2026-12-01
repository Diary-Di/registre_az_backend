# Registre AZ — règles de sécurité et décisions

## Classification et accès

- Tous les niveaux exigent un compte actif, un rôle adapté, une habilitation suffisante, un accès nominatif par affectation ou autorisation, un dossier actif et l'absence de blocage.
- À partir du niveau 3, le dossier doit avoir au moins un compartiment et l'utilisateur doit en détenir au moins un.
- À partir du niveau 4, une affectation seule ne suffit pas : une autorisation nominative approuvée est obligatoire. Comme aucun circuit d'approbation n'est encore disponible, l'ouverture de dossiers de niveau 4 est bloquée; aucun accès implicite n'est accordé.
- L'utilisateur et le dossier doivent appartenir au même organisme. Le moteur applicatif vérifie cette règle et les politiques PostgreSQL RLS la réappliquent pour le rôle `az_app`.

## Cycle de vie et recherche

- La recherche ordinaire retourne les renseignements validés et ceux de l'auteur courant uniquement. Les renseignements soumis ou rejetés ne sont pas visibles en recherche par les tiers.
- Une soumission requiert une source avec passage cité et au moins une pièce justificative.
- « Correction » est une décision de revue distincte de « rejet » et exige un commentaire. Elle retourne le renseignement au brouillon. Le rejet reste un état distinct; son auteur peut ensuite créer une nouvelle version par correction. Les anciennes versions sont conservées.
- Une validation exige un réviseur différent de l'auteur.

## Authentification, stockage et audit

- Les connexions sont limitées par défaut à 5/minute; les tentatives et décisions de connexion sont journalisées. Les comptes avec `mfa_actif` doivent valider un code TOTP.
- Le refresh JWT n'est jamais exposé au JavaScript; il est rotatif, placé dans un cookie HttpOnly et révoqué à la déconnexion.
- Les pièces acceptées sont limitées à des formats non exécutables; empreinte SHA-256 du client et du serveur doivent correspondre. Au téléchargement, le serveur vérifie l'objet complet avant d'émettre le moindre octet.
- Les objets reçoivent une rétention `GOVERNANCE` d'un jour, puis la rétention finale `COMPLIANCE` selon `S3_RETENTION_JOURS` est posée sur leur version exacte avant création de la ligne en base. Un échec de cette étape déclenche une tentative de suppression avec contournement de la rétention `GOVERNANCE`; si cette suppression échoue, l'objet peut rester verrouillé jusqu'à l'expiration de sa rétention effective. Une panne DB après la rétention finale peut laisser un objet WORM orphelin jusqu'à son échéance. La durée de production doit être choisie et approuvée juridiquement, elle n'est pas fixée par le code.
- `journal_acces`, `validation` et `piece_jointe` sont append-only. Le rôle d'exécution doit être distinct du propriétaire des tables.

## Exploitation et limites explicites

- La rétention légale, le délai de conservation métier, la politique antivirus et le circuit d'approbation de niveau 4 doivent être définis par les responsables compétents avant la mise en production.
- La RLS est une seconde barrière d'isolation par organisme; les conditions métier (affectation, habilitation, compartiment et blocage) restent appliquées par l'API.
- La clé MFA étant dérivée de `SECRET_KEY`, sa rotation nécessite une procédure de ré-enrôlement MFA.

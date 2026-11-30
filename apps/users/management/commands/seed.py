from datetime import date, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.contrib.auth.hashers import make_password
from django.db import connection, transaction
from django.utils import timezone


class Command(BaseCommand):
    help = "Insère les données fictives initiales du projet Registre AZ."

    def add_arguments(self, parser):
        parser.add_argument(
            "--clear",
            action="store_true",
            help="Refusé : les pièces, validations et journaux sont immuables.",
        )

    def execute_sql(self, sql, params=None):
        with connection.cursor() as cursor:
            cursor.execute(sql, params or [])

    def insert_and_return_id(self, sql, params=None):
        with connection.cursor() as cursor:
            cursor.execute(sql, params or [])
            row = cursor.fetchone()
        if row is None:
            raise CommandError("Une insertion du seed n'a retourné aucun identifiant.")
        return row[0]

    def fetchone(self, sql, params=None):
        with connection.cursor() as cursor:
            cursor.execute(sql, params or [])
            return cursor.fetchone()

    def fetchall(self, sql, params=None):
        with connection.cursor() as cursor:
            cursor.execute(sql, params or [])
            return cursor.fetchall()

    def create_organisme(self):
        return self.insert_and_return_id(
            """
            INSERT INTO organisme (nom, actif)
            VALUES (%s, %s)
            RETURNING id
            """,
            ["Organisme AZ", True],
        )

    def create_units(self, organisme_id):
        units = {}

        data = [
            ("Direction Générale", None),
            ("Service Renseignement", None),
            ("Service Sécurité", None),
            ("Service Administration", None),
        ]

        for nom, parent_id in data:
            units[nom] = self.insert_and_return_id(
                """
                INSERT INTO unite_org (
                    organisme_id,
                    nom,
                    parent_id,
                    active
                )
                VALUES (%s, %s, %s, %s)
                RETURNING id
                """,
                [organisme_id, nom, parent_id, True],
            )

        return units

    def create_users(self, units):
        """
        Création des comptes de démonstration.

        Les mots de passe sont stockés sous forme de hash Django.
        """

        password_hash = make_password("AzDemo2026!")

        users_data = [
            ("admin.az", units["Direction Générale"], "actif", True),
            ("directeur", units["Direction Générale"], "actif", True),
            ("directeur02", units["Direction Générale"], "actif", True),
            ("analyste01", units["Service Renseignement"], "actif", True),
            ("analyste02", units["Service Renseignement"], "actif", False),
            ("securite01", units["Service Sécurité"], "actif", True),
            ("agent01", units["Service Administration"], "actif", False),
            ("agent02", units["Service Administration"], "actif", False),
        ]

        users = {}

        for identifiant, unite_id, statut, mfa_actif in users_data:
            users[identifiant] = self.insert_and_return_id(
                """
                INSERT INTO utilisateur (
                    identifiant,
                    unite_id,
                    statut,
                    mfa_actif,
                    password,
                    last_login
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                [
                    identifiant,
                    unite_id,
                    statut,
                    mfa_actif,
                    password_hash,
                    None,
                ],
            )

        return users

    def create_roles(self):
        roles_data = [
            ("analyste", "Opérateur / Analyste"),
            ("chef_cellule", "Chef de cellule"),
            ("directeur_service", "Directeur de service"),
            ("conformite", "Conformité"),
            ("admin_technique", "Admin technique"),
            ("auditeur", "Auditeur"),
        ]

        roles = {}

        for code, libelle in roles_data:
            self.execute_sql(
                """
                INSERT INTO role (code, libelle)
                VALUES (%s, %s)
                ON CONFLICT (code) DO NOTHING
                """,
                [code, libelle],
            )

            roles[code] = self.fetchone(
                "SELECT id FROM role WHERE code = %s",
                [code],
            )[0]

        return roles

    def create_user_roles(self, users, roles):
        assignments = [
            ("admin.az", "admin_technique"),
            ("admin.az", "auditeur"),
            ("directeur", "directeur_service"),
            ("directeur02", "directeur_service"),
            ("analyste01", "analyste"),
            ("analyste02", "analyste"),
            ("securite01", "analyste"),
            ("agent01", "analyste"),
            ("agent02", "analyste"),
        ]

        now = timezone.now()

        for username, role_code in assignments:
            self.execute_sql(
                """
                INSERT INTO utilisateur_role (
                    utilisateur_id,
                    role_id,
                    debut,
                    fin
                )
                VALUES (%s, %s, %s, %s)
                """,
                [
                    users[username],
                    roles[role_code],
                    now,
                    None,
                ],
            )

    def create_habilitations(self, users):
        levels = {
            "admin.az": 4,
            "directeur": 4,
            "directeur02": 4,
            "analyste01": 3,
            "analyste02": 2,
            "securite01": 3,
            "agent01": 1,
            "agent02": 1,
        }

        now = timezone.now()

        for username, level in levels.items():
            self.execute_sql(
                """
                INSERT INTO habilitation (
                    utilisateur_id,
                    niveau_max,
                    debut,
                    fin,
                    autorite
                )
                VALUES (%s, %s, %s, %s, %s)
                """,
                [
                    users[username],
                    level,
                    now,
                    None,
                    "Autorité AZ",
                ],
            )

    def create_compartments(self, users):
        compartments_data = [
            ("GENERAL", users["admin.az"]),
            ("RENSEIGNEMENT", users["analyste01"]),
            ("SECURITE", users["securite01"]),
            ("DIRECTION", users["directeur"]),
        ]

        compartments = {}

        for code, responsable_id in compartments_data:
            compartments[code] = self.insert_and_return_id(
                """
                INSERT INTO compartiment (
                    code,
                    responsable_id,
                    actif
                )
                VALUES (%s, %s, %s)
                RETURNING id
                """,
                [
                    code,
                    responsable_id,
                    True,
                ],
            )

        return compartments

    def create_user_compartments(self, users, compartments):
        now = timezone.now()

        assignments = [
            ("admin.az", "GENERAL"),
            ("admin.az", "RENSEIGNEMENT"),
            ("admin.az", "SECURITE"),
            ("admin.az", "DIRECTION"),
            ("directeur", "GENERAL"),
            ("directeur", "DIRECTION"),
            ("directeur02", "GENERAL"),
            ("directeur02", "DIRECTION"),
            ("analyste01", "GENERAL"),
            ("analyste01", "RENSEIGNEMENT"),
            ("analyste02", "GENERAL"),
            ("analyste02", "RENSEIGNEMENT"),
            ("securite01", "GENERAL"),
            ("securite01", "SECURITE"),
            ("agent01", "GENERAL"),
            ("agent02", "GENERAL"),
        ]

        for username, compartment_code in assignments:
            self.execute_sql(
                """
                INSERT INTO utilisateur_compartiment (
                    utilisateur_id,
                    compartiment_id,
                    debut,
                    fin
                )
                VALUES (%s, %s, %s, %s)
                """,
                [
                    users[username],
                    compartments[compartment_code],
                    now,
                    None,
                ],
            )

    def create_retention_rules(self):
        rules = {}

        rules_data = [
            (
                "STANDARD",
                "5 years",
                "date_fait",
                "archiver",
            ),
            (
                "SENSIBLE",
                "10 years",
                "date_fait",
                "archiver",
            ),
        ]

        for categorie, duree, declencheur, sort in rules_data:
            rules[categorie] = self.insert_and_return_id(
                """
                INSERT INTO regle_conservation (
                    categorie,
                    duree,
                    declencheur,
                    sort,
                    revision
                )
                VALUES (%s, %s::interval, %s, %s, %s)
                RETURNING id
                """,
                [
                    categorie,
                    duree,
                    declencheur,
                    sort,
                    date.today(),
                ],
            )

        return rules

    def create_dossiers(self, units, rules):
        """
        Création de 5 dossiers fictifs couvrant les niveaux
        de confidentialité 0 à 4.
        """

        dossiers_data = [
            (
                "DOS-0001",
                "Information publique",
                "Information destinée à une diffusion publique.",
                units["Direction Générale"],
                0,
                "actif",
                rules["STANDARD"],
            ),
            (
                "DOS-0002",
                "Information interne",
                "Information réservée à l'organisation.",
                units["Service Administration"],
                1,
                "actif",
                rules["STANDARD"],
            ),
            (
                "DOS-0003",
                "Analyse restreinte",
                "Information nécessitant un accès restreint.",
                units["Service Renseignement"],
                2,
                "actif",
                rules["STANDARD"],
            ),
            (
                "DOS-0004",
                "Dossier confidentiel",
                "Information sensible à accès contrôlé.",
                units["Service Sécurité"],
                3,
                "actif",
                rules["SENSIBLE"],
            ),
            (
                "DOS-0005",
                "Dossier très restreint",
                "Information nécessitant le niveau maximal de contrôle.",
                units["Service Renseignement"],
                4,
                "actif",
                rules["SENSIBLE"],
            ),
        ]

        dossiers = {}

        for (
            code,
            titre,
            finalite,
            unite_id,
            niveau,
            statut,
            regle_id,
        ) in dossiers_data:

            dossiers[code] = self.insert_and_return_id(
                """
                INSERT INTO dossier (
                    titre,
                    finalite,
                    unite_id,
                    niveau,
                    statut,
                    regle_id,
                    echeance
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                [
                    titre,
                    finalite,
                    unite_id,
                    niveau,
                    statut,
                    regle_id,
                    date.today() + timedelta(days=365),
                ],
            )

        return dossiers

    def create_dossier_compartments(self, dossiers, compartments):
        mapping = [
            ("DOS-0001", "GENERAL"),
            ("DOS-0002", "GENERAL"),
            ("DOS-0003", "RENSEIGNEMENT"),
            ("DOS-0004", "SECURITE"),
            ("DOS-0005", "DIRECTION"),
        ]

        for dossier_code, compartment_code in mapping:
            self.execute_sql(
                """
                INSERT INTO dossier_compartiment (
                    dossier_id,
                    compartiment_id
                )
                VALUES (%s, %s)
                """,
                [
                    dossiers[dossier_code],
                    compartments[compartment_code],
                ],
            )

    def create_assignments(self, users, dossiers):
        now = timezone.now()

        assignments = [
            ("admin.az", "DOS-0001", "administrateur"),
            ("directeur", "DOS-0001", "responsable"),
            ("directeur02", "DOS-0005", "responsable"),
            ("agent01", "DOS-0002", "lecteur"),
            ("analyste01", "DOS-0003", "analyste"),
            ("securite01", "DOS-0004", "analyste"),
            ("directeur", "DOS-0005", "responsable"),
        ]

        for username, dossier_code, fonction in assignments:
            self.execute_sql(
                """
                INSERT INTO affectation_dossier (
                    utilisateur_id,
                    dossier_id,
                    debut,
                    fin,
                    fonction
                )
                VALUES (%s, %s, %s, %s, %s)
                """,
                [
                    users[username],
                    dossiers[dossier_code],
                    now,
                    None,
                    fonction,
                ],
            )

    def create_authorization(self, users, dossiers):
        """
        Exemple d'autorisation nominative sur un dossier.
        """

        expiration = timezone.now() + timedelta(days=30)

        self.execute_sql(
            """
            INSERT INTO autorisation_dossier (
                utilisateur_id,
                dossier_id,
                motif,
                demandeur_id,
                approbateur_id,
                expiration
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            [
                users["analyste02"],
                dossiers["DOS-0003"],
                "Accès temporaire pour analyse.",
                users["analyste02"],
                users["directeur"],
                expiration,
            ],
        )

    def create_renseignements(self, users, dossiers):
        data = [
            (
                "DOS-0001",
                "Présentation générale",
                "Présentation générale du sujet.",
                "note",
                0,
                "valide",
                "admin.az",
            ),
            (
                "DOS-0002",
                "Information interne",
                "Élément d'information interne.",
                "fait",
                1,
                "valide",
                "agent01",
            ),
            (
                "DOS-0003",
                "Élément d'analyse",
                "Élément nécessitant une analyse.",
                "analyse",
                2,
                "valide",
                "analyste01",
            ),
            (
                "DOS-0004",
                "Élément confidentiel",
                "Information confidentielle fictive.",
                "rapport",
                3,
                "valide",
                "securite01",
            ),
            (
                "DOS-0005",
                "Élément très restreint",
                "Information fictive au niveau maximal.",
                "rapport",
                4,
                "valide",
                "directeur",
            ),
        ]

        renseignements = {}

        for (
            dossier_code,
            titre,
            resume,
            type_renseignement,
            niveau,
            statut,
            auteur,
        ) in data:

            renseignements[dossier_code] = self.insert_and_return_id(
                """
                INSERT INTO renseignement (
                    dossier_id,
                    titre,
                    resume,
                    type,
                    niveau,
                    statut,
                    auteur_id,
                    date_fait,
                    zone
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                [
                    dossiers[dossier_code],
                    titre,
                    resume,
                    type_renseignement,
                    niveau,
                    statut,
                    users[auteur],
                    date.today(),
                    "Madagascar",
                ],
            )

        return renseignements

    def create_sources(self):
        sources_data = [
            (
                "Organisme AZ",
                "Note publique",
                "https://example.com/source-001",
                date.today() - timedelta(days=30),
                "public",
                "libre",
            ),
            (
                "Service AZ",
                "Rapport interne",
                "https://example.com/source-002",
                date.today() - timedelta(days=20),
                "interne",
                "interne",
            ),
            (
                "Analyse AZ",
                "Étude de référence",
                "https://example.com/source-003",
                date.today() - timedelta(days=15),
                "restreint",
                "interne",
            ),
            (
                "Service Sécurité",
                "Rapport confidentiel",
                "https://example.com/source-004",
                date.today() - timedelta(days=10),
                "confidentiel",
                "restreint",
            ),
            (
                "Direction AZ",
                "Document très restreint",
                "https://example.com/source-005",
                date.today() - timedelta(days=5),
                "très restreint",
                "restreint",
            ),
        ]

        sources = {}

        for index, (
            editeur,
            titre,
            url,
            publication,
            acces,
            licence,
        ) in enumerate(sources_data, start=1):

            sources[index] = self.insert_and_return_id(
                """
                INSERT INTO source (
                    editeur,
                    titre,
                    url,
                    publication,
                    acces,
                    licence
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                [
                    editeur,
                    titre,
                    url,
                    publication,
                    acces,
                    licence,
                ],
            )

        return sources

    def create_renseignement_sources(self, renseignements, sources):
        mapping = [
            ("DOS-0001", 1),
            ("DOS-0002", 2),
            ("DOS-0003", 3),
            ("DOS-0004", 4),
            ("DOS-0005", 5),
        ]

        for dossier_code, source_id in mapping:
            self.execute_sql(
                """
                INSERT INTO renseignement_source (
                    renseignement_id,
                    source_id,
                    passage,
                    role,
                    consultation,
                    degre_verification
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                [
                    renseignements[dossier_code],
                    sources[source_id],
                    "Passage de démonstration.",
                    "source principale",
                    timezone.now(),
                    "confirme",
                ],
            )

    def create_attachments(self, sources):
        """
        Création de métadonnées de pièces jointes.

        Les objets sont fictifs : aucun fichier n'est envoyé à MinIO ici.
        """

        import hashlib

        for index, source_id in sources.items():
            fake_content = f"Contenu fictif du fichier {index}".encode()
            sha256 = hashlib.sha256(fake_content).hexdigest()

            self.execute_sql(
                """
                INSERT INTO piece_jointe (
                    source_id,
                    objet_stockage,
                    empreinte,
                    type,
                    niveau,
                    taille
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                [
                    source_id,
                    f"registre-az/demo/document-{index}.txt",
                    sha256,
                    "text/plain",
                    index - 1,
                    len(fake_content),
                ],
            )

    def create_versions_and_validations(self, users, renseignements):
        """
        Création d'une version initiale et d'une validation
        pour chaque renseignement.

        La validation est réalisée par un utilisateur différent
        de l'auteur.
        """

        for dossier_code, renseignement_id in renseignements.items():

            row = self.fetchone(
                """
                SELECT auteur_id, niveau
                FROM renseignement
                WHERE id = %s
                """,
                [renseignement_id],
            )

            auteur_id = row[0]

            reviseur_id = (
                users["directeur02"]
                if dossier_code == "DOS-0005"
                else users["directeur"]
            )

            version_id = self.insert_and_return_id(
                """
                INSERT INTO version (
                    renseignement_id,
                    numero,
                    contenu,
                    auteur_id,
                    horodatage,
                    motif
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                [
                    renseignement_id,
                    1,
                    "Version initiale du renseignement.",
                    auteur_id,
                    timezone.now(),
                    "Création initiale",
                ],
            )

            self.execute_sql(
                """
                INSERT INTO validation (
                    renseignement_id,
                    version_id,
                    decision,
                    reviseur_id,
                    date,
                    commentaire
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                [
                    renseignement_id,
                    version_id,
                    "accepté",
                    reviseur_id,
                    timezone.now(),
                    "Validation de la version initiale.",
                ],
            )

    def create_diffusion(self, renseignements):
        """
        Exemple de diffusion après validation.
        """

        renseignement_id = renseignements["DOS-0001"]

        version_id = self.fetchone(
            """
            SELECT id
            FROM version
            WHERE renseignement_id = %s
            ORDER BY numero DESC
            LIMIT 1
            """,
            [renseignement_id],
        )[0]

        self.execute_sql(
            """
            INSERT INTO diffusion (
                renseignement_id,
                version_id,
                destinataire,
                date,
                canal,
                motif
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            [
                renseignement_id,
                version_id,
                "Direction Générale",
                timezone.now(),
                "application",
                "Diffusion de démonstration.",
            ],
        )

    def create_audit_logs(self, users, dossiers, renseignements):
        logs = [
            (
                "admin.az",
                "CREATION",
                "dossier",
                dossiers["DOS-0001"],
                "autorisé",
            ),
            (
                "directeur",
                "VALIDATION",
                "renseignement",
                renseignements["DOS-0001"],
                "autorisé",
            ),
            (
                "analyste01",
                "CONSULTATION",
                "dossier",
                dossiers["DOS-0003"],
                "autorisé",
            ),
            (
                "securite01",
                "CONSULTATION",
                "dossier",
                dossiers["DOS-0004"],
                "autorisé",
            ),
        ]

        for username, action, type_objet, objet_id, resultat in logs:
            self.execute_sql(
                """
                INSERT INTO journal_acces (
                    acteur_id,
                    action,
                    type_objet,
                    objet_id,
                    horodatage,
                    resultat,
                    contexte
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    users[username],
                    action,
                    type_objet,
                    objet_id,
                    timezone.now(),
                    resultat,
                    "{}",
                ],
            )

    def handle(self, *_args, **options):
        if options["clear"]:
            raise CommandError(
                "Impossible d'effacer le seed : les pièces jointes, validations "
                "et journaux sont append-only. Utilisez une base de démonstration vierge."
            )

        if self.fetchone(
            "SELECT 1 FROM utilisateur WHERE identifiant = %s",
            ["admin.az"],
        ):
            raise CommandError(
                "Le seed existe déjà dans cette base. Utilisez une base de démonstration vierge."
            )

        try:
            with transaction.atomic():

                self.stdout.write("")
                self.stdout.write(
                    self.style.SUCCESS(
                        "=== SEED REGISTRE AZ ==="
                    )
                )
                self.stdout.write("")

                organisme_id = self.create_organisme()
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[OK] Organisme créé : {organisme_id}"
                    )
                )

                units = self.create_units(organisme_id)
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[OK] {len(units)} unités créées"
                    )
                )

                users = self.create_users(units)
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[OK] {len(users)} utilisateurs créés"
                    )
                )

                roles = self.create_roles()
                self.create_user_roles(users, roles)
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[OK] {len(roles)} rôles créés et affectés"
                    )
                )

                self.create_habilitations(users)
                self.stdout.write(
                    self.style.SUCCESS(
                        "[OK] Habilitations créées"
                    )
                )

                compartments = self.create_compartments(users)
                self.create_user_compartments(
                    users,
                    compartments,
                )
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[OK] {len(compartments)} compartiments créés"
                    )
                )

                rules = self.create_retention_rules()
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[OK] {len(rules)} règles de conservation créées"
                    )
                )

                dossiers = self.create_dossiers(
                    units,
                    rules,
                )
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[OK] {len(dossiers)} dossiers créés"
                    )
                )

                self.create_dossier_compartments(
                    dossiers,
                    compartments,
                )

                self.create_assignments(
                    users,
                    dossiers,
                )

                self.create_authorization(
                    users,
                    dossiers,
                )

                self.stdout.write(
                    self.style.SUCCESS(
                        "[OK] Accès, compartiments et affectations configurés"
                    )
                )

                renseignements = self.create_renseignements(
                    users,
                    dossiers,
                )
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[OK] {len(renseignements)} renseignements créés"
                    )
                )

                sources = self.create_sources()
                self.create_renseignement_sources(
                    renseignements,
                    sources,
                )

                self.create_attachments(sources)

                self.stdout.write(
                    self.style.SUCCESS(
                        "[OK] Sources et pièces jointes créées"
                    )
                )

                self.create_versions_and_validations(
                    users,
                    renseignements,
                )

                self.create_diffusion(renseignements)

                self.stdout.write(
                    self.style.SUCCESS(
                        "[OK] Versions, validations et diffusion créées"
                    )
                )

                self.create_audit_logs(
                    users,
                    dossiers,
                    renseignements,
                )

                self.stdout.write(
                    self.style.SUCCESS(
                        "[OK] Journal d'accès alimenté"
                    )
                )

                self.stdout.write("")
                self.stdout.write(
                    self.style.SUCCESS(
                        "=== SEED TERMINÉ AVEC SUCCÈS ==="
                    )
                )
                self.stdout.write("")

                self.stdout.write(
                    "Comptes de démonstration :"
                )

                self.stdout.write(
                    "  admin.az     / AzDemo2026!"
                )
                self.stdout.write(
                    "  directeur    / AzDemo2026!"
                    "  directeur02  / AzDemo2026!"
                )
                self.stdout.write(
                    "  analyste01   / AzDemo2026!"
                )
                self.stdout.write(
                    "  analyste02   / AzDemo2026!"
                )
                self.stdout.write(
                    "  securite01   / AzDemo2026!"
                )
                self.stdout.write(
                    "  agent01      / AzDemo2026!"
                )
                self.stdout.write(
                    "  agent02      / AzDemo2026!"
                )

        except Exception as exc:
            raise CommandError(
                f"Erreur pendant le seed : {exc}"
            ) from exc
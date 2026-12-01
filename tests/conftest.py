"""
Configuration Pytest.

Les modèles sont en `managed = False` : les migrations ne créent aucune table
métier. On charge donc schema.sql puis schema_security.sql dans la base de
test, AVANT les migrations (django_admin_log référence la table utilisateur).
"""
from pathlib import Path

import pytest
from django.db import connections
from django.db.models.signals import pre_migrate

RACINE = Path(__file__).resolve().parent.parent
_charge = set()


def _charger_schema(sender, using, **kwargs):
    if using in _charge:
        return
    connexion = connections[using]
    with connexion.cursor() as curseur:
        curseur.execute("SELECT to_regclass('public.utilisateur')")
        if curseur.fetchone()[0] is None:
            for nom in ("schema.sql", "schema_security.sql"):
                curseur.execute((RACINE / nom).read_text(encoding="utf-8"))
    _charge.add(using)


pre_migrate.connect(_charger_schema, dispatch_uid="az_charger_schema")


# ---------------------------------------------------------------------------
# Fabrique de données de test
# ---------------------------------------------------------------------------
from datetime import timedelta  # noqa: E402

from django.utils import timezone  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.access.models import (  # noqa: E402
    AffectationDossier,
    AutorisationDossier,
    Blocage,
    Compartiment,
    DossierCompartiment,
    UtilisateurCompartiment,
)
from apps.access.services import ROLE_ACTIONS  # noqa: E402
from apps.dossiers.models import Dossier, Renseignement, Version  # noqa: E402
from apps.users.models import (  # noqa: E402
    Habilitation,
    Organisme,
    Role,
    UniteOrg,
    Utilisateur,
    UtilisateurRole,
)

MOT_DE_PASSE = "MotDePasse123!"


class Monde:
    """Petit univers de test : unité, rôles, utilisateurs, dossiers..."""

    def __init__(self):
        self.maintenant = timezone.now()
        self.hier = self.maintenant - timedelta(days=1)
        organisme = Organisme.objects.create(nom="Organisme test")
        self.unite = UniteOrg.objects.create(organisme=organisme, nom="Cellule test")
        for code in ROLE_ACTIONS:
            Role.objects.get_or_create(code=code, defaults={"libelle": code})

    def utilisateur(self, identifiant, role="analyste", niveau=2,
                    statut="actif", date_fin=None):
        user = Utilisateur(identifiant=identifiant, unite=self.unite,
                           statut=statut, date_fin=date_fin)
        user.set_password(MOT_DE_PASSE)
        user.save()
        if role:
            UtilisateurRole.objects.create(
                utilisateur=user, role=Role.objects.get(code=role), debut=self.hier)
        if niveau is not None:
            Habilitation.objects.create(
                utilisateur=user, niveau_max=niveau, debut=self.hier, autorite="test")
        return user

    def dossier(self, niveau=1, statut="actif", titre="Dossier test"):
        return Dossier.objects.create(
            titre=titre, finalite="Test", unite=self.unite, niveau=niveau, statut=statut)

    def affecter(self, user, dossier, fin=None):
        AffectationDossier.objects.create(
            utilisateur=user, dossier=dossier, debut=self.hier, fin=fin)

    def compartiment(self, code, dossier=None, utilisateurs=()):
        compartiment = Compartiment.objects.create(code=code)
        if dossier is not None:
            DossierCompartiment.objects.create(dossier=dossier, compartiment=compartiment)
        for user in utilisateurs:
            UtilisateurCompartiment.objects.create(
                utilisateur=user, compartiment=compartiment, debut=self.hier)
        return compartiment

    def bloquer(self, dossier, decideur, fin=None):
        return Blocage.objects.create(
            dossier=dossier, type="suspension", motif="Test",
            decideur=decideur, debut=self.hier, fin=fin)

    def autoriser(self, user, dossier, approbateur, expiration=None):
        return AutorisationDossier.objects.create(
            utilisateur=user, dossier=dossier, motif="Test", approbateur=approbateur,
            expiration=expiration or self.maintenant + timedelta(days=1))

    def renseignement(self, dossier, auteur, statut="brouillon", niveau=1,
                      titre="Renseignement test", contenu="Texte de test"):
        renseignement = Renseignement.objects.create(
            dossier=dossier, titre=titre, type="fait", niveau=niveau, statut=statut,
            auteur=auteur, date_fait="2026-11-01")
        Version.objects.create(
            renseignement=renseignement, numero=1, contenu=contenu,
            auteur=auteur, motif="Création initiale")
        return renseignement

    def client(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client


@pytest.fixture
def monde(db):
    return Monde()


@pytest.fixture(autouse=True)
def hacheur_rapide(settings):
    """Hachage MD5 en test uniquement : set_password() devient instantané."""
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    settings.DEBUG = True
    settings.ALLOWED_HOSTS = ["testserver", "localhost"]
    settings.SECURE_SSL_REDIRECT = False
    settings.SECURE_HSTS_SECONDS = 0
    from django.core.cache import cache
    cache.clear()
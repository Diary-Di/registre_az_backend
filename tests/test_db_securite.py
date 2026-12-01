"""Garanties portées par PostgreSQL : triggers et contraintes (schema_security.sql)."""
import pytest
from django.db import DatabaseError, connection, transaction

from apps.access.models import JournalAcces
from apps.dossiers.models import PieceJointe, Renseignement, Source, Validation, Version


def interdit():
    """Attend une erreur SQL sans casser la transaction du test."""
    return pytest.raises(DatabaseError)


def sql(requete):
    with connection.cursor() as curseur:
        curseur.execute(requete)


@pytest.fixture
def valide(monde):
    """Un renseignement validé par un autre que son auteur."""
    auteur = monde.utilisateur("analyste1")
    chef = monde.utilisateur("chef1", role="chef_cellule")
    dossier = monde.dossier()
    r = monde.renseignement(dossier, auteur, statut="soumis")
    version = Version.objects.get(renseignement=r)
    validation = Validation.objects.create(
        renseignement=r, version=version, decision="accepté", reviseur=chef)
    return r, version, validation, auteur, chef


# --- Journal d'audit en ajout seul ------------------------------------------
@pytest.fixture
def ligne_journal(monde):
    user = monde.utilisateur("analyste1")
    return JournalAcces.objects.create(
        acteur=user, action="lire", type_objet="dossier", objet_id=1, resultat="autorisé")


def test_journal_modification_interdite(ligne_journal):
    with interdit(), transaction.atomic():
        JournalAcces.objects.filter(pk=ligne_journal.pk).update(resultat="refusé")


def test_journal_suppression_interdite(ligne_journal):
    with interdit(), transaction.atomic():
        JournalAcces.objects.filter(pk=ligne_journal.pk).delete()


def test_journal_truncate_interdit(ligne_journal):
    with interdit(), transaction.atomic():
        sql("TRUNCATE journal_acces")


def test_journal_insertion_possible(ligne_journal):
    assert JournalAcces.objects.filter(pk=ligne_journal.pk).exists()


# --- Versions -----------------------------------------------------------------
def test_version_validee_non_modifiable(valide):
    _, version, *_ = valide
    with interdit(), transaction.atomic():
        Version.objects.filter(pk=version.pk).update(contenu="falsifié")


def test_version_validee_non_supprimable(valide):
    _, version, *_ = valide
    with interdit(), transaction.atomic():
        Version.objects.filter(pk=version.pk).delete()


def test_version_non_validee_reste_modifiable(monde):
    auteur = monde.utilisateur("analyste1")
    r = monde.renseignement(monde.dossier(), auteur)
    Version.objects.filter(renseignement=r).update(contenu="corrigé")
    assert Version.objects.get(renseignement=r).contenu == "corrigé"


# --- Validation ---------------------------------------------------------------
def test_validation_non_modifiable(valide):
    _, _, validation, *_ = valide
    with interdit(), transaction.atomic():
        Validation.objects.filter(pk=validation.pk).update(decision="rejet")


def test_validation_non_supprimable(valide):
    _, _, validation, *_ = valide
    with interdit(), transaction.atomic():
        Validation.objects.filter(pk=validation.pk).delete()


def test_la_base_refuse_la_validation_par_l_auteur(monde):
    chef = monde.utilisateur("chef1", role="chef_cellule")
    r = monde.renseignement(monde.dossier(), chef, statut="soumis")
    version = Version.objects.get(renseignement=r)
    with interdit(), transaction.atomic():
        Validation.objects.create(
            renseignement=r, version=version, decision="accepté", reviseur=chef)
    assert not Validation.objects.exists()


def test_la_base_refuse_une_version_d_un_autre_renseignement(monde):
    auteur = monde.utilisateur("analyste1")
    chef = monde.utilisateur("chef1", role="chef_cellule")
    dossier = monde.dossier()
    r1 = monde.renseignement(dossier, auteur, statut="soumis")
    r2 = monde.renseignement(dossier, auteur, statut="soumis")
    version_de_r2 = Version.objects.get(renseignement=r2)
    with interdit(), transaction.atomic():
        Validation.objects.create(
            renseignement=r1, version=version_de_r2, decision="accepté", reviseur=chef)


# --- Pièces jointes -----------------------------------------------------------
def test_piece_jointe_non_modifiable_ni_supprimable(monde):
    auteur = monde.utilisateur("analyste1")
    source = Source.objects.create(titre="Source")
    piece = PieceJointe.objects.create(
        source=source, objet_stockage="cle", empreinte="a" * 64,
        type="text/plain", niveau=1, taille=3)
    with interdit(), transaction.atomic():
        PieceJointe.objects.filter(pk=piece.pk).update(niveau=0)
    with interdit(), transaction.atomic():
        PieceJointe.objects.filter(pk=piece.pk).delete()


# --- Contraintes d'intégrité --------------------------------------------------
def test_renseignement_moins_classifie_que_son_dossier(monde):
    auteur = monde.utilisateur("analyste1")
    dossier = monde.dossier(niveau=3)
    with interdit(), transaction.atomic():
        monde.renseignement(dossier, auteur, niveau=1)


def test_statuts_hors_liste_refuses(monde):
    auteur = monde.utilisateur("analyste1")
    with interdit(), transaction.atomic():
        monde.dossier(statut="n_importe_quoi")
    r = monde.renseignement(monde.dossier(), auteur)
    with interdit(), transaction.atomic():
        Renseignement.objects.filter(pk=r.pk).update(statut="n_importe_quoi")


def test_habilitations_qui_se_chevauchent_refusees(monde):
    from apps.users.models import Habilitation
    user = monde.utilisateur("analyste1", niveau=2)  # habilitation ouverte depuis hier
    with interdit(), transaction.atomic():
        Habilitation.objects.create(
            utilisateur=user, niveau_max=3, debut=monde.maintenant, autorite="test")


@pytest.mark.django_db
def test_rls_est_active_sur_les_tables_metier():
    with connection.cursor() as curseur:
        curseur.execute("""
            SELECT relname, relrowsecurity
            FROM pg_class
            WHERE relname IN ('dossier', 'renseignement', 'piece_jointe', 'version')
        """)
        lignes = dict(curseur.fetchall())
    assert lignes
    assert all(lignes.get(table) for table in (
        "dossier", "renseignement", "piece_jointe", "version"))
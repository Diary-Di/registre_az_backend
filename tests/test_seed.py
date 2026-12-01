import pytest
from django.core.management import CommandError, call_command

from apps.access.models import AffectationDossier
from apps.access.services import Refus, evaluer_acces
from apps.dossiers.models import Dossier
from apps.users.models import Utilisateur


@pytest.mark.django_db
def test_seed_creates_demo_data_matching_schema(monkeypatch):
    monkeypatch.setenv("AZ_DEMO_PASSWORD", "MotDePasseDemo-Test-2026!")
    call_command("seed_roles")
    call_command("seed")

    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT d.niveau, r.niveau, r.statut, v.decision, p.source_id,
                   p.niveau
            FROM dossier d
            JOIN renseignement r ON r.dossier_id = d.id
            JOIN renseignement_source rs ON rs.renseignement_id = r.id
            JOIN source src ON src.id = rs.source_id
            JOIN piece_jointe p ON p.source_id = src.id
            JOIN validation v ON v.renseignement_id = r.id
            ORDER BY d.niveau
            """
        )
        rows = cursor.fetchall()

    assert len(rows) == 5
    assert [row[0] for row in rows] == [0, 1, 2, 3, 4]
    assert all(row[1] >= row[0] for row in rows)
    assert all(row[2] == "valide" for row in rows)
    assert all(row[3] == "accepté" for row in rows)
    assert all(row[4] is not None for row in rows)
    assert all(row[5] >= row[1] for row in rows)

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT count(*)
            FROM validation v
            JOIN renseignement r ON r.id = v.renseignement_id
            WHERE v.reviseur_id = r.auteur_id
            """
        )
        assert cursor.fetchone()[0] == 0

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM journal_acces WHERE resultat != 'autorisé'"
        )
        assert cursor.fetchone()[0] == 0

    assert Dossier.objects.count() == 5
    assert not Utilisateur.objects.filter(mfa_actif=True).exists()

    analyste = Utilisateur.objects.get(identifiant="analyste01")
    dossier = Dossier.objects.get(titre="Analyse restreinte")
    evaluer_acces(analyste, dossier, "lire")

    analyste_temporaire = Utilisateur.objects.get(identifiant="analyste02")
    assert not AffectationDossier.objects.filter(
        utilisateur=analyste_temporaire, dossier=dossier
    ).exists()
    evaluer_acces(analyste_temporaire, dossier, "lire")

    administrateur = Utilisateur.objects.get(identifiant="admin.az")
    dossier_public = Dossier.objects.get(titre="Information publique")
    with pytest.raises(Refus) as refus:
        evaluer_acces(administrateur, dossier_public, "lire")
    assert refus.value.condition == 2

    with pytest.raises(CommandError, match="existe déjà"):
        call_command("seed")
    with pytest.raises(CommandError, match="append-only"):
        call_command("seed", clear=True)
    assert Dossier.objects.count() == 5

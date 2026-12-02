from datetime import timedelta

from apps.access.models import AutorisationDossier, Blocage, JournalAcces
from apps.dossiers.models import Diffusion


def test_conformite_peut_creer_et_lever_un_blocage(monde):
    conformite = monde.utilisateur("conformite1", role="conformite")
    dossier = monde.dossier()
    client = monde.client(conformite)

    cree = client.post("/api/admin/blocages/", {
        "dossier_id": dossier.id,
        "type": "gel litige",
        "motif": "Litige en cours",
    }, format="json")

    assert cree.status_code == 201
    blocage = Blocage.objects.get(pk=cree.json()["id"])
    leve = client.patch(f"/api/admin/blocages/{blocage.id}/lever/")
    assert leve.status_code == 200
    blocage.refresh_from_db()
    assert blocage.fin is not None


def test_auditeur_consulte_uniquement_le_journal(monde):
    auditeur = monde.utilisateur("auditeur1", role="auditeur")
    analyste = monde.utilisateur("analyste1")
    JournalAcces.objects.create(
        acteur=analyste,
        action="recherche",
        type_objet="renseignement",
        objet_id=12,
        resultat="autorisé",
        contexte={"test": True},
    )

    reponse = monde.client(auditeur).get("/api/audit/journal/")

    assert reponse.status_code == 200
    assert reponse.json()["count"] >= 1
    assert reponse.json()["results"][0]["contexte"]["test"] is True


def test_directeur_exporte_une_fiche_validee(monde):
    directeur = monde.utilisateur("directeur1", role="directeur_service", niveau=2)
    analyste = monde.utilisateur("analyste1")
    dossier = monde.dossier(niveau=1)
    monde.affecter(directeur, dossier)
    renseignement = monde.renseignement(
        dossier, analyste, statut="valide", niveau=1,
    )

    reponse = monde.client(directeur).post(
        f"/api/renseignements/{renseignement.id}/exporter/",
        {
            "destinataire": "Service partenaire",
            "motif": "Transmission autorisée",
            "canal": "support_chiffre",
        },
        format="json",
    )

    assert reponse.status_code == 201
    assert Diffusion.objects.filter(renseignement=renseignement).count() == 1
    assert JournalAcces.objects.filter(
        acteur=directeur,
        action="export",
        type_objet="renseignement",
        objet_id=renseignement.id,
        resultat="autorisé",
    ).exists()

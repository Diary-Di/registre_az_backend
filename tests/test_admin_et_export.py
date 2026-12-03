from datetime import timedelta

from apps.access.models import AutorisationDossier, Blocage, JournalAcces
from apps.users.models import Habilitation, Organisme, Role, UniteOrg, Utilisateur, UtilisateurRole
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


def test_admin_technique_consulte_les_journaux(monde):
    admin = monde.utilisateur("admin1", role="admin_technique")
    JournalAcces.objects.create(
        acteur=admin,
        action="administrer",
        type_objet="utilisateur",
        objet_id=1,
        resultat="autorisé",
        contexte={"test": True},
    )

    reponse = monde.client(admin).get("/api/audit/journal/")

    assert reponse.status_code == 200
    assert any(item["action"] == "administrer" for item in reponse.json()["results"])


def test_admin_gere_les_comptes_de_toutes_les_unites_de_son_organisme(monde):
    admin = monde.utilisateur("admin1", role="admin_technique")
    unite = UniteOrg.objects.create(organisme=monde.unite.organisme, nom="Autre unité")
    compte = Utilisateur.objects.create(
        identifiant="analyste-autre-unite",
        unite=unite,
        statut="actif",
    )
    UtilisateurRole.objects.create(
        utilisateur=compte,
        role=Role.objects.get(code="analyste"),
        debut=monde.hier,
    )
    Habilitation.objects.create(
        utilisateur=compte,
        niveau_max=1,
        debut=monde.hier,
        autorite="test",
    )
    client = monde.client(admin)

    liste = client.get("/api/admin/comptes/")

    assert liste.status_code == 200
    analyste = next(item for item in liste.json() if item["id"] == compte.id)
    assert analyste["roles"] == ["analyste"]
    assert client.patch(
        "/api/admin/comptes/",
        {"utilisateur_id": compte.id, "niveau_max": 3, "roles": ["auditeur"]},
        format="json",
    ).status_code == 200
    assert Habilitation.objects.filter(
        utilisateur=compte,
        niveau_max=3,
        fin__isnull=True,
    ).exists()
    assert UtilisateurRole.objects.filter(
        utilisateur=compte,
        role__code="auditeur",
        fin__isnull=True,
    ).exists()


def test_admin_ne_gere_pas_les_comptes_d_un_autre_organisme(monde):
    admin = monde.utilisateur("admin1", role="admin_technique")
    organisme = Organisme.objects.create(nom="Autre organisme")
    unite = UniteOrg.objects.create(organisme=organisme, nom="Unité externe")
    compte = Utilisateur.objects.create(
        identifiant="compte-externe",
        unite=unite,
        statut="actif",
    )
    client = monde.client(admin)

    liste = client.get("/api/admin/comptes/")
    modification = client.patch(
        "/api/admin/comptes/",
        {"utilisateur_id": compte.id, "statut": "suspendu"},
        format="json",
    )

    assert liste.status_code == 200
    assert all(item["id"] != compte.id for item in liste.json())
    assert modification.status_code == 403
    compte.refresh_from_db()
    assert compte.statut == "actif"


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

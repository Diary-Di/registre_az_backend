"""Liste, détail et ouverture de dossiers : masquage et refus neutres."""
from apps.access.models import AffectationDossier, DossierCompartiment, JournalAcces
from apps.dossiers.models import Dossier


def refus(user):
    return JournalAcces.objects.filter(acteur=user, resultat="refusé")


def test_la_liste_masque_les_dossiers_inaccessibles(monde):
    user = monde.utilisateur("analyste1")
    visible = monde.dossier(titre="Visible")
    monde.affecter(user, visible)
    monde.dossier(titre="Secret non affecté")
    haut = monde.dossier(niveau=4, titre="Secret niveau 4")
    monde.affecter(user, haut)

    corps = monde.client(user).get("/api/dossiers/").json()
    assert [d["titre"] for d in corps["results"]] == ["Visible"]


def test_detail_accessible(monde):
    user = monde.utilisateur("analyste1")
    dossier = monde.dossier()
    monde.affecter(user, dossier)
    reponse = monde.client(user).get(f"/api/dossiers/{dossier.id}/")
    assert reponse.status_code == 200
    assert reponse.json()["id"] == dossier.id


def test_detail_refuse_et_journalise_la_condition(monde):
    user = monde.utilisateur("analyste1")
    dossier = monde.dossier()  # non affecté
    reponse = monde.client(user).get(f"/api/dossiers/{dossier.id}/")
    assert reponse.status_code == 403
    ligne = refus(user).get()
    assert ligne.contexte["condition"] == 5


def test_refus_ne_revele_ni_titre_ni_existence(monde):
    user = monde.utilisateur("analyste1")
    dossier = monde.dossier(titre="Titre confidentiel")
    client = monde.client(user)

    existant = client.get(f"/api/dossiers/{dossier.id}/")
    inexistant = client.get("/api/dossiers/999999/")

    assert existant.status_code == inexistant.status_code == 403
    assert existant.json() == inexistant.json()
    assert "confidentiel" not in existant.content.decode()


def test_consultation_autorisee_est_journalisee(monde):
    user = monde.utilisateur("analyste1")
    dossier = monde.dossier()
    monde.affecter(user, dossier)
    monde.client(user).get(f"/api/dossiers/{dossier.id}/")
    assert JournalAcces.objects.filter(
        acteur=user, action="lire", type_objet="dossier",
        objet_id=dossier.id, resultat="autorisé").exists()


# --- Ouverture (MO 01) ------------------------------------------------------
CORPS = {"titre": "Nouveau dossier", "finalite": "Test", "niveau": 1}


def test_un_chef_ouvre_un_dossier_et_y_est_affecte(monde):
    chef = monde.utilisateur("chef1", role="chef_cellule")
    analyste = monde.utilisateur("analyste1")
    reponse = monde.client(chef).post(
        "/api/dossiers/", {**CORPS, "membres": ["analyste1"]}, format="json")
    assert reponse.status_code == 201
    dossier = Dossier.objects.get(pk=reponse.json()["id"])
    assert dossier.statut == "actif"
    assert AffectationDossier.objects.filter(
        utilisateur=chef, dossier=dossier, fonction="Ouverture").exists()
    assert AffectationDossier.objects.filter(utilisateur=analyste, dossier=dossier).exists()
    assert JournalAcces.objects.filter(
        action="creer", type_objet="dossier", objet_id=dossier.id,
        resultat="autorisé").exists()


def test_un_analyste_ne_peut_pas_ouvrir(monde):
    analyste = monde.utilisateur("analyste1")
    reponse = monde.client(analyste).post("/api/dossiers/", CORPS, format="json")
    assert reponse.status_code == 403
    assert refus(analyste).get().contexte["condition"] == 2
    assert not Dossier.objects.exists()


def test_ouverture_au_dessus_de_son_habilitation(monde):
    chef = monde.utilisateur("chef1", role="chef_cellule", niveau=2)
    reponse = monde.client(chef).post(
        "/api/dossiers/", {**CORPS, "niveau": 3}, format="json")
    assert reponse.status_code == 403
    assert refus(chef).get().contexte["condition"] == 3
    assert not Dossier.objects.exists()


def test_ouverture_avec_compartiment_non_detenu(monde):
    chef = monde.utilisateur("chef1", role="chef_cellule")
    monde.compartiment("COMP-A")
    reponse = monde.client(chef).post(
        "/api/dossiers/", {**CORPS, "compartiments": ["COMP-A"]}, format="json")
    assert reponse.status_code == 403
    assert not Dossier.objects.exists()


def test_compartiment_inconnu_meme_refus_que_non_detenu(monde):
    chef = monde.utilisateur("chef1", role="chef_cellule")
    reponse = monde.client(chef).post(
        "/api/dossiers/", {**CORPS, "compartiments": ["INCONNU"]}, format="json")
    assert reponse.status_code == 403


def test_ouverture_avec_compartiment_detenu(monde):
    chef = monde.utilisateur("chef1", role="chef_cellule")
    compartiment = monde.compartiment("COMP-A", utilisateurs=[chef])
    reponse = monde.client(chef).post(
        "/api/dossiers/", {**CORPS, "compartiments": ["COMP-A"]}, format="json")
    assert reponse.status_code == 201
    assert DossierCompartiment.objects.filter(
        dossier_id=reponse.json()["id"], compartiment=compartiment).exists()


def test_ouverture_niveau_3_exige_un_compartiment_detenu(monde):
    chef = monde.utilisateur("chef1", role="chef_cellule", niveau=3)
    reponse = monde.client(chef).post(
        "/api/dossiers/", {**CORPS, "niveau": 3}, format="json")
    assert reponse.status_code == 403
    assert not Dossier.objects.exists()


def test_ouverture_niveau_4_est_bloquee_sans_circuit_d_approbation(monde):
    chef = monde.utilisateur("chef1", role="chef_cellule", niveau=4)
    compartiment = monde.compartiment("COMP-4", utilisateurs=[chef])
    reponse = monde.client(chef).post(
        "/api/dossiers/",
        {**CORPS, "niveau": 4, "compartiments": [compartiment.code]}, format="json")
    assert reponse.status_code == 403
    assert not Dossier.objects.exists()


def test_un_affecte_sans_le_compartiment_ne_voit_pas_le_dossier(monde):
    chef = monde.utilisateur("chef1", role="chef_cellule")
    analyste = monde.utilisateur("analyste1")
    monde.compartiment("COMP-A", utilisateurs=[chef])
    monde.client(chef).post(
        "/api/dossiers/",
        {**CORPS, "compartiments": ["COMP-A"], "membres": ["analyste1"]}, format="json")
    assert len(monde.client(chef).get("/api/dossiers/").json()["results"]) == 1
    assert monde.client(analyste).get("/api/dossiers/").json()["results"] == []


def test_ouverture_validations_de_saisie(monde):
    chef = monde.utilisateur("chef1", role="chef_cellule")
    client = monde.client(chef)
    assert client.post("/api/dossiers/", {**CORPS, "niveau": 5}, format="json").status_code == 400
    assert client.post("/api/dossiers/", {"titre": "x"}, format="json").status_code == 400
    assert client.post(
        "/api/dossiers/", {**CORPS, "membres": ["fantome"]}, format="json").status_code == 400
    assert not Dossier.objects.exists()
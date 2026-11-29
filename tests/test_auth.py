from datetime import timedelta

from rest_framework.test import APIClient

from tests.conftest import MOT_DE_PASSE


def connexion(identifiant, mot_de_passe=MOT_DE_PASSE):
    return APIClient().post(
        "/api/auth/login/", {"identifiant": identifiant, "password": mot_de_passe},
        format="json")


def test_login_valide_renvoie_les_jetons(monde):
    monde.utilisateur("analyste1")
    reponse = connexion("analyste1")
    assert reponse.status_code == 200
    assert {"access", "refresh"} <= set(reponse.json())


def test_login_mauvais_mot_de_passe(monde):
    monde.utilisateur("analyste1")
    assert connexion("analyste1", "faux").status_code == 401


def test_login_identifiant_inconnu(monde):
    assert connexion("personne").status_code == 401


def test_login_compte_suspendu_refuse(monde):
    monde.utilisateur("suspendu", statut="suspendu")
    assert connexion("suspendu").status_code == 401


def test_login_compte_expire_refuse(monde):
    monde.utilisateur("expire", date_fin=monde.maintenant.date() - timedelta(days=1))
    assert connexion("expire").status_code == 401


def test_me_exige_un_jeton(monde):
    assert APIClient().get("/api/auth/me/").status_code == 401


def test_me_avec_jeton_renvoie_roles_et_niveau(monde):
    monde.utilisateur("chef1", role="chef_cellule", niveau=3)
    jeton = connexion("chef1").json()["access"]
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {jeton}")
    corps = client.get("/api/auth/me/").json()
    assert corps["identifiant"] == "chef1"
    assert corps["roles"] == ["chef_cellule"]
    assert corps["niveau_max"] == 3


def test_toutes_les_routes_metier_exigent_un_jeton(monde):
    client = APIClient()
    for chemin in ["/api/dossiers/", "/api/dossiers/1/", "/api/renseignements/1/",
                   "/api/renseignements/a-valider/", "/api/renseignements/recherche/?q=test",
                   "/api/renseignements/pieces/1/telecharger/"]:
        assert client.get(chemin).status_code == 401, chemin
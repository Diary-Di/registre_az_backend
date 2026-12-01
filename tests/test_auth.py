import base64
import hashlib
import hmac
import struct
import time
from datetime import timedelta

from django.db import connection
import pytest
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from tests.conftest import MOT_DE_PASSE
from apps.users.mfa import chiffrer_secret


def connexion(identifiant, mot_de_passe=MOT_DE_PASSE):
    return APIClient().post(
        "/api/auth/login/", {"identifiant": identifiant, "password": mot_de_passe},
        format="json")


def test_login_valide_renvoie_les_jetons(monde):
    monde.utilisateur("analyste1")
    reponse = connexion("analyste1")
    assert reponse.status_code == 200
    assert "access" in reponse.json()
    assert "refresh" not in reponse.json()
    cookie = reponse.cookies["az_refresh"]
    assert cookie["httponly"]
    assert cookie["samesite"] == "Strict"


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


def test_contexte_rls_est_nettoye_apres_la_requete(monde):
    monde.utilisateur("analyste1")
    jeton = connexion("analyste1").json()["access"]
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {jeton}")
    assert client.get("/api/auth/me/").status_code == 200
    with connection.cursor() as curseur:
        curseur.execute("SELECT current_setting('app.user_id', TRUE)")
        assert curseur.fetchone()[0] == ""


@pytest.mark.django_db
def test_login_avec_role_az_app_ecrit_le_journal_rls(monde):
    user = monde.utilisateur("az-app-login")
    with connection.cursor() as curseur:
        curseur.execute(
            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s",
            ["az_app"],
        )
        role = curseur.fetchone()
        if role is None:
            pytest.skip("Le rôle az_app doit être provisionné pour ce test d'intégration.")
        assert role == (False, False)
        curseur.execute(
            "SELECT current_user, "
            "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user)"
        )
        current_role, is_superuser = curseur.fetchone()
        curseur.execute("SELECT pg_has_role(current_user, %s, 'MEMBER')", ["az_app"])
        est_membre = curseur.fetchone()[0]
        if current_role != "az_app" and not is_superuser and not est_membre:
            pytest.skip("L'utilisateur PostgreSQL du test ne peut pas SET ROLE az_app.")

        if current_role != "az_app":
            curseur.execute("GRANT USAGE ON SCHEMA public TO az_app")
            curseur.execute(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO az_app"
            )
            curseur.execute(
                "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO az_app"
            )
            curseur.execute("SET ROLE az_app")

    try:
        reponse = APIClient().post(
            "/api/auth/login/",
            {"identifiant": "az-app-login", "password": MOT_DE_PASSE},
            format="json",
        )
        assert reponse.status_code == 200
        with connection.cursor() as curseur:
            curseur.execute("SELECT current_setting('app.user_id', TRUE)")
            assert curseur.fetchone()[0] == ""
    finally:
        if current_role != "az_app":
            with connection.cursor() as curseur:
                curseur.execute("RESET ROLE")


def test_refresh_rotatif_et_logout_revoque_le_cookie(monde):
    monde.utilisateur("analyste1")
    client = APIClient()
    login = client.post(
        "/api/auth/login/", {"identifiant": "analyste1", "password": MOT_DE_PASSE},
        format="json")
    assert login.status_code == 200
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['access']}")
    ancien = client.cookies["az_refresh"].value
    renouvele = client.post("/api/auth/refresh/")
    assert renouvele.status_code == 200
    assert "access" in renouvele.json()
    nouveau = client.cookies["az_refresh"].value
    assert nouveau != ancien
    assert client.post("/api/auth/logout/").status_code == 204
    assert client.post("/api/auth/refresh/").status_code == 401


def test_login_refresh_et_logout_ignorent_un_access_expire(monde):
    user = monde.utilisateur("analyste-expire")
    client = APIClient()
    access_expire = AccessToken.for_user(user)
    access_expire.set_exp(lifetime=timedelta(seconds=-1))
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {access_expire}")

    login = client.post(
        "/api/auth/login/",
        {"identifiant": "analyste-expire", "password": MOT_DE_PASSE},
        format="json",
    )
    assert login.status_code == 200
    assert client.post("/api/auth/refresh/").status_code == 200
    assert client.post("/api/auth/logout/").status_code == 204
    assert client.post("/api/auth/refresh/").status_code == 401


def code_totp(secret):
    cle = base64.b32decode(secret + "=" * (-len(secret) % 8))
    compteur = int(time.time() // 30)
    digest = hmac.new(cle, struct.pack(">Q", compteur), hashlib.sha1).digest()
    offset = digest[-1] & 15
    valeur = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return f"{valeur % 1_000_000:06d}"


def test_login_mfa_verifie_le_code_totp(monde):
    user = monde.utilisateur("mfa")
    secret = "JBSWY3DPEHPK3PXP"
    user.mfa_actif = True
    user.mfa_secret = chiffrer_secret(secret)
    user.save(update_fields=["mfa_actif", "mfa_secret"])

    client = APIClient()
    demande = client.post(
        "/api/auth/login/", {"identifiant": "mfa", "password": MOT_DE_PASSE}, format="json")
    assert demande.status_code == 202
    challenge = demande.json()["challenge"]
    access_expire = AccessToken.for_user(user)
    access_expire.set_exp(lifetime=timedelta(seconds=-1))
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {access_expire}")
    refuse = client.post("/api/auth/mfa/verify/",
                         {"challenge": challenge, "code": "000000"}, format="json")
    assert refuse.status_code == 401
    accepte = client.post(
        "/api/auth/mfa/verify/",
        {"challenge": challenge, "code": code_totp(secret)}, format="json")
    assert accepte.status_code == 200
    assert "access" in accepte.json() and "az_refresh" in client.cookies


def test_mfa_enrolment_active_le_deuxieme_facteur(monde):
    user = monde.utilisateur("a-enroler")
    client = monde.client(user)
    setup = client.post("/api/auth/mfa/setup/")
    assert setup.status_code == 200
    secret = setup.json()["secret"]
    confirmation = client.post(
        "/api/auth/mfa/confirm/", {"secret": secret, "code": code_totp(secret)},
        format="json")
    assert confirmation.status_code == 200
    user.refresh_from_db()
    assert user.mfa_actif
    assert user.mfa_secret != secret


def test_toutes_les_routes_metier_exigent_un_jeton(monde):
    client = APIClient()
    for chemin in ["/api/dossiers/", "/api/dossiers/1/", "/api/renseignements/1/",
                   "/api/renseignements/a-valider/", "/api/renseignements/recherche/?q=test",
                   "/api/renseignements/pieces/1/telecharger/"]:
        assert client.get(chemin).status_code == 401, chemin
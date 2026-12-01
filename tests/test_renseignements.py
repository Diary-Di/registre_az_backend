"""Création, liste, détail et sources des renseignements."""
import pytest
from django.utils import timezone

from apps.access.models import JournalAcces
from apps.dossiers.models import Renseignement, RenseignementSource, Version

CORPS = {"titre": "Fait observé", "type": "fait", "niveau": 1,
         "date_fait": "2026-11-01", "contenu": "Texte de la version 1"}


@pytest.fixture
def scene(monde):
    auteur = monde.utilisateur("analyste1")
    dossier = monde.dossier(niveau=1)
    monde.affecter(auteur, dossier)
    return monde, auteur, dossier


def creer(monde, user, dossier_id, **corps):
    return monde.client(user).post(
        f"/api/dossiers/{dossier_id}/renseignements/", {**CORPS, **corps}, format="json")


def ids(reponse):
    return [r["id"] for r in reponse.json()["results"]]


# --- Création ---------------------------------------------------------------
def test_creation_brouillon_et_version_1(scene):
    monde, auteur, dossier = scene
    reponse = creer(monde, auteur, dossier.id)
    assert reponse.status_code == 201
    corps = reponse.json()
    assert corps["statut"] == "brouillon" and corps["auteur"] == auteur.id
    version = Version.objects.get(renseignement_id=corps["id"])
    assert version.numero == 1 and version.contenu == CORPS["contenu"]


def test_creation_est_journalisee(scene):
    monde, auteur, dossier = scene
    r = creer(monde, auteur, dossier.id).json()
    assert JournalAcces.objects.filter(
        action="creer", type_objet="renseignement", objet_id=r["id"],
        resultat="autorisé").count() == 1


def test_creation_dossier_non_affecte_refusee(monde):
    user = monde.utilisateur("analyste1")
    dossier = monde.dossier()
    assert creer(monde, user, dossier.id).status_code == 403
    assert not Renseignement.objects.exists()


def test_creation_niveau_au_dessus_de_l_habilitation(scene):
    monde, auteur, dossier = scene  # habilitation 2
    assert creer(monde, auteur, dossier.id, niveau=3).status_code == 403
    assert not Renseignement.objects.exists()
    refus = JournalAcces.objects.get(action="creer", resultat="refusé")
    assert refus.contexte["condition"] == 3


def test_creation_niveau_inferieur_a_celui_du_dossier(monde):
    user = monde.utilisateur("analyste1", niveau=2)
    dossier = monde.dossier(niveau=2)
    monde.affecter(user, dossier)
    reponse = creer(monde, user, dossier.id, niveau=1)
    assert reponse.status_code == 400 and "niveau" in reponse.json()


def test_creation_champ_obligatoire_manquant(scene):
    monde, auteur, dossier = scene
    corps = {k: v for k, v in CORPS.items() if k != "contenu"}
    reponse = monde.client(auteur).post(
        f"/api/dossiers/{dossier.id}/renseignements/", corps, format="json")
    assert reponse.status_code == 400


def test_creation_dossier_inexistant_meme_refus(scene):
    monde, auteur, _ = scene
    assert creer(monde, auteur, 99999).status_code == 403


# --- Liste ------------------------------------------------------------------
def liste(monde, user, dossier):
    return monde.client(user).get(f"/api/dossiers/{dossier.id}/renseignements/")


def test_un_brouillon_n_est_visible_que_par_son_auteur(scene):
    monde, auteur, dossier = scene
    autre = monde.utilisateur("autre")
    monde.affecter(autre, dossier)
    r = monde.renseignement(dossier, auteur)
    assert ids(liste(monde, auteur, dossier)) == [r.id]
    assert ids(liste(monde, autre, dossier)) == []


def test_un_renseignement_soumis_est_visible_par_les_autres(scene):
    monde, auteur, dossier = scene
    autre = monde.utilisateur("autre")
    monde.affecter(autre, dossier)
    r = monde.renseignement(dossier, auteur, statut="soumis")
    assert ids(liste(monde, autre, dossier)) == [r.id]


def test_la_liste_masque_un_niveau_superieur_a_l_habilitation(monde):
    auteur = monde.utilisateur("auteur", niveau=3)
    bas = monde.utilisateur("bas", niveau=1)
    dossier = monde.dossier(niveau=1)
    monde.affecter(auteur, dossier)
    monde.affecter(bas, dossier)
    monde.renseignement(dossier, auteur, statut="soumis", niveau=3)
    assert ids(liste(monde, bas, dossier)) == []


def test_liste_dossier_non_affecte_refusee(monde):
    user = monde.utilisateur("analyste1")
    assert liste(monde, user, monde.dossier()).status_code == 403


# --- Détail -----------------------------------------------------------------
def detail(monde, user, renseignement_id):
    return monde.client(user).get(f"/api/renseignements/{renseignement_id}/")


def test_detail_renvoie_version_courante_sources_et_validation(scene):
    monde, auteur, dossier = scene
    r = monde.renseignement(dossier, auteur, contenu="Analyse initiale")
    reponse = detail(monde, auteur, r.id)
    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps["version_courante"]["numero"] == 1
    assert corps["version_courante"]["contenu"] == "Analyse initiale"
    assert corps["sources"] == [] and corps["validation"] is None


def test_detail_d_un_brouillon_d_un_autre_refuse(scene):
    monde, auteur, dossier = scene
    autre = monde.utilisateur("autre")
    monde.affecter(autre, dossier)
    r = monde.renseignement(dossier, auteur)
    assert detail(monde, autre, r.id).status_code == 403
    refus = JournalAcces.objects.get(action="lire", resultat="refusé")
    assert refus.contexte["regle"] == "brouillon_prive"


def test_detail_est_journalise(scene):
    monde, auteur, dossier = scene
    r = monde.renseignement(dossier, auteur)
    detail(monde, auteur, r.id)
    assert JournalAcces.objects.filter(
        action="lire", type_objet="renseignement", objet_id=r.id,
        resultat="autorisé").count() == 1


def test_detail_inexistant_meme_refus(scene):
    monde, auteur, _ = scene
    assert detail(monde, auteur, 99999).status_code == 403


def test_detail_niveau_du_renseignement_superieur_a_l_habilitation(monde):
    auteur = monde.utilisateur("auteur", niveau=3)
    bas = monde.utilisateur("bas", niveau=1)
    dossier = monde.dossier(niveau=1)
    monde.affecter(auteur, dossier)
    monde.affecter(bas, dossier)
    r = monde.renseignement(dossier, auteur, statut="soumis", niveau=3)
    assert detail(monde, bas, r.id).status_code == 403


def test_detail_dossier_non_affecte_refuse(scene):
    monde, auteur, dossier = scene
    r = monde.renseignement(dossier, auteur, statut="soumis")
    intrus = monde.utilisateur("intrus")
    assert detail(monde, intrus, r.id).status_code == 403


# --- Sources ----------------------------------------------------------------
SOURCE = {"titre": "Article de presse", "passage": "Extrait cité",
          "editeur": "Journal X", "role": "appui"}


def ajouter_source(monde, user, renseignement_id, **corps):
    return monde.client(user).post(
        f"/api/renseignements/{renseignement_id}/sources/", {**SOURCE, **corps}, format="json")


def test_l_auteur_ajoute_une_source(scene):
    monde, auteur, dossier = scene
    r = monde.renseignement(dossier, auteur)
    reponse = ajouter_source(monde, auteur, r.id)
    assert reponse.status_code == 201
    liaison = RenseignementSource.objects.get(renseignement=r)
    assert liaison.passage == "Extrait cité"
    sources = detail(monde, auteur, r.id).json()["sources"]
    assert [s["titre"] for s in sources] == ["Article de presse"]


def test_source_sans_passage_refusee(scene):
    monde, auteur, dossier = scene
    r = monde.renseignement(dossier, auteur)
    corps = {k: v for k, v in SOURCE.items() if k != "passage"}
    reponse = monde.client(auteur).post(
        f"/api/renseignements/{r.id}/sources/", corps, format="json")
    assert reponse.status_code == 400
    assert not RenseignementSource.objects.exists()


def test_un_autre_ne_peut_pas_ajouter_de_source(scene):
    monde, auteur, dossier = scene
    chef = monde.utilisateur("chef1", role="chef_cellule")
    monde.affecter(chef, dossier)
    r = monde.renseignement(dossier, auteur)
    assert ajouter_source(monde, chef, r.id).status_code == 403
    assert not RenseignementSource.objects.exists()


def test_pas_de_source_sur_un_renseignement_soumis(scene):
    monde, auteur, dossier = scene
    r = monde.renseignement(dossier, auteur, statut="soumis")
    assert ajouter_source(monde, auteur, r.id).status_code == 409
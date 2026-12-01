"""Cycle de vie d'un renseignement et séparation des tâches."""
from apps.access.models import JournalAcces
from apps.dossiers.models import (
    PieceJointe,
    Renseignement,
    RenseignementSource,
    Source,
    Validation,
    Version,
)


def preparer(monde, statut="brouillon"):
    auteur = monde.utilisateur("analyste1")
    chef = monde.utilisateur("chef1", role="chef_cellule")
    dossier = monde.dossier()
    monde.affecter(auteur, dossier)
    monde.affecter(chef, dossier)
    renseignement = monde.renseignement(dossier, auteur, statut=statut)
    return auteur, chef, renseignement


def ajouter_preuve(monde, renseignement, passage="Citation vérifiable"):
    source = Source.objects.create(titre="Source de test")
    RenseignementSource.objects.create(
        renseignement=renseignement, source=source, passage=passage)
    PieceJointe.objects.create(
        source=source, objet_stockage="test/objet", empreinte="a" * 64,
        type="text/plain", niveau=renseignement.niveau, taille=1)


def statut(renseignement):
    return Renseignement.objects.get(pk=renseignement.pk).statut


# --- Soumission -------------------------------------------------------------
def test_l_auteur_soumet_son_brouillon(monde):
    auteur, _, r = preparer(monde)
    ajouter_preuve(monde, r)
    reponse = monde.client(auteur).post(f"/api/renseignements/{r.id}/soumettre/")
    assert reponse.status_code == 200
    assert statut(r) == "soumis"


def test_un_autre_ne_peut_pas_soumettre(monde):
    _, chef, r = preparer(monde)
    reponse = monde.client(chef).post(f"/api/renseignements/{r.id}/soumettre/")
    assert reponse.status_code == 403
    assert statut(r) == "brouillon"
    assert JournalAcces.objects.filter(
        resultat="refusé", contexte__regle="auteur_seul").exists()


def test_double_soumission_donne_409(monde):
    auteur, _, r = preparer(monde)
    ajouter_preuve(monde, r)
    client = monde.client(auteur)
    client.post(f"/api/renseignements/{r.id}/soumettre/")
    assert client.post(f"/api/renseignements/{r.id}/soumettre/").status_code == 409


def test_soumission_sans_source_ni_piece_est_refusee(monde):
    auteur, _, r = preparer(monde)
    reponse = monde.client(auteur).post(f"/api/renseignements/{r.id}/soumettre/")
    assert reponse.status_code == 400
    assert statut(r) == "brouillon"


def test_soumission_sans_piece_est_refusee(monde):
    auteur, _, r = preparer(monde)
    source = Source.objects.create(titre="Source sans pièce")
    RenseignementSource.objects.create(renseignement=r, source=source, passage="Citation")
    reponse = monde.client(auteur).post(f"/api/renseignements/{r.id}/soumettre/")
    assert reponse.status_code == 400


# --- Validation -------------------------------------------------------------
def test_le_reviseur_valide(monde):
    _, chef, r = preparer(monde, statut="soumis")
    reponse = monde.client(chef).post(
        f"/api/renseignements/{r.id}/valider/", {"decision": "accepte"}, format="json")
    assert reponse.status_code == 200
    assert statut(r) == "valide"
    validation = Validation.objects.get(renseignement=r)
    assert validation.reviseur_id == chef.id
    assert validation.decision == "accepté"
    assert validation.version.numero == 1


def test_le_reviseur_rejette_avec_commentaire(monde):
    _, chef, r = preparer(monde, statut="soumis")
    reponse = monde.client(chef).post(
        f"/api/renseignements/{r.id}/valider/",
        {"decision": "rejet", "commentaire": "Source insuffisante"}, format="json")
    assert reponse.status_code == 200
    assert statut(r) == "rejete"


def test_le_reviseur_demande_une_correction_distincte_du_rejet(monde):
    _, chef, r = preparer(monde, statut="soumis")
    reponse = monde.client(chef).post(
        f"/api/renseignements/{r.id}/valider/",
        {"decision": "correction", "commentaire": "Préciser la date"},
        format="json")
    assert reponse.status_code == 200
    assert statut(r) == "brouillon"
    assert Validation.objects.get(renseignement=r).decision == "correction"


def test_auteur_corrige_un_rejet_en_creant_une_nouvelle_version(monde):
    auteur, chef, r = preparer(monde, statut="soumis")
    monde.client(chef).post(
        f"/api/renseignements/{r.id}/valider/",
        {"decision": "rejet", "commentaire": "Source non probante"}, format="json")
    reponse = monde.client(auteur).patch(
        f"/api/renseignements/{r.id}/",
        {"motif": "Nouvelle source vérifiée", "contenu": "Version corrigée",
         "titre": "Renseignement corrigé"},
        format="json")
    assert reponse.status_code == 200
    assert statut(r) == "brouillon"
    versions = list(Version.objects.filter(renseignement=r).order_by("numero"))
    assert [version.numero for version in versions] == [1, 2]
    assert versions[-1].contenu == "Version corrigée"


def test_validation_sans_version_retourne_409(monde):
    auteur, chef, r = preparer(monde, statut="soumis")
    Version.objects.filter(renseignement=r).delete()
    reponse = monde.client(chef).post(
        f"/api/renseignements/{r.id}/valider/", {"decision": "accepte"}, format="json")
    assert reponse.status_code == 409


def test_un_rejet_exige_un_commentaire(monde):
    _, chef, r = preparer(monde, statut="soumis")
    reponse = monde.client(chef).post(
        f"/api/renseignements/{r.id}/valider/", {"decision": "rejet"}, format="json")
    assert reponse.status_code == 400
    assert statut(r) == "soumis"


def test_auto_validation_interdite_meme_avec_le_role_reviseur(monde):
    chef = monde.utilisateur("chef1", role="chef_cellule")
    dossier = monde.dossier()
    monde.affecter(chef, dossier)
    r = monde.renseignement(dossier, chef, statut="soumis")  # écrit par le chef

    reponse = monde.client(chef).post(
        f"/api/renseignements/{r.id}/valider/", {"decision": "accepte"}, format="json")

    assert reponse.status_code == 403
    assert statut(r) == "soumis"
    assert not Validation.objects.exists()
    assert JournalAcces.objects.filter(
        resultat="refusé", contexte__regle="separation_des_taches").exists()


def test_un_analyste_ne_peut_pas_valider(monde):
    auteur, _, r = preparer(monde, statut="soumis")
    autre = monde.utilisateur("analyste2")
    monde.affecter(autre, r.dossier)
    reponse = monde.client(autre).post(
        f"/api/renseignements/{r.id}/valider/", {"decision": "accepte"}, format="json")
    assert reponse.status_code == 403
    assert JournalAcces.objects.filter(
        acteur=autre, resultat="refusé", contexte__condition=2).exists()


def test_valider_un_brouillon_donne_409(monde):
    _, chef, r = preparer(monde, statut="brouillon")
    reponse = monde.client(chef).post(
        f"/api/renseignements/{r.id}/valider/", {"decision": "accepte"}, format="json")
    assert reponse.status_code == 409


def test_double_validation_donne_409(monde):
    _, chef, r = preparer(monde, statut="soumis")
    client = monde.client(chef)
    client.post(f"/api/renseignements/{r.id}/valider/", {"decision": "accepte"}, format="json")
    reponse = client.post(
        f"/api/renseignements/{r.id}/valider/", {"decision": "accepte"}, format="json")
    assert reponse.status_code == 409
    assert Validation.objects.filter(renseignement=r).count() == 1


def test_reviseur_sans_habilitation_suffisante(monde):
    auteur = monde.utilisateur("analyste1", niveau=3)
    faible = monde.utilisateur("chef_faible", role="chef_cellule", niveau=1)
    dossier = monde.dossier()
    monde.affecter(auteur, dossier)
    monde.affecter(faible, dossier)
    r = monde.renseignement(dossier, auteur, statut="soumis", niveau=3)
    reponse = monde.client(faible).post(
        f"/api/renseignements/{r.id}/valider/", {"decision": "accepte"}, format="json")
    assert reponse.status_code == 403
    assert statut(r) == "soumis"


# --- Liste « à valider » ----------------------------------------------------
def test_liste_a_valider(monde):
    auteur, chef, r_soumis = preparer(monde, statut="soumis")
    monde.renseignement(r_soumis.dossier, auteur, statut="brouillon", titre="brouillon")
    monde.renseignement(r_soumis.dossier, auteur, statut="valide", titre="deja valide")
    monde.renseignement(r_soumis.dossier, chef, statut="soumis", titre="ecrit par le chef")
    ailleurs = monde.dossier(titre="non affecte")
    monde.renseignement(ailleurs, auteur, statut="soumis", titre="dossier inaccessible")

    titres = [x["titre"] for x in monde.client(chef).get(
        "/api/renseignements/a-valider/").json()["results"]]
    assert titres == ["Renseignement test"]


def test_liste_a_valider_vide_pour_un_analyste(monde):
    auteur, _, _ = preparer(monde, statut="soumis")
    assert monde.client(auteur).get(
        "/api/renseignements/a-valider/").json()["results"] == []
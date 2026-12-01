"""Recherche plein texte : pertinence de base et cloisonnement."""
import pytest
from django.utils import timezone

from apps.access.models import JournalAcces
from apps.dossiers.models import RenseignementSource, Source


@pytest.fixture
def scene(monde):
    chercheur = monde.utilisateur("chercheur")
    auteur = monde.utilisateur("auteur")
    dossier = monde.dossier()
    monde.affecter(chercheur, dossier)
    monde.affecter(auteur, dossier)
    return monde, chercheur, auteur, dossier


def chercher(monde, user, q=None):
    params = {} if q is None else {"q": q}
    return monde.client(user).get("/api/renseignements/recherche/", params)


def trouves(reponse):
    return [r["id"] for r in reponse.json()["resultats"]]


# --- Ce qui est cherché -----------------------------------------------------
def test_recherche_dans_le_titre(scene):
    monde, chercheur, auteur, dossier = scene
    r = monde.renseignement(dossier, auteur, statut="valide", titre="Mouvement suspect au port")
    monde.renseignement(dossier, auteur, statut="valide", titre="Autre sujet")
    assert trouves(chercher(monde, chercheur, "port")) == [r.id]


def test_recherche_dans_le_contenu_de_la_version(scene):
    monde, chercheur, auteur, dossier = scene
    r = monde.renseignement(dossier, auteur, statut="valide", contenu="Convoi observé de nuit")
    assert trouves(chercher(monde, chercheur, "convoi")) == [r.id]


def test_recherche_dans_les_sources_et_les_passages(scene):
    monde, chercheur, auteur, dossier = scene
    r1 = monde.renseignement(dossier, auteur, statut="valide", titre="Fiche un")
    r2 = monde.renseignement(dossier, auteur, statut="valide", titre="Fiche deux")
    s1 = Source.objects.create(titre="Rapport annuel")
    s2 = Source.objects.create(titre="Autre")
    RenseignementSource.objects.create(
        renseignement=r1, source=s1, passage="x", consultation=timezone.now())
    RenseignementSource.objects.create(
        renseignement=r2, source=s2, passage="Citation sur les entrepôts",
        consultation=timezone.now())
    assert trouves(chercher(monde, chercheur, "annuel")) == [r1.id]
    assert trouves(chercher(monde, chercheur, "entrepôts")) == [r2.id]


def test_syntaxe_d_exclusion(scene):
    monde, chercheur, auteur, dossier = scene
    r1 = monde.renseignement(dossier, auteur, statut="valide", titre="alpha beta")
    monde.renseignement(dossier, auteur, statut="valide", titre="alpha gamma")
    assert trouves(chercher(monde, chercheur, "alpha -gamma")) == [r1.id]


def test_recherche_sans_resultat(scene):
    monde, chercheur, *_ = scene
    corps = chercher(monde, chercheur, "introuvable").json()
    assert corps["total"] == 0 and corps["resultats"] == []


def test_resultat_porte_le_titre_du_dossier(scene):
    monde, chercheur, auteur, dossier = scene
    monde.renseignement(dossier, auteur, statut="valide", titre="Sujet précis")
    assert chercher(monde, chercheur, "précis").json()["resultats"][0]["dossier_titre"] == "Dossier test"


# --- Saisie -----------------------------------------------------------------
@pytest.mark.parametrize("q", [None, "", "a", "x" * 201])
def test_saisie_invalide(scene, q):
    monde, chercheur, *_ = scene
    assert chercher(monde, chercheur, q).status_code == 400


# --- Cloisonnement : rien ne sort du corpus autorisé -------------------------
def test_dossier_non_affecte_invisible(scene):
    monde, chercheur, auteur, _ = scene
    ailleurs = monde.dossier(titre="Ailleurs")
    monde.affecter(auteur, ailleurs)
    monde.renseignement(ailleurs, auteur, statut="valide", titre="Secret ailleurs")
    corps = chercher(monde, chercheur, "secret").json()
    assert corps["total"] == 0 and corps["resultats"] == []


def test_dossier_compartimente_invisible_sans_le_compartiment(scene):
    monde, chercheur, auteur, _ = scene
    reserve = monde.dossier(titre="Réservé")
    monde.affecter(chercheur, reserve)
    monde.affecter(auteur, reserve)
    monde.compartiment("COMP-A", dossier=reserve, utilisateurs=[auteur])
    monde.renseignement(reserve, auteur, statut="valide", titre="Secret compartiment")
    assert chercher(monde, chercheur, "secret").json()["total"] == 0


def test_dossier_bloque_ou_archive_invisible(scene):
    monde, chercheur, auteur, _ = scene
    bloque = monde.dossier(titre="Bloqué")
    archive = monde.dossier(titre="Archivé", statut="archive")
    for d in (bloque, archive):
        monde.affecter(chercheur, d)
        monde.affecter(auteur, d)
        monde.renseignement(d, auteur, statut="valide", titre="Secret fermé")
    monde.bloquer(bloque, decideur=auteur)
    assert chercher(monde, chercheur, "secret").json()["total"] == 0


def test_brouillon_d_un_autre_invisible_le_sien_visible(scene):
    monde, chercheur, auteur, dossier = scene
    r = monde.renseignement(dossier, auteur, titre="Brouillon zebra")
    assert chercher(monde, chercheur, "zebra").json()["total"] == 0
    assert trouves(chercher(monde, auteur, "zebra")) == [r.id]


@pytest.mark.parametrize("statut", ["soumis", "rejete"])
def test_renseignement_non_valide_invisible_sauf_pour_son_auteur(scene, statut):
    monde, chercheur, auteur, dossier = scene
    r = monde.renseignement(dossier, auteur, statut=statut, titre="Confidentiel non validé")
    assert chercher(monde, chercheur, "confidentiel").json()["total"] == 0
    assert trouves(chercher(monde, auteur, "confidentiel")) == [r.id]


def test_niveau_superieur_a_l_habilitation_invisible(monde):
    haut = monde.utilisateur("haut", niveau=3)
    bas = monde.utilisateur("bas", niveau=1)
    dossier = monde.dossier(niveau=1)
    monde.affecter(haut, dossier)
    monde.affecter(bas, dossier)
    monde.compartiment("COMP-C", dossier=dossier, utilisateurs=[haut])
    monde.renseignement(dossier, haut, statut="valide", niveau=3, titre="Secret niveau trois")
    assert chercher(monde, bas, "secret").json()["total"] == 0
    assert chercher(monde, haut, "secret").json()["total"] == 1


def test_le_total_ne_compte_que_le_corpus_autorise(scene):
    monde, chercheur, auteur, dossier = scene
    permis = monde.renseignement(dossier, auteur, statut="valide", titre="Mot clé unique")
    interdit = monde.dossier(titre="Interdit")
    monde.affecter(auteur, interdit)
    monde.renseignement(interdit, auteur, statut="valide", titre="Mot clé unique")
    monde.renseignement(interdit, auteur, statut="valide", titre="Mot clé unique encore")
    corps = chercher(monde, chercheur, "unique").json()
    assert corps["total"] == 1 and [r["id"] for r in corps["resultats"]] == [permis.id]


# --- Rôle et journal --------------------------------------------------------
def test_un_role_sans_droit_de_recherche_est_refuse(monde):
    auditeur = monde.utilisateur("auditeur1", role="auditeur")
    assert chercher(monde, auditeur, "test").status_code == 403
    refus = JournalAcces.objects.get(action="rechercher", resultat="refusé")
    assert refus.contexte["condition"] == 2


def test_chaque_recherche_est_journalisee(scene):
    monde, chercheur, auteur, dossier = scene
    monde.renseignement(dossier, auteur, statut="valide", titre="Zebra rayé")
    chercher(monde, chercheur, "zebra")
    chercher(monde, chercheur, "inconnu")
    lignes = list(JournalAcces.objects.filter(
        action="rechercher", resultat="autorisé").order_by("id"))
    assert [l.contexte for l in lignes] == [
        {"q": "zebra", "resultats": 1}, {"q": "inconnu", "resultats": 0}]
    assert all(l.acteur_id == chercheur.id for l in lignes)


def test_throttle_recherche_applique_le_scope(scene, monkeypatch):
    from django.core.cache import cache
    from rest_framework.throttling import ScopedRateThrottle

    monde, chercheur, *_ = scene
    monkeypatch.setitem(ScopedRateThrottle.THROTTLE_RATES, "recherche", "2/min")
    cache.clear()
    reponses = [chercher(monde, chercheur, "requete") for _ in range(6)]
    assert [reponse.status_code for reponse in reponses] == [
        200, 200, 429, 429, 429, 429]
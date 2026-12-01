"""Les 7 conditions éliminatoires du moteur d'accès (cahier des charges §3)."""
from datetime import timedelta

import pytest

from apps.access.services import Refus, dossiers_accessibles, evaluer_acces
from apps.users.models import Organisme, UniteOrg


def refus_de(user, dossier, action="lire", niveau_objet=None):
    with pytest.raises(Refus) as erreur:
        evaluer_acces(user, dossier, action, niveau_objet)
    return erreur.value.condition


@pytest.fixture
def cas(monde):
    """Utilisateur qui remplit les 7 conditions sur un dossier de niveau 1."""
    user = monde.utilisateur("analyste1")
    dossier = monde.dossier(niveau=1)
    monde.affecter(user, dossier)
    return user, dossier


def test_acces_nominal(cas):
    user, dossier = cas
    evaluer_acces(user, dossier, "lire")  # ne lève rien


# --- 1. Compte actif --------------------------------------------------------
def test_condition_1_compte_suspendu(monde):
    user = monde.utilisateur("suspendu", statut="suspendu")
    dossier = monde.dossier()
    monde.affecter(user, dossier)
    assert refus_de(user, dossier) == 1


def test_condition_1_compte_expire(monde):
    user = monde.utilisateur("expire", date_fin=monde.maintenant.date() - timedelta(days=1))
    dossier = monde.dossier()
    monde.affecter(user, dossier)
    assert refus_de(user, dossier) == 1


# --- 2. Rôle autorisant l'action --------------------------------------------
def test_condition_2_role_sans_lecture(monde):
    user = monde.utilisateur("auditeur1", role="auditeur")
    dossier = monde.dossier()
    monde.affecter(user, dossier)
    assert refus_de(user, dossier) == 2


def test_condition_2_analyste_ne_valide_pas(cas):
    user, dossier = cas
    assert refus_de(user, dossier, action="valider") == 2


def test_condition_2_sans_aucun_role(monde):
    user = monde.utilisateur("sans_role", role=None)
    dossier = monde.dossier()
    monde.affecter(user, dossier)
    assert refus_de(user, dossier) == 2


# --- 3. Niveau d'habilitation -----------------------------------------------
def test_condition_3_dossier_trop_classifie(monde):
    user = monde.utilisateur("niveau2", niveau=2)
    dossier = monde.dossier(niveau=3)
    monde.affecter(user, dossier)
    assert refus_de(user, dossier) == 3


def test_condition_3_objet_plus_classifie_que_le_dossier(cas):
    user, dossier = cas
    assert refus_de(user, dossier, niveau_objet=3) == 3


def test_condition_3_sans_habilitation(monde):
    user = monde.utilisateur("sans_hab", niveau=None)
    dossier = monde.dossier()
    monde.affecter(user, dossier)
    assert refus_de(user, dossier) == 3


def test_condition_3_niveau_egal_accepte(monde):
    user = monde.utilisateur("niveau3", niveau=3)
    dossier = monde.dossier(niveau=3)
    monde.affecter(user, dossier)
    monde.compartiment("COMP-A", dossier=dossier, utilisateurs=[user])
    evaluer_acces(user, dossier, "lire")


# --- 4. Compartiments -------------------------------------------------------
def test_condition_4_compartiment_manquant(cas, monde):
    user, dossier = cas
    monde.compartiment("COMP-A", dossier=dossier)
    assert refus_de(user, dossier) == 4


def test_condition_4_compartiment_detenu(cas, monde):
    user, dossier = cas
    monde.compartiment("COMP-A", dossier=dossier, utilisateurs=[user])
    evaluer_acces(user, dossier, "lire")


def test_condition_4_autre_compartiment_ne_suffit_pas(cas, monde):
    user, dossier = cas
    monde.compartiment("COMP-A", dossier=dossier)
    monde.compartiment("COMP-B", utilisateurs=[user])
    assert refus_de(user, dossier) == 4


# --- 5. Affectation ou autorisation nominative ------------------------------
def test_condition_5_non_affecte(monde):
    user = monde.utilisateur("non_affecte")
    assert refus_de(user, monde.dossier()) == 5


def test_condition_5_affectation_terminee(monde):
    user = monde.utilisateur("ancien")
    dossier = monde.dossier()
    monde.affecter(user, dossier, fin=monde.maintenant - timedelta(hours=1))
    assert refus_de(user, dossier) == 5


def test_condition_5_autorisation_nominative_valide(monde):
    user = monde.utilisateur("invite")
    chef = monde.utilisateur("chef", role="chef_cellule")
    dossier = monde.dossier()
    monde.autoriser(user, dossier, approbateur=chef)
    evaluer_acces(user, dossier, "lire")


def test_niveau_3_sans_compartiment_est_refuse(monde):
    user = monde.utilisateur("niveau3", niveau=3)
    dossier = monde.dossier(niveau=3)
    monde.affecter(user, dossier)
    assert refus_de(user, dossier) == 4


def test_niveau_4_avec_affectation_seule_est_refuse(monde):
    user = monde.utilisateur("niveau4", niveau=4)
    dossier = monde.dossier(niveau=4)
    monde.affecter(user, dossier)
    monde.compartiment("COMP-A", dossier=dossier, utilisateurs=[user])
    assert refus_de(user, dossier) == 5


def test_niveau_4_avec_autorisation_nominative_est_accepte(monde):
    user = monde.utilisateur("niveau4", niveau=4)
    approbateur = monde.utilisateur("approbateur", role="chef_cellule")
    dossier = monde.dossier(niveau=4)
    monde.compartiment("COMP-A", dossier=dossier, utilisateurs=[user])
    monde.autoriser(user, dossier, approbateur=approbateur)
    evaluer_acces(user, dossier, "lire")


def test_organisme_different_est_refuse(monde):
    user = monde.utilisateur("autre-organisme")
    organisme = Organisme.objects.create(nom="Autre organisme")
    unite = UniteOrg.objects.create(organisme=organisme, nom="Autre unité")
    dossier = monde.dossier()
    dossier.unite = unite
    dossier.save(update_fields=["unite"])
    monde.affecter(user, dossier)
    with pytest.raises(Refus) as erreur:
        evaluer_acces(user, dossier, "lire")
    assert erreur.value.condition == 8


def test_condition_5_autorisation_expiree(monde):
    user = monde.utilisateur("invite")
    chef = monde.utilisateur("chef", role="chef_cellule")
    dossier = monde.dossier()
    monde.autoriser(user, dossier, approbateur=chef,
                    expiration=monde.maintenant - timedelta(minutes=1))
    assert refus_de(user, dossier) == 5


def test_le_rang_n_ouvre_pas_un_dossier(monde):
    directeur = monde.utilisateur("directeur", role="directeur_service", niveau=4)
    assert refus_de(directeur, monde.dossier()) == 5


# --- 6. État du dossier -----------------------------------------------------
@pytest.mark.parametrize("statut", ["archive", "cloture"])
def test_condition_6_dossier_non_actif(monde, statut):
    user = monde.utilisateur("analyste1")
    dossier = monde.dossier(statut=statut)
    monde.affecter(user, dossier)
    assert refus_de(user, dossier) == 6


# --- 7. Blocage -------------------------------------------------------------
def test_condition_7_dossier_bloque(cas, monde):
    user, dossier = cas
    monde.bloquer(dossier, decideur=user)
    assert refus_de(user, dossier) == 7


def test_condition_7_blocage_leve(cas, monde):
    user, dossier = cas
    monde.bloquer(dossier, decideur=user, fin=monde.maintenant - timedelta(minutes=1))
    evaluer_acces(user, dossier, "lire")


# --- Ordre d'évaluation et listes -------------------------------------------
def test_la_premiere_condition_en_echec_est_retournee(monde):
    user = monde.utilisateur("cumul", statut="suspendu", niveau=0)
    dossier = monde.dossier(niveau=4)  # non affecté, niveau trop haut, compte suspendu
    assert refus_de(user, dossier) == 1


def test_dossiers_accessibles_ne_retourne_que_le_permis(monde):
    user = monde.utilisateur("analyste1")
    visible = monde.dossier(titre="visible")
    monde.affecter(user, visible)
    monde.dossier(titre="non affecte")
    trop_haut = monde.dossier(niveau=4, titre="trop haut")
    monde.affecter(user, trop_haut)
    bloque = monde.dossier(titre="bloque")
    monde.affecter(user, bloque)
    monde.bloquer(bloque, decideur=user)
    archive = monde.dossier(statut="archive", titre="archive")
    monde.affecter(user, archive)

    assert list(dossiers_accessibles(user)) == [visible]
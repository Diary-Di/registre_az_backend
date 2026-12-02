"""
Moteur de décision d'accès : les 7 conditions éliminatoires.
Source unique de vérité : la permission DRF et les listes de dossiers passent
toutes par evaluer_acces().
"""
from django.db.models import Q
from django.utils import timezone
from collections import defaultdict

from apps.access.models import (
    AffectationDossier,
    AutorisationDossier,
    Blocage,
    DossierCompartiment,
    JournalAcces,
    UtilisateurCompartiment,
)
from apps.dossiers.models import Dossier
from apps.users.models import Habilitation, UtilisateurRole

# Actions autorisées par rôle (condition 2). Point de départ à ajuster
# avec l'équipe. Les codes doivent correspondre à seed_roles.
ROLE_ACTIONS = {
    "analyste": {"lire", "creer", "modifier", "rechercher", "telecharger"},
    "chef_cellule": {"lire", "creer", "modifier", "rechercher", "telecharger", "valider"},
    "directeur_service": {"lire", "rechercher", "telecharger", "valider", "exporter"},
    "conformite": {"lire", "rechercher"},
    "admin_technique": set(),  # aucune lecture métier
    "auditeur": set(),         # journaux uniquement (hors dossiers)
}

# Seules ces actions sont écrites dans le journal d'accès (cahier §2).
ACTIONS_JOURNALISEES = {"creer", "lire", "rechercher", "telecharger"}


class Refus(Exception):
    """Une condition éliminatoire a échoué (usage interne, jamais exposé)."""

    def __init__(self, condition, motif):
        super().__init__(motif)
        self.condition = condition
        self.motif = motif


def _en_cours(now):
    return Q(debut__lte=now) & (Q(fin__isnull=True) | Q(fin__gt=now))


def niveau_habilitation(user, now=None):
    """Niveau d'habilitation maximal en vigueur, ou None si aucune."""
    now = now or timezone.now()
    hab = (
        Habilitation.objects.filter(_en_cours(now), utilisateur=user)
        .order_by("-niveau_max")
        .first()
    )
    return hab.niveau_max if hab else None


def evaluer_acces(user, dossier, action, niveau_objet=None, contexte=None):
    """Lève Refus si l'une des 7 conditions échoue, sinon retourne None."""
    now = contexte["now"] if contexte is not None else timezone.now()
    niveau = max(dossier.niveau, niveau_objet or 0)

    # 1. Compte actif
    if not user.is_active:
        raise Refus(1, "compte inactif")

    # Organismes hébergés distincts : l'affectation ne peut pas franchir ce périmètre.
    organisme_user = (
        contexte["organisme_id"] if contexte is not None else user.unite.organisme_id
    )
    if organisme_user != dossier.unite.organisme_id:
        raise Refus(8, "organismes incompatibles")

    # 2. Rôle autorisant l'action
    codes = None
    if contexte is not None:
        codes = contexte["roles"]
    else:
        codes = set(
            UtilisateurRole.objects.filter(_en_cours(now), utilisateur=user)
            .values_list("role__code", flat=True)
        )
    if not any(action in ROLE_ACTIONS.get(code, ()) for code in codes):
        raise Refus(2, "aucun rôle n'autorise cette action")

    # 3. Habilitation >= niveau de l'objet
    plafond = contexte["plafond"] if contexte is not None else niveau_habilitation(user, now)
    if plafond is None or plafond < niveau:
        raise Refus(3, "habilitation insuffisante")

    # 4. Les niveaux confidentiels exigent au moins un compartiment commun.
    comp_dossier = (
        contexte["dossier_compartiments"].get(dossier.id, set())
        if contexte is not None
        else set(DossierCompartiment.objects.filter(dossier=dossier)
                 .values_list("compartiment_id", flat=True))
    )
    if niveau >= 3 and not comp_dossier:
        raise Refus(4, "compartiment obligatoire")
    compartiments_user = (
        contexte["compartiments"] if contexte is not None else None
    )
    if comp_dossier and not (
        bool(comp_dossier & compartiments_user)
        if compartiments_user is not None
        else UtilisateurCompartiment.objects.filter(
            _en_cours(now), utilisateur=user, compartiment_id__in=comp_dossier
        ).exists()
    ):
        raise Refus(4, "compartiments incompatibles")

    # 5. Le niveau 4 nécessite toujours une autorisation nominative approuvée.
    if contexte is not None:
        affecte = dossier.id in contexte["affectations"]
        autorise = dossier.id in contexte["autorisations"]
    else:
        affecte = AffectationDossier.objects.filter(
            _en_cours(now), utilisateur=user, dossier=dossier
        ).exists()
        autorise = AutorisationDossier.objects.filter(
            utilisateur=user, dossier=dossier, expiration__gt=now
        ).exists()
    if niveau >= 4 and not autorise:
        raise Refus(5, "autorisation nominative requise")
    if niveau < 4 and not (affecte or autorise):
        raise Refus(5, "ni affectation ni autorisation nominative")

    # 6. État du dossier
    if dossier.statut != "actif":
        raise Refus(6, "dossier non actif")

    # 7. Absence de blocage
    bloque = (
        dossier.id in contexte["blocages"]
        if contexte is not None
        else Blocage.objects.filter(_en_cours(now), dossier=dossier).exists()
    )
    if bloque:
        raise Refus(7, "dossier bloqué")


def journaliser(user, action, type_objet, objet_id, autorise, contexte=None):
    JournalAcces.objects.create(
        acteur=user if getattr(user, "is_authenticated", False) else None,
        action=action,
        type_objet=type_objet,
        objet_id=objet_id,
        resultat="autorisé" if autorise else "refusé",
        contexte=contexte,
    )


def verifier_acces(user, dossier, action, type_objet="dossier",
                   objet_id=None, niveau_objet=None, journaliser_succes=True):
    """Retourne True/False et journalise (refus toujours, succès selon l'action).

    journaliser_succes=False : l'appelant écrira lui-même la ligne de succès
    (ex. création, une fois l'identifiant du nouvel objet connu).
    """
    objet_id = objet_id if objet_id is not None else dossier.id
    try:
        evaluer_acces(user, dossier, action, niveau_objet)
    except Refus as refus:
        journaliser(user, action, type_objet, objet_id, False,
                    {"condition": refus.condition, "dossier_id": dossier.id})
        return False
    if journaliser_succes and action in ACTIONS_JOURNALISEES:
        journaliser(user, action, type_objet, objet_id, True,
                    {"dossier_id": dossier.id})
    return True


def dossiers_accessibles(user, action="lire"):
    """Dossiers que l'utilisateur peut voir : les autres n'existent pas pour lui."""
    now = timezone.now()
    candidats = set(
        AffectationDossier.objects.filter(_en_cours(now), utilisateur=user)
        .values_list("dossier_id", flat=True)
    ) | set(
        AutorisationDossier.objects.filter(utilisateur=user, expiration__gt=now)
        .values_list("dossier_id", flat=True)
    )
    dossiers = list(Dossier.objects.filter(id__in=candidats).select_related("unite"))
    if not dossiers:
        return Dossier.objects.none()
    ids = [dossier.id for dossier in dossiers]
    contexte = {
        "now": now,
        "organisme_id": user.unite.organisme_id,
        "roles": set(
            UtilisateurRole.objects.filter(_en_cours(now), utilisateur=user)
            .values_list("role__code", flat=True)
        ),
        "plafond": niveau_habilitation(user, now),
        "compartiments": set(
            UtilisateurCompartiment.objects.filter(_en_cours(now), utilisateur=user)
            .values_list("compartiment_id", flat=True)
        ),
        "dossier_compartiments": defaultdict(set),
        "affectations": set(AffectationDossier.objects.filter(
            _en_cours(now), utilisateur=user, dossier_id__in=ids
        ).values_list("dossier_id", flat=True)),
        "autorisations": set(AutorisationDossier.objects.filter(
            utilisateur=user, expiration__gt=now, dossier_id__in=ids
        ).values_list("dossier_id", flat=True)),
        "blocages": set(Blocage.objects.filter(
            _en_cours(now), dossier_id__in=ids
        ).values_list("dossier_id", flat=True)),
    }
    for dossier_id, compartiment_id in DossierCompartiment.objects.filter(
        dossier_id__in=ids
    ).values_list("dossier_id", "compartiment_id"):
        contexte["dossier_compartiments"][dossier_id].add(compartiment_id)

    accessibles = []
    for dossier in dossiers:
        try:
            evaluer_acces(user, dossier, action, contexte=contexte)
            accessibles.append(dossier.id)
        except Refus:
            pass
    return Dossier.objects.filter(id__in=accessibles)
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.models import (
    AffectationDossier,
    AutorisationDossier,
    Blocage,
    JournalAcces,
)
from apps.access.services import journaliser
from apps.dossiers.models import Dossier
from apps.users.models import Habilitation, Role, UniteOrg, Utilisateur, UtilisateurRole


REFUS = "Accès refusé."


def roles_actifs(user):
    now = timezone.now()
    en_cours = Q(debut__lte=now) & (Q(fin__isnull=True) | Q(fin__gt=now))
    return set(UtilisateurRole.objects.filter(en_cours, utilisateur=user).values_list("role__code", flat=True))


def require_role(user, *codes):
    if not user.is_active or not roles_actifs(user).intersection(codes):
        journaliser(user, "administrer", "acces", None, False, {"roles": list(codes)})
        raise PermissionDenied(REFUS)


class AutorisationsView(APIView):
    def get(self, request):
        require_role(request.user, "chef_cellule", "directeur_service", "admin_technique")
        now = timezone.now()
        items = AutorisationDossier.objects.select_related(
            "utilisateur", "dossier", "demandeur", "approbateur"
        ).order_by("-expiration")
        data = [{
            "id": item.id,
            "utilisateur_id": item.utilisateur_id,
            "utilisateur": item.utilisateur.identifiant,
            "dossier_id": item.dossier_id,
            "dossier": item.dossier.titre,
            "motif": item.motif,
            "demandeur_id": item.demandeur_id,
            "approbateur_id": item.approbateur_id,
            "expiration": item.expiration,
            "active": item.expiration > now,
        } for item in items]
        return Response(data)

    def post(self, request):
        require_role(request.user, "chef_cellule")
        entree = serializers.Serializer()
        class Form(serializers.Serializer):
            utilisateur_id = serializers.IntegerField()
            dossier_id = serializers.IntegerField()
            approbateur_id = serializers.IntegerField()
            motif = serializers.CharField()
            expiration = serializers.DateTimeField()
        form = Form(data=request.data)
        form.is_valid(raise_exception=True)
        d = form.validated_data
        if d["approbateur_id"] == request.user.id:
            raise ValidationError({"approbateur_id": "Le demandeur ne peut pas être son propre approbateur."})
        try:
            beneficiaire = Utilisateur.objects.get(pk=d["utilisateur_id"], statut="actif")
            dossier = Dossier.objects.get(pk=d["dossier_id"])
            approbateur = Utilisateur.objects.get(pk=d["approbateur_id"], statut="actif")
        except Utilisateur.DoesNotExist:
            raise ValidationError({"utilisateur_id": "Utilisateur ou approbateur introuvable."})
        except Dossier.DoesNotExist:
            raise ValidationError({"dossier_id": "Dossier introuvable."})
        if "directeur_service" not in roles_actifs(approbateur):
            raise ValidationError({"approbateur_id": "L'approbateur doit avoir le rôle Directeur de service."})
        if d["expiration"] <= timezone.now():
            raise ValidationError({"expiration": "La date d'expiration doit être future."})
        item = AutorisationDossier.objects.create(
            utilisateur=beneficiaire,
            dossier=dossier,
            motif=d["motif"],
            demandeur=request.user,
            approbateur=approbateur,
            expiration=d["expiration"],
        )
        journaliser(request.user, "demander", "autorisation", item.id, True,
                    {"dossier_id": dossier.id, "beneficiaire_id": beneficiaire.id})
        return Response({"id": item.id}, status=status.HTTP_201_CREATED)


class AutorisationApprouverView(APIView):
    def post(self, request, pk):
        require_role(request.user, "directeur_service")
        try:
            item = AutorisationDossier.objects.select_related("utilisateur", "dossier").get(pk=pk)
        except AutorisationDossier.DoesNotExist:
            raise PermissionDenied(REFUS)
        if item.approbateur_id != request.user.id:
            raise PermissionDenied(REFUS)
        if item.demandeur_id == request.user.id:
            raise PermissionDenied(REFUS)
        journaliser(request.user, "approuver", "autorisation", item.id, True,
                    {"dossier_id": item.dossier_id, "beneficiaire_id": item.utilisateur_id})
        return Response({"id": item.id, "approuve": True})


class AutorisationRevoquerView(APIView):
    def delete(self, request, pk):
        require_role(request.user, "admin_technique")
        try:
            item = AutorisationDossier.objects.select_related("utilisateur", "dossier").get(pk=pk)
        except AutorisationDossier.DoesNotExist:
            raise PermissionDenied(REFUS)
        now = timezone.now()
        item.expiration = now
        item.save(update_fields=["expiration"])
        AffectationDossier.objects.filter(
            utilisateur=item.utilisateur, dossier=item.dossier, fin__isnull=True
        ).update(fin=now)
        journaliser(request.user, "revoker", "autorisation", item.id, True,
                    {"dossier_id": item.dossier_id, "beneficiaire_id": item.utilisateur_id})
        return Response(status=status.HTTP_204_NO_CONTENT)


class AutorisationAppliquerView(APIView):
    def post(self, request, pk):
        require_role(request.user, "admin_technique")
        try:
            item = AutorisationDossier.objects.select_related("utilisateur", "dossier").get(pk=pk)
        except AutorisationDossier.DoesNotExist:
            raise PermissionDenied(REFUS)
        if item.expiration <= timezone.now():
            raise ValidationError({"expiration": "La demande est expirée."})
        now = timezone.now()
        affectation, created = AffectationDossier.objects.get_or_create(
            utilisateur=item.utilisateur,
            dossier=item.dossier,
            debut=now,
            defaults={"fonction": "Accès nominatif approuvé"},
        )
        journaliser(request.user, "appliquer", "autorisation", item.id, True,
                    {"dossier_id": item.dossier_id, "beneficiaire_id": item.utilisateur_id,
                     "affectation_creee": created})
        return Response({"id": item.id, "applique": True})


class BlocagesView(APIView):
    def get(self, request):
        require_role(request.user, "conformite")
        items = Blocage.objects.select_related("dossier", "decideur").order_by("-debut")
        return Response([{
            "id": item.id,
            "dossier_id": item.dossier_id,
            "dossier": item.dossier.titre,
            "type": item.type,
            "motif": item.motif,
            "decideur": item.decideur.identifiant,
            "debut": item.debut,
            "fin": item.fin,
            "actif": item.fin is None or item.fin > timezone.now(),
        } for item in items])

    def post(self, request):
        require_role(request.user, "conformite")
        class Form(serializers.Serializer):
            dossier_id = serializers.IntegerField()
            type = serializers.ChoiceField(choices=["suspension", "gel litige"])
            motif = serializers.CharField()
            debut = serializers.DateTimeField(required=False)
            fin = serializers.DateTimeField(required=False, allow_null=True)
        form = Form(data=request.data)
        form.is_valid(raise_exception=True)
        d = form.validated_data
        try:
            dossier = Dossier.objects.get(pk=d["dossier_id"])
        except Dossier.DoesNotExist:
            raise ValidationError({"dossier_id": "Dossier introuvable."})
        debut = d.get("debut") or timezone.now()
        fin = d.get("fin")
        if fin and fin <= debut:
            raise ValidationError({"fin": "La fin doit être postérieure au début."})
        item = Blocage.objects.create(
            dossier=dossier,
            type=d["type"],
            motif=d["motif"],
            decideur=request.user,
            debut=debut,
            fin=fin,
        )
        journaliser(request.user, "bloquer", "blocage", item.id, True,
                    {"dossier_id": dossier.id, "type": item.type})
        return Response({"id": item.id}, status=status.HTTP_201_CREATED)


class BlocageLeverView(APIView):
    def patch(self, request, pk):
        require_role(request.user, "conformite")
        try:
            item = Blocage.objects.get(pk=pk)
        except Blocage.DoesNotExist:
            raise PermissionDenied(REFUS)
        if item.fin is not None and item.fin <= timezone.now():
            return Response({"id": item.id, "leve": True})
        item.fin = timezone.now()
        item.save(update_fields=["fin"])
        journaliser(request.user, "lever_blocage", "blocage", item.id, True,
                    {"dossier_id": item.dossier_id})
        return Response({"id": item.id, "leve": True})


class ComptesView(APIView):
    def get(self, request):
        require_role(request.user, "admin_technique")
        now = timezone.now()
        en_cours = Q(debut__lte=now) & (Q(fin__isnull=True) | Q(fin__gt=now))
        items = Utilisateur.objects.select_related("unite").filter(
            unite__organisme_id=request.user.unite.organisme_id
        ).order_by("identifiant")
        data = []
        for item in items:
            hab = Habilitation.objects.filter(en_cours, utilisateur=item).order_by("-niveau_max").first()
            roles = list(UtilisateurRole.objects.filter(en_cours, utilisateur=item).values_list("role__code", flat=True))
            data.append({
                "id": item.id,
                "identifiant": item.identifiant,
                "statut": item.statut,
                "niveau_max": hab.niveau_max if hab else None,
                "roles": roles,
                "mfa_actif": item.mfa_actif,
            })
        return Response(data)

    def patch(self, request):
        require_role(request.user, "admin_technique")
        class Form(serializers.Serializer):
            utilisateur_id = serializers.IntegerField()
            statut = serializers.ChoiceField(choices=["actif", "suspendu", "clos"], required=False)
            niveau_max = serializers.IntegerField(min_value=0, max_value=4, required=False)
            roles = serializers.ListField(child=serializers.CharField(), required=False)
        form = Form(data=request.data)
        form.is_valid(raise_exception=True)
        d = form.validated_data
        try:
            item = Utilisateur.objects.get(
                pk=d["utilisateur_id"],
                unite__organisme_id=request.user.unite.organisme_id,
            )
        except Utilisateur.DoesNotExist:
            raise PermissionDenied(REFUS)
        now = timezone.now()
        if "statut" in d:
            item.statut = d["statut"]
            item.save(update_fields=["statut"])
        if "niveau_max" in d:
            Habilitation.objects.filter(utilisateur=item, fin__isnull=True).update(fin=now)
            Habilitation.objects.create(
                utilisateur=item,
                niveau_max=d["niveau_max"],
                debut=now,
                autorite="admin_technique",
            )
        if "roles" in d:
            codes = set(d["roles"])
            roles = list(Role.objects.filter(code__in=codes))
            if len(roles) != len(codes):
                raise ValidationError({"roles": "Un ou plusieurs rôles sont inconnus."})
            UtilisateurRole.objects.filter(utilisateur=item, fin__isnull=True).update(fin=now)
            for role in roles:
                UtilisateurRole.objects.create(utilisateur=item, role=role, debut=now)
        journaliser(request.user, "administrer", "utilisateur", item.id, True,
                    {"statut": item.statut, "niveau_max": d.get("niveau_max"),
                     "roles": d.get("roles")})
        return Response({"id": item.id})


class JournalView(APIView):
    def get(self, request):
        require_role(request.user, "auditeur", "conformite", "admin_technique")
        qs = JournalAcces.objects.select_related("acteur").all()
        acteur = request.query_params.get("acteur")
        action = request.query_params.get("action")
        resultat = request.query_params.get("resultat")
        debut = request.query_params.get("debut")
        fin = request.query_params.get("fin")
        if acteur:
            qs = qs.filter(acteur__identifiant__icontains=acteur)
        if action:
            qs = qs.filter(action=action)
        if resultat in {"autorisé", "refusé"}:
            qs = qs.filter(resultat=resultat)
        if debut:
            qs = qs.filter(horodatage__gte=debut)
        if fin:
            qs = qs.filter(horodatage__lte=fin)
        limit = min(max(int(request.query_params.get("limit", 25)), 1), 100)
        offset = max(int(request.query_params.get("offset", 0)), 0)
        count = qs.count()
        items = qs.order_by("-horodatage")[offset:offset + limit]
        return Response({
            "count": count,
            "results": [{
                "id": item.id,
                "acteur_id": item.acteur_id,
                "acteur": item.acteur.identifiant if item.acteur else None,
                "action": item.action,
                "type_objet": item.type_objet,
                "objet_id": item.objet_id,
                "horodatage": item.horodatage,
                "resultat": item.resultat,
                "contexte": item.contexte,
            } for item in items],
        })

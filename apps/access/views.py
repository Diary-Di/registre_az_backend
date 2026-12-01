from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.models import Compartiment, UtilisateurCompartiment
from apps.access.ouverture import ROLES_OUVERTURE
from apps.access.services import _en_cours
from apps.users.models import Utilisateur, UtilisateurRole

REFUS = "Accès refusé."


class CompartimentsDisponiblesView(APIView):
    def get(self, request):
        maintenant = timezone.now()
        detenus = UtilisateurCompartiment.objects.filter(
            _en_cours(maintenant), utilisateur=request.user
        ).values_list("compartiment_id", flat=True)
        compartiments = Compartiment.objects.filter(
            id__in=detenus, actif=True
        ).order_by("code").values("id", "code")
        return Response(list(compartiments))


class MembresUniteView(APIView):
    def get(self, request):
        maintenant = timezone.now()
        roles = set(
            UtilisateurRole.objects.filter(_en_cours(maintenant), utilisateur=request.user)
            .values_list("role__code", flat=True)
        )
        if not roles & ROLES_OUVERTURE:
            raise PermissionDenied(REFUS)
        membres = (
            Utilisateur.objects.filter(unite=request.user.unite, statut="actif")
            .order_by("identifiant")
            .values("id", "identifiant")
        )
        return Response(list(membres))

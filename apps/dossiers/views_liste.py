"""Console de validation : renseignements soumis que l'utilisateur peut valider."""
from rest_framework.response import Response
from rest_framework.pagination import LimitOffsetPagination
from rest_framework.views import APIView

from apps.access.services import dossiers_accessibles, niveau_habilitation
from apps.dossiers.models import PieceJointe, Renseignement, RenseignementSource, Version
from apps.dossiers.serializers import RenseignementSerializer


class AValiderListView(APIView):
    """
    Renseignements au statut « soumis » dans les dossiers où l'utilisateur
    peut valider (7 conditions avec l'action « valider »), sans ses propres
    renseignements (réviseur != auteur) et dans la limite de son habilitation.
    Un utilisateur sans droit de validation reçoit simplement une liste vide.
    """

    def get(self, request):
        user = request.user
        dossiers = {d.id: d for d in dossiers_accessibles(user, "valider")}
        plafond = niveau_habilitation(user)
        paginator = LimitOffsetPagination()
        if not dossiers or plafond is None:
            renseignements = Renseignement.objects.none()
        else:
            renseignements = (
                Renseignement.objects
                .filter(dossier_id__in=list(dossiers), statut="soumis", niveau__lte=plafond)
                .exclude(auteur=user)
                .order_by("id")
            )
        page = paginator.paginate_queryset(renseignements, request, view=self)
        data = RenseignementSerializer(page, many=True).data
        identifiants = [item["id"] for item in data]
        versions = {}
        for version in Version.objects.filter(
            renseignement_id__in=identifiants
        ).order_by("-numero"):
            versions.setdefault(version.renseignement_id, version)
        liaisons = list(RenseignementSource.objects.filter(
            renseignement_id__in=identifiants
        ).select_related("source"))
        pieces_par_source = {}
        for piece in PieceJointe.objects.filter(
            source_id__in=[liaison.source_id for liaison in liaisons],
            niveau__lte=plafond,
        ).values("id", "source_id", "type", "taille"):
            pieces_par_source.setdefault(piece["source_id"], []).append({
                "id": piece["id"], "type": piece["type"], "taille": piece["taille"],
            })
        sources_par_renseignement = {}
        for liaison in liaisons:
            sources_par_renseignement.setdefault(liaison.renseignement_id, []).append({
                "id": liaison.source_id,
                "titre": liaison.source.titre,
                "passage": liaison.passage,
                "pieces": pieces_par_source.get(liaison.source_id, []),
            })
        for item in data:
            item["dossier_titre"] = dossiers[item["dossier"]].titre
            item["version_courante"] = None
            version = versions.get(item["id"])
            if version:
                item["version_courante"] = {
                    "numero": version.numero,
                    "contenu": version.contenu,
                }
            item["sources"] = sources_par_renseignement.get(item["id"], [])
        return paginator.get_paginated_response(data)
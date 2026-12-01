"""Cycle de vie d'un renseignement : brouillon -> soumis -> valide / rejete."""
from django.db import transaction
from rest_framework import serializers
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.services import journaliser, verifier_acces
from apps.dossiers.models import (
    PieceJointe,
    Renseignement,
    RenseignementSource,
    Validation,
    Version,
)
from apps.dossiers.serializers import RenseignementCreateSerializer, RenseignementSerializer

REFUS = "Accès refusé."


class Conflit(APIException):
    status_code = 409
    default_detail = "Transition impossible depuis le statut actuel."
    default_code = "conflit"


class DecisionSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=["accepte", "correction", "rejet"])
    commentaire = serializers.CharField(required=False, allow_blank=True, allow_null=True)

    def validate(self, data):
        if data["decision"] in {"correction", "rejet"} and not (data.get("commentaire") or "").strip():
            raise serializers.ValidationError(
                {"commentaire": "Un commentaire est obligatoire pour une correction ou un rejet."}
            )
        return data


class _CycleView(APIView):
    action_az = None  # action métier contrôlée par le moteur d'accès

    def charger(self, request, pk):
        """Renseignement + contrôle des 7 conditions (id inconnu = refus)."""
        try:
            renseignement = Renseignement.objects.select_related("dossier").get(pk=pk)
        except Renseignement.DoesNotExist:
            raise PermissionDenied(REFUS)
        if not verifier_acces(
            request.user, renseignement.dossier, self.action_az,
            type_objet="renseignement", objet_id=renseignement.id,
            niveau_objet=renseignement.niveau,
        ):
            raise PermissionDenied(REFUS)
        return renseignement

    def refuser(self, request, renseignement, regle, message):
        journaliser(request.user, self.action_az, "renseignement", renseignement.id,
                    False, {"regle": regle, "dossier_id": renseignement.dossier_id})
        raise PermissionDenied(message)


class SoumettreView(_CycleView):
    """brouillon -> soumis, par l'auteur uniquement."""
    action_az = "modifier"

    def post(self, request, pk):
        renseignement = self.charger(request, pk)
        if renseignement.auteur_id != request.user.id:
            self.refuser(request, renseignement, "auteur_seul",
                         "Seul l'auteur peut soumettre ce renseignement.")

        with transaction.atomic():
            renseignement = Renseignement.objects.select_for_update().get(pk=renseignement.pk)
            if renseignement.statut != "brouillon":
                raise Conflit()
            liaisons = RenseignementSource.objects.filter(renseignement=renseignement)
            if not liaisons.exclude(passage__isnull=True).exclude(passage__exact="").exists():
                raise serializers.ValidationError(
                    {"sources": "Au moins une source avec passage cité est requise."}
                )
            if not PieceJointe.objects.filter(source_id__in=liaisons.values("source_id")).exists():
                raise serializers.ValidationError(
                    {"pieces": "Au moins une pièce justificative est requise."}
                )
            renseignement.statut = "soumis"
            renseignement.save(update_fields=["statut"])
            journaliser(request.user, "soumettre", "renseignement", renseignement.id, True,
                        {"dossier_id": renseignement.dossier_id})
        return Response(RenseignementSerializer(renseignement).data)


class RenseignementModifierView(_CycleView):
    """Crée une nouvelle version d'un brouillon ou d'un renseignement rejeté."""
    action_az = "modifier"

    def patch(self, request, pk):
        renseignement = self.charger(request, pk)
        if renseignement.auteur_id != request.user.id:
            self.refuser(request, renseignement, "auteur_seul",
                         "Seul l'auteur peut corriger ce renseignement.")
        if renseignement.statut not in {"brouillon", "rejete"}:
            raise Conflit()

        entree = RenseignementCreateSerializer(data=request.data, partial=True)
        entree.is_valid(raise_exception=True)
        donnees = entree.validated_data
        motif = (request.data.get("motif") or "").strip()
        if not motif:
            raise serializers.ValidationError({"motif": "Le motif de modification est obligatoire."})
        if "niveau" in donnees and donnees["niveau"] < renseignement.dossier.niveau:
            raise serializers.ValidationError(
                {"niveau": "Le niveau doit être supérieur ou égal à celui du dossier."}
            )
        if not verifier_acces(
            request.user, renseignement.dossier, "modifier",
            type_objet="renseignement", objet_id=renseignement.id,
            niveau_objet=donnees.get("niveau", renseignement.niveau),
        ):
            raise PermissionDenied(REFUS)

        with transaction.atomic():
            renseignement = Renseignement.objects.select_for_update().get(pk=renseignement.pk)
            if renseignement.statut not in {"brouillon", "rejete"}:
                raise Conflit()
            version = Version.objects.filter(renseignement=renseignement).order_by("-numero").first()
            if version is None:
                raise Conflit("Aucune version existante ne peut être modifiée.")
            version_suivante = Version.objects.create(
                renseignement=renseignement,
                numero=version.numero + 1,
                contenu=donnees.get("contenu", version.contenu),
                auteur=request.user,
                motif=motif,
            )
            for champ in ("titre", "resume", "type", "niveau", "date_fait", "zone"):
                if champ in donnees:
                    setattr(renseignement, champ, donnees[champ])
            renseignement.statut = "brouillon"
            renseignement.save(update_fields=[
                *[champ for champ in ("titre", "resume", "type", "niveau", "date_fait", "zone")
                  if champ in donnees],
                "statut",
            ])
            journaliser(request.user, "modifier", "renseignement", renseignement.id, True,
                        {"version": version_suivante.numero, "dossier_id": renseignement.dossier_id})
        return Response(RenseignementSerializer(renseignement).data)


class ValiderView(_CycleView):
    """soumis -> valide, brouillon (correction) ou rejete."""
    action_az = "valider"

    def post(self, request, pk):
        entree = DecisionSerializer(data=request.data)
        entree.is_valid(raise_exception=True)
        d = entree.validated_data

        renseignement = self.charger(request, pk)
        if renseignement.auteur_id == request.user.id:  # séparation des tâches
            self.refuser(request, renseignement, "separation_des_taches",
                         "Vous ne pouvez pas valider votre propre renseignement.")

        with transaction.atomic():
            renseignement = Renseignement.objects.select_for_update().get(pk=renseignement.pk)
            if renseignement.statut != "soumis":
                raise Conflit()
            version = (Version.objects.filter(renseignement=renseignement)
                       .order_by("-numero").first())
            if version is None:
                raise Conflit("Aucune version ne peut être validée.")
            Validation.objects.create(
                renseignement=renseignement,
                version=version,
                decision={"accepte": "accepté", "correction": "correction",
                          "rejet": "rejet"}[d["decision"]],
                reviseur=request.user,
                commentaire=d.get("commentaire"),
            )
            renseignement.statut = {
                "accepte": "valide", "correction": "brouillon", "rejet": "rejete",
            }[d["decision"]]
            renseignement.save(update_fields=["statut"])
            journaliser(request.user, "valider", "renseignement", renseignement.id, True,
                        {"decision": d["decision"], "dossier_id": renseignement.dossier_id})
        return Response(RenseignementSerializer(renseignement).data)
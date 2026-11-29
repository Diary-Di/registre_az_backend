import hashlib
import logging
import uuid
from datetime import timedelta
from urllib.parse import quote, unquote

from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from django.db import transaction
from django.http import StreamingHttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.services import Refus, evaluer_acces, journaliser, niveau_habilitation
from apps.dossiers.models import PieceJointe, RenseignementSource
from apps.dossiers.stockage import client_s3
from apps.dossiers.views_cycle import REFUS, Conflit, _CycleView

logger = logging.getLogger(__name__)

TAILLE_MAX = 20 * 1024 * 1024  # 20 Mo par pièce (à ajuster)


class StockageIndisponible(APIException):
    status_code = 503
    default_detail = "Stockage indisponible, réessayez plus tard."
    default_code = "stockage_indisponible"


def _payload(piece):
    return {"id": piece.id, "source": piece.source_id, "type": piece.type,
            "taille": piece.taille, "niveau": piece.niveau, "empreinte": piece.empreinte}


class PieceCreateView(_CycleView):
    """Joint un fichier (multipart, champ « fichier ») à une source d'un brouillon."""
    action_az = "modifier"

    def post(self, request, pk, source_id):
        fichier = request.FILES.get("fichier")
        if fichier is None:
            raise ValidationError({"fichier": "Fichier manquant."})
        if fichier.size == 0:
            raise ValidationError({"fichier": "Fichier vide."})
        if fichier.size > TAILLE_MAX:
            raise ValidationError({"fichier": "Fichier trop volumineux (20 Mo maximum)."})

        renseignement = self.charger(request, pk)
        if renseignement.auteur_id != request.user.id:
            self.refuser(request, renseignement, "auteur_seul",
                         "Seul l'auteur peut joindre une pièce.")

        # Niveau de la pièce : au moins celui du renseignement, au plus l'habilitation
        try:
            niveau = int(request.data.get("niveau", renseignement.niveau))
        except (TypeError, ValueError):
            raise ValidationError({"niveau": "Niveau invalide."})
        if not renseignement.niveau <= niveau <= 4:
            raise ValidationError(
                {"niveau": "Le niveau doit être compris entre celui du renseignement et 4."})
        plafond = niveau_habilitation(request.user)
        if plafond is None or niveau > plafond:
            self.refuser(request, renseignement, "niveau_piece", REFUS)

        if not RenseignementSource.objects.filter(
                renseignement=renseignement, source_id=source_id).exists():
            raise NotFound("Source introuvable pour ce renseignement.")

        # Empreinte SHA-256 calculée par Django avant tout stockage
        sha = hashlib.sha256()
        for bloc in fichier.chunks():
            sha.update(bloc)
        empreinte = sha.hexdigest()

        cle = f"dossier-{renseignement.dossier_id}/renseignement-{renseignement.id}/{uuid.uuid4().hex}"
        type_mime = fichier.content_type or "application/octet-stream"

        with transaction.atomic():
            renseignement = type(renseignement).objects.select_for_update().get(pk=renseignement.pk)
            if renseignement.statut != "brouillon":
                raise Conflit()

            # La ligne est créée d'abord : si l'envoi échoue, tout est annulé
            # (un objet WORM ne pourrait pas être supprimé ensuite).
            piece = PieceJointe.objects.create(
                source_id=source_id, objet_stockage=cle, empreinte=empreinte,
                type=type_mime, niveau=niveau, taille=fichier.size,
            )
            fichier.seek(0)
            try:
                client_s3().put_object(
                    Bucket=settings.S3_BUCKET,
                    Key=cle,
                    Body=fichier.file,
                    ContentType=type_mime,
                    ObjectLockMode="COMPLIANCE",
                    ObjectLockRetainUntilDate=timezone.now()
                    + timedelta(days=settings.S3_RETENTION_JOURS),
                    Metadata={"sha256": empreinte, "nom": quote(fichier.name or "piece")},
                )
            except (ClientError, BotoCoreError):
                logger.exception("Échec de l'envoi S3 (clé %s)", cle)
                raise StockageIndisponible()

            journaliser(request.user, "creer", "piece_jointe", piece.id, True,
                        {"dossier_id": renseignement.dossier_id,
                         "renseignement_id": renseignement.id})

        return Response(_payload(piece), status=status.HTTP_201_CREATED)


def _flux(corps, empreinte_attendue, user, piece_id):
    """Diffuse le fichier en recalculant son empreinte ; une différence est journalisée."""
    sha = hashlib.sha256()
    for bloc in corps.iter_chunks(chunk_size=64 * 1024):
        sha.update(bloc)
        yield bloc
    if sha.hexdigest() != empreinte_attendue:
        logger.error("Empreinte différente pour la pièce %s", piece_id)
        journaliser(user, "telecharger", "piece_jointe", piece_id, False,
                    {"regle": "empreinte_differente"})


class PieceTelechargerView(APIView):
    """Téléchargement : 7 conditions sur le renseignement lié, journalisé."""

    def get(self, request, pk):
        user = request.user
        try:
            piece = PieceJointe.objects.get(pk=pk)
        except PieceJointe.DoesNotExist:
            raise PermissionDenied(REFUS)

        liaisons = (RenseignementSource.objects.filter(source_id=piece.source_id)
                    .select_related("renseignement__dossier"))
        autorise, dernier_refus = None, None
        for liaison in liaisons:
            r = liaison.renseignement
            if r.statut == "brouillon" and r.auteur_id != user.id:
                continue  # un brouillon et ses pièces restent privés
            try:
                evaluer_acces(user, r.dossier, "telecharger",
                              niveau_objet=max(r.niveau, piece.niveau))
                autorise = r
                break
            except Refus as refus:
                dernier_refus = refus

        if autorise is None:
            contexte = {"condition": dernier_refus.condition} if dernier_refus \
                else {"regle": "aucun_acces"}
            journaliser(user, "telecharger", "piece_jointe", piece.id, False, contexte)
            raise PermissionDenied(REFUS)

        try:
            objet = client_s3().get_object(Bucket=settings.S3_BUCKET, Key=piece.objet_stockage)
        except (ClientError, BotoCoreError):
            logger.exception("Échec de lecture S3 (pièce %s)", piece.id)
            raise StockageIndisponible()

        journaliser(user, "telecharger", "piece_jointe", piece.id, True,
                    {"dossier_id": autorise.dossier_id, "renseignement_id": autorise.id})

        nom = unquote(objet.get("Metadata", {}).get("nom", f"piece-{piece.id}"))
        reponse = StreamingHttpResponse(
            _flux(objet["Body"], piece.empreinte, user, piece.id),
            content_type=piece.type,
        )
        if piece.taille is not None:
            reponse["Content-Length"] = str(piece.taille)
        reponse["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(nom)}"
        reponse["X-Content-Type-Options"] = "nosniff"
        reponse["Cache-Control"] = "no-store"
        return reponse
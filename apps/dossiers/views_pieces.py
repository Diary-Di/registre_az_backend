import hashlib
import logging
import uuid
from datetime import timedelta
from urllib.parse import quote, unquote

from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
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


class EmpreinteInvalide(APIException):
    status_code = 503
    default_detail = "L'intégrité de la pièce n'a pas pu être vérifiée."
    default_code = "integrite_indisponible"


_TYPES_AUTORISES = {
    ".pdf": ("application/pdf", lambda data: data.startswith(b"%PDF-")),
    ".png": ("image/png", lambda data: data.startswith(b"\x89PNG\r\n\x1a\n")),
    ".jpg": ("image/jpeg", lambda data: data.startswith(b"\xff\xd8\xff")),
    ".jpeg": ("image/jpeg", lambda data: data.startswith(b"\xff\xd8\xff")),
    ".gif": ("image/gif", lambda data: data.startswith((b"GIF87a", b"GIF89a"))),
    ".txt": ("text/plain", None),
    ".csv": ("text/csv", None),
    ".log": ("text/plain", None),
}


def _valider_type(fichier):
    ext = (fichier.name or "").rsplit(".", 1)[-1].lower()
    ext = f".{ext}" if "." in (fichier.name or "") else ""
    type_attendu = _TYPES_AUTORISES.get(ext)
    if type_attendu is None:
        raise ValidationError({"fichier": "Type de fichier non autorisé."})
    contenu = fichier.read()
    fichier.seek(0)
    signature = type_attendu[1]
    if signature is not None:
        valide = signature(contenu[:16])
    else:
        try:
            texte = contenu.decode("utf-8-sig")
            entete = texte.lstrip().lower()[:512]
            valide = not (entete.startswith("<!doctype html") or entete.startswith("<html")
                          or entete.startswith("<svg"))
        except UnicodeDecodeError:
            valide = False
    if not valide:
        raise ValidationError({"fichier": "Le contenu ne correspond pas au type déclaré."})
    type_declare = (fichier.content_type or "").split(";", 1)[0].strip().lower()
    types_acceptes = {type_attendu[0], "application/octet-stream", ""}
    if ext == ".csv":
        types_acceptes.add("application/vnd.ms-excel")
    if type_declare not in types_acceptes:
        raise ValidationError({"fichier": "Le type MIME déclaré ne correspond pas au fichier."})
    return type_attendu[0], contenu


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
        if renseignement.statut != "brouillon":
            raise Conflit()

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

        type_mime, contenu = _valider_type(fichier)
        empreinte = hashlib.sha256(contenu).hexdigest()
        empreinte_client = str(request.data.get("empreinte", "")).lower()
        if len(empreinte_client) != 64 or empreinte_client != empreinte:
            raise ValidationError({"empreinte": "L'empreinte SHA-256 ne correspond pas au fichier."})

        cle = f"dossier-{renseignement.dossier_id}/renseignement-{renseignement.id}/{uuid.uuid4().hex}"
        stockage = client_s3()
        try:
            objet = stockage.put_object(
                Bucket=settings.S3_BUCKET,
                Key=cle,
                Body=contenu,
                ContentType=type_mime,
                ObjectLockMode="GOVERNANCE",
                ObjectLockRetainUntilDate=timezone.now() + timedelta(days=1),
                Metadata={"sha256": empreinte, "nom": quote(fichier.name or "piece")},
            )
        except (ClientError, BotoCoreError):
            logger.exception("Échec de l'envoi S3 (clé %s)", cle)
            raise StockageIndisponible()

        version_id = objet.get("VersionId")
        try:
            retention = {
                "Bucket": settings.S3_BUCKET,
                "Key": cle,
                "Retention": {
                    "Mode": "COMPLIANCE",
                    "RetainUntilDate": timezone.now()
                    + timedelta(days=settings.S3_RETENTION_JOURS),
                },
            }
            if version_id is not None:
                retention["VersionId"] = version_id
            stockage.put_object_retention(**retention)
        except (ClientError, BotoCoreError):
            logger.exception("Échec de l'application de la rétention WORM (clé %s)", cle)
            suppression = {
                "Bucket": settings.S3_BUCKET,
                "Key": cle,
                "BypassGovernanceRetention": True,
            }
            if version_id is not None:
                suppression["VersionId"] = version_id
            try:
                stockage.delete_object(**suppression)
            except (ClientError, BotoCoreError):
                logger.exception("Impossible de supprimer l'objet S3 temporaire protégé %s", cle)
            raise StockageIndisponible()

        enregistre = False
        try:
            with transaction.atomic():
                renseignement = type(renseignement).objects.select_for_update().get(pk=renseignement.pk)
                if renseignement.statut != "brouillon":
                    raise Conflit()
                piece = PieceJointe.objects.create(
                    source_id=source_id, objet_stockage=cle, empreinte=empreinte,
                    type=type_mime, niveau=niveau, taille=fichier.size,
                )
                journaliser(request.user, "creer", "piece_jointe", piece.id, True,
                            {"dossier_id": renseignement.dossier_id,
                             "renseignement_id": renseignement.id})
            enregistre = True
        finally:
            if not enregistre:
                logger.error(
                    "L'objet S3 protégé %s n'a pas d'enregistrement en base; "
                    "il peut rester jusqu'à la fin de sa rétention COMPLIANCE.",
                    cle,
                )
        return Response(_payload(piece), status=status.HTTP_201_CREATED)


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

        nom = unquote(objet.get("Metadata", {}).get("nom", f"piece-{piece.id}"))
        donnees = b"".join(objet["Body"].iter_chunks(chunk_size=64 * 1024))
        if hashlib.sha256(donnees).hexdigest() != piece.empreinte:
            logger.error("Empreinte différente pour la pièce %s", piece.id)
            journaliser(user, "telecharger", "piece_jointe", piece.id, False,
                        {"regle": "empreinte_differente"})
            raise EmpreinteInvalide()

        journaliser(user, "telecharger", "piece_jointe", piece.id, True,
                    {"dossier_id": autorise.dossier_id, "renseignement_id": autorise.id})
        reponse = HttpResponse(donnees, content_type=piece.type)
        if piece.taille is not None:
            reponse["Content-Length"] = str(piece.taille)
        reponse["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(nom)}"
        reponse["X-Content-Type-Options"] = "nosniff"
        reponse["Cache-Control"] = "no-store"
        return reponse
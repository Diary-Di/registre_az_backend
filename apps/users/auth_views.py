from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.core import signing
from rest_framework import serializers, status
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.settings import api_settings as jwt_settings
from rest_framework_simplejwt.tokens import RefreshToken

from apps.access.services import journaliser
from apps.users.authentication import set_tenant_context
from apps.users.mfa import code_valide, dechiffrer_secret, chiffrer_secret, nouveau_secret

User = get_user_model()
REFRESH_COOKIE = "az_refresh"
REFRESH_PATH = "/api/auth/"


class BearerChallengeMixin:
    def get_authenticate_header(self, request):
        del request
        return "Bearer"


def _reponse_jetons(user):
    refresh = RefreshToken.for_user(user)
    response = Response({"access": str(refresh.access_token)})
    response.set_cookie(
        REFRESH_COOKIE,
        str(refresh),
        max_age=int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds()),
        httponly=True,
        secure=not settings.DEBUG,
        samesite="Strict",
        path=REFRESH_PATH,
    )
    return response


class LoginView(BearerChallengeMixin, APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    def post(self, request):
        identifiant = str(request.data.get("identifiant", "")).strip()
        mot_de_passe = request.data.get("password", "")
        user = authenticate(request, identifiant=identifiant, password=mot_de_passe)
        if user is None:
            journaliser(None, "connexion", "utilisateur", None, False,
                        {"identifiant": identifiant[:128]})
            raise AuthenticationFailed("Identifiant ou mot de passe invalide.")

        set_tenant_context(user.pk)
        if user.mfa_actif:
            if not user.mfa_secret:
                journaliser(user, "connexion", "utilisateur", user.id, False,
                            {"motif": "mfa_non_configure"})
                raise AuthenticationFailed("Le MFA de ce compte doit être réinitialisé.")
            challenge = signing.dumps({"user_id": user.id}, salt="registre-az-mfa")
            journaliser(user, "connexion", "utilisateur", user.id, True,
                        {"etape": "mot_de_passe", "mfa_requis": True})
            return Response(
                {"mfa_required": True, "challenge": challenge, "expires_in": 300},
                status=status.HTTP_202_ACCEPTED,
            )

        journaliser(user, "connexion", "utilisateur", user.id, True, {"mfa": False})
        return _reponse_jetons(user)


class MfaVerifySerializer(serializers.Serializer):
    challenge = serializers.CharField()
    code = serializers.CharField()


class MfaVerifyView(BearerChallengeMixin, APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "mfa"

    def post(self, request):
        entree = MfaVerifySerializer(data=request.data)
        entree.is_valid(raise_exception=True)
        try:
            donnees = signing.loads(entree.validated_data["challenge"],
                                    salt="registre-az-mfa", max_age=300)
            user = User.objects.get(pk=donnees["user_id"])
        except (signing.BadSignature, signing.SignatureExpired, User.DoesNotExist, KeyError):
            raise AuthenticationFailed("Connexion invalide ou expirée.")

        set_tenant_context(user.pk)
        secret = dechiffrer_secret(user.mfa_secret or "")
        if not user.is_active or not user.mfa_actif or not secret \
                or not code_valide(secret, entree.validated_data["code"]):
            journaliser(user, "connexion", "utilisateur", user.id, False,
                        {"etape": "mfa"})
            raise AuthenticationFailed("Identifiant ou code MFA invalide.")
        journaliser(user, "connexion", "utilisateur", user.id, True, {"mfa": True})
        return _reponse_jetons(user)


class MfaSetupView(APIView):
    def post(self, request):
        if request.user.mfa_actif:
            raise serializers.ValidationError({"mfa": "Le MFA est déjà activé."})
        secret = nouveau_secret()
        uri = (
            f"otpauth://totp/Registre%20AZ:{request.user.identifiant}"
            f"?secret={secret}&issuer=Registre%20AZ&algorithm=SHA1&digits=6&period=30"
        )
        response = Response({"secret": secret, "uri": uri})
        response["Cache-Control"] = "no-store"
        response["Pragma"] = "no-cache"
        return response


class MfaConfirmSerializer(serializers.Serializer):
    secret = serializers.CharField()
    code = serializers.CharField()


class MfaConfirmView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "mfa"

    def post(self, request):
        entree = MfaConfirmSerializer(data=request.data)
        entree.is_valid(raise_exception=True)
        if request.user.mfa_actif:
            raise serializers.ValidationError({"mfa": "Le MFA est déjà activé."})
        secret, code = entree.validated_data["secret"], entree.validated_data["code"]
        if not code_valide(secret, code):
            raise serializers.ValidationError({"code": "Code MFA invalide."})
        User.objects.filter(pk=request.user.pk, mfa_actif=False).update(
            mfa_secret=chiffrer_secret(secret), mfa_actif=True)
        journaliser(request.user, "mfa_activer", "utilisateur", request.user.id, True)
        return Response({"mfa_actif": True})


class RefreshView(BearerChallengeMixin, APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        refresh = request.COOKIES.get(REFRESH_COOKIE)
        if not refresh:
            raise AuthenticationFailed("Session expirée.")
        entree = TokenRefreshSerializer(data={"refresh": refresh})
        entree.is_valid(raise_exception=True)
        response = Response({"access": entree.validated_data["access"]})
        response.set_cookie(
            REFRESH_COOKIE,
            entree.validated_data.get("refresh", refresh),
            max_age=int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds()),
            httponly=True,
            secure=not settings.DEBUG,
            samesite="Strict",
            path=REFRESH_PATH,
        )
        return response


class LogoutView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        refresh = request.COOKIES.get(REFRESH_COOKIE)
        user = None
        if refresh:
            try:
                jeton = RefreshToken(refresh)
                identifiant = jeton.get(jwt_settings.USER_ID_CLAIM)
                if identifiant is not None:
                    user = User.objects.filter(pk=identifiant).first()
                jeton.blacklist()
            except TokenError:
                journaliser(None, "deconnexion", "utilisateur", None, False,
                            {"motif": "jeton_invalide"})
        if user is not None:
            set_tenant_context(user.pk)
        response = Response(status=status.HTTP_204_NO_CONTENT)
        response.delete_cookie(REFRESH_COOKIE, path=REFRESH_PATH, samesite="Strict")
        journaliser(user, "deconnexion", "utilisateur",
                    user.id if user is not None else None, True)
        return response

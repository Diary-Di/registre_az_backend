from django.db import connection
from rest_framework_simplejwt.authentication import JWTAuthentication


def set_tenant_context(user_id):
    with connection.cursor() as curseur:
        curseur.execute(
            "SELECT set_config('app.user_id', %s, false)",
            [str(user_id)],
        )


class TenantJWTAuthentication(JWTAuthentication):
    def authenticate(self, request):
        resultat = super().authenticate(request)
        if resultat is None:
            return None
        user, token = resultat
        set_tenant_context(user.pk)
        return user, token

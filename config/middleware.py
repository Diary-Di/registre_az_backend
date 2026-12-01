from django.db import connection


class TenantContextCleanupMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        self._reset()
        try:
            return self.get_response(request)
        finally:
            self._reset()

    @staticmethod
    def _reset():
        with connection.cursor() as curseur:
            curseur.execute("SELECT set_config('app.user_id', '', false)")

from django.urls import path
from .auth_views import (
    LoginView,
    LogoutView,
    MfaConfirmView,
    MfaSetupView,
    MfaVerifyView,
    RefreshView,
)
from .views import MeView

urlpatterns = [
    path("login/", LoginView.as_view()),
    path("mfa/verify/", MfaVerifyView.as_view()),
    path("mfa/setup/", MfaSetupView.as_view()),
    path("mfa/confirm/", MfaConfirmView.as_view()),
    path("refresh/", RefreshView.as_view()),
    path("logout/", LogoutView.as_view()),
    path("me/", MeView.as_view()),
]
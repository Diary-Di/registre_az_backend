from django.urls import path
from .admin_views import (
    AutorisationsView,
    AutorisationApprouverView,
    AutorisationAppliquerView,
    AutorisationRevoquerView,
    BlocagesView,
    BlocageLeverView,
    ComptesView,
    JournalView,
)

urlpatterns = [
    path("acces/autorisations/", AutorisationsView.as_view()),
    path("acces/autorisations/<int:pk>/approuver/", AutorisationApprouverView.as_view()),
    path("acces/autorisations/<int:pk>/appliquer/", AutorisationAppliquerView.as_view()),
    path("acces/autorisations/<int:pk>/", AutorisationRevoquerView.as_view()),
    path("admin/blocages/", BlocagesView.as_view()),
    path("admin/blocages/<int:pk>/lever/", BlocageLeverView.as_view()),
    path("admin/comptes/", ComptesView.as_view()),
    path("audit/journal/", JournalView.as_view()),
]

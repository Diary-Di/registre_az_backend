from django.urls import path

from .views_cycle import RenseignementModifierView, SoumettreView, ValiderView
from .views_detail import RenseignementDetailView, RenseignementExporterView, SourceCreateView
from .views_liste import AValiderListView
from .views_pieces import PieceCreateView, PieceTelechargerView
from .views_recherche import RechercheView

urlpatterns = [
    path("a-valider/", AValiderListView.as_view()),
    path("recherche/", RechercheView.as_view()),
    path("pieces/<int:pk>/telecharger/", PieceTelechargerView.as_view()),
    path("<int:pk>/", RenseignementDetailView.as_view()),
    path("<int:pk>/sources/", SourceCreateView.as_view()),
    path("<int:pk>/sources/<int:source_id>/pieces/", PieceCreateView.as_view()),
    path("<int:pk>/soumettre/", SoumettreView.as_view()),
    path("<int:pk>/valider/", ValiderView.as_view()),
    path("<int:pk>/exporter/", RenseignementExporterView.as_view()),
]
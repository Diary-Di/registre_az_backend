"""Pièces justificatives : empreinte SHA-256, WORM, cloisonnement du téléchargement.

Le stockage S3 est remplacé par un faux client en mémoire : aucun test ne touche
au vrai bucket (les objets COMPLIANCE ne pourraient pas être supprimés).
"""
import hashlib
from datetime import timedelta

import pytest
from botocore.exceptions import ClientError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.access.models import JournalAcces
from apps.dossiers.models import PieceJointe, RenseignementSource, Source

CONTENU = "Contenu de la pièce justificative".encode()


class _Corps:
    def __init__(self, donnees):
        self.donnees = donnees

    def iter_chunks(self, chunk_size=1024):
        for i in range(0, len(self.donnees), chunk_size):
            yield self.donnees[i:i + chunk_size]


class FauxS3:
    def __init__(self):
        self.objets = {}
        self.verrous_initiaux = {}
        self.versions_retention = []
        self.suppressions = []
        self.panne = False
        self.panne_retention = False

    def put_object(self, Bucket, Key, Body, ContentType=None, ObjectLockMode=None,
                   ObjectLockRetainUntilDate=None, Metadata=None, **_):
        if self.panne:
            raise ClientError({"Error": {"Code": "InternalError", "Message": "panne"}}, "PutObject")
        donnees = Body if isinstance(Body, bytes) else Body.read()
        self.objets[Key] = {"donnees": donnees, "mode": ObjectLockMode,
                            "jusqu_a": ObjectLockRetainUntilDate,
                            "metadata": Metadata or {}, "type": ContentType}
        self.verrous_initiaux[Key] = (ObjectLockMode, ObjectLockRetainUntilDate)
        return {"VersionId": "version-1"}

    def put_object_retention(self, Bucket, Key, Retention, VersionId=None):
        self.versions_retention.append(VersionId)
        if self.panne_retention:
            raise ClientError(
                {"Error": {"Code": "InternalError", "Message": "panne"}}, "PutObjectRetention")
        self.objets[Key]["mode"] = Retention["Mode"]
        self.objets[Key]["jusqu_a"] = Retention["RetainUntilDate"]
        self.objets[Key]["version"] = VersionId

    def delete_object(
            self, Bucket, Key, BypassGovernanceRetention=False, VersionId=None):
        self.suppressions.append({
            "Bucket": Bucket,
            "Key": Key,
            "BypassGovernanceRetention": BypassGovernanceRetention,
            "VersionId": VersionId,
        })
        if not BypassGovernanceRetention or VersionId != "version-1":
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "verrou"}}, "DeleteObject")
        self.objets.pop(Key, None)

    def get_object(self, Bucket, Key):
        objet = self.objets[Key]
        return {"Body": _Corps(objet["donnees"]), "Metadata": objet["metadata"]}


@pytest.fixture
def s3(monkeypatch):
    faux = FauxS3()
    monkeypatch.setattr("apps.dossiers.views_pieces.client_s3", lambda: faux)
    return faux


@pytest.fixture
def scene(monde, s3):
    auteur = monde.utilisateur("analyste1")
    chef = monde.utilisateur("chef1", role="chef_cellule")
    dossier = monde.dossier(niveau=1)
    monde.affecter(auteur, dossier)
    monde.affecter(chef, dossier)
    renseignement = monde.renseignement(dossier, auteur)
    source = Source.objects.create(titre="Rapport")
    RenseignementSource.objects.create(
        renseignement=renseignement, source=source, passage="Extrait",
        consultation=timezone.now())
    return monde, auteur, chef, dossier, renseignement, source


def envoyer(
        monde, user, renseignement, source, contenu=CONTENU,
        nom="rapport.txt", content_type="text/plain", **champs):
    fichier = SimpleUploadedFile(nom, contenu, content_type=content_type)
    champs.setdefault("empreinte", hashlib.sha256(contenu).hexdigest())
    return monde.client(user).post(
        f"/api/renseignements/{renseignement.id}/sources/{source.id}/pieces/",
        {"fichier": fichier, **champs}, format="multipart")


def telecharger(monde, user, piece_id):
    return monde.client(user).get(f"/api/renseignements/pieces/{piece_id}/telecharger/")


def octets(reponse):
    if getattr(reponse, "streaming", False):
        return b"".join(reponse.streaming_content)
    return reponse.content


# --- Envoi ------------------------------------------------------------------
def test_envoi_calcule_le_sha256_et_stocke_en_worm(scene, s3):
    monde, auteur, _, _, renseignement, source = scene
    reponse = envoyer(monde, auteur, renseignement, source)
    assert reponse.status_code == 201
    corps = reponse.json()
    attendu = hashlib.sha256(CONTENU).hexdigest()
    assert corps["empreinte"] == attendu and corps["taille"] == len(CONTENU)

    piece = PieceJointe.objects.get(pk=corps["id"])
    assert piece.empreinte == attendu and piece.niveau == renseignement.niveau
    objet = s3.objets[piece.objet_stockage]
    mode_initial, fin_initiale = s3.verrous_initiaux[piece.objet_stockage]
    assert mode_initial == "GOVERNANCE"
    assert fin_initiale > timezone.now() + timedelta(hours=23)
    assert objet["donnees"] == CONTENU
    assert objet["mode"] == "COMPLIANCE"
    assert objet["version"] == "version-1"
    assert s3.versions_retention == ["version-1"]
    assert objet["jusqu_a"] > timezone.now() + timedelta(hours=1)
    assert objet["metadata"]["sha256"] == attendu


def test_la_cle_de_stockage_ne_contient_pas_le_nom_du_fichier(scene, s3):
    monde, auteur, _, dossier, renseignement, source = scene
    envoyer(monde, auteur, renseignement, source, nom="nom-secret.txt")
    (cle,) = s3.objets
    assert "secret" not in cle
    assert cle.startswith(f"dossier-{dossier.id}/renseignement-{renseignement.id}/")


def test_l_envoi_est_journalise(scene):
    monde, auteur, _, _, renseignement, source = scene
    piece_id = envoyer(monde, auteur, renseignement, source).json()["id"]
    assert JournalAcces.objects.filter(
        action="creer", type_objet="piece_jointe", objet_id=piece_id,
        resultat="autorisé").count() == 1


def test_fichier_manquant_vide_ou_trop_gros(scene, monkeypatch, s3):
    monde, auteur, _, _, renseignement, source = scene
    url = f"/api/renseignements/{renseignement.id}/sources/{source.id}/pieces/"
    assert monde.client(auteur).post(url, {}, format="multipart").status_code == 400
    assert envoyer(monde, auteur, renseignement, source, contenu=b"").status_code == 400
    monkeypatch.setattr("apps.dossiers.views_pieces.TAILLE_MAX", 5)
    assert envoyer(monde, auteur, renseignement, source).status_code == 400
    assert not PieceJointe.objects.exists() and not s3.objets


def test_empreinte_client_invalide_et_type_mime_non_autorise(scene, s3):
    monde, auteur, _, _, renseignement, source = scene
    assert envoyer(monde, auteur, renseignement, source, empreinte="0" * 64).status_code == 400
    assert envoyer(monde, auteur, renseignement, source, nom="piece.html").status_code == 400
    assert not PieceJointe.objects.exists() and not s3.objets


def test_log_et_csv_avec_mime_navigateur_sont_acceptes(scene):
    monde, auteur, _, _, renseignement, source = scene
    log = envoyer(
        monde, auteur, renseignement, source,
        contenu=b"2026-12-01 service started\n", nom="service.log")
    csv = envoyer(
        monde, auteur, renseignement, source,
        contenu=b"nom,valeur\nalpha,1\n", nom="export.csv",
        content_type="application/vnd.ms-excel")
    mauvais_mime = envoyer(
        monde, auteur, renseignement, source,
        nom="texte.txt", content_type="application/pdf")
    assert log.status_code == 201
    assert csv.status_code == 201
    assert mauvais_mime.status_code == 400


def test_seul_l_auteur_peut_joindre(scene, s3):
    monde, _, chef, _, renseignement, source = scene
    assert envoyer(monde, chef, renseignement, source).status_code == 403
    assert not PieceJointe.objects.exists() and not s3.objets


def test_niveau_de_la_piece_au_dessus_de_l_habilitation(scene, s3):
    monde, auteur, _, _, renseignement, source = scene  # habilitation 2
    assert envoyer(monde, auteur, renseignement, source, niveau=3).status_code == 403
    assert not PieceJointe.objects.exists() and not s3.objets
    assert JournalAcces.objects.filter(resultat="refusé", contexte__regle="niveau_piece").exists()


def test_niveau_de_la_piece_inferieur_a_celui_du_renseignement(scene):
    monde, auteur, _, _, renseignement, source = scene
    assert envoyer(monde, auteur, renseignement, source, niveau=0).status_code == 400


def test_niveau_invalide(scene):
    monde, auteur, _, _, renseignement, source = scene
    assert envoyer(monde, auteur, renseignement, source, niveau="abc").status_code == 400


def test_pas_de_piece_sur_un_renseignement_soumis(scene, s3):
    monde, auteur, _, _, renseignement, source = scene
    renseignement.statut = "soumis"
    renseignement.save(update_fields=["statut"])
    assert envoyer(monde, auteur, renseignement, source).status_code == 409
    assert not PieceJointe.objects.exists() and not s3.objets


def test_source_etrangere_au_renseignement(scene):
    monde, auteur, _, _, renseignement, _ = scene
    autre_source = Source.objects.create(titre="Autre")
    assert envoyer(monde, auteur, renseignement, autre_source).status_code == 404


def test_panne_du_stockage_n_enregistre_rien(scene, s3):
    monde, auteur, _, _, renseignement, source = scene
    s3.panne = True
    assert envoyer(monde, auteur, renseignement, source).status_code == 503
    assert not PieceJointe.objects.exists()


def test_echec_retention_finale_ne_cree_pas_de_piece_et_supprime_la_version(scene, s3):
    monde, auteur, _, _, renseignement, source = scene
    s3.panne_retention = True
    reponse = envoyer(monde, auteur, renseignement, source)
    assert reponse.status_code == 503
    assert not PieceJointe.objects.exists()
    assert not s3.objets
    assert len(s3.suppressions) == 1
    assert s3.suppressions[0]["BypassGovernanceRetention"]
    assert s3.suppressions[0]["VersionId"] == "version-1"

    s3.panne_retention = False
    reponse = envoyer(monde, auteur, renseignement, source)
    assert reponse.status_code == 201
    assert PieceJointe.objects.count() == 1


# --- Téléchargement ---------------------------------------------------------
@pytest.fixture
def piece(scene):
    monde, auteur, _, _, renseignement, source = scene
    return envoyer(monde, auteur, renseignement, source, nom="é rapport.txt").json()["id"]


def test_l_auteur_telecharge_son_fichier_intact(scene, piece):
    monde, auteur, *_ = scene
    reponse = telecharger(monde, auteur, piece)
    assert reponse.status_code == 200
    assert octets(reponse) == CONTENU
    assert reponse["Content-Disposition"].startswith("attachment;")
    assert "rapport.txt" in reponse["Content-Disposition"]
    assert reponse["X-Content-Type-Options"] == "nosniff"
    assert reponse["Cache-Control"] == "no-store"


def test_le_telechargement_est_journalise(scene, piece):
    monde, auteur, *_ = scene
    telecharger(monde, auteur, piece)
    assert JournalAcces.objects.filter(
        action="telecharger", type_objet="piece_jointe", objet_id=piece,
        resultat="autorisé").count() == 1


def test_les_pieces_d_un_brouillon_restent_privees(scene, piece):
    monde, _, chef, *_ = scene
    assert telecharger(monde, chef, piece).status_code == 403
    refus = JournalAcces.objects.get(action="telecharger", resultat="refusé")
    assert refus.contexte["regle"] == "aucun_acces"


def test_apres_soumission_les_autres_acces_telechargent(scene, piece):
    monde, _, chef, _, renseignement, _ = scene
    renseignement.statut = "soumis"
    renseignement.save(update_fields=["statut"])
    assert octets(telecharger(monde, chef, piece)) == CONTENU


def test_dossier_non_affecte_refuse(scene, piece):
    monde, _, _, _, renseignement, _ = scene
    renseignement.statut = "soumis"
    renseignement.save(update_fields=["statut"])
    intrus = monde.utilisateur("intrus")
    assert telecharger(monde, intrus, piece).status_code == 403


def test_piece_plus_classifiee_que_l_habilitation(scene):
    monde, auteur, _, dossier, renseignement, source = scene
    haut = monde.utilisateur("haut", niveau=4)
    monde.affecter(haut, dossier)
    piece_id = envoyer(monde, auteur, renseignement, source, niveau=2).json()["id"]
    renseignement.statut = "soumis"
    renseignement.save(update_fields=["statut"])
    bas = monde.utilisateur("bas", niveau=1)
    monde.affecter(bas, dossier)
    assert telecharger(monde, bas, piece_id).status_code == 403
    assert telecharger(monde, haut, piece_id).status_code == 200


def test_piece_inexistante_meme_refus(scene):
    monde, auteur, *_ = scene
    assert telecharger(monde, auteur, 99999).status_code == 403


def test_une_empreinte_alteree_est_journalisee(scene, piece, s3):
    monde, auteur, *_ = scene
    (cle,) = s3.objets
    s3.objets[cle]["donnees"] = b"contenu falsifie par quelqu'un"
    reponse = telecharger(monde, auteur, piece)
    assert reponse.status_code == 503
    assert JournalAcces.objects.filter(
        action="telecharger", resultat="refusé", contexte__regle="empreinte_differente",
        objet_id=piece).exists()


def test_panne_du_stockage_au_telechargement(scene, piece, s3):
    monde, auteur, *_ = scene
    s3.objets.clear()  # get_object lève KeyError : on simule une erreur client
    def panne(**_):
        raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "x"}}, "GetObject")
    s3.get_object = panne
    assert telecharger(monde, auteur, piece).status_code == 503


# --- Détail du renseignement ------------------------------------------------
def test_le_detail_liste_les_pieces_visibles(scene, piece):
    monde, auteur, _, _, renseignement, _ = scene
    corps = monde.client(auteur).get(f"/api/renseignements/{renseignement.id}/").json()
    pieces = corps["sources"][0]["pieces"]
    assert [p["id"] for p in pieces] == [piece]
    assert pieces[0]["empreinte"] == hashlib.sha256(CONTENU).hexdigest()


def test_le_detail_n_annonce_pas_une_piece_au_dessus_de_l_habilitation(scene):
    monde, auteur, _, dossier, renseignement, source = scene
    envoyer(monde, auteur, renseignement, source, niveau=2)
    renseignement.statut = "soumis"
    renseignement.save(update_fields=["statut"])
    bas = monde.utilisateur("bas", niveau=1)
    monde.affecter(bas, dossier)
    pieces = monde.client(bas).get(
        f"/api/renseignements/{renseignement.id}/").json()["sources"][0]["pieces"]
    assert pieces == []
from botocore.exceptions import ClientError
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.dossiers.stockage import client_s3


class Command(BaseCommand):
    help = "Crée le bucket des pièces avec Object Lock (WORM) et vérifie sa configuration."

    def handle(self, *args, **options):
        bucket = settings.S3_BUCKET
        s3 = client_s3()

        try:
            s3.create_bucket(Bucket=bucket, ObjectLockEnabledForBucket=True)
            self.stdout.write(f"Bucket '{bucket}' créé avec Object Lock.")
        except ClientError as erreur:
            code = erreur.response["Error"]["Code"]
            if code in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
                self.stdout.write(f"Bucket '{bucket}' déjà présent.")
            else:
                raise CommandError(f"Création impossible : {code} - {erreur}")
        except Exception as erreur:  # serveur injoignable, identifiants absents...
            raise CommandError(f"Connexion à {settings.S3_ENDPOINT_URL} impossible : {erreur}")

        try:
            config = s3.get_object_lock_configuration(Bucket=bucket)
            actif = config["ObjectLockConfiguration"]["ObjectLockEnabled"]
        except ClientError as erreur:
            raise CommandError(
                "Object Lock n'est pas activé sur ce bucket : il doit être créé "
                f"avec Object Lock dès le départ ({erreur})."
            )
        self.stdout.write(self.style.SUCCESS(f"Object Lock : {actif}"))
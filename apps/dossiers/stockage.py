"""Accès au stockage S3 / MinIO (pièces justificatives, verrouillage WORM)."""
import boto3
from django.conf import settings


def client_s3():
    return boto3.client(
        "s3",
        endpoint_url=settings.S3_ENDPOINT_URL,
        aws_access_key_id=settings.S3_ACCESS_KEY,
        aws_secret_access_key=settings.S3_SECRET_KEY,
        region_name="us-east-1",  # valeur imposée par boto3, sans effet sur MinIO
    )
"""Confidential document storage; never uses the default/public backend."""
import io
import re
from urllib.parse import urlsplit

import boto3
import requests
from botocore.config import Config
from botocore.exceptions import ClientError
from django.conf import settings
from django.core.files.base import File
from django.core.files.storage import Storage
from django.utils.deconstruct import deconstructible

from .validators import MAX_DOCUMENT_SIZE

PRIVATE_PREFIX = 'private-documents/'
CACHE_CONTROL = 'private, no-store'


class PrivateStorageError(IOError):
    """Safe error message without credentials, URLs or object names."""


def is_private_key(name):
    return bool(re.fullmatch(r'private-documents/(?:[0-9a-f]{32}|migrated/[0-9]+/[0-9a-f]{64})', str(name)))


def r2_client(endpoint, access_key, secret_key):
    # Never use ambient AWS credentials or an arbitrary signing endpoint.
    try:
        parsed = urlsplit(endpoint)
        valid = (parsed.scheme == 'https'
                 and re.fullmatch(r'[0-9a-f]{32}\.r2\.cloudflarestorage\.com', parsed.netloc)
                 and parsed.path in ('', '/') and not parsed.query and not parsed.fragment)
    except ValueError:
        valid = False
    if not valid or not access_key or not secret_key:
        raise PrivateStorageError('Private storage is not configured.')
    return boto3.client(
        's3', endpoint_url=endpoint.rstrip('/'), aws_access_key_id=access_key,
        aws_secret_access_key=secret_key, region_name='auto',
        config=Config(signature_version='s3v4', s3={'addressing_style': 'path'},
                      connect_timeout=5, read_timeout=30,
                      request_checksum_calculation='when_required',
                      response_checksum_validation='when_required'),
    )


def private_bucket():
    bucket = settings.R2_PRIVATE_BUCKET_NAME
    expected = getattr(settings, 'R2_EXPECTED_PRIVATE_BUCKET', '')
    if not bucket or (expected and bucket != expected) or bucket == settings.R2_BUCKET_NAME:
        raise PrivateStorageError('Private storage is not configured.')
    return bucket


def private_client():
    return r2_client(settings.R2_PRIVATE_ENDPOINT_URL, settings.R2_PRIVATE_ACCESS_KEY_ID,
                     settings.R2_PRIVATE_SECRET_ACCESS_KEY)


def require_private_key(name):
    if not is_private_key(name):
        raise PrivateStorageError('Document unavailable pending migration.')


def missing_object(exc):
    return isinstance(exc, ClientError) and str(exc.response.get('Error', {}).get('Code')) in (
        '404', 'NoSuchKey', 'NotFound',
    )


@deconstructible
class PrivateDocumentStorage(Storage):
    """No public URL, local fallback, or deduplication across documents."""

    def exists(self, name):
        require_private_key(name)
        try:
            private_client().head_object(Bucket=private_bucket(), Key=name)
            return True
        except ClientError as exc:
            if missing_object(exc):
                return False
            raise PrivateStorageError('Private storage unavailable.') from None
        except Exception:
            raise PrivateStorageError('Private storage unavailable.') from None

    def get_available_name(self, name, max_length=None):
        require_private_key(name)
        if max_length and len(name) > max_length:
            raise PrivateStorageError('Invalid private document key.')
        return name  # The conditional PUT, not a HEAD check, prevents overwrites.

    def _save(self, name, content):
        require_private_key(name)
        try:
            content.seek(0)
            data = content.read(MAX_DOCUMENT_SIZE + 1)
            if len(data) > MAX_DOCUMENT_SIZE:
                raise PrivateStorageError('Document too large.')
            private_client().put_object(
                Bucket=private_bucket(), Key=name, Body=data, ContentLength=len(data),
                ContentType=getattr(content, 'content_type', 'application/octet-stream'),
                CacheControl=CACHE_CONTROL, IfNoneMatch='*',
            )
        except Exception:
            raise PrivateStorageError('Private document upload failed.') from None
        return name

    def _open(self, name, mode='rb'):
        require_private_key(name)
        if mode != 'rb':
            raise PrivateStorageError('Unsupported document access.')
        # Signed GET stays server-side: authenticated API views relay the bytes.
        # This avoids cross-origin browser/CSP changes and leaking bearer URLs.
        try:
            url = private_client().generate_presigned_url(
                'get_object', Params={'Bucket': private_bucket(), 'Key': name},
                ExpiresIn=300, HttpMethod='GET',
            )
            with requests.get(url, stream=True, timeout=(5, 30), allow_redirects=False) as response:
                if response.status_code != 200:
                    raise PrivateStorageError('Document unavailable.')
                data = bytearray()
                for chunk in response.iter_content(64 * 1024):
                    data.extend(chunk)
                    if len(data) > MAX_DOCUMENT_SIZE:
                        raise PrivateStorageError('Document unavailable.')
            return File(io.BytesIO(data), name=name)
        except Exception:
            raise PrivateStorageError('Document unavailable.') from None

    def size(self, name):
        require_private_key(name)
        try:
            return private_client().head_object(Bucket=private_bucket(), Key=name)['ContentLength']
        except Exception:
            raise PrivateStorageError('Document unavailable.') from None

    def url(self, name):
        # Prevent accidentally publishing a signed URL via serializers/admin.
        raise PrivateStorageError('Documents must be accessed through the authenticated API.')

    def delete(self, name):
        require_private_key(name)
        try:
            private_client().delete_object(Bucket=private_bucket(), Key=name)
        except Exception:
            raise PrivateStorageError('Private document deletion failed.') from None

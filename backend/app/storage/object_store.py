import io
import threading

from minio import Minio

from app.core.config import get_settings

_client: Minio | None = None
_lock = threading.Lock()


def client() -> Minio:
    global _client
    with _lock:
        if _client is None:
            s = get_settings()
            _client = Minio(s.minio_endpoint, s.minio_access_key, s.minio_secret_key, secure=s.minio_secure)
        return _client


def ensure_bucket() -> None:
    s = get_settings()
    c = client()
    if not c.bucket_exists(s.minio_bucket):
        try:
            c.make_bucket(s.minio_bucket)
        except Exception:
            if not c.bucket_exists(s.minio_bucket):
                raise


def put_bytes(key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
    client().put_object(get_settings().minio_bucket, key, io.BytesIO(data), len(data), content_type=content_type)


def put_file(key: str, path: str, content_type: str = "application/pdf") -> None:
    client().fput_object(get_settings().minio_bucket, key, path, content_type=content_type)


def get_bytes(key: str) -> bytes:
    r = client().get_object(get_settings().minio_bucket, key)
    try:
        return r.read()
    finally:
        r.close()
        r.release_conn()


def download_to(key: str, path: str) -> None:
    client().fget_object(get_settings().minio_bucket, key, path)


def stat(key: str):
    return client().stat_object(get_settings().minio_bucket, key)


def open_range(key: str, offset: int = 0, length: int = 0):
    return client().get_object(get_settings().minio_bucket, key, offset=offset, length=length)


def exists(key: str) -> bool:
    try:
        stat(key)
        return True
    except Exception:
        return False


def delete_prefix(prefix: str) -> int:
    s = get_settings()
    c = client()
    n = 0
    for obj in c.list_objects(s.minio_bucket, prefix=prefix, recursive=True):
        c.remove_object(s.minio_bucket, obj.object_name)
        n += 1
    return n

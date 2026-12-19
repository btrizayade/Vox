import hashlib
import io
import re
import unicodedata
import warnings
from collections.abc import Mapping
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.supabase_client import get_supabase_client


CUSTOM_BUCKET_NAME = "custom-pictograms"
INSTITUTIONAL_BUCKET_NAME = "institutional-pictograms"
_ALLOWED_BUCKET_NAMES = frozenset(
    {CUSTOM_BUCKET_NAME, INSTITUTIONAL_BUCKET_NAME}
)
INSTITUTIONAL_STORAGE_PREFIX = "catalog"

# Backward-compatible name for existing imports.
BUCKET_NAME = CUSTOM_BUCKET_NAME

MAX_UPLOAD_SIZE = 5 * 1024 * 1024
MAX_OPTIMIZED_SIZE = 1 * 1024 * 1024
MAX_IMAGE_DIMENSION = 512

SIGNED_URL_EXPIRATION = 3600

ALLOWED_FORMATS = {"PNG", "JPEG", "WEBP"}

_CUSTOM_STORAGE_PATH_PATTERN = re.compile(
    r"^[1-9][0-9]*/[0-9a-f]{32}\.webp$"
)
_CUSTOM_LEGACY_DELETE_PATH_PATTERN = re.compile(
    r"^(?P<profile_id>[1-9][0-9]*)/(?P<filename>[^/]+\.webp)$"
)
_INSTITUTIONAL_KEY_PATTERN = re.compile(
    r"^[a-z0-9](?:[a-z0-9_-]{0,38}[a-z0-9])?"
    r"\.[a-z0-9](?:[a-z0-9_-]{0,38}[a-z0-9])?$"
)
_IMAGE_FILE_EXTENSIONS = {
    "avif",
    "gif",
    "jpeg",
    "jpg",
    "png",
    "svg",
    "webp",
}
@dataclass(frozen=True)
class ProcessedImage:
    content: bytes
    content_hash: str
    width: int
    height: int


def _validate_bucket_name(bucket_name: str) -> None:
    if (
        not isinstance(bucket_name, str)
        or bucket_name not in _ALLOWED_BUCKET_NAMES
    ):
        raise ValueError("Bucket do Storage não permitido para pictogramas.")


def build_institutional_storage_path(catalog_key: str) -> str:
    """Build ``catalog/{catalog_key}.webp`` for a validated catalog key.

    Keys contain exactly two lowercase alphanumeric segments, separated by
    one dot. Each segment may contain internal hyphens or underscores and is
    limited to 40 characters. Known image extensions are reserved.
    """

    if (
        not isinstance(catalog_key, str)
        or not _INSTITUTIONAL_KEY_PATTERN.fullmatch(catalog_key)
        or catalog_key.rsplit(".", maxsplit=1)[1] in _IMAGE_FILE_EXTENSIONS
    ):
        raise ValueError(
            "A chave do catálogo institucional contém caracteres inválidos."
        )

    return f"{INSTITUTIONAL_STORAGE_PREFIX}/{catalog_key}.webp"


def _validate_pictogram_storage_path(
    storage_path: str,
    bucket_name: str,
    expected_profile_id: int | None,
) -> None:
    """Validate canonical object keys before accessing Storage."""
    if (
        not isinstance(storage_path, str)
        or not storage_path
        or not storage_path.strip()
        or storage_path != storage_path.strip()
        or storage_path.startswith("/")
        or "\\" in storage_path
        or any(
            segment in {"", ".", ".."}
                for segment in storage_path.split("/")
            )
    ):
        raise ValueError("O caminho da imagem no Storage é inválido.")

    if bucket_name == INSTITUTIONAL_BUCKET_NAME:
        prefix = f"{INSTITUTIONAL_STORAGE_PREFIX}/"
        suffix = ".webp"
        if (
            not storage_path.startswith(prefix)
            or not storage_path.endswith(suffix)
        ):
            raise ValueError("O caminho institucional no Storage é inválido.")

        catalog_key = storage_path[len(prefix) : -len(suffix)]
        try:
            expected_path = build_institutional_storage_path(catalog_key)
        except ValueError as error:
            raise ValueError(
                "O caminho institucional no Storage é inválido."
            ) from error
        if storage_path != expected_path:
            raise ValueError("O caminho institucional no Storage é inválido.")
        return

    if bucket_name == CUSTOM_BUCKET_NAME:
        if not _CUSTOM_STORAGE_PATH_PATTERN.fullmatch(storage_path):
            raise ValueError("O caminho personalizado no Storage é inválido.")
        if (
            isinstance(expected_profile_id, bool)
            or not isinstance(expected_profile_id, int)
            or expected_profile_id <= 0
        ):
            raise ValueError(
                "profile_id esperado é obrigatório para imagens personalizadas."
            )
        path_profile_id = storage_path.split("/", maxsplit=1)[0]
        if path_profile_id != str(expected_profile_id):
            raise ValueError(
                "O caminho da imagem personalizada não pertence ao perfil."
            )
        return

    raise ValueError("O bucket informado não é válido para pictogramas.")


def validate_custom_pictogram_delete_path(
    storage_path: str,
    expected_profile_id: int,
) -> None:
    """Validate canonical or safe legacy custom paths before deletion."""
    if (
        isinstance(expected_profile_id, bool)
        or not isinstance(expected_profile_id, int)
        or expected_profile_id <= 0
    ):
        raise ValueError(
            "profile_id esperado é obrigatório para imagens personalizadas."
        )

    # Keep the canonical path policy identical to reads and uploads.
    try:
        _validate_pictogram_storage_path(
            storage_path,
            CUSTOM_BUCKET_NAME,
            expected_profile_id,
        )
        return
    except ValueError:
        pass

    if (
        not isinstance(storage_path, str)
        or not storage_path
        or storage_path != storage_path.strip()
        or storage_path.startswith("/")
        or "\\" in storage_path
        or any(
            unicodedata.category(character) == "Cc"
            for character in storage_path
        )
        or any(segment in {"", ".", ".."} for segment in storage_path.split("/"))
    ):
        raise ValueError("O caminho personalizado no Storage é inválido.")

    match = _CUSTOM_LEGACY_DELETE_PATH_PATTERN.fullmatch(storage_path)
    if match is None:
        raise ValueError("O caminho personalizado no Storage é inválido.")
    if match.group("profile_id") != str(expected_profile_id):
        raise ValueError(
            "O caminho da imagem personalizada não pertence ao perfil."
        )

    filename_stem = match.group("filename")[:-len(".webp")]
    if (
        not filename_stem
        or filename_stem.strip() != filename_stem
        or not filename_stem.strip(".")
    ):
        raise ValueError("O caminho personalizado no Storage é inválido.")


def process_pictogram_image(
    file_content: bytes,
) -> ProcessedImage:
    """Valida, otimiza e calcula o hash da imagem."""

    if not file_content:
        raise ValueError("O arquivo enviado esta vazio.")

    if len(file_content) > MAX_UPLOAD_SIZE:
        raise ValueError("O arquivo deve ter no maximo 5 MB.")

    content_hash = hashlib.sha256(file_content).hexdigest()

    try:
        with warnings.catch_warnings():
            warnings.simplefilter(
                "error",
                Image.DecompressionBombWarning,
            )

            image = Image.open(io.BytesIO(file_content))

            if image.format not in ALLOWED_FORMATS:
                raise ValueError(
                    "Formato invalido. Envie PNG, JPEG ou WebP."
                )

            if getattr(image, "n_frames", 1) > 1:
                raise ValueError(
                    "Imagens animadas nao sao aceitas."
                )

            image.verify()

            image = Image.open(io.BytesIO(file_content))
            image = ImageOps.exif_transpose(image)

            has_transparency = (
                "A" in image.getbands()
                or "transparency" in image.info
            )

            image = image.convert(
                "RGBA" if has_transparency else "RGB"
            )

            image.thumbnail(
                (MAX_IMAGE_DIMENSION, MAX_IMAGE_DIMENSION),
                Image.Resampling.LANCZOS,
            )

    except (
        UnidentifiedImageError,
        OSError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as error:
        raise ValueError(
            "Nao foi possivel processar a imagem enviada."
        ) from error

    width, height = image.size

    # Reduz a qualidade e, se necessario, as dimensoes
    # para respeitar o limite de armazenamento.
    while True:
        for quality in (88, 82, 76, 70, 64, 58):
            output = io.BytesIO()

            image.save(
                output,
                format="WEBP",
                quality=quality,
                method=6,
            )

            optimized_content = output.getvalue()

            if len(optimized_content) <= MAX_OPTIMIZED_SIZE:
                return ProcessedImage(
                    content=optimized_content,
                    content_hash=content_hash,
                    width=width,
                    height=height,
                )

        if max(image.size) <= 128:
            raise ValueError(
                "Nao foi possivel otimizar a imagem para o limite permitido."
            )

        new_size = (
            max(1, int(image.width * 0.85)),
            max(1, int(image.height * 0.85)),
        )

        image = image.resize(
            new_size,
            Image.Resampling.LANCZOS,
        )

        width, height = image.size


def upload_pictogram_image(
    storage_path: str,
    content: bytes,
    bucket_name: str = CUSTOM_BUCKET_NAME,
    *,
    expected_profile_id: int | None = None,
) -> None:
    """Upload WebP and let Supabase client exceptions propagate unchanged."""

    _validate_bucket_name(bucket_name)
    _validate_pictogram_storage_path(
        storage_path,
        bucket_name,
        expected_profile_id,
    )
    client = get_supabase_client()

    client.storage.from_(bucket_name).upload(
        path=storage_path,
        file=content,
        file_options={
            "content-type": "image/webp",
            "cache-control": "3600",
            "upsert": "false",
        },
    )


def create_pictogram_signed_url(
    storage_path: str,
    bucket_name: str = CUSTOM_BUCKET_NAME,
    *,
    expected_profile_id: int | None = None,
) -> str:
    """Create a signed URL and reject invalid replies.

    Exceptions raised by the Supabase client are intentionally propagated.
    """

    _validate_bucket_name(bucket_name)
    _validate_pictogram_storage_path(
        storage_path,
        bucket_name,
        expected_profile_id,
    )
    client = get_supabase_client()

    response = client.storage.from_(bucket_name).create_signed_url(
        path=storage_path,
        expires_in=SIGNED_URL_EXPIRATION,
    )

    if not isinstance(response, Mapping):
        raise RuntimeError(
            "A resposta do Storage para a URL assinada é inválida."
        )

    signed_url = response.get("signedURL") or response.get("signedUrl")

    if not isinstance(signed_url, str) or not signed_url.strip():
        raise RuntimeError(
            "A resposta do Storage não contém uma URL assinada válida."
        )

    return signed_url.strip()


def resolve_pictogram_image(
    *,
    image_url: str | None,
    storage_path: str | None,
    bucket_name: str | None = None,
    expected_profile_id: int | None = None,
) -> str:
    """Resolve an external image URL or a validated Storage path."""
    if storage_path is not None:
        if not isinstance(storage_path, str) or not storage_path.strip():
            raise ValueError("O caminho da imagem no Storage é inválido.")
        if not bucket_name:
            raise ValueError(
                "bucket_name é obrigatório para imagens no Storage."
            )
        _validate_bucket_name(bucket_name)
        _validate_pictogram_storage_path(
            storage_path,
            bucket_name,
            expected_profile_id,
        )
        return create_pictogram_signed_url(
            storage_path,
            bucket_name=bucket_name,
            expected_profile_id=expected_profile_id,
        )

    if not isinstance(image_url, str) or not image_url.strip():
        raise ValueError("O pictograma não possui uma fonte de imagem válida.")

    from ipaddress import ip_address
    from urllib.parse import urlsplit

    external_url = image_url.strip()
    try:
        parsed_url = urlsplit(external_url)
        hostname = parsed_url.hostname
        parsed_url.port  # Parse the port to reject malformed values.
    except ValueError as error:
        raise ValueError("A URL externa do pictograma é inválida.") from error

    if (
        parsed_url.scheme.lower() not in {"http", "https"}
        or not parsed_url.netloc
        or not hostname
    ):
        raise ValueError("A URL externa do pictograma é inválida.")

    try:
        ip_address(hostname)
    except ValueError:
        dns_hostname = hostname[:-1] if hostname.endswith(".") else hostname
        labels = dns_hostname.split(".")
        if not dns_hostname or len(dns_hostname) > 253:
            raise ValueError("A URL externa do pictograma é inválida.")

        for label in labels:
            try:
                ascii_label = label.encode("idna").decode("ascii")
            except UnicodeError as error:
                raise ValueError(
                    "A URL externa do pictograma é inválida."
                ) from error

            if (
                not ascii_label
                or len(ascii_label.encode("ascii")) > 63
                or ascii_label.startswith("-")
                or ascii_label.endswith("-")
                or not all(
                    character in "abcdefghijklmnopqrstuvwxyz0123456789-"
                    for character in ascii_label
                )
            ):
                raise ValueError("A URL externa do pictograma é inválida.")

    return external_url


def delete_pictogram_image(
    storage_path: str,
    bucket_name: str = CUSTOM_BUCKET_NAME,
    *,
    expected_profile_id: int | None = None,
) -> None:
    """Delete from the selected bucket; propagate Supabase errors unchanged."""

    _validate_bucket_name(bucket_name)
    if bucket_name == CUSTOM_BUCKET_NAME:
        validate_custom_pictogram_delete_path(
            storage_path,
            expected_profile_id,
        )
    else:
        _validate_pictogram_storage_path(
            storage_path,
            bucket_name,
            expected_profile_id,
        )
    client = get_supabase_client()

    client.storage.from_(bucket_name).remove(
        [storage_path]
    )


def delete_custom_pictogram_image(
    storage_path: str,
    expected_profile_id: int,
) -> None:
    """Delete only from the custom bucket; propagate Supabase errors."""

    delete_pictogram_image(
        storage_path,
        bucket_name=CUSTOM_BUCKET_NAME,
        expected_profile_id=expected_profile_id,
    )

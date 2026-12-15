"""Private, normalized image storage. No storage URL is ever returned."""
import io
import uuid
import warnings

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.utils.translation import gettext as _
from PIL import Image, ImageOps, UnidentifiedImageError


def storage():
    return FileSystemStorage(location=settings.ADVERTISEMENT_PRIVATE_ROOT,
                             file_permissions_mode=0o600, directory_permissions_mode=0o700)


def normalize_image(upload):
    limit = settings.ADVERTISEMENT_IMAGE_MAX_BYTES
    if upload.size > limit:
        raise ValidationError(_("Choose a picture no larger than 5 MB."))
    data = upload.read(limit + 1)
    if len(data) > limit:
        raise ValidationError(_("Choose a picture no larger than 5 MB."))
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                if image.format not in {"JPEG", "PNG", "WEBP"} or getattr(image, "n_frames", 1) != 1:
                    raise ValueError()
                width, height = image.size
                if min(width, height) < 64 or max(width, height) > 4096 or width * height > 12_000_000:
                    raise ValueError()
                image.verify()
            with Image.open(io.BytesIO(data)) as image:
                image.load()
                normalized = ImageOps.exif_transpose(image).convert("RGB")
                # A fresh image drops EXIF, text chunks, profiles and all original bytes.
                clean = Image.new("RGB", normalized.size)
                clean.paste(normalized)
                output = io.BytesIO()
                clean.save(output, format="JPEG", quality=90, optimize=True)
                return output.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError,
            Image.DecompressionBombWarning, Image.DecompressionBombError):
        raise ValidationError(_("Choose a valid JPEG, PNG or WebP picture, 64 to 4096 pixels per side and at most 12 megapixels.")) from None


def save_image(data):
    return storage().save(uuid.uuid4().hex + ".jpg", ContentFile(data))


def delete_unreferenced(key):
    from .models import Advertisement
    if key and not Advertisement.objects.filter(image_key=key).exists():
        storage().delete(key)

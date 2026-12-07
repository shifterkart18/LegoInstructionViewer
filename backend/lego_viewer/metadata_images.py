from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image

from .content import atomic_replace


LOGGER = logging.getLogger("lego_viewer.metadata_images")
ALLOWED_HOSTS = {
    "archive.org",
    "cdn.rebrickable.com",
    "images.brickset.com",
    "www.lego.com",
}
MAX_IMAGE_BYTES = 12 * 1024 * 1024
USER_AGENT = "LEGO-Instruction-Viewer/2.0 image cache"


class MetadataImageCache:
    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def get(self, url: str) -> Path:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
            raise ValueError("Metadata image source is not allowed.")
        key = hashlib.sha256(url.encode("utf-8")).hexdigest()
        destination = self.cache_dir / f"{key}.webp"
        if destination.is_file():
            return destination

        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f"{key}.",
            suffix=".part",
            dir=self.cache_dir,
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                final_host = urlparse(response.geturl()).hostname or ""
                if (
                    final_host not in ALLOWED_HOSTS
                    and not final_host.endswith(".archive.org")
                ):
                    raise ValueError("Metadata image redirect is not allowed.")
                content_type = response.headers.get_content_type()
                if not content_type.startswith("image/"):
                    raise ValueError("Metadata image response is not an image.")
                declared_size = response.headers.get("Content-Length")
                if declared_size and int(declared_size) > MAX_IMAGE_BYTES:
                    raise ValueError("Metadata image exceeds the cache size limit.")
                written = 0
                with temporary.open("wb") as handle:
                    while True:
                        chunk = response.read(128 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > MAX_IMAGE_BYTES:
                            raise ValueError(
                                "Metadata image exceeds the cache size limit."
                            )
                        handle.write(chunk)
            Image.MAX_IMAGE_PIXELS = 80_000_000
            descriptor, converted_name = tempfile.mkstemp(
                prefix=f"{key}.",
                suffix=".webp.tmp",
                dir=self.cache_dir,
            )
            os.close(descriptor)
            converted = Path(converted_name)
            try:
                with Image.open(temporary) as image:
                    image = image.convert(
                        "RGBA"
                        if image.mode in {"RGBA", "LA"}
                        or "transparency" in image.info
                        else "RGB"
                    )
                    image.save(
                        converted,
                        format="WEBP",
                        lossless=image.mode == "RGBA",
                        quality=85,
                        method=6,
                    )
                with Image.open(converted) as image:
                    image.verify()
                atomic_replace(converted, destination)
            except Exception:
                converted.unlink(missing_ok=True)
                raise
            temporary.unlink(missing_ok=True)
            LOGGER.info(
                "metadata image cached host=%s bytes=%d",
                parsed.hostname,
                written,
            )
            return destination
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

"""Render a bounded image of the first PDF page in a separate process."""

import subprocess
import sys
from contextlib import closing
from io import BytesIO

_MAX_EDGE = 320


def render(pdf: bytes) -> bytes:
    return subprocess.run(
        [sys.executable, "-m", "dinext_dms.thumbnails"],
        input=pdf,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=10,
    ).stdout


def _first_page_png(content: bytes) -> bytes:
    from pypdfium2 import PdfDocument

    with PdfDocument(content) as pdf, closing(pdf[0]) as page:
        scale = _MAX_EDGE / max(page.get_size())
        with closing(page.render(scale=scale, fill_color=(255, 255, 255, 255))) as bitmap:
            image = BytesIO()
            bitmap.to_pil().save(image, format="PNG")
            return image.getvalue()


if __name__ == "__main__":
    import resource

    memory_limit = 512 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory_limit, memory_limit))
    sys.stdout.buffer.write(_first_page_png(sys.stdin.buffer.read()))

"""在独立的有界进程中将已核验 PDF 的第一页栅格化，只输出不带附件的 JPEG。"""

from io import BytesIO
import math
import sys

if __name__ == "__main__":
    if sys.platform.startswith("linux"):
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2,) * 2)
        resource.setrlimit(resource.RLIMIT_CPU, (6, 6))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    import pymupdf
    from PIL import Image

    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    raw = sys.stdin.buffer.read(12 * 1024**2 + 1)
    if len(raw) > 12 * 1024**2 or not raw.startswith(b"%PDF-"):
        raise SystemExit(1)
    with pymupdf.open(stream=raw, filetype="pdf") as pdf:
        if pdf.needs_pass or not 1 <= pdf.page_count <= 2000:
            raise SystemExit(1)
        page = pdf[0]
        if not all(math.isfinite(side) and 1 <= side <= 14400 for side in (page.rect.width, page.rect.height)):
            raise SystemExit(1)
        scale = min(2, 1440 / max(page.rect.width, page.rect.height))
        image = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, annots=False)
        if image.width * image.height > 1500**2:
            raise SystemExit(1)
        output = BytesIO()
        Image.frombytes("RGB", (image.width, image.height), image.samples).save(output, "JPEG", quality=82)
        sys.stdout.buffer.write(output.getvalue())

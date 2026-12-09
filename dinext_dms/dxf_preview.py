"""Render self-contained DXF drawings in a bounded, headless subprocess."""

import os
import subprocess
import sys
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

_MAX_RENDER_MEMORY = 1024 * 1024 * 1024


def convert(content: bytes) -> bytes:
    from dinext_dms.storage import MAX_PREVIEW_SIZE

    with TemporaryDirectory(prefix="dinext-dms-dxf-") as directory:
        path = Path(directory)
        source, target = path / "drawing.dxf", path / "preview.pdf"
        source.write_bytes(content.removeprefix(b"\xef\xbb\xbf"))
        subprocess.run(
            [sys.executable, __file__, str(source), str(target), str(MAX_PREVIEW_SIZE)],
            check=True,
            capture_output=True,
            env={
                **os.environ, "MPLBACKEND": "Agg", "MPLCONFIGDIR": directory,
                "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
            },
            timeout=180,
        )
        if not 0 < target.stat().st_size <= MAX_PREVIEW_SIZE:
            raise ValueError("DXF preview is empty or exceeds the PDF size limit")
        return target.read_bytes()


def _paper_bounds(layout):
    lower, upper = layout.get_paper_limits()
    width, height = upper.x - lower.x, upper.y - lower.y
    if all(isfinite(value) for value in (*lower, *upper)) and 0 < width <= 10000 and 0 < height <= 10000:
        return lower, upper
    return None


def _render_page(drawing, layout):
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.config import BackgroundPolicy, Configuration, ImagePolicy
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
    from ezdxf.tools.clipping_portal import ClippingRect
    from matplotlib.figure import Figure

    figure = Figure(figsize=(297 / 25.4, 210 / 25.4))
    axes = figure.add_axes((0.04, 0.04, 0.92, 0.92) if layout.is_modelspace else (0, 0, 1, 1))
    axes.set_aspect("equal")
    axes.set_axis_off()
    renderer = MatplotlibBackend(axes, adjust_figure=False)
    settings = Configuration(background_policy=BackgroundPolicy.WHITE, image_policy=ImagePolicy.IGNORE)
    frontend = Frontend(RenderContext(drawing, export_mode=True), renderer, settings)
    bounds = None if layout.is_modelspace else _paper_bounds(layout)
    if bounds:
        frontend.pipeline.push_clipping_shape(ClippingRect(bounds), None)
    frontend.draw_layout(layout)
    if not axes.has_data():
        return None
    if bounds:
        lower, upper = bounds
        unit_factor = 1 if layout.dxf.plot_paper_units == 0 else 1 / 25.4
        figure.set_size_inches((upper.x - lower.x) * unit_factor, (upper.y - lower.y) * unit_factor)
        axes.set_xlim(lower.x, upper.x)
        axes.set_ylim(lower.y, upper.y)
    return figure


def _rotate_pages(path, rotations):
    if not any(rotations):
        return
    import pypdfium2

    output = Path(path).with_suffix(".rotated.pdf")
    with pypdfium2.PdfDocument(path) as pdf:
        for index, angle in enumerate(rotations):
            if angle:
                page = pdf[index]
                try:
                    page.set_rotation(angle)
                finally:
                    page.close()
        pdf.save(output)
    output.replace(path)


def _draw(source, target):
    import ezdxf
    from matplotlib.backends.backend_pdf import PdfPages

    drawing = ezdxf.readfile(source)
    if drawing.audit().has_errors:
        raise ValueError("Invalid DXF drawing")
    if any(block.block.is_xref or block.block.is_xref_overlay for block in drawing.blocks):
        raise ValueError("DXF drawing depends on external references")
    if any(entity.dxftype() in {"IMAGE", "PDFUNDERLAY", "DWFUNDERLAY", "DGNUNDERLAY"}
           for entity in drawing.entitydb.values()):
        raise ValueError("DXF drawing depends on an external image or underlay")

    rotations = []
    with PdfPages(target) as pages:
        for name in drawing.layout_names_in_taborder():
            layout = drawing.layout(name)
            if not layout.is_modelspace and (figure := _render_page(drawing, layout)):
                pages.savefig(figure)
                # DXF counts counterclockwise quarter turns, PDF counts clockwise degrees.
                rotations.append((-layout.dxf.plot_rotation * 90) % 360)
        if not rotations:
            figure = _render_page(drawing, drawing.modelspace())
            if figure is None:
                raise ValueError("DXF drawing has no printable geometry")
            pages.savefig(figure)
    _rotate_pages(target, rotations)


if __name__ == "__main__":
    import resource

    source, target, output_limit = sys.argv[1:]
    for resource_type, limit in (
        (resource.RLIMIT_AS, _MAX_RENDER_MEMORY),
        (resource.RLIMIT_FSIZE, int(output_limit)),
    ):
        soft, hard = resource.getrlimit(resource_type)
        ceiling = min(value for value in (limit, soft, hard) if value != resource.RLIM_INFINITY)
        resource.setrlimit(resource_type, (ceiling, ceiling))
    _draw(source, target)

"""Render self-contained DXF drawings in a bounded, headless subprocess."""

import os
import subprocess
import sys
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

def convert(content: bytes) -> bytes:
    from dinext_dms.storage import MAX_PREVIEW_SIZE

    with TemporaryDirectory(prefix="dinext-dms-dxf-") as directory:
        path = Path(directory)
        source, target = path / "drawing.dxf", path / "preview.pdf"
        source.write_bytes(content)
        subprocess.run(
            [sys.executable, __file__, str(source), str(target)],
            check=True,
            capture_output=True,
            env={**os.environ, "MPLBACKEND": "Agg", "MPLCONFIGDIR": directory},
            timeout=180,
        )
        if not 0 < target.stat().st_size <= MAX_PREVIEW_SIZE:
            raise ValueError("DXF preview is empty or exceeds the PDF size limit")
        return target.read_bytes()


def _sheets(drawing):
    for name in drawing.layout_names_in_taborder():
        layout = drawing.layout(name)
        if layout.is_modelspace:
            continue
        if any(entity.dxftype() != "VIEWPORT" or (entity.dxf.id > 1 and entity.dxf.status > 0)
               for entity in layout):
            yield layout


def _paper_bounds(layout):
    lower, upper = layout.get_paper_limits()
    width, height = upper.x - lower.x, upper.y - lower.y
    if all(isfinite(value) for value in (*lower, *upper)) and 0 < width <= 10000 and 0 < height <= 10000:
        return lower, upper
    return None


def _draw(source, target):
    import ezdxf
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.config import BackgroundPolicy, Configuration, ImagePolicy
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
    from matplotlib.backends.backend_pdf import PdfPages
    from matplotlib.figure import Figure

    drawing = ezdxf.readfile(source)
    if drawing.audit().has_errors:
        raise ValueError("Invalid DXF drawing")
    if any(block.block.is_xref or block.block.is_xref_overlay for block in drawing.blocks):
        raise ValueError("DXF drawing depends on external references")
    if any(entity.dxftype() in {"IMAGE", "PDFUNDERLAY", "DWFUNDERLAY", "DGNUNDERLAY"}
           for entity in drawing.entitydb.values()):
        raise ValueError("DXF drawing depends on an external image or underlay")

    model = drawing.modelspace()
    layouts = list(_sheets(drawing)) or [model]
    if layouts == [model] and not len(model):
        raise ValueError("DXF drawing has no printable geometry")
    settings = Configuration(background_policy=BackgroundPolicy.WHITE, image_policy=ImagePolicy.IGNORE)
    with PdfPages(target) as pages:
        for layout in layouts:
            figure = Figure(figsize=(297 / 25.4, 210 / 25.4))
            axes = figure.add_axes((0, 0, 1, 1) if not layout.is_modelspace else (0.04, 0.04, 0.92, 0.92))
            axes.set_aspect("equal")
            axes.set_axis_off()
            backend = MatplotlibBackend(axes, adjust_figure=False)
            Frontend(RenderContext(drawing), backend, settings).draw_layout(layout, finalize=True)
            if not layout.is_modelspace and (bounds := _paper_bounds(layout)):
                lower, upper = bounds
                unit_factor = 1 if layout.dxf.plot_paper_units == 0 else 1 / 25.4
                figure.set_size_inches((upper.x - lower.x) * unit_factor, (upper.y - lower.y) * unit_factor)
                axes.set_xlim(lower.x, upper.x)
                axes.set_ylim(lower.y, upper.y)
            pages.savefig(figure)


if __name__ == "__main__":
    _draw(*sys.argv[1:])

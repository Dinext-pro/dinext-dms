"""Self-contained drawings and models for the preview acceptance tests."""

import json
import struct
from io import BytesIO, StringIO

import ezdxf


def drawing_dxf(*, sheets=True, binary=False):
    drawing = ezdxf.new("R2010")
    model = drawing.modelspace()
    model.add_lwpolyline([(0, 0), (126, 0), (126, 68), (0, 68)], close=True)
    for x in (14, 112):
        for y in (14, 54):
            model.add_circle((x, y), 5)
    model.add_lwpolyline([(30, 24), (96, 24), (96, 44), (30, 44)], close=True)

    if sheets:
        for name, size, subtitle in (
            ("01 Plan", (297, 210), "Mounting plate / plan"),
            ("02 Details", (210, 297), "Mounting plate / hole detail"),
        ):
            layout = drawing.layouts.new(name)
            width, height = size
            layout.page_setup(size=size, margins=(0, 0, 0, 0))
            layout.add_lwpolyline([(12, 12), (width - 12, 12), (width - 12, height - 12), (12, height - 12)],
                                  close=True)
            layout.add_text("DINEXT   DMS", dxfattribs={"insert": (22, height - 34), "height": 7, "color": 5})
            layout.add_text(subtitle, dxfattribs={"insert": (22, height - 48), "height": 5})
            layout.add_text(name, dxfattribs={"insert": (22, 22), "height": 5})
            if name.startswith("01"):
                layout.add_viewport(
                    center=(width / 2, height / 2), size=(190, 100), view_center_point=(63, 34),
                    view_height=86, status=2, dxfattribs={"color": 8},
                )
            else:
                center = (width / 2, height / 2)
                layout.add_circle(center, 38, dxfattribs={"color": 5})
                layout.add_circle(center, 20)
                x, y = center
                layout.add_line((x - 58, y), (x + 58, y), dxfattribs={"color": 8})
                layout.add_line((x, y - 58), (x, y + 58), dxfattribs={"color": 8})
                layout.add_text("DIA 10", dxfattribs={"insert": (x + 42, y + 14), "height": 5})

    return dxf_bytes(drawing, binary=binary)


def dxf_bytes(drawing, *, binary=False):
    if binary:
        output = BytesIO()
        drawing.write(output, fmt="bin")
        return output.getvalue()
    output = StringIO()
    drawing.write(output)
    return output.getvalue().encode(drawing.output_encoding)


def pack_glb(document, binary=b"", *, extra_chunks=()):
    payload = json.dumps(document, separators=(",", ":")).encode()
    payload += b" " * (-len(payload) % 4)
    binary += b"\0" * (-len(binary) % 4)
    chunks = struct.pack("<I4s", len(payload), b"JSON") + payload
    if binary:
        chunks += struct.pack("<I4s", len(binary), b"BIN\0") + binary
    for chunk_type, data in extra_chunks:
        data += b"\0" * (-len(data) % 4)
        chunks += struct.pack("<I4s", len(data), chunk_type) + data
    return struct.pack("<4sII", b"glTF", 2, 12 + len(chunks)) + chunks


def model_glb(*, working=False):
    # Three joined cuboids with a distinct taller part in the working revision.
    positions = []
    dimensions = [(0, 0, 0, 3.4, 0.3, 2.4), (-0.95, 0.65, 0, 0.55, 1.15, 1.7),
                  (0.9, 0.72, 0, 0.65, 1.95 if working else 1.35, 1.7)]
    faces = ((0, 2, 1, 3), (4, 5, 6, 7), (0, 1, 4, 5), (2, 6, 3, 7), (0, 4, 2, 6), (1, 3, 5, 7))
    for x, y, z, w, h, d in dimensions:
        corners = [(x + a * w / 2, y + b * h / 2, z + c * d / 2)
                   for c in (-1, 1) for b in (-1, 1) for a in (-1, 1)]
        for a, b, c, d in faces:
            positions.extend(corners[index] for index in (a, b, c, c, b, d))
    binary = b"".join(struct.pack("<3f", *vertex) for vertex in positions)
    axes = tuple(zip(*positions))
    document = {
        "asset": {"version": "2.0"},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "material": 0}]}],
        "materials": [{"doubleSided": True, "pbrMetallicRoughness": {
            "baseColorFactor": [0.88, 0.35, 0.09, 1] if working else [0.08, 0.52, 0.73, 1],
            "metallicFactor": 0.15, "roughnessFactor": 0.65,
        }}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": len(positions), "type": "VEC3",
                       "min": [min(axis) for axis in axes], "max": [max(axis) for axis in axes]}],
        "bufferViews": [{"buffer": 0, "byteLength": len(binary), "target": 34962}],
        "buffers": [{"byteLength": len(binary)}],
    }
    return pack_glb(document, binary)

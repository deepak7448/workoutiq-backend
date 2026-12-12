"""Small GLB files built in tests (the glTF 2.0 binary layout), good and crafted bad ones."""

import json
import struct
from typing import Any

JSON_CHUNK = 0x4E4F534A
BIN_CHUNK = 0x004E4942


def chunk(kind: int, data: bytes, pad: bytes = b" ") -> bytes:
    data += pad * (-len(data) % 4)
    return struct.pack("<II", len(data), kind) + data


def glb(document: dict[str, Any], binary: bytes | None = b"\0" * 8, extra_chunks: bytes = b"") -> bytes:
    """A GLB of `document` (and a BIN chunk), with a correct header length."""
    body = chunk(JSON_CHUNK, json.dumps(document).encode())
    if binary is not None:
        body += chunk(BIN_CHUNK, binary, b"\0")
    body += extra_chunks
    return b"glTF" + struct.pack("<II", 2, 12 + len(body)) + body


def accessor(view: int) -> dict[str, Any]:
    return {"bufferView": view, "componentType": 5126, "count": 1, "type": "SCALAR"}


def model_document(names: list[str], **extra: Any) -> dict[str, Any]:
    """Nodes named after `names`, each with its own mesh (how exporters name the scene's objects), and one
    bufferView, read by an accessor, holding the whole 8-byte BIN chunk."""
    return {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": 8}],
        "bufferViews": [{"buffer": 0, "byteLength": 8}],
        "accessors": [accessor(0)],
        "meshes": [{"primitives": []} for _ in names],
        "nodes": [{"name": name, "mesh": index} for index, name in enumerate(names)],
        **extra,
    }


def model_glb(names: list[str], **extra: Any) -> bytes:
    return glb(model_document(names, **extra))

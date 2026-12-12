"""3D model files (DECISIONS D-14, 2026-12-11; ARCHITECTURE §11a). A GLB can't be re-encoded like an image,
so it is parsed strictly instead and kept only if every check passes:

- the 12-byte header: magic "glTF", version 2, a declared length equal to the file's size (nothing after it);
- exactly a JSON chunk, then a BIN chunk, nothing else; lengths in bounds and 4-byte aligned;
- the JSON: at most 4 MB, at most 64 levels deep and 1 million values, an object with asset version "2.0";
  no repeated keys (parsers disagree on which one wins), no NaN or Infinity;
- no `uri` anywhere (no http, file or data URIs) and no images or textures (user decision 2026-12-11: the
  anatomy models are untextured, and an image is one more decoder to attack);
- extensions only from a short list of geometry and material ones that carry data, never code;
- no script or executable markers in any key or string, read after JSON decoding (so `\u003c` can't hide one);
- one buffer, the BIN chunk (at most 3 bytes of padding), and bufferViews inside it that leave no gap of 4
  bytes or more: nothing in BIN that the model doesn't use;
- at most MAX_MESHES meshes.

The mesh names are read the way the admin's parseGlbMeshNames and three.js name scene objects: each node
with a `mesh` gives its own name, else its mesh's name, else `node_<index>`.
"""

import json
import struct
from typing import Any

from app.core.messages import ErrorCode
from app.services.file_checks import FileRefused, has_marker, unreadable

MAGIC = b"glTF"
VERSION = 2
JSON_CHUNK = 0x4E4F534A
BIN_CHUNK = 0x004E4942
HEADER_BYTES = 12
CHUNK_HEADER_BYTES = 8
# Bounds on the JSON (a real anatomy model's is well under 1 MB).
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_DEPTH = 64
MAX_VALUES = 1_000_000
# A real anatomy model has a few hundred meshes. The draft's manifest is one INSERT of 6 values per mesh,
# which must stay under asyncpg's 32,767 parameters.
MAX_MESHES = 5000
# BIN and bufferViews are 4-byte aligned, so shorter gaps are padding.
MAX_GAP_BYTES = 3
MESH_NAME_MAX = 120  # anatomy_meshes.mesh_name
# Extensions that hold geometry or material data only.
ALLOWED_EXTENSIONS = frozenset(
    {
        "KHR_draco_mesh_compression",
        "KHR_mesh_quantization",
        "KHR_texture_transform",
        "EXT_meshopt_compression",
        # Blender's exporter writes these for ordinary materials.
        "KHR_materials_emissive_strength",
        "KHR_materials_ior",
        "KHR_materials_specular",
    }
)


def not_allowed() -> FileRefused:
    return FileRefused(ErrorCode.FILE_TYPE_NOT_ALLOWED)


def hidden() -> FileRefused:
    return FileRefused(ErrorCode.FILE_HAS_HIDDEN_CONTENT)


def chunks_of(data: bytes) -> tuple[bytes, int]:
    """The header and chunk layout; returns the JSON chunk's bytes and the BIN chunk's length."""
    if len(data) < HEADER_BYTES + CHUNK_HEADER_BYTES or data[:4] != MAGIC:
        raise not_allowed()
    version, declared = struct.unpack_from("<II", data, 4)
    if version != VERSION:
        raise not_allowed()
    if declared < len(data):
        raise hidden()  # bytes after the declared end
    if declared > len(data):
        raise unreadable()  # truncated
    chunks = []
    at = HEADER_BYTES
    while at < len(data):
        if len(data) - at < CHUNK_HEADER_BYTES:
            raise unreadable()
        length, kind = struct.unpack_from("<II", data, at)
        start = at + CHUNK_HEADER_BYTES
        if length % 4 or start + length > len(data):
            raise unreadable()
        chunks.append((kind, data[start : start + length]))
        at = start + length
    kinds = [kind for kind, _ in chunks]
    if kinds == [JSON_CHUNK]:
        raise unreadable()  # no BIN chunk: no geometry
    if kinds != [JSON_CHUNK, BIN_CHUNK]:
        raise hidden()  # another chunk, or chunks out of order
    return chunks[0][1], len(chunks[1][1])


def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    document = dict(pairs)
    if len(document) != len(pairs):
        raise ValueError("repeated key")
    return document


def no_constant(name: str) -> None:
    raise ValueError(name)  # NaN, Infinity, -Infinity


def parsed_json(chunk: bytes) -> dict[str, Any]:
    if len(chunk) > MAX_JSON_BYTES:
        raise FileRefused(ErrorCode.FILE_TOO_LARGE)
    try:
        # Padded with spaces to 4 bytes, which JSON allows.
        document = json.loads(
            chunk.decode("utf-8"), object_pairs_hook=unique_keys, parse_constant=no_constant
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise unreadable() from None
    if not isinstance(document, dict) or (document.get("asset") or {}).get("version") != "2.0":
        raise unreadable()
    if document.get("images") or document.get("textures"):
        raise not_allowed()
    check_tree(document)
    return document


def check_tree(document: dict[str, Any]) -> None:
    """Depth and size bounds, no `uri`, no extension outside the list (wherever it is used), no marker in
    any key or string."""
    declared = document.get("extensionsUsed", []), document.get("extensionsRequired", [])
    if not all(isinstance(names, list) for names in declared):
        raise unreadable()
    if not all(isinstance(name, str) and name in ALLOWED_EXTENSIONS for names in declared for name in names):
        raise not_allowed()
    stack: list[tuple[Any, int]] = [(document, 1)]
    values = 0
    strings: list[str] = []
    while stack:
        value, depth = stack.pop()
        values += 1
        if depth > MAX_DEPTH or values > MAX_VALUES:
            raise FileRefused(ErrorCode.FILE_TOO_LARGE)
        if isinstance(value, str):
            strings.append(value)
        elif isinstance(value, dict):
            if "uri" in value:
                raise not_allowed()
            extensions = value.get("extensions")
            if isinstance(extensions, dict) and not set(extensions) <= ALLOWED_EXTENSIONS:
                raise not_allowed()
            stack.extend((key, depth + 1) for key in value)
            stack.extend((child, depth + 1) for child in value.values())
        elif isinstance(value, list):
            stack.extend((child, depth + 1) for child in value)
    # One search over all of them (a newline between: no marker spans two strings).
    if has_marker("\n".join(strings).encode()):
        raise hidden()


def whole_number(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise unreadable()
    return value


def check_buffers(document: dict[str, Any], bin_length: int) -> None:
    """One buffer, the BIN chunk; its bufferViews inside it and covering it but for padding."""
    buffers, views = document.get("buffers"), document.get("bufferViews", [])
    if not isinstance(buffers, list) or len(buffers) != 1 or not isinstance(buffers[0], dict):
        raise unreadable()
    if not isinstance(views, list) or not all(isinstance(view, dict) for view in views):
        raise unreadable()
    buffer_length = whole_number(buffers[0].get("byteLength"))
    if not buffer_length <= bin_length <= buffer_length + MAX_GAP_BYTES:
        raise hidden()
    spans = []
    for view in views:
        start, length = whole_number(view.get("byteOffset", 0)), whole_number(view.get("byteLength"))
        if whole_number(view.get("buffer")) != 0 or length == 0 or start + length > buffer_length:
            raise unreadable()
        spans.append((start, start + length))
    covered = 0
    for start, end in sorted(spans):
        if start - covered > MAX_GAP_BYTES:
            raise hidden()  # bytes no bufferView reads
        covered = max(covered, end)
    if buffer_length - covered > MAX_GAP_BYTES:
        raise hidden()


def name_of(item: Any) -> str | None:
    name = item.get("name") if isinstance(item, dict) else None
    return name if isinstance(name, str) else None


def mesh_names(document: dict[str, Any]) -> list[str]:
    nodes, meshes = document.get("nodes", []), document.get("meshes", [])
    if not isinstance(nodes, list) or not isinstance(meshes, list):
        raise unreadable()
    names = []
    for index, node in enumerate(nodes):
        mesh = node.get("mesh") if isinstance(node, dict) else None
        if mesh is None:
            continue
        if not isinstance(mesh, int) or isinstance(mesh, bool) or not 0 <= mesh < len(meshes):
            raise unreadable()
        name = name_of(node) or name_of(meshes[mesh]) or f"node_{index}"
        if len(name) > MESH_NAME_MAX or not name.isprintable():
            raise unreadable()
        names.append(name)
    if len(names) > MAX_MESHES:
        raise FileRefused(ErrorCode.FILE_TOO_LARGE)
    return names


def glb_mesh_names(data: bytes) -> list[str]:
    """The file's mesh names, in file order (duplicates kept: the caller reports them). Raises FileRefused."""
    json_bytes, bin_length = chunks_of(data)
    document = parsed_json(json_bytes)
    check_buffers(document, bin_length)
    return mesh_names(document)

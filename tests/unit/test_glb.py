"""The strict GLB parse (services/glb.py; DECISIONS D-14, 2026-12-11): a file is kept only if every check
passes."""

import json
import struct

import pytest

from app.core.messages import ErrorCode
from app.services.file_checks import FileRefused
from app.services.glb import MAX_JSON_BYTES, MAX_MESHES, glb_mesh_names
from tests.glb_files import BIN_CHUNK, JSON_CHUNK, accessor, chunk, glb, model_document, model_glb

pytestmark = pytest.mark.unit

NAMES = ["biceps_long_head__l", "biceps_long_head__r", "Cube.003"]


def refused(data: bytes) -> ErrorCode:
    with pytest.raises(FileRefused) as caught:
        glb_mesh_names(data)
    return caught.value.reason


def test_a_good_file_gives_its_mesh_names_in_file_order() -> None:
    assert glb_mesh_names(model_glb(NAMES)) == NAMES


def test_names_come_from_the_node_then_its_mesh_then_its_index() -> None:
    document = model_document([])
    document["meshes"] = [{"name": "mesh_name"}, {}]
    document["nodes"] = [{"mesh": 0}, {"name": "camera"}, {"mesh": 1}]

    assert glb_mesh_names(glb(document)) == ["mesh_name", "node_2"]


def test_duplicate_names_are_kept_for_the_manifest_check_to_report() -> None:
    assert glb_mesh_names(model_glb(["a", "b", "a"])) == ["a", "b", "a"]


def test_a_file_without_a_bin_chunk_has_no_geometry() -> None:
    assert refused(glb(model_document(["a"]), binary=None)) == ErrorCode.FILE_UNREADABLE


def test_wrong_magic_or_version_is_not_a_glb() -> None:
    good = model_glb(NAMES)

    assert refused(b"GLTF" + good[4:]) == ErrorCode.FILE_TYPE_NOT_ALLOWED
    assert refused(good[:4] + struct.pack("<I", 1) + good[8:]) == ErrorCode.FILE_TYPE_NOT_ALLOWED
    assert refused(b"<script>alert(1)</script>" * 3) == ErrorCode.FILE_TYPE_NOT_ALLOWED


def test_the_declared_length_must_be_the_file_size() -> None:
    good = model_glb(NAMES)
    longer = good[:8] + struct.pack("<I", len(good) + 4) + good[12:]

    assert refused(longer) == ErrorCode.FILE_UNREADABLE  # truncated
    assert refused(good + b"PK\x03\x04 appended zip") == ErrorCode.FILE_HAS_HIDDEN_CONTENT


def test_trailing_bytes_counted_in_the_length_are_an_extra_chunk() -> None:
    good = model_glb(NAMES)
    padded = good + b"\0" * 8
    padded = padded[:8] + struct.pack("<I", len(padded)) + padded[12:]

    assert refused(padded) == ErrorCode.FILE_HAS_HIDDEN_CONTENT


def test_only_json_then_bin_chunks() -> None:
    document = model_document(NAMES)
    extra = chunk(0x12345678, b"hidden payload")

    assert refused(glb(document, extra_chunks=extra)) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert (
        refused(glb(document, extra_chunks=chunk(BIN_CHUNK, b"\0" * 4))) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    )
    bin_first = chunk(BIN_CHUNK, b"\0" * 4) + chunk(JSON_CHUNK, json.dumps(document).encode())
    swapped = b"glTF" + struct.pack("<II", 2, 12 + len(bin_first)) + bin_first
    assert refused(swapped) == ErrorCode.FILE_HAS_HIDDEN_CONTENT


def test_chunk_lengths_must_be_aligned_and_in_bounds() -> None:
    body = struct.pack("<II", 5, JSON_CHUNK) + b'{"a":1}'[:5] + b"\0\0\0"
    unaligned = b"glTF" + struct.pack("<II", 2, 12 + len(body)) + body
    good = model_glb(NAMES)
    too_long = good[:12] + struct.pack("<I", len(good)) + good[16:]

    assert refused(unaligned) == ErrorCode.FILE_UNREADABLE
    assert refused(too_long) == ErrorCode.FILE_UNREADABLE


@pytest.mark.parametrize(
    "uri",
    ["https://example.com/model.bin", "file:///etc/passwd", "data:application/octet-stream;base64,AAAA"],
)
def test_no_uri_anywhere(uri: str) -> None:
    in_buffer = model_document(NAMES, buffers=[{"byteLength": 8, "uri": uri}])
    in_image = model_document(NAMES, images=[{"uri": uri}])

    assert refused(glb(in_buffer)) == ErrorCode.FILE_TYPE_NOT_ALLOWED
    assert refused(glb(in_image)) == ErrorCode.FILE_TYPE_NOT_ALLOWED


def test_only_listed_extensions() -> None:
    allowed = model_document(NAMES, extensionsUsed=["KHR_draco_mesh_compression", "KHR_mesh_quantization"])
    declared = model_document(NAMES, extensionsUsed=["KHR_audio"])
    # Textures are refused, so their transform is too.
    texture_transform = model_document(NAMES, extensionsUsed=["KHR_texture_transform"])
    required = model_document(NAMES, extensionsRequired=["EXT_unknown"])
    undeclared = model_document(NAMES)
    undeclared["nodes"][0]["extensions"] = {"MSFT_lod": {}}

    assert glb_mesh_names(glb(allowed)) == NAMES
    assert refused(glb(declared)) == ErrorCode.FILE_TYPE_NOT_ALLOWED
    assert refused(glb(texture_transform)) == ErrorCode.FILE_TYPE_NOT_ALLOWED
    assert refused(glb(required)) == ErrorCode.FILE_TYPE_NOT_ALLOWED
    assert refused(glb(undeclared)) == ErrorCode.FILE_TYPE_NOT_ALLOWED


def test_json_size_and_depth_are_bounded() -> None:
    oversized = model_document(NAMES, extras={"padding": "x" * MAX_JSON_BYTES})
    nested: dict[str, object] = {}
    deep = nested
    for _ in range(100):
        deep["a"] = {}
        deep = deep["a"]  # type: ignore[assignment]

    assert refused(glb(oversized)) == ErrorCode.FILE_TOO_LARGE
    assert refused(glb(model_document(NAMES, extras=nested))) == ErrorCode.FILE_TOO_LARGE


def with_json(text: bytes) -> bytes:
    """A GLB whose JSON chunk is `text` as written (and the usual 8-byte BIN chunk)."""
    body = chunk(JSON_CHUNK, text) + chunk(BIN_CHUNK, b"\0" * 8, b"\0")
    return b"glTF" + struct.pack("<II", 2, 12 + len(body)) + body


def test_broken_json_or_no_asset_version_is_unreadable() -> None:
    assert refused(with_json(b"{not json")) == ErrorCode.FILE_UNREADABLE
    assert refused(glb({"nodes": []})) == ErrorCode.FILE_UNREADABLE


def test_repeated_keys_and_nan_are_unreadable() -> None:
    """Parsers disagree on which repeated key wins, so the check and a viewer could read different files."""
    good = json.dumps(model_document(NAMES))
    # Read last-wins, the unknown extension disappears; a viewer that reads first-wins would run it.
    repeated = good.replace('"asset": {', '"asset": {"extensions": {"EXT_evil": {}}, "extensions": {}, ', 1)
    nan = good.replace('"asset": {', '"asset": {"extras": NaN, ', 1)
    infinity = good.replace('"asset": {', '"asset": {"extras": -Infinity, ', 1)

    assert glb_mesh_names(with_json(good.encode())) == NAMES
    assert refused(with_json(repeated.encode())) == ErrorCode.FILE_UNREADABLE
    assert refused(with_json(nan.encode())) == ErrorCode.FILE_UNREADABLE
    assert refused(with_json(infinity.encode())) == ErrorCode.FILE_UNREADABLE


def test_markers_in_any_key_or_string_are_refused_after_decoding() -> None:
    escaped = json.dumps(model_document(NAMES, extras={"note": "<?php system($_GET[c]); ?>"}))
    escaped = escaped.replace("<", "\\u003c")
    escaped_key = json.dumps(model_document(NAMES, extras={"<script>": 1})).replace("<", "\\u003C")

    assert b"<" not in escaped.encode() + escaped_key.encode()  # nothing to find in the raw bytes
    assert refused(with_json(escaped.encode())) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert refused(with_json(escaped_key.encode())) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert refused(model_glb(["<script>alert(1)</script>"])) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert refused(model_glb(NAMES, extras={"x": "PK\x03\x04"})) == ErrorCode.FILE_HAS_HIDDEN_CONTENT


def test_images_and_textures_are_refused() -> None:
    """User decision 2026-12-11: the anatomy models are untextured."""
    image = model_document(NAMES, images=[{"bufferView": 0, "mimeType": "image/png"}])
    texture = model_document(NAMES, textures=[{"sampler": 0}], samplers=[{}])

    assert refused(glb(image)) == ErrorCode.FILE_TYPE_NOT_ALLOWED
    assert refused(glb(texture)) == ErrorCode.FILE_TYPE_NOT_ALLOWED
    assert glb_mesh_names(model_glb(NAMES, samplers=[{}])) == NAMES  # a sampler alone reads nothing


def test_one_buffer_the_bin_chunk() -> None:
    two = model_document(NAMES, buffers=[{"byteLength": 8}, {"byteLength": 8}])
    longer = model_document(NAMES, buffers=[{"byteLength": 12}])
    none = model_document(NAMES)
    del none["buffers"]

    assert refused(glb(two)) == ErrorCode.FILE_UNREADABLE
    assert refused(glb(longer)) == ErrorCode.FILE_HAS_HIDDEN_CONTENT  # BIN is shorter than the buffer
    assert refused(glb(none)) == ErrorCode.FILE_UNREADABLE


def test_bin_holds_only_what_the_buffer_views_read() -> None:
    """A zip or executable after the model's data in BIN, with the buffer and views not reaching it."""
    payload = b"PK\x03\x04" + b"\0" * 60
    appended = model_document(NAMES, buffers=[{"byteLength": 8 + len(payload)}])
    gap = model_document(
        NAMES,
        buffers=[{"byteLength": 16}],
        bufferViews=[{"buffer": 0, "byteLength": 4}, {"buffer": 0, "byteOffset": 12, "byteLength": 4}],
        accessors=[accessor(0), accessor(1)],
    )
    padded = model_document(
        NAMES,
        buffers=[{"byteLength": 15}],
        bufferViews=[{"buffer": 0, "byteLength": 5}, {"buffer": 0, "byteOffset": 8, "byteLength": 7}],
        accessors=[accessor(0), accessor(1)],
    )

    assert refused(glb(appended, b"\0" * 8 + payload)) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert refused(glb(model_document(NAMES), b"\0" * 8 + payload)) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert refused(glb(gap, b"\0" * 16)) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert glb_mesh_names(glb(padded, b"\0" * 15)) == NAMES  # gaps under 4 bytes are alignment


GEOMETRY = b"\0" * 8


@pytest.mark.parametrize(
    "payload",
    [
        b"PK\x03\x04" + b"\0" * 60,  # a zip: with the GLB a working GLB/zip polyglot
        b"\x7fELF\x02\x01\x01" + b"\0" * 57,
        b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*",
    ],
    ids=["zip", "elf", "eicar"],
)
def test_every_buffer_view_must_be_read_by_something(payload: bytes) -> None:
    """A view nothing reads covers BIN for the gap check, but its bytes can be anything."""
    payload += b"\0" * (-len(payload) % 4)
    orphan = model_document(
        NAMES,
        buffers=[{"byteLength": 8 + len(payload)}],
        bufferViews=[
            {"buffer": 0, "byteLength": 8},
            {"buffer": 0, "byteOffset": 8, "byteLength": len(payload)},
        ],
    )
    sparse = dict(orphan, accessors=[accessor(0), {**accessor(0), "sparse": {"values": {"bufferView": 1}}}])

    assert refused(glb(orphan, GEOMETRY + payload)) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert glb_mesh_names(glb(sparse, GEOMETRY + payload)) == NAMES  # read: the viewer decodes it as data


def test_a_draco_model_passes() -> None:
    """Draco's compressed data is read by the primitive's extension; its accessors have no bufferView."""
    draco = model_document(["a"], extensionsUsed=["KHR_draco_mesh_compression"])
    draco["accessors"] = [{"componentType": 5126, "count": 3, "type": "VEC3"}]
    draco["meshes"][0]["primitives"] = [
        {
            "attributes": {"POSITION": 0},
            "extensions": {"KHR_draco_mesh_compression": {"bufferView": 0, "attributes": {"POSITION": 0}}},
        }
    ]

    assert glb_mesh_names(glb(draco)) == ["a"]


def meshopt_document(**view_extension: int) -> dict[str, object]:
    """gltfpack's layout: the views sit on a data-less fallback buffer, their compressed data in BIN."""
    return model_document(
        ["a"],
        extensionsUsed=["EXT_meshopt_compression"],
        extensionsRequired=["EXT_meshopt_compression"],
        buffers=[
            {"byteLength": 8},
            {"byteLength": 96, "extensions": {"EXT_meshopt_compression": {"fallback": True}}},
        ],
        bufferViews=[
            {
                "buffer": 1,
                "byteLength": 96,
                "extensions": {
                    "EXT_meshopt_compression": {
                        "buffer": 0,
                        "byteLength": 8,
                        "byteStride": 12,
                        "count": 8,
                        "mode": "ATTRIBUTES",
                        **view_extension,
                    }
                },
            }
        ],
    )


def test_a_meshopt_model_passes_and_its_views_are_checked_like_any_other() -> None:
    good = meshopt_document()
    orphan = meshopt_document()
    orphan["accessors"] = []
    data_buffer = meshopt_document()
    data_buffer["buffers"][1]["extensions"]["EXT_meshopt_compression"] = {"fallback": False}  # type: ignore[index]

    assert glb_mesh_names(glb(good)) == ["a"]
    assert refused(glb(orphan)) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert refused(glb(data_buffer)) == ErrorCode.FILE_UNREADABLE  # a second buffer must be a fallback
    assert refused(glb(meshopt_document(buffer=1))) == ErrorCode.FILE_UNREADABLE  # its data is in BIN
    assert refused(glb(meshopt_document(byteLength=12))) == ErrorCode.FILE_UNREADABLE  # past BIN's end
    assert refused(glb(meshopt_document(byteLength=4), b"\0" * 4 + b"PK\x03\x04")) == (
        ErrorCode.FILE_HAS_HIDDEN_CONTENT  # what the compressed data doesn't cover
    )


@pytest.mark.parametrize(
    "view",
    [
        {"buffer": 1, "byteLength": 8},
        {"buffer": 0, "byteOffset": 4, "byteLength": 8},
        {"buffer": 0, "byteLength": 10**9},
        {"buffer": 0, "byteLength": 0},
        {"buffer": 0, "byteOffset": -4, "byteLength": 8},
        {"buffer": True, "byteLength": 8},
        {"byteLength": 8},
    ],
)
def test_each_buffer_view_lies_inside_the_one_buffer(view: dict[str, int]) -> None:
    assert refused(glb(model_document(NAMES, bufferViews=[view]))) == ErrorCode.FILE_UNREADABLE


def test_mesh_count_is_bounded() -> None:
    """A draft's manifest is one INSERT, under asyncpg's 32,767 parameters."""
    assert len(glb_mesh_names(model_glb([f"m{i}" for i in range(MAX_MESHES)]))) == MAX_MESHES
    assert refused(model_glb([f"m{i}" for i in range(MAX_MESHES + 1)])) == ErrorCode.FILE_TOO_LARGE


def test_mesh_references_and_names_are_checked() -> None:
    bad_reference = model_document(["a"])
    bad_reference["nodes"][0]["mesh"] = 7

    assert refused(glb(bad_reference)) == ErrorCode.FILE_UNREADABLE
    assert refused(model_glb(["x" * 121])) == ErrorCode.FILE_UNREADABLE
    assert refused(model_glb(["tab\there"])) == ErrorCode.FILE_UNREADABLE

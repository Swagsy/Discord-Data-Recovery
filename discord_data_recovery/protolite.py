"""A tiny protobuf wire-format reader, just enough for Discord's cached user settings."""

from __future__ import annotations

import struct
from typing import Iterator


def read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    shift = 0
    result = 0
    while True:
        if pos >= len(buf):
            raise ValueError("truncated varint")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 70:
            raise ValueError("varint too long")


def parse(buf: bytes) -> list[tuple[int, int, int | bytes]]:
    """Return ``(field_number, wire_type, value)`` for every field in ``buf``.

    Varint, fixed64 and fixed32 values are integers; length-delimited values are bytes.
    """
    pos = 0
    out: list[tuple[int, int, int | bytes]] = []
    while pos < len(buf):
        key, pos = read_varint(buf, pos)
        field, wire = key >> 3, key & 7
        if wire == 0:
            value, pos = read_varint(buf, pos)
        elif wire == 1:
            if pos + 8 > len(buf):
                raise ValueError("truncated fixed64")
            value = struct.unpack_from("<Q", buf, pos)[0]
            pos += 8
        elif wire == 2:
            length, pos = read_varint(buf, pos)
            if pos + length > len(buf):
                raise ValueError("truncated field")
            value = bytes(buf[pos:pos + length])
            pos += length
        elif wire == 5:
            if pos + 4 > len(buf):
                raise ValueError("truncated fixed32")
            value = struct.unpack_from("<I", buf, pos)[0]
            pos += 4
        else:
            raise ValueError(f"unsupported wire type {wire}")
        out.append((field, wire, value))
    return out


def fixed64_values(field_value: int | bytes, wire: int) -> Iterator[int]:
    """Yield fixed64 numbers from either a plain or a packed repeated field."""
    if wire == 1 and isinstance(field_value, int):
        yield field_value
    elif wire == 2 and isinstance(field_value, bytes) and len(field_value) % 8 == 0:
        for i in range(0, len(field_value), 8):
            yield struct.unpack_from("<Q", field_value, i)[0]


def wrapper_value(data: bytes) -> int | bytes | None:
    """Value of a ``google.protobuf`` wrapper message (``Int64Value``, ``StringValue``, ...)."""
    for field, _wire, value in parse(data):
        if field == 1:
            return value
    return None

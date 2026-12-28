"""Page 4 application test record. No transport fields or timestamps."""
from binascii import crc_hqx
from struct import Struct

HEADER = Struct(">HIH")
CRC = Struct(">H")
SIZES = (16, 64, 128)


class InvalidRecord(ValueError):
    """The record must be discarded before timing or counting it."""


def payload(seq: int, size: int) -> bytes:
    return bytes((seq + i) & 255 for i in range(size))


def encode(test_id: int, seq: int, size: int) -> bytes:
    if type(test_id) is not int or not 0 <= test_id <= 0xffff:
        raise ValueError("test_id outside uint16")
    if type(seq) is not int or not 0 <= seq <= 0xffffffff:
        raise ValueError("seq outside uint32")
    if type(size) is not int or size not in SIZES:
        raise ValueError("invalid payload size")
    body = HEADER.pack(test_id, seq, size) + payload(seq, size)
    return body + CRC.pack(crc_hqx(body, 0xffff))


def decode(record: bytes) -> tuple[int, int, int]:
    if len(record) < HEADER.size + CRC.size:
        raise InvalidRecord("truncated")
    test_id, seq, size = HEADER.unpack_from(record)
    if size not in SIZES or len(record) != HEADER.size + size + CRC.size:
        raise InvalidRecord("length")
    if CRC.unpack_from(record, len(record)-2)[0] != crc_hqx(record[:-2], 0xffff):
        raise InvalidRecord("crc")
    if record[8:-2] != payload(seq, size):
        raise InvalidRecord("payload")
    return test_id, seq, size

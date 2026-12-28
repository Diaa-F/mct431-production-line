"""Cross-check the C firmware codec against the Python reference, without any I/O devices."""
from ctypes import CDLL, POINTER, byref, c_size_t, c_uint8, c_uint16, c_uint32
from pathlib import Path
from binascii import crc_hqx
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from benchmark.atr import SIZES, encode, decode

library = CDLL(str(root/".local/atr-c/atr.dll"))
library.atr_encode.restype = c_size_t
library.atr_encode.argtypes = [POINTER(c_uint8), c_size_t, c_uint16, c_uint32, c_uint16]
library.atr_validate.argtypes = [POINTER(c_uint8), c_size_t, POINTER(c_uint16), POINTER(c_uint32)]
buf = (c_uint8 * 138)()
tid, number = c_uint16(), c_uint32()
count = 0
for n in SIZES:
    for seq in (*range(500), 0x010203fe, 0xffffffff):
        ident = (seq*131 + n) & 65535
        raw = encode(ident, seq, n)
        size = library.atr_encode(buf, len(buf), ident, seq, n)
        assert bytes(buf[:size]) == raw and decode(bytes(buf[:size])) == (ident, seq, n)
        assert library.atr_validate(buf, size, byref(tid), byref(number)) == 0
        assert (tid.value, number.value) == (ident, seq)
        assert library.atr_validate(buf, size-1, None, None) == 1
        buf[8] ^= 1
        assert library.atr_validate(buf, size, None, None) == 2
        buf[size-2:size] = crc_hqx(bytes(buf[:size-2]), 0xffff).to_bytes(2, "big")
        assert library.atr_validate(buf, size, None, None) == 3
        count += 1
assert not library.atr_encode(buf, 25, 1, 2, 16)
assert not library.atr_encode(buf, 138, 1, 2, 32)
print(f"{count} matching C/Python vectors. Length, CRC and regenerated payload checks passed.")

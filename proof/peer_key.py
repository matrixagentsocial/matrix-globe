"""Per-user Windows credential, kept outside version control."""
import ctypes as ct
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

KEY_PATH = Path(__file__).resolve().parents[1] / "state" / "peer-ed25519.dpapi"


class Blob(ct.Structure):
    _fields_ = [("length", ct.c_uint32), ("data", ct.c_void_p)]


def _dpapi(data: bytes, decrypt: bool) -> bytes:
    buf = ct.create_string_buffer(data)
    src, dest = Blob(len(data), ct.addressof(buf)), Blob()
    crypt = ct.windll.crypt32
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    if not fn(ct.byref(src), None, None, None, None, 1, ct.byref(dest)):
        raise OSError("Windows credential operation failed")
    try:
        return ct.string_at(dest.data, dest.length)
    finally:
        ct.memset(dest.data, 0, dest.length)
        ct.windll.kernel32.LocalFree(ct.c_void_p(dest.data))



def signer():
    return Ed25519PrivateKey.from_private_bytes(_dpapi(KEY_PATH.read_bytes(), True))


if __name__ == "__main__":
    if not KEY_PATH.exists():
        key = Ed25519PrivateKey.generate()
        KEY_PATH.parent.mkdir(exist_ok=True)
        with KEY_PATH.open("xb") as f:
            f.write(_dpapi(key.private_bytes_raw(), False))
    print(signer().public_key().public_bytes_raw().hex())

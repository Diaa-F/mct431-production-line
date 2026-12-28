"""One local CA and two end-entity certificates for the inspection link."""
from pathlib import Path
from datetime import datetime, timedelta, timezone
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID as Usage

root = Path(__file__).resolve().parent
folder = root.parent / "firmware/esp32_b_inspection/main"
def name(label):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label)])
now = datetime.now(timezone.utc)
def cert(label, key, usage=None):
    c = (x509.CertificateBuilder().subject_name(name(label)).issuer_name(name("MCT431 private CA"))
         .public_key(key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=730))
         .add_extension(x509.BasicConstraints(ca=usage is None, path_length=None), True))
    if usage:
        c = c.add_extension(x509.SubjectAlternativeName([x509.DNSName(label)]), False)
        c = c.add_extension(x509.ExtendedKeyUsage([usage]), False)
    return c.sign(ca, hashes.SHA256()).public_bytes(ser.Encoding.PEM)

if __name__ == "__main__":
    generate = lambda: ec.generate_private_key(ec.SECP256R1())
    ca = generate()
    trust = cert("MCT431 private CA", ca)
    files = {root/"ca.local.pem": trust, folder/"ca.local.pem": trust}
    for target, label, usage in [(root, "gateway.mct431", Usage.SERVER_AUTH),
                                  (folder, "inspection.mct431", Usage.CLIENT_AUTH)]:
        key = generate()
        files[target/"cert.local.pem"] = cert(label, key, usage)
        files[target/"key.local.pem"] = key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.TraditionalOpenSSL, ser.NoEncryption())
    if any(p.exists() for p in files):
        raise SystemExit("Existing credentials found. Refusing to overwrite.")
    for path, data in files.items():
        with path.open("xb") as f:
            f.write(data)
    # The CA signing key is deliberately never persisted.


"""One-time provisioning. Keep all private files on the gateway."""
from pathlib import Path
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
import secrets
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

def provision():
    root = Path(__file__).resolve().parent
    def key():
        return ec.generate_private_key(ec.SECP256R1())
    def name(label):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label)])
    now = datetime.now(timezone.utc)
    ca = key()
    issuer = name("MCT431 local console CA")
    def issue(label, pair, is_ca):
        subject = issuer if is_ca else name(label)
        c = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
             .public_key(pair.public_key()).serial_number(x509.random_serial_number())
             .not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=365))
             .add_extension(x509.BasicConstraints(ca=is_ca, path_length=0 if is_ca else None), True)
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(pair.public_key()),False)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()),False)
             .add_extension(x509.KeyUsage(not is_ca,False,False,False,False,is_ca,is_ca,False,False),True))
        if not is_ca:
            c = c.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),False)
            c = c.add_extension(x509.SubjectAlternativeName([
                x509.DNSName(label),x509.DNSName("localhost"),x509.IPAddress(ip_address("127.0.0.1")),
                x509.IPAddress(ip_address("192.168.137.1"))]),False)
        return c.sign(ca, hashes.SHA256()).public_bytes(ser.Encoding.PEM)
    trust = issue("", ca, True)
    files = {root/"console-ca.local.pem": trust,
             root.parent/"firmware/esp32_b_inspection/main/console_ca.local.pem": trust,
             root/"dashboard.local.key": secrets.token_urlsafe(24).encode()}
    for role in ("broker","web"):
        pair = key()
        files[root/(role+".local.pem")] = issue(role+".mct431",pair,False)
        files[root/(role+"-key.local.pem")] = pair.private_bytes(
            ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.NoEncryption())
    if any(p.exists() for p in files):
        raise SystemExit("Existing console identity. No files changed.")
    for path,data in files.items():
        with path.open("xb") as out:
            out.write(data)

if __name__=="__main__":
    provision()


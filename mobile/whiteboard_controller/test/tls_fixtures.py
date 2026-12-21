"""Ephemeral loopback certificates only. The caller owns the protected directory."""
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from pathlib import Path
import sys
base=Path(sys.argv[1])
now=datetime.now(timezone.utc)
def issue(name,folder,issuer=None,ip=None,expired=False):
    key=rsa.generate_private_key(public_exponent=65537,key_size=3072)
    subject=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,name)])
    parent,sign=issuer if issuer else (None,key)
    start=now-timedelta(days=10 if expired else 0,minutes=5)
    end=now+timedelta(days=-1 if expired else (2 if issuer else 3))
    b=(x509.CertificateBuilder().subject_name(subject).issuer_name(parent.subject if issuer else subject)
       .public_key(key.public_key()).serial_number(x509.random_serial_number())
       .not_valid_before(start).not_valid_after(end)
       .add_extension(x509.BasicConstraints(ca=not issuer,path_length=None if issuer else 0),True)
       .add_extension(x509.KeyUsage(True,False,bool(issuer),False,False,not issuer,not issuer,False,False),True)
       .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),False)
       .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(sign.public_key()),False))
    if issuer:
        b=b.add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address(ip))]),False).add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),False)
    cert=b.sign(sign,hashes.SHA256())
    with (folder/(name+'.pem')).open('xb') as f: f.write(cert.public_bytes(ser.Encoding.PEM))
    if issuer:
        with (folder/(name+'.key')).open('xb') as f: f.write(key.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.NoEncryption()))

    return cert,key

ca=issue('fixture-ca',base)
issue('valid',base,ca,'127.0.0.1')
issue('wrong-ip',base,ca,'127.0.0.2')
issue('expired',base,ca,'127.0.0.1',True)
issue('unknown',base,issue('other-ca',base),'127.0.0.1')

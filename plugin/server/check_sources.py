"""Build-time check. Never trust a certificate downloaded as a root."""
import asyncio
import socket
import select
import ssl
import time
from pathlib import Path
from urllib.parse import urlsplit
import certifi
import httpx
from OpenSSL import SSL, crypto
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import AuthorityInformationAccessOID as AIA

ALLOWED = {"cacerts.digicert.com", "crt.sectigo.com", "crt.usertrust.com",
           "secure.globalsign.com", "pki.goog", "crt.r2m01.amazontrust.com",
           "crt.r2m02.amazontrust.com", "cacerts.geotrust.com",
           "ca.arubapec.it", "ca.actalis.it", "repository.actalis.it",
           "certificates.godaddy.com", "crt.comodoca.com", "crt.trust-provider.com",
           "certs.godaddy.com", "certs.secureserver.net"}
def missing_issuer(host):
    missing = []
    def check(conn, cert, error, depth, ok):
        if not ok and error in (20, 21):
            missing.append(cert.to_cryptography())
        return ok
    ctx = SSL.Context(SSL.TLS_CLIENT_METHOD)
    ctx.load_verify_locations(certifi.where())
    ctx.set_verify(SSL.VERIFY_PEER, check)
    with socket.create_connection((host,443), timeout=8) as sock:
        sock.setblocking(False)
        conn = SSL.Connection(ctx,sock)
        conn.set_connect_state()
        conn.set_tlsext_host_name(host.encode())
        try:
            end=time.monotonic()+8
            while time.monotonic()<end:
                try:
                    conn.do_handshake()
                    break
                except SSL.WantReadError:
                    select.select([sock],[],[],1)
                except SSL.WantWriteError:
                    select.select([],[sock],[],1)
            else:
                raise TimeoutError("TLS validation")
        except SSL.Error:
            if not missing:
                raise
    return missing[0] if missing else None

def issuer_of(child):
    entries = child.extensions.get_extension_for_class(x509.AuthorityInformationAccess).value
    for entry in entries:
        if entry.access_method != AIA.CA_ISSUERS:
            continue
        url = urlsplit(entry.access_location.value)
        print("Issuer host",url.hostname,flush=True)
        if url.hostname not in ALLOWED or url.username or url.port or url.query or url.scheme not in ("http","https"):
            continue
        with httpx.stream("GET", "https://"+url.hostname+url.path,timeout=8,follow_redirects=False) as resp:
            resp.raise_for_status()
            raw = bytearray()
            for chunk in resp.iter_bytes(16384):
                raw.extend(chunk)
                if len(raw)>131072:
                    raise ValueError("issuer size")
        cert = x509.load_der_x509_certificate(bytes(raw))
        if not cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca or cert.subject==cert.issuer:
            raise ValueError("not an intermediate")
        child.verify_directly_issued_by(cert)
        return cert
    raise ValueError("issuer not available from approved sources")

def prepare(host):
    try:
        with socket.create_connection((host,443),timeout=7) as sock:
            with ssl.create_default_context(cafile=certifi.where()).wrap_socket(sock,server_hostname=host):
                print(host,"verified with default roots",flush=True)
                return
    except ssl.SSLCertVerificationError as error:
        print(host,"TLS",error.verify_code,error.verify_message,flush=True)
        if error.verify_code not in (20,21):
            raise
    child=missing_issuer(host)
    print(host,"required issuer",child.issuer.rfc4514_string()[:175],flush=True)
    issuer=issuer_of(child)
    store=crypto.X509Store()
    store.load_locations(certifi.where())
    crypto.X509StoreContext(store,crypto.X509.from_cryptography(issuer)).verify_certificate()
    Path("/app/"+host+".pem").write_bytes(issuer.public_bytes(serialization.Encoding.PEM))
    print(host,"intermediate verified to public root",flush=True)

async def test(name,host):
    started=time.monotonic()
    try:
        await asyncio.wait_for(asyncio.to_thread(prepare,host),timeout=30)
        if name=="CeRDEF":
            from src.lib.cerdef.client import search_giurisprudenza
            result=await search_giurisprudenza("IMU alloggi sociali",rows=1)
            assert result.risultati
            count=result.totale
        else:
            from src.lib.italgiure.client import solr_query,build_search_params
            result=await solr_query(build_search_params("IMU",archivio="civile",rows=1))
            count=result["response"]["numFound"]
            assert count>0
        print("LEGAL-CHECK",name,"OK",count,flush=True)
        return True
    except Exception as e:
        print("LEGAL-CHECK",name,"FAIL",type(e).__name__,str(e)[:160],round(time.monotonic()-started,1),flush=True)
        return False

async def main():
    checks=await asyncio.gather(test("CeRDEF","def.giustiziatributaria.gov.it"),test("SentenzeWeb","www.italgiure.giustizia.it"))
    if not any(checks):
        raise SystemExit("Neither source passed; preserve previous release")
if __name__=="__main__":
    asyncio.run(main())

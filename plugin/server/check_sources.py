"""Build-time check. Never trust a certificate downloaded as a root."""
import asyncio
import socket
import select
import ssl
import time
from pathlib import Path
import certifi
import httpx
from OpenSSL import crypto
from cryptography import x509
from cryptography.hazmat.primitives import serialization

def prepare(host):
    if host=="def.giustiziatributaria.gov.it":
        # Public DER file published by Sectigo. Treat its transport as untrusted.
        # Authenticate the intermediate independently against existing roots.
        url="http://crt.sectigo.com/SectigoPublicServerAuthenticationCAOVR36.crt"
        with httpx.stream("GET",url,timeout=10,follow_redirects=False) as resp:
            resp.raise_for_status()
            raw=bytearray()
            for chunk in resp.iter_bytes(16384):
                raw.extend(chunk)
                if len(raw)>131072:
                    raise ValueError("issuer size")
        issuer=x509.load_der_x509_certificate(bytes(raw))
        if (issuer.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)[0].value !=
                "Sectigo Public Server Authentication CA OV R36"
                or not issuer.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
                or issuer.issuer==issuer.subject):
            raise ValueError("unexpected issuer")
        store=crypto.X509Store()
        store.load_locations(certifi.where())
        crypto.X509StoreContext(store,crypto.X509.from_cryptography(issuer)).verify_certificate()
        Path("/app/"+host+".pem").write_bytes(issuer.public_bytes(serialization.Encoding.PEM))
        print(host,"intermediate verified to public root",flush=True)
    from src.lib._judicial_tls import judicial_tls
    ctx=judicial_tls(host)
    if ctx is True:
        ctx=ssl.create_default_context(cafile=certifi.where())
    with socket.create_connection((host,443),timeout=12) as sock:
        print("LEGAL-CHECK",host,"TCP connected",flush=True)
        with ctx.wrap_socket(sock,server_hostname=host):
            print("LEGAL-CHECK",host,"TLS verified",flush=True)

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

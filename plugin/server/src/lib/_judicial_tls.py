"""Trust public roots only, even when the server omits an intermediate."""
import ssl
from pathlib import Path
import certifi

def judicial_tls(host: str) -> ssl.SSLContext | bool:
    if host not in ("def.giustiziatributaria.gov.it", "www.italgiure.giustizia.it"):
        raise ValueError("unknown judicial host")
    pem=Path("/app") / (host+".pem")
    if not pem.is_file():
        return True
    ctx=ssl.create_default_context(cafile=certifi.where())
    ctx.verify_flags &= ~getattr(ssl,"VERIFY_X509_PARTIAL_CHAIN",0)
    ctx.load_verify_locations(cafile=str(pem))
    return ctx

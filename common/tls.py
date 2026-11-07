from __future__ import annotations

import ssl

from common.config import TlsConfig


def server_context(cfg: TlsConfig) -> ssl.SSLContext | None:
    if not cfg.enabled:
        return None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=cfg.cert, keyfile=cfg.key)
    return ctx


def client_context(cfg: TlsConfig) -> ssl.SSLContext | None:
    if not cfg.enabled:
        return None
    # create_default_context already sets CERT_REQUIRED and check_hostname=True; never relax them.
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=cfg.ca)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx

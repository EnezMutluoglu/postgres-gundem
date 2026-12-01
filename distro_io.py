"""Bounded, authenticated reads of repository metadata. Package binaries are never fetched."""

import bz2
import gzip
import hashlib
import io
import ipaddress
import lzma
import os
import re
import socket
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from http.client import HTTPSConnection
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)


def public_socket(address, timeout, source_address=None):
    # Connect to the vetted sockaddr itself. Resolving the hostname again in
    # HTTPSConnection.connect would let DNS change between check and dial.
    addresses = socket.getaddrinfo(*address, type=socket.SOCK_STREAM)
    for _, _, _, _, sockaddr in addresses:
        ip = ipaddress.ip_address(sockaddr[0])
        if ip.version == 6:
            if (
                ip.teredo
                or ip.sixtofour
                or ip in ipaddress.ip_network("64:ff9b:1::/48")
            ):
                raise ValueError("Kaynak genel ağ adresi değil")
            if ip in ipaddress.ip_network("64:ff9b::/96"):
                ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            elif ip.ipv4_mapped:
                ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise ValueError("Kaynak genel ağ adresi değil")
    error = OSError("Kaynağın genel ağ adresi bulunamadı")
    deadline = time.monotonic() + timeout
    for family, kind, protocol, _, sockaddr in addresses:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Yayıncının bağlantı süresi doldu")
        sock = None
        try:
            sock = socket.socket(family, kind, protocol)
            sock.settimeout(remaining)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            sock.settimeout(timeout)
            return sock
        except OSError as exc:
            if sock is not None:
                sock.close()
            error = exc
    raise error


class PublicHTTPSConnection(HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # TLS certificate verification and SNI still use the original hostname.
        self._create_connection = public_socket


class PublicHTTPS(HTTPSHandler):
    def https_open(self, req):
        return self.do_open(PublicHTTPSConnection, req, context=self._context)


class SameOrigin(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if (
            urlsplit(newurl).netloc != urlsplit(req.full_url).netloc
            or urlsplit(newurl).scheme != "https"
        ):
            raise ValueError("Kaynak, onaylanmamış bir adrese yönlendirdi")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def request(url, headers=None, timeout=25):
    p = urlsplit(url)
    if (
        p.scheme != "https"
        or not p.hostname
        or p.username is not None
        or p.password is not None
        or p.port not in (None, 443)
    ):
        raise ValueError("HTTPS yayıncı adresi gerekiyor")
    return build_opener(ProxyHandler({}), PublicHTTPS(), SameOrigin()).open(
        Request(
            url,
            headers={
                "User-Agent": "PostgresGundem/1.3 (package metadata)",
                **(headers or {}),
            },
        ),
        timeout=timeout,
    )


def small(url, limit=4 << 20):
    with request(url) as response:
        result = response.read(limit + 1)
    if len(result) > limit:
        raise ValueError("Kaynak dizini boyut sınırını aştı")
    return result


def relative_name(name):
    if (
        not name
        or name.startswith("/")
        or not re.fullmatch(r"[a-zA-Z0-9_+/.~:-]+", name)
        or ":" in name
        or ".." in unquote(name).split("/")
    ):
        raise ValueError("Depo üstverisinde geçersiz dosya adresi")
    return name


def verify_signature(payload, keyring, signature=None):
    ring = Path(__file__).resolve().with_name("distro_keys") / (keyring + ".gpg")
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "metadata"
        p.write_bytes(payload)
        args = ["gpgv", "--homedir", td, "--status-fd", "1", "--keyring", str(ring)]
        clear = Path(td) / "verified"
        if signature is not None:
            sig = Path(td) / "metadata.sig"
            sig.write_bytes(signature)
            args.append(str(sig))
        else:
            args.extend(["--output", str(clear)])
        result = subprocess.run([*args, str(p)], capture_output=True, timeout=20)
        signed_text = clear.read_bytes() if clear.exists() else None
    statuses = {
        line.split()[1]
        for line in result.stdout.splitlines()
        if line.startswith(b"[GNUPG:] ")
    }
    # Debian can co-sign one Release with an additional archive key. At least one
    # valid signature must be from our distro-specific trusted keyring.
    if b"VALIDSIG" not in statuses or statuses & {
        b"BADSIG",
        b"REVKEYSIG",
        b"EXPKEYSIG",
        b"EXPSIG",
        b"FAILURE",
        b"NODATA",
    }:
        raise ValueError("Depo imzası doğrulanamadı")
    if result.returncode and b"NO_PUBKEY" not in statuses:
        raise ValueError("Depo imza denetimi tamamlanamadı")
    if signature is None and signed_text is None:
        raise ValueError("İmzalı depo metni alınamadı")
    return signed_text


@contextmanager
def download(url, sha=None, size=None, limit=512 << 20, kind="sha256"):
    if kind not in ("sha256", "sha384", "sha512"):
        raise ValueError("Desteklenmeyen dosya özeti")
    if size is not None and not 0 <= size <= limit:
        raise ValueError("Depo dosyası boyut sınırını aştı")
    folder = os.environ.get("GUNDEM_DATA")
    # /tmp is a 64 MiB tmpfs in the production container. One temporary,
    # unlinked compressed index on the data volume is enough.
    with tempfile.TemporaryFile(
        dir=folder if folder and Path(folder).is_dir() else None
    ) as dest:
        digest = hashlib.new(kind)
        total = 0
        with request(url) as response:
            while block := response.read(1 << 20):
                total += len(block)
                if total > limit or (size is not None and total > size):
                    raise ValueError("Depo dosyası beklenenden büyük")
                digest.update(block)
                dest.write(block)
        if (size is not None and total != size) or (
            sha and digest.hexdigest() != sha.lower()
        ):
            raise ValueError("Depo dosyasının boyutu veya özeti uyuşmuyor")
        dest.seek(0)
        yield dest


class LimitedReader(io.RawIOBase):
    def __init__(self, inner, limit, digest=None):
        self.inner = inner
        self.left = limit
        self.digest = digest

    def readable(self):
        return True

    def readinto(self, buf):
        data = self.inner.read(min(len(buf), self.left + 1))
        self.left -= len(data)
        if self.left < 0:
            raise ValueError("Açılmış depo dizini boyut sınırını aştı")
        if self.digest is not None:
            self.digest.update(data)
        buf[: len(data)] = data
        return len(data)


@contextmanager
def unpack(file, filename, limit=4 << 30, plain=None):
    digest = None
    if plain is not None:
        expected_hash, expected_size, algorithm = plain
        if not 0 <= expected_size <= limit or algorithm not in (
            "sha256",
            "sha384",
            "sha512",
        ):
            raise ValueError("Açılmış depo dizini için geçersiz boyut veya özet")
        limit = expected_size
        digest = hashlib.new(algorithm)
    process = None
    if filename.endswith(".gz"):
        inner = gzip.GzipFile(fileobj=file)
    elif filename.endswith(".bz2"):
        inner = bz2.BZ2File(file)
    elif filename.endswith(".xz"):
        inner = lzma.LZMAFile(file)
    elif filename.endswith((".zst", ".zstd")):
        # libzstd is built into Python 3.14; the production Python 3.11 image
        # ships the Debian decoder.
        try:
            from compression import zstd
        except ImportError:
            process = subprocess.Popen(
                ["zstd", "-dcq"], stdin=file, stdout=subprocess.PIPE
            )
            inner = process.stdout
        else:
            inner = zstd.ZstdFile(file, "rb")
    else:
        inner = file
    try:
        reader = LimitedReader(inner, limit, digest)
        with io.BufferedReader(reader, 131072) as stream:
            yield stream
            if plain is not None:
                # Even a consumer which only needed the first records must
                # authenticate the entire plaintext before it can be published.
                while stream.read(1 << 20):
                    pass
                if reader.left != 0 or digest.hexdigest() != expected_hash:
                    raise ValueError(
                        "Açılmış depo dizininin boyutu veya özeti uyuşmuyor"
                    )
        if process and process.wait(timeout=60):
            raise ValueError("Sıkıştırılmış dizin açılamadı")
    finally:
        if inner is not file:
            inner.close()
        if process and process.poll() is None:
            process.kill()
            process.wait()


def entries(stream, name, stop=None, root=None):
    """Free parsed subtrees as we go; filelists may contain millions of paths."""
    chain = []
    for event, elem in ET.iterparse(stream, events=("start", "end")):
        if event == "start":
            if not chain and root and elem.tag.rsplit("}", 1)[-1] != root:
                raise ValueError("Yayıncı üstveri şeması beklenen biçimde değil")
            chain.append(elem)
        else:
            local = elem.tag.rsplit("}", 1)[-1]
            if local == stop:
                return
            if local == name:
                yield elem
                if len(chain) > 1:
                    chain[-2].remove(elem)
                elem.clear()
            chain.pop()

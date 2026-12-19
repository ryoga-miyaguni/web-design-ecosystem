"""URLの正規化。収集・取り込み・計測で同じ規則を使う。

ギャラリーが紹介したページそのものを計測する。LPは独自ドメインの下のパスにあることが多いので、
パスは残し、クエリ（utm_ など）とフラグメントだけを落とす。
"""

from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit

_INDEX = re.compile(r"/index\.(html?|php)$", re.I)


def normalize_url(url: str) -> str:
    """計測に使うURL。スキームとホストは小文字、パスは残す。クエリ・フラグメントは落とす。"""
    parts = urlsplit(url.strip())
    if not parts.netloc and parts.path and not parts.scheme:  # "example.com/foo" のようにスキームが無い場合
        parts = urlsplit("https://" + url.strip())
    scheme = (parts.scheme or "https").lower()
    host = parts.netloc.lower()
    path = _INDEX.sub("/", parts.path or "/")
    if not path.startswith("/"):
        path = "/" + path
    return f"{scheme}://{host}{path}"


def match_key(url: str) -> str:
    """ギャラリー間で同じサイトかを判定するキー。http/https と www. の違い、末尾のスラッシュは無視する。"""
    u = urlsplit(normalize_url(url))
    host = u.netloc.removeprefix("www.")
    return f"{host}{u.path.rstrip('/')}"


def is_top_page(url: str) -> bool:
    """ドメイン直下（言語ディレクトリ /ja/ /jp/ /en/ を含む）かどうか。"""
    path = urlsplit(normalize_url(url)).path.strip("/").lower()
    return path in ("", "ja", "jp", "en")


def slug_for(url: str) -> str:
    """ファイル名に使える識別子。同じドメインの別ページと衝突しないよう、パスがあれば短いハッシュを付ける。"""
    parts = urlsplit(url)
    base = parts.netloc or parts.path.rsplit("/", 1)[-1].rsplit(".", 1)[0]  # file:// のテスト用ページはファイル名
    slug = re.sub(r"[^a-z0-9.-]+", "-", base.lower()).strip("-") or "page"
    if parts.netloc and parts.path.strip("/"):
        slug += "-" + hashlib.sha1(parts.path.encode()).hexdigest()[:8]
    return slug

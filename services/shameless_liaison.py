"""Liaison avec Shameless : un code à usage unique, collé dans /admin, s'échange contre les
trois clés (`POST {api}/liaison-bot`). Aucune clé ni code dans un message d'erreur."""
from __future__ import annotations

import base64
import ipaddress
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field, ValidationError

TIMEOUT_SECONDS = 10
HEX_32_BYTES = r"^[0-9a-fA-F]{64}$"


class LiaisonError(RuntimeError):
    """Liaison impossible : le message s'affiche tel quel dans /admin."""


class _Code(BaseModel):
    v: Literal[1]
    api: str
    code: str = Field(pattern=HEX_32_BYTES)


class _Secrets(BaseModel):
    botApiKey: str = Field(pattern=HEX_32_BYTES)
    webhookSecret: str = Field(pattern=HEX_32_BYTES)
    botToApiKey: str = Field(pattern=HEX_32_BYTES)
    webUrl: str = Field(pattern=r"^https?://\S+$")


def _is_private(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    # Pas les adresses « link-local » : 169.254.169.254 donne les clés d'un hébergeur cloud
    return address.is_loopback or (address.is_private and not address.is_link_local)


def _is_safe(url: str) -> bool:
    """https partout, http seulement en local ou sur un réseau privé."""
    try:
        parts = urlsplit(url)
        parts.port  # lève si le port est invalide
    except ValueError:
        return False
    if not parts.hostname or parts.username is not None or parts.query or parts.fragment:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and _is_private(parts.hostname))


def _decode(text: str) -> _Code:
    try:
        raw = text.strip().encode("ascii")
        code = _Code.model_validate_json(base64.b64decode(raw + b"=" * (-len(raw) % 4), altchars=b"-_", validate=True))
    except ValueError:  # base64, ASCII et pydantic
        raise LiaisonError("Ce code est incomplet ou mal copié.") from None
    if not _is_safe(code.api):
        raise LiaisonError("L'adresse contenue dans ce code n'est pas sûre : il faut https://.")
    return code


async def exchange_code(text: str, bot_url: str) -> dict[str, str]:
    """Échange le code et renvoie les champs de `ShamelessSettings` à remplacer."""
    code = _decode(text)
    api_url = code.api.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
            response = await client.post(f"{api_url}/liaison-bot", json={"code": code.code, "botUrl": bot_url})
    except (httpx.HTTPError, httpx.InvalidURL):
        raise LiaisonError("Shameless est injoignable. Réessaie dans un instant.") from None
    if response.status_code == 401:
        raise LiaisonError("Code faux, expiré ou déjà utilisé. Crées-en un nouveau dans Shameless.")
    if response.status_code == 400:
        raise LiaisonError("Shameless refuse l'adresse de cette page : ouvre-la en https://.")
    if response.status_code != 200:
        raise LiaisonError(f"Shameless a répondu {response.status_code}, la liaison n'est pas faite.")
    try:
        secrets = _Secrets.model_validate_json(response.content)
    except ValidationError:
        secrets = None
    if secrets is None or len({secrets.botApiKey, secrets.webhookSecret, secrets.botToApiKey}) < 3:
        raise LiaisonError("Réponse de Shameless incompréhensible, la liaison n'est pas faite.")
    return {
        "api_url": api_url,
        "web_url": secrets.webUrl.rstrip("/"),
        "bot_api_key": secrets.botApiKey,
        "webhook_secret": secrets.webhookSecret,
        "bot_to_api_key": secrets.botToApiKey,
    }

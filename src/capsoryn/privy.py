"""Check sign-ins made with Privy (email or wallet) on a hosted server.

The browser signs in with Privy and sends us Privy's access token: a JWT signed with the
app's ES256 key. We check it against the app's public keys, so this server needs no Privy
secret, and then set our own session cookie.
"""

from __future__ import annotations

import re

from .ledger import PRIVY_ID

APP_ID = re.compile(r"[a-z0-9]{10,64}")
JWKS = "https://auth.privy.io/api/v1/apps/{app_id}/jwks.json"


class PrivyError(Exception):
    pass


class PrivyVerifier:
    def __init__(self, app_id: str, public_key: str | None = None):
        if not APP_ID.fullmatch(app_id):
            raise PrivyError("that doesn't look like a Privy app id")
        import jwt

        self.app_id = app_id
        self._pem = public_key
        self._jwks = None if public_key else jwt.PyJWKClient(
            JWKS.format(app_id=app_id), cache_keys=True, lifespan=3600, timeout=10)

    def verify(self, token: str) -> str:
        """Return the user's Privy id, or raise PrivyError."""
        import jwt

        try:
            key = self._pem or self._jwks.get_signing_key_from_jwt(token).key
            claims = jwt.decode(token, key, algorithms=["ES256"], audience=self.app_id,
                                issuer="privy.io", leeway=10,
                                options={"require": ["exp", "iat", "sub", "aud", "iss"]})
        except jwt.PyJWKClientConnectionError as e:
            raise PrivyError("couldn't reach Privy to check the sign-in; try again") from e
        except jwt.PyJWTError as e:
            raise PrivyError("that sign-in isn't valid or has expired") from e
        sub = claims["sub"]
        if not isinstance(sub, str) or not PRIVY_ID.fullmatch(sub):
            raise PrivyError("unexpected Privy user id")
        return sub

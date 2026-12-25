"""Route dependencies that read the caller's identity from the login token."""
from typing import Optional

from fastapi import Depends, Header, HTTPException, status
from jose import JWTError

from backend.app.auth.security import decode_access_token


def get_current_claims(authorization: Optional[str] = Header(None)) -> dict:
    """Return the JWT claims of the caller, or raise 401."""
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Please sign in.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not authorization:
        raise unauthorized
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise unauthorized
    try:
        claims = decode_access_token(token.strip())
    except JWTError:
        raise unauthorized
    if not claims.get("sub") or not claims.get("role"):
        raise unauthorized
    return claims


def require_staff(claims: dict = Depends(get_current_claims)) -> dict:
    """Any signed-in member of staff; patients are refused."""
    if claims.get("session_type") != "hospital":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This is for hospital staff only.")
    return claims


def require_roles(*roles: str):
    """Dependency factory: the caller's role must be one of `roles`, else 403."""
    def _check(claims: dict = Depends(get_current_claims)) -> dict:
        if claims["role"] not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your account is not allowed to do this.",
            )
        return claims
    return _check

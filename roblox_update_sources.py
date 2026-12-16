"""Pure parsers for public Roblox update-version sources."""
from __future__ import annotations


def parse_android_build_record(payload: dict) -> dict[str, str]:
    """Normalize the public rbxoffsets Android version endpoint response.

    The feed distinguishes its stable build identity (`version`) from the
    human-readable dotted version (`displayVersion`) and can expose Android's
    monotonically increasing `versionCode` separately.
    """
    if not isinstance(payload, dict):
        raise ValueError("Android build feed returned a non-object response")
    identity = str(payload.get("version") or "").strip()
    version = str(payload.get("displayVersion") or identity).strip()
    if (not identity or identity.lower() == "null" or not version or
            version.lower() == "null"):
        raise ValueError("Android build feed did not return a current Roblox version")

    version_code = payload.get("versionCode")
    if version_code is not None and (isinstance(version_code, bool) or
                                     not str(version_code).strip().isdecimal()):
        raise ValueError("Android build feed returned an invalid versionCode")

    details = ["Source: rbxoffsets.com Android build feed"]
    if version_code is not None:
        details.append(f"Version code: {version_code}")
    released_at = str(payload.get("releasedAt") or "").strip()
    if released_at:
        details.append(f"Released: {released_at}")
    key = f"{identity}:{version_code}" if version_code is not None else identity
    return {"version_key": key, "version_label": version,
            "details": " · ".join(details)}

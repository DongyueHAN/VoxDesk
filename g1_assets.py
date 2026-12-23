"""G1 asset manifests. Only a trusted host may attest licensing or Persona approval."""
from __future__ import annotations

import hashlib
from pathlib import Path, PureWindowsPath
import re


KINDS = ("asset.registered", "asset.withdrawn", "character.bound")
TABLES = ("characters", "assets")
_VERSION = """
    event_id INTEGER PRIMARY KEY REFERENCES events(id),
    principal TEXT NOT NULL, scope TEXT NOT NULL, character_id TEXT NOT NULL,
    object_id TEXT NOT NULL, revision INTEGER NOT NULL, occurred_at TEXT NOT NULL,
"""
_UNIQUE = "UNIQUE(principal, scope, character_id, object_id, revision)"
SCHEMA = (
    f"""CREATE TABLE IF NOT EXISTS assets (
        {_VERSION}
        root_kind TEXT, relative_path TEXT, sha256 TEXT, media_type TEXT,
        authorization TEXT, distributable INTEGER, withdrawn INTEGER NOT NULL,
        {_UNIQUE})""",
    f"""CREATE TABLE IF NOT EXISTS characters (
        {_VERSION}
        persona_version TEXT NOT NULL, portrait_id TEXT NOT NULL, voice_id TEXT NOT NULL,
        portrait_event_id INTEGER NOT NULL REFERENCES assets(event_id),
        voice_event_id INTEGER NOT NULL REFERENCES assets(event_id),
        {_UNIQUE})""",
)
_MEDIA = {
    ".png": "image/png", ".jpeg": "image/jpeg", ".jpg": "image/jpeg", ".webp": "image/webp",
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac",
}


def _relative(name):
    if not isinstance(name, str) or not name.strip() or ":" in name or "\x00" in name:
        raise ValueError("invalid asset path")
    path = PureWindowsPath(name)
    if path.anchor or any(part == ".." or part.endswith((".", " ")) or
                          PureWindowsPath(part).is_reserved() for part in path.parts):
        raise ValueError("asset path must be relative to its root")
    if not path.parts:
        raise ValueError("empty asset path")
    return path.as_posix()


def _validate(root_kind, relative_path, media_type, authorization, distributable):
    if (root_kind not in ("data", "timbre-packs") or not media_type
            or _MEDIA.get(Path(relative_path).suffix.lower()) != media_type):
        raise ValueError("unsupported asset root or media type")
    if _relative(relative_path) != relative_path:
        raise ValueError("non-canonical asset path")
    if not isinstance(authorization, str) or not authorization.strip() or type(distributable) is not bool:
        raise PermissionError("explicit asset authorization required")
    if root_kind == "timbre-packs" and (not distributable or media_type != "audio/wav"):
        raise PermissionError("only cleared WAV samples allowed in release packs")


def _file(roots, root_kind, relative_path):
    if root_kind not in roots:
        raise PermissionError("asset root not authorized")
    root = Path(roots[root_kind]).resolve(strict=True)
    path = (root / _relative(relative_path)).resolve(strict=True)
    if (not path.is_relative_to(root) or not path.is_file()
            or path.suffix.lower() != Path(relative_path).suffix.lower()):
        raise PermissionError("asset outside its authorized root or not a file")
    with path.open("rb") as stream:
        return path, hashlib.file_digest(stream, "sha256").hexdigest()


def _latest(conn, table, key, object_id):
    return conn.execute(
        f"SELECT * FROM {table} WHERE principal=? AND scope=? AND character_id=? "
        "AND object_id=? ORDER BY revision DESC LIMIT 1", (*key, object_id)
    ).fetchone()


def _active(conn, key, asset_id, media_prefix=""):
    if not isinstance(asset_id, str) or not asset_id.strip():
        raise ValueError("invalid asset ID")
    row = _latest(conn, "assets", key, asset_id)
    if row is None or row["withdrawn"]:
        raise LookupError("asset unavailable")
    if not row["media_type"].startswith(media_prefix):
        raise ValueError("asset media type incompatible with character slot")
    return row


def project(conn, event_id, kind, at, p):
    """Replay depends on the event log only, never on today's files or permissions."""
    key = p["principal"], p["scope"], p["character_id"]
    obj = p["object_id"]
    version = event_id, *key, obj, p["revision"], at
    data = p["data"]
    refs = tuple(p["source_event_ids"])
    if kind == "character.bound":
        if obj != key[2] or not data["persona_version"].strip():
            raise ValueError("invalid character binding")
        portrait, voice = data["portrait_id"], data["voice_id"]
        # Check again inside the write transaction in case either asset changed.
        if refs != (_active(conn, key, portrait, "image/")["event_id"],
                    _active(conn, key, voice, "audio/")["event_id"]):
            raise ValueError("stale asset reference")
        conn.execute("INSERT INTO characters VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (*version, data["persona_version"], portrait, voice, *refs))
        return
    if refs:
        raise ValueError("unexpected asset references")
    if kind == "asset.withdrawn":
        _active(conn, key, obj)
        conn.execute("INSERT INTO assets (event_id,principal,scope,character_id,object_id,"
                     "revision,occurred_at,withdrawn) VALUES (?,?,?,?,?,?,?,1)", version)
    elif kind == "asset.registered":
        _validate(data["root_kind"], data["relative_path"], data["media_type"],
                  data["authorization"], data["distributable"])
        if not re.fullmatch("[a-f0-9]{64}", data["sha256"]):
            raise ValueError("invalid asset digest")
        conn.execute("INSERT INTO assets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                     (*version, data["root_kind"], data["relative_path"], data["sha256"],
                      data["media_type"], data["authorization"], data["distributable"]))
    else:
        raise ValueError("unknown asset event")


class Assets:
    def register_asset(self, asset_id, *, root_kind, relative_path, media_type,
                       authorization, distributable=False, request_id, previous_event_id=None):
        name = _relative(relative_path)
        _validate(root_kind, name, media_type, authorization, distributable)
        _, digest = _file(self.host.roots, root_kind, name)
        data = dict(root_kind=root_kind, relative_path=name, sha256=digest,
                    media_type=media_type, authorization=authorization,
                    distributable=distributable)
        return self._write("asset.registered", asset_id, request_id, previous_event_id, data)

    def withdraw_asset(self, asset_id, *, request_id, previous_event_id):
        return self._write("asset.withdrawn", asset_id, request_id, previous_event_id, {})

    def _resolve(self, conn, asset_id, media_prefix=""):
        row = _active(conn, self.key, asset_id, media_prefix)
        path, digest = _file(self.host.roots, row["root_kind"], row["relative_path"])
        if digest != row["sha256"]:
            raise ValueError("asset digest mismatch")
        return dict(row, path=path)

    def resolve_asset(self, asset_id):
        with self._read() as conn:
            return self._resolve(conn, asset_id)

    def bind_character(self, character_id, persona_version, portrait_id, voice_id, *,
                       request_id, previous_event_id=None):
        if character_id != self.key[2] or persona_version not in self.host.personas:
            raise PermissionError("character or Persona not authorized")
        with self._read() as conn:
            refs = (self._resolve(conn, portrait_id, "image/")["event_id"],
                    self._resolve(conn, voice_id, "audio/")["event_id"])
        data = dict(persona_version=persona_version, portrait_id=portrait_id, voice_id=voice_id)
        return self._write("character.bound", character_id, request_id, previous_event_id, data, refs)

    def get_character(self, character_id):
        if character_id != self.key[2]:
            raise PermissionError("character not authorized")
        with self._read() as conn:
            row = _latest(conn, "characters", self.key, character_id)
            if row is None:
                return None
            if row["persona_version"] not in self.host.personas:
                raise PermissionError("Persona no longer approved")
            result = dict(row)
            for slot in ("portrait", "voice"):
                asset = self._resolve(conn, row[slot + "_id"])
                if asset["event_id"] != row[slot + "_event_id"]:
                    raise LookupError("character requires binding to the new asset revision")
                result[slot] = asset
            return result

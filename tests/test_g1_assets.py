import hashlib

import pytest

from events import EventStore
from g1 import Host, Memory


@pytest.fixture
def catalog(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    packs = tmp_path / "packs"
    packs.mkdir()
    (data / "p.png").write_bytes(b"portrait")
    (data / "v.wav").write_bytes(b"voice")
    (packs / "v.wav").write_bytes(b"licensed")
    roots = {"data": data, "timbre-packs": packs}
    with EventStore(":memory:") as store:
        def view(user="u", scope="s", char="c", personas=frozenset({"v1"}), allowed=roots):
            return Memory(store, Host(user, scope, char, roots=allowed, personas=personas))
        yield view, data


def register(memory, asset_id="p", name="p.png", media_type="image/png", **kwargs):
    return memory.register_asset(asset_id, root_kind="data", relative_path=name,
                                 media_type=media_type, authorization="owner",
                                 request_id=kwargs.pop("request_id", asset_id), **kwargs)


def bind(memory):
    portrait = register(memory)
    voice = register(memory, "v", "v.wav", "audio/wav")
    binding = memory.bind_character("c", "v1", "p", "v", request_id="bind")
    return portrait, voice, binding


def test_manifest_binding_replay_and_content_drift(catalog):
    view, data = catalog
    memory = view()
    assert memory.get_character("c") is None
    portrait, voice, binding = bind(memory)
    assert bind(memory) == (portrait, voice, binding)
    result = memory.get_character("c")
    assert result["portrait_event_id"] == portrait
    assert result["voice_event_id"] == voice
    assert result["voice"]["path"] == data / "v.wav"
    assert result["voice"]["sha256"] == hashlib.sha256(b"voice").hexdigest()
    (data / "v.wav").unlink()
    memory.rebuild()
    with pytest.raises(FileNotFoundError):
        memory.get_character("c")
    (data / "v.wav").write_bytes(b"replacement")
    with pytest.raises(ValueError, match="digest"):
        memory.resolve_asset("v")
    (data / "v.wav").write_bytes(b"voice")
    assert memory.get_character("c") == result


def test_withdrawal_and_reregistration_do_not_restore_old_binding(catalog):
    view, _ = catalog
    memory = view()
    portrait, voice, binding = bind(memory)
    deleted = memory.withdraw_asset("p", previous_event_id=portrait, request_id="delete")
    assert deleted == memory.withdraw_asset("p", previous_event_id=portrait, request_id="delete")
    with pytest.raises(LookupError):
        memory.resolve_asset("p")
    with pytest.raises(LookupError):
        memory.bind_character("c", "v1", "p", "v", request_id="again", previous_event_id=binding)
    new = register(memory, previous_event_id=deleted, request_id="new")
    memory.rebuild()
    with pytest.raises(LookupError):
        memory.get_character("c")
    with pytest.raises(ValueError, match="stale"):
        memory._write("character.bound", "c", "race", binding,
                      dict(persona_version="v1", portrait_id="p", voice_id="v"), (portrait, voice))
    memory.bind_character("c", "v1", "p", "v", request_id="again", previous_event_id=binding)
    assert memory.get_character("c")["portrait_event_id"] == new


def test_character_scope_and_authorization(catalog):
    view, _ = catalog
    memory = view()
    bind(memory)
    for other in (view(user="other"), view(scope="other"), view(char="other")):
        with pytest.raises(LookupError):
            other.resolve_asset("p")
    for other in (view(allowed={}), view(personas=frozenset()), view(char="other")):
        with pytest.raises(PermissionError):
            other.get_character("c")
    with pytest.raises(PermissionError):
        memory.bind_character("other", "v1", "p", "v", request_id="other")
    with pytest.raises(PermissionError):
        memory.bind_character("c", "v2", "p", "v", request_id="other")
    with pytest.raises(ValueError):
        memory.bind_character("c", "v1", "v", "p", request_id="wrong-media")


def test_path_and_license_checks(catalog):
    view, data = catalog
    memory = view()
    for name in ("../packs/v.wav", r"..\packs\v.wav", str(data / "p.png"),
                 "p.png:extra", "D:p.png", "nul", "a/.. /p.png", "", "."):
        with pytest.raises(ValueError):
            register(memory, name=name)
    with pytest.raises(ValueError):
        register(memory, name="p.png", media_type="audio/wav")
    asset = dict(root_kind="timbre-packs", relative_path="v.wav",
                 media_type="audio/wav", request_id="pack")
    with pytest.raises(PermissionError):
        memory.register_asset("v", authorization="personal use", **asset)
    with pytest.raises(PermissionError):
        memory.register_asset("v", authorization="", distributable=True, **asset)
    memory.register_asset("v", authorization="license #1", distributable=True, **asset)
    assert memory.resolve_asset("v")["distributable"] == 1

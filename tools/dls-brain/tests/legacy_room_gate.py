"""Let owner-free fixtures exercise lighting on the v4.3 baseline."""

from dls.config import RoomConfig


def enable_legacy_room_gate_bridge(monkeypatch):
    """Bypass the v4.3 room gate for lighting tests that exercise other rules.

    Cutover tests use the unmodified gate. The v4.4 room type needs no bridge.
    """
    if "owner" not in RoomConfig.__dataclass_fields__:
        return
    get_attribute = RoomConfig.__getattribute__

    def get_live_room_attribute(room, name):
        if name == "owner":
            return "brain"
        return get_attribute(room, name)

    monkeypatch.setattr(RoomConfig, "__getattribute__", get_live_room_attribute)

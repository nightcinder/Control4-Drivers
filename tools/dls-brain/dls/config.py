"""Load and validate the DLS 2 YAML configuration (spec section 10)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, time, timedelta
import logging
import math
from pathlib import Path
import re
from unicodedata import category
from typing import Any

import yaml

from dls.curve import (
    CurveError,
    LocationConfig,
    parse_hhmm,
    parse_time_expr,
    resolve_time_expr,
    validate_curve_year,
)

logger = logging.getLogger(__name__)

_DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(ms|s|m|h)$")
_DAY_NAMES = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}

_TOP_KEYS = {
    "shadow",
    "location",
    "wake",
    "home_if_occupied",
    "profiles",
    "rooms",
    "scenes",
    "sensors",
    "outdoor_estimate",
    "curtains",
    "vacation_jitter",
    "phone_alarm",
}
_LOCATION_KEYS = {"lat", "lon", "tz"}

_PROFILE_KEYS = {
    "hand",
    "daylight",
    "off_delay",
    "off_delay_held",
    "off_delay_night",
    "night_glide_from",
    "curve",
    "fixed_while_occupied",
    "interp",
    "start_fade",
    "end_fade",
    "cct",
    "max",
    "min_on",
    "hold",
}

_ROOM_KEYS = {
    "profile",
    "source",
    "sensors",
    "daylight",
    "lights",
    "arrival",
    "dls_key",
    "robot",
    "hours",
    "away_lamp",
    "wake",
    "enabled",
    "end_fade_raise",
}

_LIGHT_KEYS = {"id", "name", "max", "min_on"}
_DAYLIGHT_KEYS = {"dark", "bright", "own_light"}
_ROBOT_KEYS = {"name", "dark", "level", "own_light"}
_AWAY_LAMP_KEYS = {"light", "level", "until"}
_WAKE_ROOM_KEYS = {"days", "ramp", "level", "hold_until", "follow"}
_PHONE_ALARM_KEYS = {"window", "hold", "packages"}  # all required
_SENSOR_KEYS = {"host", "class", "presence", "pir"}
SENSOR_CLASSES = ("xy", "nopos", "nopos-nopir")

# Night-path rewrite (docs/presence-night-rewrite-spec.md v4.2, section 3.4): every key below is refused, wherever it
# appears (root, sensor, room, profile), with an error that names it and says it was removed.
_REMOVED_KEYS = {
    # pre-v1
    "on_evidence", "agree_window", "night_gate", "sensor_night", "stuck", "night_pir", "evidence",
    "static_trust", "track",
    # v1
    "entry_zones", "day_on", "probe", "unconfirmed_max", "still_max", "mask_dwell", "exit_grace_s",
    # v2
    "night", "frame_ms", "jump_max_m", "pir_pair_s", "confirm_travel_m", "reacq_radius_m", "handoff_s",
    "moving_min_m", "move_window_s", "no_evidence_grace_s", "position_missing_s", "long_hold_alert",
    "static", "targets", "ghost_masks",
    # v4
    "uncertain_off", "outdoor_lux",
}
# `presence` names a sensor's declared entity, so it is removed only as the v2 `presence:` block at the root,
# on a room and on a profile.
_REMOVED_BLOCKS = _REMOVED_KEYS | {"presence"}
_REMOVED_SENSOR = _REMOVED_KEYS
# v4: lux comes from the room's own sensor; a light is never disabled in config (OR11, OR13).
_REMOVED_DAYLIGHT = _REMOVED_KEYS | {"lux"}
_REMOVED_ROBOT = _REMOVED_KEYS | {"lux"}
_REMOVED_LIGHT = _REMOVED_KEYS | {"enabled"}
_OUTDOOR_ESTIMATE_KEYS = {"dark", "bright"}
# v4.3 (OR19): a curtain's openness is the Control4 level, 1:1. The level mapping keys are refused.
_REMOVED_CURTAIN = {"open_level", "closed_level"}
_CURTAIN_KEYS = {"id", "facing_deg", "open_at", "close_at", "glare_threshold", "glare_position"}
CURTAIN_DEFAULTS = {"open_at": "sunrise+15", "close_at": "sunset+30", "glare_threshold": 0.35, "glare_position": 25}
# v4.4 (OR25): the per-room `owner` is removed. A config that carries it anywhere is refused as a whole.
REMOVED_OWNER_MESSAGE = (
    "`owner` was removed (v4.4, OR25): go-live is whole house; "
    "set `shadow: false` and `DLS2_SHADOW_ONLY=0` instead"
)
# 2026-12-20: a vacant room fades off over 60 s (the longest single Control4 ramp), starting the moment it empties
# (there is no off delay). A hand level is remembered for this fade plus GRACE_AFTER_FADE.
VACANCY_FADE = timedelta(seconds=60)
GRACE_AFTER_FADE = timedelta(seconds=120)
# Owner decision 2026-12-21: one walk-in fade for the whole house. It is not a profile or room setting, and a person
# who comes back soon after leaving is a walk-in like any other (no slower return fade, no remembered level).
WALK_IN_FADE = timedelta(seconds=3)
DEFAULT_VACATION_JITTER = timedelta(minutes=15)


class ConfigError(ValueError):
    """Raised on invalid top-level/profile configuration."""


class RemovedKeyError(ConfigError):
    """The config carries a key the night-path rewrite removed (spec 3.4)."""


def _reject_removed(obj: Any, removed: set[str], label: str) -> None:
    if not isinstance(obj, dict):
        return
    for key in obj:
        if key in removed:
            inner = obj[key]
            detail = f" ({', '.join(sorted(str(k) for k in inner))})" if isinstance(inner, dict) and inner else ""
            raise RemovedKeyError(
                f"{label}: key '{key}'{detail} was removed by the presence night-path rewrite (v4.2); delete it"
            )


def _reject_owner(obj: Any, label: str) -> None:
    """Refuse `owner` wherever it appears (spec 3.4, OR25). The error names where it was found."""
    if isinstance(obj, dict):
        if "owner" in obj:
            raise RemovedKeyError(f"{label}: {REMOVED_OWNER_MESSAGE}")
        for key, child in obj.items():
            _reject_owner(child, f"{label} {key}" if label != "root" else str(key))
    elif isinstance(obj, list):
        for child in obj:
            _reject_owner(child, label)


def _owner_scan(data: dict[str, Any]) -> None:
    if "owner" in data:
        raise RemovedKeyError(f"root: {REMOVED_OWNER_MESSAGE}")
    for section, label in (("rooms", "room"), ("sensors", "sensor"), ("profiles", "profile"), ("curtains", "curtain")):
        block = data.get(section)
        if isinstance(block, dict):
            for name, child in block.items():
                _reject_owner(child, f"{label} {name}")
    for key, child in data.items():
        if key not in ("rooms", "sensors", "profiles", "curtains"):
            _reject_owner(child, str(key))


def _timedelta_or_config_error(amount: float, unit: str, raw: Any) -> timedelta:
    """Build a timedelta, or raise ConfigError when the value is not finite or too large to hold."""
    if not math.isfinite(amount):
        raise ConfigError(f"Duration is not a finite number or is out of range: {raw!r}")
    try:
        if unit == "ms":
            return timedelta(milliseconds=amount)
        if unit == "s":
            return timedelta(seconds=amount)
        if unit == "m":
            return timedelta(minutes=amount)
        if unit == "h":
            return timedelta(hours=amount)
    except OverflowError:
        raise ConfigError(f"Duration out of range: {raw!r}") from None
    raise ConfigError(f"Unknown duration unit: {raw!r}")


def parse_duration(raw: Any) -> timedelta:
    """Parse duration strings like '90s', '20m', '4h', '1000ms'.

    Every value that cannot become a timedelta (nan, inf, too large) raises ConfigError.
    """
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if raw < 0:
            raise ConfigError(f"Negative duration: {raw}")
        try:
            amount = float(raw)
        except OverflowError:
            raise ConfigError(f"Duration out of range: {raw!r}") from None
        return _timedelta_or_config_error(amount, "s", raw)
    if not isinstance(raw, str):
        raise ConfigError(f"Invalid duration: {raw!r}")
    m = _DURATION_RE.fullmatch(raw.strip())
    if not m:
        raise ConfigError(f"Invalid duration string: {raw!r}")
    return _timedelta_or_config_error(float(m.group(1)), m.group(2), raw)


@dataclass(frozen=True)
class ProfileConfig:
    name: str
    hand: str
    curve: list[tuple[str, float]]
    daylight: bool = False
    off_delay: timedelta = timedelta(0)  # 2026-12-20: no off delay; a vacant room starts its vacancy fade at once
    off_delay_held: timedelta | None = None
    off_delay_night: timedelta | None = None
    night_glide_from: time | None = None
    fixed_while_occupied: bool = False
    interp: str = "linear"
    start_fade: timedelta = timedelta(minutes=10)
    end_fade: timedelta = timedelta(minutes=5)
    cct: list[tuple[str, float]] | None = None
    max_level: int = 100
    min_on: int = 1
    hold: timedelta = timedelta(hours=4)


@dataclass(frozen=True)
class LightConfig:
    id: int
    room_id: str
    name: str = ""  # the light's Control4 name: alerts, logs and comments use it; the id is wire only (7.10)
    max_level: int = 100
    min_on: int = 1
    cct_range: tuple[int, int] | None = None


@dataclass(frozen=True)
class DaylightConfig:
    dark: float
    bright: float
    own_light: list[tuple[float, float]]


@dataclass(frozen=True)
class RobotConfig:
    name: str
    dark: float
    level: int
    own_light: list[tuple[float, float]] = field(default_factory=list)


@dataclass(frozen=True)
class AwayLampConfig:
    light_id: int
    level: int
    until: str


@dataclass(frozen=True)
class WakeRoomConfig:
    days: frozenset[int]
    ramp: timedelta
    level: int
    hold_until: time
    follow: str | None = None  # "phone_alarm": the phone's next alarm; there is no fallback schedule


@dataclass(frozen=True)
class PhoneAlarmConfig:
    """The house `phone_alarm` block: which phone alarms set the wake time (spec 8.3)."""

    window_start: time  # local wall clock, both ends inclusive
    window_end: time
    hold: timedelta  # the wake light holds this long after the alarm
    packages: frozenset[str]


@dataclass(frozen=True)
class RoomConfig:
    id: str
    profile: str
    source: str
    lights: list[LightConfig]
    sensors: list[str] = field(default_factory=list)
    daylight: DaylightConfig | None = None
    arrival: bool = False
    dls_key: str | None = None
    robot: RobotConfig | None = None
    hours: tuple[str, str] | None = None
    away_lamp: AwayLampConfig | None = None
    wake: WakeRoomConfig | None = None
    enabled: bool = True
    end_fade_raise: timedelta | None = timedelta(hours=1)


@dataclass(frozen=True)
class SensorConfig:
    """A radar/PIR sensor (spec 3.2). `presence` and `pir` are ESPHome binary_sensor object ids."""

    id: str
    host: str
    presence: str
    pir: str | None = None
    sensor_class: str = "xy"  # "xy" | "nopos" | "nopos-nopir"


@dataclass(frozen=True)
class CurtainConfig:
    """A curtain driven by the curtain module (spec 7.6). `name` is the curtain's Control4 name."""

    name: str
    facing_deg: float  # compass direction the window faces
    open_at: str = CURTAIN_DEFAULTS["open_at"]  # HH:MM or sunrise+-min / sunset+-min
    close_at: str = CURTAIN_DEFAULTS["close_at"]
    glare_threshold: float = CURTAIN_DEFAULTS["glare_threshold"]
    glare_position: int = CURTAIN_DEFAULTS["glare_position"]
    id: int | None = None  # the Control4 device id, used only on the actuator wire (spec 7.7); None: not wired


@dataclass(frozen=True)
class OutdoorEstimateConfig:
    """Open-Meteo outdoor lux estimate thresholds (spec 7.4): factor = (bright - estimate) / (bright - dark)."""

    dark: float
    bright: float


@dataclass(frozen=True)
class SceneConfig:
    room_key: str
    name: str
    rooms: list[str]
    levels: dict[int, int]


@dataclass
class HouseConfig:
    wake_workday: time
    wake_weekend: time
    home_if_occupied: list[str]
    profiles: dict[str, ProfileConfig]
    rooms: dict[str, RoomConfig]
    scenes: dict[str, dict[str, SceneConfig]]
    sensors: dict[str, SensorConfig]
    location: LocationConfig
    room_errors: dict[str, str] = field(default_factory=dict)
    alerts: list[str] = field(default_factory=list)
    shadow: bool = False
    outdoor_estimate: OutdoorEstimateConfig | None = None
    curtains: dict[str, CurtainConfig] = field(default_factory=dict)
    vacation_jitter: timedelta = DEFAULT_VACATION_JITTER
    phone_alarm: PhoneAlarmConfig | None = None

    def light_name(self, light_id: int) -> str:
        """The Control4 name of a light for alerts and logs (spec 7.10)."""
        light = self.lights_by_id.get(light_id)
        if light is not None and light.name:
            return light.name
        return "an unnamed light"

    @property
    def lights_by_id(self) -> dict[int, LightConfig]:
        out: dict[int, LightConfig] = {}
        for room in self.rooms.values():
            for lt in room.lights:
                out[lt.id] = lt
        return out

    @property
    def curtain_ids(self) -> dict[int, str]:
        """Wired curtains: Control4 device id -> curtain name (spec 7.7). A curtain without an `id` is not wired."""
        return {cfg.id: name for name, cfg in self.curtains.items() if cfg.id is not None}

    @property
    def watched_light_ids(self) -> list[int]:
        ids: list[int] = []
        for room in self.rooms.values():
            if not room.enabled:
                continue
            for lt in room.lights:
                ids.append(lt.id)
        return ids


def _check_keys(obj: dict[str, Any], allowed: set[str], label: str) -> None:
    unknown = set(obj.keys()) - allowed
    if unknown:
        raise ConfigError(f"Unknown key(s) in {label}: {sorted(unknown)}")


def _parse_curve(raw: Any, label: str, is_cct: bool = False) -> list[tuple[str, float]]:
    if not isinstance(raw, list) or not raw:
        raise ConfigError(f"{label} must be a non-empty list")
    out: list[tuple[str, float]] = []
    for entry in raw:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise ConfigError(f"Invalid anchor {entry!r} in {label}")
        expr, val = entry
        parse_time_expr(str(expr))
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ConfigError(f"Invalid anchor value {val!r} in {label}")
        fval = float(val)
        if is_cct:
            if fval <= 0:
                raise ConfigError(f"CCT must be > 0 in {label}, got {val}")
        else:
            if not (0 <= fval <= 100):
                raise ConfigError(f"Level must be 0..100 in {label}, got {val}")
        out.append((str(expr), fval))
    return out


def _parse_profile(
    name: str,
    raw: dict[str, Any],
    wake_workday: time,
    wake_weekend: time,
    location: LocationConfig,
) -> ProfileConfig:
    if not isinstance(raw, dict):
        raise ConfigError(f"Profile {name} must be a mapping")
    _check_keys(raw, _PROFILE_KEYS, f"profile {name}")
    hand = raw.get("hand")
    if hand not in ("full", "level"):
        raise ConfigError(f"Profile {name}: invalid hand {hand!r}")
    interp = raw.get("interp", "linear")
    if interp not in ("linear", "step"):
        raise ConfigError(f"Profile {name}: invalid interp {interp!r}")
    curve = _parse_curve(raw.get("curve"), f"profile {name}.curve")
    try:
        validate_curve_year(curve, wake_workday, wake_weekend, location=location)
    except CurveError as exc:
        raise ConfigError(f"Profile {name}.curve invalid: {exc}") from exc
    cct: list[tuple[str, float]] | None = None
    if "cct" in raw and raw["cct"] is not None:
        cct = _parse_curve(raw["cct"], f"profile {name}.cct", is_cct=True)
        try:
            validate_curve_year(cct, wake_workday, wake_weekend, location=location)
        except CurveError as exc:
            raise ConfigError(f"Profile {name}.cct invalid: {exc}") from exc

    ng_raw = raw.get("night_glide_from")
    ng_time = parse_hhmm(str(ng_raw)) if ng_raw is not None else None
    off_delay = parse_duration(raw.get("off_delay", "0s"))
    off_delay_held = (
        parse_duration(raw["off_delay_held"]) if "off_delay_held" in raw else None
    )
    off_delay_night = (
        parse_duration(raw["off_delay_night"]) if "off_delay_night" in raw else None
    )
    start_fade = parse_duration(raw.get("start_fade", "10m"))
    end_fade = parse_duration(raw.get("end_fade", "5m"))
    hold = parse_duration(raw.get("hold", "4h"))

    max_level = int(raw.get("max", 100))
    min_on = int(raw.get("min_on", 1))
    if not (0 <= max_level <= 100):
        raise ConfigError(f"Profile {name}: max out of range")
    if not (1 <= min_on <= 100):
        raise ConfigError(f"Profile {name}: min_on out of range")

    return ProfileConfig(
        name=name,
        hand=hand,
        curve=curve,
        daylight=bool(raw.get("daylight", False)),
        off_delay=off_delay,
        off_delay_held=off_delay_held,
        off_delay_night=off_delay_night,
        night_glide_from=ng_time,
        fixed_while_occupied=bool(raw.get("fixed_while_occupied", False)),
        interp=interp,
        start_fade=start_fade,
        end_fade=end_fade,
        cct=cct,
        max_level=max_level,
        min_on=min_on,
        hold=hold,
    )


def _scene_token(value: str) -> bool:
    return bool(value) and not any(ch.isspace() or category(ch) == "Cc" for ch in value)


def _parse_sensor(name: str, raw: dict[str, Any]) -> SensorConfig:
    if not isinstance(raw, dict):
        raise ConfigError(f"Sensor {name} must be a mapping")
    _check_keys(raw, _SENSOR_KEYS, f"sensor {name}")
    cls = raw.get("class")
    if cls not in SENSOR_CLASSES:
        raise ConfigError(f"Sensor {name}: class must be one of {', '.join(SENSOR_CLASSES)} (got {cls!r})")
    presence = raw.get("presence")
    if "host" not in raw or not isinstance(presence, str) or not presence:
        raise ConfigError(f"Sensor {name} missing host or presence")
    pir = raw.get("pir")
    if pir is not None and (not isinstance(pir, str) or not pir):
        raise ConfigError(f"Sensor {name}: invalid pir {pir!r}")
    if cls in ("xy", "nopos") and pir is None:
        raise ConfigError(f"Sensor {name}: class {cls} needs a pir entity")
    if cls == "nopos-nopir" and pir is not None:
        raise ConfigError(f"Sensor {name}: class nopos-nopir has no pir entity")
    return SensorConfig(id=name, host=str(raw["host"]), presence=presence, pir=pir, sensor_class=cls)


def _parse_own_light(raw: Any, label: str) -> list[tuple[float, float]]:
    if not isinstance(raw, list):
        raise ConfigError(f"{label}.own_light must be a list")
    table: list[tuple[float, float]] = []
    for point in raw:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ConfigError(f"{label}.own_light: invalid point {point!r}")
        level, lux = point
        if (
            type(level) not in (int, float) or not 0 <= level <= 100
            or type(lux) not in (int, float) or not 0 <= lux < float("inf")
        ):
            raise ConfigError(f"{label}.own_light: invalid point {point!r}")
        table.append((float(level), float(lux)))
    table.sort()
    if len({level for level, _ in table}) != len(table):
        raise ConfigError(f"{label}.own_light: duplicate level")
    return table


def _parse_phone_alarm(raw: Any) -> PhoneAlarmConfig:
    if not isinstance(raw, dict):
        raise ConfigError("phone_alarm must be a mapping")
    _check_keys(raw, _PHONE_ALARM_KEYS, "phone_alarm")
    missing = _PHONE_ALARM_KEYS - set(raw)
    if missing:
        raise ConfigError(f"phone_alarm: missing key(s) {sorted(missing)}")
    window = raw["window"]
    if not isinstance(window, list) or len(window) != 2 or not all(isinstance(end, str) for end in window):
        raise ConfigError("phone_alarm.window must be [\"HH:MM\", \"HH:MM\"]")
    start, end = (parse_hhmm(text) for text in window)
    if start >= end:
        raise ConfigError("phone_alarm.window: the start must be before the end")
    hold = parse_duration(raw["hold"])
    if hold <= timedelta(0):
        raise ConfigError("phone_alarm: hold must be greater than 0")
    packages = raw["packages"]
    if not isinstance(packages, list) or not packages or not all(isinstance(p, str) and p for p in packages):
        raise ConfigError("phone_alarm.packages must be a non-empty list of package names")
    return PhoneAlarmConfig(start, end, hold, frozenset(packages))


def _parse_room(
    room_id: str,
    raw: Any,
    profiles: dict[str, ProfileConfig],
    sensors: dict[str, SensorConfig],
    has_phone_alarm: bool = False,
) -> RoomConfig:
    if not isinstance(raw, dict):
        raise ConfigError(f"Room {room_id} must be a mapping")
    _reject_removed(raw, _REMOVED_BLOCKS, f"room {room_id}")
    _check_keys(raw, _ROOM_KEYS, f"room {room_id}")

    prof_name = raw.get("profile")
    if prof_name not in profiles:
        raise ConfigError(f"Room {room_id}: unknown profile {prof_name!r}")
    profile = profiles[prof_name]

    source = raw.get("source")
    if source not in ("sensor", "assumed"):
        raise ConfigError(f"Room {room_id}: invalid source {source!r}")

    raw_sensors = raw.get("sensors", [])
    if not isinstance(raw_sensors, list):
        raise ConfigError(f"Room {room_id}: sensors must be a list")
    for sid in raw_sensors:
        if sid not in sensors:
            raise ConfigError(f"Room {room_id}: unknown sensor {sid!r}")
    if source == "sensor" and not raw_sensors:
        raise ConfigError(f"Room {room_id}: sensor room must define sensors")

    raw_lights = raw.get("lights")
    if not isinstance(raw_lights, list) or not raw_lights:
        raise ConfigError(f"Room {room_id}: lights must be a non-empty list")
    lights: list[LightConfig] = []
    room_light_ids: set[int] = set()
    light_names: dict[int, str] = {}
    for item in raw_lights:
        # v4.4 (7.10): a light is `{ id, name }`; `name` is its Control4 name. A bare number is refused.
        if not isinstance(item, dict):
            raise ConfigError(f"Room {room_id}: every light must be {{ id, name }} with its Control4 name")
        _reject_removed(item, _REMOVED_LIGHT, f"room {room_id} light")
        _check_keys(item, _LIGHT_KEYS, f"room {room_id} light")
        if "id" not in item or isinstance(item["id"], bool) or not isinstance(item["id"], int):
            raise ConfigError(f"Room {room_id}: a light entry has no valid id")
        lid = item["id"]
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"Room {room_id}: a light has no name (every light needs its Control4 name)")
        name = name.strip()
        try:
            max_lvl = int(item.get("max", 100))
            min_on = int(item.get("min_on", profile.min_on))
        except (TypeError, ValueError):
            raise ConfigError(f"Room {room_id}: light {name} max or min_on is not a number") from None
        if lid in room_light_ids:
            raise ConfigError(f"Room {room_id}: light {name} is listed twice")
        if not (0 <= max_lvl <= 100) or not (1 <= min_on <= 100):
            raise ConfigError(f"Room {room_id}: light {name} level bounds invalid (max 0..100, min_on 1..100)")
        room_light_ids.add(lid)
        light_names[lid] = name
        lights.append(
            LightConfig(
                id=lid,
                room_id=room_id,
                name=name,
                max_level=max_lvl,
                min_on=min_on,
                cct_range=(2500, 9000) if profile.cct is not None else None,
            )
        )

    daylight_cfg: DaylightConfig | None = None
    if "daylight" in raw and raw["daylight"] is not None:
        dl = raw["daylight"]
        if not isinstance(dl, dict):
            raise ConfigError(f"Room {room_id}: daylight must be a mapping")
        _reject_removed(dl, _REMOVED_DAYLIGHT, f"room {room_id}.daylight")
        _check_keys(dl, _DAYLIGHT_KEYS, f"room {room_id}.daylight")
        dark = float(dl["dark"])
        bright = float(dl["bright"])
        if bright <= dark:
            raise ConfigError(f"Room {room_id}.daylight: bright must be > dark")
        daylight_cfg = DaylightConfig(
            dark=dark, bright=bright,
            own_light=_parse_own_light(dl.get("own_light", []), f"Room {room_id}.daylight"),
        )

    robot_cfg: RobotConfig | None = None
    if "robot" in raw and raw["robot"] is not None:
        rb = raw["robot"]
        if not isinstance(rb, dict):
            raise ConfigError(f"Room {room_id}: robot must be a mapping")
        _reject_removed(rb, _REMOVED_ROBOT, f"room {room_id}.robot")
        _check_keys(rb, _ROBOT_KEYS, f"room {room_id}.robot")
        lvl = int(rb["level"])
        if not (0 <= lvl <= 100):
            raise ConfigError(f"Room {room_id}.robot: invalid level {lvl}")
        robot_cfg = RobotConfig(
            name=str(rb["name"]),
            dark=float(rb["dark"]),
            level=lvl,
            own_light=_parse_own_light(rb.get("own_light", []), f"Room {room_id}.robot"),
        )

    if daylight_cfg and robot_cfg:
        if not daylight_cfg.own_light and robot_cfg.own_light:
            daylight_cfg = replace(daylight_cfg, own_light=robot_cfg.own_light)
        elif not robot_cfg.own_light and daylight_cfg.own_light:
            robot_cfg = replace(robot_cfg, own_light=daylight_cfg.own_light)

    hours_cfg: tuple[str, str] | None = None
    if "hours" in raw and raw["hours"] is not None:
        h_str = str(raw["hours"])
        if ".." not in h_str:
            raise ConfigError(f"Room {room_id}: hours must be 'start..end'")
        start_e, end_e = [p.strip() for p in h_str.split("..", 1)]
        parse_time_expr(start_e)
        parse_time_expr(end_e)
        hours_cfg = (start_e, end_e)
    elif source == "assumed":
        raise ConfigError(f"Room {room_id}: assumed room requires hours")

    away_cfg: AwayLampConfig | None = None
    if "away_lamp" in raw and raw["away_lamp"] is not None:
        al = raw["away_lamp"]
        if not isinstance(al, dict):
            raise ConfigError(f"Room {room_id}: away_lamp must be a mapping")
        _check_keys(al, _AWAY_LAMP_KEYS, f"room {room_id}.away_lamp")
        al_lid = int(al["light"])
        if al_lid not in room_light_ids:
            raise ConfigError(f"Room {room_id}.away_lamp: the light is not one of this room's lights")
        al_lvl = int(al["level"])
        if not (0 <= al_lvl <= 100):
            raise ConfigError(f"Room {room_id}.away_lamp: invalid level {al_lvl}")
        until = str(al["until"])
        parse_time_expr(until)
        away_cfg = AwayLampConfig(light_id=al_lid, level=al_lvl, until=until)

    wake_cfg: WakeRoomConfig | None = None
    if "wake" in raw and raw["wake"] is not None:
        wk = raw["wake"]
        if not isinstance(wk, dict):
            raise ConfigError(f"Room {room_id}: wake must be a mapping")
        _check_keys(wk, _WAKE_ROOM_KEYS, f"room {room_id}.wake")
        if "follow" in wk:
            if wk["follow"] != "phone_alarm":
                raise ConfigError(f"Room {room_id}.wake: follow must be phone_alarm, got {wk['follow']!r}")
            if not has_phone_alarm:
                raise ConfigError(f"Room {room_id}.wake: follow needs the house phone_alarm block")
            if "days" in wk:
                raise ConfigError(f"Room {room_id}.wake: days is not used with follow: phone_alarm")
            if "hold_until" not in wk:
                raise ConfigError(f"Room {room_id}.wake: hold_until is required")
        days_raw = wk.get("days", [])
        days: set[int] = set()
        for dn in days_raw:
            key = str(dn).lower()
            if key not in _DAY_NAMES:
                raise ConfigError(f"Room {room_id}.wake: unknown day {dn!r}")
            days.add(_DAY_NAMES[key])
        ramp = parse_duration(wk["ramp"])
        w_lvl = int(wk["level"])
        if not (1 <= w_lvl <= 100):
            raise ConfigError(f"Room {room_id}.wake: invalid level {w_lvl}")
        hold_until = parse_hhmm(str(wk["hold_until"]))
        wake_cfg = WakeRoomConfig(
            days=frozenset(days), ramp=ramp, level=w_lvl, hold_until=hold_until, follow=wk.get("follow")
        )

    if "end_fade_raise" in raw and hours_cfg is None:
        raise ConfigError(f"Room {room_id}: end_fade_raise requires hours (an assumed room or a fallback schedule)")
    end_fade_raise = raw.get("end_fade_raise", "1h")

    return RoomConfig(
        id=room_id,
        profile=prof_name,
        source=source,
        lights=lights,
        sensors=list(raw_sensors),
        daylight=daylight_cfg,
        arrival=bool(raw.get("arrival", False)),
        dls_key=str(raw["dls_key"]) if raw.get("dls_key") is not None else None,
        robot=robot_cfg,
        hours=hours_cfg,
        away_lamp=away_cfg,
        wake=wake_cfg,
        enabled=bool(raw.get("enabled", True)),
        end_fade_raise=None if end_fade_raise == "stay" else parse_duration(end_fade_raise),
    )


def _parse_curtain(name: str, raw: Any, wake_workday: time, wake_weekend: time, location: LocationConfig) -> CurtainConfig:
    if not isinstance(raw, dict):
        raise ConfigError("must be a mapping")
    _check_keys(raw, _CURTAIN_KEYS, f"curtain {name}")
    facing = raw.get("facing_deg")
    if type(facing) not in (int, float) or not 0 <= facing <= 360:
        raise ConfigError("facing_deg must be a compass direction from 0 to 360")
    device_id = raw.get("id")
    if device_id is not None and (type(device_id) is not int or device_id <= 0):
        raise ConfigError("id must be the curtain's Control4 device id (a positive integer)")
    values = {**CURTAIN_DEFAULTS, **{k: v for k, v in raw.items() if k not in ("facing_deg", "id")}}
    for key in ("open_at", "close_at"):
        expr = str(values[key])
        try:
            kind, _ = parse_time_expr(expr)
        except CurveError as exc:
            raise ConfigError(f"{key}: {exc}") from None
        if kind == "wake":
            raise ConfigError(f"{key} must be HH:MM or sunrise/sunset plus or minus minutes")
        values[key] = expr
    threshold, position = values["glare_threshold"], values["glare_position"]
    if type(threshold) not in (int, float) or not 0 < threshold < float("inf"):
        raise ConfigError("glare_threshold must be a positive number")
    if type(position) is not int or not 0 <= position <= 100:
        raise ConfigError("glare_position must be an integer from 0 to 100")
    # `close_at` must be later than `open_at` on the same day, all year (times do not wrap past midnight).
    day = date(2027, 1, 1)
    for _ in range(0, 366, 4):
        opens = resolve_time_expr(values["open_at"], day, wake_workday, wake_weekend, location=location)
        closes = resolve_time_expr(values["close_at"], day, wake_workday, wake_weekend, location=location)
        if not (opens.date() == day == closes.date() and opens < closes):
            raise ConfigError(f"close_at must be later than open_at on {day.isoformat()}")
        day += timedelta(days=4)
    return CurtainConfig(name, float(facing), values["open_at"], values["close_at"], float(threshold), position,
                         device_id)


def _reject_nonzero_off_delay(raw: Any, label: str) -> None:
    if not isinstance(raw, dict):
        return
    for key in ("off_delay", "off_delay_held", "off_delay_night"):
        if key not in raw or raw[key] is None:
            continue
        try:
            delay = parse_duration(raw[key])
        except ConfigError:
            continue  # the per-profile or per-room parsing refuses this value for its own item only
        if delay > timedelta(0):
            raise ConfigError(f"{label}: {key} above 0 is not supported")


def _parse_location(raw: Any) -> LocationConfig:
    if not isinstance(raw, dict):
        raise ConfigError("location must be a mapping with lat, lon, and tz")
    _check_keys(raw, _LOCATION_KEYS, "location")
    missing = sorted(_LOCATION_KEYS - set(raw))
    if missing:
        raise ConfigError(f"location: missing required key(s) {missing}")
    try:
        return LocationConfig(lat=raw["lat"], lon=raw["lon"], tz_name=raw["tz"])
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def load_config_dict(
    data: dict[str, Any],
    location: LocationConfig | None = None,
) -> HouseConfig:
    """Validate and load configuration from a parsed YAML dictionary."""
    if not isinstance(data, dict):
        raise ConfigError("Config root must be a mapping")
    _owner_scan(data)
    _reject_removed(data, _REMOVED_BLOCKS, "root")
    for section in ("sensors", "rooms", "profiles", "scenes"):
        if data.get(section) is not None and not isinstance(data[section], dict):
            raise ConfigError(f"{section} must be a mapping")
    for sid, sraw in (data.get("sensors") or {}).items():
        _reject_removed(sraw, _REMOVED_SENSOR, f"sensor {sid}")
    for rid, rraw in (data.get("rooms") or {}).items():
        _reject_removed(rraw, _REMOVED_BLOCKS, f"room {rid}")
        _reject_nonzero_off_delay(rraw, f"room {rid}")
    for pid, praw in (data.get("profiles") or {}).items():
        _reject_removed(praw, _REMOVED_BLOCKS, f"profile {pid}")
        _reject_nonzero_off_delay(praw, f"profile {pid}")
    _check_keys(data, _TOP_KEYS, "root")
    if location is not None:
        if not isinstance(location, LocationConfig):
            raise ConfigError(f"location must be a LocationConfig, got {type(location).__name__}")
        resolved_location = location
    elif "location" in data and data["location"] is not None:
        resolved_location = _parse_location(data["location"])
    else:
        raise ConfigError("location is required: set top-level 'location: { lat, lon, tz }' in house config")
    location = resolved_location
    if data.get("curtains") is not None and not isinstance(data["curtains"], dict):
        raise ConfigError("curtains must be a mapping")
    for cname, craw in (data.get("curtains") or {}).items():
        _reject_removed(craw, _REMOVED_CURTAIN, f"curtain {cname}")

    shadow = data.get("shadow", False)
    if not isinstance(shadow, bool):
        raise ConfigError("shadow must be a boolean")
    vacation_jitter = DEFAULT_VACATION_JITTER
    if data.get("vacation_jitter") is not None:
        vacation_jitter = parse_duration(data["vacation_jitter"])

    outdoor_estimate = None
    estimate_raw = data.get("outdoor_estimate")
    if estimate_raw is not None:
        if not isinstance(estimate_raw, dict):
            raise ConfigError("outdoor_estimate must be a mapping")
        _check_keys(estimate_raw, _OUTDOOR_ESTIMATE_KEYS, "outdoor_estimate")
        dark = estimate_raw.get("dark")
        bright = estimate_raw.get("bright")
        if (
            type(dark) not in (int, float) or type(bright) not in (int, float)
            or not 0 <= dark < bright < float("inf")
        ):
            raise ConfigError("outdoor_estimate thresholds must satisfy 0 <= dark < bright")
        outdoor_estimate = OutdoorEstimateConfig(float(dark), float(bright))

    wake_raw = data.get("wake", {})
    if not isinstance(wake_raw, dict) or "workday" not in wake_raw or "weekend" not in wake_raw:
        raise ConfigError("wake must define workday and weekend")
    wake_workday = parse_hhmm(str(wake_raw["workday"]))
    wake_weekend = parse_hhmm(str(wake_raw["weekend"]))

    phone_alarm_raw = data.get("phone_alarm")
    phone_alarm = _parse_phone_alarm(phone_alarm_raw) if phone_alarm_raw is not None else None

    alerts: list[str] = []
    curtains: dict[str, CurtainConfig] = {}
    for cname, craw in (data.get("curtains") or {}).items():
        try:
            curtains[str(cname)] = _parse_curtain(str(cname), craw, wake_workday, wake_weekend, location)
        except (ConfigError, ValueError) as exc:
            alerts.append(f"Refused curtain {cname}: {exc}")
    sensors: dict[str, SensorConfig] = {}
    host_owner: dict[str, str] = {}
    for sid, sraw in (data.get("sensors") or {}).items():
        try:
            sensor = _parse_sensor(str(sid), sraw)
            if sensor.host in host_owner:
                raise ConfigError(
                    f"host {sensor.host} is already declared by sensor {host_owner[sensor.host]} (duplicate host)"
                )
        except ConfigError as exc:
            alerts.append(f"Refused sensor {sid}: {exc}")
            continue
        host_owner[sensor.host] = str(sid)
        sensors[str(sid)] = sensor

    profiles: dict[str, ProfileConfig] = {}
    profile_errors: dict[str, str] = {}
    for pid, praw in (data.get("profiles") or {}).items():
        try:
            profiles[str(pid)] = _parse_profile(
                str(pid), praw, wake_workday, wake_weekend, location
            )
        except (ValueError, TypeError) as exc:
            profile_errors[str(pid)] = str(exc)

    rooms: dict[str, RoomConfig] = {}
    room_errors: dict[str, str] = {}
    seen_lights: dict[int, str] = {}
    seen_names: dict[int, str] = {}
    refused_lights: set[int] = set()

    for rid, rraw in (data.get("rooms") or {}).items():
        rid_str = str(rid)
        try:
            if isinstance(rraw, dict) and str(rraw.get("profile")) in profile_errors:
                profile = str(rraw["profile"])
                raise ConfigError(f"Profile {profile}: {profile_errors[profile]}")
            room = _parse_room(rid_str, rraw, profiles, sensors, phone_alarm is not None)
            for lt in room.lights:
                if lt.id in seen_lights:
                    raise ConfigError(
                        f"Room {rid_str}: light {lt.name} is already in room {seen_lights[lt.id]}"
                    )
            for lt in room.lights:
                seen_lights[lt.id] = rid_str
                seen_names[lt.id] = lt.name
            rooms[rid_str] = room
        except ConfigError as exc:
            if isinstance(rraw, dict) and isinstance(rraw.get("lights"), list):
                for item in rraw["lights"]:
                    light_id = item.get("id") if isinstance(item, dict) else item
                    if type(light_id) is int:
                        refused_lights.add(light_id)
            msg = f"Refused room {rid_str}: {exc}"
            logger.error(msg)
            room_errors[rid_str] = str(exc)
            alerts.append(msg)

    home_if_occupied = [
        str(r) for r in (data.get("home_if_occupied") or []) if str(r) in rooms
    ]

    all_light_ids = set(seen_lights.keys())
    scenes: dict[str, dict[str, SceneConfig]] = {}
    for room_key, sgroup in (data.get("scenes") or {}).items():
        if not _scene_token(str(room_key)):
            alerts.append(f"Refused scene group {room_key!r}: ROOM must be a single token")
            continue
        if not isinstance(sgroup, dict) or "rooms" not in sgroup:
            raise ConfigError(f"Scene group {room_key} must define 'rooms'")
        srooms = [str(r) for r in sgroup["rooms"]]
        for sr in srooms:
            if sr not in rooms and sr not in room_errors:
                raise ConfigError(f"Scene group {room_key}: unknown room {sr!r}")
        scenes[str(room_key)] = {}
        for sname, smap in sgroup.items():
            if sname == "rooms":
                continue
            if not _scene_token(str(sname)):
                alerts.append(f"Refused scene {room_key}.{sname!r}: SCENE must be a single token")
                continue
            if not isinstance(smap, dict):
                raise ConfigError(f"Scene {room_key}.{sname} must be a mapping")
            levels: dict[int, int] = {}
            for lid_raw, lvl_raw in smap.items():
                lid = int(lid_raw)
                lvl = int(lvl_raw)
                if lid in refused_lights and lid not in all_light_ids:
                    continue
                if lid not in all_light_ids:
                    # Scenes carry wire ids; an id no room lists has no name to give.
                    raise ConfigError(f"Scene {room_key}.{sname}: light id {lid} is in no room")
                if not (0 <= lvl <= 100):
                    raise ConfigError(f"Scene {room_key}.{sname}: level for {seen_names[lid]} out of range")
                levels[lid] = lvl
            scenes[str(room_key)][str(sname)] = SceneConfig(
                room_key=str(room_key),
                name=str(sname),
                rooms=[r for r in srooms if r in rooms],
                levels=levels,
            )

    return HouseConfig(
        wake_workday=wake_workday,
        wake_weekend=wake_weekend,
        home_if_occupied=home_if_occupied,
        profiles=profiles,
        rooms=rooms,
        scenes=scenes,
        sensors=sensors,
        room_errors=room_errors,
        alerts=alerts,
        location=location,
        shadow=shadow,
        outdoor_estimate=outdoor_estimate,
        curtains=curtains,
        vacation_jitter=vacation_jitter,
        phone_alarm=phone_alarm,
    )


def load_config(
    path: str | Path,
    location: LocationConfig | None = None,
) -> HouseConfig:
    """Load and validate house configuration from a YAML file."""
    p = Path(path)
    with p.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return load_config_dict(data, location=location)

"""Load and validate the DLS 2 YAML configuration (spec section 10)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import time, timedelta
import logging
from pathlib import Path
import re
from unicodedata import category
from typing import Any

import yaml

from dls.curve import (
    CurveError,
    DEFAULT_LOCATION,
    LocationConfig,
    parse_hhmm,
    parse_time_expr,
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
    "wake",
    "home_if_occupied",
    "profiles",
    "rooms",
    "scenes",
    "sensors",
    "sensor_night",
    "on_evidence",
    "outdoor_lux",
}

_PROFILE_KEYS = {
    "hand",
    "daylight",
    "off_delay",
    "off_delay_held",
    "off_delay_night",
    "uncertain_off",
    "fade_in",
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
    "owner",
    "end_fade_raise",
}

_LIGHT_KEYS = {"id", "enabled", "max", "min_on"}
_DAYLIGHT_KEYS = {"lux", "dark", "bright", "own_light"}
_ROBOT_KEYS = {"name", "lux", "dark", "level", "own_light"}
_AWAY_LAMP_KEYS = {"light", "level", "until"}
_WAKE_ROOM_KEYS = {"days", "ramp", "level", "hold_until"}
_SENSOR_KEYS = {"host", "presence", "pir", "track", "night_pir", "evidence", "static_trust"}
_SENSOR_NIGHT_KEYS = {"from", "to", "stuck"}
_ON_EVIDENCE_KEYS = {"agree_window", "night_gate"}
_OUTDOOR_LUX_KEYS = {"sensor", "dark", "bright"}


class ConfigError(ValueError):
    """Raised on invalid top-level/profile configuration."""


def parse_duration(raw: Any) -> timedelta:
    """Parse duration strings like '90s', '20m', '4h', '1000ms'."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if raw < 0:
            raise ConfigError(f"Negative duration: {raw}")
        return timedelta(seconds=float(raw))
    if not isinstance(raw, str):
        raise ConfigError(f"Invalid duration: {raw!r}")
    m = _DURATION_RE.fullmatch(raw.strip())
    if not m:
        raise ConfigError(f"Invalid duration string: {raw!r}")
    val = float(m.group(1))
    unit = m.group(2)
    if unit == "ms":
        return timedelta(milliseconds=val)
    if unit == "s":
        return timedelta(seconds=val)
    if unit == "m":
        return timedelta(minutes=val)
    if unit == "h":
        return timedelta(hours=val)
    raise ConfigError(f"Unknown duration unit: {raw!r}")


@dataclass(frozen=True)
class ProfileConfig:
    name: str
    hand: str
    curve: list[tuple[str, float]]
    daylight: bool = False
    off_delay: timedelta = timedelta(minutes=20)
    off_delay_held: timedelta | None = None
    off_delay_night: timedelta | None = None
    uncertain_off: timedelta = timedelta(minutes=60)
    fade_in: timedelta = timedelta(seconds=2)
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
    enabled: bool = True
    max_level: int = 100
    min_on: int = 1
    cct_range: tuple[int, int] | None = None


@dataclass(frozen=True)
class DaylightConfig:
    lux_sensor: str
    dark: float
    bright: float
    own_light: list[tuple[float, float]]


@dataclass(frozen=True)
class RobotConfig:
    name: str
    lux_sensor: str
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
    owner: str = "dls"
    end_fade_raise: timedelta | None = timedelta(hours=1)

    @property
    def enabled_lights(self) -> list[LightConfig]:
        return [lt for lt in self.lights if lt.enabled]


@dataclass(frozen=True)
class SensorConfig:
    id: str
    host: str
    presence: str
    pir: str | None = None
    track: str | None = None
    night_pir_ignore: bool = False
    evidence: frozenset[str] = frozenset()
    static_trust: timedelta | None = None


@dataclass(frozen=True)
class SensorNightConfig:
    from_time: time
    to_time: time
    stuck: timedelta


@dataclass(frozen=True)
class OnEvidenceConfig:
    agree_window: timedelta = timedelta(seconds=5)
    night_gate: timedelta = timedelta(seconds=60)


@dataclass(frozen=True)
class OutdoorLuxConfig:
    sensor: str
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
    sensor_night: SensorNightConfig | None
    room_errors: dict[str, str] = field(default_factory=dict)
    alerts: list[str] = field(default_factory=list)
    location: LocationConfig = DEFAULT_LOCATION
    shadow: bool = False
    on_evidence: OnEvidenceConfig = field(default_factory=OnEvidenceConfig)
    outdoor_lux: OutdoorLuxConfig | None = None

    @property
    def lights_by_id(self) -> dict[int, LightConfig]:
        out: dict[int, LightConfig] = {}
        for room in self.rooms.values():
            for lt in room.lights:
                out[lt.id] = lt
        return out

    @property
    def watched_light_ids(self) -> list[int]:
        ids: list[int] = []
        for room in self.rooms.values():
            if not room.enabled or (not self.shadow and room.owner != "brain"):
                continue
            for lt in room.lights:
                if lt.enabled:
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
    off_delay = parse_duration(raw.get("off_delay", "20m"))
    off_delay_held = (
        parse_duration(raw["off_delay_held"]) if "off_delay_held" in raw else None
    )
    uncertain_off = parse_duration(raw.get("uncertain_off", "60m"))
    fade_in = parse_duration(raw.get("fade_in", "2s"))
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
        off_delay_night=(
            parse_duration(raw["off_delay_night"]) if "off_delay_night" in raw else None
        ),
        uncertain_off=uncertain_off,
        fade_in=fade_in,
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
    presence = raw.get("presence")
    if "host" not in raw or not isinstance(presence, str) or not presence:
        raise ConfigError(f"Sensor {name} missing host or presence")
    np = raw.get("night_pir")
    if np is not None and np not in ("ignore", "allow"):
        raise ConfigError(f"Sensor {name}: invalid night_pir {np!r}")
    pir = str(raw["pir"]) if raw.get("pir") is not None else None
    track = str(raw["track"]) if raw.get("track") is not None else None
    evidence = raw.get("evidence", ["track"] if track else ["pir"] if pir else [])
    available = [input_name for input_name, signal in (("pir", pir), ("track", track)) if signal]
    if not isinstance(evidence, list) or any(signal not in available for signal in evidence):
        raise ConfigError(f"Sensor {name}: evidence must list configured PIR or track inputs")
    static_trust = raw.get("static_trust")
    return SensorConfig(
        id=name,
        host=str(raw["host"]),
        presence=presence,
        pir=pir,
        track=track,
        night_pir_ignore=(np == "ignore"),
        evidence=frozenset(evidence),
        static_trust=parse_duration(static_trust) if static_trust is not None else None,
    )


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


def _parse_room(
    room_id: str,
    raw: Any,
    profiles: dict[str, ProfileConfig],
    sensors: dict[str, SensorConfig],
) -> RoomConfig:
    if not isinstance(raw, dict):
        raise ConfigError(f"Room {room_id} must be a mapping")
    _check_keys(raw, _ROOM_KEYS, f"room {room_id}")

    prof_name = raw.get("profile")
    if prof_name not in profiles:
        raise ConfigError(f"Room {room_id}: unknown profile {prof_name!r}")
    profile = profiles[prof_name]

    source = raw.get("source")
    if source not in ("sensor", "assumed"):
        raise ConfigError(f"Room {room_id}: invalid source {source!r}")

    owner = raw.get("owner", "dls")
    if owner not in ("brain", "dls"):
        raise ConfigError(f"Room {room_id}: invalid owner {owner!r}")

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
    for item in raw_lights:
        if isinstance(item, int) and not isinstance(item, bool):
            lid = item
            enabled = True
            max_lvl = 100
            min_on = profile.min_on
        elif isinstance(item, dict):
            _check_keys(item, _LIGHT_KEYS, f"room {room_id} light")
            if "id" not in item or isinstance(item["id"], bool) or not isinstance(item["id"], int):
                raise ConfigError(f"Room {room_id}: invalid light entry {item!r}")
            lid = item["id"]
            enabled = bool(item.get("enabled", True))
            max_lvl = int(item.get("max", 100))
            min_on = int(item.get("min_on", profile.min_on))
        else:
            raise ConfigError(f"Room {room_id}: invalid light entry {item!r}")
        if lid in room_light_ids:
            raise ConfigError(f"Room {room_id}: duplicate light {lid}")
        if not (0 <= max_lvl <= 100) or not (1 <= min_on <= 100):
            raise ConfigError(f"Room {room_id}: light {lid} level bounds invalid")
        room_light_ids.add(lid)
        lights.append(
            LightConfig(
                id=lid,
                room_id=room_id,
                enabled=enabled,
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
        _check_keys(dl, _DAYLIGHT_KEYS, f"room {room_id}.daylight")
        lux_s = dl.get("lux")
        if lux_s not in sensors:
            raise ConfigError(f"Room {room_id}.daylight: unknown sensor {lux_s!r}")
        dark = float(dl["dark"])
        bright = float(dl["bright"])
        if bright <= dark:
            raise ConfigError(f"Room {room_id}.daylight: bright must be > dark")
        daylight_cfg = DaylightConfig(
            lux_sensor=lux_s, dark=dark, bright=bright,
            own_light=_parse_own_light(dl.get("own_light", []), f"Room {room_id}.daylight"),
        )

    robot_cfg: RobotConfig | None = None
    if "robot" in raw and raw["robot"] is not None:
        rb = raw["robot"]
        if not isinstance(rb, dict):
            raise ConfigError(f"Room {room_id}: robot must be a mapping")
        _check_keys(rb, _ROBOT_KEYS, f"room {room_id}.robot")
        lux_s = rb.get("lux")
        if lux_s not in sensors:
            raise ConfigError(f"Room {room_id}.robot: unknown sensor {lux_s!r}")
        lvl = int(rb["level"])
        if not (0 <= lvl <= 100):
            raise ConfigError(f"Room {room_id}.robot: invalid level {lvl}")
        robot_cfg = RobotConfig(
            name=str(rb["name"]),
            lux_sensor=lux_s,
            dark=float(rb["dark"]),
            level=lvl,
            own_light=_parse_own_light(rb.get("own_light", []), f"Room {room_id}.robot"),
        )

    if daylight_cfg and robot_cfg and daylight_cfg.lux_sensor == robot_cfg.lux_sensor:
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
            raise ConfigError(f"Room {room_id}.away_lamp: unknown light {al_lid}")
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
            days=frozenset(days), ramp=ramp, level=w_lvl, hold_until=hold_until
        )

    if "end_fade_raise" in raw and source != "assumed":
        raise ConfigError(f"Room {room_id}: end_fade_raise requires an assumed room")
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
        owner=owner,
        end_fade_raise=None if end_fade_raise == "stay" else parse_duration(end_fade_raise),
    )


def load_config_dict(
    data: dict[str, Any],
    location: LocationConfig = DEFAULT_LOCATION,
) -> HouseConfig:
    """Validate and load configuration from a parsed YAML dictionary."""
    if not isinstance(data, dict):
        raise ConfigError("Config root must be a mapping")
    _check_keys(data, _TOP_KEYS, "root")

    shadow = data.get("shadow", False)
    if not isinstance(shadow, bool):
        raise ConfigError("shadow must be a boolean")

    evidence_raw = data.get("on_evidence", {})
    if not isinstance(evidence_raw, dict):
        raise ConfigError("on_evidence must be a mapping")
    _check_keys(evidence_raw, _ON_EVIDENCE_KEYS, "on_evidence")
    on_evidence = OnEvidenceConfig(
        agree_window=parse_duration(evidence_raw.get("agree_window", "5s")),
        night_gate=parse_duration(evidence_raw.get("night_gate", "60s")),
    )

    outdoor_lux = None
    outdoor_raw = data.get("outdoor_lux")
    if outdoor_raw is not None:
        if not isinstance(outdoor_raw, dict):
            raise ConfigError("outdoor_lux must be a mapping")
        _check_keys(outdoor_raw, _OUTDOOR_LUX_KEYS, "outdoor_lux")
        sensor = outdoor_raw.get("sensor")
        dark = outdoor_raw.get("dark")
        bright = outdoor_raw.get("bright")
        if not isinstance(sensor, str) or not sensor:
            raise ConfigError("outdoor_lux must name a sensor")
        if (
            type(dark) not in (int, float) or type(bright) not in (int, float)
            or not 0 <= dark < bright < float("inf")
        ):
            raise ConfigError("outdoor_lux thresholds must satisfy 0 <= dark < bright")
        outdoor_lux = OutdoorLuxConfig(sensor, float(dark), float(bright))

    wake_raw = data.get("wake", {})
    if not isinstance(wake_raw, dict) or "workday" not in wake_raw or "weekend" not in wake_raw:
        raise ConfigError("wake must define workday and weekend")
    wake_workday = parse_hhmm(str(wake_raw["workday"]))
    wake_weekend = parse_hhmm(str(wake_raw["weekend"]))

    alerts: list[str] = []
    sensors: dict[str, SensorConfig] = {}
    for sid, sraw in (data.get("sensors") or {}).items():
        try:
            sensors[str(sid)] = _parse_sensor(str(sid), sraw)
        except ConfigError as exc:
            alerts.append(f"Refused sensor {sid}: {exc}")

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
    refused_lights: set[int] = set()

    for rid, rraw in (data.get("rooms") or {}).items():
        rid_str = str(rid)
        try:
            if isinstance(rraw, dict) and str(rraw.get("profile")) in profile_errors:
                profile = str(rraw["profile"])
                raise ConfigError(f"Profile {profile}: {profile_errors[profile]}")
            room = _parse_room(rid_str, rraw, profiles, sensors)
            for lt in room.lights:
                if lt.id in seen_lights:
                    raise ConfigError(
                        f"Room {rid_str}: light {lt.id} already owned by {seen_lights[lt.id]}"
                    )
            for lt in room.lights:
                seen_lights[lt.id] = rid_str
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
                    raise ConfigError(f"Scene {room_key}.{sname}: unknown light {lid}")
                if not (0 <= lvl <= 100):
                    raise ConfigError(f"Scene {room_key}.{sname}: level {lvl} out of range")
                levels[lid] = lvl
            scenes[str(room_key)][str(sname)] = SceneConfig(
                room_key=str(room_key),
                name=str(sname),
                rooms=[r for r in srooms if r in rooms],
                levels=levels,
            )

    sn_cfg: SensorNightConfig | None = None
    if "sensor_night" in data and data["sensor_night"] is not None:
        sn = data["sensor_night"]
        if not isinstance(sn, dict):
            raise ConfigError("sensor_night must be a mapping")
        _check_keys(sn, _SENSOR_NIGHT_KEYS, "sensor_night")
        sn_cfg = SensorNightConfig(
            from_time=parse_hhmm(str(sn["from"])),
            to_time=parse_hhmm(str(sn["to"])),
            stuck=parse_duration(sn["stuck"]),
        )

    return HouseConfig(
        wake_workday=wake_workday,
        wake_weekend=wake_weekend,
        home_if_occupied=home_if_occupied,
        profiles=profiles,
        rooms=rooms,
        scenes=scenes,
        sensors=sensors,
        sensor_night=sn_cfg,
        room_errors=room_errors,
        alerts=alerts,
        location=location,
        shadow=shadow,
        on_evidence=on_evidence,
        outdoor_lux=outdoor_lux,
    )


def load_config(
    path: str | Path,
    location: LocationConfig = DEFAULT_LOCATION,
) -> HouseConfig:
    """Load and validate house configuration from a YAML file."""
    p = Path(path)
    with p.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return load_config_dict(data, location=location)

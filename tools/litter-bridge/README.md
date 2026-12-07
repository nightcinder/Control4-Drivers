# litter-bridge

LAN bridge for a Whisker Litter-Robot 4. Logs in with pylitterbot, polls the
robot about every 30 s, counts cat visits, and serves JSON on port 8793.

## Setup

1. Fill in the two values in `/home/liesa/automation-pollers/secrets/litter-bridge.env`
   (`LITTERROBOT_EMAIL`, `LITTERROBOT_PASSWORD`). Keep the file mode at 600.
2. Build the image on liesa from `/home/liesa/automation-pollers/litter-bridge`, set its tag in the `litter-bridge` service of the `automation-pollers` stack, then redeploy the stack in Portainer. `compose.litter.yml` holds the service definition.

## Endpoints

- `GET /status`: `ok`, `robot_name`, `status`, `cat_in_box`, `visits_since_reset`,
  `last_visit_ts`, `last_cycle_end_ts`, `waste_drawer_pct`, `drawer_full`,
  `cycle_count`, `pet_weight`, `error`.
- `POST /reset-visits`: sets `visits_since_reset` to 0.
- `GET /health`: 200 when a poll succeeded in the last 180 s, otherwise 503.

## Notes

- Visit counting reads the robot's activity history after a saved high-water
  mark. Visit events (CAT_DETECTED or Pet Weight Recorded) within 600 s without an intervening clean cycle count as one
  visit. On the first run the bridge sets a baseline and counts nothing older.
- State is stored in `/data/litter-state.json` (mode 600) in the `data/` volume.
- A rejected login is retried every 300 s, so a bad password does not cause a
  tight retry loop.
- Each poll makes two cloud calls (refresh and activity history).

"""Fault knobs for the fake actuator TCP server (STEP5-PLAN.md section 9, chaos.py).

Every knob is read by fake_actuator_tcp.FakeActuatorServer at the moment it
matters, so a test or the soak driver can flip them while a session runs.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Chaos:
    # spontaneous L lines (and the L lines of WATCH/SNAP answers when `in_answers`)
    drop_l: float = 0.0          # probability an L line is never sent (its <n> is still used: a gap)
    dup_l: float = 0.0           # probability an L line is sent twice
    reorder_l: float = 0.0       # probability an L line is held back and sent after the next one
    delay_l_s: float = 0.0       # extra delay for every spontaneous L line
    in_answers: bool = False
    split_writes: bool = False   # every line is written in two TCP writes with a pause between
    # connection faults
    close_mid_snap: int = 0      # the next N SNAP answers are cut after half their L lines (socket closed)
    snap_delay_s: float = 0.0    # wait before answering a SNAP (keeps it in flight)
    no_pong: bool = False        # PING is never answered
    refuse_auth: bool = False    # answer ERR AUTH and close
    silent: bool = False         # accept, read, never answer anything
    close_after_s: float = 0.0   # close every authenticated session after this long (0 = never)
    watch_err: bool = False      # answer WATCH/WATCH+ with a bare ERR
    watch_ok_delay_s: float = 0.0
    # numbering and boot
    jump_n: int = 0              # one shot: the next L line's <n> jumps by this much
    new_boot_on_connect: bool = False  # every new connection sees a fresh bootId (actuator reboot), n restarts
    # command answers
    err_next: list[str] = field(default_factory=list)  # reasons for the next SET/CCT answers (BUSY, OFF, LIGHT)

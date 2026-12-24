"""Shared vocabulary of the new dispatch core. See DESIGN.md. Plain data only."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Stage(str, Enum):
    READY = "ready"            # nobody has started
    BUILD = "build"
    REVIEW = "review"
    MERGE = "merge"
    RELEASE = "release"        # only for work that ships to users
    DONE = "done"
    DROPPED = "dropped"


class Hold(str, Enum):
    """The only reasons a piece of work may wait. Adding one means removing one (DESIGN.md)."""
    BUSY = "正在做，或会改到同一处代码"
    DEPENDS = "前置没完成"
    NO_SEAT = "没有工位或额度"
    NEEDS_OWNER = "要负责人授权"
    OWNER_STOPPED = "负责人喊停"
    KEEPS_FAILING = "连续失败"


@dataclass(frozen=True)
class CiRun:
    """One GitHub Actions run on a commit. A rerun keeps the id and raises the attempt."""
    id: int
    attempt: int
    done: bool
    ok: bool


class Role(str, Enum):
    BUILD = "build"
    REVIEW = "review"
    PLAN = "plan"
    RELEASE = "release"


class Outcome(str, Enum):
    """What one attempt came to. NOT_DONE is about the work: the seat said so, or its reply was still wrong after one
    correction, or it ran out of time or context and is probably too big. LOST is about the channel, the quota or the machine:
    it never started, or the platform says the run failed. The work is not to blame."""
    RUNNING = "running"
    DONE = "done"
    NOT_DONE = "not_done"
    LOST = "lost"
    PASS = "pass"
    FAIL = "fail"


@dataclass(frozen=True)
class Attempt:
    id: int
    role: Role
    seat: str                  # agent id, the identity reviews are checked against
    family: str
    outcome: Outcome
    head: str = ""             # commit the attempt produced or reviewed
    reason: str = ""           # why it was not done, handed to the next seat
    score: float = 0.0
    group: str = ""            # 验收这一票验的是哪一组；旧票为空
    same_as: int = 0           # 验收打回时写的：和哪一次打回（尝试编号）是同一个问题。0 是新问题


@dataclass(frozen=True)
class Relay:
    """The step a release in flight is at, worked out from its recipe. See fleet/release_relay.py."""
    text: str = ""
    role: Role = Role.RELEASE
    score: float = 0.0
    caps: frozenset[str] = frozenset()
    barred: frozenset[str] = frozenset()    # seat ids or names that may not do this step
    only: str = ""             # the one seat chosen for it, when the release chain does the choosing
    prefer: str = ""           # who did it last time and is asked to complete it, if still fit and free
    since: int = 0             # attempts up to this one belong to an earlier round
    hold: str = ""             # why nothing may be sent now
    spare: tuple[str, ...] = ()   # only when nobody else fits, in this order (names or ids)
    first: tuple[str, ...] = ()   # among those who fit, in this order (names or ids), before price or success


@dataclass(frozen=True)
class Work:
    """One piece of work as the ledger and GitHub know it right now."""
    id: str                    # the card, e.g. CARD-42
    goal: str
    title: str
    kind: str                  # engineering | ops | research | docs | lookup | lead
    value: int                 # set by the goal layer, higher first
    stage: Stage
    ships: bool = False        # a release card the relay opened; ordinary work is done once merged
    depends: tuple[str, ...] = ()
    touches: tuple[str, ...] = ()       # files or areas it expects to change
    min_score: float = 0.0     # lowest score that may start it, on the board of its kind. 0: the lowest line of its kind
    caps: frozenset[str] = frozenset()  # what the seat must be able to do, e.g. platform:apple, xcode, live-search
    replans: int = 0
    owner_stop: bool = False
    needs_owner: str = ""      # the one question only the owner can answer
    pr_head: str = ""
    pr_mergeable: bool | None = None    # None: not known yet
    pr_checks: str = "none"    # pass | fail | pending | rerun | none, on pr_head. none: not registered yet. rerun: red, waiting on a second go
    changed: tuple[str, ...] = ()       # files the PR really changes
    merged: bool = False
    released: bool = False
    channel_back: bool = False          # a channel got through again after this work's last LOST; allows one more try
    attempts: tuple[Attempt, ...] = ()
    release_wait: str = ""              # derived from the selected package and previous launches
    relay: Relay | None = None          # only for a release that is handed on step by step
    wake_key: str = ""                  # lead only: the unhandled wake to think about now; empty means rest
    wake_hard: bool = False             # lead only: the wake asks for the hard planning line
    pr: int | None = None               # PR number, once one is bound


@dataclass(frozen=True)
class Seat:
    """One seat, seen for one kind of work: score, cost and success differ per kind, the rest does not."""
    id: str
    name: str
    family: str
    machine: str
    roles: frozenset[Role]
    score: float
    cost: float                # expected cost of one attempt at reference prices, never zero
    success: float             # chance of getting this kind of work done in one attempt, 0..1
    free: int                  # open slots right now, quota and machine limits already applied
    caps: frozenset[str] = frozenset()
    cash: bool = False         # metered pay-per-use seat; subscriptions and daily free are False
    open: bool = True          # usable channel now: quota, online, not held; busy slots still count as open
    idle: float | None = None  # quota that would be lost at reset, in points per hour to it: ranks as cost 0; None: ranks by `cost`


@dataclass(frozen=True)
class ReviewRule:
    """What verify.py asks for, from the files a change touches."""
    tier: str                  # low | normal | high | dual
    reviewers: int
    min_score: float           # an engineering line; decide.py takes the same rung for other kinds
    must_run: tuple[str, ...] = ()
    caps: frozenset[str] = frozenset()
    groups: tuple = ()         # 按端分组的 ReviewGroup，见 verify.py
    combined: object | None = None   # 多组时一次覆盖全部的组合标记


SEATED = frozenset({"start_build", "start_review", "start_plan", "release"})     # these hand the work to a seat
ACTIONS = SEATED | {"merge", "finish"}


@dataclass(frozen=True)
class Step:
    """What decide.py returns for one piece of work: exactly one of `do` and `hold` is set."""
    work: str
    do: str = ""               # one of ACTIONS
    seat: str = ""
    hold: Hold | None = None
    why: str = ""              # the concrete cause and what ends the wait, in one plain sentence
    carry: tuple[str, ...] = field(default=())   # earlier failure reasons to hand over
    group: str = ""            # 验收分组标识；这一单只验这一组
    required_score: float | None = None   # 降档时本来要多少分
    actual_score: float | None = None     # 降档时实际派到的工位分数
    cause: str = ""                       # 结构化停因（如连续没成/某一步连续没跑成），不靠中文字句判断

    def __post_init__(self):
        if bool(self.do) == (self.hold is not None):
            raise ValueError("a step either does something or says why it waits")
        if self.hold is not None and (not isinstance(self.hold, Hold) or not self.why):
            raise ValueError("a wait needs one of the six reasons and its concrete cause")
        if self.do and self.do not in ACTIONS:
            raise ValueError(f"unknown action {self.do!r}")
        if bool(self.seat) != (self.do in SEATED):
            raise ValueError("exactly the actions that hand work to a seat name one")

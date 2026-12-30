"""Team Mode tables."""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, big, num, pk

_OPEN = "status NOT IN ('finished','cancelled')"


def flag(default=False):
    return mapped_column(Boolean, default=default)


def uid():
    return mapped_column(BigInteger, nullable=True)


class TeamMatch(Base):
    __tablename__ = "tm_matches"
    __table_args__ = (Index("uq_tm_open", "group_id", unique=True,
                            postgresql_where=text(_OPEN), sqlite_where=text(_OPEN)),)
    id: Mapped[int] = pk()
    group_id: Mapped[int] = big(index=True)
    host_id: Mapped[int] = big()
    status: Mapped[str] = mapped_column(String(12), default="host")
    step: Mapped[str] = mapped_column(String(8), default="")
    max_team: Mapped[int] = num(12)
    overs: Mapped[int] = num(2)
    spam_free: Mapped[bool] = flag()
    cap_x: Mapped[int | None] = uid()
    cap_y: Mapped[int | None] = uid()
    vc_x: Mapped[int | None] = uid()
    vc_y: Mapped[int | None] = uid()
    name_x: Mapped[str] = mapped_column(String(32), default="Team X")
    name_y: Mapped[str] = mapped_column(String(32), default="Team Y")
    toss_winner: Mapped[str | None] = mapped_column(String(1), nullable=True)
    lobby_msg_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    winner: Mapped[str | None] = mapped_column(String(1), nullable=True)
    margin: Mapped[str | None] = mapped_column(String(32), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    fixture_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tour_team_x: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tour_team_y: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class TeamPlayer(Base):
    __tablename__ = "tm_players"
    __table_args__ = (UniqueConstraint("match_id", "tg_id"),)
    id: Mapped[int] = pk()
    match_id: Mapped[int] = mapped_column(Integer, index=True)
    tg_id: Mapped[int] = big()
    team: Mapped[str] = mapped_column(String(1))
    pos: Mapped[int] = num()
    active: Mapped[bool] = flag(True)
    runs: Mapped[int] = num()
    balls: Mapped[int] = num()
    fours: Mapped[int] = num()
    sixes: Mapped[int] = num()
    is_out: Mapped[bool] = flag()
    out_reason: Mapped[str | None] = mapped_column(String(8), nullable=True)
    dismissal: Mapped[str | None] = mapped_column(String(96), nullable=True)
    bowl_ok: Mapped[bool] = flag(True)
    bowl_balls: Mapped[int] = num()
    maidens: Mapped[int] = num()
    conceded: Mapped[int] = num()
    wickets: Mapped[int] = num()
    dots: Mapped[int] = num()
    hat_tricks: Mapped[int] = num()
    last_num: Mapped[int | None] = mapped_column(Integer, nullable=True)


class TInnings(Base):
    __tablename__ = "tm_innings"
    __table_args__ = (UniqueConstraint("match_id", "no"),)
    id: Mapped[int] = pk()
    match_id: Mapped[int] = mapped_column(Integer, index=True)
    no: Mapped[int] = num(1)
    bat_team: Mapped[str] = mapped_column(String(1))
    bowl_team: Mapped[str] = mapped_column(String(1))
    runs: Mapped[int] = num()
    wickets: Mapped[int] = num()
    balls: Mapped[int] = num()
    penalty: Mapped[int] = num()
    target: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(8), default="active")
    phase: Mapped[str] = mapped_column(String(8), default="openers")
    striker_id: Mapped[int | None] = uid()
    non_striker_id: Mapped[int | None] = uid()
    bowler_id: Mapped[int | None] = uid()
    last_over_bowler_id: Mapped[int | None] = uid()
    over_runs: Mapped[int] = num()
    over_wkts: Mapped[int] = num()
    over_multi: Mapped[bool] = flag()
    bowl_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hat_bowler_id: Mapped[int | None] = uid()
    hat_count: Mapped[int] = num()
    p_runs: Mapped[int] = num()
    p_balls: Mapped[int] = num()
    p_ms: Mapped[int] = num()
    recent: Mapped[str] = mapped_column(String(32), default="")
    end_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)

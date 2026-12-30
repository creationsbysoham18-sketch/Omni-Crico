"""Core tables."""
from datetime import datetime, timezone

from sqlalchemy import BigInteger, Boolean, DateTime, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


def pk():
    return mapped_column(Integer, primary_key=True)


def num(default=0):
    return mapped_column(Integer, default=default)


def big(**kw):
    return mapped_column(BigInteger, **kw)


class User(Base):
    __tablename__ = "users"
    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(128), default="Player")
    username: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)


class Career(Base):
    __tablename__ = "careers"
    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    matches: Mapped[int] = num()
    wins: Mapped[int] = num()
    runs: Mapped[int] = num()
    balls: Mapped[int] = num()
    high_score: Mapped[int] = num()
    wickets: Mapped[int] = num()
    conceded: Mapped[int] = num()
    bowl_balls: Mapped[int] = num()


class Group(Base):
    __tablename__ = "groups"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)


class Lobby(Base):
    __tablename__ = "lobbies"
    id: Mapped[int] = pk()
    group_id: Mapped[int] = big(index=True)
    host_id: Mapped[int] = big()
    spell_size: Mapped[int] = num(6)
    spam_free: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default="config_spell")


class LobbyPlayer(Base):
    __tablename__ = "lobby_players"
    __table_args__ = (UniqueConstraint("lobby_id", "tg_id"),)
    id: Mapped[int] = pk()
    lobby_id: Mapped[int] = mapped_column(Integer, index=True)
    tg_id: Mapped[int] = big()
    join_order: Mapped[int] = num()


class Match(Base):
    __tablename__ = "matches"
    __table_args__ = (Index("uq_active_solo", "group_id", unique=True,
                            postgresql_where=text("status = 'active'"), sqlite_where=text("status = 'active'")),)
    id: Mapped[int] = pk()
    group_id: Mapped[int] = big(index=True)
    host_id: Mapped[int] = big()
    spell_size: Mapped[int] = num(6)
    spam_free: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(12), default="active")
    phase: Mapped[str] = mapped_column(String(8), default="bowl")
    batter_id: Mapped[int] = big()
    bowler_id: Mapped[int] = big()
    spell_ball: Mapped[int] = num()
    delivery_no: Mapped[int] = num()
    bowl_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    orange_id: Mapped[int | None] = big(nullable=True)
    purple_id: Mapped[int | None] = big(nullable=True)
    motm_id: Mapped[int | None] = big(nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class MatchPlayer(Base):
    __tablename__ = "match_players"
    __table_args__ = (UniqueConstraint("match_id", "tg_id"),)
    id: Mapped[int] = pk()
    match_id: Mapped[int] = mapped_column(Integer, index=True)
    tg_id: Mapped[int] = big()
    order: Mapped[int] = mapped_column("ord", Integer, default=0)
    runs: Mapped[int] = num()
    balls: Mapped[int] = num()
    fours: Mapped[int] = num()
    sixes: Mapped[int] = num()
    is_out: Mapped[bool] = mapped_column(Boolean, default=False)
    out_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    bowl_ok: Mapped[bool] = mapped_column(Boolean, default=True)
    balls_bowled: Mapped[int] = num()
    wickets: Mapped[int] = num()
    conceded: Mapped[int] = num()
    consec_w: Mapped[int] = num()
    hat_tricks: Mapped[int] = num()
    last_num: Mapped[int | None] = mapped_column(Integer, nullable=True)
    penalty: Mapped[int] = num()
    timeouts: Mapped[int] = num()


class Delivery(Base):
    __tablename__ = "deliveries"
    __table_args__ = (UniqueConstraint("match_id", "delivery_no"),)
    id: Mapped[int] = pk()
    match_id: Mapped[int] = mapped_column(Integer)
    delivery_no: Mapped[int] = num()
    bowler_id: Mapped[int] = big()
    batter_id: Mapped[int] = big()
    bowl_num: Mapped[int] = num()
    bat_num: Mapped[int] = num()
    runs: Mapped[int] = num()
    is_wicket: Mapped[bool] = mapped_column(Boolean, default=False)


class Achievement(Base):
    __tablename__ = "achievements"
    __table_args__ = (UniqueConstraint("match_id", "tg_id", "kind"),)
    id: Mapped[int] = pk()
    match_id: Mapped[int] = mapped_column(Integer)
    tg_id: Mapped[int] = big()
    kind: Mapped[str] = mapped_column(String(16))


class ActiveTimer(Base):
    __tablename__ = "active_timers"
    __table_args__ = (UniqueConstraint("kind", "ref_id"),)
    id: Mapped[int] = pk()
    kind: Mapped[str] = mapped_column(String(8))
    ref_id: Mapped[int] = mapped_column(Integer)
    deadline: Mapped[datetime] = mapped_column(DateTime, index=True)
    stage: Mapped[int] = num()


class Ban(Base):
    __tablename__ = "bans"
    id: Mapped[int] = pk()
    group_id: Mapped[int] = big()
    user_id: Mapped[int] = big(index=True)
    scope: Mapped[str] = mapped_column(String(8), default="solo")
    until: Mapped[datetime] = mapped_column(DateTime)
    reason: Mapped[str] = mapped_column(String(64), default="")
    created_by: Mapped[int | None] = big(nullable=True)


class AdminLog(Base):
    __tablename__ = "admin_logs"
    id: Mapped[int] = pk()
    admin_id: Mapped[int] = big()
    action: Mapped[str] = mapped_column(String(32))
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Setting(Base):
    __tablename__ = "bot_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class EventMedia(Base):
    __tablename__ = "event_media"
    event: Mapped[str] = mapped_column(String(48), primary_key=True)
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    kind: Mapped[str | None] = mapped_column(String(10), nullable=True)


class BotBan(Base):
    __tablename__ = "bot_bans"
    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)

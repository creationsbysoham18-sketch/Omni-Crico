"""Tournament + Auction tables."""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, utcnow


class Tournament(Base):
    __tablename__ = "tournaments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)  # code = "T<id>"
    name: Mapped[str] = mapped_column(String(64))
    host_id: Mapped[int] = mapped_column(BigInteger, index=True)
    group_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)  # home group
    status: Mapped[str] = mapped_column(String(12), default="setup")  # setup|registration|auction|live|finished|cancelled
    team_size: Mapped[int] = mapped_column(Integer, default=6)
    purse: Mapped[int] = mapped_column(Integer, default=1000)
    base_price: Mapped[int] = mapped_column(Integer, default=50)
    bid_step: Mapped[int] = mapped_column(Integer, default=10)
    overs: Mapped[int] = mapped_column(Integer, default=5)
    bid_seconds: Mapped[int] = mapped_column(Integer, default=15)
    gap_seconds: Mapped[int] = mapped_column(Integer, default=6)
    auto: Mapped[bool] = mapped_column(Boolean, default=True)  # auction advances by itself
    champion_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TTeam(Base):
    __tablename__ = "tour_teams"
    __table_args__ = (UniqueConstraint("tour_id", "name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tour_id: Mapped[int] = mapped_column(Integer, ForeignKey("tournaments.id"), index=True)
    name: Mapped[str] = mapped_column(String(32))
    cap_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    vc_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    purse: Mapped[int] = mapped_column(Integer, default=0)
    logo_file_id: Mapped[str | None] = mapped_column(String(256), nullable=True)


class TReg(Base):
    """A person registered in a tournament (player pool or captain candidate) and, later, their team/price."""
    __tablename__ = "tour_players"
    __table_args__ = (UniqueConstraint("tour_id", "tg_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tour_id: Mapped[int] = mapped_column(Integer, ForeignKey("tournaments.id"), index=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, index=True)
    role: Mapped[str] = mapped_column(String(4), default="bat")        # bat|bowl|ar
    kind: Mapped[str] = mapped_column(String(8), default="player")     # player|captain
    # registered|current|sold|unsold|retained|manual|skipped
    status: Mapped[str] = mapped_column(String(10), default="registered")
    team_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    price: Mapped[int] = mapped_column(Integer, default=0)
    set_no: Mapped[int] = mapped_column(Integer, default=0)
    ord: Mapped[int] = mapped_column(Integer, default=0)


class TAuction(Base):
    __tablename__ = "tour_auctions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tour_id: Mapped[int] = mapped_column(Integer, ForeignKey("tournaments.id"), unique=True)
    chat_id: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(8), default="running")  # running|done
    current_id: Mapped[int | None] = mapped_column(Integer, nullable=True)   # TReg.id
    bid: Mapped[int] = mapped_column(Integer, default=0)
    bid_team_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class TFixture(Base):
    __tablename__ = "tour_fixtures"
    __table_args__ = (UniqueConstraint("tour_id", "match_no"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tour_id: Mapped[int] = mapped_column(Integer, ForeignKey("tournaments.id"), index=True)
    match_no: Mapped[int] = mapped_column(Integer)
    t1: Mapped[int] = mapped_column(Integer)
    t2: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(10), default="scheduled")  # scheduled|live|done|postponed
    result: Mapped[str | None] = mapped_column(String(10), nullable=True)  # win|tie|noresult|walkover
    winner_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    t1_runs: Mapped[int] = mapped_column(Integer, default=0)
    t1_balls: Mapped[int] = mapped_column(Integer, default=0)   # balls faced (all-out => full quota) for NRR
    t2_runs: Mapped[int] = mapped_column(Integer, default=0)
    t2_balls: Mapped[int] = mapped_column(Integer, default=0)
    date: Mapped[str | None] = mapped_column(String(32), nullable=True)
    match_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # team_matches.id


class TAdjust(Base):
    """Host corrections from /addruns and /addwkts (kept separate so the real match data stays untouched)."""
    __tablename__ = "tour_adjustments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fixture_id: Mapped[int] = mapped_column(Integer, ForeignKey("tour_fixtures.id"), index=True)
    tg_id: Mapped[int] = mapped_column(BigInteger)
    runs: Mapped[int] = mapped_column(Integer, default=0)
    balls: Mapped[int] = mapped_column(Integer, default=0)
    wickets: Mapped[int] = mapped_column(Integer, default=0)
    conceded: Mapped[int] = mapped_column(Integer, default=0)
    bowl_balls: Mapped[int] = mapped_column(Integer, default=0)

import os
import hashlib
import json
from datetime import datetime, timezone
from sqlalchemy import create_engine, event, String, ForeignKey, UniqueConstraint, CheckConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.types import JSON

def now():
    return datetime.now(timezone.utc).isoformat()

class Base(DeclarativeBase):
    pass

class Record(Base):
    """Immutable source registry. Parent IDs enforce document chain integrity.
    Amounts in JSON are decimal strings, never SQLite REAL values.
    """
    __tablename__ = 'source_records'
    id: Mapped[str] = mapped_column(String, primary_key=True)
    scope: Mapped[str] = mapped_column(String, index=True)
    kind: Mapped[str] = mapped_column(String, index=True)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey('source_records.id'))
    data: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (CheckConstraint("kind in ('company','supplier','alias','po','receipt','invoice','payment','allocation','refund','bank','evidence')"),)

class Task(Base):
    __tablename__ = 'tasks'
    id: Mapped[str] = mapped_column(String, primary_key=True)
    title: Mapped[str] = mapped_column(String)
    goal: Mapped[str] = mapped_column(String)
    invoice_ids: Mapped[list] = mapped_column(JSON)

class Run(Base):
    __tablename__ = 'runs'
    id: Mapped[str] = mapped_column(String, primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey('tasks.id'), index=True)
    request_key: Mapped[str] = mapped_column(String, unique=True)
    mode: Mapped[str] = mapped_column(String, default='offline')
    status: Mapped[str] = mapped_column(String)
    context: Mapped[dict] = mapped_column(JSON)
    trace: Mapped[list] = mapped_column(JSON)
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(String, default=now)
    duration_ms: Mapped[int] = mapped_column(default=0)
    source_hash: Mapped[str] = mapped_column(String)

class Proposal(Base):
    __tablename__ = 'proposals'
    id: Mapped[str] = mapped_column(String, primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey('runs.id'), index=True)
    invoice_id: Mapped[str] = mapped_column(ForeignKey('source_records.id'))
    kind: Mapped[str] = mapped_column(String)
    data: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (UniqueConstraint('run_id','invoice_id','kind'),)

class Review(Base):
    __tablename__ = 'reviews'
    id: Mapped[str] = mapped_column(String, primary_key=True)
    proposal_id: Mapped[str] = mapped_column(ForeignKey('proposals.id'), unique=True)
    operator: Mapped[str] = mapped_column(String)
    decision: Mapped[str] = mapped_column(String)
    comment: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String, default=now)
    __table_args__ = (CheckConstraint("decision in ('APPROVED','REJECTED','NEEDS_MATERIAL')"),)

class Score(Base):
    __tablename__ = 'scores'
    run_id: Mapped[str] = mapped_column(ForeignKey('runs.id'), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON)

class Answer(Base):
    __tablename__ = 'private_evaluation_answers'
    task_id: Mapped[str] = mapped_column(ForeignKey('tasks.id'), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON)

engine = create_engine(os.getenv('FINANCEOPS_DB', 'sqlite:///./financeops.db'), connect_args={'check_same_thread':False})
@event.listens_for(engine, 'connect')
def setup(dbapi, _):
    dbapi.execute('PRAGMA foreign_keys=ON')
    dbapi.execute('PRAGMA busy_timeout=10000')
Session = sessionmaker(engine, expire_on_commit=False)

def source_hash(db, scope=None):
    q = db.query(Record).order_by(Record.id)
    if scope: q = q.filter_by(scope=scope)
    rows = [(r.id,r.scope,r.kind,r.parent_id,r.data) for r in q]
    return hashlib.sha256(json.dumps(rows,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def init_db():
    Base.metadata.create_all(engine)
    # DB-level defense: even accidental ORM writes cannot alter source records.
    with engine.begin() as c:
        for action in ['UPDATE','DELETE']:
            c.exec_driver_sql(f"CREATE TRIGGER IF NOT EXISTS protect_source_{action.lower()} BEFORE {action} ON source_records BEGIN SELECT RAISE(ABORT, 'immutable source'); END")

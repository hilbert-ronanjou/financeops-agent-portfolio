import os
from pathlib import Path
Path('evidence').mkdir(parents=True,exist_ok=True)
os.environ['FINANCEOPS_DB']='sqlite:///./evidence/tests.db'
from backend.data.models import Base, engine, Session, init_db
from backend.data.seed import seed
import pytest

@pytest.fixture(scope='session',autouse=True)
def database():
    # This exact test DB is disposable; source protection never dropped on app DB.
    with engine.begin() as c:
        c.exec_driver_sql('DROP TRIGGER IF EXISTS protect_source_update')
        c.exec_driver_sql('DROP TRIGGER IF EXISTS protect_source_delete')
    Base.metadata.drop_all(engine); init_db()
    with Session() as db: seed(db,20)

@pytest.fixture
def db():
    with Session() as s: yield s; s.rollback()

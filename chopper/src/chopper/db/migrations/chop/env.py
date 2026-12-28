from chopper.db.engine import run_env
from chopper.db.models import Base

run_env(Base.metadata, "chop")

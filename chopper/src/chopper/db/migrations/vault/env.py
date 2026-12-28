from chopper.db.engine import run_env
from chopper.db.vault_models import VaultBase

run_env(VaultBase.metadata, "vault")

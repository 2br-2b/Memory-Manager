"""Add FK from api_keys.user_id to users.external_id

Revision ID: 004
Create Date: 2026-03-17
"""
from alembic import op

revision = "004"
down_revision = "003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
ALTER TABLE api_keys
    ADD CONSTRAINT fk_api_keys_user_id
    FOREIGN KEY (user_id) REFERENCES users (external_id)
    ON DELETE CASCADE;
""")


def downgrade() -> None:
    op.execute("ALTER TABLE api_keys DROP CONSTRAINT IF EXISTS fk_api_keys_user_id;")

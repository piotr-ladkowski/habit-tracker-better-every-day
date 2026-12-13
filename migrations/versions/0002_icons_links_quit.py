"""habit icons, habit links and quit habits

Revision ID: 0002
Revises: 0001

Additive only: four columns on ``habits``, each with a default, so every existing habit
becomes a "build" habit without an icon or link. Nothing is rewritten or deleted.
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Plain ADD COLUMN, never a batch "copy and move": SQLite would recreate `habits` by
    # dropping it, and entries, versions and goals all reference it (foreign_keys=ON).
    op.execute(
        "ALTER TABLE habits ADD COLUMN kind VARCHAR(8) NOT NULL DEFAULT 'build' "
        "CONSTRAINT ck_habits_kind CHECK (kind IN ('build','quit'))"
    )
    op.execute("ALTER TABLE habits ADD COLUMN icon VARCHAR(40) NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE habits ADD COLUMN link_url VARCHAR(500) NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE habits ADD COLUMN link_label VARCHAR(60) NOT NULL DEFAULT ''")


def downgrade() -> None:
    # The app never downgrades (it refuses a newer schema). Run this only offline, on a copy,
    # with foreign keys disabled: SQLite rebuilds the table to drop the columns.
    with op.batch_alter_table("habits") as b:
        b.drop_column("link_label")
        b.drop_column("link_url")
        b.drop_column("icon")
        b.drop_column("kind")

"""model requests

Revision ID: 0004
Revises: 0003
"""
from alembic import op
import sqlalchemy as sa
import factory.adapters.sql.schema


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('model_requests',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('run_id', sa.String(length=255), nullable=True),
    sa.Column('role', sa.String(length=64), nullable=True),
    sa.Column('model', sa.String(length=255), nullable=False),
    sa.Column('provider', sa.String(length=128), nullable=True),
    sa.Column('finish_reason', sa.String(length=32), nullable=True),
    sa.Column('input_tokens', sa.Integer(), nullable=False),
    sa.Column('output_tokens', sa.Integer(), nullable=False),
    sa.Column('cost', sa.Float(), nullable=True),
    sa.Column('duration_ms', sa.Integer(), nullable=True),
    sa.Column('generation_id', sa.String(length=255), nullable=True),
    sa.Column('created_at', factory.adapters.sql.schema.UTCDateTime(timezone=True), nullable=False),
    sa.Column('idem_key', sa.String(length=512), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('idem_key')
    )
    with op.batch_alter_table('model_requests', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_model_requests_created_at'), ['created_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_model_requests_run_id'), ['run_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('model_requests', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_model_requests_run_id'))
        batch_op.drop_index(batch_op.f('ix_model_requests_created_at'))
    op.drop_table('model_requests')

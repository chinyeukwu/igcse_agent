"""chat conversations

Revision ID: 0002
Revises: 0001
"""

from alembic import op
import sqlalchemy as sa


revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'chat_conversations',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('session_id', sa.String(length=100), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('summarized_through_id', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_chat_conversations_session_id', 'chat_conversations', ['session_id'], unique=True)
    op.create_index('ix_chat_conversations_updated_at', 'chat_conversations', ['updated_at'], unique=False)
    op.create_index('ix_chat_conversations_user_id', 'chat_conversations', ['user_id'], unique=False)


def downgrade() -> None:
    op.drop_table('chat_conversations')

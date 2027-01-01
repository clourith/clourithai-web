from app.db import Base, AuthSession, Conversation, Memory, ModelAccessGrant, User, UserApiCredential


def test_multiuser_identity_and_owner_columns_exist():
    assert "users" in Base.metadata.tables
    assert "user_id" in Conversation.__table__.columns
    assert "user_id" in Memory.__table__.columns
    assert "user_id" in AuthSession.__table__.columns
    assert "username_normalized" in User.__table__.columns
    assert "is_active" in User.__table__.columns
    assert "role" in User.__table__.columns


def test_model_grants_are_per_user_and_specific_resource():
    table = ModelAccessGrant.__table__
    assert {"user_id", "resource_type", "resource_id", "allowed", "max_concurrent", "budget_limit_micros"}.issubset(
        set(table.columns.keys())
    )
    assert any(
        constraint.name == "uq_model_grant_user_resource"
        for constraint in table.constraints
    )


def test_user_api_credentials_store_ciphertext_metadata_not_plaintext_key_field():
    table = UserApiCredential.__table__
    columns = set(table.columns.keys())
    assert {
        "user_id", "provider", "label", "encrypted_secret",
        "nonce", "key_version", "masked_suffix", "is_active",
    }.issubset(columns)
    assert "api_key" not in columns
    assert "secret" not in columns


def test_admin_action_proposals_are_persisted_but_execution_is_disabled():
    from app.db import AdminActionProposal

    table = AdminActionProposal.__table__
    columns = set(table.columns.keys())
    assert {
        "created_by_user_id", "reviewed_by_user_id", "action_name",
        "resource_type", "resource_id", "parameters_json", "summary",
        "risk_level", "status", "idempotency_key", "execution_enabled",
        "expires_at", "reviewed_at", "review_note", "executed_at",
    }.issubset(columns)
    assert table.c.execution_enabled.default.arg is False
    assert str(table.c.execution_enabled.server_default.arg).lower() == "false"
    assert any(
        constraint.name == "uq_admin_action_proposal_idempotency"
        for constraint in table.constraints
    )
    assert any(
        constraint.name == "ck_admin_action_proposal_execution_disabled"
        for constraint in table.constraints
    )
    assert any(
        constraint.name == "ck_admin_action_proposal_status"
        for constraint in table.constraints
    )


def test_admin_action_proposals_restrict_creator_deletion():
    from app.db import AdminActionProposal

    foreign_keys = {
        fk.parent.name: fk.ondelete
        for fk in AdminActionProposal.__table__.foreign_keys
    }
    assert foreign_keys["created_by_user_id"] == "RESTRICT"
    assert foreign_keys["reviewed_by_user_id"] == "SET NULL"

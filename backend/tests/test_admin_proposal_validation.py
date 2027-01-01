import pytest
from pydantic import ValidationError

from app.auth import AdminActionProposalCreate, _proposal_risk_level


def proposal_payload(**overrides):
    payload = {
        "action_name": "coolify.restart_application",
        "resource_type": "coolify_application",
        "resource_id": "app-123",
        "summary": "Restart requested after diagnosis",
        "idempotency_key": "test-proposal-123",
        "parameters": {},
    }
    payload.update(overrides)
    return payload


@pytest.mark.parametrize(
    ("action", "expected_risk"),
    [
        ("coolify.start_application", "medium"),
        ("coolify.restart_application", "high"),
        ("coolify.redeploy_application", "high"),
        ("coolify.stop_application", "high"),
        ("coolify.delete_application", "critical"),
    ],
)
def test_supported_coolify_actions_are_allowlisted(action, expected_risk):
    proposal = AdminActionProposalCreate(**proposal_payload(action_name=action))
    assert proposal.action_name == action
    assert _proposal_risk_level(proposal.action_name) == expected_risk


@pytest.mark.parametrize(
    "action",
    ["coolify.run_command", "coolify.create_application", "shell.execute", "anything"],
)
def test_unsupported_actions_are_rejected(action):
    with pytest.raises(ValidationError):
        AdminActionProposalCreate(**proposal_payload(action_name=action))


def test_non_application_resources_are_rejected():
    with pytest.raises(ValidationError):
        AdminActionProposalCreate(**proposal_payload(resource_type="coolify_service"))


def test_blank_resource_identifier_is_rejected():
    with pytest.raises(ValidationError):
        AdminActionProposalCreate(**proposal_payload(resource_id="   "))


def test_client_cannot_supply_risk_level_as_authoritative_value():
    proposal = AdminActionProposalCreate(**proposal_payload(risk_level="low"))
    assert not hasattr(proposal, "risk_level")



def test_proposals_reject_all_additional_parameters_to_prevent_secret_storage():
    for parameters in (
        {"api_key": "secret-value"},
        {"access_token": "secret-value"},
        {"innocent_label": "secret-value"},
        {"nested": {"client_secret": "secret-value"}},
    ):
        with pytest.raises(ValidationError):
            AdminActionProposalCreate(**proposal_payload(parameters=parameters))

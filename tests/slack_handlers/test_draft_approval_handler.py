from datetime import datetime, timedelta

import pytest
from slack_bolt import App as SlackApp
from src.eval.app_mode import AppMode
from src.gmail.gmail_writer import GmailWriter
from src.slack_handlers.draft_approval_handler import DraftApprovalHandler

DRAFT_ID = "draft-abc-123"
SLACK_USER_ID = "U12345678"
WORKFLOW_RUN_ID = "workflow-run-123"
MOCK_EMAIL = {
    "sender": "test sender",
    "recipient": "test recipient",
    "subject": "test subject",
    "body": "test body",
}
GMAIL_ACCOUNT_ID = "gmail-account-123"


@pytest.fixture
def gmail_writer(mocker):
    gmail_writer = mocker.Mock(spec=GmailWriter)
    gmail_writer.app_mode = AppMode.LIVE
    return gmail_writer


@pytest.fixture
def slack_app(mocker):
    slack_app = mocker.Mock(spec=SlackApp)
    return slack_app


@pytest.fixture
def draft_approval_handler(gmail_writer, slack_app):
    draft_approval_handler = DraftApprovalHandler(gmail_writer=gmail_writer, slack_app=slack_app)
    return draft_approval_handler


def test_approving_pending_draft_calls_send_draft_once(draft_approval_handler, gmail_writer, mocker):
    """approving a pending draft calls send_draft once"""

    handler = draft_approval_handler
    handler.pending_drafts[DRAFT_ID] = {"status": "pending", "draft": "some message"}
    handler.draft_timeouts[DRAFT_ID] = datetime.now() + timedelta(hours=1)

    gmail_writer.send_draft.return_value = {"id": "msg-01"}
    body = {
        "user": {"id": SLACK_USER_ID},
        "actions": [{"value": f"approve:{WORKFLOW_RUN_ID}:{DRAFT_ID}"}],
    }

    ack = mocker.Mock()
    say = mocker.Mock()

    handler.handle_approval_action(ack, body, say)

    gmail_writer.send_draft.assert_called_once()


def test_rejecting_pending_draft_does_not_call_send_or_save_draft(draft_approval_handler, gmail_writer, mocker):
    """rejecting a pending draft does not call send_draft or save_draft"""
    handler = draft_approval_handler

    handler.pending_drafts[DRAFT_ID] = {"status": "pending", "draft": "some message"}
    handler.draft_timeouts[DRAFT_ID] = datetime.now() + timedelta(hours=1)

    ack = mocker.Mock()
    say = mocker.Mock()
    body = {"actions": [{"value": f"reject:{WORKFLOW_RUN_ID}:{DRAFT_ID}"}], "user": {"id": SLACK_USER_ID}}
    handler.handle_approval_action(ack=ack, body=body, say=say)

    gmail_writer.send_draft.assert_not_called()
    gmail_writer.save_draft.assert_not_called()
    assert handler.pending_drafts[DRAFT_ID]["status"] == "rejected"


def test_saving_pending_draft_calls_save_draft_once(draft_approval_handler, gmail_writer, mocker):
    """saving a pending draft calls save_draft once"""
    handler = draft_approval_handler

    handler.pending_drafts[DRAFT_ID] = {"status": "pending", "draft": "some message"}
    handler.draft_timeouts[DRAFT_ID] = datetime.now() + timedelta(hours=1)

    body = {"actions": [{"value": f"save:{WORKFLOW_RUN_ID}:{DRAFT_ID}"}], "user": {"id": SLACK_USER_ID}}

    ack = mocker.Mock()
    say = mocker.Mock()
    handler.handle_approval_action(ack=ack, body=body, say=say)

    gmail_writer.save_draft.assert_called_once()
    gmail_writer.send_draft.assert_not_called()


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="#236: save does not set status")
def test_saving_pending_draft_changes_draft_status_to_saved(draft_approval_handler, gmail_writer, mocker):
    """saving a pending draft changes its status to 'saved'"""
    handler = draft_approval_handler

    handler.pending_drafts[DRAFT_ID] = {"status": "pending", "draft": "some message"}
    handler.draft_timeouts[DRAFT_ID] = datetime.now() + timedelta(hours=1)

    body = {"actions": [{"value": f"save:{WORKFLOW_RUN_ID}:{DRAFT_ID}"}], "user": {"id": SLACK_USER_ID}}

    ack = mocker.Mock()
    say = mocker.Mock()
    handler.handle_approval_action(ack=ack, body=body, say=say)

    gmail_writer.save_draft.assert_called_once()
    assert handler.pending_drafts[DRAFT_ID]["status"] == "saved"


# # a click on an unknown draft_id calls no Gmail method


def test_gmail_writer_labels(mocker):
    """Verify that live mode shows the Approve & Send, Reject, and Save Draft labels."""

    slack_app = mocker.Mock()
    gmail_writer = mocker.Mock(app_mode=AppMode.LIVE)
    handler = DraftApprovalHandler(gmail_writer=gmail_writer, slack_app=slack_app)
    handler.draft_timeouts[DRAFT_ID] = datetime.now() + timedelta(hours=24)

    message = handler._create_approval_message(
        decoded_draft=MOCK_EMAIL,
        draft_id=DRAFT_ID,
        workflow_run_id=WORKFLOW_RUN_ID,
    )

    actions_block = message["blocks"][1]
    actions = [action["text"]["text"] for action in actions_block["elements"]]

    assert actions == ["✅ Approve & Send", "❌ Reject", "💾 Save Draft"]


def test_shadow_writer_labels(mocker):
    """Verify that shadow mode shows the Would Send, Would Reject, and Would Edit labels."""

    slack_app = mocker.Mock()
    shadow_writer = mocker.Mock(app_mode=AppMode.SHADOW)

    handler = DraftApprovalHandler(gmail_writer=shadow_writer, slack_app=slack_app)
    handler.draft_timeouts[DRAFT_ID] = datetime.now() + timedelta(hours=24)

    message = handler._create_approval_message(
        decoded_draft=MOCK_EMAIL,
        draft_id=DRAFT_ID,
        workflow_run_id=WORKFLOW_RUN_ID,
    )

    actions_block = message["blocks"][1]
    actions = [action["text"]["text"] for action in actions_block["elements"]]

    assert actions == ["👍 Would Send", "👎 Would Reject", "✏️ Would Edit"]


def test_routing_fields_match_across_mode(mocker):
    """Verify that button action IDs, values, and styles are identical in live and shadow mode."""

    slack_app = mocker.Mock()
    gmail_writer = mocker.Mock(app_mode=AppMode.LIVE)
    gmail_writer_handler = DraftApprovalHandler(gmail_writer=gmail_writer, slack_app=slack_app)
    gmail_writer_handler.draft_timeouts[DRAFT_ID] = datetime.now() + timedelta(hours=24)

    shadow_writer = mocker.Mock(app_mode=AppMode.SHADOW)
    shadow_writer_handler = DraftApprovalHandler(gmail_writer=shadow_writer, slack_app=slack_app)
    shadow_writer_handler.draft_timeouts[DRAFT_ID] = datetime.now() + timedelta(hours=24)

    live_message = gmail_writer_handler._create_approval_message(
        decoded_draft=MOCK_EMAIL,
        draft_id=DRAFT_ID,
        workflow_run_id=WORKFLOW_RUN_ID,
    )

    live_actions_blocks = live_message["blocks"][1]
    live_fields = [
        (button["action_id"], button["value"], button.get("style")) for button in live_actions_blocks["elements"]
    ]

    shadow_message = shadow_writer_handler._create_approval_message(
        decoded_draft=MOCK_EMAIL, draft_id=DRAFT_ID, workflow_run_id=WORKFLOW_RUN_ID
    )
    shadow_actions_blocks = shadow_message["blocks"][1]
    shadow_fields = [
        (button["action_id"], button["value"], button.get("style")) for button in shadow_actions_blocks["elements"]
    ]

    assert live_fields == shadow_fields

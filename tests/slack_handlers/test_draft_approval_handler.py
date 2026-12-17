import threading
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


@pytest.fixture
def ack(mocker):
    ack = mocker.Mock()
    return ack


@pytest.fixture
def say(mocker):
    say = mocker.Mock()
    return say


def _make_body(action, user_id=SLACK_USER_ID, workflow_id=WORKFLOW_RUN_ID, draft_id=DRAFT_ID):
    body = {
        "user": {"id": user_id},
        "actions": [{"value": f"{action}:{workflow_id}:{draft_id}"}],
    }
    return body


def _seed_draft(handler, draft_id=DRAFT_ID, status="pending"):

    draft = {"status": f"{status}", "draft": "some message"}
    handler.pending_drafts[draft_id] = draft
    handler.draft_timeouts[draft_id] = datetime.now() + timedelta(hours=1)
    return handler


def test_approving_pending_draft_calls_send_draft_once(draft_approval_handler, gmail_writer, ack, say):
    """approving a pending draft calls send_draft once"""

    handler = draft_approval_handler
    _seed_draft(handler)

    gmail_writer.send_draft.return_value = {"id": "msg-01"}
    body = _make_body(action="approve")

    handler.handle_approval_action(ack, body, say)

    gmail_writer.send_draft.assert_called_once()


def test_rejecting_pending_draft_does_not_call_send_or_save_draft(draft_approval_handler, gmail_writer, ack, say):
    """rejecting a pending draft does not call send_draft or save_draft"""
    handler = draft_approval_handler

    _seed_draft(handler)

    body = _make_body(action="reject")
    handler.handle_approval_action(ack, body, say)

    gmail_writer.send_draft.assert_not_called()
    gmail_writer.save_draft.assert_not_called()
    assert handler.pending_drafts[DRAFT_ID]["status"] == "rejected"


def test_saving_pending_draft_calls_save_draft_once(draft_approval_handler, gmail_writer, ack, say):
    """saving a pending draft calls save_draft once"""
    handler = draft_approval_handler

    _seed_draft(handler)

    body = _make_body(action="save")

    handler.handle_approval_action(ack, body, say)

    gmail_writer.save_draft.assert_called_once()
    gmail_writer.send_draft.assert_not_called()


def test_saving_pending_draft_changes_draft_status_to_saved(draft_approval_handler, gmail_writer, ack, say):
    """saving a pending draft changes its status to 'saved'"""
    handler = draft_approval_handler
    _seed_draft(handler)

    body = _make_body(action="save")

    handler.handle_approval_action(ack, body, say)
    assert handler.pending_drafts[DRAFT_ID]["status"] == "saved"


def test_click_on_unknown_draft_id_results_in_no_gmail_calls(draft_approval_handler, gmail_writer, ack, say):
    """a click on an unknown draft_id calls no Gmail method"""
    handler = draft_approval_handler

    _seed_draft(handler)
    body = _make_body(action="approve", draft_id="fake_id")

    handler.handle_approval_action(ack, body, say)
    say_call = say.call_args
    error_message = "draft has expired or doesn't exist."

    assert error_message in say_call.kwargs["text"]
    say.assert_called_once()
    assert handler.pending_drafts[DRAFT_ID]["status"] == "pending"
    gmail_writer.send_draft.assert_not_called()
    gmail_writer.save_draft.assert_not_called()


def test_approving_rejected_draft_does_not_call_gmail(draft_approval_handler, gmail_writer, ack, say):
    """approving rejected draft does not call gmail"""
    handler = draft_approval_handler

    _seed_draft(handler, status="rejected")
    body = _make_body(action="approve")

    handler.handle_approval_action(ack, body, say)

    gmail_writer.send_draft.assert_not_called()
    assert handler.pending_drafts[DRAFT_ID]["status"] == "rejected"


def test_double_clicking_approve_calls_send_draft_once(draft_approval_handler, gmail_writer, ack, say):
    """double clicking approve on draft twice calls gmail_writer.send_draft once"""

    handler = draft_approval_handler

    _seed_draft(handler)
    gmail_writer.send_draft.return_value = {"id": "msg-01"}
    body = _make_body(action="approve")

    handler.handle_approval_action(ack, body, say)
    handler.handle_approval_action(ack, body, say)

    gmail_writer.send_draft.assert_called_once()


def test_clicking_expired_draft_does_not_call_send_draft(draft_approval_handler, gmail_writer, ack, say):
    "clicking send on an expired drafte does not call send_draft"
    handler = draft_approval_handler
    _seed_draft(handler)
    approve_body = _make_body(action="approve")
    handler.draft_timeouts[DRAFT_ID] = datetime.now() - timedelta(days=1)
    handler.handle_approval_action(ack, approve_body, say)

    gmail_writer.send_draft.assert_not_called()
    assert handler.pending_drafts[DRAFT_ID]["status"] == "expired"


def test_timed_out_sent_draft_keeps_sent_status(draft_approval_handler, gmail_writer, ack, say):
    """clicking approve on a sent draft after its timeout keeps status 'sent' and does not call send_draft"""
    handler = draft_approval_handler
    _seed_draft(handler, status="sent")
    approve_body = _make_body(action="approve")
    handler.draft_timeouts[DRAFT_ID] = datetime.now() - timedelta(days=1)
    handler.handle_approval_action(ack, approve_body, say)

    gmail_writer.send_draft.assert_not_called()
    assert handler.pending_drafts[DRAFT_ID]["status"] == "sent"


def test_click_save_then_approve_does_not_call_send_draft(draft_approval_handler, gmail_writer, ack, say):
    """clicking save then approve does not call gmail_writer.send_draft"""

    handler = draft_approval_handler
    _seed_draft(handler)
    save_body = _make_body(action="save")
    approve_body = _make_body(action="approve")
    handler.handle_approval_action(ack, save_body, say)
    handler.handle_approval_action(ack, approve_body, say)

    gmail_writer.send_draft.assert_not_called()
    assert handler.pending_drafts[DRAFT_ID]["status"] == "saved"


def test_click_reject_then_approve_does_not_call_send_draft(draft_approval_handler, gmail_writer, ack, say):
    """clicking reject then approve does not call gmail_writer.send_draft"""

    handler = draft_approval_handler
    _seed_draft(handler)
    reject_body = _make_body(action="reject")
    approve_body = _make_body(action="approve")
    handler.handle_approval_action(ack, reject_body, say)
    handler.handle_approval_action(ack, approve_body, say)

    gmail_writer.send_draft.assert_not_called()
    assert handler.pending_drafts[DRAFT_ID]["status"] == "rejected"


def test_send_uncertain_status_if_send_draft_fails(draft_approval_handler, gmail_writer, ack, say):
    """check draft status updates to send_uncertain if gmail_writer.send_draft fails"""

    handler = draft_approval_handler
    _seed_draft(handler)

    body = _make_body(action="approve")
    gmail_writer.send_draft.side_effect = TimeoutError
    handler.handle_approval_action(ack, body, say)
    handler.handle_approval_action(ack, body, say)

    gmail_writer.send_draft.assert_called_once()
    assert handler.pending_drafts[DRAFT_ID]["status"] == "send_uncertain"


def test_save_uncertain_status_if_save_draft_fails(draft_approval_handler, gmail_writer, ack, say):
    """check draft status updates to save_uncertain if gmail_writer.save_draft fails"""

    handler = draft_approval_handler
    _seed_draft(handler)

    body = _make_body(action="save")
    gmail_writer.save_draft.side_effect = TimeoutError
    handler.handle_approval_action(ack, body, say)
    handler.handle_approval_action(ack, body, say)

    gmail_writer.save_draft.assert_called_once()
    assert handler.pending_drafts[DRAFT_ID]["status"] == "save_uncertain"


def test_concurrent_approve_clicks_calls_send_draft_once(draft_approval_handler, gmail_writer, ack, say):
    started = threading.Event()
    release = threading.Event()

    def fake_send_draft(_draft):
        started.set()
        release.wait(timeout=2)
        return {"id": "msg-01"}

    handler = draft_approval_handler
    _seed_draft(handler)
    body = _make_body(action="approve")
    gmail_writer.send_draft.side_effect = fake_send_draft

    t1 = threading.Thread(target=handler.handle_approval_action, kwargs={"ack": ack, "body": body, "say": say})

    t1.start()
    assert started.wait(timeout=2)

    handler.handle_approval_action(ack, body, say)
    release.set()

    t1.join(timeout=2)

    gmail_writer.send_draft.assert_called_once()
    assert handler.pending_drafts[DRAFT_ID]["status"] == "sent"
    messages = [c.kwargs["text"] for c in say.call_args_list]
    assert any("already been processed" in m for m in messages)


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

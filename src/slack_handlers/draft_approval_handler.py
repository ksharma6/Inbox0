import logging
import threading
import uuid
from datetime import datetime, timedelta
from enum import Enum
from typing import Dict, Optional

from slack_bolt import App
from slack_bolt.context.ack import Ack
from slack_bolt.context.say import Say
from slack_sdk.errors import SlackApiError
from src.eval.app_mode import AppMode
from src.gmail.gmail_writer import GmailWriter

LABELS = {
    AppMode.LIVE: {"approve": "✅ Approve & Send", "reject": "❌ Reject", "save": "💾 Save Draft"},
    AppMode.SHADOW: {"approve": "👍 Would Send", "reject": "👎 Would Reject", "save": "✏️ Would Edit"},
}


class DraftStatus(str, Enum):
    """Review status of a draft surfaced for approval.

    A draft starts as ``PENDING`` and leaves it at most once. ``PROCESSING_SEND``
    and ``PROCESSING_SAVE`` mark a claimed draft whose Gmail call is in progress.
    ``SENT``, ``SAVED``, ``REJECTED``, and ``EXPIRED`` are final outcomes.
    ``SEND_UNCERTAIN`` and ``SAVE_UNCERTAIN`` are final statuses recorded when the
    Gmail call raised or returned no result, so its outcome is unknown.
    Members compare equal to their string values.
    """

    EXPIRED = "expired"
    PENDING = "pending"
    PROCESSING_SAVE = "processing_save"
    PROCESSING_SEND = "processing_send"
    SENT = "sent"
    SEND_UNCERTAIN = "send_uncertain"
    SAVED = "saved"
    SAVE_UNCERTAIN = "save_uncertain"
    REJECTED = "rejected"


class DraftApprovalHandler:
    """Posts email drafts to Slack for review and applies approve, reject, and save actions.

    Each draft moves out of ``pending`` at most once. Status checks and updates
    are guarded by a lock so concurrent clicks on the same draft cannot both
    act on it.

    Attributes:
        gmail_writer (GmailWriter): Writer used to send or save drafts in Gmail.
        slack_app (App): Slack Bolt app used to post and update approval messages.
        pending_drafts (Dict): Draft records keyed by draft ID, including their
            current status. Records are kept after a draft reaches a final status.
        draft_timeouts (Dict): Expiry time for each draft, keyed by draft ID.
        DRAFT_TIMEOUT_HOURS (int): Hours before a pending draft expires. Defaults to 24.
        lock (threading.Lock): Guards every read and write of a draft's status.
    """

    def __init__(self, gmail_writer: GmailWriter, slack_app: App):
        """Create a handler with empty draft storage.

        Args:
            gmail_writer (GmailWriter): Writer used to send or save drafts in Gmail.
            slack_app (App): Slack Bolt app used to post and update approval messages.
        """
        self.gmail_writer = gmail_writer
        self.slack_app = slack_app
        self.pending_drafts = {}
        self.draft_timeouts = {}
        self.DRAFT_TIMEOUT_HOURS = 24

        self.lock = threading.Lock()

    def send_draft_for_approval(self, draft: Dict, slack_user_id: str, workflow_run_id: Optional[str] = None) -> str:
        """Store a draft as pending and post it to Slack with approve, reject, and save buttons.

        Records the draft in ``pending_drafts`` with status ``pending``, sets its
        expiry time, posts the approval message, and stores the Slack message
        timestamp and channel on the draft record.

        Args:
            draft (Dict): Gmail draft dictionary returned by ``create_draft()``.
            slack_user_id (str): Slack user ID the approval message is sent to.
            workflow_run_id (Optional[str]): Workflow run ID embedded in the button
                values so the run can be resumed after an action. Defaults to None,
                which uses the legacy button value format.

        Returns:
            str: The generated draft ID.

        Raises:
            SlackApiError: If Slack rejects the approval message.
            Exception: If decoding the draft or posting the message fails for any other reason.
        """
        try:
            draft_id = str(uuid.uuid4())

            decoded_draft = self.gmail_writer.send_draft_slack(draft)

            # create message for approval
            self.pending_drafts[draft_id] = {
                "draft": draft,
                "decoded_draft": decoded_draft,
                "slack_user_id": slack_user_id,
                "workflow_run_id": workflow_run_id,
                "created_at": datetime.now(),
                "status": DraftStatus.PENDING,
            }

            self.draft_timeouts[draft_id] = datetime.now() + timedelta(hours=self.DRAFT_TIMEOUT_HOURS)

            approval_message = self._create_approval_message(decoded_draft, draft_id, workflow_run_id)

            # Send to Slack
            target = slack_user_id
            response = self.slack_app.client.chat_postMessage(
                channel=target,
                text=approval_message["text"],
                blocks=approval_message["blocks"],
            )

            self.pending_drafts[draft_id]["slack_message_ts"] = response["ts"]
            self.pending_drafts[draft_id]["slack_channel"] = target

            return draft_id

        except SlackApiError as e:
            logging.exception("Error sending draft for approval: %s", e.response["error"])
            raise
        except Exception:
            logging.exception("Unexpected error sending draft for approval")
            raise

    def _create_approval_message(
        self, decoded_draft: Dict, draft_id: str, workflow_run_id: Optional[str] = None
    ) -> Dict:
        """Build the Slack message text and blocks for a draft approval request.

        Button labels depend on the writer's app mode.

        Args:
            decoded_draft (Dict): Decoded draft with sender, recipient, subject,
                body, and optional attachment fields.
            draft_id (str): Unique draft identifier embedded in the button values.
            workflow_run_id (Optional[str]): Workflow run ID embedded in the button
                values. Defaults to None, which uses the legacy ``action_draftid`` format.

        Returns:
            Dict: A dictionary with ``text`` and ``blocks`` keys for ``chat_postMessage``.
        """
        labels = LABELS[self.gmail_writer.app_mode]

        # create email draft
        text = "*Email Draft for Approval*\n\n"
        text += f"*From:* {decoded_draft.get('sender', 'N/A')}\n"
        text += f"*To:* {decoded_draft.get('recipient', 'N/A')}\n"
        text += f"*Subject:* {decoded_draft.get('subject', 'N/A')}\n"
        text += f"*Body:* {decoded_draft.get('body', 'N/A')}\n"

        attachments = decoded_draft.get("attachment", [])
        if attachments:
            attachment_list = ", ".join(attachments)
            text += f"*Attachments:* {attachment_list}\n"

        def action_value(action_type: str) -> str:
            if workflow_run_id:
                return f"{action_type}:{workflow_run_id}:{draft_id}"
            return f"{action_type}_{draft_id}"

        # define slack blocks for approval message
        blocks = [
            {"type": "section", "text": {"type": "mrkdwn", "text": text}},
            {
                "type": "actions",
                "block_id": f"draft_approval_{draft_id}",
                "elements": [
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": labels["approve"],
                            "emoji": True,
                        },
                        "style": "primary",
                        "value": action_value("approve"),
                        "action_id": "approve_draft",
                    },
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": labels["reject"],
                            "emoji": True,
                        },
                        "style": "danger",
                        "value": action_value("reject"),
                        "action_id": "reject_draft",
                    },
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": labels["save"],
                            "emoji": True,
                        },
                        "value": action_value("save"),
                        "action_id": "save_draft",
                    },
                ],
            },
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": (
                            f"*Draft ID:* {draft_id[:8]}... | "
                            f"*Expires:* {self.draft_timeouts[draft_id].strftime('%Y-%m-%d %H:%M')}"
                        ),
                    }
                ],
            },
        ]

        return {"text": text, "blocks": blocks}

    def handle_approval_action(self, ack: Ack, body: Dict, say: Say) -> None:
        """Acknowledge a Slack button click and dispatch it to the matching action handler.

        Replies with an error if the draft is unknown. If a pending draft has
        passed its expiry time, marks it ``expired`` and replies without acting.
        Errors are logged and reported to the user instead of raised.

        Args:
            ack (Ack): Slack acknowledgment function, called first.
            body (Dict): Slack interaction payload containing the user ID and the
                clicked button's value.
            say (Say): Slack function used to reply to the user.
        """
        try:
            ack()

            # extract action details
            action = body["actions"][0]
            value = action["value"]
            user_id = body["user"]["id"]

            if ":" in value:
                action_type, _, draft_id = value.split(":", 2)
            else:
                action_type, draft_id = value.split("_", 1)

            # Check if draft exists and is still pending
            if draft_id not in self.pending_drafts:
                say(text="❌ This draft has expired or doesn't exist.")
                return

            # check if draft is expired
            with self.lock:
                draft_data = self.pending_drafts[draft_id]

                if datetime.now() > self.draft_timeouts[draft_id] and draft_data["status"] == DraftStatus.PENDING:
                    expired = True
                    draft_data["status"] = DraftStatus.EXPIRED
                else:
                    expired = False

            if expired:
                say(text="❌ This draft has expired.")
                return
            # Handle different actions
            if action_type == "approve":
                self._handle_approve(draft_id, user_id, say)
            elif action_type == "reject":
                self._handle_reject(draft_id, user_id, say)
            elif action_type == "save":
                self._handle_save(draft_id, user_id, say)
            else:
                say(text="❌ Unknown action.")

        except Exception as e:
            logging.exception("Error handling approval action: %s", e)
            say(text="❌ An error occurred while processing your request.")

    def _handle_approve(self, draft_id: str, user_id: str, say: Say) -> None:
        """Send a pending draft through Gmail and record the outcome.

        Claims the draft by moving it from ``pending`` to ``processing_send``
        under the lock. If the draft is not pending, replies that it was already
        processed and does nothing else. After the Gmail call, records ``sent``
        on a truthy result or ``send_uncertain`` on an exception or falsy result,
        then updates the Slack message and replies to the user.

        Args:
            draft_id (str): Unique draft identifier.
            user_id (str): Slack user ID of the user who clicked approve.
            say (Say): Slack function used to reply to the user.
        """
        logging.info("Draft approved - draft_id=%s user_id=%s", draft_id, user_id)
        draft_data = self.pending_drafts[draft_id]
        draft = draft_data["draft"]

        with self.lock:
            if draft_data["status"] == DraftStatus.PENDING:
                claimed = True
                draft_data["status"] = DraftStatus.PROCESSING_SEND
            else:
                claimed = False

        if not claimed:
            say(text="Email has already been processed")
            return None

        try:
            result = self.gmail_writer.send_draft(draft)

        except Exception as e:
            logging.exception("Error approving draft: %s", e)
            result = None

        with self.lock:
            if result:
                draft_data["status"] = DraftStatus.SENT
                draft_data["approved_by"] = user_id
                draft_data["approved_at"] = datetime.now()
            else:
                draft_data["status"] = DraftStatus.SEND_UNCERTAIN

        if result:
            self._update_original_message(draft_id, "✅ *APPROVED & SENT*", "success")
            say(text=f"✅ Email approved and sent successfully!\n*Message ID:* {result.get('id', 'N/A')}")
        else:
            say(text="Send status unknown, please check sent folder")
            logging.warning("Send status unknown for draft_id: %s", draft_id)

    def _handle_reject(self, draft_id: str, user_id: str, say: Say) -> None:
        """Mark a pending draft as rejected without calling Gmail.

        Moves the draft from ``pending`` to ``rejected`` under the lock. If the
        draft is not pending, replies that it was already processed and does
        nothing else. Then updates the Slack message and replies to the user.

        Args:
            draft_id (str): Unique draft identifier.
            user_id (str): Slack user ID of the user who clicked reject.
            say (Say): Slack function used to reply to the user.
        """
        logging.info("Draft rejected - draft_id=%s user_id=%s", draft_id, user_id)

        draft_data = self.pending_drafts[draft_id]

        with self.lock:
            if draft_data["status"] == DraftStatus.PENDING:
                claimed = True
                draft_data["status"] = DraftStatus.REJECTED
                draft_data["rejected_by"] = user_id
                draft_data["rejected_at"] = datetime.now()
            else:
                claimed = False

        if not claimed:
            say(text="Email has already been processed")
            return None

        self._update_original_message(draft_id, "X *REJECTED*", "danger")
        say(text="❌ Email draft rejected.")

    def _handle_save(self, draft_id: str, user_id: str, say: Say) -> None:
        """Save a pending draft to Gmail drafts and record the outcome.

        Claims the draft by moving it from ``pending`` to ``processing_save``
        under the lock. If the draft is not pending, replies that it was already
        processed and does nothing else. After the Gmail call, records ``saved``
        on a truthy result or ``save_uncertain`` on an exception or falsy result,
        then updates the Slack message and replies to the user.

        Args:
            draft_id (str): Unique draft identifier.
            user_id (str): Slack user ID of the user who clicked save.
            say (Say): Slack function used to reply to the user.
        """
        logging.info("Draft saved - draft_id=%s user_id=%s", draft_id, user_id)

        draft_data = self.pending_drafts[draft_id]
        draft = draft_data["draft"]

        with self.lock:
            if draft_data["status"] == DraftStatus.PENDING:
                claimed = True
                draft_data["status"] = DraftStatus.PROCESSING_SAVE
            else:
                claimed = False

        if not claimed:
            say(text="Email has already been processed")
            return None

        try:
            result = self.gmail_writer.save_draft(draft)

        except Exception as e:
            logging.exception("Error saving draft: %s", e)
            result = None

        with self.lock:
            if result:
                draft_data["status"] = DraftStatus.SAVED
                draft_data["saved_by"] = user_id
                draft_data["saved_at"] = datetime.now()
            else:
                draft_data["status"] = DraftStatus.SAVE_UNCERTAIN

        if result:
            self._update_original_message(draft_id, "✅ *SAVED*", "success")
            say(text=f"✅ Email saved successfully!\n*Message ID:* {result.get('id', 'N/A')}")
        else:
            say(text="Save status unknown, please check saved drafts folder")
            logging.warning("Save status unknown for draft_id: %s", draft_id)

    def _update_original_message(self, draft_id: str, status_text: str, color: str) -> None:
        """Replace the original Slack approval message with a status message and no buttons.

        Does nothing if the draft has no stored Slack message timestamp or
        channel. Errors are logged and not raised.

        Args:
            draft_id (str): Unique draft identifier.
            status_text (str): Text shown in place of the approval message.
            color (str): Status color label. Currently only logged.
        """
        logging.info(
            "Updating original message - draft_id=%s status_text=%s color=%s",
            draft_id,
            status_text,
            color,
        )
        try:
            draft_data = self.pending_drafts[draft_id]

            if "slack_message_ts" in draft_data and "slack_channel" in draft_data:
                self.slack_app.client.chat_update(
                    channel=draft_data["slack_channel"],
                    ts=draft_data["slack_message_ts"],
                    text=f"{status_text}\n\n*Original draft has been processed.*",
                    blocks=[
                        {
                            "type": "section",
                            "text": {
                                "type": "mrkdwn",
                                "text": f"{status_text}\n\n*Original draft has been processed.*",
                            },
                        }
                    ],
                )
        except Exception as e:
            logging.exception("Error updating original message: %s", e)

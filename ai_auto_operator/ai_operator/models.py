"""Small, explicit domain models for the operator lifecycle."""
from dataclasses import dataclass
from enum import Enum


class Phase(str, Enum):
    STARTING = "starting"
    WAITING_FOR_PAGE = "waiting_for_page"
    INSPECTING = "inspecting"
    READY_TO_SEND = "ready_to_send"
    SENDING = "sending"
    WAITING_FOR_RESPONSE = "waiting_for_response"
    CONTEXT_ROLLOVER = "context_rollover"
    BLOCKED = "blocked"
    STOPPED = "stopped"
    ERROR = "error"


class SendStatus(str, Enum):
    PREPARED = "prepared"
    SENDING = "sending"
    SENT = "sent"
    WAITING = "waiting"
    COMPLETED = "completed"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class PageObservation:
    url: str
    composer_visible: bool
    composer_enabled: bool
    generating: bool
    assistant_count: int
    assistant_text: str
    latest_user_text: str
    user_count: int
    context_full: bool = False
    blocker: str = ""

    @property
    def ready_for_input(self) -> bool:
        return (
            self.composer_visible
            and self.composer_enabled
            and not self.generating
            and not self.context_full
            and not self.blocker
        )


@dataclass(frozen=True)
class SendReceipt:
    text: str
    user_count_before: int
    user_count_after: int
    confirmed: bool

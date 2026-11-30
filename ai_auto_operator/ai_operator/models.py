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

class InvalidTransition(RuntimeError):
    pass


class RunStateMachine:
    """In-memory guard for the operator's high-level lifecycle."""

    _ALLOWED = {
        Phase.STARTING: {Phase.WAITING_FOR_PAGE, Phase.ERROR, Phase.STOPPED},
        Phase.WAITING_FOR_PAGE: {Phase.INSPECTING, Phase.BLOCKED, Phase.ERROR, Phase.STOPPED},
        Phase.INSPECTING: {
            Phase.READY_TO_SEND, Phase.WAITING_FOR_RESPONSE, Phase.CONTEXT_ROLLOVER,
            Phase.BLOCKED, Phase.ERROR, Phase.STOPPED,
        },
        Phase.READY_TO_SEND: {
            Phase.SENDING, Phase.WAITING_FOR_RESPONSE, Phase.CONTEXT_ROLLOVER,
            Phase.BLOCKED, Phase.ERROR, Phase.STOPPED,
        },
        Phase.SENDING: {
            Phase.READY_TO_SEND, Phase.WAITING_FOR_RESPONSE,
            Phase.BLOCKED, Phase.ERROR, Phase.STOPPED,
        },
        Phase.WAITING_FOR_RESPONSE: {
            Phase.READY_TO_SEND, Phase.CONTEXT_ROLLOVER, Phase.BLOCKED, Phase.ERROR, Phase.STOPPED,
        },
        Phase.CONTEXT_ROLLOVER: {
            Phase.READY_TO_SEND, Phase.SENDING, Phase.WAITING_FOR_RESPONSE,
            Phase.BLOCKED, Phase.ERROR, Phase.STOPPED,
        },
        Phase.BLOCKED: {Phase.WAITING_FOR_PAGE, Phase.INSPECTING, Phase.STOPPED, Phase.ERROR},
        Phase.STOPPED: {Phase.STARTING},
        Phase.ERROR: {Phase.STARTING},
    }

    def __init__(self):
        self.current = Phase.STARTING

    def transition(self, target):
        target = target if isinstance(target, Phase) else Phase(target)
        if target == self.current:
            return self.current
        if target not in self._ALLOWED[self.current]:
            raise InvalidTransition(f"Invalid operator transition: {self.current.value} -> {target.value}")
        self.current = target
        return self.current

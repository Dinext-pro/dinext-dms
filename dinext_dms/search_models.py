"""Public schemas for document search and chat."""

from datetime import datetime
from typing import Literal

from typing_extensions import NotRequired, TypedDict

from dinext_dms.console_models import DocumentScope
from dinext_dms.models import TargetRecord


class SearchFilters(TypedDict, total=False):
    related_records: list[TargetRecord]
    company: str | None
    target_doctype: str | None
    target_name: str | None
    category: str
    categories: list[str]
    tags: list[str]
    scope: DocumentScope | Literal["archive", "processing_errors"]
    processing_errors: bool
    my_approvals: bool
    folder_mode: bool
    folder: str


class SemanticSearchFormInput(TypedDict):
    query: str
    filters: NotRequired[SearchFilters | str | None]
    limit: NotRequired[int | str]


class SearchReference(TypedDict):
    document: str
    revision: str
    title: str
    version: int
    page: int
    score: float
    url: str
    excerpt: str


class SemanticSearchItem(SearchReference):
    snippet: str


class SemanticSearchResponse(TypedDict):
    results: list[SemanticSearchItem]
    status: Literal["ready", "unconfigured"]


class OpenChatFormInput(TypedDict, total=False):
    document: str | None
    revision: str | None
    filters: SearchFilters | str | None


class OpenChatResponse(TypedDict):
    session: str
    name: str
    route: list[str]


class ChatSessionFormInput(TypedDict):
    session: str


class ChatMessageFormInput(TypedDict):
    message: str


class ChatSessionSummary(TypedDict):
    name: str
    title: str
    filters_json: str
    last_message_at: datetime


class ChatMessageResponse(TypedDict):
    name: str
    role: Literal["user", "assistant"]
    status: Literal["Queued", "Processing", "Completed", "Failed", "Cancelled"]
    content: str
    references: list[SearchReference]
    error_message: NotRequired[str]


class ChatSessionResponse(TypedDict):
    session: ChatSessionSummary
    messages: list[ChatMessageResponse]


class AskQuestionFormInput(ChatSessionFormInput):
    query: str


class AskQuestionResponse(TypedDict):
    session: str
    user_message: str
    message: str


class RenameChatFormInput(ChatSessionFormInput):
    title: str


class RenameChatResponse(TypedDict):
    title: str


class DeleteChatResponse(TypedDict):
    deleted: str

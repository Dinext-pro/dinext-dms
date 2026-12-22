"""Schemas for the document catalog, cards, and saved console views."""

from datetime import date, datetime
from typing import Literal

from typing_extensions import NotRequired, TypedDict

from dinext_dms.models import (
    DeskAttachmentPreview, DocumentRevisionFormInput, RevisionActionResponse, RevisionFieldsResponse,
    RevisionSummary, TargetRecord,
)

DocumentScope = Literal["effective", "working", "related", "catalog"]
DocumentSort = Literal["modified_desc", "modified_asc", "creation_desc", "title_asc", "title_desc", "document_code_asc"]
ViewMode = Literal["grid", "large", "list"]


class ConsoleFiltersInput(TypedDict, total=False):
    query: str
    scope: DocumentScope | Literal["archive", "processing_errors"] | None
    processing_errors: bool
    my_approvals: bool
    related_records: list[TargetRecord]
    company: str | None
    target_doctype: str | None
    target_name: str | None
    view_mode: ViewMode | None
    sort_by: DocumentSort | None
    categories: list[str] | str | None
    tags: list[str] | str | None
    folder_mode: bool
    folder: str
    sidebar_width: int | float


class ConsoleFilters(TypedDict):
    query: str
    scope: DocumentScope
    processing_errors: bool
    my_approvals: bool
    related_records: list[TargetRecord]
    view_mode: ViewMode
    sort_by: DocumentSort
    categories: list[str]
    tags: list[str]
    folder_mode: NotRequired[Literal[True]]
    folder: NotRequired[str]
    sidebar_width: NotRequired[int | float]


class ConsolePageFormInput(TypedDict, total=False):
    filters: ConsoleFiltersInput | str | None
    start: int | str


class ConsoleCatalogFormInput(ConsolePageFormInput, total=False):
    cursor: str | None


class CategoryOption(TypedDict):
    name: str
    can_edit: NotRequired[bool]


class DocumentTagResponse(TypedDict):
    name: str
    color: str | None
    is_active: int
    can_edit: NotRequired[bool]


class CatalogOptionsResponse(TypedDict):
    can_create: bool
    can_import_attachments: bool
    categories: list[CategoryOption]
    companies: list[str]


class UploadLimit(TypedDict):
    allowed_file_types: list[str]
    max_file_size: int


class ConsoleUploadLimits(TypedDict):
    managed: UploadLimit
    native: UploadLimit
    zip: UploadLimit


class ConsoleOptionsResponse(CatalogOptionsResponse):
    can_save_view: bool
    tags: list[DocumentTagResponse]
    chat_available: bool
    semantic_available: bool
    upload_limits: ConsoleUploadLimits
    can_create_categories: NotRequired[bool]
    can_create_tags: NotRequired[bool]


class RevisionFileMetadata(TypedDict, total=False):
    document_date: datetime
    filename: str | None
    preview_ready: bool
    preview_status: str | None
    ocr_status: str | None


class ReviewTransition(TypedDict):
    action: str
    next_state: str
    transition_uuid: str
    comment_is_required: bool


class ConsoleInlinePreview(DeskAttachmentPreview):
    viewer: NotRequired[str]
    bundle: NotRequired[str]


class CardRevision(RevisionSummary, RevisionFileMetadata):
    inline_preview: NotRequired[ConsoleInlinePreview]
    prepares_preview: NotRequired[bool]
    can_submit: NotRequired[bool]
    can_request_review: NotRequired[bool]
    can_discard: NotRequired[bool]
    review_workflow: NotRequired[str | None]
    review_transition: NotRequired[ReviewTransition]
    review_transitions: NotRequired[list[ReviewTransition]]
    approval_actions: NotRequired[list[RevisionActionResponse]]
    routing_error: NotRequired[str]


class DocumentReference(TargetRecord):
    id: str
    revision: str | None
    relation: str
    can_remove: bool


class ManagedDocumentResponse(TypedDict):
    name: str
    primary_context: TargetRecord | None
    company: str | None
    category: str
    effective: CardRevision | None
    working: CardRevision | None
    history: list[CardRevision]
    references: list[DocumentReference]
    can_edit_references: bool
    can_revise: bool


class ConsoleDocumentResponse(ManagedDocumentResponse):
    can_share: bool
    expiry_date: date | str | None
    review_date: date | str | None
    can_edit_tags: bool
    tags: list[DocumentTagResponse]
    selected_revision: NotRequired[str]
    card_fields: NotRequired[RevisionFieldsResponse]


class StandaloneVersion(TypedDict):
    name: str
    version_number: int
    release_date: str
    change_log: str
    file_size: int
    ocr_status: str
    preview_status: str
    has_preview: bool
    download_url: str
    preview_url: str


class StandaloneMetadata(TypedDict):
    name: str
    document_name: str
    document_code: str | None
    category: str | None
    status: str | None
    ocr_status: str | None
    parties: str | None
    use_native_actions: Literal[True]
    revision: NotRequired[str]
    version: NotRequired[int]
    original_file: NotRequired[str | None]
    original_download: NotRequired[str]
    document_file: NotRequired[str | None]
    document_download: NotRequired[str | None]
    is_markdown: NotRequired[int]


class StandaloneDocumentResponse(TypedDict):
    standalone: StandaloneMetadata
    versions: list[StandaloneVersion]
    card_fields: NotRequired[RevisionFieldsResponse]


class OpenDocumentFormInput(DocumentRevisionFormInput):
    sidebar: NotRequired[int | str]
    preferred_revision: NotRequired[str | None]


class LinkedActionRevision(TypedDict):
    name: str
    document: str
    revision_number: int


class CatalogDocument(RevisionSummary):
    company: str | None
    category: str
    physical_folder: NotRequired[str | None]
    action_revision: NotRequired[str]
    action_revisions: NotRequired[list[LinkedActionRevision]]
    snippet: NotRequired[str]


class RevisionCatalogResponse(TypedDict):
    items: list[CatalogDocument]
    next: int | None
    next_scan: NotRequired[int]


class ConsoleCatalogDocument(CatalogDocument, RevisionFileMetadata):
    tags: list[DocumentTagResponse]
    folder_path: NotRequired[str]


class ConsoleCatalogFolder(TypedDict):
    is_folder: Literal[True]
    name: str
    document: str
    folder_id: str
    file_name: str
    title: str
    is_private: bool
    can_write: bool
    can_delete: bool
    can_move: bool
    document_date: datetime
    folder_path: str
    thumbnails: list[str]


class FolderBreadcrumb(TypedDict):
    name: str
    label: str


class ConsolePageResponse(TypedDict):
    items: list[ConsoleCatalogDocument | ConsoleCatalogFolder]
    next: int | None
    page_size: int
    next_cursor: NotRequired[str]
    reset_paging: NotRequired[bool]
    exact_match: NotRequired[bool]
    unavailable: NotRequired[bool]
    folder_unavailable: NotRequired[bool]
    notice: NotRequired[str]
    breadcrumbs: NotRequired[list[FolderBreadcrumb]]
    can_create_folder: NotRequired[bool]
    can_move_to_root: NotRequired[bool]


class SaveViewFormInput(TypedDict):
    view_name: str
    filters: ConsoleFiltersInput | str | None


class SavedViewResponse(TypedDict):
    name: str
    view_name: str
    filters: ConsoleFilters | None
    folder_unavailable: NotRequired[bool]


class TrashCatalogFormInput(ConsolePageFormInput, total=False):
    query: str


class TrashedRecord(TypedDict):
    category: str
    deleted_at: datetime
    can_purge: bool


class TrashedRevision(RevisionSummary, TrashedRecord):
    pass


class TrashedDocument(TrashedRecord):
    name: str
    title: str
    document: str


class TrashCatalogResponse(TypedDict):
    items: list[TrashedRevision | TrashedDocument]
    next: int | None
    page_size: int
    unavailable: NotRequired[bool]

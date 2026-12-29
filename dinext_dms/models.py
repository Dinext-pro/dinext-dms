"""Request and response schemas for the DMS RPC boundary."""

from datetime import date, datetime
from typing import Literal

from typing_extensions import NotRequired, TypedDict

FolderOperation = Literal["create", "update", "move", "delete"]
FolderFlag = Literal[0, 1, "0", "1", False, True]
ShareFileVersion = Literal["Original", "Searchable PDF"]
DocumentFieldValues = dict[str, object]


class DocumentFormInput(TypedDict):
    document: str


class RevisionFormInput(TypedDict):
    revision: str


class DocumentRevisionFormInput(DocumentFormInput):
    revision: NotRequired[str | None]


class DocumentRevisionTargetFormInput(DocumentFormInput, RevisionFormInput):
    pass


class FolderAccessAssignments(TypedDict):
    read_roles: list[str]
    full_roles: list[str]
    read_departments: list[str]
    full_departments: list[str]


class FolderAccessUpdate(TypedDict):
    inherit: bool
    assignments: FolderAccessAssignments
    version: str


class FolderAccessResponse(FolderAccessUpdate):
    inherited: FolderAccessAssignments
    source_label: str | None


class ManageFolderFormInput(TypedDict):
    operation: FolderOperation
    folder: NotRequired[str | None]
    parent: NotRequired[str | None]
    title: NotRequired[str | None]
    is_private: NotRequired[FolderFlag | None]
    is_dms: NotRequired[FolderFlag | None]
    access: NotRequired[str | FolderAccessUpdate | None]


class ManageFolderResponse(TypedDict):
    name: str | None
    parent: str


class FolderOptionFilters(TypedDict, total=False):
    move_folder: str | None
    writable_only: int


class FolderOptionsFormInput(TypedDict):
    doctype: str
    txt: str | None
    searchfield: str
    start: int
    page_len: int
    filters: NotRequired[FolderOptionFilters | str | None]


FolderOptionsResponse = list[tuple[str, str]]


class CreateShareLinkFormInput(DocumentRevisionFormInput):
    expiration_days: NotRequired[int | str]
    file_version: NotRequired[ShareFileVersion]
    hide_download_button: NotRequired[int | bool | str | None]
    max_views: NotRequired[int | str | None]
    passcode: NotRequired[str | int | None]


class CreateShareLinkResponse(TypedDict):
    name: str
    url: str
    expires_at: datetime
    max_views: int
    has_passcode: bool


class ShareLinkResponse(TypedDict):
    name: str
    expires_at: datetime
    file_version: ShareFileVersion
    hide_download_button: int
    enabled: int
    creation: datetime
    owner: str
    custom_dinext_revision: str
    access_count: int
    max_views: int
    last_accessed_at: datetime | None
    has_passcode: bool


class ShareLinkFormInput(TypedDict):
    name: str


class RevokeShareLinkResponse(ShareLinkFormInput):
    enabled: Literal[0]


class AttachmentOptionsFormInput(TypedDict, total=False):
    source_doctype: str | None


class AttachmentFilterOption(TypedDict):
    key: Literal["project", "company", "customer", "supplier"]
    label: str
    options: str


class AttachmentOptionsResponse(TypedDict):
    extra_filters: list[AttachmentFilterOption]
    companies: list[str]
    categories: list[str]
    formats: list[str]
    batch_limit: int


class AttachmentFilters(TypedDict, total=False):
    search: str
    record: str
    from_date: str
    to_date: str
    format: str
    project: str
    company: str
    customer: str
    supplier: str


class AttachmentCandidatesFormInput(TypedDict):
    source_doctype: str
    filters: NotRequired[AttachmentFilters | str | None]
    start: NotRequired[int | str]


class AttachmentCandidate(TypedDict):
    file: str
    filename: str
    added_at: datetime
    source_doctype: str
    source_name: str
    format: str
    state: Literal["registered", "available", "unsupported"]
    selection: str | None
    can_select: bool
    preview_inline: bool
    document: NotRequired[str]
    revision: NotRequired[str]


class AttachmentCandidatesResponse(TypedDict):
    items: list[AttachmentCandidate]
    next: int | None


class AttachmentSelectionFormInput(TypedDict):
    file: str
    selection: str


class RegisterAttachmentsFormInput(TypedDict):
    source_doctype: str
    entries: list[AttachmentSelectionFormInput] | str
    company: str
    category: str


class AttachmentRegistration(TypedDict):
    status: Literal["added", "skipped", "error"]
    message: str
    document: NotRequired[str]
    revision: NotRequired[str]


class RegisteredAttachment(AttachmentRegistration):
    file: str


class RegisterAttachmentsResponse(TypedDict):
    items: list[RegisteredAttachment]


class DeskAttachmentFormInput(DocumentFormInput):
    doctype: str
    name: str


class ResolveFileFormInput(TypedDict):
    file: str


class ResolveFileResponse(TypedDict):
    document: str
    revision: str | None


class RevisionActionResponse(TypedDict):
    action: str
    next_state: str
    label: str
    decision: Literal["approve", "reject"] | None
    task_name: str
    transition_uuid: str
    comment_is_required: bool


class DocumentFieldRule(TypedDict):
    show: bool
    required: bool


class DocumentTableColumns(TypedDict):
    read: list[str]
    edit: list[str]


class FieldProjection(TypedDict):
    values: DocumentFieldValues
    fields: list[str]
    editable: list[str]
    table_columns: dict[str, DocumentTableColumns]
    rules: dict[str, DocumentFieldRule]
    stamp: str | None


class DocumentTagResponse(TypedDict):
    name: str
    color: str | None
    is_active: int
    can_edit: NotRequired[bool]


class RevisionFieldProjection(FieldProjection):
    provider: NotRequired[Literal["dinext_dms"]]
    new_revision_fields: NotRequired[list[str]]
    tags: NotRequired[list[DocumentTagResponse]]


class RevisionFieldsResponse(RevisionFieldProjection):
    can_edit_tags: NotRequired[bool]
    workflow_diagram_available: bool
    checklists: NotRequired[dict]


class CreationFieldsFormInput(TypedDict, total=False):
    category: str | None
    company: str | None
    document: str | None
    reuse_original: int | bool | str
    reuse_revision: str | None


class CreationFieldsResponse(FieldProjection):
    provider: Literal["dinext_dms"]
    required: list[str]


class EditDocumentFormInput(DocumentRevisionFormInput):
    changes: NotRequired[DocumentFieldValues | str | None]
    expected: NotRequired[str | None]
    operation_id: NotRequired[str | None]


class EditDocumentResponse(TypedDict):
    document: str
    revision: NotRequired[str]


class RevisionSummary(TypedDict):
    name: str
    title: str
    document: str
    number: int
    document_number: str | None
    state: str
    workflow_state: str | None
    publication_status: str | None
    effective_date: date | str | None
    superseded_by: str | None
    acknowledgment_state: str | None
    sealed_at: datetime | str | None


class IngestRevisionFormInput(TypedDict):
    operation_id: str
    title: str
    document_number: NotRequired[str | None]
    document: NotRequired[str | None]
    company: NotRequired[str | None]
    category: NotRequired[str | None]
    management_mode: NotRequired[str | None]
    primary_doctype: NotRequired[str | None]
    primary_name: NotRequired[str | None]
    reuse_revision: NotRequired[str | None]
    field_values: NotRequired[DocumentFieldValues | str | None]


class SubmitRevisionFormInput(RevisionFormInput):
    operation_id: str


class RequestReviewFormInput(SubmitRevisionFormInput):
    expected_workflow: NotRequired[str | None]
    transition_uuid: NotRequired[str | None]
    comment: NotRequired[str | None]


class TargetRecord(TypedDict):
    doctype: str
    name: str
    exact: NotRequired[bool]


class RelatedDocumentsFormInput(TypedDict):
    target_doctype: str
    target_name: str


class LinkDocumentFormInput(DocumentRevisionFormInput, RelatedDocumentsFormInput):
    relation: NotRequired[Literal["Related", "Evidence"]]


class LinkDocumentResponse(TypedDict):
    name: str


class UnlinkDocumentFormInput(DocumentFormInput):
    reference: str


class DeskAttachmentPreview(TypedDict):
    url: str
    format: str


class DeskAttachmentItem(ResolveFileResponse):
    title: str
    managed: bool
    can_detach: NotRequired[bool]
    preview: NotRequired[DeskAttachmentPreview]


class DeskAttachmentContext(TypedDict):
    items: list[DeskAttachmentItem]
    files: dict[str, ResolveFileResponse]
    can_attach: bool
    can_create: bool
    company: str | None
    has_related_documents: bool


class TargetPickerFilters(TypedDict, total=False):
    purpose: Literal["settings", "filter", "trash_filter", "link", "read", "write"]


class TargetPickerFormInput(TypedDict):
    doctype: str
    txt: str
    searchfield: str
    start: int
    page_len: int
    filters: NotRequired[TargetPickerFilters | str | None]

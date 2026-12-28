DOCUMENT = "Document"
OWNER_FIELD = "custom_document_management_provider"
PROVIDER = "dinext_dms"
TAGS_FIELD = "tags"
VERSION = "Document Version"
VERSIONS_FIELD = "custom_dinext_versions"
VERSION_FILE_NAME = "custom_dinext_file_name"
VERSION_SHA256 = "custom_dinext_file_sha256"
TAG_LINK = "Document Tag Link"
REVISION_TAG = "Dinext Document Revision Tag"
CATEGORY = "Document Category"
REVISION = "Dinext Document Revision"
REFERENCE = "Dinext Document Reference"
DETACHED_ATTACHMENT = "Detached Attachment"

ARCHIVE = "Archive"
CONTROLLED = "Controlled"
MODES = (ARCHIVE, CONTROLLED)

DRAFT = "Draft"
SUBMITTED = "Submitted"
APPROVED = "Approved"
REGISTERED = "Registered"
REJECTED = "Rejected"
WITHDRAWN = "Withdrawn"
PENDING = "Pending Approval"
TERMINAL = {SUBMITTED, APPROVED, REGISTERED, REJECTED, WITHDRAWN}

READER = "Dinext DMS Reader"
EDITOR = "Dinext DMS Editor"
REGISTRAR = "Dinext DMS Registrar"
APPROVER = "Dinext DMS Approver"
ACKNOWLEDGER = "Dinext DMS Acknowledger"
ROLES = (READER, EDITOR, REGISTRAR, APPROVER, ACKNOWLEDGER)

ACK_STATE = "acknowledgment_state"
ACK_READY = "Acknowledgment Not Started"
ACK_PENDING = "Pending Acknowledgment"
ACK_COMPLETED = "Acknowledgment Completed"
ACK_START = "Request Document Acknowledgment"
ACK_CONFIRM = "Acknowledge Document Revision"
ACK_DIGEST = "Documents for Acknowledgment"

SETTINGS = "Document Management Settings"
LINK_RULES = "custom_dinext_link_rules"
LINK_DOCTYPES = "custom_dinext_link_doctypes"
ALLOW_WITHOUT_PRIMARY_READ = "custom_dinext_allow_without_primary_read"
LINK_RULE = "Dinext DMS Link Rule"

MANAGEMENT_MODE = "custom_management_mode"
COMPANY = "custom_company"
TARGET_DOCTYPE = "custom_primary_doctype"
TARGET_NAME = "custom_primary_name"
TARGET_CREATION = "custom_primary_creation"
EFFECTIVE = "custom_effective_revision"
WORKING = "custom_working_revision"
CATEGORY_MODE = "custom_dinext_mode"
DOCUMENT_DATA_TAB = "custom_dinext_data_tab"
REVISION_AUTHOR = "custom_dinext_revision_author"

REQUEST_REVIEW = "Request Document Review"
APPROVE_ACTION = "Approve Document Revision"
REJECT_ACTION = "Reject Document Revision"
WITHDRAW_ACTION = "Withdraw Document Revision"

INLINE_PREVIEW_TYPES = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "txt": "text/plain; charset=utf-8",
}

MAX_FILE_SIZE = 25 * 1024 * 1024

EFFECTIVE_DATE = "custom_dinext_effective_date"
RELEASE_IN_REVIEW = "In Review"
AWAITING_EFFECTIVE_DATE = "Awaiting Effective Date"
EFFECTIVE_STATUS = "Effective"
SUPERSEDED = "Superseded"

APPROVAL_SELECTION_ENABLED = "custom_dinext_document_approvers"
APPROVAL_SELECTION_POLICY = "custom_dinext_approver_policy"
APPROVAL_TAB = "custom_dinext_approvers_tab"
APPROVAL_SECTION = "custom_dinext_approvers_section"
REVIEW_REQUESTED = "review_requested"
ACK_REQUESTED = "ack_requested"
WORKFLOW_REQUEST_FIELDS = (REVIEW_REQUESTED, ACK_REQUESTED)
APPROVAL_USERS = "custom_dinext_approval_users"
APPROVAL_GROUPS = "custom_dinext_approval_groups"
APPROVAL_DEPARTMENTS = "custom_dinext_approval_departments"
APPROVAL_FIELDS = frozenset({APPROVAL_USERS, APPROVAL_GROUPS, APPROVAL_DEPARTMENTS})
APPROVAL_ASSIGNEES = "assigned_approvers"

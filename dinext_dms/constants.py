DOCUMENT = "Document"
LEGACY_DOCUMENT = "Dinext Document"
OWNER_FIELD = "custom_document_management_provider"
PROVIDER = "dinext_dms"
TAGS_FIELD = "custom_dinext_tags"
VERSION = "Dinext Document Version"
TAG_LINK = "Dinext Document Tag"
CATEGORY = "Document Category"
REVISION = "Dinext Document Revision"
REFERENCE = "Dinext Document Reference"

ARCHIVE = "Archive"
CONTROLLED = "Controlled"
MODES = (ARCHIVE, CONTROLLED)

DRAFT = "Draft"
APPROVED = "Approved"
REGISTERED = "Registered"
REJECTED = "Rejected"
WITHDRAWN = "Withdrawn"
PENDING = "Pending Approval"
TERMINAL = {APPROVED, REGISTERED, REJECTED, WITHDRAWN}

READER = "Dinext DMS Reader"
EDITOR = "Dinext DMS Editor"
REGISTRAR = "Dinext DMS Registrar"
APPROVER = "Dinext DMS Approver"
ROLES = (READER, EDITOR, REGISTRAR, APPROVER)

TARGET_TYPES = (
    "Project",
    "Task",
    "Contract",
    "CRM Deal",
    "Customer",
    "Supplier",
    "Purchase Invoice",
    "Sales Invoice",
)
MANAGEMENT_MODE = "custom_management_mode"
COMPANY = "custom_company"
TARGET_DOCTYPE = "custom_primary_doctype"
TARGET_NAME = "custom_primary_name"
TARGET_CREATION = "custom_primary_creation"
EFFECTIVE = "custom_effective_revision"
WORKING = "custom_working_revision"
CATEGORY_MODE = "custom_dinext_mode"

REQUEST_REVIEW = "Request Document Review"
APPROVE_ACTION = "Approve Document Revision"
REJECT_ACTION = "Reject Document Revision"
WITHDRAW_ACTION = "Withdraw Document Revision"

MAX_FILE_SIZE = 25 * 1024 * 1024

"""The DMS folder view projects the readable physical File tree rooted at Home."""

from contextlib import nullcontext
from functools import cached_property

import frappe
from frappe import _
from frappe.core.api.file import move_file
from frappe.model.rename_doc import rename_doc
from frappe.utils import cint

from dinext_dms import constants as c, scope_access
from dinext_dms.scope_access import Access
from dinext_dms.access import can_use_documents
from dinext_dms.file_markers import IS_DMS
from dinext_dms.models import (
    FolderAccessResponse, FolderOptionsFormInput, FolderOptionsResponse, ManageFolderFormInput, ManageFolderResponse,
)

HOME = "Home"
SYSTEM_FOLDERS = {HOME, "Home/Attachments"}


def _unavailable():
    frappe.throw(_("Folder is unavailable."), frappe.PermissionError)


def _require_console():
    if not can_use_documents(frappe.session.user):
        _unavailable()


def _system(row):
    return row.name in SYSTEM_FOLDERS or cint(row.is_home_folder) or cint(row.is_attachments_folder)


def _marked(row):
    return bool(cint(row.get(IS_DMS))) and not _system(row)


def _file(row):
    return frappe.get_doc({"doctype": "File", **row})


def _file_permission(permtype, record=None, *, physical=False):
    # File controllers may emit messages containing the full path, including from
    # nested permission checks. Preserve the caller's messages and any outer check.
    messages = frappe.local.message_log
    outer_check = frappe.flags.pop("has_permission_check_logs", None)
    frappe.local.message_log = []
    try:
        from dinext_dms.file_access import checking_native_file

        with checking_native_file(record.name) if physical and record else nullcontext():
            return frappe.has_permission("File", permtype, doc=record)
    except frappe.PermissionError:
        return False
    finally:
        frappe.local.message_log = messages
        if outer_check is not None:
            frappe.flags.has_permission_check_logs = outer_check
        else:
            frappe.flags.pop("has_permission_check_logs", None)


def _belongs_to_home(row):
    return row.name == HOME and cint(row.is_home_folder) and not row.folder


def _consistent_name(row):
    if _belongs_to_home(row):
        return row.file_name == HOME
    folder, separator, title = row.name.rpartition("/")
    return bool(separator and folder == row.folder and title == row.file_name and title not in ("", ".", "..")
                and '\\' not in title)


class FolderTree:
    def __init__(self, *, order_by="name"):
        self.rows = {row.name: row for row in frappe.get_all(
            "File", filters={"is_folder": 1}, fields=["*"], order_by=order_by, limit_page_length=0,
        )}
        self._locations = {}
        self._writable = {}
        self.policy = scope_access.FolderPolicies(self.rows)
        self.user = frappe.session.user
        self.visible = {name: row for name, row in self.rows.items()
                        if _marked(row) and self.location(name) == name}

    def location(self, name):
        """Return the closest visible folder, virtual root, or None for a denied/broken path."""
        if not name:
            return ""
        path = []
        visiting = set()
        cursor = name
        location = None
        while cursor and cursor not in visiting:
            if cursor in self._locations:
                location = self._locations[cursor]
                break
            row = self.rows.get(cursor)
            if not row or not _consistent_name(row) or not _file_permission("read", _file(row), physical=True):
                self._locations[cursor] = None
                break
            path.append(row)
            visiting.add(cursor)
            if _belongs_to_home(row):
                location = ""
                break
            cursor = row.folder
        for row in reversed(path):
            if location is not None and _marked(row):
                location = row.name
            self._locations[row.name] = location
        location = self._locations.get(name)
        if location and self.policy.level(location, self.user) < Access.READ:
            return None
        return location

    def display_parent(self, name):
        return self.location(self.visible[name].folder) or ""

    def safe_reference(self, folder):
        if not folder or folder not in self.visible:
            return ""
        physical_parent = self.rows[folder].folder
        while physical_parent and physical_parent != HOME:
            row = self.rows.get(physical_parent)
            if not row:
                return ""
            if _marked(row) and physical_parent not in self.visible:
                return self.policy.reference(folder) or ""
            physical_parent = row.folder
        return folder

    def descendants(self, name):
        """Visible marked descendants, excluding the folder itself."""
        result = set()
        for candidate in self.visible:
            parent = self.display_parent(candidate)
            while parent and parent != name:
                parent = self.display_parent(parent)
            if parent == name and candidate != name:
                result.add(candidate)
        return result

    @cached_property
    def _occupied(self):
        occupied = set()
        for doctype in ("File", c.DOCUMENT, c.REVISION):
            table = frappe.qb.DocType(doctype)
            occupied.update(frappe.qb.from_(table).select(table.folder).distinct()
                            .where(table.folder.isnotnull()).run(pluck=True))
        return occupied

    def can_write(self, name):
        name = name or HOME
        if name not in self._writable:
            row = self.rows.get(name)
            self._writable[name] = bool(
                row and self.location(name) is not None and self.policy.level(name, self.user) == Access.FULL
                and _file_permission("write", _file(row), physical=True)
            )
        return self._writable[name]

    def permissions(self, name):
        row = self.visible.get(name) if name else self.rows.get(HOME)
        readable = bool(row and self.location(row.name) is not None)
        source = bool(name and readable)
        create = bool(readable and self.policy.level(row.name, self.user) == Access.FULL and _file_permission("create"))
        write = bool(source and self.can_write(row.name))
        return {
            "create": create,
            "write": write,
            "move": write and self.can_write(row.folder),
            "delete": bool(source and self.policy.level(name, self.user) == Access.FULL
                           and _file_permission("delete", _file(row), physical=True) and name not in self._occupied),
        }


def _renaming_row(row, target):
    # A native File move prepares the row before renaming its key. A parent's
    # already authorized rename can still be traversing its children.
    expected = f"{row.folder}/{row.file_name}"
    active = frappe.flags.dms_folder_renames or {}
    identity = active.get(row.name)
    return expected == target or bool(identity and identity[1] == row.creation)


def _readable_path(name, *, lock=False, marked=False, exclude=None, native_rename=False, target=None):
    if not isinstance(name, str) or not name or len(name) > 140:
        return None
    cursor, seen, path = name, set(), []
    while cursor:
        row = frappe.db.get_value("File", cursor, "*", as_dict=True, for_update=lock and cursor not in SYSTEM_FOLDERS)
        if not row or not row.is_folder or row.name in seen or row.name == exclude:
            break
        if not _consistent_name(row) and not (native_rename and _renaming_row(row, None if path else target)):
            break
        if not path and marked and not _marked(row):
            break
        record = _file(row)
        if not _file_permission("read", record, physical=True):
            break
        path.append(record)
        if _belongs_to_home(row):
            return path
        seen.add(row.name)
        cursor = row.folder
    return None


def readable_folder(name):
    return bool(_readable_path(name) and scope_access.folder_level(name, frappe.session.user) >= Access.READ)


def _full_folder(record):
    if scope_access.folder_level(record.name, frappe.session.user) < Access.FULL:
        _unavailable()


def _locked_path(name, *, marked=False, exclude=None, native_rename=False, target=None):
    """Use current reads for every mutable ancestor until the caller commits."""
    path = _readable_path(name, lock=True, marked=marked, exclude=exclude, native_rename=native_rename, target=target)
    if not path:
        _unavailable()
    return path


def validate_assignment(name):
    if name not in (None, ""):
        record = _locked_path(folder_identity(name), marked=True)[0]
        _full_folder(record)
        return record.name
    return None


def _before_change(doc, method):
    if method == "before_change" and doc.name and not doc.is_new():
        return frappe.get_doc(doc.doctype, doc.name, for_update=True)
    return doc.get_doc_before_save()


def guard_document_folder(doc, method=None):
    old = _before_change(doc, method)
    if old and old.folder != doc.folder and old.folder:
        _full_folder(_locked_path(old.folder)[0])
    if not doc.folder or old and old.folder == doc.folder:
        return
    if doc.get(c.OWNER_FIELD) == c.PROVIDER:
        doc.folder = validate_assignment(doc.folder)
    elif doc.folder not in SYSTEM_FOLDERS:
        # Standalone Document retains its own field policy. Its Link still participates
        # in the native File deletion race.
        if not frappe.db.get_value("File", doc.folder, "name", for_update=True):
            _unavailable()


def _has_dms_descendant(name):
    pending, visited = {name}, {name}
    while pending:
        children = frappe.get_all("File", filters={"is_folder": 1, "folder": ["in", sorted(pending)]},
                                  fields=["name", IS_DMS])
        if any(row.get(IS_DMS) for row in children):
            return True
        pending = {row.name for row in children} - visited
        visited.update(pending)
    return False


def _lock_file_parent(name):
    if name and name not in SYSTEM_FOLDERS:
        # Ordinary File attachments keep their native permission policy. Locking the
        # destination makes their insert/move serialize with an empty-folder delete.
        if not frappe.db.get_value("File", name, "name", for_update=True):
            _unavailable()


def guard_file_folder(doc, method=None):
    old = _before_change(doc, method)
    if old and cint(old.is_folder) != cint(doc.is_folder):
        frappe.throw(_("The type of an existing File cannot be changed."))
    changed_parent = not old or old.folder != doc.folder
    if old and old.is_folder and _system(old):
        if any(old.get(key) != doc.get(key) for key in (
            "folder", "file_name", "is_private", "is_folder", "is_home_folder", "is_attachments_folder", IS_DMS,
        )):
            frappe.throw(_("Home and Attachments are protected folders."))
        return
    if doc.is_folder and _system(doc):
        if doc.get(IS_DMS) or old and not _system(old):
            frappe.throw(_("Home and Attachments are protected folders."))
        return
    if not doc.is_folder:
        if changed_parent:
            _lock_file_parent(doc.folder)
        return
    if not (_marked(doc) or old and _marked(old) or old and changed_parent and _has_dms_descendant(old.name)):
        if changed_parent:
            _lock_file_parent(doc.folder)
        return
    if old and any(old.get(key) != doc.get(key) for key in (IS_DMS, "folder", "file_name", "is_private")):
        source_path = _locked_path(old.name)
        _full_folder(source_path[0])
        if not _file_permission("write", source_path[0], physical=True):
            _unavailable()
        if _marked(old) and not _marked(doc):
            if scope_access.folder_policies().source(old.name) != "":
                _unavailable()
            scope_access.remove_settings(old.name)
    if changed_parent or not old or old.get(IS_DMS) != doc.get(IS_DMS):
        destination = _locked_path(doc.folder, exclude=old.name if old else None)[0]
        _full_folder(destination)
        if old and changed_parent:
            _require_move_parents(source_path[1], destination)


def _require_empty(name):
    # These locking reads see an assignment which committed while the folder lock was awaited.
    for doctype in ("File", c.DOCUMENT, c.REVISION):
        if frappe.db.get_value(doctype, {"folder": name}, "name", for_update=True):
            frappe.throw(_("Only an empty folder can be deleted."))


def guard_folder_delete(doc, method=None):
    if doc.is_folder:
        if _system(doc):
            frappe.throw(_("Home and Attachments are protected folders."))
        if _marked(doc):
            _full_folder(_locked_path(doc.name)[0])
        _require_empty(doc.name)
        if _marked(doc):
            scope_access.remove_settings(doc.name)


def ensure_folder_settings(doc, method=None):
    if doc.is_folder and _marked(doc):
        scope_access.ensure_settings(doc.name)


def _title(title):
    if (not isinstance(title, str) or not title.strip() or title.strip() in {".", ".."}
            or any(char in title for char in ("/", "\\")) or any(ord(char) < 32 for char in title)):
        frappe.throw(_("Enter a valid folder name."))
    return title.strip()


def guard_folder_rename(doc, method, old, new, merge=False):
    if not doc.is_folder:
        return
    if _system(doc):
        frappe.throw(_("Home and Attachments are protected folders."))
    if not (_marked(doc) or _has_dms_descendant(old) or frappe.db.exists(c.REVISION, {"folder": old})):
        return
    destination, _, title = new.rpartition("/")
    if merge or not destination or _title(title) != title:
        frappe.throw(_("Enter a valid folder name."))
    # File Manager saves the new folder/title before renaming its key. The native
    # recursive pass also rewrites child links before renaming those children.
    source = _locked_path(old, native_rename=True, target=new)[0]
    _full_folder(source)
    if not _file_permission("write", source, physical=True):
        _unavailable()
    destination_doc = _locked_path(destination, exclude=old, native_rename=True)[0]
    old_parent = old.rpartition("/")[0]
    if old_parent != destination:
        # Before File recursively renames a child, the parent key and the child's
        # folder Link have already been rewritten. Its exact parent move was authorized.
        active_parent = (frappe.flags.dms_folder_renames or {}).get(destination)
        if active_parent != (old_parent, destination_doc.creation):
            _require_move_parents(_locked_path(old_parent)[0], destination_doc)
    frappe.flags.setdefault("dms_folder_renames", {})[new] = (old, doc.creation)


def after_folder_rename(doc, method, old, new, merge=False):
    if active := frappe.flags.dms_folder_renames:
        active.pop(new, None)
    if not doc.is_folder or merge or not (
        _marked(doc) or _has_dms_descendant(new) or frappe.db.exists(c.REVISION, {"folder": new})
    ):
        return
    destination, _, title = new.rpartition("/")
    # A plain Frappe rename can arrive without the File Manager preparing the title/parent.
    # Frappe has already updated Link fields and recursively renamed child folders.
    if (doc.folder, doc.file_name) != (destination, title):
        frappe.db.set_value("File", new, {"folder": destination, "file_name": title}, update_modified=False)
    from dinext_dms.console import rename_saved_folder

    rename_saved_folder(old, new, doc.creation)


def _destination(parent, *, exclude=None):
    if parent is not None and not isinstance(parent, str):
        _unavailable()
    destination = _locked_path(folder_identity(parent) or HOME, marked=bool(parent), exclude=exclude)[0]
    _full_folder(destination)
    return destination


def _require_move_parents(old_parent, destination):
    for record in (old_parent, destination):
        _full_folder(record)
        if not _file_permission("write", record, physical=True):
            _unavailable()


def _flag(value):
    if value not in (0, 1, "0", "1", False, True):
        frappe.throw(_("Invalid folder settings."))
    return cint(value)


def folder_identity(ref):
    if not isinstance(ref, str) or not ref or "/" in ref or ref in SYSTEM_FOLDERS:
        return ref
    return scope_access.folder_policies().resolve(ref)


@frappe.whitelist(methods=["GET", "POST"])
def get_folder_access(folder: str) -> FolderAccessResponse:
    _require_console()
    record = _locked_path(folder_identity(folder), marked=True)[0]
    _full_folder(record)
    if not _file_permission("write", record, physical=True):
        _unavailable()
    return scope_access.settings_payload(record.name, frappe.session.user)


@frappe.whitelist(methods=["GET", "POST"])
def get_access_subjects(doctype: str, text: str = "", folder: str = "", parent: str = ""):
    _require_console()
    if doctype not in {"Role", "Department"}:
        _unavailable()
    if folder:
        record = _locked_path(folder_identity(folder), marked=True)[0]
        _full_folder(record)
        if not _file_permission("write", record, physical=True):
            _unavailable()
    else:
        if not _file_permission("create"):
            _unavailable()
        _destination(parent)
    if not frappe.db.exists("DocType", doctype):
        return []
    names = frappe.get_all(doctype, filters={"name": ("like", "%" + text[:140] + "%")},
                           pluck="name", order_by="name", limit_page_length=20)
    return [{"value": name, "description": ""} for name in names]


@frappe.whitelist(methods=["POST"])
def manage_folder(operation, folder=None, parent=None, title=None, is_private=None, is_dms=None,
                  access=None) -> ManageFolderResponse:
    """Create, update, move, or delete a readable DMS folder."""
    form_input: ManageFolderFormInput = {
        "operation": operation, "folder": folder, "parent": parent, "title": title,
        "is_private": is_private, "is_dms": is_dms, "access": access,
    }
    # Failed native File operations can add their own detailed permission messages.
    messages = list(frappe.local.message_log)
    # Frappe can abort in File.after_rename before the closing hook runs.
    # Keep an enclosing rename intact and discard this operation's temporary keys.
    outer_renames = frappe.flags.dms_folder_renames
    frappe.flags.dms_folder_renames = dict(outer_renames or {})
    try:
        from dinext_common.workflow_approval.engine import _atomic_workflow_attempt

        with _atomic_workflow_attempt(rollback_on=(Exception,)):
            form_input["access"] = frappe.parse_json(access) if access is not None else None
            return _manage_folder(**form_input)
    except (frappe.PermissionError, frappe.DoesNotExistError):
        frappe.local.message_log = messages
        _unavailable()
    finally:
        if outer_renames is None:
            frappe.flags.pop("dms_folder_renames", None)
        else:
            frappe.flags.dms_folder_renames = outer_renames


def _manage_folder(operation, folder=None, parent=None, title=None, is_private=None, is_dms=None,
                   access=None) -> ManageFolderResponse:
    _require_console()
    if not isinstance(operation, str) or operation not in {"create", "update", "move", "delete"}:
        frappe.throw(_("Invalid folder operation."))
    if operation == "create":
        if not _file_permission("create"):
            _unavailable()
        if is_dms is not None and not _flag(is_dms):
            frappe.throw(_("Invalid folder settings."))
        destination = _destination(parent)
        title = _title(title)
        if len(destination.name) + len(title) + 1 > 140:
            frappe.throw(_("Enter a shorter folder name."))
        record = frappe.get_doc({
            "doctype": "File", "folder": destination.name, "file_name": title, "is_folder": 1,
            "is_private": _flag(is_private) if is_private is not None else 0,
            IS_DMS: 1,
        }).insert()
        if access is not None:
            if not isinstance(access, dict) or access.get("version") != "":
                frappe.throw(_("Invalid folder access settings."))
            settings = scope_access.settings_row(record.name, lock=True)
            access["version"] = str(settings.modified) if settings else ""
            scope_access.save_settings(record.name, access)
        return {"name": FolderTree().safe_reference(record.name) or None, "parent": parent or ""}

    if access is not None and operation != "update":
        frappe.throw(_("Invalid folder access settings."))
    from dinext_dms.file_access import checking_native_file

    source_path = _locked_path(folder_identity(folder), marked=True)
    record = source_path[0]
    _full_folder(record)
    if not _file_permission("delete" if operation == "delete" else "write", record, physical=True):
        _unavailable()
    old_parent = FolderTree().safe_reference(next((ancestor.name for ancestor in source_path[1:] if _marked(ancestor)), ""))
    if operation == "delete":
        _require_empty(record.name)
        with checking_native_file(record.name):
            record.delete()
        return {"name": None, "parent": old_parent}

    destination = None
    previous_title = record.file_name
    physical_parent = source_path[1]
    if operation == "move":
        if parent is None:
            frappe.throw(_("Select a destination folder."))
        destination = _destination(parent, exclude=record.name)
        _require_move_parents(physical_parent, destination)
        record.folder = destination.name
    if title is not None:
        record.file_name = _title(title)
    if is_private is not None:
        record.is_private = _flag(is_private)
    if is_dms is not None:
        record.set(IS_DMS, _flag(is_dms))
    target = record.get_name_based_on_parent_folder()
    if len(target) > 140:
        frappe.throw(_("Enter a shorter folder name."))
    # File.after_rename recursively saves children. This existing transaction boundary
    # also restores Frappe callbacks if a child fails or InnoDB aborts the attempt.
    from dinext_common.workflow_approval.engine import _atomic_workflow_attempt

    moving = destination and destination.name != physical_parent.name
    with _atomic_workflow_attempt(rollback_on=(Exception,)), checking_native_file(record.name):
        if moving and record.file_name == previous_title:
            if is_private is not None or is_dms is not None:
                record.folder = physical_parent.name
                record.save()
            move_file([{"name": record.name}], new_parent=destination.name, old_parent=physical_parent.name)
        else:
            # A single request can also change the name and parent together. Save
            # the final key directly so an occupied intermediate name is immaterial.
            record.save()
            if target != record.name:
                rename_doc("File", record.name, target, force=True, show_alert=False)
            if moving:
                frappe.get_doc("File", physical_parent.name).save()
                frappe.get_doc("File", destination.name).save()
    frappe.local.dinext_dms_access_folders = None
    if access is not None:
        if not record.get(IS_DMS):
            _unavailable()
        scope_access.save_settings(target, access)
    return {"name": FolderTree().safe_reference(target) or None,
            "parent": (parent or "") if operation == "move" else old_parent}


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_folder_options(doctype, txt, searchfield, start, page_len, filters=None) -> FolderOptionsResponse:
    """Search visible folders, optionally limiting results to valid move destinations."""
    form_input: FolderOptionsFormInput = {
        "doctype": doctype, "txt": txt, "searchfield": searchfield,
        "start": start, "page_len": page_len, "filters": filters,
    }
    _require_console()
    if form_input["doctype"] != "File":
        return []
    tree = FolderTree()
    options = frappe.parse_json(form_input["filters"]) if form_input.get("filters") else {}
    if not isinstance(options, dict):
        return []
    excluded = set()
    source = options.get("move_folder")
    if isinstance(source, str):
        source = tree.policy.resolve(source)
    if source not in (None, ""):
        if not isinstance(source, str) or source not in tree.visible or not tree.permissions(source)["move"]:
            _unavailable()
        excluded = {source} | tree.descendants(source)
    query = (form_input["txt"] or "").casefold()
    writable_only = cint(options.get("writable_only"))
    matches = []
    for name, row in tree.visible.items():
        if name in excluded or (source and not tree.can_write(name)):
            continue
        if writable_only and tree.policy.level(name, tree.user) < Access.FULL:
            continue
        reference = tree.safe_reference(name)
        if reference and (query in reference.casefold() or query in row.file_name.casefold()):
            matches.append((reference, row.file_name))
    matches.sort(key=lambda item: (item[1].casefold(), item[0]))
    start, page_len = max(0, form_input["start"]), min(100, max(0, form_input["page_len"]))
    return matches[start:start + page_len]

"""Present readable File folders alongside the existing revision catalog."""
from functools import lru_cache
from urllib.parse import urlencode

import frappe

from dinext_dms import catalog, constants as c
from dinext_dms.document_fields import _permissions
from dinext_dms.folders import FolderTree


class FolderBrowser:
    def __init__(self, selected):
        option = selected.get("sort_by", "modified_desc")
        if option in catalog.DOCUMENT_ORDERS:
            field, direction = catalog.DOCUMENT_ORDERS[option]
            order_by = f"{field} {direction}, name {direction}"
        else:
            _, direction = catalog.REVISION_ORDERS[option]
            order_by = f"file_name {direction}, name asc"
        self.tree = FolderTree(order_by=order_by)
        self.folder = self.tree.policy.resolve(selected.get("folder", ""))
        self.selected = selected
        self.field_readable = "folder" in _permissions(frappe.get_meta(c.DOCUMENT), "read")
        self.searching = bool(
            selected.get("query") or selected.get("categories") or selected.get("tags")
            or selected.get("related_records") or selected.get("processing_errors")
            or selected.get("my_approvals") or selected.get("scope", "effective") != "effective"
        )
        # These lookups live for one request and one Desk user.
        self.ancestors = lru_cache(maxsize=None)(self._ancestors)

    def _ancestors(self, name):
        names = []
        while name and name in self.tree.visible and name not in names:
            names.append(name)
            name = self.tree.display_parent(name)
        return tuple(reversed(names))

    def breadcrumbs(self, folder):
        return [{"name": self.tree.safe_reference(name), "label": self.tree.visible[name].file_name}
                for name in self.ancestors(folder)]

    def metadata(self):
        return {
            "breadcrumbs": self.breadcrumbs(self.folder),
            "can_create_folder": bool(self.tree.permissions(self.folder)["create"]),
            "can_move_to_root": self.tree.can_write(""),
        }

    def physical_scope(self):
        """None is a global document search; an empty set is an empty folder scope."""
        if self.searching and not self.folder:
            return None
        if not self.field_readable:
            return set() if self.folder else None
        result = set()
        for name in ("", *self.tree.rows):
            location = self.tree.location(name)
            if location is not None and (
                location == self.folder or self.searching and self.folder in self.ancestors(location)
            ):
                result.add(name)
        return result

    def folder_rows(self):
        needle = self.selected["query"].casefold()
        rows = []
        for name, row in self.tree.visible.items():
            if needle:
                if name == self.folder or (self.folder and self.folder not in self.ancestors(name)):
                    continue
                if needle not in row.file_name.casefold():
                    continue
            elif self.tree.display_parent(name) != self.folder:
                continue
            rows.append(row)
        return rows

    def sort_semantic_matches(self, items):
        """Order the best semantic matches with the catalog's database collation."""
        if len(items) < 2:
            return
        option = self.selected["sort_by"]
        if option in catalog.DOCUMENT_ORDERS:
            field, direction = catalog.DOCUMENT_ORDERS[option]
            doctype, key, order = c.DOCUMENT, "document", f"{field} {direction}, name {direction}"
        else:
            field, direction = catalog.REVISION_ORDERS[option]
            doctype, key, order = c.REVISION, "revision", f"{field} {direction}, document asc, name asc"
        names = frappe.get_all(doctype, {"name": ("in", [row[key] for row in items])}, pluck="name", order_by=order)
        ranks = {name: index for index, name in enumerate(names)}
        items.sort(key=lambda row: ranks.get(row[key], len(ranks)))

    def display_folders(self, page, catalog_filters):
        items = []
        for row in page:
            reference = self.tree.safe_reference(row.name)
            if not reference:
                continue
            rights = self.tree.permissions(row.name)
            items.append({
                "is_folder": True, "name": "folder:" + reference, "document": "folder:" + reference,
                "folder_id": reference, "file_name": row.file_name, "title": row.file_name,
                "is_private": bool(row.is_private), "can_write": bool(rights["write"]),
                "can_delete": bool(rights["delete"]), "can_move": bool(rights["move"]),
                "document_date": row.modified,
                "folder_path": self.display_path(self.tree.display_parent(row.name)), "thumbnails": [],
            })
        if items and self.field_readable:
            self._collages(items, catalog_filters)
        return items

    def display_path(self, location):
        if location is None:
            return ""
        return " / ".join(item["label"] for item in self.breadcrumbs(location))

    def decorate_documents(self, items):
        for row in items:
            name = row.pop("physical_folder", None)
            if self.searching and self.field_readable:
                row["folder_path"] = self.display_path(self.tree.location(name or ""))

    def _collages(self, items, catalog_filters):
        """One permission-filtered stream for all folder thumbnails on this page."""
        buckets = {self.tree.policy.resolve(item["folder_id"]): item["thumbnails"] for item in items}
        locations = {}
        for name in self.tree.rows:
            path = self.ancestors(self.tree.location(name))
            owners = buckets.keys() & set(path)
            if owners:
                locations[name] = owners
        if not locations:
            return
        filters = {**catalog_filters, "query": "", "exact_revision": None, "include_action_revision": False}
        offset = scan = 0
        while True:
            result = catalog.list_documents(
                **filters, start=offset, scan_start=scan, page_size=50, physical_folders=locations,
                with_folder=True, previews_only=True,
            )
            for row in result["items"]:
                url = "/api/method/dinext_dms.api.read_revision?" + urlencode({
                    "revision": row["name"], "representation": "thumbnail",
                })
                for folder in locations.get(row["physical_folder"], ()):
                    if len(buckets[folder]) < 4 and url not in buckets[folder]:
                        buckets[folder].append(url)
            if result["next"] is None or all(len(urls) == 4 for urls in buckets.values()):
                return
            remaining = {name: owners for name, owners in locations.items()
                         if any(len(buckets[owner]) < 4 for owner in owners)}
            if len(remaining) != len(locations):
                locations = remaining
                offset = scan = 0
            else:
                offset, scan = result["next"], result.get("next_scan", 0)

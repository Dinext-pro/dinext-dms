"""Site settings shared by the Desk document lists."""

import frappe
from frappe import _
from frappe.utils import cint

from dinext_dms import constants as c
from dinext_dms.catalog import PAGE_SIZE as DEFAULT_PAGE_SIZE

PAGE_SIZE_FIELD = "custom_dinext_results_page_size"
MAX_PAGE_SIZE = 100


def configure_default():
    # Frappe loads an absent Int field on an existing Single as zero.
    if not frappe.db.get_single_value(c.SETTINGS, PAGE_SIZE_FIELD, cache=False):
        frappe.db.set_single_value(c.SETTINGS, PAGE_SIZE_FIELD, DEFAULT_PAGE_SIZE, update_modified=False)


def page_size():
    size = cint(frappe.get_cached_doc(c.SETTINGS).get(PAGE_SIZE_FIELD))
    return size if 1 <= size <= MAX_PAGE_SIZE else DEFAULT_PAGE_SIZE


def validate_settings(settings, method=None):
    size = settings.get(PAGE_SIZE_FIELD)
    if size is not None and not 1 <= cint(size) <= MAX_PAGE_SIZE:
        frappe.throw(_("DMS results page size must be between {0} and {1}.").format(1, MAX_PAGE_SIZE))

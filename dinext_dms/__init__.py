__version__ = "0.1.0"


def is_enabled():
    import frappe

    return bool(getattr(frappe.local, "site", None) and "dinext_dms" in frappe.get_installed_apps())

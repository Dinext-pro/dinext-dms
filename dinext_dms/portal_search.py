"""Expose the authorized, effective DMS catalog to the portal search providers."""

from urllib.parse import urlencode

import frappe
from frappe.utils import getdate

from dinext_dms import catalog
from dinext_dms import constants as c

PROVIDER = "dinext_dms.portal_search.search"


SEMANTIC_PROVIDER = "dinext_dms.portal_search.semantic_search"


def active_languages(*, refresh=False):
    """Catalog languages are independent of the two optional Desk switches."""
    try:
        from dinext_common.portal import search_settings
    except ModuleNotFoundError as error:
        if error.name not in {
            "dinext_common",
            "dinext_common.portal",
            "dinext_common.portal.search_settings",
        }:
            raise
        return ()
    config = search_settings.settings()
    if refresh and config:
        config = frappe.get_doc(search_settings.SETTINGS)
    if not config or not config.enabled:
        return ()
    languages = search_settings.language(config)
    if isinstance(languages, str):
        return (languages,) if languages == "ru" else ()
    return tuple(languages)


def queue_rebuild(force=False):
    from dinext_dms.search import morphology_index_ready

    languages = active_languages()
    if languages and (force or not morphology_index_ready()):
        frappe.enqueue(
            "dinext_dms.search.rebuild_morphology",
            queue="long",
            timeout=3600,
            job_id="dms-text-" + "-".join(languages),
            deduplicate=True,
            force=force,
        )


def text_health():
    from dinext_dms.search import index_state, morphology_index_ready

    state = index_state()
    status = "Ready"
    if active_languages():
        if state.get("failed"):
            status = "Error"
        elif state.get("building"):
            status = "Indexing"
        elif not morphology_index_ready():
            status = "Not Configured"
    return {
        "status": status,
        "last_indexed": state.get("built"),
        "detail": frappe._("Text indexing failed. Check the background job log.")
        if state.get("failed")
        else "",
    }


def semantic_health():
    from dinext_dms import rag_config, semantic

    if not rag_config.configured():
        return {
            "status": "Not Configured",
            "detail": frappe._("Configure the Dinext embedding connection in Document Management Settings."),
        }
    state = semantic.index_status(rag_config.get_config())
    return {
        "status": "Ready" if state.get("valid") else ("Error" if state.get("error") else "Not Configured"),
        "detail": state.get("error") or frappe._("Indexed fragments: {0}").format(state.get("chunks", 0)),
    }


def semantic_search(query, *, source=None, date_from=None, date_to=None, limit=20):
    """Only explicit Desk searches reach the embedding provider. Never expand terms here."""
    from dinext_dms import semantic
    from dinext_dms.access import can_use_documents
    from dinext_dms.document_fields import can_read_ocr
    from dinext_dms.search import is_number_query

    if (source and source != c.DOCUMENT) or is_number_query(query.text) or query.literal:
        return []
    if not can_use_documents(frappe.session.user) or not can_read_ocr():
        return []
    response = semantic.search(query.text, filters={"scope": "effective"}, limit=min(limit, 20))
    results = []
    for hit in response["results"]:
        if not semantic.binding(hit["document"], hit["revision"], effective=True):
            continue
        date = frappe.db.get_value(c.REVISION, hit["revision"], "effective_date")
        if date_from and (not date or getdate(date) < date_from):
            continue
        if date_to and (not date or getdate(date) > date_to):
            continue
        params = urlencode({"document": hit["document"], "revision": hit["revision"]})
        results.append(
            {
                "doctype": c.DOCUMENT,
                "source": c.DOCUMENT,
                "name": hit["document"],
                "title": hit["title"],
                "summary": hit["snippet"],
                "date": date,
                "score": hit["score"],
                "route": f"/app/document-management-console?{params}",
            }
        )
    return results


def search(query, *, source=None, date_from=None, date_to=None, limit=100):
    if source and source != c.DOCUMENT:
        return []
    results = []
    start = 0
    while len(results) < limit:
        page = catalog.list_documents(scope="effective", query=query.text, start=start, page_size=limit)
        for row in page["items"]:
            date = getdate(row["effective_date"]) if row.get("effective_date") else None
            if (date_from or date_to) and not date:
                continue
            if (date_from and date < date_from) or (date_to and date > date_to):
                continue
            number_and_title = " ".join(filter(None, (row.get("document_number"), row.get("title"))))
            snippet = row.get("snippet") or ""
            params = urlencode({"document": row["document"], "revision": row["name"]})
            results.append(
                {
                    "doctype": c.DOCUMENT,
                    "name": row["document"],
                    "source": c.DOCUMENT,
                    "title": row["title"],
                    "summary": " · ".join(filter(None, (row.get("category"), snippet))),
                    "route": f"/app/document-management-console?{params}",
                    "date": row.get("effective_date"),
                    "score": query.score(number_and_title, snippet) or 10,
                }
            )
        if page["next"] is None:
            break
        start = page["next"]
    return sorted(results, key=lambda row: row["score"], reverse=True)[:limit]

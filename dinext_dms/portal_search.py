"""Expose the authorized, effective DMS catalog to the portal search providers."""

from urllib.parse import urlencode

import frappe
from frappe.utils import getdate

from dinext_dms import catalog
from dinext_dms import constants as c

PROVIDER = "dinext_dms.portal_search.search"


def morphology_enabled():
	try:
		from dinext_common.portal import search_settings
	except ModuleNotFoundError as error:
		if error.name != "dinext_common.portal":
			raise
		return False
	config = search_settings.settings()
	return bool(
		config and config.enabled and search_settings.language(config) == "ru"
		and PROVIDER in search_settings.lines(config.enabled_providers)
	)


def queue_rebuild():
	from dinext_dms.search import morphology_index_ready

	if morphology_enabled() and not morphology_index_ready():
		frappe.enqueue("dinext_dms.search.rebuild_morphology", queue="long", enqueue_after_commit=True)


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
			results.append({
				"doctype": c.DOCUMENT,
				"name": row["document"],
				"source": c.DOCUMENT,
				"title": row["title"],
				"summary": " · ".join(filter(None, (row.get("category"), snippet))),
				"route": f"/app/document-management-console?{params}",
				"date": row.get("effective_date"),
				"score": query.score(number_and_title, snippet) or 10,
			})
		if page["next"] is None:
			break
		start = page["next"]
	return sorted(results, key=lambda row: row["score"], reverse=True)[:limit]

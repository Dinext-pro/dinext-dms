import { login, visitDesk } from "../support/desk";

const page = "/app/indexed-doctypes-search";
const api = "document_management.search.indexer.";
const tag = "dmsindex" + Array.from(crypto.getRandomValues(new Uint8Array(8)), (n) => String.fromCharCode(97 + n % 26)).join("");
const title = "DMS-LOCAL-DEMO " + tag;
const email = tag + "@example.test";
const phrase = "lighthouse survey " + tag;
const filePhrase = "archive attachment " + tag;
const fileTitle = tag + ".txt";
const settings = "Document Management Settings";

function call(method, args) {
	return cy.window({ log: false }).then({ timeout: 90000 }, (win) => win.frappe.xcall(method, args));
}

function search(query) {
	return call(api + "search", { query, doctypes: ["Contact"] });
}

describe("Indexed Desk search", () => {
	let rule;
	let contact;
	let emailRow;

	before(() => {
		login("Administrator");
		visitDesk(page);
		call("frappe.client.get", { doctype: settings, name: settings }).then((doc) => {
			expect(doc.enable_full_text_search).to.equal(1);
			if (doc.indexed_doctypes.some((row) => row.document_type === "Contact")) return;
			return call("frappe.client.insert", { doc: {
				doctype: "Indexed DocType", parenttype: settings, parent: settings, parentfield: "indexed_doctypes",
				document_type: "Contact", excluded_fields: "designation", index_comments: 1, index_attachments: 1,
			} }).then((saved) => {
				rule = saved.indexed_doctypes.find((row) => row.document_type === "Contact").name;
			});
		});
		call("frappe.client.get_list", { doctype: "Project", fields: ["name"],
			filters: [["project_name", "like", "DMS-LOCAL-DEMO%"]], limit_page_length: 1 }).then((projects) => {
			expect(projects).to.have.length(1);
			return call("frappe.client.insert", { doc: {
				doctype: "Contact", first_name: title, designation: "omitted" + tag,
				email_ids: [{ email_id: email, is_primary: 1 }],
				links: [{ link_doctype: "Project", link_name: projects[0].name }],
			} });
		}).then((doc) => {
			contact = doc.name;
			emailRow = doc.email_ids[0].name;
			return call("frappe.client.insert", { doc: {
				doctype: "Comment", comment_type: "Comment", reference_doctype: "Contact",
				reference_name: contact, content: phrase,
			} });
		}).then(() => call("frappe.client.attach_file", {
			filename: fileTitle, filedata: btoa(filePhrase), decode_base64: 1,
			doctype: "Contact", docname: contact, is_private: 1,
		}));
		cy.window().then({ timeout: 90000 }, async (win) => {
			const status = await win.frappe.xcall(api + "get_index_status");
			if (!status.ready) await win.frappe.xcall(api + "rebuild_index");
		});
	});

	after(() => {
		if (!contact && !rule) return;
		login("Administrator");
		visitDesk(page);
		if (contact) call("frappe.client.delete", { doctype: "Contact", name: contact });
		if (rule) call("frappe.client.delete", { doctype: "Indexed DocType", name: rule });
	});

	it("applies phrases, exclusions and typo matching, then opens the exact matched child row", () => {
		login("Administrator");
		visitDesk(page);
		const deadline = Date.now() + 90000;
		function waitForIndex() {
			return search('"' + phrase + '"').then((result) => {
				if (result.exact.some((row) => row.doc_name === contact)) return;
				expect(Date.now(), "synthetic contact and comment indexed").to.be.lessThan(deadline);
				cy.wait(750, { log: false });
				return waitForIndex();
			});
		}
		waitForIndex();
		search('"' + phrase + '" -survey').its("exact").should((rows) => {
			expect(rows.map((row) => row.doc_name)).not.to.include(contact);
		});
		search(tag.slice(0, -1) + (tag.endsWith("a") ? "b" : "a")).then((result) => {
			expect(result.exact.some((row) => row.doc_name === contact && row.match_type === "fuzzy")).to.be.true;
		});
		search("omitted" + tag).its("exact").should((rows) => {
			expect(rows.map((row) => row.doc_name)).not.to.include(contact);
		});
		visitDesk(page + "?q=" + encodeURIComponent('"' + filePhrase + '"'));
		cy.contains(".search-result", title).click();
		cy.contains(".modal:visible .search-preview-comments", fileTitle).should("contain.text", filePhrase);
		visitDesk(page + "?q=" + encodeURIComponent(email));
		cy.contains(".search-result", title).click();
		cy.contains(".modal:visible .search-preview-tab", "Matched Child Row").click();
		cy.get(".modal:visible .search-preview-child-banner").should("be.visible");
		cy.contains(".modal:visible .search-preview-field-value", email).should("be.visible");
		cy.get(".modal:visible .modal-footer .btn-primary").click();
		cy.window().should((win) => {
			expect(win.cur_frm?.doc.name).to.equal(contact);
			const grid = win.cur_frm.fields_dict.email_ids.grid;
			const row = grid.grid_rows_by_docname[emailRow];
			expect(Boolean(row && (grid.open_grid_row === row || row.wrapper.hasClass("grid-row-open") ||
				row.grid_form?.wrapper?.is(":visible"))), "matched email row is open").to.be.true;
		});
	});
});

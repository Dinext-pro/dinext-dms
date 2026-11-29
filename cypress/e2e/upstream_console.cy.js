import { login, selectDeskLink, selectUploadFiles, visitDesk } from "../support/desk";

const page = "/app/document-management-console";
const sample = Cypress.env("documentConsole") || {};
const archive = sample.archive || "DMS Acceptance Archive";
const company = sample.company || "DMS Acceptance Company";
const project = sample.project || Cypress.env("dmsNativeTools")?.archive?.project;
const sidebar = ".managed-sidebar";
const selection = "#dms-console-revision";
const modal = ".modal.show:visible";

function newOriginal(win, title, file, document) {
	const body = new win.FormData();
	const metadata = document ? { document } : {
		company, category: archive, management_mode: "Archive", primary_doctype: "Project", primary_name: project,
	};
	for (const [name, value] of Object.entries({ ...metadata, title, operation_id: win.crypto.randomUUID() })) {
		body.set(name, value);
	}
	body.set("file", file);
	return win.fetch("/api/method/dinext_dms.api.ingest", {
		method: "POST", headers: { "X-Frappe-CSRF-Token": win.frappe.csrf_token }, body,
	}).then(async (response) => {
		expect(response.status).to.equal(200);
		return (await response.json()).message;
	});
}

function pdfFile(win, pages) {
	const objects = [
		"<< /Type /Catalog /Pages 2 0 R >>",
		"<< /Type /Pages /Count " + pages + " /Kids [" +
			Array.from({ length: pages }, (_, i) => (i + 3) + " 0 R").join(" ") + "] >>",
		...Array(pages).fill("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 210 300] /Resources << >> >>"),
	];
	let pdf = "%PDF-1.4\n";
	const offsets = ["0000000000 65535 f \n"];
	for (const [i, object] of objects.entries()) {
		offsets.push(String(pdf.length).padStart(10, "0") + " 00000 n \n");
		pdf += (i + 1) + " 0 obj\n" + object + "\nendobj\n";
	}
	const start = pdf.length;
	pdf += "xref\n0 " + offsets.length + "\n" + offsets.join("") +
		"trailer\n<< /Size " + offsets.length + " /Root 1 0 R >>\nstartxref\n" + start + "\n%%EOF\n";
	return new win.File([pdf], "pages-" + pages + ".pdf", { type: "application/pdf" });
}

function registered(win, title, file) {
	return newOriginal(win, title, file).then(async (source) => {
		await win.frappe.call({
			method: "dinext_dms.api.register_archive_revision", type: "POST",
			args: { revision: source.name, operation_id: win.crypto.randomUUID() },
		});
		return source;
	});
}

describe("Upstream console with managed revisions", () => {
	beforeEach(() => {
		expect(project, "synthetic DMS project").to.be.a("string").and.not.be.empty;
		login("Administrator");
		visitDesk(page);
	});

	it("uploads separate drafts and appends their sorted titles during scrolling", () => {
		const prefix = "Dmsbatch" + Date.now();
		const names = Array.from({ length: 26 }, (_, i) => prefix + String(i).padStart(2, "0"));
		cy.intercept("POST", "**/api/method/dinext_dms.api.ingest").as("saveFile");
		cy.contains(".paperless-toolbar button", "New Document").click();
		cy.get(modal).within(() => {
			cy.get('[data-fieldname="category"] select').select(archive);
			cy.get('[data-fieldname="company"] select').select(company);
			selectDeskLink('[data-fieldname="primary_doctype"]', "Project");
			selectDeskLink('[data-fieldname="primary_name"]', project);
			cy.contains('[data-fieldname="choose_original"] button', /^Upload$/).click();
		});
		selectUploadFiles(names.slice().reverse().map((name) => ({
			contents: Cypress.Buffer.from(name), fileName: name + ".txt", mimeType: "text/plain",
		})));
		cy.contains(".modal:visible button", /^Save Draft$/).click();
		cy.get("@saveFile.all", { timeout: 180000 }).should((requests) => {
			expect(requests).to.have.length(26);
			expect(requests.every(({ response }) => response?.statusCode === 200)).to.equal(true);
			expect(new Set(requests.map(({ response }) => response.body.message.document)).size).to.equal(26);
		});
		cy.intercept("GET", "**/api/method/dinext_dms.console.list_documents*", (request) => {
			const { query, sort_by, scope } = JSON.parse(request.query.filters);
			if (query === prefix && sort_by === "title_asc" && scope === "working") {
				request.alias = Number(request.query.start) === 25 ? "secondPage" : "firstPage";
			}
		});
		const waitForPage = (alias) => cy.wait(alias, { responseTimeout: 120000 })
			.its("response.statusCode").should("equal", 200);
		cy.get(sidebar + " .btn-close-sidebar").click();
		cy.get(".paperless-toolbar .search-box input").focus().type(prefix);
		cy.get('.paperless-toolbar select[data-fieldname="scope"]').select("working");
		cy.get('.paperless-toolbar select[aria-label="Sort"]').select("title_asc");
		waitForPage("@firstPage");
		const titles = ".paperless-card .doc-title";
		cy.get(titles).should("have.length", 25).should(($cards) => {
			Array.from($cards).forEach((card, i) => expect(card.innerText).to.include(names[i]));
		});
		cy.get(".paperless-content").scrollTo("bottom");
		waitForPage("@secondPage");
		cy.get(titles).should("have.length", 26).should(($cards) => {
			Array.from($cards).forEach((card, i) => expect(card.innerText).to.include(names[i]));
		});
		cy.get("[data-dms-load-more]").should("not.be.visible");
	});

	it("creates a working revision for an edit of a registered document", () => {
		const title = "Dmsquick" + Date.now();
		cy.window().then((win) => registered(win, title, new win.File([title], "quick.txt"))).then((source) => {
			visitDesk(page + "?document=" + encodeURIComponent(source.document));
			cy.get('[data-action="edit"]').click();
			cy.get(sidebar + " .dms-card-layout").within(() => {
				cy.get('[data-fieldname="title"] input').clear().type(title + " updated");
				cy.get('[data-fieldname="document_code"] input').type("CONSOLE-02");
			});
			cy.get(sidebar + ' [data-action="save-edit"]').click();
			cy.get(selection + " option:checked").should("contain.text", "Working Revision");
			cy.get(sidebar + " h4").should("have.text", title + " updated");
			cy.get(selection).select(source.name);
			cy.get('[data-action="edit"]').click();
			cy.get(sidebar + ' .dms-card-layout [data-fieldname="title"] input:visible').should("not.exist");
			cy.get(sidebar + ' [data-action="cancel-edit"]').click();
			cy.get(sidebar + " h4").should("have.text", title);
			cy.get(sidebar + ' a[aria-label="Download Original File"]').should("have.attr", "href")
				.then((url) => cy.request(url).its("body").should("equal", title));
		});
	});

	it("jumps to a page and rotates the selected PDF when another revision is pending", () => {
		const title = "Dmspdf" + Date.now();
		cy.window().then(async (win) => {
			const effective = await registered(win, title, pdfFile(win, 2));
			const working = await newOriginal(win, title + " draft", pdfFile(win, 1), effective.document);
			return { effective, working };
		}).then(({ effective, working }) => {
			visitDesk(page + "?document=" + encodeURIComponent(effective.document));
			cy.get(selection).should("have.value", effective.name);
			const input = sidebar + " .loan-pdf-page-input";
			cy.get(input).should("have.attr", "max", "2");
			cy.get(input).clear().type("2{enter}").should("have.value", "2");
			const sheet = sidebar + ' .pdfViewer .page[data-page-number="2"]';
			cy.get(sheet).should(($sheet) => expect($sheet.width()).to.be.lessThan($sheet.height()));
			cy.get(sidebar + ' button[title="Rotate clockwise"]').click();
			cy.get(sheet).should(($sheet) => expect($sheet.width()).to.be.greaterThan($sheet.height()));
			cy.get(selection).select(working.name);
			cy.get(input).should("have.attr", "max", "1");
			cy.get(selection).select(effective.name);
			cy.get(input).should("have.attr", "max", "2");
			cy.reload();
			cy.get(selection).should("have.value", effective.name);
		});
	});
});

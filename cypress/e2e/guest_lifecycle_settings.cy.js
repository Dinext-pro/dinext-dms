import { login, visitDesk } from "../support/desk";

const consolePage = "/app/document-management-console";
const modal = ".modal.show:visible";
const sample = Cypress.env("dmsLifecycle") || Cypress.env("dmsNativeTools")?.share;

function openRevision() {
	expect(sample?.revision, "registered synthetic DMS revision").to.be.a("string").and.not.be.empty;
	const query = new URLSearchParams({ document: sample.document, revision: sample.revision });
	visitDesk(consolePage + "?" + query);
	cy.get("#dms-console-revision").should("have.value", sample.revision);
}

function openSharing() {
	openRevision();
	cy.get('button[data-action="external-links"]').click();
	return cy.get(modal).find('[data-fieldname="max_views"] input').should("be.visible");
}

function requireShareRow(name, count) {
	const button = '.revoke-share-link[data-name="' + CSS.escape(name) + '"]';
	return cy.get(modal).find(button).closest(".share-link-row")
		.should("contain.text", count + "/1").find(".fa-lock").should("be.visible");
}

describe("DMS guest access, document dates and maintenance", () => {
	beforeEach(() => login("Administrator"));

	it("unlocks the protected revision once and reports the exhausted view limit", () => {
		const passcode = crypto.randomUUID();
		let sharePath, shareName;
		openSharing();
		cy.get(modal).within(() => {
			cy.get('[data-fieldname="file_version"] select').select("Original");
			cy.get('[data-fieldname="expiration_days"] input').clear().type("1");
			cy.get('[data-fieldname="max_views"] input').clear().type("1");
			cy.get('[data-fieldname="passcode"] input[type="password"]').type(passcode, { log: false });
		});
		cy.intercept("POST", "**/api/method/dinext_dms.sharing.create_share_link").as("createLink");
		cy.get(modal).find(".btn-primary").click();
		cy.wait("@createLink", { log: false }).then(({ response }) => {
			expect(response.statusCode).to.equal(200);
			const share = response.body.message;
			expect(share.has_passcode).to.equal(true);
			expect(share.max_views).to.equal(1);
			const url = new URL(share.url);
			sharePath = url.pathname + url.search;
			shareName = share.name;
			requireShareRow(shareName, 0);
		});

		cy.clearAllCookies({ log: false });
		cy.then(() => cy.visit(sharePath, { log: false }));
		cy.get("#share-passcode-form").should("be.visible");
		cy.get("a.shared-document-download, #shared-document-viewer iframe").should("not.exist");
		cy.intercept("POST", "**/api/method/**.unlock_shared_document").as("unlock");
		cy.get("#share-passcode-input").type("invalid-" + passcode, { log: false });
		cy.get("#share-passcode-submit").click();
		cy.wait("@unlock", { log: false }).its("response.statusCode").should("eq", 403);
		cy.get("#share-passcode-error").should("be.visible");
		cy.get("#share-passcode-input").type(passcode, { log: false });
		cy.get("#share-passcode-submit").click();
		cy.wait("@unlock", { log: false }).then(({ response }) => {
			expect(response.statusCode, "correct passcode").to.equal(200);
			expect(response.body.message.unlocked).to.equal(true);
		});
		cy.get("#share-passcode-form").should("not.exist");
		cy.get("#shared-document-viewer").should("have.attr", "aria-busy", "false");
		cy.get(".shared-document-title strong").should("have.text", sample.title);
		cy.get("a.shared-document-download").then(($download) => {
			cy.request({ url: $download.attr("href"), encoding: "binary", log: false })
				.then(({ status, body }) => {
					expect(status).to.equal(200);
					expect(body.startsWith("%PDF-")).to.equal(true);
				});
		});

		cy.clearAllCookies({ log: false });
		cy.then(() => cy.request({ url: sharePath, failOnStatusCode: false, followRedirect: false, log: false }))
			.its("status").should("eq", 403);

		login("Administrator");
		cy.intercept("POST", "**/api/method/dinext_dms.sharing.get_share_links").as("linkList");
		openSharing();
		cy.wait("@linkList", { log: false }).then(({ response }) => {
			const row = response.body.message.find((link) => link.name === shareName);
			expect(row.access_count).to.equal(1);
			expect(row.last_accessed_at).to.be.a("string").and.not.be.empty;
			requireShareRow(shareName, 1);
		});
		cy.intercept("POST", "**/api/method/dinext_dms.sharing.revoke_share_link").as("revoke");
		cy.then(() => cy.get(modal).find('.revoke-share-link[data-name="' + CSS.escape(shareName) + '"]').click());
		cy.wait("@revoke", { log: false }).its("response.statusCode").should("eq", 200);
	});

	it("persists the expiry and review dates entered in Edit on the same revision", () => {
		const fields = ["expiry_date", "review_date"];
		const input = field => '.dms-card-layout [data-fieldname="' + field + '"] input';
		openRevision();
		cy.get('[data-action="edit"]').click();
		cy.get('.paperless-sidebar [data-action="save-edit"]').should("be.enabled");
		cy.intercept("POST", "**/api/method/dinext_dms.console.edit_document").as("saveDates");
		cy.window().then(win => {
			let year = new Date().getFullYear() + 2;
			let dates, displayed;
			do {
				dates = { expiry_date: year + "-10-20", review_date: year + "-10-10" };
				displayed = Object.fromEntries(fields.map(field =>
					[field, win.frappe.datetime.str_to_user(dates[field], false, true)]
				));
				year++;
			} while (fields.some(field => win.document.querySelector(input(field)).value === displayed[field]));
			for (const field of fields) {
				cy.get(input(field)).type("{selectall}" + displayed[field]).blur();
				cy.get(input(field)).should("have.value", displayed[field]);
			}
			cy.get('.paperless-sidebar [data-action="save-edit"]').click();
			cy.wait("@saveDates").then(({ request, response }) => {
				const body = typeof request.body === "string" ? Object.fromEntries(new URLSearchParams(request.body)) : request.body;
				expect(typeof body.changes === "string" ? JSON.parse(body.changes) : body.changes).to.deep.equal(dates);
				expect(response.statusCode).to.equal(200);
				expect(response.body.message.revision).to.equal(sample.revision);
			});
			cy.reload();
			cy.get("#dms-console-revision").should("have.value", sample.revision);
			cy.get('[data-action="edit"]').click();
			for (const field of fields) {
				cy.get(input(field)).should("have.value", displayed[field]);
			}
			cy.get(".paperless-sidebar .btn-close-sidebar").click();
			cy.get(".paperless-sidebar").should("not.exist");
			cy.get("@saveDates.all").should("have.length", 1);
		});
	});

	it("runs the archive sanity check from Maintenance and displays the reported counts", () => {
		const method = "**/api/method/document_management.frappe_document_management.utils.archive_sanity.run_document_archive_sanity_check";
		cy.intercept("POST", method).as("archiveSanity");
		visitDesk("/app/document-management-settings");
		cy.window().should((win) => expect(win.cur_frm?.doctype).to.equal("Document Management Settings"))
			.then((win) => {
				const t = win.__;
				const group = '.inner-group-button[data-label="' + encodeURIComponent(t("Maintenance")) + '"]';
				cy.get(group).find("button[data-toggle=dropdown]").should("be.visible").click();
				cy.get(group).find(".dropdown-menu.show").within(() => {
					cy.contains("a", t("Check System Health")).should("be.visible");
					cy.contains("a", t("Encrypt Existing Files"))
						.should(Number(win.cur_frm.doc.enable_file_encryption) ? "be.visible" : "not.exist");
					cy.contains("a", t("Run Archive Sanity Check")).should("be.visible").click();
				});
				cy.wait("@archiveSanity", { responseTimeout: 120000, log: false }).then(({ response }) => {
					expect(response.statusCode).to.equal(200);
					const { documents_checked, versions_checked, counts, issues, ok } = response.body.message;
					const fields = {
						"Documents checked": documents_checked, "Versions checked": versions_checked,
						"Errors": counts.error, "Warnings": counts.warning,
					};
					for (const [label, count] of Object.entries(fields)) {
						expect(Number.isInteger(count) && count >= 0, label).to.equal(true);
					}
					expect(issues).to.have.length(counts.error + counts.warning);
					expect(ok).to.equal(issues.length === 0);
					const summary = Object.entries(fields).map(([key, count]) => t(key) + ": " + count).join(" · ");
					cy.contains(modal + " .modal-title", t("Archive Sanity Check")).closest(".modal").within(() => {
						cy.get(".msgprint p").first().should(($p) => {
							expect($p.text().replace(/\s+/g, " ").trim()).to.equal(summary);
						});
						if (issues.length) {
							cy.get(".msgprint tbody tr").should("have.length", Math.min(issues.length, 100))
								.first().find("td code").should("have.text", issues[0].code);
						} else {
							cy.contains(".msgprint .alert-success", t("No archive integrity issues found.")).should("be.visible");
						}
					});
					if (Cypress.env("archiveSanityReport")) {
						cy.writeFile(Cypress.env("archiveSanityReport"), fields, { log: false });
					}
				});
			});
	});
});

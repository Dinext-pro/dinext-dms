import { loginDeskSession, visitDesk } from "./desk";

const editor = "dms-editor@example.test";
const reader = "dms-reader@example.test";
const reviewers = ["dms-reviewer-1@example.test", "dms-reviewer-2@example.test"];
const data = () => Cypress.env("dmsDocumentForm");
const picker = "#dms-console-revision";
const drawer = ".paperless-sidebar .sidebar-footer";
const commands = drawer;
const consolePath = "/app/document-management-console";
const form = (id, revision) => "/app/document/" + id + (revision ? "?revision=" + revision : "");
const consoleUrl = (id, revision) => consolePath + "?" + new URLSearchParams({document: id, ...(revision ? {revision} : {})});
const commandKeys = (el) => [...el.querySelectorAll("[data-action]")].map((it) => it.dataset.action).sort();

function openNative(user, id, revision) {
	loginDeskSession(user);
	visitDesk(form(id, revision));
	cy.location("pathname").should("eq", consolePath);
	cy.get(".dms-card-layout [role=tab]").first().should("be.visible");
	cy.get(picker).should("have.value", revision);
}

function compare(user, id, revision) {
	loginDeskSession(user);
	visitDesk(consoleUrl(id, revision));
	cy.get("#dms-console-revision").should("have.value", revision);
	cy.get(".dms-card-layout [role=tab]").first().should("be.visible");
	cy.get(drawer).should("be.visible").then(($drawer) => {
		const actions = commandKeys($drawer[0]);
		const original = $drawer.find('a[data-action="download"]').attr("href");
		visitDesk(form(id, revision));
		cy.window().its("frappe.session.user").should("eq", user);
		cy.location("pathname").should("eq", consolePath);
		cy.get(".dms-card-layout [role=tab]").first().should("be.visible");
		cy.get(picker).should("have.value", revision);
		cy.get(commands).should(($commands) => expect(commandKeys($commands[0])).to.deep.equal(actions));
		cy.get(commands + ' [data-action="download"]').should("have.attr", "href", original);
	});
}

export { editor, reader, reviewers, data, picker, commands, drawer, form, consoleUrl, openNative, compare };

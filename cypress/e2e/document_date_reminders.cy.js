import { loginDeskSession, visitDesk } from "../support/desk";

const settings = "/app/document-management-settings/Document%20Management%20Settings";
const sidebar = ".paperless-sidebar";

describe("Document date reminders", () => {
	it("opens the exact effective revision from a Desk reminder", () => {
		const sample = Cypress.env("dmsDateReminders");
		const { docs, notifications } = sample;
		loginDeskSession(notifications[0].for_user);
		visitDesk("/app/document-management-console");

		cy.get(".dropdown-notifications .notifications-icon:visible").first().click();
		const list = ".dropdown-notifications:visible .panel-notifications";
		cy.get(list).should("be.visible");
		for (const notification of notifications) {
			cy.get(list).contains("a.notification-item", notification.subject)
				.should("have.attr", "href", notification.link);
		}
		const reminderLinks = new Set(notifications.map(row => row.link));
		cy.get(list).then($panel => {
			const unrelated = [...$panel[0].querySelectorAll("a.notification-item")]
				.filter(link => !reminderLinks.has(link.getAttribute("href")));
			const visibility = unrelated.map(link => link.style.visibility);
			unrelated.forEach(link => { link.style.visibility = "hidden"; });
			cy.wrap($panel).screenshot("dms-date-notifications").then(() => {
				unrelated.forEach((link, index) => { link.style.visibility = visibility[index]; });
			});
		});
		const reminder = notifications.find(row => row.document_name === docs.A.id);
		cy.get(list).contains("a.notification-item", reminder.subject).click();
		cy.location("search").should("include", "revision=" + docs.A.revision);
		cy.get("#dms-console-revision").should("have.value", docs.A.revision);
		cy.get(sidebar + ' [role="tab"][data-fieldname="tab_details"]').click();
		cy.window().then(win => {
			cy.get(sidebar + ' [data-fieldname="expiry_date"]')
				.should("contain.text", win.frappe.datetime.str_to_user(docs.A.expiry_date));
			cy.get(sidebar + ' [data-fieldname="review_date"]')
				.should("contain.text", win.frappe.datetime.str_to_user(docs.A.review_date));
		});
		cy.get(sidebar).screenshot("dms-document-dates-accepted");
	});

	it("shows the reminder window and optional email setting in Document Management Settings", () => {
		loginDeskSession("Administrator");
		visitDesk(settings);
		const window = '[data-fieldname="expiry_reminder_days"]:visible';
		const optionalEmail = "send_expiry_email_reminders";
		cy.get(window).first().scrollIntoView();
		cy.get(window).first().find("input").should("be.visible");
		cy.window().should(win => {
			const form = win.cur_frm;
			const field = form.fields_dict[optionalEmail];
			expect(field.df.fieldtype).to.equal("Check");
			expect(field.$wrapper.is(":visible")).to.equal(Number(form.doc.expiry_reminder_days) > 0);
		});
		cy.window().then(win => {
			win.cur_frm.fields_dict.expiry_reminder_days.$wrapper[0].scrollIntoView({ block: "center" });
		});
		cy.screenshot("dms-date-reminder-settings", { capture: "viewport", blackout: ["#toolbar-user"] });
	});
});

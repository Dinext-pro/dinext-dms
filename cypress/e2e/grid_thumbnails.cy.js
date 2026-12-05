import { expandDesktopSearch, login, visitDesk } from "../support/desk";

const fixture = Cypress.env("dmsGridThumbnails");
const consolePath = "/app/document-management-console";
const grid = ".paperless-grid";
const thumbnail = ".dms-grid-thumbnail";
const icon = ".doc-icon-wrapper";

function openGrid(query) {
	login();
	visitDesk(consolePath + "?" + new URLSearchParams({ query }));
	cy.get('.view-toggles button[title="Grid View"]').should("have.class", "active");
}

describe("Document thumbnails in Grid View", () => {
	it("shows page one of the displayed revision in both themes", () => {
		cy.viewport(1280, 720);
		openGrid(fixture.pdf.split(" ").at(-1));

		for (const theme of ["light", "dark"]) {
			cy.window().then((win) => win.frappe.ui.set_theme(theme));
			cy.get("html").should("have.attr", "data-theme", theme);
			const card = () => cy.contains(".paperless-card", fixture.pdf);
			card().find(thumbnail).should(($image) => {
				const image = $image[0];
				expect(image.naturalWidth).to.be.greaterThan(0);
				const url = new URL(image.src);
				expect(url.searchParams.get("revision")).to.equal(fixture.effective);
				expect(url.searchParams.get("representation")).to.equal("thumbnail");

				const canvas = image.ownerDocument.createElement("canvas");
				canvas.width = canvas.height = 1;
				const context = canvas.getContext("2d");
				context.drawImage(image, 0, 0, 1, 1);
				const [red, green, blue] = context.getImageData(0, 0, 1, 1).data;
				expect(red).to.be.greaterThan(240);
				expect(green).to.be.lessThan(15);
				expect(blue).to.be.lessThan(15);
			});
			card().find(icon).should("not.be.visible");
			card().should("have.css", "opacity", "1");
			cy.contains(".paperless-card", fixture.text).find(icon).should("be.visible");
			cy.screenshot(`grid-thumbnail-${theme}`, { disableTimersAndAnimations: false });
		}
		cy.contains(".paperless-card", fixture.pdf).click();
		cy.get("#dms-console-revision option:checked").should("have.value", fixture.effective);
		cy.get("#dms-console-revision option").should("have.length", 2);
		expandDesktopSearch();
		cy.get('.view-toggles button[title="List Cards"]').click();
		cy.contains(".paperless-large-card", fixture.pdf).find(thumbnail).should("not.exist");
	});

	it("keeps the file icon without a PDF and after a thumbnail request fails", () => {
		openGrid(fixture.text);
		cy.contains(".paperless-card", fixture.text).find(icon).should("be.visible");
		cy.contains(".paperless-card", fixture.text).find(thumbnail).should("not.exist");

		cy.intercept({
			method: "GET",
			pathname: "/api/method/dinext_dms.api.read_revision",
			query: { revision: fixture.effective, representation: "thumbnail" },
		}, { statusCode: 404 }).as("failedThumbnail");
		cy.get(".paperless-toolbar .search-box input").clear().type(fixture.pdf);
		cy.wait("@failedThumbnail", { requestTimeout: 60000 });
		cy.contains(".paperless-card", fixture.pdf).find(icon).should("be.visible");
		cy.contains(".paperless-card", fixture.pdf).find(thumbnail).should("not.exist");
	});
});

describe("Adaptive Grid View layout", () => {
	const content = ".paperless-content";
	const sidebar = ".managed-sidebar";

	function tracks(element) {
		const style = element.ownerDocument.defaultView.getComputedStyle(element);
		return style.gridTemplateColumns.trim().split(/\s+/).map(Number.parseFloat);
	}

	function checkGrid(count, expectedSize) {
		return cy.get(grid).should(($grid) => {
			const element = $grid[0];
			const columns = tracks(element);
			const style = element.ownerDocument.defaultView.getComputedStyle(element);
			const width = element.getBoundingClientRect().width;
			const gap = Number.parseFloat(style.columnGap);
			const size = expectedSize ?? Math.min(320, (width - (count - 1) * gap) / count);
			expect(columns, "columns").to.have.length(count);
			for (const column of columns) expect(column, "column width").to.be.closeTo(size, 0.2);
			const card = element.querySelector(".paperless-card").getBoundingClientRect();
			expect(card.width, "card width").to.be.closeTo(size, 0.2);
			expect(card.height, "square card").to.be.closeTo(size, 0.2);
			expect(size * count + gap * (count - 1), "whole row stays inside the grid").to.be.at.most(width + 0.5);
		});
	}

	function setAvailableListWidth(width) {
		cy.get(".paperless-main").then(($main) => {
			const main = $main[0];
			const list = main.querySelector(content);
			const listStyle = list.ownerDocument.defaultView.getComputedStyle(list);
			const inset = list.offsetWidth - list.clientWidth
				+ Number.parseFloat(listStyle.paddingLeft) + Number.parseFloat(listStyle.paddingRight);
			main.style.width = `${width + inset}px`;
		});
		cy.get(grid).should(($grid) => expect($grid[0].getBoundingClientRect().width).to.be.closeTo(width, 0.2));
	}

	it("fits six desktop columns at the minimum size and adds whole 320 px columns on ultrawide lists", () => {
		cy.viewport(3000, 800);
		openGrid(fixture.pdf);
		for (const [width, columns, size] of [
			[1200, 5, 228.8], [1389, 5, 266.6], [1390, 6, 220], [1600, 6, 255],
			[1990, 6, 320], [2323, 6, 320], [2324, 7, 320], [2657, 7, 320], [2658, 8, 320],
		]) {
			setAvailableListWidth(width);
			checkGrid(columns, size);
		}
	});

	it("fits two phone columns and four tablet columns through the viewport breakpoints", () => {
		cy.viewport(1280, 800);
		openGrid(fixture.pdf);
		for (const [width, count] of [[320, 2], [390, 2], [767, 2], [768, 4], [834, 4], [1024, 4], [1199, 4]]) {
			cy.viewport(width, 844);
			checkGrid(count);
			cy.get(content).should(($list) => {
				expect($list[0].scrollWidth, "list horizontal overflow").to.be.at.most($list[0].clientWidth + 1);
			});
			cy.get("html").should(($html) => expect($html[0].scrollWidth, "page width").to.be.at.most(width));
		}
		cy.viewport(1200, 800);
		setAvailableListWidth(1180);
		checkGrid(5, 224.8);
	});

	it("keeps the full-list card size when the desktop divider opens and closes", () => {
		cy.viewport(1280, 900);
		openGrid(fixture.pdf);

		for (const width of [1024, 1280, 1600, 2048, 2560]) {
			cy.viewport(width, 900);
			cy.contains(grid + " .paperless-card", fixture.pdf).should(($card) => {
				const element = $card[0].closest(grid);
				const gap = Number.parseFloat(element.ownerDocument.defaultView.getComputedStyle(element).columnGap);
				const count = tracks(element).length;
				const space = element.getBoundingClientRect().width - (count - 1) * gap;
				const size = $card[0].getBoundingClientRect().width;
				expect(size, "card size after the viewport switch to " + width)
					.to.be.closeTo(Math.min(320, space / count), 0.2);
				expect(size * count).to.be.at.most(space + 0.5);
			}).then(($card) => {
				const size = $card[0].getBoundingClientRect().width;
				cy.wrap($card).click();
				cy.get("#dms-console-revision").should("have.value", fixture.effective);
				cy.get(grid).should(($grid) => {
					const element = $grid[0];
					const gap = Number.parseFloat(element.ownerDocument.defaultView.getComputedStyle(element).columnGap);
					const columns = tracks(element);
					for (const column of columns) expect(column, "card size remains stable at viewport " + width)
						.to.be.closeTo(size, 0.2);
					expect(element.getBoundingClientRect().width, "no partial column beside the panel")
						.to.be.closeTo(columns.length * size + (columns.length - 1) * gap, 1);
				});
				cy.get(sidebar + " .btn-close-sidebar").click();
				cy.get(sidebar).should("not.exist");
				cy.contains(grid + " .paperless-card", fixture.pdf).should(($closed) => {
					expect($closed[0].getBoundingClientRect().width).to.be.closeTo(size, 0.2);
				});
			});
		}
	});

	it("uses the full-width document panel on phones and small tablets and restores the same grid", () => {
		login();
		const url = consolePath + "?" + new URLSearchParams({ query: fixture.pdf });
		const search = ".paperless-toolbar .search-box input";
		for (const [width, count] of [[390, 2], [320, 2], [834, 4], [992, 4]]) {
			cy.viewport(width, 844);
			// Start Desk at this width so its own sidebar transition does not change the available space.
			visitDesk(url);
			checkGrid(count).then(($grid) => {
				const size = tracks($grid[0])[0];
				cy.contains(grid + " .paperless-card", fixture.pdf).click();
				cy.get(content).should("not.be.visible");
				cy.get("#dms-console-revision").should("have.value", fixture.effective);
				cy.get(sidebar).should(($panel) => {
					const panel = $panel[0];
					expect(panel.getBoundingClientRect().width).to.be.closeTo(panel.parentElement.clientWidth, 1);
					expect(panel.getBoundingClientRect().right).to.be.at.most(width);
				});
				cy.get(sidebar + " .btn-close-sidebar").click();
				cy.get(search).should("have.value", fixture.pdf);
				checkGrid(count, size);
			});
		}
	});
});

describe("Document tags in the DMS console", () => {
	const badges = ".keyword-badge.tag-colored";
	const side = ".managed-sidebar";

	function luminance(context, color) {
		context.fillStyle = color;
		context.fillRect(0, 0, 1, 1);
		const pixels = context.getImageData(0, 0, 1, 1).data;
		const [red, green, blue] = [...pixels].slice(0, 3).map(byte => {
			const channel = byte / 255;
			return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
		});
		return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
	}

	function checkBadges(selection, names, surface) {
		selection.find(badges).should($badges => {
			expect($badges.toArray().map(badge => badge.textContent.trim())).to.have.members(names);
			for (const badge of $badges) {
				const win = badge.ownerDocument.defaultView;
				const canvas = badge.ownerDocument.createElement("canvas");
				canvas.width = canvas.height = 1;
				const context = canvas.getContext("2d");
				const style = win.getComputedStyle(badge);
				expect(badge.getAnimations().some(animation => animation.playState === "running")).to.equal(false);
				const text = luminance(context, style.color);
				const background = luminance(context, style.backgroundColor);
				const ratio = (Math.max(text, background) + 0.05) / (Math.min(text, background) + 0.05);
				expect(ratio, surface + " · " + badge.textContent.trim()).to.be.at.least(4.5);
			}
		});
	}

	function setTheme(theme) {
		cy.window().then(win => win.frappe.ui.set_theme(theme));
		cy.get("html").should("have.attr", "data-theme", theme);
	}

	it("keeps tag text readable in the sidebar and all list layouts in both themes", () => {
		cy.viewport(1440, 900);
		openGrid(fixture.text);
		setTheme("light");
		cy.contains(".paperless-card", fixture.text).click();
		cy.get(side + ' [role="tab"][data-fieldname="tab_details"]').click();
		cy.get(side + " .dms-sidebar-tags").scrollIntoView();
		for (const theme of ["light", "dark"]) {
			setTheme(theme);
			checkBadges(cy.get(side + " .dms-sidebar-tags"), fixture.tags, theme + " sidebar");
		}
		cy.get(side + " .btn-close-sidebar").click();

		for (const [layout, row, names] of [
			["Grid View", ".paperless-card", fixture.tags.slice(0, 2)],
			["List Cards", ".paperless-large-card", fixture.tags],
			["Table View", ".paperless-list tbody tr", fixture.tags],
		]) {
			expandDesktopSearch();
			cy.get('.view-toggles button[title="' + layout + '"]').click();
			for (const theme of ["light", "dark"]) {
				setTheme(theme);
				checkBadges(cy.contains(row, fixture.text), names, theme + " " + layout);
			}
		}
	});
});

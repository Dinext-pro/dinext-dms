const { defineConfig } = require("cypress");

module.exports = defineConfig({
	defaultCommandTimeout: 20000,
	video: false,
	e2e: { specPattern: "cypress/e2e/*.cy.js", supportFile: false },
});

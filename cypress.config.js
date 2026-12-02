const { defineConfig } = require("cypress");
const { execFileSync } = require("node:child_process");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");

module.exports = defineConfig({
	defaultCommandTimeout: 20000,
	video: false,
	e2e: {
		specPattern: "cypress/e2e/*.cy.js",
		supportFile: false,
		setupNodeEvents(on, config) {
			const stateFile = process.env.DINEXT_DMS_RELEASE_BROWSER_STATE;
			if (!stateFile) return config;

			const bench = process.env.DINEXT_DMS_RELEASE_BROWSER_BENCH;
			const fixture = join(__dirname, "dinext_dms", "tests", "release_browser.py");
			const run = (action, ...args) => {
				execFileSync(join(bench, "env/bin/python"), [fixture, action, stateFile, ...args], {
					cwd: join(bench, "sites"),
					stdio: ["ignore", "ignore", "pipe"],
					timeout: 75000,
				});
				return null;
			};
			Object.assign(config.env, JSON.parse(readFileSync(stateFile, "utf8")));
			on("task", {
				verifyReleaseProjection({ flow, position, state }) {
					return run("projection", flow, position, state);
				},
				activateSyntheticRelease() {
					return run("release");
				},
			});
			return config;
		},
	},
});

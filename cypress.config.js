const { execFileSync } = require("node:child_process");
const { readFileSync } = require("node:fs");
const { dirname, join } = require("node:path");

module.exports = {
	defaultCommandTimeout: 20000,
	video: false,
	e2e: {
		specPattern: "cypress/e2e/*.cy.js",
		supportFile: false,
		setupNodeEvents(on, config) {
			const port = process.env.DINEXT_DMS_BROWSER_PORT;
			if (port && (!/^\d+$/.test(port) || Number(port) < 1 || Number(port) > 65535)) {
				throw new Error("DINEXT_DMS_BROWSER_PORT must be a valid local port");
			}
			const installedState = process.env.DINEXT_DMS_BROWSER_FIXTURE;
			if (installedState) Object.assign(config.env, JSON.parse(readFileSync(installedState, "utf8")));
			on("before:browser:launch", (browser, options) => {
				if (browser.family === "chromium" && browser.name !== "electron" && browser.isHeadless) {
					options.args.push("--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader");
				}
				return options;
			});
			const runFixture = (bench, script, args) => {
				const fixture = join(__dirname, "dinext_dms", "tests", script);
				execFileSync(join(bench, "env/bin/python"), [fixture, ...args], {
					cwd: join(bench, "sites"),
					stdio: ["ignore", "ignore", "pipe"],
					timeout: 75000,
				});
				return null;
			};
			const assignedApproversState = process.env.DINEXT_DMS_ASSIGNED_APPROVERS_BROWSER_STATE;
			if (assignedApproversState) {
				const bench = process.env.DINEXT_DMS_ASSIGNED_APPROVERS_BROWSER_BENCH;
				Object.assign(config.env, JSON.parse(readFileSync(assignedApproversState, "utf8")));
				const verify = (action) => runFixture(bench, "assigned_approvers_browser.py", [
					action, dirname(assignedApproversState),
				]);
				on("task", {
					verifyAssignedApproverVote() {
						return verify("verify-delegated-vote");
					},
					verifyNoReviewTasks() {
						return verify("verify-no-review-tasks");
					},
				});
			}

			const stateFile = process.env.DINEXT_DMS_RELEASE_BROWSER_STATE;
			if (!stateFile) return config;

			const bench = process.env.DINEXT_DMS_RELEASE_BROWSER_BENCH;
			Object.assign(config.env, JSON.parse(readFileSync(stateFile, "utf8")));
			on("task", {
				verifyReleaseProjection({ flow, position, state }) {
					return runFixture(bench, "release_browser.py", ["projection", stateFile, flow, position, state]);
				},
				activateSyntheticRelease() {
					return runFixture(bench, "release_browser.py", ["release", stateFile]);
				},
			});
			return config;
		},
	},
};
